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
    if not hasattr(time, "ticks_add"):
        time.ticks_add = lambda a, b: a + b
    if not hasattr(time, "ticks_us"):
        time.ticks_us = lambda: int(time.time() * 1000000)
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)

# --- Matrix & Hardware Configuration (Loaded via devices.py) ---
CFG = devices.get_device_config()
devices.seed_rng()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
NUM_PIXELS = NUM_COLS * NUM_ROWS

ROW_SCALE = NUM_ROWS / 16.0
COL_SCALE = NUM_COLS / 11.0

BRIGHTNESS = 0.02                         # Peak brightness (0.0 to 1.0)
FRAME_DELAY_MS = 20                       # ~50 FPS for fluid motion
PULSE_WIDTH = 2.5 * ROW_SCALE             # Vertical width of the glow in pixels
SPEED = 0.16 * ROW_SCALE                  # Pulse movement speed per frame
BOUNCE = True                             # True to bounce up and down; False to loop
COL_PHASE = 0.25 * (ROW_SCALE / COL_SCALE)  # Fluid wave tilt across columns (0.0 for flat beam)


def get_pixel_index(col, row):
    """Fast lookup: col in 0..NUM_COLS-1 (left->right), row in 0..NUM_ROWS-1 (bottom->top)."""
    return IDX_FLAT[row * NUM_COLS + col]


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
        if now - self.last_render_time < 0.020:
            return
        self.last_render_time = now

        lines = [
            "\033[H=== LUMITRON: LED MATRIX DIAGNOSTIC (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        ]
        if self.status_line:
            lines.append("Status: %s\033[K\n" % self.status_line)
        else:
            lines.append("\033[K\n")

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


# Initialize NeoPixel strip or terminal simulator
if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    pin = None
    np = MockNeoPixel(None, NUM_LEDS)


def hsv_to_rgb(h, s, v):
    """Convert HSV (0.0-1.0) to RGB tuple (0-255)."""
    if s == 0.0:
        val = int(v * 255)
        return (val, val, val)
    i = int(h * 6.0)
    f = (h * 6.0) - i
    p = v * (1.0 - s)
    q = v * (1.0 - s * f)
    t = v * (1.0 - s * (1.0 - f))
    i %= 6
    if i == 0:
        r, g, b = v, t, p
    elif i == 1:
        r, g, b = q, v, p
    elif i == 2:
        r, g, b = p, v, t
    elif i == 3:
        r, g, b = p, q, v
    elif i == 4:
        r, g, b = t, p, v
    else:
        r, g, b = v, p, q
    return (int(r * 255), int(g * 255), int(b * 255))


def clear_strip():
    """Turn all LEDs off (including sacrificial LEDs)."""
    for i in range(NUM_LEDS):
        np[i] = (0, 0, 0)
    np.write()


def main():
    print(
        "Starting LED Matrix Pulse (%s: %dx%d visible, %d LEDs, %s) on GP%d..."
        % (CFG["profile"], NUM_COLS, NUM_ROWS, NUM_LEDS, CFG["origin"], PIN_NUM)
    )
    print("Press Ctrl+C in REPL to stop.")

    clear_strip()

    tilt_span = (NUM_COLS - 1) * abs(COL_PHASE)
    # Start just off-screen below row 0 so the bar glides in smoothly from the bottom
    enter_bottom = -PULSE_WIDTH if COL_PHASE >= 0.0 else (-PULSE_WIDTH - tilt_span)
    enter_top = ((NUM_ROWS - 1) + PULSE_WIDTH) if COL_PHASE >= 0.0 else ((NUM_ROWS - 1) + PULSE_WIDTH + tilt_span)
    exit_top = ((NUM_ROWS - 1) + PULSE_WIDTH + tilt_span) if COL_PHASE >= 0.0 else ((NUM_ROWS - 1) + PULSE_WIDTH)
    exit_bottom = (-PULSE_WIDTH - tilt_span) if COL_PHASE >= 0.0 else -PULSE_WIDTH

    pos = enter_bottom
    direction = 1
    hue = random.random()
    inv_pw = 1.0 / PULSE_WIDTH
    idx_flat = IDX_FLAT
    pixels = np
    uniform = random.uniform
    col_positions = [0.0] * NUM_COLS

    try:
        while True:
            frame_start = time.ticks_ms()

            # Advance vertical pulse position; only reverse once all columns + glow are fully off-screen
            pos += SPEED * direction
            if BOUNCE:
                if direction > 0 and pos >= exit_top:
                    direction = -1
                    pos = enter_top
                elif direction < 0 and pos <= exit_bottom:
                    direction = 1
                    pos = enter_bottom
            else:
                if pos >= exit_top:
                    pos = enter_bottom

            # Slowly shift color spectrum
            hue = (hue + 0.003) % 1.0
            r_base, g_base, b_base = hsv_to_rgb(hue, 1.0, 1.0)

            # Global organic flicker variation
            global_flicker = uniform(0.80, 1.20)
            base_scale = BRIGHTNESS * global_flicker

            # Precompute per-column pulse centers
            phase_step = COL_PHASE * direction
            for col in range(NUM_COLS):
                col_positions[col] = pos - (col * phase_step)

            # Render 2D grid via flat index lookup
            for row in range(NUM_ROWS):
                row_off = row * NUM_COLS
                for col in range(NUM_COLS):
                    dist = row - col_positions[col]
                    if dist < 0.0:
                        dist = -dist

                    idx = idx_flat[row_off + col]

                    if dist < PULSE_WIDTH:
                        # Smooth quadratic falloff curve
                        norm_d = dist * inv_pw
                        intensity = 1.0 - norm_d * norm_d

                        # Micro-flicker per pixel for organic shimmer
                        level = base_scale * intensity * uniform(0.88, 1.12)
                        if level > 1.0:
                            level = 1.0

                        pixels[idx] = (
                            int(r_base * level),
                            int(g_base * level),
                            int(b_base * level),
                        )
                    else:
                        pixels[idx] = (0, 0, 0)

            pixels.write()

            elapsed = time.ticks_diff(time.ticks_ms(), frame_start)
            wait_ms = FRAME_DELAY_MS - elapsed
            if wait_ms > 0:
                time.sleep_ms(wait_ms)

    except KeyboardInterrupt:
        print("\nStopping and clearing LEDs.")
        clear_strip()


if __name__ == "__main__":
    main()
