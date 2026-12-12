"""Corner dimming and screen brightness on Windows: the Magnification API's full-screen colour effect.

KWin dims an output in the compositor; the Windows equivalent is ``MagSetFullscreenColorEffect``, a colour matrix DWM
applies to the whole desktop (taskbar and popups included, the pointer excluded). It is the same mechanism as the
Settings > Accessibility colour filters, needs no driver or monitor support (an LG TV over HDMI has no DDC
brightness), and Windows drops it when this process exits, so a crash never leaves the screen dark.

"Normal brightness" (the HUD slider's right handle) is the same effect at the user's level, kept in
``state_dir/brightness.json`` since Windows has no software brightness of its own to remember it. The parked level
(``dim_percent``) is absolute on the same scale, like the KDE dimmer: parked at 30 % is 30 % whatever normal is.

Every Mag* call runs on one dedicated thread: ``MagInitialize`` / ``MagUninitialize`` must pair on a thread.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
from collections.abc import Callable
from pathlib import Path

from ..base import DesktopDimmer

logger = logging.getLogger(__name__)


def level_for(normal: int, dim_percent: int, dimmed: bool, blacked_out: bool) -> int:
    """Screen level (0-100) to show: black, the parked level (never above normal), or normal."""
    if blacked_out:
        return 0
    if dimmed:
        return min(dim_percent, normal)
    return normal


class MagnifierEffect:
    """Owns the Magnification API on its own thread. ``apply(level)`` scales R, G and B by level / 100."""

    def __init__(self) -> None:
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="lumitron-dimmer")
        self._mag = None
        self._matrix_t = None
        self._ok: bool | None = None
        self.level = 100

    def _init(self) -> bool:
        if self._ok is None:
            import ctypes
            from ctypes import wintypes

            class ColorEffect(ctypes.Structure):
                _fields_ = [("transform", ctypes.c_float * 25)]

            try:
                mag = ctypes.WinDLL("Magnification.dll", use_last_error=True)
                mag.MagInitialize.restype = wintypes.BOOL
                mag.MagUninitialize.restype = wintypes.BOOL
                mag.MagSetFullscreenColorEffect.argtypes = [ctypes.POINTER(ColorEffect)]
                mag.MagSetFullscreenColorEffect.restype = wintypes.BOOL
                self._ok = bool(mag.MagInitialize())
                if not self._ok:
                    logger.warning("Screen dimming is off: MagInitialize failed (error %d)", ctypes.get_last_error())
                self._mag, self._matrix_t = mag, ColorEffect
            except OSError as e:
                logger.warning("Screen dimming is off: %s", e)
                self._ok = False
        return bool(self._ok)

    def _apply(self, level: int) -> bool:
        if not self._init():
            return False
        import ctypes

        f = max(0, min(100, level)) / 100.0
        m = self._matrix_t()
        for i in range(3):
            m.transform[i * 5 + i] = f
        m.transform[18] = 1.0  # alpha
        m.transform[24] = 1.0
        if not self._mag.MagSetFullscreenColorEffect(ctypes.byref(m)):
            logger.warning("Screen dimming failed (error %d)", ctypes.get_last_error())
            return False
        self.level = level
        return True

    def _close(self) -> None:
        if self._ok:
            self._apply(100)
            self._mag.MagUninitialize()
        self._ok = None

    def apply_soon(self, level: int) -> None:
        self._pool.submit(self._apply, level)

    async def apply(self, level: int) -> bool:
        return await asyncio.get_running_loop().run_in_executor(self._pool, self._apply, level)

    def close(self) -> None:
        try:
            self._pool.submit(self._close).result(timeout=2.0)
        except Exception as e:
            logger.debug("Screen dimmer close: %s", e)
        self._pool.shutdown(wait=False)


class Win32Dimmer(DesktopDimmer):
    def __init__(self, dim_percent: int = 30, *, state_file: Path | None = None,
                 effect: Callable[[], MagnifierEffect] = MagnifierEffect) -> None:
        self.dim_percent = max(0, min(100, int(dim_percent)))
        self.is_dimmed = False
        self.blacked_out = False
        self._state_file = state_file
        self._effect = effect()
        self.normal_pct = self._load_normal()
        if self.normal_pct < 100:  # put the saved level back (Windows dropped it when the app last exited)
            self._effect.apply_soon(self.normal_pct)

    # -------------------------------------------------------------- normal brightness, remembered across runs
    def _load_normal(self) -> int:
        try:
            if self._state_file is not None:
                v = json.loads(self._state_file.read_text(encoding="utf-8")).get("normal_brightness")
                return max(5, min(100, int(v)))
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return 100

    def _save_normal(self) -> None:
        if self._state_file is None:
            return
        try:
            self._state_file.parent.mkdir(parents=True, exist_ok=True)
            self._state_file.write_text(json.dumps({"normal_brightness": self.normal_pct}) + "\n", encoding="utf-8")
        except OSError as e:
            logger.warning("Could not save screen brightness: %s", e)

    async def _show(self) -> bool:
        level = level_for(self.normal_pct, self.dim_percent, self.is_dimmed, self.blacked_out)
        return await self._effect.apply(level)

    # -------------------------------------------------------------- DesktopDimmer
    async def get_enabled_outputs(self) -> list[str]:
        return ["desktop"]

    async def get_display_info(self) -> dict[str, object]:
        info = await asyncio.to_thread(primary_display_mode)
        info["brightness_pct"] = self.normal_pct
        return info

    async def dim(self) -> None:
        if self.is_dimmed:
            return
        self.is_dimmed = True
        logger.info("Dimming the screen to %d%% (normal %d%%)", min(self.dim_percent, self.normal_pct), self.normal_pct)
        if not await self._show():
            self.is_dimmed = False

    async def blackout(self) -> None:
        self.blacked_out = True
        self.is_dimmed = True
        await self._show()

    async def restore(self) -> None:
        self.blacked_out = False
        if not self.is_dimmed:
            return
        self.is_dimmed = False
        logger.info("Restoring the screen to %d%%", self.normal_pct)
        await self._show()

    async def set_dim_percent(self, percent: int) -> None:
        self.dim_percent = max(0, min(100, int(percent)))
        if self.is_dimmed:
            await self._show()

    async def set_brightness(self, percent: int) -> None:
        self.normal_pct = max(5, min(100, int(percent)))  # never fully black: the slider must stay visible
        self._save_normal()
        logger.info("Screen brightness set to %d%%", self.normal_pct)
        await self._show()

    def close(self) -> None:
        self._effect.close()


def primary_display_mode() -> dict[str, object]:
    """Resolution and refresh rate of the primary display (EnumDisplaySettingsW), for the HUD's status line."""
    import ctypes
    from ctypes import wintypes

    class DEVMODEW(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD), ("dmDriverExtra", wintypes.WORD),
            ("dmFields", wintypes.DWORD), ("dmPositionX", wintypes.LONG), ("dmPositionY", wintypes.LONG),
            ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
            ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD), ("dmPelsWidth", wintypes.DWORD),
            ("dmPelsHeight", wintypes.DWORD), ("dmDisplayFlags", wintypes.DWORD),
            ("dmDisplayFrequency", wintypes.DWORD), ("dmICMMethod", wintypes.DWORD),
            ("dmICMIntent", wintypes.DWORD), ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD),
        ]

    try:
        dm = DEVMODEW()
        dm.dmSize = ctypes.sizeof(DEVMODEW)
        if not ctypes.windll.user32.EnumDisplaySettingsW(None, -1, ctypes.byref(dm)):  # ENUM_CURRENT_SETTINGS
            return {}
    except OSError:
        return {}
    w, h, hz = int(dm.dmPelsWidth), int(dm.dmPelsHeight), int(dm.dmDisplayFrequency)
    return {
        "resolution": "4K" if (w, h) == (3840, 2160) else f"{w}x{h}",
        "refresh_hz": hz if hz > 1 else None,
    }
