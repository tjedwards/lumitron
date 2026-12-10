"""
Lumitron -- Shared Side-Scrolling Parallax Scene Engine
lumitron_parallax.py: used by demo_forests.py and demo_desert.py (upload once, like devices.py)

A scene = sky backdrop + N parallax layers + overlays (sun/moon, shafts, particles).
  - Sky: two-color gradient or multi-stop bands; optional screen-fixed sun/moon
    with glow baked per column and an HDR core (only where still visible).
  - Layer: infinite strip of lazily generated, cached columns. Objects are
    rasterized once at spawn by builder functions (BUILDERS registry) into
    per-column opaque runs; ground profiles: "sine", "ridge", "dune" (slope-lit).
  - Sub-pixel scrolling: SUBSTEPS-1 in-between columns per column are cached too
    (interior blends baked, in BLEND_GAMMA space); partially covered silhouette edges
    are packed per column and composited live over the true background, with the
    blend gamma chosen per pixel by polarity (BLEND_GAMMA_DARK / BLEND_GAMMA_LIGHT).
  - Output: gamma/black-point LUT per frame (crossfades folded into two LUTs),
    HDR highlights written above the LUT peak, automatic current limiter
    enforced before np.write. Pure Python bytecode (no viper/native).

Demos register builders (P.BUILDERS / P.Z_DEFAULT), define THEMES and call
run(themes, title, fixed_theme, env_var).
"""

import gc
import math
import os
import random
import sys
import time

try:
    from array import array
except ImportError:  # pragma: no cover
    from uarray import array

# =============================================================================
# Matrix & Hardware Configuration (Loaded via devices.py)
# =============================================================================
import devices

CFG = devices.get_device_config()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

ROWS = NUM_ROWS
COLS = NUM_COLS
CB = ROWS * 3                    # Bytes per frame column (column-major RGB)
FB_BYTES = COLS * CB
SX = COLS / 21.0                 # Horizontal size scale vs. 21x32 reference
SY = ROWS / 32.0                 # Vertical size scale vs. 21x32 reference

BRIGHTNESS = 0.30                # Peak brightness for source white (255) after the LED curve
FRAME_DELAY_MS = 40              # ~25 FPS (np.write of 693 LEDs alone is ~21 ms)

# LED tone curve: palettes are authored in sRGB, but WS2812 PWM is linear light.
# Mapping sRGB values linearly to PWM lifts darks/midtones (washed out). The LUT
# applies out = peak * ((v - BLACK_POINT) / (255 - BLACK_POINT)) ** LED_GAMMA.
LED_GAMMA = 2.2                  # 2.2 = match screen; lower (1.8) = brighter shadows
BLACK_POINT = 8                  # Source levels <= this are fully off (deep blacks)
SHADOW_LIFT_MIN = 24             # Channels >= this never round down to an off LED (keeps dark detail)

# HDR highlights: a few tiny sources (firefly cores) are written straight into np.buf
# after the LUT pass, above the normal white peak (255 * BRIGHTNESS).
HDR_PEAK = 230                   # PWM level an HDR core's brightest channel can reach (0-255)
HDR_BUDGET_MA = 400              # Max extra current HDR cores may add (also capped by the ACL budget)
HDR_STAR = 60                    # PWM peak for the brightest twinkling stars
BIRD_FLAP = 0.35                 # Birds flap while a slow sine is above this (~40% of the time)
HDR_EYES = 70                    # PWM peak for glowing eyes in the dark

# Sub-pixel scrolling: each layer also caches SUBSTEPS-1 in-between columns
# (neighbors blended in linear light; silhouette edges ordered-dithered), so a
# layer moves in 1/SUBSTEPS-pixel steps instead of whole-pixel jumps. Per-frame
# cost is unchanged (still slice copies); the blends happen once per column.
SUBSTEPS = 4                     # 1 = off (whole-pixel steps), 2 = half-pixel, 4 = quarter-pixel
# Space the sub-pixel blends mix in, as s = (v / 255) ** gamma: 1.0 = mix sRGB values,
# 2.2 = mix linear light. Measured on the panel (test_subpixel.py photos + videos):
#   dark features over lighter backgrounds hold contrast and pulse least at 1.0
#   (2.2: half-step dark lines drop to ~45% strength and pulse 33%);
#   light features over darker backgrounds: pulsing 19% at 1.0, 18% at 1.3, 15% at 1.6
#   (= the measurement noise floor), 12% at 2.2, but 2.2 blooms ~32% wider (1.6: +6%).
# So silhouette edges pick their gamma by polarity against what is really behind them.
BLEND_GAMMA_DARK = 1.0           # edge pixel darker than its background
BLEND_GAMMA_LIGHT = 1.6          # edge pixel lighter than its background
BLEND_GAMMA = 1.25               # interior texture blends (no single polarity)
# Hue guard for near-black pixels. The LUT's shadow lift (any channel >= SHADOW_LIFT_MIN gets at
# least 1 PWM step) is per channel, so a dark brown like (46, 26, 26) lit as (1, 1, 1) = grey-purple
# next to (36, 20, 22) lit as (1, 0, 0) = red, and sub-pixel blends between them flickered red /
# magenta. At cache time, a dark pixel's *weak* channels (< HUE_GUARD_RATIO x its strongest) that
# would only light up because of the lift are pushed just below the lift threshold.
HUE_GUARD_RATIO = 0.6

# =============================================================================
# Walk / Scene Tuning
# =============================================================================
WALK_SPEED = 1.0                 # Global scroll multiplier (1.0 = near layer ~3.6 px/s)
WALK_SWAY = 0.18                 # +/- fraction of gentle speed breathing
WALK_SWAY_PERIOD_S = 37.0
if hasattr(os, "environ"):
    try:
        WALK_SPEED = float(os.environ.get("LUMITRON_WALK", WALK_SPEED))
    except ValueError:
        pass
SCENE_DURATION_S = 75.0          # Seconds per theme before crossfading
CROSSFADE_S = 4.0                # Crossfade length between themes
REPORT_S = 30.0                  # On MicroPython: print FPS / per-frame CPU ms / heap this often (0 = off)
PREWARM_COLS = 5                 # Next-scene columns built per frame while prewarming
PREWARM_S = 4.0                  # Pre-generate next scene's columns (+ in-betweens) over this long
TITLE = "PARALLAX"               # Terminal simulator header (set by run())

# =============================================================================
# Power Budget (Molex +5V rail)
# =============================================================================
MAX_CURRENT_MA = 2500
LED_CHANNEL_MAX_MA = 20.0
LED_QUIESCENT_MA = 0.6

if hasattr(os, "environ"):
    _env_ma = os.environ.get("LUMITRON_MAX_MA")
    if _env_ma is not None:
        try:
            MAX_CURRENT_MA = max(500, int(_env_ma))
        except ValueError:
            pass

ACTIVE_BUDGET_MA = max(200.0, MAX_CURRENT_MA - NUM_LEDS * LED_QUIESCENT_MA)
MA_PER_LEVEL = LED_CHANNEL_MAX_MA / 255.0

# =============================================================================
# Dual Runtime: MicroPython Hardware vs Desktop ANSI Terminal Simulator
# =============================================================================
try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


# One NeoPixel per process, shared with the async runtime / coordinator (lumitron_run);
# on desktop it is the shared terminal simulator (lumitron_mock, GRB .buf like the board).
import lumitron_out  # noqa: E402
import lumitron_run  # noqa: E402

np = lumitron_run.get_np(CFG, TITLE)
if hasattr(np, "display_peak"):
    np.display_peak = 255.0 * BRIGHTNESS

NP_BUF = np.buf
R_OFF = np.ORDER[0]
G_OFF = np.ORDER[1]
B_OFF = np.ORDER[2]

# Byte offset into np.buf for each column-major frame pixel p = x * ROWS + y
IDX_BUF = array("H", [IDX_FLAT[y * COLS + x] * 3 for x in range(COLS) for y in range(ROWS)])


def sleep_ms(ms):
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def ticks_ms():
    if IS_MICROPYTHON:
        return time.ticks_ms()
    return int(time.time() * 1000.0)


def ticks_us():
    if IS_MICROPYTHON:
        return time.ticks_us()
    return int(time.time() * 1000000.0)


def ticks_diff(t1, t0):
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    return t1 - t0


def clear_strip():
    for i in range(len(NP_BUF)):
        NP_BUF[i] = 0
    np.write()


# =============================================================================
# Output Kernel: column-major RGB frame(s) -> brightness LUT(s) -> np.buf
# Out = lut_a[frame_a] + lut_b[frame_b] (crossfade is folded into the two LUTs).
# Pure Python bytecode (avoids ESP32-S3 Xtensa native/viper emitter crashes).
# =============================================================================
def _flush_py(par, bufs):
    ro = par[1]
    go = par[2]
    bo = par[3]
    blending = par[4]
    fa = bufs[0]
    la = bufs[2]
    idxb = bufs[4]
    nb = bufs[5]
    total = 0
    s = 0
    if blending:
        fb = bufs[1]
        lb = bufs[3]
        if ro == 1 and go == 0 and bo == 2:
            for o in idxb:
                r = la[fa[s]] + lb[fb[s]]
                g = la[fa[s + 1]] + lb[fb[s + 1]]
                b = la[fa[s + 2]] + lb[fb[s + 2]]
                nb[o] = g
                nb[o + 1] = r
                nb[o + 2] = b
                total += r + g + b
                s += 3
        else:
            for o in idxb:
                r = la[fa[s]] + lb[fb[s]]
                g = la[fa[s + 1]] + lb[fb[s + 1]]
                b = la[fa[s + 2]] + lb[fb[s + 2]]
                nb[o + ro] = r
                nb[o + go] = g
                nb[o + bo] = b
                total += r + g + b
                s += 3
    else:
        if ro == 1 and go == 0 and bo == 2:
            for o in idxb:
                r = la[fa[s]]
                g = la[fa[s + 1]]
                b = la[fa[s + 2]]
                nb[o] = g
                nb[o + 1] = r
                nb[o + 2] = b
                total += r + g + b
                s += 3
        else:
            for o in idxb:
                r = la[fa[s]]
                g = la[fa[s + 1]]
                b = la[fa[s + 2]]
                nb[o + ro] = r
                nb[o + go] = g
                nb[o + bo] = b
                total += r + g + b
                s += 3
    return total


