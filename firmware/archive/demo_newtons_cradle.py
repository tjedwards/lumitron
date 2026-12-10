"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_newtons_cradle.py: Multi-Ball Newton's Cradle & Harmonic Wave Engine

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Supports 11x16
(16 balls), 21x31 (31 balls), and 21x32 (32 balls) panels.

Visual Concept & Physics:
Simulates horizontal x-axis pendulums (1 swinging ball per row across NUM_COLS)
tuned so every ball moves smoothly at <= 0.7 pixels/frame with crisp sub-pixel
white-hot cores and vivid directional phosphor comet tails:
  - Rightward swing deposits one hue; leftward swing deposits a complementary hue.
  - Turnaround apexes cool to a resonant accent tone.
  - Zero-GC flat bytearray framebuffers + fixed-point decay + delta LED writes
    eliminate MicroPython GC pauses for a rock-solid ~40-45 FPS update rate.

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI 24-bit terminal.
"""

import math
import random
import sys
import time

# =============================================================================
# Hardware & Matrix Configuration (Required via devices.py)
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
FRAME_DELAY_MS = 22              # ~45 FPS target (matches 672-LED WS2812 wire ceiling)

COL_SCALE = (NUM_COLS - 1) / 10.0
ROW_SCALE = (NUM_ROWS - 1) / 15.0

# =============================================================================
# Simulation & Physics Tuning Parameters
# =============================================================================
# Physics mode:
#   "pendulum_wave":    NUM_ROWS-ball harmonic pendulum wave with dispersion & realignment
#   "cradle_classic":   Classic Newton's cradle kinetic impulse transfer
#   "coupled_beats":    Coupled resonance with undulating envelope beats
#   "impulse_cascade":  Kinetic shockwave traveling up and down all rows
#   "cycle":            Cycles automatically through all simulation modes
SIMULATION_MODE = "pendulum_wave"

# Pendulum wave tuning scaled so top-row velocity stays smooth and readable (~0.3-0.7 px/frame)
if NUM_ROWS > 20:
    CYCLE_PERIOD_S = 88.0        # Full realignment cycle (all 31-32 balls realign cleanly)
    BASE_OSCILLATIONS = 16       # Slowest ball: 0.18 Hz; fastest ball: ~0.53 Hz
else:
    CYCLE_PERIOD_S = 54.0
    BASE_OSCILLATIONS = 20

# Swing geometry across the full width of the panel
SWING_CENTER = (NUM_COLS - 1) * 0.5
SWING_AMPLITUDE = (NUM_COLS - 1) * 0.46

# Crisp sub-pixel bead radius & smooth comet tail tuning
BALL_RADIUS = 1.20 if NUM_COLS >= 18 else 1.05
MAX_OMEGA = 2.0 * math.pi * ((BASE_OSCILLATIONS + NUM_ROWS - 1) / CYCLE_PERIOD_S)
V_MAX = max(1.0, SWING_AMPLITUDE * MAX_OMEGA)

# Physics mode auto-cycle duration (seconds per mode when SIMULATION_MODE == "cycle")
PHYSICS_MODE_DURATION_S = 48.0

# =============================================================================
# Color Palettes & Seamless Cycling Configuration
# =============================================================================
# "cycle" rotates through all 7 palettes with smooth cosine cross-fades,
# or lock to a name substring ("Synthwave", "Aurora", "Solar", "Oceanic", "Amethyst", "Rainbow", "P31")
PALETTE_MODE = "cycle"
PALETTE_DURATION_S = 24.0
PALETTE_TRANSITION_S = 3.2

# Higher decay values (0.72..0.80) produce smooth 4-6 pixel directional comet tails
# that clearly telegraph each ball's left/right motion across the panel.
PALETTES = [
    {
        "name": "Cyberpunk Synthwave",
        "core": (255, 255, 255),
        "trail_right": (255, 20, 150),
        "trail_left": (0, 240, 255),
        "turnaround": (175, 0, 255),
        "decay": 0.74,
        "is_rainbow": False,
    },
    {
        "name": "Nordic Aurora",
        "core": (240, 255, 255),
        "trail_right": (0, 255, 140),
        "trail_left": (0, 195, 255),
        "turnaround": (150, 60, 255),
        "decay": 0.76,
        "is_rainbow": False,
    },
    {
        "name": "Solar Flare & Magma",
        "core": (255, 255, 235),
        "trail_right": (255, 150, 0),
        "trail_left": (255, 55, 15),
        "turnaround": (220, 0, 30),
        "decay": 0.72,
        "is_rainbow": False,
    },
    {
        "name": "Oceanic Bioluminescence",
        "core": (230, 255, 255),
        "trail_right": (0, 255, 210),
        "trail_left": (10, 130, 255),
        "turnaround": (70, 0, 220),
        "decay": 0.76,
        "is_rainbow": False,
    },
    {
        "name": "Amethyst & Rose Gold",
        "core": (255, 245, 225),
        "trail_right": (255, 120, 180),
        "trail_left": (170, 70, 255),
        "turnaround": (255, 190, 90),
        "decay": 0.74,
        "is_rainbow": False,
    },
    {
        "name": "Prismatic Rainbow",
        "core": (255, 255, 255),
        "trail_right": (255, 255, 255),
        "trail_left": (255, 255, 255),
        "turnaround": (255, 255, 255),
        "decay": 0.75,
        "is_rainbow": True,
    },
    {
        "name": "P31 Phosphor CRT",
        "core": (225, 255, 225),
        "trail_right": (60, 255, 60),
        "trail_left": (30, 230, 100),
        "turnaround": (10, 170, 45),
        "decay": 0.80,
        "is_rainbow": False,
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


def ticks_ms():
    if IS_MICROPYTHON:
        return time.ticks_ms()
    return int(time.time() * 1000)


def ticks_diff(a, b):
    if IS_MICROPYTHON:
        return time.ticks_diff(a, b)
    return a - b


def sleep_ms(ms):
    if IS_MICROPYTHON:
        time.sleep_ms(ms)
    else:
        time.sleep(ms / 1000.0)


# =============================================================================
# Precomputed Lookup Tables (Zero-Float Hot Path)
# =============================================================================
# Gentle gamma + rounding so dim trails don't get crushed to black at BRIGHTNESS=0.02
_GAMMA_EXP = 1.25 if BRIGHTNESS < 0.08 else 1.65
GAMMA_LUT = tuple(
    0 if i == 0 else min(255, int(255.0 * ((i / 255.0) ** _GAMMA_EXP) * BRIGHTNESS + 0.5))
    for i in range(256)
)

PENDULUM_OMEGAS = tuple(
    2.0 * math.pi * ((BASE_OSCILLATIONS + r) / CYCLE_PERIOD_S)
    for r in range(NUM_ROWS)
)


# =============================================================================
# ANSI 24-Bit Truecolor Terminal Simulator
# =============================================================================
class MockNeoPixel:
    """Real-time ANSI 24-bit truecolor terminal simulator for desktop testing."""
    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
        self.last_render_ms = 0
        self.mode_str = ""
        self.pattern_name = ""
        self.palette_name = ""
        self.morph_str = ""
        self.progress_pct = 0.0
        self.cycle_time_str = ""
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

    def set_info(self, mode_str, pattern_name, palette_name, morph_str, progress_pct, cycle_time_str):
        self.mode_str = mode_str
        self.pattern_name = pattern_name
        self.palette_name = palette_name
        self.morph_str = morph_str
        self.progress_pct = progress_pct
        self.cycle_time_str = cycle_time_str

    def write(self):
        now_ms = ticks_ms()
        if ticks_diff(now_ms, self.last_render_ms) < 16:
            return
        self.last_render_ms = now_ms

        lines = [
            "\033[H\033[1;37m=== LUMITRON: %d-BALL NEWTON'S CRADLE (%dx%d, %s) ===\033[0m\n"
            % (NUM_ROWS, NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        lines.append(
            "\033[1;36mMode:   \033[0m %-20s \033[1;33mPattern:\033[0m %s\033[K\n"
            % (self.mode_str, self.pattern_name)
        )

        pal_line = "\033[1;35mPalette:\033[0m %s" % self.palette_name
        if self.morph_str:
            pal_line += "  \033[1;32mMorph:\033[0m %s" % self.morph_str
        lines.append(pal_line + "\033[K\n")

        bar_len = 22
        filled = int(self.progress_pct * bar_len)
        bar = "#" * filled + "." * (bar_len - filled)
        lines.append(
            "\033[1;32mCycle:  \033[0m [%s] %3d%% (%s)\033[K\n"
            % (bar, int(self.progress_pct * 100), self.cycle_time_str)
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
                    ur = min(255, max(0, int(r * inv_b)))
                    ug = min(255, max(0, int(g * inv_b)))
                    ub = min(255, max(0, int(b * inv_b)))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (ur, ug, ub))
            row_str.append("|\n")
            lines.append("".join(row_str))

        lines.append("     +" + "--" * NUM_COLS + "+\n")
        lines.append("\033[2mWhite Core | Colored Phosphor Comet Trail | Ctrl+C to exit.\033[0m\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    _pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(_pin, NUM_LEDS)
else:
    np = MockNeoPixel(None, NUM_LEDS)


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    off = (0, 0, 0)
    for i in range(NUM_LEDS):
        np[i] = off
    np.write()


# =============================================================================
# Color Utilities
# =============================================================================
def hsv_to_rgb(h, s, v):
    """Fast HSV to RGB tuple (h, s in [0..1], v in [0..255])."""
    h6 = h * 6.0
    h_i = int(h6) % 6
    f = h6 - int(h6)
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    if h_i == 0:
        return (v, t, p)
    elif h_i == 1:
        return (q, v, p)
    elif h_i == 2:
        return (p, v, t)
    elif h_i == 3:
        return (p, q, v)
    elif h_i == 4:
        return (t, p, v)
    return (v, p, q)


def lerp_rgb(c1, c2, t):
    inv = 1.0 - t
    return (
        inv * c1[0] + t * c2[0],
        inv * c1[1] + t * c2[1],
        inv * c1[2] + t * c2[2],
    )


# =============================================================================
# Zero-GC Flat Bytearray Phosphor Trail Engine
# =============================================================================
buf_r = bytearray(NUM_PIXELS)
buf_g = bytearray(NUM_PIXELS)
buf_b = bytearray(NUM_PIXELS)
prev_lit = bytearray(NUM_PIXELS)


def decay_buffers(decay_u8):
    """In-place fixed-point exponential decay (zero float allocations)."""
    br = buf_r
    bg = buf_g
    bb = buf_b
    for p in range(NUM_PIXELS):
        r = br[p]
        g = bg[p]
        b = bb[p]
        if r or g or b:
            br[p] = (r * decay_u8) >> 8
            bg[p] = (g * decay_u8) >> 8
            bb[p] = (b * decay_u8) >> 8


def draw_ball_chromatic(ball_row, x_pos, vel, palette_state, t_elapsed):
    """
    Deposit a crisp sub-pixel ball core + directional colored wake into
    the flat bytearray buffers using fast smoothstep (no trig in inner loop).
    """
    speed = abs(vel) / V_MAX
    if speed > 1.0:
        speed = 1.0

    if palette_state["is_rainbow"]:
        base_hue = ((ball_row / float(NUM_ROWS)) + (t_elapsed * 0.08)) % 1.0
        c_right = hsv_to_rgb((base_hue + 0.05) % 1.0, 0.95, 255.0)
        c_left = hsv_to_rgb((base_hue + 0.55) % 1.0, 0.95, 255.0)
        c_turn = hsv_to_rgb(base_hue, 0.85, 210.0)
        cr_c, cg_c, cb_c = 255.0, 255.0, 255.0
    else:
        c_right = palette_state["trail_right"]
        c_left = palette_state["trail_left"]
        c_turn = palette_state["turnaround"]
        cr_c, cg_c, cb_c = palette_state["core"]

    dir_c = c_right if vel >= 0.0 else c_left
    mix = speed * 0.85 + 0.15
    inv_mix = 1.0 - mix
    tr_c = inv_mix * c_turn[0] + mix * dir_c[0]
    tg_c = inv_mix * c_turn[1] + mix * dir_c[1]
    tb_c = inv_mix * c_turn[2] + mix * dir_c[2]

    rad = BALL_RADIUS
    inv_rad = 1.0 / rad
    min_col = int(x_pos - rad)
    if min_col < 0:
        min_col = 0
    max_col = int(x_pos + rad) + 1
    if max_col >= NUM_COLS:
        max_col = NUM_COLS - 1

    row_off = ball_row * NUM_COLS
    br = buf_r
    bg = buf_g
    bb = buf_b
    core_gain = 0.55 + 0.45 * speed

    for col in range(min_col, max_col + 1):
        dist = col - x_pos
        if dist < 0.0:
            dist = -dist
        if dist < rad:
            u = 1.0 - dist * inv_rad
            # Smoothstep kernel (matches cosine shape without math.cos overhead)
            s = u * u * (3.0 - 2.0 * u)
            core_f = s * s * core_gain
            trail_f = s * 0.95

            dep_r = int(core_f * cr_c + trail_f * tr_c)
            dep_g = int(core_f * cg_c + trail_f * tg_c)
            dep_b = int(core_f * cb_c + trail_f * tb_c)

            p = row_off + col
            # Max-blend core/trail cleanly without muddy oversaturation
            nr = br[p] + dep_r
            ng = bg[p] + dep_g
            nb = bb[p] + dep_b
            br[p] = 255 if nr > 255 else nr
            bg[p] = 255 if ng > 255 else ng
            bb[p] = 255 if nb > 255 else nb


def render_to_matrix():
    """Delta-push visible bytearray buffers to WS2812 strip via GAMMA_LUT."""
    br = buf_r
    bg = buf_g
    bb = buf_b
    plit = prev_lit
    gamma = GAMMA_LUT
    idx_flat = IDX_FLAT
    pixels = np
    off_rgb = (0, 0, 0)

    for p in range(NUM_PIXELS):
        r = br[p]
        g = bg[p]
        b = bb[p]
        if r or g or b:
            pixels[idx_flat[p]] = (gamma[r], gamma[g], gamma[b])
            plit[p] = 1
        elif plit[p]:
            pixels[idx_flat[p]] = off_rgb
            plit[p] = 0

    pixels.write()


# =============================================================================
# Emergent Pattern Identification (For Status Display)
# =============================================================================
def get_pendulum_wave_pattern_name(phase_fraction):
    f = phase_fraction % 1.0
    if f < 0.035 or f > 0.965:
        return "Synchronized Unison"
    elif f < 0.14:
        return "Traveling Snake Wave"
    elif f < 0.22:
        return "Dual Traveling Waves"
    elif f < 0.28:
        return "Quad Harmonic Beats"
    elif f < 0.36:
        return "Triple Wave Dance"
    elif f < 0.44:
        return "Dynamic Crystalline Lattice"
    elif f < 0.48:
        return "High-Order Apparent Chaos"
    elif f < 0.52:
        return "Maximum Anti-Phase Zigzag"
    elif f < 0.56:
        return "High-Order Apparent Chaos"
    elif f < 0.64:
        return "Dynamic Crystalline Lattice"
    elif f < 0.72:
        return "Triple Wave Dance (Reconverging)"
    elif f < 0.78:
        return "Quad Harmonic Beats (Reconverging)"
    elif f < 0.86:
        return "Dual Traveling Waves (Reconverging)"
    return "Traveling Snake Wave (Reconverging)"


# =============================================================================
# Palette Manager & Smooth Morph Director
# =============================================================================
class PaletteDirector:
    """Manages active palette interpolation and seamless cosine cross-dissolve."""
    def __init__(self):
        self.palette_index = random.randint(0, len(PALETTES) - 1)
        self.palette_start_ticks = ticks_ms()
        self.in_transition = False
        self.transition_start_ticks = 0
        self.from_idx = self.palette_index
        self.to_idx = self.palette_index

    def get_current_palette_state(self, now_ticks):
        if PALETTE_MODE != "cycle":
            for p in PALETTES:
                if PALETTE_MODE.lower() in p["name"].lower():
                    return p, ""
            return PALETTES[0], ""

        elapsed_s = ticks_diff(now_ticks, self.palette_start_ticks) / 1000.0

        if not self.in_transition:
            if elapsed_s >= PALETTE_DURATION_S:
                self.in_transition = True
                self.transition_start_ticks = now_ticks
                self.from_idx = self.palette_index
                self.to_idx = (self.palette_index + 1) % len(PALETTES)
                return PALETTES[self.from_idx], "-> %s (0%%)" % PALETTES[self.to_idx]["name"]
            return PALETTES[self.palette_index], ""

        trans_elapsed = ticks_diff(now_ticks, self.transition_start_ticks) / 1000.0
        u = trans_elapsed / PALETTE_TRANSITION_S

        if u >= 1.0:
            self.in_transition = False
            self.palette_index = self.to_idx
            self.palette_start_ticks = now_ticks
            return PALETTES[self.palette_index], ""

        ease = 0.5 * (1.0 - math.cos(math.pi * u))
        p_from = PALETTES[self.from_idx]
        p_to = PALETTES[self.to_idx]

        interp_state = {
            "name": p_to["name"] if ease > 0.5 else p_from["name"],
            "core": lerp_rgb(p_from["core"], p_to["core"], ease),
            "trail_right": lerp_rgb(p_from["trail_right"], p_to["trail_right"], ease),
            "trail_left": lerp_rgb(p_from["trail_left"], p_to["trail_left"], ease),
            "turnaround": lerp_rgb(p_from["turnaround"], p_to["turnaround"], ease),
            "decay": (1.0 - ease) * p_from["decay"] + ease * p_to["decay"],
            "is_rainbow": p_to["is_rainbow"] if ease > 0.5 else p_from["is_rainbow"],
        }
        morph_str = "-> %s (%d%%)" % (p_to["name"], int(ease * 100))
        return interp_state, morph_str


# =============================================================================
# Physics Simulation Engine
# =============================================================================
class NewtonCradleSimulation:
    def __init__(self):
        self.last_ticks = ticks_ms()
        self.sim_time = 0.0
        self.current_mode = SIMULATION_MODE
        self.mode_start_ticks = self.last_ticks
        self.available_modes = (
            "pendulum_wave",
            "cradle_classic",
            "coupled_beats",
            "impulse_cascade",
        )
        self.mode_index = random.randint(0, len(self.available_modes) - 1)
        self.palette_director = PaletteDirector()
        self.positions = [SWING_CENTER] * NUM_ROWS
        self.velocities = [0.0] * NUM_ROWS
        self.prev_x = [SWING_CENTER] * NUM_ROWS

    def update(self):
        now_ticks = ticks_ms()
        dt_ms = ticks_diff(now_ticks, self.last_ticks)
        self.last_ticks = now_ticks
        if dt_ms <= 0:
            dt_ms = FRAME_DELAY_MS
        elif dt_ms > 50:
            dt_ms = 50
        dt = dt_ms / 1000.0
        self.sim_time += dt
        elapsed = self.sim_time

        if SIMULATION_MODE == "cycle":
            mode_elapsed = ticks_diff(now_ticks, self.mode_start_ticks) / 1000.0
            if mode_elapsed >= PHYSICS_MODE_DURATION_S:
                self.mode_index = (self.mode_index + 1) % len(self.available_modes)
                self.current_mode = self.available_modes[self.mode_index]
                self.mode_start_ticks = now_ticks
            else:
                self.current_mode = self.available_modes[self.mode_index]
        else:
            self.current_mode = SIMULATION_MODE

        palette_state, morph_str = self.palette_director.get_current_palette_state(now_ticks)
        # Frame-rate-independent exponential decay normalized to 40 FPS (25 ms)
        base_decay = palette_state["decay"]
        eff_decay = base_decay ** (dt * 40.0)
        decay_u8 = int(eff_decay * 256.0 + 0.5)
        if decay_u8 > 250:
            decay_u8 = 250

        decay_buffers(decay_u8)

        if self.current_mode == "pendulum_wave":
            self.eval_pendulum_wave(elapsed)
            progress = (elapsed % CYCLE_PERIOD_S) / CYCLE_PERIOD_S
            pattern_name = get_pendulum_wave_pattern_name(progress)
            mode_name = "Pendulum Wave"
            time_str = "%4.1fs / %4.1fs" % (elapsed % CYCLE_PERIOD_S, CYCLE_PERIOD_S)
        elif self.current_mode == "cradle_classic":
            pattern_name = self.eval_cradle_classic(elapsed, dt)
            mode_name = "Newton's Cradle"
            progress = (elapsed % 12.0) / 12.0
            time_str = "%d%%" % int(progress * 100)
        elif self.current_mode == "coupled_beats":
            pattern_name = self.eval_coupled_beats(elapsed, dt)
            mode_name = "Coupled Beats"
            cycle_len = (2.0 * math.pi) / 0.28
            progress = (elapsed % cycle_len) / cycle_len
            time_str = "%4.1fs" % (elapsed % cycle_len)
        elif self.current_mode == "impulse_cascade":
            pattern_name = self.eval_impulse_cascade(elapsed, dt)
            mode_name = "Impulse Cascade"
            progress = (elapsed % 3.5) / 3.5
            time_str = "%d%%" % int(progress * 100)
        else:
            self.eval_pendulum_wave(elapsed)
            pattern_name = "Harmonic Wave"
            mode_name = "Pendulum Wave"
            progress = 0.5
            time_str = ""

        pos = self.positions
        vel = self.velocities
        for row in range(NUM_ROWS):
            draw_ball_chromatic(row, pos[row], vel[row], palette_state, elapsed)

        if not IS_MICROPYTHON:
            np.set_info(
                mode_name,
                pattern_name,
                palette_state["name"],
                morph_str,
                progress,
                time_str,
            )

        render_to_matrix()

    # -------------------------------------------------------------------------
    # Physics Mode Evaluators (In-place updates, zero per-frame list allocations)
    # -------------------------------------------------------------------------
    def eval_pendulum_wave(self, elapsed):
        cos = math.cos
        sin = math.sin
        cx = SWING_CENTER
        amp = SWING_AMPLITUDE
        pos = self.positions
        vel = self.velocities
        omegas = PENDULUM_OMEGAS
        for row in range(NUM_ROWS):
            w = omegas[row]
            wt = w * elapsed
            pos[row] = cx + amp * cos(wt)
            # Exact analytical velocity: smooth even if dt varies slightly
            vel[row] = -amp * w * sin(wt)

    def _derive_vel(self, dt):
        inv_dt = 1.0 / dt
        pos = self.positions
        vel = self.velocities
        px = self.prev_x
        for row in range(NUM_ROWS):
            cur = pos[row]
            vel[row] = (cur - px[row]) * inv_dt
            px[row] = cur

    def eval_cradle_classic(self, elapsed, dt):
        swing_freq = 0.65
        tau = elapsed * swing_freq * math.pi
        phase = tau % (2.0 * math.pi)
        kick_unit = max(1, int(round(ROW_SCALE)))
        num_kick = min(NUM_ROWS // 2, ((int(elapsed * swing_freq / 2.0) % 3) + 1) * kick_unit)
        pattern_name = "Newton's Impact (%d-Ball Transfer)" % num_kick

        pos = self.positions
        cx = SWING_CENTER
        for r in range(NUM_ROWS):
            pos[r] = cx
        if phase < math.pi:
            kick_disp = -SWING_AMPLITUDE * math.sin(phase)
            for r in range(num_kick):
                pos[r] = cx + kick_disp
        else:
            kick_disp = SWING_AMPLITUDE * math.sin(phase - math.pi)
            for r in range(NUM_ROWS - num_kick, NUM_ROWS):
                pos[r] = cx + kick_disp
        self._derive_vel(dt)
        return pattern_name

    def eval_coupled_beats(self, elapsed, dt):
        omega_carrier = 2.0
        omega_beat = 0.28
        inv_rows = math.pi / float(max(1, NUM_ROWS - 1))
        sin = math.sin
        cos = math.cos
        cx = SWING_CENTER
        amp = SWING_AMPLITUDE
        beat_t = omega_beat * elapsed
        carr_t = omega_carrier * elapsed
        pos = self.positions
        for row in range(NUM_ROWS):
            k = row * inv_rows
            pos[row] = cx + amp * sin(beat_t + k) * cos(carr_t - k * 0.5)
        self._derive_vel(dt)
        return "Coupled Resonance Beats"

    def eval_impulse_cascade(self, elapsed, dt):
        speed = 8.5 * ROW_SCALE
        bounce_period = (NUM_ROWS - 1) * 2.0 / speed
        t_bounce = elapsed % bounce_period

        if t_bounce < (bounce_period * 0.5):
            pulse_row = t_bounce * speed
            direction_str = "Ascending Shockwave"
        else:
            pulse_row = (NUM_ROWS - 1) - (t_bounce - (bounce_period * 0.5)) * speed
            direction_str = "Descending Shockwave"

        pulse_sigma = 1.0 * ROW_SCALE
        inv_2sig2 = -0.5 / (pulse_sigma * pulse_sigma)
        cutoff = 2.5 * ROW_SCALE
        ambient_amp = 0.3 * COL_SCALE
        row_phase_step = 0.3 / ROW_SCALE
        pulse_sin = math.sin(elapsed * 6.5)
        amb_t = elapsed * 1.2
        exp = math.exp
        sin = math.sin
        cx = SWING_CENTER
        amp = SWING_AMPLITUDE
        pos = self.positions

        for row in range(NUM_ROWS):
            dist = abs(row - pulse_row)
            if dist < cutoff:
                disp = amp * exp(dist * dist * inv_2sig2) * pulse_sin
            else:
                disp = ambient_amp * sin(amb_t + row * row_phase_step)
            pos[row] = cx + disp
        self._derive_vel(dt)
        return "Impulse Cascade (%s)" % direction_str


# =============================================================================
# Main Animation Loop
# =============================================================================
def main():
    print(
        "Starting %d-Ball Newton's Cradle (%s: %dx%d visible, %d LEDs, %s) on GP%d..."
        % (NUM_ROWS, CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM)
    )
    clear_strip()
    sim = NewtonCradleSimulation()

    try:
        while True:
            t0 = ticks_ms()
            sim.update()
            work_ms = ticks_diff(ticks_ms(), t0)
            delay = FRAME_DELAY_MS - work_ms
            if delay > 0:
                sleep_ms(delay)

    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\nSimulation stopped.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
