"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_spin.py: Hypnotic Spinning Pixels & Chromatic Vortex Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).
Supports 11x16, 21x31, and 21x32 LED matrices with proportional double-resolution
scaling, fixed-point Viper/Native whole-frame kernels, direct NeoPixel.buf writes,
and sacrificial-row protection for smooth ~45 FPS on ESP32-S3.

Visual Effect:
Features pixels "spinning" gracefully around the central anchor core in pleasing,
ever-shifting color combinations.
Includes 8 distinct procedural mathematical spinning engines:
  1. Vortex Spiral: Multi-arm Archimedean & logarithmic spiral arms swirling
     continuously outward from the central core with luminous wave crests.
  2. Orbital Carousel: Concentric circular tracks around the central core with
     orbiting pixel beads traveling at harmonic Keplerian speeds (inner orbits
     faster, outer orbits slower) leaving phosphorescent trails.
  3. Pinwheel Galaxy: Multi-blade curved Catherine-wheel pinwheel spinning around
     the central core with aerodynamic curved blades and glowing wakes.
  4. Comet Swarm: A constellation of discrete celestial comets orbiting the central
     core in harmonic paths with glowing, fading cometary tails.
  5. Radar Beacon: Sweeping 360-degree radial lighthouse / radar beams pivoting around
     the central core, leaving long exponential phosphor decay wakes.
  6. Hypnotic Yin-Yang: Intertwined dual-lobed S-curve vortex revolving around the
     central core with complementary harmonic color pairings.
  7. Chromatic Prism Wheel: Continuous 360-degree color wheel revolving around the
     central core with radial breathing ripples and harmonic undulations.
  8. Cosmic Pulsar Jets: Pulsating central core radiating twin relativistic
     plasma jets that curve as they spin outward toward the matrix edges.

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI 24-bit
  terminal simulator.
"""

import array
import math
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

BRIGHTNESS = 0.02                # Master brightness scale (0.02 to 0.40)
FRAME_DELAY_MS = 22              # ~45 FPS target (near 20.2ms WS2812 wire ceiling)

# Center coordinate geometry scaled to active panel
CENTER_X = (NUM_COLS - 1) * 0.5
CENTER_Y = (NUM_ROWS - 1) * 0.5
PRIMARY_CENTER_PIXEL = (int(round(CENTER_X)), int(math.ceil(CENTER_Y)))
SECONDARY_CENTER_PIXEL = (int(round(CENTER_X)), int(math.floor(CENTER_Y)))

# =============================================================================
# Animation & Motion Configuration
# =============================================================================
# Spinning engine mode:
#   "cycle":   Cycles sequentially through all 8 spinning engines
#   "random":  Randomly picks an engine for each cycle
#   Or lock to a specific engine name:
#     "vortex", "carousel", "pinwheel", "swarm", "radar", "yinyang", "prism", "pulsar"
SPIN_MODE = "cycle"

# Direction mode:
#   "alternating":       Smoothly slows down, pauses, and reverses direction periodically
#   "clockwise":         Continuous clockwise rotation
#   "counterclockwise":  Continuous counter-clockwise rotation
DIRECTION_MODE = "alternating"

# Duration (seconds) of each pattern before transitioning
PATTERN_DURATION_S = 20.0

# Duration (seconds) of the smooth cross-dissolve transition between patterns
TRANSITION_DURATION_S = 2.5

# Master rotation speed scale (1.0 = soothing, meditative cadence)
SPIN_SPEED = 1.0

# Rate of continuous color phase evolution (higher = faster color shifting)
COLOR_SHIFT_SPEED = 0.08

# Palette selection mode:
#   "auto":   Cycles through palettes matching pattern transitions
#   "random": Randomly picks a palette for each pattern
#   Or specify an integer index (0 to 11)
PALETTE_MODE = "auto"

# Central pixel pulse effect:
#   True:  Central nucleus gently breathes with a luminous anchor glow
#   False: Central nucleus participates uniformly in pattern evaluation
CENTER_PIXEL_PULSE = True


# =============================================================================
# Panel Coordinate Mapping & Precomputed Fixed-Point Polar Geometry
# =============================================================================
def get_pixel_index(x, y):
    """Fast lookup: x in 0..NUM_COLS-1 (left->right), y in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[y * NUM_COLS + x]


def calc_hypot(dx, dy):
    """MicroPython-compatible Euclidean distance helper."""
    return math.sqrt(dx * dx + dy * dy)


TWO_PI = 2.0 * math.pi
INV_TWO_PI = 1.0 / TWO_PI
RAD_TO_U16 = 65536.0 / TWO_PI

MAX_RADIUS = calc_hypot(CENTER_X, CENTER_Y)
RADIAL_SCALE = MAX_RADIUS / 9.01387818866    # 1.0 on 11x16, ~2.0 on 21x31/21x32
IS_DOUBLE_RES = (RADIAL_SCALE >= 1.45)

# Flat fixed-point geometry arrays for zero-allocation whole-frame kernels
DX_Q8 = array.array("i", [0] * NUM_PIXELS)
DY_Q8 = array.array("i", [0] * NUM_PIXELS)
R_Q8 = array.array("i", [0] * NUM_PIXELS)
R_POW11_Q8 = array.array("i", [0] * NUM_PIXELS)
NORM_R_Q8 = array.array("i", [0] * NUM_PIXELS)
ANG_U16 = array.array("i", [0] * NUM_PIXELS)
CORE_HALO_U8 = bytearray(NUM_PIXELS)
_center_list = []

_p = 0
for _row in range(NUM_ROWS):
    _dy = _row - CENTER_Y
    _dy_s = _dy / RADIAL_SCALE
    _row_off = _row * NUM_COLS
    for _col in range(NUM_COLS):
        _idx = IDX_FLAT[_row_off + _col]
        _dx = _col - CENTER_X
        _dx_s = _dx / RADIAL_SCALE
        _r = calc_hypot(_dx, _dy)
        _r_s = _r / RADIAL_SCALE
        _r_s_pow11 = _r_s ** 1.1
        _norm_r = 1.0 if _r >= MAX_RADIUS else (_r / MAX_RADIUS)
        _angle = math.atan2(_dy, _dx)

        DX_Q8[_p] = int(round(_dx_s * 256.0))
        DY_Q8[_p] = int(round(_dy_s * 256.0))
        R_Q8[_p] = int(round(_r_s * 256.0))
        R_POW11_Q8[_p] = int(round(_r_s_pow11 * 256.0))
        NORM_R_Q8[_p] = min(255, int(round(_norm_r * 255.0)))
        ANG_U16[_p] = int(round((_angle % TWO_PI) * RAD_TO_U16)) & 65535
        CORE_HALO_U8[_p] = min(255, int(round(math.exp(-_r_s * 0.6) * 0.5 * 255.0)))

        if not IS_DOUBLE_RES:
            if _col == PRIMARY_CENTER_PIXEL[0] and _row == PRIMARY_CENTER_PIXEL[1]:
                _center_w = 1.0
            elif _col == SECONDARY_CENTER_PIXEL[0] and _row == SECONDARY_CENTER_PIXEL[1]:
                _center_w = 0.75
            else:
                _center_w = 0.0
        else:
            if _r <= 0.60:
                _center_w = 1.0
            elif _r <= 1.25:
                _center_w = 0.72
            else:
                _center_w = 0.0

        if _center_w > 0.0:
            _center_list.append((_idx * 3, _center_w))
        _p += 1

CENTER_PIXELS = tuple(_center_list)

# Fixed-point math LUTs (zero per-pixel sin/cos/exp/sqrt)
SIN_LUT = array.array("i", [int(round(math.sin(TWO_PI * i / 256.0) * 256.0)) for i in range(256)])
EXP_LUT = bytearray(int(round(math.exp(-i * 6.0 / 255.0) * 255.0)) for i in range(256))
SQRT_FALLOFF_LUT = bytearray(int(round((1.0 - math.sqrt(i / 255.0)) * 255.0)) for i in range(256))
SCALE_LUT = bytearray(min(255, int(i * BRIGHTNESS + 0.5)) for i in range(256))


