"""
Lumitron -- Multi-Panel Digital Clock
test_time.py: Multi-Theme Animated Digital Clock with Optional WiFi NTP Sync

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python) and adapts its clock
typography, layout, and background animations for 11x16, 21x31, and 21x32 panels:
  - 11x16: Compact 4x5 pixel digits with optical kerning, single-pixel colon,
    and 11-LED seconds bar.
  - 21x31 / 21x32: Crisp double-resolution 7x10 chamfered digits with optical
    kerning (proportional narrow '1', balanced 2px inter-digit gap, symmetric
    vertical rhythm), single-pixel colon options (including subtle & none),
    21-LED seconds progress options, and scaled theme background animations.

High-speed ESP32-S3 MicroPython architecture (inspired by test_scan.py):
  - Flat bytearray RGB framebuffers + direct writes to NeoPixel.buf (zero
    per-frame tuple or 2D list allocations).
  - Precomputed hardware brightness LUTs, Q8 sine table, glyph offset lists,
    and fixed-point falloff tables (zero per-pixel sin()/pow() in hot loops).
  - Auto-compiled @micropython.viper (with @micropython.native / Python fallback)
    kernels for frame compositing, Boreal Aurora curtains, and Cyberpunk glint.

Dual Runtime Support:
  - Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
  - Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI terminal display.
"""

import math
import random
import sys
import time
from array import array

# =============================================================================
# Matrix & Hardware Configuration (Loaded via devices.py)
# =============================================================================
import devices

CFG = devices.get_device_config()
devices.seed_rng()
IDX_FLAT = devices.build_index_table(CFG)
IDX_BUF_U16 = array("H", [idx * 3 for idx in IDX_FLAT])

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

IS_HIGH_RES = (NUM_COLS >= 20 and NUM_ROWS >= 28)
Y_SCALE = NUM_ROWS / 16.0
X_SCALE = NUM_COLS / 11.0

BRIGHTNESS = 0.02    # Master brightness scale (0.0 to 1.0)
FRAME_DELAY_MS = 22  # ~45 FPS target (matches 672-LED WS2812 wire ceiling)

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
    if not hasattr(time, "ticks_add"):
        time.ticks_add = lambda a, b: a + b
    if not hasattr(time, "ticks_us"):
        time.ticks_us = lambda: int(time.time() * 1000000)
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)

# =============================================================================
# Clock Display Settings
# =============================================================================
USE_12_HOUR = True           # True for 12-hour (1:00-12:59), False for 24-hour (00:00-23:59)
SHOW_PM_DOT = True           # In 12-hour mode, shows a subtle single-pixel indicator on right edge for PM
PM_DOT_BRIGHTNESS = 0.45     # Subtle PM dot intensity (0.0 to 1.0 of colon color)
SHOW_SECONDS_BAR = True      # True to show 60-second progress along bottom row
SECONDS_BAR_STYLE = "sweep"  # Options:
                             #   "sweep" - full progress bar with dim trail (default)
                             #   "dot"   - single subtle moving pixel along bottom row
                             #   "dim"   - ultra-faint progress bar
                             #   "none"  - disabled (same as SHOW_SECONDS_BAR = False)
DIGIT_KERNING = True         # True: proportional optical kerning (tighter '1'); False: fixed tabular grid
CURRENT_THEME = "rotating"   # Options: "rotating", "random", "cyberpunk", "matrix",
                             #          "warm_fire", "ice", "aurora", "mono"
THEME_ROTATE_MINUTES = 1     # Minutes between theme changes when using "rotating" (default: 1 min)
COLON_STYLE = "pendulum"   # Single-pixel colon options:
                             #   "none"       - no colon at all (clean stacked HH / MM)
                             #   "dim"        - steady, ultra-calm low-glow dots (no movement)
                             #   "soft_pulse" - gentle slow 2s breath (never goes dark or glaring)
                             #   "whisper"    - single centered pixel gently breathing
                             #   "pendulum"   - soft alternating cross-fade between left & right dots
                             #   "heartbeat"  - faint, relaxed double-beat every 2s
                             #   "pulse"      - classic 1s smooth breathing glow
                             #   "blink"      - classic 1s crisp on/off blink
COLON_BRIGHTNESS = 1.0       # Master multiplier for colon intensity (0.0 to 1.0; lower for subtler dots)
ENABLE_ANIMATIONS = True     # Master switch: True to enable dynamic theme background & text effects
ANIMATION = ENABLE_ANIMATIONS  # Flag alias for convenience
BG_ANIM_STRENGTH = 0.20      # Peak background brightness as a fraction of full text brightness

# --- Time Calibration & Offsets ---
# Option A: Set MANUAL_TIME = (hour, minute) in 24h format (e.g. (22, 48) for 10:48 PM)
#           to set the ESP32 hardware RTC immediately on run!
MANUAL_TIME = None  # e.g. (22, 48)

# Option B: Add / subtract hours or minutes on the fly without resetting RTC
HOUR_OFFSET = 0     # e.g. -1 to shift display back 1 hour
MINUTE_OFFSET = 0   # e.g. -6 to shift display back 6 minutes

# --- Optional WiFi NTP Sync ---
# Loaded from gitignored local_secrets.py (copy from local_secrets.example.py
# and upload to ESP32 flash alongside devices.py).
try:
    import local_secrets
    WIFI_SSID = getattr(local_secrets, "WIFI_SSID", "")
    WIFI_PASS = getattr(local_secrets, "WIFI_PASS", "")
    TIMEZONE_OFFSET_HOURS = getattr(local_secrets, "TIMEZONE_OFFSET_HOURS", -6)
    USE_US_DST = getattr(local_secrets, "USE_US_DST", True)
except ImportError:
    WIFI_SSID = ""
    WIFI_PASS = ""
    TIMEZONE_OFFSET_HOURS = -6
    USE_US_DST = True


def is_us_dst(std_t):
    """
    Return True if local standard time tuple std_t = (Y, M, D, h, m, s, wd, yd)
    falls inside US Daylight Saving Time (2nd Sunday in March at 2:00 AM std
    through 1st Sunday in November at 1:00 AM std / 2:00 AM DST).
    """
    mo = std_t[1]
    if mo < 3 or mo > 11:
        return False
    if 3 < mo < 11:
        return True
    d = std_t[2]
    h = std_t[3]
    wd = std_t[6]  # 0=Mon .. 6=Sun (same in MicroPython and CPython)
    wd1 = (wd - (d - 1)) % 7
    first_sun = 1 + (6 - wd1) % 7
    if mo == 3:
        second_sun = first_sun + 7
        if d > second_sun:
            return True
        if d < second_sun:
            return False
        return h >= 2
    # mo == 11
    if d < first_sun:
        return True
    if d > first_sun:
        return False
    return h < 1

# =============================================================================
# Color Palettes (R, G, B)
# =============================================================================
THEMES = {
    "cyberpunk": {
        "hours": (0, 230, 255),       # Vibrant Electric Cyan
        "minutes": (255, 30, 160),    # Neon Magenta
        "colon": (255, 200, 20),      # Amber Yellow
        "seconds": (140, 50, 255),    # Neon Violet
    },
    "matrix": {
        "hours": (200, 255, 220),     # Bright Pale Mint
        "minutes": (0, 255, 60),      # Matrix Phosphor Green
        "colon": (255, 255, 255),     # Clean White
        "seconds": (0, 160, 40),      # Emerald Green
    },
    "warm_fire": {
        "hours": (255, 160, 20),      # Golden Amber
        "minutes": (255, 50, 15),     # Ember Red-Orange
        "colon": (255, 220, 160),     # Warm White
        "seconds": (180, 20, 0),      # Deep Crimson
    },
    "ice": {
        "hours": (220, 240, 255),     # Glacial White
        "minutes": (0, 150, 255),     # Sky Blue
        "colon": (0, 255, 230),       # Bright Ice Cyan
        "seconds": (0, 70, 200),      # Deep Cobalt
    },
    "aurora": {
        "hours": (120, 255, 200),     # Luminous Boreal Mint
        "minutes": (185, 130, 255),   # Soft Arctic Orchid
        "colon": (210, 245, 255),     # Pale Starlight
        "seconds": (40, 210, 190),    # Polar Teal
    },
    "mono": {
        "hours": (255, 255, 255),     # Pure White
        "minutes": (180, 180, 180),   # Slightly dimmer white than hours
        "colon": (255, 255, 255),
        "seconds": (150, 150, 150),
    },
}