def _build_flush():
    """Viper version of _flush_py (packed params + buffer tuple, self-tested against the
    Python kernel at import; falls back to Python on any failure)."""
    if not IS_MICROPYTHON:
        return _flush_py, "python"
    try:
        import micropython

        @micropython.viper
        def _flush_viper(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            n = int(par[0])
            ro = int(par[1])
            go = int(par[2])
            bo = int(par[3])
            blending = int(par[4])
            fa = ptr8(bufs[0])  # noqa: F821
            fb = ptr8(bufs[1])  # noqa: F821
            la = ptr8(bufs[2])  # noqa: F821
            lb = ptr8(bufs[3])  # noqa: F821
            idxb = ptr16(bufs[4])  # noqa: F821
            nb = ptr8(bufs[5])  # noqa: F821
            total = 0
            s = 0
            p = 0
            while p < n:
                o = int(idxb[p])
                r = int(la[int(fa[s])])
                g = int(la[int(fa[s + 1])])
                b = int(la[int(fa[s + 2])])
                if blending != 0:
                    r += int(lb[int(fb[s])])
                    g += int(lb[int(fb[s + 1])])
                    b += int(lb[int(fb[s + 2])])
                nb[o + ro] = r
                nb[o + go] = g
                nb[o + bo] = b
                total += r + g + b
                s += 3
                p += 1
            return total

        n = 5
        t_fa = bytearray([(i * 37 + 11) & 255 for i in range(n * 3)])
        t_fb = bytearray([(i * 53 + 7) & 255 for i in range(n * 3)])
        t_la = bytearray([(v * 3) // 7 for v in range(256)])
        t_lb = bytearray([(v * 2) // 5 for v in range(256)])
        t_idx = array("H", [12, 0, 6, 3, 9])
        for blend in (0, 1):
            t_par = array("i", [n, 1, 0, 2, blend])
            nb_v = bytearray(n * 3)
            nb_p = bytearray(n * 3)
            tv = _flush_viper(t_par, (t_fa, t_fb, t_la, t_lb, t_idx, nb_v))
            tp = _flush_py(t_par, (t_fa, t_fb, t_la, t_lb, t_idx, nb_p))
            if tv != tp or nb_v != nb_p:
                raise ValueError("self-test mismatch")
        return _flush_viper, "viper"
    except Exception as e:
        print("[lumitron_parallax] viper flush unavailable (%s); using Python" % e)
        return _flush_py, "python"


FLUSH, KERNEL_NAME = _build_flush()


def apply_hdr(srcs, headroom_ma, ro, go, bo):
    """Raise HDR core pixels in np.buf above the LUT peak (max with what's there).

    srcs: list of (hdr_list, weight). Returns the extra output levels added.
    Scaled down as a group if they'd exceed HDR_BUDGET_MA or the remaining headroom.
    """
    want = 0
    for lst, w in srcs:
        for _, r, g, b in lst:
            want += (r + g + b) * w
    if want <= 0:
        return 0
    cap = min(HDR_BUDGET_MA, headroom_ma) / MA_PER_LEVEL
    if cap <= 0:
        return 0
    k = 1.0 if want <= cap else cap / want
    nb = NP_BUF
    idxb = IDX_BUF
    added = 0
    for lst, w in srcs:
        kw = k * w
        for p, r, g, b in lst:
            o = idxb[p]
            for off, v in ((ro, r), (go, g), (bo, b)):
                v = int(v * kw)
                old = nb[o + off]
                if v > old:
                    nb[o + off] = v if v < 255 else 255
                    added += (v if v < 255 else 255) - old
    return added


def make_lut(lut, scale, lift):
    """Fill a 256-entry sRGB -> linear PWM LUT in place (gamma + black point).
    Shared with lumitron_out: cached pow curve (cheap rebuilds during fades), and the shadow
    lift switches off at very low peaks so coordinator fades reach true black."""
    lumitron_out.make_lut(lut, scale, lift, LED_GAMMA)


# =============================================================================
# Color & Random Helpers
# =============================================================================
def lerp(c1, c2, t):
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t + 0.5),
        int(c1[1] + (c2[1] - c1[1]) * t + 0.5),
        int(c1[2] + (c2[2] - c1[2]) * t + 0.5),
    )


def sz(v, s):
    """Scale a reference (21x32) size to the active panel, minimum 1."""
    r = int(v * s + 0.5)
    return r if r > 1 else 1


def rint(rng, s=1.0):
    """Random int within a (lo, hi) reference range, scaled."""
    return random.randint(sz(rng[0], s), sz(rng[1], s))


def chance(p):
    return random.random() < p


# Blend-space tables: sRGB byte -> 10-bit blend space (FWD) and back (INV), per gamma
_BT = {}


def blend_tables(g):
    """(FWD, INV) for gamma g, or (None, None) for g == 1.0 (plain integer lerp)."""
    if g == 1.0:
        return None, None
    t = _BT.get(g)
    if t is None:
        fwd = array("H", [int(1023 * (v / 255.0) ** g + 0.5) for v in range(256)])
        inv = bytearray(1024)
        for i in range(1024):
            inv[i] = int(255 * (i / 1023.0) ** (1.0 / g) + 0.5)
        t = (fwd, inv)
        _BT[g] = t
    return t


def lift_zone_hi(scale):
    """First sRGB level that lights a channel by itself (without the shadow lift) at LUT scale."""
    peak = 255.0 * scale
    inv = 1.0 / (255 - BLACK_POINT)
    for v in range(BLACK_POINT + 1, 256):
        if int(peak * ((v - BLACK_POINT) * inv) ** LED_GAMMA + 0.5) >= 1:
            return v
    return 256


def hue_guard(data, hi):
    """In place on a column-major RGB bytearray: stop the per-channel shadow lift from lighting
    weak channels of dark pixels (which shifts dark reds/browns toward grey/purple)."""
    lo = SHADOW_LIFT_MIN
    if hi <= lo:
        return data
    ratio = HUE_GUARD_RATIO
    for o in range(0, len(data), 3):
        r = data[o]
        g = data[o + 1]
        b = data[o + 2]
        if not (lo <= r < hi or lo <= g < hi or lo <= b < hi):
            continue
        m = r if r > g else g
        if b > m:
            m = b
        lim = m * ratio
        if lo <= r < hi and r < lim:
            data[o] = lo - 1
        if lo <= g < hi and g < lim:
            data[o + 1] = lo - 1
        if lo <= b < hi and b < lim:
            data[o + 2] = lo - 1
    return data


def _luma(r, g, b):
    return (2 * r + 5 * g + b) >> 3


# =============================================================================
# Edge compositing kernel (the hottest per-frame loop: ~30-40 calls per frame)
# par  = [base, n_bytes, w, guard_hi, guard_lo, dark_linear, light_linear]
# bufs = (fb, buf, fwd_dark, inv_dark, fwd_light, inv_light)  (dummies when linear)
# The hue guard is inlined with the exact integer form of `x < m * 0.6` (5x < 3m).
# =============================================================================
def _blend_edges_py(par, bufs):
    base = par[0]
    n = par[1]
    w = par[2]
    ghi = par[3]
    lo = par[4]
    dlin = par[5]
    llin = par[6]
    fb, buf, fd, idd, fl, il = bufs
    u = 256 - w
    j = 0
    while j < n:
        i = base + buf[j]
        r0 = fb[i]
        g0 = fb[i + 1]
        b0 = fb[i + 2]
        if buf[j + 4] > (2 * r0 + 5 * g0 + b0) >> 3:
            lin = llin
            f = fl
            iv = il
        else:
            lin = dlin
            f = fd
            iv = idd
        if lin:
            r = r0 + (((buf[j + 1] - r0) * w) >> 8)
            g = g0 + (((buf[j + 2] - g0) * w) >> 8)
            b = b0 + (((buf[j + 3] - b0) * w) >> 8)
        else:
            r = iv[(f[r0] * u + f[buf[j + 1]] * w) >> 8]
            g = iv[(f[g0] * u + f[buf[j + 2]] * w) >> 8]
            b = iv[(f[b0] * u + f[buf[j + 3]] * w) >> 8]
        if ghi > lo and ((lo <= r < ghi) or (lo <= g < ghi) or (lo <= b < ghi)):
            m = r if r > g else g      # keep dark hues on blended edges
            if b > m:
                m = b
            m3 = 3 * m
            if lo <= r < ghi and 5 * r < m3:
                r = lo - 1
            if lo <= g < ghi and 5 * g < m3:
                g = lo - 1
            if lo <= b < ghi and 5 * b < m3:
                b = lo - 1
        fb[i] = r
        fb[i + 1] = g
        fb[i + 2] = b
        j += 6


_DUMMY_FWD = array("H", [0])
_DUMMY_INV = bytearray(1)


def _build_blend_edges():
    if not IS_MICROPYTHON:
        return _blend_edges_py, "python"
    try:
        import micropython

        @micropython.viper
        def _blend_edges_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            base = int(par[0])
            n = int(par[1])
            w = int(par[2])
            ghi = int(par[3])
            lo = int(par[4])
            dlin = int(par[5])
            llin = int(par[6])
            fb = ptr8(bufs[0])  # noqa: F821
            buf = ptr8(bufs[1])  # noqa: F821
            fd = ptr16(bufs[2])  # noqa: F821
            idd = ptr8(bufs[3])  # noqa: F821
            fl = ptr16(bufs[4])  # noqa: F821
            il = ptr8(bufs[5])  # noqa: F821
            u = 256 - w
            j = 0
            while j < n:
                i = base + int(buf[j])
                r0 = int(fb[i])
                g0 = int(fb[i + 1])
                b0 = int(fb[i + 2])
                r1 = int(buf[j + 1])
                g1 = int(buf[j + 2])
                b1 = int(buf[j + 3])
                light = 0
                if int(buf[j + 4]) > ((2 * r0 + 5 * g0 + b0) >> 3):
                    light = 1
                if light != 0:
                    if llin != 0:
                        r = r0 + (((r1 - r0) * w) >> 8)
                        g = g0 + (((g1 - g0) * w) >> 8)
                        b = b0 + (((b1 - b0) * w) >> 8)
                    else:
                        r = int(il[(int(fl[r0]) * u + int(fl[r1]) * w) >> 8])
                        g = int(il[(int(fl[g0]) * u + int(fl[g1]) * w) >> 8])
                        b = int(il[(int(fl[b0]) * u + int(fl[b1]) * w) >> 8])
                else:
                    if dlin != 0:
                        r = r0 + (((r1 - r0) * w) >> 8)
                        g = g0 + (((g1 - g0) * w) >> 8)
                        b = b0 + (((b1 - b0) * w) >> 8)
                    else:
                        r = int(idd[(int(fd[r0]) * u + int(fd[r1]) * w) >> 8])
                        g = int(idd[(int(fd[g0]) * u + int(fd[g1]) * w) >> 8])
                        b = int(idd[(int(fd[b0]) * u + int(fd[b1]) * w) >> 8])
                if ghi > lo:
                    inz = 0
                    if r >= lo:
                        if r < ghi:
                            inz |= 1
                    if g >= lo:
                        if g < ghi:
                            inz |= 2
                    if b >= lo:
                        if b < ghi:
                            inz |= 4
                    if inz != 0:
                        m = r
                        if g > m:
                            m = g
                        if b > m:
                            m = b
                        m3 = 3 * m
                        if (inz & 1) != 0:
                            if 5 * r < m3:
                                r = lo - 1
                        if (inz & 2) != 0:
                            if 5 * g < m3:
                                g = lo - 1
                        if (inz & 4) != 0:
                            if 5 * b < m3:
                                b = lo - 1
                fb[i] = r
                fb[i + 1] = g
                fb[i + 2] = b
                j += 6

        # Self-test: light and dark polarity, table and linear paths, guard on and off
        fdt, idt = blend_tables(1.6)
        flt, ilt = blend_tables(1.25)
        src = bytearray()
        for k in range(12):
            src.extend(bytes((k * 3, (k * 53 + 30) & 255, (k * 29 + 20) & 255, (k * 71 + 25) & 255,
                              (k * 97) & 255, 200)))
        fb0 = bytearray([(i * 37 + 25) & 127 for i in range(40)])
        for lins in ((1, 0), (0, 1), (0, 0), (1, 1)):
            for ghi in (0, 70):
                for w in (64, 192):
                    par = array("i", [2, len(src), w, ghi, SHADOW_LIFT_MIN, lins[0], lins[1]])
                    bufs_v = (bytearray(fb0), src, fdt, idt, flt, ilt)
                    bufs_p = (bytearray(fb0), src, fdt, idt, flt, ilt)
                    _blend_edges_viper(par, bufs_v)
                    _blend_edges_py(par, bufs_p)
                    if bufs_v[0] != bufs_p[0]:
                        raise ValueError("self-test mismatch")
        return _blend_edges_viper, "viper"
    except Exception as e:
        print("[lumitron_parallax] viper edge blend unavailable (%s); using Python" % e)
        return _blend_edges_py, "python"


BLEND_EDGES, EDGE_KERNEL = _build_blend_edges()
_BE_PAR = array("i", [0] * 7)


# =============================================================================
# In-between column blend for rows covered by both neighbouring columns (column_q)
# par  = [rows, wa, wb, linear]
# bufs = (cov_a, cov_b, ma, mb, data, mask, fwd, inv)   (fwd/inv dummies when linear)
# =============================================================================
def _qblend_py(par, bufs):
    rows = par[0]
    wa = par[1]
    wb = par[2]
    lin = par[3]
    cov_a, cov_b, ma, mb, data, mask, fwd, inv = bufs
    for y in range(rows):
        if cov_a[y] and cov_b[y]:
            o = y * 3
            for k in range(o, o + 3):
                va = ma[k]
                vb = mb[k]
                if va != vb:
                    if lin:
                        va = va + (((vb - va) * wb) >> 8)
                    else:
                        va = inv[(fwd[va] * wa + fwd[vb] * wb) >> 8]
                data[k] = va
            mask[y] = 1


def _build_qblend():
    if not IS_MICROPYTHON:
        return _qblend_py, "python"
    try:
        import micropython

        @micropython.viper
        def _qblend_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            rows = int(par[0])
            wa = int(par[1])
            wb = int(par[2])
            lin = int(par[3])
            cov_a = ptr8(bufs[0])  # noqa: F821
            cov_b = ptr8(bufs[1])  # noqa: F821
            ma = ptr8(bufs[2])  # noqa: F821
            mb = ptr8(bufs[3])  # noqa: F821
            data = ptr8(bufs[4])  # noqa: F821
            mask = ptr8(bufs[5])  # noqa: F821
            fwd = ptr16(bufs[6])  # noqa: F821
            inv = ptr8(bufs[7])  # noqa: F821
            y = 0
            while y < rows:
                if int(cov_a[y]) != 0:
                    if int(cov_b[y]) != 0:
                        k = y * 3
                        e = k + 3
                        while k < e:
                            va = int(ma[k])
                            vb = int(mb[k])
                            if va != vb:
                                if lin != 0:
                                    va = va + (((vb - va) * wb) >> 8)
                                else:
                                    va = int(inv[(int(fwd[va]) * wa + int(fwd[vb]) * wb) >> 8])
                            data[k] = va
                            k += 1
                        mask[y] = 1
                y += 1

        rows = 9
        cov_a = bytearray([1, 1, 0, 1, 0, 1, 1, 1, 0])
        cov_b = bytearray([1, 0, 1, 1, 0, 1, 1, 0, 1])
        ma = bytearray([(i * 41 + 3) & 255 for i in range(rows * 3)])
        mb = bytearray([(i * 67 + 90) & 255 for i in range(rows * 3)])
        mb[0] = ma[0]
        fwd, inv = blend_tables(1.25)
        for lin in (0, 1):
            for wb in (64, 128, 192):
                par = array("i", [rows, 256 - wb, wb, lin])
                dv = bytearray(rows * 3)
                mv = bytearray(rows)
                dp = bytearray(rows * 3)
                mp = bytearray(rows)
                _qblend_viper(par, (cov_a, cov_b, memoryview(ma), memoryview(mb), dv, mv, fwd, inv))
                _qblend_py(par, (cov_a, cov_b, memoryview(ma), memoryview(mb), dp, mp, fwd, inv))
                if dv != dp or mv != mp:
                    raise ValueError("self-test mismatch")
        return _qblend_viper, "viper"
    except Exception as e:
        print("[lumitron_parallax] viper column blend unavailable (%s); using Python" % e)
        return _qblend_py, "python"


QBLEND, QBLEND_KERNEL = _build_qblend()
_QB_PAR = array("i", [0] * 4)


# =============================================================================
# Light shafts: tint fb toward the shaft color along precomputed (offset, alpha) pairs
# par = [n_values, k, cr, cg, cb]; bufs = (fb, pts array("H"))
# =============================================================================
def _shafts_py(par, bufs):
    n = par[0]
    k = par[1]
    cr = par[2]
    cg = par[3]
    cb = par[4]
    fb, pts = bufs
    j = 0
    while j < n:
        i = pts[j]
        kk = (pts[j + 1] * k) >> 8
        v = fb[i]
        fb[i] = v + (((cr - v) * kk) >> 8)
        v = fb[i + 1]
        fb[i + 1] = v + (((cg - v) * kk) >> 8)
        v = fb[i + 2]
        fb[i + 2] = v + (((cb - v) * kk) >> 8)
        j += 2


def _build_shafts():
    if not IS_MICROPYTHON:
        return _shafts_py, "python"
    try:
        import micropython

        @micropython.viper
        def _shafts_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            n = int(par[0])
            k = int(par[1])
            cr = int(par[2])
            cg = int(par[3])
            cb = int(par[4])
            fb = ptr8(bufs[0])  # noqa: F821
            pts = ptr16(bufs[1])  # noqa: F821
            j = 0
            while j < n:
                i = int(pts[j])
                kk = (int(pts[j + 1]) * k) >> 8
                v = int(fb[i])
                fb[i] = v + (((cr - v) * kk) >> 8)
                v = int(fb[i + 1])
                fb[i + 1] = v + (((cg - v) * kk) >> 8)
                v = int(fb[i + 2])
                fb[i + 2] = v + (((cb - v) * kk) >> 8)
                j += 2

        pts = array("H", [0, 200, 3, 90, 9, 255, 6, 5])
        for k in (60, 256, 300):
            par = array("i", [len(pts), k, 250, 220, 160])
            fv = bytearray([(i * 53 + 11) & 255 for i in range(12)])
            fp = bytearray(fv)
            _shafts_viper(par, (fv, pts))
            _shafts_py(par, (fp, pts))
            if fv != fp:
                raise ValueError("self-test mismatch")
        return _shafts_viper, "viper"
    except Exception as e:
        print("[lumitron_parallax] viper shafts unavailable (%s); using Python" % e)
        return _shafts_py, "python"


SHAFTS, SHAFTS_KERNEL = _build_shafts()
_SH_PAR = array("i", [0] * 5)
_BE_TABLES = None


def blend_edges(fb, base, buf, w, guard_hi=0):
    """Composite packed partial pixels (y*3, r, g, b, luma, max) at coverage w/256 over fb,
    i.e. over the true background, picking the blend gamma by polarity per pixel."""
    global _BE_TABLES
    t = _BE_TABLES
    if t is None:
        fd, idd = blend_tables(BLEND_GAMMA_DARK)
        fl, il = blend_tables(BLEND_GAMMA_LIGHT)
        t = _BE_TABLES = (fd is None, fl is None,
                          fd if fd is not None else _DUMMY_FWD, idd if idd is not None else _DUMMY_INV,
                          fl if fl is not None else _DUMMY_FWD, il if il is not None else _DUMMY_INV)
    n = len(buf)
    par = _BE_PAR
    par[0] = base
    par[1] = n
    par[2] = w
    par[3] = guard_hi
    par[4] = SHADOW_LIFT_MIN
    par[5] = 1 if t[0] else 0
    par[6] = 1 if t[1] else 0
    BLEND_EDGES(par, (fb, buf, t[2], t[3], t[4], t[5]))
    return n // 6


# =============================================================================
# Sprite Canvas: rasterize an object once into per-column opaque runs
# =============================================================================
MAX_EXT = 16                     # Max columns an object may extend left of its anchor
ONES = b"\x01" * ROWS


class Canvas:
    def __init__(self, layer):
        self.px = {}
        self.mist = layer.mist_c
        self.mist_rows = layer.mist_rows
        self.mist_amt = layer.mist_amt
        self.haze = layer.haze_c
        self.haze_amt = layer.haze_amt
        self.glints = []

    def glint(self, x, y, color, kind="eyes"):
        """Register a blinking pair of eyes (left eye at x, right at x + 2) on this layer."""
        self.glints.append([x, y, color, kind, [random.uniform(0.5, 2.0), 0.0, 0.0, 0.0]])

    def put(self, x, y, c):
        if y < 0 or y >= ROWS:
            return
        if self.haze_amt:
            c = lerp(c, self.haze, self.haze_amt)
        if y < self.mist_rows:
            c = lerp(c, self.mist, self.mist_amt * (1.0 - y / self.mist_rows))
        self.px[(x, y)] = c

    def build(self, z):
        """Return obj = [x_min, x_max, z, runs_per_col] or None if empty."""
        if not self.px:
            return None
        cols = {}
        for key in self.px:
            x, y = key
            d = cols.get(x)
            if d is None:
                d = {}
                cols[x] = d
            d[y] = self.px[key]
        xs = sorted(cols)
        x0 = xs[0]
        x1 = xs[-1]
        per_col = [None] * (x1 - x0 + 1)
        for x in xs:
            d = cols[x]
            ys = sorted(d)
            runs = []
            i = 0
            n = len(ys)
            while i < n:
                j = i
                while j + 1 < n and ys[j + 1] == ys[j] + 1:
                    j += 1
                b = bytearray((j - i + 1) * 3)
                o = 0
                for k in range(i, j + 1):
                    c = d[ys[k]]
                    b[o] = c[0]
                    b[o + 1] = c[1]
                    b[o + 2] = c[2]
                    o += 3
                runs.append((ys[i] * 3, bytes(b)))
                i = j + 1
            per_col[x - x0] = runs
        return [x0, x1, z, per_col]



# =============================================================================
# Shared Object Builders
# =============================================================================
def _shade_pixel(s, x, y, base, hi, dk):
    if s > 0.40:
        return hi
    if s > 0.30:
        return hi if (x + y) & 1 else base
    if s < -0.42:
        return dk
    if s < -0.34:
        return dk if (x + y) & 1 else base
    return base


def bld_bush(cv, ax, ly, p):
    pal = ly.pal
    key = p.get("key", "bush")
    base = pal[key]
    hi = pal[key + "_hi"]
    dk = pal[key + "_dk"]
    dot = pal.get(key + "_dot")
    dots = p.get("dots", 0.0) if dot else 0.0
    snow = pal.get(key + "_snow")              # optional snow cap along each lobe's top edge
    snow_dk = pal.get(key + "_snow_dk", snow)
    R = rint(p.get("r", (3, 5)), SX)
    flat = p.get("flat", 1.0)
    if "cy" in p:
        cy = random.randint(p["cy"][0], p["cy"][1])
    else:
        cy = ly.ground_h(ax) - 1 + int(R * 0.45 / flat + 0.5)
    ll = 1.0 if ly.light_left else -1.0

    circles = []
    for _ in range(rint(p.get("lobes", (1, 2))) - 1):
        r = max(2, R - random.randint(1, max(1, R // 2)))
        side = -1 if chance(0.5) else 1
        ox = side * random.randint(max(1, R // 2), R)
        oy = random.randint(-(R // 3), max(0, R // 4)) - (R - r) // 2
        circles.append((ax + ox, cy + oy, r))
    circles.sort(key=lambda c: -c[1])     # higher puffs first, front-most last
    circles.append((ax, cy, R))

    for (cx, ccy, r) in circles:
        rr = r + 0.35
        for y in range(int(ccy - r - 1), int(ccy + r + 2)):
            dy = (y - ccy) * flat
            for x in range(cx - r - 1, cx + r + 2):
                dx = x - cx
                d2 = dx * dx + dy * dy
                lim = rr + random.uniform(-0.4, 0.15)
                if d2 > lim * lim:
                    continue
                d = math.sqrt(d2)
                s = (dy / r) * 0.75 - (dx / r) * 0.45 * ll
                if d > r - 1.0 and (dy < 0 or dx * ll > 0):
                    s -= 0.35                      # dark rim on shadow side
                c = _shade_pixel(s, x, y, base, hi, dk)
                if dots and not (x & 1) and not (y & 1) and s > -0.3 and chance(dots):
                    c = dot
                if snow and dy > 0:
                    t = ccy + math.sqrt(max(0.0, rr * rr - dx * dx)) / flat - y   # depth below the lobe's top
                    adx = abs(dx)
                    if t < 1.0 and adx < r * 0.8:
                        c = snow if dx * ll <= 0 or adx < r * 0.3 else snow_dk
                    elif t < 2.0 and adx < r * 0.55 and (x + y) & 1:
                        c = snow_dk
                cv.put(x, y, c)


def S(kind, gap, **params):
    """Spawn stream: an object kind repeating every `gap` (lo, hi) columns."""
    params["kind"] = kind
    params["gap"] = gap
    return params


BUILDERS = {"bush": bld_bush}
Z_DEFAULT = {"bush": 2}


# =============================================================================
# Layer: an infinite, lazily generated strip of cached columns
# =============================================================================
class Stream:
    def __init__(self, spec):
        self.spec = spec
        self.builder = BUILDERS[spec["kind"]]
        self.z = spec.get("z", Z_DEFAULT.get(spec["kind"], 1))
        g = spec["gap"]
        self.gap = (sz(g[0], SX), sz(g[1], SX))
        self.next_x = -MAX_EXT + random.randint(0, self.gap[1])


class Layer:
    def __init__(self, spec, theme, bg=None):
        self.pal = spec["pal"]
        self.speed = spec["speed"]
        self.light_left = theme["light_left"]
        g = spec.get("ground")
        self.g_base = g[0] * SY if g else 0
        self.g_amp = g[1] * SY if g else 0
        self.gp1 = random.uniform(0, 6.283)
        self.gp2 = random.uniform(0, 6.283)
        # Ground shape: "sine" (rolling forest floor), "ridge" (peaky ranges), "dune" (lopsided swells)
        self.g_prof = spec.get("profile", "sine")
        self.g_f = spec.get("freq", 1.0)
        self.ll = 1 if self.light_left else -1
        m = spec.get("mist")
        self.mist_c = m[0] if m else (0, 0, 0)
        self.mist_rows = sz(m[1], SY) if m else 0
        self.mist_amt = m[2] if m else 0.0
        # Aerial perspective: whole-layer tint toward a haze color (distant layers)
        hz = spec.get("haze")
        self.haze_c = hz[0] if hz else (0, 0, 0)
        self.haze_amt = hz[1] if hz else 0.0
        self.streams = [Stream(s) for s in spec["spawn"]]
        self.objs = []
        self.cols = {}
        self.offset = 0.0
        self.icol = 0
        self.gen_x = 0
        self.min_col = 0
        self.paint = self._paint_ground
        self.glints = []                # blinking eyes registered by builders (world x, y, ...)
        self.qcols = {}                 # sub-pixel in-between columns, key wx * SUBSTEPS + q
        self.q = 0                      # current sub-pixel phase (0..SUBSTEPS-1)
        self.pw = 0                     # prewarm cursor for in-between columns
        # Partially covered silhouette edges: baked toward bg when the layer is known to sit
        # on the plain sky gradient (exact and free); otherwise kept as packed partial pixels
        # and composited live over whatever is really behind (no halos).
        self.bg = bg
        self.guard_hi = 0               # set by Scene from the theme exposure (0 = no hue guard)
        # Pre-mist ground colors per row: g, g_hi, g_dk (+ g_crest, g_rip for shaded grounds).
        # Optional g_far hazes the ground toward the horizon (top of the ground band).
        if g:
            pal = self.pal
            self.g_shaded = self.g_prof != "sine" or "g_crest" in pal or "g_rip" in pal
            keys = ("g", "g_hi", "g_dk")
            if self.g_shaded:
                keys = keys + ("g_crest", "g_rip")
            far = pal.get("g_far")
            far_rows = max(1.0, self.g_base + self.g_amp)
            self.rip_per = spec.get("rip_per", 4)
            self.g_cols = []
            for y in range(ROWS):
                row = []
                for key in keys:
                    c = pal.get(key) or pal["g_hi" if key == "g_crest" else "g"]
                    if far:
                        c = lerp(c, far, (y / far_rows) ** 1.5)
                    if self.haze_amt:
                        c = lerp(c, self.haze_c, self.haze_amt)
                    if y < self.mist_rows:
                        c = lerp(c, self.mist_c, self.mist_amt * (1.0 - y / self.mist_rows))
                    row.append(c)
                self.g_cols.append(row)
            if self.g_shaded:
                self.paint = self._paint_ground_shaded

    def ground_h(self, x):
        if not self.g_base:
            return 0
        pr = self.g_prof
        if pr == "sine":
            n = 0.6 * math.sin(x * 0.21 + self.gp1) + 0.4 * math.sin(x * 0.53 + self.gp2)
        elif pr == "ridge":
            f = self.g_f
            n = (0.62 * (1.0 - 2.0 * abs(math.sin(x * 0.10 * f + self.gp1)))
                 + 0.38 * (1.0 - 2.0 * abs(math.sin(x * 0.27 * f + self.gp2))))
        else:                                   # "dune": gentle windward side, steeper lee
            f = self.g_f
            u = x * 0.11 * f + self.gp1
            n = 0.78 * math.sin(u + 0.6 * math.sin(u)) + 0.22 * math.sin(x * 0.29 * f + self.gp2)
        return int(self.g_base + self.g_amp * n + 0.5)

    def _spawn(self, limit):
        for st in self.streams:
            while st.next_x <= limit:
                cv = Canvas(self)
                st.builder(cv, st.next_x, self, st.spec)
                obj = cv.build(st.z)
                if obj is not None:
                    self.objs.append(obj)
                if cv.glints:
                    self.glints.extend(cv.glints)
                st.next_x += random.randint(st.gap[0], st.gap[1])

    def _paint_ground(self, data, mask, wx, gh):
        gc = self.g_cols
        top = min(gh, ROWS) - 1
        for y in range(top + 1):
            row = gc[y]
            if y == top:
                c = row[1] if chance(0.85) else row[0]
            elif y == top - 1:
                c = row[1] if chance(0.3) else row[0]
            else:
                c = row[2] if chance(0.15) else row[0]
            o = y * 3
            data[o] = c[0]
            data[o + 1] = c[1]
            data[o + 2] = c[2]
            mask[y] = 1

    def _paint_ground_shaded(self, data, mask, wx, gh):
        """Slope-lit ground: sunlit faces, shaded lee faces, bright crests, ripple lines."""
        gc = self.g_cols
        top = min(gh, ROWS) - 1
        hl = self.ground_h(wx - 1)
        hr = self.ground_h(wx + 1)
        sl = (hr - hl) * self.ll                # > 0: surface faces the light
        crest = gh > hl and gh >= hr or gh >= hl and gh > hr
        band = 2 + abs(hr - hl)
        rp = self.rip_per
        roff = int(1.5 + 1.5 * math.sin(wx * 0.2 + self.gp2)) if rp else 0
        for y in range(top + 1):
            row = gc[y]
            d = top - y
            if d == 0:
                c = row[3] if crest else (row[1] if sl >= 0 else row[2])
            elif d < band and sl > 0:
                c = row[1] if d < band - 1 or (wx + y) & 1 else row[0]
            elif d < band + 1 and sl < 0:
                c = row[2] if d < band or (wx + y) & 1 else row[0]
            elif rp and d > 1 and (y + roff) % rp == 0:
                c = row[4] if chance(0.85) else row[0]
            else:
                c = row[2] if chance(0.1) else row[0]
            o = y * 3
            data[o] = c[0]
            data[o + 1] = c[1]
            data[o + 2] = c[2]
            mask[y] = 1

    def _gen(self, wx):
        self._spawn(wx + MAX_EXT + 1)
        data = bytearray(CB)
        mask = bytearray(ROWS)
        hits = [o for o in self.objs if o[0] <= wx <= o[1]]
        hits.sort(key=lambda o: o[2])
        gh = self.ground_h(wx)
        ground_done = gh <= 0
        for o in hits:
            if not ground_done and o[2] >= 1:
                self.paint(data, mask, wx, gh)
                ground_done = True
            runs = o[3][wx - o[0]]
            if runs:
                for b0, bb in runs:
                    n = len(bb)
                    data[b0:b0 + n] = bb
                    y0 = b0 // 3
                    mask[y0:y0 + n // 3] = ONES[:n // 3]
        if not ground_done:
            self.paint(data, mask, wx, gh)
        runs = []
        y = 0
        while y < ROWS:
            if mask[y]:
                y1 = y + 1
                while y1 < ROWS and mask[y1]:
                    y1 += 1
                runs.append((y * 3, y1 * 3))
                y = y1
            else:
                y += 1
        hue_guard(data, self.guard_hi)
        self.cols[wx] = (memoryview(data), runs)

    def column(self, wx):
        c = self.cols.get(wx)
        if c is None:
            while self.gen_x <= wx:
                self._gen(self.gen_x)
                self.gen_x += 1
            c = self.cols[wx]
        return c

    def column_q(self, wx, q):
        """In-between column at wx + q / SUBSTEPS (cached).

        Returns (data, runs, pa, pb): opaque runs as for whole columns, plus packed partial
        edge pixels (y*3, r, g, b, luma, max) covered only by column wx (pa, coverage 1 - q/SUBSTEPS)
        or only by wx + 1 (pb, coverage q/SUBSTEPS); None when there are none.
        """
        key = wx * SUBSTEPS + q
        c = self.qcols.get(key)
        if c is not None:
            return c
        ma, ra = self.column(wx)
        mb, rb = self.column(wx + 1)
        cov_a = bytearray(ROWS)
        for a, b in ra:
            cov_a[a // 3:b // 3] = ONES[:(b - a) // 3]
        cov_b = bytearray(ROWS)
        for a, b in rb:
            cov_b[a // 3:b // 3] = ONES[:(b - a) // 3]
        wb = (q * 256) // SUBSTEPS
        wa = 256 - wb
        fwd, inv = blend_tables(BLEND_GAMMA)
        bg = self.bg
        data = bytearray(CB)
        mask = bytearray(ROWS)
        pa = None
        pb = None
        # Rows covered by both neighbours: blended by the kernel (data + mask)
        qp = _QB_PAR
        qp[0] = ROWS
        qp[1] = wa
        qp[2] = wb
        qp[3] = 1 if fwd is None else 0
        QBLEND(qp, (cov_a, cov_b, ma, mb, data, mask,
                    fwd if fwd is not None else _DUMMY_FWD, inv if inv is not None else _DUMMY_INV))
        for y in range(ROWS):
            a = cov_a[y]
            b = cov_b[y]
            if not (a or b) or (a and b):
                continue
            o = y * 3
            if bg is not None:                # over plain sky: bake the edge (polarity-aware)
                src = ma if a else mb
                ws = wa if a else wb
                light = _luma(src[o], src[o + 1], src[o + 2]) > _luma(bg[o], bg[o + 1], bg[o + 2])
                ef, ei = blend_tables(BLEND_GAMMA_LIGHT if light else BLEND_GAMMA_DARK)
                for k in range(o, o + 3):
                    v = bg[k]
                    if ef is None:
                        data[k] = v + (((src[k] - v) * ws) >> 8)
                    else:
                        data[k] = ei[(ef[v] * (256 - ws) + ef[src[k]] * ws) >> 8]
            else:                               # live partial, composited in render()
                if a:
                    if pa is None:
                        pa = bytearray()
                    pa.extend(bytes((o, ma[o], ma[o + 1], ma[o + 2], _luma(ma[o], ma[o + 1], ma[o + 2]),
                                     max(ma[o], ma[o + 1], ma[o + 2]))))
                else:
                    if pb is None:
                        pb = bytearray()
                    pb.extend(bytes((o, mb[o], mb[o + 1], mb[o + 2], _luma(mb[o], mb[o + 1], mb[o + 2]),
                                     max(mb[o], mb[o + 1], mb[o + 2]))))
                continue
            mask[y] = 1
        runs = []
        y = 0
        while y < ROWS:
            if mask[y]:
                y1 = y + 1
                while y1 < ROWS and mask[y1]:
                    y1 += 1
                runs.append((y * 3, y1 * 3))
                y = y1
            else:
                y += 1
        hue_guard(data, self.guard_hi)
        c = (memoryview(data), runs, bytes(pa) if pa else None, bytes(pb) if pb else None)
        self.qcols[key] = c
        return c

    def prewarm(self, budget):
        """Generate up to `budget` not-yet-visible columns; returns remaining budget."""
        target = self.icol + COLS + 1           # +1: the right-most in-between column reads wx + 1
        while budget > 0 and self.gen_x < target:
            self._gen(self.gen_x)
            self.gen_x += 1
            budget -= 1
        n = (SUBSTEPS - 1) * COLS
        while budget > 0 and self.pw < n:
            self.column_q(self.icol + self.pw % COLS, 1 + self.pw // COLS)
            self.pw += 1
            budget -= 1
        return budget

    def advance(self, px):
        self.offset += px
        ic = int(self.offset)
        if ic != self.icol:
            self.icol = ic
            qc = self.qcols
            while self.min_col < ic:
                self.cols.pop(self.min_col, None)
                for q in range(1, SUBSTEPS):
                    qc.pop(self.min_col * SUBSTEPS + q, None)
                self.min_col += 1
            self.objs = [o for o in self.objs if o[1] >= ic]
            if self.glints:
                self.glints = [g for g in self.glints if g[0] + 3 >= ic]
        q = int((self.offset - ic) * SUBSTEPS)
        self.q = q if q < SUBSTEPS else SUBSTEPS - 1


# =============================================================================
# Scene: sky + layers + overlays
# =============================================================================
class Scene:
    def __init__(self, theme):
        self.theme = theme
        self.name = theme["name"]
        self.exposure = theme.get("exposure", 1.0)
        sk = theme["sky"]
        sky = bytearray(CB)
        if isinstance(sk[0][1], int):           # (top, bottom) two-color gradient
            top, bot = sk
            for y in range(ROWS):
                t = y / max(1, ROWS - 1)
                c = lerp(bot, top, t * t * 0.4 + t * 0.6)
                sky[y * 3] = c[0]
                sky[y * 3 + 1] = c[1]
                sky[y * 3 + 2] = c[2]
        else:                                   # ((t, color), ...) stops, t: 0 = bottom row, 1 = top
            for y in range(ROWS):
                t = y / max(1, ROWS - 1)
                c = sk[-1][1]
                for i in range(1, len(sk)):
                    if t <= sk[i][0]:
                        t0, c0 = sk[i - 1]
                        t1, c1 = sk[i]
                        c = lerp(c0, c1, (t - t0) / max(1e-6, t1 - t0))
                        break
                sky[y * 3] = c[0]
                sky[y * 3 + 1] = c[1]
                sky[y * 3 + 2] = c[2]
        self.sky = bytes(sky)
        self.sky_cols = [self.sky] * COLS
        self.sun_px = []
        self.keepout = []            # (x, y, reach): no stars within this many pixels of a sun/moon
        for key in ("sun", "moon"):
            if theme.get(key):
                self._bake_sun(theme[key])
        gh = lift_zone_hi(min(0.98, BRIGHTNESS * self.exposure))
        self.guard_hi = gh
        self.sky = bytes(hue_guard(bytearray(self.sky), gh))
        self.sky_cols = [c if c is self.sky else bytes(hue_guard(bytearray(c), gh)) for c in self.sky_cols]
        if not self.sun_px:
            self.sky_cols = [self.sky] * COLS
        # Only the farthest layer, and only without a sun/moon glow, sits on the plain gradient
        bake = not (theme.get("sun") or theme.get("moon"))
        self.layers = [Layer(s, theme, self.sky if (i == 0 and bake) else None)
                       for i, s in enumerate(theme["layers"])]
        for ly in self.layers:
            ly.guard_hi = gh
        self.npart = 0               # live partial pixels composited last frame
        self.t = 0.0

        # Light shafts (screen-space, drifting with the far layer)
        self.shafts = []
        sh = theme.get("shafts")
        if sh:
            span = COLS + ROWS * sh["slope"] + 6
            for i in range(sh["n"]):
                self.shafts.append({
                    "x": (i + random.uniform(0.2, 0.8)) * span / sh["n"],
                    "w": random.uniform(sh["w"][0], sh["w"][1]) * SX,
                    "slope": sh["slope"] * random.uniform(0.85, 1.15),
                    "ph": random.uniform(0, 6.283),
                    "key": None, "pts": None,
                })
            self.shaft_c = sh["color"]
            self.shaft_amt = sh["amt"]
            self.shaft_span = span

        # Particles: one (kind, count, colors) group, or a list of groups
        pg = theme["particles"]
        if isinstance(pg[0], str):
            pg = (pg,)
        self.p_mid, self.p_near = theme.get("p_layers", (1, 2))
        self.parts = []
        for g in pg:
            kind, n, colors = g[0], g[1], g[2]
            delay = g[3] if len(g) > 3 else None    # rare surprise: seconds between appearances
            for _ in range(n):
                self.parts.append(self._new_particle(kind, colors, True, delay))
        self.hdr = []                # (pixel index, r, g, b) PWM levels, rebuilt each render

    # --- particles -------------------------------------------------------
    def _new_particle(self, k, colors, anywhere, delay=None):
        if k == "flitter":
            return self._new_surprise(k, colors, anywhere, delay)
        near = chance(0.4)
        sp = self.layers[self.p_near if near else self.p_mid].speed
        x = random.uniform(0, COLS + 4) if anywhere else COLS + random.uniform(0.5, 4)
        c = random.choice(colors)
        if k == "firefly":
            y = random.uniform(3, ROWS * 0.55)
        elif k == "mote":
            y = random.uniform(2, ROWS - 1)
        elif k == "star":
            for _ in range(30):                     # keep clear of the sun / moon
                x = float(random.randint(0, COLS - 1))
                y = float(random.randint(int(ROWS * 0.4), ROWS - 1))
                if not any(abs(x - kx) < kr and abs(y - ky) < kr for kx, ky, kr in self.keepout):
                    break
            sp = 0.0
        elif k == "bird":
            if delay:                               # seconds before this bird shows up
                x = COLS + 2 + 3.0 * random.uniform(delay[0] * (0.3 if anywhere else 1.0), delay[1])
            elif not anywhere:
                x = COLS + random.uniform(4, 60)    # random gap before the next flyer
            y = random.uniform(ROWS * 0.55, ROWS * 0.88)
            sp += random.uniform(1.2, 2.6)          # own airspeed on top of parallax drift
        elif k == "sand":
            y = random.uniform(0.5, ROWS * 0.3)
            sp = self.layers[self.p_near].speed + random.uniform(5.0, 9.0)
            if not anywhere:
                x = COLS + random.uniform(1, 25)
        else:
            if anywhere:
                y = random.uniform(0, ROWS)
            else:
                y = ROWS + random.uniform(0, 4)
                x = random.uniform(0, COLS + 8)
        return [x, y, sp, random.uniform(0, 6.283), random.uniform(0.6, 1.6), c, near, k, colors, delay]

    def _new_surprise(self, k, colors, anywhere, delay):
        """Rare creatures riding a parallax layer; they appear after a random delay
        (placed that far off-screen to the right, so the walk brings them in)."""
        lo, hi = delay or (30.0, 90.0)
        sp = self.layers[self.p_near if chance(0.5) else self.p_mid].speed
        y = random.uniform(ROWS * 0.35, ROWS * 0.75)
        d = random.uniform(lo * (0.25 if anywhere else 1.0), hi)
        x = COLS + 2 + max(sp, 0.3) * d
        c = random.choice(colors)
        # state: [timer, hop progress / blink left, hop dx / open amount, hop dy / look offset]
        st = [random.uniform(0.5, 2.0), -1.0, 0.0, 0.0]
        return [x, y, sp, random.uniform(0, 6.283), random.uniform(0.6, 1.6), c, False, k, colors,
                delay, st]

    def _update_surprise(self, pt, dt):
        k = pt[7]
        st = pt[10]
        if k == "flitter":
            if st[1] < 0.0:                     # perched
                st[0] -= dt
                if st[0] <= 0.0 and pt[0] < COLS:
                    st[1] = 0.0
                    st[2] = random.choice((-1, 1)) * random.uniform(2.5, 6.0)
                    st[3] = random.uniform(-2.5, 2.5)
                    if pt[1] + st[3] < 3 or pt[1] + st[3] > ROWS - 3:
                        st[3] = -st[3]
            else:                               # hopping to the next branch (0.35 s)
                f = dt / 0.35
                if st[1] + f >= 1.0:
                    f = 1.0 - st[1]
                pt[0] += st[2] * f
                pt[1] += st[3] * f
                st[1] += f
                if st[1] >= 1.0:
                    st[1] = -1.0
                    st[0] = random.uniform(0.7, 2.6)

    def _update_particles(self, dt, walk):
        t = self.t
        sin = math.sin
        for i, pt in enumerate(self.parts):
            k = pt[7]
            if k == "star":
                continue
            pt[0] -= pt[2] * walk * dt
            if len(pt) > 10:
                self._update_surprise(pt, dt)
                if pt[0] < -4:
                    self.parts[i] = self._new_particle(k, pt[8], False, pt[9])
                continue
            if k == "firefly":
                pt[0] += sin(t * 0.7 + pt[3]) * 0.6 * dt
                pt[1] += sin(t * 0.9 + pt[3] * 1.7) * 0.7 * dt
            elif k == "mote":
                pt[0] += sin(t * 0.4 + pt[3]) * 0.3 * dt
                pt[1] -= 0.35 * pt[4] * dt
            elif k == "bird":
                # mostly gliding (slow sink), with occasional bursts of flapping (climb)
                flap = sin(t * 0.45 * pt[4] + pt[3] * 3.0) > BIRD_FLAP
                pt[1] += (0.7 if flap else -0.28) * dt + sin(t * 0.8 + pt[3]) * 0.15 * dt
            elif k == "sand":
                pt[1] += sin(t * 3.0 + pt[3]) * 0.5 * dt
            else:
                pt[0] += sin(t * 2.1 + pt[3]) * 1.6 * dt
                pt[1] -= (2.0 + pt[4] * 1.5) * dt
            if pt[0] < -2 or pt[1] < -1 or pt[1] > ROWS + 6:
                self.parts[i] = self._new_particle(k, pt[8], False, pt[9])

    def _draw_particles(self, fb):
        t = self.t
        for pt in self.parts:
            k = pt[7]
            x = int(pt[0] + 0.5)
            y = int(pt[1] + 0.5)
            if len(pt) > 10:
                self._draw_surprise(fb, pt, x, y)
                continue
            if x < 0 or x >= COLS or y < 0 or y >= ROWS:
                if k == "bird" and -1 <= x <= COLS and 0 <= y < ROWS:
                    pass                        # wingtips may still be on screen
                else:
                    continue
            c = pt[5]
            if k == "star":
                i = (x * ROWS + y) * 3
                sc = self.sky_cols[x]
                o = y * 3
                d = abs(fb[i] - sc[o]) + abs(fb[i + 1] - sc[o + 1]) + abs(fb[i + 2] - sc[o + 2])
                if d >= 48:
                    continue                    # hidden behind clouds / terrain
                vis = 1.0 - d / 48.0            # fades under partial edges
                tw = 0.5 + 0.5 * math.sin(t * pt[4] * 1.7 + pt[3])
                _blend(fb, i, c, int((70 + 170 * tw * tw) * vis))
                tw *= vis
                if pt[4] > 1.4 and tw > 0.6:    # a few bright stars get a tiny HDR glint
                    k2 = HDR_STAR * (tw - 0.6) / 0.4
                    self.hdr.append((x * ROWS + y,
                                     int(k2 * (c[0] / 255.0) ** LED_GAMMA),
                                     int(k2 * (c[1] / 255.0) ** LED_GAMMA),
                                     int(k2 * (c[2] / 255.0) ** LED_GAMMA)))
            elif k == "bird":
                flap = math.sin(t * 0.45 * pt[4] + pt[3] * 3.0) > BIRD_FLAP
                if flap:                        # wings beat up / down
                    wy = y + 1 if math.sin(t * 11.0 * pt[4] + pt[3]) > 0.0 else y - 1
                else:                           # glide: wings held in a shallow V
                    wy = y + 1
                for bx, by in ((x, y), (x - 1, wy), (x + 1, wy)):
                    if 0 <= bx < COLS and 0 <= by < ROWS:
                        _blend(fb, (bx * ROWS + by) * 3, c, 220)
            elif k == "sand":
                _blend(fb, (x * ROWS + y) * 3, c, 150)
                if x + 1 < COLS:
                    _blend(fb, ((x + 1) * ROWS + y) * 3, c, 60)
            elif k == "firefly":
                b = math.sin(t * pt[4] * 1.3 + pt[3])
                if b <= 0.0:
                    continue
                b2 = b * b
                a = int(b2 * 240)
                _blend(fb, (x * ROWS + y) * 3, c, a)
                if b2 > 0.3:
                    k2 = HDR_PEAK * (b2 - 0.3) / 0.7
                    self.hdr.append((x * ROWS + y,
                                     int(k2 * (c[0] / 255.0) ** LED_GAMMA),
                                     int(k2 * (c[1] / 255.0) ** LED_GAMMA),
                                     int(k2 * (c[2] / 255.0) ** LED_GAMMA)))
                ha = a >> 2
                if ha > 8:
                    if x > 0:
                        _blend(fb, ((x - 1) * ROWS + y) * 3, c, ha)
                    if x < COLS - 1:
                        _blend(fb, ((x + 1) * ROWS + y) * 3, c, ha)
                    if y > 0:
                        _blend(fb, (x * ROWS + y - 1) * 3, c, ha)
                    if y < ROWS - 1:
                        _blend(fb, (x * ROWS + y + 1) * 3, c, ha)
            elif k == "mote":
                a = int((0.55 + 0.45 * math.sin(t * 2.0 * pt[4] + pt[3])) * (200 if pt[6] else 120))
                _blend(fb, (x * ROWS + y) * 3, c, a)
            else:
                if math.sin(t * 7.0 * pt[4] + pt[3]) < -0.3:
                    c = (c[0] * 2 // 3, c[1] * 2 // 3, c[2] * 2 // 3)
                _blend(fb, (x * ROWS + y) * 3, c, 256 if pt[6] else 190)

    def _draw_surprise(self, fb, pt, x, y):
        k = pt[7]
        st = pt[10]
        c = pt[5]
        if k == "flitter":
            hop = st[1] >= 0.0
            if hop:
                y = int(pt[1] + 1.2 * math.sin(math.pi * st[1]) + 0.5)
            pix = [(x, y)]
            face = 1 if st[2] >= 0 else -1      # faces the way it last hopped
            if hop:
                pix.append((x, y + 1 if int(self.t * 20) & 1 else y - 1))   # fluttering wing
            else:
                pix.append((x - face, y))       # tail
            for i, (bx, by) in enumerate(pix):
                if 0 <= bx < COLS and 0 <= by < ROWS:
                    cc = c if i == 0 else (c[0] * 2 // 3, c[1] * 2 // 3, c[2] * 2 // 3)
                    _blend(fb, (bx * ROWS + by) * 3, cc, 235)
            return

    # --- glints: blinking eyes that ride a layer (registered by builders) ----
    def _update_glints(self, dt):
        for ly in self.layers:
            for g in ly.glints:
                st = g[4]
                sx = g[0] - ly.offset
                if sx > COLS - 1:
                    continue                    # not in view yet
                vis = sx > 4 or g[3] == "owl"   # floor eyes duck away as you pass
                st[2] += ((1.0 if vis else 0.0) - st[2]) * min(1.0, dt * (2.5 if vis else 6.0))
                if st[1] > 0.0:
                    st[1] -= dt                 # blink in progress
                    continue
                if st[1] < 0.0:
                    st[1] = min(0.0, st[1] + dt)    # wink in progress
                st[0] -= dt
                if st[0] <= 0.0:
                    st[1] = 0.12 if g[3] == "eyes" else 0.3
                    st[0] = random.uniform(0.25, 0.5) if chance(0.3) else random.uniform(1.2, 4.0)
                    if g[3] == "owl":
                        if chance(0.35):
                            st[3] = random.choice((-1, 0, 0, 1))    # head turn
                        if chance(0.2):
                            st[1] = -0.3        # wink: one eye only

    def _draw_glints(self, fb):
        for ly in self.layers:
            for g in ly.glints:
                st = g[4]
                a = st[2]
                if a < 0.05 or st[1] > 0.0:
                    continue                    # not open yet, ducked away, or blinking
                x = int(g[0] - ly.offset + 0.5) + int(st[3])
                y = g[1]
                c = g[2]
                for e, ex in enumerate((x, x + 2)):
                    if st[1] < 0.0 and e == 1:  # wink
                        continue
                    if not (0 <= ex < COLS and 0 <= y < ROWS):
                        continue
                    i = (ex * ROWS + y) * 3
                    if (2 * fb[i] + 5 * fb[i + 1] + fb[i + 2]) >> 3 > 90:
                        continue                # only glows out of the darkness
                    _blend(fb, i, c, int(250 * a))
                    k2 = HDR_EYES * a
                    self.hdr.append((ex * ROWS + y,
                                     int(k2 * (c[0] / 255.0) ** LED_GAMMA),
                                     int(k2 * (c[1] / 255.0) ** LED_GAMMA),
                                     int(k2 * (c[2] / 255.0) ** LED_GAMMA)))

    # --- light shafts ----------------------------------------------------
    def _shaft_points(self, sh):
        pts = []
        w = sh["w"]
        slope = sh["slope"]
        for y in range(ROWS):
            depth = ROWS - 1 - y
            fade = 1.0 - (depth / ROWS) * 0.75
            xl = sh["x"] - depth * slope
            xr = xl + w
            for px in range(int(math.floor(xl)), int(math.ceil(xr)) + 1):
                if px < 0 or px >= COLS:
                    continue
                cov = min(px + 1.0, xr) - max(float(px), xl)
                if cov <= 0.05:
                    continue
                a = int(255 * fade * (cov if cov < 1.0 else 1.0))
                if a > 4:
                    pts.append((px * ROWS + y) * 3)
                    pts.append(a)
        return array("H", pts)  # flat (offset, alpha) pairs for the SHAFTS kernel

    def _draw_shafts(self, fb):
        cr, cg, cb = self.shaft_c
        par = _SH_PAR
        par[2] = cr
        par[3] = cg
        par[4] = cb
        for sh in self.shafts:
            amp = self.shaft_amt * (0.7 + 0.3 * math.sin(self.t * 0.45 + sh["ph"]))
            k = int(amp * 256)
            pts = sh["pts"]
            if k <= 0 or not pts:
                continue
            par[0] = len(pts)
            par[1] = k
            SHAFTS(par, (fb, pts))

    # --- per-frame API ---------------------------------------------------
    def update(self, dt, walk):
        self.t += dt
        for ly in self.layers:
            ly.advance(ly.speed * walk * dt)
        if self.shafts:
            drift = self.layers[0].speed * walk * dt * 0.8
            for sh in self.shafts:
                sh["x"] -= drift
                if sh["x"] < -sh["w"] - 1:
                    sh["x"] += self.shaft_span
                key = int(sh["x"] * 4)
                if key != sh["key"]:
                    sh["key"] = key
                    sh["pts"] = self._shaft_points(sh)
        self._update_particles(dt, walk)
        self._update_glints(dt)

    def prewarm(self, budget):
        for ly in self.layers:
            budget = ly.prewarm(budget)
            if budget <= 0:
                return False
        return True

    def render(self, fb):
        """Sky + layers + overlays into fb (column-major).

        Layer snapshots: the frame after each layer is cached; a layer's pixels depend only on
        its own (column, sub-step) position and the layers below it, so only the layers from
        the lowest one that moved since last frame are redrawn (far layers move rarely)."""
        self.hdr = []
        layers = self.layers
        nl = len(layers)
        snaps = getattr(self, "_snaps", None)
        if snaps is None or len(snaps) != nl:
            snaps = self._snaps = [bytearray(FB_BYTES) for _ in range(nl)]
            self._snap_keys = [None] * nl
            self._snap_part = [0] * nl
        keys = self._snap_keys
        start = 0
        while start < nl:
            ly = layers[start]
            k = ly.icol * SUBSTEPS + ly.q
            if keys[start] != k:
                break
            start += 1
        if start == 0:
            skyc = self.sky_cols
            for x in range(COLS):
                base = x * CB
                fb[base:base + CB] = skyc[x]
        else:
            fb[:] = snaps[start - 1]
        npart = 0
        for li in range(start):
            npart += self._snap_part[li]
        gh = self.guard_hi
        for li in range(start, nl):             # layer-outer: hoist per-layer state
            ly = layers[li]
            lpart = 0
            q = ly.q
            ic = ly.icol
            base = 0
            if q:
                qc = ly.qcols
                key = ic * SUBSTEPS + q
                wb = (q * 256) // SUBSTEPS
                wa = 256 - wb
                for x in range(COLS):
                    c = qc.get(key)
                    if c is None:
                        c = ly.column_q(ic + x, q)
                    mv = c[0]
                    for a, b in c[1]:
                        fb[base + a:base + b] = mv[a:b]
                    if c[2]:
                        lpart += blend_edges(fb, base, c[2], wa, gh)
                    if c[3]:
                        lpart += blend_edges(fb, base, c[3], wb, gh)
                    key += SUBSTEPS
                    base += CB
            else:
                cols = ly.cols
                for x in range(COLS):
                    c = cols.get(ic + x)
                    if c is None:
                        c = ly.column(ic + x)
                    mv = c[0]
                    for a, b in c[1]:
                        fb[base + a:base + b] = mv[a:b]
                    base += CB
            snaps[li][:] = fb
            keys[li] = ic * SUBSTEPS + q
            self._snap_part[li] = lpart
            npart += lpart
        self.redrawn = nl - start
        self.npart = npart
        if self.sun_px:
            self._sun_hdr(fb)
        if self.shafts:
            self._draw_shafts(fb)
        self._draw_glints(fb)
        self._draw_particles(fb)

    # --- sun / moon --------------------------------------------------------
    def _bake_sun(self, sp):
        """Paint a screen-fixed disc + glow into per-column sky; collect HDR core pixels.

        sp: {"x", "y" (panel px, may be below the horizon), "r", "core", "rim",
             "glow": (color, radius, amount), "stretch" (<1 = wider glow), "hdr" (PWM peak)}
        """
        sx = sp["x"] * SX
        sy = sp["y"] * SY
        r = sp["r"] * min(SX, SY)
        gc, gr, ga = sp.get("glow", ((0, 0, 0), 1.0, 0.0))
        gr *= min(SX, SY)
        st = sp.get("stretch", 1.0)
        core = sp["core"]
        rim = sp.get("rim", core)
        hdr = sp.get("hdr", 0)
        disc3 = sp.get("disc") == 3              # 3x3 disc with darkened corners (small moon)
        cx3 = int(sx + 0.5)
        cy3 = int(sy + 0.5)
        # stars keep at least one dark pixel of gap from the disc
        self.keepout.append((cx3, cy3, (1 if disc3 else int(r + 0.5)) + 2))
        cols = []
        for x in range(COLS):
            col = bytearray(self.sky_cols[x])
            for y in range(ROWS):
                dx = x - sx
                dy = y - sy
                o = y * 3
                c = (col[o], col[o + 1], col[o + 2])
                if ga > 0.0:
                    d = math.sqrt(dx * dx * st * st + dy * dy)
                    if d < gr:
                        a = 1.0 - d / gr
                        c = lerp(c, gc, ga * a * a)
                dd = math.sqrt(dx * dx + dy * dy)
                if disc3:
                    ix = x - cx3
                    iy = y - cy3
                    if -1 <= ix <= 1 and -1 <= iy <= 1:
                        corner = ix != 0 and iy != 0
                        if corner:              # darkened corners -> reads as a round disc
                            c = lerp(c, rim, 0.45)
                        else:
                            c = core if (ix == 0 and iy == 0) else lerp(core, rim, 0.35)
                        if hdr:
                            k = hdr * (0.18 if corner else (1.0 if ix == 0 and iy == 0 else 0.7))
                            self.sun_px.append((x * ROWS + y, c,
                                                (int(k * (c[0] / 255.0) ** LED_GAMMA),
                                                 int(k * (c[1] / 255.0) ** LED_GAMMA),
                                                 int(k * (c[2] / 255.0) ** LED_GAMMA))))
                elif dd <= r:
                    c = core if dd <= r - 0.8 else rim
                    if hdr:
                        k = hdr * (1.0 if dd <= r - 0.8 else 0.4)
                        self.sun_px.append((x * ROWS + y, c,
                                            (int(k * (c[0] / 255.0) ** LED_GAMMA),
                                             int(k * (c[1] / 255.0) ** LED_GAMMA),
                                             int(k * (c[2] / 255.0) ** LED_GAMMA))))
                col[o] = c[0]
                col[o + 1] = c[1]
                col[o + 2] = c[2]
            cols.append(bytes(col))
        self.sky_cols = cols

    def _sun_hdr(self, fb):
        """HDR-boost sun/moon pixels by how much of the disc still shows (partial edges of
        clouds/terrain fade the boost instead of snapping it off)."""
        sh = 0.93 + 0.07 * math.sin(self.t * 1.1)
        for p, c, v in self.sun_px:
            i = p * 3
            d = abs(fb[i] - c[0]) + abs(fb[i + 1] - c[1]) + abs(fb[i + 2] - c[2])
            if d < 96:
                k = sh * (1.0 - d / 96.0)
                self.hdr.append((p, int(v[0] * k), int(v[1] * k), int(v[2] * k)))


def _blend(fb, i, c, a):
    """Lerp frame pixel at byte index i toward color c by a/256."""
    if a >= 256:
        fb[i] = c[0]
        fb[i + 1] = c[1]
        fb[i + 2] = c[2]
        return
    v = fb[i]
    fb[i] = v + (((c[0] - v) * a) >> 8)
    v = fb[i + 1]
    fb[i + 1] = v + (((c[1] - v) * a) >> 8)
    v = fb[i + 2]
    fb[i + 2] = v + (((c[2] - v) * a) >> 8)


# =============================================================================
# Main Loop
# =============================================================================
def theme_by_name(themes, name):
    for th in themes:
        if th["name"].lower() == name.lower():
            return th
    return None


class ThemeDeck:
    """Shuffled theme rotation without immediate repeats."""
    def __init__(self, themes, fixed=None):
        self.themes = themes
        self.fixed = theme_by_name(themes, fixed) if fixed else None
        self.deck = []
        self.last = None

    def next(self):
        if self.fixed:
            return self.fixed
        if not self.deck:
            self.deck = list(self.themes)
            for i in range(len(self.deck) - 1, 0, -1):
                j = random.randint(0, i)
                self.deck[i], self.deck[j] = self.deck[j], self.deck[i]
            if self.deck[-1] is self.last and len(self.deck) > 1:
                self.deck[0], self.deck[-1] = self.deck[-1], self.deck[0]
        self.last = self.deck.pop()
        return self.last


def run(themes, title, fixed_theme=None, env_var=None, speed=1.0):
    """Standalone entry (what demo_forests / demo_desert main() call): runs run_scene
    on the shared async runtime."""
    async def _scene(ctx):
        await run_scene(ctx, themes, title, fixed_theme, env_var, speed)

    lumitron_run.standalone(_scene, title, brightness=BRIGHTNESS, frame_ms=FRAME_DELAY_MS)


async def run_scene(ctx, themes, title, fixed_theme=None, env_var=None, speed=1.0):
    """Scene loop: rotate through `themes` with crossfades (or stay on fixed_theme).

    Writes np.buf directly with its own two-LUT crossfade flush, current limiter and HDR
    pass, then hands the frame to ctx.present(raw=True) (overlays, budget check, write,
    pacing). The coordinator's fade/dim level (ctx.out.level) scales both LUTs and HDR.

    speed scales all scrolling (layers, drifting particles, shafts); 1.0 = as tuned.

    env_var (e.g. "LUMITRON_FOREST") overrides fixed_theme on desktop Python.
    """
    global TITLE, SUBSTEPS
    TITLE = title
    if IS_MICROPYTHON and SUBSTEPS > 1:
        # In-between column caches cost roughly 80 KB per scene at SUBSTEPS = 4
        # (2 scenes live during a crossfade); step down on small heaps.
        gc.collect()
        free = gc.mem_free()
        if free < 160000:
            SUBSTEPS = 1
        elif free < 320000 and SUBSTEPS > 2:
            SUBSTEPS = 2
        print("Heap free: %d bytes -> SUBSTEPS = %d" % (free, SUBSTEPS))
    if env_var and hasattr(os, "environ"):
        fixed_theme = os.environ.get(env_var) or fixed_theme
    print(
        "Starting Lumitron: %s (%s: %dx%d visible, %d LEDs) on GP%d [%s kernel]..."
        % (title, CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, PIN_NUM, KERNEL_NAME)
    )
    out = ctx.out
    global IDX_BUF, NP_BUF
    idx_buf = array("H", [out.idxb[y * COLS + x] for x in range(COLS) for y in range(ROWS)])
    IDX_BUF = idx_buf
    NP_BUF = out.nb
    ctx.set_brightness(BRIGHTNESS)

    deck = ThemeDeck(themes, fixed_theme)
    cur = Scene(deck.next())
    cur.prewarm(100000)              # build the first screen (and its in-between columns) up front
    nxt = None
    fa = bytearray(FB_BYTES)
    fb = bytearray(FB_BYTES)
    la = bytearray(256)
    lb = bytearray(256)
    ro, go, bo = out.ro, out.go, out.bo
    par = array("i", [NUM_PIXELS, ro, go, bo, 0])
    flush_bufs = (fa, fb, la, lb, idx_buf, NP_BUF)

    acl = 1.0
    lut_key = None
    scene_t = 0.0
    walk_t = 0.0
    last = ctx.now_ms()
    fps_t = last
    fps_n = 0
    fps = 0.0
    rep_t = last
    cpu_s = [0, 0, 0]
    cpu_x = [0, 0, 0]
    part_sum = 0

    try:
        while True:
            frame_start = ctx.now_ms()
            cpu_t0 = ticks_us()
            dt_ms = ticks_diff(frame_start, last)
            if dt_ms <= 0:
                dt_ms = FRAME_DELAY_MS
            elif dt_ms > 200:
                dt_ms = 200
            last = frame_start
            dt = dt_ms / 1000.0
            scene_t += dt
            walk_t += dt
            walk = speed * WALK_SPEED * (1.0 + WALK_SWAY * math.sin(walk_t * 6.283 / WALK_SWAY_PERIOD_S))

            # Scene rotation: prewarm -> crossfade -> swap
            fade_start = SCENE_DURATION_S - CROSSFADE_S
            if deck.fixed:
                fade_start = 1e9
            if nxt is None and scene_t >= fade_start - PREWARM_S:
                nxt = Scene(deck.next())
            if nxt is not None and scene_t < fade_start:
                nxt.prewarm(PREWARM_COLS)

            cur.update(dt, walk)
            cur.render(fa)
            mix = 0.0
            if nxt is not None and scene_t >= fade_start:
                nxt.update(dt, walk)
                nxt.render(fb)
                x = (scene_t - fade_start) / CROSSFADE_S
                x = 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)
                mix = x * x * (3.0 - 2.0 * x)

            # Brightness LUTs (rebuilt only when the quantized mix / ACL changes)
            mq = int(mix * 48 + 0.5)
            m = mq / 48.0
            exp_b = nxt.exposure if (mq and nxt is not None) else 1.0
            bright = out.brightness * out.rel * out.level * out.dim  # coordinator brightness / fade / dim
            budget = out.power.led_budget_ma()        # follows the power rail
            sa = min(0.98, bright * acl * cur.exposure) * (1.0 - m)
            sb = min(0.98, bright * acl * exp_b) * m
            key = (mq, int(sa * 4000), int(sb * 4000))
            if key != lut_key:
                lut_key = key
                make_lut(la, sa, m < 0.5)
                if mq:
                    make_lut(lb, sb, m >= 0.5)
            par[4] = 1 if mq else 0
            total = FLUSH(par, flush_bufs)

            # Automatic current limiter (enforced before np.write on over-budget frames)
            est_ma = total * MA_PER_LEVEL
            if est_ma > budget:
                new_acl = max(0.2, acl * budget / est_ma)
                if new_acl < acl:
                    acl = new_acl * 0.97          # small headroom so it doesn't re-trip
                    sa = min(0.98, bright * acl * cur.exposure) * (1.0 - m)
                    sb = min(0.98, bright * acl * exp_b) * m
                    lut_key = (mq, int(sa * 4000), int(sb * 4000))
                    make_lut(la, sa, m < 0.5)
                    if mq:
                        make_lut(lb, sb, m >= 0.5)
                    total = FLUSH(par, flush_bufs)
                    est_ma = total * MA_PER_LEVEL
            elif acl < 1.0 and est_ma < budget * 0.85:
                acl = min(1.0, acl * 1.01)    # slow recovery only with real headroom

            # HDR cores on top of the LUT pass, within what's left of the budget
            lv = out.level * out.dim * out.hdr_rel
            srcs = [(cur.hdr, (1.0 - m) * acl * lv)]
            if mq:
                srcs.append((nxt.hdr, m * acl * lv))
            est_ma += apply_hdr(srcs, budget - est_ma, ro, go, bo) * MA_PER_LEVEL

            if nxt is not None and scene_t >= SCENE_DURATION_S:
                cur = nxt
                nxt = None
                scene_t = 0.0
                if IS_MICROPYTHON:
                    gc.collect()

            cpu_us = ticks_diff(ticks_us(), cpu_t0)
            st = cpu_x if mq else cpu_s         # [sum, n, max] for crossfade vs steady frames
            st[0] += cpu_us
            st[1] += 1
            if cpu_us > st[2]:
                st[2] = cpu_us
            part_sum += cur.npart + (nxt.npart if (mq and nxt is not None) else 0)
            if REPORT_S and IS_MICROPYTHON and ticks_diff(frame_start, rep_t) >= REPORT_S * 1000:
                gc.collect()
                n_all = max(1, cpu_s[1] + cpu_x[1])
                msg = "[%s] %.1f FPS | python ms steady %.1f avg %.1f max" % (
                    cur.name, fps, cpu_s[0] / 1000.0 / max(1, cpu_s[1]), cpu_s[2] / 1000.0)
                if cpu_x[1]:
                    msg += " | crossfade %.1f avg %.1f max" % (cpu_x[0] / 1000.0 / cpu_x[1], cpu_x[2] / 1000.0)
                print(msg + " | edges %d/frame | ~%d mA | heap free %d | SUBSTEPS %d" % (
                    part_sum // n_all, int(est_ma + NUM_LEDS * LED_QUIESCENT_MA), gc.mem_free(), SUBSTEPS))
                rep_t = frame_start
                cpu_s = [0, 0, 0]
                cpu_x = [0, 0, 0]
                part_sum = 0
            fps_n += 1
            if ticks_diff(frame_start, fps_t) >= 1000:
                fps = fps_n * 1000.0 / ticks_diff(frame_start, fps_t)
                fps_t = frame_start
                fps_n = 0
            if not IS_MICROPYTHON:
                status = "Scene: %-14s" % cur.name
                if nxt is not None and mix > 0:
                    status += " -> %-14s (%3d%%)" % (nxt.name, int(mix * 100))
                status += " | %4.1f FPS | ~%4d mA | walk %.2fx" % (
                    fps, int(est_ma + NUM_LEDS * LED_QUIESCENT_MA), walk)
                ctx.status(status)

            await ctx.present(raw=True)

    finally:
        cur = None
        nxt = None
        if IS_MICROPYTHON:
            gc.collect()
