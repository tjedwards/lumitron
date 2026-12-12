"""
ov_orient.py -- Orientation preview overlay (edges T/B/L/R + logical (0,0) corner marker).

Shown during UDP `preview` while adjusting orientation (`invert_x`, `invert_y`).
  - 21-column panels (cols >= 20): letters T / B / L / R centered along the four edges
    over darkened legibility boxes, plus a bright corner marker at logical (0, 0).
  - 11x16 panels (cols < 20): just the corner marker at logical (0, 0).

Draws through Output.ov_set / Output.ov_dim, so it follows Output.idxb, the global brightness
(Output.ov_rgb), fades, dim, and ACL.
"""

from lumitron_out import Overlay

MIN_COLS = 20

# Edge letters (rows top to bottom, '#' = lit)
LETTERS = {
    "T": ("###", ".#.", ".#.", ".#.", ".#."),
    "B": ("###.", "#..#", "###.", "#..#", "###."),
    "L": ("#..", "#..", "#..", "#..", "###"),
    "R": ("###.", "#..#", "###.", "#.#.", "#..#"),
}

LETTER_COLOR = (255, 255, 255)
LETTER_SCALE = 0.20
CORNER_COLOR = (0, 255, 128)
CORNER_ARM_COLOR = (0, 180, 90)
CORNER_SCALE = 0.25
BOX_Q8 = 48  # darken scene behind letters to ~19%


class OrientOverlay(Overlay):
    def __init__(self, cfg):
        self.name = "orientation"
        self.cols = cfg["cols"]
        self.rows = cfg["rows"]
        self.visible = True
        self._letters = []
        self._box = []
        self._corner_origin = 0  # logical (0, 0) -> pixel index 0
        self._corner_arms = []
        self._build()

    def _build(self):
        cols = self.cols
        rows = self.rows
        # Corner marker at logical (0, 0) plus L-arms at (1, 0) and (0, 1)
        self._corner_origin = 0
        arms = []
        if cols > 1:
            arms.append(1)          # (1, 0)
        if rows > 1:
            arms.append(cols)       # (0, 1)
        self._corner_arms = arms

        if cols < MIN_COLS:
            return

        glyphs = set()
        boxes = set()

        def place(ch, x0, y_top):
            pat = LETTERS[ch]
            h = len(pat)
            w = len(pat[0])
            for dy, row in enumerate(pat):
                py = y_top - dy
                if 0 <= py < rows:
                    for dx, c in enumerate(row):
                        px = x0 + dx
                        if 0 <= px < cols and c == "#":
                            glyphs.add(py * cols + px)
            for py in range(y_top - h, y_top + 2):
                if 0 <= py < rows:
                    for px in range(x0 - 1, x0 + w + 1):
                        if 0 <= px < cols:
                            boxes.add(py * cols + px)

        # T at top center, B at bottom center, L at left middle, R at right middle
        place("T", (cols - len(LETTERS["T"][0])) // 2, rows - 2)
        place("B", (cols - len(LETTERS["B"][0])) // 2, len(LETTERS["B"]))
        mid_y = (rows + len(LETTERS["L"])) // 2 - 1
        place("L", 1, mid_y)
        place("R", cols - 1 - len(LETTERS["R"][0]), mid_y)

        corner_set = {self._corner_origin}
        for p in self._corner_arms:
            corner_set.add(p)
        self._letters = sorted(glyphs - corner_set)
        self._box = sorted(boxes - glyphs - corner_set)

    def draw(self, out):
        for p in self._box:
            out.ov_dim(p, BOX_Q8)
        if self._letters:
            lr, lg, lb = out.ov_rgb(LETTER_COLOR, LETTER_SCALE)
            for p in self._letters:
                out.ov_set(p, lr, lg, lb)
        ar, ag, ab = out.ov_rgb(CORNER_ARM_COLOR, CORNER_SCALE)
        for p in self._corner_arms:
            out.ov_set(p, ar, ag, ab)
        cr, cg, cb = out.ov_rgb(CORNER_COLOR, CORNER_SCALE)
        out.ov_set(self._corner_origin, cr, cg, cb)
