"""DDC/CI backend skeleton (interface only; implemented in wave D).

Design (roadmap section 0, "Displays"):

- All bus traffic for one monitor goes through ONE `DDCWorker` thread. DDC/CI is slow (tens of ms per transaction,
  some monitors need extra settle time after a set) and blocking, so it must never run on the asyncio loop.
- Writes are debounced per VCP code: while a set for a code is pending, a newer set replaces its value (last write
  wins) and every superseded caller's future resolves together with the write that finally goes out. A get for a
  code with a pending set flushes that set first, so readers never see a stale value.
- Pacing and retries come from the matched profile's `[ddc]` table (`DDCTiming`).
- `submit_get` / `submit_set` capture `asyncio.get_running_loop()` per call and resolve through
  `loop.call_soon_threadsafe`; nothing binds to a loop at construction (`create_display` runs synchronously).
- `stop()` fails queued futures, then closes the transport ON the worker thread (i2c fds on Linux;
  `DestroyPhysicalMonitor` handles on Windows have thread affinity).
- Linux + KDE: PowerDevil already drives DDC brightness through libddcutil (`org.kde.ScreenBrightness`, see
  `kde.py`). Two writers on one i2c bus corrupt transactions, so on KDE the brightness path should go through
  PowerDevil (or not touch a bus PowerDevil owns). "Don't fight KDE PowerDevil over i2c."
- Monitor selection is explicit (`[display] monitor`); identification uses EDID (`EDIDInfo`): Linux via DRM/sysfs,
  Windows via `QueryDisplayConfig` / WMI. `monitorcontrol` is the likely transport on both.
- Ship brightness-only first; VCP 0xD6 standby is deferred.
"""

from __future__ import annotations

from typing import Any, Protocol

from .base import Capability, DisplayBase
from .profile import DisplayProfile, EDIDInfo

WAVE_D = "DDC/CI is planned for wave D (roadmap section 7)"


class VCPTransport(Protocol):
    """Blocking access to one monitor's VCP codes. Called only from its `DDCWorker` thread."""

    def get_vcp(self, code: int) -> tuple[int, int]:
        """Return (current, maximum)."""
        ...

    def set_vcp(self, code: int, value: int) -> None: ...

    def close(self) -> None: ...


class DDCWorker:
    """One thread per monitor that serialises, paces and debounces VCP traffic (see module docstring)."""

    def __init__(self, transport: VCPTransport, profile: DisplayProfile) -> None:
        raise NotImplementedError(WAVE_D)

    def start(self) -> None:
        raise NotImplementedError(WAVE_D)

    def stop(self, timeout_s: float = 2.0) -> None:
        raise NotImplementedError(WAVE_D)

    async def submit_get(self, code: int) -> tuple[int, int]:
        raise NotImplementedError(WAVE_D)

    async def submit_set(self, code: int, value: int) -> None:
        raise NotImplementedError(WAVE_D)


def enumerate_monitors() -> list[EDIDInfo]:
    """Monitors that answer DDC/CI, with their EDID identity."""
    raise NotImplementedError(WAVE_D)


class DDCCIDisplay(DisplayBase):
    """Generic DDC/CI monitor driven through a `DDCWorker`; capabilities come from the matched profile.

    Not registered in the backend registry until wave D.
    """

    name = "ddcci"

    def __init__(self, monitor: EDIDInfo, profile: DisplayProfile, **_ignored: Any) -> None:
        raise NotImplementedError(WAVE_D)

    capabilities: frozenset[Capability] = frozenset()
