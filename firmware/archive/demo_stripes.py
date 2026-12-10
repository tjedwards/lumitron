"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_stripes.py: Peaceful Harmonious Horizontal Stripes Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Supports 11x16,
21x31, and 21x32 panels with proportionally scaled band heights, direct
NeoPixel.buf writes, and Viper/Native row broadcast for smooth ~45 FPS on ESP32-S3.

Visual Effect:
Features horizontal bars in harmonious color sequences slowly moving from the bottom
to the top of the display in a peaceful progression. The simulation gracefully alternates
between:
  1. Monochromatic Tonal Sequences:
     Exquisite shades and tints of the same color family (oceanic azure, emerald pine,
     imperial amethyst, warm terracotta, golden amber, crimson rose, matcha green, etc.)
     flowing from deep moody tones to luminous pastel highlights.
  2. Harmonious Multi-Color Themes:
     Curated palettes of balanced complementary, analogous, and heritage harmonies
     (sunset horizon, scandinavian aurora, autumn hearth, retro 70s velvet, desert mesa,
     kyoto garden, mediterranean azure coast, pastel macaron, etc.).

Key Visual & Technical Highlights:
- Liquid-Smooth Sub-Pixel Motion:
  Horizontal bars drift upwards with continuous sub-pixel box-filtered antialiasing,
  completely eliminating row-to-row jumping or stepping artifacts.
- Multiple Aesthetic Rendering Styles:
  - "smooth_gradual": Continuous silky gradual gradient flow without sharp edges
    or sudden contrast jumps.
  - "soft_bands": Gentle horizontal bands with wide, gradual transitions.
  - "cycle": Periodically alternates between smooth gradual and soft bands.
- Serene, Unhurried Cadence:
  Paced for ~15.7 seconds to traverse the full panel height on every profile.
- Organic Seamless Suite Bridges:
  Departing suites smoothly yield to incoming suites as new color sequences rise from
  the bottom, pushing the previous harmony off the top edge.

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI 24-bit terminal display.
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
TARGET_FPS = 45                  # Smooth ~45 FPS simulation (near 20.2ms wire ceiling)
FRAME_DELAY_MS = 22              # ~22ms per frame

# Proportional scaling relative to reference 11x16 panel
ROW_SCALE = NUM_ROWS / 16.0
COL_CENTER = (NUM_COLS - 1) * 0.5
INV_COL_CENTER = 1.0 / max(1.0, COL_CENTER)

# =============================================================================
# Motion & Progression Configuration
# =============================================================================
# Upward drift speed in rows per second (~15.7s to traverse full display on any panel)
SPEED_ROWS_PER_SEC = 1.02 * ROW_SCALE

# Sequence selection mode:
#   "alternate": Alternates between monochromatic shade sequences and multi-color themes
#   "random":    Randomly chooses between shade sequences and multi-color themes
#   "shades":    Only displays monochromatic shade sequences
#   "multi":     Only displays harmonious multi-color themes
SEQUENCE_MODE = "alternate"

# Rendering style mode:
#   "smooth_gradual": Continuous silky gradual gradient flow without sharp edges
#   "soft_bands":     Gentle horizontal bands with wide, gradual transitions
#   "cycle":          Gracefully alternates between smooth gradual and soft bands
STYLE_MODE = "smooth_gradual"

# Average number of bars to generate per sequence suite before introducing the next theme
BARS_PER_SUITE_MIN = 12
BARS_PER_SUITE_MAX = 16

# Stripe spacing in rows (scaled proportionally to panel height for consistent band count)
BAR_HEIGHT = 2.8 * ROW_SCALE

# Column shading style:
#   "flat":            Pure, uniform horizontal bars across all columns
#   "subtle_vignette": Gentle rounded edge vignette (1.0 at center, 0.93 at outer edges)
COLUMN_SHADING = "flat"

