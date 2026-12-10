import sys
import time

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
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)

# --- Configuration ---
PIN_NUM = 1          # GP1 (Pad 4 on Waveshare ESP32-S3-Zero)
NUM_LEDS = 1024       # Arbitrary strip length (e.g. 30, 60, 144, 176, 300)
BRIGHTNESS = 0.02    # Safe USB 5V test brightness (0.0 to 1.0)
HOLD_SECONDS = 1.0   # Seconds to hold each solid color

# Curated solid test colors: (name, (R, G, B))
SOLID_COLORS = [
    ("Red",        (255,   0,   0)),
    ("Orange",     (255, 110,   0)),
    ("Yellow",     (255, 220,   0)),
    ("Warm White", (255, 210, 150)),
    ("Cool White", (255, 255, 255)),
]


class MockNeoPixel:
    """Real-time ANSI truecolor terminal simulator for arbitrary-length strips."""

    WRAP_WIDTH = 16

    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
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

    def set_status(self, status):
        self.status_line = status

    def write(self):
        lines = [f"\033[H=== LUMITRON: SOLID COLOR STRIP ({self.num_leds} LEDs) ===\n"]
        if self.status_line:
            lines.append(f"Status: {self.status_line}\n\n")
        else:
            lines.append("\n")

        inv_b = 1.0 / max(0.01, BRIGHTNESS)
        for start in range(0, self.num_leds, self.WRAP_WIDTH):
            end = min(start + self.WRAP_WIDTH, self.num_leds)
            row = [f"{start:4d}..{end - 1:<4d} "]
            for idx in range(start, end):
                r, g, b = self.pixels[idx]
                if r == 0 and g == 0 and b == 0:
                    row.append("··")
                else:
                    cr = min(255, max(0, int(r * inv_b)))
                    cg = min(255, max(0, int(g * inv_b)))
                    cb = min(255, max(0, int(b * inv_b)))
                    row.append(f"\033[38;2;{cr};{cg};{cb}m██\033[0m")
            row.append("\n")
            lines.append("".join(row))

        lines.append("\nPress Ctrl+C to exit.\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    np = MockNeoPixel(None, NUM_LEDS)


def scale_color(rgb, brightness):
    """Scale an (R, G, B) tuple by brightness and clamp to 0..255."""
    return (
        min(255, max(0, int(rgb[0] * brightness + 0.5))),
        min(255, max(0, int(rgb[1] * brightness + 0.5))),
        min(255, max(0, int(rgb[2] * brightness + 0.5))),
    )


def fill_strip(color):
    """Set every LED in the strip to the given (R, G, B) tuple."""
    for i in range(NUM_LEDS):
        np[i] = color
    np.write()


def clear_strip():
    """Turn off all LEDs in the strip."""
    fill_strip((0, 0, 0))


def run_solid_cycle():
    hold_ms = int(HOLD_SECONDS * 1000)
    color_idx = 0

    print(f"Solid color cycle: {NUM_LEDS} LEDs on GP{PIN_NUM}, brightness {BRIGHTNESS * 100:.1f}%, {HOLD_SECONDS:.1f}s/color")
    try:
        while True:
            name, base_rgb = SOLID_COLORS[color_idx]
            scaled_rgb = scale_color(base_rgb, BRIGHTNESS)

            if not IS_MICROPYTHON:
                np.set_status(
                    f"{name} | Base {base_rgb} -> Out {scaled_rgb} "
                    f"({BRIGHTNESS * 100:.1f}%)"
                )
            else:
                print(f"Color: {name} -> {scaled_rgb}")

            fill_strip(scaled_rgb)

            # Wait in small slices so Ctrl+C remains responsive
            start_ms = time.ticks_ms()
            while time.ticks_diff(time.ticks_ms(), start_ms) < hold_ms:
                time.sleep_ms(50)

            color_idx = (color_idx + 1) % len(SOLID_COLORS)
    except KeyboardInterrupt:
        clear_strip()
        print("\nStopped. All LEDs cleared.")


if __name__ == "__main__":
    run_solid_cycle()
