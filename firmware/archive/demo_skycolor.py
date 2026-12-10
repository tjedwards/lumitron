"""
Lumitron -- Multi-Panel NeoPixel Matrix
test_skycolor.py: Retro Sunset Beach, Starlit Night & Shimmering Ocean Simulation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python) and scales cleanly
across 11x16, 21x31, and 21x32 panels.

Visual Experience (72-second continuous diurnal cycle):
  1. Vivid Diurnal Sky (HORIZON_ROW .. NUM_ROWS - 1):
     Smoothly cycles across 6 high-contrast atmospheric phases:
       - Golden Sunset (warm tangerine/gold horizon, magenta/violet sky, retro sliced sun)
       - Purple Twilight (ember rose horizon, royal indigo, first stars emerging)
       - Starlit Midnight (silver moon, twinkling starfield, occasional shooting stars)
       - Pre-Dawn Awakening (apricot first light, fading stars, lavender twilight)
       - Golden Sunrise (radiant honey-gold sun rising over coral & azure sky)
       - Coastal Arcade Day (bright turquoise/azure sky, sunlit clouds)
     Includes slow-drifting underlit clouds that catch warm sunset/sunrise glow.
  2. Shimmering Ocean & Shoreline Surf (0 .. HORIZON_ROW - 1):
     - Perspective-foreshortened bowed swells rolling toward the viewer
     - Fresnel sky reflection tilted by local wave slope
     - Sparkling sun/moon reflection pillar dancing across incoming wave facets
     - Rhythmic white-foam shoreline surf washing over dark wet sand

ESP32-S3 Optimizations:
  - Sky gradient + sun/moon cached at ~6 Hz (instead of 672 exp() calls per frame).
  - Fixed-point 256-entry SIN_LUT + @micropython.viper ocean kernel (with native/Python
    fallback) writing directly into NeoPixel's raw bytearray (np.buf) -> ~40-45 FPS.
  - Sized for direct Molex +5V rail at BRIGHTNESS = 0.12 (~1.8-2.5A avg, 31 levels/ch).
"""

import math
import random
import sys
import time
from array import array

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

# HDR Brightness Architecture (powered from fused ATX Molex +5V rail, 7.5A-8A fuse):
#   - Logical 0..255 (SDR ambient sky, clouds, ocean) maps to AMBIENT_BRIGHTNESS (0.045),
#     keeping gradients deeply saturated instead of washed out.
#   - Logical 256..1023 (HDR emissives: sun/moon core, ocean glints, twinkling stars,
#     shooting stars) ramps smoothly up to HDR_PEAK_BRIGHTNESS (0.35) -- ~8x brighter
#     than surrounding sky for a true HDR pop at only ~1.0-1.5A average draw.
AMBIENT_BRIGHTNESS = 0.045       # Rich, saturated SDR sky & ocean level
HDR_PEAK_BRIGHTNESS = 0.32       # Emissive HDR peak for sun, moon, glints & stars
HDR_MAX = 1023
FRAME_DELAY_MS = 22              # ~45 FPS target (matches 672-LED wire ceiling)


def _build_hdr_lut():
    lut = bytearray(HDR_MAX + 1)
    sdr_top = 255.0 * AMBIENT_BRIGHTNESS
    hdr_top = 255.0 * HDR_PEAK_BRIGHTNESS
    hdr_span = max(0.0, hdr_top - sdr_top)
    for i in range(HDR_MAX + 1):
        if i <= 255:
            val = i * AMBIENT_BRIGHTNESS
        else:
            u = (i - 255) / float(HDR_MAX - 255)
            # Smooth C1-ish ramp from ambient ceiling up to blazing HDR peak
            val = sdr_top + hdr_span * (0.45 * u + 0.55 * u * u)
        iv = int(val + 0.5)
        lut[i] = 255 if iv > 255 else iv
    return lut


HDR_LUT_B = _build_hdr_lut()
IDX_BUF_U16 = array("H", [idx * 3 for idx in IDX_FLAT])

# =============================================================================
# Scene & Ocean Configuration (Resolution-Aware)
# =============================================================================
HORIZON_ROW = NUM_ROWS // 2      # Ocean: 0..HORIZON_ROW-1 | Sky: HORIZON_ROW..NUM_ROWS-1
SKY_ROWS = NUM_ROWS - HORIZON_ROW
OCEAN_ROWS = HORIZON_ROW
SKY_PIXELS = SKY_ROWS * NUM_COLS
CENTER_X = (NUM_COLS - 1) * 0.5
SCALE_X = (NUM_COLS - 1) / 10.0 if NUM_COLS > 1 else 1.0
SCALE_Y = (OCEAN_ROWS - 1) / 7.0 if OCEAN_ROWS > 1 else 1.0
IS_HIGH_RES = (NUM_COLS >= 18 and NUM_ROWS >= 24)

DAY_CYCLE_DURATION_S = 140.0     # Relaxed ~2.3-minute diurnal cycle (~23s per phase)
SKY_REFRESH_MS = 80              # Refresh slow sky/sun base ~12 Hz for ultra-smooth rise/set
SKY_LUT_SIZE = 64

