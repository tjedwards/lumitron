"""
Lumitron -- Holes Burning Through Paper Simulation
test_burning_paper.py: Multi-Panel Organic Combustion Engine

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).

Visual Effect:
Simulates holes burning through paper sheets with varied oxygen levels & merging holes:
  1. High-Oxygen (Bright Fire): Fast expansion, brilliant white/yellow ignition dot,
     and roaring flame orange/golden ring.
  2. Low-Oxygen (Smoldering Red): Slower expansion, deep ruby-red / crimson combustion,
     rich burnt orange flame front, and thicker smoldering carbon char rim.
  3. Multi-Burn Intersecting Merge: Multiple ignition dots appear in different areas,
     grow into expanding jagged rings, collide, and seamlessly merge into a single
     irregular hole as the dividing paper burns away!

Dual Runtime Support:
- Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
- Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI terminal display.
"""

import math
import os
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
LEDS_PER_COL = CFG["leds_per_col"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS
SIZE_SCALE = max(0.55, min(1.5, math.sqrt(NUM_COLS * NUM_COLS + NUM_ROWS * NUM_ROWS) / 37.44))

BRIGHTNESS = 0.02                # Safe dim ambient flame brightness (0.0 to 1.0)
FRAME_DELAY_MS = 25              # ~40 FPS for fluid organic combustion

# =============================================================================
# HDR Edge Sparkles & Molex +5V Power Budget Configuration
# =============================================================================
# When HDR_MODE is True, ultra-bright crackling pinpoint embers along the burning
# rim and freshly ejected airborne sparks punch up to HDR_PEAK_BRIGHTNESS (full
# 255 LED output) while staying strictly under MAX_CURRENT_MA via per-frame ACL.
HDR_MODE = True                  # Toggle ultra-bright HDR rim embers & sparks (True / False)
HDR_PEAK_BRIGHTNESS = 1.0        # Peak brightness for HDR embers/sparks (up to 1.0)
MAX_CURRENT_MA = 3000            # Safe Molex +5V rail ceiling in mA
LED_CHANNEL_MAX_MA = 20          # ~20 mA per RGB channel at 255 (60 mA full white)
LED_QUIESCENT_MA = 0.6           # ~0.6 mA static idle draw per WS2812 LED

if hasattr(os, "environ"):
    _env_hdr = os.environ.get("LUMITRON_HDR")
    if _env_hdr is not None:
        HDR_MODE = _env_hdr.strip().lower() not in ("0", "false", "no", "off")
    _env_ma = os.environ.get("LUMITRON_MAX_MA")
    if _env_ma is not None:
        try:
            MAX_CURRENT_MA = max(500, int(_env_ma))
        except ValueError:
            pass

QUIESCENT_MA = int(NUM_LEDS * LED_QUIESCENT_MA + 0.5)
ACTIVE_BUDGET_MA = max(200, MAX_CURRENT_MA - QUIESCENT_MA)
MAX_CHANNEL_SUM = int((ACTIVE_BUDGET_MA * 255) // LED_CHANNEL_MAX_MA)

# =============================================================================
# Simulation Tuning Parameters
# =============================================================================
# Burn cycle modes:
#   "cycle":       Rotates through normal, low-oxygen red, and multi-burn merge
#   "random":      Randomly chooses a mode for each paper sheet
#   "low_oxygen":  Only slow red-heavy smoldering burns
#   "normal":      Only bright golden/yellow fires
#   "multi_merge": Only multi-hole intersecting merges
BURN_MODE = "cycle"

RANDOMIZE_ORIGIN = True          # True: vary ignition spot across grid; False: center
ENABLE_SPARKS = True             # True: floating airborne embers along the rim
MAX_SPARKS_PER_HOLE = 8          # Maximum simultaneous flying sparks per hole
PAUSE_BETWEEN_HOLES_S = 0.35     # Brief rest between burning paper sheets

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
        self.status_text = ""
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_status(self, text):
        self.status_text = text

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.020:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: BURNING PAPER (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.status_text:
            lines.append("State: %s\033[K\n" % self.status_text)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\n")

        inv_b = 1.0 / max(0.01, BRIGHTNESS)
        sdr_cap = max(8, int(255 * BRIGHTNESS + 1.5))
        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d   |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                r, g, b = self.pixels[IDX_FLAT[row_off + col]]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                elif HDR_MODE and (r > sdr_cap or g > sdr_cap or b > sdr_cap):
                    peak_s = max(1.0, 255.0 / max(1, max(r, g, b)))
                    cr = min(255, int(r * peak_s))
                    cg = min(255, int(g * peak_s))
                    cb = min(255, int(b * peak_s))
                    glyph = "@@" if max(r, g, b) >= 160 else "**"
                    row_str.append("\033[1;38;2;%d;%d;%dm%s\033[0m" % (cr, cg, cb, glyph))
                else:
                    cr = min(255, int(r * inv_b))
                    cg = min(255, int(g * inv_b))
                    cb = min(255, int(b * inv_b))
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
    else:
        return int(time.time() * 1000.0)


def ticks_diff(t1, t0):
    """Compute difference between millisecond timestamps."""
    if IS_MICROPYTHON:
        return time.ticks_diff(t1, t0)
    else:
        return t1 - t0


def lerp_color(c1, c2, t):
    """Linearly interpolate between two RGB tuples by factor t (0.0 to 1.0)."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _scale_rgb(c, s):
    return (int(c[0] * s + 0.5), int(c[1] * s + 0.5), int(c[2] * s + 0.5))


def _build_luts():
    """Precompute scaled RGB lookup tables (32 steps each) for fast rendering."""
    N = 32
    luts = {}
    for btype in ("normal", "low_oxygen"):
        ign, emb, flm, sco = [], [], [], []
        for i in range(N):
            t = i / (N - 1)
            # Ignition LUT
            if btype == "low_oxygen":
                if t > 0.65:
                    c = lerp_color((255, 75, 0), (255, 160, 20), (t - 0.65) / 0.35)
                elif t > 0.30:
                    c = lerp_color((180, 15, 0), (255, 75, 0), (t - 0.30) / 0.35)
                else:
                    c = lerp_color((60, 2, 0), (180, 15, 0), t / 0.30)
            else:
                if t > 0.65:
                    c = lerp_color((255, 195, 20), (255, 255, 220), (t - 0.65) / 0.35)
                elif t > 0.30:
                    c = lerp_color((255, 65, 0), (255, 195, 20), (t - 0.30) / 0.35)
                else:
                    c = lerp_color((70, 5, 0), (255, 65, 0), t / 0.30)
            ign.append(_scale_rgb(c, BRIGHTNESS * t))

            # Ember rim LUT (u in 0..1)
            if btype == "low_oxygen":
                if t < 0.40:
                    c = lerp_color((25, 1, 0), (120, 6, 0), t / 0.40)
                    s = BRIGHTNESS * t * 0.85
                elif t < 0.80:
                    c = lerp_color((120, 6, 0), (210, 20, 0), (t - 0.40) / 0.40)
                    s = BRIGHTNESS * t
                else:
                    c = lerp_color((210, 20, 0), (255, 65, 0), (t - 0.80) / 0.20)
                    s = BRIGHTNESS
            else:
                if t < 0.35:
                    c = lerp_color((30, 2, 0), (130, 10, 0), t / 0.35)
                    s = BRIGHTNESS * t * 0.80
                elif t < 0.75:
                    c = lerp_color((130, 10, 0), (240, 40, 0), (t - 0.35) / 0.40)
                    s = BRIGHTNESS * t * 0.95
                else:
                    c = lerp_color((240, 40, 0), (255, 125, 0), (t - 0.75) / 0.25)
                    s = BRIGHTNESS
            emb.append(_scale_rgb(c, s))

            # Active flame front LUT (v in 0..1)
            if btype == "low_oxygen":
                if t < 0.30:
                    c = lerp_color((255, 140, 10), (255, 75, 0), t / 0.30)
                elif t < 0.75:
                    c = lerp_color((255, 75, 0), (200, 20, 0), (t - 0.30) / 0.45)
                else:
                    c = lerp_color((200, 20, 0), (140, 10, 0), (t - 0.75) / 0.25)
            else:
                if t < 0.22:
                    c = lerp_color((255, 245, 120), (255, 185, 10), t / 0.22)
                elif t < 0.68:
                    c = lerp_color((255, 185, 10), (255, 60, 0), (t - 0.22) / 0.46)
                else:
                    c = lerp_color((255, 60, 0), (180, 18, 0), (t - 0.68) / 0.32)
            flm.append(_scale_rgb(c, BRIGHTNESS))

            # Scorch halo LUT (w in 0..1)
            falloff = (1.0 - t) * (1.0 - t)
            if btype == "low_oxygen":
                c = lerp_color((100, 12, 0), (30, 2, 0), t)
            else:
                c = lerp_color((120, 22, 0), (35, 3, 0), t)
            sco.append(_scale_rgb(c, BRIGHTNESS * falloff * 0.55))

        luts[btype] = (tuple(ign), tuple(emb), tuple(flm), tuple(sco))
    return luts


COLOR_LUTS = _build_luts()


def clear_strip():
    """Turn off all matrix LEDs (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


# =============================================================================
# Burning Hole Entity (Single Hole Simulation)
# =============================================================================
class BurningHole:
    """
    Simulates an individual hole on a sheet of paper.
    Supports both:
      - 'normal': brisk expansion, vibrant golden yellow & bright flame orange
      - 'low_oxygen': slower expansion, deep ruby-red / crimson, thick smoldering ember rim
    """
    def __init__(self, cx, cy, burn_type="normal", delay_start=0.0):
        self.cx = float(cx)
        self.cy = float(cy)
        self.burn_type = burn_type
        self.delay_start = float(delay_start)
        self.started = False
        self.finished = False
        self.age = 0.0
        self.sparks = []

        # Physics tuning scaled proportionally to active panel size
        if self.burn_type == "low_oxygen":
            self.ignite_duration = random.uniform(0.95, 1.35)
            self.burn_speed = random.uniform(6.8, 9.5) * SIZE_SCALE
            self.w_inner = 1.90 * SIZE_SCALE
            self.w_flame = 1.40 * SIZE_SCALE
            self.w_scorch = 1.10 * SIZE_SCALE
        else:
            self.ignite_duration = random.uniform(0.75, 1.05)
            self.burn_speed = random.uniform(11.5, 15.0) * SIZE_SCALE
            self.w_inner = 1.65 * SIZE_SCALE
            self.w_flame = 1.50 * SIZE_SCALE
            self.w_scorch = 1.00 * SIZE_SCALE

        # Organic paper grain harmonics: unique jagged contour per hole
        self.harmonics = [
            (2, random.uniform(0.12, 0.18), random.uniform(0, 2 * math.pi)),
            (3, random.uniform(0.08, 0.14), random.uniform(0, 2 * math.pi)),
            (5, random.uniform(0.05, 0.10), random.uniform(0, 2 * math.pi)),
            (7, random.uniform(0.03, 0.07), random.uniform(0, 2 * math.pi)),
            (9, random.uniform(0.02, 0.05), random.uniform(0, 2 * math.pi)),
        ]

        # Precompute flat per-pixel geometry for fast MicroPython rendering
        dists = []
        jags = []
        sin5s = []
        cos5s = []
        max_dist = 0.0
        self._max_jag = 1.0 + sum(amp for _, amp, _ in self.harmonics)
        for y in range(NUM_ROWS):
            dy = y - self.cy
            for x in range(NUM_COLS):
                dx = x - self.cx
                dist = math.sqrt(dx * dx + dy * dy)
                angle = math.atan2(dy, dx)
                jag = 1.0
                for freq, amp, phase in self.harmonics:
                    jag += amp * math.cos(freq * angle + phase)
                ang5 = 5.0 * angle
                dists.append(dist)
                jags.append(jag)
                sin5s.append(math.sin(ang5))
                cos5s.append(math.cos(ang5))
                if dist > max_dist:
                    max_dist = dist

        self.dists = dists
        self.jags = jags
        self.sin5s = sin5s
        self.cos5s = cos5s
        self.luts = COLOR_LUTS[self.burn_type]
        self.max_reach = max_dist + 5.0 * SIZE_SCALE
        self.radius = 0.0

    def update(self, dt):
        """Advance combustion physics by dt seconds."""
        if self.delay_start > 0:
            self.delay_start -= dt
            return

        self.started = True
        self.age += dt

        if self.age < self.ignite_duration:
            frac = self.age / self.ignite_duration
            self.radius = (0.25 + 0.55 * frac) * SIZE_SCALE
        else:
            expand_time = self.age - self.ignite_duration
            self.radius = 0.80 * SIZE_SCALE + expand_time * self.burn_speed

            if self.radius > self.max_reach:
                self.finished = True

            # Airborne sparks / embers
            spark_chance = 0.22 if self.burn_type == "low_oxygen" else 0.30
            max_s = 5 if self.burn_type == "low_oxygen" else MAX_SPARKS_PER_HOLE
            if ENABLE_SPARKS and len(self.sparks) < max_s and random.random() < spark_chance:
                rand_ang = random.uniform(0, 2 * math.pi)
                jag = 1.0
                for freq, amp, phase in self.harmonics:
                    jag += amp * math.cos(freq * rand_ang + phase)
                r_edge = self.radius * jag
                sx = self.cx + math.cos(rand_ang) * r_edge
                sy = self.cy + math.sin(rand_ang) * r_edge
                if 0 <= sx < NUM_COLS and 0 <= sy < NUM_ROWS:
                    vx = math.cos(rand_ang) * random.uniform(0.4, 1.4)
                    vy = math.sin(rand_ang) * random.uniform(0.4, 1.4) + random.uniform(0.3, 0.9)
                    self.sparks.append([sx, sy, vx, vy, 255.0])

        # Update flying sparks
        if self.sparks:
            alive_sparks = []
            for sp in self.sparks:
                sp[0] += sp[2] * dt
                sp[1] += sp[3] * dt
                decay_rate = 240.0 if self.burn_type == "low_oxygen" else 300.0
                sp[4] -= decay_rate * dt
                if 0 <= sp[0] < NUM_COLS and 0 <= sp[1] < NUM_ROWS and sp[4] > 20.0:
                    alive_sparks.append(sp)
            self.sparks = alive_sparks


# =============================================================================
# Multi-Hole Paper Sheet Manager (Organic Merging Simulation)
# =============================================================================
class PaperSheet:
    """Manages one or more burning holes on the active panel."""
    def __init__(self, mode="normal"):
        self.mode = mode
        self.holes = []
        self.void_mask = bytearray(NUM_PIXELS)
        self.prev_lit = bytearray(NUM_PIXELS)
        self._spawn_holes()

    def _spawn_holes(self):
        mid_x = (NUM_COLS - 1) * 0.5
        mid_y = (NUM_ROWS - 1) * 0.5

        if self.mode == "normal":
            cx = random.uniform(NUM_COLS * 0.25, NUM_COLS * 0.75) if RANDOMIZE_ORIGIN else mid_x
            cy = random.uniform(NUM_ROWS * 0.25, NUM_ROWS * 0.75) if RANDOMIZE_ORIGIN else mid_y
            self.holes.append(BurningHole(cx, cy, burn_type="normal", delay_start=0.0))

        elif self.mode == "low_oxygen":
            cx = random.uniform(NUM_COLS * 0.20, NUM_COLS * 0.80) if RANDOMIZE_ORIGIN else mid_x
            cy = random.uniform(NUM_ROWS * 0.20, NUM_ROWS * 0.80) if RANDOMIZE_ORIGIN else mid_y
            self.holes.append(BurningHole(cx, cy, burn_type="low_oxygen", delay_start=0.0))

        elif self.mode == "multi_merge":
            use_three_holes = (random.random() < 0.35)

            if use_three_holes:
                self.holes.append(BurningHole(cx=NUM_COLS * 0.22, cy=NUM_ROWS * 0.25, burn_type="low_oxygen", delay_start=0.0))
                self.holes.append(BurningHole(cx=NUM_COLS * 0.78, cy=NUM_ROWS * 0.30, burn_type="low_oxygen", delay_start=random.uniform(0.3, 0.6)))
                self.holes.append(BurningHole(cx=NUM_COLS * 0.50, cy=NUM_ROWS * 0.75, burn_type="low_oxygen", delay_start=random.uniform(0.6, 1.0)))
            else:
                if random.random() < 0.50:
                    c1 = (random.uniform(NUM_COLS * 0.18, NUM_COLS * 0.38), random.uniform(NUM_ROWS * 0.20, NUM_ROWS * 0.40))
                    c2 = (random.uniform(NUM_COLS * 0.62, NUM_COLS * 0.82), random.uniform(NUM_ROWS * 0.60, NUM_ROWS * 0.80))
                else:
                    c1 = (random.uniform(NUM_COLS * 0.18, NUM_COLS * 0.38), random.uniform(NUM_ROWS * 0.60, NUM_ROWS * 0.80))
                    c2 = (random.uniform(NUM_COLS * 0.62, NUM_COLS * 0.82), random.uniform(NUM_ROWS * 0.20, NUM_ROWS * 0.40))

                stagger = random.uniform(0.40, 0.85)
                btype1 = "low_oxygen"
                btype2 = "low_oxygen" if random.random() < 0.70 else "normal"

                self.holes.append(BurningHole(cx=c1[0], cy=c1[1], burn_type=btype1, delay_start=0.0))
                self.holes.append(BurningHole(cx=c2[0], cy=c2[1], burn_type=btype2, delay_start=stagger))

    def update(self, dt):
        """Update physics of all active holes."""
        for h in self.holes:
            h.update(dt)

    @property
    def is_finished(self):
        """Returns True when all holes have burned off the display."""
        return all(h.finished for h in self.holes)

    def render(self):
        """
        Renders the paper sheet with organic topological hole merging using
        flat geometry arrays, precomputed color LUTs, and void/lit caching.
        """
        hole_data = []
        for h in self.holes:
            if not h.started:
                continue
            igniting = h.age < h.ignite_duration
            if igniting:
                ignite_frac = h.age / h.ignite_duration
                dot_sigma = 0.45 + 0.35 * ignite_frac
                inv_2sig2 = -0.5 / (dot_sigma * dot_sigma)
                ignite_scale = 0.35 + 0.65 * ignite_frac
                max_active_r = dot_sigma * 2.6
                cos_t = 1.0
                sin_t = 0.0
            else:
                t5 = 5.0 * h.age
                cos_t = math.cos(t5)
                sin_t = math.sin(t5)
                inv_2sig2 = 0.0
                ignite_scale = 0.0
                max_active_r = h.radius * h._max_jag + h.w_flame + h.w_scorch + 0.3
            hole_data.append((
                h.dists, h.jags, h.sin5s, h.cos5s, h.luts,
                h.radius, h.w_inner, h.w_flame, h.w_scorch,
                h.burn_type == "low_oxygen",
                igniting, inv_2sig2, ignite_scale, cos_t, sin_t, max_active_r,
                31.0 / h.w_inner, 31.0 / h.w_flame, 31.0 / h.w_scorch,
                h.w_flame + h.w_scorch,
            ))

        void_mask = self.void_mask
        prev_lit = self.prev_lit
        idx_flat = IDX_FLAT
        pixels = np
        exp = math.exp
        hdr_on = HDR_MODE
        rim_band = 0.48 * SIZE_SCALE
        rim_hot_spots = [] if hdr_on else None
        hdr_writes = [] if hdr_on else None
        base_sum = 0

        for p in range(NUM_PIXELS):
            if void_mask[p]:
                if prev_lit[p]:
                    pixels[idx_flat[p]] = (0, 0, 0)
                    prev_lit[p] = 0
                continue

            is_void = False
            acc_r = 0
            acc_g = 0
            acc_b = 0
            on_rim = False
            rim_low_o2 = False
            ign_peak = 0.0
            ign_low_o2 = False

            for hd in hole_data:
                (dists, jags, sin5s, cos5s, luts,
                 radius, w_inner, w_flame, w_scorch,
                 is_low_o2,
                 igniting, inv_2sig2, ignite_scale, cos_t, sin_t, max_active_r,
                 inv_inner, inv_flame, inv_scorch, w_outer) = hd

                dist = dists[p]
                if dist > max_active_r:
                    continue

                if igniting:
                    intensity = exp(dist * dist * inv_2sig2)
                    if intensity < 0.05:
                        continue
                    eff_i = intensity * ignite_scale
                    if eff_i > 1.0:
                        eff_i = 1.0
                    c = luts[0][int(eff_i * 31.0)]
                    acc_r += c[0]
                    acc_g += c[1]
                    acc_b += c[2]
                    if hdr_on and eff_i > ign_peak:
                        ign_peak = eff_i
                        ign_low_o2 = is_low_o2
                else:
                    r_edge = radius * jags[p] + 0.16 * (sin5s[p] * cos_t - cos5s[p] * sin_t)
                    delta = dist - r_edge
                    if delta < -w_inner:
                        is_void = True
                        if delta < -w_inner - 0.20:
                            void_mask[p] = 1
                        break
                    elif delta < 0.0:
                        if hdr_on and -delta <= rim_band:
                            on_rim = True
                            rim_low_o2 = is_low_o2
                        li = int((delta + w_inner) * inv_inner)
                        if li < 0:
                            li = 0
                        elif li > 31:
                            li = 31
                        c = luts[1][li]
                        acc_r += c[0]
                        acc_g += c[1]
                        acc_b += c[2]
                    elif delta <= w_flame:
                        if hdr_on and delta <= rim_band:
                            on_rim = True
                            rim_low_o2 = is_low_o2
                        li = int(delta * inv_flame)
                        if li > 31:
                            li = 31
                        c = luts[2][li]
                        acc_r += c[0]
                        acc_g += c[1]
                        acc_b += c[2]
                    elif delta <= w_outer:
                        li = int((delta - w_flame) * inv_scorch)
                        if li > 31:
                            li = 31
                        c = luts[3][li]
                        acc_r += c[0]
                        acc_g += c[1]
                        acc_b += c[2]

            if is_void:
                if prev_lit[p]:
                    pixels[idx_flat[p]] = (0, 0, 0)
                    prev_lit[p] = 0
            elif acc_r > 0 or acc_g > 0 or acc_b > 0:
                rr = 255 if acc_r > 255 else acc_r
                gg = 255 if acc_g > 255 else acc_g
                bb = 255 if acc_b > 255 else acc_b
                pixels[idx_flat[p]] = (rr, gg, bb)
                prev_lit[p] = 1
                if hdr_on:
                    base_sum += rr + gg + bb
                    if on_rim:
                        rim_hot_spots.append((p, rim_low_o2))
                    elif ign_peak > 0.72:
                        # Warm white-gold glint at the hot ignition core
                        g_s = ((ign_peak - 0.72) / 0.28) * HDR_PEAK_BRIGHTNESS * 0.78
                        if ign_low_o2:
                            hdr_writes.append((p, int(255 * g_s), int(145 * g_s), int(35 * g_s)))
                        else:
                            hdr_writes.append((p, int(255 * g_s), int(235 * g_s), int(105 * g_s)))
            elif prev_lit[p]:
                pixels[idx_flat[p]] = (0, 0, 0)
                prev_lit[p] = 0

        # HDR warm yellow-gold edge flares with incandescent white-gold hottest cores
        if hdr_on and rim_hot_spots:
            n_rim = len(rim_hot_spots)
            rim_set = set(item[0] for item in rim_hot_spots)
            max_embers = max(4, int(round(10 * SIZE_SCALE)))
            ember_count = min(max_embers, max(2, n_rim // 6))
            pk = HDR_PEAK_BRIGHTNESS
            cols = NUM_COLS
            rows = NUM_ROWS
            for _ in range(ember_count):
                ep, e_low = rim_hot_spots[random.randint(0, n_rim - 1)]
                flick = random.uniform(0.75, 1.0) * pk
                if e_low:
                    if random.random() < 0.45:
                        er, eg, eb = int(255 * flick), int(200 * flick), int(68 * flick)
                    else:
                        er, eg, eb = int(255 * flick), int(145 * flick), int(14 * flick)
                else:
                    if random.random() < 0.50:
                        er, eg, eb = int(255 * flick), int(240 * flick), int(125 * flick)
                    else:
                        er, eg, eb = int(255 * flick), int(205 * flick), int(24 * flick)
                hdr_writes.append((ep, er, eg, eb))

                # Subtle 1-pixel rim-hugging yellow-gold shoulder (~65% chance)
                if random.random() < 0.65:
                    ex = ep % cols
                    ey = ep // cols
                    adj = []
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                        nx = ex + dx
                        ny = ey + dy
                        if 0 <= nx < cols and 0 <= ny < rows:
                            np_i = ny * cols + nx
                            if np_i in rim_set:
                                adj.append(np_i)
                    if adj:
                        sp_n = adj[random.randint(0, len(adj) - 1)]
                        s2 = flick * random.uniform(0.38, 0.52)
                        if e_low:
                            hdr_writes.append((sp_n, int(255 * s2), int(120 * s2), int(10 * s2)))
                        else:
                            hdr_writes.append((sp_n, int(255 * s2), int(190 * s2), int(22 * s2)))

        # Overlay floating sparks from all holes
        if ENABLE_SPARKS:
            for h in self.holes:
                for sp in h.sparks:
                    sx = int(round(sp[0]))
                    sy = int(round(sp[1]))
                    if 0 <= sx < NUM_COLS and 0 <= sy < NUM_ROWS:
                        s_heat = sp[4] / 255.0
                        p = sy * NUM_COLS + sx
                        if hdr_on:
                            # HDR drifting sparks launch white-gold and cool through yellow-amber
                            sp_b = BRIGHTNESS + (HDR_PEAK_BRIGHTNESS - BRIGHTNESS) * (s_heat ** 1.65)
                            if h.burn_type == "low_oxygen":
                                sr = int(255 * sp_b)
                                sg = int((70 + 135 * s_heat * s_heat) * sp_b)
                                sb = int((6 + 60 * s_heat * s_heat) * sp_b)
                            else:
                                sr = int(255 * sp_b)
                                sg = int((155 + 90 * s_heat) * sp_b)
                                sb = int((14 + 105 * s_heat * s_heat) * sp_b)
                            hdr_writes.append((p, sr, sg, sb))
                        else:
                            if h.burn_type == "low_oxygen":
                                spark_rgb = lerp_color((210, 20, 0), (255, 110, 10), s_heat)
                            else:
                                spark_rgb = lerp_color((255, 50, 0), (255, 235, 130), s_heat)
                            s_scale = BRIGHTNESS * random.uniform(0.9, 1.3)
                            s_idx = idx_flat[p]
                            old_r, old_g, old_b = pixels[s_idx]
                            pixels[s_idx] = (
                                min(255, old_r + int(spark_rgb[0] * s_scale + 0.5)),
                                min(255, old_g + int(spark_rgb[1] * s_scale + 0.5)),
                                min(255, old_b + int(spark_rgb[2] * s_scale + 0.5)),
                            )
                            prev_lit[p] = 1

        # Commit HDR edge sparkles & sparks with per-frame Molex +5V Automatic Current Limiting
        if hdr_on and hdr_writes:
            hdr_sum = 0
            for _, r, g, b in hdr_writes:
                hdr_sum += r + g + b
            budget = MAX_CHANNEL_SUM - base_sum
            if budget < 100:
                budget = 100
            if hdr_sum > budget and hdr_sum > 0:
                scale = budget / float(hdr_sum)
                for p, r, g, b in hdr_writes:
                    pixels[idx_flat[p]] = (
                        min(255, int(r * scale)),
                        min(255, int(g * scale)),
                        min(255, int(b * scale)),
                    )
                    prev_lit[p] = 1
            else:
                for p, r, g, b in hdr_writes:
                    pixels[idx_flat[p]] = (
                        255 if r > 255 else r,
                        255 if g > 255 else g,
                        255 if b > 255 else b,
                    )
                    prev_lit[p] = 1


# =============================================================================
# Main Animation Loop
# =============================================================================
def main():
    print(
        "Starting Burning Paper (%s: %dx%d visible, %d LEDs, %s) on GP%d | HDR=%s | max=%dmA"
        % (
            CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"],
            PIN_NUM, "ON" if HDR_MODE else "OFF", MAX_CURRENT_MA,
        )
    )
    print("Mode: %s" % ("MicroPython Hardware" if IS_MICROPYTHON else "Desktop ANSI Terminal"))
    print("Press Ctrl+C to stop.")

    cycle_modes = ["normal", "low_oxygen", "multi_merge"]
    cycle_idx = random.randint(0, len(cycle_modes) - 1)
    sheet_num = 0

    clear_strip()

    try:
        while True:
            sheet_num += 1

            if BURN_MODE == "cycle":
                mode = cycle_modes[cycle_idx % len(cycle_modes)]
                cycle_idx += 1
            elif BURN_MODE == "random":
                mode = random.choice(cycle_modes)
            else:
                mode = BURN_MODE

            mode_descriptions = {
                "normal": "Bright Golden Fire (High Oxygen)",
                "low_oxygen": "Slow Red-Heavy Smolder (Low Oxygen)",
                "multi_merge": "Multi-Burn Intersecting Merge (Low Oxygen)",
            }
            status_desc = mode_descriptions.get(mode, mode)
            if not IS_MICROPYTHON and hasattr(np, "set_status"):
                np.set_status("Sheet #%d - %s" % (sheet_num, status_desc))

            sheet = PaperSheet(mode=mode)
            last_ticks = ticks_ms()
            fps_ticks = last_ticks
            fps_frames = 0
            acc_render_ms = 0
            acc_write_ms = 0

            while not sheet.is_finished:
                frame_start = ticks_ms()
                dt_ms = ticks_diff(frame_start, last_ticks)
                if dt_ms <= 0:
                    dt_ms = FRAME_DELAY_MS
                elif dt_ms > 250:
                    dt_ms = 250
                last_ticks = frame_start
                dt = dt_ms / 1000.0

                sheet.update(dt)
                t0 = ticks_ms()
                sheet.render()
                t1 = ticks_ms()
                np.write()
                t2 = ticks_ms()

                acc_render_ms += ticks_diff(t1, t0)
                acc_write_ms += ticks_diff(t2, t1)
                fps_frames += 1

                fps_elapsed = ticks_diff(t2, fps_ticks)
                if fps_elapsed >= 1000:
                    fps = fps_frames * 1000.0 / fps_elapsed
                    avg_r = acc_render_ms / fps_frames
                    avg_w = acc_write_ms / fps_frames
                    msg = "FPS: %.1f | render: %.1fms | write: %.1fms" % (fps, avg_r, avg_w)
                    # if IS_MICROPYTHON:
                    #     print(msg)
                    # elif hasattr(np, "set_status"):
                    #     np.set_status("Sheet #%d - %s | %s" % (sheet_num, status_desc, msg))
                    fps_ticks = t2
                    fps_frames = 0
                    acc_render_ms = 0
                    acc_write_ms = 0

                elapsed_ms = ticks_diff(ticks_ms(), frame_start)
                wait_ms = FRAME_DELAY_MS - elapsed_ms
                if wait_ms > 0:
                    sleep_ms(wait_ms)

            clear_strip()
            if PAUSE_BETWEEN_HOLES_S > 0:
                sleep_ms(int(PAUSE_BETWEEN_HOLES_S * 1000.0))

    except KeyboardInterrupt:
        print("\nStopping burning paper simulation.")
        clear_strip()


if __name__ == "__main__":
    main()
