"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_zigzag.py: Smooth Gradient Zig-Zag & Arc Chasers with Zero-Black Reveals & HDR

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).
Supports 11x16, 21x31, and 21x32 LED matrices with proportional double-resolution
scaling, flat bytearray canvases, O(N) BFS track building, direct NeoPixel.buf
Viper/Native flushing, per-frame Molex +5V current limiting (HDR mode), and
sacrificial-row protection for smooth ~45 FPS on ESP32-S3.

Visual Effect (Zero-Black Reveal + Live Overdraw):
1. Pre-Seeded Canvas (No Black Startup):
   Boots directly onto a pre-computed gradient tapestry so the display is never blank.
2. Diverse Lead-Line Geometries (8 Styles):
   - 1 Sharp Bend, 2 Sharp Bends, Smooth Arc, Smooth S-Curve
   - Dual Racing Lines (colliding Voronoi seam), Closed Loop (inward + outward),
     Forked Y-Branch, and Archimedean Spiral Coil
3. Smooth Gradient Chaser Ribbons (4 Modes):
   - Normal smooth gradient, Alternating Zipper weave, Split-Side Dual Palette,
     and Topographic Contour Pinstripes
4. Pattern Hold (2 Modes):
   - Pristine Steady Hold or Breathing Contour Wave (seamless ping-pong phase ripple)
5. Zero-Black Reveal Transitions (10 Modes -- uncovering a pre-computed tapestry):
   - Direct Overdraw, Smooth Crossfade, Fiery Slash + Pull, Fiery Slash + Burn,
     Double-Slash 4-Way Burst, Organic Burning Paper (1-3 merging holes),
     Retracting Un-Zip, Shatter Gravity Drop, Ember-Pop Dissolve, and Melt Drip
6. HDR Mode with Molex +5V Automatic Current Limiter (ACL):
   - Tapestries carry subtle internal HDR brightness variety (luminous spine,
     sculpted contour relief, and luminance-aware color lift) while specular edges
     (chaser tips, slashes, flames, sparks) punch up to 100% LED output.
   - Real-time per-frame current budget keeps total draw strictly under MAX_CURRENT_MA
     while keeping ambient pattern brightness rock-steady.

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI truecolor terminal display.
"""

import array
import gc
import math
import os
import random
import sys
import time

# =============================================================================
# Matrix & Hardware Configuration (Loaded via devices.py)
# =============================================================================
import devices

CFG = devices.get_device_config()
devices.seed_rng()
IDX_FLAT = devices.build_index_table(CFG)
IDX_BUF_U16 = array.array("H", [idx * 3 for idx in IDX_FLAT])

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS
BRIGHTNESS = 0.02                # Master ambient brightness scale (0.02 to 0.40)
FRAME_DELAY_MS = 22              # ~45 FPS target (near 20.2ms WS2812 wire ceiling)

# =============================================================================
# HDR & Molex +5V Power Budget Configuration
# =============================================================================
# When HDR_MODE is True, ambient tapestries run at BRIGHTNESS (or HDR_BASE_BRIGHTNESS)
# while specular highlights (chaser tips, slashes, flames, sparks, cracks) boost up to
# HDR_PEAK_BRIGHTNESS (1.0 = full 255 LED output). Every frame is strictly capped below
# MAX_CURRENT_MA by an in-kernel Automatic Current Limiter (ACL) to protect the 7.5-8A
# fused Molex +5V rail.
HDR_MODE = True                  # Toggle HDR specular highlights (True / False)
HDR_BASE_BRIGHTNESS = None       # None -> use BRIGHTNESS; or float (e.g. 0.04)
HDR_PEAK_BRIGHTNESS = 1.0        # Peak brightness for HDR highlights (up to 1.0)
HDR_PATTERN_MAX = 48             # Subtle HDR range (0..48) for pattern brightness variety
HDR_EFFECT_THRESHOLD = 64        # Pixels >= 64 are edge/fire effects throttled first by ACL
MAX_CURRENT_MA = 3000            # Total panel ceiling in mA (prevents 5V rail droop; raise up to ~5500 on heavy bus)
LED_CHANNEL_MAX_MA = 20          # ~20 mA per RGB channel at 255 (60 mA full white)
LED_QUIESCENT_MA = 0.6           # ~0.6 mA idle quiescent draw per WS2812 LED

# Allow desktop override via env vars (e.g. LUMITRON_HDR=0)
if hasattr(os, "environ"):
    _env_hdr = os.environ.get("LUMITRON_HDR")
    if _env_hdr is not None:
        HDR_MODE = _env_hdr.strip().lower() not in ("0", "false", "no", "off")
    _env_ma = os.environ.get("LUMITRON_MAX_MA")
    if _env_ma is not None:
        try:
            MAX_CURRENT_MA = max(500, int(_env_ma))
        except ValueError:
            pass

# Proportional scaling relative to 11x16 baseline
X_SCALE = (NUM_COLS - 1) / 10.0  # 1.0 on 11x16, 2.0 on 21x31/21x32
Y_SCALE = (NUM_ROWS - 1) / 15.0  # 1.0 on 11x16, 2.0 on 21x31, 2.067 on 21x32
SIZE_SCALE = 0.5 * (X_SCALE + Y_SCALE)
IS_DOUBLE_RES = (SIZE_SCALE >= 1.45)

AMBIENT_BRIGHTNESS = (
    HDR_BASE_BRIGHTNESS if (HDR_MODE and HDR_BASE_BRIGHTNESS is not None) else BRIGHTNESS
)
SCALE_LUT = bytearray(min(255, int(i * AMBIENT_BRIGHTNESS + 0.5)) for i in range(256))

# Nonlinear HDR gain LUT (Q8 fixed-point: 256 == 1.0x full brightness)
# Index 0 uses SCALE_LUT; indices 1..255 curve smoothly from AMBIENT_BRIGHTNESS to HDR_PEAK_BRIGHTNESS
_BASE_Q8 = max(1.0, AMBIENT_BRIGHTNESS * 256.0)
_PEAK_Q8 = max(_BASE_Q8, min(256.0, HDR_PEAK_BRIGHTNESS * 256.0))
HDR_GAIN_Q8 = array.array(
    "H",
    [
        int(round(_BASE_Q8 + (_PEAK_Q8 - _BASE_Q8) * ((i / 255.0) ** 1.65)))
        for i in range(256)
    ],
)

# Precompute Molex +5V active channel sum ceiling
QUIESCENT_MA = int(NUM_LEDS * LED_QUIESCENT_MA + 0.5)
ACTIVE_BUDGET_MA = max(200, MAX_CURRENT_MA - QUIESCENT_MA)
MAX_CHANNEL_SUM = int((ACTIVE_BUDGET_MA * 255) // LED_CHANNEL_MAX_MA)

# =============================================================================
# Simulation Tuning Parameters
# =============================================================================
# Path geometry style:
#   "random", "cycle", "1_sharp_bend", "2_sharp_bends", "smooth_arc", "smooth_scurve",
#   "dual_racing", "closed_loop", "forked_branch", "spiral_coil"
PATH_STYLE = "random"

# Gradient flow direction: "random", "outward", "inward"
GRADIENT_FLOW = "random"

# Chaser ribbon style:
#   "random", "cycle", "normal", "zipper", "split_palette", "contour_stripe"
CHASER_STYLE = "random"

# Completed pattern hold style:
#   "random", "cycle", "steady", "contour_wave"
HOLD_STYLE = "random"

# Transition mode after pattern completion (all zero-black reveal modes):
#   "random", "cycle", "direct_overdraw", "crossfade", "fiery_pull", "fiery_burn",
#   "double_slash", "burning_paper", "retract_unzip", "shatter_drop",
#   "ember_dissolve", "melt_drip"
TRANSITION_MODE = "random"
DISSOLVE_MODE = "random"         # Backward-compatible alias

# Palette selection mode: "cycle", "random"
PALETTE_MODE = "cycle"

# Reveal backdrop brightness multiplier (0.50 to 1.0; 1.0 = full vibrant reveal)
REVEAL_DIM_FACTOR = 1.0

# Animation timing parameters (scaled proportionally for 11x16 vs 21x31/21x32)
LEAD_LINE_SPEED = max(1, int(round(1.0 * SIZE_SCALE)))
CHASER_SPEED = max(1, int(round(1.0 * SIZE_SCALE)))
CHASER_STAGGER_TICKS = 3 if not IS_DOUBLE_RES else 2
PATTERN_HOLD_FRAMES = 16         # Steady hold frames to admire completed tapestry
CONTOUR_HOLD_FRAMES = 28         # Animated breathing contour hold frames
DIRECT_HOLD_FRAMES = 10          # Extra pause before direct overdraw begins
REVEAL_HOLD_FRAMES = 14          # Pause to admire newly uncovered backdrop before live sweep
CROSSFADE_FRAMES = 18            # Smooth crossfade directly into next pattern
SLASH_FRAMES = 5                 # Frames for fiery blade to slash across
PULL_AWAY_FRAMES = 16            # Frames to pull halves off-screen
BURN_AWAY_FRAMES = 20            # Frames for fire front to incinerate old pattern
PAPER_BURN_MAX_FRAMES = 56       # Safety cap for organic burning paper reveal
SHATTER_FRAMES = 22              # Frames for fractured tiles to fall away
DISSOLVE_FRAMES = 22             # Frames for sparkling ember dissolve
MELT_FRAMES = 22                 # Frames for dripping paint melt reveal


# =============================================================================
# Panel Coordinate Mapping
# =============================================================================
def get_pixel_index(x, y):
    """Fast lookup: x in 0..NUM_COLS-1 (left->right), y in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[y * NUM_COLS + x]


# =============================================================================
# Dual Runtime: MicroPython Hardware vs Desktop ANSI Terminal Simulator
# =============================================================================
try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


