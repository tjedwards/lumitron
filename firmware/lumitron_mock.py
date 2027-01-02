"""
lumitron_mock.py -- Shared desktop NeoPixel simulator (24-bit ANSI terminal).

One mock for every scene, laid out exactly like MicroPython's NeoPixel:
`buf` is a GRB bytearray (3 bytes per LED along the data chain), `ORDER` is
(1, 0, 2, 3), and `write()` renders the visible grid through the panel's index
table. Pixel values in `buf` are linear PWM (after the LED LUT); the display
re-encodes them to sRGB (`255 * (pwm / peak) ** (1/2.2)`) so the terminal
shows roughly what the LEDs look like.

Environment:
  LUMITRON_HEADLESS=1   no terminal output (tests, frame hashing)
"""

import os
import sys
import time

import devices

HEADLESS = os.environ.get("LUMITRON_HEADLESS", "") not in ("", "0")


class MockNeoPixel:
    ORDER = (1, 0, 2, 3)  # GRB, same as WS2812 on MicroPython
    driver = "mock"

    def __init__(self, pin, num_leds, cfg=None, title="LUMITRON", peak=None):
        self.n = num_leds
        self.bpp = 3
        self.buf = bytearray(num_leds * 3)
        self.cfg = cfg or devices.get_device_config()
        self.idx_flat = devices.build_index_table(self.cfg)
        self.title = title
        self.status_line = ""
        self.started = False
        self.last_render = 0.0
        self.min_interval_s = 0.030
        self.writes = 0
        self._disp_lut = None
        self._disp_peak = None
        self.display_peak = peak  # linear PWM level shown as sRGB white (None = 255)

    # --- NeoPixel-compatible API ------------------------------------------------
    def __len__(self):
        return self.n

    def __setitem__(self, index, val):
        o = index * 3
        self.buf[o + 1] = val[0]
        self.buf[o] = val[1]
        self.buf[o + 2] = val[2]

    def __getitem__(self, index):
        o = index * 3
        return (self.buf[o + 1], self.buf[o], self.buf[o + 2])

    def fill(self, val):
        for i in range(self.n):
            self[i] = val

    def set_status(self, status):
        self.status_line = status

    def set_layout(self, landscape=False):
        self.cfg["cols"], self.cfg["rows"] = devices.effective_dims(self.cfg, landscape)
        self.idx_flat = devices.build_index_table(self.cfg, landscape=landscape)

    def write(self):
        self.writes += 1
        if HEADLESS:
            return
        now = time.time()
        if now - self.last_render < self.min_interval_s:
            return
        self.last_render = now
        if not self.started:
            sys.stdout.write("\033[?25l\033[2J\033[H")
            self.started = True

        peak = self.display_peak or 255.0
        if peak != self._disp_peak:
            self._disp_peak = peak
            p = max(1.0, float(peak))
            self._disp_lut = [min(255, int(255.0 * (v / p) ** (1.0 / 2.2) + 0.5)) for v in range(256)]
        dl = self._disp_lut

        cols = self.cfg["cols"]
        rows = self.cfg["rows"]
        idx = self.idx_flat
        buf = self.buf
        lines = [
            "\033[H=== %s (%s: %dx%d) ===\033[K\n" % (self.title, self.cfg["profile"], cols, rows),
            "%s\033[K\n" % self.status_line,
            "       +" + "--" * cols + "+\033[K\n",
        ]
        for row in range(rows - 1, -1, -1):
            out = ["%2d     |" % row]
            off = row * cols
            for col in range(cols):
                o = idx[off + col] * 3
                g, r, b = buf[o], buf[o + 1], buf[o + 2]
                if r == 0 and g == 0 and b == 0:
                    out.append("  ")
                else:
                    out.append("\033[38;2;%d;%d;%dm██" % (dl[r], dl[g], dl[b]))
            out.append("\033[0m|\033[K\n")
            lines.append("".join(out))
        lines.append("       +" + "--" * cols + "+\033[K\n")
        lines.append("Press Ctrl+C to exit.\033[K\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()

    def close(self):
        """Restore the terminal cursor (call once at exit)."""
        if self.started and not HEADLESS:
            sys.stdout.write("\033[0m\033[?25h\n")
            sys.stdout.flush()
