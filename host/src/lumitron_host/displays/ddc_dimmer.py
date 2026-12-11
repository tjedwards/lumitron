"""`DesktopDimmer` over a display's own brightness (DDC/CI), with the OS dimmer as the fallback.

The daemon installs this only for backends that set `drives_desktop_brightness` and declare `Capability.BRIGHTNESS`
(see `wrap_dimmer`). The LG webOS path and every install without DDC brightness keep the OS dimmer unchanged.

- `dim()` remembers the monitor's level as `normal_pct` and sets the parked level (`dim_percent`, absolute 0-100).
- `restore()` re-reads the monitor first: if it no longer shows the level we parked at, someone else (OSD buttons,
  another DDC tool, PowerDevil) changed it while parked, so we adopt their value instead of overwriting it.
- `blackout()` (true-black OLED) and anything DDC can't do go to the fallback (software dimming / KWin).
- A DDC failure while dimming falls back to the software dimmer for that park, so the corner still dims.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from ..oslayer.base import DesktopDimmer
from .base import Capability, Display

logger = logging.getLogger("lumitron_host.displays.ddcci")


def _serialized(fn):
    """Daemon call sites fire dim/restore/preview from concurrent tasks (HUD drags every 60 ms, /park + /unpark):
    one transition at a time, or a half-finished park clobbers normal_pct or outlives a restore (D2-diff #1)."""

    @functools.wraps(fn)
    async def wrapper(self, *a, **kw):
        async with self._lock:
            return await fn(self, *a, **kw)

    return wrapper


class DisplayBrightnessDimmer(DesktopDimmer):
    supported = True  # /status `capabilities.desktop_dim` (Windows' OS dimmer alone has none)

    def __init__(self, display: Display, fallback: DesktopDimmer) -> None:
        self.display = display
        self.fallback = fallback
        self.dim_percent = fallback.dim_percent
        self.is_dimmed = False
        self.blacked_out = False
        self.normal_pct: int | None = None
        # What the monitor read back after we parked it (not what we asked for: monitors clamp to a floor and
        # quantise to their own VCP range). None = not parked via DDC.
        self._parked_pct: int | None = None
        self._via_fallback = False
        self._lock = asyncio.Lock()

    async def _read(self) -> int | None:
        try:
            return await self.display.get_brightness()
        except Exception as e:
            logger.warning("DDC brightness read failed: %s", e)
            return None

    async def get_enabled_outputs(self) -> list[str]:
        """The daemon calls this to learn `normal_pct` before the first park; answer it from DDC."""
        outputs = await self.fallback.get_enabled_outputs()
        if self.normal_pct is None and self._parked_pct is None:
            self.normal_pct = await self._read()
        return outputs

    async def get_display_info(self) -> dict[str, object]:
        """No bus traffic: the HUD polls /status every few seconds."""
        info = dict(await self.fallback.get_display_info())
        info["brightness_pct"] = self.normal_pct
        info["brightness_via"] = self.display.name
        describe = getattr(self.display, "describe", None)
        if callable(describe):
            info["monitor"] = describe()
        return info

    async def _park(self) -> bool:
        """Remember the current level (unless already known from a park) and set the parked one."""
        entering = self._parked_pct is None
        if entering:
            current = await self._read()
            if current is None:
                return False
            self.normal_pct = current
        try:
            await self.display.set_brightness(self.dim_percent)
        except Exception as e:
            if entering:
                logger.warning("DDC dim failed (%s); using software dimming", e)
            else:
                logger.warning("DDC dim update failed (%s); staying in DDC mode", e)
            return False
        if entering:
            back = await self._read()
            self._parked_pct = self.dim_percent if back is None else back
        else:
            self._parked_pct = self.dim_percent
        return True

    async def _software_dim(self) -> None:
        self.fallback.dim_percent = self.dim_percent
        await self.fallback.dim()
        self._via_fallback = self.fallback.is_dimmed
        self.is_dimmed = self.fallback.is_dimmed

    @_serialized
    async def dim(self) -> None:
        if self.is_dimmed:
            return
        if await self._park():
            self._via_fallback = False
            self.is_dimmed = True
        else:
            await self._software_dim()

    @_serialized
    async def blackout(self) -> None:
        self.blacked_out = True
        self.is_dimmed = True
        await self.fallback.blackout()

    @_serialized
    async def restore(self) -> None:
        await self._restore()

    @_serialized
    async def restore_at(self, percent: int) -> None:
        """Leave the dim straight at a new normal level (HUD slider while dimmed): one write, no flash of the old level."""
        await self._restore(max(0, min(100, int(percent))))

    async def _restore(self, target: int | None = None) -> None:
        self.blacked_out = False
        if self._via_fallback or self.fallback.blacked_out or self.fallback.is_dimmed:
            await self.fallback.restore()
            self._via_fallback = False
        parked, self._parked_pct = self._parked_pct, None
        if target is not None:
            self.normal_pct = target
            try:
                await self.display.set_brightness(target)
            except Exception as e:
                logger.warning("DDC restore failed: %s", e)
        elif parked is not None:
            now = await self._read()
            if now is not None and abs(now - parked) > 1:
                logger.info("DDC brightness changed to %d%% while parked (we left %d%%); keeping it", now, parked)
                self.normal_pct = now
            elif self.normal_pct is not None:
                # Also when the read failed: better a best-effort write than leaving the user dimmed.
                try:
                    await self.display.set_brightness(self.normal_pct)
                except Exception as e:
                    logger.warning("DDC restore failed: %s", e)
        self.is_dimmed = False

    @_serialized
    async def set_dim_percent(self, percent: int) -> None:
        """Live HUD preview: the daemon may set `is_dimmed = True` itself and then call this, without dim()."""
        self.dim_percent = max(0, min(100, int(percent)))
        if self._via_fallback or self.blacked_out:
            await self.fallback.set_dim_percent(self.dim_percent)
            return
        if not self.is_dimmed:
            return
        already_parked = self._parked_pct is not None
        if not await self._park():
            if already_parked:
                return
            await self._software_dim()

    @_serialized
    async def set_brightness(self, percent: int) -> None:
        """Normal (unparked) level; while parked it only takes effect on restore()."""
        pct = max(0, min(100, int(percent)))
        if self._parked_pct is None and not self.blacked_out:
            await self.display.set_brightness(pct)
        self.normal_pct = pct


def wrap_dimmer(display: Display, fallback: DesktopDimmer) -> DesktopDimmer:
    """The dimmer the daemon should use with `display`."""
    if getattr(display, "drives_desktop_brightness", False) and display.has(Capability.BRIGHTNESS):
        logger.info("Desktop brightness via %s (software dimming stays the fallback)", display.name)
        return DisplayBrightnessDimmer(display, fallback)
    return fallback


__all__: list[Any] = ["DisplayBrightnessDimmer", "wrap_dimmer"]
