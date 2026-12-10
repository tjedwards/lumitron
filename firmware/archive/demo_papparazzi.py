import math
import random
import sys
import time

import devices

try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

if not IS_MICROPYTHON:
    if not hasattr(time, "ticks_ms"):
        time.ticks_ms = lambda: int(time.time() * 1000)
    if not hasattr(time, "ticks_diff"):
        time.ticks_diff = lambda a, b: a - b
    if not hasattr(time, "ticks_us"):
        time.ticks_us = lambda: int(time.time() * 1000000)
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)

# --- Matrix & Hardware Configuration (Loaded via devices.py) ---
CFG = devices.get_device_config()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

AREA_SCALE = NUM_PIXELS / 176.0
IS_HI_RES = (NUM_COLS >= 18 or NUM_ROWS >= 24)
DENSITY_SCALE = 1.0 + (AREA_SCALE - 1.0) * 0.45

# Powered directly from ATX PSU +5V rail via fused Molex (7.5A-8A fuse).
# Verified safe at full 100% strobe brightness (1.0) on 672-693 LED panels:
#   - Quiescent draw (all dark): ~0.42A (693 x 0.6 mA)
#   - Default mode (Preset 2, pinpoint): ~0.54A avg, ~0.90A peak (<=19 px / ~8 equiv full-white LEDs)
#   - Worst-case bloom frenzy (Preset 6, 0.38 bloom): ~0.84A avg, ~2.14A peak (~29 equiv full-white LEDs)
MAX_BRIGHTNESS = 1.0   # Full Xenon strobe punch (safe on Molex 5V rail due to low flash duty)
FRAME_MS = 16          # ~60 FPS refresh rate for ultra-fast strobe timing

# =============================================================================
# Paparazzi Camera Flash Simulation (test_papparazzi.py)
#
# Simulates the chaotic media scrum of press photographers firing camera flashes
# at a celebrity on the red carpet:
#   1. Instant Strobe Attack: Xenon bulbs pop to peak brightness instantly.
#   2. Subtle Decay Fade: Decays over 65-135ms with a power-law falloff, leaving
#      a fleeting optical afterglow on the eye.
#   3. Optical Bloom Splash: Flashes illuminate neighboring pixels simulating
#      lens flare / bounce light (scaled cleanly for 11x16 and 21x31/21x32).
#   4. Realistic Press Behaviors:
#      - Sporadic ambient flashes from scattered photographers
#      - Rapid motor-drive bursts (3-5 consecutive shots at the same spot)
#      - Periodic "Frenzy Surges" when the celebrity turns towards the crowd
# =============================================================================

# --- Flash Timing & Appearance Settings ---
FLASH_DURATION_MIN_MS = 65   # Fastest crisp pop duration
FLASH_DURATION_MAX_MS = 135  # Longer flash duration with subtle trailing afterglow
DECAY_POWER = 2.4            # Exponential decay curve for the subtle fade
ENABLE_BLOOM = True          # True to illuminate neighbor pixels (lens flare)
BLOOM_STRENGTH = 0.10        # Intensity of neighbor splash relative to center flash
ENABLE_BIG_FLASHES = True    # ~12% of flashes are heavy professional studio strobes

# --- Paparazzi Rhythm Settings (scaled to panel area) ---
BURST_CHANCE = 0.28                                  # Probability of a motor-drive burst
MAX_ACTIVE_BURSTS = max(3, int(round(3.0 * DENSITY_SCALE)))
FRENZY_BURSTS = 4 if IS_HI_RES else 2
FRENZY_INTERVAL_S = 6.0                              # Seconds between sudden frenzy surges
FRENZY_DURATION_S = 1.8                              # Duration of a frenzy surge in seconds

