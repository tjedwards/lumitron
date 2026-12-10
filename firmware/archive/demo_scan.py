import math
import random
import sys
import time
from array import array

import devices

try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

if not IS_MICROPYTHON:
    if not hasattr(time, "ticks_ms"):
        time.ticks_ms = lambda: int(time.time() * 1000)
    if not hasattr(time, "ticks_diff"):
        time.ticks_diff = lambda a, b: a - b
    if not hasattr(time, "ticks_us"):
        time.ticks_us = lambda: int(time.time() * 1000000)
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)

# --- Matrix & Hardware Configuration (Required via devices.py) ---
CFG = devices.get_device_config()
devices.seed_rng()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

DIAG_SCALE = math.sqrt(NUM_COLS * NUM_COLS + NUM_ROWS * NUM_ROWS) / math.sqrt(11 * 11 + 16 * 16)
IS_HI_RES = (NUM_COLS >= 18 or NUM_ROWS >= 24)

BRIGHTNESS = 0.02  # Sub-pixel precision scale (0.0 to 1.0)

# =============================================================================
# Directional Multi-Angle Scan Engine with Painted Background Canvas
#
# High-speed ESP32-S3 MicroPython architecture:
#   - Cached sorted fixed-point (Q8) 1D projections per angle with sliding cursors.
#   - Direct writes to NeoPixel's raw bytearray (np.buf) -- zero tuple allocs.
#   - Auto-compiled @micropython.viper (with @micropython.native / Python fallback)
#     inner loops for C-speed beam accumulation & canvas flush (~1-2 ms CPU/frame).
#   - Flicker-free preset transitions: beams seamlessly paint or wipe over the
#     existing canvas instead of blanking the screen.
# =============================================================================

FRAME_MS = 22               # ~45 FPS target (matches 672-LED WS2812 wire ceiling)
MAX_SCAN_MA = 2500.0        # Safe 5V PSU rail current ceiling (2.5 Amps)
MA_PER_LEVEL = 20.0 / 255.0 # Conservative WS2812 current estimate per channel level
IDLE_MA_PER_LED = 0.6       # Static idle draw per LED when unlit

# Paint Canvas
ENABLE_PAINT = True
PAINT_STRENGTH = 0.12       # Faintness of painted background (fraction of peak BRIGHTNESS)

MAX_ACTIVE_BEAMS = 3
SPEED_MIN = 3.2 * DIAG_SCALE
SPEED_MAX = 7.5 * DIAG_SCALE
TRAIL_MIN = 3.0 * DIAG_SCALE
TRAIL_MAX = 5.2 * DIAG_SCALE
FRONT_SHOULDER = 0.65 * (1.0 + (DIAG_SCALE - 1.0) * 0.5)
DECAY_POWER = 1.9
INTERSECT_CEILING = 2.0

# Fixed-point Q8 bias so all projected coordinates are strictly non-negative uint16
S_BIAS_Q8 = 4096

# Precomputed byte LUTs (0..255) for viper/native fixed-point kernels
TRAIL_LUT_B = bytearray(min(255, int(((1.0 - (i / 127.0)) ** DECAY_POWER) * 255.0 + 0.5)) for i in range(128))
FRONT_LUT_B = bytearray(min(255, int(((1.0 - (i / 31.0)) ** 2) * 255.0 + 0.5)) for i in range(32))
SCALE_LUT_B = bytearray(min(255, int(i * BRIGHTNESS + 0.5)) for i in range(513))
INTERSECT_CEIL_I = int(255.0 * INTERSECT_CEILING + 0.5)

# Precomputed byte offsets into np.buf (idx * 3) for every visible pixel
IDX_BUF_U16 = array("H", [idx * 3 for idx in IDX_FLAT])

# --- Palette: Vibrant saturated colors as (0..255) integer triples ---
PURE_COLORS = (
    (255,   0,   0),    # Red
    (  0, 255,   0),    # Green
    (  0,  51, 255),    # Blue
    (  0, 255, 230),    # Cyan
    (255,   0, 204),    # Magenta
    (255, 204,   0),    # Amber Yellow
    (102,   0, 255),    # Electric Violet
    (255,  77,   0),    # Flame Orange
)