class MockNeoPixel:
    """Real-time ANSI truecolor terminal simulator matching MicroPython NeoPixel.buf layout."""
    ORDER = (0, 1, 2, 3)

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.last_render_time = 0.0
        self.status_line = ""
        self.cycle_info = ""
        self.power_info = ""
        self.hdr_buf = None
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        try:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()
        except Exception:
            pass

    def __setitem__(self, index, val):
        o = index * 3
        self.buf[o] = val[0]
        self.buf[o + 1] = val[1]
        self.buf[o + 2] = val[2]

    def __getitem__(self, index):
        o = index * 3
        return (self.buf[o], self.buf[o + 1], self.buf[o + 2])

    def set_status(self, status, cycle_info="", power_info="", hdr_buf=None):
        self.status_line = status
        self.cycle_info = cycle_info
        self.power_info = power_info
        self.hdr_buf = hdr_buf

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H\033[1;36m=== LUMITRON: ZIG-ZAG & ARC CHASER (%dx%d, %s) ===\033[0m\033[K\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.cycle_info:
            lines.append("\033[1;33mCycle:  \033[0m %s\033[K\n" % self.cycle_info)
        if self.status_line:
            lines.append("\033[1;32mPhase:  \033[0m %s\033[K\n" % self.status_line)
        else:
            lines.append("\033[K\n")
        if self.power_info:
            lines.append("\033[1;35mPower:  \033[0m %s\033[K\n" % self.power_info)

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\n")

        inv_b = 1.0 / max(0.01, AMBIENT_BRIGHTNESS)
        buf = self.buf
        hdr = self.hdr_buf if HDR_MODE else None
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d   |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                p = row_off + col
                bo = IDX_FLAT[p] * 3
                r, g, b = buf[bo], buf[bo + 1], buf[bo + 2]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                else:
                    hb = hdr[p] if hdr is not None else 0
                    if hb >= HDR_EFFECT_THRESHOLD:
                        # Show HDR specular edge pixels with bright glyph & luminance boost
                        peak_scale = max(1.0, 255.0 / max(1, max(r, g, b)))
                        cr = min(255, int(r * peak_scale))
                        cg = min(255, int(g * peak_scale))
                        cb = min(255, int(b * peak_scale))
                        glyph = "@@" if hb >= 190 else "**"
                        row_str.append("\033[1;38;2;%d;%d;%dm%s\033[0m" % (cr, cg, cb, glyph))
                    else:
                        cr = min(255, int(r * inv_b))
                        cg = min(255, int(g * inv_b))
                        cb = min(255, int(b * inv_b))
                        row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\n")
        lines.append("Press Ctrl+C to stop simulation.\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


# Initialize hardware NeoPixel strip or terminal simulator
if IS_MICROPYTHON:
    _pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(_pin, NUM_LEDS)
else:
    np = MockNeoPixel(None, NUM_LEDS)

# Detect NeoPixel raw buffer channel offsets (GRB on WS2812 -> R=1, G=0, B=2)
NP_BUF = np.buf
R_OFF = np.ORDER[0]
G_OFF = np.ORDER[1]
B_OFF = np.ORDER[2]


def sleep_ms(ms):
    """Sleep millisecond helper compatible with both runtimes."""
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def ticks_ms():
    """Return monotonic millisecond timestamp."""
    if IS_MICROPYTHON:
        return time.ticks_ms()
    return int(time.time() * 1000.0)


def ticks_diff(t1, t0):
    """Compute difference between millisecond timestamps."""
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    return t1 - t0


def wait_frame(frame_start):
    """Pace frame loop to FRAME_DELAY_MS accounting for render time."""
    elapsed = ticks_diff(ticks_ms(), frame_start)
    wait = FRAME_DELAY_MS - elapsed
    if wait > 0:
        sleep_ms(wait)


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


# =============================================================================
# High-Speed Flat-Buffer Kernels (Viper -> Native -> Pure Python)
# =============================================================================
def _flush_hdr_py(params, bufs):
    """Flush flat RGB buffer + per-pixel HDR boost to NeoPixel.buf and tally SDR/HDR channel sums."""
    n = params[0]
    r_off = params[1]
    g_off = params[2]
    b_off = params[3]
    hdr_on = params[5]
    src = bufs[0]
    hdr = bufs[1]
    sl = bufs[2]
    gain_lut = bufs[3]
    idx_b = bufs[4]
    nb = bufs[5]

    sdr_sum = 0
    hdr_sum = 0
    eff_thr = HDR_EFFECT_THRESHOLD
    p = 0
    s = 0
    while p < n:
        vr = src[s]
        vg = src[s + 1]
        vb = src[s + 2]
        hb = hdr[p] if hdr_on else 0
        if hb == 0:
            or_ = sl[vr]
            og_ = sl[vg]
            ob_ = sl[vb]
            sdr_sum += or_ + og_ + ob_
        else:
            g = gain_lut[hb]
            or_ = (vr * g + 128) >> 8
            og_ = (vg * g + 128) >> 8
            ob_ = (vb * g + 128) >> 8
            if or_ > 255:
                or_ = 255
            if og_ > 255:
                og_ = 255
            if ob_ > 255:
                ob_ = 255
            if hb >= eff_thr:
                hdr_sum += or_ + og_ + ob_
            else:
                sdr_sum += or_ + og_ + ob_
        bo = idx_b[p]
        nb[bo + r_off] = or_
        nb[bo + g_off] = og_
        nb[bo + b_off] = ob_
        p += 1
        s += 3
    params[4] = sdr_sum
    params[6] = hdr_sum


def _scale_np_py(params, bufs):
    """
    Proportional per-frame Automatic Current Limiter (ACL) scaling on active NeoPixel bytes.
    When hdr_only=1, scales only high-energy HDR effect pixels (>= HDR_EFFECT_THRESHOLD)
    so ambient tapestries and their subtle pattern HDR stay rock-steady.
    """
    n = params[0]
    lim_q8 = params[1]
    hdr_only = params[2]
    eff_thr = HDR_EFFECT_THRESHOLD
    min_val = 1 if hdr_only else 0
    idx_b = bufs[0]
    hdr = bufs[1]
    nb = bufs[2]

    p = 0
    while p < n:
        if hdr_only == 0 or hdr[p] >= eff_thr:
            bo = idx_b[p]
            c0 = nb[bo]
            c1 = nb[bo + 1]
            c2 = nb[bo + 2]
            if c0 > 0:
                v0 = (c0 * lim_q8) >> 8
                nb[bo] = v0 if v0 > 0 else min_val
            if c1 > 0:
                v1 = (c1 * lim_q8) >> 8
                nb[bo + 1] = v1 if v1 > 0 else min_val
            if c2 > 0:
                v2 = (c2 * lim_q8) >> 8
                nb[bo + 2] = v2 if v2 > 0 else min_val
        p += 1


def _crossfade_py(params, bufs):
    """Crossfade flat RGB buffers src_a -> src_b into dst by Q8 factor t_q8."""
    n = params[0]
    t_q8 = params[1]
    inv_t = 256 - t_q8
    src_a = bufs[0]
    src_b = bufs[1]
    dst = bufs[2]

    s = 0
    end = n * 3
    while s < end:
        dst[s] = (src_a[s] * inv_t + src_b[s] * t_q8 + 128) >> 8
        s += 1


def _build_kernels():
    """Use @micropython.native on MicroPython (safe, ~1.2ms for 672px, zero Xtensa viper crash risk)."""
    if not IS_MICROPYTHON:
        return _flush_hdr_py, _scale_np_py, _crossfade_py, "python"

    try:
        import micropython

        return (
            micropython.native(_flush_hdr_py),
            micropython.native(_scale_np_py),
            micropython.native(_crossfade_py),
            "native",
        )
    except Exception:
        return _flush_hdr_py, _scale_np_py, _crossfade_py, "python"


_FLUSH_KERNEL, _SCALE_NP_KERNEL, _CROSSFADE_KERNEL, KERNEL_MODE = _build_kernels()

# Pre-allocated reusable flat buffers (row-major: offset = (y * NUM_COLS + x) * 3)
_CANVAS_BUF = bytearray(NUM_PIXELS * 3)
_BASE_BUF = bytearray(NUM_PIXELS * 3)
_WORK_BUF = bytearray(NUM_PIXELS * 3)
_BG_BUF = bytearray(NUM_PIXELS * 3)
_CANVAS_HDR_BUF = bytearray(NUM_PIXELS)
_BASE_HDR_BUF = bytearray(NUM_PIXELS)
_BG_HDR_BUF = bytearray(NUM_PIXELS)
_HDR_BUF = bytearray(NUM_PIXELS)
_ZERO_HDR_BUF = bytearray(NUM_PIXELS)

_FLUSH_PARAMS = array.array("i", [NUM_PIXELS, R_OFF, G_OFF, B_OFF, 0, 1 if HDR_MODE else 0, 0])
_SCALE_PARAMS = array.array("i", [NUM_PIXELS, 256, 0])
_CROSSFADE_PARAMS = array.array("i", [NUM_PIXELS, 0])


def clear_hdr_buf(buf=_HDR_BUF):
    """Fast zero-fill of a per-pixel HDR intensity buffer."""
    buf[:] = _ZERO_HDR_BUF


def show_flat_buffer(buf, status="", cycle_info="", hdr_buf=None):
    """
    Write flat RGB bytearray + optional HDR boost directly into NeoPixel.buf,
    enforcing the Molex +5V MAX_CURRENT_MA budget every single frame.
    HDR-selective ACL throttles only HDR specular highlights when needed so
    the ambient tapestry never flickers or drops below minimum luminance.
    """
    use_hdr = HDR_MODE and (hdr_buf is not None)
    _FLUSH_PARAMS[5] = 1 if use_hdr else 0
    active_hdr = hdr_buf if use_hdr else _ZERO_HDR_BUF

    _FLUSH_KERNEL(_FLUSH_PARAMS, (buf, active_hdr, SCALE_LUT, HDR_GAIN_Q8, IDX_BUF_U16, NP_BUF))
    sdr_sum = _FLUSH_PARAMS[4]
    hdr_sum = _FLUSH_PARAMS[6]
    total_sum = sdr_sum + hdr_sum

    limited = False
    eff_sum = total_sum
    if total_sum > MAX_CHANNEL_SUM:
        if hdr_sum > 0 and sdr_sum < MAX_CHANNEL_SUM:
            hdr_budget = MAX_CHANNEL_SUM - sdr_sum
            lim_q8 = (hdr_budget * 256) // hdr_sum
            if lim_q8 < 1:
                lim_q8 = 1
            _SCALE_PARAMS[1] = lim_q8
            _SCALE_PARAMS[2] = 1
            _SCALE_NP_KERNEL(_SCALE_PARAMS, (IDX_BUF_U16, active_hdr, NP_BUF))
            eff_sum = sdr_sum + ((hdr_sum * lim_q8) >> 8)
        else:
            lim_q8 = (MAX_CHANNEL_SUM * 256) // total_sum
            if lim_q8 < 1:
                lim_q8 = 1
            _SCALE_PARAMS[1] = lim_q8
            _SCALE_PARAMS[2] = 0
            _SCALE_NP_KERNEL(_SCALE_PARAMS, (IDX_BUF_U16, active_hdr, NP_BUF))
            eff_sum = (total_sum * lim_q8) >> 8
        limited = True

    if not IS_MICROPYTHON:
        est_ma = QUIESCENT_MA + (eff_sum * LED_CHANNEL_MAX_MA) / 255.0
        acl_tag = " [ACL]" if limited else ""
        hdr_tag = "ON" if HDR_MODE else "OFF"
        power_info = "HDR: %s | Est: %.2fA / %.2fA%s" % (
            hdr_tag, est_ma / 1000.0, MAX_CURRENT_MA / 1000.0, acl_tag
        )
        np.set_status(status, cycle_info, power_info, active_hdr if use_hdr else None)

    np.write()


# =============================================================================
# Color Math & Gradient Interpolation Helpers
# =============================================================================
def lerp_color(c1, c2, t):
    """Linearly interpolate between two RGB tuples by factor t (0.0 to 1.0)."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def scale_color(c, factor):
    """Scale RGB tuple by factor while preserving non-black minimum luminance."""
    if factor >= 0.999:
        return c
    r = int(c[0] * factor + 0.5)
    g = int(c[1] * factor + 0.5)
    b = int(c[2] * factor + 0.5)
    # Keep brightest channel high enough to stay non-zero even at BRIGHTNESS=0.02
    mx = max(r, g, b)
    if 0 < mx < 32:
        boost = 32.0 / mx
        r = min(255, int(r * boost + 0.5))
        g = min(255, int(g * boost + 0.5))
        b = min(255, int(b * boost + 0.5))
    return (r, g, b)


def get_gradient_color(palette_colors, t):
    """
    Interpolates a continuous smooth gradient color from palette_colors for t in [0.0, 1.0].
    Uses cosine-eased interpolation between color stops for silky, gradual transitions.
    """
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    n = len(palette_colors)
    if n == 1:
        return palette_colors[0]

    pos = t * (n - 1)
    idx = int(pos)
    if idx >= n - 1:
        return palette_colors[-1]

    frac = pos - idx
    smooth_frac = 0.5 * (1.0 - math.cos(frac * math.pi))
    return lerp_color(palette_colors[idx], palette_colors[idx + 1], smooth_frac)


def ping_pong(u):
    """Continuous triangle wave mapping any real u into [0.0, 1.0] with no wrap seam."""
    m = u % 2.0
    return m if m <= 1.0 else (2.0 - m)


# =============================================================================
# Curated Smooth Gradient Chromatic Spectrums
# =============================================================================
PALETTES = [
    {
        "name": "Cyberpunk Neon",
        "colors": [
            (0, 240, 255),
            (0, 140, 255),
            (90, 30, 255),
            (170, 10, 245),
            (255, 10, 160),
            (255, 70, 70),
            (255, 185, 0),
        ]
    },
    {
        "name": "Sunset Horizon",
        "colors": [
            (75, 10, 145),
            (160, 15, 130),
            (230, 25, 75),
            (255, 70, 40),
            (255, 125, 15),
            (255, 185, 0),
            (255, 230, 60),
        ]
    },
    {
        "name": "Bioluminescent Abyss",
        "colors": [
            (5, 20, 115),
            (10, 75, 215),
            (0, 140, 255),
            (0, 215, 240),
            (0, 245, 180),
            (45, 255, 130),
            (135, 255, 55),
        ]
    },
    {
        "name": "Solar Synthwave",
        "colors": [
            (70, 10, 110),
            (135, 10, 210),
            (230, 10, 135),
            (255, 75, 20),
            (255, 140, 0),
            (255, 205, 0),
            (255, 245, 50),
        ]
    },
    {
        "name": "Emerald Matrix",
        "colors": [
            (5, 45, 25),
            (10, 95, 45),
            (0, 165, 70),
            (20, 225, 115),
            (80, 255, 55),
            (165, 255, 20),
            (235, 225, 0),
        ]
    },
    {
        "name": "Outrun 80s Arcade",
        "colors": [
            (15, 15, 110),
            (65, 20, 225),
            (145, 15, 240),
            (255, 15, 140),
            (255, 80, 40),
            (255, 140, 0),
            (255, 225, 10),
        ]
    },
    {
        "name": "Amethyst Flame",
        "colors": [
            (60, 5, 80),
            (120, 15, 175),
            (170, 30, 235),
            (230, 20, 160),
            (230, 20, 50),
            (255, 95, 15),
            (255, 185, 20),
        ]
    },
    {
        "name": "Dreamscape Pop",
        "colors": [
            (10, 30, 140),
            (20, 105, 240),
            (0, 210, 210),
            (55, 235, 160),
            (245, 215, 55),
            (255, 135, 85),
            (235, 45, 155),
        ]
    },
    {
        "name": "Matcha & Taro",
        "colors": [
            (65, 25, 95),
            (120, 45, 165),
            (170, 90, 210),
            (225, 190, 135),
            (235, 175, 45),
            (95, 200, 65),
            (20, 115, 45),
        ]
    },
    {
        "name": "Nordic Frost",
        "colors": [
            (5, 20, 90),
            (15, 50, 160),
            (50, 120, 230),
            (0, 195, 240),
            (105, 230, 255),
            (125, 245, 215),
            (195, 235, 255),
        ]
    },
    {
        "name": "Desert Mirage",
        "colors": [
            (70, 25, 15),
            (160, 40, 25),
            (225, 60, 30),
            (255, 125, 15),
            (245, 180, 20),
            (230, 190, 95),
            (20, 185, 170),
        ]
    },
    {
        "name": "Sakura Bloom",
        "colors": [
            (65, 10, 55),
            (130, 20, 95),
            (220, 30, 125),
            (255, 70, 160),
            (255, 120, 135),
            (255, 175, 80),
            (80, 210, 90),
        ]
    },
    {
        "name": "Earthy Autumn",
        "colors": [
            (55, 20, 15),
            (140, 25, 25),
            (210, 40, 20),
            (240, 90, 15),
            (250, 160, 10),
            (220, 185, 25),
            (35, 130, 40),
        ]
    },
    {
        "name": "Cosmic Nebula",
        "colors": [
            (20, 5, 70),
            (50, 15, 130),
            (105, 55, 235),
            (165, 30, 240),
            (230, 25, 175),
            (0, 220, 210),
            (255, 215, 25),
        ]
    },
]


def pick_contrasting_palette(exclude_palettes):
    """Pick a palette that differs from any in exclude_palettes."""
    excluded_names = set(p["name"] for p in exclude_palettes if p is not None)
    candidates = [p for p in PALETTES if p["name"] not in excluded_names]
    if not candidates:
        candidates = PALETTES
    return random.choice(candidates)


# =============================================================================
# Geometric Line, Curve, Loop, Fork & Spiral Generation
# =============================================================================
ALL_PATH_STYLES = [
    "1_sharp_bend",
    "2_sharp_bends",
    "smooth_arc",
    "smooth_scurve",
    "dual_racing",
    "closed_loop",
    "forked_branch",
    "spiral_coil",
]

ALL_CHASER_STYLES = [
    "normal",
    "zipper",
    "split_palette",
    "contour_stripe",
]

ALL_HOLD_STYLES = [
    "steady",
    "contour_wave",
]

ALL_TRANSITIONS = [
    "direct_overdraw",
    "crossfade",
    "fiery_pull",
    "fiery_burn",
    "double_slash",
    "burning_paper",
    "retract_unzip",
    "shatter_drop",
    "ember_dissolve",
    "melt_drip",
]


def _rx(a, b):
    """Map an 11-column coordinate range [a, b] proportionally to NUM_COLS."""
    lo = max(0, min(NUM_COLS - 1, int(round(a * X_SCALE))))
    hi = max(lo, min(NUM_COLS - 1, int(round(b * X_SCALE))))
    return random.randint(lo, hi)


def _ry(a, b):
    """Map a 16-row coordinate range [a, b] proportionally to NUM_ROWS."""
    lo = max(0, min(NUM_ROWS - 1, int(round(a * Y_SCALE))))
    hi = max(lo, min(NUM_ROWS - 1, int(round(b * Y_SCALE))))
    return random.randint(lo, hi)


def _dedup_pts(pts):
    dedup = []
    for pt in pts:
        if not dedup or dedup[-1] != pt:
            dedup.append(pt)
    return dedup


def bresenham_line(x0, y0, x1, y1):
    """Bresenham's line algorithm returning list of integer grid points."""
    points = []
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    curr_x, curr_y = x0, y0
    while True:
        points.append((curr_x, curr_y))
        if curr_x == x1 and curr_y == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            curr_x += sx
        if e2 < dx:
            err += dx
            curr_y += sy
    return points


def connect_sample_pts(sample_pts):
    """Connect sampled integer points with Bresenham segments and deduplicate."""
    if not sample_pts:
        return [(0, 0)]
    dense = []
    for i in range(len(sample_pts) - 1):
        seg = bresenham_line(
            sample_pts[i][0], sample_pts[i][1], sample_pts[i + 1][0], sample_pts[i + 1][1]
        )
        if dense:
            dense.extend(seg[1:])
        else:
            dense.extend(seg)
    return _dedup_pts(dense if dense else sample_pts)


def bezier_curve(ctrl_pts, num_steps=None):
    """Evaluates Bezier curve and connects sample points with Bresenham segments."""
    if num_steps is None:
        num_steps = max(28, int(round(28 * SIZE_SCALE)))

    sample_pts = []
    n = len(ctrl_pts) - 1
    for step in range(num_steps + 1):
        t = step / float(num_steps)
        if n == 2:
            it = 1.0 - t
            x = it * it * ctrl_pts[0][0] + 2.0 * it * t * ctrl_pts[1][0] + t * t * ctrl_pts[2][0]
            y = it * it * ctrl_pts[0][1] + 2.0 * it * t * ctrl_pts[1][1] + t * t * ctrl_pts[2][1]
        elif n == 3:
            it = 1.0 - t
            it2 = it * it
            t2 = t * t
            x = (
                (it2 * it) * ctrl_pts[0][0]
                + 3.0 * it2 * t * ctrl_pts[1][0]
                + 3.0 * it * t2 * ctrl_pts[2][0]
                + (t2 * t) * ctrl_pts[3][0]
            )
            y = (
                (it2 * it) * ctrl_pts[0][1]
                + 3.0 * it2 * t * ctrl_pts[1][1]
                + 3.0 * it * t2 * ctrl_pts[2][1]
                + (t2 * t) * ctrl_pts[3][1]
            )
        else:
            x, y = ctrl_pts[0]

        ix = max(0, min(NUM_COLS - 1, int(round(x))))
        iy = max(0, min(NUM_ROWS - 1, int(round(y))))
        if not sample_pts or sample_pts[-1] != (ix, iy):
            sample_pts.append((ix, iy))

    return connect_sample_pts(sample_pts)


def generate_lead_paths(chosen_style=None):
    """
    Generates one or more aesthetically pleasing lead paths proportionally scaled
    across NUM_COLS x NUM_ROWS.
    Returns (display_name, [(pts, start_tick), ...]).
    """
    if chosen_style in ALL_PATH_STYLES:
        mode = chosen_style
    else:
        mode = random.choice(ALL_PATH_STYLES)

    if mode == "1_sharp_bend":
        if random.random() < 0.6:
            y0, y2 = (0, NUM_ROWS - 1) if random.random() < 0.5 else (NUM_ROWS - 1, 0)
            x0 = _rx(1, 3)
            x1 = _rx(8, 10) if random.random() < 0.5 else _rx(0, 2)
            if x1 == x0:
                x1 = NUM_COLS - 1 - x0
            y1 = _ry(5, 10)
            x2 = _rx(1, 3) if x1 > (NUM_COLS // 2) else _rx(8, 10)
            pts = bresenham_line(x0, y0, x1, y1)[:-1] + bresenham_line(x1, y1, x2, y2)
        else:
            x0, x2 = (0, NUM_COLS - 1) if random.random() < 0.5 else (NUM_COLS - 1, 0)
            y0 = _ry(2, 5)
            y1 = _ry(11, 15)
            x1 = _rx(3, 7)
            y2 = _ry(2, 5)
            pts = bresenham_line(x0, y0, x1, y1)[:-1] + bresenham_line(x1, y1, x2, y2)
        return "1 Sharp Bend", [(_dedup_pts(pts), 0)]

    elif mode == "2_sharp_bends":
        if random.random() < 0.65:
            y0, y3 = (0, NUM_ROWS - 1) if random.random() < 0.5 else (NUM_ROWS - 1, 0)
            x0 = _rx(1, 3)
            x1 = _rx(8, 10)
            y1 = _ry(4, 7) if y0 < y3 else _ry(8, 11)
            x2 = _rx(0, 2)
            y2 = _ry(8, 11) if y0 < y3 else _ry(4, 7)
            x3 = _rx(8, 10)
            pts = (
                bresenham_line(x0, y0, x1, y1)[:-1]
                + bresenham_line(x1, y1, x2, y2)[:-1]
                + bresenham_line(x2, y2, x3, y3)
            )
        else:
            x0, x3 = (0, NUM_COLS - 1) if random.random() < 0.5 else (NUM_COLS - 1, 0)
            y0 = _ry(2, 5)
            y1 = _ry(11, 15)
            x1 = _rx(3, 5)
            y2 = _ry(1, 4)
            x2 = _rx(6, 8)
            y3 = _ry(11, 15)
            pts = (
                bresenham_line(x0, y0, x1, y1)[:-1]
                + bresenham_line(x1, y1, x2, y2)[:-1]
                + bresenham_line(x2, y2, x3, y3)
            )
        return "2 Sharp Bends", [(_dedup_pts(pts), 0)]

    elif mode == "smooth_arc":
        if random.random() < 0.55:
            y0, y2 = (0, NUM_ROWS - 1) if random.random() < 0.5 else (NUM_ROWS - 1, 0)
            x0 = _rx(1, 4)
            x2 = _rx(1, 4)
            pad = int(round(2.0 * X_SCALE))
            if random.random() < 0.5:
                x1 = random.randint(NUM_COLS - pad, NUM_COLS + pad)
            else:
                x1 = random.randint(-pad, pad)
            y1 = _ry(5, 10)
            pts = bezier_curve([(x0, y0), (x1, y1), (x2, y2)])
        else:
            p0 = (0, _ry(2, 6)) if random.random() < 0.5 else (NUM_COLS - 1, _ry(2, 6))
            p2 = (NUM_COLS - 1 - p0[0], _ry(9, 14))
            p1 = (_rx(2, 8), _ry(0, 3) if random.random() < 0.5 else _ry(12, 15))
            pts = bezier_curve([p0, p1, p2])
        return "Smooth Arc", [(pts, 0)]

    elif mode == "smooth_scurve":
        y0, y3 = (0, NUM_ROWS - 1) if random.random() < 0.5 else (NUM_ROWS - 1, 0)
        pad1 = int(round(1.0 * X_SCALE))
        pad2 = int(round(2.0 * X_SCALE))
        p0 = (_rx(1, 3), y0)
        p1 = (
            random.randint(NUM_COLS - pad2, NUM_COLS + pad1),
            _ry(3, 6) if y0 < y3 else _ry(9, 12),
        )
        p2 = (
            random.randint(-pad1, pad2),
            _ry(9, 12) if y0 < y3 else _ry(3, 6),
        )
        p3 = (_rx(7, 10), y3)
        pts = bezier_curve([p0, p1, p2, p3])
        return "Smooth S-Curve", [(pts, 0)]

    elif mode == "dual_racing":
        # Two lead lines racing from opposite edges/corners so their BFS ribbons collide
        if random.random() < 0.5:
            p_a = bezier_curve([
                (_rx(0, 2), 0),
                (_rx(2, 5), _ry(5, 10)),
                (_rx(0, 3), NUM_ROWS - 1),
            ])
            p_b = bezier_curve([
                (_rx(8, 10), NUM_ROWS - 1),
                (_rx(5, 8), _ry(5, 10)),
                (_rx(7, 10), 0),
            ])
        else:
            p_a = bezier_curve([
                (0, _ry(0, 4)),
                (_rx(3, 7), _ry(3, 7)),
                (NUM_COLS - 1, _ry(1, 5)),
            ])
            p_b = bezier_curve([
                (NUM_COLS - 1, _ry(11, 15)),
                (_rx(3, 7), _ry(8, 12)),
                (0, _ry(10, 14)),
            ])
        return "Dual Racing Lines", [(p_a, 0), (p_b, 0)]

    elif mode == "closed_loop":
        # Closed oval or diamond centered in the panel -- fills both inward and outward
        cx = _rx(4, 6)
        cy = _ry(6, 9)
        rx = max(2.2, random.uniform(2.6, 3.6) * X_SCALE)
        ry = max(3.0, random.uniform(3.6, 5.2) * Y_SCALE)
        shape = random.choice(["oval", "diamond"])
        sample = []
        if shape == "oval":
            steps = max(24, int(round(28 * SIZE_SCALE)))
            start_ang = random.uniform(0.0, 2.0 * math.pi)
            direction = 1.0 if random.random() < 0.5 else -1.0
            for i in range(steps + 1):
                ang = start_ang + direction * (2.0 * math.pi * i / float(steps))
                ix = max(0, min(NUM_COLS - 1, int(round(cx + rx * math.cos(ang)))))
                iy = max(0, min(NUM_ROWS - 1, int(round(cy + ry * math.sin(ang)))))
                if not sample or sample[-1] != (ix, iy):
                    sample.append((ix, iy))
            pts = connect_sample_pts(sample)
            return "Closed Oval Loop", [(pts, 0)]
        else:
            top = (cx, min(NUM_ROWS - 1, int(round(cy + ry))))
            right = (min(NUM_COLS - 1, int(round(cx + rx))), cy)
            bot = (cx, max(0, int(round(cy - ry))))
            left = (max(0, int(round(cx - rx))), cy)
            corners = [top, right, bot, left]
            rot = random.randint(0, 3)
            corners = corners[rot:] + corners[:rot]
            corners.append(corners[0])
            pts = connect_sample_pts(corners)
            return "Closed Diamond Loop", [(pts, 0)]

    elif mode == "forked_branch":
        # Single lead trunk enters from an edge, forks cleanly into two diverging branches
        if random.random() < 0.65:
            y0, y_end = (0, NUM_ROWS - 1) if random.random() < 0.5 else (NUM_ROWS - 1, 0)
            x0 = _rx(4, 6)
            jx = _rx(4, 6)
            jy = _ry(5, 7) if y0 < y_end else _ry(8, 10)
            trunk = bezier_curve([(x0, y0), (_rx(3, 7), (y0 + jy) // 2), (jx, jy)])
            b_left = bezier_curve([(jx, jy), (_rx(1, 3), (jy + y_end) // 2), (_rx(0, 2), y_end)])
            b_right = bezier_curve([(jx, jy), (_rx(7, 9), (jy + y_end) // 2), (_rx(8, 10), y_end)])
        else:
            x0, x_end = (0, NUM_COLS - 1) if random.random() < 0.5 else (NUM_COLS - 1, 0)
            y0 = _ry(6, 9)
            jx = _rx(3, 5) if x0 < x_end else _rx(5, 7)
            jy = _ry(6, 9)
            trunk = bezier_curve([(x0, y0), ((x0 + jx) // 2, _ry(5, 10)), (jx, jy)])
            b_left = bezier_curve([(jx, jy), ((jx + x_end) // 2, _ry(10, 14)), (x_end, _ry(12, 15))])
            b_right = bezier_curve([(jx, jy), ((jx + x_end) // 2, _ry(1, 5)), (x_end, _ry(0, 3))])

        fork_tick = max(1, (len(trunk) - 1) // max(1, LEAD_LINE_SPEED))
        return "Forked Y-Branch", [(trunk, 0), (b_left[1:], fork_tick), (b_right[1:], fork_tick)]

    else:
        # Smooth Archimedean spiral unwinding from center toward outer edge
        cx = (NUM_COLS - 1) * 0.5 + random.uniform(-0.8, 0.8) * X_SCALE
        cy = (NUM_ROWS - 1) * 0.5 + random.uniform(-1.0, 1.0) * Y_SCALE
        turns = random.uniform(1.35, 1.85)
        start_ang = random.uniform(0.0, 2.0 * math.pi)
        direction = 1.0 if random.random() < 0.5 else -1.0
        max_rx = NUM_COLS * 0.48
        max_ry = NUM_ROWS * 0.48
        steps = max(36, int(round(44 * SIZE_SCALE)))
        sample = []
        for i in range(steps + 1):
            frac = i / float(steps)
            ang = start_ang + direction * (2.0 * math.pi * turns * frac)
            ix = max(0, min(NUM_COLS - 1, int(round(cx + max_rx * frac * math.cos(ang)))))
            iy = max(0, min(NUM_ROWS - 1, int(round(cy + max_ry * frac * math.sin(ang)))))
            if not sample or sample[-1] != (ix, iy):
                sample.append((ix, iy))
        pts = connect_sample_pts(sample)
        if random.random() < 0.35:
            pts.reverse()
        return "Spiral Coil", [(pts, 0)]


# =============================================================================
# O(N) Multi-Source BFS Track Builder (Supports All Geometries & Chaser Modes)
# =============================================================================
def _compute_pattern_hdr(rgb, frac, is_lead, use_stripe, level, wave_cycles):
    """
    Compute subtle per-track ambient HDR luminance (0..HDR_PATTERN_MAX) to give
    completed tapestries organic depth and brightness variety without stealing
    punch from transient HDR edge/fire effects (>= HDR_EFFECT_THRESHOLD).
    """
    lum = (rgb[0] * 77 + rgb[1] * 150 + rgb[2] * 29) >> 8
    lum_lift = (lum * 18) >> 8
    if is_lead:
        relief = 24
    elif use_stripe:
        rem = level % 3
        relief = 0 if rem == 0 else (26 if rem == 1 else 10)
    else:
        relief = int(24.0 * 0.5 * (1.0 + math.cos(frac * math.pi * wave_cycles)))
    val = lum_lift + relief
    return HDR_PATTERN_MAX if val > HDR_PATTERN_MAX else (0 if val < 0 else val)


def build_parallel_tracks(lead_paths, palette, flow_mode="outward", chaser_style="normal", alt_palette=None):
    """
    O(NUM_PIXELS) multi-source BFS construction of Lead Line(s) and parallel hugger chasers.
    Supports single paths, dual racing paths, closed loops, forked branches, and spirals.
    Returns (tracks, layer_groups) where layer_groups enables fast O(N) contour wave animation.
    """
    cols = NUM_COLS
    rows = NUM_ROWS

    # Flatten all seed points with tangent, path_id, and lead arrival order
    seed_x = []
    seed_y = []
    seed_tx = []
    seed_ty = []
    seed_pid = []
    seed_order = []

    visited = bytearray(NUM_PIXELS)
    near_seed = array.array("H", [0] * NUM_PIXELS)
    frontier = []
    vis_count = 0

    for pid, (pts, start_tick) in enumerate(lead_paths):
        n_pts = len(pts)
        for i in range(n_pts):
            px, py = pts[i]
            if i < n_pts - 1:
                tx = pts[i + 1][0] - px
                ty = pts[i + 1][1] - py
            elif i > 0:
                tx = px - pts[i - 1][0]
                ty = py - pts[i - 1][1]
            else:
                tx, ty = 0, 1
            s_idx = len(seed_x)
            seed_x.append(px)
            seed_y.append(py)
            seed_tx.append(tx)
            seed_ty.append(ty)
            seed_pid.append(pid)
            seed_order.append(start_tick * LEAD_LINE_SPEED + i)

            p = py * cols + px
            if not visited[p]:
                visited[p] = 1
                near_seed[p] = s_idx
                frontier.append(p)
                vis_count += 1

    # BFS outward from all lead paths simultaneously
    layers = []
    while vis_count < NUM_PIXELS:
        next_layer = []
        for p in frontier:
            x = p % cols
            y = p // cols
            ns = near_seed[p]
            if x > 0:
                np_i = p - 1
                if not visited[np_i]:
                    visited[np_i] = 1
                    near_seed[np_i] = ns
                    next_layer.append(np_i)
            if x + 1 < cols:
                np_i = p + 1
                if not visited[np_i]:
                    visited[np_i] = 1
                    near_seed[np_i] = ns
                    next_layer.append(np_i)
            if y > 0:
                np_i = p - cols
                if not visited[np_i]:
                    visited[np_i] = 1
                    near_seed[np_i] = ns
                    next_layer.append(np_i)
            if y + 1 < rows:
                np_i = p + cols
                if not visited[np_i]:
                    visited[np_i] = 1
                    near_seed[np_i] = ns
                    next_layer.append(np_i)

        if not next_layer:
            for p in range(NUM_PIXELS):
                if not visited[p]:
                    visited[p] = 1
                    near_seed[p] = 0
                    next_layer.append(p)

        vis_count += len(next_layer)
        layers.append(next_layer)
        frontier = next_layer

    max_level = max(1, len(layers))
    tracks = []
    layer_groups = []

    use_split = (chaser_style == "split_palette")
    use_zipper = (chaser_style == "zipper")
    use_stripe = (chaser_style == "contour_stripe")
    wave_cycles = random.uniform(1.5, 3.0)
    pal_a = palette["colors"]
    pal_b = alt_palette["colors"] if (alt_palette is not None) else list(reversed(pal_a))

    lead_t = 0.0 if flow_mode == "outward" else 1.0
    lead_color_a = get_gradient_color(pal_a, lead_t)
    lead_color_b = get_gradient_color(pal_b, lead_t)

    # Create lead-line track(s)
    for pid, (pts, start_tick) in enumerate(lead_paths):
        if not pts:
            continue
        is_alt = (use_split and len(lead_paths) == 2 and pid == 1)
        lc = lead_color_b if is_alt else lead_color_a
        ls = lerp_color(lc, (255, 255, 255), 0.45)
        l_hdr = _compute_pattern_hdr(lc, 0.0, True, use_stripe, 0, wave_cycles)
        offs = array.array("H", [(py * cols + px) * 3 for (px, py) in pts])
        tracks.append({
            "offsets": offs,
            "color": lc,
            "shoulder": ls,
            "hdr": l_hdr,
            "head_idx": -1,
            "lit_upto": -1,
            "start_tick": start_tick,
            "speed": LEAD_LINE_SPEED,
            "level": 0,
            "done": False,
        })
        layer_groups.append((offs, lead_t, is_alt, 1.0, 0.0, True, 0, wave_cycles))

    stagger_acc = CHASER_STAGGER_TICKS
    dual_mode = (len(lead_paths) == 2)

    for lvl_idx, layer_cells in enumerate(layers):
        level = lvl_idx + 1
        frac = level / float(max_level)
        t_val = frac if flow_mode == "outward" else (1.0 - frac)

        # Topographic contour pinstripe modulation every 3rd layer
        stripe_dim = 0.62 if (use_stripe and (level % 3 == 0)) else 1.0

        # Group layer cells into left/right (and per racing path in dual_racing)
        buckets = {}
        for p in layer_cells:
            x = p % cols
            y = p // cols
            ns = near_seed[p]
            vx = x - seed_x[ns]
            vy = y - seed_y[ns]
            d_sq = vx * vx + vy * vy
            cross = seed_tx[ns] * vy - seed_ty[ns] * vx
            side = 0 if cross >= 0 else 1
            b_pid = seed_pid[ns] if dual_mode else 0
            b_key = (b_pid, side)
            # Pack sort key (seed_order, d_sq) as single int for fast MicroPython sort
            key = (seed_order[ns] << 12) + (d_sq if d_sq < 4095 else 4095)
            lst = buckets.get(b_key)
            if lst is None:
                buckets[b_key] = [(key, p * 3)]
            else:
                lst.append((key, p * 3))

        for (b_pid, side), items in buckets.items():
            items.sort()
            # Zipper mode: alternate forward & reverse sweep across layers
            if use_zipper and ((level + side) & 1):
                items.reverse()

            is_alt = use_split and ((b_pid == 1) if dual_mode else (side == 1))
            base_col = get_gradient_color(pal_b if is_alt else pal_a, t_val)
            layer_color = scale_color(base_col, stripe_dim)
            layer_shoulder = lerp_color(layer_color, (255, 255, 255), 0.45)
            layer_hdr = _compute_pattern_hdr(layer_color, frac, False, use_stripe, level, wave_cycles)

            offs = array.array("H", [item[1] for item in items])
            tracks.append({
                "offsets": offs,
                "color": layer_color,
                "shoulder": layer_shoulder,
                "hdr": layer_hdr,
                "head_idx": -1,
                "lit_upto": -1,
                "start_tick": stagger_acc,
                "speed": CHASER_SPEED,
                "level": level,
                "done": False,
            })
            layer_groups.append((offs, t_val, is_alt, stripe_dim, frac, False, level, wave_cycles))

        stagger_acc += CHASER_STAGGER_TICKS

    return tracks, layer_groups


def rasterize_tracks(tracks, dst_buf, dst_hdr=None, dim_factor=1.0):
    """Write a completed pattern's track colors (and optional subtle HDR map) into flat buffers."""
    for t in tracks:
        cr, cg, cb = scale_color(t["color"], dim_factor)
        chdr = t["hdr"]
        offs = t["offsets"]
        if dst_hdr is not None:
            for i in range(len(offs)):
                bo = offs[i]
                dst_buf[bo] = cr
                dst_buf[bo + 1] = cg
                dst_buf[bo + 2] = cb
                dst_hdr[bo // 3] = chdr
        else:
            for i in range(len(offs)):
                bo = offs[i]
                dst_buf[bo] = cr
                dst_buf[bo + 1] = cg
                dst_buf[bo + 2] = cb


def precompute_pattern_to_buf(dst_buf, exclude_palettes, dim_factor=1.0, dst_hdr=None):
    """
    Generate a complete contrasting tapestry and rasterize it into dst_buf (and optional dst_hdr)
    for zero-black-screen reveals and boot seeding.
    Returns (palette, path_name).
    """
    pal = pick_contrasting_palette(exclude_palettes)
    style = random.choice(ALL_PATH_STYLES)
    flow = random.choice(["outward", "inward"])
    c_style = random.choice(ALL_CHASER_STYLES)
    alt_pal = pick_contrasting_palette([pal]) if c_style == "split_palette" else None
    path_name, lead_paths = generate_lead_paths(style)
    tracks, _ = build_parallel_tracks(lead_paths, pal, flow, c_style, alt_pal)
    rasterize_tracks(tracks, dst_buf, dst_hdr, dim_factor)
    return pal, path_name


# =============================================================================
# Transition Geometry Helpers
# =============================================================================
def pick_slash_cut(forced_type=None):
    """Pick a straight cut line that divides the grid into two balanced halves."""
    min_half = int(NUM_PIXELS * 0.20)
    for _ in range(40):
        cut_type = forced_type if forced_type else random.choice(["vertical", "horizontal", "diagonal"])
        if cut_type == "vertical":
            x1 = _rx(2, 8)
            y1 = 0
            x2 = _rx(2, 8)
            y2 = NUM_ROWS - 1
        elif cut_type == "horizontal":
            x1 = 0
            y1 = _ry(3, 12)
            x2 = NUM_COLS - 1
            y2 = _ry(3, 12)
        elif cut_type == "diag_up":
            x1, y1 = 0, _ry(1, 5)
            x2, y2 = NUM_COLS - 1, _ry(10, 14)
        elif cut_type == "diag_down":
            x1, y1 = 0, _ry(10, 14)
            x2, y2 = NUM_COLS - 1, _ry(1, 5)
        else:
            if random.random() < 0.5:
                x1, y1 = 0, _ry(1, 5)
                x2, y2 = NUM_COLS - 1, _ry(10, 14)
            else:
                x1, y1 = 0, _ry(10, 14)
                x2, y2 = NUM_COLS - 1, _ry(1, 5)

        dx = x2 - x1
        dy = y2 - y1
        L = math.sqrt(dx * dx + dy * dy)
        if L < 1e-4:
            continue
        nx = -dy / L
        ny = dx / L

        half_a = []
        half_b = []
        seam_w = 1.6 * SIZE_SCALE
        for y in range(NUM_ROWS):
            row_off = y * NUM_COLS
            for x in range(NUM_COLS):
                d = (x - x1) * nx + (y - y1) * ny
                is_seam = 1 if (abs(d) < seam_w) else 0
                bo = (row_off + x) * 3
                if d >= 0.0:
                    half_a.append((x, y, bo, is_seam))
                else:
                    half_b.append((x, y, bo, is_seam))

        if len(half_a) >= min_half and len(half_b) >= min_half:
            slash_pts = bresenham_line(x1, y1, x2, y2)
            return {
                "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                "nx": nx, "ny": ny,
                "tx": dx / L, "ty": dy / L,
                "half_a": half_a, "half_b": half_b,
                "slash_pts": slash_pts,
            }

    # Guaranteed non-recursive center cut fallback
    cx = NUM_COLS // 2
    half_a = []
    half_b = []
    seam_w = 1.6 * SIZE_SCALE
    for y in range(NUM_ROWS):
        row_off = y * NUM_COLS
        for x in range(NUM_COLS):
            d = float(x - cx)
            is_seam = 1 if (abs(d) < seam_w) else 0
            bo = (row_off + x) * 3
            if d >= 0.0:
                half_a.append((x, y, bo, is_seam))
            else:
                half_b.append((x, y, bo, is_seam))
    return {
        "x1": cx, "y1": 0, "x2": cx, "y2": NUM_ROWS - 1,
        "nx": -1.0, "ny": 0.0,
        "tx": 0.0, "ty": 1.0,
        "half_a": half_a, "half_b": half_b,
        "slash_pts": bresenham_line(cx, 0, cx, NUM_ROWS - 1),
    }


def _draw_fiery_slash_frames(slash_pts, base_buf, cycle_info, label="FIERY SLASH STRIKE!", frames=SLASH_FRAMES, scar_pts=None):
    """Animate an HDR white-hot blade slashing across base_buf (optionally preserving a thin glowing scar)."""
    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    hdr = _HDR_BUF
    slash_mask = bytearray(NUM_PIXELS)
    for sx, sy in slash_pts:
        slash_mask[sy * cols + sx] = 1
    total_pts = len(slash_pts)
    spark_count = max(4, int(round(4 * SIZE_SCALE)))
    halo_offsets = (
        ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1))
        if IS_DOUBLE_RES
        else ((-1, 0), (1, 0), (0, -1), (0, 1))
    )
    heat_cols = ((255, 160, 20), (255, 80, 0), (255, 210, 50))

    for frame in range(frames + 2):
        frame_start = ticks_ms()
        work[:] = base_buf
        hdr[:] = _BASE_HDR_BUF

        # Preserve a crisp 1-pixel glowing molten scar from an earlier slash
        if scar_pts is not None:
            scar_hdr = max(140, 215 - frame * 12)
            for scx, scy in scar_pts:
                sp = scy * cols + scx
                sbo = sp * 3
                work[sbo] = 255
                work[sbo + 1] = 195
                work[sbo + 2] = 65
                hdr[sp] = scar_hdr

        progress = min(1.0, (frame + 1) / float(max(1, frames)))
        current_len = int(progress * total_pts)

        for i in range(current_len):
            sx, sy = slash_pts[i]
            p_core = sy * cols + sx
            bo = p_core * 3
            work[bo] = 255
            work[bo + 1] = 255
            work[bo + 2] = 255
            hdr[p_core] = 255
            for dx, dy in halo_offsets:
                nx_p = sx + dx
                ny_p = sy + dy
                if 0 <= nx_p < cols and 0 <= ny_p < rows:
                    p = ny_p * cols + nx_p
                    if not slash_mask[p]:
                        hr, hg, hb = heat_cols[random.randint(0, 2)]
                        nbo = p * 3
                        work[nbo] = (work[nbo] * 77 + hr * 179) >> 8
                        work[nbo + 1] = (work[nbo + 1] * 77 + hg * 179) >> 8
                        work[nbo + 2] = (work[nbo + 2] * 77 + hb * 179) >> 8
                        if hdr[p] < 165:
                            hdr[p] = 165

        if current_len > 0:
            for _ in range(spark_count):
                spk_idx = random.randint(0, current_len - 1)
                spk_x = slash_pts[spk_idx][0] + random.randint(-1, 1)
                spk_y = slash_pts[spk_idx][1] + random.randint(-1, 1)
                if 0 <= spk_x < cols and 0 <= spk_y < rows:
                    sp = spk_y * cols + spk_x
                    sbo = sp * 3
                    work[sbo] = 255
                    work[sbo + 1] = 230
                    work[sbo + 2] = 140
                    hdr[sp] = 255

        show_flat_buffer(work, label, cycle_info, hdr)
        wait_frame(frame_start)


# =============================================================================
# Transition Runners (All Uncover Pre-Computed _BG_BUF -- Zero Black Screens)
# =============================================================================
def _run_crossfade(cycle_info):
    """Smooth crossfade directly from _BASE_BUF (+ subtle HDR) to pre-computed _BG_BUF."""
    bufs = (_BASE_BUF, _BG_BUF, _WORK_BUF)
    base_h = _BASE_HDR_BUF
    bg_h = _BG_HDR_BUF
    hdr = _HDR_BUF
    for frame in range(CROSSFADE_FRAMES):
        frame_start = ticks_ms()
        raw_t = (frame + 1) / float(CROSSFADE_FRAMES)
        ease_t = raw_t * raw_t * (3.0 - 2.0 * raw_t)
        tq8 = int(ease_t * 256.0 + 0.5)
        inv_t = 256 - tq8
        _CROSSFADE_PARAMS[1] = tq8
        _CROSSFADE_KERNEL(_CROSSFADE_PARAMS, bufs)
        for p in range(NUM_PIXELS):
            hdr[p] = (base_h[p] * inv_t + bg_h[p] * tq8 + 128) >> 8
        show_flat_buffer(_WORK_BUF, "Crossfade Reveal (%d%%)" % int(ease_t * 100), cycle_info, hdr)
        wait_frame(frame_start)


def _run_fiery_pull(cycle_info):
    """HDR fiery slash severs canvas; halves slide apart like curtains uncovering _BG_BUF."""
    slash = pick_slash_cut()
    _draw_fiery_slash_frames(slash["slash_pts"], _BASE_BUF, cycle_info)

    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    base = _BASE_BUF
    base_h = _BASE_HDR_BUF
    hdr = _HDR_BUF
    nx, ny = slash["nx"], slash["ny"]
    tx, ty = slash["tx"], slash["ty"]
    half_a = slash["half_a"]
    half_b = slash["half_b"]

    for frame in range(PULL_AWAY_FRAMES):
        frame_start = ticks_ms()
        s = 1.1 * SIZE_SCALE * ((frame + 1) ** 1.35)
        shift_a_x = int(round(s * nx + 0.25 * s * tx))
        shift_a_y = int(round(s * ny + 0.25 * s * ty))
        shift_b_x = -shift_a_x
        shift_b_y = -shift_a_y

        work[:] = _BG_BUF
        hdr[:] = _BG_HDR_BUF
        remaining = 0
        has_ember = (frame < 9)
        if has_ember:
            er, eg, eb = lerp_color((255, 135, 15), (190, 35, 0), frame / 9.0)
            ember_hdr = int(225 * (1.0 - frame / 9.0))
        else:
            er = eg = eb = ember_hdr = 0

        for ox, oy, src_bo, is_seam in half_a:
            rx = ox + shift_a_x
            ry = oy + shift_a_y
            if 0 <= rx < cols and 0 <= ry < rows:
                remaining += 1
                dst_p = ry * cols + rx
                dst_bo = dst_p * 3
                if has_ember and is_seam:
                    work[dst_bo] = er
                    work[dst_bo + 1] = eg
                    work[dst_bo + 2] = eb
                    hdr[dst_p] = ember_hdr
                else:
                    work[dst_bo] = base[src_bo]
                    work[dst_bo + 1] = base[src_bo + 1]
                    work[dst_bo + 2] = base[src_bo + 2]
                    hdr[dst_p] = base_h[src_bo // 3]

        for ox, oy, src_bo, is_seam in half_b:
            rx = ox + shift_b_x
            ry = oy + shift_b_y
            if 0 <= rx < cols and 0 <= ry < rows:
                remaining += 1
                dst_p = ry * cols + rx
                dst_bo = dst_p * 3
                if has_ember and is_seam:
                    work[dst_bo] = er
                    work[dst_bo + 1] = eg
                    work[dst_bo + 2] = eb
                    hdr[dst_p] = ember_hdr
                else:
                    work[dst_bo] = base[src_bo]
                    work[dst_bo + 1] = base[src_bo + 1]
                    work[dst_bo + 2] = base[src_bo + 2]
                    hdr[dst_p] = base_h[src_bo // 3]

        show_flat_buffer(work, "PULL REVEAL (%d LEDs sliding)" % remaining, cycle_info, hdr)
        wait_frame(frame_start)
        if remaining == 0:
            break


def _run_fiery_burn(cycle_info):
    """HDR fiery slash ignites combustion front burning directly into _BG_BUF."""
    slash = pick_slash_cut()
    _draw_fiery_slash_frames(slash["slash_pts"], _BASE_BUF, cycle_info)

    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    base = _BASE_BUF
    bg = _BG_BUF
    base_h = _BASE_HDR_BUF
    bg_h = _BG_HDR_BUF
    hdr = _HDR_BUF
    nx, ny = slash["nx"], slash["ny"]
    x1_s, y1_s = slash["x1"], slash["y1"]
    inv_scale = 1.0 / SIZE_SCALE

    dist_q8 = array.array("i", [0] * NUM_PIXELS)
    max_dist_q8 = 0
    p = 0
    for y in range(rows):
        for x in range(cols):
            # Subtle deterministic organic wobble along the fire front
            wob = ((x * 37 + y * 73) & 31) * 4 - 64
            dq = int(round(abs((x - x1_s) * nx + (y - y1_s) * ny) * inv_scale * 256.0)) + wob
            if dq < 0:
                dq = 0
            dist_q8[p] = dq
            if dq > max_dist_q8:
                max_dist_q8 = dq
            p += 1

    burn_sparks = max(3, int(round(4 * SIZE_SCALE)))
    flame_cols = ((255, 255, 150), (255, 215, 45), (255, 180, 20))

    for frame in range(BURN_AWAY_FRAMES):
        frame_start = ticks_ms()
        rad_q8 = int((frame / float(max(1, BURN_AWAY_FRAMES - 4))) * (max_dist_q8 + 1180))
        alive = 0

        p = 0
        bo = 0
        while p < NUM_PIXELS:
            delta = rad_q8 - dist_q8[p]
            if delta < -205:
                work[bo] = base[bo]
                work[bo + 1] = base[bo + 1]
                work[bo + 2] = base[bo + 2]
                hdr[p] = base_h[p]
                alive += 1
            elif delta < 51:
                work[bo] = (base[bo] * 77 + 255 * 179) >> 8
                work[bo + 1] = (base[bo + 1] * 77 + 145 * 179) >> 8
                work[bo + 2] = (base[bo + 2] * 77 + 25 * 179) >> 8
                hdr[p] = 125
                alive += 1
            elif delta < 358:
                fr, fg, fb = flame_cols[random.randint(0, 2)]
                work[bo] = fr
                work[bo + 1] = fg
                work[bo + 2] = fb
                hdr[p] = 255
                alive += 1
            elif delta < 717:
                work[bo] = 255
                work[bo + 1] = random.randint(45, 95)
                work[bo + 2] = 0
                hdr[p] = 190
                alive += 1
            elif delta < 1075:
                # Smoothly cool ember directly into newly revealed _BG_BUF (zero black dip!)
                ct = ((delta - 717) * 256) // 358
                inv_ct = 256 - ct
                work[bo] = (205 * inv_ct + bg[bo] * ct + 128) >> 8
                work[bo + 1] = (40 * inv_ct + bg[bo + 1] * ct + 128) >> 8
                work[bo + 2] = (bg[bo + 2] * ct + 128) >> 8
                hdr[p] = (120 * inv_ct + bg_h[p] * ct + 128) >> 8
                alive += 1
            else:
                work[bo] = bg[bo]
                work[bo + 1] = bg[bo + 1]
                work[bo + 2] = bg[bo + 2]
                hdr[p] = bg_h[p]
            p += 1
            bo += 3

        for _ in range(burn_sparks):
            sp = random.randint(0, NUM_PIXELS - 1)
            d_sp = rad_q8 - dist_q8[sp]
            if -80 < d_sp < 760:
                sbo = sp * 3
                work[sbo] = 255
                work[sbo + 1] = 245
                work[sbo + 2] = 160
                hdr[sp] = 255

        show_flat_buffer(work, "BURN REVEAL (%d LEDs burning)" % alive, cycle_info, hdr)
        wait_frame(frame_start)
        if alive == 0:
            break


def _run_double_slash(cycle_info):
    """
    Two criss-crossing HDR slashes split the canvas into 4 quadrants bursting outward,
    with each departing quadrant carrying a crisp thin glowing slash trail & crackling
    sparks along its retracting cut edges while unveiling clean _BG_BUF underneath.
    """
    if random.random() < 0.5:
        s1 = pick_slash_cut("diag_up")
        s2 = pick_slash_cut("diag_down")
    else:
        s1 = pick_slash_cut("vertical")
        s2 = pick_slash_cut("horizontal")

    _draw_fiery_slash_frames(s1["slash_pts"], _BASE_BUF, cycle_info, "DOUBLE SLASH (1/2)!", frames=4)
    # Keep Slash 1 as a crisp 1-pixel glowing molten trail while Slash 2 crosses it
    _draw_fiery_slash_frames(
        s2["slash_pts"], _BASE_BUF, cycle_info, "DOUBLE SLASH (2/2)!", frames=4, scar_pts=s1["slash_pts"]
    )

    cols = NUM_COLS
    rows = NUM_ROWS
    base = _BASE_BUF
    base_h = _BASE_HDR_BUF
    bg = _BG_BUF
    bg_h = _BG_HDR_BUF
    work = _WORK_BUF
    hdr = _HDR_BUF

    x1a, y1a, nxa, nya = s1["x1"], s1["y1"], s1["nx"], s1["ny"]
    x1b, y1b, nxb, nyb = s2["x1"], s2["y1"], s2["nx"], s2["ny"]

    quad_dirs = [
        (nxa + nxb, nya + nyb),
        (nxa - nxb, nya - nyb),
        (-nxa + nxb, -nya + nyb),
        (-nxa - nxb, -nya - nyb),
    ]
    # Normalize quadrant flight vectors
    norm_dirs = []
    for vx, vy in quad_dirs:
        mag = math.sqrt(vx * vx + vy * vy)
        if mag < 1e-4:
            norm_dirs.append((1.0, 0.0))
        else:
            norm_dirs.append((vx / mag, vy / mag))

    # Assign each pixel to a quadrant and detect exact 1-pixel retracting cut edges & severed corners
    quad_map = bytearray(NUM_PIXELS)
    near_both = bytearray(NUM_PIXELS)
    corner_w = 1.35 * SIZE_SCALE
    p = 0
    for y in range(rows):
        for x in range(cols):
            da = (x - x1a) * nxa + (y - y1a) * nya
            db = (x - x1b) * nxb + (y - y1b) * nyb
            quad_map[p] = (0 if da >= 0.0 else 2) + (0 if db >= 0.0 else 1)
            if abs(da) < corner_w and abs(db) < corner_w:
                near_both[p] = 1
            p += 1

    quads = [[], [], [], []]
    for y in range(rows):
        row_off = y * cols
        for x in range(cols):
            p_i = row_off + x
            q = quad_map[p_i]
            is_edge = 0
            if (
                (x > 0 and quad_map[p_i - 1] != q)
                or (x + 1 < cols and quad_map[p_i + 1] != q)
                or (y > 0 and quad_map[p_i - cols] != q)
                or (y + 1 < rows and quad_map[p_i + cols] != q)
            ):
                is_edge = 2 if near_both[p_i] else 1
            quads[q].append((x, y, p_i * 3, is_edge))

    edge_spark_count = max(3, int(round(4 * SIZE_SCALE)))

    for frame in range(PULL_AWAY_FRAMES):
        frame_start = ticks_ms()
        s = 1.05 * SIZE_SCALE * ((frame + 1) ** 1.32)
        work[:] = bg
        hdr[:] = bg_h

        # Thin glowing molten trail attached to the retracting cut edges of all 4 quadrants
        tf = frame / float(max(1, PULL_AWAY_FRAMES - 3))
        if tf < 0.35:
            er, eg, eb = lerp_color((255, 248, 200), (255, 175, 40), tf / 0.35)
            ember_hdr = int(240 - 55 * (tf / 0.35))
        elif tf < 1.0:
            er, eg, eb = lerp_color((255, 175, 40), (205, 45, 12), (tf - 0.35) / 0.65)
            ember_hdr = int(185 * (1.0 - (tf - 0.35) / 0.65))
        else:
            er, eg, eb = 180, 35, 10
            ember_hdr = 0

        remaining = 0
        active_edges = []

        for q_idx in range(4):
            dx_q = int(round(s * norm_dirs[q_idx][0]))
            dy_q = int(round(s * norm_dirs[q_idx][1]))
            for ox, oy, src_bo, is_edge in quads[q_idx]:
                rx = ox + dx_q
                ry = oy + dy_q
                if 0 <= rx < cols and 0 <= ry < rows:
                    remaining += 1
                    dst_p = ry * cols + rx
                    dst_bo = dst_p * 3
                    if is_edge and ember_hdr > 25:
                        if is_edge == 2 and frame < 7:
                            # White-hot severed corner tip
                            work[dst_bo] = 255
                            work[dst_bo + 1] = 250
                            work[dst_bo + 2] = 215
                            hdr[dst_p] = 255 - frame * 14
                        else:
                            work[dst_bo] = er
                            work[dst_bo + 1] = eg
                            work[dst_bo + 2] = eb
                            hdr[dst_p] = ember_hdr
                        active_edges.append(dst_p)
                    else:
                        work[dst_bo] = base[src_bo]
                        work[dst_bo + 1] = base[src_bo + 1]
                        work[dst_bo + 2] = base[src_bo + 2]
                        hdr[dst_p] = base_h[src_bo // 3]

        # Crackling pinpoint HDR sparks riding along the retracting cut edges
        n_ae = len(active_edges)
        if n_ae > 0 and ember_hdr > 45:
            for _ in range(min(edge_spark_count, n_ae)):
                sp = active_edges[random.randint(0, n_ae - 1)]
                sbo = sp * 3
                work[sbo] = 255
                work[sbo + 1] = 242
                work[sbo + 2] = 175
                hdr[sp] = 255

        show_flat_buffer(work, "4-WAY BURST REVEAL (%d LEDs left)" % remaining, cycle_info, hdr)
        wait_frame(frame_start)
        if remaining == 0:
            break


def _make_paper_hole(cx, cy, burn_type="normal", delay_s=0.0):
    """Build a test_burning_paper-style organic jagged burning hole with precomputed arrays."""
    cols = NUM_COLS
    rows = NUM_ROWS
    if burn_type == "low_oxygen":
        ignite_dur = random.uniform(0.18, 0.28)
        speed = random.uniform(11.0, 14.5) * SIZE_SCALE
        w_inner = 1.60 * SIZE_SCALE
        w_flame = 1.30 * SIZE_SCALE
        w_scorch = 1.05 * SIZE_SCALE
    else:
        ignite_dur = random.uniform(0.14, 0.22)
        speed = random.uniform(15.0, 19.5) * SIZE_SCALE
        w_inner = 1.45 * SIZE_SCALE
        w_flame = 1.35 * SIZE_SCALE
        w_scorch = 0.95 * SIZE_SCALE

    harmonics = (
        (2, random.uniform(0.12, 0.18), random.uniform(0.0, 6.283)),
        (3, random.uniform(0.08, 0.14), random.uniform(0.0, 6.283)),
        (5, random.uniform(0.05, 0.10), random.uniform(0.0, 6.283)),
        (7, random.uniform(0.03, 0.07), random.uniform(0.0, 6.283)),
        (9, random.uniform(0.02, 0.05), random.uniform(0.0, 6.283)),
    )
    max_jag = 1.0 + sum(a for _, a, _ in harmonics)
    dists = array.array("f", [0.0] * NUM_PIXELS)
    jags = array.array("f", [0.0] * NUM_PIXELS)
    sin5s = array.array("f", [0.0] * NUM_PIXELS)
    cos5s = array.array("f", [0.0] * NUM_PIXELS)
    max_dist = 0.0
    p = 0
    for y in range(rows):
        dy = y - cy
        for x in range(cols):
            dx = x - cx
            dist = math.sqrt(dx * dx + dy * dy)
            ang = math.atan2(dy, dx)
            jag = 1.0
            for freq, amp, ph in harmonics:
                jag += amp * math.cos(freq * ang + ph)
            a5 = 5.0 * ang
            dists[p] = dist
            jags[p] = jag
            sin5s[p] = math.sin(a5)
            cos5s[p] = math.cos(a5)
            if dist > max_dist:
                max_dist = dist
            p += 1

    return {
        "cx": float(cx),
        "cy": float(cy),
        "type": burn_type,
        "delay": float(delay_s),
        "age": 0.0,
        "started": False,
        "finished": False,
        "ignite_dur": ignite_dur,
        "speed": speed,
        "w_inner": w_inner,
        "w_flame": w_flame,
        "w_scorch": w_scorch,
        "harmonics": harmonics,
        "max_jag": max_jag,
        "dists": dists,
        "jags": jags,
        "sin5s": sin5s,
        "cos5s": cos5s,
        "max_reach": max_dist + 4.2 * SIZE_SCALE,
        "radius": 0.0,
        "sparks": [],
    }


def _run_burning_paper(cycle_info):
    """
    Organic burning-paper reveal (modeled on test_burning_paper.py):
    1-3 jagged 5-harmonic holes ignite, dance with flickering flame tongues, and
    topologically merge, burning away _BASE_BUF to uncover _BG_BUF underneath.
    """
    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    base = _BASE_BUF
    bg = _BG_BUF
    base_h = _BASE_HDR_BUF
    bg_h = _BG_HDR_BUF
    hdr = _HDR_BUF

    holes = []
    if random.random() < 0.55:
        # Multi-hole organic merging (2 or 3 staggered holes)
        if random.random() < 0.35:
            holes.append(_make_paper_hole(cols * 0.24, rows * 0.26, "low_oxygen", 0.0))
            holes.append(_make_paper_hole(cols * 0.76, rows * 0.30, "low_oxygen", random.uniform(0.08, 0.16)))
            holes.append(_make_paper_hole(cols * 0.50, rows * 0.76, "normal", random.uniform(0.14, 0.24)))
        else:
            if random.random() < 0.5:
                c1 = (random.uniform(cols * 0.18, cols * 0.38), random.uniform(rows * 0.20, rows * 0.40))
                c2 = (random.uniform(cols * 0.62, cols * 0.82), random.uniform(rows * 0.60, rows * 0.80))
            else:
                c1 = (random.uniform(cols * 0.18, cols * 0.38), random.uniform(rows * 0.60, rows * 0.80))
                c2 = (random.uniform(cols * 0.62, cols * 0.82), random.uniform(rows * 0.20, rows * 0.40))
            bt1 = "low_oxygen" if random.random() < 0.65 else "normal"
            bt2 = "low_oxygen" if random.random() < 0.5 else "normal"
            holes.append(_make_paper_hole(c1[0], c1[1], bt1, 0.0))
            holes.append(_make_paper_hole(c2[0], c2[1], bt2, random.uniform(0.10, 0.22)))
    else:
        bt = "normal" if random.random() < 0.6 else "low_oxygen"
        holes.append(_make_paper_hole(
            random.uniform(cols * 0.25, cols * 0.75),
            random.uniform(rows * 0.25, rows * 0.75),
            bt, 0.0
        ))

    void_mask = bytearray(NUM_PIXELS)
    dt = FRAME_DELAY_MS / 1000.0
    exp = math.exp

    for _ in range(PAPER_BURN_MAX_FRAMES):
        frame_start = ticks_ms()

        # Update holes & airborne sparks
        active_hd = []
        all_finished = True
        for h in holes:
            if h["delay"] > 0.0:
                h["delay"] -= dt
                all_finished = False
                continue
            h["started"] = True
            h["age"] += dt
            age = h["age"]
            ign_dur = h["ignite_dur"]
            igniting = age < ign_dur
            if igniting:
                frac = age / ign_dur
                h["radius"] = (0.25 + 0.55 * frac) * SIZE_SCALE
                dot_sigma = (0.45 + 0.35 * frac) * SIZE_SCALE
                inv_2sig2 = -0.5 / (dot_sigma * dot_sigma)
                ign_scale = 0.35 + 0.65 * frac
                max_r = dot_sigma * 2.5
                cos_t = 1.0
                sin_t = 0.0
                all_finished = False
            else:
                exp_t = age - ign_dur
                h["radius"] = 0.80 * SIZE_SCALE + exp_t * h["speed"]
                if h["radius"] > h["max_reach"]:
                    h["finished"] = True
                else:
                    all_finished = False
                t5 = 5.5 * age
                cos_t = math.cos(t5)
                sin_t = math.sin(t5)
                inv_2sig2 = 0.0
                ign_scale = 0.0
                max_r = h["radius"] * h["max_jag"] + h["w_flame"] + h["w_scorch"] + 0.4

                # Spawn airborne sparks along jagged rim
                sparks = h["sparks"]
                if not h["finished"] and len(sparks) < 6 and random.random() < 0.38:
                    ang = random.uniform(0.0, 6.283)
                    jag = 1.0
                    for freq, amp, ph in h["harmonics"]:
                        jag += amp * math.cos(freq * ang + ph)
                    re = h["radius"] * jag
                    sx = h["cx"] + math.cos(ang) * re
                    sy = h["cy"] + math.sin(ang) * re
                    if 0.0 <= sx < cols and 0.0 <= sy < rows:
                        vx = math.cos(ang) * random.uniform(2.5, 6.0)
                        vy = math.sin(ang) * random.uniform(2.5, 6.0) + random.uniform(1.5, 4.0)
                        sparks.append([sx, sy, vx, vy, 255.0])

            # Advance sparks
            if h["sparks"]:
                alive_sp = []
                for sp in h["sparks"]:
                    sp[0] += sp[2] * dt
                    sp[1] += sp[3] * dt
                    sp[4] -= 420.0 * dt
                    if 0.0 <= sp[0] < cols and 0.0 <= sp[1] < rows and sp[4] > 35.0:
                        alive_sp.append(sp)
                h["sparks"] = alive_sp

            active_hd.append((
                h["dists"], h["jags"], h["sin5s"], h["cos5s"],
                h["radius"], h["w_inner"], h["w_flame"], h["w_scorch"],
                h["type"] == "low_oxygen", igniting, inv_2sig2, ign_scale,
                cos_t, sin_t, max_r,
                1.0 / h["w_inner"], 1.0 / h["w_flame"], 1.0 / h["w_scorch"],
                h["w_flame"] + h["w_scorch"],
            ))

        unburned = 0
        rim_hot_spots = []
        rim_band = 0.48 * SIZE_SCALE
        p = 0
        bo = 0
        while p < NUM_PIXELS:
            if void_mask[p]:
                work[bo] = bg[bo]
                work[bo + 1] = bg[bo + 1]
                work[bo + 2] = bg[bo + 2]
                hdr[p] = bg_h[p]
                p += 1
                bo += 3
                continue

            is_void = False
            best_heat = 0.0
            fr = fg = fb = 0
            fhdr = 0
            scorch_w = 0.0
            ember_blend = 0.0  # >0 when pixel is on inner smoldering edge cooling into _BG_BUF
            on_rim = False
            rim_low_o2 = False

            for hd in active_hd:
                (dists, jags, sin5s, cos5s,
                 radius, w_inner, w_flame, w_scorch,
                 is_low_o2, igniting, inv_2sig2, ign_scale,
                 cos_t, sin_t, max_r,
                 inv_in, inv_fl, inv_sc, w_outer) = hd

                dist = dists[p]
                if dist > max_r:
                    continue

                if igniting:
                    inten = exp(dist * dist * inv_2sig2)
                    if inten < 0.08:
                        continue
                    eff = inten * ign_scale
                    if eff > 1.0:
                        eff = 1.0
                    if eff > best_heat:
                        best_heat = eff
                        if is_low_o2:
                            fr, fg, fb = 255, int(115 * eff), int(25 * eff)
                        else:
                            fr, fg, fb = 255, int(235 * eff), int(150 * eff)
                        fhdr = int(255 * eff)
                else:
                    r_edge = radius * jags[p] + 0.18 * SIZE_SCALE * (sin5s[p] * cos_t - cos5s[p] * sin_t)
                    delta = dist - r_edge
                    if delta < -w_inner:
                        is_void = True
                        if delta < -w_inner - 0.25 * SIZE_SCALE:
                            void_mask[p] = 1
                        break
                    elif delta < 0.0:
                        # Inner smoldering ember rim: t=0 at revealed _BG_BUF, t=1 at flame peak
                        t = (delta + w_inner) * inv_in
                        if t < 0.0:
                            t = 0.0
                        elif t > 1.0:
                            t = 1.0
                        if -delta <= rim_band:
                            on_rim = True
                            rim_low_o2 = is_low_o2
                        heat = 0.35 + 0.65 * t
                        if heat > best_heat:
                            best_heat = heat
                            ember_blend = t
                            if is_low_o2:
                                fr = 215 + int(40 * t)
                                fg = int(12 + 78 * t * t)
                                fb = int(10 * t * t)
                                fhdr = int(55 + 90 * t)
                            else:
                                fr = 235 + int(20 * t)
                                fg = int(35 + 150 * t)
                                fb = int(10 + 75 * t * t)
                                fhdr = int(65 + 95 * t)
                    elif delta <= w_flame:
                        # Outer active flame tongue: t=0 at hot peak, t=1 at outer lip
                        t = delta * inv_fl
                        if t > 1.0:
                            t = 1.0
                        if delta <= rim_band:
                            on_rim = True
                            rim_low_o2 = is_low_o2
                        heat = 1.0 - 0.55 * t
                        if heat > best_heat:
                            best_heat = heat
                            ember_blend = 0.0
                            if is_low_o2:
                                fr = 255 - int(45 * t)
                                fg = int(110 * (1.0 - t) + 15)
                                fb = int(20 * (1.0 - t))
                                fhdr = int(145 * (1.0 - 0.55 * t))
                            else:
                                fr = 255
                                fg = int(225 - 150 * t)
                                fb = int(130 * (1.0 - t) * (1.0 - t))
                                fhdr = int(160 * (1.0 - 0.50 * t))
                    elif delta <= w_outer:
                        t = (delta - w_flame) * inv_sc
                        w = (1.0 - t) * (1.0 - t)
                        if w > scorch_w:
                            scorch_w = w

            if is_void:
                work[bo] = bg[bo]
                work[bo + 1] = bg[bo + 1]
                work[bo + 2] = bg[bo + 2]
                hdr[p] = bg_h[p]
            elif best_heat > 0.0:
                unburned += 1
                if on_rim:
                    rim_hot_spots.append((p, rim_low_o2))
                if ember_blend > 0.0 and ember_blend < 0.72:
                    # Smoothly cool inner smoldering edge into newly revealed _BG_BUF
                    k = int((ember_blend / 0.72) * 256.0)
                    inv_k = 256 - k
                    work[bo] = (fr * k + bg[bo] * inv_k + 128) >> 8
                    work[bo + 1] = (fg * k + bg[bo + 1] * inv_k + 128) >> 8
                    work[bo + 2] = (fb * k + bg[bo + 2] * inv_k + 128) >> 8
                    hdr[p] = (fhdr * k + bg_h[p] * inv_k + 128) >> 8
                else:
                    work[bo] = fr
                    work[bo + 1] = fg
                    work[bo + 2] = fb
                    hdr[p] = fhdr
            elif scorch_w > 0.02:
                unburned += 1
                sw = int(scorch_w * 150.0)
                inv_sw = 256 - sw
                work[bo] = (base[bo] * inv_sw + 185 * sw + 128) >> 8
                work[bo + 1] = (base[bo + 1] * inv_sw + 42 * sw + 128) >> 8
                work[bo + 2] = (base[bo + 2] * inv_sw + 6 * sw + 128) >> 8
                sh = int(75 * scorch_w)
                hdr[p] = sh if sh > base_h[p] else base_h[p]
            else:
                unburned += 1
                work[bo] = base[bo]
                work[bo + 1] = base[bo + 1]
                work[bo + 2] = base[bo + 2]
                hdr[p] = base_h[p]

            p += 1
            bo += 3

        # Ultra-bright warm yellow-gold HDR edge flares with incandescent white-gold hottest cores
        n_rim = len(rim_hot_spots)
        if n_rim > 0:
            rim_set = set(item[0] for item in rim_hot_spots)
            max_embers = max(4, int(round(9 * SIZE_SCALE)))
            ember_count = min(max_embers, max(2, n_rim // 6))
            for _ in range(ember_count):
                ep, e_low = rim_hot_spots[random.randint(0, n_rim - 1)]
                ebo = ep * 3
                if e_low:
                    if random.random() < 0.45:
                        work[ebo] = 255
                        work[ebo + 1] = 200
                        work[ebo + 2] = 68
                    else:
                        work[ebo] = 255
                        work[ebo + 1] = 145
                        work[ebo + 2] = 14
                else:
                    if random.random() < 0.50:
                        work[ebo] = 255
                        work[ebo + 1] = 240
                        work[ebo + 2] = 125
                    else:
                        work[ebo] = 255
                        work[ebo + 1] = 205
                        work[ebo + 2] = 24
                hdr[ep] = 255

                # Subtle 1-pixel rim-hugging yellow-gold shoulder (~65% chance)
                if random.random() < 0.65:
                    ex = ep % cols
                    ey = ep // cols
                    adj = []
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                        nx = ex + dx
                        ny = ey + dy
                        if 0 <= nx < cols and 0 <= ny < rows:
                            np_i = ny * cols + nx
                            if np_i in rim_set:
                                adj.append(np_i)
                    if adj:
                        sp_n = adj[random.randint(0, len(adj) - 1)]
                        if hdr[sp_n] < 195:
                            nbo = sp_n * 3
                            work[nbo] = 255
                            work[nbo + 1] = 120 if e_low else 190
                            work[nbo + 2] = 10 if e_low else 22
                            hdr[sp_n] = 185

        # Overlay drifting white-gold -> yellow-amber airborne HDR embers
        for h in holes:
            for sp in h["sparks"]:
                sx = int(sp[0])
                sy = int(sp[1])
                if 0 <= sx < cols and 0 <= sy < rows:
                    sp_p = sy * cols + sx
                    sbo = sp_p * 3
                    hot = sp[4] / 255.0
                    work[sbo] = 255
                    if h["type"] == "normal":
                        work[sbo + 1] = int(155 + 90 * hot)
                        work[sbo + 2] = int(14 + 105 * hot * hot)
                    else:
                        work[sbo + 1] = int(70 + 135 * hot * hot)
                        work[sbo + 2] = int(6 + 60 * hot * hot)
                    hdr[sp_p] = min(255, int(sp[4]))

        show_flat_buffer(work, "BURNING PAPER REVEAL (%d LEDs left)" % unburned, cycle_info, hdr)
        wait_frame(frame_start)
        if unburned == 0 or all_finished:
            break


def _run_retract_unzip(tracks, cycle_info):
    """Current cycle's tracks retract in reverse with HDR tips, unzipping to reveal _BG_BUF."""
    work = _WORK_BUF
    bg = _BG_BUF
    bg_h = _BG_HDR_BUF
    hdr = _HDR_BUF
    work[:] = _BASE_BUF
    settled_hdr = bytearray(_BASE_HDR_BUF)

    max_lvl = 0
    for t in tracks:
        if t["level"] > max_lvl:
            max_lvl = t["level"]

    inward = (random.random() < 0.5)
    stagger = 1 if IS_DOUBLE_RES else 2
    spd = max(1, int(round(1.35 * SIZE_SCALE)))
    shoulder = 2 if IS_DOUBLE_RES else 1

    # Build lightweight unzip state per track
    zips = []
    for t in tracks:
        lvl = t["level"]
        delay = (max_lvl - lvl) * stagger if inward else lvl * stagger
        offs = t["offsets"]
        zips.append([offs, len(offs), -1, delay, False])

    tick = 0
    while True:
        frame_start = ticks_ms()
        hdr[:] = settled_hdr
        all_done = True

        for z in zips:
            if not z[4]:
                all_done = False
                if tick >= z[3]:
                    offs = z[0]
                    tlen = z[1]
                    h = z[2] + spd
                    z[2] = h
                    if h >= tlen + shoulder:
                        z[4] = True

                    limit = tlen - 1 if h >= tlen else h
                    start_i = h - spd - shoulder - 1
                    if start_i < 0:
                        start_i = 0

                    for idx in range(start_i, limit + 1):
                        # Retract from tail back toward start
                        rev_idx = tlen - 1 - idx
                        bo = offs[rev_idx]
                        p = bo // 3
                        if idx == h or (IS_DOUBLE_RES and idx == h - 1):
                            work[bo] = 255
                            work[bo + 1] = 245
                            work[bo + 2] = 210
                            hdr[p] = 255
                        elif idx >= h - shoulder:
                            work[bo] = (bg[bo] + 255) >> 1
                            work[bo + 1] = (bg[bo + 1] + 215) >> 1
                            work[bo + 2] = (bg[bo + 2] + 130) >> 1
                            hdr[p] = 140
                        else:
                            work[bo] = bg[bo]
                            work[bo + 1] = bg[bo + 1]
                            work[bo + 2] = bg[bo + 2]
                            settled_hdr[p] = bg_h[p]
                            hdr[p] = bg_h[p]

        show_flat_buffer(work, "UN-ZIP RETRACT REVEAL", cycle_info, hdr)
        wait_frame(frame_start)
        tick += 1
        if all_done:
            break


def _run_shatter_drop(cycle_info):
    """Fracture canvas along crisp 1-pixel hairline seams; colored shards tumble cleanly off bottom."""
    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    base = _BASE_BUF
    base_h = _BASE_HDR_BUF
    hdr = _HDR_BUF

    gx = 4 if IS_DOUBLE_RES else 3
    gy = 5 if IS_DOUBLE_RES else 4
    cw = cols / float(gx)
    ch = rows / float(gy)

    # Create jittered tile centers (Voronoi chunky shards)
    centers = []
    for ty in range(gy):
        for tx in range(gx):
            cx = (tx + 0.5) * cw + random.uniform(-0.22, 0.22) * cw
            cy = (ty + 0.5) * ch + random.uniform(-0.22, 0.22) * ch
            # Bottom rows release first with slight randomness
            delay = ty * 1.3 + random.uniform(0.0, 2.2)
            vx = random.uniform(-0.20, 0.20) * SIZE_SCALE
            grav = random.uniform(0.32, 0.48) * SIZE_SCALE
            centers.append((cx, cy, delay, vx, grav))

    n_tiles = len(centers)
    tile_map = bytearray(NUM_PIXELS)
    for y in range(rows):
        row_off = y * cols
        for x in range(cols):
            best_i = 0
            best_d = 1e9
            for i in range(n_tiles):
                dx = x - centers[i][0]
                dy = y - centers[i][1]
                d = dx * dx + dy * dy
                if d < best_d:
                    best_d = d
                    best_i = i
            tile_map[row_off + x] = best_i

    # Detect exact 1-pixel hairline cracks (one side of each Voronoi boundary only)
    tiles = [[] for _ in range(n_tiles)]
    crack_pixels = []
    for y in range(rows):
        row_off = y * cols
        for x in range(cols):
            p_i = row_off + x
            tid = tile_map[p_i]
            is_crack = 0
            if x + 1 < cols and tile_map[p_i + 1] != tid:
                is_crack = 1
            elif y + 1 < rows and tile_map[p_i + cols] != tid:
                is_crack = 1
            tiles[tid].append((x, y, p_i * 3, is_crack))
            if is_crack:
                crack_pixels.append(p_i)

    # Brief, crisp 1-pixel hairline fracture flash (3 frames, subtle glint)
    for f in range(3):
        frame_start = ticks_ms()
        work[:] = base
        hdr[:] = base_h
        chdr = 95 + f * 25
        for p_i in crack_pixels:
            bo = p_i * 3
            work[bo] = (base[bo] + 255) >> 1
            work[bo + 1] = (base[bo + 1] + 240) >> 1
            work[bo + 2] = (base[bo + 2] + 205) >> 1
            hdr[p_i] = chdr
        show_flat_buffer(work, "SHATTER FRACTURE!", cycle_info, hdr)
        wait_frame(frame_start)

    # Gravity tumble off bottom -- clean colored shards without distracting fat cracks
    for frame in range(SHATTER_FRAMES):
        frame_start = ticks_ms()
        work[:] = _BG_BUF
        hdr[:] = _BG_HDR_BUF
        remaining = 0

        for i in range(n_tiles):
            _, _, delay, vx, grav = centers[i]
            t_fall = frame - delay
            if t_fall <= 0.0:
                dx_t = 0
                dy_t = 0
                # Faint fading hairline only while tile is still locked in place
                edge_hdr = max(0, 95 - frame * 25)
            else:
                dx_t = int(round(vx * t_fall))
                dy_t = -int(round(grav * t_fall * t_fall))
                edge_hdr = 0

            for ox, oy, src_bo, is_crack in tiles[i]:
                rx = ox + dx_t
                ry = oy + dy_t
                if 0 <= rx < cols and 0 <= ry < rows:
                    remaining += 1
                    dst_p = ry * cols + rx
                    dst_bo = dst_p * 3
                    if is_crack and edge_hdr > 30:
                        work[dst_bo] = (base[src_bo] * 160 + 255 * 96) >> 8
                        work[dst_bo + 1] = (base[src_bo + 1] * 160 + 235 * 96) >> 8
                        work[dst_bo + 2] = (base[src_bo + 2] * 160 + 190 * 96) >> 8
                        hdr[dst_p] = edge_hdr
                    else:
                        work[dst_bo] = base[src_bo]
                        work[dst_bo + 1] = base[src_bo + 1]
                        work[dst_bo + 2] = base[src_bo + 2]
                        hdr[dst_p] = base_h[src_bo // 3]

        show_flat_buffer(work, "SHATTER DROP REVEAL (%d LEDs)" % remaining, cycle_info, hdr)
        wait_frame(frame_start)
        if remaining == 0:
            break


def _run_ember_dissolve(cycle_info):
    """Sparkling directional/radial wave flips pixels from _BASE_BUF to _BG_BUF with HDR pops."""
    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    base = _BASE_BUF
    bg = _BG_BUF
    base_h = _BASE_HDR_BUF
    bg_h = _BG_HDR_BUF
    hdr = _HDR_BUF

    wave_mode = random.choice(["diag", "vertical", "horizontal", "radial"])
    thr = array.array("H", [0] * NUM_PIXELS)
    cx = (cols - 1) * 0.5
    cy = (rows - 1) * 0.5
    max_r = math.sqrt(cx * cx + cy * cy) + 0.01

    p = 0
    for y in range(rows):
        for x in range(cols):
            if wave_mode == "diag":
                u = (x / float(max(1, cols - 1)) + y / float(max(1, rows - 1))) * 0.5
            elif wave_mode == "vertical":
                u = y / float(max(1, rows - 1))
            elif wave_mode == "horizontal":
                u = x / float(max(1, cols - 1))
            else:
                u = math.sqrt((x - cx) * (x - cx) + (y - cy) * (y - cy)) / max_r
            # Mix smooth wave with randomized sparkle jitter
            val = u * 0.62 + random.random() * 0.38
            thr[p] = int(val * 1000.0)
            p += 1

    if random.random() < 0.5:
        for i in range(NUM_PIXELS):
            thr[i] = 1000 - thr[i]

    for frame in range(DISSOLVE_FRAMES):
        frame_start = ticks_ms()
        front = int(((frame + 1) / float(DISSOLVE_FRAMES - 2)) * 1160.0)
        p = 0
        bo = 0
        while p < NUM_PIXELS:
            delta = front - thr[p]
            if delta < 0:
                work[bo] = base[bo]
                work[bo + 1] = base[bo + 1]
                work[bo + 2] = base[bo + 2]
                hdr[p] = base_h[p]
            elif delta < 75:
                # Crisp HDR gold/white spark pop right as pixel flips
                work[bo] = 255
                work[bo + 1] = 240
                work[bo + 2] = 175
                hdr[p] = 245
            elif delta < 165:
                # Softly settle from warm spark into revealed _BG_BUF
                ct = ((delta - 75) * 256) // 90
                inv_ct = 256 - ct
                work[bo] = (255 * inv_ct + bg[bo] * ct + 128) >> 8
                work[bo + 1] = (210 * inv_ct + bg[bo + 1] * ct + 128) >> 8
                work[bo + 2] = (120 * inv_ct + bg[bo + 2] * ct + 128) >> 8
                hdr[p] = (135 * inv_ct + bg_h[p] * ct + 128) >> 8
            else:
                work[bo] = bg[bo]
                work[bo + 1] = bg[bo + 1]
                work[bo + 2] = bg[bo + 2]
                hdr[p] = bg_h[p]
            p += 1
            bo += 3

        show_flat_buffer(work, "EMBER DISSOLVE REVEAL", cycle_info, hdr)
        wait_frame(frame_start)


def _run_melt_drip(cycle_info):
    """Columns droop downward like melting paint, exposing crisp _BG_BUF from the top down."""
    cols = NUM_COLS
    rows = NUM_ROWS
    work = _WORK_BUF
    base = _BASE_BUF
    base_h = _BASE_HDR_BUF
    hdr = _HDR_BUF

    # Generate smooth organic column speeds & start delays (3-tap smoothed random profile)
    raw_spd = [random.uniform(0.75, 1.45) for _ in range(cols)]
    raw_del = [random.uniform(0.0, 4.5) for _ in range(cols)]
    col_spd = []
    col_del = []
    for x in range(cols):
        xl = max(0, x - 1)
        xr = min(cols - 1, x + 1)
        col_spd.append((raw_spd[xl] + 2.0 * raw_spd[x] + raw_spd[xr]) * 0.25)
        col_del.append((raw_del[xl] + 2.0 * raw_del[x] + raw_del[xr]) * 0.25)

    for frame in range(MELT_FRAMES):
        frame_start = ticks_ms()
        work[:] = _BG_BUF
        hdr[:] = _BG_HDR_BUF
        remaining = 0

        for x in range(cols):
            t_m = frame - col_del[x]
            if t_m <= 0.0:
                drop = 0
            else:
                drop = int(round(0.14 * rows * col_spd[x] * (t_m ** 1.38) / (MELT_FRAMES * 0.45)))

            if drop >= rows:
                continue

            # Top edge of remaining melting column sits at y = rows - 1 - drop
            lip_y = rows - 1 - drop
            for oy in range(drop, rows):
                ry = oy - drop
                remaining += 1
                src_p = oy * cols + x
                src_bo = src_p * 3
                dst_p = ry * cols + x
                dst_bo = dst_p * 3
                if drop > 0 and ry >= lip_y - 1:
                    # Glossy HDR sheen along receding drip edge
                    work[dst_bo] = min(255, (base[src_bo] * 170 + 255 * 86) >> 8)
                    work[dst_bo + 1] = min(255, (base[src_bo + 1] * 170 + 230 * 86) >> 8)
                    work[dst_bo + 2] = min(255, (base[src_bo + 2] * 170 + 185 * 86) >> 8)
                    hdr[dst_p] = 155 if ry == lip_y else 80
                else:
                    work[dst_bo] = base[src_bo]
                    work[dst_bo + 1] = base[src_bo + 1]
                    work[dst_bo + 2] = base[src_bo + 2]
                    hdr[dst_p] = base_h[src_p]

        show_flat_buffer(work, "MELT DRIP REVEAL (%d LEDs)" % remaining, cycle_info, hdr)
        wait_frame(frame_start)
        if remaining == 0:
            break


# =============================================================================
# Core Animation Cycle (Zero-Black Reveal + Live Overdraw)
# =============================================================================
def run_cycle(palette, chosen_path_style, flow_mode, chaser_style, hold_style, transition_mode):
    """
    Executes one complete zero-black-screen cycle:
    1. Live Overdraw: Lead Line(s) & parallel gradient chasers sweep directly over
       whatever tapestry is currently on _CANVAS_BUF (with HDR specular tips!).
    2. Hold Phase: Steady pristine admire OR Breathing Contour Wave ripple.
    3. Zero-Black Transition:
       - direct_overdraw: holds briefly and returns directly for next live sweep.
       - all other modes: pre-computes a contrasting next backdrop tapestry into
         _BG_BUF, uncovers it via the chosen effect, admires it briefly, and copies
         it into _CANVAS_BUF so the next cycle's live sweep glides right over it.
    Returns the palette currently visible on _CANVAS_BUF (so next cycle contrasts it).
    """
    canvas = _CANVAS_BUF
    canvas_hdr = _CANVAS_HDR_BUF
    hdr = _HDR_BUF

    # Backward-compatible mode aliases
    if transition_mode == "pull_away":
        transition_mode = "fiery_pull"
    elif transition_mode == "burn_away":
        transition_mode = "fiery_burn"
    elif transition_mode == "fade_to_solid":
        transition_mode = "crossfade"
    elif transition_mode == "portal_burn":
        transition_mode = "burning_paper"

    alt_palette = pick_contrasting_palette([palette]) if chaser_style == "split_palette" else None
    path_name, lead_paths = generate_lead_paths(chosen_path_style)
    tracks, layer_groups = build_parallel_tracks(
        lead_paths, palette, flow_mode, chaser_style, alt_palette
    )

    trans_labels = {
        "direct_overdraw": "Direct Overdraw",
        "crossfade": "Crossfade",
        "fiery_pull": "Fiery Pull",
        "fiery_burn": "Fiery Burn",
        "double_slash": "Double-Slash 4-Way",
        "burning_paper": "Burning Paper",
        "retract_unzip": "Un-Zip Retract",
        "shatter_drop": "Shatter Drop",
        "ember_dissolve": "Ember Dissolve",
        "melt_drip": "Melt Drip",
    }
    chaser_labels = {
        "normal": "",
        "zipper": " [Zipper]",
        "split_palette": " [Split]",
        "contour_stripe": " [Contour]",
    }
    trans_name = trans_labels.get(transition_mode, transition_mode)
    pal_label = (
        "%s + %s" % (palette["name"], alt_palette["name"])
        if alt_palette is not None
        else palette["name"]
    )
    cycle_info = "%s | %s%s | %s" % (
        pal_label, path_name, chaser_labels.get(chaser_style, ""), trans_name
    )

    # 1. Animate Lead Line(s) and Parallel Chasers directly over existing tapestry
    tick = 0
    lit_count = 0
    shoulder_span = 2 if IS_DOUBLE_RES else 1
    while True:
        frame_start = ticks_ms()
        hdr[:] = canvas_hdr
        all_done = True
        for t in tracks:
            if not t["done"]:
                all_done = False
                if tick >= t["start_tick"]:
                    spd = t["speed"]
                    h = t["head_idx"] + spd
                    t["head_idx"] = h
                    offs = t["offsets"]
                    track_len = len(offs)

                    if h >= track_len + shoulder_span:
                        t["done"] = True

                    limit = track_len - 1 if h >= track_len else h
                    if limit > t["lit_upto"]:
                        lit_count += limit - t["lit_upto"]
                        t["lit_upto"] = limit

                    start_i = h - spd - shoulder_span - 1
                    if start_i < 0:
                        start_i = 0

                    cr, cg, cb = t["color"]
                    sr, sg, sb = t["shoulder"]
                    chdr = t["hdr"]
                    for idx in range(start_i, limit + 1):
                        bo = offs[idx]
                        p = bo // 3
                        if idx == h or (IS_DOUBLE_RES and idx == h - 1):
                            canvas[bo] = 255
                            canvas[bo + 1] = 255
                            canvas[bo + 2] = 255
                            hdr[p] = 255
                        elif idx >= h - shoulder_span:
                            canvas[bo] = sr
                            canvas[bo + 1] = sg
                            canvas[bo + 2] = sb
                            hdr[p] = 115
                        else:
                            canvas[bo] = cr
                            canvas[bo + 1] = cg
                            canvas[bo + 2] = cb
                            canvas_hdr[p] = chdr
                            hdr[p] = chdr

        status = "Live Chasers (%d/%d LEDs)" % (min(lit_count, NUM_PIXELS), NUM_PIXELS)
        show_flat_buffer(canvas, status, cycle_info, hdr)
        wait_frame(frame_start)
        tick += 1

        if all_done:
            # Ensure crisp final tapestry with its subtle pattern HDR relief
            show_flat_buffer(canvas, "Completed Gradient Tapestry", cycle_info, canvas_hdr)
            break

    # 2. Hold Phase: Steady admire OR Breathing Contour Wave
    if hold_style == "contour_wave":
        pal_a = palette["colors"]
        pal_b = alt_palette["colors"] if (alt_palette is not None) else list(reversed(pal_a))
        wave_dir = 1.0 if flow_mode == "outward" else -1.0
        use_stripe = (chaser_style == "contour_stripe")
        for frame in range(CONTOUR_HOLD_FRAMES):
            frame_start = ticks_ms()
            u = (frame + 1) / float(CONTOUR_HOLD_FRAMES)
            # Smooth S-curve phase shift (0.0 -> 0.75) with seamless ping-pong gradient
            ease = 0.5 * (1.0 - math.cos(u * math.pi))
            phase = wave_dir * 0.75 * ease
            for offs, base_t, is_alt, s_dim, base_frac, is_lead, lvl, w_cyc in layer_groups:
                nt = ping_pong(base_t + phase)
                col = scale_color(get_gradient_color(pal_b if is_alt else pal_a, nt), s_dim)
                cr, cg, cb = col
                nhdr = _compute_pattern_hdr(col, base_frac + phase * 0.5, is_lead, use_stripe, lvl, w_cyc)
                for i in range(len(offs)):
                    bo = offs[i]
                    canvas[bo] = cr
                    canvas[bo + 1] = cg
                    canvas[bo + 2] = cb
                    canvas_hdr[bo // 3] = nhdr
            show_flat_buffer(canvas, "Breathing Contour Wave", cycle_info, canvas_hdr)
            wait_frame(frame_start)
    else:
        for _ in range(PATTERN_HOLD_FRAMES):
            frame_start = ticks_ms()
            show_flat_buffer(canvas, "Completed Gradient Tapestry", cycle_info, canvas_hdr)
            wait_frame(frame_start)

    _BASE_BUF[:] = canvas
    _BASE_HDR_BUF[:] = canvas_hdr

    # 3. Direct Overdraw skips destructive reveal
    if transition_mode == "direct_overdraw":
        for _ in range(DIRECT_HOLD_FRAMES):
            frame_start = ticks_ms()
            show_flat_buffer(_BASE_BUF, "Direct Overdraw (Next sweep incoming...)", cycle_info, _BASE_HDR_BUF)
            wait_frame(frame_start)
        return palette

    # 4. Pre-compute contrasting next tapestry into _BG_BUF (+ _BG_HDR_BUF) so destruction ALWAYS reveals art
    bg_palette, bg_path_name = precompute_pattern_to_buf(
        _BG_BUF, [palette, alt_palette], REVEAL_DIM_FACTOR, _BG_HDR_BUF
    )

    if transition_mode == "crossfade":
        _run_crossfade(cycle_info)
    elif transition_mode == "fiery_pull":
        _run_fiery_pull(cycle_info)
    elif transition_mode == "fiery_burn":
        _run_fiery_burn(cycle_info)
    elif transition_mode == "double_slash":
        _run_double_slash(cycle_info)
    elif transition_mode == "burning_paper":
        _run_burning_paper(cycle_info)
    elif transition_mode == "retract_unzip":
        _run_retract_unzip(tracks, cycle_info)
    elif transition_mode == "shatter_drop":
        _run_shatter_drop(cycle_info)
    elif transition_mode == "ember_dissolve":
        _run_ember_dissolve(cycle_info)
    elif transition_mode == "melt_drip":
        _run_melt_drip(cycle_info)
    else:
        _run_fiery_pull(cycle_info)

    # Hand off newly revealed backdrop onto _CANVAS_BUF and admire briefly before live overdraw
    canvas[:] = _BG_BUF
    canvas_hdr[:] = _BG_HDR_BUF
    reveal_label = "Uncovered: %s (%s) -> Live Sweep Next" % (bg_palette["name"], bg_path_name)
    for _ in range(REVEAL_HOLD_FRAMES):
        frame_start = ticks_ms()
        show_flat_buffer(canvas, reveal_label, cycle_info, canvas_hdr)
        wait_frame(frame_start)

    return bg_palette


def _pick_mode(setting, choices, idx_ref):
    if setting in choices:
        return setting, idx_ref
    if setting == "cycle":
        return choices[idx_ref % len(choices)], idx_ref + 1
    return random.choice(choices), idx_ref


def main():
    """Main execution loop cycling across palettes, geometries, chasers, holds, and reveals."""
    print(
        "Starting Zig-Zag & Arc Chaser (%s: %dx%d visible, %d LEDs, %s) on GP%d | "
        "kernel=%s | HDR=%s | max=%dmA"
        % (
            CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"],
            PIN_NUM, KERNEL_MODE, "ON" if HDR_MODE else "OFF", MAX_CURRENT_MA,
        )
    )

    flow_list = ["outward", "inward"]
    palette_index = random.randint(0, len(PALETTES) - 1)
    style_index = random.randint(0, len(ALL_PATH_STYLES) - 1)
    flow_index = random.randint(0, len(flow_list) - 1)
    chaser_index = random.randint(0, len(ALL_CHASER_STYLES) - 1)
    hold_index = random.randint(0, len(ALL_HOLD_STYLES) - 1)
    trans_index = random.randint(0, len(ALL_TRANSITIONS) - 1)

    # Seed initial canvas immediately with a full gradient tapestry + subtle HDR relief
    visible_palette, seed_path = precompute_pattern_to_buf(
        _CANVAS_BUF, [], REVEAL_DIM_FACTOR, _CANVAS_HDR_BUF
    )
    if IS_MICROPYTHON:
        gc.collect()
    show_flat_buffer(
        _CANVAS_BUF,
        "Initial Tapestry Seeded (%s)" % seed_path,
        "%s | Ready" % visible_palette["name"],
        _CANVAS_HDR_BUF,
    )

    try:
        while True:
            if PALETTE_MODE == "random":
                palette = pick_contrasting_palette([visible_palette])
            else:
                palette = PALETTES[palette_index % len(PALETTES)]
                palette_index += 1
                if visible_palette is not None and palette["name"] == visible_palette["name"]:
                    palette = PALETTES[palette_index % len(PALETTES)]
                    palette_index += 1

            style, style_index = _pick_mode(PATH_STYLE, ALL_PATH_STYLES, style_index)
            flow, flow_index = _pick_mode(GRADIENT_FLOW, flow_list, flow_index)
            c_style, chaser_index = _pick_mode(CHASER_STYLE, ALL_CHASER_STYLES, chaser_index)
            h_style, hold_index = _pick_mode(HOLD_STYLE, ALL_HOLD_STYLES, hold_index)

            mode_setting = TRANSITION_MODE if "TRANSITION_MODE" in globals() else DISSOLVE_MODE
            if mode_setting in ("pull_away", "fiery_pull"):
                trans = "fiery_pull"
            elif mode_setting in ("burn_away", "fiery_burn"):
                trans = "fiery_burn"
            elif mode_setting == "fade_to_solid":
                trans = "crossfade"
            else:
                trans, trans_index = _pick_mode(mode_setting, ALL_TRANSITIONS, trans_index)

            visible_palette = run_cycle(palette, style, flow, c_style, h_style, trans)
            if IS_MICROPYTHON:
                gc.collect()

    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\nSimulation stopped by user.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
