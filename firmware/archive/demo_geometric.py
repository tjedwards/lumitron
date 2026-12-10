"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_geometric.py: Ambient Geometric Flows & Morphing Patterns Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Supports 11x16,
21x31, and 21x32 panels with isotropic aspect-corrected geometry, resolution-aware
stroke sharpness and spatial frequency, and LUT-accelerated MicroPython rendering.

Visual Effect:
Draws randomized, elegant geometric patterns in slow, pleasant flows of motion.
Features 7 distinct procedural mathematical geometry engines:
  1. Concentric Morphing Mandala: Breathing geometric isolines transitioning
     between diamonds, circles, and squarcles with harmonic petal ripples.
  2. Harmonic Lissajous Ribbon: Continuous multi-frequency knots, trefoils,
     and orbiting luminous beads with soft resonance trails.
  3. Crystalline Moire Lattice: Superposition of rotated planar waves forming
     drifting honeycomb matrices and liquid optical interference lattices.
  4. Spirograph Floral Rosette: Multi-harmonic hypotrochoid rose curves
     that gently rotate and breathe with sacred geometry.
  5. Golden Spiral Vortex: Archimedean and logarithmic spiral arms swirling
     around a drifting eye with luminous radiant waves.
  6. Kaleidoscopic Starburst: 8-fold symmetrical crystalline diamond stars
     that fold, unfold, and pulse with origami grace.
  7. Chladni Acoustic Resonance: Acoustic nodal lines on a rectangular plate
     smoothly deforming between harmonic vibration modes.

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI 24-bit
  terminal simulator.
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
FRAME_DELAY_MS = 28              # ~35 FPS for silky, pleasant ambient motion

# =============================================================================
# Animation & Motion Configuration
# =============================================================================
# Pattern selection mode:
#   "cycle":  Cycles sequentially through all 7 patterns
#   "random": Randomly picks patterns with randomized parameters
#   Or lock to a specific pattern name:
#     "mandala", "lissajous", "moire", "spirograph", "vortex", "kaleido", "chladni"
PATTERN_MODE = "cycle"

# Duration (seconds) to display each pattern before transitioning
PATTERN_DURATION_S = 22.0

# Duration (seconds) of the smooth cross-dissolve transition between patterns
TRANSITION_DURATION_S = 2.5

# Master flow speed scale (1.0 = soothing, slow & pleasant)
SPEED_SCALE = 1.0

# Master color palette selection:
#   "auto": Cycles through palettes matching each pattern transition
#   "random": Randomly picks a palette for each pattern
#   Or lock to a specific palette index (0 to 7)
PALETTE_MODE = "auto"