ROTATION_THEMES = ["cyberpunk", "matrix", "warm_fire", "ice", "aurora", "mono"]


def get_theme_colors(theme_name):
    """Retrieve color palette for given theme with fallback."""
    palette = THEMES.get(theme_name, THEMES["cyberpunk"])
    return (
        palette["hours"],
        palette["minutes"],
        palette["colon"],
        palette["seconds"],
    )


# =============================================================================
# Precomputed Lookup Tables (Zero Per-Pixel Float / Trig / Pow in Hot Loops)
# =============================================================================
SCALE_LUT_B = bytearray(min(255, int(i * BRIGHTNESS + 0.5)) for i in range(256))
BG_SCALE_LUT_B = bytearray(min(255, int(i * BRIGHTNESS * BG_ANIM_STRENGTH + 0.5)) for i in range(256))

# 256-entry signed Q8 sine table (-256..+256); cosine is SIN_LUT_Q8[(a + 64) & 255]
SIN_LUT_Q8 = array("i", [int(round(math.sin(i * 2.0 * math.pi / 256.0) * 256.0)) for i in range(256)])

# Precomputed falloff LUTs (0..255) for Matrix tails and Cyberpunk metallic sweep
TAIL_LUT_B = bytearray(min(255, int(((1.0 - (i / 63.0)) ** 1.3) * 255.0 + 0.5)) for i in range(64))
GLINT_LUT_B = bytearray(min(255, int(((1.0 - (i / 63.0)) ** 1.6) * 255.0 + 0.5)) for i in range(64))

# Precomputed 64-entry Boreal Aurora curtain color ramp (deep arctic sky -> emerald -> teal -> violet)
def _build_aurora_palette():
    stops = (
        (0.00, (  4,  10,  28)),  # Deep Arctic Night
        (0.22, ( 10,  95,  85)),  # Polar Teal
        (0.45, ( 20, 235, 130)),  # Luminous Emerald Curtain
        (0.66, ( 55, 220, 215)),  # Shimmering Aqua-Cyan
        (0.84, (145,  85, 240)),  # Boreal Violet
        (1.00, (195,  55, 185)),  # Upper Magenta-Rose Fringe
    )
    pr = bytearray(64)
    pg = bytearray(64)
    pb = bytearray(64)
    for i in range(64):
        u = i / 63.0
        for s_idx in range(len(stops) - 1):
            t0, c0 = stops[s_idx]
            t1, c1 = stops[s_idx + 1]
            if u <= t1 or s_idx == len(stops) - 2:
                f = 0.0 if t1 <= t0 else (u - t0) / (t1 - t0)
                if f < 0.0:
                    f = 0.0
                elif f > 1.0:
                    f = 1.0
                pr[i] = int(c0[0] + (c1[0] - c0[0]) * f + 0.5)
                pg[i] = int(c0[1] + (c1[1] - c0[1]) * f + 0.5)
                pb[i] = int(c0[2] + (c1[2] - c0[2]) * f + 0.5)
                break
    return pr, pg, pb


AURORA_PAL_R, AURORA_PAL_G, AURORA_PAL_B = _build_aurora_palette()

# Precomputed 32-entry warm_fire modulation LUT builder (eliminates per-pixel pow/sin)
def _build_fire_color_lut(base_color):
    r0, g0, b0 = base_color
    lut = []
    for i in range(32):
        factor = 0.82 + (0.33 * i / 31.0)
        if factor >= 1.0:
            boost = factor - 1.0
            r = min(255, int(r0 * factor))
            g = min(255, int(g0 * (1.0 + boost * 1.5)))
            b = min(255, int(b0 + boost * 35.0))
        else:
            r = max(0, int(r0 * (factor ** 0.7)))
            g = max(0, int(g0 * (factor ** 1.35)))
            b = max(0, int(b0 * (factor ** 2.0)))
        lut.append((r, g, b))
    return tuple(lut)


FIRE_HOURS_LUT = _build_fire_color_lut(THEMES["warm_fire"]["hours"])
FIRE_MINS_LUT = _build_fire_color_lut(THEMES["warm_fire"]["minutes"])
FIRE_COLON_LUT = _build_fire_color_lut(THEMES["warm_fire"]["colon"])

# =============================================================================
# Typography & Resolution-Aware Layout Geometry
# =============================================================================
# Compact 4x5 font (top row to bottom row) for 11x16 panels (proportional '1' width=3)
FONT_4x5 = {
    '0': (
        ".##.",
        "#..#",
        "#..#",
        "#..#",
        ".##.",
    ),
    '1': (
        ".#.",
        "##.",
        ".#.",
        ".#.",
        "###",
    ),
    '2': (
        "###.",
        "...#",
        ".##.",
        "#...",
        "####",
    ),
    '3': (
        "###.",
        "...#",
        ".##.",
        "...#",
        "###.",
    ),
    '4': (
        "#..#",
        "#..#",
        "####",
        "...#",
        "...#",
    ),
    '5': (
        "####",
        "#...",
        "###.",
        "...#",
        "###.",
    ),
    '6': (
        ".##.",
        "#...",
        "####",
        "#..#",
        ".##.",
    ),
    '7': (
        "####",
        "...#",
        "..#.",
        ".#..",
        ".#..",
    ),
    '8': (
        ".##.",
        "#..#",
        ".##.",
        "#..#",
        ".##.",
    ),
    '9': (
        ".##.",
        "#..#",
        "####",
        "...#",
        ".##.",
    ),
    ' ': (
        "....",
        "....",
        "....",
        "....",
        "....",
    ),
}

# Crisp 7x10 chamfered font (top row to bottom row) for 21x31 / 21x32 panels
# Uses a proportional 5-wide '1' so 10/11/12/15/21 stay tightly grouped with clean kerning.
FONT_7x10 = {
    '0': (
        ".#####.",
        "#######",
        "##...##",
        "##...##",
        "##...##",
        "##...##",
        "##...##",
        "##...##",
        "#######",
        ".#####.",
    ),
    '1': (
        "..##.",
        ".###.",
        "####.",
        "..##.",
        "..##.",
        "..##.",
        "..##.",
        "..##.",
        "#####",
        "#####",
    ),
    '2': (
        ".#####.",
        "#######",
        "##...##",
        ".....##",
        "..####.",
        ".####..",
        "##.....",
        "##.....",
        "#######",
        "#######",
    ),
    '3': (
        ".#####.",
        "#######",
        ".....##",
        ".....##",
        "..####.",
        "..####.",
        ".....##",
        ".....##",
        "#######",
        ".#####.",
    ),
    '4': (
        "##...##",
        "##...##",
        "##...##",
        "##...##",
        "#######",
        "#######",
        ".....##",
        ".....##",
        ".....##",
        ".....##",
    ),
    '5': (
        "#######",
        "#######",
        "##.....",
        "##.....",
        "######.",
        ".######",
        ".....##",
        ".....##",
        "#######",
        ".#####.",
    ),
    '6': (
        ".#####.",
        "#######",
        "##.....",
        "##.....",
        "######.",
        "#######",
        "##...##",
        "##...##",
        "#######",
        ".#####.",
    ),
    '7': (
        "#######",
        "#######",
        ".....##",
        "....##.",
        "...##..",
        "...##..",
        "..##...",
        "..##...",
        "..##...",
        "..##...",
    ),
    '8': (
        ".#####.",
        "#######",
        "##...##",
        "##...##",
        ".#####.",
        ".#####.",
        "##...##",
        "##...##",
        "#######",
        ".#####.",
    ),
    '9': (
        ".#####.",
        "#######",
        "##...##",
        "##...##",
        "#######",
        ".######",
        ".....##",
        ".....##",
        "#######",
        ".#####.",
    ),
    ' ': (
        ".......",
        ".......",
        ".......",
        ".......",
        ".......",
        ".......",
        ".......",
        ".......",
        ".......",
        ".......",
    ),
}

ACTIVE_FONT = FONT_7x10 if IS_HIGH_RES else FONT_4x5


def _compile_font(font_map):
    """Precompile glyphs into (width, ((dx, dy), ...)) for fast sparse rendering."""
    compiled = {}
    for ch, rows in font_map.items():
        w = len(rows[0])
        pts = []
        for r_idx, row_str in enumerate(rows):
            for c_idx, px in enumerate(row_str):
                if px == '#':
                    pts.append((c_idx, r_idx))
        compiled[ch] = (w, tuple(pts))
    return compiled


