"""
lumitron_font.py -- Bitmap digit fonts shared by the clock scene and the clock overlay.

Glyph rows run top to bottom; '#' = lit. Fonts:
  FONT_3x5   tiny overlay clock (HH:MM fits 17 columns)
  FONT_4x5   small overlay clock / 11x16 clock (proportional '1', width 3)
  FONT_7x10  large clock on 21-column panels (proportional '1', width 5)
(4x5 and 7x10 are copied unchanged from demo_time.py.)

compile_font() turns a font into {ch: (width, ((dx, dy), ...))} for sparse drawing.
draw_text() draws into a row-major RGB framebuffer (ctx.fb layout, y = 0 at the bottom).
"""

FONT_3x5 = {
    '0': ("###", "#.#", "#.#", "#.#", "###"),
    '1': (".#.", "##.", ".#.", ".#.", "###"),
    '2': ("###", "..#", "###", "#..", "###"),
    '3': ("###", "..#", ".##", "..#", "###"),
    '4': ("#.#", "#.#", "###", "..#", "..#"),
    '5': ("###", "#..", "###", "..#", "###"),
    '6': ("###", "#..", "###", "#.#", "###"),
    '7': ("###", "..#", "..#", ".#.", ".#."),
    '8': ("###", "#.#", "###", "#.#", "###"),
    '9': ("###", "#.#", "###", "..#", "###"),
    ':': (".", "#", ".", "#", "."),
    '-': ("...", "...", "###", "...", "..."),
    ' ': ("...", "...", "...", "...", "..."),
}

FONT_4x5 = {
    '0': (".##.", "#..#", "#..#", "#..#", ".##."),
    '1': (".#.", "##.", ".#.", ".#.", "###"),
    '2': ("###.", "...#", ".##.", "#...", "####"),
    '3': ("###.", "...#", ".##.", "...#", "###."),
    '4': ("#..#", "#..#", "####", "...#", "...#"),
    '5': ("####", "#...", "###.", "...#", "###."),
    '6': (".##.", "#...", "####", "#..#", ".##."),
    '7': ("####", "...#", "..#.", ".#..", ".#.."),
    '8': (".##.", "#..#", ".##.", "#..#", ".##."),
    '9': (".##.", "#..#", "####", "...#", ".##."),
    ':': (".", "#", ".", "#", "."),
    '-': ("....", "....", "####", "....", "...."),
    ' ': ("....", "....", "....", "....", "...."),
}

FONT_7x10 = {
    '0': (".#####.", "#######", "##...##", "##...##", "##...##",
          "##...##", "##...##", "##...##", "#######", ".#####."),
    '1': ("..##.", ".###.", "####.", "..##.", "..##.",
          "..##.", "..##.", "..##.", "#####", "#####"),
    '2': (".#####.", "#######", "##...##", ".....##", "..####.",
          ".####..", "##.....", "##.....", "#######", "#######"),
    '3': (".#####.", "#######", ".....##", ".....##", "..####.",
          "..####.", ".....##", ".....##", "#######", ".#####."),
    '4': ("##...##", "##...##", "##...##", "##...##", "#######",
          "#######", ".....##", ".....##", ".....##", ".....##"),
    '5': ("#######", "#######", "##.....", "##.....", "######.",
          ".######", ".....##", ".....##", "#######", ".#####."),
    '6': (".#####.", "#######", "##.....", "##.....", "######.",
          "#######", "##...##", "##...##", "#######", ".#####."),
    '7': ("#######", "#######", ".....##", "....##.", "...##..",
          "...##..", "..##...", "..##...", "..##...", "..##..."),
    '8': (".#####.", "#######", "##...##", "##...##", ".#####.",
          ".#####.", "##...##", "##...##", "#######", ".#####."),
    '9': (".#####.", "#######", "##...##", "##...##", "#######",
          ".######", ".....##", ".....##", "#######", ".#####."),
    ':': ("..", "..", "##", "##", "..",
          "..", "##", "##", "..", ".."),
    '-': (".......", ".......", ".......", ".......", "#######",
          "#######", ".......", ".......", ".......", "......."),
    ' ': (".......", ".......", ".......", ".......", ".......",
          ".......", ".......", ".......", ".......", "......."),
}

FONTS = {"3x5": FONT_3x5, "4x5": FONT_4x5, "7x10": FONT_7x10}

_compiled = {}


def compile_font(font):
    """{ch: (width, ((dx, dy_from_top), ...))} -- cached per font object."""
    key = id(font)
    c = _compiled.get(key)
    if c is None:
        c = {}
        for ch, rows in font.items():
            pts = []
            for r, row in enumerate(rows):
                for x, px in enumerate(row):
                    if px == '#':
                        pts.append((x, r))
            c[ch] = (len(rows[0]), tuple(pts))
        _compiled[key] = c
    return c


def font_height(font):
    return len(font['0'])


def text_width(font, text, gap=1):
    c = compile_font(font)
    w = 0
    for i, ch in enumerate(text):
        w += c[ch][0] + (gap if i else 0)
    return w


def draw_text(fb, cols, rows, x, y_top, text, rgb, font, gap=1):
    """Draw `text` with its top-left glyph pixel at (x, y_top); y grows upward (y_top is the
    highest row). Pixels outside the panel are clipped. Returns the drawn width."""
    c = compile_font(font)
    r, g, b = rgb
    cx = x
    for i, ch in enumerate(text):
        if i:
            cx += gap
        w, pts = c[ch]
        for dx, dy in pts:
            px = cx + dx
            py = y_top - dy
            if 0 <= px < cols and 0 <= py < rows:
                o = (py * cols + px) * 3
                fb[o] = r
                fb[o + 1] = g
                fb[o + 2] = b
        cx += w
    return cx - x


def text_pixels(font, text, x, y_top, cols, rows, gap=1):
    """Collect row-major pixel indices (py * cols + px) for lit pixels of `text`,
    clipped to 0 <= px < cols and 0 <= py < rows (no scratch framebuffer needed)."""
    c = compile_font(font)
    out = []
    cx = x
    for i, ch in enumerate(text):
        if i:
            cx += gap
        w, pts = c[ch]
        for dx, dy in pts:
            px = cx + dx
            py = y_top - dy
            if 0 <= px < cols and 0 <= py < rows:
                out.append(py * cols + px)
        cx += w
    return out
