"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_aquarium.py: Relaxing Lo-Fi Desktop Aquarium Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python) and scales water
caustics, gravel bed, swaying kelp fronds, rising bubbles, background giants,
midground cruisers, and schooling tetras proportionally across 11x16, 21x31,
and 21x32 panels.

Multi-Depth Layered Ecosystem:
  1. Water Column & Atmospheric Lighting:
     - Deep vertical water gradient: sunlit surface shimmer down to deep abyss
       and textured bottom gravel bed.
     - Procedural caustic light shafts shimmering and undulating through water.
     - 4 slowly cycling ambient lighting moods (Sunlit Tropical Reef,
       Bioluminescent Twilight, Emerald Kelp Lagoon, Moonlit Midnight Porthole).
  2. Background Giants (Far Depth):
     - Gentle Manta Ray, Serene Whale Shark, and Majestic Moonfish gliding in
       the deep background with full scaled silhouettes on high-res panels.
  3. Midground Cruisers (Mid Depth):
     - Clownfish, Golden Tang, Royal Gramma, and Jade Guppy with articulated
       bodies and rhythmic fluttering tails.
  4. Tiny Schooling Fish (Foreground Depth):
     - Coordinated schools of Neon Tetras, Golden Minnows, and Green Chromis.
  5. Ambient Tank Life:
     - Swaying kelp fronds rooted in the bottom bed and rising aerator bubbles.
  6. Sub-Pixel Anti-Aliased Rendering with lean MicroPython math.

Dual Runtime Support:
  - Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
  - Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI
    truecolor terminal display.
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

SCALE_X = NUM_COLS / 11.0
SCALE_Y = NUM_ROWS / 16.0
SIZE_SCALE = (SCALE_X + SCALE_Y) * 0.5
IS_HIGH_RES = (NUM_COLS >= 20 and NUM_ROWS >= 28)

BRIGHTNESS = 0.02                # Master brightness scale (0.02 to 0.40)
TARGET_FPS = 35                  # Smooth 35 FPS ambient animation
FRAME_DELAY_MS = 28              # ~28ms per frame

# =============================================================================
# Dual Runtime: MicroPython Hardware vs Desktop ANSI Terminal Simulator
# =============================================================================
try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False


def get_pixel_index(x, y):
    """Fast lookup: x in 0..NUM_COLS-1 (left->right), y in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[y * NUM_COLS + x]


class MockNeoPixel:
    """Real-time ANSI truecolor terminal simulator for desktop testing."""
    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
        self.last_render_time = 0.0
        self.status_line = ""
        self.hud_info = ""
        self._cleaned = False
        sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def cleanup(self):
        if not self._cleaned:
            self._cleaned = True
            sys.stdout.write("\033[0m\033[?25h\033[?1049l")
            sys.stdout.flush()

    def __del__(self):
        try:
            self.cleanup()
        except Exception:
            pass

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_status(self, status, hud=""):
        self.status_line = status
        self.hud_info = hud

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.022:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: LO-FI AQUARIUM (%s: %dx%d) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS)
        ]
        if self.status_line:
            lines.append("Mood: \033[1;36m%-38s\033[0m\033[K\n" % self.status_line)
        if self.hud_info:
            lines.append("Tank: \033[1;33m%-38s\033[0m\033[K\n" % self.hud_info)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\033[K\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")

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
            row_str.append("|\033[K\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K")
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
    else:
        return int(time.time() * 1000.0)


def ticks_diff(t1, t0):
    """Compute difference between millisecond timestamps."""
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    else:
        return t1 - t0


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


# =============================================================================
# Color & Blending Math Utilities
# =============================================================================
def clamp(val, low, high):
    """Clamp a value within [low, high]."""
    return low if val < low else (high if val > high else val)


def lerp_color(c1, c2, t):
    """Linearly interpolate between two RGB tuples by factor t (0.0 to 1.0)."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def splat_pixel(frame_buf, fx, fy, r, g, b, alpha=1.0, additive=False):
    """
    Anti-aliased sub-pixel splatting onto the flat NUM_PIXELS frame buffer.
    Distributes (r, g, b) with bilinear weights across up to 4 adjacent grid pixels.
    """
    if fx < -1.0 or fx > NUM_COLS or fy < -1.0 or fy > NUM_ROWS:
        return

    x0 = int(math.floor(fx))
    y0 = int(math.floor(fy))
    wx = fx - x0
    wy = fy - y0
    omx = 1.0 - wx
    omy = 1.0 - wy

    # Unrolled bilinear splat (avoids allocating a tuple of 4 tuples per call)
    for dy, fy_w in ((0, omy), (1, wy)):
        py = y0 + dy
        if py < 0 or py >= NUM_ROWS:
            continue
        row_off = py * NUM_COLS
        for dx, fx_w in ((0, omx), (1, wx)):
            px = x0 + dx
            if px < 0 or px >= NUM_COLS:
                continue
            eff = fx_w * fy_w * alpha
            if eff <= 0.01:
                continue
            curr = frame_buf[row_off + px]
            if additive:
                nr = curr[0] + int(r * eff)
                ng = curr[1] + int(g * eff)
                nb = curr[2] + int(b * eff)
                curr[0] = 255 if nr > 255 else nr
                curr[1] = 255 if ng > 255 else ng
                curr[2] = 255 if nb > 255 else nb
            else:
                inv = 1.0 - eff
                nr = int(curr[0] * inv + r * eff)
                ng = int(curr[1] * inv + g * eff)
                nb = int(curr[2] * inv + b * eff)
                curr[0] = 0 if nr < 0 else (255 if nr > 255 else nr)
                curr[1] = 0 if ng < 0 else (255 if ng > 255 else ng)
                curr[2] = 0 if nb < 0 else (255 if nb > 255 else nb)


