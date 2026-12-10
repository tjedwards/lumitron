"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_blackcat.py: Black Cat Watching Cityscape Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python) and renders:
  - 11x16: Original compact pixel-art scene (balcony rows 0..2, foliage 3..11,
    cityscape & sky 12..15, iconic black cat hero).
  - 21x31 / 21x32: Detailed double-resolution pixel-art scene with expanded
    21-column misty cityscape & twin obstruction beacons, pale twilight moon,
    rich multi-layer swaying foliage canopy, weathered stone parapet & puddle
    terrace, and a sculpted black cat with twin glowing eyes, pointed twitching
    ears, breathing rim light, and long animated tail.

Dual Runtime Support:
  - Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
  - Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI terminal display.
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

IS_HIGH_RES = (NUM_COLS >= 20 and NUM_ROWS >= 28)

if IS_HIGH_RES:
    LEDGE_TOP_ROW = 5            # Balcony & terrace: rows 0..5
    FOLIAGE_START = 6            # Foliage canopy: rows 6..SKY_START-1
    SKY_START = NUM_ROWS - 9     # Sky & cityscape: top 9 rows (22..30 on 21x31, 23..31 on 21x32)
    CAT_ZONE_TOP = 14
else:
    LEDGE_TOP_ROW = 2            # Balcony & terrace: rows 0..2
    FOLIAGE_START = 3            # Foliage canopy: rows 3..11
    SKY_START = 12               # Sky & cityscape: rows 12..15
    CAT_ZONE_TOP = 6

