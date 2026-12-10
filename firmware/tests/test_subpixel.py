"""
Lumitron -- Sub-pixel Blending Test Pattern (photograph me)
test_subpixel.py: compares BLEND_GAMMA settings for sub-pixel scrolling on the real panel.

Needs lumitron_parallax.py + devices.py on the board; uses the same output path as the
scenes (gamma/black-point LUT -> np.buf), so what you see is what the scenes do.

Layout (fits 21x31 and 21x32):
  4 horizontal BANDS, one per (dark, light) gamma pair in VARIANTS (top band = first), 7 rows each,
  separated by 1-row dark dividers. Column 0 holds the band number as 1..4 green dots.
  Each band has two strips (upper / lower) showing the page's stimulus.
  The first divider row shows the PAGE number as dots from the right: blue dots =
  exposure 0.45 (dim day themes), red dots = exposure 1.0. The REPL prints each page too.

Pages (PAGE_S seconds each; the whole cycle repeats at the other exposure):
  1 STATIC  upper: 1-px dark line on light   lower: same      phases 0/.25/.5/.75 L->R
  2 STATIC  upper: 1-px light line on dark   lower: same      phases 0/.25/.5/.75 L->R
  3 STATIC  upper: 4-px light bar on dark    lower: 4-px dark bar on light, phases 0/.5
  4 STATIC  upper: sunlit orange bar over bright sky
            lower: sunlit orange bar over dark purple terrain (old halo case), phases 0/.5
  5 SCROLL  slow (0.5 px/s): upper dark lines on light, lower light lines on dark
  6 SCROLL  normal (3 px/s): same
A good BLEND_GAMMA keeps every static cell equally strong (no fading dark lines, no fat
glowing light lines) and scrolls without pulsing in brightness or thickness.

Blend model (same as lumitron_parallax): neighbors are mixed in s = (v / 255) ** gamma,
gamma 1.0 = mix sRGB values, 2.2 = mix linear light. Each band is a (dark, light) pair:
features darker than their background use the first gamma, lighter ones the second
(BLEND_GAMMA_DARK / BLEND_GAMMA_LIGHT in lumitron_parallax).
"""

import math

import lumitron_parallax as P
from lumitron_parallax import ROWS, COLS, FB_BYTES

try:
    from array import array
except ImportError:  # pragma: no cover
    from uarray import array

# (gamma for dark-over-light, gamma for light-over-dark) per band, top to bottom.
# Round 1 (single gamma 1.0/1.25/1.5/2.2) settled dark = 1.0; this round tunes light.
VARIANTS = ((1.0, 1.0), (1.0, 1.3), (1.0, 1.6), (1.0, 2.2))
PAGE_S = 12.0
EXPOSURES = (0.45, 1.0)
LIGHT = (220, 180, 150)
DARK_LINE = (34, 26, 44)
DARK = (52, 38, 62)
LIGHT_LINE = (244, 204, 140)
SKY = (248, 226, 178)                 # Valley Glow horizon sky
TERRAIN = (88, 44, 76)                # Valley Glow dark terrain
SUNLIT = (240, 132, 70)               # Valley Glow sunlit butte face
MARKER = (60, 170, 90)
DIVIDER = (8, 8, 8)
PAGE_DOT = ((60, 110, 230), (230, 70, 60))
PAGE_NAMES = ("1-px dark line on light (phases 0/.25/.5/.75)",
              "1-px light line on dark (phases 0/.25/.5/.75)",
              "4-px bars: light on dark / dark on light (phases 0/.5)",
              "sunlit bar over sky (upper) vs over dark terrain (lower), phases 0/.5",
              "slow scroll 0.5 px/s",
              "normal scroll 3 px/s")


def mix(c0, c1, a, variant):
    """Blend background c0 -> feature c1 by coverage a (0..1); gamma picked by polarity
    exactly like lumitron_parallax.blend_edges (feature lighter than background -> light gamma)."""
    if a <= 0.0:
        return c0
    if a >= 1.0:
        return c1
    lum = lambda c: (2 * c[0] + 5 * c[1] + c[2]) >> 3
    gamma = variant[1] if lum(c1) > lum(c0) else variant[0]
    out = []
    for i in range(3):
        s0 = (c0[i] / 255.0) ** gamma
        s1 = (c1[i] / 255.0) ** gamma
        out.append(int(255.0 * (s0 + (s1 - s0) * a) ** (1.0 / gamma) + 0.5))
    return out


def put(fb, x, y, c):
    if 0 <= x < COLS and 0 <= y < ROWS:
        i = (x * ROWS + y) * 3
        fb[i] = c[0]
        fb[i + 1] = c[1]
        fb[i + 2] = c[2]


def fill(fb, x0, x1, y0, y1, c):
    for x in range(x0, x1):
        for y in range(y0, y1):
            put(fb, x, y, c)


def bar(fb, xf, w, y0, y1, bg, fg, gamma, xmin, xmax):
    """w-px wide bar starting at fractional x = xf (box-filter coverage per pixel)."""
    for x in range(int(math.floor(xf)), int(math.floor(xf + w)) + 1):
        if x < xmin or x >= xmax:
            continue
        cov = min(x + 1.0, xf + w) - max(float(x), xf)
        if cov <= 0.0:
            continue
        c = mix(bg, fg, cov, gamma)
        for y in range(y0, y1):
            put(fb, x, y, c)


