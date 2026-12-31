"""
lumitron_run.py -- Async scene runtime: the `ctx` every scene renders through,
plus a standalone runner so each demo still launches on its own.

A scene is an async function:

    async def run(ctx):
        ...setup...
        while True:
            ...render sRGB bytes into ctx.fb (row-major, (y * cols + x) * 3)...
            await ctx.present()          # flush + overlays + ACL + write + pacing
        # long pauses: `await ctx.hold(ms)` keeps presenting while it waits

and its module ends with:

    if __name__ == "__main__":
        lumitron_run.standalone(run, "TITLE", brightness=0.2, frame_ms=25)

The coordinator (Phase 1) runs the same `run(ctx)` as an asyncio task and
switches scenes with task.cancel(): CancelledError lands at the next await,
so `finally:` blocks in scenes still run.

Time: scenes read `ctx.now_ms()` instead of time.ticks_ms(). In test mode
(LUMITRON_SEED set) it is a virtual clock (frame_no * frame_ms), which
makes renders deterministic for hashing.

Environment (desktop):
  LUMITRON_PROFILE=21x32   panel profile (see devices.py)
  LUMITRON_HEADLESS=1      no terminal output
  LUMITRON_FRAMES=N        stop after N frames and print a hash of the output
  LUMITRON_SEED=N          seed random + use the virtual clock
  LUMITRON_RAIL=usb        preview the USB power budget
"""

from array import array
import gc
import os
import random
import sys
import time

import devices
from lumitron_out import Output
from lumitron_power import Power

try:
    import asyncio
except ImportError:  # very old MicroPython
    import uasyncio as asyncio

try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

CPU_HZ = 240000000     # ESP32-S3 rated clock; firmware boots at 160 MHz
REPORT_S = 30          # MicroPython: print FPS / frame stutter / CPU / mA / heap this often (0 = off)
HOLD_STEP_MS = 100     # re-present cadence while holding a still frame
HIST_BUCKETS = 64      # 2 ms per bucket up to 126 ms; bucket 63 = >= 126 ms
OVERRUN_SLACK_MS = 3   # ft_ms > step_ms + 3 counts as a pacing overrun
HITCH_MS = 60          # ft_ms >= 60 counts as a visible stutter / GC pause

# --- tick helpers (MicroPython names, CPython fallbacks) --------------------------
if hasattr(time, "ticks_ms"):
    ticks_ms = time.ticks_ms
    ticks_us = time.ticks_us
    ticks_diff = time.ticks_diff
    ticks_add = time.ticks_add
else:
    _T0 = time.time()

    def ticks_ms():
        return int((time.time() - _T0) * 1000)

    def ticks_us():
        return int((time.time() - _T0) * 1000000)

    def ticks_diff(a, b):
        return a - b

    def ticks_add(a, b):
        return a + b

if hasattr(asyncio, "sleep_ms"):
    sleep_ms = asyncio.sleep_ms
else:
    def sleep_ms(ms):
        return asyncio.sleep(ms / 1000.0)


ASYNC_TICK_MS = 10 if IS_MICROPYTHON else 1   # asyncio sleeps wake on this granularity (ESP32: 10 ms)
_PACE_MARGIN_MS = ASYNC_TICK_MS + 2           # max blocking tail (< 12 ms on ESP32, < 3 ms on desktop)

_IO_QUEUE = None
if IS_MICROPYTHON:
    try:
        from asyncio import core as _ac
        _IO_QUEUE = getattr(_ac, "_io_queue", None)
    except Exception:
        pass


def _mp_read(sock):
    yield _IO_QUEUE.queue_read(sock)


