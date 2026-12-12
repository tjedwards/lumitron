"""Linux evdev input for the mouse scene; the UDP streaming half is shared (``oslayer/pointer_udp.py``)."""

from __future__ import annotations

import asyncio
import glob
import logging
import os
import struct
from pathlib import Path

from ...config import MouseConfig
from ..pointer_udp import KEEPALIVE_S, UdpPointerStream
from .discovery import read_arp_peers as _read_arp_peers

logger = logging.getLogger("lumitron_host.mouse")

# Linux struct input_event on 64-bit platforms: timeval(sec, usec), type, code, value
_EVENT_STRUCT = struct.Struct("llHHi")
_EVENT_SIZE = _EVENT_STRUCT.size

_EV_KEY = 0x01
_EV_REL = 0x02

_REL_X = 0x00
_REL_Y = 0x01
_REL_WHEEL = 0x08

_BTN_MASKS = {
    0x110: 1 << 0,  # BTN_LEFT
    0x111: 1 << 1,  # BTN_RIGHT
    0x112: 1 << 2,  # BTN_MIDDLE
    0x113: 1 << 3,  # BTN_SIDE
    0x114: 1 << 4,  # BTN_EXTRA
}

__all__ = ["KEEPALIVE_S", "MouseTracker", "discover_mouse_devices", "wait_for_pointer_activity"]


def discover_mouse_devices() -> list[str]:
    """Return deduplicated /dev/input/event* paths for attached pointing devices."""
    paths: set[str] = set()

    for pattern in ("/dev/input/by-id/*-event-mouse", "/dev/input/by-path/*-event-mouse"):
        for link in glob.glob(pattern):
            real = os.path.realpath(link)
            if os.path.exists(real):
                paths.add(real)

    # Also detect Bluetooth or virtual mice via sysfs relative-axis capabilities (REL_X & REL_Y)
    for rel_file in glob.glob("/sys/class/input/event*/device/capabilities/rel"):
        try:
            raw = Path(rel_file).read_text(encoding="utf-8").strip()
            if not raw:
                continue
            low_word = int(raw.split()[-1], 16)
            if (low_word & 0x03) == 0x03:
                ev_name = Path(rel_file).parents[1].name
                dev_path = f"/dev/input/{ev_name}"
                if os.path.exists(dev_path):
                    paths.add(os.path.realpath(dev_path))
        except Exception:
            continue

    return sorted(paths)


async def wait_for_pointer_activity(min_travel: int = 12) -> bool:
    """Block until a pointing device moves (|dx|+|dy| >= min_travel counts) or a button is pressed.

    Event-driven and idle-cheap: the fds are only read when the kernel has input, and they are
    closed as soon as activity is seen (or the wait is cancelled). Returns False if no device
    could be opened.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[bool] = loop.create_future()
    fds: list[int] = []
    travel = 0

    def _readable(fd: int) -> None:
        nonlocal travel
        try:
            data = os.read(fd, _EVENT_SIZE * 64)
        except BlockingIOError:
            return
        except OSError:
            loop.remove_reader(fd)  # device unplugged; others keep watching
            return
        n = (len(data) // _EVENT_SIZE) * _EVENT_SIZE
        for _s, _u, ev_type, code, value in _EVENT_STRUCT.iter_unpack(data[:n]):
            if ev_type == _EV_REL and code in (_REL_X, _REL_Y):
                travel += abs(value)
            elif ev_type == _EV_KEY and code in _BTN_MASKS and value == 1:
                travel = min_travel
        if travel >= min_travel and not done.done():
            done.set_result(True)

    for path in discover_mouse_devices():
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError:
            continue
        fds.append(fd)
        loop.add_reader(fd, _readable, fd)
    if not fds:
        return False
    try:
        return await done
    finally:
        for fd in fds:
            try:
                loop.remove_reader(fd)
            except Exception:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


class MouseTracker(UdpPointerStream):
    """Passively taps mouse evdev streams; the shared core coalesces them and sends unicast UDP deltas."""

    def __init__(self, cfg: MouseConfig):
        super().__init__(cfg, lambda: _read_arp_peers())
        self._fds: dict[str, int] = {}

    # ------------------------------------------------------------------ evdev devices
    def _close_device(self, path: str) -> None:
        fd = self._fds.pop(path, None)
        if fd is None:
            return
        if self._loop is not None:
            try:
                self._loop.remove_reader(fd)
            except Exception:
                pass
        try:
            os.close(fd)
        except OSError:
            pass

    def _close_all_devices(self) -> None:
        for path in list(self._fds.keys()):
            self._close_device(path)

    def _scan_and_attach(self) -> None:
        if self._loop is None or not self.enabled:
            return

        discovered = discover_mouse_devices()
        discovered_set = set(discovered)

        # Drop vanished devices
        for existing in list(self._fds.keys()):
            if existing not in discovered_set:
                logger.info("Mouse device disconnected: %s", existing)
                self._close_device(existing)

        perm_errors = 0
        for path in discovered:
            if path in self._fds:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except PermissionError:
                perm_errors += 1
                continue
            except OSError as e:
                logger.debug("Could not open mouse device %s: %s", path, e)
                continue

            self._fds[path] = fd
            self._loop.add_reader(fd, self._on_fd_readable, path, fd)
            logger.info("Attached passive mouse reader: %s", path)

        if self._fds:
            self.permission_denied = False
            self.last_error = ""
        elif perm_errors > 0:
            self.permission_denied = True
            self.last_error = "Permission denied reading /dev/input/event* (grant uaccess or input group)"
        elif not discovered:
            self.permission_denied = False
            self.last_error = "No mouse input devices found"
        else:
            self.permission_denied = False
            self.last_error = ""

    def _on_fd_readable(self, path: str, fd: int) -> None:
        try:
            data = os.read(fd, _EVENT_SIZE * 64)
        except BlockingIOError:
            return
        except OSError as e:
            logger.info("Mouse reader %s closed (%s)", path, e)
            self._close_device(path)
            return

        if not data or not self._accepting():
            return

        n_complete = (len(data) // _EVENT_SIZE) * _EVENT_SIZE
        immediate_flush = False

        for _sec, _usec, ev_type, code, value in _EVENT_STRUCT.iter_unpack(data[:n_complete]):
            if ev_type == _EV_REL:
                if code == _REL_X:
                    self._add_motion(value, 0)
                elif code == _REL_Y:
                    self._add_motion(0, value)
                elif code == _REL_WHEEL:
                    self._add_motion(0, 0, value)
            elif ev_type == _EV_KEY:
                bit = _BTN_MASKS.get(code)
                if bit is not None and value in (0, 1):
                    self._set_button(bit, value == 1)
                    immediate_flush = True

        self._input_done(immediate_flush)

    # ------------------------------------------------------------------ UdpPointerStream hooks
    async def _inputs_attach(self) -> None:
        self._scan_and_attach()

    async def _inputs_detach(self) -> None:
        self._close_all_devices()

    def _inputs_count(self) -> int:
        return len(self._fds)
