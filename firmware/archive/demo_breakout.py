"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_breakout.py: Autonomous Breakout Spectator Mode & Matrix Arcade Engine

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).

Supports all panel profiles:
- 11x16: Classic 3px paddle, dense 3-5 row formations, agile arcade pace.
- 21x31 / 21x32: Wide 5px dual-cannon paddle, rich high-res pixel-art brick
  formations (Space Invader, Diamond Citadel, Imperial Fortress, Reactor Core),
  scaled ball/laser sub-stepping, 5x5 TNT blasts, and deep hyperspace warps.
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
TARGET_FPS = 35                  # Smooth 35 FPS arcade physics & particle updates
FRAME_DELAY_MS = 28              # ~28ms per frame

# Resolution-adaptive geometry and physics scaling
SCALE_X = NUM_COLS / 11.0
SCALE_Y = NUM_ROWS / 16.0
SPEED_SCALE = 0.5 * (SCALE_X + SCALE_Y)
IS_HIRES = (NUM_COLS >= 18 and NUM_ROWS >= 28)

CENTER_X = (NUM_COLS - 1) * 0.5
PADDLE_HOME_Y = 2.0 if IS_HIRES else 1.0
PADDLE_HALF_W = 2 if IS_HIRES else 1
PADDLE_HIT_HALF = 2.5 if IS_HIRES else 1.5
PADDLE_MIN_X = float(PADDLE_HALF_W)
PADDLE_MAX_X = float(NUM_COLS - 1 - PADDLE_HALF_W)

BALL_INIT_VX = 0.18 * SCALE_X
BALL_INIT_VY = 0.28 * SCALE_Y
BALL_MAX_VX = 0.34 * SCALE_X
BALL_MIN_VY = 0.22 * SCALE_Y
BALL_MAX_VY = 0.42 * SCALE_Y
BALL_LAUNCH_VY = 0.35 * SCALE_Y
BALL_TRAIL_LEN = 4 if IS_HIRES else 2

TNT_RADIUS = 2 if IS_HIRES else 1
ACID_RADIUS = 4 if IS_HIRES else 2
MAX_PARTICLES = 60 if IS_HIRES else 35
FORMATION_TOP_Y = (NUM_ROWS - 3) if IS_HIRES else (NUM_ROWS - 3)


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
        self.status_line = "Breakout Ready"
        self.hud_info = ""
        self._cleaned = False
        sys.stdout.write("\033[?1049h\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def cleanup(self):
        if not self._cleaned:
            self._cleaned = True
            sys.stdout.write("\033[0m\033[?25h\033[?1049l\n")
            sys.stdout.flush()

    def __del__(self):
        self.cleanup()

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
            "\033[H=== LUMITRON: BREAKOUT (%s: %dx%d, %s) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.status_line:
            lines.append("State: \033[1;33m%-52s\033[0m\033[K\n" % self.status_line)
        if self.hud_info:
            lines.append("Stats: \033[1;32m%-52s\033[0m\033[K\n" % self.hud_info)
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
        lines.append("Press Ctrl+C to exit simulation.\033[K")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


# Initialize hardware NeoPixel strip or terminal simulator
if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)


