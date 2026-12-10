"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_spinlines.py: Harmonious Converging & Rotating Gradients Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Supports 11x16,
21x31, and 21x32 panels with proportionally scaled gradient wavelengths, dynamic
rotation centers, direct NeoPixel buffer writes, and Viper/Native fixed-point
rendering for smooth ~45 FPS on ESP32-S3.

Visual Effect:
A tranquil, hypnotic kinetic light study featuring vertical lines with smooth,
saturated, calming color gradients that move at slightly different rates.
Key Visual Dynamics:
  1. Differential Vertical Spin:
     Vertical lines (columns) have harmonious, rich color gradients rotating
     along their length at slightly different speeds. The gentle rate differences
     produce undulating ribbons, soft moire shears, and drifting waves.
  2. Dynamic Focus & Direction Variation:
     - Spin direction varies for both vertical (upward/downward) and horizontal
       (rightward/leftward) modes.
     - The focal point where the fastest spin/rate occurs shifts organically
       across cycles (left flank, right flank, center, upper, lower, and shears).
     - 2D canvas rotational spin alternates between clockwise and counter-clockwise.
  3. Harmonic Convergence:
     Periodically, the rate differences close and all lines converge into
     perfect phase synchronization, forming serene horizontal lines.
  4. Stillness Deceleration:
     As the lines converge, movement smoothly eases to a complete, peaceful
     stop, holding the tranquil horizontal gradient in calm stillness.
  5. Resulting Horizontal Lines Spin:
     From the peaceful stop, the resulting horizontal lines smoothly spin around
     the matrix center in an antialiased 2D rotational sweep.
  6. Alternating Orthogonal Cycles:
     Horizontal and vertical spin cycles alternate endlessly with C1-continuous
     transitions and zero sudden jumps.

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI 24-bit terminal simulator.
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
SATURATION_BOOST = 1.18          # Chroma boost to prevent pale/washed-out tones

# Center coordinate geometry & spans (exact for odd/even widths and heights)
CENTER_X = (NUM_COLS - 1) * 0.5
CENTER_Y = (NUM_ROWS - 1) * 0.5
COL_SPAN = max(1.0, CENTER_X)
ROW_SPAN = max(1.0, CENTER_Y)

# Proportional wavelength scaling relative to reference 11x16 panel
DIAG_REF = math.sqrt(11.0 * 11.0 + 16.0 * 16.0)
SCALE = math.sqrt(NUM_COLS * NUM_COLS + NUM_ROWS * NUM_ROWS) / DIAG_REF
GRADIENT_WAVELENGTH = 18.0 * SCALE
INV_WAVELENGTH = 1.0 / GRADIENT_WAVELENGTH