# Spatial optical bloom kernels: (dx, dy, relative_weight)
if IS_HI_RES:
    BLOOM_NORMAL = (
        (0, 1, 1.0), (0, -1, 1.0), (1, 0, 1.0), (-1, 0, 1.0),
        (1, 1, 0.55), (-1, 1, 0.55), (1, -1, 0.55), (-1, -1, 0.55),
        (0, 2, 0.30), (0, -2, 0.30), (2, 0, 0.30), (-2, 0, 0.30),
    )
    BLOOM_BIG = (
        (0, 1, 1.75), (0, -1, 1.75), (1, 0, 1.75), (-1, 0, 1.75),
        (1, 1, 1.15), (-1, 1, 1.15), (1, -1, 1.15), (-1, -1, 1.15),
        (0, 2, 0.75), (0, -2, 0.75), (2, 0, 0.75), (-2, 0, 0.75),
        (2, 1, 0.38), (-2, 1, 0.38), (2, -1, 0.38), (-2, -1, 0.38),
        (1, 2, 0.38), (-1, 2, 0.38), (1, -2, 0.38), (-1, -2, 0.38),
        (0, 3, 0.28), (0, -3, 0.28), (3, 0, 0.28), (-3, 0, 0.28),
    )
    BURST_JITTER = (-2, -1, 0, 0, 1, 2)
else:
    BLOOM_NORMAL = (
        (0, 1, 1.0), (0, -1, 1.0), (1, 0, 1.0), (-1, 0, 1.0),
    )
    BLOOM_BIG = (
        (0, 1, 1.6), (0, -1, 1.6), (1, 0, 1.6), (-1, 0, 1.6),
        (1, 1, 0.72), (-1, 1, 0.72), (1, -1, 0.72), (-1, -1, 0.72),
    )
    BURST_JITTER = (-1, 0, 0, 1)

# Subtle natural strobe color variations (Xenon daylight, cool diamond, warm flash)
STROBE_COLORS = (
    (255, 255, 255),  # Pure Xenon White
    (235, 245, 255),  # Ice Cool White
    (255, 250, 240),  # Soft Daylight White
    (255, 242, 225),  # Warm Tungsten Strobe
    (240, 250, 255),  # Diamond Blue-White
)

# --- Tune Mode Presets: Cycles presets or select one via DEFAULT_MODE ---
TUNE_MODE = False            # True to cycle presets every TUNE_PRESET_S seconds; False to run DEFAULT_MODE
TUNE_PRESET_S = 10           # Seconds per preset when TUNE_MODE is True

TUNE_PRESETS = [
    # (label, mode, bloom_on, bloom_str, flash_rate_mul)
    ("Red carpet scrum (ambient + bursts + frenzy)", "red_carpet", True, 0.22, 1.0),
    ("Pure pinpoint pixels (no bloom splash)", "red_carpet", False, 0.0, 1.0),
    ("Continuous motor-drive bursts (rapid click)", "motor_bursts", True, 0.20, 1.2),
    ("Steady scattered press flashes", "steady", True, 0.22, 1.0),
    ("Arrival frenzy (maximum chaos)", "frenzy", True, 0.25, 2.0),
    ("Heavy glass & studio strobes (larger bloom)", "red_carpet", True, 0.38, 0.9),
]

# Active preset when TUNE_MODE = False.
# Select by 1-based preset number (1 to 6) or label substring (e.g. "motor_bursts" or "pinpoint")
DEFAULT_MODE = 2

# --- Mode Indicator Settings (visible in corner during tune mode) ---
SHOW_INDICATOR = True
INDICATOR_CORNER = "top-left"
INDICATOR_BRIGHTNESS = 0.01  # Keep indicator subtle so flashes dominate

# 3x5 font for compact numeric indicator (scaled 2x automatically on 21x31/21x32)
FONT_3x5 = {
    '1': (".#.", "##.", ".#.", ".#.", "###"),
    '2': ("###", "..#", "###", "#..", "###"),
    '3': ("###", "..#", "###", "..#", "###"),
    '4': ("#.#", "#.#", "###", "..#", "..#"),
    '5': ("###", "#..", "###", "..#", "###"),
    '6': ("###", "#..", "###", "#.#", "###"),
}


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

    def set_status(self, status):
        self.status_line = status

    def write(self):
        now = time.time()
        if now - self.last_render_time < 0.015:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: PAPARAZZI FLASH (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.status_line:
            lines.append("Status: %s\033[K\n" % self.status_line)
        else:
            lines.append("\033[K\n")

        col_hdr = " ".join("%1d" % (c % 10) for c in range(NUM_COLS))
        lines.append("Col:  %s\n" % col_hdr)
        lines.append("     +" + "--" * NUM_COLS + "+\n")

        inv_b = 1.0 / max(0.01, MAX_BRIGHTNESS)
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


# Initialize NeoPixel strip or terminal simulator
if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)


