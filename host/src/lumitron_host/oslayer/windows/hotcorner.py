"""Windows hot corner: the KWin corner script's job (``oslayer/linux/kde.py``), done by polling the pointer.

A thread samples ``GetCursorPos`` and the monitor under it (``MonitorFromPoint`` + ``GetMonitorInfoW``) 20 times a
second. Once the pointer has stayed in the configured corner of its monitor for ``park_delay_ms``, it calls the
daemon's ``/park``; leaving calls ``/unpark``. Those are the HTTP endpoints the KWin script uses, so the daemon
treats both platforms alike.

Polling rather than a low-level mouse hook: ``WH_MOUSE_LL`` sits in every mouse event's path system-wide (a slow
Python callback lags the pointer). Raw Input is taken by the mouse scene (one registration per process and usage),
and it carries no position anyway. Two cheap calls every 50 ms cost nothing measurable.

Coordinates are physical pixels (the process is per-monitor DPI aware). On the secure desktop (locked, UAC)
``GetCursorPos`` fails; the state is kept as it is, since locking is handled on its own.
"""

from __future__ import annotations

import ctypes
import logging
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import TYPE_CHECKING

from ..base import HotCorner
from . import win32

if TYPE_CHECKING:
    from ...config import CornerConfig

logger = logging.getLogger("lumitron_host.oslayer.windows")

POLL_S = 0.05

Sample = tuple[int, int, tuple[int, int, int, int]]   # pointer x, y; its monitor (left, top, right, bottom)


def pointer_sample() -> Sample | None:
    """The pointer and the bounds of the monitor it is on; None on the secure desktop."""
    a = win32.api()
    pt = win32.POINT()
    if not a.user32.GetCursorPos(ctypes.byref(pt)):
        return None
    mon = a.user32.MonitorFromPoint(pt, win32.MONITOR_DEFAULTTONEAREST)
    info = win32.MONITORINFO()
    info.cbSize = ctypes.sizeof(win32.MONITORINFO)
    if not mon or not a.user32.GetMonitorInfoW(mon, ctypes.byref(info)):
        return None
    r = info.rcMonitor
    return pt.x, pt.y, (r.left, r.top, r.right, r.bottom)


def in_corner(sample: Sample, position: str, width: int, height: int) -> bool:
    """Same bounds as the KWin script: ``width`` / ``height`` px in from the corner's two edges."""
    x, y, (left, top, right, bottom) = sample
    in_x = x >= right - width if position.endswith("right") else x <= left + width
    in_y = y <= top + height if position.startswith("top") else y >= bottom - height
    return in_x and in_y


def http_notify(port: int) -> Callable[[str], None]:
    def notify(action: str) -> None:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/{action}",
                headers={"X-Lumitron": "hotcorner"},
            )
            urllib.request.urlopen(req, timeout=2).close()
        except Exception as e:  # noqa: BLE001 - the daemon is starting or stopping
            logger.debug("Hot corner /%s failed: %s", action, e)

    return notify


class Win32HotCorner(HotCorner):
    def __init__(self, sample: Callable[[], Sample | None] = pointer_sample,
                 notify: Callable[[str], None] | None = None, clock: Callable[[], float] = time.monotonic):
        self._sample = sample
        self._notify = notify
        self._clock = clock
        self._cfg: CornerConfig | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.parked = False
        self._since: float | None = None

    def install(self, cfg: CornerConfig, disable_legacy: bool = True) -> None:
        self._cfg = cfg
        if self._notify is None:
            self._notify = http_notify(cfg.http_port)
        if self._thread is not None and self._thread.is_alive():
            logger.info("Hot corner: now watching the %s corner", cfg.position)
            return
        self._stop = threading.Event()   # its own: an old thread still in a slow notify stays stopped
        self._thread = threading.Thread(target=self._run, args=(self._stop,), name="lumitron-hot-corner",
                                        daemon=True)
        self._thread.start()
        logger.info("Hot corner: watching the %s corner (%dx%d px, %d ms)", cfg.position,
                    cfg.corner_width_px, cfg.corner_height_px, cfg.park_delay_ms)

    def stop(self, timeout: float = 1.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def uninstall(self) -> None:
        """Corner "None": stop polling; a park in progress is forgotten (the daemon unparks itself)."""
        self.stop()
        self.parked = False
        self._since = None
        logger.info("Hot corner: off")

    def poll(self) -> None:
        """One sample: start or finish the park delay, or unpark."""
        cfg = self._cfg
        if cfg is None:
            return
        try:
            s = self._sample()
        except Exception as e:  # noqa: BLE001
            logger.debug("Hot corner sample failed: %s", e)
            s = None
        if s is None:            # secure desktop: keep the state, restart any delay
            self._since = None
            return
        now = self._clock()
        if in_corner(s, cfg.position, cfg.corner_width_px, cfg.corner_height_px):
            if self.parked:
                return
            if self._since is None:
                self._since = now
            if (now - self._since) * 1000.0 >= cfg.park_delay_ms:
                self.parked = True
                self._since = None
                self._notify("park")
        else:
            self._since = None
            if self.parked:
                self.parked = False
                self._notify("unpark")

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(POLL_S):
            self.poll()
