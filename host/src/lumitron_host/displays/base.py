"""The `Display` protocol: what the PC companion can ask of the screen it drives.

A backend declares `capabilities`; callers check `has()` before calling, and the UI hides what is missing.
Every method is a coroutine that is safe to await from the daemon's asyncio loop: backends that block (DDC/CI over
i2c) hop to their own worker thread instead of blocking the loop.

Capability split (roadmap section 0, "Displays"):

- `panel_blank`: blank the pixels while the video link (HDMI/DP) stays up, so the desktop doesn't re-layout.
- `standby`: real power-down (webOS turnOff, later DDC/CI VCP 0xD6).
- `wake_wol`: wake from standby over the network (Wake-on-LAN).
- `brightness`: read/set backlight or OLED light, 0-100.
- `input_read` / `input_switch`: report the active input / switch to another one.
- `volume`: speaker volume and mute.
- `notify`: on-screen toast (webOS). Not in the roadmap list; added so the alert path goes through the interface.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, ClassVar, Protocol, TypedDict, runtime_checkable


class Capability(StrEnum):
    PANEL_BLANK = "panel_blank"
    STANDBY = "standby"
    WAKE_WOL = "wake_wol"
    BRIGHTNESS = "brightness"
    INPUT_READ = "input_read"
    INPUT_SWITCH = "input_switch"
    VOLUME = "volume"
    NOTIFY = "notify"


class DisplayUnsupported(NotImplementedError):
    """Raised when a backend is asked for a capability it doesn't declare."""


class VolumeState(TypedDict, total=False):
    volume: int | None
    muted: bool | None
    soundOutput: str | None
    raw: dict[str, Any]


# Methods each capability needs; a backend that declares the capability must override them all.
CAPABILITY_METHODS: dict[Capability, tuple[str, ...]] = {
    Capability.PANEL_BLANK: ("panel_off", "panel_on"),
    Capability.STANDBY: ("standby",),
    Capability.WAKE_WOL: ("wake",),
    Capability.BRIGHTNESS: ("get_brightness", "set_brightness"),
    Capability.INPUT_READ: ("get_input",),
    Capability.INPUT_SWITCH: ("switch_input",),
    Capability.VOLUME: ("get_volume", "set_volume", "set_mute"),
    Capability.NOTIFY: ("notify",),
}


@runtime_checkable
class Display(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def has(self, cap: Capability) -> bool: ...

    async def panel_off(self, timeout_s: float = 3.0) -> None: ...

    async def panel_on(self, timeout_s: float = 3.0) -> None: ...

    async def standby(self, timeout_s: float = 1.5) -> None: ...

    async def wake(self, *, switch_input: bool = True, max_wait_s: float = 20.0) -> bool: ...

    async def get_brightness(self) -> int | None: ...

    async def set_brightness(self, pct: int) -> None: ...

    async def get_input(self, timeout_s: float = 2.0) -> str: ...

    async def switch_input(self, input_id: str, timeout_s: float = 3.0) -> None: ...

    async def get_volume(self, timeout_s: float = 3.0) -> VolumeState: ...

    async def set_volume(self, level: int, timeout_s: float = 2.0) -> None: ...

    async def set_mute(self, muted: bool, timeout_s: float = 2.0) -> None: ...

    async def notify(self, message: str, timeout_s: float = 3.0) -> None: ...

    async def close(self) -> None: ...


class DisplayBase:
    """Default implementation: no capabilities, every operation raises `DisplayUnsupported`.

    Backends override `name`, `capabilities` (class or instance attribute) and the methods behind each declared
    capability (see `CAPABILITY_METHODS`).
    """

    name: ClassVar[str] = "base"
    capabilities: frozenset[Capability] = frozenset()

    def has(self, cap: Capability) -> bool:
        return cap in self.capabilities

    def _unsupported(self, what: str) -> DisplayUnsupported:
        return DisplayUnsupported(f"display backend {self.name!r} does not support {what}")

    async def panel_off(self, timeout_s: float = 3.0) -> None:
        raise self._unsupported(Capability.PANEL_BLANK)

    async def panel_on(self, timeout_s: float = 3.0) -> None:
        raise self._unsupported(Capability.PANEL_BLANK)

    async def standby(self, timeout_s: float = 1.5) -> None:
        raise self._unsupported(Capability.STANDBY)

    async def wake(self, *, switch_input: bool = True, max_wait_s: float = 20.0) -> bool:
        raise self._unsupported(Capability.WAKE_WOL)

    async def get_brightness(self) -> int | None:
        raise self._unsupported(Capability.BRIGHTNESS)

    async def set_brightness(self, pct: int) -> None:
        raise self._unsupported(Capability.BRIGHTNESS)

    async def get_input(self, timeout_s: float = 2.0) -> str:
        raise self._unsupported(Capability.INPUT_READ)

    async def switch_input(self, input_id: str, timeout_s: float = 3.0) -> None:
        raise self._unsupported(Capability.INPUT_SWITCH)

    async def get_volume(self, timeout_s: float = 3.0) -> VolumeState:
        raise self._unsupported(Capability.VOLUME)

    async def set_volume(self, level: int, timeout_s: float = 2.0) -> None:
        raise self._unsupported(Capability.VOLUME)

    async def set_mute(self, muted: bool, timeout_s: float = 2.0) -> None:
        raise self._unsupported(Capability.VOLUME)

    async def notify(self, message: str, timeout_s: float = 3.0) -> None:
        raise self._unsupported(Capability.NOTIFY)

    async def close(self) -> None:
        return None


def missing_methods(display_cls: type, caps: frozenset[Capability] | set[Capability]) -> list[str]:
    """Methods a backend class declares (via `caps`) but still inherits from `DisplayBase`."""
    missing: list[str] = []
    for cap in caps:
        for meth in CAPABILITY_METHODS[cap]:
            if getattr(display_cls, meth) is getattr(DisplayBase, meth):
                missing.append(f"{cap}:{meth}")
    return sorted(missing)