# =============================================================================
# Curated Calming & Ever-Shifting Color Palettes
# =============================================================================
PALETTES = [
    {
        "name": "Celestial Nebula",
        "desc": "Space indigo, cosmic violet, electric orchid & diamond pearl",
        "stops": [
            (0.00, (15, 8, 45)),
            (0.28, (75, 20, 130)),
            (0.55, (165, 45, 185)),
            (0.80, (40, 200, 230)),
            (1.00, (235, 245, 255)),
        ],
    },
    {
        "name": "Sunset Mirage",
        "desc": "Dusk plum, crimson rose, coral tangerine & sunburst apricot",
        "stops": [
            (0.00, (30, 10, 35)),
            (0.28, (160, 28, 70)),
            (0.55, (245, 105, 40)),
            (0.80, (255, 185, 75)),
            (1.00, (255, 240, 210)),
        ],
    },
    {
        "name": "Oceanic Abyss",
        "desc": "Midnight sapphire, bioluminescent aqua & seafoam emerald",
        "stops": [
            (0.00, (4, 12, 32)),
            (0.28, (16, 65, 150)),
            (0.55, (25, 180, 215)),
            (0.80, (80, 230, 175)),
            (1.00, (215, 255, 250)),
        ],
    },
    {
        "name": "Cyber Lotus",
        "desc": "Midnight velvet, magenta lotus, royal orchid & electric cyan",
        "stops": [
            (0.00, (12, 6, 28)),
            (0.28, (180, 20, 120)),
            (0.55, (125, 45, 220)),
            (0.80, (50, 220, 255)),
            (1.00, (200, 250, 255)),
        ],
    },
    {
        "name": "Emerald Zen",
        "desc": "Deep moss, ceremonial matcha, spring jade & bamboo mint",
        "stops": [
            (0.00, (10, 28, 16)),
            (0.28, (50, 110, 55)),
            (0.55, (100, 185, 110)),
            (0.80, (160, 230, 165)),
            (1.00, (250, 240, 190)),
        ],
    },
    {
        "name": "Imperial Amethyst",
        "desc": "Velvet aubergine, royal amethyst, lilac & golden honeycomb",
        "stops": [
            (0.00, (28, 8, 38)),
            (0.28, (105, 30, 145)),
            (0.55, (170, 95, 205)),
            (0.80, (235, 165, 50)),
            (1.00, (255, 225, 140)),
        ],
    },
    {
        "name": "Rose Gold & Cognac",
        "desc": "Dark mahogany, tuscan clay, spiced cognac & dusty rose gold",
        "stops": [
            (0.00, (26, 10, 8)),
            (0.28, (135, 48, 32)),
            (0.55, (195, 95, 52)),
            (0.80, (235, 145, 135)),
            (1.00, (255, 235, 225)),
        ],
    },
    {
        "name": "Nordic Glacier",
        "desc": "Arctic fjord, steel navy, glacier ice blue & silver frost",
        "stops": [
            (0.00, (6, 18, 36)),
            (0.28, (22, 60, 110)),
            (0.55, (65, 135, 195)),
            (0.80, (150, 210, 240)),
            (1.00, (230, 245, 255)),
        ],
    },
    {
        "name": "Sunfire Ember",
        "desc": "Smoldering charcoal, molten copper, vermilion & sunburst gold",
        "stops": [
            (0.00, (22, 6, 4)),
            (0.28, (145, 35, 12)),
            (0.55, (235, 75, 20)),
            (0.80, (255, 185, 35)),
            (1.00, (255, 250, 210)),
        ],
    },
    {
        "name": "Sakura Twilight",
        "desc": "Evening mauve, dusky blossom, pastel rose & peach dew",
        "stops": [
            (0.00, (32, 16, 36)),
            (0.28, (130, 48, 88)),
            (0.55, (205, 95, 145)),
            (0.80, (245, 175, 165)),
            (1.00, (255, 240, 245)),
        ],
    },
    {
        "name": "Electric Synthwave",
        "desc": "Night grape, laser magenta, deep cobalt & neon cyan",
        "stops": [
            (0.00, (18, 5, 32)),
            (0.28, (215, 18, 125)),
            (0.55, (35, 45, 195)),
            (0.80, (20, 225, 245)),
            (1.00, (190, 255, 245)),
        ],
    },
    {
        "name": "Boreal Aurora",
        "desc": "Polar night, boreal emerald, turquoise & aurora violet",
        "stops": [
            (0.00, (4, 15, 28)),
            (0.28, (15, 115, 75)),
            (0.55, (30, 190, 170)),
            (0.80, (145, 95, 215)),
            (1.00, (245, 235, 145)),
        ],
    },
]


def lerp_rgb(c0, c1, t):
    """Linear interpolation between two RGB color tuples."""
    return (
        c0[0] + (c1[0] - c0[0]) * t,
        c0[1] + (c1[1] - c0[1]) * t,
        c0[2] + (c1[2] - c0[2]) * t,
    )


def sample_palette(palette, val, phase_shift=0.0):
    """
    Interpolate an RGB color from a palette given a scalar value and phase shift.
    Values wrap seamlessly in [0.0, 1.0) with smooth cubic Hermite interpolation.
    """
    wrapped_val = (val + phase_shift) % 1.0
    stops = palette["stops"]
    num_stops = len(stops)

    for i in range(num_stops - 1):
        s0, c0 = stops[i]
        s1, c1 = stops[i + 1]
        if s0 <= wrapped_val <= s1:
            span = s1 - s0
            t = (wrapped_val - s0) / span if span > 1e-6 else 0.0
            t = t * t * (3.0 - 2.0 * t)
            return lerp_rgb(c0, c1, t)

    s_last, c_last = stops[-1]
    s_first, c_first = stops[0]
    span = (1.0 - s_last) + s_first
    if span > 1e-6:
        if wrapped_val >= s_last:
            t = (wrapped_val - s_last) / span
        else:
            t = (wrapped_val + (1.0 - s_last)) / span
        t = max(0.0, min(1.0, t))
        t = t * t * (3.0 - 2.0 * t)
        return lerp_rgb(c_last, c_first, t)

    return stops[0][1]


# Precompute 128-entry flat RGB byte LUTs per palette for zero-allocation kernels
LUT_SIZE = 128
LUT_MASK = LUT_SIZE - 1


def _build_palette_byte_luts():
    out = []
    for pal in PALETTES:
        lr = bytearray(LUT_SIZE)
        lg = bytearray(LUT_SIZE)
        lb = bytearray(LUT_SIZE)
        for i in range(LUT_SIZE):
            r, g, b = sample_palette(pal, i / float(LUT_SIZE), 0.0)
            lr[i] = min(255, max(0, int(r + 0.5)))
            lg[i] = min(255, max(0, int(g + 0.5)))
            lb[i] = min(255, max(0, int(b + 0.5)))
        out.append((lr, lg, lb))
    return tuple(out)


