"""
Lumitron -- Multi-Panel NeoPixel Matrix
demo_tapestry.py: Illuminated Evolving Left-to-Right Scrolling Tapestry

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).
Supports 11x16, 21x31, and 21x32 LED matrices with symmetric double-resolution
loom scaling and sacrificial-row protection.

Visual Effect:
A richly dyed, museum-grade silk and gold-brocade tapestry gliding smoothly from
left to right off the loom. New columns are woven on the left edge (x = 0) and
flow smoothly to the right at quarter-pixel sub-step precision.

Rendering & Motion Pipeline (incorporating panel-measured discoveries from lumitron_parallax.py):
  - Gamma 2.2 LED tone curve with black point + shadow lift (`make_lut`) so deep
    velvet grounds stay genuinely dark and jewel dyes pop instead of washing out.
  - Hue guard (`hue_guard`) at cache time so near-black grounds and shadows hold
    their true hue without per-channel shadow-lift grey/magenta flicker.
  - Polarity-aware quarter-pixel sub-pixel scrolling (`SUBSTEPS = 4`):
      * Dark features on lighter fields mix in sRGB (`BLEND_GAMMA_DARK = 1.0`)
      * Light features on darker fields mix at `BLEND_GAMMA_LIGHT = 1.6`
      * Interior shaded textures mix at `BLEND_GAMMA = 1.25`
    Pre-blended columns are cached once per world column so per-frame rendering is
    just memoryview slice copies plus one pure-Python LUT flush.
  - Raking gallery silk sheen & subtle HDR metallic-thread/jewel glints (`apply_hdr`),
    strictly bounded inside the Automatic Current Limiter (`MAX_CURRENT_MA`), enforced
    before `np.write()`.
  - Pure Python bytecode only (no @micropython.viper or @micropython.native).

16 Historic Weaving Motifs x 12 Jewel-Toned Textile Palettes:
  1. Royal Persian Ogee Medallion       9. Byzantine Imperial Roundels
  2. Japanese Seigaiha Ocean Waves     10. Andean Sacred Chakana Crosses
  3. Celtic Illuminated Braids         11. Persian Tree of Life Mihrab
  4. Moroccan Zellige Star Mosaic      12. Nomadic Kasuri Ikat Flame
  5. Florentine Bargello Flame-Stitch  13. Scandinavian Selburose Star
  6. Anatolian Kilim Medallions        14. Hellenic Meander & Key
  7. Navajo Eye-Dazzler & Terraces     15. Kashmir Paisley Boteh
  8. William Morris Botanical Vine     16. Paracas Feathered Serpent

Desktop Overrides (environment variables):
  LUMITRON_PROFILE=21x31|21x32|11x16
  LUMITRON_TAPESTRY=<motif_id> or <motif_id>:<palette_name_substr>
  LUMITRON_SPEED=<float>   (e.g. 0.6 or 1.5)
  LUMITRON_MAX_MA=<int>    (e.g. 2500)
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

COLS = NUM_COLS
ROWS = NUM_ROWS
CB = ROWS * 3                    # Bytes per column (column-major RGB)
FB_BYTES = COLS * CB

# Proportional loom scaling relative to the 11x16 baseline
X_SCALE = (NUM_COLS - 1) / 10.0  # 1.0 on 11x16, 2.0 on 21x31/21x32
Y_SCALE = (NUM_ROWS - 1) / 15.0  # 1.0 on 11x16, 2.0 on 21x31, 2.067 on 21x32
IS_DOUBLE_RES = (NUM_ROWS >= 24)
PX = 0.52 if IS_DOUBLE_RES else 0.92  # ~1 physical pixel in virtual coordinates

# Precomputed virtual y coordinates in [0.0, 15.0] for exact vertical symmetry
VY_TABLE = tuple(y * 15.0 / float(NUM_ROWS - 1) for y in range(NUM_ROWS))

# Byte offset into np.buf for each column-major frame pixel p = x * ROWS + y
IDX_BUF = array("H", [IDX_FLAT[y * COLS + x] * 3 for x in range(COLS) for y in range(ROWS)])

# =============================================================================
# Tone Curve, Sub-Pixel Smoothing, HDR & Power Budget (Tuned on 21x31 Hardware)
# =============================================================================
BRIGHTNESS = 0.22                # Peak brightness for source white (255) after LED gamma curve
FRAME_DELAY_MS = 40              # ~25 FPS (np.write of 693 LEDs alone is ~21 ms)

# LED tone curve: palettes are authored in sRGB, WS2812 PWM is linear light.
LED_GAMMA = 2.2                  # 2.2 = match screen contrast; eliminates washed-out shadows
BLACK_POINT = 8                  # Source levels <= this are fully off (velvet blacks)
SHADOW_LIFT_MIN = 24             # Channels >= this never round down to 0 (keeps dark detail)
HUE_GUARD_RATIO = 0.6            # Suppresses weak-channel lift in dark pixels (prevents grey/magenta shift)

# Polarity-aware quarter-pixel sub-pixel scrolling (measured with test_subpixel.py)
SUBSTEPS = 4                     # 4 = quarter-pixel steps (auto-steps down on tight MicroPython heaps)
BLEND_GAMMA_DARK = 1.0           # Dark feature over lighter background (preserves contrast, low pulsing)
BLEND_GAMMA_LIGHT = 1.6          # Light feature over darker background (low pulsing, minimal bloom)
BLEND_GAMMA = 1.25               # Interior shaded texture transitions

# Raking gallery light sheen & subtle HDR metallic-thread / jewel glints
ENABLE_SHEEN = True
HDR_PEAK = 155                   # PWM peak for metallic-thread / jewel glints catching the raking light
HDR_BUDGET_MA = 260              # Max extra current HDR glints may add (also capped by ACL headroom)

# Power budget (Molex +5V rail; enforced before np.write())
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
# Loom Motion & Choreography Configuration
# =============================================================================
# Serene physical scroll pace (cols/sec): ~4.2 px/s on 21x31, ~2.1 px/s on 11x16
SCROLL_SPEED = 2.1 * X_SCALE
SCROLL_SWAY = 0.14               # +/- gentle organic loom breathing
SCROLL_SWAY_PERIOD_S = 31.0

if hasattr(os, "environ"):
    try:
        _spd = float(os.environ.get("LUMITRON_SPEED", "1.0"))
        if _spd > 0.0:
            SCROLL_SPEED *= _spd
    except ValueError:
        pass

# Motif selection mode:
#   "deck":   Shuffled non-repeating cycle through all 16 motifs
#   "cycle":  Sequential cycle through all 16 motifs
#   Or lock to a specific motif id (e.g. "seigaiha", "zellige", "persian_medallion")
MOTIF_MODE = "deck"

# Palette selection mode:
#   "curated": Uses each motif's curated rich palettes (shuffled without repeats)
#   "deck":    Shuffled non-repeating cycle through all 12 palettes
#   "cycle":   Sequential cycle through all 12 palettes
#   Or an integer index (0..11)
PALETTE_MODE = "curated"

# Columns per motif chapter and ornamental divider band
CHAPTER_LENGTH_COLS = int(round(32 * X_SCALE))   # ~64 cols on 21x31 (~15 s/chapter)
DIVIDER_LENGTH_COLS = int(round(5 * X_SCALE))    # ~10 cols on 21x31 (~2.4 s divider)

# Selvedge border mode:
#   "auto":     Each motif uses its ideal border ("braided", "beaded", or "full")
#   "selvedge": Always frame with braided/beaded selvedge edges
#   "full":     Always weave edge-to-edge full canvas
BORDER_MODE = "auto"

# Subtle silk weft micro-grain (kept gentle and gated above shadows so darks stay pure)
ENABLE_WEFT_GRAIN = True

# Telemetry print interval on MicroPython (seconds; 0 = off)
REPORT_S = 30.0

# Optional desktop env override: LUMITRON_TAPESTRY="seigaiha" or "seigaiha:kyoto"
FIXED_SPEC = None
if hasattr(os, "environ"):
    FIXED_SPEC = os.environ.get("LUMITRON_TAPESTRY") or None


# =============================================================================
# Dual Runtime: MicroPython Hardware vs Desktop LED-Accurate Terminal Simulator
# =============================================================================
try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


class MockNeoPixel:
    """LED-accurate ANSI truecolor terminal simulator matching WS2812 GRB layout."""
    ORDER = (1, 0, 2, 3)         # Same GRB byte order as WS2812 on MicroPython

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.last_render_time = 0.0
        self.status_1 = ""
        self.status_2 = ""
        self.started = False
        self.disp_lut = None

    def __setitem__(self, index, val):
        o = index * 3
        self.buf[o + 1] = val[0]
        self.buf[o] = val[1]
        self.buf[o + 2] = val[2]

    def set_status(self, line1, line2):
        self.status_1 = line1
        self.status_2 = line2

    def write(self):
        if not self.started:
            sys.stdout.write("\033[?25l\033[2J\033[H")
            self.started = True
        now = time.time()
        if now - self.last_render_time < 0.030:
            return
        self.last_render_time = now

        # Re-encode linear PWM back to sRGB to judge real LED contrast accurately
        dl = self.disp_lut
        if dl is None:
            peak = max(1.0, 255.0 * BRIGHTNESS)
            dl = self.disp_lut = [
                min(255, int(255.0 * (v / peak) ** (1.0 / 2.2) + 0.5))
                for v in range(256)
            ]

        lines = [
            "\033[H\033[1;33m=== LUMITRON: ILLUMINATED TAPESTRY (%s: %dx%d) ===\033[0m\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS),
            "%s\033[K\n" % self.status_1,
            "%s\033[K\n" % self.status_2,
            "       +" + "--" * NUM_COLS + "+\033[K\n",
        ]
        buf = self.buf
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d     |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                bo = IDX_FLAT[row_off + col] * 3
                g, r, b = buf[bo], buf[bo + 1], buf[bo + 2]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("  ")
                else:
                    row_str.append("\033[38;2;%d;%d;%dm██" % (dl[r], dl[g], dl[b]))
            row_str.append("\033[0m|\033[K\n")
            lines.append("".join(row_str))

        lines.append("       +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("\033[1;30m[ <<< NEW WEFT (x=0)  |  GLIDES RIGHT >>> ]  Press Ctrl+C to exit.\033[0m\033[K\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    _pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(_pin, NUM_LEDS)
else:
    _pin = None
    np = MockNeoPixel(None, NUM_LEDS)

NP_BUF = np.buf
R_OFF = np.ORDER[0]
G_OFF = np.ORDER[1]
B_OFF = np.ORDER[2]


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
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


# =============================================================================
# Output Kernel, Tone Curve LUT, Hue Guard & Blend-Space Tables (Pure Bytecode)
# =============================================================================
def make_lut(lut, scale, lift=True):
    """Fill a 256-entry sRGB -> linear PWM LUT in place (gamma 2.2 + black point)."""
    peak = 255.0 * scale
    inv = 1.0 / (255 - BLACK_POINT)
    for v in range(256):
        if v <= BLACK_POINT:
            o = 0
        else:
            o = int(peak * ((v - BLACK_POINT) * inv) ** LED_GAMMA + 0.5)
            if o == 0 and lift and v >= SHADOW_LIFT_MIN:
                o = 1
        lut[v] = 255 if o > 255 else o


def lift_zone_hi(scale):
    """First sRGB level that naturally reaches PWM >= 1 without shadow lift."""
    peak = 255.0 * scale
    inv = 1.0 / (255 - BLACK_POINT)
    for v in range(BLACK_POINT + 1, 256):
        if int(peak * ((v - BLACK_POINT) * inv) ** LED_GAMMA + 0.5) >= 1:
            return v
    return 256


def hue_guard(data, hi):
    """Prevent per-channel shadow lift from lighting weak channels of dark pixels."""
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


_BT = {}


def blend_tables(g):
    """(FWD, INV) 10-bit blend-space tables for gamma g, or (None, None) for g == 1.0."""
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


def _flush_py(fb, lut, idxb, nb, ro, go, bo):
    """Pure Python bytecode flush: column-major sRGB fb -> LUT -> np.buf. Returns PWM sum."""
    total = 0
    s = 0
    if ro == 1 and go == 0 and bo == 2:
        for o in idxb:
            r = lut[fb[s]]
            g = lut[fb[s + 1]]
            b = lut[fb[s + 2]]
            nb[o] = g
            nb[o + 1] = r
            nb[o + 2] = b
            total += r + g + b
            s += 3
    else:
        for o in idxb:
            r = lut[fb[s]]
            g = lut[fb[s + 1]]
            b = lut[fb[s + 2]]
            nb[o + ro] = r
            nb[o + go] = g
            nb[o + bo] = b
            total += r + g + b
            s += 3
    return total


def apply_hdr(hdr_list, headroom_ma, acl, ro, go, bo):
    """Boost tiny metallic/jewel glint pixels in np.buf above the LUT peak within budget."""
    if not hdr_list:
        return 0
    want = 0
    for _, r, g, b in hdr_list:
        want += (r + g + b) * acl
    if want <= 0:
        return 0
    cap = min(HDR_BUDGET_MA, headroom_ma) / MA_PER_LEVEL
    if cap <= 0:
        return 0
    k = acl if want <= cap else acl * (cap / want)
    nb = NP_BUF
    idxb = IDX_BUF
    added = 0
    for p, r, g, b in hdr_list:
        o = idxb[p]
        for off, v in ((ro, r), (go, g), (bo, b)):
            nv = int(v * k)
            if nv > 255:
                nv = 255
            old = nb[o + off]
            if nv > old:
                nb[o + off] = nv
                added += nv - old
    return added


# =============================================================================
# 12 Distinct Jewel-Toned & Natural-Dye Tapestry Palettes
# =============================================================================
# Each palette uses deep velvety grounds (dark after gamma 2.2), high-saturation
# shaded primary/secondary pairs for 3D woven relief, crisp silk highlights,
# burnished metallic brocade threads, and vivid focal jewels.
PALETTES = [
    {
        "id": "persian_silk",
        "name": "Royal Persian Silk",
        "desc": "Midnight lapis, madder crimson, turquoise & burnished gold",
        "ground": (14, 22, 48),
        "ground_hi": (24, 38, 74),
        "primary": (214, 34, 48),
        "primary_dk": (124, 18, 30),
        "secondary": (24, 174, 168),
        "secondary_dk": (16, 98, 108),
        "highlight": (244, 224, 182),
        "gold": (252, 194, 44),
        "jewel": (64, 236, 230),
    },
    {
        "id": "kyoto_gold",
        "name": "Kyoto Nishijin Gold",
        "desc": "Indigo lacquer, vermilion silk, temple pine & imperial gold",
        "ground": (12, 18, 34),
        "ground_hi": (24, 34, 58),
        "primary": (232, 62, 32),
        "primary_dk": (132, 30, 18),
        "secondary": (32, 152, 112),
        "secondary_dk": (18, 86, 68),
        "highlight": (246, 230, 194),
        "gold": (255, 202, 52),
        "jewel": (255, 112, 56),
    },
    {
        "id": "byzantine_velvet",
        "name": "Byzantine Imperial",
        "desc": "Tyrian plum velvet, ruby silk, sapphire & antique gold",
        "ground": (34, 12, 34),
        "ground_hi": (58, 22, 56),
        "primary": (196, 30, 74),
        "primary_dk": (110, 16, 46),
        "secondary": (44, 110, 226),
        "secondary_dk": (24, 58, 134),
        "highlight": (242, 224, 192),
        "gold": (248, 188, 52),
        "jewel": (54, 226, 154),
    },
    {
        "id": "mughal_emerald",
        "name": "Emerald Mughal Garden",
        "desc": "Deep forest emerald, peacock teal, pomegranate ruby & gold",
        "ground": (10, 28, 22),
        "ground_hi": (20, 48, 38),
        "primary": (26, 176, 122),
        "primary_dk": (14, 98, 72),
        "secondary": (218, 42, 72),
        "secondary_dk": (124, 20, 42),
        "highlight": (244, 232, 190),
        "gold": (252, 198, 56),
        "jewel": (255, 76, 118),
    },
    {
        "id": "andean_cochineal",
        "name": "Andean Cochineal & Sun",
        "desc": "Obsidian wool, cochineal magenta, Inca turquoise & marigold",
        "ground": (24, 14, 20),
        "ground_hi": (44, 26, 36),
        "primary": (222, 30, 92),
        "primary_dk": (126, 16, 54),
        "secondary": (28, 184, 182),
        "secondary_dk": (16, 102, 110),
        "highlight": (248, 228, 186),
        "gold": (255, 180, 28),
        "jewel": (255, 220, 68),
    },
    {
        "id": "fez_zellige",
        "name": "Fez Moroccan Zellige",
        "desc": "Cedar midnight, Majorelle cobalt, saffron orange & mint jade",
        "ground": (14, 22, 42),
        "ground_hi": (26, 40, 72),
        "primary": (38, 106, 236),
        "primary_dk": (20, 58, 144),
        "secondary": (238, 134, 26),
        "secondary_dk": (142, 72, 16),
        "highlight": (244, 234, 204),
        "gold": (54, 214, 166),
        "jewel": (255, 192, 48),
    },
    {
        "id": "navajo_canyon",
        "name": "Navajo Canyon Turquoise",
        "desc": "Obsidian mesa, cinnabar clay, desert turquoise & ochre gold",
        "ground": (26, 16, 14),
        "ground_hi": (48, 30, 24),
        "primary": (214, 68, 34),
        "primary_dk": (124, 36, 18),
        "secondary": (32, 182, 174),
        "secondary_dk": (18, 102, 102),
        "highlight": (244, 226, 192),
        "gold": (244, 178, 46),
        "jewel": (72, 236, 224),
    },
    {
        "id": "nordic_fjord",
        "name": "Nordic Fjord & Frost",
        "desc": "Arctic midnight blue, glacier cyan, lingonberry & silver",
        "ground": (10, 20, 38),
        "ground_hi": (20, 38, 66),
        "primary": (44, 164, 222),
        "primary_dk": (22, 90, 138),
        "secondary": (204, 44, 66),
        "secondary_dk": (116, 22, 40),
        "highlight": (188, 224, 246),
        "gold": (152, 204, 240),
        "jewel": (110, 238, 255),
    },
    {
        "id": "celtic_book",
        "name": "Celtic Illuminated Book",
        "desc": "Bog emerald, burnished copper, woad sapphire & manuscript gold",
        "ground": (12, 26, 18),
        "ground_hi": (22, 46, 32),
        "primary": (224, 106, 30),
        "primary_dk": (132, 58, 16),
        "secondary": (46, 114, 206),
        "secondary_dk": (24, 62, 124),
        "highlight": (242, 228, 188),
        "gold": (252, 198, 48),
        "jewel": (66, 222, 142),
    },
    {
        "id": "oaxacan_coral",
        "name": "Oaxacan Obsidian & Coral",
        "desc": "Volcanic obsidian, vivid coral, jade green & molten marigold",
        "ground": (20, 16, 22),
        "ground_hi": (38, 30, 42),
        "primary": (236, 68, 72),
        "primary_dk": (136, 34, 40),
        "secondary": (36, 182, 132),
        "secondary_dk": (18, 102, 76),
        "highlight": (248, 232, 196),
        "gold": (255, 178, 38),
        "jewel": (64, 232, 214),
    },
    {
        "id": "aegean_lapis",
        "name": "Aegean Lapis & Laurel",
        "desc": "Wine-dark sea navy, Aegean cerulean, olive laurel & gold",
        "ground": (12, 20, 44),
        "ground_hi": (22, 38, 74),
        "primary": (44, 134, 226),
        "primary_dk": (22, 72, 136),
        "secondary": (152, 178, 48),
        "secondary_dk": (86, 104, 26),
        "highlight": (246, 232, 198),
        "gold": (248, 186, 48),
        "jewel": (86, 218, 255),
    },
    {
        "id": "autumn_maple",
        "name": "Kyoto Autumn Maple",
        "desc": "Espresso lacquer, scarlet maple, persimmon & gingko gold",
        "ground": (28, 14, 12),
        "ground_hi": (50, 26, 20),
        "primary": (222, 42, 30),
        "primary_dk": (126, 20, 16),
        "secondary": (238, 126, 26),
        "secondary_dk": (138, 66, 14),
        "highlight": (248, 226, 180),
        "gold": (255, 198, 42),
        "jewel": (72, 208, 118),
    },
]

PALETTE_BY_ID = {}
for _pi, _p in enumerate(PALETTES):
    PALETTE_BY_ID[_p["id"]] = _pi

_PAL_KEYS = (
    "ground", "ground_hi", "primary", "primary_dk",
    "secondary", "secondary_dk", "highlight", "gold", "jewel",
)


def lerp_color(c1, c2, t):
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return (
        int(c1[0] + (c2[0] - c1[0]) * t + 0.5),
        int(c1[1] + (c2[1] - c1[1]) * t + 0.5),
        int(c1[2] + (c2[2] - c1[2]) * t + 0.5),
    )


def blend_palette(p1, p2, t):
    if t <= 0.0:
        return p1
    if t >= 1.0:
        return p2
    f = t * t * (3.0 - 2.0 * t)
    out = {
        "id": p1["id"] if f < 0.5 else p2["id"],
        "name": p1["name"] if f < 0.5 else p2["name"],
        "desc": p1["desc"] if f < 0.5 else p2["desc"],
    }
    for k in _PAL_KEYS:
        out[k] = lerp_color(p1[k], p2[k], f)
    return out


# =============================================================================
# Pixel Kind Tags (drive polarity-aware AA and raking silk/HDR sheen)
# =============================================================================
K_GROUND = 0     # Deep woven ground / damask background
K_MOTIF = 1      # Standard dyed wool/silk motif yarn
K_GOLD = 2       # Metallic gold/silver brocade thread (soft silk sheen)
K_JEWEL = 3      # Focal jewel / brocade sparkle (sheen + subtle HDR glint)


def _damask(x, y, pal):
    """Subtle velvety woven damask twill ground (never noisy speckles)."""
    if ((x + y) % 6 == 0) or ((x - y) % 12 == 0):
        return pal["ground_hi"], K_GROUND
    return pal["ground"], K_GROUND


def _scale_rgb(c, f):
    return (
        min(255, max(0, int(c[0] * f + 0.5))),
        min(255, max(0, int(c[1] * f + 0.5))),
        min(255, max(0, int(c[2] * f + 0.5))),
    )


# =============================================================================
# 16 High-Craft Procedural Tapestry Motifs
# =============================================================================
# Every motif receives physical (x, y) and virtual (vx, vy) where vy in [0, 15]
# is vertically symmetric around 7.5 across 16-, 31-, and 32-row panels.
# Returns (rgb_tuple, kind_tag).

def weave_persian_medallion(x, y, vx, vy, pal):
    """Motif 1: Royal Persian Scalloped Ogee Medallion & Floral Spandrels."""
    w = 14.0
    dx = (vx % w) - 7.0
    dy = vy - 7.5
    adx = abs(dx)
    ady = abs(dy)
    r = math.sqrt(dx * dx + dy * dy * 1.08)
    ang = math.atan2(dy, dx)
    scallop = 0.48 * math.cos(8.0 * ang)
    re = r - scallop

    # Horizontal lotus finials extending from medallion tips
    if ady <= 1.05 and 4.6 <= adx <= 6.45:
        if ady <= 0.45 and adx >= 5.55:
            return pal["jewel"], K_JEWEL
        if ady <= 0.55:
            return pal["gold"], K_GOLD
        return pal["primary"], K_MOTIF

    if re <= 1.10:
        return pal["jewel"], K_JEWEL
    if re <= 1.70:
        return pal["gold"], K_GOLD
    if re <= 3.05:
        petal = math.cos(4.0 * ang)
        if petal > 0.25:
            return pal["secondary"], K_MOTIF
        if petal > -0.20:
            return pal["secondary_dk"], K_MOTIF
        return pal["primary_dk"], K_MOTIF
    if re <= 3.60:
        return pal["highlight"], K_MOTIF
    if re <= 4.95:
        # Shaded crimson field with subtle golden rosette buds on diagonals
        if abs(adx - ady) <= 0.55 and 4.0 <= r <= 4.65:
            return pal["gold"], K_GOLD
        return (pal["primary"] if (dx - dy) < 0.8 else pal["primary_dk"]), K_MOTIF
    if re <= 5.55:
        return pal["gold"], K_GOLD

    # Corner spandrel lotus buds near repeat seam
    sdx = abs(((vx + 7.0) % w) - 7.0)
    sdy = abs(ady - 5.1)
    sd = math.sqrt(sdx * sdx + sdy * sdy)
    if sd <= 0.75:
        return pal["gold"], K_GOLD
    if sd <= 1.85:
        return (pal["secondary"] if sdy < 0.7 else pal["secondary_dk"]), K_MOTIF

    return _damask(x, y, pal)


def weave_seigaiha(x, y, vx, vy, pal):
    """Motif 2: Japanese Seigaiha Overlapping Concentric Ocean Wave Fans."""
    # Painter's order: lower rows sit IN FRONT of upper rows, showing full arcs
    w = 10.0
    row_h = 2.65
    R = 5.0
    k_min = int(math.floor((vy - R) / row_h)) - 1
    k_max = int(math.ceil((vy + 1.0) / row_h)) + 1

    for k in range(k_min, k_max + 1):
        cy = k * row_h - 0.8
        if vy < cy - 0.10:
            continue
        shift = 5.0 if (k & 1) else 0.0
        u = ((vx + shift) % w) - 5.0
        dy = vy - cy
        r2 = u * u + dy * dy
        if r2 <= R * R:
            r = math.sqrt(r2)
            # Crisp Japanese brocade wave bands separated by dark velvet lines
            if r >= 4.46:
                if abs(u) <= 1.05 and dy > 3.9:
                    return pal["jewel"], K_JEWEL
                return pal["gold"], K_GOLD
            if r >= 3.85:
                return pal["ground"], K_GROUND
            if r >= 2.95:
                return (pal["primary"] if u < 0.8 else pal["primary_dk"]), K_MOTIF
            if r >= 2.38:
                return pal["ground"], K_GROUND
            if r >= 1.48:
                return (pal["secondary"] if u < 0.8 else pal["secondary_dk"]), K_MOTIF
            if r >= 0.92:
                return pal["ground_hi"], K_GROUND
            return pal["ground"], K_GROUND

    return pal["ground"], K_GROUND


def weave_celtic_cables(x, y, vx, vy, pal):
    """Motif 3: Celtic Illuminated 3-Strand Over-Under Braided Wool Cables."""
    freq = 0.40
    a0 = vx * freq
    a1 = a0 + 2.094395
    a2 = a0 + 4.188790

    # Exact analytical z-order: rising strand (cos > 0) weaves OVER falling strand
    strands = [
        (math.cos(a0), abs(vy - (7.5 + 4.35 * math.sin(a0))), 0),
        (math.cos(a1), abs(vy - (7.5 + 4.35 * math.sin(a1))), 1),
        (math.cos(a2), abs(vy - (7.5 + 4.35 * math.sin(a2))), 2),
    ]
    # Sort front-most (highest z) first
    if strands[1][0] > strands[0][0]:
        strands[0], strands[1] = strands[1], strands[0]
    if strands[2][0] > strands[1][0]:
        strands[1], strands[2] = strands[2], strands[1]
    if strands[1][0] > strands[0][0]:
        strands[0], strands[1] = strands[1], strands[0]

    R = 1.68
    for idx in range(3):
        z, dist, sid = strands[idx]
        if dist <= R:
            # Cast drop-shadow from any higher strand crossing nearby
            in_shadow = False
            for higher in range(idx):
                if strands[higher][1] <= R + 0.95:
                    in_shadow = True
                    break

            if sid == 0:
                body, dk, spine = pal["primary"], pal["primary_dk"], pal["gold"]
            elif sid == 1:
                body, dk, spine = pal["secondary"], pal["secondary_dk"], pal["highlight"]
            else:
                body, dk, spine = pal["highlight"], pal["secondary_dk"], pal["jewel"]

            if in_shadow:
                return _scale_rgb(dk, 0.62), K_MOTIF

            if dist <= 0.44:
                if sid == 2 and z > 0.45:
                    return spine, K_JEWEL
                return spine, K_GOLD
            if dist <= 1.18:
                return body, K_MOTIF
            return dk, K_MOTIF

    # Subtle golden boss dots nestled in open braid pockets
    if abs(vy - 7.5) <= 0.72 and abs(math.sin(a0 * 1.5)) <= 0.24:
        return pal["gold"], K_GOLD
    return _damask(x, y, pal)


def weave_zellige(x, y, vx, vy, pal):
    """Motif 4: Moroccan Zellige 8-Pointed Rub el Hizb Star & Cross Mosaic."""
    px = 9.0
    py = 7.5
    # Test both sub-lattices (even and staggered half-shifted) to find nearest star center
    ix0 = int(math.floor(vx / px + 0.5))
    iy0 = int(math.floor(vy / py + 0.5))
    dx0 = vx - ix0 * px
    dy0 = vy - iy0 * py
    s0 = min(max(abs(dx0), abs(dy0)), (abs(dx0) + abs(dy0)) * 0.707107)

    ix1 = int(math.floor((vx - px * 0.5) / px + 0.5))
    iy1 = int(math.floor((vy - py * 0.5) / py + 0.5))
    dx1 = vx - (ix1 + 0.5) * px
    dy1 = vy - (iy1 + 0.5) * py
    s1 = min(max(abs(dx1), abs(dy1)), (abs(dx1) + abs(dy1)) * 0.707107)

    if s0 <= s1:
        sd, dx, dy, parity = s0, dx0, dy0, 0
    else:
        sd, dx, dy, parity = s1, dx1, dy1, 1

    # 8-pointed Moorish star tile
    if sd <= 0.65:
        return pal["jewel"], K_JEWEL
    if sd <= 1.62:
        lit = (dx - dy) < 0.3
        if parity == 0:
            return (pal["primary"] if lit else pal["primary_dk"]), K_MOTIF
        return (pal["secondary"] if lit else pal["secondary_dk"]), K_MOTIF
    if sd <= 2.02:
        # Crisp strapwork border; star tips gleam gold
        if max(abs(dx), abs(dy)) > 1.92:
            return pal["gold"], K_GOLD
        return pal["highlight"], K_MOTIF
    if sd <= 3.15:
        return pal["ground"], K_GROUND

    # Interlocking ceramic cross tiles between stars (deep glazed relief so stars pop)
    lit = (dx + dy) < 0.0
    if parity == 0:
        return (pal["secondary_dk"] if lit else _scale_rgb(pal["secondary_dk"], 0.58)), K_MOTIF
    return (pal["primary_dk"] if lit else _scale_rgb(pal["primary_dk"], 0.58)), K_MOTIF


def weave_bargello(x, y, vx, vy, pal):
    """Motif 5: Florentine Bargello Flame-Stitch Undulating Chromatic Peaks."""
    # Quantized needlepoint vertical rhythm + ogival flame wave
    p = (vx % 12.0) / 12.0
    tri = 1.0 - 2.0 * abs(p - 0.5)
    # Sharp flame peaks with subtle harmonic undulation
    wave = 3.8 * (tri * tri * (3.0 - 2.0 * tri)) + 1.0 * math.sin(vx * 0.2618)
    # Subtle alternating column stitch step for authentic Bargello texture
    stitch = 0.25 if (x & 1) else -0.25
    band = (vy - wave + stitch) % 9.0

    if band < 1.70:
        return pal["ground"], K_GROUND
    if band < 2.85:
        return pal["primary_dk"], K_MOTIF
    if band < 4.25:
        return pal["primary"], K_MOTIF
    if band < 5.15:
        # Metallic flame crest; peaks catch jewel glint
        if tri > 0.84:
            return pal["jewel"], K_JEWEL
        return pal["gold"], K_GOLD
    if band < 5.95:
        return pal["highlight"], K_MOTIF
    if band < 7.35:
        return pal["secondary"], K_MOTIF
    return pal["secondary_dk"], K_MOTIF


def weave_kilim_diamonds(x, y, vx, vy, pal):
    """Motif 6: Anatolian Kilim Stepped Diamonds & Ram's-Horn Medallions."""
    w = 14.0
    # Gentle step quantization for authentic flat-weave stepped kilim diagonals
    q = 0.5 if IS_DOUBLE_RES else 1.0
    qvx = math.floor(vx / q) * q + q * 0.5
    qvy = math.floor(vy / q) * q + q * 0.5
    dx = (qvx % w) - 7.0
    dy = qvy - 7.5
    adx = abs(dx)
    ady = abs(dy)
    d = ady + 1.15 * adx

    if d <= 1.25:
        return pal["jewel"], K_JEWEL
    if d <= 2.15:
        return pal["gold"], K_GOLD
    if d <= 3.60:
        return (pal["primary"] if (dx - dy) < 0.6 else pal["primary_dk"]), K_MOTIF
    if d <= 4.35:
        return pal["highlight"], K_MOTIF
    if d <= 5.65:
        # Latch-hook notches along outer diamond band
        if abs(adx - 2.6) <= 0.45 and abs(ady - 2.4) <= 0.45:
            return pal["gold"], K_GOLD
        return pal["secondary"], K_MOTIF
    if d <= 6.25:
        return pal["secondary_dk"], K_MOTIF

    # Floating valley mini-diamonds in the four dark corners
    sdx = abs(((qvx + 7.0) % w) - 7.0)
    sdy = abs(ady - 4.7)
    sd = sdx + 1.1 * sdy
    if sd <= 0.85:
        return pal["jewel"], K_JEWEL
    if sd <= 1.75:
        return pal["gold"], K_GOLD

    return _damask(x, y, pal)


