"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_downwell.py: Autonomous Downwell Spectator Mode -- Gunboot Well-Diving Arcade Engine

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).

Supports all panel profiles:
- 11x16: Classic compact well (9-wide shaft, 16-row viewport, 1px wall HUD).
- 21x31 / 21x32: Deep high-resolution cavern well (19-wide shaft, 31/32-row
  viewport, larger side caves, animated winged bats / tentacled jellies / hero
  visual accents, and 2px-tall wall HUD bars).
"""

import math
import random
import sys
import time

# =============================================================================
# Hardware & Matrix Configuration (Loaded via devices.py)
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
FRAME_DELAY_MS = 33              # ~30 FPS

# Resolution-adaptive geometry constants
SCALE_X = NUM_COLS / 11.0
SCALE_Y = NUM_ROWS / 16.0
IS_HIRES = (NUM_COLS >= 18 and NUM_ROWS >= 28)
CENTER_COL = NUM_COLS // 2
RIGHT_WALL_COL = NUM_COLS - 1
SIDE_ROOM_W = 12 if IS_HIRES else 8
SIDE_ROOM_DOOR_H = 4 if IS_HIRES else 3
CAM_SIDE_PAN = float(SIDE_ROOM_W)
SIDE_CAVE_FLOOR_SCREEN_ROW = int(NUM_ROWS * 0.6875)

# =============================================================================
# Game Tuning Parameters (units: cells and frames)
# =============================================================================
PLAYER_SCREEN_ROW = 7 if IS_HIRES else 4           # Rows from top where camera holds hero
GRAVITY = 0.040 if IS_HIRES else 0.032             # Downward acceleration per frame
MAX_FALL_SPEED = 0.44 if IS_HIRES else 0.34        # Terminal velocity (cells / frame)
JUMP_VELOCITY = -0.64 if IS_HIRES else -0.52       # Jump impulse from the ground
STOMP_BOUNCE = -0.58 if IS_HIRES else -0.48        # Bounce impulse after stomping an enemy
DAMAGE_KNOCKBACK = -0.36 if IS_HIRES else -0.30    # Upward knock when hurt
SHOT_KICK = -0.12 if IS_HIRES else -0.10           # Gunboot recoil (hover)
SHOT_COOLDOWN = 4                                  # Frames between shots
MAX_AMMO = 8                                       # Gunboot charges
MAX_HP = 4                                         # Hit points
MOVE_COOLDOWN = 2 if IS_HIRES else 3               # Frames between horizontal steps
BULLET_SPEED = 1.35 if IS_HIRES else 1.0           # Cells / frame
BULLET_RANGE = 14.0 if IS_HIRES else 8.0           # Cells (GEM HIGH extends this)
INVULN_FRAMES = 45                                 # Mercy invulnerability after damage
LEVEL_LENGTH = 220 if IS_HIRES else 150            # Rows per area
VOID_LENGTH = 30 if IS_HIRES else 20               # Rows of Time Void between areas
INTRO_ROWS = 64 if IS_HIRES else 44                # Empty shaft at the start of a run
START_ROW = 42 if IS_HIRES else 30                 # Hero spawn row
AI_LOOKAHEAD = 18 if IS_HIRES else 10              # Rows the AI scans below the hero
STOMP_SEARCH_DEPTH = 13.0 if IS_HIRES else 7.5     # Vertical stomp hunt depth
GEM_MAGNET_D2 = 12.0 * SCALE_X * SCALE_X           # Gem magnet pull squared radius
MAX_GEMS = 90 if IS_HIRES else 54
MAX_PARTICLES = 120 if IS_HIRES else 75
GEM_HIGH_THRESHOLD = 14.0                          # Gem meter needed for GEM HIGH
GEM_HIGH_FRAMES = 300                              # Duration of GEM HIGH (~10s)
PAL_TRANSITION_FRAMES = 60                         # Area palette cross-fade duration
HUD_ON_WALLS = True                                # Draw HP / ammo gauges on the well walls

# Tile types
T_EMPTY = 0
T_BLOCK = 1        # Destructible block
T_GEMBLOCK = 2     # Destructible block holding gems
T_PLATFORM = 3     # One-way platform (land from above, pass from below/side)
T_LEDGE = 4        # Indestructible rock ledge
T_WALL = 5         # Well wall
T_CHEST = 6        # Treasure chest / relic in side room
T_DOOR = 7         # Side room entrance / torch archway in the wall
T_BIGGEM = 8       # Giant breakable gem cluster in side room

# Enemy kinds
K_BAT = 0          # Stompable, chases the hero
K_JELLY = 1        # Stompable, 2 HP, drifts upward
K_TURTLE = 2       # RED -- unstompable, crawls on surfaces

# =============================================================================
# Area Palettes (smoothly cross-faded inside the Time Void)
# =============================================================================
AREAS = [
    {
        "name": "Caverns",
        "bg": (5, 3, 5), "wall_hi": (155, 145, 145), "wall_lo": (62, 55, 58),
        "block": (195, 185, 178), "gemblock": (210, 170, 170), "platform": (220, 210, 195),
        "ledge": (105, 96, 96), "bat": (235, 235, 255), "jelly": (150, 255, 225),
        "danger": (255, 18, 8), "gem": (255, 35, 70), "player": (255, 255, 255),
        "bullet": (255, 240, 170), "accent": (255, 28, 28), "hp": (255, 40, 40),
        "chest": (255, 215, 35), "door": (90, 210, 255),
    },
    {
        "name": "Catacombs",
        "bg": (7, 4, 2), "wall_hi": (180, 142, 96), "wall_lo": (78, 56, 36),
        "block": (220, 185, 132), "gemblock": (235, 165, 130), "platform": (240, 210, 155),
        "ledge": (125, 92, 60), "bat": (255, 242, 215), "jelly": (175, 255, 135),
        "danger": (255, 36, 0), "gem": (255, 55, 85), "player": (255, 250, 235),
        "bullet": (255, 225, 140), "accent": (255, 70, 20), "hp": (255, 55, 30),
        "chest": (255, 200, 30), "door": (255, 160, 60),
    },
    {
        "name": "Aquifer",
        "bg": (0, 5, 9), "wall_hi": (40, 155, 175), "wall_lo": (12, 62, 82),
        "block": (90, 205, 215), "gemblock": (170, 170, 215), "platform": (155, 238, 242),
        "ledge": (26, 92, 112), "bat": (230, 250, 255), "jelly": (255, 205, 95),
        "danger": (255, 45, 35), "gem": (255, 75, 120), "player": (240, 255, 255),
        "bullet": (200, 255, 255), "accent": (255, 90, 60), "hp": (255, 70, 70),
        "chest": (255, 235, 80), "door": (60, 240, 220),
    },
    {
        "name": "Limbo",
        "bg": (5, 0, 9), "wall_hi": (135, 62, 195), "wall_lo": (52, 18, 85),
        "block": (175, 105, 235), "gemblock": (215, 100, 200), "platform": (215, 165, 255),
        "ledge": (72, 28, 112), "bat": (255, 235, 255), "jelly": (115, 255, 200),
        "danger": (255, 28, 55), "gem": (255, 65, 165), "player": (255, 245, 255),
        "bullet": (255, 200, 255), "accent": (255, 40, 120), "hp": (255, 45, 110),
        "chest": (255, 210, 60), "door": (210, 120, 255),
    },
]

PAL_KEYS = ("bg", "wall_hi", "wall_lo", "block", "gemblock", "platform", "ledge",
            "bat", "jelly", "danger", "gem", "player", "bullet", "accent", "hp",
            "chest", "door")


# =============================================================================
# Coordinate Mapping (via devices.py)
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


def ticks_ms():
    """Get monotonic millisecond ticks compatible with MicroPython and Desktop."""
    if IS_MICROPYTHON:
        return time.ticks_ms()
    else:
        return int(time.time() * 1000)


def ticks_diff(a, b):
    """Compute difference between two millisecond ticks taking wrapping into account."""
    if IS_MICROPYTHON:
        return time.ticks_diff(a, b)
    else:
        return a - b


def sleep_ms(ms):
    """Sleep millisecond helper compatible with both MicroPython and Desktop."""
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


# =============================================================================
# Precomputed Lookup Tables (LUT)
# =============================================================================
# Flat visible framebuffer index LUT (0..NUM_PIXELS-1) so sacrificial LEDs are never touched
FB_INDEX_LUT = [
    [r * NUM_COLS + c for c in range(NUM_COLS)]
    for r in range(NUM_ROWS)
]

GAMMA_LUT = [
    min(255, max(0, int(255.0 * ((i / 255.0) ** 1.8) * BRIGHTNESS)))
    for i in range(256)
]


# =============================================================================
# ANSI 24-Bit Truecolor Terminal Simulator
# =============================================================================
class MockNeoPixel:
    """Real-time ANSI 24-bit truecolor terminal simulator for desktop testing."""
    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
        self.last_render_ms = 0
        self.info = {}
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        try:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()
        except Exception:
            pass

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_info(self, info):
        self.info = info

    def write(self):
        now_ms = ticks_ms()
        if ticks_diff(now_ms, self.last_render_ms) < 18:
            return
        self.last_render_ms = now_ms
        inf = self.info

        lines = [
            "\033[H\033[1;37m=== LUMITRON: DOWNWELL (%s: %dx%d, %s) ===\033[0m\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if inf:
            hp = inf.get("hp", 0)
            ammo = inf.get("ammo", 0)
            hearts = "\033[1;31m" + "#" * hp + "\033[2m" + "." * (MAX_HP - hp) + "\033[0m"
            ammo_bar = "\033[1;33m" + "|" * ammo + "\033[2m" + "." * (MAX_AMMO - ammo) + "\033[0m"
            lines.append("\033[1;36mArea:  \033[0m %-26s \033[1;36mRun:\033[0m #%d\033[K\n"
                         % (inf.get("area", ""), inf.get("run", 1)))
            lines.append("\033[1;32mDepth: \033[0m %5d m   \033[1;32mBest:\033[0m %5d m   \033[1;32mKills:\033[0m %-4d \033[1;33mCaves:\033[0m %d\033[K\n"
                         % (inf.get("depth", 0), inf.get("best_depth", 0), inf.get("kills", 0), inf.get("rooms", 0)))
            lines.append("\033[1;31mHP:    \033[0m [%s]   \033[1;33mAmmo:\033[0m [%s]\033[K\n" % (hearts, ammo_bar))
            gh = "  \033[1;35m*** GEM HIGH ***\033[0m" if inf.get("gem_high") else ""
            c_val = inf.get("combo", 0)
            c_str = ("\033[1;32mx%d\033[0m" % c_val) if c_val >= 4 else ("x%d" % c_val)
            lines.append("\033[1;35mGems:  \033[0m %-5d \033[1;35mCombo:\033[0m %-12s \033[1;35mBest Combo:\033[0m x%d%s\033[K\n"
                         % (inf.get("gems", 0), c_str, inf.get("best_combo", 0), gh))
            lines.append("\033[1;34mAI:    \033[0m %-26s \033[1;37m%s\033[0m\033[K\n"
                         % (inf.get("intent", ""), inf.get("msg", "")))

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
                    row_str.append("  ")
                else:
                    ur = min(255, max(0, int(r * inv_b)))
                    ug = min(255, max(0, int(g * inv_b)))
                    ub = min(255, max(0, int(b * inv_b)))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (ur, ug, ub))
            row_str.append("|\033[K\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("\033[2mWhite=Hero | Red=Spiked | Gold=Chest | Magenta=BigGem | Cyan=Door | HP: L-Wall | Ammo: R-Wall | Ctrl+C to exit.\033[0m\033[K\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    _pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(_pin, NUM_LEDS)
else:
    np = MockNeoPixel(None, NUM_LEDS)


def clear_strip():
    """Turn off all physical LEDs (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


# =============================================================================
# Color Utilities
# =============================================================================
def lerp_rgb(c1, c2, t):
    """Linear interpolation between two RGB color tuples."""
    inv = 1.0 - t
    return (inv * c1[0] + t * c2[0], inv * c1[1] + t * c2[1], inv * c1[2] + t * c2[2])


def blend_palette(a, b, t):
    """Blend two area palettes."""
    out = {"name": b["name"] if t > 0.5 else a["name"]}
    for k in PAL_KEYS:
        out[k] = lerp_rgb(a[k], b[k], t)
    return out


# =============================================================================
# Entities
# =============================================================================
class Enemy:
    def __init__(self, kind, x, y):
        self.kind = kind
        self.x = x
        self.y = float(y)
        self.vy = 0.0
        self.hp = 2 if kind == K_JELLY else 1
        self.timer = random.randint(0, 30)
        self.dir = 1 if random.random() < 0.5 else -1
        self.flash = 0
        self.ai_stomp = True   # Actively stompable by the hero
        self.alive = True
        self.awake = False
        self.pursuit_frames = 0
        self.failed_attempts = 0
        self.hover_bursts = 0
        self.ground_hop_count = 0
        self.ignored_until = 0


# =============================================================================
# Game Engine
# =============================================================================
class DownwellGame:
    def __init__(self):
        # Visible-only framebuffer (NUM_PIXELS); sacrificial LEDs remain dark
        self.fb_r = [0.0] * NUM_PIXELS
        self.fb_g = [0.0] * NUM_PIXELS
        self.fb_b = [0.0] * NUM_PIXELS
        self.runs = 0
        self.best_depth = 0
        self.best_combo_all = 0
        self.reset_run()

    # -------------------------------------------------------------------------
    # Run setup
    # -------------------------------------------------------------------------
    def reset_run(self):
        self.runs += 1
        self.world = {}
        self.void_rows = set()
        self.level_triggers = []
        self.enemies = []
        self.bullets = []
        self.gems = []
        self.particles = []
        self.chests = []              # Active [x, y] treasure chests in side rooms
        self.rooms_visited = 0
        self.chests_opened = 0
        self.side_room_tiles = {}     # (x, y) -> tile for coordinates outside main shaft
        self.side_rooms = []          # Active side room data
        self.big_gems = []            # Active [x, y, hits] giant breakable gems
        self.active_side_room = None  # Current targeted or active side room

        # Generator state
        self.gen_y = 0
        self.g_level = 0
        self.g_seg_end = INTRO_ROWS + LEVEL_LENGTH
        self.g_void_end = self.g_seg_end + VOID_LENGTH
        self.feat_cool = 0
        self.side_room_cool = 20 if IS_HIRES else 16

        # Hero
        self.px = CENTER_COL
        self.py = float(START_ROW)
        self.vy = 0.0
        self.grounded = False
        self.hp = MAX_HP
        self.ammo = MAX_AMMO
        self.shot_cd = 0
        self.move_cd = 0
        self.invuln = 0
        self.muzzle = 0
        self.gem_count = 0
        self.gem_meter = 0.0
        self.gem_high = 0
        self.combo = 0
        self.best_combo = 0
        self.kills = 0

        # AI State Machine & Target Tracking
        self.ai_target = CENTER_COL
        self.ai_pause = 0
        self.ai_intent = "Diving"
        self.ai_target_chest = None
        self.ai_stomp_target = None
        self.ai_wander_col = CENTER_COL
        self.ai_wander_timer = 0
        self.progress_row = START_ROW
        self.stuck_frames = 0

        # Presentation
        self.level = 0
        self.pal = AREAS[0]
        self.pal_from = AREAS[0]
        self.pal_to = AREAS[0]
        self.pal_t = 1.0
        self.cam_y = self.py - PLAYER_SCREEN_ROW
        self.cam_i = int(self.cam_y)
        self.cam_x = 0.0              # Playfield horizontal camera offset (for side rooms)
        self.cam_x_i = 0              # Integer rounded horizontal camera column
        self.shake = 0
        self.shake_offset = 0
        self.flash_red = 0.0
        self.flash_white = 0.0
        self.flash_accent = 0.0
        self.fade = 0.0
        self.state = "play"
        self.state_timer = 0
        self.frame = 0
        self.msg = "Run #" + str(self.runs) + " -- into the well!"
        self.msg_timer = 90

        self.generate_until(self.cam_i + NUM_ROWS + 8)

    def set_msg(self, text, frames=60):
        self.msg = text
        self.msg_timer = frames

    # -------------------------------------------------------------------------
    # World access
    # -------------------------------------------------------------------------
    def ensure_row(self, y):
        row = self.world.get(y)
        if row is None:
            row = [T_WALL] + [T_EMPTY] * (NUM_COLS - 2) + [T_WALL]
            self.world[y] = row
        return row

    def tile(self, x, y):
        if 0 <= x < NUM_COLS:
            row = self.world.get(y)
            if row is None:
                return T_WALL if (x == 0 or x == NUM_COLS - 1) else T_EMPTY
            return row[x]
        return self.side_room_tiles.get((x, y), T_WALL)

    def set_tile(self, x, y, t):
        if 0 <= x < NUM_COLS:
            row = self.world.get(y)
            if row is None:
                row = self.ensure_row(y)
            row[x] = t
        else:
            self.side_room_tiles[(x, y)] = t

    # -------------------------------------------------------------------------
    # Procedural well generation
    # -------------------------------------------------------------------------
    def generate_until(self, y_target):
        while self.gen_y <= y_target:
            self.gen_row(self.gen_y)
            self.gen_y += 1

    def prune(self):
        limit = self.cam_i - 10
        dead = [y for y in self.world if y < limit]
        for y in dead:
            del self.world[y]
            if y in self.void_rows:
                self.void_rows.discard(y)
        self.chests = [c for c in self.chests if c[1] >= limit]
        dead_tiles = [k for k in self.side_room_tiles if k[1] < limit]
        for k in dead_tiles:
            del self.side_room_tiles[k]
        self.side_rooms = [r for r in self.side_rooms if r["floor_y"] >= limit]
        self.big_gems = [bg for bg in self.big_gems if bg[1] >= limit]

    @staticmethod
    def row_open_count(row):
        n = 0
        for x in range(1, NUM_COLS - 1):
            t = row[x]
            if t == T_EMPTY or t == T_BLOCK or t == T_GEMBLOCK or t == T_CHEST:
                n += 1
        return n

    def empty_col(self, y):
        row = self.world.get(y)
        if row is None:
            return -1
        for _ in range(6):
            c = random.randint(1, NUM_COLS - 2)
            if row[c] == T_EMPTY:
                return c
        return -1

    def try_spawn_turtle_above(self, cols, y):
        above = self.world.get(y - 1)
        if above is None:
            return
        c = cols[random.randint(0, len(cols) - 1)]
        if above[c] == T_EMPTY:
            self.enemies.append(Enemy(K_TURTLE, c, y - 1))

    def gen_row(self, y):
        self.ensure_row(y)

        # Time Void between areas
        if y == self.g_seg_end:
            self.level_triggers.append((y + VOID_LENGTH // 2, self.g_level + 1))
        if self.g_seg_end <= y < self.g_void_end:
            self.void_rows.add(y)
            if random.random() < (0.45 if IS_HIRES else 0.30):
                self.spawn_gem(random.randint(2, NUM_COLS - 3), y, True)
            if y == self.g_void_end - 1:
                self.g_level += 1
                self.g_seg_end = y + 1 + LEVEL_LENGTH
                self.g_void_end = self.g_seg_end + VOID_LENGTH
                self.side_room_cool = 24 if IS_HIRES else 20
            return

        if y < INTRO_ROWS or y > self.g_seg_end - 6:
            return

        lvl = self.g_level

        # Check for side room / cave generation
        if self.side_room_cool > 0:
            self.side_room_cool -= 1
        elif random.random() < 0.35 and self.feat_cool <= 0:
            if self.gen_side_room(y):
                self.side_room_cool = random.randint(48, 68) if IS_HIRES else random.randint(38, 54)
                self.feat_cool = 5 if IS_HIRES else 4
                return

        if self.feat_cool > 0:
            self.feat_cool -= 1
        else:
            density = min(0.68 if IS_HIRES else 0.62, (0.42 if IS_HIRES else 0.34) + 0.05 * lvl)
            r = random.random()
            placed = False
            if r < density * 0.30:
                placed = self.gen_ledge(y, lvl)
            elif r < density * 0.68:
                placed = self.gen_blocks(y, lvl)
            elif r < density:
                placed = self.gen_platform(y, lvl)
            if placed:
                self.feat_cool = random.randint(1, 3)

        # Free-floating enemies (slightly denser on wider hires shaft)
        enemy_mult = 1.45 if IS_HIRES else 1.0
        pb = min(0.16 if IS_HIRES else 0.11, (0.038 + 0.014 * lvl) * enemy_mult)
        pj = min(0.09 if IS_HIRES else 0.06, (0.014 + 0.010 * lvl) * enemy_mult)
        r = random.random()
        if r < pb + pj:
            c = self.empty_col(y)
            if c > 0:
                self.enemies.append(Enemy(K_BAT if r < pb else K_JELLY, c, y))

    def gen_side_room(self, y):
        """
        Generate a secret side room chamber carved outside the vertical well shaft.
        Scales width and doorway height dynamically for 11x16 vs 21x31/21x32.
        """
        on_left = (random.random() < 0.5)
        is_chest = (random.random() < 0.5)

        door_h = SIDE_ROOM_DOOR_H
        y_ceil = y - 1
        walk_y = y + door_h
        y_floor = walk_y + 1
        landing_w = 3 if IS_HIRES else 2

        for ry in range(y_ceil, y_floor + 1):
            self.ensure_row(ry)

        if on_left:
            wall_x = 0
            self.world[y_ceil][wall_x] = T_WALL
            self.world[y][wall_x] = T_WALL
            for dy in range(1, door_h + 1):
                self.world[y + dy][wall_x] = T_DOOR
            self.world[y_floor][wall_x] = T_WALL

            for lx in range(1, 1 + landing_w):
                for dy in range(1, door_h + 1):
                    self.world[y + dy][lx] = T_EMPTY
                self.world[y_floor][lx] = T_LEDGE

            back_x = -SIDE_ROOM_W
            for x in range(back_x, 0):
                self.set_tile(x, y_ceil, T_WALL)
                for dy in range(0, door_h + 1):
                    self.set_tile(x, y + dy, T_EMPTY)
                self.set_tile(x, y_floor, T_LEDGE)

            for ry in range(y_ceil, y_floor + 1):
                self.set_tile(back_x, ry, T_WALL)

            self.set_tile(back_x + 1, y + 2, T_DOOR)
            self.set_tile(-1, y + 1, T_DOOR)

            interior_x = -(SIDE_ROOM_W // 2)
            landing_col = 1
            side_name = "left"
        else:
            wall_x = RIGHT_WALL_COL
            self.world[y_ceil][wall_x] = T_WALL
            self.world[y][wall_x] = T_WALL
            for dy in range(1, door_h + 1):
                self.world[y + dy][wall_x] = T_DOOR
            self.world[y_floor][wall_x] = T_WALL

            for lx in range(RIGHT_WALL_COL - landing_w, RIGHT_WALL_COL):
                for dy in range(1, door_h + 1):
                    self.world[y + dy][lx] = T_EMPTY
                self.world[y_floor][lx] = T_LEDGE

            back_x = NUM_COLS + SIDE_ROOM_W - 1
            for x in range(NUM_COLS, back_x + 1):
                self.set_tile(x, y_ceil, T_WALL)
                for dy in range(0, door_h + 1):
                    self.set_tile(x, y + dy, T_EMPTY)
                self.set_tile(x, y_floor, T_LEDGE)

            for ry in range(y_ceil, y_floor + 1):
                self.set_tile(back_x, ry, T_WALL)

            self.set_tile(back_x - 1, y + 2, T_DOOR)
            self.set_tile(NUM_COLS, y + 1, T_DOOR)

            interior_x = NUM_COLS + (SIDE_ROOM_W // 2) - 1
            landing_col = RIGHT_WALL_COL - 1
            side_name = "right"

        if is_chest:
            self.set_tile(interior_x, walk_y, T_CHEST)
            self.chests.append([interior_x, walk_y])
            self.spawn_gem(interior_x - 1, walk_y - 1, True)
            self.spawn_gem(interior_x + 1, walk_y - 1, True)
        else:
            self.set_tile(interior_x - 1, y_floor, T_GEMBLOCK)
            self.set_tile(interior_x, y_floor, T_GEMBLOCK)
            self.set_tile(interior_x + 1, y_floor, T_GEMBLOCK)
            self.set_tile(interior_x, walk_y, T_BIGGEM)
            self.set_tile(interior_x - 1, walk_y, T_EMPTY)
            self.set_tile(interior_x + 1, walk_y, T_EMPTY)
            self.big_gems.append([interior_x, walk_y, 3])
            self.spawn_gem(interior_x, walk_y - 2, True)
            self.spawn_gem(interior_x - 1, walk_y - 1, True)
            self.spawn_gem(interior_x + 1, walk_y - 1, True)

        room_data = {
            "side": side_name,
            "y": y,
            "ceil_y": y_ceil,
            "floor_y": y_floor,
            "walk_y": walk_y,
            "door_y": walk_y,
            "door_x": wall_x,
            "landing_col": landing_col,
            "interior_x": interior_x,
            "room_type": "chest" if is_chest else "gem",
            "state": "approach",
            "visited": False,
            "looted": False,
            "completed": False,
            "timer": 0,
        }
        self.side_rooms.append(room_data)
        return True

    def gen_ledge(self, y, lvl):
        length = random.randint(2, 6) if IS_HIRES else random.randint(1, 3)
        thick = (1 if random.random() < 0.55 else (2 if random.random() < 0.85 else 3)) if IS_HIRES else (1 if random.random() < 0.7 else 2)
        min_open = max(3, int(NUM_COLS * 0.30))
        if random.random() < 0.5:
            cols = list(range(1, 1 + length))
        else:
            cols = list(range(NUM_COLS - 1 - length, NUM_COLS - 1))
        for dy in range(thick):
            row = self.ensure_row(y + dy)
            closing = 0
            for c in cols:
                if row[c] in (T_EMPTY, T_BLOCK, T_GEMBLOCK):
                    closing += 1
            if self.row_open_count(row) - closing < min_open:
                return False
        for dy in range(thick):
            row = self.world[y + dy]
            for c in cols:
                row[c] = T_LEDGE
        if random.random() < 0.28 + 0.05 * lvl:
            self.try_spawn_turtle_above(cols, y)
        return True

    def gen_blocks(self, y, lvl):
        w = random.randint(2, 7) if IS_HIRES else random.randint(1, 4)
        h = random.randint(2, 4) if IS_HIRES else random.randint(1, 3)
        x0 = random.randint(1, NUM_COLS - 1 - w)
        gemmy = random.random() < 0.22
        cols = list(range(x0, x0 + w))
        for dy in range(h):
            row = self.ensure_row(y + dy)
            for c in cols:
                if row[c] == T_EMPTY:
                    row[c] = T_GEMBLOCK if (gemmy and random.random() < 0.4) else T_BLOCK
        if random.random() < 0.22 + 0.05 * lvl:
            self.try_spawn_turtle_above(cols, y)
        return True

    def gen_platform(self, y, lvl):
        length = random.randint(3, 7) if IS_HIRES else random.randint(2, 4)
        min_open = max(3, int(NUM_COLS * 0.30))
        x0 = random.randint(1, NUM_COLS - 1 - length)
        cols = list(range(x0, x0 + length))
        row = self.ensure_row(y)
        closing = 0
        for c in cols:
            if row[c] in (T_EMPTY, T_BLOCK, T_GEMBLOCK):
                closing += 1
        if self.row_open_count(row) - closing < min_open:
            return False
        for c in cols:
            if row[c] == T_EMPTY:
                row[c] = T_PLATFORM
        if random.random() < 0.22:
            for c in cols:
                if random.random() < 0.5:
                    self.spawn_gem(c, y - 1, True)
        elif random.random() < 0.25 + 0.04 * lvl:
            self.try_spawn_turtle_above(cols, y)
        return True

    # -------------------------------------------------------------------------
    # Gems, Chests & Particles
    # -------------------------------------------------------------------------
    def spawn_gem(self, x, y, static=False):
        if len(self.gems) >= MAX_GEMS:
            return
        if static:
            self.gems.append([float(x), float(y), 0.0, 0.0, 0, True])
        else:
            self.gems.append([x + random.uniform(-0.3, 0.3), float(y),
                              random.uniform(-0.14, 0.14), random.uniform(-0.30, -0.08),
                              300 + random.randint(0, 90), False])

    def burst(self, x, y, color, n, speed=0.35, grav=0.01, life=14):
        for _ in range(n):
            if len(self.particles) >= MAX_PARTICLES:
                return
            a = random.uniform(0.0, 6.283)
            s = random.uniform(0.3, 1.0) * speed
            ml = life + random.randint(-4, 6)
            self.particles.append([x + 0.5, y + 0.5, math.cos(a) * s, math.sin(a) * s,
                                   ml, ml, color[0], color[1], color[2], grav])

    def damage_big_gem(self, x, y):
        """Damage or shatter a giant gem cluster in a side cave."""
        gem = None
        for bg in self.big_gems:
            if bg[0] == x and bg[1] == y:
                gem = bg
                break
        if gem is None:
            gem = [x, y, 3]
            self.big_gems.append(gem)

        gem[2] -= 1
        self.shake = max(self.shake, 3)
        p = self.pal
        self.burst(x, y, p["gem"], 6, 0.35, 0.01, 14)
        self.burst(x, y, (255, 255, 255), 3, 0.4, 0.01, 10)

        if gem[2] <= 0:
            self.set_tile(x, y, T_EMPTY)
            self.big_gems = [bg for bg in self.big_gems if not (bg[0] == x and bg[1] == y)]
            self.burst(x, y, p["gem"], 18, 0.45, 0.01, 24)
            self.burst(x, y, (255, 255, 255), 10, 0.55, 0.01, 18)
            self.flash_accent = 1.0
            self.shake = max(self.shake, 5)
            num_gems = random.randint(10, 16)
            for _ in range(num_gems):
                self.spawn_gem(x, y)
            self.gem_meter = min(GEM_HIGH_THRESHOLD, self.gem_meter + 8.0)
            self.set_msg("★ SIDE CAVE: GIANT GEM SHATTERED! +" + str(num_gems) + " GEMS ★", 90)
            self.ai_pause = 10

    def open_chest(self, x, y):
        """Open a treasure chest found in a side cave."""
        self.chests_opened += 1
        self.set_tile(x, y, T_EMPTY)
        self.chests = [c for c in self.chests if not (c[0] == x and c[1] == y)]

        gold = self.pal["chest"]
        gemc = self.pal["gem"]
        self.burst(x, y, gold, 12, 0.45, 0.01, 20)
        self.burst(x, y, gemc, 8, 0.35, 0.01, 16)
        self.shake = max(self.shake, 4)
        self.flash_accent = 1.0

        num_gems = random.randint(6, 10)
        for _ in range(num_gems):
            self.spawn_gem(x, y)

        if self.hp < MAX_HP and random.random() < 0.65:
            self.hp = min(MAX_HP, self.hp + 1)
            self.set_msg("★ SIDE CAVE: RELIC OF LIFE! (+1 HP) ★", 90)
        elif random.random() < 0.5:
            self.gem_high = GEM_HIGH_FRAMES
            self.set_msg("★ SIDE CAVE: GEM OVERDRIVE! ★", 90)
        else:
            self.ammo = MAX_AMMO
            self.set_msg("★ SIDE CAVE: CHEST OPENED! +" + str(num_gems) + " GEMS ★", 80)

        self.ai_pause = 12

    # -------------------------------------------------------------------------
    # Hero actions
    # -------------------------------------------------------------------------
    def try_move(self, dx):
        nx = self.px + dx
        t = self.tile(nx, int(self.py))
        if t != T_EMPTY and t != T_PLATFORM and t != T_CHEST and t != T_DOOR:
            if t == T_BIGGEM:
                self.damage_big_gem(nx, int(self.py))
            return False
        self.px = nx
        if t == T_CHEST:
            self.open_chest(nx, int(self.py))
        return True

    def jump(self):
        if self.grounded:
            self.vy = JUMP_VELOCITY
            self.grounded = False
            self.burst(self.px, int(self.py), self.pal["wall_hi"], 3, 0.2, 0.02, 8)

    def shoot(self):
        if self.grounded or self.ammo <= 0 or self.shot_cd > 0:
            return False
        self.ammo -= 1
        self.shot_cd = SHOT_COOLDOWN
        rng = BULLET_RANGE * (1.6 if self.gem_high > 0 else 1.0)
        self.bullets.append([self.px, self.py + 1.0, 0.0, rng])
        if self.vy > SHOT_KICK:
            self.vy = SHOT_KICK
        self.muzzle = 3
        return True

    def land(self):
        self.vy = 0.0
        self.grounded = True
        self.ammo = MAX_AMMO
        c = self.combo
        if c >= 15:
            self.hp = min(MAX_HP, self.hp + 1)
            for _ in range(8):
                self.spawn_gem(self.px, int(self.py) - 1)
            self.set_msg("x" + str(c) + " COMBO!! +1 HP", 75)
            self.flash_accent = 1.0
        elif c >= 8:
            for _ in range(5):
                self.spawn_gem(self.px, int(self.py) - 1)
            self.set_msg("x" + str(c) + " COMBO! Bonus gems", 60)
            self.flash_accent = 0.7
        elif c >= 3:
            self.set_msg("x" + str(c) + " combo", 40)
        self.combo = 0
        self.ai_pause = random.randint(2, 6)
        self.burst(self.px, int(self.py) + 0.4, self.pal["wall_hi"], 3, 0.18, 0.0, 6)

    def take_damage(self):
        self.hp -= 1
        self.invuln = INVULN_FRAMES
        self.vy = DAMAGE_KNOCKBACK
        self.grounded = False
        self.combo = 0
        self.shake = 6
        self.flash_red = 1.0
        self.burst(self.px, int(self.py), self.pal["hp"], 8, 0.4, 0.01, 12)
        if self.hp <= 0:
            self.die()
        else:
            self.set_msg("OUCH! HP " + str(self.hp), 45)

    def die(self):
        self.state = "dying"
        self.state_timer = 0
        self.shake = 10
        self.flash_red = 1.0
        self.burst(self.px, int(self.py), self.pal["player"], 14, 0.5, 0.008, 26)
        self.burst(self.px, int(self.py), self.pal["hp"], 14, 0.35, 0.008, 30)
        depth = int(self.py) - START_ROW
        if depth > self.best_depth:
            self.best_depth = depth
        self.set_msg("GAME OVER -- depth " + str(depth) + " m", 200)

    def kill_enemy(self, e, stomped):
        e.alive = False
        self.kills += 1
        if not self.grounded:
            self.combo += 1
            if self.combo > self.best_combo:
                self.best_combo = self.combo
            if self.combo > self.best_combo_all:
                self.best_combo_all = self.combo
            if self.combo >= 4 and self.combo % 2 == 0:
                self.set_msg("COMBO x" + str(self.combo) + "!", 30)
        p = self.pal
        col = p["danger"] if e.kind == K_TURTLE else (p["jelly"] if e.kind == K_JELLY else p["bat"])
        self.burst(e.x, e.y, col, 7, 0.38, 0.012, 12)
        n = random.randint(1, 2) + (2 if e.kind == K_TURTLE else 0) + (1 if e.kind == K_JELLY else 0)
        for _ in range(n):
            self.spawn_gem(e.x, e.y)
        if stomped:
            self.shake = max(self.shake, 2)

    def hit_enemy(self, e):
        e.hp -= 1
        e.flash = 4
        if e.hp <= 0:
            self.kill_enemy(e, False)

    def collect_gem(self):
        self.gem_count += 1
        self.gem_meter += 1.0
        if self.gem_meter >= GEM_HIGH_THRESHOLD and self.gem_high == 0:
            self.gem_high = GEM_HIGH_FRAMES
            self.gem_meter = 0.0
            self.set_msg("*** GEM HIGH ***", 70)
            self.flash_accent = 0.6

    # -------------------------------------------------------------------------
    # Simulation steps
    # -------------------------------------------------------------------------
    def update_player(self):
        if self.shot_cd > 0:
            self.shot_cd -= 1
        if self.move_cd > 0:
            self.move_cd -= 1
        if self.invuln > 0:
            self.invuln -= 1
        if self.muzzle > 0:
            self.muzzle -= 1

        row = int(self.py)
        # Check if stepped on a chest
        if self.tile(self.px, row) == T_CHEST:
            self.open_chest(self.px, row)

        if self.grounded:
            below = self.tile(self.px, row + 1)
            if below == T_EMPTY:
                self.grounded = False
                self.vy = 0.0
            else:
                return

        self.vy += GRAVITY
        if self.vy > MAX_FALL_SPEED:
            self.vy = MAX_FALL_SPEED
        steps = 1 if abs(self.vy) <= 0.5 else 2
        sdy = self.vy / steps
        for _ in range(steps):
            r0 = int(self.py)
            ny = self.py + sdy
            r1 = int(ny)
            if sdy > 0 and r1 > r0:
                t_below = self.tile(self.px, r1)
                if t_below == T_CHEST:
                    self.open_chest(self.px, r1)
                elif t_below == T_BIGGEM:
                    self.damage_big_gem(self.px, r1)
                    self.vy = STOMP_BOUNCE
                    self.ammo = MAX_AMMO
                    return
                elif t_below != T_EMPTY and t_below != T_DOOR:
                    self.py = float(r0)
                    self.land()
                    return
            elif sdy < 0 and r1 < r0:
                t = self.tile(self.px, r1)
                if t != T_EMPTY and t != T_PLATFORM and t != T_DOOR:
                    self.py = float(r0)
                    self.vy = 0.0
                    return
            self.py = ny

    def update_bullets(self):
        keep = []
        p = self.pal
        for b in self.bullets:
            alive = True
            for _ in range(2):
                cx = b[0]
                cy = int(b[1])
                t = self.tile(cx, cy)
                if t == T_CHEST:
                    self.open_chest(cx, cy)
                    alive = False
                    break
                if t == T_BIGGEM:
                    self.damage_big_gem(cx, cy)
                    alive = False
                    break
                if t == T_BLOCK or t == T_GEMBLOCK:
                    self.set_tile(cx, cy, T_EMPTY)
                    self.burst(cx, cy, p["block"], 4, 0.3, 0.02, 9)
                    if t == T_GEMBLOCK:
                        for _ in range(3):
                            self.spawn_gem(cx, cy)
                    elif random.random() < 0.12:
                        self.spawn_gem(cx, cy)
                    alive = False
                    break
                if t == T_LEDGE or t == T_WALL:
                    self.burst(cx, cy - 0.5, p["bullet"], 2, 0.2, 0.0, 5)
                    alive = False
                    break
                hit = None
                for e in self.enemies:
                    if e.alive and e.x == cx and int(e.y) == cy:
                        hit = e
                        break
                if hit is not None:
                    self.hit_enemy(hit)
                    alive = False
                    break
                b[1] += BULLET_SPEED * 0.5
                b[2] += BULLET_SPEED * 0.5
                if b[2] > b[3]:
                    alive = False
                    break
            if alive:
                keep.append(b)
        self.bullets = keep

    def update_enemies(self):
        py = self.py
        px = self.px
        top = self.cam_i - 10
        bottom = self.cam_i + NUM_ROWS + 3
        lvl = self.level
        playing = self.state == "play"
        keep = []
        for e in self.enemies:
            if not e.alive or e.y < top:
                continue
            keep.append(e)
            if e.y > bottom:
                continue
            if e.flash > 0:
                e.flash -= 1
            e.timer += 1
            if not playing:
                continue

            if e.kind == K_BAT:
                dy = py - e.y
                wake_lo = -4.0 if IS_HIRES else -3.0
                wake_hi = 15.0 if IS_HIRES else 9.0
                if wake_lo < dy < wake_hi:
                    e.awake = True
                if e.awake:
                    period = max(3, 7 - lvl) if IS_HIRES else max(5, 10 - lvl)
                    if e.timer % period == 0 and px != e.x:
                        nx = e.x + (1 if px > e.x else -1)
                        if self.tile(nx, int(e.y)) == T_EMPTY:
                            e.x = nx
                    if abs(dy) > 0.3:
                        step_y = 0.15 if IS_HIRES else 0.11
                        ny = e.y + (step_y if dy > 0 else -step_y)
                        if self.tile(e.x, int(ny)) == T_EMPTY:
                            e.y = ny

            elif e.kind == K_JELLY:
                ny = e.y - 0.025
                if self.tile(e.x, int(ny)) == T_EMPTY:
                    e.y = ny
                if e.timer % 22 == 0:
                    nx = e.x + e.dir
                    if self.tile(nx, int(e.y)) == T_EMPTY:
                        e.x = nx
                    else:
                        e.dir = -e.dir
                if e.timer % 66 == 0:
                    e.dir = -e.dir

            else:  # K_TURTLE
                ry = int(e.y)
                if self.tile(e.x, ry + 1) == T_EMPTY:
                    e.vy = min(0.3, e.vy + 0.03)
                    ny = e.y + e.vy
                    if int(ny) > ry and self.tile(e.x, int(ny)) != T_EMPTY:
                        e.y = float(ry)
                        e.vy = 0.0
                    else:
                        e.y = ny
                else:
                    e.vy = 0.0
                    e.y = float(ry)
                    period = max(8, 16 - lvl)
                    if e.timer % period == 0:
                        nx = e.x + e.dir
                        if self.tile(nx, ry) == T_EMPTY and self.tile(nx, ry + 1) != T_EMPTY:
                            e.x = nx
                        else:
                            e.dir = -e.dir
        self.enemies = keep

    def check_player_collisions(self):
        prow = int(self.py)
        px = self.px
        for e in self.enemies:
            if not e.alive or e.x != px:
                continue
            er = int(e.y)
            if er == prow or (er == prow + 1 and self.vy > 0.10 and (self.py - prow) > 0.5):
                if e.kind != K_TURTLE and self.vy > 0.0 and not self.grounded:
                    # STOMP!
                    self.kill_enemy(e, True)
                    self.vy = STOMP_BOUNCE
                    self.ammo = MAX_AMMO
                    self.invuln = max(self.invuln, 6)
                elif self.invuln == 0:
                    if e.kind != K_TURTLE:
                        e.alive = False
                        self.burst(e.x, e.y, self.pal["bat"], 4, 0.3, 0.01, 8)
                    self.take_damage()
                return

    def update_gems(self):
        keep = []
        px = self.px + 0.0
        py = self.py
        top = self.cam_i - 6
        playing = self.state == "play"
        for g in self.gems:
            if g[1] < top:
                continue
            dx = px - g[0]
            dy = py - g[1]
            d2 = dx * dx + dy * dy
            if playing and d2 < 0.75:
                self.collect_gem()
                continue
            if playing and d2 < GEM_MAGNET_D2:
                g[5] = False
                g[2] = (g[2] + dx * 0.035) * 0.86
                g[3] = (g[3] + dy * 0.035) * 0.86
                g[0] += g[2]
                g[1] += g[3]
                keep.append(g)
                continue
            if not g[5]:
                g[4] -= 1
                if g[4] <= 0:
                    continue
                g[3] = min(0.25, g[3] + 0.012)
                g[2] *= 0.93
                nx = g[0] + g[2]
                cx_wall = int(nx + (0.4 if g[2] > 0 else -0.4))
                if self.tile(cx_wall, int(g[1])) == T_WALL:
                    g[2] = -g[2]
                else:
                    g[0] = nx
                ny = g[1] + g[3]
                cx = int(g[0] + 0.5)
                if g[3] > 0 and int(ny) > int(g[1]) and self.tile(cx, int(ny)) != T_EMPTY:
                    g[3] = 0.0
                else:
                    g[1] = ny
            keep.append(g)
        self.gems = keep
        if self.gem_meter > 0.0:
            self.gem_meter = max(0.0, self.gem_meter - 0.03)
        if self.gem_high > 0:
            self.gem_high -= 1

    def update_particles(self):
        keep = []
        for pt in self.particles:
            pt[4] -= 1
            if pt[4] <= 0:
                continue
            pt[0] += pt[2]
            pt[1] += pt[3]
            pt[3] += pt[9]
            pt[2] *= 0.92
            keep.append(pt)
        self.particles = keep

    # -------------------------------------------------------------------------
    # Balanced AI Pilot: Combat, Side Rooms & Well Diving
    # -------------------------------------------------------------------------
    def update_stuck(self):
        r = int(self.py)
        if r > self.progress_row:
            self.progress_row = r
            self.stuck_frames = 0
            return
        self.stuck_frames += 1
        if self.stuck_frames == 120 or self.stuck_frames == 200:
            self.ai_wander_col = random.randint(1, NUM_COLS - 2)
            self.ai_wander_timer = 60
        if self.stuck_frames > 280:
            for dx in (-1, 0, 1):
                x = self.px + dx
                t = self.tile(x, r + 1)
                if t != T_EMPTY and t != T_WALL:
                    self.set_tile(x, r + 1, T_EMPTY)
                    self.burst(x, r + 1, self.pal["ledge"], 3, 0.25, 0.02, 10)
            self.set_msg("The floor crumbles!", 40)
            self.stuck_frames = 0

    def find_nearest_side_room(self):
        """Find the nearest unvisited side cave within lookahead."""
        best = None
        min_dy = 999.0
        for r in self.side_rooms:
            if r.get("completed", False):
                continue
            dy = r["walk_y"] - self.py
            if -1.0 <= dy <= AI_LOOKAHEAD + 4:
                if dy < min_dy:
                    min_dy = dy
                    best = r
        return best

    def ai_explore_side_room(self):
        """
        AI behavior while interacting with a secret side cave enclave.
        Handles smooth transit through the doorway without border ping-pong,
        looting the chamber, and cleanly returning to the shaft.
        """
        r = self.active_side_room
        if r is None or r.get("completed", False):
            # Fallback towards shaft center
            if self.px < 1:
                step = 1
            elif self.px > NUM_COLS - 2:
                step = -1
            else:
                return
            if self.move_cd == 0:
                if self.try_move(step):
                    self.move_cd = MOVE_COOLDOWN
            return

        if not r.get("visited", False):
            r["visited"] = True
            if not r.get("counted", False):
                r["counted"] = True
                self.rooms_visited += 1

        r["timer"] += 1
        is_left = (r["side"] == "left")
        max_room_time = 135 if IS_HIRES else 95
        gem_collect_cutoff = 110 if IS_HIRES else 75

        # --- Phase: ENTER ---
        if r["state"] in ("approach", "enter"):
            r["state"] = "enter"
            target_x = r["interior_x"]
            step = -1 if is_left else 1
            if self.px != target_x:
                if self.move_cd == 0:
                    if self.try_move(step):
                        self.move_cd = MOVE_COOLDOWN
                self.ai_intent = "Entering Side Cave"
            if abs(self.px - target_x) <= 2:
                r["state"] = "explore"
            return

        # --- Phase: EXIT ---
        if r["state"] == "exit" or r["timer"] > max_room_time:
            r["state"] = "exit"
            exited = (self.px >= r["landing_col"]) if is_left else (self.px <= r["landing_col"])
            if not exited:
                step = 1 if is_left else -1
                if self.move_cd == 0:
                    if self.try_move(step):
                        self.move_cd = MOVE_COOLDOWN
                self.ai_intent = "Exiting Side Cave"
            else:
                # Fully exited onto the landing ledge in the shaft!
                r["state"] = "done"
                r["completed"] = True
                self.active_side_room = None
                self.set_msg("Leaving cave -- diving resumes!", 45)
                self.ai_target = CENTER_COL
                self.ai_intent = "Diving"
            return

        # --- Phase: EXPLORE ---
        self.ai_intent = "Exploring Side Cave"
        if r["room_type"] == "chest":
            cx = r["interior_x"]
            if self.px != cx:
                step = 1 if cx > self.px else -1
                if self.move_cd == 0:
                    if self.try_move(step):
                        self.move_cd = MOVE_COOLDOWN
                self.ai_intent = "Reaching Relic Chest"
            else:
                if self.tile(cx, int(self.py)) == T_CHEST:
                    self.open_chest(cx, int(self.py))
                r["looted"] = True
                r["state"] = "exit"
                self.ai_pause = 14
                self.ai_intent = "Opening Relic Chest!"
        else:  # "gem"
            gx = r["interior_x"]
            big_gem_alive = any(bg[0] == gx for bg in self.big_gems) or (self.tile(gx, int(self.py)) == T_BIGGEM)
            if big_gem_alive:
                dist = abs(self.px - gx)
                if dist > 1:
                    step = 1 if gx > self.px else -1
                    if self.move_cd == 0:
                        if self.try_move(step):
                            self.move_cd = MOVE_COOLDOWN
                    self.ai_intent = "Approaching Giant Gem"
                else:
                    if self.move_cd == 0:
                        if self.grounded and random.random() < 0.65:
                            self.jump()
                        if not self.grounded and self.ammo > 0 and self.shot_cd == 0:
                            self.shoot()
                            self.ai_intent = "Blasting Giant Gem!"
                        else:
                            self.damage_big_gem(gx, int(self.py))
                            self.ai_intent = "Striking Giant Gem!"
                        self.move_cd = MOVE_COOLDOWN + 1
            else:
                # Check for loose gems inside the cave
                room_gems = [g for g in self.gems if (g[0] < 0 if is_left else g[0] >= NUM_COLS)]
                if room_gems and r["timer"] < gem_collect_cutoff:
                    best_g = min(room_gems, key=lambda g: abs(g[0] - self.px))
                    step = 1 if best_g[0] > self.px else -1
                    if self.move_cd == 0:
                        if self.try_move(step):
                            self.move_cd = MOVE_COOLDOWN
                    self.ai_intent = "Collecting Cave Gems"
                else:
                    r["looted"] = True
                    r["state"] = "exit"
                    self.ai_intent = "Cave Cleared -> Exiting"

    def find_nearest_chest(self):
        """Find the nearest side cave treasure chest within lookahead."""
        best = None
        min_dy = 999.0
        for c in self.chests:
            dy = c[1] - self.py
            if -1.0 <= dy <= AI_LOOKAHEAD + 3:
                if dy < min_dy:
                    min_dy = dy
                    best = c
        return best

    def is_stomp_path_open(self, start_y, enemy):
        """
        Verify if the enemy can physically be reached by a vertical stomp from above.
        If an enemy is under an indestructible rock ledge (T_LEDGE) or wall (T_WALL),
        a stomp from above is physically impossible!
        """
        if enemy.x <= 0 or enemy.x >= NUM_COLS - 1:
            return False
        ey = int(enemy.y)
        p_row = int(start_y)
        # Check all cells directly above the enemy up to the hero's height
        for y in range(max(0, p_row), ey):
            t = self.tile(enemy.x, y)
            if t == T_LEDGE or t == T_WALL:
                return False
        return True

    def find_stomp_target(self):
        """Find the best stompable enemy (bat or jelly) to intercept."""
        best = None
        best_score = -999.0
        now = self.frame
        for e in self.enemies:
            if not e.alive or e.kind == K_TURTLE:
                continue
            # If recently lost interest in this enemy, skip it!
            if now < getattr(e, 'ignored_until', 0):
                continue
            dy = e.y - self.py
            if 0.5 <= dy <= STOMP_SEARCH_DEPTH:
                # Must be physically reachable from above (not shielded under a rock ceiling)
                if not self.is_stomp_path_open(self.py, e):
                    continue
                dx = abs(e.x - self.px)
                # Score based on proximity and combo priority
                sc = (22.0 / (1.0 + dy * 0.35 + dx * 0.65)) + (min(10.0, self.combo * 2.0))
                # Penalize based on past failed attempts
                sc -= getattr(e, 'failed_attempts', 0) * 8.0
                if sc > best_score:
                    best_score = sc
                    best = e
        return best

    def ai_update(self):
        self.update_stuck()
        if self.ai_wander_timer > 0:
            self.ai_wander_timer -= 1
        if self.ai_pause > 0:
            self.ai_pause -= 1
            return

        # Continuous transit control during side room entry, exploration, or exit
        if self.active_side_room is not None:
            r = self.active_side_room
            if r.get("completed", False):
                self.active_side_room = None
            elif (0 <= self.px < NUM_COLS) and (self.py > r["floor_y"] + 0.8) and r["state"] in ("approach", "enter"):
                r["completed"] = True
                self.active_side_room = None
            elif r["state"] in ("enter", "explore", "exit") or (self.px < 0 or self.px >= NUM_COLS):
                self.ai_explore_side_room()
                return

        self.active_side_room = self.find_nearest_side_room()
        self.ai_target_chest = self.find_nearest_chest()
        self.ai_stomp_target = self.find_stomp_target()

        # Frustration & patience tracking for airborne stomp targets
        if self.ai_stomp_target is not None:
            t = self.ai_stomp_target
            t.pursuit_frames = getattr(t, 'pursuit_frames', 0) + 1
            max_pursuit = 48 if IS_HIRES else 36
            if t.pursuit_frames > max_pursuit or getattr(t, 'failed_attempts', 0) >= 2:
                t.ignored_until = self.frame + 160
                self.ai_stomp_target = None
                self.ai_target = CENTER_COL
                self.set_msg("Enemy unreachable -- moving on!", 35)
                self.ai_intent = "Lost interest -> Diving"

        if self.grounded:
            self.ai_grounded()
        else:
            target = self.ai_choose_column()
            self.ai_target = target
            if self.move_cd == 0 and target != self.px:
                if self.try_move(1 if target > self.px else -1):
                    self.move_cd = MOVE_COOLDOWN
            self.ai_airborne_combat_and_hover()

    def ai_choose_column(self):
        row = int(self.py)
        px = self.px
        ammo = self.ammo
        scores = [-999.0] * NUM_COLS

        # Evaluate column traversability
        for c in range(1, NUM_COLS - 1):
            if c != px:
                step = 1 if c > px else -1
                x = px + step
                ok = True
                while True:
                    t = self.tile(x, row)
                    if t != T_EMPTY and t != T_PLATFORM and t != T_CHEST and t != T_DOOR:
                        ok = False
                        break
                    if x == c:
                        break
                    x += step
                if not ok:
                    continue

            # Base preference: slight center pull and inertia
            s = -0.32 * abs(c - px) - 0.08 * abs(c - CENTER_COL)
            if c == self.ai_target:
                s += 0.8

            # Modest lookahead openness (avoid slamming bedrock ledges)
            free = 0.0
            for k in range(1, AI_LOOKAHEAD + 1):
                t = self.tile(c, row + k)
                if t == T_EMPTY:
                    free += 1.0
                elif t == T_BLOCK or t == T_GEMBLOCK:
                    if ammo <= 1:
                        break
                    free += 0.3
                    if t == T_GEMBLOCK:
                        s += 1.8
                elif t == T_CHEST:
                    s += 8.0
                    free += 0.5
                else:
                    break
            s += free * 0.12  # Low down-shaft bias so we don't ignore combat/rooms
            scores[c] = s

        # --- Priority 1: Side Cave Interception ---
        if self.active_side_room is not None and not self.active_side_room.get("completed", False):
            r = self.active_side_room
            if r.get("state") == "approach":
                dy = r["walk_y"] - self.py
                if -1.0 <= dy <= AI_LOOKAHEAD + 4:
                    tc = r["landing_col"]
                    obstructed = False
                    if dy > 3.0:
                        for check_y in range(int(self.py) + 1, r["walk_y"]):
                            t = self.tile(tc, check_y)
                            if t in (T_PLATFORM, T_LEDGE, T_WALL):
                                obstructed = True
                                break
                    if not obstructed:
                        weight = 34.0 / (1.0 + max(0.0, dy) * 0.16)
                        scores[tc] += weight
                        for step_col in range(min(px, tc), max(px, tc) + 1):
                            scores[step_col] += weight * 0.45
                        self.ai_intent = "Guiding to Side Cave"

        # --- Priority 2: Stompable Enemy Hunting (Combat Engagement) ---
        elif self.ai_stomp_target is not None:
            e = self.ai_stomp_target
            dy = e.y - self.py
            pull = 22.0 + min(12.0, self.combo * 2.5)
            scores[e.x] += pull / (1.0 + dy * 0.2)
            # Smooth steering gradient towards the enemy
            for step_col in range(min(px, e.x), max(px, e.x) + 1):
                scores[step_col] += (pull * 0.45) / (1.0 + dy * 0.2)
            kname = "Bat" if e.kind == K_BAT else "Jelly"
            self.ai_intent = "Hunting Stomp (%s)" % kname

        # --- Danger / Red Spiked Turtles ---
        for e in self.enemies:
            if not e.alive:
                continue
            dy = e.y - self.py
            if dy < -1.5 or dy > AI_LOOKAHEAD:
                continue
            ex = e.x
            if e.kind == K_TURTLE:
                if ammo >= 2 and dy > 1.8:
                    # Safe to shoot down
                    scores[ex] += 2.0
                else:
                    # Dangerous spikes: steer clear!
                    pen = 36.0 / (1.0 + max(0.0, dy) * 0.28)
                    scores[ex] -= pen
                    if ex > 1:
                        scores[ex - 1] -= pen * 0.35
                    if ex < NUM_COLS - 2:
                        scores[ex + 1] -= pen * 0.35

        # --- Gems & Loot Magnet ---
        for g in self.gems:
            dy = g[1] - self.py
            if -1.5 < dy < AI_LOOKAHEAD:
                gx = int(g[0] + 0.5)
                if 1 <= gx <= NUM_COLS - 2:
                    scores[gx] += 2.2 / (1.0 + abs(dy) * 0.3)

        if self.ai_wander_timer > 0:
            scores[self.ai_wander_col] += 8.0

        best = px
        bs = scores[px]
        for c in range(1, NUM_COLS - 1):
            if scores[c] > bs + 0.01:
                best = c
                bs = scores[c]

        if self.ai_wander_timer > 0:
            self.ai_intent = "Searching path"
        elif self.active_side_room is not None and not self.active_side_room.get("completed", False):
            self.ai_intent = "Guiding to Side Cave"
        elif self.ai_stomp_target is not None:
            if best == self.ai_stomp_target.x:
                self.ai_intent = "Dive Stomp!"
            else:
                self.ai_intent = "Aligning Stomp"
        elif best != px:
            self.ai_intent = "Steering"
        else:
            self.ai_intent = "Diving"

        return best

    def ai_airborne_combat_and_hover(self):
        """
        Airborne combat handling:
        1. Gunboot Recoil Hover: Taps shots to brake fall speed and glide horizontally
           into alignment with an enemy or side room.
        2. Gunboot Blasting: Fires downward to destroy red turtles or obstacles.
        """
        row = int(self.py)
        px = self.px

        # --- Recoil Hover to adjust horizontal trajectory ---
        hover_max_dy = 7.5 if IS_HIRES else 4.5
        if self.ammo > 1 and self.vy > 0.08 and self.shot_cd == 0:
            should_hover = False

            # Hovering to align a stomp
            if self.ai_stomp_target is not None:
                t = self.ai_stomp_target
                dx = abs(t.x - px)
                dy = t.y - self.py
                hovers = getattr(t, 'hover_bursts', 0)
                # Max 2 hover attempts per target; if more, let gravity drop naturally
                if hovers < 2 and dx > 0 and 0.8 < dy < hover_max_dy:
                    should_hover = True
                    t.hover_bursts = hovers + 1
                elif hovers >= 2:
                    t.failed_attempts = getattr(t, 'failed_attempts', 0) + 1
                    if t.failed_attempts >= 2:
                        t.ignored_until = self.frame + 160
                        self.ai_stomp_target = None
                        self.ai_intent = "Bypassing unreachable enemy"

            # Hovering to land smoothly at a side cave entrance
            elif self.active_side_room is not None and not self.active_side_room.get("completed", False):
                r = self.active_side_room
                if r.get("state") == "approach":
                    dy = r["walk_y"] - self.py
                    dx = abs(r["landing_col"] - px)
                    if dx <= (3 if IS_HIRES else 2) and 0.5 < dy < hover_max_dy:
                        should_hover = True

            if should_hover:
                self.shoot()
                self.ai_intent = "Hover: Aligning"
                return

        # --- Gunboot Blasting downward ---
        if self.shot_cd > 0 or self.ammo <= 0:
            return

        scan_depth = 13 if IS_HIRES else 8
        block_dist = 5 if IS_HIRES else 3
        gemblock_dist = 9 if IS_HIRES else 6
        for k in range(1, scan_depth):
            cy = row + k
            t = self.tile(px, cy)
            if t == T_LEDGE or t == T_WALL:
                break
            if t == T_CHEST:
                # Shoot to open chest from above
                if self.shoot():
                    self.ai_intent = "Opening Chest!"
                return
            if t == T_BLOCK or t == T_GEMBLOCK:
                if k <= block_dist or (t == T_GEMBLOCK and k <= gemblock_dist):
                    if self.shoot():
                        self.ai_intent = "Blasting blocks"
                    return
                break
            for e in self.enemies:
                if e.alive and e.x == px and int(e.y) == cy:
                    if e.kind == K_TURTLE:
                        # Blast spiked turtle with gunboots!
                        if self.shoot():
                            self.ai_intent = "Gunboot Strike: Turtle"
                        return
                    elif not e.ai_stomp or (self.ammo >= 6 and random.random() < 0.12):
                        if self.shoot():
                            self.ai_intent = "Gunboots: FIRE!"
                        return
                    else:
                        self.ai_intent = "Going for the stomp"
                        return

        # Style shots & GEM HIGH spray
        if (self.ammo == MAX_AMMO and random.random() < 0.03) or (self.gem_high > 0 and random.random() < 0.08):
            if self.shoot():
                self.ai_intent = "Style shot"

    def ai_find_gap(self):
        row = int(self.py)
        px = self.px
        best = None
        best_s = 1e9
        for dirn in (-1, 1):
            x = px
            while 1 <= x <= NUM_COLS - 2:
                if x != px:
                    t = self.tile(x, row)
                    if t != T_EMPTY and t != T_PLATFORM and t != T_CHEST and t != T_DOOR:
                        break
                if self.tile(x, row + 1) == T_EMPTY:
                    s = abs(x - px)
                    if x == self.ai_target:
                        s -= 0.5
                    for e in self.enemies:
                        if e.alive and e.kind == K_TURTLE and e.x == x and 0 < e.y - self.py < 5:
                            s += 6.0
                    if self.ai_wander_timer > 0:
                        s += abs(x - self.ai_wander_col) * 0.8
                    if s < best_s:
                        best_s = s
                        best = x
                    break
                x += dirn
        return best

    def ai_grounded(self):
        """
        Tactical grounded behavior:
        1. Explores side caves and opens chests on this platform.
        2. Engages enemies on the platform or hovering above (combat engagement).
        3. Blasts gem blocks and collects loose gems.
        4. Navigates to the ledge gap to continue the dive.
        """
        row = int(self.py)
        px = self.px

        # --- 1. Explore side cave on this tier ---
        if self.active_side_room is not None and not self.active_side_room.get("completed", False):
            r = self.active_side_room
            if abs(r["walk_y"] - row) <= 1.5:
                if r.get("state") == "approach":
                    r["state"] = "enter"
                self.ai_explore_side_room()
                return

        # --- 2. Engage enemies on or near the platform ---
        for e in self.enemies:
            if not e.alive:
                continue
            er = int(e.y)
            # Turtle on the same platform
            if er == row and abs(e.x - px) <= 3:
                if abs(e.x - px) <= 1:
                    self.jump()
                    self.ai_intent = "Hop over red turtle"
                    return
                else:
                    self.jump()
                    self.shoot()
                    self.ai_intent = "Jump-shoot turtle"
                    return
            # Bat or jelly hovering directly above the platform
            elif -2 <= er - row < 0 and abs(e.x - px) <= 2:
                if self.frame >= getattr(e, 'ignored_until', 0):
                    if self.is_stomp_path_open(row - 2, e):
                        hops = getattr(e, 'ground_hop_count', 0)
                        if hops < 2:
                            e.ground_hop_count = hops + 1
                            self.jump()
                            self.ai_intent = "Hop-stomp hovering enemy"
                            return
                        else:
                            e.ignored_until = self.frame + 160
                            self.set_msg("Enemy unreachable -- moving on!", 30)

        # --- 3. Blast gem blocks on this tier ---
        for dx in (0, -1, 1):
            bx = px + dx
            if 1 <= bx <= NUM_COLS - 2:
                if self.tile(bx, row + 1) == T_GEMBLOCK:
                    self.jump()
                    self.shoot()
                    self.ai_intent = "Cracking Gem Block"
                    return

        # --- 4. Collect loose gems on the platform ---
        for g in self.gems:
            if abs(int(g[1]) - row) <= 1 and abs(int(g[0]) - px) <= 3:
                gx = int(g[0] + 0.5)
                if gx != px and self.move_cd == 0:
                    if self.try_move(1 if gx > px else -1):
                        self.move_cd = MOVE_COOLDOWN + 1
                    self.ai_intent = "Collecting gems"
                    return

        # --- 5. Find gap and dive to the next depth ---
        gap = self.ai_find_gap()
        if gap is None:
            self.jump()
            self.ai_intent = "Jump & blast through"
            return
        self.ai_target = gap
        if random.random() < 0.008:
            self.jump()
            self.ai_intent = "Style hop"
            return
        if self.move_cd == 0 and gap != px:
            if self.try_move(1 if gap > px else -1):
                self.move_cd = MOVE_COOLDOWN + 1
        self.ai_intent = "Walking to ledge"

    # -------------------------------------------------------------------------
    # Area / palette management
    # -------------------------------------------------------------------------
    def start_area_transition(self, lv):
        self.level = lv
        self.pal_from = self.pal
        self.pal_to = AREAS[lv % len(AREAS)]
        self.pal_t = 0.0
        self.flash_white = 0.8
        healed = self.hp < MAX_HP
        self.hp = min(MAX_HP, self.hp + 1)
        loop = lv // len(AREAS) + 1
        name = self.pal_to["name"]
        if loop > 1:
            name += " (Loop " + str(loop) + ")"
        self.set_msg("TIME VOID -> " + name + (" +1 HP" if healed else ""), 100)

    def update_palette(self):
        if self.pal_t < 1.0:
            self.pal_t = min(1.0, self.pal_t + 1.0 / PAL_TRANSITION_FRAMES)
            u = self.pal_t
            ease = 0.5 - 0.5 * math.cos(math.pi * u)
            self.pal = blend_palette(self.pal_from, self.pal_to, ease)
            if self.pal_t >= 1.0:
                self.pal = self.pal_to

    # -------------------------------------------------------------------------
    # Frame update
    # -------------------------------------------------------------------------
    def update(self):
        self.frame += 1
        if self.msg_timer > 0:
            self.msg_timer -= 1
            if self.msg_timer == 0:
                self.msg = ""

        if self.state == "play":
            self.ai_update()
            self.update_player()
            self.update_enemies()
            self.check_player_collisions()
            self.update_bullets()
            if self.level_triggers and int(self.py) >= self.level_triggers[0][0]:
                _, lv = self.level_triggers.pop(0)
                self.start_area_transition(lv)
            depth = int(self.py) - START_ROW
            if depth > self.best_depth:
                self.best_depth = depth
        else:
            self.update_enemies()
            self.update_bullets()
            self.state_timer += 1
            if self.state == "dying" and self.state_timer > 60:
                self.state = "gameover"
                self.state_timer = 0

        self.update_gems()
        self.update_particles()
        self.update_palette()

        # Camera: locks while falling, lags while rising
        if self.state == "play":
            if self.active_side_room is not None and self.active_side_room.get("state") in ("enter", "explore", "exit"):
                # Center the side cave vertically on the active panel
                target = self.active_side_room["floor_y"] - float(SIDE_CAVE_FLOOR_SCREEN_ROW)
                self.cam_y += (target - self.cam_y) * 0.16
            else:
                target = self.py - PLAYER_SCREEN_ROW
                if target > self.cam_y:
                    self.cam_y = target
                else:
                    self.cam_y += (target - self.cam_y) * 0.08
            if self.py < self.cam_y + 1.0:
                self.cam_y = self.py - 1.0
            self.cam_i = int(self.cam_y)

            # Camera horizontal scroll: smooth pan into side room or back to shaft
            target_cam_x = 0.0
            if self.active_side_room is not None and not self.active_side_room.get("completed", False):
                r = self.active_side_room
                if r["state"] in ("enter", "explore"):
                    target_cam_x = -CAM_SIDE_PAN if r["side"] == "left" else CAM_SIDE_PAN
                elif r["state"] == "exit":
                    if r["side"] == "left":
                        target_cam_x = 0.0 if self.px >= 0 else -CAM_SIDE_PAN
                    else:
                        target_cam_x = 0.0 if self.px <= RIGHT_WALL_COL else CAM_SIDE_PAN
            elif self.px < 0:
                target_cam_x = -CAM_SIDE_PAN
            elif self.px >= NUM_COLS:
                target_cam_x = CAM_SIDE_PAN

            if abs(target_cam_x - self.cam_x) > 0.01:
                self.cam_x += (target_cam_x - self.cam_x) * 0.22
                if abs(target_cam_x - self.cam_x) < 0.04:
                    self.cam_x = target_cam_x
            else:
                self.cam_x = target_cam_x
            self.cam_x_i = int(round(self.cam_x))

        if self.shake > 0:
            self.shake -= 1
            self.shake_offset = random.randint(-1, 1)
        else:
            self.shake_offset = 0

        self.flash_red *= 0.82
        self.flash_white *= 0.88
        self.flash_accent *= 0.86

        if self.state == "gameover":
            self.fade -= 1.0 / 45.0
            if self.fade <= 0.0:
                self.reset_run()
                return
        elif self.fade < 1.0:
            self.fade = min(1.0, self.fade + 0.05)

        self.generate_until(self.cam_i + NUM_ROWS + 8)
        if self.frame % 30 == 0:
            self.prune()

    # -------------------------------------------------------------------------
    # Rendering
    # -------------------------------------------------------------------------
    def put(self, x, wy, c, a=1.0, add=False):
        sr = wy - self.cam_i - self.shake_offset
        if sr < 0 or sr >= NUM_ROWS:
            return
        sx = x - self.cam_x_i
        if sx < 0 or sx >= NUM_COLS:
            return
        idx = FB_INDEX_LUT[NUM_ROWS - 1 - sr][sx]
        if add:
            self.fb_r[idx] += c[0] * a
            self.fb_g[idx] += c[1] * a
            self.fb_b[idx] += c[2] * a
        else:
            self.fb_r[idx] = c[0] * a
            self.fb_g[idx] = c[1] * a
            self.fb_b[idx] = c[2] * a

    def render(self):
        p = self.pal
        R = self.fb_r
        G = self.fb_g
        B = self.fb_b
        cam_i = self.cam_i + self.shake_offset
        cam_x_i = self.cam_x_i
        frame = self.frame
        world = self.world
        voids = self.void_rows
        bg = p["bg"]
        wl = p["wall_lo"]
        wh = p["wall_hi"]
        blk = p["block"]
        gbk = p["gemblock"]
        plat = p["platform"]
        ldg = p["ledge"]
        gemc = p["gem"]
        chestc = p["chest"]
        doorc = p["door"]
        par = int(self.cam_y * 0.5)
        gpulse = 0.5 + 0.5 * math.sin(frame * 0.22)

        # --- Tiles, walls, background, side rooms ---
        for sr in range(NUM_ROWS):
            wy = cam_i + sr
            lut = FB_INDEX_LUT[NUM_ROWS - 1 - sr]
            row = world.get(wy)
            in_void = wy in voids
            yy = wy & 1023
            pyy = (par + sr) & 1023
            for sx in range(NUM_COLS):
                idx = lut[sx]
                wx = sx + cam_x_i
                if cam_x_i == 0:
                    if row is None:
                        t = T_WALL if (sx == 0 or sx == NUM_COLS - 1) else T_EMPTY
                    else:
                        t = row[sx]
                else:
                    t = self.tile(wx, wy)

                if t == T_EMPTY:
                    if wx < 0 or wx >= NUM_COLS:
                        r = bg[0] + 6.0
                        g = bg[1] + 4.0
                        b = bg[2] + 7.0
                        if ((wy * 31) ^ (wx * 17) ^ (frame >> 3)) % 23 == 0:
                            r += 16.0
                            g += 12.0
                            b += 18.0
                    else:
                        r, g, b = bg
                        h = ((pyy * 53) ^ (wx * 29)) % 41
                        if in_void:
                            tw = (h + (frame >> 2)) % 19
                            if tw == 0:
                                r += gemc[0] * 0.30
                                g += gemc[1] * 0.30
                                b += gemc[2] * 0.30
                            elif tw == 7:
                                r += 40.0
                                g += 40.0
                                b += 55.0
                        elif h == 0:
                            r += wl[0] * 0.18
                            g += wl[1] * 0.18
                            b += wl[2] * 0.18
                elif t == T_WALL:
                    h = ((yy * 37) ^ (wx * 91) ^ ((yy >> 2) * 17)) & 15
                    if in_void:
                        f = 0.12 + 0.10 * ((h + (frame >> 3)) % 4 == 0)
                        r = wl[0] * f
                        g = wl[1] * f
                        b = wl[2] * f
                    else:
                        u = (h / 15.0) * 0.8
                        r = wl[0] + (wh[0] - wl[0]) * u
                        g = wl[1] + (wh[1] - wl[1]) * u
                        b = wl[2] + (wh[2] - wl[2]) * u
                        if ((yy + (0 if (wx % 2 == 0) else 2)) & 3) == 0:
                            r *= 0.55
                            g *= 0.55
                            b *= 0.55
                elif t == T_DOOR:
                    # Side room entrance / torch archway in the wall
                    f = 0.60 + 0.40 * math.sin(frame * 0.25 + wy * 1.5)
                    r = doorc[0] * f
                    g = doorc[1] * f
                    b = doorc[2] * f
                elif t == T_CHEST:
                    # Glowing golden treasure chest with rhythmic glints
                    pulse = 0.72 + 0.28 * math.sin(frame * 0.35 + wy)
                    r = chestc[0] * pulse
                    g = chestc[1] * pulse
                    b = chestc[2] * (0.6 + 0.4 * pulse)
                    if (frame >> 2) & 1:
                        r = min(255.0, r + 50.0)
                        g = min(255.0, g + 40.0)
                        b = min(255.0, b + 50.0)
                elif t == T_BIGGEM:
                    # Giant glowing pink/ruby crystalline gem cluster
                    pulse = 0.70 + 0.30 * math.sin(frame * 0.30 + wx * 1.5)
                    r = min(255.0, gemc[0] * pulse + 35.0)
                    g = gemc[1] * pulse
                    b = min(255.0, gemc[2] * pulse + 45.0)
                    if (frame >> 1) & 1:
                        r = min(255.0, r + 60.0)
                        g = min(255.0, g + 50.0)
                        b = min(255.0, b + 60.0)
                elif t == T_BLOCK or t == T_GEMBLOCK:
                    c = blk if t == T_BLOCK else gbk
                    f = 0.80 if ((wx + wy) & 1) else 0.95
                    above_t = self.tile(wx, wy - 1)
                    if above_t != T_BLOCK and above_t != T_GEMBLOCK:
                        f = 1.05
                    r = c[0] * f
                    g = c[1] * f
                    b = c[2] * f
                    if t == T_GEMBLOCK:
                        a = 0.25 + 0.35 * gpulse
                        r += (gemc[0] - r) * a
                        g += (gemc[1] - g) * a
                        b += (gemc[2] - b) * a
                elif t == T_PLATFORM:
                    r = plat[0] * 0.75
                    g = plat[1] * 0.75
                    b = plat[2] * 0.75
                else:  # T_LEDGE
                    r, g, b = ldg
                    above_t = self.tile(wx, wy - 1)
                    if above_t == T_EMPTY:
                        r = (r + wh[0]) * 0.5
                        g = (g + wh[1]) * 0.5
                        b = (b + wh[2]) * 0.5
                R[idx] = r
                G[idx] = g
                B[idx] = b

        # --- Gems ---
        for gm in self.gems:
            gx = int(gm[0] + 0.5)
            gy = int(gm[1] + 0.5)
            tw = 0.65 + 0.35 * math.sin(frame * 0.5 + gm[0] * 3.1 + gm[1] * 1.7)
            if not gm[5] and gm[4] < 60 and (frame & 2):
                tw *= 0.3
            self.put(gx, gy, gemc, tw)

        # --- Enemies ---
        for e in self.enemies:
            if not e.alive:
                continue
            ey = int(e.y)
            if e.flash > 0:
                self.put(e.x, ey, (255, 255, 255))
                continue
            if e.kind == K_BAT:
                flap = (e.timer >> 2) & 1
                f = 1.0 if flap else 0.55
                if not e.awake:
                    f *= 0.7
                self.put(e.x, ey, p["bat"], f)
                if IS_HIRES:
                    wing_y = ey - 1 if flap else ey
                    if e.x > 1:
                        self.put(e.x - 1, wing_y, p["bat"], f * 0.42, True)
                    if e.x < NUM_COLS - 2:
                        self.put(e.x + 1, wing_y, p["bat"], f * 0.42, True)
            elif e.kind == K_JELLY:
                f = 0.65 + 0.35 * math.sin(e.timer * 0.15)
                if e.hp < 2:
                    f *= 0.6
                self.put(e.x, ey, p["jelly"], f)
                if IS_HIRES:
                    self.put(e.x, ey + 1, p["jelly"], f * 0.38, True)
            else:
                dc = p["danger"]
                f = 0.85 + 0.15 * ((e.timer >> 2) & 1)
                self.put(e.x, ey, dc, f)
                # Spikes: faint red aura above telegraphs "do not stomp"
                self.put(e.x, ey - 1, dc, 0.28 + 0.12 * ((e.timer >> 3) & 1), True)
                if IS_HIRES:
                    if e.x > 1:
                        self.put(e.x - 1, ey, dc, 0.22, True)
                    if e.x < NUM_COLS - 2:
                        self.put(e.x + 1, ey, dc, 0.22, True)

        # --- Bullets ---
        bc = p["bullet"]
        for bl in self.bullets:
            by = int(bl[1])
            self.put(bl[0], by, bc)
            self.put(bl[0], by - 1, bc, 0.35 if IS_HIRES else 0.30, True)
            if IS_HIRES:
                self.put(bl[0], by - 2, bc, 0.18, True)
            if self.gem_high > 0:
                self.put(bl[0] - 1, by, gemc, 0.25, True)
                self.put(bl[0] + 1, by, gemc, 0.25, True)

        # --- Hero ---
        if self.state == "play":
            prow = int(self.py)
            visible = not (self.invuln > 6 and (frame >> 1) & 1)
            if visible:
                pc = p["player"]
                if self.gem_high > 0:
                    pc = lerp_rgb(pc, gemc, 0.35 + 0.35 * gpulse)
                self.put(self.px, prow, pc)
                if IS_HIRES:
                    # Subtle hero head/scarf highlight so the diver pops on 21x31/21x32
                    scarf_c = p["accent"] if self.gem_high == 0 else gemc
                    self.put(self.px, prow - 1, scarf_c, 0.45, True)
            if self.muzzle > 0:
                self.put(self.px, prow + 1, p["accent"], 0.6 + 0.15 * self.muzzle, True)
                self.put(self.px, prow + 1, bc, 0.5, True)

        # --- Particles ---
        for pt in self.particles:
            a = pt[4] / pt[5]
            self.put(int(pt[0]), int(pt[1]), (pt[6], pt[7], pt[8]), a * 0.9, True)

        # --- HUD on the walls (faded out when side room camera is scrolled) ---
        hud_alpha = max(0.0, 1.0 - abs(self.cam_x) * 0.25)
        if HUD_ON_WALLS and self.state == "play" and hud_alpha > 0.05:
            hpc = p["hp"]
            ac = gemc if self.gem_high > 0 else p["accent"]
            if IS_HIRES:
                # 2px-tall HP pips with 1px spacing down top of left wall
                for i in range(MAX_HP):
                    base_r = NUM_ROWS - 1 - i * 3
                    active = (i < self.hp)
                    f = hud_alpha * ((0.45 + 0.55 * gpulse) if (active and self.hp == 1) else (1.0 if active else 0.08))
                    for dy in (0, 1):
                        rr = base_r - dy
                        if 0 <= rr < NUM_ROWS:
                            idx = FB_INDEX_LUT[rr][0]
                            R[idx] = hpc[0] * f
                            G[idx] = hpc[1] * f
                            B[idx] = hpc[2] * f
                # 2px-tall Ammo bars rising from bottom of right wall
                for i in range(MAX_AMMO):
                    active = (i < self.ammo)
                    f = hud_alpha if active else (0.07 * hud_alpha)
                    for dy in (0, 1):
                        rr = i * 2 + dy
                        if 0 <= rr < NUM_ROWS:
                            idx = FB_INDEX_LUT[rr][NUM_COLS - 1]
                            R[idx] = ac[0] * f
                            G[idx] = ac[1] * f
                            B[idx] = ac[2] * f
            else:
                for i in range(MAX_HP):
                    idx = FB_INDEX_LUT[NUM_ROWS - 1 - i][0]
                    if i < self.hp:
                        f = hud_alpha
                        if self.hp == 1:
                            f *= 0.45 + 0.55 * gpulse
                        R[idx] = hpc[0] * f
                        G[idx] = hpc[1] * f
                        B[idx] = hpc[2] * f
                    else:
                        R[idx] = hpc[0] * 0.08 * hud_alpha
                        G[idx] = hpc[1] * 0.08 * hud_alpha
                        B[idx] = hpc[2] * 0.08 * hud_alpha
                for i in range(MAX_AMMO):
                    idx = FB_INDEX_LUT[i][NUM_COLS - 1]
                    if i < self.ammo:
                        R[idx] = ac[0] * hud_alpha
                        G[idx] = ac[1] * hud_alpha
                        B[idx] = ac[2] * hud_alpha
                    else:
                        R[idx] = ac[0] * 0.07 * hud_alpha
                        G[idx] = ac[1] * 0.07 * hud_alpha
                        B[idx] = ac[2] * 0.07 * hud_alpha

        # --- Post effects & output (only visible pixels via IDX_FLAT; sacrificial LEDs stay dark) ---
        fr = self.flash_red * 110.0
        fw = self.flash_white * 120.0
        fa = self.flash_accent * 70.0
        acc = p["accent"]
        far = acc[0] * fa / 255.0
        fag = acc[1] * fa / 255.0
        fab = acc[2] * fa / 255.0
        fade = self.fade
        if self.state == "gameover":
            fade *= 0.6
        idx_flat = IDX_FLAT
        gamma = GAMMA_LUT
        pixels = np
        for p_idx in range(NUM_PIXELS):
            r = (R[p_idx] + fr + fw + far) * fade
            g = (G[p_idx] + fw + fag) * fade
            b = (B[p_idx] + fw + fab) * fade
            ir = int(r)
            ig = int(g)
            ib = int(b)
            if ir > 255:
                ir = 255
            elif ir < 0:
                ir = 0
            if ig > 255:
                ig = 255
            elif ig < 0:
                ig = 0
            if ib > 255:
                ib = 255
            elif ib < 0:
                ib = 0
            pixels[idx_flat[p_idx]] = (gamma[ir], gamma[ig], gamma[ib])

        if not IS_MICROPYTHON:
            loop = self.level // len(AREAS) + 1
            area = self.pal["name"] + ("" if loop == 1 else " (Loop " + str(loop) + ")")
            np.set_info({
                "area": area + "  [Lv " + str(self.level + 1) + "]",
                "run": self.runs,
                "depth": max(0, int(self.py) - START_ROW),
                "best_depth": self.best_depth,
                "kills": self.kills,
                "rooms": self.rooms_visited,
                "hp": max(0, self.hp),
                "ammo": self.ammo,
                "gems": self.gem_count,
                "combo": self.combo,
                "best_combo": self.best_combo_all,
                "gem_high": self.gem_high > 0,
                "intent": self.ai_intent if self.state == "play" else self.state.upper(),
                "msg": self.msg,
            })
        np.write()


# =============================================================================
# Main Loop
# =============================================================================
def main():
    clear_strip()
    game = DownwellGame()

    try:
        while True:
            t0 = ticks_ms()
            game.update()
            game.render()
            work_ms = ticks_diff(ticks_ms(), t0)
            delay = FRAME_DELAY_MS - work_ms
            sleep_ms(delay if delay > 0 else 1)
    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\nDownwell stopped.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