async def wait_readable(sock, timeout_ms=None):
    """Yield until `sock` is readable or `timeout_ms` elapses. Returns True if readable, False on timeout/fallback."""
    if timeout_ms is not None and timeout_ms <= 0:
        await sleep_ms(0)
        return False
    if _IO_QUEUE is not None:
        try:
            if timeout_ms is None:
                await _mp_read(sock)
            else:
                await asyncio.wait_for_ms(_mp_read(sock), int(timeout_ms))
            return True
        except asyncio.TimeoutError:
            return False
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
    else:
        try:
            fd = sock.fileno()
            if fd < 0:
                raise OSError("closed")
            loop = asyncio.get_running_loop()
            fut = loop.create_future()

            def _on_read():
                if not fut.done():
                    fut.set_result(True)

            loop.add_reader(fd, _on_read)
            try:
                if timeout_ms is None:
                    await fut
                else:
                    await asyncio.wait_for(fut, timeout_ms / 1000.0)
                return True
            except asyncio.TimeoutError:
                return False
            finally:
                try:
                    loop.remove_reader(fd)
                except Exception:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
    await sleep_ms(10 if timeout_ms is None else min(25, max(0, int(timeout_ms))))
    return False


async def wait_event(ev, timeout_ms):
    """Wait up to `timeout_ms` for asyncio.Event `ev` to fire, clearing it if set."""
    if timeout_ms <= 0:
        await sleep_ms(0)
        if ev.is_set():
            ev.clear()
            return True
        return False
    if ev.is_set():
        ev.clear()
        await sleep_ms(0)
        return True
    try:
        if hasattr(asyncio, "wait_for_ms"):
            await asyncio.wait_for_ms(ev.wait(), int(timeout_ms))
        else:
            await asyncio.wait_for(ev.wait(), timeout_ms / 1000.0)
        ev.clear()
        return True
    except asyncio.TimeoutError:
        return False