def weave_navajo_terraces(x, y, vx, vy, pal):
    """Motif 7: Navajo Cloud-Altar Terraces & Eye-Dazzler Lightning Band."""
    w = 16.0
    x_rel = abs((vx % w) - 8.0)
    step = int(x_rel // 2.0)
    h_bot = 1.6 + step * 1.45
    h_top = 13.4 - step * 1.45

    if vy < h_bot:
        d = h_bot - vy
        if d <= 0.65:
            return pal["highlight"], K_MOTIF
        if d <= 1.35:
            return pal["gold"], K_GOLD
        return (pal["primary"] if d <= 3.0 else pal["primary_dk"]), K_MOTIF
    if vy > h_top:
        d = vy - h_top
        if d <= 0.65:
            return pal["highlight"], K_MOTIF
        if d <= 1.35:
            return pal["gold"], K_GOLD
        return (pal["secondary"] if d <= 3.0 else pal["secondary_dk"]), K_MOTIF

    # Central Eye-Dazzler serrated diamond chain
    cx = abs(((vx + 4.0) % 8.0) - 4.0)
    cy = abs(vy - 7.5)
    cd = cy + 0.95 * cx
    if cd <= 0.90:
        return pal["jewel"], K_JEWEL
    if cd <= 1.55:
        return pal["gold"], K_GOLD
    if cd <= 2.45:
        return pal["primary"], K_MOTIF
    if cd <= 3.05:
        return pal["secondary"], K_MOTIF

    return _damask(x, y, pal)


def weave_botanical_arabesque(x, y, vx, vy, pal):
    """Motif 8: William Morris Botanical Vine, Shaded Leaves & Pomegranates."""
    w = 14.0
    phase = vx * (2.0 * math.pi / w)
    y_stem = 7.5 + 3.25 * math.sin(phase)
    dist_stem = abs(vy - y_stem)

    # Flowing golden-edged vine stem
    if dist_stem <= 0.72:
        if dist_stem <= 0.30:
            return pal["gold"], K_GOLD
        return pal["secondary_dk"], K_MOTIF

    # Alternating upper & lower pomegranate blossoms + lush paired leaves (wrapped modulo w)
    half_w = w * 0.5
    for cx, side in ((3.5, 1.0), (10.5, -1.0)):
        # Pomegranate blossom nestled in the bay opposite the crest
        dx_p = ((vx - (cx + 1.8) + half_w) % w) - half_w
        dy_p = vy - (7.5 - side * 2.75)
        pd = math.sqrt(dx_p * dx_p + dy_p * dy_p)
        if pd <= 0.68:
            return pal["jewel"], K_JEWEL
        if pd <= 1.55:
            return (pal["primary"] if dy_p * side < 0.2 else pal["primary_dk"]), K_MOTIF
        if pd <= 2.02:
            return pal["gold"], K_GOLD

        # Twin shaded curving leaves sweeping from each vine crest
        for lx_off, ly_off, rot_s in ((-0.9, 4.35, 1.0), (2.2, 3.65, -0.85)):
            dx_l = ((vx - (cx + lx_off) + half_w) % w) - half_w
            dy_l = (vy - (7.5 + side * ly_off)) * side
            u = dx_l * 0.84 + dy_l * 0.54 * rot_s
            v = -dx_l * 0.54 * rot_s + dy_l * 0.84
            ld = (u * u) / 4.4 + (v * v) / 1.45
            if ld <= 1.0:
                if abs(v) <= 0.28:
                    return pal["gold"], K_GOLD
                return (pal["secondary"] if v > 0 else pal["secondary_dk"]), K_MOTIF

        # Delicate flowering pearl bud on the outer curl
        dx_t = ((vx - (cx - 2.3) + half_w) % w) - half_w
        dy_t = vy - (7.5 - side * 4.55)
        if dx_t * dx_t + dy_t * dy_t <= 0.72:
            return pal["highlight"], K_MOTIF

    return _damask(x, y, pal)


def weave_byzantine_roundels(x, y, vx, vy, pal):
    """Motif 9: Byzantine Imperial Pearled Roundels & 8-Petal Silk Rosettes."""
    w = 14.0
    dx = (vx % w) - 7.0
    dy = vy - 7.5
    r = math.sqrt(dx * dx + dy * dy)
    ang = math.atan2(dy, dx)

    # Junction clasp jewel linking adjacent roundels at seam
    sdx = ((vx + 7.0) % w) - 7.0
    jr = math.sqrt(sdx * sdx + dy * dy)
    if jr <= 0.95:
        return pal["jewel"], K_JEWEL
    if jr <= 1.65:
        return pal["gold"], K_GOLD

    # Pearled golden outer bezel
    if 4.35 <= r <= 5.55:
        pearl = math.cos(16.0 * ang)
        if pearl > 0.25:
            return pal["highlight"], K_MOTIF
        if pearl > -0.35:
            return pal["gold"], K_GOLD
        return pal["primary_dk"], K_MOTIF

    # Interior shaded 8-petal rosette
    if r < 4.35:
        if r <= 1.05:
            return pal["jewel"], K_JEWEL
        if r <= 1.68:
            return pal["gold"], K_GOLD
        petal = math.cos(4.0 * ang)
        if petal > 0.20:
            return (pal["primary"] if r > 2.6 else pal["highlight"]), K_MOTIF
        if petal > -0.25:
            return pal["secondary"], K_MOTIF
        return pal["secondary_dk"], K_MOTIF

    # Subtle corner trefoil fleurons
    cd = math.sqrt(sdx * sdx + (abs(dy) - 5.1) ** 2)
    if cd <= 0.72:
        return pal["gold"], K_GOLD
    if cd <= 1.65:
        return pal["secondary_dk"], K_MOTIF

    return _damask(x, y, pal)


def weave_chakana_crosses(x, y, vx, vy, pal):
    """Motif 10: Andean Sacred Chakana Stepped Cross & Mountain Borders."""
    w = 14.0
    dx = abs((vx % w) - 7.0)
    dy = abs(vy - 7.5)

    # Sacred central sun-well
    if dx <= 0.95 and dy <= 0.95:
        return pal["jewel"], K_JEWEL
    if dx <= 1.65 and dy <= 1.65:
        return pal["gold"], K_GOLD

    # Three-tier symmetric Andean stepped cross
    in_step1 = (dx <= 1.35 and dy <= 5.05) or (dx <= 5.05 and dy <= 1.35)
    in_step2 = (dx <= 2.65 and dy <= 3.75) or (dx <= 3.75 and dy <= 2.65)
    in_step3 = (dx <= 2.55 and dy <= 2.55)
    if in_step1 or in_step2 or in_step3:
        # Inner core terrace vs crisp outer highlight step
        inner = (
            (dx <= 0.85 and dy <= 4.45) or (dx <= 4.45 and dy <= 0.85)
            or (dx <= 2.05 and dy <= 3.15) or (dx <= 3.15 and dy <= 2.05)
        )
        if not inner:
            return pal["highlight"], K_MOTIF
        if dx <= 2.15 and dy <= 2.15:
            return pal["secondary"], K_MOTIF
        return pal["primary"], K_MOTIF

    # Outer dark-red shadow step
    out_halo = (
        (dx <= 1.85 and dy <= 5.55) or (dx <= 5.55 and dy <= 1.85)
        or (dx <= 3.15 and dy <= 4.25) or (dx <= 4.25 and dy <= 3.15)
    )
    if out_halo:
        return pal["primary_dk"], K_MOTIF

    # Corner stepped Andean peaks
    sdx = abs(((vx + 7.0) % w) - 7.0)
    if sdx + (5.8 - dy) <= 2.15 and dy >= 3.8:
        if sdx <= 0.65 and dy <= 4.55:
            return pal["gold"], K_GOLD
        return pal["secondary_dk"], K_MOTIF

    return _damask(x, y, pal)


def weave_tree_of_life(x, y, vx, vy, pal):
    """Motif 11: Persian Tree of Life Framed inside a Pointed Mihrab Arch."""
    w = 16.0
    dx = abs((vx % w) - 8.0)

    # Pointed ogee mihrab arch framing each tree
    arch_y = 13.75 - 0.165 * dx * dx
    if vy > arch_y + 0.45:
        # Rich velvet-crimson spandrel above the arch with tiny golden vine bead
        if abs(dx - 5.2) <= 0.55 and abs(vy - 12.2) <= 0.55:
            return pal["gold"], K_GOLD
        return (pal["primary_dk"] if (x + y) % 4 else pal["ground_hi"]), K_MOTIF
    if abs(vy - arch_y) <= 0.45 or dx >= 7.30:
        if dx <= 0.75 and vy >= 13.0:
            return pal["jewel"], K_JEWEL
        return pal["gold"], K_GOLD

    # Terraced golden urn pedestal
    if 1.6 <= vy <= 3.3 and dx <= (2.15 - (vy - 1.6) * 0.35):
        if vy >= 2.85:
            return pal["gold"], K_GOLD
        return pal["primary"], K_MOTIF

    # Central tapered trunk
    if 3.2 <= vy <= 11.4 and dx <= 0.62:
        return (pal["gold"] if dx <= 0.25 else pal["primary_dk"]), K_GOLD

    # Three symmetrical tiers of upward-sweeping boughs tipped with jewel blossoms
    for base_y, span in ((4.4, 3.6), (7.1, 4.4), (9.7, 2.8)):
        if 0.6 <= dx <= span + 0.8:
            by = base_y + 0.42 * dx
            if abs(vy - by) <= 0.72 and dx <= span:
                return (pal["secondary"] if vy >= by else pal["secondary_dk"]), K_MOTIF
            # Blossoming fruit / flower at bough tip
            bd = math.sqrt((dx - span) ** 2 + (vy - (base_y + 0.42 * span)) ** 2)
            if bd <= 0.62:
                return pal["jewel"], K_JEWEL
            if bd <= 1.15:
                return pal["primary"], K_MOTIF

    # Crowning cypress blossom at apex
    cd = math.sqrt(dx * dx + (vy - 11.9) ** 2)
    if cd <= 0.68:
        return pal["jewel"], K_JEWEL
    if cd <= 1.25:
        return pal["gold"], K_GOLD

    # Subtle stars inside the midnight mihrab niche
    if abs(dx - 4.6) <= 0.45 and abs(vy - 10.6) <= 0.45:
        return pal["highlight"], K_MOTIF
    return _damask(x, y, pal)


def weave_ikat_waves(x, y, vx, vy, pal):
    """Motif 12: Nomadic Kasuri / Uzbek Ikat Feathered Flame Waves."""
    # Authentic hand-tied warp feathering: deterministic per-row horizontal shift
    feather = 0.52 * math.sin(y * 2.47) + 0.26 * math.cos(y * 5.31)
    fx = vx + feather
    w1 = math.sin(fx * 0.38) * math.cos((vy - 7.5) * 0.42)
    w2 = 0.36 * math.cos(fx * 0.25 - vy * 0.34)
    w3 = 0.24 * math.sin(fx * 0.76)
    t = max(0.0, min(1.0, (w1 + w2 + w3 + 1.10) / 2.25))

    if t < 0.28:
        return pal["ground"], K_GROUND
    if t < 0.44:
        return lerp_color(pal["ground_hi"], pal["primary_dk"], (t - 0.28) / 0.16), K_MOTIF
    if t < 0.62:
        return lerp_color(pal["primary_dk"], pal["primary"], (t - 0.44) / 0.18), K_MOTIF
    if t < 0.78:
        return lerp_color(pal["primary"], pal["secondary"], (t - 0.62) / 0.16), K_MOTIF
    if t < 0.90:
        return lerp_color(pal["secondary"], pal["gold"], (t - 0.78) / 0.12), K_GOLD
    if t < 0.96:
        return lerp_color(pal["gold"], pal["highlight"], (t - 0.90) / 0.06), K_GOLD
    return pal["jewel"], K_JEWEL


def weave_selburose_stars(x, y, vx, vy, pal):
    """Motif 13: Scandinavian Selburose Eight-Point Folk Star Rosette."""
    w = 16.0
    dx = abs((vx % w) - 8.0)
    dy = abs(vy - 7.5)

    # Luminous crystal heart
    if dx + dy <= 1.25:
        return pal["jewel"], K_JEWEL
    if dx + dy <= 1.95:
        return pal["gold"], K_GOLD

    # Clean geometric 8-point Nordic star: cardinal spears + diagonal spears
    card_h = (dx <= 4.75) and (dy <= max(0.0, 1.38 - 0.28 * abs(dx - 2.2)))
    card_v = (dy <= 4.85) and (dx <= max(0.0, 1.38 - 0.28 * abs(dy - 2.2)))
    diag = (abs(dx - dy) <= 1.05) and (dx + dy <= 6.25) and (dx >= 1.1 and dy >= 1.1)

    if card_h or card_v:
        if dy <= 0.34 or dx <= 0.34:
            return pal["highlight"], K_MOTIF
        return (pal["primary"] if (dx + dy) < 3.6 else pal["primary_dk"]), K_MOTIF
    if diag:
        if abs(dx - dy) <= 0.32:
            return pal["highlight"], K_MOTIF
        return pal["secondary"], K_MOTIF

    # Fine outer diamond halo frame
    if abs((dx + dy) - 6.75) <= 0.48:
        return pal["gold"], K_GOLD

    # Repeating Nordic pine mini-stars between medallions
    sdx = abs(((vx + 8.0) % w) - 8.0)
    if sdx + dy <= 1.55:
        if sdx + dy <= 0.65:
            return pal["gold"], K_GOLD
        return pal["primary_dk"], K_MOTIF

    return _damask(x, y, pal)


# Verified unbroken single-stroke 8x5 Greek Key bitmap (ky=0..4, kx=0..7)
# Continuous path: (0,0)-(1,0)-(1,4)-(5,4)-(5,2)-(3,2)-(3,0)-(7,0) -> next (0,0)
_GREEK_KEY_GRID = (
    (1, 1, 0, 1, 1, 1, 1, 1),  # ky = 0
    (0, 1, 0, 1, 0, 0, 0, 0),  # ky = 1
    (0, 1, 0, 1, 1, 1, 0, 0),  # ky = 2
    (0, 1, 0, 0, 0, 1, 0, 0),  # ky = 3
    (0, 1, 1, 1, 1, 1, 0, 0),  # ky = 4
)


def weave_greek_fret(x, y, vx, vy, pal):
    """Motif 14: Classical Hellenic Unbroken Meander Labyrinth with Beveled Ribbon."""
    # Sleek classical top & bottom golden rail with subtle dentil beads
    if vy < 2.25 or vy > 12.75:
        if (x % 4) == 0 and (1.55 <= vy <= 2.25 or 12.75 <= vy <= 13.45):
            return pal["gold"], K_GOLD
        return _damask(x, y, pal)
    if vy < 2.75 or vy > 12.25:
        return pal["gold"], K_GOLD
    if vy < 3.45 or vy > 11.55:
        return pal["ground"], K_GROUND

    # Map vy in [3.45, 11.55] (span 8.1) onto 5 grid cells
    cell = 1.62
    gy_f = (vy - 3.45) / cell
    gx_f = (vx / cell) % 8.0
    ky = int(gy_f)
    if ky < 0:
        ky = 0
    elif ky > 4:
        ky = 4
    kx = int(gx_f) % 8
    fy = gy_f - ky
    fx = gx_f - int(gx_f)

    if _GREEK_KEY_GRID[ky][kx]:
        # 3D beveled key ribbon: crisp golden core, lit top/left, rich primary body
        if 0.32 <= fx <= 0.68 and 0.32 <= fy <= 0.68:
            return pal["gold"], K_GOLD
        if fy > 0.78 or fx < 0.22:
            return pal["highlight"], K_MOTIF
        return (pal["primary"] if fy > 0.28 else pal["primary_dk"]), K_MOTIF

    # Jewel studs nestled inside the open spiral pockets
    if (kx == 3 and ky == 3) or (kx == 6 and ky == 2):
        if 0.25 <= fx <= 0.75 and 0.25 <= fy <= 0.75:
            return pal["jewel"], K_JEWEL
        return pal["secondary_dk"], K_MOTIF

    return _damask(x, y, pal)


def weave_paisley_boteh(x, y, vx, vy, pal):
    """Motif 15: Kashmir Alternating Upright & Inverted Paisley Boteh Shawl."""
    w = 9.0
    cell = int(math.floor(vx / w))
    x_rel = (vx % w) - w * 0.5
    # Alternate upright & inverted teardrops so they interlock gracefully
    ty = (15.0 - vy) if (cell & 1) else vy

    # Main teardrop lobe + sinuous curling hook crest
    lobe_d = math.sqrt((x_rel * 1.12) ** 2 + ((ty - 5.4) * 0.94) ** 2)
    hook_x = 1.85 * math.sin((ty - 5.4) * 0.58)
    hook_dist = abs(x_rel - hook_x) if 5.4 <= ty <= 12.4 else 9.9
    hook_w = 1.52 * (1.0 - 0.54 * max(0.0, (ty - 5.4) / 7.0))

    in_lobe = lobe_d <= 3.15
    in_hook = (5.4 <= ty <= 12.4) and (hook_dist <= hook_w)

    if in_hook and ty >= 11.1:
        return pal["jewel"], K_JEWEL

    if in_lobe or in_hook:
        on_edge = (
            (in_lobe and lobe_d >= 2.60 and not (in_hook and hook_dist <= hook_w - 0.44))
            or (in_hook and hook_dist >= hook_w - 0.44 and not (in_lobe and lobe_d <= 2.58))
        )
        if on_edge:
            return pal["gold"], K_GOLD
        inner_d = math.sqrt((x_rel * 1.22) ** 2 + ((ty - 5.2) * 1.06) ** 2)
        if inner_d <= 0.78:
            return pal["jewel"], K_JEWEL
        if inner_d <= 1.46:
            return pal["secondary"], K_MOTIF
        if inner_d <= 1.86:
            return pal["highlight"], K_MOTIF
        return (pal["primary"] if x_rel < 0.35 else pal["primary_dk"]), K_MOTIF

    # Floating floral bud tucked beside each boteh curve
    bx = x_rel + 3.25
    by = ty - 10.8
    bd = math.sqrt(bx * bx + by * by)
    if bd <= 0.58:
        return pal["gold"], K_GOLD
    if bd <= 1.22:
        return pal["secondary"], K_MOTIF

    return _damask(x, y, pal)


def weave_paracas_serpent(x, y, vx, vy, pal):
    """Motif 16: Ancient Peruvian Paracas Feathered Serpent & Ocean Steps."""
    w = 16.0
    phase = vx * (2.0 * math.pi / w)
    y_wave = 7.5 + 3.65 * math.sin(phase)
    dy = vy - y_wave
    ady = abs(dy)

    # Undulating shaded serpent body with jewel-diamond spine
    if ady <= 1.95:
        if ady <= 0.62:
            # Alternating golden scales and jewel spine diamonds
            u = (vx % 4.0) - 2.0
            if abs(u) + ady <= 0.85:
                return pal["jewel"], K_JEWEL
            return pal["gold"], K_GOLD
        if ady <= 1.42:
            return (pal["primary"] if dy > 0 else pal["primary_dk"]), K_MOTIF
        return pal["highlight"], K_MOTIF

    # Dramatic stepped feathered plumes rising from wave crests & troughs
    cycle = vx % w
    for crest_x, side in ((4.0, 1.0), (12.0, -1.0)):
        px = abs(cycle - crest_x)
        py = (vy - y_wave) * side
        if px <= 2.3 and 1.95 < py <= 3.75:
            if px <= 0.55 or abs(px - 1.5) <= 0.45:
                if py >= 3.15:
                    return pal["gold"], K_GOLD
                return pal["secondary"], K_MOTIF

    # Stepped ocean motifs in the opposing bays
    for bay_x, side in ((4.0, -1.0), (12.0, 1.0)):
        bx = abs(cycle - bay_x)
        by = (vy - (7.5 + side * 4.4)) * side
        if bx + abs(by) <= 1.65:
            if bx + abs(by) <= 0.72:
                return pal["gold"], K_GOLD
            return pal["secondary_dk"], K_MOTIF

    return _damask(x, y, pal)


# =============================================================================
# Full Motif Registry (16 Motifs, each with ideal border & curated palettes)
# =============================================================================
MOTIFS = [
    {
        "id": "persian_medallion",
        "name": "Royal Persian Medallion",
        "desc": "Scalloped Ogee & Lotus Silk",
        "border": "braided",
        "palettes": ("persian_silk", "byzantine_velvet", "mughal_emerald", "autumn_maple"),
        "func": weave_persian_medallion,
    },
    {
        "id": "seigaiha",
        "name": "Seigaiha Ocean Waves",
        "desc": "Japanese Overlapping Wave Fans",
        "border": "full",
        "palettes": ("kyoto_gold", "aegean_lapis", "nordic_fjord", "persian_silk"),
        "func": weave_seigaiha,
    },
    {
        "id": "celtic_cables",
        "name": "Celtic Illuminated Braids",
        "desc": "3D Over-Under Wool Interlace",
        "border": "braided",
        "palettes": ("celtic_book", "mughal_emerald", "autumn_maple", "aegean_lapis"),
        "func": weave_celtic_cables,
    },
    {
        "id": "zellige",
        "name": "Moroccan Zellige Mosaic",
        "desc": "8-Point Moorish Star Tilework",
        "border": "full",
        "palettes": ("fez_zellige", "persian_silk", "mughal_emerald", "aegean_lapis"),
        "func": weave_zellige,
    },
    {
        "id": "bargello",
        "name": "Florentine Bargello Flame",
        "desc": "Undulating Chromatic Flame-Stitch",
        "border": "full",
        "palettes": ("autumn_maple", "andean_cochineal", "fez_zellige", "oaxacan_coral"),
        "func": weave_bargello,
    },
    {
        "id": "kilim",
        "name": "Anatolian Kilim Diamonds",
        "desc": "Stepped Flat-Weave & Latch-Hooks",
        "border": "braided",
        "palettes": ("persian_silk", "navajo_canyon", "andean_cochineal", "oaxacan_coral"),
        "func": weave_kilim_diamonds,
    },
    {
        "id": "navajo",
        "name": "Navajo Eye-Dazzler",
        "desc": "Cloud Terraces & Lightning Weft",
        "border": "beaded",
        "palettes": ("navajo_canyon", "oaxacan_coral", "andean_cochineal", "autumn_maple"),
        "func": weave_navajo_terraces,
    },
    {
        "id": "vine",
        "name": "Botanical Arabesque Vine",
        "desc": "William Morris Pomegranate Jacquard",
        "border": "braided",
        "palettes": ("mughal_emerald", "celtic_book", "autumn_maple", "persian_silk"),
        "func": weave_botanical_arabesque,
    },
    {
        "id": "byzantine",
        "name": "Byzantine Imperial Roundels",
        "desc": "Pearled Brocade & Silk Rosettes",
        "border": "beaded",
        "palettes": ("byzantine_velvet", "persian_silk", "kyoto_gold", "celtic_book"),
        "func": weave_byzantine_roundels,
    },
    {
        "id": "chakana",
        "name": "Andean Sacred Chakana",
        "desc": "Inca Stepped Cross & Sun Well",
        "border": "braided",
        "palettes": ("andean_cochineal", "navajo_canyon", "oaxacan_coral", "fez_zellige"),
        "func": weave_chakana_crosses,
    },
    {
        "id": "tree_of_life",
        "name": "Persian Tree of Life",
        "desc": "Mihrab Arch & Sacred Cypress",
        "border": "beaded",
        "palettes": ("persian_silk", "mughal_emerald", "byzantine_velvet", "kyoto_gold"),
        "func": weave_tree_of_life,
    },
    {
        "id": "ikat",
        "name": "Kasuri Ikat Flame Waves",
        "desc": "Resist-Dye Feathered Silk Bleed",
        "border": "full",
        "palettes": ("fez_zellige", "andean_cochineal", "nordic_fjord", "kyoto_gold"),
        "func": weave_ikat_waves,
    },
    {
        "id": "selburose",
        "name": "Scandinavian Selburose",
        "desc": "Nordic Eight-Point Folk Star",
        "border": "braided",
        "palettes": ("nordic_fjord", "aegean_lapis", "byzantine_velvet", "kyoto_gold"),
        "func": weave_selburose_stars,
    },
    {
        "id": "greek_fret",
        "name": "Hellenic Key & Meander",
        "desc": "Classical Beveled Labyrinth Fret",
        "border": "braided",
        "palettes": ("aegean_lapis", "kyoto_gold", "byzantine_velvet", "celtic_book"),
        "func": weave_greek_fret,
    },
    {
        "id": "paisley",
        "name": "Kashmir Paisley Boteh",
        "desc": "Interlocking Floral Flame Shawl",
        "border": "braided",
        "palettes": ("autumn_maple", "persian_silk", "byzantine_velvet", "oaxacan_coral"),
        "func": weave_paisley_boteh,
    },
    {
        "id": "paracas",
        "name": "Paracas Feathered Serpent",
        "desc": "Peruvian Coastal Wave & Plumes",
        "border": "beaded",
        "palettes": ("oaxacan_coral", "andean_cochineal", "navajo_canyon", "fez_zellige"),
        "func": weave_paracas_serpent,
    },
]


# =============================================================================
# Selvedge Borders & Ornamental Woven Divider Bands
# =============================================================================
def weave_selvedge_edge(x, y, pal, style):
    """
    Crisp, spacious top/bottom tapestry hem:
    - 11x16: 1-row braided/beaded hem (rows 0, 15)
    - 21x31 / 21x32: 1-row hem + 1-row dark velvet guard rail (rows 0-1, top-1..top)
    Returns (rgb, kind) or None if y is inside the central woven field.
    """
    if style == "full":
        return None
    top = NUM_ROWS - 1

    if y == 0 or y == top:
        if style == "beaded":
            m = x % 4
            if m == 0:
                return pal["jewel"], K_JEWEL
            if m == 2:
                return pal["gold"], K_GOLD
            return pal["ground"], K_GROUND
        # "braided" diagonal gold & ivory cord
        m = (x + (0 if y == 0 else 2)) % 4
        if m == 0:
            return pal["gold"], K_GOLD
        if m == 1:
            return pal["highlight"], K_MOTIF
        if m == 2:
            return pal["primary_dk"], K_MOTIF
        return pal["ground"], K_GROUND

    if IS_DOUBLE_RES and (y == 1 or y == top - 1):
        # Clean dark velvet guard channel with subtle micro-bead rhythm
        if style == "braided" and (x % 6 == (0 if y == 1 else 3)):
            return pal["gold"], K_GOLD
        return pal["ground"], K_GROUND

    return None


def weave_divider_column(k, y, vy, pal):
    """
    Ornamental jewel-encrusted weaver's end-band separating chapters.
    Vertically symmetric across 16-, 31-, and 32-row panels.
    """
    n = max(1, DIVIDER_LENGTH_COLS)
    # Normalized position u in [0, 1] across divider width, centered at 0.5
    u = (k + 0.5) / float(n)
    du = abs(u - 0.5) * 2.0  # 0 at center, 1 at outer edges

    if du >= 0.80:
        # Outer dark velvet breathing seam
        return pal["ground"], K_GROUND
    if du >= 0.60:
        # Gleaming gold framing rail
        return pal["gold"], K_GOLD
    if du >= 0.42:
        # Fine highlight & dark-ground bead line
        if (y & 1) == 0:
            return pal["highlight"], K_MOTIF
        return pal["ground"], K_GROUND

    # Central jewel-medallion chain (three vertically symmetric diamonds at vy=3.5, 7.5, 11.5)
    dy_c = abs(vy - 7.5)
    d_gem = min(dy_c, abs(dy_c - 4.0))
    d_dia = d_gem + du * 2.2
    if d_dia <= 0.78:
        return pal["jewel"], K_JEWEL
    if d_dia <= 1.48:
        return pal["gold"], K_GOLD
    if d_dia <= 2.15:
        return pal["primary"], K_MOTIF
    return pal["ground"], K_GROUND


def apply_weft_grain(rgb, kind, x, y):
    """Very subtle deterministic silk weft sheen (gated above shadow floor so darks stay pure)."""
    if kind == K_GROUND:
        return rgb
    mx = rgb[0] if rgb[0] > rgb[1] else rgb[1]
    if rgb[2] > mx:
        mx = rgb[2]
    if mx < 56:
        return rgb
    # Gentle +/- 3.5% horizontal weft rib + slight slub
    rib = 0.025 if (y & 1) == 0 else -0.025
    slub = 0.018 * math.sin(x * 0.77 + y * 1.43)
    f = 1.0 + rib + slub
    return (
        min(255, max(0, int(rgb[0] * f + 0.5))),
        min(255, max(0, int(rgb[1] * f + 0.5))),
        min(255, max(0, int(rgb[2] * f + 0.5))),
    )


# =============================================================================
# Shuffled Non-Repeating Deck (same pattern as lumitron_parallax.ThemeDeck)
# =============================================================================
class ShuffledDeck:
    def __init__(self, items):
        self.items = list(items)
        self.deck = []
        self.last = None

    def next(self):
        if len(self.items) == 1:
            return self.items[0]
        if not self.deck:
            self.deck = list(self.items)
            for i in range(len(self.deck) - 1, 0, -1):
                j = random.randint(0, i)
                self.deck[i], self.deck[j] = self.deck[j], self.deck[i]
            if self.deck[-1] == self.last:
                self.deck[0], self.deck[-1] = self.deck[-1], self.deck[0]
        self.last = self.deck.pop()
        return self.last


# =============================================================================
# Tapestry Loom Engine: Cached Columns + Polarity-Aware Sub-Pixel Blending
# =============================================================================
class TapestryEngine:
    """
    Lazily generates infinite woven world columns, caches polarity-aware
    sub-pixel in-between columns (with hue guard baked once), applies raking
    gallery silk sheen + HDR metallic-thread glints, and bounds heap usage.
    """

    def __init__(self, fixed_spec=None):
        self.fixed_motif = None
        self.fixed_pal = None
        self._parse_fixed(fixed_spec)

        self.motif_deck = ShuffledDeck(range(len(MOTIFS)))
        self.pal_deck = ShuffledDeck(range(len(PALETTES)))

        self.cur_motif = self._pick_next_motif(first=True)
        self.nxt_motif = self._pick_next_motif(first=False)
        self.cur_pal = self._pick_palette_for(self.cur_motif, prev_pal=None)
        self.nxt_pal = self._pick_palette_for(self.nxt_motif, prev_pal=self.cur_pal)

        self.in_divider = False
        self.div_step = 0
        self.chap_count = 0

        self.guard_hi = lift_zone_hi(BRIGHTNESS)

        # Cached columns keyed by integer world column wx:
        #   cols[wx] = (memoryview(rgb_bytes), kind_bytes, meta_packed_bytes_or_None, motif_idx, pal_idx, in_div)
        #   qcols[wx * SUBSTEPS + q] = (memoryview(rgb_bytes), meta_packed_bytes_or_None)
        self.cols = {}
        self.qcols = {}
        self.gen_x = 0
        self.min_col = 0

        # Start offset at COLS + 1 so w - 1 >= 0 for every screen column from frame 0
        self.offset = float(COLS + 1)
        self.icol = COLS + 1
        self.q = 0
        self.t = 0.0
        self.hdr = []

    def _parse_fixed(self, spec):
        if not spec:
            return
        parts = spec.split(":", 1)
        m_q = parts[0].strip().lower()
        p_q = parts[1].strip().lower() if len(parts) > 1 else ""
        if m_q:
            for i, m in enumerate(MOTIFS):
                if m["id"] == m_q or m_q in m["name"].lower():
                    self.fixed_motif = i
                    break
        if p_q:
            for i, p in enumerate(PALETTES):
                if p["id"] == p_q or p_q in p["name"].lower():
                    self.fixed_pal = i
                    break

    def _pick_next_motif(self, first=False):
        if self.fixed_motif is not None:
            return self.fixed_motif
        if MOTIF_MODE == "deck":
            return self.motif_deck.next()
        if MOTIF_MODE == "cycle":
            if first:
                return random.randint(0, len(MOTIFS) - 1)
            return (self.cur_motif + 1) % len(MOTIFS)
        for i, m in enumerate(MOTIFS):
            if m["id"] == MOTIF_MODE:
                return i
        return 0

    def _pick_palette_for(self, motif_idx, prev_pal):
        if self.fixed_pal is not None:
            return self.fixed_pal
        if isinstance(PALETTE_MODE, int):
            return PALETTE_MODE % len(PALETTES)
        if PALETTE_MODE == "curated":
            cands = [PALETTE_BY_ID[pid] for pid in MOTIFS[motif_idx]["palettes"] if pid in PALETTE_BY_ID]
            if prev_pal is not None and len(cands) > 1:
                cands = [c for c in cands if c != prev_pal]
            return random.choice(cands) if cands else self.pal_deck.next()
        if PALETTE_MODE == "cycle":
            if prev_pal is None:
                return random.randint(0, len(PALETTES) - 1)
            return (prev_pal + 1) % len(PALETTES)
        return self.pal_deck.next()

    def _active_border(self, motif_idx):
        if BORDER_MODE == "full":
            return "full"
        if BORDER_MODE == "selvedge":
            b = MOTIFS[motif_idx]["border"]
            return "braided" if b == "full" else b
        return MOTIFS[motif_idx]["border"]

    def _gen(self, wx):
        """Synthesize world column wx once, apply hue guard, and cache."""
        vx = wx / X_SCALE
        m_idx = self.cur_motif
        p_idx = self.cur_pal
        in_div = self.in_divider
        if in_div:
            # Smoothly crossfade palette across the ornamental divider band!
            t_pal = (self.div_step + 0.5) / float(max(1, DIVIDER_LENGTH_COLS))
            pal = blend_palette(PALETTES[self.cur_pal], PALETTES[self.nxt_pal], t_pal)
            div_k = self.div_step
            motif_fn = None
            border_style = "full"
        else:
            pal = PALETTES[p_idx]
            div_k = 0
            motif_fn = MOTIFS[m_idx]["func"]
            border_style = self._active_border(m_idx)

        data = bytearray(CB)
        kinds = bytearray(ROWS)
        meta = bytearray()
        vy_table = VY_TABLE
        grain = ENABLE_WEFT_GRAIN
        off = 0

        for y in range(ROWS):
            vy = vy_table[y]
            if in_div:
                rgb, kind = weave_divider_column(div_k, y, vy, pal)
            else:
                b = weave_selvedge_edge(wx, y, pal, border_style)
                if b is not None:
                    rgb, kind = b
                else:
                    rgb, kind = motif_fn(wx, y, vx, vy, pal)

            if grain:
                rgb = apply_weft_grain(rgb, kind, wx, y)

            data[off] = rgb[0]
            data[off + 1] = rgb[1]
            data[off + 2] = rgb[2]
            kinds[y] = kind
            if kind >= K_GOLD:
                meta.append(off)
                meta.append(255)
                meta.append(255 if kind == K_JEWEL else 0)
            off += 3

        hue_guard(data, self.guard_hi)
        self.cols[wx] = (
            memoryview(data),
            bytes(kinds),
            bytes(meta) if meta else None,
            m_idx,
            p_idx,
            in_div,
        )

        # Advance loom chapter state for the next world column
        if self.in_divider:
            self.div_step += 1
            if self.div_step >= DIVIDER_LENGTH_COLS:
                self.in_divider = False
                self.div_step = 0
                self.chap_count = 0
                self.cur_motif = self.nxt_motif
                self.cur_pal = self.nxt_pal
                self.nxt_motif = self._pick_next_motif(first=False)
                self.nxt_pal = self._pick_palette_for(self.nxt_motif, prev_pal=self.cur_pal)
                if IS_MICROPYTHON:
                    gc.collect()
        else:
            self.chap_count += 1
            if self.chap_count >= CHAPTER_LENGTH_COLS:
                self.in_divider = True
                self.div_step = 0

    def column(self, wx):
        c = self.cols.get(wx)
        if c is None:
            while self.gen_x <= wx:
                self._gen(self.gen_x)
                self.gen_x += 1
            c = self.cols[wx]
        return c

    def column_q(self, wx, q):
        """
        Cached polarity-aware in-between column between world wx (weight 1 - q/SUBSTEPS)
        and world wx + 1 (weight q/SUBSTEPS). Uses 4-column neighborhood + pixel kind
        to pick BLEND_GAMMA_DARK (1.0), BLEND_GAMMA_LIGHT (1.6), or BLEND_GAMMA (1.25).
        """
        key = wx * SUBSTEPS + q
        c = self.qcols.get(key)
        if c is not None:
            return c

        cp = self.column(wx - 1) if wx > 0 else self.column(0)
        ca = self.column(wx)
        cb = self.column(wx + 1)
        cn = self.column(wx + 2)

        mp = cp[0]
        ma, ka = ca[0], ca[1]
        mb, kb = cb[0], cb[1]
        mn = cn[0]

        wb = (q * 256) // SUBSTEPS
        wa = 256 - wb

        fd, idd = blend_tables(BLEND_GAMMA_DARK)
        fl, il = blend_tables(BLEND_GAMMA_LIGHT)
        fm, im = blend_tables(BLEND_GAMMA)

        data = bytearray(CB)
        meta = bytearray()
        o = 0
        for y in range(ROWS):
            ra = ma[o]
            ga = ma[o + 1]
            ba = ma[o + 2]
            rb = mb[o]
            gb = mb[o + 1]
            bb = mb[o + 2]

            if ra == rb and ga == gb and ba == bb:
                data[o] = ra
                data[o + 1] = ga
                data[o + 2] = ba
            else:
                la = (2 * ra + 5 * ga + ba) >> 3
                lb = (2 * rb + 5 * gb + bb) >> 3
                k_a = ka[y]
                k_b = kb[y]

                if (k_a == K_GROUND) != (k_b == K_GROUND):
                    # Exact silhouette edge against woven ground
                    fg_lighter = (la > lb) if k_b == K_GROUND else (lb > la)
                    if fg_lighter:
                        f, iv = fl, il
                    else:
                        f, iv = fd, idd
                else:
                    dl = la - lb
                    if dl < 0:
                        dl = -dl
                    if dl < 36:
                        # Subtle interior shading / gradient
                        f, iv = fm, im
                    else:
                        # Crisp internal line (dark outline on light vs bright thread on dark)
                        lp = (2 * mp[o] + 5 * mp[o + 1] + mp[o + 2]) >> 3
                        ln = (2 * mn[o] + 5 * mn[o + 1] + mn[o + 2]) >> 3
                        l_out = (lp + ln) >> 1
                        l_mid = (la + lb) >> 1
                        if l_out > l_mid + 12:
                            f, iv = fd, idd
                        elif l_out < l_mid - 12:
                            f, iv = fl, il
                        else:
                            f, iv = fm, im

                if f is None:
                    data[o] = ra + (((rb - ra) * wb) >> 8)
                    data[o + 1] = ga + (((gb - ga) * wb) >> 8)
                    data[o + 2] = ba + (((bb - ba) * wb) >> 8)
                else:
                    data[o] = iv[(f[ra] * wa + f[rb] * wb) >> 8]
                    data[o + 1] = iv[(f[ga] * wa + f[gb] * wb) >> 8]
                    data[o + 2] = iv[(f[ba] * wa + f[bb] * wb) >> 8]

            # Smoothly interpolate metallic sheen & jewel glint weights across sub-steps
            k_a = ka[y]
            k_b = kb[y]
            if k_a >= K_GOLD or k_b >= K_GOLD:
                sw = ((255 if k_a >= K_GOLD else 0) * wa + (255 if k_b >= K_GOLD else 0) * wb) >> 8
                jw = ((255 if k_a == K_JEWEL else 0) * wa + (255 if k_b == K_JEWEL else 0) * wb) >> 8
                if sw > 24:
                    meta.append(o)
                    meta.append(sw)
                    meta.append(jw)
            o += 3

        hue_guard(data, self.guard_hi)
        res = (memoryview(data), bytes(meta) if meta else None)
        self.qcols[key] = res
        return res

    def prewarm(self):
        """Generate the initial full screen + sub-pixel columns before frame 0."""
        ic = self.icol
        self.column(ic + 2)
        if SUBSTEPS > 1:
            for w in range(ic - COLS + 1, ic + 1):
                for q in range(1, SUBSTEPS):
                    self.column_q(w, q)

    def advance(self, dt, speed_mult=1.0):
        self.t += dt
        sway = 1.0 + SCROLL_SWAY * math.sin(self.t * (6.283185 / SCROLL_SWAY_PERIOD_S))
        self.offset += SCROLL_SPEED * speed_mult * sway * dt
        ic = int(self.offset)
        if ic != self.icol:
            self.icol = ic
            # Keep only the active screen window + neighborhood needed for 4-col blending
            keep_from = ic - COLS - 1
            qc = self.qcols
            while self.min_col < keep_from:
                self.cols.pop(self.min_col, None)
                for q in range(1, SUBSTEPS):
                    qc.pop(self.min_col * SUBSTEPS + q, None)
                self.min_col += 1
        q = int((self.offset - ic) * SUBSTEPS)
        self.q = q if q < SUBSTEPS else SUBSTEPS - 1

    def center_info(self):
        """Return (motif_name, motif_desc, palette_name, in_divider) at center of panel."""
        w = self.icol - (COLS >> 1)
        c = self.column(w)
        m = MOTIFS[c[3]]
        p = PALETTES[c[4]]
        return m["name"], m["desc"], p["name"], c[5]

    def render(self, fb):
        """Composite visible columns (C-speed slice copies) + raking silk sheen & HDR glints."""
        self.hdr = []
        ic = self.icol
        q = self.q
        cols = self.cols
        qcols = self.qcols
        sheen_on = ENABLE_SHEEN
        t = self.t
        sin = math.sin
        frac = q / float(SUBSTEPS) if SUBSTEPS > 1 else 0.0
        # Two gentle diagonal gallery light bands sweeping slowly across the woven cloth
        ph1 = t * 1.15
        ph2 = -t * 0.72
        base = 0

        for x in range(COLS):
            w = ic - x
            if q and SUBSTEPS > 1:
                key = w * SUBSTEPS + q
                c = qcols.get(key)
                if c is None:
                    c = self.column_q(w, q)
                mv = c[0]
                meta = c[1]
            else:
                c = cols.get(w)
                if c is None:
                    c = self.column(w)
                mv = c[0]
                meta = c[2]

            fb[base:base + CB] = mv

            if sheen_on and meta is not None:
                xf = x + frac
                x_base = x * ROWS
                n = len(meta)
                j = 0
                while j < n:
                    yo = meta[j]
                    sw = meta[j + 1]
                    jw = meta[j + 2]
                    y = yo // 3
                    # Smooth diagonal raking light catching silk/gold threads
                    w1 = 0.5 + 0.5 * sin(xf * 0.34 - y * 0.22 + ph1)
                    w2 = 0.5 + 0.5 * sin(xf * 0.19 + y * 0.29 + ph2)
                    wave = w1 * w1 * 0.72 + w2 * w2 * 0.28
                    if wave > 0.28:
                        # Subtle silk luster lift toward warm gold-white
                        i = base + yo
                        lift = int(((wave - 0.28) / 0.72) * (sw * 72 >> 8))
                        if lift > 0:
                            r = fb[i]
                            g = fb[i + 1]
                            b = fb[i + 2]
                            fb[i] = r + (((255 - r) * lift) >> 8)
                            fb[i + 1] = g + (((244 - g) * lift) >> 8)
                            fb[i + 2] = b + (((210 - b) * lift) >> 8)
                        # Restrained HDR glint on jewel/brocade focal points at raking-light peak
                        if jw > 48 and wave > 0.66:
                            glint = ((wave - 0.66) / 0.34) * (jw / 255.0)
                            k2 = HDR_PEAK * glint
                            r = fb[i]
                            g = fb[i + 1]
                            b = fb[i + 2]
                            self.hdr.append((
                                x_base + y,
                                int(k2 * (r / 255.0) ** LED_GAMMA),
                                int(k2 * (g / 255.0) ** LED_GAMMA),
                                int(k2 * (b / 255.0) ** LED_GAMMA),
                            ))
                    j += 3
            base += CB


# =============================================================================
# Main Loop (with Pre-Transmit ACL, HDR Pass, Adaptive SUBSTEPS & Telemetry)
# =============================================================================
def main():
    global SUBSTEPS
    if IS_MICROPYTHON and SUBSTEPS > 1:
        gc.collect()
        free = gc.mem_free()
        if free < 100000:
            SUBSTEPS = 1
        elif free < 180000 and SUBSTEPS > 2:
            SUBSTEPS = 2
        print("Heap free: %d bytes -> SUBSTEPS = %d" % (free, SUBSTEPS))

    print(
        "Starting Illuminated Tapestry (%s: %dx%d visible, %d LEDs, %s) on GP%d | SUBSTEPS=%d"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM, SUBSTEPS)
    )
    clear_strip()

    engine = TapestryEngine(fixed_spec=FIXED_SPEC)
    engine.prewarm()

    fb = bytearray(FB_BYTES)
    lut = bytearray(256)
    acl = 1.0
    lut_key = -1
    make_lut(lut, BRIGHTNESS, True)
    lut_key = int(BRIGHTNESS * 4000)

    last = ticks_ms()
    fps_t = last
    fps_n = 0
    fps = 0.0
    rep_t = last
    cpu_sum = 0
    cpu_n = 0
    cpu_max = 0

    try:
        while True:
            frame_start = ticks_ms()
            cpu_t0 = ticks_us()
            dt_ms = ticks_diff(frame_start, last)
            if dt_ms <= 0:
                dt_ms = FRAME_DELAY_MS
            elif dt_ms > 200:
                dt_ms = 200
            last = frame_start
            dt = dt_ms / 1000.0

            engine.advance(dt)
            engine.render(fb)

            scale = min(0.98, BRIGHTNESS * acl)
            key = int(scale * 4000)
            if key != lut_key:
                lut_key = key
                make_lut(lut, scale, True)

            total = _flush_py(fb, lut, IDX_BUF, NP_BUF, R_OFF, G_OFF, B_OFF)

            # Automatic Current Limiter: enforced BEFORE np.write() on the same frame
            est_ma = total * MA_PER_LEVEL
            if est_ma > ACTIVE_BUDGET_MA:
                new_acl = max(0.25, acl * ACTIVE_BUDGET_MA / est_ma)
                if new_acl < acl:
                    acl = new_acl * 0.97
                    scale = min(0.98, BRIGHTNESS * acl)
                    lut_key = int(scale * 4000)
                    make_lut(lut, scale, True)
                    total = _flush_py(fb, lut, IDX_BUF, NP_BUF, R_OFF, G_OFF, B_OFF)
                    est_ma = total * MA_PER_LEVEL
            elif acl < 1.0 and est_ma < ACTIVE_BUDGET_MA * 0.85:
                acl = min(1.0, acl * 1.01)

            # Subtle HDR metallic/jewel glints on top of LUT within remaining budget
            if engine.hdr:
                est_ma += apply_hdr(
                    engine.hdr, ACTIVE_BUDGET_MA - est_ma, acl, R_OFF, G_OFF, B_OFF
                ) * MA_PER_LEVEL

            total_ma = int(est_ma + NUM_LEDS * LED_QUIESCENT_MA)

            cpu_us = ticks_diff(ticks_us(), cpu_t0)
            cpu_sum += cpu_us
            cpu_n += 1
            if cpu_us > cpu_max:
                cpu_max = cpu_us

            fps_n += 1
            if ticks_diff(frame_start, fps_t) >= 1000:
                fps = fps_n * 1000.0 / ticks_diff(frame_start, fps_t)
                fps_t = frame_start
                fps_n = 0

            if REPORT_S and IS_MICROPYTHON and ticks_diff(frame_start, rep_t) >= REPORT_S * 1000:
                gc.collect()
                m_name, _, p_name, _ = engine.center_info()
                print(
                    "[%s / %s] %.1f FPS | python ms %.1f avg %.1f max | ~%d mA (acl %.2f) | heap %d | SUBSTEPS %d"
                    % (
                        m_name, p_name, fps,
                        cpu_sum / 1000.0 / max(1, cpu_n), cpu_max / 1000.0,
                        total_ma, acl, gc.mem_free(), SUBSTEPS,
                    )
                )
                rep_t = frame_start
                cpu_sum = 0
                cpu_n = 0
                cpu_max = 0

            if not IS_MICROPYTHON:
                m_name, m_desc, p_name, in_div = engine.center_info()
                if in_div:
                    l1 = "\033[1;36mMotif:  \033[0m Woven Jewel Divider -> %s" % MOTIFS[engine.nxt_motif]["name"]
                else:
                    l1 = "\033[1;36mMotif:  \033[0m %s (%s)" % (m_name, m_desc)
                l2 = "\033[1;32mPalette:\033[0m %-24s | %4.1f FPS | ~%4d mA | col #%d | sub %d/4" % (
                    p_name, fps, total_ma, engine.icol, engine.q + 1
                )
                np.set_status(l1, l2)

            np.write()
            wait = FRAME_DELAY_MS - ticks_diff(ticks_ms(), frame_start)
            if wait > 0:
                sleep_ms(wait)

    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\n\033[1;32mTapestry weaving completed.\033[0m\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
