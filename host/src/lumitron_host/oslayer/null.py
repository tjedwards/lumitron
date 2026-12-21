""""Unsupported" implementations of every OS-layer interface (stdlib only).

``NullLayer`` is what an unknown platform gets; the Windows stubs subclass it until wave D fills
them in. Queries report "unavailable"; mutations raise ``NotImplementedError``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .base import (
    ActionCallback,
    AudioBackend,
    AudioCapture,
    Autostart,
    BluetoothBackend,
    Capabilities,
    DelayKind,
    DelayLock,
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
    TelemetrySample,
)

if TYPE_CHECKING:
    from ..config import CornerConfig, MouseConfig

logger = logging.getLogger("lumitron_host.oslayer")


class NullPowerEvents(PowerEvents):
    async def start(self, on_sleep, on_shutdown) -> None:
        logger.warning("Sleep/shutdown events are not supported on this OS; the panel won't be told")

    async def stop(self) -> None:
        pass

    async def acquire_delay(self, kind: DelayKind, why: str) -> DelayLock | None:
        return None

    async def is_shutting_down(self) -> bool:
        return False


class NullLockMonitor(ScreenLockMonitor):
    async def start(self, on_change) -> None:
        pass

    async def stop(self) -> None:
        pass


class NullIdleMonitor(IdleMonitor):
    def __init__(self) -> None:
        self._stop = asyncio.Event()

    async def run(self) -> None:
        await self._stop.wait()

    def stop(self) -> None:
        self._stop.set()


class NullDisplayState(DisplayStateEvents):
    async def start(self, on_change) -> None:
        pass

    async def stop(self) -> None:
        pass


class NullKeepAwake(KeepAwake):
    async def inhibit(self, app_name: str = "Lumitron-Corner", reason: str = "Mouse pointer parked in corner") -> None:
        logger.info("Keep-awake is not supported on this OS")

    async def uninhibit(self) -> None:
        pass

    async def close(self) -> None:
        pass


class NullPointerTracker(PointerTracker):
    def __init__(self, cfg: MouseConfig | None = None):
        self.cfg = cfg
        self.enabled = False

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        pass

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if enabled:
            raise NotImplementedError("mouse tracking is not supported on this OS yet")
        return self.get_state()

    def set_paused(self, paused: bool) -> None:
        pass

    def get_state(self) -> dict[str, Any]:
        return {"available": False, "enabled": False, "active": False, "paused": False, "device_count": 0,
                "peers": [], "permission_denied": False, "packets_sent": 0, "error": "unsupported"}


class NullSystemTelemetry(SystemTelemetry):
    supported = False

    def sample(self) -> TelemetrySample:
        return TelemetrySample()


class NullAudioCapture(AudioCapture):
    supported = False

    def __init__(self, sample_rate: int = 16000) -> None:
        self.sample_rate = int(sample_rate)

    def start(self) -> None:
        raise NotImplementedError("loopback audio capture is not supported on this OS")

    def read(self, nframes: int = 512) -> Any:
        return None

    def stop(self) -> None:
        pass


class NullDimmer(DesktopDimmer):
    def __init__(self, dim_percent: int = 30):
        self.dim_percent = dim_percent
        self.is_dimmed = False
        self.blacked_out = False
        self.normal_pct = None

    async def get_enabled_outputs(self) -> list[str]:
        return []

    async def get_display_info(self) -> dict[str, object]:
        return {"available": False}

    async def dim(self) -> None:
        pass

    async def blackout(self) -> None:
        pass

    async def restore(self) -> None:
        pass

    async def set_dim_percent(self, percent: int) -> None:
        self.dim_percent = max(0, min(100, int(percent)))

    async def set_brightness(self, percent: int) -> None:
        raise NotImplementedError("screen brightness is not supported on this OS yet")


class NullAudio(AudioBackend):
    available = False

    async def list_sinks(self) -> tuple[list[dict[str, Any]], str]:
        return [], ""

    async def set_default_sink(self, sink_name: str, unmute_all: bool = True) -> None:
        raise NotImplementedError("audio output switching is not supported on this OS")

    async def set_all_sinks_mute(self, muted: bool) -> None:
        raise NotImplementedError("audio muting is not supported on this OS")


class NullBluetooth(BluetoothBackend):
    async def get_state(self) -> dict[str, Any]:
        return {"available": False, "enabled": False, "blocked": False, "connected_count": 0}

    async def set_enabled(self, enabled: bool) -> dict[str, Any]:
        raise NotImplementedError("Bluetooth control is not supported on this OS")


class NullNotifier(Notifier):
    async def notify(
        self,
        title: str,
        body: str,
        actions: Sequence[tuple[str, str]] | None = None,
        on_action: ActionCallback | None = None,
    ) -> bool:
        return False


class NullHotCorner(HotCorner):
    def install(self, cfg: CornerConfig, disable_legacy: bool = True) -> None:
        logger.info("The hot corner is not supported on this OS")


class NullAutostart(Autostart):
    def enable(self, start_now: bool = True) -> str:
        raise NotImplementedError("autostart is not supported on this OS")

    def disable(self) -> None:
        raise NotImplementedError("autostart is not supported on this OS")

    def is_enabled(self) -> bool:
        return False


class HomePaths(Paths):
    """Fallback: ~/.config/lumitron and ~/.cache/lumitron (the Linux layout)."""

    def __init__(self, home: Path | None = None):
        self._home = home

    @property
    def home(self) -> Path:
        return self._home if self._home is not None else Path.home()

    @property
    def config_dir(self) -> Path:
        return self.home / ".config" / "lumitron"

    @property
    def cache_dir(self) -> Path:
        return self.home / ".cache" / "lumitron"

    @property
    def data_dir(self) -> Path:
        if self._home is None:
            xdg = os.environ.get("XDG_DATA_HOME", "").strip()
            if xdg:
                p = Path(xdg)
                if p.is_absolute():
                    return p / "lumitron"
        return self.home / ".local" / "share" / "lumitron"


class NullLan(LanDiscovery):
    def neighbour_ips(self) -> list[str]:
        return []


class NullLayer(OsLayer):
    name = "unsupported"
    caps = Capabilities()

    def __init__(self) -> None:
        self._paths: Paths = HomePaths()
        self._lan: LanDiscovery = NullLan()

    @property
    def paths(self) -> Paths:
        return self._paths

    @property
    def lan(self) -> LanDiscovery:
        return self._lan

    def autostart(self, unit_source: Path | None = None) -> Autostart:
        return NullAutostart()

    def install_stop_handler(self, loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
        """Portable fallback: plain ``signal.signal`` for SIGINT/SIGTERM (and SIGBREAK where it exists),
        handing over to the loop thread-safely (``loop.add_signal_handler`` is Unix-only)."""

        def _handler(_signum: int, _frame: Any) -> None:
            loop.call_soon_threadsafe(stop)

        for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, _handler)
            except (ValueError, OSError):  # not the main thread / not settable here
                pass

    def power_events(self) -> PowerEvents:
        return NullPowerEvents()

    def lock_monitor(self) -> ScreenLockMonitor:
        return NullLockMonitor()

    def idle_monitor(
        self, timeout_ms: int, on_idle: NoArgHandler, on_resume: NoArgHandler, poll_interval_s: float = 1.0
    ) -> IdleMonitor:
        return NullIdleMonitor()

    def display_state(self) -> DisplayStateEvents:
        return NullDisplayState()

    def keep_awake(self, corner_cfg: CornerConfig) -> KeepAwake:
        return NullKeepAwake()

    def pointer_tracker(self, mouse_cfg: MouseConfig) -> PointerTracker:
        return NullPointerTracker(mouse_cfg)

    async def wait_for_pointer_activity(self, min_travel: int = 12) -> bool:
        return False

    def display_dimmer(self, dim_percent: int = 30) -> DesktopDimmer:
        return NullDimmer(dim_percent)

    def audio(self) -> AudioBackend:
        return NullAudio()

    def bluetooth(self) -> BluetoothBackend:
        return NullBluetooth()

    def notifier(self) -> Notifier:
        return NullNotifier()

    def hot_corner(self) -> HotCorner:
        return NullHotCorner()

    async def activate_window(self, caption: str, pid: int | None = None) -> bool:
        return False

    def system_telemetry(self) -> SystemTelemetry:
        return NullSystemTelemetry()

    def audio_capture(self, sample_rate: int = 16000) -> AudioCapture:
        return NullAudioCapture(sample_rate)


