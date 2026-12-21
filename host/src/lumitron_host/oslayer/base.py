"""OS-layer interfaces: everything the daemon and CLI need from the operating system.

No platform imports here (and none of the package's config modules at run time), so this module
imports on every OS. Each platform package (``linux/``, ``windows/``) implements these; ``null.py``
has the "unsupported" versions that the Windows stubs and unknown platforms use.

Conventions
- Callbacks are coroutine functions; adapters schedule them on the asyncio loop that called
  ``OsLayer.start()``. A Windows adapter receives its events on a Win32 thread and must marshal them
  with ``loop.call_soon_threadsafe`` / ``asyncio.run_coroutine_threadsafe``.
- Unsupported features never raise on query: they report ``available: False`` / return ``False``,
  ``[]`` or ``None``. Unsupported *mutations* raise ``NotImplementedError``.
- ``OsLayer.caps`` says what the UI may show.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

if TYPE_CHECKING:
    from ..config import CornerConfig, MouseConfig

BoolHandler = Callable[[bool], Awaitable[None]]
NoArgHandler = Callable[[], Awaitable[None]]
ActionCallback = Callable[[str], Awaitable[None] | None]
DelayKind = Literal["sleep", "shutdown"]
DisplayState = Literal["on", "off", "dimmed"]


class Capabilities(NamedTuple):
    """What this OS layer can do; the UI hides what is False (exposed on the daemon's /status)."""

    power_events: bool = False    # sleep/resume + shutdown notifications
    delay_inhibit: bool = False   # can hold sleep/shutdown back while the panel is told
    screen_lock: bool = False
    idle: bool = False
    display_state: bool = False   # display on/off/dimmed events (Windows Modern Standby)
    keep_awake: bool = False
    pointer: bool = False         # mouse input (mouse scene streaming, pointer-activity wake)
    autostart: bool = False
    audio: bool = False
    bluetooth: bool = False
    desktop_dim: bool = False     # dim / restore the PC's own screens (corner park)
    hot_corner: bool = False
    notifications: bool = False
    window_activate: bool = False  # raise an existing window by caption
    screen_capture: bool = False   # OsLayer.screen_capture() returns an adapter (Linux: screen_worker.py instead)
    telemetry: bool = False        # aggregate system stats (CPU, temp, net, mem) for the `lava` scene
    audio_capture: bool = False    # loopback audio capture (mono PCM) for the `aurora` scene


# --------------------------------------------------------------------------- power / session


class DelayLock(ABC):
    """Holds a sleep or shutdown back while it exists. ``release()`` is idempotent and thread-safe."""

    @abstractmethod
    def release(self) -> None: ...


class PowerEvents(ABC):
    """Sleep/resume and shutdown notifications.

    Contract: ``on_sleep(True)`` / ``on_shutdown(True)`` finish the urgent work (panel to USB budget,
    TV off) before they return, bounded by ``pc.sleep_ack_timeout_s``: on Windows the grace window
    only lasts while the window procedure has not returned, so the adapter blocks on the coroutine
    there. ``on_sleep(False)`` = resumed; ``on_shutdown(False)`` = shutdown cancelled.
    """

    supported: bool = False

    @abstractmethod
    async def start(self, on_sleep: BoolHandler, on_shutdown: BoolHandler) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def acquire_delay(self, kind: DelayKind, why: str) -> DelayLock | None:
        """A lock that holds ``kind`` back until released, or None if this OS has none."""

    @abstractmethod
    async def is_shutting_down(self) -> bool: ...

    async def shutdown_type(self) -> str | None:
        """Type of pending shutdown if known (e.g. 'poweroff', 'reboot', 'halt'), else None."""
        return None


class ScreenLockMonitor(ABC):
    supported: bool = False

    @abstractmethod
    async def start(self, on_change: BoolHandler) -> None:
        """``on_change(True)`` when the session locks, ``False`` when it unlocks."""

    @abstractmethod
    async def stop(self) -> None: ...


class IdleMonitor(ABC):
    """User-idle detection. ``run()`` is the long-running watch; ``stop()`` ends it."""

    supported: bool = False

    @abstractmethod
    async def run(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...


class DisplayStateEvents(ABC):
    """Display on/off/dimmed events. On Windows Modern Standby (S0ix) there is no suspend
    broadcast, so display-off is the sleep cue; wiring that into the daemon is wave D."""

    supported: bool = False

    @abstractmethod
    async def start(self, on_change: Callable[[DisplayState], Awaitable[None]]) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...


class KeepAwake(ABC):
    """Keeps the PC (and its screens) awake while the pointer is parked in the corner."""

    supported: bool = False

    @abstractmethod
    async def inhibit(self, app_name: str = "Lumitron-Corner", reason: str = "Mouse pointer parked in corner") -> None: ...

    @abstractmethod
    async def uninhibit(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


# --------------------------------------------------------------------------- input


class PointerTracker(ABC):
    """Mouse input for the Lumitron ``mouse`` scene (it also owns the UDP sender for now)."""

    enabled: bool = False

    @abstractmethod
    async def start(self) -> None: ...

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def set_enabled(self, enabled: bool) -> dict[str, Any]: ...

    @abstractmethod
    def set_paused(self, paused: bool) -> None: ...

    @abstractmethod
    def get_state(self) -> dict[str, Any]: ...

    def set_scope(self, scope: Any) -> None:
        """Limit streaming to the panels ``scope()`` names (a set of IPs, re-read on every send; an empty set sends
        to none), or ``None`` for LAN auto-discovery. The Lumitron controller scopes the mouse scene to the panel
        it paired with: a bare mouse-scene ``BPONG`` carries no device id, so discovery alone also finds other
        PCs' panels."""


# --------------------------------------------------------------------------- telemetry


@dataclass(frozen=True)
class TelemetrySample:
    """Aggregate host metrics for the Lumitron ``lava`` scene."""

    cpu: float = 0.0             # busy fraction 0..1
    temp_c: float | None = None  # CPU package temperature in C, or None if unavailable
    rx_bytes_per_s: float = 0.0
    tx_bytes_per_s: float = 0.0
    mem: float | None = None     # used RAM fraction 0..1, or None if unavailable


class SystemTelemetry(ABC):
    """Non-blocking sampler of aggregate CPU, temperature, network and memory usage."""

    supported: bool = False

    @abstractmethod
    def sample(self) -> TelemetrySample:
        """Take one aggregate measurement (rate fields use the delta since the previous call)."""

    def reset(self) -> None:
        """Drop any cached delta baseline so the next sample starts fresh."""


# --------------------------------------------------------------------------- audio capture


class AudioCapture(ABC):
    """Blocking loopback audio capture (mono float32 PCM in [-1, 1]) for the ``aurora`` scene.

    Called from the sender's background reader thread. ``read()`` returns an ``array('f')`` of mono
    samples (empty if temporarily no data is ready) or ``None`` when the stream stops / hits EOF.
    """

    supported: bool = False
    sample_rate: int = 16000

    @abstractmethod
    def start(self) -> None:
        """Open the loopback stream (raises OSError/RuntimeError/NotImplementedError on failure)."""

    @abstractmethod
    def read(self, nframes: int = 512) -> Any:
        """Read up to ``nframes`` mono float32 samples (``array('f')``), or ``None`` on EOF/stop."""

    @abstractmethod
    def stop(self) -> None:
        """Stop capturing and release resources (idempotent)."""


# --------------------------------------------------------------------------- desktop


class DesktopDimmer(ABC):
    """Dims / restores the PC's own screens (corner park, OLED blackout)."""

    is_dimmed: bool = False
    blacked_out: bool = False
    normal_pct: int | None = None
    dim_percent: int = 30

    @abstractmethod
    async def get_enabled_outputs(self) -> list[str]: ...

    @abstractmethod
    async def get_display_info(self) -> dict[str, object]: ...

    @abstractmethod
    async def dim(self) -> None: ...

    @abstractmethod
    async def blackout(self) -> None: ...

    @abstractmethod
    async def restore(self) -> None: ...

    @abstractmethod
    async def set_dim_percent(self, percent: int) -> None: ...

    @abstractmethod
    async def set_brightness(self, percent: int) -> None: ...


class AudioBackend(ABC):
    """Output devices (sinks). Pair with ``lumitron_host.audio_sinks.merge_sinks_with_config``."""

    available: bool = False

    @abstractmethod
    async def list_sinks(self) -> tuple[list[dict[str, Any]], str]:
        """(sinks, default sink name); ``([], "")`` when unavailable."""

    @abstractmethod
    async def set_default_sink(self, sink_name: str, unmute_all: bool = True) -> None: ...

    @abstractmethod
    async def set_all_sinks_mute(self, muted: bool) -> None: ...


class BluetoothBackend(ABC):
    @abstractmethod
    async def get_state(self) -> dict[str, Any]:
        """``{"available", "enabled", "blocked", "connected_count"}``."""

    @abstractmethod
    async def set_enabled(self, enabled: bool) -> dict[str, Any]: ...


class Notifier(ABC):
    @abstractmethod
    async def notify(
        self,
        title: str,
        body: str,
        actions: Sequence[tuple[str, str]] | None = None,
        on_action: ActionCallback | None = None,
    ) -> bool:
        """Show a desktop notification. True if this OS has a notification channel.

        ``actions`` is an optional sequence of ``(action_id, label)`` pairs; when the user clicks
        an action, ``on_action(action_id)`` is called (sync or async). Platforms without action
        support ignore ``actions`` and ``on_action``.
        """


class HotCorner(ABC):
    """Tells the daemon when the pointer parks in / leaves the corner (KWin script on Linux)."""

    @abstractmethod
    def install(self, cfg: CornerConfig, disable_legacy: bool = True) -> None:
        """Watch ``cfg.position``. Called again after a position change: it must pick up the new corner."""

    def uninstall(self) -> None:
        """Stop watching (the Settings tab's corner "None"). A later ``install()`` starts again."""


class Autostart(ABC):
    """Start the daemon at login."""

    supported: bool = False

    @abstractmethod
    def enable(self, start_now: bool = True) -> str:
        """Install + enable; returns a one-line description of what was done."""

    @abstractmethod
    def disable(self) -> None: ...

    @abstractmethod
    def is_enabled(self) -> bool: ...


class Paths(ABC):
    """Per-user locations. Linux keeps today's exact paths (~/.config/lumitron, ~/.cache/lumitron)."""

    @property
    @abstractmethod
    def config_dir(self) -> Path: ...

    @property
    @abstractmethod
    def cache_dir(self) -> Path: ...

    @property
    def state_dir(self) -> Path:
        return self.cache_dir

    @property
    def data_dir(self) -> Path:
        return self.state_dir

    @property
    def log_dir(self) -> Path:
        return self.cache_dir


class LanDiscovery(ABC):
    """OS-specific LAN hints. The portable parts (local IPv4, /24 sweep) live in ``lumitron_host.discovery``."""

    @abstractmethod
    def neighbour_ips(self) -> list[str]:
        """IPv4 addresses the OS already knows on the LAN (ARP/neighbour cache); ``[]`` if unknown."""


class ScreenCapture(ABC):
    """Screen-region capture for the screen mirror (Linux keeps its own: xdg-desktop-portal ScreenCast +
    GStreamer in ``screen_worker.py``; Windows: ``oslayer/windows/capture.py``, ``mss``, DPI-aware).

    Excluding our own overlay from the capture is not part of this interface: on Windows
    ``SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)`` only works from the process that owns
    the window, so the overlay process calls it on itself (Linux: a KWin script).
    """

    @abstractmethod
    async def start(self, region: tuple[int, int, int, int]) -> None:
        """Start capturing ``(x, y, w, h)`` in physical (DPI-scaled) pixels."""

    @abstractmethod
    async def frame(self) -> tuple[int, int, bytes] | None:
        """The latest frame as ``(width, height, rgb888 bytes)``, or None if there is none yet."""

    @abstractmethod
    async def stop(self) -> None: ...


# --------------------------------------------------------------------------- facade


class OsLayer(ABC):
    """One per process (``oslayer.current()``). Factories create objects that need config or callbacks."""

    name: str = "unsupported"
    caps: Capabilities = Capabilities()

    @property
    @abstractmethod
    def paths(self) -> Paths: ...

    @property
    @abstractmethod
    def lan(self) -> LanDiscovery: ...

    @abstractmethod
    def autostart(self, unit_source: Path | None = None) -> Autostart:
        """``unit_source``: the packaged service definition (Linux: lumitron.service)."""

    async def start(self) -> None:
        """Acquire shared OS resources (Linux: the D-Bus connections). Call once, from the loop."""

    async def close(self) -> None:
        """Release what ``start()`` acquired."""

    @abstractmethod
    def install_stop_handler(self, loop: asyncio.AbstractEventLoop, stop: Callable[[], None]) -> None:
        """Call ``stop()`` on the loop on SIGTERM / Ctrl+C / logoff."""

    @abstractmethod
    def power_events(self) -> PowerEvents: ...

    @abstractmethod
    def lock_monitor(self) -> ScreenLockMonitor: ...

    @abstractmethod
    def idle_monitor(
        self, timeout_ms: int, on_idle: NoArgHandler, on_resume: NoArgHandler, poll_interval_s: float = 1.0
    ) -> IdleMonitor:
        """``poll_interval_s`` is for polling implementations (Windows); event-driven ones ignore it."""

    @abstractmethod
    def display_state(self) -> DisplayStateEvents: ...

    @abstractmethod
    def keep_awake(self, corner_cfg: CornerConfig) -> KeepAwake: ...

    @abstractmethod
    def pointer_tracker(self, mouse_cfg: MouseConfig) -> PointerTracker: ...

    @abstractmethod
    async def wait_for_pointer_activity(self, min_travel: int = 12) -> bool:
        """Block until the pointer moves / clicks; False at once if no pointer can be read."""

    @abstractmethod
    def display_dimmer(self, dim_percent: int = 30) -> DesktopDimmer: ...

    @abstractmethod
    def audio(self) -> AudioBackend: ...

    @abstractmethod
    def bluetooth(self) -> BluetoothBackend: ...

    @abstractmethod
    def notifier(self) -> Notifier: ...

    @abstractmethod
    def hot_corner(self) -> HotCorner: ...

    @abstractmethod
    async def activate_window(self, caption: str, pid: int | None = None) -> bool:
        """Raise a window by its caption (and owning process, where the OS can tell); False if not found."""

    def screen_capture(self) -> ScreenCapture | None:
        """A screen-region capturer, or None where the screen mirror captures some other way (Linux) or not at all."""
        return None

    @abstractmethod
    def system_telemetry(self) -> SystemTelemetry:
        """Aggregate host telemetry sampler (CPU, temperature, network, RAM)."""

    @abstractmethod
    def audio_capture(self, sample_rate: int = 16000) -> AudioCapture:
        """Loopback audio capturer (mono float32 PCM) for the ``aurora`` scene."""