# =============================================================================
# Pixel Coordinate Mapping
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
        self.stage_info = ""
        self.palette_info = ""
        self.motion_info = ""
        self.cycle_info = ""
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

    def set_status(self, stage, palette, motion, cycle):
        self.stage_info = stage
        self.palette_info = palette
        self.motion_info = motion
        self.cycle_info = cycle

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H\033[1;36m=== LUMITRON: SPINNING GRADIENTS (%dx%d, %s) ===\033[0m\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        lines.append(
            "Stage:     \033[1;33m%-36s\033[0m | Cycle:   \033[32m%s\033[0m\033[K\n"
            % (self.stage_info, self.cycle_info)
        )
        lines.append(
            "Palette:   \033[1;35m%-36s\033[0m | Motion:  \033[36m%s\033[0m\033[K\n"
            % (self.palette_info, self.motion_info)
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
# High-Speed Separable Render Kernel (Viper -> Native -> Pure Python)
# =============================================================================
def _render_separable_py(params, bufs):
    num_rows = params[0]
    num_cols = params[1]
    r_off = params[2]
    g_off = params[3]
    b_off = params[4]
    row_p = bufs[0]
    col_p = bufs[1]
    lut_r = bufs[2]
    lut_g = bufs[3]
    lut_b = bufs[4]
    idx_b = bufs[5]
    nb = bufs[6]

    p = 0
    row = 0
    while row < num_rows:
        rp = row_p[row]
        col = 0
        while col < num_cols:
            li = ((rp + col_p[col]) >> 9) & 127
            bo = idx_b[p]
            nb[bo + r_off] = lut_r[li]
            nb[bo + g_off] = lut_g[li]
            nb[bo + b_off] = lut_b[li]
            p += 1
            col += 1
        row += 1


def _build_kernel():
    """Compile Xtensa Viper (or Native) kernel on MicroPython with startup self-test."""
    if not IS_MICROPYTHON:
        return _render_separable_py, "python"

    try:
        import micropython

        @micropython.viper
        def _render_viper(params_o, bufs):
            par = ptr32(params_o)
            num_rows = int(par[0])
            num_cols = int(par[1])
            r_off = int(par[2])
            g_off = int(par[3])
            b_off = int(par[4])
            row_p = ptr32(bufs[0])
            col_p = ptr32(bufs[1])
            lut_r = ptr8(bufs[2])
            lut_g = ptr8(bufs[3])
            lut_b = ptr8(bufs[4])
            idx_b = ptr16(bufs[5])
            nb = ptr8(bufs[6])

            p = 0
            row = 0
            while row < num_rows:
                rp = int(row_p[row])
                col = 0
                while col < num_cols:
                    li = ((rp + int(col_p[col])) >> 9) & 127
                    bo = int(idx_b[p])
                    nb[bo + r_off] = lut_r[li]
                    nb[bo + g_off] = lut_g[li]
                    nb[bo + b_off] = lut_b[li]
                    p += 1
                    col += 1
                row += 1

        # 1-pixel self-test verifying negative phase wrap and channel offsets
        tp = array.array("i", [1, 1, 1, 0, 2])
        tr = array.array("i", [-512])
        tc = array.array("i", [0])
        tlr = bytearray(128)
        tlg = bytearray(128)
        tlb = bytearray(128)
        tlr[127] = 11
        tlg[127] = 22
        tlb[127] = 33
        ti = array.array("H", [0])
        tn = bytearray(3)
        _render_viper(tp, (tr, tc, tlr, tlg, tlb, ti, tn))
        if tn[1] == 11 and tn[0] == 22 and tn[2] == 33:
            return _render_viper, "viper"
    except Exception:
        pass

    try:
        import micropython

        @micropython.native
        def _render_native(params, bufs):
            num_rows = params[0]
            num_cols = params[1]
            r_off = params[2]
            g_off = params[3]
            b_off = params[4]
            row_p = bufs[0]
            col_p = bufs[1]
            lut_r = bufs[2]
            lut_g = bufs[3]
            lut_b = bufs[4]
            idx_b = bufs[5]
            nb = bufs[6]

            p = 0
            for row in range(num_rows):
                rp = row_p[row]
                for col in range(num_cols):
                    li = ((rp + col_p[col]) >> 9) & 127
                    bo = idx_b[p]
                    nb[bo + r_off] = lut_r[li]
                    nb[bo + g_off] = lut_g[li]
                    nb[bo + b_off] = lut_b[li]
                    p += 1

        return _render_native, "native"
    except Exception:
        return _render_separable_py, "python"


_RENDER_KERNEL, KERNEL_MODE = _build_kernel()


# =============================================================================
# Mathematical Interpolation & Ease Helpers
# =============================================================================
def cosine_ease(t):
    """Smooth cosine ease-in-out S-curve for C1-continuous transitions."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return 0.5 - 0.5 * math.cos(math.pi * t)


def lerp_rgb(c1, c2, t):
    """Linear interpolation between two RGB color tuples."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        c1[0] + (c2[0] - c1[0]) * t,
        c1[1] + (c2[1] - c1[1]) * t,
        c1[2] + (c2[2] - c1[2]) * t,
    )


def enhance_saturation(rgb, factor):
    """Increase color chroma while preserving perceptual luminance."""
    if factor <= 1.001:
        return rgb
    r, g, b = rgb
    lum = 0.299 * r + 0.587 * g + 0.114 * b
    nr = lum + (r - lum) * factor
    ng = lum + (g - lum) * factor
    nb = lum + (b - lum) * factor
    return (
        0.0 if nr < 0.0 else (255.0 if nr > 255.0 else nr),
        0.0 if ng < 0.0 else (255.0 if ng > 255.0 else ng),
        0.0 if nb < 0.0 else (255.0 if nb > 255.0 else nb),
    )


def calc_dispersion(u, u_focus, u_span, shape_type="crest"):
    """Calculate lateral line rate variation based on the focal center u_focus."""
    dist = (u - u_focus) / u_span
    if dist < -1.0:
        clamped_dist = -1.0
    elif dist > 1.0:
        clamped_dist = 1.0
    else:
        clamped_dist = dist

    if shape_type == "linear":
        return clamped_dist
    if shape_type == "inv_linear":
        return -clamped_dist
    if shape_type == "inverted":
        return 1.0 - math.cos(clamped_dist * math.pi * 0.5)
    return math.cos(clamped_dist * math.pi * 0.5)


# =============================================================================
# Curated Calming & Saturated Color Palettes + Precomputed 128-Step Byte LUTs
# =============================================================================
PALETTES = [
    {
        "name": "Oceanic Twilight",
        "desc": "Deep sapphire, coastal marine, misty teal & radiant cyan",
        "stops": [
            (0.00, (8, 38, 120)),
            (0.33, (16, 102, 182)),
            (0.66, (26, 168, 208)),
            (1.00, (8, 38, 120)),
        ],
    },
    {
        "name": "Lavender Mist",
        "desc": "Deep royal violet, vibrant amethyst & saturated misty lilac",
        "stops": [
            (0.00, (55, 16, 125)),
            (0.33, (118, 48, 185)),
            (0.66, (178, 88, 235)),
            (1.00, (55, 16, 125)),
        ],
    },
    {
        "name": "Zen Bamboo & Moss",
        "desc": "Deep forest moss, ceremonial matcha & vibrant spring jade",
        "stops": [
            (0.00, (10, 55, 24)),
            (0.33, (36, 132, 50)),
            (0.66, (72, 188, 85)),
            (1.00, (10, 55, 24)),
        ],
    },
    {
        "name": "Sunset Mirage",
        "desc": "Deep dusk ruby, saturated terracotta & glowing sunset amber",
        "stops": [
            (0.00, (115, 22, 42)),
            (0.33, (185, 52, 32)),
            (0.66, (235, 98, 38)),
            (1.00, (115, 22, 42)),
        ],
    },
    {
        "name": "Boreal Aurora",
        "desc": "Deep arctic spruce, northern cyan & glowing seafoam aurora",
        "stops": [
            (0.00, (6, 52, 75)),
            (0.33, (14, 148, 138)),
            (0.66, (45, 205, 162)),
            (1.00, (6, 52, 75)),
        ],
    },
    {
        "name": "Rose Gold & Cashmere",
        "desc": "Deep vintage rose, rich warm rose gold & glowing blush",
        "stops": [
            (0.00, (105, 25, 52)),
            (0.33, (185, 68, 98)),
            (0.66, (235, 122, 125)),
            (1.00, (105, 25, 52)),
        ],
    },
    {
        "name": "Earthy Sandstone",
        "desc": "Warm cinnamon umber, golden ochre & glowing amber honey",
        "stops": [
            (0.00, (95, 38, 10)),
            (0.33, (178, 98, 22)),
            (0.66, (235, 152, 35)),
            (1.00, (95, 38, 10)),
        ],
    },
    {
        "name": "Misty Morning",
        "desc": "Deep cobalt slate, vibrant arctic blue & morning sky azure",
        "stops": [
            (0.00, (12, 45, 98)),
            (0.33, (38, 105, 168)),
            (0.66, (80, 162, 220)),
            (1.00, (12, 45, 98)),
        ],
    },
    {
        "name": "Wisteria Twilight",
        "desc": "Deep twilight plum, royal wisteria & luminous lilac blossom",
        "stops": [
            (0.00, (52, 16, 105)),
            (0.33, (112, 54, 178)),
            (0.66, (172, 98, 230)),
            (1.00, (52, 16, 105)),
        ],
    },
    {
        "name": "Desert Dusk",
        "desc": "Rich dusk magenta, saturated desert clay & mountain sage",
        "stops": [
            (0.00, (85, 20, 80)),
            (0.33, (185, 58, 60)),
            (0.66, (82, 168, 105)),
            (1.00, (85, 20, 80)),
        ],
    },
    {
        "name": "Moonlit Horizon",
        "desc": "Midnight indigo, oceanic marine & radiant moonlit wash",
        "stops": [
            (0.00, (10, 26, 90)),
            (0.33, (26, 82, 165)),
            (0.66, (65, 152, 230)),
            (1.00, (10, 26, 90)),
        ],
    },
    {
        "name": "Autumn Hearth",
        "desc": "Roasted chestnut, spiced cider & glowing hearth caramel",
        "stops": [
            (0.00, (105, 32, 12)),
            (0.33, (175, 62, 18)),
            (0.66, (235, 118, 22)),
            (1.00, (105, 32, 12)),
        ],
    },
]

LUT_SIZE = 128
LUT_MASK = LUT_SIZE - 1
SCALE_LUT = bytearray(min(255, int(i * BRIGHTNESS + 0.5)) for i in range(256))


def _sample_palette_smooth(palette, val):
    """Sample raw RGB from a palette with smooth cosine interpolation."""
    wrapped_val = val % 1.0
    stops = palette["stops"]
    for i in range(len(stops) - 1):
        s0, c0 = stops[i]
        s1, c1 = stops[i + 1]
        if s0 <= wrapped_val <= s1:
            span = s1 - s0
            t = (wrapped_val - s0) / span if span > 1e-6 else 0.0
            return lerp_rgb(c0, c1, cosine_ease(t))
    return stops[0][1]


def _build_palette_luts():
    """Precompute saturation-boosted 128-entry byte LUTs (R, G, B) per palette."""
    luts = []
    for pal in PALETTES:
        lr = bytearray(LUT_SIZE)
        lg = bytearray(LUT_SIZE)
        lb = bytearray(LUT_SIZE)
        for i in range(LUT_SIZE):
            r, g, b = enhance_saturation(
                _sample_palette_smooth(pal, i / float(LUT_SIZE)),
                SATURATION_BOOST,
            )
            lr[i] = int(r + 0.5)
            lg[i] = int(g + 0.5)
            lb[i] = int(b + 0.5)
        luts.append((lr, lg, lb))
    return tuple(luts)


PALETTE_RAW_LUTS = _build_palette_luts()


# =============================================================================
# Dynamic Kinetic Choreography Suites (Scaled to Active Panel Dimensions)
# =============================================================================
def _build_kinetic_suites():
    """Build suites with focal offsets scaled proportionally to COL_SPAN and ROW_SPAN."""
    def _col_num(frac):
        return int(round(CENTER_X + frac * COL_SPAN))

    def _row_num(frac):
        return int(round(CENTER_Y + frac * ROW_SPAN))

    return [
        {
            "name": "Left Flank / Clockwise",
            "vert_dir": 1.0,
            "vert_focus": -0.60 * COL_SPAN,
            "vert_shape": "crest",
            "vert_desc": "Upward [Col %d Peak]" % _col_num(-0.60),
            "spin_dir": 1.0,
            "horiz_dir": 1.0,
            "horiz_focus": 0.60 * ROW_SPAN,
            "horiz_shape": "crest",
            "horiz_desc": "Rightward [Row %d Peak]" % _row_num(0.60),
        },
        {
            "name": "Right Flank / Counter-CW",
            "vert_dir": -1.0,
            "vert_focus": 0.60 * COL_SPAN,
            "vert_shape": "crest",
            "vert_desc": "Downward [Col %d Peak]" % _col_num(0.60),
            "spin_dir": -1.0,
            "horiz_dir": -1.0,
            "horiz_focus": -0.60 * ROW_SPAN,
            "horiz_shape": "crest",
            "horiz_desc": "Leftward [Row %d Peak]" % _row_num(-0.60),
        },
        {
            "name": "Center Core / Alternating",
            "vert_dir": 1.0,
            "vert_focus": 0.0,
            "vert_shape": "crest",
            "vert_desc": "Upward [Col %d Center Peak]" % _col_num(0.0),
            "spin_dir": -1.0,
            "horiz_dir": 1.0,
            "horiz_focus": 0.0,
            "horiz_shape": "crest",
            "horiz_desc": "Rightward [Row %d Center Peak]" % _row_num(0.0),
        },
        {
            "name": "Diagonal Shear / Clockwise",
            "vert_dir": -1.0,
            "vert_focus": 0.0,
            "vert_shape": "linear",
            "vert_desc": "Downward [Left->Right Shear]",
            "spin_dir": 1.0,
            "horiz_dir": -1.0,
            "horiz_focus": 0.0,
            "horiz_shape": "linear",
            "horiz_desc": "Leftward [Bottom->Top Shear]",
        },
        {
            "name": "Inner-Right Flank / Clockwise",
            "vert_dir": 1.0,
            "vert_focus": 0.36 * COL_SPAN,
            "vert_shape": "crest",
            "vert_desc": "Upward [Col %d Peak]" % _col_num(0.36),
            "spin_dir": 1.0,
            "horiz_dir": -1.0,
            "horiz_focus": 0.33 * ROW_SPAN,
            "horiz_shape": "crest",
            "horiz_desc": "Leftward [Row %d Peak]" % _row_num(0.33),
        },
        {
            "name": "Inner-Left Flank / Counter-CW",
            "vert_dir": -1.0,
            "vert_focus": -0.36 * COL_SPAN,
            "vert_shape": "crest",
            "vert_desc": "Downward [Col %d Peak]" % _col_num(-0.36),
            "spin_dir": -1.0,
            "horiz_dir": 1.0,
            "horiz_focus": -0.33 * ROW_SPAN,
            "horiz_shape": "crest",
            "horiz_desc": "Rightward [Row %d Peak]" % _row_num(-0.33),
        },
        {
            "name": "Dual Outer Wings / Clockwise",
            "vert_dir": 1.0,
            "vert_focus": 0.0,
            "vert_shape": "inverted",
            "vert_desc": "Upward [Dual Outer Edge Peaks]",
            "spin_dir": 1.0,
            "horiz_dir": -1.0,
            "horiz_focus": 0.0,
            "horiz_shape": "inverted",
            "horiz_desc": "Leftward [Dual Outer Row Peaks]",
        },
        {
            "name": "Inverse Shear / Counter-CW",
            "vert_dir": -1.0,
            "vert_focus": 0.0,
            "vert_shape": "inv_linear",
            "vert_desc": "Downward [Right->Left Shear]",
            "spin_dir": -1.0,
            "horiz_dir": 1.0,
            "horiz_focus": 0.0,
            "horiz_shape": "inv_linear",
            "horiz_desc": "Rightward [Top->Bottom Shear]",
        },
    ]


KINETIC_SUITES = _build_kinetic_suites()

# Precomputed centered axis coordinates for fast per-frame rendering
DX_COLS = tuple(c - CENTER_X for c in range(NUM_COLS))
DY_ROWS = tuple(r - CENTER_Y for r in range(NUM_ROWS))
DY_WAVE_Q16 = array.array("i", [int(round(dy * INV_WAVELENGTH * 65536.0)) for dy in DY_ROWS])


# =============================================================================
# Kinetic Animation Director
# =============================================================================
class SpinningAnimationDirector:
    """
    Choreographs seamless cycles of differential vertical/horizontal flow,
    harmonic convergence, stillness deceleration, and 2D rotational spins.
    """

    STAGE_VERTICAL_FLOW = 0
    STAGE_VERTICAL_STOP = 1
    STAGE_HORIZONTAL_SPIN = 2
    STAGE_HORIZONTAL_FLOW = 3
    STAGE_HORIZONTAL_STOP = 4
    STAGE_VERTICAL_SPIN = 5

    DURATION_FLOW = 14.0
    DURATION_STOP = 3.0
    DURATION_SPIN = 5.0
    PALETTE_CYCLE_TIME = 45.0

    def __init__(self):
        self.stage = self.STAGE_VERTICAL_FLOW
        self.elapsed_s = 0.0
        self.last_ticks = ticks_ms()
        self.stage_start_time = 0.0
        self.last_update_time = 0.0

        self.pal_offset = random.randint(0, len(PALETTES) - 1)
        self.pal_idx1 = self.pal_offset
        self.pal_idx2 = (self.pal_offset + 1) % len(PALETTES)
        self.palette_progress = 0.0

        self.suite_index = random.randint(0, len(KINETIC_SUITES) - 1)
        self.active_suite = KINETIC_SUITES[self.suite_index]

        self.phi_base = 0.0
        self.current_angle = 0.0
        self.spin_start_angle = 0.0
        self.spin_target_angle = 0.0
        self.cycle_count = 1

        # Reusable active 128-entry hardware-ready RGB byte LUTs + cache state
        self._lut_r = bytearray(LUT_SIZE)
        self._lut_g = bytearray(LUT_SIZE)
        self._lut_b = bytearray(LUT_SIZE)
        self._lut_cache_key = (-1, -1, -1)

        # Reusable separable Q16 phase arrays and kernel bindings (zero per-frame alloc)
        self._row_phase_q16 = array.array("i", [0] * NUM_ROWS)
        self._col_phase_q16 = array.array("i", [0] * NUM_COLS)
        self._k_params = array.array("i", [NUM_ROWS, NUM_COLS, R_OFF, G_OFF, B_OFF])
        self._k_bufs = (
            self._row_phase_q16,
            self._col_phase_q16,
            self._lut_r,
            self._lut_g,
            self._lut_b,
            IDX_BUF_U16,
            NP_BUF,
        )

    def advance_clock(self):
        """Advance monotonic elapsed seconds safely across ticks_ms wrap."""
        now_t = ticks_ms()
        dt_ms = ticks_diff(now_t, self.last_ticks)
        self.last_ticks = now_t
        if dt_ms <= 0:
            dt = FRAME_DELAY_MS / 1000.0
        elif dt_ms > 150:
            dt = 0.033
        else:
            dt = dt_ms / 1000.0
        self.elapsed_s += dt
        return self.elapsed_s

    def update_stage(self, now):
        """Advance stages smoothly when time expires, ensuring C1 continuity."""
        elapsed = now - self.stage_start_time

        if self.stage == self.STAGE_VERTICAL_FLOW:
            if elapsed >= self.DURATION_FLOW:
                self.stage = self.STAGE_VERTICAL_STOP
                self.stage_start_time = now

        elif self.stage == self.STAGE_VERTICAL_STOP:
            if elapsed >= self.DURATION_STOP:
                self.stage = self.STAGE_HORIZONTAL_SPIN
                self.stage_start_time = now
                self.spin_start_angle = 0.0
                self.spin_target_angle = math.pi * 0.5 * self.active_suite["spin_dir"]

        elif self.stage == self.STAGE_HORIZONTAL_SPIN:
            if elapsed >= self.DURATION_SPIN:
                self.stage = self.STAGE_HORIZONTAL_FLOW
                self.stage_start_time = now
                self.current_angle = self.spin_target_angle

        elif self.stage == self.STAGE_HORIZONTAL_FLOW:
            if elapsed >= self.DURATION_FLOW:
                self.stage = self.STAGE_HORIZONTAL_STOP
                self.stage_start_time = now

        elif self.stage == self.STAGE_HORIZONTAL_STOP:
            if elapsed >= self.DURATION_STOP:
                self.stage = self.STAGE_VERTICAL_SPIN
                self.stage_start_time = now
                self.spin_start_angle = self.spin_target_angle
                self.spin_target_angle = 0.0

        elif self.stage == self.STAGE_VERTICAL_SPIN:
            if elapsed >= self.DURATION_SPIN:
                self.stage = self.STAGE_VERTICAL_FLOW
                self.stage_start_time = now
                self.current_angle = 0.0
                self.suite_index = (self.suite_index + 1) % len(KINETIC_SUITES)
                self.active_suite = KINETIC_SUITES[self.suite_index]
                self.cycle_count += 1

    def update_palette_blend(self, now):
        """Update continuous, imperceptible palette evolution."""
        cycle_pos = (now % self.PALETTE_CYCLE_TIME) / self.PALETTE_CYCLE_TIME
        current_cycle = int(now / self.PALETTE_CYCLE_TIME) + self.pal_offset

        self.pal_idx1 = current_cycle % len(PALETTES)
        self.pal_idx2 = (current_cycle + 1) % len(PALETTES)
        self.palette_progress = cycle_pos

    def _refresh_frame_lut(self):
        """Blend the two active 128-entry byte LUTs only when the blend step changes."""
        blend_t = self.palette_progress
        st_q8 = int(cosine_ease(blend_t) * 256.0 + 0.5) if blend_t > 0.001 else 0
        key = (self.pal_idx1, self.pal_idx2, st_q8)
        if key == self._lut_cache_key:
            return
        self._lut_cache_key = key

        r1, g1, b1 = PALETTE_RAW_LUTS[self.pal_idx1]
        out_r = self._lut_r
        out_g = self._lut_g
        out_b = self._lut_b
        sl = SCALE_LUT

        if st_q8 == 0:
            for i in range(LUT_SIZE):
                out_r[i] = sl[r1[i]]
                out_g[i] = sl[g1[i]]
                out_b[i] = sl[b1[i]]
        elif st_q8 >= 256:
            r2, g2, b2 = PALETTE_RAW_LUTS[self.pal_idx2]
            for i in range(LUT_SIZE):
                out_r[i] = sl[r2[i]]
                out_g[i] = sl[g2[i]]
                out_b[i] = sl[b2[i]]
        else:
            r2, g2, b2 = PALETTE_RAW_LUTS[self.pal_idx2]
            inv_st = 256 - st_q8
            for i in range(LUT_SIZE):
                out_r[i] = sl[(r1[i] * inv_st + r2[i] * st_q8 + 128) >> 8]
                out_g[i] = sl[(g1[i] * inv_st + g2[i] * st_q8 + 128) >> 8]
                out_b[i] = sl[(b1[i] * inv_st + b2[i] * st_q8 + 128) >> 8]

    def evaluate_motion_state(self, now):
        """Evaluate current motion kinetics with C1-continuous envelopes."""
        dt = now - self.last_update_time
        self.last_update_time = now
        if dt <= 0.0 or dt > 0.15:
            dt = FRAME_DELAY_MS / 1000.0

        elapsed = now - self.stage_start_time
        suite = self.active_suite

        diff_amplitude = 0.0
        focus_u = 0.0
        span_u = COL_SPAN
        shape = "crest"
        stage_str = ""
        motion_str = ""

        if self.stage == self.STAGE_VERTICAL_FLOW:
            stage_str = "Vertical Flow [%s]" % suite["vert_desc"]
            self.current_angle = 0.0

            progress = min(1.0, elapsed / self.DURATION_FLOW)
            bell = math.sin(math.pi * progress)
            vel = 0.50 * suite["vert_dir"] * bell
            diff_amplitude = 0.35 * bell

            self.phi_base = (self.phi_base + vel * dt) % 1.0
            focus_u = suite["vert_focus"]
            shape = suite["vert_shape"]
            span_u = COL_SPAN
            motion_str = "Diff Flow (%2.0f%% spread)" % (bell * 100.0)

        elif self.stage == self.STAGE_VERTICAL_STOP:
            stage_str = "Tranquil Stillness"
            self.current_angle = 0.0
            diff_amplitude = 0.0
            motion_str = "Stillness (Horizontal Lines)"

        elif self.stage == self.STAGE_HORIZONTAL_SPIN:
            spin_name = "CW" if suite["spin_dir"] > 0 else "CCW"
            stage_str = "Horizontal 2D Spin [%s]" % spin_name
            diff_amplitude = 0.0

            progress = min(1.0, elapsed / self.DURATION_SPIN)
            ease = cosine_ease(progress)
            self.current_angle = self.spin_start_angle + (self.spin_target_angle - self.spin_start_angle) * ease
            motion_str = "2D Spin (%4.1f deg -> %3.0f deg)" % (
                math.degrees(self.current_angle), math.degrees(self.spin_target_angle)
            )

        elif self.stage == self.STAGE_HORIZONTAL_FLOW:
            stage_str = "Horizontal Flow [%s]" % suite["horiz_desc"]
            self.current_angle = self.spin_target_angle

            progress = min(1.0, elapsed / self.DURATION_FLOW)
            bell = math.sin(math.pi * progress)
            vel = 0.50 * suite["horiz_dir"] * bell
            diff_amplitude = 0.35 * bell

            self.phi_base = (self.phi_base + vel * dt) % 1.0
            focus_u = suite["horiz_focus"]
            shape = suite["horiz_shape"]
            span_u = ROW_SPAN
            motion_str = "Diff Flow (%2.0f%% spread)" % (bell * 100.0)

        elif self.stage == self.STAGE_HORIZONTAL_STOP:
            stage_str = "Tranquil Stillness"
            self.current_angle = self.spin_target_angle
            diff_amplitude = 0.0
            motion_str = "Stillness (Vertical Lines)"

        elif self.stage == self.STAGE_VERTICAL_SPIN:
            spin_name = "CW" if suite["spin_dir"] > 0 else "CCW"
            stage_str = "Vertical 2D Spin [%s Return]" % spin_name
            diff_amplitude = 0.0

            progress = min(1.0, elapsed / self.DURATION_SPIN)
            ease = cosine_ease(progress)
            self.current_angle = self.spin_start_angle + (self.spin_target_angle - self.spin_start_angle) * ease
            motion_str = "2D Spin (%4.1f deg -> 0 deg)" % math.degrees(self.current_angle)

        return stage_str, motion_str, diff_amplitude, focus_u, span_u, shape

    def render_frame(self, now):
        """
        Compute separable row/col Q16 phases (NUM_ROWS + NUM_COLS entries) and
        execute the fixed-point kernel writing directly into NeoPixel.buf.
        """
        self.update_stage(now)
        self.update_palette_blend(now)

        stage_str, motion_str, diff_amplitude, focus_u, span_u, shape = self.evaluate_motion_state(now)
        self._refresh_frame_lut()

        theta = self.current_angle
        cos_t = math.cos(theta)
        sin_t = math.sin(theta)

        base_phase = (self.phi_base + now * 0.0125) % 1.0
        inv_wave_q16 = INV_WAVELENGTH * 65536.0
        row_p = self._row_phase_q16
        col_p = self._col_phase_q16
        dx_cols = DX_COLS
        dy_rows = DY_ROWS

        if diff_amplitude > 0.0001 and self.stage == self.STAGE_VERTICAL_FLOW:
            # theta == 0 -> row phase = dy * inv_wave, col phase = base + dispersion(dx)
            dy_q16 = DY_WAVE_Q16
            for row in range(NUM_ROWS):
                row_p[row] = dy_q16[row]
            for col in range(NUM_COLS):
                phi = base_phase + diff_amplitude * calc_dispersion(dx_cols[col], focus_u, span_u, shape)
                col_p[col] = int(phi * 65536.0)

        elif diff_amplitude > 0.0001 and self.stage == self.STAGE_HORIZONTAL_FLOW:
            # theta == +/- pi/2 -> row phase = base + dispersion(dy * sin_t), col phase = -dx * sin_t * inv_wave
            col_scale = -sin_t * inv_wave_q16
            for col in range(NUM_COLS):
                col_p[col] = int(dx_cols[col] * col_scale)
            for row in range(NUM_ROWS):
                phi = base_phase + diff_amplitude * calc_dispersion(dy_rows[row] * sin_t, focus_u, span_u, shape)
                row_p[row] = int(phi * 65536.0)

        else:
            # Converged stillness or smooth 2D rotational spin (diff_amplitude == 0)
            base_q16 = base_phase * 65536.0
            row_scale = cos_t * inv_wave_q16
            col_scale = -sin_t * inv_wave_q16
            for row in range(NUM_ROWS):
                row_p[row] = int(base_q16 + dy_rows[row] * row_scale)
            for col in range(NUM_COLS):
                col_p[col] = int(dx_cols[col] * col_scale)

        _RENDER_KERNEL(self._k_params, self._k_bufs)

        if not IS_MICROPYTHON:
            pal1 = PALETTES[self.pal_idx1]
            pal2 = PALETTES[self.pal_idx2]
            blend_t = self.palette_progress
            pal_desc = pal1["name"]
            if blend_t > 0.05:
                pal_desc += " -> %s (%d%%)" % (pal2["name"], int(blend_t * 100))
            cycle_desc = "Cycle #%d (%s)" % (self.cycle_count, self.active_suite["name"])
            np.set_status(stage_str, pal_desc, motion_str, cycle_desc)

        np.write()


# =============================================================================
# Main Program Loop
# =============================================================================
def main():
    print("Lumitron -- Harmonious Converging & Rotating Gradients")
    print(
        "Panel: %s (%dx%d visible, %d LEDs, %s) on GP%d | kernel=%s"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM, KERNEL_MODE)
    )
    print("Runtime: %s" % ("MicroPython Hardware" if IS_MICROPYTHON else "Desktop Simulator (ANSI)"))
    print("Vertical lines move at different rates, periodically converge, slow to a stop,")
    print("and the resulting horizontal lines spin in seamless relaxing cycles.")
    print("Press Ctrl+C to stop simulation.")

    clear_strip()
    director = SpinningAnimationDirector()

    try:
        while True:
            t0 = ticks_ms()
            t_now = director.advance_clock()
            director.render_frame(t_now)
            wait_ms = FRAME_DELAY_MS - ticks_diff(ticks_ms(), t0)
            if wait_ms > 0:
                sleep_ms(wait_ms)
    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\nExited cleanly.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
