"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_fill.py: Smooth Anti-Aliased Screen-Filling Choreography Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).
Supports 11x16, 21x31, and 21x32 LED matrices with precomputed smooth-edge
frontiers, flat bytearray framebuffers, and sacrificial-row protection.

Visual Effect:
Continuously fills the screen (zero dead pause between modes by default) using
16 organic, mathematical, and physical fill methods:
  1. Spiral In (Inward Perimeter Spiral)
  2. Spiral Out (Outward Vortex Spiral)
  3. Directional Wipe (Horizontal, Vertical, Diagonal, Curtain)
  4. Growing Spots (Voronoi Droplet Bloom)
  5. Falling Sand (Granular Pour & Avalanche)
  6. Sliding Blocks (Sub-Pixel Polyomino Puzzle Avalanche)
  7. Closing Aperture (Cinematic Iris Shutter)
  8. Filling Water (Rising Tide & Sloshing Waves)
  9. Maze Percolation (Frost Crystal Flood)
 10. Rain Accumulation (Sub-Pixel Raindrops & Rising Pool)
 11. Curtain Blinds (Venetian Slat Unfold)
 12. Radar Sweep (360-Degree Radial Beam)
 13. Blue-Noise Dither (Stardust Constellation Dissolve)
 14. Boustrophedon Snake (Zen Ribbon Weave)
 15. Dual Zipper (Interlocking Comb Teeth)
 16. Ripple Echo (Concentric Pond Droplets)

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI 24-bit terminal simulator.
"""

import math
import random
import sys
import time

# =============================================================================
# Matrix & Hardware Configuration (Required via devices.py)
# =============================================================================
import devices

CFG = devices.get_device_config()
devices.seed_rng()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS
BRIGHTNESS = 0.02                # Master brightness scale (0.02 to 0.40)
SCALE_LUT = tuple(int(v * BRIGHTNESS + 0.5) for v in range(256))

FRAME_DELAY_MS = 22              # ~45 FPS desktop / flat-out ~45 FPS on 672 LEDs

# Proportional geometry & pacing scale factors relative to 11x16 baseline
CENTER_X = (NUM_COLS - 1) * 0.5
CENTER_Y = (NUM_ROWS - 1) * 0.5
X_SCALE = (NUM_COLS - 1) / 10.0
Y_SCALE = (NUM_ROWS - 1) / 15.0
AREA_SCALE = NUM_PIXELS / 176.0
LINEAR_SCALE = math.sqrt(AREA_SCALE)

# Fill Mode Configuration:
#   "cycle": Cycles smoothly through all 16 fill methods
#   Or specify any individual method name:
#     "spiral_in", "spiral_out", "wipe", "spots", "sand", "blocks", "aperture",
#     "water", "maze", "rain", "blinds", "radar", "dither", "snake", "zipper", "ripples"
FILL_MODE = "cycle"

# Pause frames between completed fills (0 = immediate continuous flow into next mode)
HOLD_DURATION_FRAMES = 0


# =============================================================================
# Math & Color Helpers
# =============================================================================
def calc_hypot(dx, dy):
    """MicroPython-compatible Euclidean distance helper."""
    return math.sqrt(dx * dx + dy * dy)


def shuffle_list(lst):
    """In-place Fisher-Yates shuffle compatible with MicroPython and standard Python."""
    for i in range(len(lst) - 1, 0, -1):
        j = random.randint(0, i)
        lst[i], lst[j] = lst[j], lst[i]


# Precomputed Mitchell best-candidate blue-noise coordinates for the 11x16 baseline
BLUE_NOISE_COORDS_11X16 = (
    (5, 8), (10, 14), (9, 0), (0, 1), (0, 12), (10, 6), (5, 13), (5, 2),
    (2, 5), (1, 9), (7, 3), (10, 10), (8, 9), (1, 15), (3, 11), (2, 2),
    (8, 15), (7, 7), (6, 0), (9, 12), (3, 0), (5, 10), (10, 3), (5, 5),
    (3, 14), (0, 3), (9, 2), (10, 8), (6, 11), (7, 12), (3, 9), (7, 5),
    (6, 15), (2, 7), (4, 1), (4, 6), (4, 12), (2, 10), (8, 13), (0, 7),
    (7, 14), (2, 12), (8, 11), (0, 14), (4, 3), (0, 5), (9, 7), (7, 10),
    (6, 6), (4, 15), (8, 1), (8, 4), (1, 13), (1, 6), (0, 10), (9, 5),
    (10, 1), (7, 1), (1, 0), (8, 6), (3, 4), (9, 11), (3, 5), (0, 6),
    (1, 4), (5, 3), (6, 13), (6, 4), (1, 11), (2, 4), (9, 9), (6, 9),
    (3, 15), (10, 7), (4, 7), (8, 2), (3, 10), (10, 13), (1, 7), (5, 6),
    (9, 1), (9, 15), (5, 11), (8, 5), (10, 0), (4, 5), (4, 8), (8, 0),
    (8, 10), (0, 9), (9, 8), (5, 12), (0, 15), (4, 9), (2, 14), (8, 7),
    (7, 4), (8, 12), (6, 14), (1, 12), (6, 2), (3, 12), (2, 9), (5, 9),
    (8, 3), (10, 9), (4, 11), (6, 10), (7, 11), (7, 0), (6, 7), (6, 12),
    (3, 2), (6, 3), (5, 14), (10, 2), (10, 12), (7, 13), (3, 6), (3, 1),
    (7, 9), (3, 13), (5, 4), (2, 11), (1, 5), (10, 5), (10, 15), (1, 1),
    (5, 1), (3, 8), (0, 2), (2, 13), (6, 1), (7, 6), (4, 10), (7, 8),
    (0, 8), (5, 15), (9, 13), (8, 8), (5, 7), (6, 5), (10, 11), (1, 10),
    (1, 2), (2, 3), (1, 14), (6, 8), (7, 15), (0, 4), (2, 8), (2, 0),
    (9, 6), (3, 7), (4, 2), (1, 8), (9, 3), (4, 14), (8, 14), (5, 0),
    (7, 2), (4, 0), (4, 4), (9, 4), (0, 13), (0, 0), (2, 1), (10, 4),
    (3, 3), (2, 15), (4, 13), (0, 11), (2, 6), (1, 3), (9, 10), (9, 14),
)


def build_blue_noise_coords(cols, rows):
    """Build maximally-dispersed blue-noise pixel sequence covering cols x rows."""
    if cols == 11 and rows == 16:
        return list(BLUE_NOISE_COORDS_11X16)

    scored = []
    for y in range(rows):
        for x in range(cols):
            ign = (52.9829189 * ((0.06711056 * x + 0.00583715 * y) % 1.0)) % 1.0
            scored.append((ign, x, y))
    scored.sort()
    return [(x, y) for _, x, y in scored]


BLUE_NOISE_COORDS = build_blue_noise_coords(NUM_COLS, NUM_ROWS)


def sample_palette(palette, val):
    """Interpolate an integer (R, G, B) tuple from a palette given val in [0.0, 1.0]."""
    val = 0.0 if val < 0.0 else (1.0 if val > 1.0 else val)
    stops = palette["stops"]
    for i in range(len(stops) - 1):
        s0, c0 = stops[i]
        s1, c1 = stops[i + 1]
        if val <= s1:
            span = s1 - s0
            t = (val - s0) / span if span > 1e-6 else 0.0
            t = t * t * (3.0 - 2.0 * t)
            return (
                int(c0[0] + (c1[0] - c0[0]) * t + 0.5),
                int(c0[1] + (c1[1] - c0[1]) * t + 0.5),
                int(c0[2] + (c1[2] - c0[2]) * t + 0.5),
            )
    return stops[-1][1]


# =============================================================================
# Curated Calming Color Palettes
# =============================================================================
CALMING_PALETTES = [
    {
        "name": "Sage & Eucalyptus",
        "desc": "Calming herbal green, morning dew, and misty eucalyptus",
        "stops": [
            (0.00, (30, 65, 45)),
            (0.35, (60, 115, 80)),
            (0.70, (105, 160, 125)),
            (1.00, (155, 195, 170)),
        ],
    },
    {
        "name": "Oceanic Twilight",
        "desc": "Deep nautical navy, calm sea glass, and soft seafoam",
        "stops": [
            (0.00, (20, 38, 70)),
            (0.35, (35, 90, 120)),
            (0.70, (65, 140, 160)),
            (1.00, (125, 185, 190)),
        ],
    },
    {
        "name": "Lavender Mist",
        "desc": "Misty plum, serene wisteria, and soft pale lilac",
        "stops": [
            (0.00, (42, 28, 60)),
            (0.35, (80, 55, 110)),
            (0.70, (125, 95, 155)),
            (1.00, (175, 150, 200)),
        ],
    },
    {
        "name": "Desert Terracotta",
        "desc": "Warm canyon clay, rustic sand, and sunlit peach",
        "stops": [
            (0.00, (65, 35, 25)),
            (0.35, (120, 65, 45)),
            (0.70, (170, 105, 80)),
            (1.00, (205, 155, 125)),
        ],
    },
    {
        "name": "Nordic Glacier",
        "desc": "Calm arctic fjord, pale glacier blue, and frosty silver",
        "stops": [
            (0.00, (22, 40, 65)),
            (0.35, (50, 90, 125)),
            (0.70, (100, 145, 175)),
            (1.00, (165, 190, 205)),
        ],
    },
    {
        "name": "Golden Honeycomb",
        "desc": "Warm roasted amber, soothing honeycomb, and soft wheat",
        "stops": [
            (0.00, (60, 42, 18)),
            (0.35, (115, 80, 35)),
            (0.70, (170, 125, 60)),
            (1.00, (210, 175, 110)),
        ],
    },
    {
        "name": "Matcha & Bamboo",
        "desc": "Deep moss shadow, ceremonial matcha, and pale bamboo sprout",
        "stops": [
            (0.00, (28, 50, 32)),
            (0.35, (60, 100, 55)),
            (0.70, (110, 150, 90)),
            (1.00, (165, 195, 140)),
        ],
    },
    {
        "name": "Sakura Dusk",
        "desc": "Evening mauve, dusky rose petal, and soft warm blush",
        "stops": [
            (0.00, (50, 30, 45)),
            (0.35, (100, 55, 80)),
            (0.70, (150, 95, 120)),
            (1.00, (195, 150, 170)),
        ],
    },
    {
        "name": "Moonlit Slate",
        "desc": "Quiet night basalt, misty storm cloud, and moonlight silver",
        "stops": [
            (0.00, (28, 35, 48)),
            (0.35, (55, 72, 95)),
            (0.70, (100, 120, 145)),
            (1.00, (155, 175, 195)),
        ],
    },
    {
        "name": "Warm Cedar Hearth",
        "desc": "Warm cedarwood, spiced persimmon, and cashmere amber",
        "stops": [
            (0.00, (60, 32, 20)),
            (0.35, (115, 60, 38)),
            (0.70, (165, 105, 60)),
            (1.00, (205, 155, 105)),
        ],
    },
]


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
    """Real-time ANSI truecolor terminal simulator for desktop testing."""
    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
        self.last_render_time = 0.0
        self.method_title = ""
        self.method_desc = ""
        self.palette_name = ""
        self.status_line = ""
        self.progress_percent = 0
        self.filled_count = 0
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        sys.stdout.write("\033[?25h\n")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_hud(self, title, desc, palette, status, filled_count):
        self.method_title = title
        self.method_desc = desc
        self.palette_name = palette
        self.status_line = status
        self.filled_count = filled_count
        self.progress_percent = min(100, int((filled_count / float(NUM_PIXELS)) * 100.0))

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.016:
            return
        self.last_render_time = now

        lines = [
            "\033[H\033[1;36m=== LUMITRON: TRANQUIL SCREEN FILL (%dx%d, %s) ===\033[0m\033[K\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        lines.append("\033[1mMethod:   \033[33m%s\033[0m\033[K\n" % self.method_title)
        lines.append("Effect:   \033[90m%s\033[0m\033[K\n" % self.method_desc)
        lines.append("Palette:  \033[32m%s\033[0m\033[K\n" % self.palette_name)

        bar_len = 22
        filled_bars = int((self.progress_percent / 100.0) * bar_len)
        bar_str = "#" * filled_bars + "-" * (bar_len - filled_bars)
        lines.append(
            "Progress: [%s] \033[1m%3d%%\033[0m (%3d/%d) | %s\033[K\n"
            % (bar_str, self.progress_percent, self.filled_count, NUM_PIXELS, self.status_line)
        )

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\n")

        inv_b = 1.0 / max(0.01, BRIGHTNESS)
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d   |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                r, g, b = self.pixels[IDX_FLAT[row_off + col]]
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


if IS_MICROPYTHON:
    _pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(_pin, NUM_LEDS)
else:
    np = MockNeoPixel(None, NUM_LEDS)


def sleep_ms(ms):
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


def ticks_ms():
    if IS_MICROPYTHON:
        return time.ticks_ms()
    return int(time.time() * 1000.0)


def ticks_diff(t1, t0):
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    return t1 - t0


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    off = (0, 0, 0)
    for i in range(NUM_LEDS):
        np[i] = off
    np.write()


# =============================================================================
# Fast Shared Smooth-Frontier Engine (Used by All Threshold-Based Fills)
# =============================================================================
class SmoothThresholdFill:
    """
    O(active_front) anti-aliased fill engine.

    Subclasses implement _build_items(palette), returning:
      (items, speed, feather)
    where items is a list of (threshold, flat_byte_offset, r, g, b) sorted by
    ascending threshold.

    Each frame only updates pixels right along the leading wave front, smoothly
    blending canvas -> target RGB over 'feather' units and locking completed
    pixels straight into canvas so settled pixels cost zero CPU.
    """
    name = "Smooth Fill"
    desc = ""

    def reset(self, palette):
        self.palette = palette
        items, speed, feather = self._build_items(palette)
        items.sort(key=lambda it: it[0])
        self.items = items
        self.n_items = len(items)
        self.speed = speed
        self.feather = feather if feather > 1e-4 else 1e-4
        self.inv_feather = 256.0 / self.feather
        self.pos = items[0][0] if items else 0.0
        self.max_pos = (items[-1][0] + self.feather) if items else 0.0
        self.done_idx = 0

    def step_and_render(self, canvas, frame):
        self.pos += self.speed
        pos = self.pos
        feather = self.feather
        inv_f = self.inv_feather
        items = self.items
        n = self.n_items

        # 1. Advance done_idx: lock fully revealed pixels directly into canvas & frame
        di = self.done_idx
        while di < n and pos >= items[di][0] + feather:
            _, off, tr, tg, tb = items[di]
            canvas[off] = tr
            canvas[off + 1] = tg
            canvas[off + 2] = tb
            frame[off] = tr
            frame[off + 1] = tg
            frame[off + 2] = tb
            di += 1
        self.done_idx = di

        # 2. Blend only pixels currently inside the anti-aliased leading edge
        fi = di
        while fi < n and items[fi][0] <= pos:
            th, off, tr, tg, tb = items[fi]
            w1 = int((pos - th) * inv_f + 0.5)
            if w1 >= 256:
                frame[off] = tr
                frame[off + 1] = tg
                frame[off + 2] = tb
            elif w1 > 0:
                w0 = 256 - w1
                frame[off] = (canvas[off] * w0 + tr * w1) >> 8
                frame[off + 1] = (canvas[off + 1] * w0 + tg * w1) >> 8
                frame[off + 2] = (canvas[off + 2] * w0 + tb * w1) >> 8
            fi += 1

        return di >= n

    def count_filled(self):
        return self.done_idx


def _make_spiral_coords():
    coords = []
    left, right = 0, NUM_COLS - 1
    bottom, top = 0, NUM_ROWS - 1
    while left <= right and bottom <= top:
        for y in range(bottom, top + 1):
            coords.append((left, y))
        left += 1
        if left > right:
            break
        for x in range(left, right + 1):
            coords.append((x, top))
        top -= 1
        if bottom > top:
            break
        for y in range(top, bottom - 1, -1):
            coords.append((right, y))
        right -= 1
        if left > right:
            break
        for x in range(right, left - 1, -1):
            coords.append((x, bottom))
        bottom += 1
    return coords


SPIRAL_IN_COORDS = _make_spiral_coords()
SPIRAL_OUT_COORDS = list(reversed(SPIRAL_IN_COORDS))


# =============================================================================
# Fill Methods 1-16
# =============================================================================

# 1. Spiral In
class SpiralInFill(SmoothThresholdFill):
    name = "Spiral In"
    desc = "Winds around the outer perimeter and spirals smoothly inward to the center"

    def _build_items(self, palette):
        coords = SPIRAL_IN_COORDS
        n = len(coords)
        inv_n = 1.0 / float(max(1, n - 1))
        items = []
        for i, (x, y) in enumerate(coords):
            r, g, b = sample_palette(palette, i * inv_n)
            items.append((float(i), (y * NUM_COLS + x) * 3, r, g, b))
        speed = n / 75.0
        return items, speed, speed * 2.5


# 2. Spiral Out
class SpiralOutFill(SmoothThresholdFill):
    name = "Spiral Out"
    desc = "Emanates from the center and spirals smoothly outward in expanding loops"

    def _build_items(self, palette):
        coords = SPIRAL_OUT_COORDS
        n = len(coords)
        inv_n = 1.0 / float(max(1, n - 1))
        items = []
        for i, (x, y) in enumerate(coords):
            r, g, b = sample_palette(palette, i * inv_n)
            items.append((float(i), (y * NUM_COLS + x) * 3, r, g, b))
        speed = n / 75.0
        return items, speed, speed * 2.5


# 3. Directional Wipe (Horizontal, Vertical, Diagonal, Curtain -- all anti-aliased)
class DirectionalWipeFill(SmoothThresholdFill):
    name = "Directional Wipe"
    desc = "Glides smoothly across horizontal, vertical, diagonal, or split horizons"

    def __init__(self):
        self.subtypes = ("horizontal", "vertical", "diagonal", "curtain")
        self.subtype_idx = random.randint(0, len(self.subtypes) - 1)

    def _build_items(self, palette):
        mode = self.subtypes[self.subtype_idx % len(self.subtypes)]
        self.subtype_idx += 1
        flip = (random.randint(0, 1) == 1)

        if mode == "horizontal":
            max_c = float(max(1, NUM_COLS - 1))
            frames = 58.0
            feather = 1.6
        elif mode == "vertical":
            max_c = float(max(1, NUM_ROWS - 1))
            frames = 64.0
            feather = 1.6
        elif mode == "diagonal":
            max_c = float(max(1, NUM_COLS + NUM_ROWS - 2))
            frames = 68.0
            feather = 2.0
        else:
            max_c = max(1.0, CENTER_X)
            frames = 52.0
            feather = 1.5

        inv_max = 1.0 / max_c
        items = []
        for y in range(NUM_ROWS):
            row_off = y * NUM_COLS
            for x in range(NUM_COLS):
                if mode == "horizontal":
                    v = float(NUM_COLS - 1 - x if flip else x)
                elif mode == "vertical":
                    v = float(NUM_ROWS - 1 - y if flip else y)
                elif mode == "diagonal":
                    v = float((NUM_COLS - 1 - x if flip else x) + y)
                else:
                    v = abs(x - CENTER_X)
                r, g, b = sample_palette(palette, v * inv_max)
                items.append((v, (row_off + x) * 3, r, g, b))

        return items, max_c / frames, feather


# 4. Growing Spots (Precomputed Voronoi Droplet Bloom with smooth expanding rings)
class GrowingSpotsFill(SmoothThresholdFill):
    name = "Growing Spots"
    desc = "Calm seed droplets bloom smoothly as circular pools and merge into Voronoi cells"

    def _build_items(self, palette):
        n_cols_reg = 2
        n_rows_reg = 2 if NUM_ROWS < 24 else 3
        col_w = NUM_COLS / float(n_cols_reg)
        row_h = NUM_ROWS / float(n_rows_reg)
        seeds = []
        for ry in range(n_rows_reg):
            for rx in range(n_cols_reg):
                x_lo = max(1, int(rx * col_w + col_w * 0.18))
                x_hi = min(NUM_COLS - 2, max(x_lo, int((rx + 1) * col_w - col_w * 0.18)))
                y_lo = max(1, int(ry * row_h + row_h * 0.18))
                y_hi = min(NUM_ROWS - 2, max(y_lo, int((ry + 1) * row_h - row_h * 0.18)))
                seeds.append((random.randint(x_lo, x_hi), random.randint(y_lo, y_hi)))

        seed_colors = [
            sample_palette(palette, i / float(max(1, len(seeds) - 1)))
            for i in range(len(seeds))
        ]
        shade_k = 0.03 / LINEAR_SCALE

        items = []
        max_d = 1.0
        for y in range(NUM_ROWS):
            row_off = y * NUM_COLS
            for x in range(NUM_COLS):
                min_d2 = 1e9
                best_s = 0
                for s_idx, (sx, sy) in enumerate(seeds):
                    dx = x - sx
                    dy = y - sy
                    d2 = dx * dx + dy * dy
                    if d2 < min_d2:
                        min_d2 = d2
                        best_s = s_idx
                d = math.sqrt(min_d2)
                if d > max_d:
                    max_d = d
                base = seed_colors[best_s]
                shade = max(0.75, 1.0 - d * shade_k)
                items.append((
                    d,
                    (row_off + x) * 3,
                    int(base[0] * shade),
                    int(base[1] * shade),
                    int(base[2] * shade),
                ))

        return items, max_d / 64.0, 1.5


# 5. Falling Sand (Granular Pour & Avalanche)
class FallingSandFill:
    name = "Falling Sand"
    desc = "Simulated sand grains tumble down, cascading into natural dunes until full"

    def reset(self, palette):
        self.palette = palette
        self.sand = [[None for _ in range(NUM_ROWS)] for _ in range(NUM_COLS)]
        self.col_heights = [0] * NUM_COLS
        self.falling = []
        self.total_dropped = 0
        self.filled_count = 0
        self.substeps = 1 if AREA_SCALE < 2.0 else 2
        self.max_falling = max(8, int(round(10.0 * AREA_SCALE)))

    def _substep(self):
        self.falling.sort(key=lambda g: g[1])
        still_falling = []
        occupied_falling = set()
        sand = self.sand
        heights = self.col_heights

        for gx, gy, colr in self.falling:
            if gy == 0:
                sand[gx][0] = colr
                heights[gx] += 1
                self.filled_count += 1
                continue

            if sand[gx][gy - 1] is None:
                if (gx, gy - 1) not in occupied_falling:
                    still_falling.append((gx, gy - 1, colr))
                    occupied_falling.add((gx, gy - 1))
                else:
                    still_falling.append((gx, gy, colr))
                    occupied_falling.add((gx, gy))
                continue

            left_free = (gx > 0 and sand[gx - 1][gy - 1] is None)
            right_free = (gx < NUM_COLS - 1 and sand[gx + 1][gy - 1] is None)
            can_left = left_free and ((gx - 1, gy - 1) not in occupied_falling)
            can_right = right_free and ((gx + 1, gy - 1) not in occupied_falling)

            if can_left and can_right:
                dx = -1 if random.random() < 0.5 else 1
                still_falling.append((gx + dx, gy - 1, colr))
                occupied_falling.add((gx + dx, gy - 1))
            elif can_left:
                still_falling.append((gx - 1, gy - 1, colr))
                occupied_falling.add((gx - 1, gy - 1))
            elif can_right:
                still_falling.append((gx + 1, gy - 1, colr))
                occupied_falling.add((gx + 1, gy - 1))
            elif left_free or right_free:
                still_falling.append((gx, gy, colr))
                occupied_falling.add((gx, gy))
            else:
                sand[gx][gy] = colr
                heights[gx] += 1
                self.filled_count += 1

        self.falling = still_falling

        if self.total_dropped < NUM_PIXELS and len(self.falling) < self.max_falling:
            avail = [
                c for c in range(NUM_COLS)
                if sand[c][NUM_ROWS - 1] is None and (c, NUM_ROWS - 1) not in occupied_falling
            ]
            while self.total_dropped < NUM_PIXELS and len(self.falling) < self.max_falling and avail:
                min_h = min(heights[c] for c in avail)
                low = [c for c in avail if heights[c] <= min_h + 3]
                drop_col = low[random.randint(0, len(low) - 1)]

                t = (heights[drop_col] / float(NUM_ROWS)) * 0.7 + (random.random() * 0.3)
                base = sample_palette(self.palette, t)
                grain_color = (
                    min(255, max(0, base[0] + random.randint(-10, 10))),
                    min(255, max(0, base[1] + random.randint(-10, 10))),
                    min(255, max(0, base[2] + random.randint(-10, 10))),
                )
                self.falling.append((drop_col, NUM_ROWS - 1, grain_color))
                occupied_falling.add((drop_col, NUM_ROWS - 1))
                avail.remove(drop_col)
                self.total_dropped += 1

    def step_and_render(self, canvas, frame):
        for _ in range(self.substeps):
            self._substep()
            if self.filled_count >= NUM_PIXELS:
                break

        # Restore canvas base then paint settled + falling sand
        frame[:] = canvas
        sand = self.sand
        ncols = NUM_COLS
        for x in range(ncols):
            s_col = sand[x]
            for y in range(NUM_ROWS):
                c = s_col[y]
                if c is not None:
                    off = (y * ncols + x) * 3
                    frame[off] = c[0]
                    frame[off + 1] = c[1]
                    frame[off + 2] = c[2]
        for gx, gy, c in self.falling:
            off = (gy * ncols + gx) * 3
            frame[off] = c[0]
            frame[off + 1] = c[1]
            frame[off + 2] = c[2]

        done = self.filled_count >= NUM_PIXELS
        if done:
            canvas[:] = frame
        return done

    def count_filled(self):
        return self.filled_count


# 6. Sliding Blocks (Sub-Pixel Polyomino Puzzle Avalanche)
class SlidingBlocksFill:
    name = "Sliding Blocks"
    desc = "Pastel polyomino tiles glide smoothly down and snap into a complete mosaic"

    def reset(self, palette):
        self.palette = palette
        blocks = []
        occupied = [[False for _ in range(NUM_ROWS)] for _ in range(NUM_COLS)]

        if NUM_COLS >= 18:
            shapes = [
                [(0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1)],
                [(0, 0), (1, 0), (0, 1), (1, 1), (0, 2), (1, 2)],
                [(0, 0), (1, 0), (0, 1), (1, 1)],
                [(0, 0), (1, 0), (2, 0), (0, 1)],
                [(0, 0), (1, 0), (2, 0), (1, 1)],
                [(0, 0), (1, 0), (2, 0)],
                [(0, 0), (0, 1), (0, 2)],
                [(0, 0), (1, 0)],
                [(0, 0), (0, 1)],
                [(0, 0)],
            ]
        else:
            shapes = [
                [(0, 0), (1, 0), (0, 1), (1, 1)],
                [(0, 0), (1, 0)],
                [(0, 0), (0, 1)],
                [(0, 0), (1, 0), (2, 0)],
                [(0, 0), (0, 1), (0, 2)],
                [(0, 0), (1, 0), (0, 1)],
                [(0, 0)],
            ]

        for y in range(NUM_ROWS):
            for x in range(NUM_COLS):
                if not occupied[x][y]:
                    placed = False
                    shuffle_list(shapes)
                    for shp in shapes:
                        can_fit = True
                        for dx, dy in shp:
                            nx, ny = x + dx, y + dy
                            if nx < 0 or nx >= NUM_COLS or ny < 0 or ny >= NUM_ROWS or occupied[nx][ny]:
                                can_fit = False
                                break
                        if can_fit:
                            cells = []
                            for dx, dy in shp:
                                nx, ny = x + dx, y + dy
                                occupied[nx][ny] = True
                                cells.append((nx, ny))
                            blocks.append(cells)
                            placed = True
                            break
                    if not placed:
                        occupied[x][y] = True
                        blocks.append([(x, y)])

        blocks.sort(key=lambda blk: min(c[1] for c in blk))
        num_blocks = len(blocks)
        stagger = 65.0 / float(max(1, num_blocks))
        self.fall_speed = 1.15 * Y_SCALE
        start_y_off = float(NUM_ROWS + 1)

        self.active_blocks = []
        self.pending_blocks = []
        for i, blk in enumerate(blocks):
            t = i / float(max(1, num_blocks - 1))
            r, g, b = sample_palette(palette, t)
            self.pending_blocks.append([blk, r, g, b, i * stagger, start_y_off])
        self.pending_idx = 0
        self.frame_num = 0
        self.filled_count = 0

    def step_and_render(self, canvas, frame):
        self.frame_num += 1
        fn = self.frame_num
        f_spd = self.fall_speed
        pend = self.pending_blocks
        pi = self.pending_idx
        n_pend = len(pend)
        active = self.active_blocks

        while pi < n_pend and fn >= pend[pi][4]:
            active.append(pend[pi])
            pi += 1
        self.pending_idx = pi

        frame[:] = canvas
        still_active = []
        ncols = NUM_COLS
        nrows = NUM_ROWS

        for blk in active:
            cells, br, bg, bb, _, y_off = blk
            y_off -= f_spd
            if y_off <= 0.0:
                # Lock settled block directly into canvas & frame
                for x, y in cells:
                    off = (y * ncols + x) * 3
                    canvas[off] = br
                    canvas[off + 1] = bg
                    canvas[off + 2] = bb
                    frame[off] = br
                    frame[off + 1] = bg
                    frame[off + 2] = bb
                self.filled_count += len(cells)
            else:
                blk[5] = y_off
                still_active.append(blk)
                iy = int(y_off)
                w1 = int((y_off - iy) * 256.0 + 0.5)
                w0 = 256 - w1
                # Sub-pixel vertical blend for smooth gliding tiles
                for x, y in cells:
                    ny0 = y + iy
                    if 0 <= ny0 < nrows:
                        off = (ny0 * ncols + x) * 3
                        if w0 >= 256:
                            frame[off] = br
                            frame[off + 1] = bg
                            frame[off + 2] = bb
                        elif w0 > 0:
                            frame[off] = (frame[off] * w1 + br * w0) >> 8
                            frame[off + 1] = (frame[off + 1] * w1 + bg * w0) >> 8
                            frame[off + 2] = (frame[off + 2] * w1 + bb * w0) >> 8
                    ny1 = ny0 + 1
                    if w1 > 0 and 0 <= ny1 < nrows:
                        off = (ny1 * ncols + x) * 3
                        frame[off] = (frame[off] * w0 + br * w1) >> 8
                        frame[off + 1] = (frame[off + 1] * w0 + bg * w1) >> 8
                        frame[off + 2] = (frame[off + 2] * w0 + bb * w1) >> 8

        self.active_blocks = still_active
        return (pi >= n_pend) and (not still_active)

    def count_filled(self):
        return self.filled_count


# 7. Closing Aperture (Precomputed Anti-Aliased Iris Shutter)
class ClosingApertureFill(SmoothThresholdFill):
    name = "Closing Aperture"
    desc = "Concentric camera iris contracts smoothly toward the center until sealed"

    def _build_items(self, palette):
        max_r = calc_hypot(CENTER_X, CENTER_Y) + 0.2
        inv_max = 1.0 / max(1.0, max_r)
        items = []
        for y in range(NUM_ROWS):
            row_off = y * NUM_COLS
            dy = y - CENTER_Y
            for x in range(NUM_COLS):
                d = calc_hypot(x - CENTER_X, dy)
                th = max_r - d
                r, g, b = sample_palette(palette, th * inv_max)
                items.append((th, (row_off + x) * 3, r, g, b))
        return items, max_r / 68.0, 1.5


# 8. Filling Water (Anti-Aliased Rising Tide & Sloshing Waves)
class FillingWaterFill:
    name = "Filling Water"
    desc = "Liquid tide rises smoothly with undulating sinusoidal surface waves"

    def reset(self, palette):
        self.palette = palette
        self.water_level = -1.5 * Y_SCALE
        self.rise_speed = (NUM_ROWS + 3.0 * Y_SCALE) / 76.0
        self.amp1 = 0.65 * Y_SCALE
        self.amp2 = 0.35 * Y_SCALE
        self.freq1 = 0.75 / X_SCALE
        self.freq2 = 1.30 / X_SCALE
        self.wave_t = 0.0
        self.filled_count = 0
        inv_rows = 1.0 / float(max(1, NUM_ROWS - 1))
        self.row_rgb = tuple(sample_palette(palette, y * inv_rows) for y in range(NUM_ROWS))

    def step_and_render(self, canvas, frame):
        self.water_level += self.rise_speed
        self.wave_t += 0.16

        wl = self.water_level
        a1, a2 = self.amp1, self.amp2
        f1, f2 = self.freq1, self.freq2
        wt = self.wave_t
        row_rgb = self.row_rgb
        ncols = NUM_COLS
        nrows = NUM_ROWS
        count = 0

        for x in range(ncols):
            surf = wl + a1 * math.sin(x * f1 + wt) + a2 * math.cos(x * f2 - wt * 0.7)
            if surf >= nrows - 1:
                count += nrows
            elif surf >= 0.0:
                count += int(surf) + 1

            for y in range(nrows):
                off = (y * ncols + x) * 3
                diff = surf - y
                if diff >= 0.5:
                    wr, wg, wb = row_rgb[y]
                    frame[off] = wr
                    frame[off + 1] = wg
                    frame[off + 2] = wb
                elif diff > -0.5:
                    # Smooth sub-pixel water surface meniscus
                    w1 = int((diff + 0.5) * 256.0 + 0.5)
                    w0 = 256 - w1
                    wr, wg, wb = row_rgb[y]
                    frame[off] = (canvas[off] * w0 + wr * w1) >> 8
                    frame[off + 1] = (canvas[off + 1] * w0 + wg * w1) >> 8
                    frame[off + 2] = (canvas[off + 2] * w0 + wb * w1) >> 8
                else:
                    frame[off] = canvas[off]
                    frame[off + 1] = canvas[off + 1]
                    frame[off + 2] = canvas[off + 2]

        self.filled_count = min(NUM_PIXELS, count)
        done = (self.filled_count >= NUM_PIXELS) and (wl >= (nrows - 0.5 + a1 + a2))
        if done:
            canvas[:] = frame
        return done

    def count_filled(self):
        return self.filled_count


# 9. Maze Percolation (Fast Flat Frost Crystal Flood with soft fade-in)
class MazePercolationFill:
    name = "Maze Percolation"
    desc = "Organic crystalline branching frost spreading smoothly across the panel"

    def reset(self, palette):
        self.palette = palette
        rx = int(round(CENTER_X))
        ry = int(round(CENTER_Y))
        self.visited = bytearray(NUM_PIXELS)
        self.visited[ry * NUM_COLS + rx] = 1
        self.frontier = [(rx, ry)]
        r0, g0, b0 = sample_palette(palette, 0.0)
        self.fading = [[(ry * NUM_COLS + rx) * 3, r0, g0, b0, 1]]
        self.filled_count = 1
        self.expansions = max(2, int(round(NUM_PIXELS / 75.0)))
        self.recency_window = max(4, int(round(4.0 * LINEAR_SCALE)))

    def step_and_render(self, canvas, frame):
        visited = self.visited
        frontier = self.frontier
        fading = self.fading
        ncols = NUM_COLS
        nrows = NUM_ROWS
        inv_pix = 1.0 / float(NUM_PIXELS)

        for _ in range(self.expansions):
            if not frontier:
                break
            flen = len(frontier)
            idx = random.randint(max(0, flen - self.recency_window), flen - 1)
            cx, cy = frontier.pop(idx)

            nbrs = [(cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)]
            shuffle_list(nbrs)
            for nx, ny in nbrs:
                if 0 <= nx < ncols and 0 <= ny < nrows:
                    p = ny * ncols + nx
                    if not visited[p]:
                        visited[p] = 1
                        frontier.append((nx, ny))
                        self.filled_count += 1
                        r, g, b = sample_palette(self.palette, self.filled_count * inv_pix)
                        fading.append([p * 3, r, g, b, 0])

        still_fading = []
        for item in fading:
            off, tr, tg, tb, age = item
            age += 1
            if age >= 4:
                canvas[off] = tr
                canvas[off + 1] = tg
                canvas[off + 2] = tb
                frame[off] = tr
                frame[off + 1] = tg
                frame[off + 2] = tb
            else:
                item[4] = age
                still_fading.append(item)
                w1 = age * 64
                w0 = 256 - w1
                frame[off] = (canvas[off] * w0 + tr * w1) >> 8
                frame[off + 1] = (canvas[off + 1] * w0 + tg * w1) >> 8
                frame[off + 2] = (canvas[off + 2] * w0 + tb * w1) >> 8
        self.fading = still_fading

        return (self.filled_count >= NUM_PIXELS) and (not still_fading)

    def count_filled(self):
        return self.filled_count


# 10. Rain Accumulation (Sub-Pixel Raindrops & Rising Pool)
class RainAccumulationFill:
    name = "Rain Accumulation"
    desc = "Gentle raindrops glide smoothly down columns and coalesce into a rising pool"

    def reset(self, palette):
        self.palette = palette
        self.puddle = [0] * NUM_COLS
        self.drops = []
        self.filled_count = 0
        self.drop_speed = 1.25 * Y_SCALE
        self.max_drops = max(7, int(round(9.0 * AREA_SCALE)))
        inv_rows = 1.0 / float(max(1, NUM_ROWS - 1))
        self.row_rgb = tuple(sample_palette(palette, y * inv_rows) for y in range(NUM_ROWS))

    def step_and_render(self, canvas, frame):
        alive_drops = []
        spd = self.drop_speed
        puddle = self.puddle
        ncols = NUM_COLS
        nrows = NUM_ROWS
        row_rgb = self.row_rgb

        for d in self.drops:
            d[1] -= spd
            col = d[0]
            if d[1] <= puddle[col]:
                if puddle[col] < nrows:
                    puddle[col] += 1
                    if col > 0 and puddle[col] - puddle[col - 1] >= 2:
                        puddle[col] -= 1
                        puddle[col - 1] += 1
                    elif col < ncols - 1 and puddle[col] - puddle[col + 1] >= 2:
                        puddle[col] -= 1
                        puddle[col + 1] += 1
            else:
                alive_drops.append(d)
        self.drops = alive_drops

        avail = [c for c in range(ncols) if puddle[c] < nrows]
        top_busy = set(d[0] for d in self.drops if d[1] > nrows - 1.5 * Y_SCALE)
        pool = [c for c in avail if c not in top_busy] or avail

        while pool and len(self.drops) < self.max_drops:
            min_p = min(puddle[c] for c in pool)
            low_avail = [c for c in pool if puddle[c] <= min_p + 2]
            c_pick = low_avail[random.randint(0, len(low_avail) - 1)]
            self.drops.append([c_pick, float(nrows - 1)])
            pool.remove(c_pick)

        frame[:] = canvas
        for x in range(ncols):
            h = puddle[x]
            for y in range(h):
                wr, wg, wb = row_rgb[y]
                off = (y * ncols + x) * 3
                frame[off] = wr
                frame[off + 1] = wg
                frame[off + 2] = wb

        # Sub-pixel vertical blending for smoothly gliding raindrops
        for col, fy in self.drops:
            iy = int(fy)
            w1 = int((fy - iy) * 256.0 + 0.5)
            w0 = 256 - w1
            if 0 <= iy < nrows and iy >= puddle[col]:
                dr, dg, db = row_rgb[iy]
                off = (iy * ncols + col) * 3
                frame[off] = (frame[off] * w1 + dr * w0) >> 8
                frame[off + 1] = (frame[off + 1] * w1 + dg * w0) >> 8
                frame[off + 2] = (frame[off + 2] * w1 + db * w0) >> 8
            iy1 = iy + 1
            if w1 > 0 and 0 <= iy1 < nrows and iy1 >= puddle[col]:
                dr, dg, db = row_rgb[iy1]
                off = (iy1 * ncols + col) * 3
                frame[off] = (frame[off] * w0 + dr * w1) >> 8
                frame[off + 1] = (frame[off + 1] * w0 + dg * w1) >> 8
                frame[off + 2] = (frame[off + 2] * w0 + db * w1) >> 8

        self.filled_count = sum(puddle)
        done = self.filled_count >= NUM_PIXELS
        if done:
            canvas[:] = frame
        return done

    def count_filled(self):
        return self.filled_count


# 11. Curtain Blinds (Smooth Anti-Aliased Venetian Slat Unfold)
class CurtainBlindsFill(SmoothThresholdFill):
    name = "Curtain Blinds"
    desc = "Synchronized horizontal slats unfold smoothly from their centerlines"

    def _build_items(self, palette):
        num_slats = 4
        slats = []
        y0 = 0
        max_span = 0.5
        for s in range(num_slats):
            rem_rows = NUM_ROWS - y0
            rem_slats = num_slats - s
            h = (rem_rows + rem_slats - 1) // rem_slats
            cy = y0 + (h - 1) * 0.5
            if (h - 1) * 0.5 > max_span:
                max_span = (h - 1) * 0.5
            slats.append((y0, y0 + h, cy, float(h)))
            y0 += h

        inv_rows = 1.0 / float(max(1, NUM_ROWS - 1))
        items = []
        for y_start, y_end, cy, slat_h in slats:
            for y in range(y_start, y_end):
                dist = abs(y - cy)
                base = sample_palette(palette, y * inv_rows)
                shade = max(0.80, 1.0 - (dist / slat_h) * 0.25)
                r = int(base[0] * shade)
                g = int(base[1] * shade)
                b = int(base[2] * shade)
                row_off = y * NUM_COLS
                for x in range(NUM_COLS):
                    items.append((dist, (row_off + x) * 3, r, g, b))

        return items, max_span / 58.0, 0.95


# 12. Radar Sweep (Precomputed Anti-Aliased 360-Degree Beam)
class RadarSweepFill(SmoothThresholdFill):
    name = "Radar Sweep"
    desc = "Pivoting radial beam sweeps smoothly across the panel in a full circle"

    def _build_items(self, palette):
        two_pi = 2.0 * math.pi
        inv_two_pi = 1.0 / two_pi
        start_rot = random.uniform(0.0, two_pi)
        items = []
        for y in range(NUM_ROWS):
            row_off = y * NUM_COLS
            dy = y - CENTER_Y
            for x in range(NUM_COLS):
                ang = (math.atan2(dy, x - CENTER_X) + math.pi - start_rot) % two_pi
                r, g, b = sample_palette(palette, ang * inv_two_pi)
                items.append((ang, (row_off + x) * 3, r, g, b))
        return items, two_pi / 72.0, 0.35


# 13. Blue-Noise Dither (Smooth Stardust Constellation Dissolve)
class BlueNoiseDitherFill(SmoothThresholdFill):
    name = "Blue-Noise Dither"
    desc = "Pixels bloom softly in a maximally-dispersed blue-noise stardust sequence"

    def _build_items(self, palette):
        seq = BLUE_NOISE_COORDS
        n = len(seq)
        inv_rows = 1.0 / float(max(1, NUM_ROWS - 1))
        inv_cols = 1.0 / float(max(1, NUM_COLS - 1))
        items = []
        for i, (x, y) in enumerate(seq):
            t = (y * inv_rows) * 0.7 + (x * inv_cols) * 0.3
            r, g, b = sample_palette(palette, t)
            items.append((float(i), (y * NUM_COLS + x) * 3, r, g, b))
        speed = n / 75.0
        return items, speed, speed * 3.5


# 14. Boustrophedon Snake (Smooth Zen Ribbon Weave)
class BoustrophedonSnakeFill(SmoothThresholdFill):
    name = "Boustrophedon Snake"
    desc = "Serpentine ribbon weaves smoothly back and forth row-by-row"

    def _build_items(self, palette):
        items = []
        inv_n = 1.0 / float(max(1, NUM_PIXELS - 1))
        idx = 0
        for y in range(NUM_ROWS):
            row_off = y * NUM_COLS
            xs = range(NUM_COLS) if (y % 2 == 0) else range(NUM_COLS - 1, -1, -1)
            for x in xs:
                r, g, b = sample_palette(palette, idx * inv_n)
                items.append((float(idx), (row_off + x) * 3, r, g, b))
                idx += 1
        speed = NUM_PIXELS / 75.0
        return items, speed, speed * 2.5


# 15. Dual Zipper (Smooth Interlocking Comb Teeth)
class DualZipperFill(SmoothThresholdFill):
    name = "Dual Zipper"
    desc = "Alternating rows glide smoothly from left and right, interlocking like a zipper"

    def _build_items(self, palette):
        max_col = float(max(1, NUM_COLS - 1))
        inv_rows = 1.0 / float(max(1, NUM_ROWS - 1))
        items = []
        for y in range(NUM_ROWS):
            r, g, b = sample_palette(palette, y * inv_rows)
            row_off = y * NUM_COLS
            even = (y % 2 == 0)
            for x in range(NUM_COLS):
                th = float(x if even else (NUM_COLS - 1 - x))
                items.append((th, (row_off + x) * 3, r, g, b))
        return items, max_col / 60.0, 1.6


# 16. Ripple Echo (Fast Flat Concentric Pond Droplets with soft fade-in)
class RippleEchoFill:
    name = "Ripple Echo"
    desc = "Droplets send smooth concentric pond ripples that wash the panel in new color"

    def reset(self, palette):
        self.palette = palette
        self.ripples = []
        self.frame_num = 0
        self.filled = bytearray(NUM_PIXELS)
        self.filled_count = 0
        self.fading = []
        self.ripple_speed = 0.24 * LINEAR_SCALE
        self.ring_band = 0.95 * LINEAR_SCALE
        self.max_diag = calc_hypot(NUM_COLS, NUM_ROWS) + 2.0 * LINEAR_SCALE
        self.spawn_interval = 9 if AREA_SCALE < 2.0 else 7

        inv_rows = 1.0 / float(max(1, NUM_ROWS - 1))
        inv_cols = 1.0 / float(max(1, NUM_COLS - 1))
        self.target_rgb = bytearray(NUM_PIXELS * 3)
        off = 0
        for y in range(NUM_ROWS):
            ty = y * inv_rows * 0.6
            for x in range(NUM_COLS):
                r, g, b = sample_palette(palette, ty + x * inv_cols * 0.4)
                self.target_rgb[off] = r
                self.target_rgb[off + 1] = g
                self.target_rgb[off + 2] = b
                off += 3

    def step_and_render(self, canvas, frame):
        self.frame_num += 1
        if self.frame_num % self.spawn_interval == 1 and self.filled_count < NUM_PIXELS:
            rx = random.randint(1, NUM_COLS - 2)
            ry = random.randint(2, NUM_ROWS - 3)
            self.ripples.append([rx, ry, 0.0])

        filled = self.filled
        fading = self.fading
        tgt = self.target_rgb
        band = self.ring_band
        spd = self.ripple_speed
        ncols = NUM_COLS
        nrows = NUM_ROWS

        active_ripples = []
        for rip in self.ripples:
            rip[2] += spd
            r_cur = rip[2]
            rx, ry = rip[0], rip[1]
            r_lo = max(0.0, r_cur - band)
            r_hi = r_cur + band
            r_lo_sq = r_lo * r_lo
            r_hi_sq = r_hi * r_hi

            x_min = max(0, int(rx - r_hi) - 1)
            x_max = min(ncols - 1, int(rx + r_hi) + 1)
            y_min = max(0, int(ry - r_hi) - 1)
            y_max = min(nrows - 1, int(ry + r_hi) + 1)

            for y in range(y_min, y_max + 1):
                dy2 = (y - ry) * (y - ry)
                row_off = y * ncols
                for x in range(x_min, x_max + 1):
                    p = row_off + x
                    if not filled[p]:
                        dx = x - rx
                        d2 = dx * dx + dy2
                        if r_lo_sq <= d2 <= r_hi_sq:
                            filled[p] = 1
                            self.filled_count += 1
                            o = p * 3
                            fading.append([o, tgt[o], tgt[o + 1], tgt[o + 2], 0])

            if r_cur <= self.max_diag:
                active_ripples.append(rip)
        self.ripples = active_ripples

        still_fading = []
        for item in fading:
            off, tr, tg, tb, age = item
            age += 1
            if age >= 4:
                canvas[off] = tr
                canvas[off + 1] = tg
                canvas[off + 2] = tb
                frame[off] = tr
                frame[off + 1] = tg
                frame[off + 2] = tb
            else:
                item[4] = age
                still_fading.append(item)
                w1 = age * 64
                w0 = 256 - w1
                frame[off] = (canvas[off] * w0 + tr * w1) >> 8
                frame[off + 1] = (canvas[off + 1] * w0 + tg * w1) >> 8
                frame[off + 2] = (canvas[off + 2] * w0 + tb * w1) >> 8
        self.fading = still_fading

        return (self.filled_count >= NUM_PIXELS) and (not still_fading)

    def count_filled(self):
        return self.filled_count


# =============================================================================
# Main Simulation Orchestrator
# =============================================================================
class FillOrchestrator:
    """Orchestrates continuous, smooth transitions across all 16 fill methods and palettes."""

    def __init__(self):
        self.methods = [
            SpiralInFill(),
            SpiralOutFill(),
            DirectionalWipeFill(),
            GrowingSpotsFill(),
            FallingSandFill(),
            SlidingBlocksFill(),
            ClosingApertureFill(),
            FillingWaterFill(),
            MazePercolationFill(),
            RainAccumulationFill(),
            CurtainBlindsFill(),
            RadarSweepFill(),
            BlueNoiseDitherFill(),
            BoustrophedonSnakeFill(),
            DualZipperFill(),
            RippleEchoFill(),
        ]
        self.method_names = {
            "spiral_in": 0,
            "spiral_out": 1,
            "wipe": 2,
            "spots": 3,
            "sand": 4,
            "blocks": 5,
            "aperture": 6,
            "water": 7,
            "maze": 8,
            "rain": 9,
            "blinds": 10,
            "radar": 11,
            "dither": 12,
            "snake": 13,
            "zipper": 14,
            "ripples": 15,
        }
        if FILL_MODE != "cycle" and FILL_MODE in self.method_names:
            self.current_method_idx = self.method_names[FILL_MODE]
        else:
            self.current_method_idx = random.randint(0, len(self.methods) - 1)
        self.current_palette_idx = random.randint(0, len(CALMING_PALETTES) - 1)
        self.cycle_count = 0

        self.phase = "FILL"
        self.phase_frame = 0

        # Flat allocation-free RGB buffers (0..255 unscaled)
        self.canvas = bytearray(NUM_PIXELS * 3)
        self.frame = bytearray(NUM_PIXELS * 3)
        self.prev_led = bytearray(NUM_PIXELS * 3)

        self.start_method()

    def start_method(self):
        self.active_method = self.methods[self.current_method_idx]
        self.active_palette = CALMING_PALETTES[self.current_palette_idx % len(CALMING_PALETTES)]
        self.active_method.reset(self.active_palette)
        self.phase = "FILL"
        self.phase_frame = 0

    def advance_method(self):
        self.cycle_count += 1
        if FILL_MODE == "cycle":
            self.current_method_idx = (self.current_method_idx + 1) % len(self.methods)
        self.current_palette_idx = (self.current_palette_idx + 1) % len(CALMING_PALETTES)
        self.start_method()

    def update(self):
        if self.phase == "FILL":
            finished = self.active_method.step_and_render(self.canvas, self.frame)
            if finished:
                self.canvas[:] = self.frame
                if HOLD_DURATION_FRAMES > 0:
                    self.phase = "HOLD"
                    self.phase_frame = 0
                else:
                    self.advance_method()
        elif self.phase == "HOLD":
            self.phase_frame += 1
            if self.phase_frame >= HOLD_DURATION_FRAMES:
                self.advance_method()

        # Delta-push only changed pixels via 256-entry SCALE_LUT (zero floats)
        frame = self.frame
        prev = self.prev_led
        lut = SCALE_LUT
        idx_flat = IDX_FLAT
        pixels = np
        off = 0
        for p in range(NUM_PIXELS):
            r = frame[off]
            g = frame[off + 1]
            b = frame[off + 2]
            if r != prev[off] or g != prev[off + 1] or b != prev[off + 2]:
                prev[off] = r
                prev[off + 1] = g
                prev[off + 2] = b
                pixels[idx_flat[p]] = (lut[r], lut[g], lut[b])
            off += 3

        if not IS_MICROPYTHON:
            status_text = "Phase: \033[1;32m%s\033[0m | Cycle #%d" % (self.phase, self.cycle_count + 1)
            count_f = self.active_method.count_filled() if self.phase == "FILL" else NUM_PIXELS
            np.set_hud(
                self.active_method.name,
                self.active_method.desc,
                self.active_palette["name"],
                status_text,
                count_f,
            )

        pixels.write()


# =============================================================================
# Main Program Loop
# =============================================================================
def main():
    clear_strip()
    print(
        "Starting Tranquil Screen Fill (%s: %dx%d visible, %d LEDs, %s) on GP%d..."
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM)
    )
    orchestrator = FillOrchestrator()
    try:
        while True:
            t0 = ticks_ms()
            orchestrator.update()
            elapsed = ticks_diff(ticks_ms(), t0)
            wait = FRAME_DELAY_MS - elapsed
            if wait > 0:
                sleep_ms(wait)
    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\n[Lumitron] Screen fill simulation terminated peacefully.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