PALETTE_LUTS = _build_palette_byte_luts()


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
        self.engine_name = ""
        self.engine_desc = ""
        self.palette_name = ""
        self.direction_str = ""
        self.spin_speed_str = ""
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

    def set_status(self, engine_name, engine_desc, palette_name, direction_str, speed_str, status_line=""):
        self.engine_name = engine_name
        self.engine_desc = engine_desc
        self.palette_name = palette_name
        self.direction_str = direction_str
        self.spin_speed_str = speed_str
        self.status_line = status_line

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H\033[1;36m=== LUMITRON: CHROMATIC SPINNING MATRIX (%dx%d, %s) ===\033[0m\033[K\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        lines.append(
            "Engine:    \033[1;33m%-22s\033[0m | \033[90m%s\033[0m\033[K\n"
            % (self.engine_name, self.engine_desc[:38])
        )
        lines.append(
            "Palette:   \033[1;35m%-22s\033[0m | Motion:  \033[32m%s (%s)\033[0m\033[K\n"
            % (self.palette_name, self.direction_str, self.spin_speed_str)
        )
        lines.append(
            "Center:    \033[1;37mPixel (%d, %d)\033[0m [Luminous Anchor Core] | Status:  \033[36m%s\033[0m\033[K\n"
            % (PRIMARY_CENTER_PIXEL[0], PRIMARY_CENTER_PIXEL[1], self.status_line)
        )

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
                    cr = min(255, max(0, int(r * inv_b + 0.5)))
                    cg = min(255, max(0, int(g * inv_b + 0.5)))
                    cb = min(255, max(0, int(b * inv_b + 0.5)))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\n")
        lines.append("Press Ctrl+C to stop simulation.\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


# Initialize hardware NeoPixel strip or terminal simulator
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


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


# =============================================================================
# High-Speed Fixed-Point Engine & Compositor Kernels (Viper -> Native -> Python)
# =============================================================================
# Shared immutable geometry tuple passed to engine kernels:
#   0:DX_Q8, 1:DY_Q8, 2:R_Q8, 3:R_POW11_Q8, 4:NORM_R_Q8, 5:ANG_U16,
#   6:SIN_LUT, 7:EXP_LUT, 8:SQRT_FALLOFF_LUT, 9:CORE_HALO_U8
GEOM_BUFS = (
    DX_Q8,
    DY_Q8,
    R_Q8,
    R_POW11_Q8,
    NORM_R_Q8,
    ANG_U16,
    SIN_LUT,
    EXP_LUT,
    SQRT_FALLOFF_LUT,
    CORE_HALO_U8,
)


def _eval_engine_py(params, geom, out_int, out_col):
    """Pure Python reference implementation for all 8 fixed-point engines."""
    eid = params[0]
    n = params[1]
    dx_a = geom[0]
    dy_a = geom[1]
    r_a = geom[2]
    rp11_a = geom[3]
    nr_a = geom[4]
    ang_a = geom[5]
    sin_l = geom[6]
    exp_l = geom[7]
    sq_l = geom[8]
    halo_a = geom[9]

    p = 0
    if eid == 0:
        # Vortex Spiral
        arms = params[2]
        spin_arms = params[3]
        tight_u16 = params[4]
        t_wave = params[5]
        while p < n:
            rv = r_a[p]
            sp = (ang_a[p] * arms - spin_arms - ((tight_u16 * rv) >> 8)) & 65535
            c = (256 + sin_l[((sp >> 8) + 64) & 255]) >> 1
            iv = (c * c) >> 8
            rw = (256 + sin_l[(((rv * 12516) >> 16) - t_wave) & 255]) >> 1
            iv = (iv * (90 + ((166 * rw) >> 8))) >> 8
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = (((nr_a[p] * 58) >> 8) + (((sp >> 9) * 141) >> 8)) & 127
            p += 1

    elif eid == 1:
        # Orbital Carousel
        num_tr = params[2]
        ring_w = params[3]
        inv_rw = params[4]
        while p < n:
            rv = r_a[p]
            av = ang_a[p]
            nrv = nr_a[p]
            max_i = 0
            best_c = 0
            base = 5
            k = 0
            while k < num_tr:
                dr = rv - params[base]
                if dr < 0:
                    dr = 0 - dr
                if dr < ring_w:
                    rf = 256 - ((dr * inv_rw) >> 8)
                    sec = params[base + 2]
                    rel = (av - params[base + 1]) & 65535
                    while rel >= sec:
                        rel -= sec
                    nw = (rel * params[base + 3]) >> 8
                    eu = (nw * 149) >> 8
                    if eu > 255:
                        eu = 255
                    ti = (rf * (38 + ((218 * exp_l[eu]) >> 8))) >> 8
                    if ti > max_i:
                        max_i = ti
                        best_c = (((nrv * 38) >> 8) + params[base + 4]) & 127
                base += 5
                k += 1
            out_int[p] = 255 if max_i > 255 else max_i
            out_col[p] = best_c
            p += 1

    elif eid == 2:
        # Pinwheel Galaxy
        spin_u16 = params[2]
        twist_u16 = params[3]
        span_u16 = params[4]
        inv_span = params[5]
        t_pulse = params[6]
        while p < n:
            rv = r_a[p]
            nrv = nr_a[p]
            ba = (spin_u16 + ((twist_u16 * rp11_a[p]) >> 8)) & 65535
            rel = (ang_a[p] - ba) & 65535
            while rel >= span_u16:
                rel -= span_u16
            bp = (rel * inv_span) >> 8
            if bp < 51:
                iv = bp * 5
            else:
                eu = ((bp - 51) * 136) >> 8
                if eu > 255:
                    eu = 255
                iv = exp_l[eu]
            pulse = 205 + ((51 * sin_l[(t_pulse - ((rv * 8344) >> 16)) & 255]) >> 8)
            iv = (iv * pulse) >> 8
            nr2 = (nrv * nrv) >> 8
            iv = (iv * (256 - (nr2 >> 2))) >> 8
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = (((bp * 51) >> 8) + ((nrv * 77) >> 8)) & 127
            p += 1

    elif eid == 3:
        # Comet Swarm
        count = params[2]
        hr2 = params[3]
        inv_hr2 = params[4]
        tw = params[5]
        inv_tw = params[6]
        max_dr = params[7]
        while p < n:
            rv = r_a[p]
            dxv = dx_a[p]
            dyv = dy_a[p]
            av = ang_a[p]
            nrv = nr_a[p]
            max_l = 0
            best_c = 0
            base = 8
            k = 0
            while k < count:
                dr = rv - params[base]
                if dr < 0:
                    dr = 0 - dr
                if dr < max_dr:
                    ddx = dxv - params[base + 1]
                    ddy = dyv - params[base + 2]
                    d2 = ddx * ddx + ddy * ddy
                    if d2 < hr2:
                        su = (d2 * inv_hr2) >> 16
                        hi = sq_l[255 if su > 255 else su]
                    else:
                        hi = 0
                    if dr < tw:
                        th = params[base + 3]
                        if params[base + 4] != 0:
                            da = (th - av) & 65535
                        else:
                            da = (av - th) & 65535
                        eu = (da * 587) >> 16
                        if eu > 255:
                            eu = 255
                        rf = 256 - ((dr * inv_tw) >> 8)
                        ti = (((exp_l[eu] * rf) >> 8) * 166) >> 8
                    else:
                        ti = 0
                    tot = hi if hi >= ti else ti
                    if tot > max_l:
                        max_l = tot
                        best_c = (params[base + 5] + ((nrv * 38) >> 8)) & 127
                base += 6
                k += 1
            out_int[p] = 255 if max_l > 255 else max_l
            out_col[p] = best_c
            p += 1

    elif eid == 4:
        # Radar Beacon
        spin_u16 = params[2]
        span_mask = params[3]
        decay_u = params[4]
        while p < n:
            av = ang_a[p]
            nrv = nr_a[p]
            lag = (spin_u16 - av) & span_mask
            eu = (lag * decay_u) >> 16
            if eu > 255:
                eu = 255
            wake = exp_l[eu]
            if lag < 1565:
                hp = 255 - ((lag * 10678) >> 16)
            else:
                hp = 0
            raw_i = ((wake * 218) >> 8) + ((hp * 102) >> 8)
            iv = (raw_i * (102 + ((154 * nrv) >> 8))) >> 8
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = ((av >> 9) + ((nrv * 32) >> 8)) & 127
            p += 1

    elif eid == 5:
        # Yin-Yang Vortex
        spin_u16 = params[2]
        twist_u16 = params[3]
        e1x = params[4]
        e1y = params[5]
        while p < n:
            dxv = dx_a[p]
            dyv = dy_a[p]
            nrv = nr_a[p]
            la = (ang_a[p] - spin_u16 + ((twist_u16 * r_a[p]) >> 8)) & 65535
            lc = sin_l[((la >> 8) + 64) & 255]
            ddx1 = dxv - e1x
            ddy1 = dyv - e1y
            d1s = ddx1 * ddx1 + ddy1 * ddy1
            if d1s < 110756:
                u1 = (d1s * 151) >> 16
                eg1 = sq_l[255 if u1 > 255 else u1]
            else:
                eg1 = 0
            ddx2 = dxv + e1x
            ddy2 = dyv + e1y
            d2s = ddx2 * ddx2 + ddy2 * ddy2
            if d2s < 110756:
                u2 = (d2s * 151) >> 16
                eg2 = sq_l[255 if u2 > 255 else u2]
            else:
                eg2 = 0
            field = (256 + lc) >> 1
            me = eg1 if eg1 >= eg2 else eg2
            iv = 77 + ((154 * field) >> 8) + ((102 * me) >> 8)
            out_int[p] = 255 if iv > 255 else iv
            if lc >= 0:
                out_col[p] = (19 + ((nrv * 45) >> 8) + ((eg1 * 26) >> 8)) & 127
            else:
                out_col[p] = (83 + ((nrv * 45) >> 8) + ((eg2 * 26) >> 8)) & 127
            p += 1

    elif eid == 6:
        # Chromatic Prism Wheel
        spin_u16 = params[2]
        spin_u7 = params[3]
        harm = params[4]
        t_rip = params[5]
        while p < n:
            av = ang_a[p]
            rip = (256 + sin_l[(((r_a[p] * 14602) >> 16) - t_rip) & 255]) >> 1
            ah = sin_l[((((av * harm + spin_u16) >> 8) + 64) & 255)]
            iv = 115 + ((90 * rip) >> 8) + ((51 * ah) >> 8)
            if iv < 0:
                iv = 0
            elif iv > 255:
                iv = 255
            out_int[p] = iv
            out_col[p] = ((av >> 9) + spin_u7 + ((rip * 19) >> 8)) & 127
            p += 1

    else:
        # Cosmic Pulsar Jets (eid == 7)
        spin_u16 = params[2]
        curv_u16 = params[3]
        t_pkt = params[4]
        while p < n:
            rv = r_a[p]
            nrv = nr_a[p]
            ja = (spin_u16 + ((curv_u16 * rv) >> 8)) & 32767
            ad = (((ang_a[p] & 32767) - ja + 16384) & 32767) - 16384
            if ad < 0:
                ad = 0 - ad
            bw = 2295 + ((834 * nrv) >> 8)
            if ad < bw:
                bf = 256 - ((ad * 256) // bw)
                bi = (bf * bf) >> 8
                pkt = (256 + sin_l[(((rv * 20861) >> 16) - t_pkt) & 255]) >> 1
                bi = (bi * (102 + ((154 * pkt) >> 8))) >> 8
            else:
                bf = 0
                bi = 0
            iv = ((bi * 230) >> 8) + halo_a[p]
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = (((nrv * 77) >> 8) + ((bf * 51) >> 8)) & 127
            p += 1


def _composite_py(params, bufs):
    """Pure Python compositor: palette LUT + optional cross-dissolve -> NeoPixel.buf."""
    n = params[0]
    phase_off = params[1]
    mix_q8 = params[2]
    r_off = params[3]
    g_off = params[4]
    b_off = params[5]
    int1 = bufs[0]
    col1 = bufs[1]
    r1 = bufs[2]
    g1 = bufs[3]
    b1 = bufs[4]
    int2 = bufs[5]
    col2 = bufs[6]
    r2 = bufs[7]
    g2 = bufs[8]
    b2 = bufs[9]
    sl = bufs[10]
    idx_b = bufs[11]
    nb = bufs[12]

    p = 0
    if mix_q8 == 0:
        while p < n:
            iv = int1[p]
            li = (col1[p] + phase_off) & 127
            bo = idx_b[p]
            nb[bo + r_off] = sl[(r1[li] * iv + 128) >> 8]
            nb[bo + g_off] = sl[(g1[li] * iv + 128) >> 8]
            nb[bo + b_off] = sl[(b1[li] * iv + 128) >> 8]
            p += 1
    else:
        inv_m = 256 - mix_q8
        while p < n:
            iv1 = int1[p]
            li1 = (col1[p] + phase_off) & 127
            iv2 = int2[p]
            li2 = (col2[p] + phase_off) & 127
            rv = (((r1[li1] * iv1) >> 8) * inv_m + ((r2[li2] * iv2) >> 8) * mix_q8 + 128) >> 8
            gv = (((g1[li1] * iv1) >> 8) * inv_m + ((g2[li2] * iv2) >> 8) * mix_q8 + 128) >> 8
            bv = (((b1[li1] * iv1) >> 8) * inv_m + ((b2[li2] * iv2) >> 8) * mix_q8 + 128) >> 8
            bo = idx_b[p]
            nb[bo + r_off] = sl[255 if rv > 255 else rv]
            nb[bo + g_off] = sl[255 if gv > 255 else gv]
            nb[bo + b_off] = sl[255 if bv > 255 else bv]
            p += 1


def _build_kernels():
    """Compile Xtensa Viper (or Native) kernels on MicroPython with startup self-test."""
    if not IS_MICROPYTHON:
        return _eval_engine_py, _composite_py, "python"

    try:
        import micropython

        @micropython.viper
        def _eval_engine_viper(params_o, geom, out_int_o, out_col_o):
            par = ptr32(params_o)
            eid = int(par[0])
            n = int(par[1])
            dx_a = ptr32(geom[0])
            dy_a = ptr32(geom[1])
            r_a = ptr32(geom[2])
            rp11_a = ptr32(geom[3])
            nr_a = ptr32(geom[4])
            ang_a = ptr32(geom[5])
            sin_l = ptr32(geom[6])
            exp_l = ptr8(geom[7])
            sq_l = ptr8(geom[8])
            halo_a = ptr8(geom[9])
            out_int = ptr8(out_int_o)
            out_col = ptr8(out_col_o)

            p = 0
            if eid == 0:
                arms = int(par[2])
                spin_arms = int(par[3])
                tight_u16 = int(par[4])
                t_wave = int(par[5])
                while p < n:
                    rv = int(r_a[p])
                    sp = (int(ang_a[p]) * arms - spin_arms - ((tight_u16 * rv) >> 8)) & 65535
                    c = (256 + int(sin_l[((sp >> 8) + 64) & 255])) >> 1
                    iv = (c * c) >> 8
                    rw = (256 + int(sin_l[(((rv * 12516) >> 16) - t_wave) & 255])) >> 1
                    iv = (iv * (90 + ((166 * rw) >> 8))) >> 8
                    if iv > 255:
                        iv = 255
                    out_int[p] = iv
                    out_col[p] = (((int(nr_a[p]) * 58) >> 8) + (((sp >> 9) * 141) >> 8)) & 127
                    p += 1

            elif eid == 1:
                num_tr = int(par[2])
                ring_w = int(par[3])
                inv_rw = int(par[4])
                while p < n:
                    rv = int(r_a[p])
                    av = int(ang_a[p])
                    nrv = int(nr_a[p])
                    max_i = 0
                    best_c = 0
                    base = 5
                    k = 0
                    while k < num_tr:
                        dr = rv - int(par[base])
                        if dr < 0:
                            dr = 0 - dr
                        if dr < ring_w:
                            rf = 256 - ((dr * inv_rw) >> 8)
                            sec = int(par[base + 2])
                            rel = (av - int(par[base + 1])) & 65535
                            while rel >= sec:
                                rel -= sec
                            nw = (rel * int(par[base + 3])) >> 8
                            eu = (nw * 149) >> 8
                            if eu > 255:
                                eu = 255
                            ti = (rf * (38 + ((218 * int(exp_l[eu])) >> 8))) >> 8
                            if ti > max_i:
                                max_i = ti
                                best_c = (((nrv * 38) >> 8) + int(par[base + 4])) & 127
                        base += 5
                        k += 1
                    if max_i > 255:
                        max_i = 255
                    out_int[p] = max_i
                    out_col[p] = best_c
                    p += 1

            elif eid == 2:
                spin_u16 = int(par[2])
                twist_u16 = int(par[3])
                span_u16 = int(par[4])
                inv_span = int(par[5])
                t_pulse = int(par[6])
                while p < n:
                    rv = int(r_a[p])
                    nrv = int(nr_a[p])
                    ba = (spin_u16 + ((twist_u16 * int(rp11_a[p])) >> 8)) & 65535
                    rel = (int(ang_a[p]) - ba) & 65535
                    while rel >= span_u16:
                        rel -= span_u16
                    bp = (rel * inv_span) >> 8
                    if bp < 51:
                        iv = bp * 5
                    else:
                        eu = ((bp - 51) * 136) >> 8
                        if eu > 255:
                            eu = 255
                        iv = int(exp_l[eu])
                    pulse = 205 + ((51 * int(sin_l[(t_pulse - ((rv * 8344) >> 16)) & 255])) >> 8)
                    iv = (iv * pulse) >> 8
                    nr2 = (nrv * nrv) >> 8
                    iv = (iv * (256 - (nr2 >> 2))) >> 8
                    if iv > 255:
                        iv = 255
                    out_int[p] = iv
                    out_col[p] = (((bp * 51) >> 8) + ((nrv * 77) >> 8)) & 127
                    p += 1

            elif eid == 3:
                count = int(par[2])
                hr2 = int(par[3])
                inv_hr2 = int(par[4])
                tw = int(par[5])
                inv_tw = int(par[6])
                max_dr = int(par[7])
                while p < n:
                    rv = int(r_a[p])
                    dxv = int(dx_a[p])
                    dyv = int(dy_a[p])
                    av = int(ang_a[p])
                    nrv = int(nr_a[p])
                    max_l = 0
                    best_c = 0
                    base = 8
                    k = 0
                    while k < count:
                        dr = rv - int(par[base])
                        if dr < 0:
                            dr = 0 - dr
                        if dr < max_dr:
                            ddx = dxv - int(par[base + 1])
                            ddy = dyv - int(par[base + 2])
                            d2 = ddx * ddx + ddy * ddy
                            if d2 < hr2:
                                su = (d2 * inv_hr2) >> 16
                                if su > 255:
                                    su = 255
                                hi = int(sq_l[su])
                            else:
                                hi = 0
                            if dr < tw:
                                th = int(par[base + 3])
                                if int(par[base + 4]) != 0:
                                    da = (th - av) & 65535
                                else:
                                    da = (av - th) & 65535
                                eu = (da * 587) >> 16
                                if eu > 255:
                                    eu = 255
                                rf = 256 - ((dr * inv_tw) >> 8)
                                ti = (((int(exp_l[eu]) * rf) >> 8) * 166) >> 8
                            else:
                                ti = 0
                            if hi >= ti:
                                tot = hi
                            else:
                                tot = ti
                            if tot > max_l:
                                max_l = tot
                                best_c = (int(par[base + 5]) + ((nrv * 38) >> 8)) & 127
                        base += 6
                        k += 1
                    if max_l > 255:
                        max_l = 255
                    out_int[p] = max_l
                    out_col[p] = best_c
                    p += 1

            elif eid == 4:
                spin_u16 = int(par[2])
                span_mask = int(par[3])
                decay_u = int(par[4])
                while p < n:
                    av = int(ang_a[p])
                    nrv = int(nr_a[p])
                    lag = (spin_u16 - av) & span_mask
                    eu = (lag * decay_u) >> 16
                    if eu > 255:
                        eu = 255
                    wake = int(exp_l[eu])
                    if lag < 1565:
                        hp = 255 - ((lag * 10678) >> 16)
                    else:
                        hp = 0
                    raw_i = ((wake * 218) >> 8) + ((hp * 102) >> 8)
                    iv = (raw_i * (102 + ((154 * nrv) >> 8))) >> 8
                    if iv > 255:
                        iv = 255
                    out_int[p] = iv
                    out_col[p] = ((av >> 9) + ((nrv * 32) >> 8)) & 127
                    p += 1

            elif eid == 5:
                spin_u16 = int(par[2])
                twist_u16 = int(par[3])
                e1x = int(par[4])
                e1y = int(par[5])
                while p < n:
                    dxv = int(dx_a[p])
                    dyv = int(dy_a[p])
                    nrv = int(nr_a[p])
                    la = (int(ang_a[p]) - spin_u16 + ((twist_u16 * int(r_a[p])) >> 8)) & 65535
                    lc = int(sin_l[((la >> 8) + 64) & 255])
                    ddx1 = dxv - e1x
                    ddy1 = dyv - e1y
                    d1s = ddx1 * ddx1 + ddy1 * ddy1
                    if d1s < 110756:
                        u1 = (d1s * 151) >> 16
                        if u1 > 255:
                            u1 = 255
                        eg1 = int(sq_l[u1])
                    else:
                        eg1 = 0
                    ddx2 = dxv + e1x
                    ddy2 = dyv + e1y
                    d2s = ddx2 * ddx2 + ddy2 * ddy2
                    if d2s < 110756:
                        u2 = (d2s * 151) >> 16
                        if u2 > 255:
                            u2 = 255
                        eg2 = int(sq_l[u2])
                    else:
                        eg2 = 0
                    field = (256 + lc) >> 1
                    if eg1 >= eg2:
                        me = eg1
                    else:
                        me = eg2
                    iv = 77 + ((154 * field) >> 8) + ((102 * me) >> 8)
                    if iv > 255:
                        iv = 255
                    out_int[p] = iv
                    if lc >= 0:
                        out_col[p] = (19 + ((nrv * 45) >> 8) + ((eg1 * 26) >> 8)) & 127
                    else:
                        out_col[p] = (83 + ((nrv * 45) >> 8) + ((eg2 * 26) >> 8)) & 127
                    p += 1

            elif eid == 6:
                spin_u16 = int(par[2])
                spin_u7 = int(par[3])
                harm = int(par[4])
                t_rip = int(par[5])
                while p < n:
                    av = int(ang_a[p])
                    rip = (256 + int(sin_l[(((int(r_a[p]) * 14602) >> 16) - t_rip) & 255])) >> 1
                    ah = int(sin_l[(((av * harm + spin_u16) >> 8) + 64) & 255])
                    iv = 115 + ((90 * rip) >> 8) + ((51 * ah) >> 8)
                    if iv < 0:
                        iv = 0
                    elif iv > 255:
                        iv = 255
                    out_int[p] = iv
                    out_col[p] = ((av >> 9) + spin_u7 + ((rip * 19) >> 8)) & 127
                    p += 1

            else:
                spin_u16 = int(par[2])
                curv_u16 = int(par[3])
                t_pkt = int(par[4])
                while p < n:
                    rv = int(r_a[p])
                    nrv = int(nr_a[p])
                    ja = (spin_u16 + ((curv_u16 * rv) >> 8)) & 32767
                    ad = (((int(ang_a[p]) & 32767) - ja + 16384) & 32767) - 16384
                    if ad < 0:
                        ad = 0 - ad
                    bw = 2295 + ((834 * nrv) >> 8)
                    if ad < bw:
                        bf = 256 - ((ad * 256) // bw)
                        bi = (bf * bf) >> 8
                        pkt = (256 + int(sin_l[(((rv * 20861) >> 16) - t_pkt) & 255])) >> 1
                        bi = (bi * (102 + ((154 * pkt) >> 8))) >> 8
                    else:
                        bf = 0
                        bi = 0
                    iv = ((bi * 230) >> 8) + int(halo_a[p])
                    if iv > 255:
                        iv = 255
                    out_int[p] = iv
                    out_col[p] = (((nrv * 77) >> 8) + ((bf * 51) >> 8)) & 127
                    p += 1

        @micropython.viper
        def _composite_viper(params_o, bufs):
            par = ptr32(params_o)
            n = int(par[0])
            phase_off = int(par[1])
            mix_q8 = int(par[2])
            r_off = int(par[3])
            g_off = int(par[4])
            b_off = int(par[5])
            int1 = ptr8(bufs[0])
            col1 = ptr8(bufs[1])
            r1 = ptr8(bufs[2])
            g1 = ptr8(bufs[3])
            b1 = ptr8(bufs[4])
            int2 = ptr8(bufs[5])
            col2 = ptr8(bufs[6])
            r2 = ptr8(bufs[7])
            g2 = ptr8(bufs[8])
            b2 = ptr8(bufs[9])
            sl = ptr8(bufs[10])
            idx_b = ptr16(bufs[11])
            nb = ptr8(bufs[12])

            p = 0
            if mix_q8 == 0:
                while p < n:
                    iv = int(int1[p])
                    li = (int(col1[p]) + phase_off) & 127
                    rv = (int(r1[li]) * iv + 128) >> 8
                    gv = (int(g1[li]) * iv + 128) >> 8
                    bv = (int(b1[li]) * iv + 128) >> 8
                    or_ = int(sl[rv])
                    og_ = int(sl[gv])
                    ob_ = int(sl[bv])
                    bo = int(idx_b[p])
                    nb[bo + r_off] = or_
                    nb[bo + g_off] = og_
                    nb[bo + b_off] = ob_
                    p += 1
            else:
                inv_m = 256 - mix_q8
                while p < n:
                    iv1 = int(int1[p])
                    li1 = (int(col1[p]) + phase_off) & 127
                    iv2 = int(int2[p])
                    li2 = (int(col2[p]) + phase_off) & 127
                    ra = (int(r1[li1]) * iv1) >> 8
                    rb = (int(r2[li2]) * iv2) >> 8
                    rv = (ra * inv_m + rb * mix_q8 + 128) >> 8
                    ga = (int(g1[li1]) * iv1) >> 8
                    gb = (int(g2[li2]) * iv2) >> 8
                    gv = (ga * inv_m + gb * mix_q8 + 128) >> 8
                    ba = (int(b1[li1]) * iv1) >> 8
                    bb = (int(b2[li2]) * iv2) >> 8
                    bv = (ba * inv_m + bb * mix_q8 + 128) >> 8
                    if rv > 255:
                        rv = 255
                    if gv > 255:
                        gv = 255
                    if bv > 255:
                        bv = 255
                    or_ = int(sl[rv])
                    og_ = int(sl[gv])
                    ob_ = int(sl[bv])
                    bo = int(idx_b[p])
                    nb[bo + r_off] = or_
                    nb[bo + g_off] = og_
                    nb[bo + b_off] = ob_
                    p += 1

        # 1-pixel self-test verifying engine + compositor + channel offsets
        tp = array.array("i", [0, 1, 2, 0, 5000, 0])
        ti = bytearray(1)
        tc = bytearray(1)
        _eval_engine_viper(tp, GEOM_BUFS, ti, tc)
        cp = array.array("i", [1, 0, 0, 1, 0, 2])
        tlr = bytearray([200] * 128)
        tlg = bytearray([100] * 128)
        tlb = bytearray([50] * 128)
        tsl = bytearray(range(256))
        tidx = array.array("H", [0])
        tn = bytearray(3)
        ti[0] = 255
        tc[0] = 0
        _composite_viper(cp, (ti, tc, tlr, tlg, tlb, ti, tc, tlr, tlg, tlb, tsl, tidx, tn))
        if tn[1] == 199 and tn[0] == 100 and tn[2] == 50:
            return _eval_engine_viper, _composite_viper, "viper"
    except Exception:
        pass

    try:
        import micropython

        _eval_native = micropython.native(_eval_engine_py)
        _comp_native = micropython.native(_composite_py)
        return _eval_native, _comp_native, "native"
    except Exception:
        return _eval_engine_py, _composite_py, "python"


_EVAL_KERNEL, _COMP_KERNEL, KERNEL_MODE = _build_kernels()


# =============================================================================
# Procedural Spinning Engines (Whole-Frame Fixed-Point Parameter Builders)
# =============================================================================

class VortexSpiralEngine:
    """Multi-arm Archimedean & logarithmic spiral arms swirling around the center core."""
    def __init__(self):
        self.name = "Vortex Spiral"
        self.desc = "Multi-arm galactic spiral swirling around the center core"
        self._params = array.array("i", [0, NUM_PIXELS, 3, 0, 0, 0])
        self.reset()

    def reset(self):
        self.arms = random.choice([2, 3, 4])
        self.spiral_tightness = random.uniform(0.35, 0.65)
        self.wave_speed = random.uniform(1.2, 1.8)
        self._params[2] = self.arms
        self._params[4] = int(round(self.spiral_tightness * RAD_TO_U16))

    def eval_frame(self, spin_angle, t, out_int, out_col):
        self._params[3] = int(round((spin_angle * self.arms) * RAD_TO_U16)) & 65535
        self._params[5] = int(round((t * self.wave_speed) * 256.0 * INV_TWO_PI)) & 255
        _EVAL_KERNEL(self._params, GEOM_BUFS, out_int, out_col)


class OrbitalCarouselEngine:
    """Concentric circular tracks with harmonic orbiting beads and fading wakes."""
    def __init__(self):
        self.name = "Orbital Carousel"
        self.desc = "Concentric rings with harmonic orbiting beads and fading wakes"
        self._params = array.array("i", [0] * (5 + 5 * 5))
        self.reset()

    def reset(self):
        if IS_DOUBLE_RES:
            self.ring_width = 0.85
            self.tracks = [
                (1.5, 2.3, 2, 0.0, 0.0),
                (3.0, 1.6, 3, 0.7, 0.20),
                (4.5, 1.15, 4, 1.4, 0.40),
                (6.0, 0.85, 4, 2.1, 0.60),
                (7.5, 0.60, 5, 2.8, 0.80),
            ]
        else:
            self.ring_width = 1.15
            self.tracks = [
                (1.8, 2.2, 2, 0.0, 0.0),
                (3.6, 1.4, 3, 0.8, 0.25),
                (5.4, 0.9, 4, 1.6, 0.50),
                (7.2, 0.6, 3, 2.4, 0.75),
            ]
        ring_w_q8 = int(round(self.ring_width * 256.0))
        self._params[0] = 1
        self._params[1] = NUM_PIXELS
        self._params[2] = len(self.tracks)
        self._params[3] = ring_w_q8
        self._params[4] = int(round(65536.0 / max(1, ring_w_q8)))
        base = 5
        for tr_r, _spd, num_beads, _po, col_off in self.tracks:
            sec = int(round(65536.0 / num_beads))
            self._params[base] = int(round(tr_r * 256.0))
            self._params[base + 2] = sec
            self._params[base + 3] = int(round(65536.0 / sec))
            self._params[base + 4] = int(round(col_off * 128.0)) & 127
            base += 5

    def eval_frame(self, spin_angle, t, out_int, out_col):
        par = self._params
        base = 5
        for _tr_r, speed, _nb, phase_off, _co in self.tracks:
            par[base + 1] = int(round((spin_angle * speed + phase_off) * RAD_TO_U16)) & 65535
            base += 5
        _EVAL_KERNEL(par, GEOM_BUFS, out_int, out_col)


class PinwheelGalaxyEngine:
    """Aerodynamic curved pinwheel blades revolving with radiant expansion."""
    def __init__(self):
        self.name = "Pinwheel Galaxy"
        self.desc = "Aerodynamic curved pinwheel blades revolving with radiant expansion"
        self._params = array.array("i", [2, NUM_PIXELS, 0, 0, 0, 0, 0])
        self.reset()

    def reset(self):
        self.num_blades = random.choice([3, 4, 5])
        self.blade_twist = random.uniform(0.28, 0.45)
        self.pulse_freq = random.uniform(1.0, 1.6)
        span_u16 = int(round(65536.0 / self.num_blades))
        self._params[3] = int(round(self.blade_twist * RAD_TO_U16))
        self._params[4] = span_u16
        self._params[5] = int(round(65536.0 / span_u16))

    def eval_frame(self, spin_angle, t, out_int, out_col):
        self._params[2] = int(round(spin_angle * RAD_TO_U16)) & 65535
        self._params[6] = int(round((t * self.pulse_freq) * 256.0 * INV_TWO_PI)) & 255
        _EVAL_KERNEL(self._params, GEOM_BUFS, out_int, out_col)


class CometSwarmEngine:
    """Constellation of luminous comets tracing glowing orbital trails."""
    def __init__(self):
        self.name = "Comet Swarm"
        self.desc = "Constellation of luminous comets tracing glowing orbital trails"
        self._params = array.array("i", [0] * (8 + 9 * 6))
        self.reset()

    def reset(self):
        self.comets = []
        if IS_DOUBLE_RES:
            count = 9
            r_start, r_step = 1.3, 0.80
            self.head_radius = 0.88
            self.tail_width = 0.82
        else:
            count = 7
            r_start, r_step = 1.5, 0.95
            self.head_radius = 1.10
            self.tail_width = 1.00

        hr_q8 = int(round(self.head_radius * 256.0))
        hr2 = hr_q8 * hr_q8
        tw_q8 = int(round(self.tail_width * 256.0))

        self._params[0] = 3
        self._params[1] = NUM_PIXELS
        self._params[2] = count
        self._params[3] = hr2
        self._params[4] = int(round(255.0 * 65536.0 / max(1, hr2)))
        self._params[5] = tw_q8
        self._params[6] = int(round(65536.0 / max(1, tw_q8)))
        self._params[7] = hr_q8 if hr_q8 >= tw_q8 else tw_q8

        base = 8
        for i in range(count):
            c_r = r_start + i * r_step
            spd = (1.85 - i * (1.25 / count)) * random.choice([1.0, -1.0])
            phase = random.uniform(0.0, TWO_PI)
            col_bias = i / float(count)
            self.comets.append((c_r, spd, phase))
            self._params[base] = int(round(c_r * 256.0))
            self._params[base + 4] = 1 if spd >= 0.0 else 0
            self._params[base + 5] = int(round(col_bias * 128.0)) & 127
            base += 6

    def eval_frame(self, spin_angle, t, out_int, out_col):
        par = self._params
        base = 8
        for c_r, speed, phase in self.comets:
            theta_c = (spin_angle * speed + phase) % TWO_PI
            par[base + 1] = int(round(c_r * math.cos(theta_c) * 256.0))
            par[base + 2] = int(round(c_r * math.sin(theta_c) * 256.0))
            par[base + 3] = int(round(theta_c * RAD_TO_U16)) & 65535
            base += 6
        _EVAL_KERNEL(par, GEOM_BUFS, out_int, out_col)


class RadarBeaconEngine:
    """Dual sweeping radial beacons with exponential phosphor decay wakes."""
    def __init__(self):
        self.name = "Radar Horizon"
        self.desc = "Dual sweeping radial beacons with exponential phosphor decay wakes"
        self._params = array.array("i", [4, NUM_PIXELS, 0, 65535, 0])
        self.reset()

    def reset(self):
        self.dual_beam = random.choice([True, False])
        self.decay_rate = random.uniform(1.8, 2.6)
        span = math.pi if self.dual_beam else TWO_PI
        decay_k = self.decay_rate / (span / math.pi)
        # Convert lag_u16 -> EXP_LUT index: u = lag_u16 * (TWO_PI / 65536) * decay_k * (255 / 6.0)
        self._params[3] = 32767 if self.dual_beam else 65535
        self._params[4] = int(round(TWO_PI * decay_k * (255.0 / 6.0)))

    def eval_frame(self, spin_angle, t, out_int, out_col):
        self._params[2] = int(round(spin_angle * RAD_TO_U16)) & 65535
        _EVAL_KERNEL(self._params, GEOM_BUFS, out_int, out_col)


class YinYangVortexEngine:
    """Intertwined dual-lobed S-curve vortex revolving with harmonic pairing."""
    def __init__(self):
        self.name = "Hypnotic Yin-Yang"
        self.desc = "Intertwined dual-lobed S-curve vortex revolving with harmonic pairing"
        self._params = array.array("i", [5, NUM_PIXELS, 0, 0, 0, 0])
        self.reset()

    def reset(self):
        self.twist = random.uniform(0.30, 0.50)
        self.eye_dist = random.uniform(3.0, 4.0)
        self._params[3] = int(round(self.twist * RAD_TO_U16))

    def eval_frame(self, spin_angle, t, out_int, out_col):
        self._params[2] = int(round(spin_angle * RAD_TO_U16)) & 65535
        self._params[4] = int(round(self.eye_dist * math.cos(spin_angle) * 256.0))
        self._params[5] = int(round(self.eye_dist * math.sin(spin_angle) * 256.0))
        _EVAL_KERNEL(self._params, GEOM_BUFS, out_int, out_col)


class ChromaticPrismEngine:
    """360-degree chromatic spectrum wheel with radial harmonic ripples."""
    def __init__(self):
        self.name = "Chromatic Prism Wheel"
        self.desc = "360-degree chromatic spectrum wheel with radial harmonic ripples"
        self._params = array.array("i", [6, NUM_PIXELS, 0, 0, 2, 0])
        self.reset()

    def reset(self):
        self.harmonics = random.choice([1, 2, 3])
        self.ripple_speed = random.uniform(1.8, 2.5)
        self._params[4] = self.harmonics

    def eval_frame(self, spin_angle, t, out_int, out_col):
        spin_u16 = int(round(spin_angle * RAD_TO_U16)) & 65535
        self._params[2] = spin_u16
        self._params[3] = (spin_u16 >> 9) & 127
        self._params[5] = int(round((t * self.ripple_speed) * 256.0 * INV_TWO_PI)) & 255
        _EVAL_KERNEL(self._params, GEOM_BUFS, out_int, out_col)


class PulsarJetsEngine:
    """Pulsating radiant core firing revolving relativistic curved plasma jets."""
    def __init__(self):
        self.name = "Cosmic Pulsar Jets"
        self.desc = "Pulsating radiant core firing revolving relativistic curved plasma jets"
        self._params = array.array("i", [7, NUM_PIXELS, 0, 0, 0])
        self.reset()

    def reset(self):
        self.jet_curvature = random.uniform(0.38, 0.55)
        self._params[3] = int(round(self.jet_curvature * RAD_TO_U16))

    def eval_frame(self, spin_angle, t, out_int, out_col):
        self._params[2] = int(round(spin_angle * RAD_TO_U16)) & 65535
        self._params[4] = int(round((t * 4.5) * 256.0 * INV_TWO_PI)) & 255
        _EVAL_KERNEL(self._params, GEOM_BUFS, out_int, out_col)


ALL_SPIN_ENGINES = [
    VortexSpiralEngine,
    OrbitalCarouselEngine,
    PinwheelGalaxyEngine,
    CometSwarmEngine,
    RadarBeaconEngine,
    YinYangVortexEngine,
    ChromaticPrismEngine,
    PulsarJetsEngine,
]


# =============================================================================
# Spinning Director & Animation Engine
# =============================================================================
class SpinningDirector:
    """
    Coordinates procedural spinning engines, dynamic alternating rotation kinetics,
    smooth cross-dissolve transitions, ever-shifting color palettes, and rendering.
    """
    def __init__(self):
        self.engine_index = random.randint(0, len(ALL_SPIN_ENGINES) - 1)
        self.palette_index = random.randint(0, len(PALETTES) - 1)

        if SPIN_MODE not in ("cycle", "random"):
            engine_cls = self.get_next_engine_class()
        else:
            engine_cls = ALL_SPIN_ENGINES[self.engine_index]

        if isinstance(PALETTE_MODE, int) and 0 <= PALETTE_MODE < len(PALETTES):
            self.palette_index = PALETTE_MODE

        self.current_engine = engine_cls()
        self.current_palette_idx = self.palette_index
        self.current_palette = PALETTES[self.current_palette_idx]
        self.current_lut = PALETTE_LUTS[self.current_palette_idx]

        # Transition state
        self.next_engine = None
        self.next_palette_idx = 0
        self.next_palette = None
        self.next_lut = None
        self.in_transition = False
        self.transition_start_time = 0.0
        self.engine_start_time = 0.0

        # Motion kinetics state (monotonic elapsed seconds to avoid ticks_ms wrap)
        self.elapsed_s = 0.0
        self.last_ticks = ticks_ms()
        self.accumulated_spin_angle = 0.0

        # Reusable whole-frame byte buffers (zero per-frame allocations)
        self._int1 = bytearray(NUM_PIXELS)
        self._col1 = bytearray(NUM_PIXELS)
        self._int2 = bytearray(NUM_PIXELS)
        self._col2 = bytearray(NUM_PIXELS)
        self._comp_params = array.array("i", [NUM_PIXELS, 0, 0, R_OFF, G_OFF, B_OFF])

    def get_next_engine_class(self):
        """Determine next engine class based on SPIN_MODE."""
        if SPIN_MODE == "random":
            return random.choice(ALL_SPIN_ENGINES)
        elif SPIN_MODE == "cycle":
            self.engine_index = (self.engine_index + 1) % len(ALL_SPIN_ENGINES)
            return ALL_SPIN_ENGINES[self.engine_index]
        else:
            mode_lower = SPIN_MODE.lower()
            for cls in ALL_SPIN_ENGINES:
                if mode_lower in cls.__name__.lower():
                    return cls
            return ALL_SPIN_ENGINES[0]

    def get_next_palette_index(self):
        """Determine next palette index based on PALETTE_MODE."""
        if isinstance(PALETTE_MODE, int) and 0 <= PALETTE_MODE < len(PALETTES):
            return PALETTE_MODE
        elif PALETTE_MODE == "random":
            return random.randrange(len(PALETTES))
        else:
            self.palette_index = (self.palette_index + 1) % len(PALETTES)
            return self.palette_index

    def start_transition(self, now):
        """Begin a smooth cross-dissolve to the next spinning engine & palette."""
        next_cls = self.get_next_engine_class()
        self.next_engine = next_cls()
        self.next_engine.reset()
        self.next_palette_idx = self.get_next_palette_index()
        self.next_palette = PALETTES[self.next_palette_idx]
        self.next_lut = PALETTE_LUTS[self.next_palette_idx]
        self.in_transition = True
        self.transition_start_time = now

    def update_motion(self, dt):
        """Calculate dynamic rotation velocity and integrated spin angle."""
        t = self.elapsed_s

        if DIRECTION_MODE == "clockwise":
            omega = -2.2 * SPIN_SPEED
            dir_str = "Clockwise"
        elif DIRECTION_MODE == "counterclockwise":
            omega = 2.2 * SPIN_SPEED
            dir_str = "Counter-Clockwise"
        else:
            osc = math.sin(t * (TWO_PI / 14.0))
            omega = 2.5 * SPIN_SPEED * (osc * (abs(osc) ** 0.5) if osc >= 0.0 else -(abs(osc) ** 1.5))
            if omega > 0.2:
                dir_str = "Counter-Clockwise"
            elif omega < -0.2:
                dir_str = "Clockwise"
            else:
                dir_str = "Decelerating / Reversing"

        self.accumulated_spin_angle += omega * dt
        return self.accumulated_spin_angle, dir_str, abs(omega)

    def update_and_render(self):
        """
        Evaluate whole-frame fixed-point spinning kernels, composite palette
        cross-dissolves directly into NeoPixel.buf, stamp the breathing center
        nucleus, and flush to hardware.
        """
        now_ticks = ticks_ms()
        dt_ms = ticks_diff(now_ticks, self.last_ticks)
        self.last_ticks = now_ticks
        if dt_ms <= 0:
            dt = FRAME_DELAY_MS / 1000.0
        elif dt_ms > 150:
            dt = 0.033
        else:
            dt = dt_ms / 1000.0

        self.elapsed_s += dt
        now = self.elapsed_s
        time_in_engine = now - self.engine_start_time

        if not self.in_transition and time_in_engine >= PATTERN_DURATION_S:
            self.start_transition(now)

        mix_factor = 0.0
        if self.in_transition:
            elapsed_trans = now - self.transition_start_time
            if elapsed_trans >= TRANSITION_DURATION_S:
                self.current_engine = self.next_engine
                self.current_palette_idx = self.next_palette_idx
                self.current_palette = self.next_palette
                self.current_lut = self.next_lut
                self.next_engine = None
                self.next_palette = None
                self.next_lut = None
                self.in_transition = False
                self.engine_start_time = now
                mix_factor = 0.0
            else:
                s = elapsed_trans / TRANSITION_DURATION_S
                mix_factor = s * s * (3.0 - 2.0 * s)

        spin_angle, dir_str, speed_val = self.update_motion(dt)
        phase_off = int(((now * COLOR_SHIFT_SPEED) % 1.0) * LUT_SIZE) & LUT_MASK

        if not IS_MICROPYTHON:
            if self.in_transition:
                status_txt = "Morphing to %s (%d%%)" % (self.next_engine.name, int(mix_factor * 100))
            else:
                rem = max(0.0, min(PATTERN_DURATION_S, PATTERN_DURATION_S - max(0.0, time_in_engine)))
                status_txt = "Spinning (%4.1fs until morph)" % rem
            speed_txt = "%3.1f rad/s" % speed_val
            np.set_status(
                self.current_engine.name,
                self.current_engine.desc,
                self.current_palette["name"],
                dir_str,
                speed_txt,
                status_txt,
            )

        # Evaluate active engine(s) into flat byte buffers
        self.current_engine.eval_frame(spin_angle, now, self._int1, self._col1)
        has_trans = self.in_transition and (self.next_engine is not None)
        mix_q8 = int(mix_factor * 256.0 + 0.5) if has_trans else 0
        if mix_q8 > 256:
            mix_q8 = 256

        r1, g1, b1 = self.current_lut
        if has_trans and mix_q8 > 0:
            self.next_engine.eval_frame(spin_angle, now, self._int2, self._col2)
            r2, g2, b2 = self.next_lut
        else:
            mix_q8 = 0
            r2, g2, b2 = r1, g1, b1

        self._comp_params[1] = phase_off
        self._comp_params[2] = mix_q8
        _COMP_KERNEL(
            self._comp_params,
            (
                self._int1, self._col1, r1, g1, b1,
                self._int2, self._col2, r2, g2, b2,
                SCALE_LUT, IDX_BUF_U16, NP_BUF,
            ),
        )

        # Stamp luminous breathing center nucleus directly into NP_BUF
        if CENTER_PIXEL_PULSE:
            center_pulse = 0.70 + 0.30 * math.sin(now * 4.0)
            core_li = (int(0.95 * LUT_SIZE) + phase_off) & LUT_MASK
            if mix_q8 > 0:
                inv_m = 256 - mix_q8
                rc = (r1[core_li] * inv_m + r2[core_li] * mix_q8 + 128) >> 8
                gc = (g1[core_li] * inv_m + g2[core_li] * mix_q8 + 128) >> 8
                bc = (b1[core_li] * inv_m + b2[core_li] * mix_q8 + 128) >> 8
            else:
                rc, gc, bc = r1[core_li], g1[core_li], b1[core_li]

            nb = NP_BUF
            ro, go, bo_off = R_OFF, G_OFF, B_OFF
            sl = SCALE_LUT
            for byte_off, cw in CENTER_PIXELS:
                s = center_pulse * cw
                vr = int(rc * s + 0.5)
                vg = int(gc * s + 0.5)
                vb = int(bc * s + 0.5)
                nb[byte_off + ro] = sl[255 if vr > 255 else vr]
                nb[byte_off + go] = sl[255 if vg > 255 else vg]
                nb[byte_off + bo_off] = sl[255 if vb > 255 else vb]

        np.write()


# =============================================================================
# Main Program Loop
# =============================================================================
def main():
    clear_strip()
    director = SpinningDirector()
    print(
        "Starting Spinning Matrix (%s: %dx%d visible, %d LEDs, %s) on GP%d | kernel=%s"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM, KERNEL_MODE)
    )

    try:
        while True:
            frame_start = ticks_ms()
            director.update_and_render()
            elapsed_ms = ticks_diff(ticks_ms(), frame_start)
            wait_ms = FRAME_DELAY_MS - elapsed_ms
            if wait_ms > 0:
                sleep_ms(wait_ms)
    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\nExited cleanly.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