# =============================================================================
# Ambient Lighting Modes & Water Palette
# =============================================================================
LIGHTING_MOODS = [
    {
        "name": "Sunlit Tropical Reef",
        "desc": "Clear azure lagoon, golden caustics, and sunlit coral",
        "surface": (32, 190, 220),
        "midwater": (12, 85, 160),
        "deep": (6, 26, 65),
        "bed": (18, 22, 38),
        "caustic_col": (230, 250, 235),
        "caustic_amp": 0.28,
    },
    {
        "name": "Bioluminescent Twilight",
        "desc": "Royal sapphire water with electric cyan caustics",
        "surface": (38, 55, 140),
        "midwater": (16, 32, 92),
        "deep": (8, 14, 48),
        "bed": (14, 16, 32),
        "caustic_col": (40, 215, 245),
        "caustic_amp": 0.22,
    },
    {
        "name": "Emerald Kelp Lagoon",
        "desc": "Lush morning jade, seafoam caustics, and mossy floor",
        "surface": (28, 175, 130),
        "midwater": (10, 95, 85),
        "deep": (5, 36, 38),
        "bed": (12, 28, 24),
        "caustic_col": (195, 245, 180),
        "caustic_amp": 0.25,
    },
    {
        "name": "Moonlit Midnight Porthole",
        "desc": "Serene midnight navy, silver moonbeams, and quiet calm",
        "surface": (45, 80, 135),
        "midwater": (12, 28, 68),
        "deep": (4, 10, 32),
        "bed": (10, 14, 26),
        "caustic_col": (175, 210, 245),
        "caustic_amp": 0.20,
    },
]

MOOD_DURATION_S = 75.0        # Time between lighting mood transitions
MOOD_TRANSITION_S = 8.0       # Smooth cross-fade duration between lighting moods