# Precomputed horizontal vignette weights per column (Q8 fixed-point: 256 = 1.0)
COL_VIGNETTE = tuple(
    1.0 - 0.07 * (((c - COL_CENTER) * INV_COL_CENTER) ** 2)
    for c in range(NUM_COLS)
)
COL_VIG_Q8 = array.array("H", [int(round(v * 256.0)) for v in COL_VIGNETTE])
SCALE_LUT = bytearray(min(255, int(i * BRIGHTNESS + 0.5)) for i in range(256))
COS_EASE_LUT = tuple(0.5 - 0.5 * math.cos(math.pi * i / 255.0) for i in range(256))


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
        self.theme_info = ""
        self.style_info = ""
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

    def set_status(self, theme, style, status):
        self.theme_info = theme
        self.style_info = style
        self.status_line = status

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: HARMONIOUS HORIZONTAL STRIPES (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        lines.append("Theme:   \033[1m%s\033[0m\033[K\n" % self.theme_info)
        lines.append("Style:   %s\033[K\n" % self.style_info)
        lines.append("Motion:  %s\033[K\n" % self.status_line)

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
        lines.append("Press Ctrl+C to exit.\n")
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
    """Sleep millisecond helper compatible with both MicroPython and desktop."""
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
# High-Speed Row Broadcast Kernel (Viper -> Native -> Pure Python)
# =============================================================================
def _broadcast_rows_py(params, bufs):
    num_rows = params[0]
    num_cols = params[1]
    use_vig = params[2]
    r_off = params[3]
    g_off = params[4]
    b_off = params[5]
    row_r = bufs[0]
    row_g = bufs[1]
    row_b = bufs[2]
    vig_q8 = bufs[3]
    sl = bufs[4]
    idx_b = bufs[5]
    nb = bufs[6]

    p = 0
    row = 0
    if use_vig == 0:
        while row < num_rows:
            sr = sl[row_r[row]]
            sg = sl[row_g[row]]
            sb = sl[row_b[row]]
            col = 0
            while col < num_cols:
                bo = idx_b[p]
                nb[bo + r_off] = sr
                nb[bo + g_off] = sg
                nb[bo + b_off] = sb
                p += 1
                col += 1
            row += 1
    else:
        while row < num_rows:
            rr = row_r[row]
            rg = row_g[row]
            rb = row_b[row]
            col = 0
            while col < num_cols:
                v = vig_q8[col]
                vr = (rr * v + 128) >> 8
                vg = (rg * v + 128) >> 8
                vb = (rb * v + 128) >> 8
                bo = idx_b[p]
                nb[bo + r_off] = sl[255 if vr > 255 else vr]
                nb[bo + g_off] = sl[255 if vg > 255 else vg]
                nb[bo + b_off] = sl[255 if vb > 255 else vb]
                p += 1
                col += 1
            row += 1


def _build_kernel():
    """Compile Xtensa Viper (or Native) kernel on MicroPython with startup self-test."""
    if not IS_MICROPYTHON:
        return _broadcast_rows_py, "python"

    try:
        import micropython

        @micropython.viper
        def _broadcast_viper(params_o, bufs):
            par = ptr32(params_o)
            num_rows = int(par[0])
            num_cols = int(par[1])
            use_vig = int(par[2])
            r_off = int(par[3])
            g_off = int(par[4])
            b_off = int(par[5])
            row_r = ptr8(bufs[0])
            row_g = ptr8(bufs[1])
            row_b = ptr8(bufs[2])
            vig_q8 = ptr16(bufs[3])
            sl = ptr8(bufs[4])
            idx_b = ptr16(bufs[5])
            nb = ptr8(bufs[6])

            p = 0
            row = 0
            if use_vig == 0:
                while row < num_rows:
                    sr = sl[int(row_r[row])]
                    sg = sl[int(row_g[row])]
                    sb = sl[int(row_b[row])]
                    col = 0
                    while col < num_cols:
                        bo = int(idx_b[p])
                        nb[bo + r_off] = sr
                        nb[bo + g_off] = sg
                        nb[bo + b_off] = sb
                        p += 1
                        col += 1
                    row += 1
            else:
                while row < num_rows:
                    rr = int(row_r[row])
                    rg = int(row_g[row])
                    rb = int(row_b[row])
                    col = 0
                    while col < num_cols:
                        v = int(vig_q8[col])
                        vr = (rr * v + 128) >> 8
                        vg = (rg * v + 128) >> 8
                        vb = (rb * v + 128) >> 8
                        if vr > 255:
                            vr = 255
                        if vg > 255:
                            vg = 255
                        if vb > 255:
                            vb = 255
                        bo = int(idx_b[p])
                        nb[bo + r_off] = sl[vr]
                        nb[bo + g_off] = sl[vg]
                        nb[bo + b_off] = sl[vb]
                        p += 1
                        col += 1
                    row += 1

        # 1-pixel self-test
        tp = array.array("i", [1, 1, 0, 1, 0, 2])
        tr = bytearray([10])
        tg = bytearray([20])
        tb = bytearray([30])
        tv = array.array("H", [256])
        tsl = bytearray(range(256))
        ti = array.array("H", [0])
        tn = bytearray(3)
        _broadcast_viper(tp, (tr, tg, tb, tv, tsl, ti, tn))
        if tn[1] == 10 and tn[0] == 20 and tn[2] == 30:
            return _broadcast_viper, "viper"
    except Exception:
        pass

    try:
        import micropython

        return micropython.native(_broadcast_rows_py), "native"
    except Exception:
        return _broadcast_rows_py, "python"


_BROADCAST_KERNEL, KERNEL_MODE = _build_kernel()


# =============================================================================
# Color Math & Interpolation Utilities
# =============================================================================
def lerp_rgb(c1, c2, t):
    """Linear interpolation between two RGB color tuples with t clamped to [0.0, 1.0]."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        c1[0] + (c2[0] - c1[0]) * t,
        c1[1] + (c2[1] - c1[1]) * t,
        c1[2] + (c2[2] - c1[2]) * t,
    )


def cosine_ease(t):
    """Fast LUT-backed cosine ease-in-out S-curve for peaceful transitions."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return COS_EASE_LUT[int(t * 255.0 + 0.5)]


# =============================================================================
# Curated Harmonious Color Palettes & Suites
# =============================================================================
SHADE_SEQUENCES = [
    {
        "name": "Oceanic Azure & Seafoam",
        "family": "Shades of Ocean Blue",
        "colors": [
            (22, 38, 75),
            (28, 62, 120),
            (38, 100, 165),
            (54, 150, 192),
            (82, 192, 198),
            (130, 225, 215),
        ],
    },
    {
        "name": "Emerald Pine & Jade Mint",
        "family": "Shades of Forest Green",
        "colors": [
            (22, 46, 28),
            (28, 76, 44),
            (42, 118, 64),
            (68, 162, 85),
            (98, 195, 120),
            (152, 225, 168),
        ],
    },
    {
        "name": "Imperial Amethyst & Lilac",
        "family": "Shades of Purple",
        "colors": [
            (38, 22, 58),
            (65, 30, 95),
            (102, 48, 142),
            (145, 75, 185),
            (180, 122, 212),
            (214, 172, 232),
        ],
    },
    {
        "name": "Warm Terracotta & Desert Peach",
        "family": "Shades of Terracotta Clay",
        "colors": [
            (65, 32, 24),
            (115, 52, 32),
            (165, 78, 45),
            (205, 112, 70),
            (226, 154, 112),
            (238, 196, 165),
        ],
    },
    {
        "name": "Golden Honey & Amber Solstice",
        "family": "Shades of Amber Gold",
        "colors": [
            (62, 40, 16),
            (110, 68, 22),
            (168, 106, 28),
            (214, 148, 35),
            (235, 186, 55),
            (242, 220, 128),
        ],
    },
    {
        "name": "Crimson Garnet & Sakura Rose",
        "family": "Shades of Rose Crimson",
        "colors": [
            (60, 18, 28),
            (112, 28, 48),
            (168, 44, 70),
            (208, 78, 105),
            (228, 130, 152),
            (240, 186, 202),
        ],
    },
    {
        "name": "Nordic Slate & Arctic Pearl",
        "family": "Shades of Slate Grey",
        "colors": [
            (32, 38, 48),
            (52, 64, 80),
            (82, 98, 120),
            (124, 142, 164),
            (170, 188, 205),
            (215, 226, 235),
        ],
    },
    {
        "name": "Matcha Tea & Bamboo Dew",
        "family": "Shades of Matcha Green",
        "colors": [
            (35, 46, 24),
            (58, 78, 36),
            (88, 118, 52),
            (124, 158, 75),
            (160, 194, 105),
            (202, 224, 160),
        ],
    },
    {
        "name": "Twilight Cobalt & Celestial Sky",
        "family": "Shades of Twilight Cobalt",
        "colors": [
            (24, 30, 62),
            (36, 48, 102),
            (54, 80, 152),
            (80, 122, 195),
            (120, 166, 222),
            (175, 210, 238),
        ],
    },
    {
        "name": "Roasted Espresso & Warm Vanilla",
        "family": "Shades of Warm Toffee",
        "colors": [
            (46, 28, 20),
            (82, 48, 30),
            (130, 78, 45),
            (172, 110, 65),
            (208, 154, 105),
            (234, 206, 175),
        ],
    },
]

MULTICOLOR_THEMES = [
    {
        "name": "Sunset Horizon",
        "desc": "Twilight indigo, dusk violet, magenta rose, sunset coral & amber",
        "colors": [
            (35, 28, 65),
            (78, 38, 88),
            (155, 52, 88),
            (205, 90, 65),
            (225, 150, 52),
            (235, 205, 140),
        ],
    },
    {
        "name": "Scandinavian Aurora Borealis",
        "desc": "Abyssal navy, glacial teal, aurora mint, seafoam & celestial lavender",
        "colors": [
            (24, 32, 62),
            (32, 92, 106),
            (52, 162, 138),
            (102, 205, 172),
            (148, 142, 198),
            (186, 166, 218),
        ],
    },
    {
        "name": "Autumn Hearth & Spiced Cider",
        "desc": "Walnut bark, russet crimson, pumpkin spice, spiced honey & autumn gold",
        "colors": [
            (56, 36, 24),
            (128, 44, 32),
            (188, 86, 38),
            (214, 140, 48),
            (225, 182, 75),
            (234, 214, 190),
        ],
    },
    {
        "name": "Forest Moss & Mountain Heather",
        "desc": "Deep pine forest, earthy moss, lichen green, buttercup & dusky heather",
        "colors": [
            (28, 52, 36),
            (62, 92, 48),
            (112, 140, 78),
            (205, 175, 62),
            (156, 96, 126),
            (210, 205, 198),
        ],
    },
    {
        "name": "Retro 70s Heritage Velvet",
        "desc": "Dark umber, burnt rust orange, golden mustard, avocado & warm linen",
        "colors": [
            (52, 34, 24),
            (158, 68, 35),
            (202, 142, 42),
            (108, 124, 56),
            (182, 164, 128),
            (226, 215, 195),
        ],
    },
    {
        "name": "Desert Mesa & Painted Canyon",
        "desc": "Canyon shadow, burnt terracotta, sandstone ochre, sage & turquoise",
        "colors": [
            (54, 30, 32),
            (152, 68, 50),
            (198, 130, 68),
            (104, 134, 116),
            (68, 152, 156),
            (226, 210, 182),
        ],
    },
    {
        "name": "Kyoto Garden & Tea Pavilion",
        "desc": "Deep azuki bean, plum blossom, kyoto matcha, bamboo & hinoki wood",
        "colors": [
            (72, 32, 38),
            (138, 58, 76),
            (80, 106, 58),
            (136, 160, 92),
            (182, 140, 88),
            (228, 220, 202),
        ],
    },
    {
        "name": "Mediterranean Azure Coast",
        "desc": "Deep navy, aegean azure, cerulean, limoncello citron & terracotta",
        "colors": [
            (28, 44, 82),
            (42, 92, 160),
            (68, 148, 204),
            (218, 194, 68),
            (180, 85, 56),
            (228, 232, 230),
        ],
    },
    {
        "name": "Pastel Macaron Melody",
        "desc": "Pistachio cream, lavender violet, rose macaron, apricot peach & vanilla",
        "colors": [
            (132, 176, 142),
            (165, 142, 198),
            (216, 148, 168),
            (228, 170, 138),
            (234, 214, 152),
            (240, 234, 222),
        ],
    },
    {
        "name": "Lapis Lazuli & Pharaoh Gold",
        "desc": "Obsidian, lapis lazuli, royal egyptian blue, turquoise & gold leaf",
        "colors": [
            (24, 28, 48),
            (32, 60, 138),
            (52, 102, 180),
            (58, 156, 166),
            (214, 164, 52),
            (235, 202, 98),
        ],
    },
    {
        "name": "Botanical Herbarium",
        "desc": "Thyme shadow, rosemary sage, silver eucalyptus, chamomile & lavender",
        "colors": [
            (36, 50, 40),
            (74, 102, 82),
            (116, 146, 132),
            (204, 174, 90),
            (152, 130, 168),
            (228, 218, 198),
        ],
    },
    {
        "name": "Synthwave Twilight Calm",
        "desc": "Deep synth violet, electric magenta, sunset rose, tangerine & ice mint",
        "colors": [
            (42, 26, 68),
            (136, 46, 110),
            (196, 72, 118),
            (226, 122, 72),
            (232, 180, 82),
            (112, 216, 208),
        ],
    },
]


# =============================================================================
# Stripe Stream Tape & Segment Architecture
# =============================================================================
class StripeSegment:
    """
    Represents a single horizontal stripe band in the continuous vertical tape.
    Coordinates: start_y to end_y along the upward-scrolling world axis.
    """
    def __init__(self, start_y, height, color, next_color, theme_name, category, style):
        self.start_y = float(start_y)
        self.height = float(height)
        self.inv_height = 1.0 / (height if height > 0.001 else 0.001)
        self.end_y = float(start_y + height)
        self.r0, self.g0, self.b0 = color
        self.dr = next_color[0] - self.r0
        self.dg = next_color[1] - self.g0
        self.db = next_color[2] - self.b0
        self.theme_name = theme_name
        self.category = category
        self.style = style
        self.is_soft = (style == "soft_bands")


class StripeStreamEngine:
    """
    Continuous tape generator and sub-pixel sampling engine for horizontal stripes.
    Maintains an ascending ribbon stream moving from row 0 (bottom) to row NUM_ROWS-1 (top).
    """
    def __init__(self):
        self.scroll_y = 0.0
        self.tape_head_y = -float(NUM_ROWS + 4)
        self.segments = []

        self.suite_counter = 0
        self.current_suite_type = None
        self.current_theme_obj = None
        self.current_colors = []
        self.color_index = 0
        self.bars_left_in_suite = 0
        self.last_emitted_color = None
        self.active_style = STYLE_MODE

        self.style_cycle_list = ["smooth_gradual", "soft_bands"]
        self.style_cycle_idx = random.randint(0, len(self.style_cycle_list) - 1)

        self.shade_index = random.randint(0, len(SHADE_SEQUENCES) - 1)
        self.multi_index = random.randint(0, len(MULTICOLOR_THEMES) - 1)

        self.init_first_suite()
        self.fill_tape_buffer(float(NUM_ROWS) * 1.5)

    def init_first_suite(self):
        """Pick the initial suite and style."""
        if SEQUENCE_MODE == "shades":
            self.current_suite_type = "shades"
        elif SEQUENCE_MODE == "multi":
            self.current_suite_type = "multi"
        else:
            self.current_suite_type = "shades" if random.randint(0, 1) == 0 else "multi"

        self.start_new_suite()

    def start_new_suite(self):
        """Initialize the next color sequence suite."""
        self.suite_counter += 1

        if STYLE_MODE == "cycle":
            self.active_style = self.style_cycle_list[self.style_cycle_idx]
            self.style_cycle_idx = (self.style_cycle_idx + 1) % len(self.style_cycle_list)
        else:
            self.active_style = STYLE_MODE

        if SEQUENCE_MODE == "alternate":
            if self.current_suite_type == "shades":
                self.current_suite_type = "multi"
                self.current_theme_obj = MULTICOLOR_THEMES[self.multi_index]
                self.multi_index = (self.multi_index + 1) % len(MULTICOLOR_THEMES)
            else:
                self.current_suite_type = "shades"
                self.current_theme_obj = SHADE_SEQUENCES[self.shade_index]
                self.shade_index = (self.shade_index + 1) % len(SHADE_SEQUENCES)
        elif SEQUENCE_MODE == "random":
            if random.random() < 0.5:
                self.current_suite_type = "shades"
                self.current_theme_obj = random.choice(SHADE_SEQUENCES)
            else:
                self.current_suite_type = "multi"
                self.current_theme_obj = random.choice(MULTICOLOR_THEMES)
        elif SEQUENCE_MODE == "shades":
            self.current_suite_type = "shades"
            self.current_theme_obj = SHADE_SEQUENCES[self.shade_index]
            self.shade_index = (self.shade_index + 1) % len(SHADE_SEQUENCES)
        else:
            self.current_suite_type = "multi"
            self.current_theme_obj = MULTICOLOR_THEMES[self.multi_index]
            self.multi_index = (self.multi_index + 1) % len(MULTICOLOR_THEMES)

        palette_colors = [(float(c[0]), float(c[1]), float(c[2])) for c in self.current_theme_obj["colors"]]
        ascending = list(palette_colors)
        descending = list(reversed(palette_colors[1:-1]))
        target_colors = ascending + descending

        if self.last_emitted_color is not None:
            c_prev = self.last_emitted_color
            c_next = target_colors[0]
            bridge = [
                lerp_rgb(c_prev, c_next, 0.25),
                lerp_rgb(c_prev, c_next, 0.50),
                lerp_rgb(c_prev, c_next, 0.75),
            ]
            self.current_colors = bridge + target_colors
        else:
            self.current_colors = target_colors

        self.color_index = 0
        self.bars_left_in_suite = random.randint(BARS_PER_SUITE_MIN, BARS_PER_SUITE_MAX)

    def generate_next_segment(self):
        """Create the next continuous stripe segment on the tape head."""
        if self.bars_left_in_suite <= 0:
            self.start_new_suite()

        c1 = self.current_colors[self.color_index]
        next_idx = (self.color_index + 1) % len(self.current_colors)
        c2 = self.current_colors[next_idx]

        bar_height = float(BAR_HEIGHT)
        cat_label = "Shades" if self.current_suite_type == "shades" else "Multi-Color"
        seg = StripeSegment(
            start_y=self.tape_head_y,
            height=bar_height,
            color=c1,
            next_color=c2,
            theme_name=self.current_theme_obj["name"],
            category=cat_label,
            style=self.active_style,
        )

        self.segments.append(seg)
        self.tape_head_y += bar_height
        self.last_emitted_color = c2
        self.color_index = next_idx
        self.bars_left_in_suite -= 1

    def fill_tape_buffer(self, max_tape_pos):
        """Ensure segments cover up to max_tape_pos."""
        while self.tape_head_y < max_tape_pos:
            self.generate_next_segment()

    def update_motion(self, dt):
        """Advance upward world scroll coordinate and recycle off-screen segments."""
        self.scroll_y += SPEED_ROWS_PER_SEC * dt

        required_head = self.scroll_y + 4.0 * ROW_SCALE
        self.fill_tape_buffer(required_head)

        min_needed_y = self.scroll_y - (NUM_ROWS + 2.0)
        while len(self.segments) > 1 and self.segments[0].end_y < min_needed_y:
            self.segments.pop(0)

    def sample_all_rows(self, row_r, row_g, row_b):
        """
        Evaluate sub-pixel box-filtered RGB for all NUM_ROWS in one linear sweep
        (zero tuple allocations, zero per-row trig).
        """
        segs = self.segments
        n_segs = len(segs)
        ease_lut = COS_EASE_LUT
        scroll_y = self.scroll_y
        seg_cursor = 0

        # Scan top-to-bottom so y_tape = scroll_y - row increases monotonically
        for row in range(NUM_ROWS - 1, -1, -1):
            y_tape = scroll_y - row
            win_min = y_tape - 0.5
            win_max = y_tape + 0.5

            while seg_cursor < n_segs and segs[seg_cursor].end_y <= win_min:
                seg_cursor += 1

            acc_r = 0.0
            acc_g = 0.0
            acc_b = 0.0
            acc_w = 0.0

            j = seg_cursor
            while j < n_segs:
                seg = segs[j]
                if seg.start_y >= win_max:
                    break
                ov_s = seg.start_y if seg.start_y > win_min else win_min
                ov_e = seg.end_y if seg.end_y < win_max else win_max
                ov = ov_e - ov_s
                if ov > 0.0:
                    prog = (0.5 * (ov_s + ov_e) - seg.start_y) * seg.inv_height
                    if prog < 0.0:
                        prog = 0.0
                    elif prog > 1.0:
                        prog = 1.0

                    if seg.is_soft:
                        if prog < 0.25:
                            blend = 0.0
                        elif prog > 0.75:
                            blend = 1.0
                        else:
                            blend = ease_lut[int((prog - 0.25) * 510.0 + 0.5)]
                    else:
                        blend = ease_lut[int(prog * 255.0 + 0.5)]

                    acc_r += (seg.r0 + seg.dr * blend) * ov
                    acc_g += (seg.g0 + seg.dg * blend) * ov
                    acc_b += (seg.b0 + seg.db * blend) * ov
                    acc_w += ov
                j += 1

            if acc_w > 0.001:
                inv_w = 1.0 / acc_w
                vr = int(acc_r * inv_w + 0.5)
                vg = int(acc_g * inv_w + 0.5)
                vb = int(acc_b * inv_w + 0.5)
            elif n_segs:
                vr = int(segs[0].r0 + 0.5)
                vg = int(segs[0].g0 + 0.5)
                vb = int(segs[0].b0 + 0.5)
            else:
                vr = vg = vb = 0

            row_r[row] = 0 if vr < 0 else (255 if vr > 255 else vr)
            row_g[row] = 0 if vg < 0 else (255 if vg > 255 else vg)
            row_b[row] = 0 if vb < 0 else (255 if vb > 255 else vb)

    def get_active_hud_info(self):
        """Retrieve the primary theme and style currently in view near the center."""
        y_center = self.scroll_y - (NUM_ROWS - 1) * 0.5
        center_seg = None
        for seg in self.segments:
            if seg.start_y <= y_center <= seg.end_y:
                center_seg = seg
                break
        if center_seg is None and self.segments:
            center_seg = self.segments[-1]

        if center_seg:
            theme_str = "%s [%s]" % (center_seg.theme_name, center_seg.category)
            style_name = center_seg.style.replace("_", " ").title()
            style_str = "%s (Ascending Bottom -> Top)" % style_name
        else:
            theme_str = "Harmonious Stripes"
            style_str = "Sub-Pixel Motion"

        return theme_str, style_str


# =============================================================================
# Main Simulation Controller
# =============================================================================
class HarmoniousStripesSimulation:
    """Master simulation loop for the peaceful horizontal stripes animation."""
    def __init__(self):
        self.engine = StripeStreamEngine()
        self.frame_count = 0
        self.last_tick = ticks_ms()
        self._row_r = bytearray(NUM_ROWS)
        self._row_g = bytearray(NUM_ROWS)
        self._row_b = bytearray(NUM_ROWS)
        use_vig = 1 if (COLUMN_SHADING == "subtle_vignette") else 0
        self._k_params = array.array("i", [NUM_ROWS, NUM_COLS, use_vig, R_OFF, G_OFF, B_OFF])
        self._k_bufs = (
            self._row_r,
            self._row_g,
            self._row_b,
            COL_VIG_Q8,
            SCALE_LUT,
            IDX_BUF_U16,
            NP_BUF,
        )

    def step_frame(self):
        """Advance one frame, broadcast rows via fixed-point kernel, and flush."""
        frame_start = ticks_ms()
        dt_ms = ticks_diff(frame_start, self.last_tick)
        self.last_tick = frame_start
        if dt_ms <= 0 or dt_ms > 150:
            dt = FRAME_DELAY_MS / 1000.0
        else:
            dt = dt_ms / 1000.0

        self.engine.update_motion(dt)
        self.frame_count += 1

        self.engine.sample_all_rows(self._row_r, self._row_g, self._row_b)
        _BROADCAST_KERNEL(self._k_params, self._k_bufs)

        if not IS_MICROPYTHON:
            theme_info, style_info = self.engine.get_active_hud_info()
            status = "%.2f rows/s | Frame: %d | Tape Y: %.1f" % (
                SPEED_ROWS_PER_SEC, self.frame_count, self.engine.scroll_y
            )
            np.set_status(theme_info, style_info, status)

        np.write()
        return frame_start

    def run(self):
        """Run the continuous peaceful animation loop."""
        while True:
            frame_start = self.step_frame()
            wait_ms = FRAME_DELAY_MS - ticks_diff(ticks_ms(), frame_start)
            if wait_ms > 0:
                sleep_ms(wait_ms)


# =============================================================================
# Main Entry Point
# =============================================================================
def main():
    print("Lumitron -- Harmonious Horizontal Stripes Simulation")
    print(
        "Panel: %s (%dx%d visible, %d LEDs, %s) on GP%d | kernel=%s"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM, KERNEL_MODE)
    )
    print("Runtime: %s" % ("MicroPython Hardware" if IS_MICROPYTHON else "Desktop Simulator (ANSI)"))
    print("Features horizontal bars in harmonious sequences slowly rising from bottom to top.")
    print("Press Ctrl+C to exit.")

    clear_strip()
    sim = HarmoniousStripesSimulation()
    try:
        sim.run()
    except KeyboardInterrupt:
        print("\nExiting simulation...")
    finally:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