COMPILED_FONT = _compile_font(ACTIVE_FONT)

# Layout geometry computed for active panel resolution:
# Typographic hierarchy on 21x31 / 21x32:
#   inter-digit gap (2px) < vertical hour/min gap (3px) < top/bottom margins (4px)
#   Single-pixel colon dots sit cleanly on the exact center row (y=15 on 21x31, y=16 on 21x32).
if IS_HIGH_RES:
    DIGIT_W = 7
    DIGIT_H = 10
    DIGIT_GAP = 2
    COLON_Y = NUM_ROWS // 2                # 15 on 21x31, 16 on 21x32
    HOUR_TOP_Y = COLON_Y + 1 + DIGIT_H     # 26 on 21x31 (rows 17..26), 27 on 21x32 (rows 18..27)
    MIN_TOP_Y = COLON_Y - 2                # 13 on 21x31 (rows 4..13), 14 on 21x32 (rows 5..14)
    DIGIT_TWO_X1 = (NUM_COLS - (DIGIT_W * 2 + DIGIT_GAP)) // 2   # 2 on 21 cols (cols 2..8)
    DIGIT_TWO_X2 = DIGIT_TWO_X1 + DIGIT_W + DIGIT_GAP            # 11 on 21 cols (cols 11..17)
    DIGIT_ONE_X = (NUM_COLS - DIGIT_W) // 2                      # 7 on 21 cols (cols 7..13)
    COLON_MID_X = NUM_COLS // 2                                  # 10 on 21 cols
    COLON_LEFT_PX = (COLON_MID_X - 2, COLON_Y)                   # Single pixel (8, 15/16)
    COLON_RIGHT_PX = (COLON_MID_X + 2, COLON_Y)                  # Single pixel (12, 15/16)
    COLON_CENTER_PX = (COLON_MID_X, COLON_Y)                     # Single pixel (10, 15/16)
    PM_DOT_COORDS = ((NUM_COLS - 1, HOUR_TOP_Y),)                # Subtle single pixel
else:
    DIGIT_W = 4
    DIGIT_H = 5
    DIGIT_GAP = 1
    COLON_Y = 8
    HOUR_TOP_Y = 14
    MIN_TOP_Y = 6
    DIGIT_TWO_X1 = 1
    DIGIT_TWO_X2 = 6
    DIGIT_ONE_X = 3
    COLON_MID_X = NUM_COLS // 2                                  # 5 on 11 cols
    COLON_LEFT_PX = (COLON_MID_X - 1, COLON_Y)                   # Single pixel (4, 8)
    COLON_RIGHT_PX = (COLON_MID_X + 1, COLON_Y)                  # Single pixel (6, 8)
    COLON_CENTER_PX = (COLON_MID_X, COLON_Y)                     # Single pixel (5, 8)
    PM_DOT_COORDS = ((NUM_COLS - 1, HOUR_TOP_Y),)

COLON_DOTS = (COLON_LEFT_PX, COLON_RIGHT_PX)