CARDINAL_ANGLES = (
    (1, 0), (-1, 0),
    (0, 1), (0, -1),
)

DIAGONAL_45 = (
    (1, 1), (-1, 1), (1, -1), (-1, -1),
)

DIAGONAL_ASPECT = (
    (2, 1), (-2, 1), (2, -1), (-2, -1),
    (1, 2), (-1, 2), (1, -2), (-1, -2),
)

DIAGONAL_CORNER = (
    (2, 3), (-2, 3), (2, -3), (-2, -3),
)

ALL_DIAGONALS = DIAGONAL_45 + DIAGONAL_ASPECT + DIAGONAL_CORNER
ALL_ANGLES = CARDINAL_ANGLES + ALL_DIAGONALS

# --- Tune Mode Presets ---
TUNE_MODE = True
TUNE_PRESET_S = 10

TUNE_PRESETS = [
    # (label, angle_pool, max_beams, trail_mul, speed_mul, paint_on, frame_ms)
    ("Painted canvas (All angles mixed) [default]", ALL_ANGLES, 3, 1.0, 1.0, True, 22),
    ("Painted canvas (Pure 45 deg diagonal cross)", DIAGONAL_45, 2, 1.0, 1.0, True, 22),
    ("Painted canvas (Cardinals + Diagonals)", ALL_ANGLES, 3, 1.0, 1.1, True, 22),
    ("Clean black canvas (No paint, all angles)", ALL_ANGLES, 3, 1.0, 1.0, False, 22),
    ("Painted canvas (Long comet diagonals)", ALL_DIAGONALS, 2, 1.6, 0.85, True, 22),
    ("Painted canvas (Multi-angle diagonals)", ALL_DIAGONALS, 3, 1.0, 1.0, True, 22),
    ("Clean black canvas (Pure 45 deg cross)", DIAGONAL_45, 2, 1.0, 1.0, False, 22),
    ("Painted canvas (Slow atmospheric laser)", ALL_ANGLES, 2, 1.3, 0.6, True, 22),
]

PRINT_STATS = True

# --- Mode Indicator Settings ---
SHOW_INDICATOR = False
INDICATOR_STYLE = "corner"   # "corner", "pips", or "splash_only"
INDICATOR_CORNER = "top-left"
INDICATOR_SPLASH = False
SPLASH_DURATION_S = 1.4
SHOW_STATIC_INDICATOR = False

FONT_3x5 = {
    '0': ("###", "#.#", "#.#", "#.#", "###"),
    '1': (".#.", "##.", ".#.", ".#.", "###"),
    '2': ("###", "..#", "###", "#..", "###"),
    '3': ("###", "..#", "###", "..#", "###"),
    '4': ("#.#", "#.#", "###", "..#", "..#"),
    '5': ("###", "#..", "###", "..#", "###"),
    '6': ("###", "#..", "###", "#.#", "###"),
    '7': ("###", "..#", "..#", "..#", "..#"),
    '8': ("###", "#.#", "###", "#.#", "###"),
    '9': ("###", "#.#", "###", "..#", "###"),
}


