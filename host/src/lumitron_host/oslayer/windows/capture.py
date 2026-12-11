"""Screen-region capture on Windows with ``mss`` (GDI BitBlt; pure ctypes), DPI-aware.

The process is made per-monitor DPI aware (v2) first, so ``(x, y, w, h)`` are physical pixels on the virtual
desktop, the same space the selector overlay reports. Excluding our own overlay from the capture is done by the
overlay process itself (``SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`` in ``ui/pyside_host.py``).

``mss`` instances hold per-thread GDI handles, so every grab runs on one dedicated worker thread that owns the
instance.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from collections.abc import Callable
from typing import Any

from ..base import ScreenCapture

logger = logging.getLogger("lumitron_host.oslayer.windows")


def bgra_to_rgb(raw: bytes | bytearray | memoryview, width: int, height: int) -> bytes:
    """mss' BGRA rows -> packed RGB888."""
    src = bytes(raw)
    n = width * height
    if len(src) < n * 4:
        raise ValueError("short frame")
    out = bytearray(n * 3)
    out[0::3] = src[2:n * 4:4]
    out[1::3] = src[1:n * 4:4]
    out[2::3] = src[0:n * 4:4]
    return bytes(out)


class Win32ScreenCapture(ScreenCapture):
    def __init__(self, mss_factory: Callable[[], Any] | None = None, dpi_aware: Callable[[], bool] | None = None):
        self._mss_factory = mss_factory
        self._dpi_aware = dpi_aware
        self._pool: concurrent.futures.ThreadPoolExecutor | None = None
        self._sct: Any = None
        self.region: tuple[int, int, int, int] | None = None

    def _open(self) -> None:  # worker thread
        if self._dpi_aware is not None:
            self._dpi_aware()
        else:
            from .adapters import set_dpi_aware

            set_dpi_aware()
        if self._mss_factory is not None:
            self._sct = self._mss_factory()
        else:
            import mss

            # mss >= 10.2 names the class MSS (mss.mss is deprecated); older releases only have mss.mss
            self._sct = (mss.MSS if hasattr(mss, "MSS") else mss.mss)()

    def _grab(self) -> tuple[int, int, bytes] | None:  # worker thread
        if self._sct is None or self.region is None:
            return None
        x, y, w, h = self.region
        shot = self._sct.grab({"left": x, "top": y, "width": w, "height": h})  # x, y may be < 0 (left monitors)
        rgb = getattr(shot, "rgb", None)
        if rgb is None:
            rgb = bgra_to_rgb(shot.bgra, int(shot.width), int(shot.height))
        return int(shot.width), int(shot.height), bytes(rgb)

    def _close(self) -> None:  # worker thread
        sct, self._sct = self._sct, None
        if sct is not None:
            try:
                sct.close()
            except Exception:  # noqa: BLE001
                pass

    async def start(self, region: tuple[int, int, int, int]) -> None:
        x, y, w, h = (int(v) for v in region)
        if w <= 0 or h <= 0:
            raise ValueError("capture region must have a positive size")
        self.region = (x, y, w, h)
        if self._pool is None:
            pool = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="lumitron-capture")
            try:
                await asyncio.wrap_future(pool.submit(self._open))
            except BaseException:
                pool.shutdown(wait=False)
                raise
            self._pool = pool

    async def frame(self) -> tuple[int, int, bytes] | None:
        if self._pool is None:
            return None
        try:
            return await asyncio.wrap_future(self._pool.submit(self._grab))
        except Exception as e:  # noqa: BLE001 - e.g. the secure desktop while locked
            logger.debug("Screen grab failed: %s", e)
            return None

    async def stop(self) -> None:
        pool, self._pool = self._pool, None
        if pool is None:
            return
        try:
            await asyncio.wrap_future(pool.submit(self._close))
        finally:
            pool.shutdown(wait=False)