class AquariumEnvironment:
    """Manages the background water column, caustics, kelp plants, and air bubbles."""
    def __init__(self):
        # Precompute trig tables per column for fast factored caustic computation
        inv_sx = 1.0 / SCALE_X
        self._sinA = tuple(math.sin(c * inv_sx * 0.72) for c in range(NUM_COLS))
        self._cosA = tuple(math.cos(c * inv_sx * 0.72) for c in range(NUM_COLS))
        self._sinC = tuple(math.sin(c * inv_sx * 0.48) for c in range(NUM_COLS))
        self._cosC = tuple(math.cos(c * inv_sx * 0.48) for c in range(NUM_COLS))

        # Precompute subtle gravel pebble luminance texture for bottom rows
        self._pebble_var = tuple(0.86 + 0.28 * ((c * 7 + 3) % 5) / 4.0 for c in range(NUM_COLS))

        # Precompute normalized row metrics
        inv_rm = 1.0 / float(max(1, NUM_ROWS - 1))
        inv_sy = 1.0 / SCALE_Y
        self._row_yn = tuple(r * inv_rm for r in range(NUM_ROWS))
        self._row_r1 = tuple(r * inv_sy * 0.35 for r in range(NUM_ROWS))
        self._row_r2 = tuple(r * inv_sy * 0.42 for r in range(NUM_ROWS))
        self._row_dw = tuple(0.25 + 0.75 * (r * inv_rm) for r in range(NUM_ROWS))
        self._row_scan = tuple(0.96 if (r % 2 == 1) else 1.0 for r in range(NUM_ROWS))

        # Kelp frond anchors: (base_col, height, phase_offset, sway_scale)
        if IS_HIGH_RES:
            self.kelp_stalks = [
                (1.0,  int(round(4.5 * SCALE_Y)), 0.0, 0.42 * SCALE_X),
                (2.4,  int(round(3.6 * SCALE_Y)), 1.2, 0.34 * SCALE_X),
                (4.2,  int(round(2.8 * SCALE_Y)), 2.5, 0.28 * SCALE_X),
                (9.2,  int(round(3.2 * SCALE_Y)), 3.4, 0.32 * SCALE_X),
                (11.0, int(round(2.6 * SCALE_Y)), 0.5, 0.28 * SCALE_X),
                (16.2, int(round(3.8 * SCALE_Y)), 2.1, 0.36 * SCALE_X),
                (18.0, int(round(5.2 * SCALE_Y)), 0.8, 0.46 * SCALE_X),
                (19.4, int(round(4.0 * SCALE_Y)), 1.9, 0.38 * SCALE_X),
            ]
        else:
            self.kelp_stalks = [
                (1, 4, 0.0, 0.40),
                (2, 3, 1.2, 0.32),
                (8, 4, 2.1, 0.38),
                (9, 5, 0.8, 0.45),
                (5, 3, 3.4, 0.30),
            ]

        # Bubble particle pool: list of [x, y, vy, wobble_freq, wobble_phase, active]
        self.bubbles = []
        self.next_bubble_time = 0.0

    def spawn_bubble(self, t):
        """Occasionally release a gentle micro-bubble from a bottom aerator."""
        roll = random.random()
        if roll < 0.50:
            aerator_x = 1.2 * SCALE_X
        elif roll < 0.90:
            aerator_x = 8.8 * SCALE_X
        else:
            aerator_x = 5.0 * SCALE_X
        aerator_x += random.uniform(-0.35, 0.35) * SCALE_X
        aerator_x = clamp(aerator_x, 0.5, NUM_COLS - 1.5)

        self.bubbles.append([
            aerator_x,
            0.5 * SCALE_Y,
            random.uniform(0.85, 1.5) * SCALE_Y,
            random.uniform(1.8, 3.2),
            random.uniform(0.0, 6.28),
            True,
        ])

    def update(self, t, dt):
        """Update environmental particles and lighting state."""
        if t >= self.next_bubble_time:
            self.spawn_bubble(t)
            if IS_HIGH_RES:
                self.next_bubble_time = t + random.uniform(0.75, 1.65)
            else:
                self.next_bubble_time = t + random.uniform(1.2, 2.6)

        surface_pop_y = NUM_ROWS - 0.4
        wobble_amp = 0.16 * SCALE_X
        for b in self.bubbles:
            if not b[5]:
                continue
            b[1] += b[2] * dt
            b[0] += math.sin(t * b[3] + b[4]) * (wobble_amp * dt)
            if b[1] >= surface_pop_y:
                b[5] = False

        self.bubbles = [b for b in self.bubbles if b[5]]

    def get_current_mood(self, t):
        """Return the active lighting mood interpolated across transitions."""
        num_moods = len(LIGHTING_MOODS)
        cycle_t = t % (MOOD_DURATION_S * num_moods)
        curr_idx = int(cycle_t // MOOD_DURATION_S)
        elapsed_in_mood = cycle_t - (curr_idx * MOOD_DURATION_S)

        curr_mood = LIGHTING_MOODS[curr_idx]
        next_mood = LIGHTING_MOODS[(curr_idx + 1) % num_moods]

        if elapsed_in_mood > (MOOD_DURATION_S - MOOD_TRANSITION_S):
            mix = (elapsed_in_mood - (MOOD_DURATION_S - MOOD_TRANSITION_S)) / MOOD_TRANSITION_S
            mix = mix * mix * (3.0 - 2.0 * mix)
            surface = lerp_color(curr_mood["surface"], next_mood["surface"], mix)
            midwater = lerp_color(curr_mood["midwater"], next_mood["midwater"], mix)
            deep = lerp_color(curr_mood["deep"], next_mood["deep"], mix)
            bed = lerp_color(curr_mood["bed"], next_mood["bed"], mix)
            caustic_col = lerp_color(curr_mood["caustic_col"], next_mood["caustic_col"], mix)
            caustic_amp = curr_mood["caustic_amp"] * (1.0 - mix) + next_mood["caustic_amp"] * mix
            mood_name = "%s -> %s" % (curr_mood["name"], next_mood["name"])
        else:
            surface = curr_mood["surface"]
            midwater = curr_mood["midwater"]
            deep = curr_mood["deep"]
            bed = curr_mood["bed"]
            caustic_col = curr_mood["caustic_col"]
            caustic_amp = curr_mood["caustic_amp"]
            mood_name = curr_mood["name"]

        return {
            "name": mood_name,
            "surface": surface,
            "midwater": midwater,
            "deep": deep,
            "bed": bed,
            "caustic_col": caustic_col,
            "caustic_amp": caustic_amp,
        }

    def render_background(self, frame_buf, t):
        """Render base water column, sunlight caustics, kelp fronds, and bubbles."""
        mood = self.get_current_mood(t)
        surf_c = mood["surface"]
        mid_c = mood["midwater"]
        deep_c = mood["deep"]
        bed_c = mood["bed"]
        c_r, c_g, c_b = mood["caustic_col"]
        caustic_amp = mood["caustic_amp"]

        sinA = self._sinA
        cosA = self._cosA
        sinC = self._sinC
        cosC = self._cosC
        pebble = self._pebble_var
        sin = math.sin
        cos = math.cos
        t1 = t * 1.15
        t2 = t * 0.85

        # 1. Base Water Column & Fast Factored Shimmering Caustics
        for r in range(NUM_ROWS):
            yn = self._row_yn[r]
            if yn <= 0.10:
                base_c = lerp_color(bed_c, deep_c, yn / 0.10)
            elif yn <= 0.53:
                base_c = lerp_color(deep_c, mid_c, (yn - 0.10) / 0.43)
            else:
                base_c = lerp_color(mid_c, surf_c, (yn - 0.53) / 0.47)

            br, bg_c, bb = base_c
            dw_amp = self._row_dw[r] * caustic_amp
            scan = self._row_scan[r]
            is_bed = (r <= (1 if IS_HIGH_RES else 0))

            B_r = self._row_r1[r] + t1
            sinB = sin(B_r)
            cosB = cos(B_r)
            D_r = self._row_r2[r] - t2
            sinD = sin(D_r)
            cosD = cos(D_r)

            row_off = r * NUM_COLS
            for c in range(NUM_COLS):
                # Exact angle-addition expansion of dual-sine caustic waves
                w1 = sinA[c] * cosB + cosA[c] * sinB
                w2 = cosC[c] * cosD + sinC[c] * sinD
                caustic = 0.5 * (w1 + w2)
                if caustic > 0.0:
                    caustic = (caustic ** 1.8) * dw_amp
                else:
                    caustic = 0.0

                p_mult = scan * (pebble[c] if is_bed else 1.0)
                cr = int((br + c_r * caustic) * p_mult)
                cg = int((bg_c + c_g * caustic) * p_mult)
                cb = int((bb + c_b * caustic) * p_mult)

                p = frame_buf[row_off + c]
                p[0] = 255 if cr > 255 else cr
                p[1] = 255 if cg > 255 else cg
                p[2] = 255 if cb > 255 else cb

        # 2. Swaying Kelp / Aquatic Plant Fronds
        inv_sy = 1.0 / SCALE_Y
        for base_c_idx, max_h, phase_off, sway_scale in self.kelp_stalks:
            max_h_f = float(max(2, max_h))
            max_h_m1 = float(max(1, max_h - 1))
            for seg_y in range(max_h):
                sway_factor = (seg_y + 1.0) / max_h_f
                stalk_x = base_c_idx + sin(t * 1.2 + phase_off + seg_y * 0.5 * inv_sy) * (sway_scale * sway_factor)
                stalk_y = float(seg_y)

                tip_t = seg_y / max_h_m1
                leaf_r = int(12 + 18 * tip_t)
                leaf_g = int(68 + 75 * tip_t)
                leaf_b = int(24 + 32 * tip_t)

                splat_pixel(frame_buf, stalk_x, stalk_y, leaf_r, leaf_g, leaf_b, alpha=0.82)
                # On high-res, add alternating gentle leaf fronds off the stalk
                if IS_HIGH_RES and seg_y >= 2 and seg_y < max_h - 1 and (seg_y % 2 == 0):
                    side = 0.65 if ((seg_y // 2) % 2 == 0) else -0.65
                    splat_pixel(frame_buf, stalk_x + side, stalk_y + 0.15,
                                leaf_r + 6, leaf_g + 16, leaf_b + 8, alpha=0.52)

        # 3. Subtle Translucent Rising Air Bubbles
        fade_in_h = 2.0 * SCALE_Y
        fade_in_base = 0.5 * SCALE_Y
        fade_out_start = NUM_ROWS - 2.5 * SCALE_Y
        pop_y = NUM_ROWS - 0.4
        for b in self.bubbles:
            bx, by = b[0], b[1]
            fade = 1.0
            if by < fade_in_h:
                fade = (by - fade_in_base) / max(0.5, fade_in_h - fade_in_base)
            elif by > fade_out_start:
                fade = max(0.0, (pop_y - by) / max(0.5, pop_y - fade_out_start))
            fade = clamp(fade, 0.0, 1.0)

            bubble_alpha = 0.45 * fade
            splat_pixel(frame_buf, bx, by, 110, 205, 235, alpha=bubble_alpha, additive=True)
            if IS_HIGH_RES:
                # Tiny specular glint on upper-left edge of high-res bubble
                splat_pixel(frame_buf, bx - 0.25, by + 0.30, 170, 235, 255, alpha=bubble_alpha * 0.55, additive=True)


# =============================================================================
# Creature 1: Background Giants (Large & Slow Majestic Fish)
# =============================================================================
GIANT_SPECIES = [
    {
        "name": "Manta Ray",
        "length": 4.5,
        "height": 2.6,
        "speed": 0.28,
        "body_color": (26, 44, 88),
        "belly_color": (58, 92, 142),
        "highlight": (95, 145, 205),
        "type": "manta",
    },
    {
        "name": "Whale Shark",
        "length": 5.6,
        "height": 2.0,
        "speed": 0.22,
        "body_color": (22, 38, 76),
        "belly_color": (46, 74, 120),
        "highlight": (120, 195, 240),
        "type": "shark",
    },
    {
        "name": "Majestic Moonfish",
        "length": 3.8,
        "height": 3.4,
        "speed": 0.32,
        "body_color": (45, 32, 85),
        "belly_color": (75, 55, 125),
        "highlight": (145, 115, 210),
        "type": "moonfish",
    },
]


class BackgroundGiant:
    """A large, slow creature that glides peacefully across the deep background."""
    def __init__(self, species_data, direction=1):
        self.species = species_data
        self.direction = direction
        self.scaled_len = species_data["length"] * SIZE_SCALE
        self.speed = species_data["speed"] * SCALE_X * random.uniform(0.85, 1.15)
        self.depth_y = random.uniform(NUM_ROWS * 0.28, NUM_ROWS * 0.72)
        self.y = self.depth_y

        if self.direction == 1:
            self.x = -self.scaled_len - 1.0
        else:
            self.x = NUM_COLS + self.scaled_len + 1.0

        self.phase_seed = random.uniform(0.0, 6.28)
        self.active = True

    def update(self, t, dt):
        """Update position and subtle vertical buoyancy glide."""
        self.x += self.direction * self.speed * dt
        self.y = self.depth_y + math.sin(t * 0.45 + self.phase_seed) * (0.55 * SCALE_Y)

        margin = self.scaled_len + 2.0
        if self.direction == 1 and self.x > NUM_COLS + margin:
            self.active = False
        elif self.direction == -1 and self.x < -margin:
            self.active = False

    def render(self, frame_buf, t):
        """Render multi-pixel giant silhouette with undulating fins and tail stroke."""
        stype = self.species["type"]
        body_c = self.species["body_color"]
        belly_c = self.species["belly_color"]
        hi_c = self.species["highlight"]
        d = self.direction
        cx = self.x
        cy = self.y
        stroke = math.sin(t * 1.6 + self.phase_seed)

        if not IS_HIGH_RES:
            # Original crisp 11x16 silhouettes
            if stype == "manta":
                wing_flap = stroke * 0.65
                splat_pixel(frame_buf, cx, cy, body_c[0], body_c[1], body_c[2], alpha=0.68)
                splat_pixel(frame_buf, cx + d * 0.8, cy, belly_c[0], belly_c[1], belly_c[2], alpha=0.72)
                splat_pixel(frame_buf, cx - d * 0.7, cy + 1.1 + wing_flap, body_c[0], body_c[1], body_c[2], alpha=0.62)
                splat_pixel(frame_buf, cx - d * 0.7, cy - 1.1 - wing_flap, belly_c[0], belly_c[1], belly_c[2], alpha=0.62)
                splat_pixel(frame_buf, cx - d * 1.4, cy + 1.4 + wing_flap * 1.2, hi_c[0], hi_c[1], hi_c[2], alpha=0.55)
                splat_pixel(frame_buf, cx - d * 1.4, cy - 1.4 - wing_flap * 1.2, hi_c[0], hi_c[1], hi_c[2], alpha=0.55)
                splat_pixel(frame_buf, cx - d * 1.8, cy + stroke * 0.3, body_c[0], body_c[1], body_c[2], alpha=0.45)

            elif stype == "shark":
                tail_wag = stroke * 0.55
                head_x = cx + d * 1.8
                splat_pixel(frame_buf, head_x, cy, belly_c[0], belly_c[1], belly_c[2], alpha=0.74)
                splat_pixel(frame_buf, cx + d * 0.6, cy + 0.3, body_c[0], body_c[1], body_c[2], alpha=0.72)
                splat_pixel(frame_buf, cx - d * 0.5, cy + 0.2, body_c[0], body_c[1], body_c[2], alpha=0.68)
                splat_pixel(frame_buf, cx + d * 0.6, cy - 0.4, belly_c[0], belly_c[1], belly_c[2], alpha=0.65)
                splat_pixel(frame_buf, cx + d * 0.2, cy + 1.1, body_c[0], body_c[1], body_c[2], alpha=0.58)
                splat_pixel(frame_buf, cx + d * 0.3, cy + 0.6, hi_c[0], hi_c[1], hi_c[2], alpha=0.65)
                splat_pixel(frame_buf, cx - d * 0.4, cy + 0.5, hi_c[0], hi_c[1], hi_c[2], alpha=0.60)
                tail_x = cx - d * 1.6
                splat_pixel(frame_buf, tail_x, cy + tail_wag * 0.5, body_c[0], body_c[1], body_c[2], alpha=0.62)
                splat_pixel(frame_buf, tail_x - d * 0.8, cy + 0.7 + tail_wag, hi_c[0], hi_c[1], hi_c[2], alpha=0.52)
                splat_pixel(frame_buf, tail_x - d * 0.8, cy - 0.7 + tail_wag, body_c[0], body_c[1], body_c[2], alpha=0.52)

            elif stype == "moonfish":
                fin_wag = stroke * 0.4
                splat_pixel(frame_buf, cx + d * 0.8, cy, belly_c[0], belly_c[1], belly_c[2], alpha=0.75)
                splat_pixel(frame_buf, cx, cy, body_c[0], body_c[1], body_c[2], alpha=0.72)
                splat_pixel(frame_buf, cx - d * 0.8, cy, body_c[0], body_c[1], body_c[2], alpha=0.65)
                splat_pixel(frame_buf, cx - d * 0.2, cy + 1.1, body_c[0], body_c[1], body_c[2], alpha=0.65)
                splat_pixel(frame_buf, cx - d * 0.4, cy + 1.8 + fin_wag, hi_c[0], hi_c[1], hi_c[2], alpha=0.55)
                splat_pixel(frame_buf, cx - d * 0.2, cy - 1.1, body_c[0], body_c[1], body_c[2], alpha=0.65)
                splat_pixel(frame_buf, cx - d * 0.4, cy - 1.8 - fin_wag, hi_c[0], hi_c[1], hi_c[2], alpha=0.55)
            return

        # Double-resolution cohesive silhouettes (21x31 / 21x32)
        if stype == "manta":
            flap = stroke * 1.15
            # Snout & central diamond fuselage
            splat_pixel(frame_buf, cx + d * 1.8, cy, belly_c[0], belly_c[1], belly_c[2], alpha=0.70)
            splat_pixel(frame_buf, cx + d * 0.9, cy, belly_c[0], belly_c[1], belly_c[2], alpha=0.74)
            splat_pixel(frame_buf, cx, cy, body_c[0], body_c[1], body_c[2], alpha=0.72)
            splat_pixel(frame_buf, cx - d * 0.9, cy, body_c[0], body_c[1], body_c[2], alpha=0.68)
            splat_pixel(frame_buf, cx - d * 1.8, cy + stroke * 0.2, body_c[0], body_c[1], body_c[2], alpha=0.60)
            # Sweeping upper & lower wings (inner -> mid -> glowing wingtips)
            splat_pixel(frame_buf, cx + d * 0.1, cy + 1.0 + flap * 0.35, body_c[0], body_c[1], body_c[2], alpha=0.68)
            splat_pixel(frame_buf, cx + d * 0.1, cy - 1.0 - flap * 0.35, belly_c[0], belly_c[1], belly_c[2], alpha=0.66)
            splat_pixel(frame_buf, cx - d * 0.8, cy + 1.9 + flap * 0.75, body_c[0], body_c[1], body_c[2], alpha=0.64)
            splat_pixel(frame_buf, cx - d * 0.8, cy - 1.9 - flap * 0.75, belly_c[0], belly_c[1], belly_c[2], alpha=0.62)
            splat_pixel(frame_buf, cx - d * 1.6, cy + 2.7 + flap * 1.15, hi_c[0], hi_c[1], hi_c[2], alpha=0.58)
            splat_pixel(frame_buf, cx - d * 1.6, cy - 2.7 - flap * 1.15, hi_c[0], hi_c[1], hi_c[2], alpha=0.56)
            # Long trailing whip tail
            splat_pixel(frame_buf, cx - d * 2.7, cy + stroke * 0.45, body_c[0], body_c[1], body_c[2], alpha=0.48)
            splat_pixel(frame_buf, cx - d * 3.5, cy + stroke * 0.70, body_c[0], body_c[1], body_c[2], alpha=0.35)

        elif stype == "shark":
            wag = stroke * 0.95
            # Broad blunt whale shark snout & gill region
            splat_pixel(frame_buf, cx + d * 3.2, cy + 0.1, belly_c[0], belly_c[1], belly_c[2], alpha=0.72)
            splat_pixel(frame_buf, cx + d * 2.2, cy + 0.4, body_c[0], body_c[1], body_c[2], alpha=0.74)
            splat_pixel(frame_buf, cx + d * 2.2, cy - 0.5, belly_c[0], belly_c[1], belly_c[2], alpha=0.68)
            # Long torso segments + pale belly
            for seg, ox in enumerate((1.1, 0.0, -1.1, -2.1)):
                splat_pixel(frame_buf, cx + d * ox, cy + 0.5, body_c[0], body_c[1], body_c[2], alpha=0.72 - seg * 0.03)
                splat_pixel(frame_buf, cx + d * ox, cy - 0.5, belly_c[0], belly_c[1], belly_c[2], alpha=0.66 - seg * 0.03)
            # Tall dorsal fin & pectoral fin
            splat_pixel(frame_buf, cx + d * 0.4, cy + 1.4, body_c[0], body_c[1], body_c[2], alpha=0.64)
            splat_pixel(frame_buf, cx + d * 0.1, cy + 2.2, body_c[0], body_c[1], body_c[2], alpha=0.52)
            splat_pixel(frame_buf, cx + d * 1.1, cy - 1.4, belly_c[0], belly_c[1], belly_c[2], alpha=0.55)
            # Bioluminescent cyan whale-shark stippling spots along dorsal ridge
            for ox in (1.4, 0.4, -0.6, -1.5):
                splat_pixel(frame_buf, cx + d * ox, cy + 0.85, hi_c[0], hi_c[1], hi_c[2], alpha=0.65)
            # Peduncle & tall forked caudal tail fin
            tx = cx - d * 3.1
            splat_pixel(frame_buf, tx, cy + wag * 0.45, body_c[0], body_c[1], body_c[2], alpha=0.64)
            splat_pixel(frame_buf, tx - d * 0.9, cy + 0.9 + wag * 0.85, body_c[0], body_c[1], body_c[2], alpha=0.58)
            splat_pixel(frame_buf, tx - d * 1.4, cy + 1.6 + wag, hi_c[0], hi_c[1], hi_c[2], alpha=0.50)
            splat_pixel(frame_buf, tx - d * 0.9, cy - 0.9 + wag * 0.85, body_c[0], body_c[1], body_c[2], alpha=0.55)

        elif stype == "moonfish":
            fin_wag = stroke * 0.70
            # Tall rounded silver-amethyst disc body
            for ox, oy, col, a in (
                (1.4,  0.0, belly_c, 0.74),
                (0.5,  0.8, body_c,  0.72),
                (0.5,  0.0, belly_c, 0.76),
                (0.5, -0.8, body_c,  0.72),
                (-0.5, 0.9, body_c,  0.70),
                (-0.5, 0.0, body_c,  0.72),
                (-0.5,-0.9, body_c,  0.70),
                (-1.4, 0.0, body_c,  0.64),
            ):
                splat_pixel(frame_buf, cx + d * ox, cy + oy, col[0], col[1], col[2], alpha=a)
            # Flowing tall dorsal & ventral fins
            splat_pixel(frame_buf, cx - d * 0.3, cy + 1.9, body_c[0], body_c[1], body_c[2], alpha=0.64)
            splat_pixel(frame_buf, cx - d * 0.7, cy + 2.9 + fin_wag * 0.7, hi_c[0], hi_c[1], hi_c[2], alpha=0.58)
            splat_pixel(frame_buf, cx - d * 1.0, cy + 3.6 + fin_wag, hi_c[0], hi_c[1], hi_c[2], alpha=0.45)
            splat_pixel(frame_buf, cx - d * 0.3, cy - 1.9, body_c[0], body_c[1], body_c[2], alpha=0.64)
            splat_pixel(frame_buf, cx - d * 0.7, cy - 2.9 - fin_wag * 0.7, hi_c[0], hi_c[1], hi_c[2], alpha=0.58)
            splat_pixel(frame_buf, cx - d * 1.0, cy - 3.6 - fin_wag, hi_c[0], hi_c[1], hi_c[2], alpha=0.45)


# =============================================================================
# Creature 2: Midground Cruisers (Solitary & Paired Vibrant Swimmers)
# =============================================================================
CRUISER_SPECIES = [
    {
        "name": "Clownfish",
        "head": (255, 115, 20),
        "body": (245, 248, 255),
        "tail": (255, 105, 15),
        "speed": 0.85,
    },
    {
        "name": "Golden Tang",
        "head": (255, 215, 30),
        "body": (245, 185, 20),
        "tail": (255, 235, 80),
        "speed": 0.95,
    },
    {
        "name": "Royal Gramma",
        "head": (185, 35, 215),
        "body": (255, 165, 25),
        "tail": (255, 200, 45),
        "speed": 1.05,
    },
    {
        "name": "Jade Guppy",
        "head": (35, 230, 140),
        "body": (20, 185, 175),
        "tail": (80, 245, 220),
        "speed": 0.75,
    },
]


class MidgroundCruiser:
    """A medium-sized fish (head, body, pulsating tail) gliding with natural strokes."""
    def __init__(self, species_data, direction=1):
        self.species = species_data
        self.direction = direction
        self.base_speed = species_data["speed"] * SCALE_X * random.uniform(0.9, 1.2)
        self.depth_y = random.uniform(NUM_ROWS * 0.19, NUM_ROWS * 0.81)
        self.y = self.depth_y

        margin = 3.0 * SIZE_SCALE
        if self.direction == 1:
            self.x = -margin
        else:
            self.x = NUM_COLS + margin

        self.phase_seed = random.uniform(0.0, 6.28)
        self.tail_phase = random.uniform(0.0, 6.28)
        self.active = True

    def update(self, t, dt):
        """Forward propulsion with periodic tail thrust pulses."""
        stroke = math.sin(t * 3.5 + self.tail_phase)
        thrust = 1.0 + 0.35 * max(0.0, stroke)

        self.x += self.direction * (self.base_speed * thrust) * dt
        self.y = self.depth_y + math.sin(t * 1.1 + self.phase_seed) * (0.42 * SCALE_Y)

        margin = 3.2 * SIZE_SCALE
        if self.direction == 1 and self.x > NUM_COLS + margin:
            self.active = False
        elif self.direction == -1 and self.x < -margin:
            self.active = False

    def render(self, frame_buf, t):
        """Render articulated fish with tail waggle (scaled to panel resolution)."""
        head_c = self.species["head"]
        body_c = self.species["body"]
        tail_c = self.species["tail"]
        d = self.direction

        stroke = math.sin(t * 3.5 + self.tail_phase)
        tail_glow = 0.70 + 0.30 * max(0.0, stroke)
        tr = int(tail_c[0] * tail_glow)
        tg = int(tail_c[1] * tail_glow)
        tb = int(tail_c[2] * tail_glow)

        if not IS_HIGH_RES:
            tail_wag_y = stroke * 0.28
            splat_pixel(frame_buf, self.x + d * 0.6, self.y, head_c[0], head_c[1], head_c[2], alpha=0.92)
            splat_pixel(frame_buf, self.x, self.y, body_c[0], body_c[1], body_c[2], alpha=0.88)
            splat_pixel(frame_buf, self.x - d * 0.7, self.y + tail_wag_y, tr, tg, tb, alpha=0.78)
        else:
            tail_wag_y = stroke * 0.48
            # Head snout
            splat_pixel(frame_buf, self.x + d * 1.15, self.y, head_c[0], head_c[1], head_c[2], alpha=0.94)
            # Fuller dorsal/ventral torso stripe
            splat_pixel(frame_buf, self.x + d * 0.25, self.y + 0.38, body_c[0], body_c[1], body_c[2], alpha=0.90)
            splat_pixel(frame_buf, self.x + d * 0.25, self.y - 0.38, body_c[0], body_c[1], body_c[2], alpha=0.86)
            # Rear flank & dorsal fin accent
            splat_pixel(frame_buf, self.x - d * 0.55, self.y, head_c[0], head_c[1], head_c[2], alpha=0.88)
            # Fluttering forked caudal tail fin
            splat_pixel(frame_buf, self.x - d * 1.35, self.y + 0.35 + tail_wag_y, tr, tg, tb, alpha=0.76)
            splat_pixel(frame_buf, self.x - d * 1.35, self.y - 0.35 + tail_wag_y, tr, tg, tb, alpha=0.76)


# =============================================================================
# Creature 3: Tiny Schooling Fish (Neon Tetras & Iridescent Minnows)
# =============================================================================
SCHOOL_PALETTES = [
    {
        "name": "Neon Tetras",
        "dorsal": (25, 215, 255),
        "ventral": (255, 38, 75),
        "tail": (180, 240, 255),
    },
    {
        "name": "Golden Minnows",
        "dorsal": (255, 220, 45),
        "ventral": (255, 110, 30),
        "tail": (255, 245, 160),
    },
    {
        "name": "Green Chromis",
        "dorsal": (45, 245, 165),
        "ventral": (20, 165, 210),
        "tail": (160, 255, 220),
    },
]


class SchoolingFish:
    """Individual tiny fish belonging to a school formation."""
    __slots__ = ("rel_x", "rel_y", "speed_var", "phase_off")

    def __init__(self, rel_x, rel_y, speed_var, phase_off):
        self.rel_x = rel_x
        self.rel_y = rel_y
        self.speed_var = speed_var
        self.phase_off = phase_off


class FishSchool:
    """
    Coordinated school of tiny iridescent fish swimming in unison
    with cohesive movement, shared alignment, and subtle undulating currents.
    """
    def __init__(self, direction=1):
        self.direction = direction
        self.palette = random.choice(SCHOOL_PALETTES)
        self.base_speed = random.uniform(1.05, 1.45) * SCALE_X
        self.depth_y = random.uniform(NUM_ROWS * 0.25, NUM_ROWS * 0.78)
        self.y = self.depth_y

        margin = 4.5 * SCALE_X
        if self.direction == 1:
            self.x = -margin
        else:
            self.x = NUM_COLS + margin

        # More tetras per school on double-resolution panels
        self.count = random.randint(7, 12) if IS_HIGH_RES else random.randint(4, 7)
        self.members = []
        for _ in range(self.count):
            ox = -self.direction * random.uniform(0.3, 2.2) * SCALE_X
            oy = random.uniform(-0.85, 0.85) * SCALE_Y
            s_var = random.uniform(0.92, 1.08)
            p_off = random.uniform(0.0, 6.28)
            self.members.append(SchoolingFish(ox, oy, s_var, p_off))

        self.swim_phase = random.uniform(0.0, 6.28)
        self.active = True

    def update(self, t, dt):
        """Unified schooling motion with subtle darting and collective wave."""
        glide = 1.0 + 0.28 * math.sin(t * 2.2 + self.swim_phase)
        self.x += self.direction * (self.base_speed * glide) * dt
        self.y = self.depth_y + math.sin(t * 0.9 + self.swim_phase) * (0.65 * SCALE_Y)

        margin = 5.0 * SCALE_X
        if self.direction == 1 and self.x > NUM_COLS + margin:
            self.active = False
        elif self.direction == -1 and self.x < -margin:
            self.active = False

    def render(self, frame_buf, t):
        """Render each tiny fish as an iridescent glowing gem."""
        dorsal_c = self.palette["dorsal"]
        ventral_c = self.palette["ventral"]
        tail_c = self.palette["tail"]
        d = self.direction
        body_s = 1.35 if IS_HIGH_RES else 1.0
        sin = math.sin
        cos = math.cos

        for fish in self.members:
            flutter_y = sin(t * 3.8 + fish.phase_off) * (0.24 if IS_HIGH_RES else 0.18)
            fx = self.x + fish.rel_x + cos(t * 2.0 + fish.phase_off) * (0.18 if IS_HIGH_RES else 0.12)
            fy = self.y + fish.rel_y + flutter_y

            splat_pixel(frame_buf, fx, fy + 0.15 * body_s, dorsal_c[0], dorsal_c[1], dorsal_c[2], alpha=0.98)
            splat_pixel(frame_buf, fx - d * 0.35 * body_s, fy - 0.20 * body_s,
                        ventral_c[0], ventral_c[1], ventral_c[2], alpha=0.88)

            tail_glow = 0.55 + 0.45 * sin(t * 5.0 + fish.phase_off)
            splat_pixel(frame_buf, fx - d * 0.70 * body_s, fy,
                        int(tail_c[0] * tail_glow),
                        int(tail_c[1] * tail_glow),
                        int(tail_c[2] * tail_glow),
                        alpha=0.60)


# =============================================================================
# Master Aquarium Director & Ecosystem Orchestrator
# =============================================================================
class AquariumDirector:
    """
    Coordinates spawning of schools, solitary cruisers, and background giants,
    simulates the living aquarium ecosystem, and renders the composed scene.
    """
    def __init__(self):
        self.env = AquariumEnvironment()

        self.giants = []
        self.cruisers = []
        self.schools = []

        self.max_giants = 2
        self.max_cruisers = 5 if IS_HIGH_RES else 3
        self.max_schools = 3 if IS_HIGH_RES else 2

        self.next_giant_time = 2.5
        self.next_cruiser_time = 0.8
        self.next_school_time = 1.8

    def update(self, t, dt):
        """Update environmental systems and spawn/animate creatures."""
        self.env.update(t, dt)

        # 1. Spawn Background Giants
        if t >= self.next_giant_time:
            if len(self.giants) < self.max_giants:
                species = random.choice(GIANT_SPECIES)
                direction = random.choice([-1, 1])
                self.giants.append(BackgroundGiant(species, direction))
            self.next_giant_time = t + random.uniform(16.0, 28.0)

        # 2. Spawn Midground Cruisers
        if t >= self.next_cruiser_time:
            if len(self.cruisers) < self.max_cruisers:
                species = random.choice(CRUISER_SPECIES)
                direction = random.choice([-1, 1])
                self.cruisers.append(MidgroundCruiser(species, direction))
            self.next_cruiser_time = t + (random.uniform(4.5, 9.5) if IS_HIGH_RES else random.uniform(7.0, 14.0))

        # 3. Spawn Tiny Schools
        if t >= self.next_school_time:
            if len(self.schools) < self.max_schools:
                direction = random.choice([-1, 1])
                self.schools.append(FishSchool(direction))
            self.next_school_time = t + (random.uniform(8.0, 16.0) if IS_HIGH_RES else random.uniform(11.0, 20.0))

        for g in self.giants:
            g.update(t, dt)
        self.giants = [g for g in self.giants if g.active]

        for c in self.cruisers:
            c.update(t, dt)
        self.cruisers = [c for c in self.cruisers if c.active]

        for s in self.schools:
            s.update(t, dt)
        self.schools = [s for s in self.schools if s.active]

    def render(self, frame_buf, t):
        """Render scene in realistic back-to-front depth layers."""
        self.env.render_background(frame_buf, t)
        for g in self.giants:
            g.render(frame_buf, t)
        for c in self.cruisers:
            c.render(frame_buf, t)
        for s in self.schools:
            s.render(frame_buf, t)

    def get_status_strings(self, t, fps):
        """Generate descriptive status and HUD telemetry for terminal display."""
        mood = self.env.get_current_mood(t)

        creature_parts = []
        if self.giants:
            names = ", ".join(g.species["name"] for g in self.giants)
            creature_parts.append("Giant: %s" % names)
        if self.schools:
            total_fish = sum(s.count for s in self.schools)
            s_name = self.schools[0].palette["name"]
            creature_parts.append("School: %d %s" % (total_fish, s_name))
        if self.cruisers:
            names = ", ".join(c.species["name"] for c in self.cruisers)
            creature_parts.append("Cruiser: %s" % names)

        if not creature_parts:
            tank_str = "Quiet Water | %d Bubbles | %d FPS" % (len(self.env.bubbles), fps)
        else:
            tank_str = "%s | %d FPS" % (" | ".join(creature_parts), fps)

        return mood["name"], tank_str


# =============================================================================
# Main Simulation Engine & Render Loop
# =============================================================================
def main():
    if IS_MICROPYTHON:
        print(
            "Starting Lumitron: Aquarium (%s: %dx%d visible, %d LEDs) on GP%d..."
            % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, PIN_NUM)
        )
    clear_strip()

    frame_buf = [[0, 0, 0] for _ in range(NUM_PIXELS)]
    director = AquariumDirector()

    start_ticks = ticks_ms()
    last_ticks = start_ticks
    fps_timer = start_ticks
    fps_count = 0
    current_fps = TARGET_FPS

    idx_flat = IDX_FLAT
    pixels = np
    b_scale = BRIGHTNESS

    try:
        while True:
            frame_start = ticks_ms()
            dt_ms = ticks_diff(frame_start, last_ticks)
            if dt_ms <= 0:
                dt_ms = FRAME_DELAY_MS
            elif dt_ms > 250:
                dt_ms = 250
            last_ticks = frame_start
            dt = dt_ms / 1000.0

            fps_count += 1
            if ticks_diff(frame_start, fps_timer) >= 1000:
                current_fps = fps_count
                fps_count = 0
                fps_timer = frame_start

            elapsed_s = ticks_diff(frame_start, start_ticks) / 1000.0

            director.update(elapsed_s, dt)
            director.render(frame_buf, elapsed_s)

            for p_idx in range(NUM_PIXELS):
                c = frame_buf[p_idx]
                pixels[idx_flat[p_idx]] = (
                    int(c[0] * b_scale),
                    int(c[1] * b_scale),
                    int(c[2] * b_scale),
                )

            if not IS_MICROPYTHON and hasattr(np, "set_status"):
                mood_str, tank_str = director.get_status_strings(elapsed_s, current_fps)
                np.set_status(mood_str, tank_str)

            np.write()
            elapsed_ms = ticks_diff(ticks_ms(), frame_start)
            wait_ms = FRAME_DELAY_MS - elapsed_ms
            if wait_ms > 0:
                sleep_ms(wait_ms)

    except KeyboardInterrupt:
        pass
    finally:
        clear_strip()
        if not IS_MICROPYTHON and hasattr(np, "cleanup"):
            np.cleanup()
        print("\nAquarium simulation stopped. Matrix cleared.")


if __name__ == "__main__":
    main()