def clear_strip():
    """Turn off all LEDs (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


class Flash:
    """Represents a single camera strobe flash with instant attack and subtle decay."""

    def __init__(self, x, y, duration_ms, is_big=False, color=None):
        self.x = x
        self.y = y
        self.duration_ms = duration_ms
        self.age_ms = 0
        self.is_big = is_big
        self.color = color if color else random.choice(STROBE_COLORS)
        self.alive = True

    def update(self, dt_ms):
        self.age_ms += dt_ms
        if self.age_ms >= self.duration_ms:
            self.alive = False

    def get_intensity(self):
        """Instant 1.0 at age 0, followed by an organic power-law decay to 0."""
        progress = self.age_ms / self.duration_ms
        if progress >= 1.0:
            return 0.0
        return (1.0 - progress) ** DECAY_POWER


class BurstPhotographer:
    """Simulates a photographer holding the shutter button for a burst of 3-5 shots."""

    def __init__(self):
        self.x = random.randint(0, NUM_COLS - 1)
        self.y = random.randint(0, NUM_ROWS - 1)
        self.shots_remaining = random.randint(3, 5)
        self.delay_until_next_shot_ms = 0
        self.alive = True
        self.color = random.choice(STROBE_COLORS)

    def update(self, dt_ms, flash_list):
        self.delay_until_next_shot_ms -= dt_ms
        if self.delay_until_next_shot_ms <= 0:
            jx = max(0, min(NUM_COLS - 1, self.x + random.choice(BURST_JITTER)))
            jy = max(0, min(NUM_ROWS - 1, self.y + random.choice(BURST_JITTER)))
            duration = random.randint(FLASH_DURATION_MIN_MS, FLASH_DURATION_MAX_MS)
            flash_list.append(Flash(jx, jy, duration, is_big=False, color=self.color))

            self.shots_remaining -= 1
            if self.shots_remaining <= 0:
                self.alive = False
            else:
                # 8 to 12 FPS motor drive timing (~75-115ms between shots)
                self.delay_until_next_shot_ms = random.randint(75, 115)


# Runtime settings
runtime_cfg = {
    "mode": DEFAULT_MODE,
    "bloom": ENABLE_BLOOM,
    "bloom_str": BLOOM_STRENGTH,
    "rate_mul": 1.0,
}


def apply_preset(mode, bloom_on, bloom_str, rate_mul, label=None):
    runtime_cfg["mode"] = mode
    runtime_cfg["bloom"] = bloom_on
    runtime_cfg["bloom_str"] = bloom_str
    runtime_cfg["rate_mul"] = rate_mul

    name = label if label else ("Mode: %s" % mode)
    if not IS_MICROPYTHON and hasattr(np, "set_status"):
        np.set_status("%s | bloom=%s (%.2f)" % (name, bloom_on, bloom_str))
    else:
        print(">> %s" % name)
        print("   Mode: %s | Lens bloom: %s (%.2f) | Flash rate: %sx" % (mode, bloom_on, bloom_str, rate_mul))


def get_preset(selector):
    """Resolve preset by 1-based index (1..N), 0-based index (0..N-1), or label substring."""
    if isinstance(selector, int):
        if 1 <= selector <= len(TUNE_PRESETS):
            return selector - 1, TUNE_PRESETS[selector - 1]
        elif 0 <= selector < len(TUNE_PRESETS):
            return selector, TUNE_PRESETS[selector]
    elif isinstance(selector, str):
        target = selector.lower()
        for idx, p in enumerate(TUNE_PRESETS):
            if target in p[0].lower() or target in p[1].lower():
                return idx, p
    return 0, TUNE_PRESETS[0]


def main():
    devices.seed_rng()

    print(
        "Starting Paparazzi Flash (%s: %dx%d visible, %d LEDs, %s) on GP%d"
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM)
    )
    print("Master Brightness: %.0f%% | Density scale: %.2fx" % (MAX_BRIGHTNESS * 100.0, DENSITY_SCALE))
    if TUNE_MODE:
        print("TUNE MODE: cycling %d presets, %ds each." % (len(TUNE_PRESETS), TUNE_PRESET_S))
    print("Press Ctrl+C in REPL to stop.")

    clear_strip()

    preset_i = 0
    preset_t = 0.0
    if TUNE_MODE:
        p = TUNE_PRESETS[0]
        apply_preset(p[1], p[2], p[3], p[4], p[0])
    else:
        preset_i, p = get_preset(DEFAULT_MODE)
        apply_preset(p[1], p[2], p[3], p[4], p[0])

    active_flashes = []
    active_bursts = []

    # Pre-allocated flat logical frame buffers (length NUM_PIXELS, zero per-frame alloc)
    frame_r = [0.0] * NUM_PIXELS
    frame_g = [0.0] * NUM_PIXELS
    frame_b = [0.0] * NUM_PIXELS
    touched = bytearray(NUM_PIXELS)
    prev_lit = []

    idx_flat = IDX_FLAT
    pixels = np
    cols = NUM_COLS
    rows = NUM_ROWS
    ind_scale = 2 if IS_HI_RES else 1

    # Timing states
    next_solo_flash_ms = 0
    frenzy_timer_s = 0.0
    is_in_frenzy = False
    frenzy_time_left_s = 0.0

    last = time.ticks_ms()

    try:
        while True:
            now = time.ticks_ms()
            dt_ms = time.ticks_diff(now, last)
            last = now
            if dt_ms <= 0:
                dt_ms = 1
            if dt_ms > 100:
                dt_ms = 100
            dt_s = dt_ms / 1000.0

            # Preset cycling in tune mode
            if TUNE_MODE:
                preset_t += dt_s
                if preset_t >= TUNE_PRESET_S:
                    preset_t = 0.0
                    preset_i = (preset_i + 1) % len(TUNE_PRESETS)
                    p = TUNE_PRESETS[preset_i]
                    apply_preset(p[1], p[2], p[3], p[4], p[0])
                    active_flashes = []
                    active_bursts = []

            mode = runtime_cfg["mode"]
            rate_mul = runtime_cfg["rate_mul"] * DENSITY_SCALE
            bloom_on = runtime_cfg["bloom"]
            bloom_str = runtime_cfg["bloom_str"]

            # 1. Update existing flashes and bursts
            for f in active_flashes:
                f.update(dt_ms)
            active_flashes = [f for f in active_flashes if f.alive]

            for b in active_bursts:
                b.update(dt_ms, active_flashes)
            active_bursts = [b for b in active_bursts if b.alive]

            # 2. Manage frenzy surges (sudden bursts of high-density flashes)
            if mode == "red_carpet":
                frenzy_timer_s += dt_s
                if not is_in_frenzy and frenzy_timer_s >= FRENZY_INTERVAL_S:
                    is_in_frenzy = True
                    frenzy_time_left_s = FRENZY_DURATION_S
                    frenzy_timer_s = 0.0
                    for _ in range(FRENZY_BURSTS):
                        active_bursts.append(BurstPhotographer())

                if is_in_frenzy:
                    frenzy_time_left_s -= dt_s
                    if frenzy_time_left_s <= 0.0:
                        is_in_frenzy = False
            elif mode == "frenzy":
                is_in_frenzy = True
            else:
                is_in_frenzy = False

            # 3. Spawn solo flashes and bursts based on current mode
            next_solo_flash_ms -= dt_ms
            if next_solo_flash_ms <= 0:
                fx = random.randint(0, cols - 1)
                fy = random.randint(0, rows - 1)
                duration = random.randint(FLASH_DURATION_MIN_MS, FLASH_DURATION_MAX_MS)
                is_big = ENABLE_BIG_FLASHES and (random.random() < 0.12)

                active_flashes.append(Flash(fx, fy, duration, is_big=is_big))

                if mode in ("red_carpet", "motor_bursts") and random.random() < BURST_CHANCE:
                    if len(active_bursts) < MAX_ACTIVE_BURSTS:
                        active_bursts.append(BurstPhotographer())

                if is_in_frenzy:
                    base_delay = random.randint(15, 45)
                elif mode == "motor_bursts":
                    base_delay = random.randint(40, 110)
                else:
                    base_delay = random.randint(65, 210)

                next_solo_flash_ms = max(8, int(base_delay / max(0.2, rate_mul)))

            # 4. Accumulate active flashes into sparse logical buffer
            curr_lit = []

            for f in active_flashes:
                iv = f.get_intensity()
                if iv <= 0.0:
                    continue

                c = f.color
                scale = iv * MAX_BRIGHTNESS
                cr = c[0] * scale
                cg = c[1] * scale
                cb = c[2] * scale

                fx = f.x
                fy = f.y
                c_idx = fy * cols + fx
                if not touched[c_idx]:
                    touched[c_idx] = 1
                    curr_lit.append(c_idx)
                frame_r[c_idx] += cr
                frame_g[c_idx] += cg
                frame_b[c_idx] += cb

                if bloom_on and bloom_str > 0.0:
                    sr_base = cr * bloom_str
                    sg_base = cg * bloom_str
                    sb_base = cb * bloom_str
                    kernel = BLOOM_BIG if f.is_big else BLOOM_NORMAL
                    for dx, dy, w in kernel:
                        nx = fx + dx
                        ny = fy + dy
                        if 0 <= nx < cols and 0 <= ny < rows:
                            n_idx = ny * cols + nx
                            if not touched[n_idx]:
                                touched[n_idx] = 1
                                curr_lit.append(n_idx)
                            frame_r[n_idx] += sr_base * w
                            frame_g[n_idx] += sg_base * w
                            frame_b[n_idx] += sb_base * w

            # 5. Subtle corner mode indicator during tune mode (drawn into same buffer)
            if TUNE_MODE and SHOW_INDICATOR:
                glyph = FONT_3x5.get(str(preset_i + 1))
                if glyph:
                    cx = 1 if INDICATOR_CORNER == "top-left" else (cols - 1 - 3 * ind_scale)
                    top_y = rows - 2
                    br = max(1.0, 255.0 * INDICATOR_BRIGHTNESS)
                    br_b = br * 1.1
                    for r_i, row_str in enumerate(glyph):
                        for c_i, ch in enumerate(row_str):
                            if ch == '#':
                                for sy in range(ind_scale):
                                    py = top_y - (r_i * ind_scale + sy)
                                    if 0 <= py < rows:
                                        for sx in range(ind_scale):
                                            px = cx + (c_i * ind_scale + sx)
                                            if 0 <= px < cols:
                                                p_idx = py * cols + px
                                                if not touched[p_idx]:
                                                    touched[p_idx] = 1
                                                    curr_lit.append(p_idx)
                                                frame_r[p_idx] += br
                                                frame_g[p_idx] += br
                                                frame_b[p_idx] += br_b

            # 6. Clear previously lit pixels that went dark this frame
            for p_idx in prev_lit:
                if not touched[p_idx]:
                    pixels[idx_flat[p_idx]] = (0, 0, 0)

            # 7. Quantize active pixels to NeoPixel hardware output and reset accumulators
            for p_idx in curr_lit:
                r_val = int(frame_r[p_idx] + 0.5)
                g_val = int(frame_g[p_idx] + 0.5)
                b_val = int(frame_b[p_idx] + 0.5)
                pixels[idx_flat[p_idx]] = (
                    r_val if r_val < 255 else 255,
                    g_val if g_val < 255 else 255,
                    b_val if b_val < 255 else 255,
                )
                frame_r[p_idx] = 0.0
                frame_g[p_idx] = 0.0
                frame_b[p_idx] = 0.0
                touched[p_idx] = 0

            prev_lit = curr_lit
            pixels.write()

            # Maintain smooth frame timing
            work = time.ticks_diff(time.ticks_ms(), now)
            if work < FRAME_MS:
                time.sleep_ms(FRAME_MS - work)

    except KeyboardInterrupt:
        print("\nStopping paparazzi flash simulation.")
        clear_strip()


if __name__ == "__main__":
    main()