async def pace_until_us(deadline_us):
    """Wait until ticks_us() reaches `deadline_us` without overshooting: the coarse part through
    asyncio (other tasks keep running), the last < 1 tick + 2 ms with a precise blocking sleep."""
    left_us = ticks_diff(deadline_us, ticks_us())
    coarse = (left_us // 1000) - _PACE_MARGIN_MS
    if coarse > 0:
        await sleep_ms(coarse)
    else:
        await sleep_ms(0)
    left_us = ticks_diff(deadline_us, ticks_us())
    if left_us > 0:
        if hasattr(time, "sleep_us"):
            time.sleep_us(left_us)
        else:
            time.sleep(left_us / 1000000.0)


async def pace_until(deadline):
    """Wait until ticks_ms() reaches `deadline` without overshooting (ms wrapper around pace_until_us)."""
    left_ms = ticks_diff(deadline, ticks_ms())
    await pace_until_us(ticks_add(ticks_us(), left_ms * 1000))


def _env(name, default=None):
    if IS_MICROPYTHON or not hasattr(os, "environ"):
        return default
    return os.environ.get(name, default)


class StopRun(Exception):
    """Raised by present() when LUMITRON_FRAMES is reached."""


class FrameStats:
    """Zero-per-frame-allocation frame-time, scene CPU, output, and stutter tracker."""

    def __init__(self):
        self.cpu = [0, 0, 0]       # [sum_us, frames, max_us] (scene work, excluding write/sleep)
        self.out = [0, 0, 0]       # [sum_us, frames, max_us] (out.present: flush + overlays + ACL + write)
        self.hist = array("H", [0] * HIST_BUCKETS)
        self.ft_n = 0
        self.max_ft_ms = 0
        self.overruns = 0
        self.hitches = 0
        self.last_ms = None

    def record(self, cpu_us, out_us, now_ms, step_ms=0):
        if cpu_us < 0:
            cpu_us = 0
        if out_us < 0:
            out_us = 0
        c = self.cpu
        c[0] += cpu_us
        c[1] += 1
        if cpu_us > c[2]:
            c[2] = cpu_us
        o = self.out
        o[0] += out_us
        o[1] += 1
        if out_us > o[2]:
            o[2] = out_us
        if step_ms > 0:
            prev = self.last_ms
            self.last_ms = now_ms
            if prev is not None:
                ft = ticks_diff(now_ms, prev)
                if ft < 0:
                    ft = 0
                b = ft >> 1
                if b >= HIST_BUCKETS:
                    b = HIST_BUCKETS - 1
                h = self.hist
                if h[b] < 65535:
                    h[b] += 1
                self.ft_n += 1
                if ft > self.max_ft_ms:
                    self.max_ft_ms = ft
                if ft > step_ms + OVERRUN_SLACK_MS:
                    self.overruns += 1
                if ft >= HITCH_MS:
                    self.hitches += 1
        else:
            self.last_ms = None

    def pct_ms(self, pct):
        n = self.ft_n
        if not n:
            return 0
        need = (n * pct + 99) // 100
        acc = 0
        last = 0
        h = self.hist
        for i in range(HIST_BUCKETS):
            v = h[i]
            if v:
                last = i
                acc += v
                if acc >= need:
                    return i << 1
        return last << 1

    def reset(self):
        c = self.cpu
        c[0] = 0
        c[1] = 0
        c[2] = 0
        o = self.out
        o[0] = 0
        o[1] = 0
        o[2] = 0
        h = self.hist
        for i in range(HIST_BUCKETS):
            h[i] = 0
        self.ft_n = 0
        self.max_ft_ms = 0
        self.overruns = 0
        self.hitches = 0

    def snapshot(self, fps=0.0):
        c = self.cpu
        o = self.out
        cn = c[1] if c[1] else 1
        on = o[1] if o[1] else 1
        return {
            "n": self.ft_n,
            "fps": fps,
            "p50_ms": self.pct_ms(50),
            "p95_ms": self.pct_ms(95),
            "max_ms": self.max_ft_ms,
            "overruns": self.overruns,
            "hitches": self.hitches,
            "scene_avg_ms": c[0] / 1000.0 / cn,
            "scene_max_ms": c[2] / 1000.0,
            "out_avg_ms": o[0] / 1000.0 / on,
            "out_max_ms": o[2] / 1000.0,
        }


class Ctx:
    def __init__(self, cfg, out, np, title, frame_ms, params=None, idx_flat=None):
        self.cfg = cfg
        self.out = out
        self.np = np
        self.title = title
        self.cols = cfg["cols"]
        self.rows = cfg["rows"]
        self.n = self.cols * self.rows
        self.fb = out.fb
        self.idx_flat = idx_flat or devices.build_index_table(cfg)
        self.params = params or {}
        self.frame_ms = frame_ms
        self.frame_no = 0
        self._on_first_frame = None
        self.coordinated = False      # True under lumitron_coord (it owns WiFi/NTP, fades, power)
        self.virtual_clock = False
        self._virt_ms = 0
        self.max_frames = 0
        self.status_text = ""
        self.fps = 0.0
        self._frame_start = ticks_ms()
        self._deadline_us = None
        self._fps_t = self._frame_start
        self._fps_n = 0
        self._rep_t = self._frame_start
        self._perf = FrameStats()
        self._cpu = self._perf.cpu  # sum us, frames, max us (scene work, excluding write/sleep)
        self._cpu_t0 = ticks_us()

    # --- time -------------------------------------------------------------------
    def now_ms(self):
        if self.virtual_clock:
            return self._virt_ms
        return ticks_ms()

    # --- scene-facing knobs ---------------------------------------------------------
    def set_brightness(self, b):
        if self.coordinated and "brightness" not in self.params:
            return
        self.out.brightness = b

    def set_exposure(self, e):
        self.out.exposure = e

    def set_gamma(self, g):
        """LUT curve: 2.2 (default) for sRGB palettes; 1.0 reproduces legacy linear scaling."""
        self.out.gamma = g

    def param(self, name, default=None):
        return self.params.get(name, default)

    def status(self, text):
        """Desktop status line (ignored on the board)."""
        self.status_text = text

    @property
    def lut(self):
        """Current sRGB -> PWM LUT, for scenes writing np.buf directly (present(raw=True))."""
        return self.out.update_lut()

    # --- frame presentation --------------------------------------------------------
    def needs_refresh(self):
        """For event-driven scenes: True when the coordinator's fade/dim or an overlay needs
        a re-present even though the scene's own content did not change."""
        return self.out.needs_refresh()

    async def present(self, raw=False, pace=True):
        """Show the frame. pace=False (event-driven scenes) skips frame pacing and only yields."""
        cpu_us = ticks_diff(ticks_us(), self._cpu_t0)
        out = self.out
        if not IS_MICROPYTHON and hasattr(self.np, "set_status"):
            # Terminal shows the scene's nominal peak as white, so dimming/ACL look dimmer
            peak = out.brightness * out.rel * out.exposure
            self.np.display_peak = 255.0 * (peak if peak < 0.98 else 0.98)
            self.np.set_status(
                "%s | %4.1f FPS | ~%4d mA (%s, acl %.2f) | %s"
                % (self.status_text, self.fps, int(out.est_ma), out.power.rail, out.acl, out.kernel)
            )
        t_out = ticks_us()
        out.present(raw)
        out_us = ticks_diff(ticks_us(), t_out)
        self.frame_no += 1
        if self._on_first_frame is not None:
            cb = self._on_first_frame
            self._on_first_frame = None
            cb()
        self._virt_ms += self.frame_ms
        paced = (not self.virtual_clock) and pace
        ov_ms = out.overlay_frame_ms() if paced else None
        step_ms = ov_ms if (ov_ms is not None and ov_ms < self.frame_ms) else self.frame_ms
        self._stats(cpu_us, out_us, step_ms if paced else 0)
        if self.max_frames and self.frame_no >= self.max_frames:
            raise StopRun()

        if not paced:
            self._deadline_us = None
            await sleep_ms(0)
        else:
            step_us = step_ms * 1000
            now_us = ticks_us()
            dl = self._deadline_us
            dl = ticks_add(self._cpu_t0, step_us) if dl is None else ticks_add(dl, step_us)
            if ticks_diff(now_us, dl) > step_us:
                dl = now_us
            self._deadline_us = dl
            await pace_until_us(dl)
        self._frame_start = ticks_ms()
        self._cpu_t0 = ticks_us()

    async def idle_sleep(self, ms):
        """Sleep while idle (event-driven scenes): not counted as scene CPU work or a frame hitch."""
        await sleep_ms(ms)
        self._perf.last_ms = None
        self._deadline_us = None
        self._frame_start = ticks_ms()
        self._cpu_t0 = ticks_us()

    async def hold(self, ms, raw=False):
        """Keep showing the current frame for `ms` (overlays and fades keep ticking).
        Pass raw=True if the scene writes np.buf directly."""
        if self.virtual_clock:
            end = self.now_ms() + ms
            saved = self.frame_ms
            self.frame_ms = HOLD_STEP_MS
            try:
                while self.now_ms() < end:
                    await self.present(raw)
            finally:
                self.frame_ms = saved
            return
        end = ticks_add(ticks_ms(), ms)
        while True:
            left = ticks_diff(end, ticks_ms())
            if left <= 0:
                break
            await self.present(raw)
            left = ticks_diff(end, ticks_ms())
            ov_ms = self.out.overlay_frame_ms()
            cadence = ov_ms if (ov_ms is not None and ov_ms < HOLD_STEP_MS) else HOLD_STEP_MS
            step_ms = ov_ms if (ov_ms is not None and ov_ms < self.frame_ms) else self.frame_ms
            extra = (cadence if left > cadence else left) - step_ms
            if extra > 0:
                await sleep_ms(extra)
                self._perf.last_ms = None
                self._deadline_us = None
            # the hold's sleep is not scene work: restart the pacing / CPU clocks
            self._frame_start = ticks_ms()
            self._cpu_t0 = ticks_us()

    def perf_snapshot(self):
        return self._perf.snapshot(self.fps)

    def _stats(self, cpu_us, out_us=0, step_ms=0):
        now = ticks_ms()
        p = self._perf
        p.record(cpu_us, out_us, now, step_ms)
        self._fps_n += 1
        dt = ticks_diff(now, self._fps_t)
        if dt >= 1000:
            self.fps = self._fps_n * 1000.0 / dt
            self._fps_t = now
            self._fps_n = 0
        if REPORT_S and IS_MICROPYTHON and ticks_diff(now, self._rep_t) >= REPORT_S * 1000:
            out = self.out
            c = p.cpu
            o = p.out
            cn = c[1] if c[1] else 1
            on = o[1] if o[1] else 1
            print(
                "[%s] %.1f FPS | frame ms %d/%d/%d (over %d, >=60ms %d) | scene %.1f/%.1f | out %.1f/%.1f | ~%d mA (%s, acl %.2f, trips %d) | %s | heap %d"
                % (self.title, self.fps, p.pct_ms(50), p.pct_ms(95), p.max_ft_ms,
                   p.overruns, p.hitches,
                   c[0] / 1000.0 / cn, c[2] / 1000.0,
                   o[0] / 1000.0 / on, o[2] / 1000.0,
                   int(out.est_ma), out.power.rail, out.acl, out.acl_trips, out.kernel, gc.mem_free())
            )
            self._rep_t = now
            p.reset()


# =============================================================================
# Hardware / context construction
# =============================================================================
_NP = None  # one NeoPixel per process (shared by every scene the coordinator runs)


def set_cpu_freq(hz=CPU_HZ):
    if IS_MICROPYTHON and hz:
        try:
            if machine.freq() != hz:
                machine.freq(hz)
        except Exception as e:
            print("[lumitron_run] machine.freq(%d) failed: %s" % (hz, e))


def get_np(cfg, title):
    global _NP
    if _NP is None:
        if IS_MICROPYTHON:
            _NP = neopixel.NeoPixel(machine.Pin(cfg["pin"], machine.Pin.OUT), cfg["num_leds"])
        else:
            import lumitron_mock
            _NP = lumitron_mock.MockNeoPixel(None, cfg["num_leds"], cfg=cfg, title=title)
    elif hasattr(_NP, "title"):
        _NP.title = title
    return _NP


def make_ctx(title, brightness=0.30, frame_ms=40, params=None, cfg=None, power=None, lift=True):
    cfg = cfg or devices.get_device_config()
    np = get_np(cfg, title)
    power = power or Power(cfg)
    out = Output(cfg, devices.build_index_table(cfg), np, power, brightness=brightness, lift=lift)
    ctx = Ctx(cfg, out, np, title, frame_ms, params)
    seed = _env("LUMITRON_SEED")
    if seed is not None:
        random.seed(int(seed))
        ctx.virtual_clock = True
    frames = _env("LUMITRON_FRAMES")
    if frames:
        ctx.max_frames = int(frames)
    clock = _env("LUMITRON_CLOCK")  # desktop preview of the clock overlay: "1" or JSON settings
    if clock:
        import json
        import ov_clock
        if ov_clock.supported(cfg):
            settings = json.loads(clock) if clock.strip().startswith("{") else {}
            out.overlays.append(ov_clock.ClockOverlay(cfg, settings))
    return ctx


def frame_hash(buf):
    """Order-sensitive 32-bit hash of an output buffer (same on MicroPython and CPython)."""
    h = 2166136261
    for v in buf:
        h = ((h ^ v) * 16777619) & 0xFFFFFFFF
    return h


def standalone(run, title, brightness=0.30, frame_ms=40, params=None, lift=True):
    """Run one scene on its own (what `python demo_x.py` / main.py does)."""
    set_cpu_freq()
    ctx = make_ctx(title, brightness, frame_ms, params, lift=lift)
    out = ctx.out
    print(
        "Starting %s (%s: %dx%d, %d LEDs) | %s flush | rail %s, LED budget %d mA | CPU %s MHz"
        % (title, ctx.cfg["profile"], ctx.cols, ctx.rows, ctx.cfg["num_leds"], out.kernel,
           out.power.rail, out.power.led_budget_ma(),
           (machine.freq() // 1000000) if IS_MICROPYTHON else "-")
    )
    try:
        asyncio.run(run(ctx))
    except StopRun:
        print("[lumitron_run] %d frames, output hash %08x, est %d mA, acl %.3f"
              % (ctx.frame_no, frame_hash(out.nb), int(out.est_ma), out.acl))
    except KeyboardInterrupt:
        print("\n%s stopped." % title)
    finally:
        out.blank()
        if hasattr(ctx.np, "close"):
            ctx.np.close()
        if not IS_MICROPYTHON:
            sys.stdout.flush()
