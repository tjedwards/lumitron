"""Windows 11 OS layer (ctypes; see ``win32.py`` for why not pywin32).

One hidden top-level window and its message thread (``msgwindow.MessageWindow``) serve power, session-lock and
display-state notifications, the shutdown block reason and ``SetThreadExecutionState``. The window starts in
``start()`` (or lazily, for the CLI's keep-awake) and stops in ``close()``.

Hidden on Windows by design (roadmap section 0): audio output switching and Bluetooth. The mouse scene reads Raw
Input on the same window (``rawmouse.py``); the hot corner polls the pointer on a thread (``hotcorner.py``). Desktop dimming belongs to the displays work
(DDC/CI). Every Windows-only import (``ctypes.WinDLL``, ``winreg``, ``mss``, ``windows_toasts``) is lazy, so this
package imports on Linux.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import (
    AudioBackend,
    AudioCapture,
    Autostart,
    Capabilities,
    DesktopDimmer,
    DisplayStateEvents,
    HotCorner,
    IdleMonitor,
    KeepAwake,
    NoArgHandler,
    Notifier,
    PointerTracker,
    PowerEvents,
    ScreenCapture,
    ScreenLockMonitor,
    SystemTelemetry,
)
from ..null import (
    NullDisplayState,
    NullKeepAwake,
    NullLayer,
    NullLockMonitor,
    NullPointerTracker,
    NullPowerEvents,
)
from . import win32
from .adapters import (
    AUMID,
    RegistryRunAutostart,
    Win32DisplayState,
    Win32IdleMonitor,
    Win32KeepAwake,
    Win32Lan,
    Win32Notifier,
    Win32PowerEvents,
    Win32SessionLockMonitor,
)
from .msgwindow import MessageWindow
from .paths import WindowsPaths

if TYPE_CHECKING:
    from ...config import CornerConfig, MouseConfig

logger = logging.getLogger("lumitron_host.oslayer.windows")

CONSOLE_CLOSE_WAIT_S = 4.5  # CTRL_CLOSE/LOGOFF/SHUTDOWN: the process ends when the handler returns


class WindowsLayer(NullLayer):
    name = "windows"
    caps = Capabilities(
        power_events=True,
        delay_inhibit=False,  # no lifetime locks: the window procedure's grace is the delay (see Win32PowerEvents)
        screen_lock=True,
        idle=True,
        display_state=True,
        keep_awake=True,
        pointer=True,         # mouse scene: Raw Input on the hidden window
        autostart=True,
        audio=True,           # Core Audio outputs: list, switch default, mute (audio.py)
        bluetooth=False,
        desktop_dim=True,     # Magnification colour effect (dimmer.py)
        hot_corner=True,      # pointer polling thread -> the daemon's /park, /unpark (hotcorner.py)
        notifications=True,
        window_activate=True,
        screen_capture=True,
        telemetry=True,
        audio_capture=True,
    )

    def __init__(self, window: MessageWindow | None = None) -> None:
        super().__init__()
        self._paths = WindowsPaths()
        self._lan = Win32Lan()
        self.window = window if window is not None else MessageWindow()
        self.window_failed: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: Callable[[], None] | None = None
        self._closed = threading.Event()
        self._console_handler: Any = None
        self._notifier: Win32Notifier | None = None
        self._hot_corner: Any = None
        self._dimmer: Any = None
        self._audio: Any = None

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        self._closed.clear()
        try:
            from .adapters import set_dpi_aware

            set_dpi_aware()  # before our first window: capture coordinates are physical pixels
        except OSError:
            pass
        try:
            self.window.ensure_started()
            self.window_failed = None
        except OSError as e:
            self.window_failed = str(e)
            logger.error("Windows power/session events are off: %s", e)

    async def close(self) -> None:
        self._closed.set()  # first: a WM_ENDSESSION handler waiting for us must return before the window can close
        hot, self._hot_corner = self._hot_corner, None
        if hot is not None:
            await asyncio.to_thread(hot.stop)
        dimmer, self._dimmer = self._dimmer, None
        if dimmer is not None:
            await asyncio.to_thread(dimmer.close)
        await asyncio.to_thread(self.window.stop)
        handler, self._console_handler = self._console_handler, None
        if handler is not None:
            try:
                win32.api().kernel32.SetConsoleCtrlHandler(handler, False)
            except OSError:
                pass

    def _window_ok(self) -> bool:
        return self.window_failed is None

    def install_stop_handler(self, loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
        """Signals (SIGINT / SIGBREAK, main thread only) via the portable fallback, plus ``SetConsoleCtrlHandler``
        when a console exists (``add_signal_handler`` does not exist here, and a Python signal handler alone may
        not run while the Proactor loop blocks in IOCP). ``WM_ENDSESSION`` uses the same ``stop``."""
        super().install_stop_handler(loop, stop)
        self._loop, self._stop = loop, stop
        try:
            a = win32.api()
        except OSError:
            return
        if not a.kernel32.GetConsoleWindow():
            return

        old, self._console_handler = self._console_handler, None
        if old is not None:
            try:
                a.kernel32.SetConsoleCtrlHandler(old, False)
            except OSError:
                pass

        def handler(ctrl: int) -> int:
            if ctrl in (win32.CTRL_C_EVENT, win32.CTRL_BREAK_EVENT):
                self._fire_stop()
                return 1
            if ctrl in (win32.CTRL_CLOSE_EVENT, win32.CTRL_LOGOFF_EVENT, win32.CTRL_SHUTDOWN_EVENT):
                self.request_stop_and_wait(CONSOLE_CLOSE_WAIT_S)
                return 1
            return 0

        cb = a.HANDLER_ROUTINE(handler)
        if a.kernel32.SetConsoleCtrlHandler(cb, True):
            self._console_handler = cb
        else:
            logger.debug("SetConsoleCtrlHandler failed (%s)", a.get_last_error())

    def _fire_stop(self) -> None:
        loop, stop = self._loop, self._stop
        if loop is None or stop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(stop)
        except RuntimeError:
            pass

    def request_stop_and_wait(self, timeout: float) -> bool:
        """Stop the daemon and wait (bounded) until it closed this layer. Called on a Win32 thread (WM_ENDSESSION,
        console close); on the window thread it keeps running ``window.call()`` requests meanwhile, which the
        daemon's shutdown needs."""
        self._fire_stop()
        import time

        deadline = time.monotonic() + timeout
        while not self._closed.is_set():
            self.window.drain_calls()
            left = deadline - time.monotonic()
            if left <= 0:
                logger.warning("Shutdown did not finish within %.1f s of the session ending", timeout)
                return False
            self._closed.wait(min(0.02, left))
        return True

    def prepare_app(self) -> None:
        """For the desktop app, before any window or toast: this process's AppUserModelID, registered under
        HKCU (what windows_toasts.register_hkey does) so toasts show "Lumitron" and their buttons reach us: an
        unpackaged app has no package identity."""
        from .adapters import register_aumid_hkey

        register_aumid_hkey()
        try:
            shell32 = win32.api().shell32
            if shell32 is not None:
                shell32.SetCurrentProcessExplicitAppUserModelID(AUMID)
        except OSError as e:
            logger.debug("SetCurrentProcessExplicitAppUserModelID failed: %s", e)

    def allow_foreground(self) -> None:
        from .adapters import allow_foreground

        allow_foreground()

    # ------------------------------------------------------------------ factories
    def autostart(self, unit_source: Path | None = None) -> Autostart:
        return RegistryRunAutostart()

    def power_events(self) -> PowerEvents:
        if not self._window_ok():
            return NullPowerEvents()
        return Win32PowerEvents(self.window, self.request_stop_and_wait)

    def lock_monitor(self) -> ScreenLockMonitor:
        return Win32SessionLockMonitor(self.window) if self._window_ok() else NullLockMonitor()

    def idle_monitor(
        self, timeout_ms: int, on_idle: NoArgHandler, on_resume: NoArgHandler, poll_interval_s: float = 1.0
    ) -> IdleMonitor:
        return Win32IdleMonitor(timeout_ms, on_idle, on_resume, poll_interval_s)

    def display_state(self) -> DisplayStateEvents:
        return Win32DisplayState(self.window) if self._window_ok() else NullDisplayState()

    def keep_awake(self, corner_cfg: CornerConfig) -> KeepAwake:
        return Win32KeepAwake(self.window, corner_cfg) if self._window_ok() else NullKeepAwake()

    def pointer_tracker(self, mouse_cfg: MouseConfig) -> PointerTracker:
        if not self._window_ok():
            return NullPointerTracker(mouse_cfg)
        from .rawmouse import RawInputMouseTracker

        return RawInputMouseTracker(mouse_cfg, self.window, self._lan.neighbour_ips)

    async def wait_for_pointer_activity(self, min_travel: int = 12) -> bool:
        from .adapters import wait_for_pointer_activity

        return await wait_for_pointer_activity(min_travel)

    def hot_corner(self) -> HotCorner:
        if self._hot_corner is None:
            from .hotcorner import Win32HotCorner

            self._hot_corner = Win32HotCorner()
        return self._hot_corner

    def audio(self) -> AudioBackend:
        if self._audio is None:
            from .audio import Win32Audio

            self._audio = Win32Audio()
        return self._audio

    def display_dimmer(self, dim_percent: int = 30) -> DesktopDimmer:
        if self._dimmer is None:
            from .dimmer import Win32Dimmer

            self._dimmer = Win32Dimmer(dim_percent, state_file=self._paths.state_dir / "brightness.json")
        return self._dimmer

    def notifier(self) -> Notifier:
        if self._notifier is None:
            self._notifier = Win32Notifier()
        return self._notifier

    def screen_capture(self) -> ScreenCapture | None:
        from .capture import Win32ScreenCapture

        return Win32ScreenCapture()

    async def activate_window(self, caption: str, pid: int | None = None) -> bool:
        from .adapters import activate_window

        try:
            return await asyncio.to_thread(activate_window, caption, pid)
        except OSError as e:
            logger.debug("activate_window failed: %s", e)
            return False

    def system_telemetry(self) -> SystemTelemetry:
        from .telemetry import WindowsSystemTelemetry

        return WindowsSystemTelemetry()

    def audio_capture(self, sample_rate: int = 16000) -> AudioCapture:
        from .audio_capture import WindowsAudioCapture

        return WindowsAudioCapture(sample_rate)