def compute_row_layout(chars):
    """
    Return tuple of (char, start_x) pairs for a 1- or 2-digit row.
    When DIGIT_KERNING is enabled, narrow digits (e.g. '1') use their true visual
    width so pairs like 12, 11, 15, and 21 stay tightly grouped and centered.
    """
    if len(chars) == 1:
        ch = chars[0]
        if DIGIT_KERNING:
            w = COMPILED_FONT[ch][0]
            return ((ch, (NUM_COLS - w) // 2),)
        w = COMPILED_FONT[ch][0]
        return ((ch, DIGIT_ONE_X + (DIGIT_W - w) // 2),)

    c1, c2 = chars[0], chars[1]
    w1 = COMPILED_FONT[c1][0]
    w2 = COMPILED_FONT[c2][0]
    if DIGIT_KERNING:
        total_w = w1 + DIGIT_GAP + w2
        x1 = (NUM_COLS - total_w) // 2
        return ((c1, x1), (c2, x1 + w1 + DIGIT_GAP))
    # Fixed tabular cells with internal centering for narrow glyphs
    return (
        (c1, DIGIT_TWO_X1 + (DIGIT_W - w1) // 2),
        (c2, DIGIT_TWO_X2 + (DIGIT_W - w2) // 2),
    )


def get_pixel_index(x, y):
    """Fast lookup: x in 0..NUM_COLS-1 (left->right), y in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[y * NUM_COLS + x]


# =============================================================================
# Dual Runtime: MicroPython Hardware vs Desktop ANSI Terminal Simulator
# =============================================================================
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
        if now - self.last_render_time < 0.020:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: DIGITAL CLOCK (%s: %dx%d) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS)
        ]
        if self.status_line:
            lines.append("Status: %s\033[K\n" % self.status_line)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\033[K\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")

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
            row_str.append("|\033[K\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K\n")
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
def _flush_clock_py(params, bufs):
    num_px = params[0]
    r_off = params[1]
    g_off = params[2]
    b_off = params[3]
    fg_r = bufs[0]
    fg_g = bufs[1]
    fg_b = bufs[2]
    bg_r = bufs[3]
    bg_g = bufs[4]
    bg_b = bufs[5]
    fg_lut = bufs[6]
    bg_lut = bufs[7]
    idx_b = bufs[8]
    nb = bufs[9]

    px = 0
    while px < num_px:
        fr = fg_r[px]
        fg = fg_g[px]
        fb = fg_b[px]
        bo = idx_b[px]
        if fr | fg | fb:
            nb[bo + r_off] = fg_lut[fr]
            nb[bo + g_off] = fg_lut[fg]
            nb[bo + b_off] = fg_lut[fb]
            fg_r[px] = 0
            fg_g[px] = 0
            fg_b[px] = 0
            bg_r[px] = 0
            bg_g[px] = 0
            bg_b[px] = 0
        else:
            br = bg_r[px]
            bg = bg_g[px]
            bb = bg_b[px]
            if br | bg | bb:
                nb[bo + r_off] = bg_lut[br]
                nb[bo + g_off] = bg_lut[bg]
                nb[bo + b_off] = bg_lut[bb]
                bg_r[px] = 0
                bg_g[px] = 0
                bg_b[px] = 0
            else:
                nb[bo + r_off] = 0
                nb[bo + g_off] = 0
                nb[bo + b_off] = 0
        px += 1


def _render_aurora_py(params, bufs):
    num_cols = params[0]
    num_rows = params[1]
    t1 = params[2]
    t2 = params[3]
    t3 = params[4]
    x_step1 = params[5]
    x_step2 = params[6]
    y_step = params[7]
    sin_lut = bufs[0]
    pal_r = bufs[1]
    pal_g = bufs[2]
    pal_b = bufs[3]
    bg_r = bufs[4]
    bg_g = bufs[5]
    bg_b = bufs[6]

    x = 0
    while x < num_cols:
        s1 = sin_lut[(x * x_step1 + t1) & 255]
        s2 = sin_lut[(x * x_step2 - t2) & 255]
        curtain = ((s1 * 5 + s2 * 3) >> 3) + 256  # 0..512
        band_center = 128 + ((s1 - s2) >> 3)     # vertical ribbon sway (64..192)
        hue_base = (x * 5 + t3 + (s2 >> 4)) & 255

        y = 1
        while y < num_rows:
            y_pos = y * y_step  # 0..255 across panel height
            dy = y_pos - band_center
            if dy < 0:
                dy = 0 - dy
            v_env = 255 - ((dy * 19) >> 3)
            if v_env > 0:
                shimmer = sin_lut[(y_pos + t2 + (s1 >> 3)) & 255]
                inten = (curtain * v_env) >> 9
                inten = (inten * (215 + (shimmer >> 3))) >> 8
                if inten > 255:
                    inten = 255
                if inten > 10:
                    ci = ((hue_base + (y_pos >> 2)) & 255) >> 2
                    px = y * num_cols + x
                    bg_r[px] = (pal_r[ci] * inten) >> 8
                    bg_g[px] = (pal_g[ci] * inten) >> 8
                    bg_b[px] = (pal_b[ci] * inten) >> 8
            y += 1
        x += 1


def _cyberpunk_glint_py(params, bufs):
    num_cols = params[0]
    num_rows = params[1]
    u_beam_q8 = params[2]
    bw_q8 = params[3]
    inv_bw_q8 = params[4]
    seed = params[5]
    fg_r = bufs[0]
    fg_g = bufs[1]
    fg_b = bufs[2]
    glint_lut = bufs[3]

    top_ref = num_rows - 2
    y = 1
    while y < num_rows:
        row_off = y * num_cols
        y_term = (top_ref - y) * 102  # 0.40 * 256 = 102.4
        x = 0
        while x < num_cols:
            px = row_off + x
            r0 = fg_r[px]
            g0 = fg_g[px]
            b0 = fg_b[px]
            if r0 | g0 | b0:
                u_q8 = (x << 8) + y_term
                dist = u_q8 - u_beam_q8
                if dist < 0:
                    dist = 0 - dist
                if dist < bw_q8:
                    li = (dist * inv_bw_q8) >> 16
                    if li > 63:
                        li = 63
                    gl = glint_lut[li]
                    # Deterministic fast shimmer hash (no random() calls per pixel)
                    h = ((px * 73 + seed * 37) ^ (px >> 2)) & 255
                    if h < 115:
                        gl = (gl * (282 + (h & 63))) >> 8
                    blend = (gl * 345) >> 8  # * 1.35
                    if blend > 255:
                        blend = 255
                    inv_b = 255 - ((blend * 204) >> 8)
                    nr = ((r0 * inv_b) >> 8) + blend
                    ng = ((g0 * inv_b) >> 8) + blend
                    nb = ((b0 * inv_b) >> 8) + blend
                    fg_r[px] = 255 if nr > 255 else nr
                    fg_g[px] = 255 if ng > 255 else ng
                    fg_b[px] = 255 if nb > 255 else nb
            x += 1
        y += 1


def _build_kernels():
    """Compile viper (or native) Xtensa machine-code kernels on MicroPython with self-test."""
    if not IS_MICROPYTHON:
        return _flush_clock_py, _render_aurora_py, _cyberpunk_glint_py, "python"

    try:
        import micropython

        @micropython.viper
        def _flush_viper(params_o, bufs):
            par = ptr32(params_o)
            num_px = int(par[0])
            r_off = int(par[1])
            g_off = int(par[2])
            b_off = int(par[3])
            fg_r = ptr8(bufs[0])
            fg_g = ptr8(bufs[1])
            fg_b = ptr8(bufs[2])
            bg_r = ptr8(bufs[3])
            bg_g = ptr8(bufs[4])
            bg_b = ptr8(bufs[5])
            fg_lut = ptr8(bufs[6])
            bg_lut = ptr8(bufs[7])
            idx_b = ptr16(bufs[8])
            nb = ptr8(bufs[9])

            px = 0
            while px < num_px:
                fr = int(fg_r[px])
                fg = int(fg_g[px])
                fb = int(fg_b[px])
                bo = int(idx_b[px])
                if (fr | fg | fb) != 0:
                    nb[bo + r_off] = int(fg_lut[fr])
                    nb[bo + g_off] = int(fg_lut[fg])
                    nb[bo + b_off] = int(fg_lut[fb])
                    fg_r[px] = 0
                    fg_g[px] = 0
                    fg_b[px] = 0
                    bg_r[px] = 0
                    bg_g[px] = 0
                    bg_b[px] = 0
                else:
                    br = int(bg_r[px])
                    bg = int(bg_g[px])
                    bb = int(bg_b[px])
                    if (br | bg | bb) != 0:
                        nb[bo + r_off] = int(bg_lut[br])
                        nb[bo + g_off] = int(bg_lut[bg])
                        nb[bo + b_off] = int(bg_lut[bb])
                        bg_r[px] = 0
                        bg_g[px] = 0
                        bg_b[px] = 0
                    else:
                        nb[bo + r_off] = 0
                        nb[bo + g_off] = 0
                        nb[bo + b_off] = 0
                px += 1

        @micropython.viper
        def _aurora_viper(params_o, bufs):
            par = ptr32(params_o)
            num_cols = int(par[0])
            num_rows = int(par[1])
            t1 = int(par[2])
            t2 = int(par[3])
            t3 = int(par[4])
            x_step1 = int(par[5])
            x_step2 = int(par[6])
            y_step = int(par[7])
            sin_lut = ptr32(bufs[0])
            pal_r = ptr8(bufs[1])
            pal_g = ptr8(bufs[2])
            pal_b = ptr8(bufs[3])
            bg_r = ptr8(bufs[4])
            bg_g = ptr8(bufs[5])
            bg_b = ptr8(bufs[6])

            x = 0
            while x < num_cols:
                s1 = int(sin_lut[(x * x_step1 + t1) & 255])
                s2 = int(sin_lut[(x * x_step2 - t2) & 255])
                curtain = ((s1 * 5 + s2 * 3) >> 3) + 256
                band_center = 128 + ((s1 - s2) >> 3)
                hue_base = (x * 5 + t3 + (s2 >> 4)) & 255

                y = 1
                while y < num_rows:
                    y_pos = y * y_step
                    dy = y_pos - band_center
                    if dy < 0:
                        dy = 0 - dy
                    v_env = 255 - ((dy * 19) >> 3)
                    if v_env > 0:
                        shimmer = int(sin_lut[(y_pos + t2 + (s1 >> 3)) & 255])
                        inten = (curtain * v_env) >> 9
                        inten = (inten * (215 + (shimmer >> 3))) >> 8
                        if inten > 255:
                            inten = 255
                        if inten > 10:
                            ci = ((hue_base + (y_pos >> 2)) & 255) >> 2
                            px = y * num_cols + x
                            bg_r[px] = (int(pal_r[ci]) * inten) >> 8
                            bg_g[px] = (int(pal_g[ci]) * inten) >> 8
                            bg_b[px] = (int(pal_b[ci]) * inten) >> 8
                    y += 1
                x += 1

        @micropython.viper
        def _glint_viper(params_o, bufs):
            par = ptr32(params_o)
            num_cols = int(par[0])
            num_rows = int(par[1])
            u_beam_q8 = int(par[2])
            bw_q8 = int(par[3])
            inv_bw_q8 = int(par[4])
            seed = int(par[5])
            fg_r = ptr8(bufs[0])
            fg_g = ptr8(bufs[1])
            fg_b = ptr8(bufs[2])
            glint_lut = ptr8(bufs[3])

            top_ref = num_rows - 2
            y = 1
            while y < num_rows:
                row_off = y * num_cols
                y_term = (top_ref - y) * 102
                x = 0
                while x < num_cols:
                    px = row_off + x
                    r0 = int(fg_r[px])
                    g0 = int(fg_g[px])
                    b0 = int(fg_b[px])
                    if (r0 | g0 | b0) != 0:
                        u_q8 = (x << 8) + y_term
                        dist = u_q8 - u_beam_q8
                        if dist < 0:
                            dist = 0 - dist
                        if dist < bw_q8:
                            li = (dist * inv_bw_q8) >> 16
                            if li > 63:
                                li = 63
                            gl = int(glint_lut[li])
                            h = ((px * 73 + seed * 37) ^ (px >> 2)) & 255
                            if h < 115:
                                gl = (gl * (282 + (h & 63))) >> 8
                            blend = (gl * 345) >> 8
                            if blend > 255:
                                blend = 255
                            inv_b = 255 - ((blend * 204) >> 8)
                            nr = ((r0 * inv_b) >> 8) + blend
                            ng = ((g0 * inv_b) >> 8) + blend
                            nb = ((b0 * inv_b) >> 8) + blend
                            fg_r[px] = 255 if nr > 255 else nr
                            fg_g[px] = 255 if ng > 255 else ng
                            fg_b[px] = 255 if nb > 255 else nb
                    x += 1
                y += 1

        # 2-pixel self-test to confirm viper executes cleanly on this firmware
        _tb = bytearray(2)
        _tidx = array("H", [0, 3])
        _tnb = bytearray(6)
        _tp1 = array("i", [2, 1, 0, 2])
        _flush_viper(_tp1, (_tb, _tb, _tb, _tb, _tb, _tb, SCALE_LUT_B, BG_SCALE_LUT_B, _tidx, _tnb))
        _tp2 = array("i", [1, 2, 0, 0, 0, 12, 18, 128])
        _aurora_viper(_tp2, (SIN_LUT_Q8, AURORA_PAL_R, AURORA_PAL_G, AURORA_PAL_B, _tb, _tb, _tb))
        _tp3 = array("i", [1, 2, 0, 256, 16128, 1])
        _glint_viper(_tp3, (_tb, _tb, _tb, GLINT_LUT_B))
        return _flush_viper, _aurora_viper, _glint_viper, "viper"
    except Exception:
        pass

    try:
        import micropython
        return (
            micropython.native(_flush_clock_py),
            micropython.native(_render_aurora_py),
            micropython.native(_cyberpunk_glint_py),
            "native",
        )
    except Exception:
        return _flush_clock_py, _render_aurora_py, _cyberpunk_glint_py, "python"


_FLUSH_CLOCK, _RENDER_AURORA, _CYBERPUNK_GLINT, KERNEL_BACKEND = _build_kernels()


# =============================================================================
# Flat Framebuffers & Fast Drawing Helpers
# =============================================================================
fg_r = bytearray(NUM_PIXELS)
fg_g = bytearray(NUM_PIXELS)
fg_b = bytearray(NUM_PIXELS)
bg_r = bytearray(NUM_PIXELS)
bg_g = bytearray(NUM_PIXELS)
bg_b = bytearray(NUM_PIXELS)


def clear_strip():
    """Turn off all LEDs (including sacrificial LEDs) directly in NP_BUF."""
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


def set_fg_px(x, y, r, g, b):
    if 0 <= x < NUM_COLS and 0 <= y < NUM_ROWS:
        px = y * NUM_COLS + x
        fg_r[px] = r
        fg_g[px] = g
        fg_b[px] = b


def add_bg_rgb(x, y, r, g, b):
    """Additively accumulate RGB (0..255) into background layer, skipping row 0 (seconds bar)."""
    if 0 <= x < NUM_COLS and 1 <= y < NUM_ROWS:
        px = y * NUM_COLS + x
        nr = bg_r[px] + r
        ng = bg_g[px] + g
        nb = bg_b[px] + b
        bg_r[px] = 255 if nr > 255 else nr
        bg_g[px] = 255 if ng > 255 else ng
        bg_b[px] = 255 if nb > 255 else nb


def draw_digit_fast(char, start_x, top_y, color, fire_lut=None, fire_t_q8=0, fire_global_off=0):
    """
    Draw a precompiled glyph into flat fg_r/g/b buffers.
    When fire_lut is supplied, uses Q8 SIN_LUT_Q8 + 32-entry LUT (zero sin/pow).
    """
    _, pts = COMPILED_FONT.get(char, COMPILED_FONT[' '])
    ncols = NUM_COLS
    nrows = NUM_ROWS
    fr = fg_r
    fg = fg_g
    fb = fg_b

    if fire_lut is None:
        cr, cg, cb = color
        for dx, dy in pts:
            x = start_x + dx
            y = top_y - dy
            if 0 <= x < ncols and 0 <= y < nrows:
                px = y * ncols + x
                fr[px] = cr
                fg[px] = cg
                fb[px] = cb
    else:
        sin_lut = SIN_LUT_Q8
        f_phase = FIRE_PHASE_U8
        f_freq = FIRE_FREQ_U8
        for dx, dy in pts:
            x = start_x + dx
            y = top_y - dy
            if 0 <= x < ncols and 0 <= y < nrows:
                px = y * ncols + x
                p = f_phase[px]
                f = f_freq[px]
                a1 = ((fire_t_q8 * f) >> 8) + p
                a2 = (((fire_t_q8 * f * 7) >> 10) + (p << 1))
                w = (sin_lut[a1 & 255] * 3 + sin_lut[a2 & 255] * 2) >> 8  # -5..+5
                li = 17 + fire_global_off + w
                if li < 0:
                    li = 0
                elif li > 31:
                    li = 31
                c = fire_lut[li]
                fr[px] = c[0]
                fg[px] = c[1]
                fb[px] = c[2]


# =============================================================================
# WiFi NTP Sync (MicroPython Only)
# =============================================================================
def sync_ntp_time():
    """
    Attempt WiFi NTP time sync if credentials are configured.
    Displays a scanning animation on the top row while connecting.
    If connection fails, leaves a red dot in the upper-right corner.
    """
    if not IS_MICROPYTHON or not WIFI_SSID:
        return True

    top_row = NUM_ROWS - 1
    upper_right_x = NUM_COLS - 1
    trail_span = 4 if IS_HIGH_RES else 2
    step_delay_ms = 30 if IS_HIGH_RES else 45

    try:
        import network
        import ntptime

        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        if not wlan.isconnected():
            print("Connecting to WiFi: %s..." % WIFI_SSID)
            wlan.connect(WIFI_SSID, WIFI_PASS)

            scan_pos = 0
            scan_dir = 1
            max_steps = 260 if IS_HIGH_RES else 180
            step = 0
            nb = NP_BUF
            idx_b = IDX_BUF_U16
            sl = SCALE_LUT_B

            while not wlan.isconnected() and step < max_steps:
                for i in range(len(nb)):
                    nb[i] = 0

                # Draw scanning beam across top row
                row_off = top_row * NUM_COLS
                for x in range(NUM_COLS):
                    dist = abs(x - scan_pos)
                    if dist == 0:
                        r, g, b = 80, 240, 255
                    elif dist <= trail_span:
                        fade = 1.0 - (dist / float(trail_span + 1))
                        fade2 = fade * fade
                        r = int(20 * fade2)
                        g = int(160 * fade2)
                        b = int(235 * fade2)
                    else:
                        continue

                    bo = idx_b[row_off + x]
                    nb[bo + R_OFF] = sl[r]
                    nb[bo + G_OFF] = sl[g]
                    nb[bo + B_OFF] = sl[b]

                np.write()
                time.sleep_ms(step_delay_ms)

                scan_pos += scan_dir
                if scan_pos >= NUM_COLS - 1:
                    scan_pos = NUM_COLS - 1
                    scan_dir = -1
                elif scan_pos <= 0:
                    scan_pos = 0
                    scan_dir = 1

                step += 1

        if wlan.isconnected():
            print("WiFi connected! Fetching NTP time...")
            row_off = top_row * NUM_COLS
            g_ok = SCALE_LUT_B[220]
            for x in range(NUM_COLS):
                bo = IDX_BUF_U16[row_off + x]
                NP_BUF[bo + R_OFF] = 0
                NP_BUF[bo + G_OFF] = g_ok
                NP_BUF[bo + B_OFF] = 0
            np.write()
            time.sleep_ms(250)
            clear_strip()

            try:
                ntptime.settime()
                print("NTP time synchronized successfully.")
            except Exception as ntp_err:
                print("NTP settime error (%s); using RTC." % ntp_err)
            return True
        else:
            print("WiFi connection timed out; using system RTC time.")
            clear_strip()
            bo = IDX_BUF_U16[top_row * NUM_COLS + upper_right_x]
            NP_BUF[bo + R_OFF] = SCALE_LUT_B[255]
            np.write()
            return False

    except Exception as e:
        print("WiFi/NTP error (%s); using system RTC time." % e)
        clear_strip()
        bo = IDX_BUF_U16[top_row * NUM_COLS + upper_right_x]
        NP_BUF[bo + R_OFF] = SCALE_LUT_B[255]
        np.write()
        return False


# =============================================================================
# Dynamic Theme Animation Systems (Fast Fixed-Point / Flat Buffer)
# =============================================================================
# 1. Matrix Digital Rain (Background Streams)
NUM_MATRIX_DROPS = 9 if IS_HIGH_RES else 4
matrix_drops = [
    [
        random.randint(0, NUM_COLS - 1),          # 0: col
        random.uniform(2.0, NUM_ROWS + 4.0 * Y_SCALE),  # 1: head_y
        random.uniform(0.10, 0.20) * Y_SCALE,     # 2: speed (scaled for ~45 FPS)
        random.uniform(4.5, 7.0) * Y_SCALE,       # 3: length
    ]
    for _ in range(NUM_MATRIX_DROPS)
]


def reset_matrix_drop(d, at_top=True):
    d[0] = random.randint(0, NUM_COLS - 1)
    d[1] = (NUM_ROWS + random.uniform(0.5, 4.0 * Y_SCALE)) if at_top else random.uniform(2.0, NUM_ROWS + 2.0 * Y_SCALE)
    d[2] = random.uniform(0.10, 0.20) * Y_SCALE
    d[3] = random.uniform(4.5, 7.0) * Y_SCALE


def init_matrix_drops():
    for d in matrix_drops:
        reset_matrix_drop(d, at_top=False)


# 2. Ice Snow (Background Drifting Snowflakes)
NUM_SNOWFLAKES = 20 if IS_HIGH_RES else 8
snowflakes = [
    [
        float(random.randint(0, NUM_COLS - 1)),   # 0: base_col
        random.uniform(1.0, NUM_ROWS + 2.0 * Y_SCALE),  # 1: y
        random.uniform(0.08, 0.16) * Y_SCALE,     # 2: speed (scaled for ~45 FPS)
        random.randint(0, 255),                   # 3: sway phase (0..255)
        random.randint(155, 255),                 # 4: bright (0..255)
    ]
    for _ in range(NUM_SNOWFLAKES)
]


def reset_snowflake(s, at_top=True):
    s[0] = float(random.randint(0, NUM_COLS - 1))
    s[1] = (NUM_ROWS + random.uniform(0.2, 3.0 * Y_SCALE)) if at_top else random.uniform(1.0, NUM_ROWS)
    s[2] = random.uniform(0.08, 0.16) * Y_SCALE
    s[3] = random.randint(0, 255)
    s[4] = random.randint(155, 255)


def init_snowflakes():
    for s in snowflakes:
        reset_snowflake(s, at_top=False)


# 3. Warm Fire Embers & Precomputed Per-Pixel Flicker Parameters
NUM_FIRE_EMBERS = 6 if IS_HIGH_RES else 2
fire_embers = [
    [
        random.randint(1, NUM_COLS - 2),  # 0: x
        -1.0,                             # 1: y
        0.10 * Y_SCALE,                   # 2: speed
        0,                                # 3: life
        24,                               # 4: max_life
    ]
    for _ in range(NUM_FIRE_EMBERS)
]

FIRE_PHASE_U8 = bytearray(random.randint(0, 255) for _ in range(NUM_PIXELS))
FIRE_FREQ_U8 = bytearray(random.randint(10, 24) for _ in range(NUM_PIXELS))


# 4. Boreal Aurora Background Stars (Subtle Twinkling Arctic Sky)
NUM_AURORA_STARS = 10 if IS_HIGH_RES else 4
aurora_stars = [
    (
        random.randint(0, NUM_COLS - 1),
        random.randint(max(1, NUM_ROWS // 2), NUM_ROWS - 1),
        random.randint(0, 255),
        random.randint(1, 3),
    )
    for _ in range(NUM_AURORA_STARS)
]


# =============================================================================
# Single-Pixel Colon Renderer (Supports Subtle Modes & No Colon)
# =============================================================================
def draw_colon(colon_color, frame_ms, sub_sec_ms, fire_lut=None, fire_t_q8=0, fire_global_off=0):
    """
    Render the single-pixel colon according to COLON_STYLE and COLON_BRIGHTNESS.
    Supports:
      "none" / "off" / None, "dim", "soft_pulse", "whisper", "pendulum",
      "heartbeat", "pulse", "blink".
    """
    style = COLON_STYLE
    if not style or style in ("none", "off"):
        return

    cb_mul = COLON_BRIGHTNESS
    if cb_mul <= 0.0:
        return

    cr0, cg0, cb0 = colon_color
    sin_lut = SIN_LUT_Q8

    def _put_dot(coord, intensity):
        eff = intensity * cb_mul
        if eff <= 0.01:
            return
        if eff > 1.0:
            eff = 1.0
        cx, cy = coord
        if fire_lut is not None:
            px = cy * NUM_COLS + cx
            p = FIRE_PHASE_U8[px]
            f = FIRE_FREQ_U8[px]
            w = (sin_lut[(((fire_t_q8 * f) >> 8) + p) & 255] * 3) >> 8
            li = 17 + fire_global_off + w
            if li < 0:
                li = 0
            elif li > 31:
                li = 31
            fc = fire_lut[li]
            set_fg_px(cx, cy, int(fc[0] * eff), int(fc[1] * eff), int(fc[2] * eff))
        else:
            set_fg_px(cx, cy, int(cr0 * eff), int(cg0 * eff), int(cb0 * eff))

    if style == "dim":
        # Ultra-calm steady low-glow single pixels (zero motion)
        _put_dot(COLON_LEFT_PX, 0.28)
        _put_dot(COLON_RIGHT_PX, 0.28)
        return

    if style == "soft_pulse":
        # Gentle 2-second breath between 12% and 45% (never flashes off or glaring)
        idx = ((frame_ms % 2000) * 256) // 2000
        # 0.5 * (1 - cos(theta)) via SIN_LUT_Q8[(idx + 64) & 255]
        wave = (256 - sin_lut[(idx + 64) & 255]) / 512.0
        inten = 0.12 + 0.33 * wave
        _put_dot(COLON_LEFT_PX, inten)
        _put_dot(COLON_RIGHT_PX, inten)
        return

    if style == "whisper":
        # Minimalist single centered pixel gently breathing (10%..42%)
        idx = ((frame_ms % 2400) * 256) // 2400
        wave = (256 - sin_lut[(idx + 64) & 255]) / 512.0
        _put_dot(COLON_CENTER_PX, 0.10 + 0.32 * wave)
        return

    if style == "pendulum":
        # Quiet alternating cross-fade between left & right single pixels (8%..44%)
        idx = ((frame_ms % 2000) * 256) // 2000
        w_l = (256 + sin_lut[idx & 255]) / 512.0
        w_r = 1.0 - w_l
        _put_dot(COLON_LEFT_PX, 0.08 + 0.36 * w_l)
        _put_dot(COLON_RIGHT_PX, 0.08 + 0.36 * w_r)
        return

    if style == "heartbeat":
        # Subtle low-intensity double-pulse every 2 seconds (floor 6%, peak 46%)
        t = (frame_ms % 2000) / 2000.0
        if t < 0.12:
            u = t / 0.12
            beat = math.sin(u * math.pi)
        elif 0.18 <= t < 0.30:
            u = (t - 0.18) / 0.12
            beat = 0.65 * math.sin(u * math.pi)
        else:
            beat = 0.0
        inten = 0.06 + 0.40 * beat
        _put_dot(COLON_LEFT_PX, inten)
        _put_dot(COLON_RIGHT_PX, inten)
        return

    if style == "pulse":
        # Classic 1-second smooth breathing glow
        idx = (sub_sec_ms * 256) // 1000
        raw = (256 - sin_lut[(idx + 64) & 255]) / 512.0
        inten = max(0.04, raw * math.sqrt(raw))
        _put_dot(COLON_LEFT_PX, inten)
        _put_dot(COLON_RIGHT_PX, inten)
        return

    # "blink": classic 1s on/off
    if sub_sec_ms < 500:
        _put_dot(COLON_LEFT_PX, 1.0)
        _put_dot(COLON_RIGHT_PX, 1.0)


# =============================================================================
# Main Clock Loop
# =============================================================================
def main():
    print(
        "Starting Digital Clock (%s: %dx%d visible, %d LEDs, kernel=%s) on GP%d..."
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, KERNEL_BACKEND, PIN_NUM)
    )
    print(
        "Brightness: %.1f%%, Theme: %s, Colon: %s, Font: %dx%d (kerning=%s)"
        % (BRIGHTNESS * 100.0, CURRENT_THEME, COLON_STYLE, DIGIT_W, DIGIT_H, DIGIT_KERNING)
    )
    print("Press Ctrl+C to stop.")

    clear_strip()

    # 1. Manual hardware RTC calibration if configured
    if MANUAL_TIME is not None and IS_MICROPYTHON:
        try:
            h, m = MANUAL_TIME
            machine.RTC().datetime((2026, 10, 2, 4, h, m, 0, 0))
            print(">> Hardware RTC calibrated to %02d:%02d:00" % (h, m))
        except Exception as e:
            print(">> RTC manual set error: %s" % e)

    # 2. Attempt WiFi NTP synchronization with scanning animation
    wifi_ok = sync_ntp_time()
    wifi_failed = bool(WIFI_SSID) and not wifi_ok

    # 3. Resolve initial theme
    chosen_theme = CURRENT_THEME
    if chosen_theme == "random":
        devices.seed_rng()
        chosen_theme = random.choice(ROTATION_THEMES)
        print(">> Random theme selected: '%s'" % chosen_theme)
    elif chosen_theme == "rotating":
        t_now = time.localtime()
        theme_idx = (t_now[4] // max(1, THEME_ROTATE_MINUTES)) % len(ROTATION_THEMES)
        chosen_theme = ROTATION_THEMES[theme_idx]
        print(">> Rotating theme active (cycles every %dm) - Current: '%s'" % (THEME_ROTATE_MINUTES, chosen_theme))
    else:
        print(">> Theme: '%s'" % chosen_theme)

    hours_color, mins_color, colon_color, sec_color = get_theme_colors(chosen_theme)
    prev_theme = chosen_theme

    # Cyberpunk sparkle sweep state (fixed-point Q8)
    cyberpunk_sparkle_active = False
    cyberpunk_sparkle_progress = 0.0
    cyberpunk_next_sparkle_ms = time.ticks_add(time.ticks_ms(), random.randint(2000, 3500))
    sparkle_u_max = (NUM_COLS - 1) + (NUM_ROWS - 2) * 0.40
    sparkle_beam_w = 1.7 * X_SCALE
    sparkle_bw_q8 = int(sparkle_beam_w * 256.0 + 0.5)
    sparkle_inv_bw_q8 = int((63.0 / sparkle_beam_w) * 256.0 + 0.5)

    if chosen_theme == "matrix":
        init_matrix_drops()
    elif chosen_theme == "ice":
        init_snowflakes()

    # Reusable parameter/buffer tuples for zero-allocation viper/native calls
    flush_params = array("i", [NUM_PIXELS, R_OFF, G_OFF, B_OFF])
    flush_bufs = (
        fg_r, fg_g, fg_b,
        bg_r, bg_g, bg_b,
        SCALE_LUT_B, BG_SCALE_LUT_B,
        IDX_BUF_U16, NP_BUF,
    )

    aurora_x_step1 = 11 if IS_HIGH_RES else 21
    aurora_x_step2 = 17 if IS_HIGH_RES else 31
    aurora_y_step = max(1, 255 // max(1, NUM_ROWS - 1))
    aurora_params = array("i", [NUM_COLS, NUM_ROWS, 0, 0, 0, aurora_x_step1, aurora_x_step2, aurora_y_step])
    aurora_bufs = (SIN_LUT_Q8, AURORA_PAL_R, AURORA_PAL_G, AURORA_PAL_B, bg_r, bg_g, bg_b)

    glint_params = array("i", [NUM_COLS, NUM_ROWS, 0, sparkle_bw_q8, sparkle_inv_bw_q8, 0])
    glint_bufs = (fg_r, fg_g, fg_b, GLINT_LUT_B)

    flush_fn = _FLUSH_CLOCK
    aurora_fn = _RENDER_AURORA
    glint_fn = _CYBERPUNK_GLINT
    sin_lut = SIN_LUT_Q8
    tail_lut = TAIL_LUT_B

    last_logged_min = -1
    glint_seed = 0

    try:
        while True:
            frame_start = time.ticks_ms()

            # 1. Read current time from RTC / local OS clock
            dst_active = False
            if IS_MICROPYTHON and WIFI_SSID:
                utc_sec = time.time()
                t = time.localtime(utc_sec)
                std_t = time.localtime(utc_sec + TIMEZONE_OFFSET_HOURS * 3600)
                dst_active = bool(USE_US_DST and is_us_dst(std_t))
                raw_hour = std_t[3] + (1 if dst_active else 0)
                minute = std_t[4]
                second = std_t[5]
            else:
                t = time.localtime()
                raw_hour = t[3]
                minute = t[4]
                second = t[5]
            sub_sec_ms = frame_start % 1000

            # Apply user manual hour / minute offsets
            total_sec = raw_hour * 3600 + minute * 60 + second + (HOUR_OFFSET * 3600) + (MINUTE_OFFSET * 60)
            total_sec %= 86400

            cal_hour = total_sec // 3600
            cal_min = (total_sec % 3600) // 60
            cal_sec = total_sec % 60
            is_pm = cal_hour >= 12

            # Format hour & minute strings
            if USE_12_HOUR:
                disp_hour = cal_hour % 12
                if disp_hour == 0:
                    disp_hour = 12
                hour_chars = (str(disp_hour),) if disp_hour < 10 else (str(disp_hour // 10), str(disp_hour % 10))
                hour_tens = " " if disp_hour < 10 else hour_chars[0]
                hour_ones = hour_chars[-1]
            else:
                disp_hour = cal_hour
                hour_tens = str(disp_hour // 10)
                hour_ones = str(disp_hour % 10)
                hour_chars = (hour_tens, hour_ones)

            min_tens = str(cal_min // 10)
            min_ones = str(cal_min % 10)
            min_chars = (min_tens, min_ones)
            ampm_str = "PM" if is_pm else "AM"

            # Handle minute rollover: log status and rotate theme if enabled
            if last_logged_min != cal_min:
                last_logged_min = cal_min

                if CURRENT_THEME == "rotating":
                    total_min = cal_hour * 60 + cal_min
                    theme_idx = (total_min // max(1, THEME_ROTATE_MINUTES)) % len(ROTATION_THEMES)
                    next_theme = ROTATION_THEMES[theme_idx]
                    if next_theme != chosen_theme:
                        chosen_theme = next_theme
                        hours_color, mins_color, colon_color, sec_color = get_theme_colors(chosen_theme)
                        if IS_MICROPYTHON:
                            print(">> Theme rotated to: '%s'" % chosen_theme)

                if IS_MICROPYTHON:
                    eff_tz = TIMEZONE_OFFSET_HOURS + (1 if dst_active else 0)
                    tz_tag = "UTC%+d%s" % (eff_tz, " DST" if dst_active else "")
                    print(
                        "[Clock] Display: %s%s:%s%s %s (%s, %s) | RTC UTC: %02d:%02d:%02d"
                        % (hour_tens, hour_ones, min_tens, min_ones, ampm_str, chosen_theme, tz_tag, t[3], t[4], t[5])
                    )

            # Re-arm mode-specific animations on theme transitions
            if chosen_theme != prev_theme:
                prev_theme = chosen_theme
                if chosen_theme == "cyberpunk":
                    cyberpunk_sparkle_active = False
                    cyberpunk_sparkle_progress = 0.0
                    cyberpunk_next_sparkle_ms = time.ticks_add(frame_start, random.randint(2000, 3500))
                elif chosen_theme == "matrix":
                    init_matrix_drops()
                elif chosen_theme == "ice":
                    init_snowflakes()

            animations_active = bool(ENABLE_ANIMATIONS and ANIMATION)

            # 2. Background theme animations (flat bg_r/g/b, cleared automatically by flush kernel)
            if animations_active:
                if chosen_theme == "matrix":
                    for d in matrix_drops:
                        d[1] -= d[2]
                        if d[1] + d[3] < 1.0:
                            reset_matrix_drop(d, at_top=True)

                        col = d[0]
                        head = d[1]
                        length = d[3]
                        inv_len = 63.0 / length
                        min_y = int(head - length) - 1
                        if min_y < 1:
                            min_y = 1
                        max_y = int(head) + 2
                        if max_y >= NUM_ROWS:
                            max_y = NUM_ROWS - 1

                        for y in range(min_y, max_y + 1):
                            dist = head - y
                            if dist < 0.0:
                                ad = -dist
                                if ad < 1.0:
                                    hv = int((1.0 - ad) * 128.0)
                                    add_bg_rgb(col, y, hv >> 3, hv, hv >> 2)
                            elif dist < length:
                                ti = int(dist * inv_len)
                                if ti > 63:
                                    ti = 63
                                tv = tail_lut[ti]
                                if dist < 1.0:
                                    tv += int((1.0 - dist) * 128.0)
                                    if tv > 255:
                                        tv = 255
                                add_bg_rgb(col, y, (tv * 26) >> 8, tv, (tv * 52) >> 8)

                elif chosen_theme == "ice":
                    for s in snowflakes:
                        s[1] -= s[2]
                        s[3] = (s[3] + 2) & 255
                        if s[1] < 0.0:
                            reset_snowflake(s, at_top=True)

                        fy = s[1]
                        y0 = int(fy)
                        ay = fy - y0
                        b = s[4]
                        # Gentle horizontal drift using Q8 sine table
                        cx = int(s[0] + (sin_lut[s[3]] * 0.0018) + 0.5)
                        if cx < 0:
                            cx = 0
                        elif cx >= NUM_COLS:
                            cx = NUM_COLS - 1

                        v0 = int(b * (1.0 - ay))
                        v1 = int(b * ay)
                        if v0 > 0:
                            add_bg_rgb(cx, y0, (v0 * 204) >> 8, (v0 * 230) >> 8, v0)
                        if v1 > 0:
                            add_bg_rgb(cx, y0 + 1, (v1 * 204) >> 8, (v1 * 230) >> 8, v1)

                elif chosen_theme == "warm_fire":
                    for e in fire_embers:
                        if e[3] <= 0:
                            if random.random() < 0.05:
                                e[0] = random.randint(1, NUM_COLS - 2)
                                e[1] = random.uniform(1.0, 2.5 * Y_SCALE)
                                e[2] = random.uniform(0.07, 0.14) * Y_SCALE
                                life = random.randint(20, 38)
                                e[3] = life
                                e[4] = life
                        else:
                            e[1] += e[2]
                            e[3] -= 1
                            y = int(e[1])
                            if 1 <= y < NUM_ROWS - 1:
                                si = (e[3] * 127) // e[4]
                                fade = sin_lut[si & 255]  # 0..256
                                if fade > 0:
                                    # Pre-boosted so after BG_ANIM_STRENGTH it matches subtle warm embers
                                    r_emb = (fade * 255) >> 8
                                    g_emb = (fade * 80) >> 8
                                    add_bg_rgb(e[0], y, r_emb, g_emb, 0)

                elif chosen_theme == "aurora":
                    # Viper/native Boreal Aurora curtains rippling slowly across the sky
                    aurora_params[2] = (frame_start // 55) & 255
                    aurora_params[3] = (frame_start // 78) & 255
                    aurora_params[4] = (frame_start // 120) & 255
                    aurora_fn(aurora_params, aurora_bufs)

                    # Overlay subtle twinkling arctic stars in darker sky troughs
                    t_star = frame_start // 32
                    for sx, sy, sphase, sspd in aurora_stars:
                        tw = (sin_lut[(t_star * sspd + sphase) & 255] + 256) >> 1  # 0..256
                        if tw > 160:
                            sv = (tw - 160) * 2
                            if sv > 220:
                                sv = 220
                            add_bg_rgb(sx, sy, (sv * 210) >> 8, (sv * 235) >> 8, sv)

            # Prepare fast fixed-point fire flicker state if warm_fire is active
            fire_t_q8 = 0
            fire_global_off = 0
            fire_h_lut = None
            fire_m_lut = None
            fire_c_lut = None
            if animations_active and chosen_theme == "warm_fire":
                # ~2500 ticks/s -> (fire_t_q8 * f) >> 8 advances 98..234 steps/s (0.38..0.92 Hz)
                fire_t_q8 = ((frame_start & 65535) * 5) >> 1
                t_a = (frame_start // 9) & 255
                w1 = sin_lut[t_a]
                w2 = sin_lut[((t_a * 9) >> 2) & 255]
                w3 = sin_lut[((t_a * 9) >> 1) & 255]
                wave = (w1 * 5 + w2 * 3 + w3 * 2) >> 10  # -2..+2
                fire_global_off = wave
                fire_h_lut = FIRE_HOURS_LUT
                fire_m_lut = FIRE_MINS_LUT
                fire_c_lut = FIRE_COLON_LUT

            # 3. Draw Hours on top line (with optical kerning)
            for ch, sx in compute_row_layout(hour_chars):
                draw_digit_fast(ch, sx, HOUR_TOP_Y, hours_color, fire_h_lut, fire_t_q8, fire_global_off)

            # 4. Draw Minutes on bottom line (with optical kerning)
            for ch, sx in compute_row_layout(min_chars):
                draw_digit_fast(ch, sx, MIN_TOP_Y, mins_color, fire_m_lut, fire_t_q8, fire_global_off)

            # 5. Draw Single-Pixel Colon (supports subtle options & "none")
            draw_colon(colon_color, frame_start, sub_sec_ms, fire_c_lut, fire_t_q8, fire_global_off)

            # 6. PM indicator on right edge (12-hour mode, subtle single pixel)
            if USE_12_HOUR and SHOW_PM_DOT and is_pm:
                pm_r = int(colon_color[0] * PM_DOT_BRIGHTNESS)
                pm_g = int(colon_color[1] * PM_DOT_BRIGHTNESS)
                pm_b = int(colon_color[2] * PM_DOT_BRIGHTNESS)
                for px, py in PM_DOT_COORDS:
                    set_fg_px(px, py, pm_r, pm_g, pm_b)

            # 7. Red dot in upper-right corner if WiFi failed
            if wifi_failed:
                set_fg_px(NUM_COLS - 1, NUM_ROWS - 1, 255, 0, 0)

            # 8. Optional 60-second progress indicator on bottom row (y = 0)
            sec_style = SECONDS_BAR_STYLE if SHOW_SECONDS_BAR else "none"
            if sec_style and sec_style not in ("none", "off"):
                sec_pos = ((cal_sec + sub_sec_ms / 1000.0) / 60.0) * NUM_COLS
                active_sec_col = int(sec_pos)
                if active_sec_col >= NUM_COLS:
                    active_sec_col = NUM_COLS - 1
                sr, sg, sb = sec_color

                if sec_style == "dot":
                    # Single subtle moving pixel along bottom row (no filled trail)
                    set_fg_px(active_sec_col, 0, int(sr * 0.55), int(sg * 0.55), int(sb * 0.55))
                else:
                    # "sweep" (standard) or "dim" (ultra-subtle progress bar)
                    head_mul = 0.38 if sec_style == "dim" else 1.0
                    trail_mul = 0.08 if sec_style == "dim" else 0.15
                    hr, hg, hb = int(sr * head_mul), int(sg * head_mul), int(sb * head_mul)
                    tr, tg, tb = int(sr * trail_mul), int(sg * trail_mul), int(sb * trail_mul)
                    for c in range(NUM_COLS):
                        if c == active_sec_col:
                            set_fg_px(c, 0, hr, hg, hb)
                        elif c < active_sec_col:
                            set_fg_px(c, 0, tr, tg, tb)
                        elif IS_HIGH_RES and c == active_sec_col + 1:
                            frac_lead = (sec_pos - active_sec_col) * (0.14 if sec_style == "dim" else 0.25)
                            if frac_lead > 0.03:
                                set_fg_px(c, 0, int(sr * frac_lead), int(sg * frac_lead), int(sb * frac_lead))

            # 9. Cyberpunk Metallic Sparkle Sweep (viper/native fixed-point kernel)
            if animations_active and chosen_theme == "cyberpunk":
                if not cyberpunk_sparkle_active:
                    if time.ticks_diff(frame_start, cyberpunk_next_sparkle_ms) >= 0:
                        cyberpunk_sparkle_active = True
                        cyberpunk_sparkle_progress = 0.0

                if cyberpunk_sparkle_active:
                    cyberpunk_sparkle_progress += 0.018
                    if cyberpunk_sparkle_progress >= 1.0:
                        cyberpunk_sparkle_active = False
                        cyberpunk_next_sparkle_ms = time.ticks_add(frame_start, random.randint(25000, 45000))
                    else:
                        u_beam = -sparkle_beam_w * 1.5 + cyberpunk_sparkle_progress * (sparkle_u_max + sparkle_beam_w * 3.0)
                        glint_seed = (glint_seed + 1) & 255
                        glint_params[2] = int(u_beam * 256.0)
                        glint_params[5] = glint_seed
                        glint_fn(glint_params, glint_bufs)

            # 10. Composite fg over bg directly into NP_BUF + clear buffers in one kernel pass
            flush_fn(flush_params, flush_bufs)

            if not IS_MICROPYTHON and hasattr(np, "set_status"):
                np.set_status(
                    "%s%s:%s%s:%02d %s | Theme: %s | Colon: %s | Kernel: %s"
                    % (hour_tens, hour_ones, min_tens, min_ones, cal_sec, ampm_str, chosen_theme, COLON_STYLE, KERNEL_BACKEND)
                )

            np.write()
            elapsed_ms = time.ticks_diff(time.ticks_ms(), frame_start)
            wait_ms = FRAME_DELAY_MS - elapsed_ms
            if wait_ms > 0:
                time.sleep_ms(wait_ms)

    except KeyboardInterrupt:
        print("\nStopping clock.")
        clear_strip()


if __name__ == "__main__":
    main()
