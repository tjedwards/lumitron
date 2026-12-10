"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_racing_stripes.py: Racing Stripes Canvas Painting Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Supports 11x16,
21x31, and 21x32 panels with proportional stripe sizing and sweep speed.

Visual Effect:
Paints the matrix canvas with 3-color racing stripes from random directions
and with random aesthetically-matched colors. Each racing stripe sweeps across
the matrix leaving a crisp 3-band paint trail behind it, and subsequent stripes
keep painting one over the other continuously, creating an evolving, vibrant
canvas of layered motorsport ribbons and diagonal intersections!

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI truecolor terminal display.
"""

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

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

BRIGHTNESS = 0.02                # Master brightness scale (0.02 to 0.40)
FRAME_DELAY_MS = 25              # ~40 FPS for fluid high-speed sweep animation

# Proportional resolution scaling relative to reference 11x16 panel
DIAG_REF = math.sqrt(11.0 * 11.0 + 16.0 * 16.0)
SCALE = math.sqrt(NUM_COLS * NUM_COLS + NUM_ROWS * NUM_ROWS) / DIAG_REF
CENTER_X = (NUM_COLS - 1) * 0.5
CENTER_Y = (NUM_ROWS - 1) * 0.5

# =============================================================================
# Animation & Motion Configuration
# =============================================================================
# Minimum and maximum sweep duration in frames (~0.20s - 0.42s per pass)
SWEEP_FRAMES_MIN = int(round(8.0 * (1.0 + 0.25 * (SCALE - 1.0))))
SWEEP_FRAMES_MAX = int(round(14.0 * (1.0 + 0.25 * (SCALE - 1.0))))

# Pause between successive racing stripes (milliseconds)
PAUSE_BETWEEN_STRIPES_MS = 120

# Width of each individual color stripe in pixels (scaled proportionally to panel)
STRIPE_COLOR_WIDTH = 2.0 * SCALE

# Temporal fading: rate at which all old content decays to black per frame
FADE_DECAY_RATE = 0.965

# Luminous leading head / spark flare at the tip of the racing stripe
ENABLE_HEAD_FLARE = True
FLARE_LEN = 1.8 * SCALE
FLARE_LEAD = 0.4 * SCALE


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
    """Real-time ANSI truecolor terminal simulator for desktop testing."""
    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
        self.last_render_time = 0.0
        self.status_line = ""
        self.stripe_info = ""
        # Initialize terminal screen and hide cursor
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        # Restore cursor on exit
        sys.stdout.write("\033[?25h\n")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_status(self, status, stripe_info=""):
        self.status_line = status
        self.stripe_info = stripe_info

    def write(self):
        now = time.time()
        # Cap terminal redraw rate at ~50 FPS
        if now - self.last_render_time < 0.020:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: RACING STRIPES (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.status_line:
            lines.append("Status:  %s\033[K\n" % self.status_line)
        else:
            lines.append("\033[K\n")
        if self.stripe_info:
            lines.append("Stripe:  %s\033[K\n" % self.stripe_info)
        else:
            lines.append("\033[K\n")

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


# Initialize hardware NeoPixel strip or terminal simulator
if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)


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
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


# =============================================================================
# Color Utilities & Color Harmony Systems
# =============================================================================
def hsv_to_rgb(h, s, v):
    """Convert HSV (0.0 to 1.0) to RGB tuple (0 to 255). Pure Python implementation."""
    i = int(h * 6.0)
    f = (h * 6.0) - i
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    i = i % 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return (int(r * 255), int(g * 255), int(b * 255))


# -----------------------------------------------------------------------------
# Curated Conservative & Harmonious Liveries
# -----------------------------------------------------------------------------
CURATED_PALETTES = [
    {
        "name": "British Racing & Ivory",
        "colors": [(18, 72, 42), (210, 168, 62), (235, 230, 218)],
    },
    {
        "name": "Gulf Classic Heritage",
        "colors": [(115, 162, 202), (224, 116, 46), (24, 38, 72)],
    },
    {
        "name": "Martini Classic Heritage",
        "colors": [(16, 36, 92), (68, 142, 204), (192, 36, 44)],
    },
    {
        "name": "Porsche Slate & Cognac",
        "colors": [(48, 56, 64), (192, 114, 54), (226, 218, 202)],
    },
    {
        "name": "Alpine Sapphire & Birch",
        "colors": [(22, 68, 158), (224, 228, 232), (208, 92, 42)],
    },
    {
        "name": "Shelby Wimbledon Heritage",
        "colors": [(20, 48, 124), (234, 232, 226), (182, 38, 46)],
    },
    {
        "name": "Lotus Gold Leaf",
        "colors": [(180, 34, 38), (212, 172, 54), (234, 232, 225)],
    },
    {
        "name": "Nordic Slate & Ice",
        "colors": [(26, 42, 66), (112, 158, 188), (212, 224, 232)],
    },
    {
        "name": "Desert Dune & Terracotta",
        "colors": [(182, 94, 62), (218, 174, 108), (46, 98, 92)],
    },
    {
        "name": "Japanese Indigo & Ochre",
        "colors": [(24, 44, 88), (96, 128, 172), (202, 148, 58)],
    },
    {
        "name": "Espresso & Warm Cream",
        "colors": [(58, 36, 26), (172, 108, 58), (232, 218, 192)],
    },
    {
        "name": "Autumn Forest & Amber",
        "colors": [(34, 68, 44), (188, 108, 36), (212, 168, 58)],
    },
    {
        "name": "Monochrome Titanium",
        "colors": [(36, 42, 50), (138, 146, 156), (224, 228, 234)],
    },
    {
        "name": "Charcoal & Ruby Accent",
        "colors": [(42, 44, 50), (158, 36, 46), (216, 218, 222)],
    },
    {
        "name": "Botanical Sage & Sand",
        "colors": [(82, 118, 92), (212, 182, 128), (42, 62, 52)],
    },
    {
        "name": "Twilight Heather & Plum",
        "colors": [(62, 36, 64), (166, 94, 108), (224, 178, 158)],
    },
    {
        "name": "Tuscan Olive & Siena",
        "colors": [(52, 68, 42), (178, 88, 52), (230, 222, 202)],
    },
    {
        "name": "Nautical Regatta",
        "colors": [(18, 32, 74), (232, 230, 224), (186, 38, 44)],
    },
]


def generate_algorithmic_palette():
    """
    Generate a conservative, aesthetically-balanced 3-color palette using color theory:
    - Harmonious Analogous (subtle natural gradient spread with moderate saturation)
    - Monochromatic Tonal Depth (deep shade, mid tone, and soft linen highlight)
    - Muted Neutral with Warm Accent (refined slate/navy base with soft ochre or terracotta)
    """
    mode = random.choice(["analogous", "tonal_depth", "muted_accent"])
    base_h = random.random()

    if mode == "analogous":
        spread = random.uniform(0.04, 0.08)
        sat = random.uniform(0.48, 0.70)
        h1 = (base_h - spread) % 1.0
        h2 = base_h
        h3 = (base_h + spread) % 1.0
        colors = [
            hsv_to_rgb(h1, sat, random.uniform(0.68, 0.85)),
            hsv_to_rgb(h2, sat * 0.90, random.uniform(0.78, 0.92)),
            hsv_to_rgb(h3, sat * 0.80, random.uniform(0.70, 0.88)),
        ]
        name = "Harmonious Analogous"

    elif mode == "tonal_depth":
        sat = random.uniform(0.38, 0.62)
        colors = [
            hsv_to_rgb(base_h, sat * 1.10, random.uniform(0.35, 0.48)),
            hsv_to_rgb(base_h, sat, random.uniform(0.66, 0.78)),
            hsv_to_rgb(base_h, sat * 0.50, random.uniform(0.88, 0.95)),
        ]
        name = "Tonal Depth"

    else:  # muted_accent
        sat = random.uniform(0.40, 0.60)
        accent_h = (base_h + random.choice([0.08, -0.08, 0.42])) % 1.0
        colors = [
            hsv_to_rgb(base_h, sat * 0.9, random.uniform(0.30, 0.45)),
            hsv_to_rgb(base_h, sat * 0.5, random.uniform(0.75, 0.88)),
            hsv_to_rgb(accent_h, sat * 1.15, random.uniform(0.75, 0.90)),
        ]
        name = "Muted Harmony"

    return {"name": name, "colors": colors}


def get_random_palette():
    """Pick either a curated iconic racing palette or generate an algorithmic harmony."""
    if random.random() < 0.55:
        p = random.choice(CURATED_PALETTES)
        cols = list(p["colors"])
        if random.random() < 0.5:
            cols.reverse()
        return {"name": p["name"], "colors": cols}
    return generate_algorithmic_palette()


# =============================================================================
# Direction Geometry Pool
# =============================================================================
# Small-integer direction vectors ensure clean, sharp, non-jittery raster bands
# across every panel profile while covering every quadrant and angle:
DIRECTIONS = [
    # Cardinal directions (Horizontal & Vertical sweeps):
    (1, 0), (-1, 0), (0, 1), (0, -1),
    # Symmetrical 45-degree diagonals:
    (1, 1), (-1, 1), (1, -1), (-1, -1),
    # Aspect diagonals (2:1 and 1:2):
    (2, 1), (-2, 1), (2, -1), (-2, -1),
    (1, 2), (-1, 2), (1, -2), (-1, -2),
    # Corner-to-corner screen diagonals (~2:3 and 3:2):
    (2, 3), (-2, 3), (2, -3), (-2, -3),
    (3, 2), (-3, 2), (3, -2), (-3, -2),
    # Shallow & Steep (3:1 and 1:3):
    (3, 1), (-3, 1), (3, -1), (-3, -1),
    (1, 3), (-1, 3), (1, -3), (-1, -3),
]


def describe_direction(dx, dy):
    """Return a human-readable direction label."""
    if dx > 0 and dy == 0:
        return "Left -> Right"
    if dx < 0 and dy == 0:
        return "Right -> Left"
    if dx == 0 and dy > 0:
        return "Bottom -> Top"
    if dx == 0 and dy < 0:
        return "Top -> Bottom"
    if dx > 0 and dy > 0:
        return "Diag SW -> NE (%d:%d)" % (dx, dy)
    if dx < 0 and dy > 0:
        return "Diag SE -> NW (%d:%d)" % (dx, dy)
    if dx > 0 and dy < 0:
        return "Diag NW -> SE (%d:%d)" % (dx, dy)
    if dx < 0 and dy < 0:
        return "Diag NE -> SW (%d:%d)" % (dx, dy)
    return "Vector (%d, %d)" % (dx, dy)


# Precomputed centered grid coordinates for fast MicroPython sweep loops
DX_COLS = tuple(x - CENTER_X for x in range(NUM_COLS))
DY_ROWS = tuple(y - CENTER_Y for y in range(NUM_ROWS))
CORNERS = (
    (0.0, 0.0),
    (float(NUM_COLS - 1), 0.0),
    (0.0, float(NUM_ROWS - 1)),
    (float(NUM_COLS - 1), float(NUM_ROWS - 1)),
)


# =============================================================================
# Racing Stripe Simulation Engine
# =============================================================================
class RacingStripesSimulation:
    def __init__(self):
        # Persistent flat float canvas buffers for all NUM_PIXELS visible pixels.
        # Float precision prevents quantization banding during smooth temporal fading.
        self.canvas_r = [0.0] * NUM_PIXELS
        self.canvas_g = [0.0] * NUM_PIXELS
        self.canvas_b = [0.0] * NUM_PIXELS
        self.total_stripes_painted = 0

    def _render_fade_only(self):
        """Fade canvas one step and flush to LED strip."""
        cr = self.canvas_r
        cg = self.canvas_g
        cb = self.canvas_b
        decay = FADE_DECAY_RATE
        b_scale = BRIGHTNESS
        idx_flat = IDX_FLAT
        pixels = np

        for p in range(NUM_PIXELS):
            r = cr[p]
            g = cg[p]
            b = cb[p]
            if r > 0.0 or g > 0.0 or b > 0.0:
                r *= decay
                g *= decay
                b *= decay
                if r < 0.6:
                    r = 0.0
                if g < 0.6:
                    g = 0.0
                if b < 0.6:
                    b = 0.0
                cr[p] = r
                cg[p] = g
                cb[p] = b
                pixels[idx_flat[p]] = (int(r * b_scale), int(g * b_scale), int(b * b_scale))
            else:
                pixels[idx_flat[p]] = (0, 0, 0)

    def paint_screen_loop(self):
        """
        Main loop: Continuously paints 3-color stripes from random directions
        and with random aesthetically-matched colors, one over the other.
        Stripe widths and sweep distances scale proportionally with panel size.
        """
        cr = self.canvas_r
        cg = self.canvas_g
        cb = self.canvas_b
        idx_flat = IDX_FLAT
        pixels = np
        dx_cols = DX_COLS
        dy_rows = DY_ROWS
        decay = FADE_DECAY_RATE
        b_scale = BRIGHTNESS
        inv_flare_len = 1.0 / FLARE_LEN
        flare_len = FLARE_LEN
        flare_lead = FLARE_LEAD
        s_margin = 3.5 * SCALE
        w_edge_pad = 0.5 * SCALE

        while True:
            self.total_stripes_painted += 1

            # 1. Select random direction vector
            dx, dy = random.choice(DIRECTIONS)
            dir_len = math.sqrt(dx * dx + dy * dy)
            ux, uy = dx / dir_len, dy / dir_len

            # 2. Compute perpendicular bounds across the panel
            w_corners = [-(x - CENTER_X) * uy + (y - CENTER_Y) * ux for x, y in CORNERS]
            w_min, w_max = min(w_corners), max(w_corners)
            w0 = random.uniform(w_min + w_edge_pad, w_max - w_edge_pad)

            # Half-width for the 3-stripe bundle scaled proportionally to panel resolution
            norm_factor = 1.0 / (abs(ux) + abs(uy))
            w_half = (STRIPE_COLOR_WIDTH * 1.5) * norm_factor
            stripe_w = w_half / 3.0

            # 3. Compute longitudinal bounds along travel direction u
            s_corners = [(x - CENTER_X) * ux + (y - CENTER_Y) * uy for x, y in CORNERS]
            s_start = min(s_corners) - s_margin
            s_end = max(s_corners) + s_margin
            s_total = s_end - s_start

            # 4. Pick aesthetically-matched 3-color palette
            palette_info = get_random_palette()
            palette_name = palette_info["name"]
            c1, c2, c3 = palette_info["colors"]
            c1r, c1g, c1b = float(c1[0]), float(c1[1]), float(c1[2])
            c2r, c2g, c2b = float(c2[0]), float(c2[1]), float(c2[2])
            c3r, c3g, c3b = float(c3[0]), float(c3[1]), float(c3[2])

            # 5. Determine sweep duration (frames) and step per frame
            num_frames = random.randint(SWEEP_FRAMES_MIN, SWEEP_FRAMES_MAX)
            s_step = s_total / float(num_frames)

            dir_desc = describe_direction(dx, dy)
            stripe_label = "#%d '%s' | %s" % (self.total_stripes_painted, palette_name, dir_desc)

            # Precompute per-column projection terms for this stripe direction
            wx_cols = tuple(-dx_c * uy - w0 for dx_c in dx_cols)
            sx_cols = tuple(dx_c * ux for dx_c in dx_cols)

            # 6. Animate the racing stripe streak across the matrix (single lean pass per frame)
            for frame in range(num_frames + 1):
                t0 = ticks_ms()
                s_head = s_start + frame * s_step
                do_flare = ENABLE_HEAD_FLARE and frame < num_frames
                s_head_lead = s_head + flare_lead

                p = 0
                for y in range(NUM_ROWS):
                    wy = dy_rows[y] * ux
                    sy = dy_rows[y] * uy
                    for x in range(NUM_COLS):
                        r = cr[p]
                        g = cg[p]
                        b = cb[p]
                        if r > 0.0 or g > 0.0 or b > 0.0:
                            r *= decay
                            g *= decay
                            b *= decay
                            if r < 0.6:
                                r = 0.0
                            if g < 0.6:
                                g = 0.0
                            if b < 0.6:
                                b = 0.0

                        w = wx_cols[x] + wy
                        if -w_half <= w <= w_half:
                            s = sx_cols[x] + sy
                            if s <= s_head:
                                if w < -stripe_w:
                                    r, g, b = c1r, c1g, c1b
                                elif w <= stripe_w:
                                    r, g, b = c2r, c2g, c2b
                                else:
                                    r, g, b = c3r, c3g, c3b

                            cr[p] = r
                            cg[p] = g
                            cb[p] = b

                            if do_flare and s <= s_head_lead:
                                dist_to_head = s_head - s
                                if dist_to_head < 0.0:
                                    dist_to_head = -dist_to_head
                                if dist_to_head < flare_len:
                                    flare = 1.0 - (dist_to_head * inv_flare_len)
                                    boost = 120.0 * flare
                                    dr = r + boost
                                    dg = g + boost
                                    db = b + boost
                                    if dr > 255.0:
                                        dr = 255.0
                                    if dg > 255.0:
                                        dg = 255.0
                                    if db > 255.0:
                                        db = 255.0
                                    pixels[idx_flat[p]] = (
                                        int(dr * b_scale),
                                        int(dg * b_scale),
                                        int(db * b_scale),
                                    )
                                    p += 1
                                    continue
                        else:
                            cr[p] = r
                            cg[p] = g
                            cb[p] = b

                        pixels[idx_flat[p]] = (
                            int(r * b_scale),
                            int(g * b_scale),
                            int(b * b_scale),
                        )
                        p += 1

                if not IS_MICROPYTHON:
                    np.set_status("Layering #%d (Active Sweep)" % self.total_stripes_painted, stripe_label)

                pixels.write()
                wait_ms = FRAME_DELAY_MS - ticks_diff(ticks_ms(), t0)
                if wait_ms > 0:
                    sleep_ms(wait_ms)

            # 7. Pause between stripes with smooth continuous fading
            pause_frames = max(1, int(PAUSE_BETWEEN_STRIPES_MS / FRAME_DELAY_MS))
            for _ in range(pause_frames):
                t0 = ticks_ms()
                self._render_fade_only()

                if not IS_MICROPYTHON:
                    np.set_status("Layering #%d (Ambient Fade)" % self.total_stripes_painted, stripe_label)

                pixels.write()
                wait_ms = FRAME_DELAY_MS - ticks_diff(ticks_ms(), t0)
                if wait_ms > 0:
                    sleep_ms(wait_ms)


# =============================================================================
# Main Entry Point
# =============================================================================
def main():
    print("Lumitron -- Racing Stripes Simulation")
    print(
        "Panel: %s (%dx%d visible, %d LEDs, %s) on GP%d"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM)
    )
    print("Runtime: %s" % ("MicroPython Hardware" if IS_MICROPYTHON else "Desktop Simulator (ANSI)"))
    print("Paints 3-color racing stripes from random directions, one over the other.")
    print("Press Ctrl+C to exit.")

    clear_strip()
    sim = RacingStripesSimulation()
    try:
        sim.paint_screen_loop()
    except KeyboardInterrupt:
        print("\nExiting simulation...")
    finally:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
