"""
ov_pin.py -- 4-digit pairing PIN overlay rendered in the small clock font (FONT_4x5).

Shown temporarily (60 s) when a phone requests pairing via the panel's local HTTP remote
(lumitron_http.py). Draws over a darkened legibility box through Output.ov_set / Output.ov_dim
so it follows orientation, ACL, and fades. Even if the panel is dimmed to 0, keeps a faint
readable floor so a dimmed panel can still be paired.

  - 21-column panels (cols >= 20): single centered row `1234` in FONT_4x5 (<= 19x5).
  - 11x16 panels (cols < 20):      stacked 2-over-2 (`12` / `34`) in FONT_4x5 (<= 9x11).
"""

import lumitron_font
from lumitron_out import Overlay

PIN_COLOR = (130, 235, 255)
PIN_SCALE = 0.24
MIN_PWM = (5, 11, 14)   # readable floor when panel dim/brightness is 0
BOX_Q8 = 24             # darken scene behind PIN to ~9%


class PinOverlay(Overlay):
    def __init__(self, cfg, pin):
        self.name = "pin"
        self.cols = cfg["cols"]
        self.rows = cfg["rows"]
        self.visible = True
        self.pin = str(pin)
        self._glyphs = []
        self._box = []
        self._build()

    def _build(self):
        cols = self.cols
        rows = self.rows
        font = lumitron_font.FONT_4x5
        fh = lumitron_font.font_height(font)
        pin = self.pin
        glyphs = set()
        boxes = set()

        def add_line(text, y_top):
            w = lumitron_font.text_width(font, text, gap=1)
            x0 = (cols - w) // 2
            for px in lumitron_font.text_pixels(font, text, x0, y_top, cols, rows, gap=1):
                glyphs.add(px)
            for py in range(y_top - fh, y_top + 2):
                if 0 <= py < rows:
                    for px in range(x0 - 1, x0 + w + 1):
                        if 0 <= px < cols:
                            boxes.add(py * cols + px)

        if cols >= 20:
            y_top = (rows + fh) // 2 - 1
            add_line(pin, y_top)
        else:
            top_line = pin[:2]
            bot_line = pin[2:]
            total_h = fh * 2 + 1
            y_top = (rows + total_h) // 2 - 1
            add_line(top_line, y_top)
            add_line(bot_line, y_top - fh - 1)

        self._glyphs = sorted(glyphs)
        self._box = sorted(boxes - glyphs)

    def draw(self, out):
        for p in self._box:
            out.ov_dim(p, BOX_Q8)
        r, g, b = out.ov_rgb(PIN_COLOR, PIN_SCALE)
        if r == 0 and g == 0 and b == 0:
            a = out.acl
            r = max(1, int(MIN_PWM[0] * a + 0.5))
            g = max(1, int(MIN_PWM[1] * a + 0.5))
            b = max(1, int(MIN_PWM[2] * a + 0.5))
        for p in self._glyphs:
            out.ov_set(p, r, g, b)
