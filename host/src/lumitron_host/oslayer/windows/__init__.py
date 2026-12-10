"""Windows 11 OS layer: stubs that import cleanly (stdlib only) and report "unsupported".

Wave D replaces the stubs one by one (see ``stubs.py`` for the Win32 APIs). Hidden on Windows by
design (roadmap section 0): audio output switching, Bluetooth, the hot corner (tray + Manager first).
Desktop dimming needs the displays work (DDC/CI via ``monitorcontrol``) or a gamma ramp.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import (
    Autostart,
    Capabilities,
    DisplayStateEvents,
    IdleMonitor,
    KeepAwake,
    NoArgHandler,
    Notifier,
    PointerTracker,
    PowerEvents,
    ScreenLockMonitor,
)
from ..null import NullLayer
from .paths import WindowsPaths
from .stubs import (
    RegistryRunAutostart,
    Win32DisplayState,
    Win32IdleMonitor,
    Win32KeepAwake,
    Win32Lan,
    Win32Notifier,
    Win32PointerTracker,
    Win32PowerEvents,
    Win32SessionLockMonitor,
)

if TYPE_CHECKING:
    from ...config import CornerConfig, MouseConfig


class WindowsLayer(NullLayer):
    name = "windows"
    caps = Capabilities()  # every capability False until wave D implements it

    def __init__(self) -> None:
        super().__init__()
        self._paths = WindowsPaths()
        self._lan = Win32Lan()

    def autostart(self, unit_source: Path | None = None) -> Autostart:
        return RegistryRunAutostart()

    def install_stop_handler(self, loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
        """No ``loop.add_signal_handler`` on Windows. For now: ``signal.signal`` for SIGINT / SIGBREAK.
        Wave D: ``SetConsoleCtrlHandler`` and ``WM_ENDSESSION`` post to the hidden window, which wakes
        the Proactor loop with ``call_soon_threadsafe`` (a Python signal handler alone may not run
        while the loop blocks in IOCP)."""
        super().install_stop_handler(loop, stop)

    def power_events(self) -> PowerEvents:
        return Win32PowerEvents()

    def lock_monitor(self) -> ScreenLockMonitor:
        return Win32SessionLockMonitor()

    def idle_monitor(
        self, timeout_ms: int, on_idle: NoArgHandler, on_resume: NoArgHandler, poll_interval_s: float = 1.0
    ) -> IdleMonitor:
        return Win32IdleMonitor()

    def display_state(self) -> DisplayStateEvents:
        return Win32DisplayState()

    def keep_awake(self, corner_cfg: CornerConfig) -> KeepAwake:
        return Win32KeepAwake()

    def pointer_tracker(self, mouse_cfg: MouseConfig) -> PointerTracker:
        return Win32PointerTracker(mouse_cfg)

    def notifier(self) -> Notifier:
        return Win32Notifier()

    async def activate_window(self, caption: str) -> bool:
        """Wave D: ``FindWindowW(None, caption)`` then ``SetForegroundWindow`` (after
        ``AllowSetForegroundWindow`` from the process that has the foreground)."""
        return False