class MockNeoPixel:
    """Real-time ANSI truecolor terminal simulator matching MicroPython NeoPixel.buf layout."""
    ORDER = (0, 1, 2, 3)

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.last_render_time = 0.0
        self.status_line = ""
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

    def set_status(self, status):
        self.status_line = status

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: DIRECTIONAL SCAN (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.status_line:
            lines.append("Status: %s\033[K\n" % self.status_line)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\n")

        inv_b = 1.0 / max(0.01, BRIGHTNESS)
        buf = self.buf
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d   |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                bo = IDX_FLAT[row_off + col] * 3
                r, g, b = buf[bo], buf[bo + 1], buf[bo + 2]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                else:
                    cr = min(255, max(0, int(r * inv_b)))
                    cg = min(255, max(0, int(g * inv_b)))
                    cb = min(255, max(0, int(b * inv_b)))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\n")
        lines.append("Press Ctrl+C to exit.\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)

# Detect NeoPixel raw buffer channel offsets (GRB on WS2812 -> R=1, G=0, B=2)
NP_BUF = np.buf
R_OFF = np.ORDER[0]
G_OFF = np.ORDER[1]
B_OFF = np.ORDER[2]


# =============================================================================
# High-Speed Fixed-Point Kernels (Viper -> Native -> Pure Python Auto-Select)
# =============================================================================
def _accum_beam_py(ss, sp, params, bufs):
    lo = params[0]
    hi = params[1]
    pos_q8 = params[2]
    inv_fw = params[3]
    inv_tl = params[4]
    cr = params[5]
    cg = params[6]
    cb = params[7]
    fl = bufs[0]
    tl = bufs[1]
    ar = bufs[2]
    ag = bufs[3]
    ab = bufs[4]
    bc = bufs[5]

    k = lo
    while k < hi:
        d = pos_q8 - ss[k]
        if d <= 0:
            fi = ((-d) * inv_fw) >> 16
            iv = fl[31 if fi > 31 else fi]
        else:
            li = (d * inv_tl) >> 16
            iv = tl[127 if li > 127 else li]
        if iv:
            px = sp[k]
            ar[px] += (iv * cr) >> 8
            ag[px] += (iv * cg) >> 8
            ab[px] += (iv * cb) >> 8
            bc[px] += 1
        k += 1


def _flush_frame_py(params, bufs):
    num_px = params[0]
    ceil_i = params[1]
    r_off = params[2]
    g_off = params[3]
    b_off = params[4]
    can_r = bufs[0]
    can_g = bufs[1]
    can_b = bufs[2]
    ar = bufs[3]
    ag = bufs[4]
    ab = bufs[5]
    bc = bufs[6]
    sl = bufs[7]
    idx_b = bufs[8]
    nb = bufs[9]

    total = 0
    px = 0
    while px < num_px:
        rv = can_r[px] + ar[px]
        gv = can_g[px] + ag[px]
        bv = can_b[px] + ab[px]
        if bc[px] > 1:
            rv = (rv * ceil_i) // (ceil_i + rv)
            gv = (gv * ceil_i) // (ceil_i + gv)
            bv = (bv * ceil_i) // (ceil_i + bv)
        or_ = sl[512 if rv > 512 else rv]
        og_ = sl[512 if gv > 512 else gv]
        ob_ = sl[512 if bv > 512 else bv]
        bo = idx_b[px]
        nb[bo + r_off] = or_
        nb[bo + g_off] = og_
        nb[bo + b_off] = ob_
        total += or_ + og_ + ob_
        ar[px] = 0
        ag[px] = 0
        ab[px] = 0
        bc[px] = 0
        px += 1
    return total


def _build_kernels():
    """Compile viper (or native) Xtensa machine-code kernels on MicroPython with self-test."""
    if not IS_MICROPYTHON:
        return _accum_beam_py, _flush_frame_py, "python"

    try:
        import micropython

        @micropython.viper
        def _accum_viper(ss_o, sp_o, params_o, bufs):
            ss = ptr16(ss_o)
            sp = ptr16(sp_o)
            par = ptr32(params_o)
            lo = int(par[0])
            hi = int(par[1])
            pos_q8 = int(par[2])
            inv_fw = int(par[3])
            inv_tl = int(par[4])
            cr = int(par[5])
            cg = int(par[6])
            cb = int(par[7])
            fl = ptr8(bufs[0])
            tl = ptr8(bufs[1])
            ar = ptr16(bufs[2])
            ag = ptr16(bufs[3])
            ab = ptr16(bufs[4])
            bc = ptr8(bufs[5])

            k = lo
            while k < hi:
                d = pos_q8 - int(ss[k])
                if d <= 0:
                    fi = ((0 - d) * inv_fw) >> 16
                    if fi > 31:
                        fi = 31
                    iv = int(fl[fi])
                else:
                    li = (d * inv_tl) >> 16
                    if li > 127:
                        li = 127
                    iv = int(tl[li])
                if iv != 0:
                    px = int(sp[k])
                    ar[px] = int(ar[px]) + ((iv * cr) >> 8)
                    ag[px] = int(ag[px]) + ((iv * cg) >> 8)
                    ab[px] = int(ab[px]) + ((iv * cb) >> 8)
                    bc[px] = int(bc[px]) + 1
                k += 1

        @micropython.viper
        def _flush_viper(params_o, bufs) -> int:
            par = ptr32(params_o)
            num_px = int(par[0])
            ceil_i = int(par[1])
            r_off = int(par[2])
            g_off = int(par[3])
            b_off = int(par[4])
            can_r = ptr8(bufs[0])
            can_g = ptr8(bufs[1])
            can_b = ptr8(bufs[2])
            ar = ptr16(bufs[3])
            ag = ptr16(bufs[4])
            ab = ptr16(bufs[5])
            bc = ptr8(bufs[6])
            sl = ptr8(bufs[7])
            idx_b = ptr16(bufs[8])
            nb = ptr8(bufs[9])

            total = 0
            px = 0
            while px < num_px:
                rv = int(can_r[px]) + int(ar[px])
                gv = int(can_g[px]) + int(ag[px])
                bv = int(can_b[px]) + int(ab[px])
                if int(bc[px]) > 1:
                    rv = (rv * ceil_i) // (ceil_i + rv)
                    gv = (gv * ceil_i) // (ceil_i + gv)
                    bv = (bv * ceil_i) // (ceil_i + bv)
                if rv > 512:
                    rv = 512
                if gv > 512:
                    gv = 512
                if bv > 512:
                    bv = 512
                or_ = int(sl[rv])
                og_ = int(sl[gv])
                ob_ = int(sl[bv])
                bo = int(idx_b[px])
                nb[bo + r_off] = or_
                nb[bo + g_off] = og_
                nb[bo + b_off] = ob_
                total += or_ + og_ + ob_
                ar[px] = 0
                ag[px] = 0
                ab[px] = 0
                bc[px] = 0
                px += 1
            return total

        # 1-pixel self-test to confirm viper works cleanly on this firmware
        _ts = array("H", [4096])
        _tp = array("H", [0])
        _tar = array("H", [0])
        _tag = array("H", [0])
        _tab = array("H", [0])
        _tbc = bytearray(1)
        _tc = bytearray(1)
        _tnb = bytearray(3)
        _tidx = array("H", [0])
        _tpar1 = array("i", [0, 1, 4096, 1024, 1024, 255, 0, 0])
        _accum_viper(_ts, _tp, _tpar1, (FRONT_LUT_B, TRAIL_LUT_B, _tar, _tag, _tab, _tbc))
        _tpar2 = array("i", [1, INTERSECT_CEIL_I, 1, 0, 2])
        _flush_viper(_tpar2, (_tc, _tc, _tc, _tar, _tag, _tab, _tbc, SCALE_LUT_B, _tidx, _tnb))
        return _accum_viper, _flush_viper, "viper"
    except Exception:
        pass

    try:
        import micropython
        return micropython.native(_accum_beam_py), micropython.native(_flush_frame_py), "native"
    except Exception:
        return _accum_beam_py, _flush_frame_py, "python"


_ACCUM_BEAM, _FLUSH_FRAME, KERNEL_BACKEND = _build_kernels()


# =============================================================================
# Angle Projection Cache & Canvas Buffers
# =============================================================================
_ANGLE_CACHE = {}


def get_angle_projection(dx, dy):
    """
    Return cached sorted fixed-point Q8 projection arrays for sweep vector (dx, dy):
      (sorted_s_q8_u16, sorted_p_u16, s_span_q8)
    where s_q8 = round((s - s_min) * 256) + S_BIAS_Q8 (always non-negative uint16).
    """
    key = (dx, dy)
    cached = _ANGLE_CACHE.get(key)
    if cached is not None:
        return cached

    mag = math.sqrt(dx * dx + dy * dy)
    nx = dx / mag
    ny = dy / mag
    pairs = []
    p = 0
    for y in range(NUM_ROWS):
        y_ny = y * ny
        for x in range(NUM_COLS):
            pairs.append((x * nx + y_ny, p))
            p += 1
    pairs.sort()
    s0 = pairs[0][0]
    s_span = pairs[-1][0] - s0
    ss_q8 = array("H", [int((item[0] - s0) * 256.0 + 0.5) + S_BIAS_Q8 for item in pairs])
    sp_u16 = array("H", [item[1] for item in pairs])
    res = (ss_q8, sp_u16, s_span)
    _ANGLE_CACHE[key] = res
    return res


canvas_r = bytearray(NUM_PIXELS)
canvas_g = bytearray(NUM_PIXELS)
canvas_b = bytearray(NUM_PIXELS)


def clear_canvas():
    for i in range(NUM_PIXELS):
        canvas_r[i] = 0
        canvas_g[i] = 0
        canvas_b[i] = 0


def clear_strip():
    """Turn off all LEDs (including sacrificial LEDs)."""
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


def pick_color(avoid_colors=None):
    if avoid_colors:
        candidates = [c for c in PURE_COLORS if c not in avoid_colors]
        if candidates:
            return random.choice(candidates)
    return random.choice(PURE_COLORS)


class ScanBeam:
    """
    Directional scanning beam using Q8 sorted projections + sliding cursors.
    """
    __slots__ = (
        "speed", "trail_len", "trail_q8", "front_width", "front_q8",
        "inv_trail_q8", "inv_front_q8", "color", "paint_rgb",
        "ss_q8", "sp_u16", "s_span", "pos", "pos_q8", "alive",
        "paint_idx", "tail_idx", "head_idx",
    )

    def __init__(self, dx, dy, speed, trail_len, front_width, color):
        ss_q8, sp_u16, s_span = get_angle_projection(dx, dy)
        self.speed = speed
        self.trail_len = trail_len
        self.trail_q8 = int(trail_len * 256.0 + 0.5)
        self.front_width = front_width
        self.front_q8 = int(front_width * 256.0 + 0.5)
        self.inv_trail_q8 = int((127.0 / trail_len) * 256.0 + 0.5)
        self.inv_front_q8 = int((31.0 / front_width) * 256.0 + 0.5)
        self.color = color
        self.paint_rgb = (
            int(color[0] * PAINT_STRENGTH + 0.5),
            int(color[1] * PAINT_STRENGTH + 0.5),
            int(color[2] * PAINT_STRENGTH + 0.5),
        )
        self.ss_q8 = ss_q8
        self.sp_u16 = sp_u16
        self.s_span = s_span

        # Relative position (0.0 = s_min, s_span = s_max)
        self.pos = -front_width - 0.25 * DIAG_SCALE
        self.pos_q8 = S_BIAS_Q8 + int(self.pos * 256.0)
        self.alive = True
        self.paint_idx = 0
        self.tail_idx = 0
        self.head_idx = 0

    def update(self, dt):
        self.pos += self.speed * dt
        pos_q8 = S_BIAS_Q8 + int(self.pos * 256.0)
        self.pos_q8 = pos_q8
        ss = self.ss_q8
        n = NUM_PIXELS

        limit_hi = pos_q8 + self.front_q8
        hi = self.head_idx
        while hi < n and ss[hi] <= limit_hi:
            hi += 1
        self.head_idx = hi

        limit_lo = pos_q8 - self.trail_q8
        lo = self.tail_idx
        while lo < hi and ss[lo] <= limit_lo:
            lo += 1
        self.tail_idx = lo

        if (self.pos - self.trail_len) > self.s_span:
            self.alive = False


# --- Active Runtime Settings ---
runtime_cfg = {
    "angle_pool": ALL_ANGLES,
    "max_beams": MAX_ACTIVE_BEAMS,
    "trail_mul": 1.0,
    "speed_mul": 1.0,
    "paint": ENABLE_PAINT,
    "frame_ms": FRAME_MS,
}


def apply_preset(angle_pool, max_beams, trail_mul, speed_mul, paint_on, frame_ms, label=None):
    runtime_cfg["angle_pool"] = angle_pool
    runtime_cfg["max_beams"] = max_beams
    runtime_cfg["trail_mul"] = trail_mul
    runtime_cfg["speed_mul"] = speed_mul
    runtime_cfg["paint"] = paint_on
    runtime_cfg["frame_ms"] = frame_ms

    name = label if label else ("Beams:%d Paint:%s Trail:%.1fx Spd:%.1fx" % (max_beams, paint_on, trail_mul, speed_mul))
    if not IS_MICROPYTHON and hasattr(np, "set_status"):
        np.set_status("%s | beams=%d" % (name, max_beams))
    else:
        print(">> %s" % name)
        print("   Max beams: %d | Paint canvas: %s | Angle pool: %d | Target FPS: %d"
              % (max_beams, paint_on, len(angle_pool), 1000 // frame_ms))


def overlay_indicator(mode_num, splash_t):
    """Additive overlay directly into NP_BUF for the on-screen mode indicator."""
    char = str(mode_num)
    glyph = FONT_3x5.get(char)
    g_scale = 2 if IS_HI_RES else 1
    gw = 3 * g_scale
    gh = 5 * g_scale
    nb = NP_BUF
    idx_b = IDX_BUF_U16
    ro, go, bo_ = R_OFF, G_OFF, B_OFF

    def _add_px(x, y, ir, ig, ib):
        if 0 <= x < NUM_COLS and 0 <= y < NUM_ROWS:
            base = idx_b[y * NUM_COLS + x]
            nr = nb[base + ro] + ir
            ng = nb[base + go] + ig
            nbv = nb[base + bo_] + ib
            nb[base + ro] = 255 if nr > 255 else nr
            nb[base + go] = 255 if ng > 255 else ng
            nb[base + bo_] = 255 if nbv > 255 else nbv

    if INDICATOR_SPLASH and glyph and splash_t < SPLASH_DURATION_S:
        hold_s = SPLASH_DURATION_S * 0.55
        fade = 1.0 if splash_t <= hold_s else (SPLASH_DURATION_S - splash_t) / (SPLASH_DURATION_S - hold_s)
        br = int(220 * BRIGHTNESS * fade + 0.5)
        if br > 0:
            br_b = int(br * 1.1)
            sx = (NUM_COLS - gw) // 2
            sy = (NUM_ROWS + gh) // 2 - 1
            for r_i, row_str in enumerate(glyph):
                for c_i, ch in enumerate(row_str):
                    if ch == '#':
                        for sy_i in range(g_scale):
                            y = sy - (r_i * g_scale + sy_i)
                            for sx_i in range(g_scale):
                                _add_px(sx + (c_i * g_scale + sx_i), y, br, br, br_b)

    if INDICATOR_STYLE == "corner" and glyph:
        cx = 1 if INDICATOR_CORNER == "top-left" else (NUM_COLS - 1 - gw)
        cy = NUM_ROWS - 2
        c_br = max(1, int(35 * BRIGHTNESS + 0.5))
        c_br_b = int(c_br * 1.1)
        for r_i, row_str in enumerate(glyph):
            for c_i, ch in enumerate(row_str):
                if ch == '#':
                    for sy_i in range(g_scale):
                        y = cy - (r_i * g_scale + sy_i)
                        for sx_i in range(g_scale):
                            _add_px(cx + (c_i * g_scale + sx_i), y, c_br, c_br, c_br_b)
    elif INDICATOR_STYLE == "pips":
        p_br = max(1, int(40 * BRIGHTNESS + 0.5))
        p_br_b = int(p_br * 1.1)
        step = 2 if IS_HI_RES else 1
        for i in range(mode_num):
            _add_px(1 + i * step, NUM_ROWS - 1, p_br, p_br, p_br_b)


def main():
    devices.seed_rng()

    print(
        "Starting Directional Scan (%s: %dx%d visible, %d LEDs, %s, kernel=%s) on GP%d"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], KERNEL_BACKEND, PIN_NUM)
    )
    print("Brightness: %.1f%%, 5V PSU Rail Current Limit: %.0f mA" % (BRIGHTNESS * 100.0, MAX_SCAN_MA))
    print("Idle draw of %d dark LEDs: ~%.0f mA" % (NUM_LEDS, NUM_LEDS * IDLE_MA_PER_LED))
    if TUNE_MODE:
        print("TUNE MODE: cycling %d presets, %ds each." % (len(TUNE_PRESETS), TUNE_PRESET_S))
    print("Press Ctrl+C in REPL to stop.")

    clear_strip()
    clear_canvas()

    preset_i = 0
    preset_t = 0.0
    splash_t = 0.0
    if TUNE_MODE:
        p = TUNE_PRESETS[0]
        apply_preset(p[1], p[2], p[3], p[4], p[5], p[6], p[0])
    else:
        apply_preset(ALL_ANGLES, MAX_ACTIVE_BEAMS, 1.0, 1.0, ENABLE_PAINT, FRAME_MS)

    active_beams = []
    spawn_delay = 0.0

    # Reusable integer arrays passed to viper/native kernels (zero per-frame alloc)
    acc_r = array("H", [0] * NUM_PIXELS)
    acc_g = array("H", [0] * NUM_PIXELS)
    acc_b = array("H", [0] * NUM_PIXELS)
    beam_counts = bytearray(NUM_PIXELS)

    accum_params = array("i", [0] * 8)
    accum_bufs = (FRONT_LUT_B, TRAIL_LUT_B, acc_r, acc_g, acc_b, beam_counts)
    flush_params = array("i", [NUM_PIXELS, INTERSECT_CEIL_I, R_OFF, G_OFF, B_OFF])
    flush_bufs = (
        canvas_r, canvas_g, canvas_b,
        acc_r, acc_g, acc_b, beam_counts,
        SCALE_LUT_B, IDX_BUF_U16, NP_BUF,
    )

    accum_fn = _ACCUM_BEAM
    flush_fn = _FLUSH_FRAME
    can_r = canvas_r
    can_g = canvas_g
    can_b = canvas_b
    num_px = NUM_PIXELS
    pixels = np

    last = time.ticks_ms()
    stat_start_ms = last
    stat_frames = 0
    stat_work_ms = 0

    try:
        while True:
            now = time.ticks_ms()
            dt = time.ticks_diff(now, last) / 1000.0
            last = now
            if dt <= 0.0:
                dt = 0.001
            elif dt > 0.1:
                dt = 0.1

            # Seamless flicker-free preset cycling (no screen blanking -- beams wipe/paint over remains)
            splash_t += dt
            if TUNE_MODE:
                preset_t += dt
                if preset_t >= TUNE_PRESET_S:
                    preset_t = 0.0
                    splash_t = 0.0
                    prev_paint = runtime_cfg["paint"]
                    preset_i = (preset_i + 1) % len(TUNE_PRESETS)
                    p = TUNE_PRESETS[preset_i]
                    apply_preset(p[1], p[2], p[3], p[4], p[5], p[6], p[0])
                    if prev_paint != runtime_cfg["paint"]:
                        for b in active_beams:
                            b.paint_idx = b.tail_idx

            # 1. Update existing beams and purge finished ones
            for b in active_beams:
                b.update(dt)
            active_beams = [b for b in active_beams if b.alive]

            # 2. Spawn new beams from the active angle pool
            max_beams = runtime_cfg["max_beams"]
            angle_pool = runtime_cfg["angle_pool"]
            trail_mul = runtime_cfg["trail_mul"]
            speed_mul = runtime_cfg["speed_mul"]
            paint_active = runtime_cfg["paint"]

            spawn_delay -= dt
            if len(active_beams) < max_beams and spawn_delay <= 0.0:
                dx, dy = random.choice(angle_pool)
                b_speed = random.uniform(SPEED_MIN, SPEED_MAX) * speed_mul
                b_trail = random.uniform(TRAIL_MIN, TRAIL_MAX) * trail_mul
                active_colors = [b.color for b in active_beams]
                b_color = pick_color(active_colors)
                active_beams.append(ScanBeam(dx, dy, b_speed, b_trail, FRONT_SHOULDER, b_color))
                spawn_delay = random.uniform(0.4, 1.6)

            # 3. Paint (or erase to black when Paint:OFF) newly crossed pixels along sliding cursor
            for b in active_beams:
                if paint_active:
                    pr_c, pg_c, pb_c = b.paint_rgb
                else:
                    pr_c, pg_c, pb_c = 0, 0, 0
                pos_q8 = b.pos_q8
                ss = b.ss_q8
                sp = b.sp_u16
                pi = b.paint_idx
                while pi < num_px and ss[pi] <= pos_q8:
                    px = sp[pi]
                    can_r[px] = pr_c
                    can_g[px] = pg_c
                    can_b[px] = pb_c
                    pi += 1
                b.paint_idx = pi

            # 4. Accumulate active beam bands via viper/native fixed-point kernel
            for b in active_beams:
                if b.tail_idx < b.head_idx:
                    cr, cg, cb = b.color
                    accum_params[0] = b.tail_idx
                    accum_params[1] = b.head_idx
                    accum_params[2] = b.pos_q8
                    accum_params[3] = b.inv_front_q8
                    accum_params[4] = b.inv_trail_q8
                    accum_params[5] = cr
                    accum_params[6] = cg
                    accum_params[7] = cb
                    accum_fn(b.ss_q8, b.sp_u16, accum_params, accum_bufs)

            # 5. Compose canvas + beams directly into NP_BUF and reset accumulators
            total_hw_levels = flush_fn(flush_params, flush_bufs)

            # 6. On-screen mode indicator
            if SHOW_INDICATOR and (TUNE_MODE or SHOW_STATIC_INDICATOR):
                overlay_indicator(preset_i + 1, splash_t)

            # 7. Safe 5V PSU power ceiling guard
            est_ma = total_hw_levels * MA_PER_LEVEL
            if est_ma > MAX_SCAN_MA:
                p_scale = int((MAX_SCAN_MA / est_ma) * 256.0)
                nb = NP_BUF
                for i in range(len(nb)):
                    if nb[i]:
                        nb[i] = (nb[i] * p_scale) >> 8
                est_ma = MAX_SCAN_MA

            pixels.write()

            work = time.ticks_diff(time.ticks_ms(), now)
            frame_ms = runtime_cfg["frame_ms"]
            if work < frame_ms:
                time.sleep_ms(frame_ms - work)

            if PRINT_STATS:
                stat_frames += 1
                stat_work_ms += work
                real_elapsed_s = time.ticks_diff(time.ticks_ms(), stat_start_ms) / 1000.0
                if real_elapsed_s >= 5.0:
                    paint_tag = "Paint:ON" if paint_active else "Paint:OFF"
                    stats_msg = (
                        "%.1f fps | %.1f ms/f | beams:%d | %s | %.1f mA"
                        % (stat_frames / real_elapsed_s, stat_work_ms / stat_frames,
                           len(active_beams), paint_tag, est_ma)
                    )
                    if IS_MICROPYTHON:
                        print("   [stats] %s" % stats_msg)
                    elif hasattr(pixels, "set_status"):
                        pixels.set_status("P%d | %s" % (preset_i + 1, stats_msg))
                    stat_start_ms = time.ticks_ms()
                    stat_frames = 0
                    stat_work_ms = 0

    except KeyboardInterrupt:
        print("\nStopping scan test.")
        clear_strip()


if __name__ == "__main__":
    main()