def layout():
    """Band row ranges (y0, y1) top to bottom, plus divider rows."""
    h = 7
    bands = []
    divs = []
    top = ROWS
    for b in range(len(VARIANTS)):
        y1 = top
        y0 = max(0, y1 - h)
        bands.append((y0, y1))
        top = y0 - 1
        if b < len(VARIANTS) - 1 and top >= 0:
            divs.append(top)
    return bands, divs


def render(fb, page, t, exp_i):
    for i in range(FB_BYTES):
        fb[i] = 0
    bands, divs = layout()
    x0 = 1                                   # column 0 = band markers
    span = COLS - x0
    for yd in divs:
        fill(fb, 0, COLS, yd, yd + 1, DIVIDER)
    if divs:
        for k in range(page + 1):            # page number dots, from the right
            put(fb, COLS - 1 - 2 * k, divs[0], PAGE_DOT[exp_i])
    for b, (y0, y1) in enumerate(bands):
        g = VARIANTS[b]
        mid = y0 + (y1 - y0) // 2
        for k in range(b + 1):
            put(fb, 0, y1 - 1 - k, MARKER)
        up = (mid, y1)
        lo = (y0, mid)
        if page in (0, 1, 4, 5):
            if page == 1:
                su = (DARK, LIGHT_LINE)
                sl = (DARK, LIGHT_LINE)
            elif page == 0:
                su = (LIGHT, DARK_LINE)
                sl = (LIGHT, DARK_LINE)
            else:
                su = (LIGHT, DARK_LINE)
                sl = (DARK, LIGHT_LINE)
            fill(fb, x0, COLS, up[0], up[1], su[0])
            fill(fb, x0, COLS, lo[0], lo[1], sl[0])
            if page < 2:
                cell = span // 4
                for j, ph in enumerate((0.0, 0.25, 0.5, 0.75)):
                    xf = x0 + j * cell + cell // 2 - 1 + ph
                    bar(fb, xf, 1.0, up[0], up[1], su[0], su[1], g, x0, COLS)
                    bar(fb, xf, 1.0, lo[0], lo[1], sl[0], sl[1], g, x0, COLS)
            else:
                speed = 0.5 if page == 4 else 3.0
                gap = 5
                xf = x0 + (t * speed) % gap - gap
                while xf < COLS:
                    bar(fb, xf, 1.0, up[0], up[1], su[0], su[1], g, x0, COLS)
                    bar(fb, xf, 1.0, lo[0], lo[1], sl[0], sl[1], g, x0, COLS)
                    xf += gap
        else:
            if page == 2:
                su = (DARK, LIGHT_LINE)
                sl = (LIGHT, DARK_LINE)
            else:
                su = (SKY, SUNLIT)
                sl = (TERRAIN, SUNLIT)
            fill(fb, x0, COLS, up[0], up[1], su[0])
            fill(fb, x0, COLS, lo[0], lo[1], sl[0])
            half = span // 2
            for j, ph in enumerate((0.0, 0.5)):
                xf = x0 + j * half + 3 + ph
                bar(fb, xf, 4.0, up[0], up[1], su[0], su[1], g, x0, COLS)
                bar(fb, xf, 4.0, lo[0], lo[1], sl[0], sl[1], g, x0, COLS)


def main():
    print("Sub-pixel test pattern. Bands top->bottom = (dark gamma, light gamma)", VARIANTS)
    P.TITLE = "SUBPIXEL TEST"
    fa = bytearray(FB_BYTES)
    fb = bytearray(FB_BYTES)
    la = bytearray(256)
    lb = bytearray(256)
    par = array("i", [P.NUM_PIXELS, P.R_OFF, P.G_OFF, P.B_OFF, 0])
    bufs = (fa, fb, la, lb, P.IDX_BUF, P.NP_BUF)
    n_pages = len(PAGE_NAMES)
    t0 = P.ticks_ms()
    shown = None
    try:
        while True:
            t = P.ticks_diff(P.ticks_ms(), t0) / 1000.0
            k = int(t / PAGE_S)
            page = k % n_pages
            exp_i = (k // n_pages) % len(EXPOSURES)
            if (page, exp_i) != shown:
                shown = (page, exp_i)
                P.make_lut(la, min(0.98, P.BRIGHTNESS * EXPOSURES[exp_i]), True)
                print("Page %d (exposure %.2f): %s" % (page + 1, EXPOSURES[exp_i], PAGE_NAMES[page]))
            render(fa, page, t, exp_i)
            P.FLUSH(par, bufs)
            if not P.IS_MICROPYTHON:
                P.np.set_status("Page %d, exposure %.2f: %s | bands = (dark, light) gamma %s" % (
                    page + 1, EXPOSURES[exp_i], PAGE_NAMES[page], VARIANTS))
            P.np.write()
            P.sleep_ms(40)
    except KeyboardInterrupt:
        P.clear_strip()


if __name__ == "__main__":
    main()
