"""Windows screen-mirror worker: ``MirrorCore`` (``lumitron_host/screen_worker.py``) over GDI grabs (``mss``).

Same process boundary and JSON-lines protocol as the Linux worker, so ``screen.py`` drives both alike. Started as
``python -m lumitron_host.oslayer.windows.screen_worker`` or, in the frozen app, ``Lumitron.exe --screen-worker``.

The frame is the primary monitor in physical pixels (the process is per-monitor DPI aware), the space the selector
overlay reports its box in. A whole-monitor GDI grab costs ~70 ms at 4K, so each tick grabs only the box's
neighbourhood (plus the art-grid detection window in the pixel-art modes); ``frame_origin`` says where that piece
sits. A grab identical to the last one is not a new frame, so a still screen costs a grab and a compare per tick.

The loop is a plain ``select`` on the UDP socket with timers; stdin is read on a thread (pipes are not selectable
on Windows).
"""

from __future__ import annotations

import os
import queue
import select
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

from ... import screen_worker as sw

Grab = Callable[[int, int, int, int], bytes]     # (left, top, width, height) -> BGRA bytes, top row first

GRAB_MARGIN = 2              # px around the sampled box
PIXEL_MARGIN = 70            # pixel-art modes: snapping moves the box up to one art pixel (<= 64 px)


def _mss_open() -> tuple[Any, tuple[int, int, int, int], Grab]:
    """(mss instance, primary monitor (left, top, width, height), grab)."""
    import mss

    sct = (mss.MSS if hasattr(mss, "MSS") else mss.mss)()
    mons = sct.monitors[1:] or sct.monitors
    mon = next((m for m in mons if m.get("is_primary")), mons[0])

    def grab(left: int, top: int, width: int, height: int) -> bytes:
        return bytes(sct.grab({"left": left, "top": top, "width": width, "height": height}).bgra)

    return sct, (int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])), grab