# =============================================================================
# Coordinate Mapping & Precomputed Isotropic Normalized Geometry
# =============================================================================
def get_pixel_index(x, y):
    """Fast lookup: x in 0..NUM_COLS-1 (left->right), y in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[y * NUM_COLS + x]


# Isotropic normalized coordinates: ny in [-1.0, 1.0], nx in [-ASPECT_X, +ASPECT_X].
# Guarantees 1.0 unit in X equals 1.0 unit in Y physically on every panel profile.
CENTER_X = (NUM_COLS - 1) * 0.5
CENTER_Y = (NUM_ROWS - 1) * 0.5
HALF_H = max(1.0, CENTER_Y)
ASPECT_X = CENTER_X / HALF_H
INV_ASPECT_X = 1.0 / max(0.001, ASPECT_X)

# Resolution-aware detail & stroke tuning (1.0 on 11x16; crisper detail on 21x31/21x32)
RES_SCALE = HALF_H / 7.5
DETAIL_BOOST = min(1.30, 1.0 + 0.25 * (RES_SCALE - 1.0))
STROKE_SHARP = max(0.76, 1.0 - 0.20 * (RES_SCALE - 1.0))

# Precomputed flat per-pixel geometry tables (indexed by p = y * NUM_COLS + x)
_nx_list = []
_ny_list = []
_r2_list = []
_r_list = []
_u_list = []
_v_list = []
_fold_ax_list = []
_fold_ay_list = []
_lissa_phase_list = []
_lissa_env_list = []
_vig25_list = []
_vig20_list = []
_kaleido_env_list = []
_kaleido_star_list = []

_star_var = 0.09 * STROKE_SHARP * STROKE_SHARP
for _row in range(NUM_ROWS):
    _ny = (_row - CENTER_Y) / HALF_H
    _v = (_ny + 1.0) * 0.5 * math.pi
    for _col in range(NUM_COLS):
        _nx = (_col - CENTER_X) / HALF_H
        _r2 = _nx * _nx + _ny * _ny
        _r = math.sqrt(_r2)
        _u = (_nx * INV_ASPECT_X + 1.0) * 0.5 * math.pi

        _ax = abs(_nx)
        _ay = abs(_ny)
        if _ay > _ax:
            _ax, _ay = _ay, _ax

        _nx_list.append(_nx)
        _ny_list.append(_ny)
        _r2_list.append(_r2)
        _r_list.append(_r)
        _u_list.append(_u)
        _v_list.append(_v)
        _fold_ax_list.append(_ax)
        _fold_ay_list.append(_ay)
        _lissa_phase_list.append(
            (_nx * 3.5) * (_nx * 3.5)
            + (_ny * 2.8) * (_ny * 2.8)
            + math.atan2(_ny, _nx + 1e-5) * 2.0
        )
        _lissa_env_list.append(0.32 * math.exp(-0.7 * _r2))
        _vig25_list.append(max(0.0, 1.0 - 0.25 * _r2))
        _vig20_list.append(max(0.0, 1.0 - 0.20 * _r2))
        _kaleido_env_list.append(math.exp(-0.8 * _r))
        _kaleido_star_list.append(math.exp(-_r2 / _star_var) * 0.5)

PX_NX = tuple(_nx_list)
PX_NY = tuple(_ny_list)
PX_R2 = tuple(_r2_list)
PX_R = tuple(_r_list)
PX_U = tuple(_u_list)
PX_V = tuple(_v_list)
PX_FOLD_AX = tuple(_fold_ax_list)
PX_FOLD_AY = tuple(_fold_ay_list)
PX_LISSA_PHASE = tuple(_lissa_phase_list)
PX_LISSA_ENV = tuple(_lissa_env_list)
PX_VIG_25 = tuple(_vig25_list)
PX_VIG_20 = tuple(_vig20_list)
PX_KALEIDO_ENV = tuple(_kaleido_env_list)
PX_KALEIDO_STAR = tuple(_kaleido_star_list)

del (_nx_list, _ny_list, _r2_list, _r_list, _u_list, _v_list,
     _fold_ax_list, _fold_ay_list, _lissa_phase_list, _lissa_env_list,
     _vig25_list, _vig20_list, _kaleido_env_list, _kaleido_star_list)


# =============================================================================
# Curated Harmonious Color Palettes + Precomputed 64-Step LUTs
# =============================================================================
PALETTES = [
    {
        "name": "Celestial Nebula",
        "desc": "Cosmic violet, amethyst, electric cyan & starlight",
        "stops": [
            (0.00, (10, 8, 28)),
            (0.35, (55, 22, 115)),
            (0.70, (25, 145, 225)),
            (1.00, (225, 248, 255)),
        ],
    },
    {
        "name": "Imperial Gold & Amethyst",
        "desc": "Obsidian plum, orchid, Venetian gold & champagne",
        "stops": [
            (0.00, (22, 6, 26)),
            (0.35, (120, 25, 95)),
            (0.70, (228, 158, 36)),
            (1.00, (255, 242, 185)),
        ],
    },
    {
        "name": "Emerald Zen",
        "desc": "Deep bamboo shadow, malachite, mint jade & morning dew",
        "stops": [
            (0.00, (5, 20, 18)),
            (0.35, (18, 92, 72)),
            (0.70, (48, 212, 132)),
            (1.00, (208, 255, 222)),
        ],
    },
    {
        "name": "Sunset Mirage",
        "desc": "Dusk violet, crimson rose, coral tangerine & sunburst gold",
        "stops": [
            (0.00, (25, 8, 25)),
            (0.35, (162, 32, 72)),
            (0.70, (246, 112, 42)),
            (1.00, (255, 228, 135)),
        ],
    },
    {
        "name": "Nordic Aurora",
        "desc": "Glacial navy, arctic teal, boreal emerald & polar frost",
        "stops": [
            (0.00, (6, 16, 32)),
            (0.35, (12, 102, 132)),
            (0.70, (42, 228, 142)),
            (1.00, (195, 255, 248)),
        ],
    },
    {
        "name": "Rose Gold & Cognac",
        "desc": "Dark mahogany, tuscan terracotta, rose gold & warm pearl",
        "stops": [
            (0.00, (24, 12, 10)),
            (0.35, (132, 46, 36)),
            (0.70, (232, 118, 108)),
            (1.00, (255, 228, 208)),
        ],
    },
    {
        "name": "Oceanic Abyss",
        "desc": "Abyssal blue, deep sapphire, bioluminescent aqua & foam",
        "stops": [
            (0.00, (4, 10, 30)),
            (0.35, (14, 58, 142)),
            (0.70, (28, 188, 222)),
            (1.00, (205, 252, 255)),
        ],
    },
    {
        "name": "Cyber Lotus",
        "desc": "Dark synth navy, magenta lotus, iris violet & neon cyan",
        "stops": [
            (0.00, (10, 10, 32)),
            (0.35, (172, 22, 122)),
            (0.70, (112, 62, 242)),
            (1.00, (105, 242, 255)),
        ],
    },
]

LUT_SIZE = 64
LUT_MAX = LUT_SIZE - 1


def sample_palette(palette, val):
    """Interpolate an RGB color from a palette given a scalar value in [0.0, 1.0]."""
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
                c0[0] + (c1[0] - c0[0]) * t,
                c0[1] + (c1[1] - c0[1]) * t,
                c0[2] + (c1[2] - c0[2]) * t,
            )
    return stops[-1][1]


def _build_palette_luts():
    """Precompute raw RGB and brightness-scaled hardware RGB LUTs for every palette."""
    raw_luts = []
    hw_luts = []
    b_scale = BRIGHTNESS
    for pal in PALETTES:
        raw_row = []
        hw_row = []
        for i in range(LUT_SIZE):
            r, g, b = sample_palette(pal, i / float(LUT_MAX))
            raw_row.append((r, g, b))
            pr = int(r * b_scale)
            pg = int(g * b_scale)
            pb = int(b * b_scale)
            hw_row.append((
                255 if pr > 255 else pr,
                255 if pg > 255 else pg,
                255 if pb > 255 else pb,
            ))
        raw_luts.append(tuple(raw_row))
        hw_luts.append(tuple(hw_row))
    return tuple(raw_luts), tuple(hw_luts)


PALETTE_RAW_LUTS, PALETTE_HW_LUTS = _build_palette_luts()


# =============================================================================
# Procedural Geometric Pattern Classes (Vectorized Flat-Loop Evaluators)
# =============================================================================

class BreathingMandala:
    """
    Concentric Geometric Mandala:
    Breathes between circles, diamonds, and squarcles with harmonic petal ripples.
    """
    def __init__(self):
        self.name = "Morphing Mandala"
        self.desc = "Breathing concentric isolines morphing between sacred shapes"
        self.reset()

    def reset(self):
        self.p_base = random.choice([1.2, 1.6, 2.0])
        self.petals = random.choice([3, 4, 5, 6])
        self.petal_amp = random.uniform(0.12, 0.24)
        self.ring_freq = random.uniform(4.5, 6.2) * DETAIL_BOOST
        self.flow_speed = random.choice([-1.0, 1.0]) * random.uniform(0.45, 0.70)
        self.rot_speed = random.choice([-1.0, 1.0]) * random.uniform(0.18, 0.32)
        self.cx_drift = random.uniform(0.05, 0.12)
        self.cy_drift = random.uniform(0.05, 0.12)

    def render_field(self, t, out):
        cx = math.sin(t * 0.22) * self.cx_drift
        cy = math.cos(t * 0.18) * self.cy_drift
        rot_a = t * self.rot_speed
        cos_r = math.cos(rot_a)
        sin_r = math.sin(rot_a)
        p = self.p_base + 0.9 * math.sin(t * 0.28)
        if p < 1.1:
            p = 1.1
        inv_p = 1.0 / p
        petals = self.petals
        petal_amp = self.petal_amp
        petal_phase = t * 0.3
        ring_freq = self.ring_freq
        flow_phase = t * self.flow_speed

        nx_arr = PX_NX
        ny_arr = PX_NY
        cos = math.cos
        exp = math.exp
        atan2 = math.atan2

        for i in range(NUM_PIXELS):
            dx = nx_arr[i] - cx
            dy = ny_arr[i] - cy
            rx = dx * cos_r - dy * sin_r
            ry = dx * sin_r + dy * cos_r
            ax = -rx if rx < 0.0 else rx
            ay = -ry if ry < 0.0 else ry
            r_p = (ax ** p + ay ** p) ** inv_p
            petal_mod = cos(petals * atan2(ry, rx) + petal_phase) * petal_amp
            wave = cos(r_p * (1.0 + petal_mod) * ring_freq - flow_phase)
            field = (wave * 0.5 + 0.5) * exp(-0.85 * r_p)
            out[i] = (field ** 1.25) if field > 0.0 else 0.0


class HarmonicLissajous:
    """
    Harmonic Lissajous Ribbon:
    Continuous multi-frequency knots, trefoils, and orbiting luminous beads.
    """
    def __init__(self):
        self.name = "Harmonic Lissajous"
        self.desc = "Resonant multi-frequency knots & orbiting luminous ribbons"
        self.reset()

    def reset(self):
        ratios = [(2, 3), (3, 4), (1, 2), (3, 5), (4, 5)]
        self.fx, self.fy = random.choice(ratios)
        self.speed = random.uniform(0.55, 0.85)
        self.phase_delta = random.uniform(0.2, 1.4)
        self.amp_x = random.uniform(0.63, 0.78) * ASPECT_X
        self.amp_y = random.uniform(0.65, 0.78)
        self.glow_radius = random.uniform(0.24, 0.32) * STROKE_SHARP

    def render_field(self, t, out):
        st = t * self.speed
        fx = self.fx
        fy = self.fy
        ax = self.amp_x
        ay = self.amp_y
        pd = self.phase_delta

        x1 = math.sin(fx * st) * ax
        y1 = math.cos(fy * st) * ay
        x2 = math.sin(fx * (st - 1.2) + pd) * ax
        y2 = math.cos(fy * (st - 1.2) + pd) * ay
        x3 = math.sin(fx * (st - 2.4)) * ax * 0.85
        y3 = math.cos(fy * (st - 2.4)) * ay * 0.85

        inv_2sig2 = -0.5 / (self.glow_radius * self.glow_radius)
        st_phase = st * 0.9

        nx_arr = PX_NX
        ny_arr = PX_NY
        bg_phase = PX_LISSA_PHASE
        bg_env = PX_LISSA_ENV
        exp = math.exp
        cos = math.cos

        for i in range(NUM_PIXELS):
            nx = nx_arr[i]
            ny = ny_arr[i]
            dx1 = nx - x1
            dy1 = ny - y1
            dx2 = nx - x2
            dy2 = ny - y2
            dx3 = nx - x3
            dy3 = ny - y3
            val = (
                exp((dx1 * dx1 + dy1 * dy1) * inv_2sig2)
                + exp((dx2 * dx2 + dy2 * dy2) * inv_2sig2) * 0.75
                + exp((dx3 * dx3 + dy3 * dy3) * inv_2sig2) * 0.50
                + (0.5 + 0.5 * cos(bg_phase[i] - st_phase)) * bg_env[i]
            )
            out[i] = 1.0 if val > 1.0 else val


class MoireLattice:
    """
    Crystalline Moire Interference Lattice:
    Superposition of rotated planar waves forming drifting honeycomb matrices.
    """
    def __init__(self):
        self.name = "Moire Lattice"
        self.desc = "Drifting crystalline interference lattices & liquid honeycomb"
        self.reset()

    def reset(self):
        self.freq = random.uniform(3.8, 5.2) * DETAIL_BOOST
        self.speed1 = random.uniform(0.35, 0.55)
        self.speed2 = random.uniform(0.30, 0.50)
        self.speed3 = random.uniform(0.20, 0.40)
        self.rot_drift = random.uniform(0.08, 0.16)
        self.symmetry = random.choice([3, 4])

    def render_field(self, t, out):
        base_a = t * self.rot_drift
        if self.symmetry == 3:
            a0, a1, a2 = base_a, base_a + 2.094395, base_a + 4.188790
        else:
            a0, a1, a2 = base_a, base_a + 0.785398, base_a + 1.570796

        f = self.freq
        kx0, ky0 = f * math.cos(a0), f * math.sin(a0)
        kx1, ky1 = f * math.cos(a1), f * math.sin(a1)
        kx2, ky2 = f * math.cos(a2), f * math.sin(a2)
        p0 = t * self.speed1
        p1 = t * self.speed2
        p2 = t * self.speed3

        nx_arr = PX_NX
        ny_arr = PX_NY
        vig = PX_VIG_25
        cos = math.cos
        inv_6 = 1.0 / 6.0

        for i in range(NUM_PIXELS):
            nx = nx_arr[i]
            ny = ny_arr[i]
            val = (
                cos(nx * kx0 + ny * ky0 - p0)
                + cos(nx * kx1 + ny * ky1 - p1)
                + cos(nx * kx2 + ny * ky2 + p2)
            ) * inv_6 + 0.5
            if val <= 0.0:
                out[i] = 0.0
            else:
                v = (val ** 1.4) * vig[i]
                out[i] = 1.0 if v > 1.0 else v


class SpirographRose:
    """
    Hypotrochoid Spirograph Rose:
    Multi-harmonic hypotrochoid rose curves that rotate and breathe.
    """
    def __init__(self):
        self.name = "Spirograph Rose"
        self.desc = "Sacred hypotrochoid floral curves breathing with multi-petals"
        self.reset()

    def reset(self):
        self.petals = random.choice([3, 4, 5, 6, 7])
        self.petals_sub = random.choice([2, 3, 5])
        self.rot_speed = random.choice([-1.0, 1.0]) * random.uniform(0.22, 0.38)
        self.r_base = random.uniform(0.48, 0.62)
        self.r_amp = random.uniform(0.18, 0.28)
        self.thickness = random.uniform(0.14, 0.20) * STROKE_SHARP

    def render_field(self, t, out):
        cx = math.sin(t * 0.2) * 0.06
        cy = math.cos(t * 0.25) * 0.08
        breath = 1.0 + 0.15 * math.sin(t * 0.45)
        rb1 = self.r_base * breath
        ra1 = self.r_amp * breath
        rb2 = self.r_base * 0.65 * breath
        ra2 = self.r_amp * 0.5 * breath
        rot1 = t * self.rot_speed
        rot2 = rot1 * 1.3
        petals = self.petals
        petals_sub = self.petals_sub
        inv_2sig2 = -0.5 / (self.thickness * self.thickness)
        inv_center = -1.0 / (0.12 * STROKE_SHARP * STROKE_SHARP)

        nx_arr = PX_NX
        ny_arr = PX_NY
        sqrt = math.sqrt
        atan2 = math.atan2
        cos = math.cos
        exp = math.exp

        for i in range(NUM_PIXELS):
            dx = nx_arr[i] - cx
            dy = ny_arr[i] - cy
            r2 = dx * dx + dy * dy
            r = sqrt(r2)
            theta = atan2(dy, dx)
            d1 = r - (rb1 + ra1 * cos(petals * theta - rot1))
            d2 = r - (rb2 + ra2 * cos(petals_sub * theta + rot2))
            val = (
                exp(d1 * d1 * inv_2sig2)
                + exp(d2 * d2 * inv_2sig2) * 0.70
                + exp(r2 * inv_center) * 0.45
            )
            out[i] = 1.0 if val > 1.0 else val


class SpiralVortex:
    """
    Golden Spiral Vortex:
    Archimedean & logarithmic spiral arms swirling around a gentle eye.
    """
    def __init__(self):
        self.name = "Spiral Vortex"
        self.desc = "Archimedean & golden spiral arms swirling in deep serenity"
        self.reset()

    def reset(self):
        self.arms = random.choice([2, 3, 4])
        self.spiral_k = random.uniform(2.8, 4.2) * DETAIL_BOOST
        self.spin_speed = random.choice([-1.0, 1.0]) * random.uniform(0.45, 0.75)
        self.cx_drift = random.uniform(0.04, 0.09)

    def render_field(self, t, out):
        cx = math.sin(t * 0.16) * self.cx_drift
        cy = math.cos(t * 0.19) * self.cx_drift
        arms = self.arms
        spiral_k = self.spiral_k
        spin_phase = t * self.spin_speed
        inv_core = -1.0 / (0.06 * STROKE_SHARP * STROKE_SHARP)

        nx_arr = PX_NX
        ny_arr = PX_NY
        sqrt = math.sqrt
        atan2 = math.atan2
        cos = math.cos
        exp = math.exp

        for i in range(NUM_PIXELS):
            dx = nx_arr[i] - cx
            dy = ny_arr[i] - cy
            r2 = dx * dx + dy * dy
            r = sqrt(r2)
            phase = arms * atan2(dy, dx) - spiral_k * sqrt(r + 0.04) - spin_phase
            envelope = exp(-0.75 * r) * (1.0 - exp(-6.0 * r))
            field = (cos(phase) * 0.5 + 0.5) * envelope + exp(r2 * inv_core) * 0.6
            if field <= 0.0:
                out[i] = 0.0
            else:
                v = field ** 1.2
                out[i] = 1.0 if v > 1.0 else v


class KaleidoStar:
    """
    Kaleidoscopic Starburst:
    8-fold symmetrical crystalline diamond stars that fold, unfold, and pulse.
    """
    def __init__(self):
        self.name = "Kaleidoscopic Star"
        self.desc = "8-fold symmetrical origami diamond starbursts & crystal rays"
        self.reset()

    def reset(self):
        self.rot_speed = random.choice([-1.0, 1.0]) * random.uniform(0.18, 0.30)
        self.pulse_speed = random.uniform(0.40, 0.65)
        self.band_freq = random.uniform(4.5, 6.0) * DETAIL_BOOST

    def render_field(self, t, out):
        rot_a = t * self.rot_speed
        cos_r = math.cos(rot_a)
        sin_r = math.sin(rot_a)
        c_plus_s = cos_r + sin_r
        c_minus_s = cos_r - sin_r
        pulse = 0.5 + 0.18 * math.sin(t * self.pulse_speed)
        wave_phase = t * self.pulse_speed * 1.5
        band_freq = self.band_freq
        inv_dvar = -1.0 / (0.05 * STROKE_SHARP * STROKE_SHARP)

        ax_arr = PX_FOLD_AX
        ay_arr = PX_FOLD_AY
        r_arr = PX_R
        env_arr = PX_KALEIDO_ENV
        star_arr = PX_KALEIDO_STAR
        cos = math.cos
        exp = math.exp

        for i in range(NUM_PIXELS):
            # rx + ry == ax*(cos_r + sin_r) + ay*(cos_r - sin_r)
            d = ax_arr[i] * c_plus_s + ay_arr[i] * c_minus_s - pulse
            val = (
                exp(d * d * inv_dvar) * 0.7
                + (cos(r_arr[i] * band_freq - wave_phase) * 0.5 + 0.5) * env_arr[i] * 0.5
                + star_arr[i]
            )
            out[i] = 1.0 if val > 1.0 else val


class ChladniResonance:
    """
    Chladni Plate Acoustic Resonance:
    Acoustic nodal lines smoothly deforming between harmonic vibration modes.
    """
    def __init__(self):
        self.name = "Chladni Resonance"
        self.desc = "Acoustic plate nodal lines deforming between vibration modes"
        self.reset()

    def reset(self):
        modes = [(2, 3), (3, 2), (3, 4), (1, 3), (2, 5)]
        self.n, self.m = random.choice(modes)
        self.morph_speed = random.uniform(0.20, 0.35)
        self.sigma = random.uniform(0.12, 0.22) * STROKE_SHARP
        # Precompute static standing-wave spatial basis for this (n, m) mode
        n = self.n
        m = self.m
        sin = math.sin
        u_arr = PX_U
        v_arr = PX_V
        self._term_nm = tuple(sin(n * u_arr[i]) * sin(m * v_arr[i]) for i in range(NUM_PIXELS))
        self._term_mn = tuple(sin(m * u_arr[i]) * sin(n * v_arr[i]) for i in range(NUM_PIXELS))

    def render_field(self, t, out):
        alpha = math.cos(t * self.morph_speed)
        beta = math.sin(t * self.morph_speed)
        inv_sigma = -1.0 / self.sigma
        t_nm = self._term_nm
        t_mn = self._term_mn
        vig = PX_VIG_20
        exp = math.exp

        for i in range(NUM_PIXELS):
            psi = alpha * t_nm[i] - beta * t_mn[i]
            v = exp(psi * psi * inv_sigma) * vig[i]
            out[i] = 1.0 if v > 1.0 else v


ALL_PATTERN_CLASSES = [
    BreathingMandala,
    HarmonicLissajous,
    MoireLattice,
    SpirographRose,
    SpiralVortex,
    KaleidoStar,
    ChladniResonance,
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
        self.pattern_name = ""
        self.pattern_desc = ""
        self.palette_name = ""
        self.status_line = ""
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        sys.stdout.write("\033[?25h\n")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_status(self, pattern_name, pattern_desc, palette_name, status_line=""):
        self.pattern_name = pattern_name
        self.pattern_desc = pattern_desc
        self.palette_name = palette_name
        self.status_line = status_line

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.022:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: GEOMETRIC FLOWS (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        lines.append("Pattern: \033[1;36m%-24s\033[0m\033[K\n" % self.pattern_name)
        lines.append("Theme:   \033[1;33m%-24s\033[0m\033[K\n" % self.palette_name)
        if self.status_line:
            lines.append("Status:  %s\033[K\n" % self.status_line)
        else:
            lines.append("Desc:    %s\033[K\n" % self.pattern_desc[:40])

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


def get_current_time_s():
    """Get monotonic time in seconds compatible with both runtimes."""
    if IS_MICROPYTHON:
        return time.ticks_ms() / 1000.0
    return time.time()


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


# =============================================================================
# Geometric Animation Director & Main Engine
# =============================================================================
class GeometricDirector:
    """
    Manages pattern instances, parameter randomization, smooth cross-fades,
    palette rotation, and LUT-accelerated rendering to the NeoPixel matrix.
    """
    def __init__(self):
        self.pattern_index = random.randint(0, len(ALL_PATTERN_CLASSES) - 1)
        self.palette_index = (
            PALETTE_MODE
            if (isinstance(PALETTE_MODE, int) and 0 <= PALETTE_MODE < len(PALETTES))
            else random.randint(0, len(PALETTES) - 1)
        )

        cls = ALL_PATTERN_CLASSES[self.pattern_index]
        self.current_pattern = cls()
        self.current_palette_idx = self.palette_index

        self.next_pattern = None
        self.next_palette_idx = 0
        self.in_transition = False
        self.transition_start_time = 0.0
        self.pattern_start_time = get_current_time_s()

        # Reusable flat scalar buffers for zero-allocation rendering
        self._buf1 = [0.0] * NUM_PIXELS
        self._buf2 = [0.0] * NUM_PIXELS

    def get_next_pattern_class(self):
        """Determine next pattern class based on PATTERN_MODE."""
        if PATTERN_MODE == "random":
            return random.choice(ALL_PATTERN_CLASSES)
        if PATTERN_MODE == "cycle":
            self.pattern_index = (self.pattern_index + 1) % len(ALL_PATTERN_CLASSES)
            return ALL_PATTERN_CLASSES[self.pattern_index]
        mode_lower = PATTERN_MODE.lower()
        for cls in ALL_PATTERN_CLASSES:
            if mode_lower in cls.__name__.lower():
                return cls
        return ALL_PATTERN_CLASSES[0]

    def get_next_palette_idx(self):
        """Determine next palette index based on PALETTE_MODE."""
        if isinstance(PALETTE_MODE, int) and 0 <= PALETTE_MODE < len(PALETTES):
            return PALETTE_MODE
        if PALETTE_MODE == "random":
            return random.randint(0, len(PALETTES) - 1)
        self.palette_index = (self.palette_index + 1) % len(PALETTES)
        return self.palette_index

    def start_transition(self, now):
        """Begin a smooth cross-dissolve to the next pattern & palette."""
        next_cls = self.get_next_pattern_class()
        self.next_pattern = next_cls()
        self.next_palette_idx = self.get_next_palette_idx()
        self.in_transition = True
        self.transition_start_time = now

    def update_and_render(self, now):
        """Evaluate geometry, lookup palette LUTs, cross-fade if active, and flush to np."""
        time_in_pattern = now - self.pattern_start_time
        if not self.in_transition and time_in_pattern >= PATTERN_DURATION_S:
            self.start_transition(now)

        mix_factor = 0.0
        if self.in_transition:
            elapsed_trans = now - self.transition_start_time
            if elapsed_trans >= TRANSITION_DURATION_S:
                self.current_pattern = self.next_pattern
                self.current_palette_idx = self.next_palette_idx
                self.next_pattern = None
                self.in_transition = False
                self.pattern_start_time = now
                mix_factor = 0.0
            else:
                s = elapsed_trans / TRANSITION_DURATION_S
                mix_factor = s * s * (3.0 - 2.0 * s)

        if not IS_MICROPYTHON:
            if self.in_transition:
                status = "Morphing to %s (%d%%)" % (self.next_pattern.name, int(mix_factor * 100))
            else:
                rem = max(0.0, PATTERN_DURATION_S - time_in_pattern)
                status = "Flowing (%4.1fs until next morph)" % rem
            np.set_status(
                self.current_pattern.name,
                self.current_pattern.desc,
                PALETTES[self.current_palette_idx]["name"],
                status,
            )

        t = now * SPEED_SCALE
        buf1 = self._buf1
        self.current_pattern.render_field(t, buf1)

        idx_flat = IDX_FLAT
        pixels = np
        lut_max_f = float(LUT_MAX)

        if self.in_transition and self.next_pattern is not None:
            buf2 = self._buf2
            self.next_pattern.render_field(t, buf2)
            raw1 = PALETTE_RAW_LUTS[self.current_palette_idx]
            raw2 = PALETTE_RAW_LUTS[self.next_palette_idx]
            inv_m = (1.0 - mix_factor) * BRIGHTNESS
            mix_b = mix_factor * BRIGHTNESS

            for p in range(NUM_PIXELS):
                v1 = buf1[p]
                i1 = 0 if v1 <= 0.0 else (LUT_MAX if v1 >= 1.0 else int(v1 * lut_max_f))
                v2 = buf2[p]
                i2 = 0 if v2 <= 0.0 else (LUT_MAX if v2 >= 1.0 else int(v2 * lut_max_f))
                c1 = raw1[i1]
                c2 = raw2[i2]
                pr = int(c1[0] * inv_m + c2[0] * mix_b)
                pg = int(c1[1] * inv_m + c2[1] * mix_b)
                pb = int(c1[2] * inv_m + c2[2] * mix_b)
                pixels[idx_flat[p]] = (
                    255 if pr > 255 else pr,
                    255 if pg > 255 else pg,
                    255 if pb > 255 else pb,
                )
        else:
            hw_lut = PALETTE_HW_LUTS[self.current_palette_idx]
            for p in range(NUM_PIXELS):
                v = buf1[p]
                idx = 0 if v <= 0.0 else (LUT_MAX if v >= 1.0 else int(v * lut_max_f))
                pixels[idx_flat[p]] = hw_lut[idx]

        pixels.write()


# =============================================================================
# Main Program Loop
# =============================================================================
def main():
    print(
        "Starting Lumitron: Ambient Geometric Flows (%s: %dx%d visible, %d LEDs, %s) on GP%d..."
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM)
    )
    clear_strip()
    director = GeometricDirector()

    try:
        while True:
            t0 = ticks_ms()
            t_now = get_current_time_s()
            director.update_and_render(t_now)
            wait_ms = FRAME_DELAY_MS - ticks_diff(ticks_ms(), t0)
            if wait_ms > 0:
                sleep_ms(wait_ms)
    except KeyboardInterrupt:
        clear_strip()
        if not IS_MICROPYTHON:
            sys.stdout.write("\033[?25h\nExited cleanly.\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
