"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_falling.py: Falling Sand Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python) and scales grid size,
spout positions, grain drop rates, and drain transitions across 11x16, 21x31,
and 21x32 panels.

Visual Effect:
A falling sand cellular automaton simulation featuring three distinct artistic modes:
  1. Depth-Layered Parallax Piles ("depth_piles"):
     Different colored sand piles run on independent depth planes and DO NOT
     interact or collide with each other. Some layers are "in front" and some
     "behind". The background layer starts first and stays ahead in height so
     all piles remain visible simultaneously. When a layer fills a couple of
     bottom rows, the next layer slowly starts in front and ramps up speed,
     producing a layered 3D diorama of overlapping dunes!
  2. Horizontal Strata Mode ("horizontal_layers"):
     Each color lands on its own horizontal layer filling the entire width.
     The first color starts creating a pile across the bottom before the next
     color starts pouring "in front" / on top, creating organic layered strata
     reminiscent of desert sand art bottles!
  3. Simultaneous Interacting Piles Mode ("simultaneous_piles"):
     Multiple independent colored sand streams run simultaneously on the same
     plane at an identical fill rate, forming side-by-side conical mounds and valleys.

Once the entire visible screen fills (NUM_PIXELS / NUM_PIXELS), a celebratory
sunlight shimmer sweeps across the sand art, followed by a dynamic drain transition
(Hourglass Funnel, Cascading Trapdoor, or Stardust Dissolve) before cycling to the
next harmonious palette.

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
AREA_SCALE = NUM_PIXELS / 176.0
ROW_SCALE = NUM_ROWS / 16.0

BRIGHTNESS = 0.02                # Master brightness scale (0.02 to 0.40)
SCALE_LUT = tuple(int(v * BRIGHTNESS + 0.5) for v in range(256))
FRAME_DELAY_MS = 16              # Target ms/step when SMOOTH_MOTION = False (~60 FPS)

# Motion blending toggle:
#   True  = sub-step temporal RGB blending between physics ticks (silky grain flow)
#   False = crisp discrete cellular-automaton steps
SMOOTH_MOTION = True
BLEND_SUBSTEPS = 2               # Intermediate render frames per physics step (2=fast smooth, 3=zen)
SUBSTEP_DELAY_MS = 16            # Target ms per blended frame (~60 FPS desktop / max ~45 FPS on 672 LEDs)

# =============================================================================
# Animation Mode Configuration
# =============================================================================
# Options:
#   "cycle":             Rotates: Depth Piles -> Horizontal Strata -> Simultaneous Piles
#   "depth_piles":       Non-interacting depth planes (Front vs Behind, staggered start & ramp-up)
#   "horizontal_layers": Each color forms its own full-width horizontal stratum
#   "simultaneous_piles": Multiple vertical colored piles grow simultaneously on the same plane
ANIMATION_MODE = "cycle"

# Base interval (frames) between grain drops on 11x16; automatically scaled on high-res panels
GRAIN_DROP_INTERVAL = 2
ACTIVE_DROP_INTERVAL = 1 if IS_HIGH_RES else GRAIN_DROP_INTERVAL
ACTIVE_DROPS_PER_EMIT = 2 if IS_HIGH_RES else 1

# Hold time (seconds) to admire completed sand art before draining
FULL_HOLD_TIME_S = 1.6

# Whether falling grains leave subtle soft motion trails
ENABLE_MOTION_TRAILS = True

# Continuous cycle loop (True = loop continuously through palettes and modes)
CONTINUOUS_DRAIN_LOOP = True

# Precompute column search offsets covering the full width of any panel
SPAWN_OFFSETS = [0]
for _off in range(1, NUM_COLS):
    SPAWN_OFFSETS.append(_off)
    SPAWN_OFFSETS.append(-_off)
SPAWN_OFFSETS = tuple(SPAWN_OFFSETS)


def scale_col(c_ref):
    """Map an 11-column reference coordinate (0..10) onto 0..NUM_COLS-1."""
    if NUM_COLS <= 1:
        return 0
    return max(0, min(NUM_COLS - 1, int(round(c_ref * (NUM_COLS - 1) / 10.0))))