class WinScreenWorker(sw.MirrorCore):
    def __init__(self, port: int, target: str, fps: int, send_localhost: bool,
                 neighbour_ips: Callable[[], list[str]] | None = None,
                 opener: Callable[[], tuple[Any, tuple[int, int, int, int], Grab]] | None = None):
        if neighbour_ips is None:
            from .adapters import Win32Lan

            neighbour_ips = Win32Lan().neighbour_ips
        super().__init__(port, target, fps, send_localhost, neighbour_ips=neighbour_ips)
        self._opener = opener or _mss_open
        self._sct: Any = None
        self._grab: Grab | None = None
        self.monitor: tuple[int, int, int, int] | None = None
        self._last_grab: tuple[tuple[int, int, int, int], bytes] | None = None
        self._running = True
        self._sweep_step: Callable[[], bool] | None = None
        self._next_sweep = 0.0
        self.commands: queue.Queue[bytes | None] = queue.Queue()

    # ------------------------------------------------------------------ capture
    def capture_start(self) -> None:
        if self.capture_state == "started":
            sw.emit("capture", state="started", width=self._fw(), height=self._fh())
            return
        self._geometry_reported = False
        try:
            self._sct, self.monitor, self._grab = self._opener()
        except Exception as e:  # noqa: BLE001 - no desktop (service session), GDI failure
            self._capture_failed(f"screen capture: {e}")
            return
        left, top, w, h = self.monitor
        self.stream_size = self.stream_pos = None   # the overlay reports physical px of this monitor
        self.capture_state = "started"
        sw.emit("capture", state="frame", width=w, height=h, format="BGRA")
        sw.emit("capture", state="started", size=[w, h], position=[left, top], source_type="monitor")
        sw.log(f"capturing the primary monitor {w}x{h} at {left},{top} (GDI, box neighbourhood only)")

    def _teardown_capture(self) -> None:
        sct, self._sct, self._grab = self._sct, None, None
        if sct is not None:
            try:
                sct.close()
            except Exception:  # noqa: BLE001
                pass
        self.capture_state = "stopped"
        self.frame = None
        self.frame_origin = (0, 0)
        self._last_grab = None

    def _fw(self) -> int:
        return 0 if self.monitor is None else self.monitor[2]

    def _fh(self) -> int:
        return 0 if self.monitor is None else self.monitor[3]

    def _needed_region(self) -> tuple[int, int, int, int] | None:
        """The part of the monitor the next render reads (stream px), clamped; None if nothing to render."""
        sizes = {(p.cols, p.rows) for p in self.peers.values() if p.alive}
        if self.rect is None or not sizes or self.monitor is None:
            return None
        fw, fh = self._fw(), self._fh()
        x, y, w, h, sw_, sh_ = self.rect[:6]
        sx = fw / sw_ if sw_ > 0 else 1.0       # MirrorCore._render_outputs' mapping without a stream size
        sy = fh / sh_ if sh_ > 0 else 1.0
        x, y, w, h = x * sx, y * sy, w * sx, h * sy
        pixel = self.sampler in sw.PIXEL_SAMPLERS
        margin = PIXEL_MARGIN if pixel else GRAB_MARGIN
        boxes = []
        for cols, rows in sizes:
            cx, cy, cw, ch = sw.cover_rect(x, y, w, h, cols, rows)
            boxes.append((cx - margin, cy - margin, cx + cw + margin, cy + ch + margin))
        if pixel:  # the grid detection window (MirrorCore._update_grid)
            side_w = min(fw, max(sw.GRID_WINDOW, min(sw.GRID_WINDOW_MAX, w * 1.25)))
            side_h = min(fh, max(sw.GRID_WINDOW, min(sw.GRID_WINDOW_MAX, h * 1.25)))
            wx = max(0, min(fw - side_w, x + w / 2 - side_w / 2))
            wy = max(0, min(fh - side_h, y + h / 2 - side_h / 2))
            boxes.append((wx, wy, wx + side_w, wy + side_h))
        x0 = max(0, int(np.floor(min(b[0] for b in boxes))))
        y0 = max(0, int(np.floor(min(b[1] for b in boxes))))
        x1 = min(fw, int(np.ceil(max(b[2] for b in boxes))))
        y1 = min(fh, int(np.ceil(max(b[3] for b in boxes))))
        if x1 <= x0 or y1 <= y0:
            return None
        return x0, y0, x1 - x0, y1 - y0

    def _pull_frame(self, force: bool = False) -> bool:
        if self._grab is None or not (force or self.mode in ("preview", "stream", "still")):
            return False
        region = self._needed_region()
        if region is None:
            return False
        rx, ry, rw, rh = region
        left, top = self.monitor[0], self.monitor[1]
        try:
            raw = self._grab(left + rx, top + ry, rw, rh)
        except Exception as e:  # noqa: BLE001 - the secure desktop (locked, UAC) cannot be grabbed
            if self._last_grab is not None:
                sw.log(f"grab failed: {e}")
                self._last_grab = None
            return False
        if self._last_grab == (region, raw):
            return False                         # nothing on screen changed
        self._last_grab = (region, raw)
        self.frame = np.frombuffer(raw, dtype=np.uint8, count=rw * rh * 4).reshape(rh, rw, 4)
        self.frame_origin = (rx, ry)
        self.frame_rgb_idx = (2, 1, 0)
        self.frame_ts = time.monotonic()
        self.frame_gen += 1
        return True

    def _set_mode(self, mode: str) -> None:
        if mode == "still":
            self._pull_frame(force=True)         # freeze what is on screen now, not what the last tick saw
        super()._set_mode(mode)

    # ------------------------------------------------------------------ loop
    def _stop_loop(self) -> None:
        self._running = False

    def _schedule_sweep(self, step: Callable[[], bool]) -> None:
        self._sweep_step = step
        self._next_sweep = time.monotonic()

    def start_stdin_reader(self, stream: Any) -> threading.Thread:
        def _read() -> None:
            try:
                for line in iter(stream.readline, b""):
                    self.commands.put(line)
            except (OSError, ValueError):
                pass
            self.commands.put(None)              # EOF: the daemon is gone

        t = threading.Thread(target=_read, name="screen-worker-stdin", daemon=True)
        t.start()
        return t

    def step(self, now: float, next_tick: float, next_house: float) -> tuple[float, float]:
        """One loop iteration's work after the wait: commands, sweep, tick, housekeeping."""
        while True:
            try:
                line = self.commands.get_nowait()
            except queue.Empty:
                break
            if line is None:
                self.quit()
                return next_tick, next_house
            self._on_command_line(line)
        if self._sweep_step is not None and now >= self._next_sweep:
            if self._sweep_step():
                self._next_sweep = now + 0.015
            else:
                self._sweep_step = None
        if now >= next_tick:
            self._tick()
            next_tick = max(next_tick + 1.0 / self.fps, now)
        if now >= next_house:
            self._housekeeping()
            next_house = now + 0.25
        return next_tick, next_house

    def run(self) -> None:
        self._probe(force=True)
        now = time.monotonic()
        next_tick, next_house = now, now
        while self._running:
            now = time.monotonic()
            wake = min(next_tick, next_house, self._next_sweep if self._sweep_step else next_tick)
            try:
                ready, _, _ = select.select([self.sock], [], [], max(0.0, wake - now))
            except OSError:
                ready = []
            if ready:
                self._on_udp()
            next_tick, next_house = self.step(time.monotonic(), next_tick, next_house)


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Lumitron screen-mirror worker (Windows)")
    ap.add_argument("--port", type=int, default=5006)
    ap.add_argument("--target", default="auto")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--no-localhost", action="store_true")
    ap.add_argument("--token", default="")      # Linux portal restore token; unused here
    args = ap.parse_args(argv)

    # A windowed (no console) parent still hands us pipes, but sys.std* may be None there
    if sys.stdout is None:
        sys.stdout = open(1, "w", encoding="utf-8", buffering=1, closefd=False)
    stdin = sys.stdin.buffer if sys.stdin is not None else open(0, "rb", closefd=False)

    from .adapters import set_dpi_aware

    try:
        set_dpi_aware()                          # physical px, like the overlay and capture adapter
    except OSError:
        pass
    w = WinScreenWorker(args.port, args.target, args.fps, not args.no_localhost)
    w.start_stdin_reader(stdin)
    sw.emit("ready", pid=os.getpid())
    try:
        w.run()
    except KeyboardInterrupt:
        pass
    finally:
        w.capture_stop()
        try:
            sys.stdout.flush()
        except (OSError, ValueError):
            pass
    # Exit hard: the stdin reader thread is blocked in a read, and interpreter shutdown would wait on its lock
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
