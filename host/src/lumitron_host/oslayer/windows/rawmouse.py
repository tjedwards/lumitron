"""Windows input for the mouse scene: Raw Input (``WM_INPUT``) on the shared hidden window.

Why Raw Input and not ``GetCursorPos`` polling: it reports device counts before pointer acceleration (like evdev
``REL_X`` / ``REL_Y`` on Linux), keeps reporting while the cursor is pinned at a screen edge, and carries buttons
and the wheel. ``RIDEV_INPUTSINK`` delivers it while another app has the focus. The registration is per process and
usage page, so nothing else in this process may register the generic mouse usage.

Absolute devices (remote desktop and game-streaming hosts that inject input with ``SendInput``, VMs, pen tablets in
mouse mode) report positions in 0..65535; those become pixel deltas between successive reports.

``WM_INPUT`` arrives on the window thread. Decoded input is accumulated there under a lock and handed to the event
loop with one ``call_soon_threadsafe`` per batch, not per report (gaming mice report at 1000 Hz or more); the shared
core (``oslayer/pointer_udp.py``) coalesces and sends it.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import threading
from collections.abc import Callable

from ...config import MouseConfig
from ..pointer_udp import BTN_BACK, BTN_FORWARD, BTN_LEFT, BTN_MIDDLE, BTN_RIGHT, UdpPointerStream
from . import win32
from .msgwindow import MessageWindow

logger = logging.getLogger("lumitron_host.mouse")

_BUTTON_FLAGS: tuple[tuple[int, int, int], ...] = (
    # (down flag, up flag, scene button bit), in Linux BTN_LEFT..BTN_EXTRA order
    (win32.RI_MOUSE_LEFT_BUTTON_DOWN, win32.RI_MOUSE_LEFT_BUTTON_UP, BTN_LEFT),
    (win32.RI_MOUSE_RIGHT_BUTTON_DOWN, win32.RI_MOUSE_RIGHT_BUTTON_UP, BTN_RIGHT),
    (win32.RI_MOUSE_MIDDLE_BUTTON_DOWN, win32.RI_MOUSE_MIDDLE_BUTTON_UP, BTN_MIDDLE),
    (win32.RI_MOUSE_BUTTON_4_DOWN, win32.RI_MOUSE_BUTTON_4_UP, BTN_BACK),
    (win32.RI_MOUSE_BUTTON_5_DOWN, win32.RI_MOUSE_BUTTON_5_UP, BTN_FORWARD),
)
_RAW_FAILED = 0xFFFFFFFF  # GetRawInputData's (UINT)-1


class RawMouseDecoder:
    """``RAWMOUSE`` fields -> (dx, dy, wheel notches, [(button bit, down), ...]). Pure apart from screen metrics."""

    def __init__(self, metrics: Callable[[int], int] | None = None):
        self._metrics = metrics or (lambda idx: int(win32.api().user32.GetSystemMetrics(idx)))
        self._abs: tuple[int, int] | None = None
        self._wheel_rest = 0

    def reset(self) -> None:
        self._abs = None
        self._wheel_rest = 0

    def decode(self, flags: int, button_flags: int, button_data: int, last_x: int,
               last_y: int) -> tuple[int, int, int, list[tuple[int, bool]]]:
        dx = dy = 0
        if flags & win32.MOUSE_MOVE_ABSOLUTE:
            virtual = bool(flags & win32.MOUSE_VIRTUAL_DESKTOP)
            w = self._metrics(win32.SM_CXVIRTUALSCREEN if virtual else win32.SM_CXSCREEN) or 1
            h = self._metrics(win32.SM_CYVIRTUALSCREEN if virtual else win32.SM_CYSCREEN) or 1
            pos = (round(last_x * (w - 1) / 65535), round(last_y * (h - 1) / 65535))
            if self._abs is not None:
                dx, dy = pos[0] - self._abs[0], pos[1] - self._abs[1]
            self._abs = pos
        else:
            dx, dy = last_x, last_y

        wheel = 0
        if button_flags & win32.RI_MOUSE_WHEEL:
            delta = button_data - 0x10000 if button_data & 0x8000 else button_data  # signed USHORT
            self._wheel_rest += delta
            wheel = int(self._wheel_rest / win32.WHEEL_DELTA)  # towards zero: high-resolution wheels add up
            self._wheel_rest -= wheel * win32.WHEEL_DELTA

        buttons: list[tuple[int, bool]] = []
        for down, up, bit in _BUTTON_FLAGS:
            if button_flags & down:
                buttons.append((bit, True))
            if button_flags & up:
                buttons.append((bit, False))
        return dx, dy, wheel, buttons


class RawInputMouseTracker(UdpPointerStream):
    def __init__(self, cfg: MouseConfig, window: MessageWindow, neighbour_ips: Callable[[], list[str]],
                 decoder: RawMouseDecoder | None = None):
        super().__init__(cfg, neighbour_ips)
        self.window = window
        self._decoder = decoder or RawMouseDecoder()
        self._registered = False
        self._devices = 0
        self._buf = win32.RAWINPUT_MOUSE()
        # pending input from the window thread
        self._plock = threading.Lock()
        self._p_dx = self._p_dy = self._p_wheel = 0
        self._p_buttons: list[tuple[int, bool]] = []
        self._p_scheduled = False

    # ------------------------------------------------------------------ window thread
    def _on_input(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int | None:
        if not self._registered or self.paused or not self.enabled:
            return None  # DefWindowProc still runs (it frees the input)
        a = win32.api()
        size = ctypes.c_uint(ctypes.sizeof(self._buf))
        n = a.user32.GetRawInputData(lparam, win32.RID_INPUT, ctypes.addressof(self._buf), ctypes.pointer(size),
                                     ctypes.sizeof(win32.RAWINPUTHEADER))
        if n == _RAW_FAILED or n < ctypes.sizeof(win32.RAWINPUTHEADER):
            return None
        if self._buf.header.dwType != win32.RIM_TYPEMOUSE:
            return None
        m = self._buf.mouse
        self._feed(m.usFlags, m.usButtonFlags, m.usButtonData, m.lLastX, m.lLastY)
        return None

    def _feed(self, flags: int, button_flags: int, button_data: int, last_x: int, last_y: int) -> None:
        """Decode one report and queue it for the event loop (any thread)."""
        loop = self._loop
        if loop is None:
            return
        with self._plock:  # also guards the decoder's absolute-position and wheel state against _inputs_reset
            dx, dy, wheel, buttons = self._decoder.decode(flags, button_flags, button_data, last_x, last_y)
            if not (dx or dy or wheel or buttons):
                return
            self._p_dx += dx
            self._p_dy += dy
            self._p_wheel += wheel
            self._p_buttons.extend(buttons)
            if self._p_scheduled:
                return
            self._p_scheduled = True
        try:
            loop.call_soon_threadsafe(self._drain_pending)
        except RuntimeError:  # the loop is closed (shutdown)
            with self._plock:
                self._p_scheduled = False

    # ------------------------------------------------------------------ event loop thread
    def _take_pending(self) -> tuple[int, int, int, list[tuple[int, bool]]]:
        with self._plock:
            out = (self._p_dx, self._p_dy, self._p_wheel, self._p_buttons)
            self._p_dx = self._p_dy = self._p_wheel = 0
            self._p_buttons = []
            self._p_scheduled = False
        return out

    def _drain_pending(self) -> None:
        dx, dy, wheel, buttons = self._take_pending()
        if not self._accepting():
            return
        self._add_motion(dx, dy, wheel)
        for bit, down in buttons:
            self._set_button(bit, down)
        self._input_done(immediate=bool(buttons))

    # ------------------------------------------------------------------ registration
    def _register(self, on: bool) -> bool:
        """``RegisterRawInputDevices`` for the generic mouse usage (runs on the window thread)."""
        a = win32.api()
        dev = win32.RAWINPUTDEVICE()
        dev.usUsagePage = win32.HID_USAGE_PAGE_GENERIC
        dev.usUsage = win32.HID_USAGE_GENERIC_MOUSE
        dev.dwFlags = win32.RIDEV_INPUTSINK if on else win32.RIDEV_REMOVE
        dev.hwndTarget = self.window.hwnd if on else None
        if not a.user32.RegisterRawInputDevices(ctypes.pointer(dev), 1, ctypes.sizeof(win32.RAWINPUTDEVICE)):
            raise OSError(f"RegisterRawInputDevices failed ({a.get_last_error()})")
        return True

    @staticmethod
    def count_mice() -> int:
        a = win32.api()
        n = ctypes.c_uint(0)
        cb = ctypes.sizeof(win32.RAWINPUTDEVICELIST)
        if a.user32.GetRawInputDeviceList(None, ctypes.pointer(n), cb) == _RAW_FAILED or n.value == 0:
            return 0
        for _ in range(3):  # a device can arrive between the two calls
            arr = (win32.RAWINPUTDEVICELIST * n.value)()
            got = a.user32.GetRawInputDeviceList(arr, ctypes.pointer(n), cb)
            if got != _RAW_FAILED:
                return sum(1 for d in arr[: int(got)] if d.dwType == win32.RIM_TYPEMOUSE)
        return 0

    async def _inputs_attach(self) -> None:
        if not self.enabled:
            return
        if not self._registered:
            self.window.add_handler(win32.WM_INPUT, self._on_input)
            try:
                await asyncio.wrap_future(self.window.call(lambda: self._register(True)))
            except OSError as e:
                self.window.remove_handler(win32.WM_INPUT, self._on_input)
                self.last_error = str(e)
                logger.warning("Mouse scene: %s", e)
                return
            self._registered = True
            logger.info("Raw Input mouse registered on the hidden window")
        try:
            self._devices = self.count_mice()
        except OSError as e:
            logger.debug("GetRawInputDeviceList failed: %s", e)
        self.last_error = "" if self._devices else "No mouse input devices found"

    async def _inputs_detach(self) -> None:
        if not self._registered:
            return
        self._registered = False
        self.window.remove_handler(win32.WM_INPUT, self._on_input)
        try:
            await asyncio.wrap_future(self.window.call(lambda: self._register(False)))
        except OSError as e:  # the window is gone: the registration went with it
            logger.debug("Raw Input mouse removal: %s", e)
        self._devices = 0

    def _inputs_count(self) -> int:
        return self._devices if self._registered else 0

    def _inputs_reset(self) -> None:
        self._take_pending()
        with self._plock:
            self._decoder.reset()
