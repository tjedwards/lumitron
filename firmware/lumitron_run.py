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
REPORT_S = 30          # MicroPython: print FPS / CPU ms / mA / heap this often (0 = off)
HOLD_STEP_MS = 100     # re-present cadence while holding a still frame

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


async def pace_until(deadline):
    """Wait until ticks_ms() reaches `deadline` without overshooting: the coarse part through
    asyncio (other tasks keep running), the last < 2 ticks with a precise blocking sleep.
    On the ESP32 asyncio.sleep_ms(5) really sleeps 10 ms, which cost ~3 ms per frame."""
    left = ticks_diff(deadline, ticks_ms())
    coarse = left - 2 * ASYNC_TICK_MS
    if coarse > 0:
        await sleep_ms(coarse)
    else:
        await sleep_ms(0)
    left = ticks_diff(deadline, ticks_ms())
    if left > 0:
        if hasattr(time, "sleep_ms"):
            time.sleep_ms(left)
        else:
            time.sleep(left / 1000.0)


def _env(name, default=None):
    if IS_MICROPYTHON or not hasattr(os, "environ"):
        return default
    return os.environ.get(name, default)


class StopRun(Exception):
    """Raised by present() when LUMITRON_FRAMES is reached."""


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
        self._fps_t = self._frame_start
        self._fps_n = 0
        self._rep_t = self._frame_start
        self._cpu = [0, 0, 0]  # sum us, frames, max us (scene work, excluding write/sleep)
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
        out.present(raw)
        self.frame_no += 1
        if self._on_first_frame is not None:
            cb = self._on_first_frame
            self._on_first_frame = None
            cb()
        self._virt_ms += self.frame_ms
        self._stats(cpu_us)
        if self.max_frames and self.frame_no >= self.max_frames:
            raise StopRun()

        if self.virtual_clock or not pace:
            await sleep_ms(0)
        else:
            ov_ms = out.overlay_frame_ms()
            step_ms = ov_ms if (ov_ms is not None and ov_ms < self.frame_ms) else self.frame_ms
            await pace_until(ticks_add(self._frame_start, step_ms))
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
            # the hold's sleep is not scene work: restart the pacing / CPU clocks
            self._frame_start = ticks_ms()
            self._cpu_t0 = ticks_us()

    def _stats(self, cpu_us):
        c = self._cpu
        c[0] += cpu_us
        c[1] += 1
        if cpu_us > c[2]:
            c[2] = cpu_us
        now = ticks_ms()
        self._fps_n += 1
        dt = ticks_diff(now, self._fps_t)
        if dt >= 1000:
            self.fps = self._fps_n * 1000.0 / dt
            self._fps_t = now
            self._fps_n = 0
        if REPORT_S and IS_MICROPYTHON and ticks_diff(now, self._rep_t) >= REPORT_S * 1000:
            out = self.out
            print(
                "[%s] %.1f FPS | scene ms %.1f avg %.1f max | ~%d mA (%s, acl %.2f, trips %d) | %s | heap %d"
                % (self.title, self.fps, c[0] / 1000.0 / max(1, c[1]), c[2] / 1000.0,
                   int(out.est_ma), out.power.rail, out.acl, out.acl_trips, out.kernel, gc.mem_free())
            )
            self._rep_t = now
            self._cpu = [0, 0, 0]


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