BRIGHTNESS = 0.02                # Master brightness scale (0.02 to 0.40)
TARGET_FPS = 30                  # Smooth 30 FPS animation
FRAME_DELAY_MS = 33              # ~33ms per frame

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
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_status(self, status, hud=""):
        self.status_line = status
        self.hud_info = hud

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.025:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: BLACK CAT CITYSCAPE (%s: %dx%d) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS)
        ]
        if self.status_line:
            lines.append("Scene: %s\033[K\n" % self.status_line)
        if self.hud_info:
            lines.append("Cat:   %s\033[K\n" % self.hud_info)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:    %s\033[K\n" % col_hdr)
        lines.append("       +" + "--" * NUM_COLS + "+\033[K\n")

        inv_b = 1.0 / max(0.01, BRIGHTNESS)
        for row in range(NUM_ROWS - 1, -1, -1):
            if row >= SKY_START:
                zone = "CITY"
            elif row > CAT_ZONE_TOP:
                zone = "LEAF"
            elif row > LEDGE_TOP_ROW:
                zone = "CAT "
            else:
                zone = "WALL"

            row_str = ["%2d %s|" % (row, zone)]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                r, g, b = self.pixels[IDX_FLAT[row_off + col]]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                else:
                    cr = min(255, int(r * inv_b))
                    cg = min(255, int(g * inv_b))
                    cb = min(255, int(b * inv_b))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\033[K\n")
            lines.append("".join(row_str))

        lines.append("       +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K\n")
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


def lerp_color(c1, c2, t):
    """Linearly interpolate between two RGB tuples by factor t (0.0 to 1.0)."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def clamp(val, min_v, max_v):
    """Clamp numeric value between bounds."""
    return min_v if val < min_v else (max_v if val > max_v else val)


def set_buf(frame_buf, x, y, col):
    """Safely write an RGB color to the flat NUM_PIXELS frame buffer."""
    if 0 <= x < NUM_COLS and 0 <= y < NUM_ROWS:
        p = frame_buf[y * NUM_COLS + x]
        p[0] = col[0]
        p[1] = col[1]
        p[2] = col[2]


# =============================================================================
# Color Palette & Art Assets
# =============================================================================
# Sky & City Colors
C_SKY_HORIZON   = (82, 142, 136)   # Misty cyan/teal horizon
C_SKY_ZENITH    = (62, 114, 114)   # Deeper teal upper sky
C_MOON_GLOW     = (175, 212, 206)  # Pale twilight mist moon
C_CLOUD_MIST    = (98, 152, 148)   # Soft drifting mist wisp
C_BLD_DIST      = (52, 92, 92)     # Distant building block
C_BLD_MID       = (42, 78, 80)     # Mid-ground building block
C_BLD_ACCENT    = (48, 85, 86)     # Structural building shade
C_BLD_SPIRE     = (56, 94, 96)     # Slender tower antenna spire
C_BEACON_ON     = (225, 50, 50)    # Tall tower red aviation obstruction beacon
C_BEACON_DIM    = (50, 15, 18)     # Dim beacon state

# Foliage Colors (Lush green layers)
C_LEAF_DEEP     = (16, 52, 26)     # Deep under-canopy shadow
C_LEAF_DARK     = (26, 76, 38)     # Shaded leaf green
C_LEAF_MID      = (42, 115, 52)    # Classic foliage green
C_LEAF_BRIGHT   = (68, 152, 72)    # Sunlit leaf highlight
C_LEAF_LIME     = (86, 172, 90)    # Pale spring highlight

FOLIAGE_PALETTE = (
    C_LEAF_DEEP,
    C_LEAF_DARK,
    C_LEAF_MID,
    C_LEAF_BRIGHT,
    C_LEAF_LIME,
)

# Balcony & Architecture Colors
C_WALL_TOP      = (48, 42, 66)     # Weathered dark purple-slate coping
C_WALL_EDGE     = (58, 52, 78)     # Top bevel highlight on stone ledge
C_WALL_UNDER    = (32, 27, 44)     # Shadow under coping lip
C_WALL_FACE     = (24, 20, 32)     # Shadowed wall surface
C_WALL_MORTAR   = (19, 16, 26)     # Horizontal stone course seam
C_WALL_CRACK    = (14, 12, 20)     # Vertical masonry fissure
C_TERRACE_SHADOW= (20, 24, 34)     # Terrace base shadow
C_TERRACE_FLOOR = (64, 85, 102)    # Cool slate-blue pavement reflecting sky
C_TERRACE_PUDDLE= (78, 106, 126)   # Rain puddle sheen on pavement

# Black Cat Silhouette & Details
C_CAT_BASE      = (12, 12, 18)     # Deep obsidian fur silhouette
C_CAT_BODY      = (14, 14, 22)     # Solid black cat body
C_CAT_EAR       = (18, 18, 28)     # Pointed cat ear
C_CAT_RIM       = (38, 48, 66)     # Cool atmospheric twilight rim light
C_CAT_RIM_LIT   = (48, 58, 80)     # Inhale / light catch rim highlight
C_CAT_EYE_GOLD  = (245, 215, 45)   # Radiant golden cat eye
C_CAT_EYE_JADE  = (145, 235, 95)   # Soft jade cat eye

# =============================================================================
# Resolution-Specific Skyline, Windows, Foliage, and Canopy Assets
# =============================================================================
if IS_HIGH_RES:
    # 21-column cityscape profiles: (col, top_row, color)
    _HI_BLD_OFFSETS = (
        (0, 2, C_BLD_DIST),
        (1, 4, C_BLD_MID),
        (2, 5, C_BLD_MID),
        (3, 3, C_BLD_DIST),
        (4, 6, C_BLD_MID),         # Comms tower base (spire at +7, beacon at +8)
        (5, 3, C_BLD_ACCENT),
        (6, 2, C_BLD_DIST),
        (7, 6, C_BLD_MID),         # Left skyscraper
        (8, 7, C_BLD_MID),         # Main central skyscraper
        (9, 7, C_BLD_ACCENT),      # Stepped twin skyscraper
        (10, 5, C_BLD_ACCENT),
        (11, 3, C_BLD_DIST),
        (12, 4, C_BLD_MID),
        (13, 6, C_BLD_MID),        # East tower
        (14, 6, C_BLD_DIST),       # Secondary tower (beacon at +7)
        (15, 4, C_BLD_DIST),
        (16, 5, C_BLD_MID),
        (17, 3, C_BLD_DIST),
        (18, 4, C_BLD_DIST),
        (19, 2, C_BLD_ACCENT),
        (20, 2, C_BLD_ACCENT),
    )
    BUILDING_PROFILES = [
        (col, SKY_START + dh, col_c)
        for col, dh, col_c in _HI_BLD_OFFSETS
        if col < NUM_COLS
    ]

    CITY_WINDOWS = [
        {"col": 1,  "row": SKY_START + 2, "color": (235, 210, 130), "speed": 1.1, "phase": 0.2},
        {"col": 2,  "row": SKY_START + 4, "color": (245, 200, 115), "speed": 0.9, "phase": 1.1},
        {"col": 4,  "row": SKY_START + 3, "color": (160, 224, 220), "speed": 1.5, "phase": 2.3},
        {"col": 7,  "row": SKY_START + 4, "color": (240, 195, 110), "speed": 0.8, "phase": 1.4},
        {"col": 8,  "row": SKY_START + 5, "color": (245, 215, 135), "speed": 1.2, "phase": 0.5},
        {"col": 8,  "row": SKY_START + 2, "color": (155, 222, 218), "speed": 1.7, "phase": 3.8},
        {"col": 9,  "row": SKY_START + 4, "color": (155, 222, 218), "speed": 1.4, "phase": 3.1},
        {"col": 10, "row": SKY_START + 3, "color": (235, 195, 115), "speed": 1.0, "phase": 4.2},
        {"col": 13, "row": SKY_START + 4, "color": (230, 205, 125), "speed": 0.9, "phase": 4.5},
        {"col": 13, "row": SKY_START + 2, "color": (240, 190, 110), "speed": 1.3, "phase": 5.1},
        {"col": 16, "row": SKY_START + 3, "color": (235, 210, 130), "speed": 1.1, "phase": 2.7},
    ]

    # Top-right overhanging leafy bough drooping into the misty sky
    CANOPY_PIXELS = [
        (NUM_COLS - 1, NUM_ROWS - 1, C_LEAF_DARK,   0.0),
        (NUM_COLS - 2, NUM_ROWS - 1, C_LEAF_MID,    0.4),
        (NUM_COLS - 3, NUM_ROWS - 1, C_LEAF_BRIGHT, 0.8),
        (NUM_COLS - 4, NUM_ROWS - 1, C_LEAF_MID,    1.2),
        (NUM_COLS - 5, NUM_ROWS - 1, C_LEAF_DARK,   1.6),
        (NUM_COLS - 1, NUM_ROWS - 2, C_LEAF_MID,    0.2),
        (NUM_COLS - 2, NUM_ROWS - 2, C_LEAF_BRIGHT, 0.6),
        (NUM_COLS - 3, NUM_ROWS - 2, C_LEAF_LIME,   1.0),
        (NUM_COLS - 4, NUM_ROWS - 2, C_LEAF_MID,    1.4),
        (NUM_COLS - 1, NUM_ROWS - 3, C_LEAF_BRIGHT, 0.3),
        (NUM_COLS - 2, NUM_ROWS - 3, C_LEAF_MID,    0.7),
        (NUM_COLS - 3, NUM_ROWS - 3, C_LEAF_DARK,   1.1),
        (NUM_COLS - 1, NUM_ROWS - 4, C_LEAF_MID,    0.5),
        (NUM_COLS - 2, NUM_ROWS - 4, C_LEAF_DARK,   0.9),
        (NUM_COLS - 1, NUM_ROWS - 5, C_LEAF_DEEP,   0.1),
    ]

    # Deterministic lush foliage canopy map covering rows FOLIAGE_START .. SKY_START - 1
    FOLIAGE_BASE_MAP = []
    _fol_rows = SKY_START - FOLIAGE_START
    for _ri in range(_fol_rows):
        _yn = _ri / float(max(1, _fol_rows - 1))  # 0 at bottom behind wall, 1 at treetop edge
        _row_vals = []
        for _c in range(NUM_COLS):
            # Layered organic leaf clusters (no randomness so pattern stays cohesive)
            _v = (
                0.42 * math.sin(_c * 0.58 + _ri * 0.44)
                + 0.32 * math.cos(_c * 0.92 - _ri * 0.68 + 0.7)
                + 0.26 * math.sin(_c * 0.31 + _ri * 0.85 + 2.1)
            )
            # Crown lighting envelope: darker deep canopy at bottom, sunlit crests in upper-mid,
            # softening into silhouette tips right at the skyline horizon
            _crown = 1.6 + 1.8 * math.sin(_yn * math.pi * 0.88) - 0.5 * (1.0 - _yn)
            # Slightly deeper shadow pocket behind the cat's back/body
            if _ri < 5 and 8 <= _c <= 16:
                _crown -= 1.0
            _idx = int(round(_crown + _v * 1.45))
            _row_vals.append(clamp(_idx, 0, 4))
        FOLIAGE_BASE_MAP.append(_row_vals)
else:
    # Original 11x16 skyline, windows, overhanging canopy, and foliage map
    BUILDING_PROFILES = [
        (0, 13, C_BLD_DIST),
        (1, 14, C_BLD_MID),
        (2, 14, C_BLD_DIST),           # Has communications spire beacon at y=15
        (3, 12, C_BLD_ACCENT),
        (4, 15, C_BLD_MID),            # Skyscraper reaching row 15
        (5, 15, C_BLD_ACCENT),         # Stepped skyscraper
        (6, 13, C_BLD_DIST),
        (7, 14, C_BLD_MID),
        (8, 13, C_BLD_DIST),
        (9, 13, C_BLD_DIST),
        (10, 12, C_BLD_ACCENT),
    ]

    CITY_WINDOWS = [
        {"col": 1, "row": 13, "color": (235, 210, 130), "speed": 1.2, "phase": 0.0},
        {"col": 4, "row": 14, "color": (240, 195, 110), "speed": 0.8, "phase": 1.4},
        {"col": 5, "row": 13, "color": (155, 222, 218), "speed": 1.6, "phase": 3.1},
        {"col": 7, "row": 12, "color": (230, 205, 125), "speed": 0.9, "phase": 4.5},
    ]

    CANOPY_PIXELS = [
        (10, 15, C_LEAF_MID,    0.0),
        (9,  15, C_LEAF_BRIGHT, 0.5),
        (10, 14, C_LEAF_BRIGHT, 0.2),
        (9,  14, C_LEAF_MID,    0.7),
        (10, 13, C_LEAF_DARK,   0.1),
    ]

    FOLIAGE_BASE_MAP = [
        [0, 1, 1, 2, 0, 0, 0, 0, 0, 1, 2],  # row 3
        [1, 2, 2, 3, 0, 0, 1, 2, 0, 2, 3],  # row 4
        [2, 3, 2, 3, 0, 2, 0, 1, 0, 3, 2],  # row 5
        [1, 2, 3, 4, 2, 1, 2, 0, 0, 2, 3],  # row 6
        [2, 3, 4, 3, 3, 2, 3, 2, 3, 4, 3],  # row 7
        [3, 4, 3, 2, 4, 3, 4, 3, 2, 3, 4],  # row 8
        [2, 3, 4, 3, 2, 3, 3, 4, 3, 2, 3],  # row 9
        [1, 2, 3, 4, 3, 2, 2, 3, 4, 3, 2],  # row 10
        [0, 1, 2, 3, 2, 1, 1, 2, 3, 2, 1],  # row 11
    ]


# =============================================================================
# Simulation State & Behavior Engine
# =============================================================================
class BlackCatScene:
    """Manages the full black cat cityscape animation state machine."""
    def __init__(self):
        # Tail animation state: "swish", "flick", "rest"
        self.tail_mode = "rest"
        self.tail_timer_s = 0.0
        self.tail_next_action_s = 2.5
        self.tail_tip_offset = -1       # -1: curled left, 0: upright, +1: curled right

        # Cat gaze / blink state: "away", "turn", "blink", "away_fade"
        self.gaze_mode = "away"
        self.gaze_timer_s = 0.0
        self.gaze_next_s = 14.0
        self.gaze_eye_open = 0.0
        self.gaze_eye_color = C_CAT_EYE_GOLD

        # Ear twitch state
        self.ear_twitch_timer_s = 0.0
        self.ear_twitch_next_s = 8.5
        self.ear_twitching = False

        # Drifting fireflies / forest motes (1 on 11x16, 2 on high-res)
        num_fireflies = 2 if IS_HIGH_RES else 1
        self.fireflies = []
        for i in range(num_fireflies):
            self.fireflies.append({
                "active": False,
                "x": 0.0,
                "y": 0.0,
                "vx": 0.0,
                "vy": 0.0,
                "life_s": 0.0,
                "max_life_s": 5.0,
                "next_spawn_s": 4.0 + i * 5.0,
                "timer_s": 0.0,
            })

        # Dynamic window toggle
        self.window_toggle_timer = 0.0
        self.window_toggle_idx = -1
        self.window_toggle_state = True

    def update(self, dt_s, elapsed_s):
        """Update scene physics, timers, and cat behavior states."""
        # 1. Tail State Machine
        self.tail_timer_s += dt_s
        if self.tail_timer_s >= self.tail_next_action_s:
            self.tail_timer_s = 0.0
            r = random.random()
            if r < 0.40:
                self.tail_mode = "swish"
                self.tail_next_action_s = random.uniform(3.0, 5.0)
            elif r < 0.70:
                self.tail_mode = "flick"
                self.tail_next_action_s = random.uniform(1.2, 2.0)
            else:
                self.tail_mode = "rest"
                self.tail_next_action_s = random.uniform(2.5, 4.5)
                self.tail_tip_offset = random.choice([-1, 0, 1])

        if self.tail_mode == "swish":
            sway = math.sin(self.tail_timer_s * 2.8)
            if sway < -0.30:
                self.tail_tip_offset = -1
            elif sway > 0.30:
                self.tail_tip_offset = 1
            else:
                self.tail_tip_offset = 0
        elif self.tail_mode == "flick":
            cycle = self.tail_timer_s * 6.0
            self.tail_tip_offset = 1 if (int(cycle) % 2 == 0) else -1

        # 2. Cat Gaze / Blink State Machine
        self.gaze_timer_s += dt_s
        if self.gaze_mode == "away":
            self.gaze_eye_open = 0.0
            if self.gaze_timer_s >= self.gaze_next_s:
                self.gaze_mode = "turn"
                self.gaze_timer_s = 0.0
                self.gaze_eye_color = C_CAT_EYE_GOLD if random.random() < 0.65 else C_CAT_EYE_JADE
        elif self.gaze_mode == "turn":
            self.gaze_eye_open = min(1.0, self.gaze_timer_s / 0.40)
            if self.gaze_timer_s >= 1.6:
                self.gaze_mode = "blink"
                self.gaze_timer_s = 0.0
        elif self.gaze_mode == "blink":
            if self.gaze_timer_s < 0.14:
                self.gaze_eye_open = 0.0
            elif self.gaze_timer_s < 0.90:
                self.gaze_eye_open = 1.0
            else:
                self.gaze_mode = "away_fade"
                self.gaze_timer_s = 0.0
        elif self.gaze_mode == "away_fade":
            self.gaze_eye_open = max(0.0, 1.0 - (self.gaze_timer_s / 0.50))
            if self.gaze_timer_s >= 0.50:
                self.gaze_mode = "away"
                self.gaze_timer_s = 0.0
                self.gaze_next_s = random.uniform(12.0, 22.0)

        # 3. Ear Twitch Timer
        self.ear_twitch_timer_s += dt_s
        if not self.ear_twitching:
            if self.ear_twitch_timer_s >= self.ear_twitch_next_s:
                self.ear_twitching = True
                self.ear_twitch_timer_s = 0.0
        else:
            if self.ear_twitch_timer_s >= 0.22:
                self.ear_twitching = False
                self.ear_twitch_timer_s = 0.0
                self.ear_twitch_next_s = random.uniform(6.0, 14.0)

        # 4. Drifting Fireflies / Forest Motes
        vel_scale = 1.6 if IS_HIGH_RES else 1.0
        for ff in self.fireflies:
            ff["timer_s"] += dt_s
            if not ff["active"]:
                if ff["timer_s"] >= ff["next_spawn_s"]:
                    ff["active"] = True
                    ff["timer_s"] = 0.0
                    ff["life_s"] = 0.0
                    ff["max_life_s"] = random.uniform(4.5, 7.5)
                    ff["x"] = random.uniform(1.0, NUM_COLS - 2.0)
                    ff["y"] = random.uniform(FOLIAGE_START + 0.5, FOLIAGE_START + (6.0 if IS_HIGH_RES else 3.0))
                    ff["vx"] = random.uniform(-0.4, 0.4) * vel_scale
                    ff["vy"] = random.uniform(0.3, 0.7) * vel_scale
            else:
                ff["life_s"] += dt_s
                ff["x"] += ff["vx"] * dt_s + 0.18 * vel_scale * math.sin(elapsed_s * 2.0 + ff["max_life_s"]) * dt_s
                ff["y"] += ff["vy"] * dt_s
                if ff["life_s"] >= ff["max_life_s"] or ff["y"] >= SKY_START - 0.5:
                    ff["active"] = False
                    ff["timer_s"] = 0.0
                    ff["next_spawn_s"] = random.uniform(6.0, 14.0)

        # 5. Occasional City Window Toggle
        self.window_toggle_timer += dt_s
        if self.window_toggle_timer >= (9.0 if IS_HIGH_RES else 12.0):
            self.window_toggle_timer = 0.0
            self.window_toggle_idx = random.randint(0, len(CITY_WINDOWS) - 1)
            self.window_toggle_state = not self.window_toggle_state


# =============================================================================
# Scene Layer Renderers
# =============================================================================
def render_balcony_lowres(frame_buf, elapsed_s):
    """Render original 11x16 balcony ledge and terrace (rows 0..2)."""
    for c in range(NUM_COLS):
        if c == 4:
            col_wall = C_WALL_CRACK
        elif c < 4:
            col_wall = C_TERRACE_SHADOW
        else:
            col_wall = C_WALL_FACE
        set_buf(frame_buf, c, 0, col_wall)

        set_buf(frame_buf, c, 1, C_TERRACE_FLOOR if c < 4 else C_WALL_TOP)

        if c < 3:
            shimmer = 0.05 * math.sin(elapsed_s * 2.2 + c * 1.1)
            set_buf(frame_buf, c, 2, (
                clamp(int(C_TERRACE_PUDDLE[0] * (1.0 + shimmer)), 0, 255),
                clamp(int(C_TERRACE_PUDDLE[1] * (1.0 + shimmer)), 0, 255),
                clamp(int(C_TERRACE_PUDDLE[2] * (1.0 + shimmer)), 0, 255),
            ))
        elif c == 3:
            set_buf(frame_buf, c, 2, C_TERRACE_FLOOR)
        else:
            set_buf(frame_buf, c, 2, C_WALL_TOP)


def render_balcony_highres(frame_buf, elapsed_s):
    """Render detailed double-resolution stone parapet wall & rain-slick terrace (rows 0..5)."""
    split_col = 8  # Terrace left (0..7), parapet stone wall right (8..NUM_COLS-1)

    for c in range(NUM_COLS):
        # Rows 0..2: Shadowed stone wall face + masonry seams & vertical fissures
        for r in range(3):
            if c < split_col:
                col_c = C_TERRACE_SHADOW if (r == 0 or (c % 3 == 0 and r == 1)) else (26, 32, 44)
            else:
                if (c == 8 and r <= 2) or (c == 15 and r <= 1):
                    col_c = C_WALL_CRACK
                elif r == 1:
                    col_c = C_WALL_MORTAR
                else:
                    col_c = C_WALL_FACE
            set_buf(frame_buf, c, r, col_c)

        # Row 3: Terrace slate floor (left) & shadowed coping underside (right)
        set_buf(frame_buf, c, 3, C_TERRACE_FLOOR if c < split_col else C_WALL_UNDER)

        # Row 4: Rain puddle terrace sheen (left) & weathered stone coping (right)
        if c < split_col:
            if 1 <= c <= 5:
                shimmer = 0.06 * math.sin(elapsed_s * 2.2 + c * 0.85)
                set_buf(frame_buf, c, 4, (
                    clamp(int(C_TERRACE_PUDDLE[0] * (1.0 + shimmer)), 0, 255),
                    clamp(int(C_TERRACE_PUDDLE[1] * (1.0 + shimmer)), 0, 255),
                    clamp(int(C_TERRACE_PUDDLE[2] * (1.0 + shimmer)), 0, 255),
                ))
            else:
                set_buf(frame_buf, c, 4, C_TERRACE_FLOOR)
        else:
            set_buf(frame_buf, c, 4, C_WALL_TOP)

        # Row 5: Upper puddle reflection on far left, beveled stone parapet ledge on right
        if c < split_col - 1:
            shimmer = 0.05 * math.sin(elapsed_s * 1.9 + c * 0.75 + 0.6)
            set_buf(frame_buf, c, 5, (
                clamp(int(C_TERRACE_FLOOR[0] * (1.0 + shimmer)), 0, 255),
                clamp(int(C_TERRACE_FLOOR[1] * (1.0 + shimmer)), 0, 255),
                clamp(int(C_TERRACE_FLOOR[2] * (1.0 + shimmer)), 0, 255),
            ))
        elif c == split_col - 1:
            set_buf(frame_buf, c, 5, C_WALL_UNDER)
        else:
            set_buf(frame_buf, c, 5, C_WALL_EDGE)


def render_cat_lowres(frame_buf, scene, rim_breath_color):
    """Render original 11x16 iconic black cat silhouette."""
    # Body Base: Row 2, Columns 5..8
    for c in (5, 6, 7, 8):
        set_buf(frame_buf, c, 2, C_CAT_BASE)

    # Back & Haunches: Row 3
    set_buf(frame_buf, 5, 3, C_CAT_BODY)
    set_buf(frame_buf, 6, 3, rim_breath_color)
    set_buf(frame_buf, 7, 3, rim_breath_color)
    set_buf(frame_buf, 8, 3, C_CAT_BODY)

    # Head & Face: Row 4
    if scene.gaze_eye_open > 0.05:
        eye_c = lerp_color(C_CAT_BODY, scene.gaze_eye_color, scene.gaze_eye_open)
        set_buf(frame_buf, 4, 4, eye_c)
        set_buf(frame_buf, 5, 4, eye_c)
    else:
        set_buf(frame_buf, 4, 4, C_CAT_BODY)
        set_buf(frame_buf, 5, 4, lerp_color(C_CAT_BODY, C_CAT_RIM, 0.65))

    # Pointed Ears: Row 5 (foliage gap at col 5)
    ear_l = lerp_color(C_CAT_EAR, C_CAT_BODY, 0.5) if scene.ear_twitching else C_CAT_EAR
    set_buf(frame_buf, 4, 5, ear_l)
    set_buf(frame_buf, 6, 5, C_CAT_EAR)

    # Curved Tail: Col 8 rows 4..6 + animated tip
    set_buf(frame_buf, 8, 4, C_CAT_BODY)
    set_buf(frame_buf, 8, 5, C_CAT_BODY)
    tail_curve_c = lerp_color(C_CAT_BODY, C_CAT_RIM, 0.40)
    set_buf(frame_buf, 8, 6, tail_curve_c)

    if scene.tail_tip_offset == -1:
        set_buf(frame_buf, 7, 6, tail_curve_c)
    elif scene.tail_tip_offset == 0:
        set_buf(frame_buf, 8, 7, tail_curve_c)
    else:
        set_buf(frame_buf, 9, 6, tail_curve_c)


def render_cat_highres(frame_buf, scene, rim_breath_color):
    """Render sculpted double-resolution black cat perched on parapet row 5."""
    head_rim = lerp_color(C_CAT_BODY, C_CAT_RIM, 0.65)
    soft_rim = lerp_color(C_CAT_BODY, rim_breath_color, 0.65)
    tail_rim = lerp_color(C_CAT_BODY, C_CAT_RIM, 0.45)

    # 1. Seated Loaf Base & Paws (Row 5)
    for c in range(10, 17):
        set_buf(frame_buf, c, 5, C_CAT_BASE)

    # 2. Lower Haunches & Chest (Row 6)
    for c in range(10, 16):
        set_buf(frame_buf, c, 6, C_CAT_BODY)
    set_buf(frame_buf, 16, 6, soft_rim)

    # 3. Mid Torso & Curved Haunch (Row 7)
    for c in range(10, 14):
        set_buf(frame_buf, c, 7, C_CAT_BODY)
    set_buf(frame_buf, 14, 7, soft_rim)
    set_buf(frame_buf, 15, 7, rim_breath_color)
    set_buf(frame_buf, 16, 7, soft_rim)

    # 4. Upper Chest & Breathing Back Spine (Row 8)
    for c in range(10, 13):
        set_buf(frame_buf, c, 8, C_CAT_BODY)
    set_buf(frame_buf, 13, 8, rim_breath_color)
    set_buf(frame_buf, 14, 8, rim_breath_color)
    set_buf(frame_buf, 15, 8, soft_rim)

    # 5. Neck, Muzzle/Chin & Shoulder Slope (Row 9)
    set_buf(frame_buf, 8, 9, C_CAT_BASE)
    for c in range(9, 13):
        set_buf(frame_buf, c, 9, C_CAT_BODY)
    set_buf(frame_buf, 13, 9, soft_rim)

    # 6. Head & Luminous Eyes (Row 10)
    if scene.gaze_eye_open > 0.05:
        eye_c = lerp_color(C_CAT_BODY, scene.gaze_eye_color, scene.gaze_eye_open)
        set_buf(frame_buf, 8, 10, C_CAT_BODY)
        set_buf(frame_buf, 9, 10, eye_c)
        set_buf(frame_buf, 10, 10, C_CAT_BODY)
        set_buf(frame_buf, 11, 10, eye_c)
        set_buf(frame_buf, 12, 10, head_rim)
    else:
        set_buf(frame_buf, 8, 10, C_CAT_BODY)
        set_buf(frame_buf, 9, 10, C_CAT_BODY)
        set_buf(frame_buf, 10, 10, C_CAT_BODY)
        set_buf(frame_buf, 11, 10, head_rim)
        set_buf(frame_buf, 12, 10, head_rim)

    # 7. Crown of Skull (Row 11)
    set_buf(frame_buf, 9, 11, C_CAT_BODY)
    set_buf(frame_buf, 10, 11, head_rim)
    set_buf(frame_buf, 11, 11, head_rim)
    set_buf(frame_buf, 12, 11, C_CAT_BODY)

    # 8. Pointed Twin Feline Ears (Rows 12..13, with foliage gap at col 10)
    set_buf(frame_buf, 8, 12, C_CAT_EAR)
    set_buf(frame_buf, 9, 12, C_CAT_EAR)
    set_buf(frame_buf, 11, 12, C_CAT_EAR)
    set_buf(frame_buf, 12, 12, C_CAT_EAR)

    if scene.ear_twitching:
        # Animated ear flick: left tip shifts inward slightly and catches faint rim
        set_buf(frame_buf, 9, 13, lerp_color(C_CAT_EAR, C_CAT_RIM, 0.35))
    else:
        set_buf(frame_buf, 8, 13, C_CAT_EAR)
    set_buf(frame_buf, 12, 13, C_CAT_EAR)

    # 9. Long Graceful Curved Tail (Rows 7..14)
    for ty in range(7, 12):
        set_buf(frame_buf, 17, ty, C_CAT_BODY if ty < 11 else tail_rim)

    tip_pos = scene.tail_tip_offset
    if tip_pos == -1:
        # Iconic curl inward toward the cat's head
        set_buf(frame_buf, 16, 12, tail_rim)
        set_buf(frame_buf, 15, 13, tail_rim)
        set_buf(frame_buf, 14, 13, tail_rim)
    elif tip_pos == 0:
        # Upright poised curve
        set_buf(frame_buf, 17, 12, tail_rim)
        set_buf(frame_buf, 17, 13, tail_rim)
        set_buf(frame_buf, 16, 14, tail_rim)
    else:
        # Swished gracefully outward to the right
        set_buf(frame_buf, 18, 12, tail_rim)
        set_buf(frame_buf, 18, 13, tail_rim)
        set_buf(frame_buf, 19, 13, tail_rim)


# =============================================================================
# Main Simulation Engine & Render Loop
# =============================================================================
def main():
    print(
        "Starting Lumitron: Black Cat Cityscape (%s: %dx%d visible, %d LEDs) on GP%d..."
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, PIN_NUM)
    )
    clear_strip()

    scene = BlackCatScene()
    frame_buf = [[0, 0, 0] for _ in range(NUM_PIXELS)]

    start_ticks = ticks_ms()
    last_ticks = start_ticks
    fps_timer = start_ticks
    fps_count = 0
    current_fps = TARGET_FPS

    sky_span = float(max(1, NUM_ROWS - 1 - SKY_START))
    idx_flat = IDX_FLAT
    pixels = np
    b_scale = BRIGHTNESS
    sin = math.sin
    cos = math.cos

    try:
        while True:
            frame_start = ticks_ms()
            dt_ms = ticks_diff(frame_start, last_ticks)
            if dt_ms <= 0:
                dt_ms = FRAME_DELAY_MS
            elif dt_ms > 250:
                dt_ms = 250
            last_ticks = frame_start
            dt_s = dt_ms / 1000.0

            fps_count += 1
            if ticks_diff(frame_start, fps_timer) >= 1000:
                current_fps = fps_count
                fps_count = 0
                fps_timer = frame_start

            elapsed_s = ticks_diff(frame_start, start_ticks) / 1000.0
            scene.update(dt_s, elapsed_s)

            # -----------------------------------------------------------------
            # 1. Render Sky & Distant Cityscape (SKY_START .. NUM_ROWS - 1)
            # -----------------------------------------------------------------
            beacon_cycle = (elapsed_s % 1.6) / 1.6
            beacon_intensity = (sin(beacon_cycle * math.pi) ** 6) if beacon_cycle < 0.50 else 0.0
            beacon_color = lerp_color(C_BEACON_DIM, C_BEACON_ON, beacon_intensity)

            # Sky gradient
            for r in range(SKY_START, NUM_ROWS):
                norm_sky = (r - SKY_START) / sky_span
                sky_col = lerp_color(C_SKY_HORIZON, C_SKY_ZENITH, norm_sky)
                row_off = r * NUM_COLS
                sr, sg, sb = sky_col
                for c in range(NUM_COLS):
                    p = frame_buf[row_off + c]
                    p[0] = sr
                    p[1] = sg
                    p[2] = sb

            # High-res pale twilight moon & gentle mist wisp in upper sky
            if IS_HIGH_RES:
                moon_y = NUM_ROWS - 2
                set_buf(frame_buf, 1, moon_y, C_MOON_GLOW)
                set_buf(frame_buf, 2, moon_y, lerp_color(C_SKY_ZENITH, C_MOON_GLOW, 0.55))
                set_buf(frame_buf, 1, moon_y - 1, lerp_color(C_SKY_ZENITH, C_MOON_GLOW, 0.40))

                # Slow drifting misty cloud band across upper sky
                cloud_x = (elapsed_s * 0.25) % (NUM_COLS + 6.0) - 3.0
                cloud_y = NUM_ROWS - 3
                for dx in range(-2, 3):
                    cx = int(cloud_x) + dx
                    if 0 <= cx < NUM_COLS:
                        w = 0.35 * (1.0 - abs(dx) / 3.0)
                        p = frame_buf[cloud_y * NUM_COLS + cx]
                        p[0] = int(p[0] * (1.0 - w) + C_CLOUD_MIST[0] * w)
                        p[1] = int(p[1] * (1.0 - w) + C_CLOUD_MIST[1] * w)
                        p[2] = int(p[2] * (1.0 - w) + C_CLOUD_MIST[2] * w)

            # Distant buildings
            for col, top_row, col_color in BUILDING_PROFILES:
                cr, cg, cb = col_color
                for r in range(SKY_START, min(NUM_ROWS, top_row + 1)):
                    p = frame_buf[r * NUM_COLS + col]
                    p[0] = cr
                    p[1] = cg
                    p[2] = cb

            # Communications spires & red aviation obstruction beacons
            if IS_HIGH_RES:
                set_buf(frame_buf, 4, SKY_START + 7, C_BLD_SPIRE)
                set_buf(frame_buf, 4, NUM_ROWS - 1, beacon_color)

                # Secondary beacon pulsing out of phase on east tower
                b2_cycle = ((elapsed_s + 0.75) % 2.2) / 2.2
                b2_int = (sin(b2_cycle * math.pi) ** 6) if b2_cycle < 0.45 else 0.0
                set_buf(frame_buf, 14, SKY_START + 7, lerp_color(C_BEACON_DIM, C_BEACON_ON, b2_int))
            else:
                set_buf(frame_buf, 2, 15, beacon_color)

            # Lit apartment windows with gentle breathing / warmth fluctuation
            for i, win in enumerate(CITY_WINDOWS):
                wc = win["col"]
                wr = win["row"]
                if i == scene.window_toggle_idx and not scene.window_toggle_state:
                    w_col = C_BLD_MID
                else:
                    w_breath = 0.85 + 0.15 * sin(elapsed_s * win["speed"] + win["phase"])
                    w_col = (
                        int(win["color"][0] * w_breath),
                        int(win["color"][1] * w_breath),
                        int(win["color"][2] * w_breath),
                    )
                set_buf(frame_buf, wc, wr, w_col)

            # Top-right overhanging leafy tree bough
            for c_x, c_y, base_c, phase in CANOPY_PIXELS:
                b_factor = 1.0 + 0.12 * sin(elapsed_s * 1.8 + phase)
                set_buf(frame_buf, c_x, c_y, (
                    clamp(int(base_c[0] * b_factor), 0, 255),
                    clamp(int(base_c[1] * b_factor), 0, 255),
                    clamp(int(base_c[2] * b_factor), 0, 255),
                ))

            # -----------------------------------------------------------------
            # 2. Render Lush Foliage Canopy (FOLIAGE_START .. SKY_START - 1)
            # -----------------------------------------------------------------
            t1 = elapsed_s * 1.7
            t2 = elapsed_s * 2.5
            freq_c1 = 0.35 if IS_HIGH_RES else 0.55
            freq_r1 = 0.25 if IS_HIGH_RES else 0.35
            freq_c2 = 0.25 if IS_HIGH_RES else 0.40
            freq_r2 = 0.32 if IS_HIGH_RES else 0.50

            for r in range(FOLIAGE_START, SKY_START):
                row_map = FOLIAGE_BASE_MAP[r - FOLIAGE_START]
                row_off = r * NUM_COLS
                r1 = t1 + r * freq_r1
                r2 = t2 + r * freq_r2
                for c in range(NUM_COLS):
                    base_green = FOLIAGE_PALETTE[row_map[c]]
                    w1 = sin(r1 + c * freq_c1)
                    w2 = cos(r2 - c * freq_c2)
                    wind_shift = 0.12 * w1 + 0.06 * w2

                    p = frame_buf[row_off + c]
                    p[0] = clamp(int(base_green[0] * (1.0 + wind_shift * 0.8)), 0, 255)
                    p[1] = clamp(int(base_green[1] * (1.0 + wind_shift)), 0, 255)
                    p[2] = clamp(int(base_green[2] * (1.0 + wind_shift * 1.1)), 0, 255)

            # Drifting fireflies / glowing forest particles
            for ff in scene.fireflies:
                if ff["active"]:
                    fx = int(ff["x"] + 0.5)
                    fy = int(ff["y"] + 0.5)
                    if 0 <= fx < NUM_COLS and FOLIAGE_START <= fy < SKY_START:
                        f_pulse = 0.6 + 0.4 * sin(ff["life_s"] * 5.0)
                        p = frame_buf[fy * NUM_COLS + fx]
                        p[0] = min(255, p[0] + int(190 * f_pulse))
                        p[1] = min(255, p[1] + int(245 * f_pulse))
                        p[2] = min(255, p[2] + int(85 * f_pulse))

            # -----------------------------------------------------------------
            # 3. Render Balcony Ledge & Terrace (0 .. LEDGE_TOP_ROW)
            # -----------------------------------------------------------------
            if IS_HIGH_RES:
                render_balcony_highres(frame_buf, elapsed_s)
            else:
                render_balcony_lowres(frame_buf, elapsed_s)

            # -----------------------------------------------------------------
            # 4. Render The Black Cat (Foreground Hero)
            # -----------------------------------------------------------------
            breath = 0.5 * (1.0 + sin(elapsed_s * (2.0 * math.pi / 3.6)))
            rim_breath_color = lerp_color(C_CAT_RIM, C_CAT_RIM_LIT, breath)

            if IS_HIGH_RES:
                render_cat_highres(frame_buf, scene, rim_breath_color)
            else:
                render_cat_lowres(frame_buf, scene, rim_breath_color)

            # -----------------------------------------------------------------
            # 5. Output to NeoPixel Strip / Terminal Simulator
            # -----------------------------------------------------------------
            for p_idx in range(NUM_PIXELS):
                c = frame_buf[p_idx]
                pixels[idx_flat[p_idx]] = (
                    int(c[0] * b_scale),
                    int(c[1] * b_scale),
                    int(c[2] * b_scale),
                )

            # Terminal status update
            if not IS_MICROPYTHON and hasattr(np, "set_status"):
                if scene.gaze_eye_open > 0.05:
                    cat_status = "Looking at you with luminous eyes! (*_*)"
                elif scene.ear_twitching:
                    cat_status = "Ear twitched at distant city sound (~_^)"
                elif scene.tail_mode == "flick":
                    cat_status = "Playful tail flick! Watching city lights"
                elif scene.tail_mode == "swish":
                    cat_status = "Gentle tail swish, serene evening breeze"
                else:
                    cat_status = "Peacefully lounging, watching metropolis"

                time_s = int(elapsed_s)
                hud_str = (
                    "Tail: %-5s (Tip:%+1d) | Breath: %2d%% | Time: %d:%02d | %2d FPS"
                    % (scene.tail_mode.upper(), scene.tail_tip_offset, int(breath * 100),
                       time_s // 60, time_s % 60, current_fps)
                )
                np.set_status(cat_status, hud_str)

            np.write()
            elapsed_ms = ticks_diff(ticks_ms(), frame_start)
            wait_ms = FRAME_DELAY_MS - elapsed_ms
            if wait_ms > 0:
                sleep_ms(wait_ms)

    except KeyboardInterrupt:
        print("\nSimulation stopped. Turning off matrix LEDs.")
        clear_strip()


if __name__ == "__main__":
    main()