# =============================================================================
# Curated Harmonious Color Palettes
# =============================================================================
# "centers" are defined on the 11-column reference grid (0..10) and scaled via scale_col().
PALETTES = [
    {
        "name": "Sunset Dunes",
        "desc": "Desert gold, seafoam lagoon, and sunset coral rose",
        "colors": [
            (245, 175, 45),   # Warm Desert Gold
            (30, 200, 190),   # Seafoam Lagoon Aqua
            (235, 85, 110),   # Sunset Coral Rose
        ],
        "centers": [1, 5, 9],
    },
    {
        "name": "Bioluminescent Quartz",
        "desc": "Electric cyan, royal amethyst, and emerald glow",
        "colors": [
            (35, 175, 245),   # Electric Cyan
            (170, 70, 230),   # Royal Amethyst Violet
            (40, 220, 140),   # Radiant Emerald Green
        ],
        "centers": [1, 5, 9],
    },
    {
        "name": "Nordic Prism",
        "desc": "Polar seafoam, glacial sapphire, lilac twilight, and arctic rose",
        "colors": [
            (56, 217, 169),   # Polar Seafoam
            (77, 171, 247),   # Glacial Sapphire Blue
            (151, 117, 250),  # Lilac Twilight
            (247, 131, 172),  # Arctic Rose Pink
        ],
        "centers": [1, 4, 7, 10],
    },
    {
        "name": "Zen Garden",
        "desc": "Sakura blossom, ceremonial matcha, and cream quartz",
        "colors": [
            (247, 131, 172),  # Sakura Blossom Pink
            (105, 219, 124),  # Ceremonial Matcha Green
            (255, 224, 102),  # Soft Cream Quartz
        ],
        "centers": [1, 5, 9],
    },
    {
        "name": "Autumn Hearth",
        "desc": "Rich terracotta ember, molten honey, and spiced plum",
        "colors": [
            (232, 89, 12),    # Rich Terracotta Ember
            (250, 176, 5),    # Molten Honey Amber
            (190, 75, 219),   # Spiced Plum
        ],
        "centers": [1, 5, 9],
    },
    {
        "name": "Cyberpunk Neon",
        "desc": "Laser magenta, hyper violet, electric cobalt, and neon cyan",
        "colors": [
            (247, 37, 133),   # Laser Magenta
            (114, 9, 183),    # Hyper Violet
            (67, 97, 238),    # Electric Cobalt
            (76, 201, 240),   # Neon Cyan
        ],
        "centers": [1, 4, 7, 10],
    },
    {
        "name": "Pastel Meadow",
        "desc": "Peach bellini, mint ice, powder blue, and lavender mist",
        "colors": [
            (255, 160, 122),  # Peach Bellini
            (152, 251, 152),  # Mint Ice
            (135, 206, 235),  # Powder Blue
            (215, 160, 235),  # Lavender Mist
        ],
        "centers": [1, 4, 7, 10],
    },
    {
        "name": "Desert Oasis",
        "desc": "Canyon sandstone, palm turquoise, and sahara gold",
        "colors": [
            (224, 90, 71),    # Canyon Sandstone
            (32, 178, 170),   # Palm Turquoise
            (230, 184, 0),    # Sahara Gold
        ],
        "centers": [1, 5, 9],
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
        if now - self.last_render_time < 0.014:
            return
        self.last_render_time = now

        mode_tag = "smooth x%d" % BLEND_SUBSTEPS if SMOOTH_MOTION else "stepped"
        lines = [
            "\033[H=== LUMITRON: FALLING SAND (%s: %dx%d, %s) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS, mode_tag)
        ]
        if self.status_line:
            lines.append("Palette: %s\033[K\n" % self.status_line)
        if self.hud_info:
            lines.append("Status:  %s\033[K\n" % self.hud_info)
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


def shuffle_list(lst):
    """In-place Fisher-Yates shuffle compatible with MicroPython and standard Python."""
    for i in range(len(lst) - 1, 0, -1):
        j = random.randint(0, i)
        lst[i], lst[j] = lst[j], lst[i]


def clear_matrix():
    """Clear all LEDs to dark (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


# =============================================================================
# Sand Particle Class
# =============================================================================
class Grain:
    """Represents an individual grain of colored sand with mineral variation."""
    __slots__ = ('r', 'g', 'b', 'layer_id', 'falling', 'shimmer_frames')

    def __init__(self, base_rgb, layer_id):
        self.layer_id = layer_id
        self.falling = True
        self.shimmer_frames = 0

        # Authentic quartz/mineral variation: +/- 8% luminance + slight tint jitter
        factor = 0.92 + 0.16 * random.random()
        dr = random.randint(-6, 6)
        dg = random.randint(-6, 6)
        db = random.randint(-6, 6)
        self.r = min(255, max(0, int(base_rgb[0] * factor + dr)))
        self.g = min(255, max(0, int(base_rgb[1] * factor + dg)))
        self.b = min(255, max(0, int(base_rgb[2] * factor + db)))

    def get_render_rgb(self, highlight_factor=1.0):
        """Compute final (R, G, B) taking into account falling glow and sparkles."""
        mult = highlight_factor
        if self.falling:
            mult *= 1.25
        elif self.shimmer_frames > 0:
            mult *= 1.35

        r = min(255, int(self.r * mult))
        g = min(255, int(self.g * mult))
        b = min(255, int(self.b * mult))
        return (r, g, b)


# =============================================================================
# Falling Sand Cellular Automaton Engine
# =============================================================================
class FallingSandSim:
    """
    Multi-layer falling sand cellular automaton simulation.
    Supports three distinct modes:
    1. 'depth_piles': Non-interacting depth planes (Front vs Behind, staggered start & ramp-up).
    2. 'horizontal_layers': Full-width horizontal strata with overlapping dunes.
    3. 'simultaneous_piles': Multi-stream simultaneous piles interacting on the same plane.
    """

    MODE_CYCLE_ORDER = ["depth_piles", "horizontal_layers", "simultaneous_piles"]

    def __init__(self):
        self.drain_modes = ["hourglass", "trapdoor", "dissolve"]
        self.palette_idx = random.randint(0, len(PALETTES) - 1)
        self.mode_cycle_idx = random.randint(0, len(self.MODE_CYCLE_ORDER) - 1)
        self.drain_mode_idx = random.randint(0, len(self.drain_modes) - 1)

        # Reusable column order list for allocation-free physics updates
        self._col_order = list(range(NUM_COLS))
        self._drop_seq = 0

        # Double-buffered flat RGB frames (0..255 unscaled) for allocation-free motion blending;
        # prev_buf persists across resets so it always matches the live LED state
        self.prev_buf = bytearray(NUM_PIXELS * 3)
        self.curr_buf = bytearray(NUM_PIXELS * 3)

        if ANIMATION_MODE == "cycle":
            self.sim_mode = self.MODE_CYCLE_ORDER[self.mode_cycle_idx]
        else:
            self.sim_mode = ANIMATION_MODE

        self.reset_simulation(advance_palette=False)

    def reset_simulation(self, advance_palette=True):
        if advance_palette:
            self.palette_idx = (self.palette_idx + 1) % len(PALETTES)
            self.drain_mode_idx = (self.drain_mode_idx + 1) % len(self.drain_modes)

            if ANIMATION_MODE == "cycle":
                self.mode_cycle_idx = (self.mode_cycle_idx + 1) % len(self.MODE_CYCLE_ORDER)
                self.sim_mode = self.MODE_CYCLE_ORDER[self.mode_cycle_idx]
            else:
                self.sim_mode = ANIMATION_MODE

        self.palette = PALETTES[self.palette_idx]
        self.colors = self.palette["colors"]
        self.emitter_cols = [scale_col(c) for c in self.palette["centers"]]
        self.num_layers = len(self.colors)
        self.layer_drops = [0] * self.num_layers
        self._drop_seq = 0

        # Precompute scaled spouts for depth_piles and horizontal_layers
        if self.num_layers == 3:
            self.depth_spouts = [scale_col(2), scale_col(8), scale_col(5)]
            self.strata_spouts = [scale_col(4), scale_col(7), scale_col(3)]
        elif self.num_layers == 4:
            self.depth_spouts = [scale_col(2), scale_col(8), scale_col(4), scale_col(7)]
            self.strata_spouts = [scale_col(3), scale_col(7), scale_col(4), scale_col(8)]
        else:
            self.depth_spouts = self.emitter_cols
            self.strata_spouts = self.emitter_cols

        # Grids:
        # In depth_piles mode, each color has its own independent simulation grid
        if self.sim_mode == "depth_piles":
            self.depth_grids = [[[None] * NUM_COLS for _ in range(NUM_ROWS)] for _ in range(self.num_layers)]
            self.grid = None
        else:
            self.grid = [[None] * NUM_COLS for _ in range(NUM_ROWS)]
            self.depth_grids = None

        # Soft motion trail buffer + compact active tracking for fast updates
        self.trail = [[(0, 0, 0)] * NUM_COLS for _ in range(NUM_ROWS)]
        self._active_trails = set()
        self._shimmering = []

        # State machine: "FALLING", "FULL_PAUSE", "DRAINING"
        self.state = "FALLING"
        self.frame_count = 0
        self.full_pause_start = 0
        self.full_pause_phase = 0.0
        self.drain_mode = self.drain_modes[self.drain_mode_idx]
        self.drain_frame_counter = 0

        # Smooth gravity-chute state for trapdoor drain
        self.trapdoor_buf = None
        self.trapdoor_t = 0.0
        self.trapdoor_last_ms = 0
        half_w = max(1.0, (NUM_COLS - 1) * 0.5)
        self.trapdoor_lags = tuple(
            ((abs(x - half_w) / half_w) ** 2) * 0.14 for x in range(NUM_COLS)
        )
        self.trapdoor_accel = NUM_ROWS * 2.4

    def is_full(self):
        """Check if all visible NUM_PIXELS cells on the screen are filled with sand."""
        if self.sim_mode == "depth_piles":
            grids = self.depth_grids
            n_layers = self.num_layers
            for y in range(NUM_ROWS):
                for x in range(NUM_COLS):
                    covered = False
                    for lid in range(n_layers - 1, -1, -1):
                        if grids[lid][y][x] is not None:
                            covered = True
                            break
                    if not covered:
                        return False
            return True
        else:
            for row in self.grid:
                for cell in row:
                    if cell is None:
                        return False
            return True

    def count_sand(self):
        """Count total visible pixels covered by sand on the screen."""
        if self.sim_mode == "depth_piles":
            grids = self.depth_grids
            n_layers = self.num_layers
            count = 0
            for y in range(NUM_ROWS):
                for x in range(NUM_COLS):
                    for lid in range(n_layers - 1, -1, -1):
                        if grids[lid][y][x] is not None:
                            count += 1
                            break
            return count
        else:
            count = 0
            for row in self.grid:
                for cell in row:
                    if cell is not None:
                        count += 1
            return count

    def count_layer_grains(self, lid):
        """Count grains on a specific depth plane."""
        if self.depth_grids is None:
            return 0
        count = 0
        for row in self.depth_grids[lid]:
            for cell in row:
                if cell is not None:
                    count += 1
        return count

    def emit_grains(self):
        """Dispatch to the active animation mode emission routine."""
        if self.sim_mode == "depth_piles":
            self.emit_depth_piles()
        elif self.sim_mode == "horizontal_layers":
            self.emit_horizontal_layers()
        else:
            self.emit_simultaneous_piles()

    def emit_depth_piles(self):
        """
        Non-Interacting Depth Piles Mode:
        Different colors operate on independent depth planes (some in front, some behind).
        The background layer (lid 0) starts first and stays ahead in height.
        When a layer fills ~2 bottom rows, the next layer slowly starts in front
        and ramps up speed.
        """
        start_threshold = NUM_COLS * 2                 # 22 on 11x16, 42 on 21x31/32
        ramp1 = max(8, int(round(8 * AREA_SCALE)))
        ramp2 = max(18, int(round(18 * AREA_SCALE)))

        for lid in range(self.num_layers):
            spout = self.depth_spouts[lid % len(self.depth_spouts)]
            if lid == 0:
                curr_count = self.layer_drops[0]
                if self.frame_count % ACTIVE_DROP_INTERVAL == 0 and curr_count < NUM_PIXELS:
                    for _ in range(ACTIVE_DROPS_PER_EMIT):
                        self.drop_on_depth_plane(0, spout)
            else:
                prev_count = self.layer_drops[lid - 1]
                curr_count = self.layer_drops[lid]

                if prev_count >= start_threshold and curr_count < NUM_PIXELS:
                    if IS_HIGH_RES:
                        if curr_count < ramp1:
                            interval = 3
                            drops = 1
                        elif curr_count < ramp2:
                            interval = 2
                            drops = 1
                        else:
                            interval = 1
                            drops = ACTIVE_DROPS_PER_EMIT
                    else:
                        if curr_count < ramp1:
                            interval = 6
                            drops = 1
                        elif curr_count < ramp2:
                            interval = 4
                            drops = 1
                        else:
                            interval = GRAIN_DROP_INTERVAL
                            drops = 1

                    if self.frame_count % interval == 0:
                        for _ in range(drops):
                            self.drop_on_depth_plane(lid, spout)

    def drop_on_depth_plane(self, lid, center_col):
        """Drop a grain into the specified independent depth plane."""
        g = self.depth_grids[lid]
        target_col = center_col
        jit_max = 2 if IS_HIGH_RES else 1
        if random.random() < (0.40 if IS_HIGH_RES else 0.25):
            jit = random.randint(-jit_max, jit_max)
            test_c = center_col + jit
            if 0 <= test_c < NUM_COLS:
                target_col = test_c

        top_row = g[NUM_ROWS - 1]
        spawn_col = None
        for off in SPAWN_OFFSETS:
            c = target_col + off
            if 0 <= c < NUM_COLS and top_row[c] is None:
                spawn_col = c
                break

        if spawn_col is not None:
            top_row[spawn_col] = Grain(self.colors[lid], lid)
            self.layer_drops[lid] += 1

    def emit_horizontal_layers(self):
        """
        Horizontal Strata Mode:
        Each color lands on its own horizontal layer filling the entire width.
        The first color starts creating a pile across the bottom before the next
        color starts pouring 'in front' / on top, creating organic layered strata.
        """
        if self.frame_count % ACTIVE_DROP_INTERVAL != 0:
            return

        quota_per_layer = NUM_PIXELS // self.num_layers
        overlap_threshold = int(quota_per_layer * 0.55)
        jit_max = 2 if IS_HIGH_RES else 1
        top_row = self.grid[NUM_ROWS - 1]

        for _ in range(ACTIVE_DROPS_PER_EMIT):
            active_layers = []
            for i in range(self.num_layers):
                if i == 0:
                    if self.layer_drops[0] < quota_per_layer:
                        active_layers.append(0)
                else:
                    if self.layer_drops[i - 1] >= overlap_threshold:
                        if i < self.num_layers - 1:
                            if self.layer_drops[i] < quota_per_layer:
                                active_layers.append(i)
                        else:
                            active_layers.append(i)

            if not active_layers:
                active_layers.append(self.num_layers - 1)

            lid = active_layers[self._drop_seq % len(active_layers)]
            self._drop_seq += 1

            spout = self.strata_spouts[lid % len(self.strata_spouts)]
            if random.random() < (0.45 if IS_HIGH_RES else 0.35):
                spout += random.randint(-jit_max, jit_max)
                spout = max(0, min(NUM_COLS - 1, spout))

            spawn_col = None
            for off in SPAWN_OFFSETS:
                c = spout + off
                if 0 <= c < NUM_COLS and top_row[c] is None:
                    spawn_col = c
                    break

            if spawn_col is not None:
                top_row[spawn_col] = Grain(self.colors[lid], lid)
                self.layer_drops[lid] += 1

    def emit_simultaneous_piles(self):
        """
        Simultaneous Piles Mode:
        Multiple independent sand streams run simultaneously on the same plane
        at an identical fill rate, forming side-by-side conical mounds and valleys.
        """
        if self.frame_count % ACTIVE_DROP_INTERVAL != 0:
            return

        jit_max = 2 if IS_HIGH_RES else 1
        top_row = self.grid[NUM_ROWS - 1]

        for _ in range(ACTIVE_DROPS_PER_EMIT):
            layer_id = self._drop_seq % self.num_layers
            self._drop_seq += 1
            center_col = self.emitter_cols[layer_id]

            target_col = center_col
            if random.random() < (0.35 if IS_HIGH_RES else 0.20):
                test_c = center_col + random.randint(-jit_max, jit_max)
                if 0 <= test_c < NUM_COLS:
                    target_col = test_c

            spawn_col = None
            for off in SPAWN_OFFSETS:
                c = target_col + off
                if 0 <= c < NUM_COLS and top_row[c] is None:
                    spawn_col = c
                    break

            if spawn_col is not None:
                top_row[spawn_col] = Grain(self.colors[layer_id], layer_id)
                self.layer_drops[layer_id] += 1

    def update_physics(self):
        """Advance cellular automaton physics on all active simulation grids."""
        if self.sim_mode == "depth_piles":
            for lid in range(self.num_layers):
                self.update_grid_physics(self.depth_grids[lid])
        else:
            self.update_grid_physics(self.grid)

        # Fade only active motion trails (O(active) instead of scanning full grid)
        if ENABLE_MOTION_TRAILS and self._active_trails:
            trail = self.trail
            next_active = set()
            for x, y in self._active_trails:
                tr, tg, tb = trail[y][x]
                nr, ng, nb = tr >> 1, tg >> 1, tb >> 1
                trail[y][x] = (nr, ng, nb)
                if nr > 0 or ng > 0 or nb > 0:
                    next_active.add((x, y))
            self._active_trails = next_active

        # Ambient quartz twinkle: randomly trigger a shimmer on resting grains
        twinkle_tries = max(2, int(round(2 * AREA_SCALE)))
        shimmering = self._shimmering
        for _ in range(twinkle_tries):
            rx = random.randint(0, NUM_COLS - 1)
            ry = random.randint(0, NUM_ROWS - 1)
            if self.sim_mode == "depth_piles":
                for lid in range(self.num_layers - 1, -1, -1):
                    g = self.depth_grids[lid][ry][rx]
                    if g is not None:
                        if not g.falling and g.shimmer_frames == 0 and random.random() < 0.35:
                            g.shimmer_frames = random.randint(2, 5)
                            shimmering.append(g)
                        break
            else:
                g = self.grid[ry][rx]
                if g is not None and not g.falling and g.shimmer_frames == 0:
                    if random.random() < 0.35:
                        g.shimmer_frames = random.randint(2, 5)
                        shimmering.append(g)

        # Decay only active shimmering grains
        if shimmering:
            still_shimmering = []
            for g in shimmering:
                if g.shimmer_frames > 0:
                    g.shimmer_frames -= 1
                    if g.shimmer_frames > 0:
                        still_shimmering.append(g)
            self._shimmering = still_shimmering

    def update_grid_physics(self, target_grid):
        """Standard falling sand cellular automaton update on a given 2D grid."""
        cols = self._col_order
        trails_on = ENABLE_MOTION_TRAILS
        trail = self.trail
        active_trails = self._active_trails
        last_col = NUM_COLS - 1
        last_row = NUM_ROWS - 1

        for y in range(1, NUM_ROWS):
            shuffle_list(cols)
            row_curr = target_grid[y]
            row_below = target_grid[y - 1]
            row_above = target_grid[y + 1] if y < last_row else None
            trail_row = trail[y]

            for x in cols:
                grain = row_curr[x]
                if grain is None:
                    continue

                # 1. Fall straight down
                if row_below[x] is None:
                    row_below[x] = grain
                    row_curr[x] = None
                    grain.falling = True
                    # Only stamp trail if the cell above is empty (avoids wasted hidden trails in dense drains)
                    if trails_on and (row_above is None or row_above[x] is None):
                        trail_row[x] = ((grain.r * 90) >> 8, (grain.g * 90) >> 8, (grain.b * 90) >> 8)
                        active_trails.add((x, y))
                    continue

                # 2. Slide diagonally down-left or down-right
                can_left = (x > 0) and (row_below[x - 1] is None)
                can_right = (x < last_col) and (row_below[x + 1] is None)

                if can_left and can_right:
                    target_x = (x - 1) if (random.random() < 0.5) else (x + 1)
                    row_below[target_x] = grain
                    row_curr[x] = None
                    grain.falling = True
                    if trails_on and (row_above is None or row_above[x] is None):
                        trail_row[x] = (grain.r >> 2, grain.g >> 2, grain.b >> 2)
                        active_trails.add((x, y))
                elif can_left:
                    row_below[x - 1] = grain
                    row_curr[x] = None
                    grain.falling = True
                    if trails_on and (row_above is None or row_above[x] is None):
                        trail_row[x] = (grain.r >> 2, grain.g >> 2, grain.b >> 2)
                        active_trails.add((x, y))
                elif can_right:
                    row_below[x + 1] = grain
                    row_curr[x] = None
                    grain.falling = True
                    if trails_on and (row_above is None or row_above[x] is None):
                        trail_row[x] = (grain.r >> 2, grain.g >> 2, grain.b >> 2)
                        active_trails.add((x, y))
                else:
                    grain.falling = False

    def update_drain(self):
        """Execute dynamic drain sequence to empty the matrix before the next cycle."""
        self.drain_frame_counter += 1

        active_grids = self.depth_grids if (self.sim_mode == "depth_piles") else [self.grid]

        if self.drain_mode == "hourglass":
            phase1_frames = int(round(35 * ROW_SCALE))
            for g in active_grids:
                row0 = g[0]
                for hole_x in self.emitter_cols:
                    row0[hole_x] = None
                    if IS_HIGH_RES and hole_x + 1 < NUM_COLS:
                        row0[hole_x + 1] = None

            if self.drain_frame_counter > phase1_frames:
                for g in active_grids:
                    row0 = g[0]
                    for x in range(NUM_COLS):
                        row0[x] = None

            self.update_physics()

            if self.count_sand() == 0:
                self.reset_simulation(advance_palette=True)

        elif self.drain_mode == "trapdoor":
            # Smooth gravity-accelerated chute drop (rendered directly with sub-pixel blending)
            now_ms = ticks_ms()
            if self.trapdoor_buf is None:
                # Snapshot clean resting sand (no pause shimmer)
                saved_state = self.state
                self.state = "FALLING"
                self.render_to_buffer()
                self.state = saved_state
                self.trapdoor_buf = bytearray(self.curr_buf)
                self.trapdoor_t = 0.0
                self.trapdoor_last_ms = now_ms
            else:
                dt_ms = ticks_diff(now_ms, self.trapdoor_last_ms)
                self.trapdoor_last_ms = now_ms
                if dt_ms < 8:
                    dt_ms = SUBSTEP_DELAY_MS
                elif dt_ms > 60:
                    dt_ms = 60
                self.trapdoor_t += dt_ms / 1000.0

            # Check if even the slowest side wall has cleared the bottom edge
            max_lag = self.trapdoor_lags[0]
            ct_edge = self.trapdoor_t - max_lag
            if ct_edge > 0.0 and (0.5 * self.trapdoor_accel * ct_edge * ct_edge) >= (NUM_ROWS + 1.0):
                # Sync prev_buf to empty dark screen before starting next palette
                for i in range(NUM_PIXELS * 3):
                    self.prev_buf[i] = 0
                for i in range(NUM_PIXELS):
                    np[IDX_FLAT[i]] = (0, 0, 0)
                np.write()
                self.reset_simulation(advance_palette=True)

        else:  # "dissolve" mode
            picks = max(6, int(round(6 * AREA_SCALE)))
            for _ in range(picks):
                rx = random.randint(0, NUM_COLS - 1)
                ry = random.randint(0, NUM_ROWS - 1)
                for g in active_grids:
                    if g[ry][rx] is not None:
                        g[ry][rx] = None

            # Cleanly finish final lingering grains so dissolve doesn't stall
            remaining = self.count_sand()
            if 0 < remaining <= NUM_COLS * 2:
                removed = 0
                for y in range(NUM_ROWS):
                    for x in range(NUM_COLS):
                        for g in active_grids:
                            if g[y][x] is not None:
                                g[y][x] = None
                                removed += 1
                        if removed >= (4 if IS_HIGH_RES else 2):
                            break
                    if removed >= (4 if IS_HIGH_RES else 2):
                        break
                remaining = self.count_sand()

            if remaining == 0:
                self.reset_simulation(advance_palette=True)

    def step(self):
        """Advance the simulation state by one frame."""
        self.frame_count += 1

        if self.state == "FALLING":
            self.emit_grains()
            self.update_physics()

            if sum(self.layer_drops) >= NUM_PIXELS and self.is_full():
                self.state = "FULL_PAUSE"
                self.full_pause_start = ticks_ms()

        elif self.state == "FULL_PAUSE":
            elapsed = ticks_diff(ticks_ms(), self.full_pause_start) / 1000.0
            self.full_pause_phase = min(1.0, elapsed / FULL_HOLD_TIME_S)

            if elapsed >= FULL_HOLD_TIME_S:
                if CONTINUOUS_DRAIN_LOOP:
                    self.state = "DRAINING"
                    self.drain_frame_counter = 0

        elif self.state == "DRAINING":
            self.update_drain()

    def render_to_buffer(self):
        """Render current simulation state into flat RGB bytearray self.curr_buf."""
        sweep_y = -10.0
        sweep_radius = 2.6 if IS_HIGH_RES else 1.6
        if self.state == "FULL_PAUSE":
            sweep_y = (1.0 - self.full_pause_phase) * (NUM_ROWS + 2) - 1.0

        sand_count = 0
        buf = self.curr_buf
        trails_on = ENABLE_MOTION_TRAILS
        trail = self.trail
        is_depth = (self.sim_mode == "depth_piles")
        is_pause = (self.state == "FULL_PAUSE")

        if is_depth:
            grids = self.depth_grids
            n_layers = self.num_layers
            inv_lm = 1.0 / max(1, n_layers - 1)
        else:
            main_grid = self.grid

        off = 0
        for y in range(NUM_ROWS):
            trail_row = trail[y]
            pause_boost = 1.0
            if is_pause:
                dist = abs(y - sweep_y)
                if dist < sweep_radius:
                    pause_boost = 1.0 + 0.45 * (1.0 - dist / sweep_radius)

            for x in range(NUM_COLS):
                grain = None
                depth_factor = 1.0

                if is_depth:
                    for lid in range(n_layers - 1, -1, -1):
                        g = grids[lid][y][x]
                        if g is not None:
                            grain = g
                            depth_factor = 0.82 + 0.18 * (lid * inv_lm)
                            break
                else:
                    grain = main_grid[y][x]

                if grain is None:
                    if trails_on:
                        tr, tg, tb = trail_row[x]
                        buf[off] = tr
                        buf[off + 1] = tg
                        buf[off + 2] = tb
                    else:
                        buf[off] = 0
                        buf[off + 1] = 0
                        buf[off + 2] = 0
                else:
                    sand_count += 1
                    mult = depth_factor * pause_boost
                    if grain.falling:
                        mult *= 1.25
                    elif grain.shimmer_frames > 0:
                        mult *= 1.35

                    if mult == 1.0:
                        buf[off] = grain.r
                        buf[off + 1] = grain.g
                        buf[off + 2] = grain.b
                    else:
                        r = int(grain.r * mult)
                        g = int(grain.g * mult)
                        b = int(grain.b * mult)
                        buf[off] = 255 if r > 255 else r
                        buf[off + 1] = 255 if g > 255 else g
                        buf[off + 2] = 255 if b > 255 else b

                off += 3

        # Update terminal simulator status lines
        if not IS_MICROPYTHON and hasattr(np, 'set_status'):
            pct = int((sand_count / float(NUM_PIXELS)) * 100)
            if self.sim_mode == "depth_piles":
                mode_name = "Depth Piles (3D)"
            elif self.sim_mode == "horizontal_layers":
                mode_name = "Horizontal Strata"
            else:
                mode_name = "Simultaneous Piles"

            status_text = "%s (%s)" % (self.palette['name'], self.palette['desc'])
            hud_text = (
                "Mode: %-18s | State: %-10s | Sand: %3d/%d (%3d%%) | Drain: %s"
                % (mode_name, self.state, sand_count, NUM_PIXELS, pct, self.drain_mode)
            )
            np.set_status(status_text, hud_text)

    def _render_trapdoor(self, step_start_ms=None):
        """
        Ultra-fast, silky sub-pixel gravity chute renderer for trapdoor drain.
        Runs at full wire speed (~45 FPS) with subtle parabolic wall friction
        so the center drops slightly ahead of the side walls.
        """
        src = self.trapdoor_buf
        if src is None:
            return

        pixels = np
        idx_flat = IDX_FLAT
        lut = SCALE_LUT
        ncols = NUM_COLS
        nrows = NUM_ROWS
        row_stride = ncols * 3
        accel = self.trapdoor_accel
        t_now = self.trapdoor_t
        lags = self.trapdoor_lags
        smooth = SMOOTH_MOTION
        off_rgb = (0, 0, 0)
        visible_count = 0

        for x in range(ncols):
            ct = t_now - lags[x]
            drop = 0.0 if ct <= 0.0 else (0.5 * accel * ct * ct)
            idrop = int(drop)
            if smooth:
                w1 = int((drop - idrop) * 256.0 + 0.5)
                if w1 >= 256:
                    idrop += 1
                    w1 = 0
            else:
                w1 = 0

            x3 = x * 3
            if idrop >= nrows:
                for y in range(nrows):
                    pixels[idx_flat[y * ncols + x]] = off_rgb
            elif w1 == 0:
                for y in range(nrows):
                    sy = y + idrop
                    if sy < nrows:
                        o0 = sy * row_stride + x3
                        pixels[idx_flat[y * ncols + x]] = (
                            lut[src[o0]],
                            lut[src[o0 + 1]],
                            lut[src[o0 + 2]],
                        )
                        visible_count += 1
                    else:
                        pixels[idx_flat[y * ncols + x]] = off_rgb
            else:
                w0 = 256 - w1
                for y in range(nrows):
                    sy0 = y + idrop
                    if sy0 >= nrows:
                        pixels[idx_flat[y * ncols + x]] = off_rgb
                    elif sy0 + 1 < nrows:
                        o0 = sy0 * row_stride + x3
                        o1 = o0 + row_stride
                        pixels[idx_flat[y * ncols + x]] = (
                            lut[(src[o0] * w0 + src[o1] * w1) >> 8],
                            lut[(src[o0 + 1] * w0 + src[o1 + 1] * w1) >> 8],
                            lut[(src[o0 + 2] * w0 + src[o1 + 2] * w1) >> 8],
                        )
                        visible_count += 1
                    else:
                        # Top trailing row smoothly fades to dark as it passes
                        o0 = sy0 * row_stride + x3
                        pixels[idx_flat[y * ncols + x]] = (
                            lut[(src[o0] * w0) >> 8],
                            lut[(src[o0 + 1] * w0) >> 8],
                            lut[(src[o0 + 2] * w0) >> 8],
                        )
                        visible_count += 1

        if not IS_MICROPYTHON and hasattr(np, 'set_status'):
            pct = int((visible_count / float(NUM_PIXELS)) * 100)
            status_text = "%s (%s)" % (self.palette['name'], self.palette['desc'])
            hud_text = (
                "Mode: %-18s | State: %-10s | Sand: %3d/%d (%3d%%) | Drain: trapdoor"
                % (self.sim_mode, self.state, visible_count, NUM_PIXELS, pct)
            )
            np.set_status(status_text, hud_text)

        pixels.write()
        target_ms = SUBSTEP_DELAY_MS if smooth else FRAME_DELAY_MS
        if step_start_ms is not None:
            rem = target_ms - ticks_diff(ticks_ms(), step_start_ms)
            if rem > 0:
                sleep_ms(rem)
        else:
            sleep_ms(target_ms)

    def render(self, step_start_ms=None):
        """
        Present current simulation state to the NeoPixel strip / terminal simulator.
        When SMOOTH_MOTION is enabled, smoothly interpolates all changed pixels
        from prev_buf -> curr_buf over BLEND_SUBSTEPS frames using fixed-point LUT math.
        """
        if self.state == "DRAINING" and self.drain_mode == "trapdoor":
            self._render_trapdoor(step_start_ms)
            return

        self.render_to_buffer()

        prev_buf = self.prev_buf
        curr_buf = self.curr_buf
        idx_flat = IDX_FLAT
        pixels = np
        lut = SCALE_LUT

        # Collect only pixels that changed since the previous physics tick
        changed = []
        off = 0
        for p in range(NUM_PIXELS):
            if (
                prev_buf[off] != curr_buf[off]
                or prev_buf[off + 1] != curr_buf[off + 1]
                or prev_buf[off + 2] != curr_buf[off + 2]
            ):
                changed.append((idx_flat[p], off))
            off += 3

        use_blend = SMOOTH_MOTION and BLEND_SUBSTEPS > 1 and self.state != "FULL_PAUSE"

        if use_blend:
            steps = BLEND_SUBSTEPS
            for s in range(1, steps + 1):
                t_sub = ticks_ms() if (s > 1 or step_start_ms is None) else step_start_ms
                if s == steps:
                    for led_idx, o in changed:
                        pixels[led_idx] = (
                            lut[curr_buf[o]],
                            lut[curr_buf[o + 1]],
                            lut[curr_buf[o + 2]],
                        )
                else:
                    w1 = (s * 256) // steps
                    w0 = 256 - w1
                    for led_idx, o in changed:
                        pixels[led_idx] = (
                            lut[(prev_buf[o] * w0 + curr_buf[o] * w1) >> 8],
                            lut[(prev_buf[o + 1] * w0 + curr_buf[o + 1] * w1) >> 8],
                            lut[(prev_buf[o + 2] * w0 + curr_buf[o + 2] * w1) >> 8],
                        )
                pixels.write()
                elapsed = ticks_diff(ticks_ms(), t_sub)
                rem = SUBSTEP_DELAY_MS - elapsed
                if rem > 0:
                    sleep_ms(rem)
        else:
            for led_idx, o in changed:
                pixels[led_idx] = (
                    lut[curr_buf[o]],
                    lut[curr_buf[o + 1]],
                    lut[curr_buf[o + 2]],
                )
            pixels.write()
            target_ms = SUBSTEP_DELAY_MS if (SMOOTH_MOTION and self.state == "FULL_PAUSE") else FRAME_DELAY_MS
            if step_start_ms is not None:
                rem = target_ms - ticks_diff(ticks_ms(), step_start_ms)
                if rem > 0:
                    sleep_ms(rem)
            else:
                sleep_ms(target_ms)

        # Swap buffers (allocation-free): curr_buf becomes prev_buf for next tick
        self.prev_buf, self.curr_buf = curr_buf, prev_buf


# =============================================================================
# Main Loop & Entry Point
# =============================================================================
def main():
    print(
        "Starting Lumitron: Falling Sand (%s: %dx%d visible, %d LEDs, %s) on GP%d..."
        % (
            CFG["profile"],
            NUM_COLS,
            NUM_ROWS,
            NUM_LEDS,
            "smooth x%d" % BLEND_SUBSTEPS if SMOOTH_MOTION else "stepped",
            PIN_NUM,
        )
    )
    clear_matrix()
    sim = FallingSandSim()

    try:
        while True:
            t0 = ticks_ms()
            sim.step()
            sim.render(t0)

    except KeyboardInterrupt:
        pass
    finally:
        clear_matrix()


if __name__ == "__main__":
    main()
