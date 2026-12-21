"""Linux (KDE Plasma, Wayland, systemd) implementation of the OS layer.

The adapter modules import ``dbus_fast`` / evdev code, so they are imported lazily in the factories:
importing this package (``oslayer.current()`` from ``config.py``) stays cheap and cycle-free.
"""

from __future__ import annotations

import asyncio
import signal
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import (
    AudioBackend,
    AudioCapture,
    Autostart,
    BluetoothBackend,
    Capabilities,
    DesktopDimmer,
    DisplayStateEvents,
    HotCorner,
    IdleMonitor,
    KeepAwake,
    LanDiscovery,
    NoArgHandler,
    Notifier,
    OsLayer,
    Paths,
    PointerTracker,
    PowerEvents,
    ScreenLockMonitor,
    SystemTelemetry,
)
from ..null import HomePaths, NullDisplayState
from .discovery import ProcArpLan

if TYPE_CHECKING:
    from ...config import CornerConfig, MouseConfig
    from .session import LinuxBuses

class LinuxLayer(OsLayer):
    name = "linux"
    caps = Capabilities(
        power_events=True,
        delay_inhibit=True,
        screen_lock=True,
        idle=True,
        display_state=False,  # no Modern Standby equivalent; logind covers sleep
        keep_awake=True,
        pointer=True,
        autostart=True,
        audio=True,
        bluetooth=True,
        desktop_dim=True,
        hot_corner=True,
        notifications=True,
        window_activate=True,
        screen_capture=False,  # Linux captures in screen_worker.py
        telemetry=True,
        audio_capture=True,
    )

    def __init__(self) -> None:
        self._paths = HomePaths()
        self._lan = ProcArpLan()
        self._buses: LinuxBuses | None = None
        self._bt_managers: weakref.WeakSet[Any] = weakref.WeakSet()

    # -- shared resources

    @property
    def buses(self) -> LinuxBuses:
        if self._buses is None:
            from .session import LinuxBuses

            self._buses = LinuxBuses()
        return self._buses

    async def start(self) -> None:
        await self.buses.session()
        system = await self.buses.system()
        for mgr in self._bt_managers:
            mgr.system_bus = system

    async def close(self) -> None:
        for mgr in self._bt_managers:
            mgr.system_bus = None
        if self._buses is not None:
            self._buses.close()

    @property
    def paths(self) -> Paths:
        return self._paths

    @property
    def lan(self) -> LanDiscovery:
        return self._lan

    def autostart(self, unit_source: Path | None = None) -> Autostart:
        from .autostart import SystemdUserAutostart

        return SystemdUserAutostart(unit_source)

    def install_stop_handler(self, loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop)

    # -- factories

    def power_events(self) -> PowerEvents:
        from .power import LogindPowerEvents

        return LogindPowerEvents(self.buses)

    def lock_monitor(self) -> ScreenLockMonitor:
        from .desktop import ScreenSaverLockMonitor

        return ScreenSaverLockMonitor(self.buses)

    def idle_monitor(
        self, timeout_ms: int, on_idle: NoArgHandler, on_resume: NoArgHandler, poll_interval_s: float = 1.0
    ) -> IdleMonitor:
        from .wayland_idle import WaylandIdleMonitor

        IdleMonitor.register(WaylandIdleMonitor)

        return WaylandIdleMonitor(timeout_ms=timeout_ms, on_idle=on_idle, on_resume=on_resume)

    def display_state(self) -> DisplayStateEvents:
        return NullDisplayState()

    def keep_awake(self, corner_cfg: CornerConfig) -> KeepAwake:
        """Uses the daemon's buses once ``start()`` ran; before that it connects (and owns) its own."""
        from .kde import PowerInhibitor

        KeepAwake.register(PowerInhibitor)

        b = self._buses
        return PowerInhibitor(
            corner_cfg,
            b.session_bus if b is not None else None,
            b.system_bus if b is not None else None,
        )

    def pointer_tracker(self, mouse_cfg: MouseConfig) -> PointerTracker:
        from .mouse import MouseTracker

        PointerTracker.register(MouseTracker)

        return MouseTracker(mouse_cfg)

    async def wait_for_pointer_activity(self, min_travel: int = 12) -> bool:
        from .mouse import wait_for_pointer_activity

        return await wait_for_pointer_activity(min_travel)

    def display_dimmer(self, dim_percent: int = 30) -> DesktopDimmer:
        from .kde import DisplayManager

        DesktopDimmer.register(DisplayManager)

        return DisplayManager(dim_percent)

    def audio(self) -> AudioBackend:
        from .audio import AudioManager

        AudioBackend.register(AudioManager)

        return AudioManager()

    def bluetooth(self) -> BluetoothBackend:
        """Gets the shared system bus when ``start()`` runs (until then it connects per call)."""
        from .bluetooth import BluetoothManager

        BluetoothBackend.register(BluetoothManager)

        b = self._buses
        mgr = BluetoothManager(b.system_bus if b is not None else None)
        self._bt_managers.add(mgr)
        return mgr

    def notifier(self) -> Notifier:
        from .desktop import FreedesktopNotifier

        return FreedesktopNotifier(self.buses)

    def hot_corner(self) -> HotCorner:
        from .desktop import KWinHotCorner

        return KWinHotCorner()

    async def activate_window(self, caption: str, pid: int | None = None) -> bool:
        from .kde import activate_window_by_caption

        return await activate_window_by_caption(caption)

    def system_telemetry(self) -> SystemTelemetry:
        from .telemetry import LinuxSystemTelemetry

        return LinuxSystemTelemetry()

    def audio_capture(self, sample_rate: int = 16000) -> AudioCapture:
        from .audio_capture import LinuxAudioCapture

        return LinuxAudioCapture(sample_rate)