# 256-entry signed Q8 sine table (-256..+256); cosine is SIN_LUT[(a + 64) & 255]
SIN_LUT = array("i", [int(round(math.sin(i * 2.0 * math.pi / 256.0) * 256.0)) for i in range(256)])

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
    """Real-time ANSI truecolor terminal simulator matching MicroPython NeoPixel.buf."""
    ORDER = (0, 1, 2, 3)

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.last_render_time = 0.0
        self.status_line = ""
        self.hud_info = ""
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        try:
            sys.stdout.write("\033[?25h\n")
            sys.stdout.flush()
        except Exception:
            pass

    def __setitem__(self, index, val):
        o = index * 3
        self.buf[o] = val[0]
        self.buf[o + 1] = val[1]
        self.buf[o + 2] = val[2]

    def __getitem__(self, index):
        o = index * 3
        return (self.buf[o], self.buf[o + 1], self.buf[o + 2])

    def set_status(self, status, hud=""):
        self.status_line = status
        self.hud_info = hud

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.018:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: RETRO SUNSET BEACH (%s: %dx%d) ===\033[K\n"
            % (CFG["profile"], NUM_COLS, NUM_ROWS)
        ]
        if self.status_line:
            lines.append("Sky:   %s\033[K\n" % self.status_line)
        if self.hud_info:
            lines.append("Ocean: %s\033[K\n" % self.hud_info)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:    %s\033[K\n" % col_hdr)
        lines.append("       +" + "--" * NUM_COLS + "+\033[K\n")

        # Soft HDR tone-map for terminal preview so ambient stays colorful and sun/glints pop
        sdr_ref = max(4.0, 255.0 * AMBIENT_BRIGHTNESS)
        buf = self.buf
        for row in range(NUM_ROWS - 1, -1, -1):
            zone = "SKY " if row >= HORIZON_ROW else "SEAS"
            row_str = ["%2d %s|" % (row, zone)]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                bo = IDX_FLAT[row_off + col] * 3
                r, g, b = buf[bo], buf[bo + 1], buf[bo + 2]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                else:
                    cr = min(255, int(255.0 * (r / (r + sdr_ref * 0.75)) + 0.5))
                    cg = min(255, int(255.0 * (g / (g + sdr_ref * 0.75)) + 0.5))
                    cb = min(255, int(255.0 * (b / (b + sdr_ref * 0.75)) + 0.5))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\033[K\n")
            lines.append("".join(row_str))

        lines.append("       +" + "--" * NUM_COLS + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    _pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(_pin, NUM_LEDS)
else:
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
    return int(time.time() * 1000)


def ticks_diff(t1, t0):
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    return t1 - t0


def clear_strip():
    """Turn off all LEDs (including sacrificial LEDs)."""
    nb = NP_BUF
    for i in range(len(nb)):
        nb[i] = 0
    np.write()


# =============================================================================
# Rich 6-Phase Diurnal Sky Palettes
# =============================================================================
SKY_PHASES = [
    {
        "name": "Golden Sunset",
        "desc": "Golden Sunset (Tangerine Horizon & Retro Sliced Sun)",
        "sun_y": 0.24,
        "sun_rad": 0.25,
        "sun_str": 0.95,
        "sun_sliced": 1.0,
        "sun_col": (255, 220, 95),
        "halo_col": (255, 110, 45),
        "cloud_top": (125, 48, 88),
        "cloud_lit": (255, 165, 85),
        "cloud_vis": 0.65,
        "star_vis": 0.0,
        "deep_col": (16, 22, 58),
        "glint_col": (255, 215, 110),
        "glint_str": 0.85,
        "foam_col": (255, 210, 175),
        "stops": (
            (0.00, (245, 130, 32)),
            (0.20, (215, 68, 42)),
            (0.46, (135, 30, 82)),
            (0.74, (68, 20, 88)),
            (1.00, (28, 14, 62)),
        ),
    },
    {
        "name": "Purple Twilight",
        "desc": "Blue Hour (Ember Horizon, Violet Sky & First Stars)",
        "sun_y": 0.04,
        "sun_rad": 0.24,
        "sun_str": 0.45,
        "sun_sliced": 1.0,
        "sun_col": (255, 130, 80),
        "halo_col": (210, 65, 95),
        "cloud_top": (55, 24, 72),
        "cloud_lit": (195, 85, 115),
        "cloud_vis": 0.50,
        "star_vis": 0.42,
        "deep_col": (12, 18, 48),
        "glint_col": (245, 145, 115),
        "glint_str": 0.55,
        "foam_col": (205, 175, 215),
        "stops": (
            (0.00, (175, 62, 58)),
            (0.22, (118, 36, 82)),
            (0.50, (62, 24, 88)),
            (0.78, (26, 18, 66)),
            (1.00, (12, 12, 42)),
        ),
    },
    {
        "name": "Starlit Midnight",
        "desc": "Starlit Midnight (Silver Moon, Twinkling Stars & Moonpath)",
        "sun_y": 0.68,
        "sun_rad": 0.16,
        "sun_str": 0.90,
        "sun_sliced": 0.0,
        "sun_col": (235, 245, 255),
        "halo_col": (85, 130, 205),
        "cloud_top": (18, 28, 56),
        "cloud_lit": (85, 118, 175),
        "cloud_vis": 0.28,
        "star_vis": 1.0,
        "deep_col": (6, 16, 42),
        "glint_col": (205, 232, 255),
        "glint_str": 0.78,
        "foam_col": (155, 205, 235),
        "stops": (
            (0.00, (36, 56, 108)),
            (0.24, (20, 34, 76)),
            (0.54, (12, 20, 52)),
            (0.80, (8, 12, 34)),
            (1.00, (4, 6, 20)),
        ),
    },
    {
        "name": "Pre-Dawn Glow",
        "desc": "Pre-Dawn Awakening (Apricot First Light & Fading Stars)",
        "sun_y": 0.06,
        "sun_rad": 0.26,
        "sun_str": 0.52,
        "sun_sliced": 0.8,
        "sun_col": (255, 165, 92),
        "halo_col": (225, 95, 110),
        "cloud_top": (62, 34, 78),
        "cloud_lit": (235, 130, 115),
        "cloud_vis": 0.55,
        "star_vis": 0.35,
        "deep_col": (12, 24, 54),
        "glint_col": (255, 180, 120),
        "glint_str": 0.60,
        "foam_col": (225, 195, 205),
        "stops": (
            (0.00, (205, 98, 54)),
            (0.24, (145, 58, 92)),
            (0.52, (74, 38, 96)),
            (0.78, (30, 28, 76)),
            (1.00, (14, 20, 54)),
        ),
    },
    {
        "name": "Golden Sunrise",
        "desc": "Golden Sunrise (Honey Sunburst, Pink Clouds & Azure)",
        "sun_y": 0.28,
        "sun_rad": 0.24,
        "sun_str": 0.95,
        "sun_sliced": 0.8,
        "sun_col": (255, 240, 135),
        "halo_col": (255, 155, 70),
        "cloud_top": (120, 88, 125),
        "cloud_lit": (255, 198, 135),
        "cloud_vis": 0.68,
        "star_vis": 0.0,
        "deep_col": (14, 42, 78),
        "glint_col": (255, 238, 145),
        "glint_str": 0.85,
        "foam_col": (255, 235, 210),
        "stops": (
            (0.00, (250, 178, 58)),
            (0.22, (220, 115, 75)),
            (0.48, (135, 86, 125)),
            (0.76, (56, 92, 152)),
            (1.00, (26, 62, 128)),
        ),
    },
    {
        "name": "Coastal Day",
        "desc": "Coastal Arcade Day (Bright Turquoise, Sunlit Clouds & Surf)",
        "sun_y": 0.62,
        "sun_rad": 0.20,
        "sun_str": 0.80,
        "sun_sliced": 0.0,
        "sun_col": (255, 250, 200),
        "halo_col": (175, 225, 245),
        "cloud_top": (205, 230, 245),
        "cloud_lit": (255, 252, 240),
        "cloud_vis": 0.72,
        "star_vis": 0.0,
        "deep_col": (12, 68, 118),
        "glint_col": (255, 252, 215),
        "glint_str": 0.72,
        "foam_col": (225, 250, 255),
        "stops": (
            (0.00, (185, 215, 210)),
            (0.24, (110, 188, 218)),
            (0.52, (54, 148, 212)),
            (0.78, (30, 108, 195)),
            (1.00, (20, 74, 165)),
        ),
    },
]


def lerp_rgb_int(c1, c2, t):
    return (
        int(c1[0] + (c2[0] - c1[0]) * t + 0.5),
        int(c1[1] + (c2[1] - c1[1]) * t + 0.5),
        int(c1[2] + (c2[2] - c1[2]) * t + 0.5),
    )


def sample_stops(stops, pos):
    if pos <= 0.0:
        return stops[0][1]
    if pos >= 1.0:
        return stops[-1][1]
    for i in range(len(stops) - 1):
        p0, c0 = stops[i]
        p1, c1 = stops[i + 1]
        if pos <= p1:
            t = (pos - p0) / (p1 - p0) if p1 > p0 else 0.0
            return lerp_rgb_int(c0, c1, t)
    return stops[-1][1]


def compute_phase_state(phase_pos, sky_r, sky_g, sky_b):
    """
    Interpolate atmospheric phase colors and compute continuous astronomical
    rise/set trajectories for BOTH the Sun and the Silver Moon (emerging from
    and disappearing cleanly below the ocean horizon).
    """
    n = len(SKY_PHASES)
    idx0 = int(phase_pos) % n
    idx1 = (idx0 + 1) % n
    frac = phase_pos - int(phase_pos)
    t = 0.5 * (1.0 - math.cos(math.pi * frac))

    p1 = SKY_PHASES[idx0]
    p2 = SKY_PHASES[idx1]
    s1 = p1["stops"]
    s2 = p2["stops"]
    inv_m = 1.0 / float(SKY_LUT_SIZE - 1)

    for i in range(SKY_LUT_SIZE):
        pos = i * inv_m
        c1 = sample_stops(s1, pos)
        c2 = sample_stops(s2, pos)
        r, g, b = lerp_rgb_int(c1, c2, t)
        sky_r[i] = r
        sky_g[i] = g
        sky_b[i] = b

    # Continuous astronomical arcs (phase_pos in 0..6) with strict disjoint visibility
    # so one orb fully sets (vis == 0) before the other rises -- zero reflection pop!
    #   - Sun:  peaks ~4.85 (Coastal Day), sets ~0.08..0.35 (Sunset), rises ~3.35..3.65 (Sunrise)
    #   - Moon: rises ~0.65 (Twilight), peaks ~1.85 (Midnight), sets ~3.05 (Pre-Dawn)
    day_ang = (phase_pos - 3.35) * (math.pi / 3.0)
    s_sin = math.sin(day_ang)
    s_cos = math.cos(day_ang)

    sun_y = 0.96 * s_sin - 0.24
    moon_y = -0.88 * s_sin - 0.24

    # Smooth continuous sun radius (larger low at horizon, slightly tighter high overhead -- no step jump)
    sun_elev = max(0.0, min(1.0, sun_y / 0.72))
    sun_rad = 0.24 - 0.04 * sun_elev
    moon_rad = 0.16

    # Subtle east-to-west horizontal drift across the panel
    drift_amp = (NUM_COLS * 0.14) if IS_HIGH_RES else (NUM_COLS * 0.10)
    sun_x = CENTER_X - drift_amp * s_cos
    moon_x = CENTER_X + drift_amp * s_cos

    # Strict smooth visibility: reaches 0.0 cleanly at oy <= -rad*1.15 (when orb top dips below horizon)
    def _orb_vis(oy, rad):
        low = -rad * 1.15
        if oy <= low:
            return 0.0
        span = rad * 1.65
        if oy >= low + span:
            return 1.0
        u = (oy - low) / span
        return u * u * (3.0 - 2.0 * u)

    sun_vis = _orb_vis(sun_y, sun_rad)
    moon_vis = _orb_vis(moon_y, moon_rad)

    # Retro horizontal scan-slices appear smoothly when the sun is low near the sea
    if sun_vis > 0.0 and sun_y < 0.42:
        sun_sliced = max(0.0, min(1.0, (0.42 - sun_y) / 0.30))
    else:
        sun_sliced = 0.0

    # Exact horizontal pixel half-width of an orb where it meets/projects onto the horizon
    aspect_x = float(NUM_COLS) / float(max(1, SKY_ROWS))
    px_per_norm = CENTER_X / max(0.1, 0.5 * aspect_x)

    def _horizon_half_w(oy, rad):
        r_px = rad * px_per_norm
        if oy < 0.0:
            # Exact circular chord width right at the waterline (converges smoothly to 0 as orb sets)
            r_outer = rad * 1.15
            if (-oy) >= r_outer:
                return 0.25
            chord = math.sqrt(max(0.0, r_outer * r_outer - oy * oy)) / r_outer
            return max(0.35, r_px * 1.12 * chord)
        # Slightly fuller right at the waterline, gently tightening as orb climbs higher
        low_boost = 1.12 - 0.14 * min(1.0, oy / 0.70)
        return r_px * low_boost

    # Active ocean reflection column tracks whichever orb is above/crossing the horizon;
    # because sun_vis and moon_vis both reach 0.0 between phases, the handoff has zero pop!
    base_glint_str = p1["glint_str"] + (p2["glint_str"] - p1["glint_str"]) * t
    if sun_vis >= moon_vis:
        refl_x = sun_x
        refl_str = base_glint_str * sun_vis
        refl_half_w = _horizon_half_w(sun_y, sun_rad)
    else:
        refl_x = moon_x
        refl_str = base_glint_str * moon_vis
        refl_half_w = _horizon_half_w(moon_y, moon_rad)

    return {
        "name": p1["name"] if t < 0.5 else p2["name"],
        "desc": p1["desc"] if t < 0.5 else p2["desc"],
        "sun_x": sun_x,
        "sun_y": sun_y,
        "sun_rad": sun_rad,
        "sun_vis": sun_vis,
        "sun_sliced": sun_sliced,
        "sun_col": lerp_rgb_int(p1["sun_col"], p2["sun_col"], t),
        "halo_col": lerp_rgb_int(p1["halo_col"], p2["halo_col"], t),
        "moon_x": moon_x,
        "moon_y": moon_y,
        "moon_rad": moon_rad,
        "moon_vis": moon_vis,
        "moon_col": (235, 245, 255),
        "moon_halo": (85, 130, 210),
        "cloud_top": lerp_rgb_int(p1["cloud_top"], p2["cloud_top"], t),
        "cloud_lit": lerp_rgb_int(p1["cloud_lit"], p2["cloud_lit"], t),
        "cloud_vis": p1["cloud_vis"] + (p2["cloud_vis"] - p1["cloud_vis"]) * t,
        "star_vis": p1["star_vis"] + (p2["star_vis"] - p1["star_vis"]) * t,
        "deep_col": lerp_rgb_int(p1["deep_col"], p2["deep_col"], t),
        "glint_col": lerp_rgb_int(p1["glint_col"], p2["glint_col"], t),
        "glint_str": refl_str,
        "refl_x": refl_x,
        "refl_half_w": refl_half_w,
        "foam_col": lerp_rgb_int(p1["foam_col"], p2["foam_col"], t),
    }


# =============================================================================
# High-Speed Fixed-Point Ocean Renderer (Horizontal-Shear Column + Cox-Munk Glints)
# =============================================================================
# Models a stationary sun/moon reflection column gently distorted by water ripples:
#   - Tight, bright mirror-like column near the horizon tapering/splitting into
#     wider, sparser horizontal shards toward the foreground.
#   - Independent per-row horizontal shear (adjacent rows wiggle in opposite
#     directions) + interleaved dark wave troughs instead of giant travelling blobs.
def _render_ocean_py(params, row_tbl, col_tbl, bufs):
    ocean_rows = params[0]
    ncols = params[1]
    t_swell = params[2]
    t_shear1 = params[3]
    t_shear2 = params[4]
    t_shimmer = params[5]
    surf_phase = params[6]
    center_x_q8 = params[7]
    deep_r = params[8]
    deep_g = params[9]
    deep_b = params[10]
    glint_r = params[11]
    glint_g = params[12]
    glint_b = params[13]
    glint_str = params[14]
    foam_r = params[15]
    foam_g = params[16]
    foam_b = params[17]
    r_off = params[18]
    g_off = params[19]
    b_off = params[20]
    horiz_w_q8 = params[21]

    sin_lut = bufs[0]
    sky_r = bufs[1]
    sky_g = bufs[2]
    sky_b = bufs[3]
    scale_lut = bufs[4]
    idx_b = bufs[5]
    nb = bufs[6]

    # Row table (8 int32s/row):
    #   [prox_q8, fres_q8, width_mul_q8, gain_q8, shear_amp_q8, phase_a, phase_b, shore_q8]
    # Col table (2 int32s/col):
    #   [bow_q8, x_ripple_phase]
    r = 0
    while r < ocean_rows:
        rb = r * 8
        prox_q8 = row_tbl[rb]
        fres_q8 = row_tbl[rb + 1]
        inv_fres = 256 - fres_q8
        width_q8 = (horiz_w_q8 * row_tbl[rb + 2]) >> 8
        if width_q8 < 64:
            width_q8 = 64
        gain_q8 = row_tbl[rb + 3]
        shear_amp = row_tbl[rb + 4]
        ph_a = row_tbl[rb + 5]
        ph_b = row_tbl[rb + 6]
        shore_q8 = row_tbl[rb + 7]

        # Gentle per-row horizontal shear (starts ~0 at waterline so reflection meets orb seamlessly)
        sa = sin_lut[(ph_a + t_shear1) & 255]
        sb = sin_lut[(ph_b - t_shear2) & 255]
        row_cx_q8 = center_x_q8 + ((((sa * 165 + sb * 91) >> 8) * shear_amp) >> 8)

        # Row-wise shimmer & dark-trough break-up:
        # At horizon (prox=0), trough_depth=0 -> unbroken mirror convergence with sun/moon;
        # moving toward foreground, troughs progressively carve dark water slices
        sh_wave = sin_lut[(ph_b + t_shimmer) & 255]
        swell_ph = ((r * 28) + t_swell) & 255
        sw_val = sin_lut[swell_ph]
        trough_depth = (prox_q8 * 245) >> 8
        mod_raw = 256 - (((256 - sh_wave) * trough_depth) >> 9)
        row_shim = (mod_raw * (224 + ((sw_val * 32) >> 8))) >> 8
        if row_shim < 0:
            row_shim = 0
        elif row_shim > 256:
            row_shim = 256

        # Calm rhythmic shoreline surf along bottom rows
        surf_reach = 0
        if shore_q8 > 0:
            sv = sin_lut[surf_phase & 255]
            surf_reach = ((sv + 256) * shore_q8) >> 9

        # Precompute row reflection base intensity
        row_col_str = (((glint_str * gain_q8) >> 8) * row_shim) >> 8
        row_off = r * ncols

        c = 0
        while c < ncols:
            cb = c * 2
            a_sw = (swell_ph - col_tbl[cb]) & 255
            s_sw = sin_lut[a_sw]
            c_sw = sin_lut[(a_sw + 64) & 255]
            tilt = (c_sw * (36 + ((prox_q8 * 100) >> 8))) >> 8

            li = ((prox_q8 + (tilt >> 2)) * 63) >> 8
            if li < 0:
                li = 0
            elif li > 63:
                li = 63

            rr = (deep_r * inv_fres + sky_r[li] * fres_q8) >> 8
            rg = (deep_g * inv_fres + sky_g[li] * fres_q8) >> 8
            rb_v = (deep_b * inv_fres + sky_b[li] * fres_q8) >> 8

            if s_sw > 40:
                sw_hi = ((s_sw - 40) * prox_q8 * 28) >> 16
                if sw_hi > 45:
                    sw_hi = 45
                isw = 256 - sw_hi
                rr = (rr * isw + foam_r * sw_hi) >> 8
                rg = (rg * isw + foam_g * sw_hi) >> 8
                rb_v = (rb_v * isw + foam_b * sw_hi) >> 8

            # Stationary sheared reflection column converging to orb width at the horizon
            if row_col_str > 4:
                dx = (c << 8) - row_cx_q8
                if dx < 0:
                    dx = 0 - dx
                if dx < width_q8:
                    u = 256 - ((dx << 8) // width_q8)
                    # Flat-topped profile near horizon (matches orb disc), softer peak toward shore
                    u_flat = (u * 3) >> 1
                    if u_flat > 256:
                        u_flat = 256
                    u_sharp = (u * u) >> 8
                    prof = (u_flat * (256 - prox_q8) + u_sharp * prox_q8) >> 8
                    x_rip = sin_lut[(col_tbl[cb + 1] + ph_a - t_shimmer) & 255]
                    shard_depth = (prox_q8 * 150) >> 8
                    shard_mod = 256 - (((256 - x_rip) * shard_depth) >> 9)
                    gm = (((row_col_str * prof) >> 8) * shard_mod) >> 8
                    if gm > 2:
                        rr += (glint_r * gm * 18) >> 10
                        rg += (glint_g * gm * 18) >> 10
                        rb_v += (glint_b * gm * 18) >> 10

            # Calm shoreline foam wash + wet sand along bottom rows
            if surf_reach > 0:
                x_edge = sin_lut[(col_tbl[cb + 1] + t_shear2) & 255]
                edge = surf_reach + (x_edge >> 4)
                if edge > 185:
                    foam_m = edge - 150
                    if foam_m > 180:
                        foam_m = 180
                    ifm = 256 - foam_m
                    rr = ((rr * ifm + foam_r * foam_m) >> 8) + ((foam_r * foam_m) >> 11)
                    rg = ((rg * ifm + foam_g * foam_m) >> 8) + ((foam_g * foam_m) >> 11)
                    rb_v = ((rb_v * ifm + foam_b * foam_m) >> 8) + ((foam_b * foam_m) >> 11)
                elif r == 0:
                    rr = (rr * 175) >> 8
                    rg = (rg * 165) >> 8
                    rb_v = (rb_v * 155) >> 8

            if rr > 1023:
                rr = 1023
            if rg > 1023:
                rg = 1023
            if rb_v > 1023:
                rb_v = 1023

            bo = idx_b[row_off + c]
            nb[bo + r_off] = scale_lut[rr]
            nb[bo + g_off] = scale_lut[rg]
            nb[bo + b_off] = scale_lut[rb_v]
            c += 1
        r += 1


def _build_ocean_kernel():
    if not IS_MICROPYTHON:
        return _render_ocean_py, "python"

    try:
        import micropython

        @micropython.viper
        def _ocean_viper(params_o, row_o, col_o, bufs):
            par = ptr32(params_o)
            rtbl = ptr32(row_o)
            ctbl = ptr32(col_o)
            ocean_rows = int(par[0])
            ncols = int(par[1])
            t_swell = int(par[2])
            t_shear1 = int(par[3])
            t_shear2 = int(par[4])
            t_shimmer = int(par[5])
            surf_phase = int(par[6])
            center_x_q8 = int(par[7])
            deep_r = int(par[8])
            deep_g = int(par[9])
            deep_b = int(par[10])
            glint_r = int(par[11])
            glint_g = int(par[12])
            glint_b = int(par[13])
            glint_str = int(par[14])
            foam_r = int(par[15])
            foam_g = int(par[16])
            foam_b = int(par[17])
            r_off = int(par[18])
            g_off = int(par[19])
            b_off = int(par[20])
            horiz_w_q8 = int(par[21])

            sin_lut = ptr32(bufs[0])
            sky_r = ptr8(bufs[1])
            sky_g = ptr8(bufs[2])
            sky_b = ptr8(bufs[3])
            scale_lut = ptr8(bufs[4])
            idx_b = ptr16(bufs[5])
            nb = ptr8(bufs[6])

            r = 0
            while r < ocean_rows:
                rb = r * 8
                prox_q8 = int(rtbl[rb])
                fres_q8 = int(rtbl[rb + 1])
                inv_fres = 256 - fres_q8
                width_q8 = (horiz_w_q8 * int(rtbl[rb + 2])) >> 8
                if width_q8 < 64:
                    width_q8 = 64
                gain_q8 = int(rtbl[rb + 3])
                shear_amp = int(rtbl[rb + 4])
                ph_a = int(rtbl[rb + 5])
                ph_b = int(rtbl[rb + 6])
                shore_q8 = int(rtbl[rb + 7])

                sa = int(sin_lut[(ph_a + t_shear1) & 255])
                sb = int(sin_lut[(ph_b - t_shear2) & 255])
                row_cx_q8 = center_x_q8 + ((((sa * 165 + sb * 91) >> 8) * shear_amp) >> 8)

                sh_wave = int(sin_lut[(ph_b + t_shimmer) & 255])
                swell_ph = ((r * 28) + t_swell) & 255
                sw_val = int(sin_lut[swell_ph])
                trough_depth = (prox_q8 * 245) >> 8
                mod_raw = 256 - (((256 - sh_wave) * trough_depth) >> 9)
                row_shim = (mod_raw * (224 + ((sw_val * 32) >> 8))) >> 8
                if row_shim < 0:
                    row_shim = 0
                elif row_shim > 256:
                    row_shim = 256

                surf_reach = 0
                if shore_q8 > 0:
                    sv = int(sin_lut[surf_phase & 255])
                    surf_reach = ((sv + 256) * shore_q8) >> 9

                row_col_str = (((glint_str * gain_q8) >> 8) * row_shim) >> 8
                row_off = r * ncols

                c = 0
                while c < ncols:
                    cb = c * 2
                    a_sw = (swell_ph - int(ctbl[cb])) & 255
                    s_sw = int(sin_lut[a_sw])
                    c_sw = int(sin_lut[(a_sw + 64) & 255])
                    tilt = (c_sw * (36 + ((prox_q8 * 100) >> 8))) >> 8

                    li = ((prox_q8 + (tilt >> 2)) * 63) >> 8
                    if li < 0:
                        li = 0
                    elif li > 63:
                        li = 63

                    rr = (deep_r * inv_fres + int(sky_r[li]) * fres_q8) >> 8
                    rg = (deep_g * inv_fres + int(sky_g[li]) * fres_q8) >> 8
                    rb_v = (deep_b * inv_fres + int(sky_b[li]) * fres_q8) >> 8

                    if s_sw > 40:
                        sw_hi = ((s_sw - 40) * prox_q8 * 28) >> 16
                        if sw_hi > 45:
                            sw_hi = 45
                        isw = 256 - sw_hi
                        rr = (rr * isw + foam_r * sw_hi) >> 8
                        rg = (rg * isw + foam_g * sw_hi) >> 8
                        rb_v = (rb_v * isw + foam_b * sw_hi) >> 8

                    if row_col_str > 4:
                        dx = (c << 8) - row_cx_q8
                        if dx < 0:
                            dx = 0 - dx
                        if dx < width_q8:
                            u = 256 - ((dx << 8) // width_q8)
                            u_flat = (u * 3) >> 1
                            if u_flat > 256:
                                u_flat = 256
                            u_sharp = (u * u) >> 8
                            prof = (u_flat * (256 - prox_q8) + u_sharp * prox_q8) >> 8
                            x_rip = int(sin_lut[(int(ctbl[cb + 1]) + ph_a - t_shimmer) & 255])
                            shard_depth = (prox_q8 * 150) >> 8
                            shard_mod = 256 - (((256 - x_rip) * shard_depth) >> 9)
                            gm = (((row_col_str * prof) >> 8) * shard_mod) >> 8
                            if gm > 2:
                                rr += (glint_r * gm * 18) >> 10
                                rg += (glint_g * gm * 18) >> 10
                                rb_v += (glint_b * gm * 18) >> 10

                    if surf_reach > 0:
                        x_edge = int(sin_lut[(int(ctbl[cb + 1]) + t_shear2) & 255])
                        edge = surf_reach + (x_edge >> 4)
                        if edge > 185:
                            foam_m = edge - 150
                            if foam_m > 180:
                                foam_m = 180
                            ifm = 256 - foam_m
                            rr = ((rr * ifm + foam_r * foam_m) >> 8) + ((foam_r * foam_m) >> 11)
                            rg = ((rg * ifm + foam_g * foam_m) >> 8) + ((foam_g * foam_m) >> 11)
                            rb_v = ((rb_v * ifm + foam_b * foam_m) >> 8) + ((foam_b * foam_m) >> 11)
                        elif r == 0:
                            rr = (rr * 175) >> 8
                            rg = (rg * 165) >> 8
                            rb_v = (rb_v * 155) >> 8

                    if rr > 1023:
                        rr = 1023
                    if rg > 1023:
                        rg = 1023
                    if rb_v > 1023:
                        rb_v = 1023

                    bo = int(idx_b[row_off + c])
                    nb[bo + r_off] = int(scale_lut[rr])
                    nb[bo + g_off] = int(scale_lut[rg])
                    nb[bo + b_off] = int(scale_lut[rb_v])
                    c += 1
                r += 1

        # 1-pixel smoke test
        _tp = array("i", [1, 1, 0, 0, 0, 0, 0, 0, 10, 20, 40, 255, 220, 120, 180, 255, 255, 255, 1, 0, 2, 768])
        _tr = array("i", [128, 128, 256, 200, 256, 17, 53, 0])
        _tc = array("i", [0, 0])
        _ts = bytearray(64)
        _tidx = array("H", [0])
        _tnb = bytearray(3)
        _ocean_viper(_tp, _tr, _tc, (SIN_LUT, _ts, _ts, _ts, HDR_LUT_B, _tidx, _tnb))
        return _ocean_viper, "viper"
    except Exception:
        pass

    try:
        import micropython
        return micropython.native(_render_ocean_py), "native"
    except Exception:
        return _render_ocean_py, "python"


_RENDER_OCEAN, KERNEL_BACKEND = _build_ocean_kernel()


# =============================================================================
# Sky Base Builder + Dynamic Stars, Clouds & Shooting Star
# =============================================================================
def build_stars():
    """Generate well-distributed twinkling stars in the upper 75% of the sky."""
    n_stars = 18 if IS_HIGH_RES else 7
    stars = []
    used = set()
    y_min = HORIZON_ROW + max(2, SKY_ROWS // 4)
    tries = 0
    while len(stars) < n_stars and tries < 200:
        tries += 1
        x = random.randint(0, NUM_COLS - 1)
        y = random.randint(y_min, NUM_ROWS - 1)
        if (x, y) in used:
            continue
        used.add((x, y))
        # Subtle warm/cool star tints with slow, gentle twinkle speeds
        tint = random.choice(((255, 255, 255), (210, 232, 255), (255, 240, 210)))
        phase = random.randint(0, 255)
        speed = random.uniform(0.7, 1.8)
        stars.append((x, y, phase, speed, tint[0], tint[1], tint[2]))
    return stars


def build_clouds():
    """Create 2-3 lazy, slow-drifting soft cloud wisps in the upper sky."""
    if IS_HIGH_RES:
        return [
            # [x_center, y_center, rx, ry, speed_cols_per_s]
            [random.uniform(0, NUM_COLS), HORIZON_ROW + SKY_ROWS * 0.72, 3.6, 1.5, 0.16],
            [random.uniform(0, NUM_COLS), HORIZON_ROW + SKY_ROWS * 0.48, 2.9, 1.2, 0.11],
            [random.uniform(0, NUM_COLS), HORIZON_ROW + SKY_ROWS * 0.85, 2.5, 1.1, 0.21],
        ]
    return [
        [random.uniform(0, NUM_COLS), HORIZON_ROW + SKY_ROWS * 0.68, 2.2, 1.0, 0.13],
    ]


def render_sky_base(state, sky_r, sky_g, sky_b, base_r, base_g, base_b, cx_norm_tbl, sky_norm_tbl, sky_lut_idx_tbl, aspect_x):
    """
    Recompute the static sky gradient (0..255 SDR) + continuously rising/setting
    HDR Sun and Moon orbs (clipped naturally by the ocean horizon at y=0) into
    uint16 base_r/g/b arrays (~6 Hz refresh).
    """
    sun_vis = state["sun_vis"]
    moon_vis = state["moon_vis"]
    sun_x_norm = (state["sun_x"] - CENTER_X) / max(1.0, CENTER_X)
    moon_x_norm = (state["moon_x"] - CENTER_X) / max(1.0, CENTER_X)
    sun_y = state["sun_y"]
    moon_y = state["moon_y"]
    sun_rad = state["sun_rad"]
    moon_rad = state["moon_rad"]
    sun_sliced = state["sun_sliced"]

    sr_c, sg_c, sb_c = state["sun_col"]
    hr_c, hg_c, hb_c = state["halo_col"]
    mr_c, mg_c, mb_c = state["moon_col"]
    mhr_c, mhg_c, mhb_c = state["moon_halo"]

    sun_hdr = 3.8 * sun_vis
    moon_hdr = 3.0 * moon_vis

    inv_srad = 1.0 / max(0.05, sun_rad)
    inv_shalo2 = 1.0 / max(0.04, (sun_rad * 2.4) ** 2)
    inv_mrad = 1.0 / max(0.05, moon_rad)
    inv_mhalo2 = 1.0 / max(0.04, (moon_rad * 2.4) ** 2)
    exp = math.exp
    sqrt = math.sqrt
    ncols = NUM_COLS
    half_ax = 0.5 * aspect_x

    p = 0
    for si in range(SKY_ROWS):
        r_abs = HORIZON_ROW + si
        li = sky_lut_idx_tbl[si]
        br, bg, bb = sky_r[li], sky_g[li], sky_b[li]
        ny = sky_norm_tbl[si]

        s_dy = ny - sun_y
        s_dy2 = s_dy * s_dy
        m_dy = ny - moon_y
        m_dy2 = m_dy * m_dy

        # Retro Atari/synthwave horizontal scan-slices across the lower setting/rising sun
        slice_mask = 1.0
        if sun_sliced > 0.15 and s_dy < 0.0 and (r_abs % 2 == 0):
            depth = min(1.0, (-s_dy) * inv_srad)
            slice_mask = 1.0 - sun_sliced * (0.65 * depth)

        for c in range(ncols):
            cn = cx_norm_tbl[c]
            pr, pg, pb = float(br), float(bg), float(bb)

            # 1. Sun orb & warm atmospheric halo (clips smoothly at horizon as sun_y crosses 0)
            if sun_vis > 0.01:
                dx = (cn - sun_x_norm) * half_ax
                d2 = dx * dx + s_dy2
                halo = exp(-d2 * inv_shalo2) * sun_vis
                if halo > 0.01:
                    h_sdr = min(0.68, halo * 0.52)
                    ih = 1.0 - h_sdr
                    pr = pr * ih + hr_c * (h_sdr + halo * 0.52)
                    pg = pg * ih + hg_c * (h_sdr + halo * 0.52)
                    pb = pb * ih + hb_c * (h_sdr + halo * 0.52)
                d = sqrt(d2) * inv_srad
                if d < 1.15:
                    if d <= 0.72:
                        core = 1.0
                    else:
                        core = max(0.0, (1.15 - d) / 0.43)
                        core = core * core * (3.0 - 2.0 * core)
                    gain = core * sun_hdr * slice_mask
                    pr = pr * (1.0 - core * 0.7) + sr_c * gain
                    pg = pg * (1.0 - core * 0.7) + sg_c * gain
                    pb = pb * (1.0 - core * 0.7) + sb_c * gain

            # 2. Silver Moon orb & cool halo (rises after sunset, sets before sunrise)
            if moon_vis > 0.01:
                dx = (cn - moon_x_norm) * half_ax
                d2 = dx * dx + m_dy2
                halo = exp(-d2 * inv_mhalo2) * moon_vis
                if halo > 0.01:
                    h_sdr = min(0.55, halo * 0.42)
                    ih = 1.0 - h_sdr
                    pr = pr * ih + mhr_c * (h_sdr + halo * 0.35)
                    pg = pg * ih + mhg_c * (h_sdr + halo * 0.35)
                    pb = pb * ih + mhb_c * (h_sdr + halo * 0.35)
                d = sqrt(d2) * inv_mrad
                if d < 1.15:
                    if d <= 0.72:
                        core = 1.0
                    else:
                        core = max(0.0, (1.15 - d) / 0.43)
                        core = core * core * (3.0 - 2.0 * core)
                    gain = core * moon_hdr
                    pr = pr * (1.0 - core * 0.75) + mr_c * gain
                    pg = pg * (1.0 - core * 0.75) + mg_c * gain
                    pb = pb * (1.0 - core * 0.75) + mb_c * gain

            ir = int(pr + 0.5)
            ig = int(pg + 0.5)
            ib = int(pb + 0.5)
            base_r[p] = HDR_MAX if ir > HDR_MAX else ir
            base_g[p] = HDR_MAX if ig > HDR_MAX else ig
            base_b[p] = HDR_MAX if ib > HDR_MAX else ib
            p += 1


def composite_sky_to_strip(state, base_r, base_g, base_b, stars, clouds, meteor, elapsed_s):
    """
    Copy cached HDR sky base into NP_BUF via HDR_LUT_B and layer twinkling HDR
    stars, soft SDR drifting clouds, and bright HDR shooting stars.
    """
    nb = NP_BUF
    idx_b = IDX_BUF_U16
    sl = HDR_LUT_B
    ro, go, bo_ = R_OFF, G_OFF, B_OFF
    ncols = NUM_COLS
    h_row = HORIZON_ROW
    sky_px = SKY_PIXELS
    base_p_off = h_row * ncols

    p = 0
    while p < sky_px:
        bo = idx_b[base_p_off + p]
        nb[bo + ro] = sl[base_r[p]]
        nb[bo + go] = sl[base_g[p]]
        nb[bo + bo_] = sl[base_b[p]]
        p += 1

    # 2. HDR twinkling stars (sparkle cleanly above the deep dark night sky)
    star_vis = state["star_vis"]
    if star_vis > 0.03:
        sin_lut = SIN_LUT
        for sx, sy, ph, spd, sr, sg, sb in stars:
            tw = sin_lut[(ph + int(elapsed_s * spd * 40.0)) & 255]  # -256..+256
            # Peak star intensity pushes into HDR (~520) on twinkle peaks
            gain_q8 = int(((220 + ((tw * 290) >> 8)) * star_vis))
            if gain_q8 > 16:
                sp = (sy - h_row) * ncols + sx
                rr = base_r[sp] + ((sr * gain_q8) >> 8)
                rg = base_g[sp] + ((sg * gain_q8) >> 8)
                rb = base_b[sp] + ((sb * gain_q8) >> 8)
                bo = idx_b[sy * ncols + sx]
                nb[bo + ro] = sl[HDR_MAX if rr > HDR_MAX else rr]
                nb[bo + go] = sl[HDR_MAX if rg > HDR_MAX else rg]
                nb[bo + bo_] = sl[HDR_MAX if rb > HDR_MAX else rb]

    # 3. Drifting SDR clouds (let HDR sun/moon shine through clouds cleanly)
    c_vis = state["cloud_vis"]
    if c_vis > 0.05:
        ct_r, ct_g, ct_b = state["cloud_top"]
        cl_r, cl_g, cl_b = state["cloud_lit"]
        vis_q8 = int(c_vis * 200.0)
        for cld in clouds:
            cx, cy, rx, ry, _ = cld
            x0 = max(0, int(cx - rx - 1))
            x1 = min(ncols - 1, int(cx + rx + 1))
            y0 = max(h_row + 1, int(cy - ry - 1))
            y1 = min(NUM_ROWS - 1, int(cy + ry + 1))
            inv_rx = 1.0 / rx
            inv_ry = 1.0 / ry
            for y in range(y0, y1 + 1):
                ny = (y - cy) * inv_ry
                ny2 = ny * ny
                if ny2 >= 1.0:
                    continue
                under = int(max(0.0, min(1.0, 0.5 - ny * 0.65)) * 256.0)
                i_u = 256 - under
                cr_c = (ct_r * i_u + cl_r * under) >> 8
                cg_c = (ct_g * i_u + cl_g * under) >> 8
                cb_c = (ct_b * i_u + cl_b * under) >> 8
                sp_row = (y - h_row) * ncols
                idx_row = y * ncols
                for x in range(x0, x1 + 1):
                    nx = (x - cx) * inv_rx
                    d2 = nx * nx + ny2
                    if d2 < 1.0:
                        w = int((1.0 - d2) * vis_q8)
                        if w > 8:
                            sp = sp_row + x
                            br0 = base_r[sp]
                            bg0 = base_g[sp]
                            bb0 = base_b[sp]
                            # Soften cloud opacity slightly right in front of the blazing sun/moon
                            if br0 > 320 or bg0 > 320 or bb0 > 320:
                                w = w >> 1
                            iw = 256 - w
                            rr = (br0 * iw + cr_c * w) >> 8
                            rg = (bg0 * iw + cg_c * w) >> 8
                            rb = (bb0 * iw + cb_c * w) >> 8
                            bo = idx_b[idx_row + x]
                            nb[bo + ro] = sl[HDR_MAX if rr > HDR_MAX else rr]
                            nb[bo + go] = sl[HDR_MAX if rg > HDR_MAX else rg]
                            nb[bo + bo_] = sl[HDR_MAX if rb > HDR_MAX else rb]

    # 4. HDR shooting star streak during night/twilight
    if meteor[0] > 0.0:
        mx, my, mvx, mvy = meteor[1], meteor[2], meteor[3], meteor[4]
        for k in range(4):
            px = int(mx - mvx * k * 0.045 + 0.5)
            py = int(my - mvy * k * 0.045 + 0.5)
            if 0 <= px < ncols and h_row + 1 <= py < NUM_ROWS:
                hdr_v = 920 - k * 210
                bo = idx_b[py * ncols + px]
                nr = nb[bo + ro] + sl[hdr_v]
                ng = nb[bo + go] + sl[hdr_v]
                nbv = nb[bo + bo_] + sl[min(HDR_MAX, hdr_v + 80)]
                nb[bo + ro] = 255 if nr > 255 else nr
                nb[bo + go] = 255 if ng > 255 else ng
                nb[bo + bo_] = 255 if nbv > 255 else nbv


# =============================================================================
# Main Simulation Loop
# =============================================================================
def main():
    print(
        "Starting Lumitron: Retro Sunset Beach (%s: %dx%d visible, %d LEDs, kernel=%s) on GP%d..."
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, KERNEL_BACKEND, PIN_NUM)
    )
    clear_strip()

    # Flat sky LUT (0..255 SDR) & cached HDR sky base buffers (0..1023 uint16)
    sky_r = bytearray(SKY_LUT_SIZE)
    sky_g = bytearray(SKY_LUT_SIZE)
    sky_b = bytearray(SKY_LUT_SIZE)
    base_r = array("H", [0] * SKY_PIXELS)
    base_g = array("H", [0] * SKY_PIXELS)
    base_b = array("H", [0] * SKY_PIXELS)

    # Precompute column geometry tables (2 int32s per col: [bow_q8, x_ripple_phase])
    inv_cx = 1.0 / max(1.0, CENTER_X)
    cx_norm_tbl = tuple((c - CENTER_X) * inv_cx for c in range(NUM_COLS))
    rad_to_u8 = 256.0 / (2.0 * math.pi)
    col_tbl = array("i", [0] * (NUM_COLS * 2))
    for c in range(NUM_COLS):
        cn = cx_norm_tbl[c]
        col_tbl[c * 2] = int(round(0.75 * (cn * cn) * rad_to_u8))
        # High-frequency spatial phase across columns so foreground glints break into horizontal shards
        col_tbl[c * 2 + 1] = (c * 43) & 255

    # Precompute sky row tables
    sky_denom = float(max(1, SKY_ROWS - 1))
    sky_norm_tbl = tuple((r - HORIZON_ROW) / sky_denom for r in range(HORIZON_ROW, NUM_ROWS))
    sky_lut_idx_tbl = tuple(
        max(0, min(SKY_LUT_SIZE - 1, int(ns * (SKY_LUT_SIZE - 1) + 0.5)))
        for ns in sky_norm_tbl
    )
    aspect_x = float(NUM_COLS) / float(max(1, SKY_ROWS))

    # Precompute ocean row table (8 int32s per row):
    #   [prox_q8, fres_q8, width_mul_q8, gain_q8, shear_amp_q8, phase_a, phase_b, shore_q8]
    ocean_denom = float(max(1, OCEAN_ROWS - 1))
    shore_rows = 3 if IS_HIGH_RES else 2
    row_tbl = array("i", [0] * (OCEAN_ROWS * 8))
    for r in range(OCEAN_ROWS):
        prox = (OCEAN_ROWS - 1 - r) / ocean_denom      # 0 at horizon, 1 at shore
        hdist = r / ocean_denom                         # 0 at shore, 1 at horizon
        fresnel = 0.34 + (0.88 - 0.34) * hdist
        # Multiplier on active orb's horizon half-width: 1.00 right at horizon -> gently diffuses toward shore
        width_mul = 1.0 + 0.32 * prox
        # Strongest mirror join right under the horizon, gradually softening toward shore
        col_gain = (1.0 - 0.62 * (prox ** 1.15)) if r > 0 else 0.16
        # Zero horizontal shear right at waterline (seamless convergence with orb), building smoothly toward shore
        shear_cols = (2.1 * (prox ** 1.25)) * (1.0 if IS_HIGH_RES else 0.65)
        # Golden-ratio-spaced row phases so adjacent rows shimmer & wiggle out of phase
        ph_a = (r * 97 + 19) & 255
        ph_b = (r * 157 + 71) & 255
        shore_w = int(round((1.0 - r / float(shore_rows)) * 255.0)) if r < shore_rows else 0
        rb = r * 8
        row_tbl[rb] = int(round(prox * 256.0))
        row_tbl[rb + 1] = int(round(fresnel * 256.0))
        row_tbl[rb + 2] = int(round(width_mul * 256.0))
        row_tbl[rb + 3] = int(round(col_gain * 256.0))
        row_tbl[rb + 4] = int(round(shear_cols * 256.0))
        row_tbl[rb + 5] = ph_a
        row_tbl[rb + 6] = ph_b
        row_tbl[rb + 7] = shore_w

    ocean_params = array("i", [0] * 22)
    ocean_params[0] = OCEAN_ROWS
    ocean_params[1] = NUM_COLS
    ocean_params[7] = int(round(CENTER_X * 256.0))
    ocean_params[18] = R_OFF
    ocean_params[19] = G_OFF
    ocean_params[20] = B_OFF
    ocean_params[21] = int(round(3.0 * 256.0))
    ocean_bufs = (SIN_LUT, sky_r, sky_g, sky_b, HDR_LUT_B, IDX_BUF_U16, NP_BUF)
    render_ocean_fn = _RENDER_OCEAN

    stars = build_stars()
    clouds = build_clouds()
    # [time_left_s, x, y, vx, vy]
    meteor = [0.0, 0.0, 0.0, 0.0, 0.0]
    next_meteor_s = random.uniform(6.0, 12.0)

    # Start at a random time of day via devices.seed_rng()
    time_offset_s = random.uniform(0.0, DAY_CYCLE_DURATION_S)
    start_ticks = ticks_ms()
    last_ticks = start_ticks
    last_sky_ms = -SKY_REFRESH_MS * 2
    fps_timer = start_ticks
    fps_count = 0
    current_fps = 45
    state = None

    try:
        while True:
            frame_start = ticks_ms()
            dt_ms = ticks_diff(frame_start, last_ticks)
            last_ticks = frame_start
            if dt_ms <= 0:
                dt_ms = FRAME_DELAY_MS
            elif dt_ms > 80:
                dt_ms = 80
            dt_s = dt_ms / 1000.0

            fps_count += 1
            if ticks_diff(frame_start, fps_timer) >= 1000:
                current_fps = fps_count
                fps_count = 0
                fps_timer = frame_start

            elapsed_s = ticks_diff(frame_start, start_ticks) / 1000.0
            day_s = (elapsed_s + time_offset_s) % DAY_CYCLE_DURATION_S
            phase_pos = (day_s / DAY_CYCLE_DURATION_S) * len(SKY_PHASES)

            # 1. Refresh sky LUT + static sun/moon base only every ~140 ms (~7 Hz)
            if state is None or ticks_diff(frame_start, last_sky_ms) >= SKY_REFRESH_MS:
                last_sky_ms = frame_start
                state = compute_phase_state(phase_pos, sky_r, sky_g, sky_b)
                render_sky_base(
                    state, sky_r, sky_g, sky_b, base_r, base_g, base_b,
                    cx_norm_tbl, sky_norm_tbl, sky_lut_idx_tbl, aspect_x
                )

            # 2. Advance drifting clouds & occasional night shooting star
            for cld in clouds:
                cld[0] += cld[4] * dt_s
                if cld[0] > NUM_COLS + cld[2] + 1.0:
                    cld[0] = -cld[2] - 1.0

            if meteor[0] > 0.0:
                meteor[0] -= dt_s
                meteor[1] += meteor[3] * dt_s
                meteor[2] += meteor[4] * dt_s
            elif state["star_vis"] > 0.45:
                next_meteor_s -= dt_s
                if next_meteor_s <= 0.0:
                    dir_x = 1.0 if random.randint(0, 1) == 0 else -1.0
                    mx = 1.0 if dir_x > 0 else float(NUM_COLS - 2)
                    my = float(random.randint(HORIZON_ROW + max(3, SKY_ROWS // 2), NUM_ROWS - 1))
                    meteor[0] = 0.65
                    meteor[1] = mx
                    meteor[2] = my
                    meteor[3] = dir_x * random.uniform(14.0, 20.0)
                    meteor[4] = -random.uniform(5.0, 9.0)
                    next_meteor_s = random.uniform(9.0, 17.0)

            # 3. Composite sky (cached base + twinkling stars + clouds + meteor) into NP_BUF
            composite_sky_to_strip(state, base_r, base_g, base_b, stars, clouds, meteor, elapsed_s)

            # 4. Render relaxed horizontal-shear reflection column & calm ocean via viper/native kernel
            dr, dg, db = state["deep_col"]
            gr, gg, gb = state["glint_col"]
            fr, fg, fb = state["foam_col"]
            ocean_params[2] = int(elapsed_s * 0.42 * rad_to_u8) & 255   # Slow gentle swell
            ocean_params[3] = int(elapsed_s * 0.52 * rad_to_u8) & 255   # Primary horizontal shear
            ocean_params[4] = int(elapsed_s * 0.31 * rad_to_u8) & 255   # Secondary counter-shear
            ocean_params[5] = int(elapsed_s * 0.68 * rad_to_u8) & 255   # Gentle facet shimmer
            ocean_params[6] = int(elapsed_s * 0.45 * rad_to_u8) & 255   # Calm ~14s shoreline surf
            ocean_params[7] = int(round(state["refl_x"] * 256.0))       # Column tracks rising/setting orb
            ocean_params[8] = dr
            ocean_params[9] = dg
            ocean_params[10] = db
            ocean_params[11] = gr
            ocean_params[12] = gg
            ocean_params[13] = gb
            ocean_params[14] = int(state["glint_str"] * 256.0)
            ocean_params[15] = fr
            ocean_params[16] = fg
            ocean_params[17] = fb
            ocean_params[21] = int(round(state["refl_half_w"] * 256.0))  # Converges to orb width at horizon
            render_ocean_fn(ocean_params, row_tbl, col_tbl, ocean_bufs)

            if not IS_MICROPYTHON and hasattr(np, "set_status"):
                hud = (
                    "Phase: %-18s | Cycle: %4.1fs / %ds | %2d FPS"
                    % (state["name"], day_s, int(DAY_CYCLE_DURATION_S), current_fps)
                )
                np.set_status(state["desc"], hud)

            np.write()

            elapsed_ms = ticks_diff(ticks_ms(), frame_start)
            wait_ms = FRAME_DELAY_MS - elapsed_ms
            if wait_ms > 0:
                sleep_ms(wait_ms)

    except KeyboardInterrupt:
        print("\nBeach sunset simulation stopped. Turning off matrix.")
        clear_strip()


if __name__ == "__main__":
    main()