def clear_strip():
    """Turn off all physical LEDs (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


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


# =============================================================================
# Color Helpers & Fast Math
# =============================================================================
def clamp(val, low, high):
    return low if val < low else (high if val > high else val)


def blend_colors(c1, c2, ratio):
    """Linearly blend between two (r, g, b) colors with ratio 0.0..1.0."""
    r = int(c1[0] + (c2[0] - c1[0]) * ratio)
    g = int(c1[1] + (c2[1] - c1[1]) * ratio)
    b = int(c1[2] + (c2[2] - c1[2]) * ratio)
    return (clamp(r, 0, 255), clamp(g, 0, 255), clamp(b, 0, 255))


def scale_color(color, factor):
    """Scale color brightness by float factor."""
    return (
        clamp(int(color[0] * factor), 0, 255),
        clamp(int(color[1] * factor), 0, 255),
        clamp(int(color[2] * factor), 0, 255),
    )


def add_colors(c1, c2):
    """Additive color blending with saturation clamping."""
    return (
        min(255, c1[0] + c2[0]),
        min(255, c1[1] + c2[1]),
        min(255, c1[2] + c2[2]),
    )


def hsv_to_rgb(h, s, v):
    """Hue [0..360], Saturation [0..1], Value [0..1] to RGB (0..255)."""
    h = h % 360
    c = v * s
    x = c * (1.0 - abs((h / 60.0) % 2.0 - 1.0))
    m = v - c
    if h < 60:
        rp, gp, bp = c, x, 0.0
    elif h < 120:
        rp, gp, bp = x, c, 0.0
    elif h < 180:
        rp, gp, bp = 0.0, c, x
    elif h < 240:
        rp, gp, bp = 0.0, x, c
    elif h < 300:
        rp, gp, bp = x, 0.0, c
    else:
        rp, gp, bp = c, 0.0, x
    return (
        int((rp + m) * 255),
        int((gp + m) * 255),
        int((bp + m) * 255),
    )


# =============================================================================
# Block Types & Visual Definitions
# =============================================================================
BLOCK_NORMAL = 0       # 1 hit, standard theme color
BLOCK_ARMOR = 1        # 2 hits, changes color on 1st hit
BLOCK_TNT = 2          # 1 hit, blast explosion damaging neighbors
BLOCK_ACID = 3         # 1 hit, vertical melt splash + acid ball boost
BLOCK_MULTIBALL = 4    # 1 hit, spawns 2 extra balls immediately
BLOCK_LASER = 5        # 1 hit, paddle laser blaster cannon
BLOCK_CATCH = 6        # 1 hit, sticky catch & tactical launch
BLOCK_FIRE = 7         # 1 hit, piercing fireball mode
BLOCK_MYSTERY = 8      # 1 hit, iridescent rainbow shifter with random prize

# Relative bands for moving block layers
SWAY_MIN_Y = (FORMATION_TOP_Y - 5) if IS_HIRES else 10
SWAY_MAX_Y = (FORMATION_TOP_Y - 2) if IS_HIRES else 12
CONVOY_MIN_Y = (FORMATION_TOP_Y - 3) if IS_HIRES else 12
CONVOY_MAX_Y = (FORMATION_TOP_Y - 1) if IS_HIRES else 13
WAVE_MIN_Y = int(NUM_ROWS * 0.36)


class Block:
    """Breakout block instance with position, health, and dynamic animation."""
    def __init__(self, x, y, btype=BLOCK_NORMAL, hp=1, color=(255, 255, 255)):
        self.base_x = float(x)
        self.base_y = float(y)
        self.x = int(x)
        self.y = int(y)
        self.btype = btype
        self.hp = hp
        self.max_hp = hp
        self.base_color = color
        self.color = color
        self.phase = random.random() * math.pi * 2.0

    def update_motion(self, frame_count, motion_mode):
        """Update block position if level has moving layers/blocks."""
        if motion_mode == "sway_row":
            by_i = int(self.base_y)
            if SWAY_MIN_Y <= by_i <= SWAY_MAX_Y:
                amp = 1.8 if IS_HIRES else 1.4
                offset = math.sin(frame_count * 0.07 + self.base_y * (0.6 if IS_HIRES else 1.0)) * amp
                self.x = clamp(int(round(self.base_x + offset)), 0, NUM_COLS - 1)
        elif motion_mode == "convoy":
            by_i = int(self.base_y)
            if CONVOY_MIN_Y <= by_i <= CONVOY_MAX_Y:
                shift = int((frame_count * 0.12 * SCALE_X) % NUM_COLS)
                self.x = int((self.base_x + shift) % NUM_COLS)
        elif motion_mode == "wave_pulse":
            offset = math.sin(frame_count * 0.08 + self.base_x * (0.5 / SCALE_X)) * (0.7 * SCALE_Y)
            self.y = clamp(int(round(self.base_y + offset)), WAVE_MIN_Y, NUM_ROWS - 1)
        else:
            self.x = int(self.base_x)
            self.y = int(self.base_y)

    def get_render_color(self, frame_count):
        """Compute vibrant display color with pulsing and special indicators."""
        if self.btype == BLOCK_TNT:
            pulse = (math.sin(frame_count * 0.28 + self.phase) + 1.0) * 0.5
            return blend_colors((255, 40, 0), (255, 230, 40), pulse)
        elif self.btype == BLOCK_ACID:
            pulse = (math.sin(frame_count * 0.25 + self.phase) + 1.0) * 0.5
            return blend_colors((50, 255, 30), (180, 255, 80), pulse)
        elif self.btype == BLOCK_MULTIBALL:
            pulse = (math.sin(frame_count * 0.32 + self.phase) + 1.0) * 0.5
            return blend_colors((0, 190, 255), (220, 250, 255), pulse)
        elif self.btype == BLOCK_LASER:
            pulse = (math.sin(frame_count * 0.30 + self.phase) + 1.0) * 0.5
            return blend_colors((255, 20, 180), (255, 120, 240), pulse)
        elif self.btype == BLOCK_CATCH:
            pulse = (math.sin(frame_count * 0.26 + self.phase) + 1.0) * 0.5
            return blend_colors((255, 170, 0), (255, 240, 100), pulse)
        elif self.btype == BLOCK_FIRE:
            pulse = (math.sin(frame_count * 0.35 + self.phase) + 1.0) * 0.5
            return blend_colors((255, 60, 0), (255, 210, 20), pulse)
        elif self.btype == BLOCK_MYSTERY:
            hue = (frame_count * 9 + int(self.phase * 50)) % 360
            return hsv_to_rgb(hue, 0.95, 1.0)
        elif self.btype == BLOCK_ARMOR:
            if self.hp > 1:
                return (240, 240, 255)
            else:
                return scale_color(self.base_color, 0.75)
        else:
            return self.base_color


# =============================================================================
# Ball Physics & State
# =============================================================================
BALL_NORMAL = 0
BALL_FIRE = 1
BALL_ACID = 2


class Ball:
    """Continuous floating-point ball physics with trails and power effects."""
    def __init__(self, x=None, y=None, vx=None, vy=None, mode=BALL_NORMAL):
        self.x = float(CENTER_X if x is None else x)
        self.y = float((PADDLE_HOME_Y + 1.0) if y is None else y)
        self.vx = float(BALL_INIT_VX if vx is None else vx)
        self.vy = float(BALL_INIT_VY if vy is None else vy)
        self.mode = mode
        self.mode_timer = 0
        self.trail = []
        self.caught = False
        self.catch_offset = 0.0

    def set_mode(self, mode, duration_frames=180):
        self.mode = mode
        self.mode_timer = duration_frames

    def update_timers(self):
        if self.mode_timer > 0:
            self.mode_timer -= 1
            if self.mode_timer == 0:
                self.mode = BALL_NORMAL


# =============================================================================
# Particle System & Visual FX
# =============================================================================
class Particle:
    """Floating spark / blast particle with momentum, gravity, and color fade."""
    def __init__(self, x, y, vx, vy, color, life=14):
        self.x = float(x)
        self.y = float(y)
        self.vx = float(vx)
        self.vy = float(vy)
        self.color = color
        self.life = life
        self.max_life = life

    def update(self):
        self.x += self.vx
        self.y += self.vy
        self.vy -= 0.012 * SCALE_Y
        self.vx *= 0.94
        self.life -= 1


class LaserBeam:
    """Vertical laser pulse fired by paddle blaster."""
    def __init__(self, col, y=None, vy=None):
        self.col = int(col)
        self.y = float((PADDLE_HOME_Y + 0.8) if y is None else y)
        self.vy = float((0.9 * SCALE_Y) if vy is None else vy)
        self.active = True


# =============================================================================
# Level Themes & Layout Architectures
# =============================================================================
LEVEL_ARCHETYPES = [
    {
        "id": "cyber_neon",
        "name": "CYBER NEON GRID",
        "bg_style": "matrix_scan",
        "motion": "static",
        "theme_colors": [(0, 240, 255), (255, 30, 160), (255, 200, 0)],
        "description": "High-tech neon vault with multi-ball core & corner TNT",
    },
    {
        "id": "sunset_synthwave",
        "name": "SUNSET SYNTHWAVE",
        "bg_style": "sunset_glow",
        "motion": "sway_row",
        "theme_colors": [(255, 50, 110), (255, 120, 20), (240, 220, 40), (140, 40, 255)],
        "description": "Harmonic swaying rows over retro synthwave horizon",
    },
    {
        "id": "toxic_reactor",
        "name": "TOXIC REACTOR CORE",
        "bg_style": "toxic_mists",
        "motion": "static",
        "theme_colors": [(60, 255, 40), (160, 255, 20), (30, 210, 140)],
        "description": "Reinforced containment vault with central acid core",
    },
    {
        "id": "invader_convoy",
        "name": "INVADER MARCH",
        "bg_style": "cosmic_stars",
        "motion": "convoy",
        "theme_colors": [(0, 255, 180), (180, 50, 255), (0, 180, 255)],
        "description": "Marching convoy of alien battlement blocks",
    },
    {
        "id": "magma_chamber",
        "name": "MOLTEN MAGMA FORGE",
        "bg_style": "volcanic_embers",
        "motion": "wave_pulse",
        "theme_colors": [(255, 40, 0), (255, 110, 0), (255, 190, 20)],
        "description": "Harmonic pulsing furnace with piercing Fireball blocks",
    },
    {
        "id": "diamond_matrix",
        "name": "DIAMOND CITADEL",
        "bg_style": "ocean_caustics",
        "motion": "static",
        "theme_colors": [(220, 250, 255), (0, 200, 255), (0, 120, 255)],
        "description": "Crystalline diamond layout with catch-and-release cores",
    },
    {
        "id": "royal_fortress",
        "name": "IMPERIAL FORTRESS",
        "bg_style": "aurora_wave",
        "motion": "sway_row",
        "theme_colors": [(255, 190, 0), (180, 40, 255), (255, 60, 140)],
        "description": "Heavy armor battlements with explosive chain reactions",
    },
    {
        "id": "quantum_chaos",
        "name": "QUANTUM PRISM",
        "bg_style": "quantum_grid",
        "motion": "convoy",
        "theme_colors": [(255, 50, 50), (50, 255, 50), (50, 150, 255), (255, 220, 50)],
        "description": "Chaotic moving conveyors loaded with all powerups",
    },
]


def _generate_hires_blocks(layout_type, colors):
    """High-resolution 21x31 / 21x32 brick formations (~55-85 bricks each)."""
    blocks = []
    top_y = FORMATION_TOP_Y
    cx = NUM_COLS // 2  # 10 on 21-wide

    if layout_type == "cyber_neon":
        # 5 vibrant terraced neon rows with TNT corners, dual lasers, and multiball core
        for dy in range(5):
            y = top_y - 4 + dy
            c = colors[dy % len(colors)]
            margin = 1 if dy in (0, 4) else 0
            for x in range(margin, NUM_COLS - margin):
                if dy == 2 and x in (cx - 4, cx + 4):
                    continue
                btype = BLOCK_NORMAL
                hp = 1
                if dy == 4 and (x == margin or x == NUM_COLS - 1 - margin):
                    btype = BLOCK_TNT
                elif dy == 2 and x in (cx - 1, cx + 1):
                    btype = BLOCK_MULTIBALL
                elif dy == 0 and x in (cx - 5, cx + 5):
                    btype = BLOCK_LASER
                elif dy == 3 and x == cx:
                    btype = BLOCK_MYSTERY
                blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "sunset_synthwave":
        # Sweeping chevron wave across 7 rows
        for dy in range(7):
            y = top_y - 6 + dy
            c = colors[dy % len(colors)]
            for x in range(NUM_COLS):
                dist = abs(x - cx)
                band_hi = top_y - (dist // 2)
                band_lo = band_hi - 3
                if band_lo <= y <= band_hi:
                    btype = BLOCK_NORMAL
                    if y == top_y and x == cx:
                        btype = BLOCK_FIRE
                    elif y == top_y - 2 and x in (cx - 4, cx + 4):
                        btype = BLOCK_TNT
                    elif y == band_lo and x in (2, NUM_COLS - 3):
                        btype = BLOCK_CATCH
                    elif y == top_y - 3 and x == cx:
                        btype = BLOCK_MULTIBALL
                    blocks.append(Block(x, y, btype, 1, c))

    elif layout_type == "toxic_reactor":
        # Armored double containment shell around acid & multiball reactor core
        y0 = top_y - 6
        for y in range(y0, top_y + 1):
            c = colors[(y - y0) % len(colors)]
            for x in range(2, NUM_COLS - 2):
                dx = abs(x - cx)
                dy = abs(y - (top_y - 3))
                if dx <= 2 and dy <= 1:
                    btype = BLOCK_ACID if (dx == 0 or dy == 0) else BLOCK_MULTIBALL
                    hp = 1
                elif x in (2, NUM_COLS - 3) or y in (y0, top_y):
                    if (x + y) % 2 == 0:
                        btype = BLOCK_ARMOR
                        hp = 2
                    else:
                        btype = BLOCK_NORMAL
                        hp = 1
                elif dx == 4 and dy == 0:
                    btype = BLOCK_TNT
                    hp = 1
                else:
                    if (x + y) % 3 == 0:
                        continue
                    btype = BLOCK_NORMAL
                    hp = 1
                blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "invader_convoy":
        # Crisp 15x7 Space Invader pixel-art silhouette centered in 21-wide grid
        invader_hires = [
            "000100000001000",
            "000010000010000",
            "000111111111000",
            "001101111101100",
            "011111111111110",
            "110111111111011",
            "100100000001001",
        ]
        x_off = (NUM_COLS - len(invader_hires[0])) // 2
        for row_idx, row_str in enumerate(invader_hires):
            y = top_y - row_idx
            c = colors[row_idx % len(colors)]
            for dx, ch in enumerate(row_str):
                if ch == "1":
                    x = x_off + dx
                    btype = BLOCK_NORMAL
                    if row_idx == 3 and x == cx:
                        btype = BLOCK_LASER
                    elif row_idx == 4 and x in (cx - 3, cx + 3):
                        btype = BLOCK_MULTIBALL
                    elif row_idx == 5 and (dx == 0 or dx == len(row_str) - 1):
                        btype = BLOCK_TNT
                    elif row_idx == 2 and x == cx:
                        btype = BLOCK_MYSTERY
                    blocks.append(Block(x, y, btype, 1, c))

    elif layout_type == "magma_chamber":
        # Volcanic cathedral pillars & molten arch
        y0 = top_y - 6
        for y in range(y0, top_y + 1):
            c = colors[(y - y0) % len(colors)]
            for x in range(NUM_COLS):
                is_roof = (y == top_y)
                is_mid_arch = (y == top_y - 3 and x % 2 == 0)
                is_pillar = x in (1, 2, cx - 4, cx, cx + 4, NUM_COLS - 3, NUM_COLS - 2)
                if is_roof or is_mid_arch or is_pillar:
                    btype = BLOCK_NORMAL
                    hp = 1
                    if y == top_y and x == cx:
                        btype = BLOCK_FIRE
                    elif y == top_y - 3 and x in (2, NUM_COLS - 3):
                        btype = BLOCK_TNT
                    elif y == y0 and x in (cx - 4, cx + 4):
                        btype = BLOCK_CATCH
                    elif y == top_y - 2 and x == cx:
                        btype = BLOCK_MULTIBALL
                    blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "diamond_matrix":
        # Grand crystalline diamond centered at (cx, top_y - 4)
        cy = top_y - 4
        for y in range(cy - 4, cy + 5):
            c = colors[(y - (cy - 4)) % len(colors)]
            for x in range(NUM_COLS):
                m = abs(x - cx) // 2 + abs(y - cy)
                if abs(x - cx) + abs(y - cy) <= 6 and y <= NUM_ROWS - 2:
                    dist = abs(x - cx) + abs(y - cy)
                    if dist == 0:
                        btype = BLOCK_MULTIBALL
                        hp = 1
                    elif dist == 2 and (x == cx or y == cy):
                        btype = BLOCK_LASER if y == cy else BLOCK_CATCH
                        hp = 1
                    elif dist == 1:
                        btype = BLOCK_ARMOR
                        hp = 2
                    elif dist == 6 and (x == cx or y == cy):
                        btype = BLOCK_TNT
                        hp = 1
                    else:
                        btype = BLOCK_NORMAL
                        hp = 1
                    blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "royal_fortress":
        # Multi-tier armored battlements with explosive core
        y0 = top_y - 6
        for y in range(y0, top_y + 1):
            c = colors[(y - y0) % len(colors)]
            for x in range(NUM_COLS):
                if (x + y) % 2 == 0:
                    btype = BLOCK_ARMOR if y >= top_y - 2 else BLOCK_NORMAL
                    hp = 2 if btype == BLOCK_ARMOR else 1
                    if x in (cx - 3, cx + 3) and y == top_y - 3:
                        btype = BLOCK_TNT
                        hp = 1
                    elif x == cx and y == top_y - 4:
                        btype = BLOCK_MULTIBALL
                        hp = 1
                    elif x in (3, NUM_COLS - 4) and y == y0:
                        btype = BLOCK_MYSTERY
                        hp = 1
                    elif x == cx and y == top_y:
                        btype = BLOCK_LASER
                        hp = 1
                    blocks.append(Block(x, y, btype, hp, c))

    else:  # quantum_chaos
        powerup_pool = [
            BLOCK_TNT, BLOCK_ACID, BLOCK_MULTIBALL,
            BLOCK_LASER, BLOCK_CATCH, BLOCK_FIRE, BLOCK_MYSTERY,
        ]
        y0 = top_y - 6
        for y in range(y0, top_y + 1):
            c = colors[(y - y0) % len(colors)]
            for x in range(NUM_COLS):
                if (x * 3 + y) % 2 == 0:
                    if random.random() < 0.30:
                        btype = random.choice(powerup_pool)
                    else:
                        btype = BLOCK_NORMAL
                    blocks.append(Block(x, y, btype, 1, c))

    return blocks


def generate_level_blocks(level_index):
    """Procedurally assemble blocks for the given level configuration."""
    archetype = LEVEL_ARCHETYPES[level_index % len(LEVEL_ARCHETYPES)]
    colors = archetype["theme_colors"]
    layout_type = archetype["id"]

    if IS_HIRES:
        return archetype, _generate_hires_blocks(layout_type, colors)

    blocks = []
    if layout_type == "cyber_neon":
        for y in range(11, 14):
            c = colors[y - 11]
            for x in range(NUM_COLS):
                btype = BLOCK_NORMAL
                hp = 1
                if y == 13 and (x == 0 or x == NUM_COLS - 1):
                    btype = BLOCK_TNT
                elif y == 12 and x == 5:
                    btype = BLOCK_MULTIBALL
                elif y == 11 and (x == 2 or x == 8):
                    btype = BLOCK_LASER
                blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "sunset_synthwave":
        for y in range(10, 14):
            c = colors[(y - 10) % len(colors)]
            for x in range(NUM_COLS):
                dist = abs(x - 5)
                if (14 - dist) >= y >= (11 - dist):
                    btype = BLOCK_NORMAL
                    if y == 13 and x == 5:
                        btype = BLOCK_FIRE
                    elif y == 11 and (x == 1 or x == 9):
                        btype = BLOCK_CATCH
                    blocks.append(Block(x, y, btype, 1, c))

    elif layout_type == "toxic_reactor":
        for y in range(10, 14):
            c = colors[(y - 10) % len(colors)]
            for x in range(1, NUM_COLS - 1):
                if x in (4, 5, 6) and y in (11, 12):
                    btype = BLOCK_ACID if (x == 5 and y == 11) else BLOCK_MULTIBALL
                    hp = 1
                elif x in (1, NUM_COLS - 2) or y in (10, 13):
                    btype = BLOCK_ARMOR
                    hp = 2
                else:
                    btype = BLOCK_NORMAL
                    hp = 1
                blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "invader_convoy":
        invader_map = [
            [0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0],
            [0, 1, 0, 1, 1, 1, 1, 1, 0, 1, 0],
            [1, 1, 1, 0, 1, 1, 1, 0, 1, 1, 1],
            [1, 0, 1, 1, 1, 1, 1, 1, 1, 0, 1],
        ]
        for row_idx, row in enumerate(invader_map):
            y = 13 - row_idx
            c = colors[row_idx % len(colors)]
            for x, val in enumerate(row):
                if val == 1 and x < NUM_COLS:
                    btype = BLOCK_NORMAL
                    if y == 11 and x == 5:
                        btype = BLOCK_LASER
                    elif y == 10 and (x == 0 or x == NUM_COLS - 1):
                        btype = BLOCK_TNT
                    blocks.append(Block(x, y, btype, 1, c))

    elif layout_type == "magma_chamber":
        for y in range(9, 14):
            c = colors[(y - 9) % len(colors)]
            for x in range(NUM_COLS):
                if y == 13 or x in (0, 1, 5, 9, 10) or y == 11:
                    btype = BLOCK_NORMAL
                    hp = 1
                    if y == 13 and x == 5:
                        btype = BLOCK_FIRE
                    elif y == 11 and (x == 0 or x == NUM_COLS - 1):
                        btype = BLOCK_TNT
                    elif y == 9 and x in (1, 9):
                        btype = BLOCK_CATCH
                    blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "diamond_matrix":
        for y in range(9, 15):
            c = colors[(y - 9) % len(colors)]
            for x in range(NUM_COLS):
                manhattan = abs(x - 5) + abs(y - 12)
                if manhattan <= 3:
                    if manhattan == 0:
                        btype = BLOCK_MULTIBALL
                        hp = 1
                    elif manhattan == 1:
                        btype = BLOCK_ARMOR
                        hp = 2
                    else:
                        btype = BLOCK_NORMAL
                        hp = 1
                    blocks.append(Block(x, y, btype, hp, c))

    elif layout_type == "royal_fortress":
        for y in range(10, 14):
            c = colors[(y - 10) % len(colors)]
            for x in range(NUM_COLS):
                if (x + y) % 2 == 0:
                    btype = BLOCK_ARMOR if y >= 12 else BLOCK_NORMAL
                    hp = 2 if btype == BLOCK_ARMOR else 1
                    if x == 5 and y == 11:
                        btype = BLOCK_TNT
                    elif (x == 2 or x == 8) and y == 10:
                        btype = BLOCK_MYSTERY
                    blocks.append(Block(x, y, btype, hp, c))

    else:  # quantum_chaos
        powerup_pool = [
            BLOCK_TNT, BLOCK_ACID, BLOCK_MULTIBALL,
            BLOCK_LASER, BLOCK_CATCH, BLOCK_FIRE, BLOCK_MYSTERY,
        ]
        for y in range(10, 14):
            c = colors[(y - 10) % len(colors)]
            for x in range(NUM_COLS):
                if (x * 3 + y) % 2 == 0:
                    if random.random() < 0.35:
                        btype = random.choice(powerup_pool)
                    else:
                        btype = BLOCK_NORMAL
                    blocks.append(Block(x, y, btype, 1, c))

    return archetype, blocks


# =============================================================================
# Procedural Subtle Background Generator (O(W+H) trig per frame for MicroPython)
# =============================================================================
def render_ambient_background(matrix, frame_count, bg_style):
    """
    Fill visible pixels with dim, atmospheric, slowly changing background lighting.
    Only touches visible indices via IDX_FLAT so sacrificial LEDs remain dark.
    """
    t = frame_count * 0.04
    idx_flat = IDX_FLAT
    br = BRIGHTNESS
    inv_sx = 1.0 / SCALE_X
    inv_sy = 1.0 / SCALE_Y

    if bg_style == "matrix_scan":
        shift = int(t * 1.5 * SCALE_Y)
        for row in range(NUM_ROWS):
            scan = (row - shift) % NUM_ROWS
            lum = 6 if scan == 0 else 1
            col_rgb = (0, int((lum + 1) * br), int((lum + 2) * br))
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                matrix[idx_flat[row_off + col]] = col_rgb

    elif bg_style == "sunset_glow":
        col_pulse = [int(math.sin(t + x * 0.4 * inv_sx)) for x in range(NUM_COLS)]
        horizon_rows = NUM_ROWS * 0.375
        for row in range(NUM_ROWS):
            horizon = clamp(int((horizon_rows - row) * (1.2 * inv_sy)), 0, 5)
            b_val = int(clamp(int(row * 0.3 * inv_sy), 1, 5) * br)
            g_val = int(1 * br)
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                r_val = int(clamp(horizon + col_pulse[col], 1, 7) * br)
                matrix[idx_flat[row_off + col]] = (r_val, g_val, b_val)

    elif bg_style == "toxic_mists":
        sin_x = [math.sin(x * 0.5 * inv_sx + t * 0.7) for x in range(NUM_COLS)]
        cos_y = [math.cos(y * 0.6 * inv_sy - t * 0.5) for y in range(NUM_ROWS)]
        b_val = int(1 * br)
        for row in range(NUM_ROWS):
            cy = cos_y[row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                lum = clamp(int((sin_x[col] + cy + 2.0) * 1.4), 1, 6)
                matrix[idx_flat[row_off + col]] = (0, int((lum + 2) * br), b_val)

    elif bg_style == "cosmic_stars":
        twinkle_x = [int((math.sin(t * 2.0 + x) + 1.0) * 2.5) for x in range(NUM_COLS)]
        base_c = (0, 0, int(2 * br))
        for row in range(NUM_ROWS):
            row_off = row * NUM_COLS
            ry = row * 59
            for col in range(NUM_COLS):
                if (col * 37 + ry) % 31 == 7:
                    tw = twinkle_x[col]
                    matrix[idx_flat[row_off + col]] = (
                        int(tw * br), int(tw * br), int((tw + 2) * br)
                    )
                else:
                    matrix[idx_flat[row_off + col]] = base_c

    elif bg_style == "volcanic_embers":
        shift = int(t * 1.8 * SCALE_Y)
        for row in range(NUM_ROWS):
            row_off = row * NUM_COLS
            r_shift = row + shift
            for col in range(NUM_COLS):
                ember = (r_shift + col * 3) % NUM_ROWS
                lum = 5 if ember < 2 else 1
                matrix[idx_flat[row_off + col]] = (
                    int((lum + 2) * br), int(max(0, lum - 1) * br), 0
                )

    elif bg_style == "ocean_caustics":
        sin_x = [math.sin(x * 0.6 * inv_sx + t) for x in range(NUM_COLS)]
        cos_y = [math.cos(y * 0.5 * inv_sy + t * 0.8) for y in range(NUM_ROWS)]
        for row in range(NUM_ROWS):
            cy = cos_y[row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                lum = clamp(int((sin_x[col] * cy + 1.0) * 2.2), 1, 6)
                matrix[idx_flat[row_off + col]] = (0, int(lum * br), int((lum + 2) * br))

    elif bg_style == "aurora_wave":
        wave_x = [math.sin(x * 0.7 * inv_sx + t * 0.9) * (2.0 * SCALE_Y) for x in range(NUM_COLS)]
        half_rows = NUM_ROWS // 2
        low_c = (0, int(1 * br), int(2 * br))
        for row in range(NUM_ROWS):
            row_off = row * NUM_COLS
            if row > half_rows:
                dy = row - half_rows
                for col in range(NUM_COLS):
                    lum = clamp(int((dy + wave_x[col]) * 0.8 * inv_sy), 1, 6)
                    matrix[idx_flat[row_off + col]] = (
                        int((lum // 2) * br), int((lum + 1) * br), int((lum + 1) * br)
                    )
            else:
                for col in range(NUM_COLS):
                    matrix[idx_flat[row_off + col]] = low_c

    else:  # quantum_grid
        pulse = int((math.sin(t * 1.2) + 1.0) * 1.8)
        step_x = 4 if IS_HIRES else 3
        step_y = 5 if IS_HIRES else 4
        grid_c = (int((pulse + 1) * br), int(1 * br), int((pulse + 2) * br))
        dim_c = (0, 0, int(1 * br))
        for row in range(NUM_ROWS):
            row_on = (row % step_y == 0)
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                if row_on or (col % step_x == 0):
                    matrix[idx_flat[row_off + col]] = grid_c
                else:
                    matrix[idx_flat[row_off + col]] = dim_c


# =============================================================================
# Autonomous Breakout Spectator Game Engine
# =============================================================================
class BreakoutEngine:
    def __init__(self):
        self.frame_count = 0
        self.level_index = 0
        self.score = 0
        self.streak = 0
        self.max_streak = 0
        self.total_blocks_cleared = 0
        self.initial_block_count = 30

        # Paddle parameters
        self.paddle_y = PADDLE_HOME_Y
        self.paddle_x = CENTER_X
        self.paddle_vy = 0.0
        self.paddle_width = PADDLE_HALF_W * 2 + 1
        self.paddle_target_x = CENTER_X
        self.paddle_max_speed = 0.44 * SCALE_X

        # Paddle powerup states
        self.laser_timer = 0
        self.laser_cooldown = 0
        self.sticky_charges = 0
        self.sticky_hold_timer = 0

        # Warp Burst & Level Transition Animation
        self.warp_step = 0
        self.warp_scroll = 0.0
        self.warp_scroll_speed = 0.0
        self.next_archetype = None
        self.next_blocks = []
        self.next_level_index = 0
        self.block_drop_offset = 0.0

        # Game collections
        self.archetype = None
        self.blocks = []
        self.balls = []
        self.particles = []
        self.lasers = []

        # State / Celebration
        self.state = "PLAYING"
        self.state_timer = 0
        self.status_msg = "Game Initialized"

        self.load_level(0)

    def load_level(self, level_idx):
        """Initialize or advance to a new level."""
        self.level_index = level_idx
        self.archetype, self.blocks = generate_level_blocks(level_idx)
        self.initial_block_count = max(1, len(self.blocks))
        self.particles.clear()
        self.lasers.clear()
        self.laser_timer = 0
        self.sticky_charges = 0
        self.sticky_hold_timer = 0
        self.paddle_x = CENTER_X
        self.paddle_y = PADDLE_HOME_Y
        self.paddle_vy = 0.0
        self.paddle_target_x = CENTER_X
        self.warp_step = 0
        self.warp_scroll = 0.0
        self.warp_scroll_speed = 0.0
        self.block_drop_offset = 0.0

        self.balls = [Ball(x=CENTER_X, y=PADDLE_HOME_Y + 1.0, vx=BALL_INIT_VX, vy=BALL_INIT_VY, mode=BALL_NORMAL)]

        self.state = "PLAYING"
        self.state_timer = 0
        self.status_msg = "Level %d: %s" % (self.level_index + 1, self.archetype["name"])

    def spawn_particles(self, x, y, color, count=5, speed=0.42):
        """Burst particles outward with fast dispersal and rapid fade."""
        scaled_speed = speed * SPEED_SCALE
        life_hi = 9 if IS_HIRES else 7
        for _ in range(count):
            angle = random.random() * math.pi * 2.0
            spd = scaled_speed * (0.7 + random.random() * 0.7)
            vx = math.cos(angle) * spd
            vy = math.sin(angle) * spd
            life = random.randint(4, life_hi)
            self.particles.append(Particle(x, y, vx, vy, color, life))

        if len(self.particles) > MAX_PARTICLES:
            self.particles = self.particles[-MAX_PARTICLES:]

    def trigger_tnt_explosion(self, origin_x, origin_y):
        """Detonate a blast wave damaging/destroying surrounding blocks."""
        self.status_msg = "TNT CHAIN REACTION!"
        self.spawn_particles(origin_x, origin_y, (255, 180, 20), count=14 if IS_HIRES else 10, speed=0.55)

        to_destroy = []
        for b in self.blocks:
            if abs(b.x - origin_x) <= TNT_RADIUS and abs(b.y - origin_y) <= TNT_RADIUS:
                b.hp = 0
                to_destroy.append(b)

        for b in to_destroy:
            if b in self.blocks:
                self.blocks.remove(b)
                self.score += 50
                self.total_blocks_cleared += 1
                self.spawn_particles(b.x, b.y, b.get_render_color(self.frame_count), count=3, speed=0.45)
                if b.btype == BLOCK_TNT and (b.x != origin_x or b.y != origin_y):
                    self.trigger_tnt_explosion(b.x, b.y)

    def trigger_acid_melt(self, origin_x, origin_y, ball=None):
        """Melt blocks in the vertical column and imbue ball with acid."""
        self.status_msg = "ACID MELT DETONATED!"
        self.spawn_particles(origin_x, origin_y, (60, 255, 40), count=10 if IS_HIRES else 8, speed=0.45)

        if ball:
            ball.set_mode(BALL_ACID, duration_frames=200)

        to_destroy = []
        for b in self.blocks:
            if b.x == origin_x and abs(b.y - origin_y) <= ACID_RADIUS:
                to_destroy.append(b)

        for b in to_destroy:
            if b in self.blocks:
                self.blocks.remove(b)
                self.score += 40
                self.total_blocks_cleared += 1
                self.spawn_particles(b.x, b.y, (80, 255, 60), count=3, speed=0.45)

    def trigger_multiball(self, origin_x, origin_y):
        """Spawn 2 additional divergent balls."""
        self.status_msg = "MULTI-BALL SPLIT!"
        self.spawn_particles(origin_x, origin_y, (0, 220, 255), count=12, speed=0.45)

        if len(self.balls) < 6:
            b1 = Ball(x=origin_x, y=origin_y, vx=-0.22 * SCALE_X, vy=0.25 * SCALE_Y)
            b2 = Ball(x=origin_x, y=origin_y, vx=0.22 * SCALE_X, vy=0.25 * SCALE_Y)
            self.balls.append(b1)
            self.balls.append(b2)

    def trigger_powerup(self, btype, bx, by, ball):
        """Execute special block rewards."""
        if btype == BLOCK_TNT:
            self.trigger_tnt_explosion(bx, by)
        elif btype == BLOCK_ACID:
            self.trigger_acid_melt(bx, by, ball)
        elif btype == BLOCK_MULTIBALL:
            self.trigger_multiball(bx, by)
        elif btype == BLOCK_LASER:
            self.laser_timer = 240
            self.status_msg = "DUAL LASERS CHARGED!"
            self.spawn_particles(bx, by, (255, 30, 200), count=10)
        elif btype == BLOCK_CATCH:
            self.sticky_charges = 3
            self.status_msg = "STICKY PADDLE MAGNETIZED!"
            self.spawn_particles(bx, by, (255, 180, 0), count=10)
        elif btype == BLOCK_FIRE:
            if ball:
                ball.set_mode(BALL_FIRE, duration_frames=220)
            self.status_msg = "SUPER FIREBALL IGNITED!"
            self.spawn_particles(bx, by, (255, 70, 0), count=12)
        elif btype == BLOCK_MYSTERY:
            choice = random.choice([BLOCK_MULTIBALL, BLOCK_LASER, BLOCK_FIRE, BLOCK_TNT])
            self.status_msg = "MYSTERY PRIZE REVEALED!"
            self.trigger_powerup(choice, bx, by, ball)

    # -------------------------------------------------------------------------
    # Autonomous Spectator AI Controller
    # -------------------------------------------------------------------------
    def update_spectator_ai(self):
        """
        Human-like predictive paddle controller:
        1. Tracks the most urgent descending ball.
        2. Simulates wall bounces across 0..NUM_COLS-1 to calculate intercept x.
        3. Aims ball towards remaining block clusters by deflecting off sweet-spots.
        """
        if not self.balls:
            self.paddle_target_x = CENTER_X
            return

        # Handle caught ball (Catch & Release mode)
        for ball in self.balls:
            if ball.caught:
                ball.x = clamp(self.paddle_x + ball.catch_offset, 0.5, float(NUM_COLS) - 1.5)
                ball.y = self.paddle_y + 0.8
                self.sticky_hold_timer -= 1

                target_col = CENTER_X
                if self.blocks:
                    col_counts = [0] * NUM_COLS
                    for b in self.blocks:
                        if 0 <= b.x < NUM_COLS:
                            col_counts[b.x] += 1
                    best_col = int(CENTER_X)
                    best_cnt = -1
                    for c_idx, cnt in enumerate(col_counts):
                        if cnt > best_cnt:
                            best_cnt = cnt
                            best_col = c_idx
                    target_col = clamp(float(best_col), PADDLE_MIN_X, PADDLE_MAX_X)

                self.paddle_target_x = target_col

                if self.sticky_hold_timer <= 0:
                    ball.caught = False
                    ball.vx = clamp((random.random() - 0.5) * 0.25 * SCALE_X, -0.22 * SCALE_X, 0.22 * SCALE_X)
                    ball.vy = BALL_LAUNCH_VY
                    self.status_msg = "TACTICAL LAUNCH!"
                    self.spawn_particles(ball.x, ball.y, (255, 230, 80), count=8)
                # Still slide paddle smoothly toward launch target while holding
                diff = self.paddle_target_x - self.paddle_x
                move = clamp(diff * 0.35, -self.paddle_max_speed, self.paddle_max_speed)
                self.paddle_x = clamp(self.paddle_x + move, PADDLE_MIN_X, PADDLE_MAX_X)
                return

        descending_balls = [b for b in self.balls if b.vy < 0]
        if descending_balls:
            descending_balls.sort(key=lambda b: b.y)
            urgent_ball = descending_balls[0]
        else:
            sorted_balls = sorted(self.balls, key=lambda b: b.y)
            urgent_ball = sorted_balls[0]

        # Determine best dual-blaster targeting position
        best_blast_x = CENTER_X
        max_blast_targets = 0
        if self.blocks:
            col_block_counts = [0] * NUM_COLS
            for b in self.blocks:
                if 0 <= b.x < NUM_COLS:
                    col_block_counts[b.x] += 1

            best_val = -1
            best_dist = 999.0
            for c in range(PADDLE_HALF_W, NUM_COLS - PADDLE_HALF_W):
                targets = col_block_counts[c - PADDLE_HALF_W] + col_block_counts[c + PADDLE_HALF_W]
                dist = abs(c - self.paddle_x)
                if targets > best_val or (targets == best_val and dist < best_dist):
                    best_val = targets
                    best_dist = dist
                    best_blast_x = float(c)
            max_blast_targets = best_val

        cur_max_speed = (0.54 * SCALE_X) if self.laser_timer > 0 else self.paddle_max_speed
        max_x_wall = float(NUM_COLS - 1)
        two_max_x = 2.0 * max_x_wall

        if urgent_ball:
            if urgent_ball.vy < -0.01:
                dy = urgent_ball.y - self.paddle_y
                time_to_ball = dy / abs(urgent_ball.vy)
                pred_x = urgent_ball.x + urgent_ball.vx * time_to_ball

                # Fold bounces off left (x=0) and right (x=NUM_COLS-1) walls
                for _ in range(12):
                    if pred_x < 0.0:
                        pred_x = -pred_x
                    elif pred_x > max_x_wall:
                        pred_x = two_max_x - pred_x
                    else:
                        break
                pred_x = clamp(pred_x, 0.0, max_x_wall)

                # Strategic English deflection offset towards remaining blocks
                desired_offset = 0.0
                if self.blocks:
                    avg_block_x = sum(b.x for b in self.blocks) / len(self.blocks)
                    english = 0.65 if IS_HIRES else 0.4
                    desired_offset = english if avg_block_x > pred_x else -english

                ball_target_x = clamp(pred_x + desired_offset, PADDLE_MIN_X, PADDLE_MAX_X)

                if self.laser_timer > 0 and max_blast_targets > 0:
                    travel_time_from_blast = abs(best_blast_x - ball_target_x) / cur_max_speed
                    margin = time_to_ball - travel_time_from_blast
                    if margin > 8.0:
                        self.paddle_target_x = best_blast_x
                        self.status_msg = "TARGETING & BLASTING BLOCKS!"
                    else:
                        self.paddle_target_x = ball_target_x
                else:
                    self.paddle_target_x = ball_target_x
            else:
                if self.laser_timer > 0 and max_blast_targets > 0:
                    self.paddle_target_x = best_blast_x
                    self.status_msg = "STRAFING & BLASTING BLOCKS!"
                else:
                    self.paddle_target_x = clamp(urgent_ball.x, PADDLE_MIN_X, PADDLE_MAX_X)

        diff = self.paddle_target_x - self.paddle_x
        move = clamp(diff * 0.35, -cur_max_speed, cur_max_speed)
        self.paddle_x = clamp(self.paddle_x + move, PADDLE_MIN_X, PADDLE_MAX_X)

        # Laser Blaster Automated Firing
        if self.laser_timer > 0:
            self.laser_timer -= 1
            self.laser_cooldown -= 1

            left_col = clamp(int(round(self.paddle_x - PADDLE_HALF_W)), 0, NUM_COLS - 1)
            right_col = clamp(int(round(self.paddle_x + PADDLE_HALF_W)), 0, NUM_COLS - 1)

            has_targets = False
            if self.blocks:
                for b in self.blocks:
                    if b.x == left_col or b.x == right_col:
                        has_targets = True
                        break

            fire_threshold = 7 if has_targets else 10
            if self.laser_cooldown <= 0:
                self.laser_cooldown = fire_threshold
                self.lasers.append(LaserBeam(left_col, y=self.paddle_y + 0.8))
                self.lasers.append(LaserBeam(right_col, y=self.paddle_y + 0.8))

    # -------------------------------------------------------------------------
    # Physics & Collision Loop
    # -------------------------------------------------------------------------
    def update_physics(self):
        """Update balls, lasers, particles, and block collisions."""
        # 1. Update Block motion for moving levels
        motion_mode = self.archetype.get("motion", "static")
        for b in self.blocks:
            b.update_motion(self.frame_count, motion_mode)

        # 2. Update Laser Beams (with sub-stepping on high-res panels)
        for laser in list(self.lasers):
            substeps = 2 if laser.vy > 0.85 else 1
            step_vy = laser.vy / substeps
            removed = False
            for _ in range(substeps):
                laser.y += step_vy
                if laser.y >= NUM_ROWS:
                    if laser in self.lasers:
                        self.lasers.remove(laser)
                    removed = True
                    break

                hit_block = None
                for b in self.blocks:
                    if b.x == laser.col and abs(b.y - laser.y) < 0.8:
                        hit_block = b
                        break

                if hit_block:
                    if laser in self.lasers:
                        self.lasers.remove(laser)
                    hit_block.hp -= 1
                    self.spawn_particles(hit_block.x, hit_block.y, (255, 50, 200), count=6)
                    if hit_block.hp <= 0:
                        if hit_block in self.blocks:
                            self.blocks.remove(hit_block)
                        self.score += 25
                        self.total_blocks_cleared += 1
                        self.trigger_powerup(hit_block.btype, hit_block.x, hit_block.y, None)
                    removed = True
                    break
            if removed:
                continue

        # 3. Update Balls (with sub-stepping so fast high-res balls never tunnel)
        balls_to_remove = []
        max_x_wall = float(NUM_COLS - 1)
        max_y_wall = float(NUM_ROWS - 1)

        for ball in self.balls:
            if ball.caught:
                continue

            ball.update_timers()

            ball.trail.append((ball.x, ball.y))
            if len(ball.trail) > BALL_TRAIL_LEN:
                ball.trail.pop(0)

            substeps = 2 if (abs(ball.vx) > 0.45 or abs(ball.vy) > 0.45) else 1
            for _ in range(substeps):
                step_vx = ball.vx / substeps
                step_vy = ball.vy / substeps
                prev_x = ball.x
                prev_y = ball.y
                ball.x += step_vx
                ball.y += step_vy

                # Wall bounces: Left & Right
                if ball.x <= 0.0:
                    ball.x = 0.0
                    ball.vx = abs(ball.vx)
                    self.spawn_particles(0.0, ball.y, (120, 200, 255), count=3, speed=0.2)
                elif ball.x >= max_x_wall:
                    ball.x = max_x_wall
                    ball.vx = -abs(ball.vx)
                    self.spawn_particles(max_x_wall, ball.y, (120, 200, 255), count=3, speed=0.2)

                # Top Wall bounce
                if ball.y >= max_y_wall:
                    ball.y = max_y_wall
                    ball.vy = -abs(ball.vy)
                    self.spawn_particles(ball.x, max_y_wall, (120, 200, 255), count=4, speed=0.2)

                # Paddle Collision
                if ball.vy < 0 and (self.paddle_y - 0.35 <= ball.y <= self.paddle_y + 0.75):
                    dist_x = ball.x - self.paddle_x
                    if abs(dist_x) <= PADDLE_HIT_HALF:
                        if self.sticky_charges > 0:
                            self.sticky_charges -= 1
                            ball.caught = True
                            ball.catch_offset = dist_x
                            self.sticky_hold_timer = 20
                            self.status_msg = "BALL CAUGHT -- AIMING..."
                            self.spawn_particles(ball.x, ball.y, (255, 200, 40), count=6)
                            break

                        ball.y = self.paddle_y + 0.55
                        ball.vy = abs(ball.vy)
                        deflection = (dist_x / PADDLE_HIT_HALF) * (0.22 * SCALE_X)
                        ball.vx = clamp(ball.vx + deflection, -BALL_MAX_VX, BALL_MAX_VX)

                        if ball.vy < BALL_MIN_VY:
                            ball.vy = BALL_MIN_VY

                        # Gentle progressive speed-up capped cleanly at BALL_MAX_VX/VY
                        progress = 1.0 - (len(self.blocks) / float(self.initial_block_count))
                        speed_boost = 1.0 + clamp(progress, 0.0, 1.0) * 0.05
                        ball.vx = clamp(ball.vx * speed_boost, -BALL_MAX_VX, BALL_MAX_VX)
                        ball.vy = clamp(ball.vy * speed_boost, BALL_MIN_VY, BALL_MAX_VY)

                        self.streak += 1
                        if self.streak > self.max_streak:
                            self.max_streak = self.streak

                        self.spawn_particles(ball.x, self.paddle_y, (255, 255, 255), count=6, speed=0.25)

                # Block Collisions
                bx = int(round(ball.x))
                by = int(round(ball.y))
                hit_block = None
                for b in self.blocks:
                    if b.x == bx and b.y == by:
                        hit_block = b
                        break

                if hit_block:
                    hit_block.hp -= 1
                    self.score += 20 * (1 + self.streak // 5)
                    self.spawn_particles(
                        hit_block.x,
                        hit_block.y,
                        hit_block.get_render_color(self.frame_count),
                        count=6,
                    )

                    if ball.mode == BALL_FIRE:
                        self.spawn_particles(ball.x, ball.y, (255, 120, 20), count=5)
                    elif ball.mode == BALL_ACID:
                        self.spawn_particles(ball.x, ball.y, (80, 255, 40), count=5)
                    else:
                        if int(round(prev_y)) != hit_block.y:
                            ball.vy = -ball.vy
                        else:
                            ball.vx = -ball.vx

                    if hit_block.hp <= 0:
                        if hit_block in self.blocks:
                            self.blocks.remove(hit_block)
                        self.total_blocks_cleared += 1
                        self.trigger_powerup(hit_block.btype, hit_block.x, hit_block.y, ball)

                if ball.y < 0.2:
                    balls_to_remove.append(ball)
                    break

        for b in balls_to_remove:
            if b in self.balls:
                self.balls.remove(b)

        # If all balls are lost: paddle explodes and emergency warps to next level
        if not self.balls:
            self.streak = 0
            self.laser_timer = 0
            self.sticky_charges = 0
            self.state = "PLAYER_EXPLODE"
            self.state_timer = 24
            self.status_msg = "SHIP DESTROYED! EMERGENCY WARP..."
            for b in self.blocks:
                self.spawn_particles(b.x, b.y, b.get_render_color(self.frame_count), count=2, speed=0.45)
            self.blocks.clear()
            self.lasers.clear()
            px = self.paddle_x
            py = self.paddle_y
            self.spawn_particles(px, py, (255, 255, 255), count=12, speed=0.55)
            self.spawn_particles(px - PADDLE_HALF_W, py, (255, 140, 20), count=8, speed=0.45)
            self.spawn_particles(px + PADDLE_HALF_W, py, (255, 40, 0), count=8, speed=0.45)

        elif not self.blocks and self.state == "PLAYING":
            self.state = "WARP_BURST"
            self.warp_step = 0
            self.warp_scroll = 0.0
            self.warp_scroll_speed = 1.35 * SCALE_Y
            self.paddle_vy = 0.0
            self.block_drop_offset = NUM_ROWS * 0.5
            self.next_level_index = self.level_index + 1
            self.next_archetype, self.next_blocks = generate_level_blocks(self.next_level_index)
            self.score += 500 * (self.level_index + 1)
            self.status_msg = "LEVEL %d CLEARED!" % (self.level_index + 1)
            self.particles.clear()
            self.lasers.clear()
            self.balls.clear()

        # 5. Update Particles
        for p in list(self.particles):
            p.update()
            if p.life <= 0 or p.y < 0 or p.x < 0 or p.x >= NUM_COLS:
                self.particles.remove(p)

    # -------------------------------------------------------------------------
    # Frame Advance & State Machine
    # -------------------------------------------------------------------------
    def update(self):
        self.frame_count += 1

        if self.state == "PLAYING":
            self.update_spectator_ai()
            self.update_physics()

        elif self.state == "PLAYER_EXPLODE":
            self.state_timer -= 1
            if self.state_timer % 3 == 0 and self.state_timer > 6:
                ox = self.paddle_x + (random.random() - 0.5) * (2.2 * SCALE_X)
                oy = self.paddle_y + (random.random() - 0.5) * (1.5 * SCALE_Y)
                c = random.choice([(255, 240, 80), (255, 90, 20), (220, 20, 20)])
                self.spawn_particles(ox, oy, c, count=4, speed=0.38)

            for p in list(self.particles):
                p.update()
                if p.life <= 0:
                    self.particles.remove(p)

            if self.state_timer <= 0:
                self.particles.clear()
                self.state = "WARP_BURST"
                self.warp_step = 47
                self.warp_scroll = 0.0
                self.warp_scroll_speed = 1.35 * SCALE_Y
                self.paddle_y = float(NUM_ROWS + 4)
                self.paddle_vy = 0.0
                self.block_drop_offset = NUM_ROWS * 0.5
                self.next_level_index = self.level_index + 1
                self.next_archetype, self.next_blocks = generate_level_blocks(self.next_level_index)
                self.status_msg = "EMERGENCY HYPER-SPEED WARP..."

        elif self.state == "WARP_BURST":
            self.warp_step += 1

            # Phase 1: Victory Fanfare, Center Paddle & Engine Pre-Ignition
            if self.warp_step <= 16:
                self.paddle_x += (CENTER_X - self.paddle_x) * 0.25
                self.paddle_y = PADDLE_HOME_Y
                self.paddle_vy = 0.0
                self.status_msg = "LEVEL %d CLEARED! CHARGING ENGINES..." % (self.level_index + 1)
                if self.warp_step >= 8:
                    vx = (random.random() - 0.5) * 0.18 * SCALE_X
                    vy = (-0.25 - random.random() * 0.15) * SCALE_Y
                    self.particles.append(Particle(self.paddle_x, PADDLE_HOME_Y - 0.6, vx, vy, (255, 210, 40), life=8))

            # Phase 2: Smooth Rocket Fly-Up Climb
            elif self.warp_step <= 46:
                self.status_msg = "WARP BURST! FLYING TO NEXT SECTOR..."
                self.paddle_vy += 0.045 * SCALE_Y
                self.paddle_y += self.paddle_vy
                for _ in range(3 if IS_HIRES else 2):
                    px = self.paddle_x + (random.random() - 0.5) * (1.6 if IS_HIRES else 1.0)
                    py = self.paddle_y - 1.0
                    vx = (random.random() - 0.5) * 0.14 * SCALE_X
                    vy = (-0.35 - random.random() * 0.25) * SCALE_Y
                    col = random.choice([(255, 240, 180), (255, 130, 20), (210, 40, 0)])
                    self.particles.append(Particle(px, py, vx, vy, col, life=9))

            # Phase 3: Hyperspace Cruise
            elif self.warp_step <= 78:
                self.status_msg = "HYPER-SPEED WARP SCROLLING..."
                self.paddle_y = float(NUM_ROWS + 4)
                self.warp_scroll_speed = 1.35 * SCALE_Y
                self.warp_scroll += self.warp_scroll_speed

            # Phase 4: Decelerating Drop Back Into Position
            elif self.warp_step <= 106:
                drop_prog = (self.warp_step - 79) / 27.0
                self.status_msg = "ARRIVING AT LEVEL %d: %s" % (
                    self.next_level_index + 1, self.next_archetype["name"]
                )
                self.warp_scroll_speed = max(0.18 * SCALE_Y, (1.35 * SCALE_Y) * (1.0 - drop_prog * 0.82))
                self.warp_scroll += self.warp_scroll_speed

                ease = 0.5 * (1.0 - math.cos(drop_prog * math.pi))
                drop_top = float(NUM_ROWS + 1)
                self.paddle_y = drop_top - ease * (drop_top - PADDLE_HOME_Y)
                self.block_drop_offset = (1.0 - ease) * (NUM_ROWS * 0.5)

                if self.warp_step >= 98:
                    vx = (random.random() - 0.5) * 0.25 * SCALE_X
                    vy = (-0.15 - random.random() * 0.15) * SCALE_Y
                    self.particles.append(
                        Particle(
                            self.paddle_x + (random.random() - 0.5) * (2.0 if IS_HIRES else 1.4),
                            PADDLE_HOME_Y - 0.6, vx, vy, (200, 240, 255), life=6,
                        )
                    )

            # Phase 5: Touchdown Complete, Ball Served, Resume Gameplay
            else:
                self.level_index = self.next_level_index
                self.archetype = self.next_archetype
                self.blocks = self.next_blocks
                self.initial_block_count = max(1, len(self.blocks))
                self.paddle_x = CENTER_X
                self.paddle_y = PADDLE_HOME_Y
                self.paddle_vy = 0.0
                self.warp_scroll = 0.0
                self.warp_scroll_speed = 0.0
                self.block_drop_offset = 0.0
                self.particles.clear()
                self.lasers.clear()
                self.balls = [Ball(x=CENTER_X, y=PADDLE_HOME_Y + 1.0, vx=BALL_INIT_VX, vy=BALL_INIT_VY, mode=BALL_NORMAL)]
                self.spawn_particles(CENTER_X, PADDLE_HOME_Y + 1.0, (255, 255, 255), count=8, speed=0.35)
                self.state = "PLAYING"
                self.status_msg = "Level %d: %s" % (self.level_index + 1, self.archetype["name"])

            max_py = float(NUM_ROWS + 6)
            for p in list(self.particles):
                p.y -= self.warp_scroll_speed * 0.6
                p.update()
                if p.life <= 0 or p.y < -3.0 or p.y > max_py:
                    self.particles.remove(p)

    # -------------------------------------------------------------------------
    # Matrix Rendering & Composition
    # -------------------------------------------------------------------------
    def render(self, matrix):
        """Composite all layers onto the active NeoPixel matrix buffer."""
        bg_style = self.archetype.get("bg_style", "matrix_scan")
        idx_flat = IDX_FLAT

        # Layer 1: Ambient Living Background
        render_ambient_background(matrix, self.frame_count, bg_style)

        # High-Speed Vertical Scrolling Motion Bars during warp
        if self.state == "WARP_BURST" and 22 <= self.warp_step <= 104:
            if self.warp_step < 55:
                warp_fade = (self.warp_step - 22) / 33.0
            elif self.warp_step < 79:
                warp_fade = 1.0
            else:
                warp_fade = max(0.0, 1.0 - (self.warp_step - 79) / 26.0)

            old_c = self.archetype["theme_colors"][0]
            new_c = self.next_archetype["theme_colors"][0] if self.next_archetype else old_c
            color_blend = clamp((self.warp_step - 22) / 70.0, 0.0, 1.0)
            theme_warp_c = blend_colors(old_c, new_c, color_blend)

            tail_len = 7 if IS_HIRES else 4
            wrap_span = float(NUM_ROWS + tail_len)
            for col in range(NUM_COLS):
                col_shift = (col * 17 + 5) % NUM_ROWS
                head_y = float(NUM_ROWS - 1) - ((self.warp_scroll + col_shift) % wrap_span)
                for tail in range(tail_len):
                    streak_y = int(round(head_y + tail))
                    if 0 <= streak_y < NUM_ROWS:
                        idx = idx_flat[streak_y * NUM_COLS + col]
                        tail_factor = (1.0 - tail / float(tail_len)) * warp_fade
                        if tail == 0:
                            s_color = blend_colors(theme_warp_c, (200, 225, 255), 0.45)
                        else:
                            s_color = scale_color(theme_warp_c, 0.6)
                        soft_spark = scale_color(s_color, BRIGHTNESS * tail_factor * 0.48)
                        matrix[idx] = add_colors(matrix[idx], soft_spark)

        # Layer 2: Blocks
        if self.state == "WARP_BURST" and self.warp_step >= 79:
            for b in self.next_blocks:
                by = int(round(b.y + self.block_drop_offset))
                if 0 <= b.x < NUM_COLS and 0 <= by < NUM_ROWS:
                    idx = idx_flat[by * NUM_COLS + b.x]
                    matrix[idx] = scale_color(b.get_render_color(self.frame_count), BRIGHTNESS)
        elif self.state == "PLAYING":
            for b in self.blocks:
                if 0 <= b.x < NUM_COLS and 0 <= b.y < NUM_ROWS:
                    idx = idx_flat[b.y * NUM_COLS + b.x]
                    matrix[idx] = scale_color(b.get_render_color(self.frame_count), BRIGHTNESS)

        # Layer 3: Laser Beams
        for laser in self.lasers:
            ly = int(round(laser.y))
            if 0 <= laser.col < NUM_COLS and 0 <= ly < NUM_ROWS:
                idx = idx_flat[ly * NUM_COLS + laser.col]
                matrix[idx] = scale_color((255, 30, 240), BRIGHTNESS)
                if IS_HIRES and ly > 0:
                    idx_t = idx_flat[(ly - 1) * NUM_COLS + laser.col]
                    matrix[idx_t] = add_colors(matrix[idx_t], scale_color((180, 15, 200), BRIGHTNESS * 0.55))

        # Layer 4: Kinetic Spark Particles
        for p in self.particles:
            px = int(round(p.x))
            py = int(round(p.y))
            if 0 <= px < NUM_COLS and 0 <= py < NUM_ROWS:
                idx = idx_flat[py * NUM_COLS + px]
                fade = (p.life / float(p.max_life)) ** 1.6
                spark_c = scale_color(p.color, fade * BRIGHTNESS)
                matrix[idx] = add_colors(matrix[idx], spark_c)

        # Layer 5: Ball Trails & Balls
        for ball in self.balls:
            trail_len = len(ball.trail)
            for ti, (tx, ty) in enumerate(ball.trail):
                itx = int(round(tx))
                ity = int(round(ty))
                if 0 <= itx < NUM_COLS and 0 <= ity < NUM_ROWS:
                    idx = idx_flat[ity * NUM_COLS + itx]
                    trail_c = (60, 140, 200)
                    if ball.mode == BALL_FIRE:
                        trail_c = (220, 80, 0)
                    elif ball.mode == BALL_ACID:
                        trail_c = (40, 200, 40)
                    t_alpha = 0.25 + 0.30 * ((ti + 1) / float(max(1, trail_len)))
                    matrix[idx] = add_colors(matrix[idx], scale_color(trail_c, BRIGHTNESS * t_alpha))

            bx = int(round(ball.x))
            by = int(round(ball.y))
            if 0 <= bx < NUM_COLS and 0 <= by < NUM_ROWS:
                idx = idx_flat[by * NUM_COLS + bx]
                ball_c = (255, 255, 255)
                if ball.mode == BALL_FIRE:
                    ball_c = (255, 160, 20)
                elif ball.mode == BALL_ACID:
                    ball_c = (90, 255, 60)
                matrix[idx] = scale_color(ball_c, BRIGHTNESS)

        # Layer 6: Paddle Bar & Thruster Exhaust Plume
        px = int(round(self.paddle_x))
        py = int(round(self.paddle_y))

        if self.state == "WARP_BURST" and 15 <= self.warp_step <= 46:
            plume_rows = (
                ((1, (255, 240, 180), 1.1), (2, (255, 170, 50), 0.9), (3, (255, 110, 15), 0.7), (4, (200, 35, 0), 0.5), (5, (140, 15, 0), 0.3))
                if IS_HIRES else
                ((1, (255, 240, 180), 1.1), (2, (255, 130, 20), 0.8), (3, (200, 30, 0), 0.5))
            )
            for dy, fc, intensity in plume_rows:
                fy = py - dy
                if 0 <= fy < NUM_ROWS:
                    if 0 <= px < NUM_COLS:
                        idx = idx_flat[fy * NUM_COLS + px]
                        matrix[idx] = add_colors(matrix[idx], scale_color(fc, BRIGHTNESS * intensity))
                    if IS_HIRES and dy <= 2:
                        for dx in (-1, 1):
                            fx = px + dx
                            if 0 <= fx < NUM_COLS:
                                idx = idx_flat[fy * NUM_COLS + fx]
                                matrix[idx] = add_colors(matrix[idx], scale_color(fc, BRIGHTNESS * intensity * 0.55))

        if self.state != "PLAYER_EXPLODE" and 0 <= py < NUM_ROWS:
            paddle_center_c = (240, 240, 255)
            paddle_edge_c = (0, 200, 255)

            if self.state == "WARP_BURST":
                paddle_center_c = (250, 255, 255)
                paddle_edge_c = (120, 210, 255)
            elif self.laser_timer > 0:
                paddle_edge_c = (255, 20, 180)
            elif self.sticky_charges > 0:
                paddle_center_c = (255, 210, 40)
                paddle_edge_c = (255, 140, 0)

            for offset in range(-PADDLE_HALF_W, PADDLE_HALF_W + 1):
                col = px + offset
                if 0 <= col < NUM_COLS:
                    idx = idx_flat[py * NUM_COLS + col]
                    is_edge = (offset == -PADDLE_HALF_W or offset == PADDLE_HALF_W)
                    c = paddle_edge_c if is_edge else paddle_center_c
                    matrix[idx] = scale_color(c, BRIGHTNESS)


# =============================================================================
# Main Game Execution Loop
# =============================================================================
def run():
    """Main execution loop supporting both desktop and MicroPython environments."""
    print("Initializing Lumitron Breakout (%s: %dx%d, %d LEDs, %s) on GP%d..."
          % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM))
    clear_strip()
    engine = BreakoutEngine()

    try:
        while True:
            t0 = ticks_ms()

            engine.update()
            engine.render(np)

            if not IS_MICROPYTHON:
                powers = []
                if engine.laser_timer > 0:
                    powers.append("LASER(%ds)" % (engine.laser_timer // 35))
                if engine.sticky_charges > 0:
                    powers.append("STICKY(%d)" % engine.sticky_charges)
                for b in engine.balls:
                    if b.mode == BALL_FIRE:
                        powers.append("FIREBALL")
                    elif b.mode == BALL_ACID:
                        powers.append("ACID")

                power_str = " ".join(powers) if powers else "NORMAL"
                hud = "Score:%-5d Balls:%d Blocks:%-2d Streak:%d [%s]" % (
                    engine.score, len(engine.balls), len(engine.blocks), engine.streak, power_str
                )
                np.set_status(engine.status_msg, hud)

            np.write()

            elapsed = ticks_diff(ticks_ms(), t0)
            delay = FRAME_DELAY_MS - elapsed
            if delay > 0:
                sleep_ms(delay)

    except KeyboardInterrupt:
        pass
    finally:
        clear_strip()
        if not IS_MICROPYTHON and hasattr(np, "cleanup"):
            np.cleanup()
        print("\nBreakout spectator simulation ended cleanly.")


if __name__ == "__main__":
    run()
