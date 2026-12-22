#!/usr/bin/env python3
"""
tools/marquee_sheet.py -- contact sheet for the Marquee scene (dev tool, needs Pillow).

  python3 tools/marquee_sheet.py [out.png]         # fonts + icons + every style on 21x32
  python3 tools/marquee_sheet.py --fonts out.png   # fonts only
  python3 tools/marquee_sheet.py --styles out.png  # styles only

Fonts: every printable ASCII glyph and icon token of each font at 8x pixel scale. Styles: a few frames of every
style (and theme) rendered headless on the 21x32 profile, 8x scale.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
os.environ["LUMITRON_HEADLESS"] = "1"
os.environ["LUMITRON_RAIL"] = "main"

from PIL import Image  # noqa: E402

import lumitron_glyphs as glyphs  # noqa: E402

SCALE = 8
BG = (14, 14, 18)


def draw_cols(im, masks, rows, x0, y0, scale, color, tints=None):
    px = im.load()
    for x, m in enumerate(masks):
        for r in range(rows):
            if (m >> r) & 1:
                c = color
                if tints and tints[x]:
                    c = glyphs.ICON_RGB[tints[x] - 1]
                for dy in range(scale - 1):
                    for dx in range(scale - 1):
                        xx, yy = x0 + x * scale + dx, y0 + r * scale + dy
                        if 0 <= xx < im.width and 0 <= yy < im.height:
                            px[xx, yy] = c


def render_str(text, font):
    from array import array
    buf = array("H", [0] * 2048)
    attr = bytearray(2048)
    x, _ = glyphs.render(text, font, buf, attr)
    return list(buf[:x]), list(attr[:x])


def fonts_sheet():
    ascii_all = "".join(chr(c) for c in range(32, 127))
    chunks = [ascii_all[i:i + 24] for i in range(0, len(ascii_all), 24)]
    icons = " ".join("{%s}" % n for n in glyphs.ICON_NAMES)
    rows_out = []
    for name in glyphs.FONT_NAMES:
        f = glyphs.get(name)
        sc = SCALE if name != "big" else 5
        for ch in chunks:
            rows_out.append((ch, f, sc))
        rows_out.append((icons, f, sc))
        rows_out.append(("The quick brown fox jumps over 1234567890 lazy dogs: Hello, World! 72{deg}F", f, sc))
    renders = []
    h = 10
    for text, f, sc in rows_out:
        cols, attr = render_str(text, f)
        renders.append((cols, attr, f, sc, h))
        h += (f.cell + 2) * sc
    wid = max(10 + len(c) * sc for c, _, _, sc, _ in renders) + 10
    im = Image.new("RGB", (wid, h + 10), BG)
    for cols, attr, f, sc, y in renders:
        draw_cols(im, cols, f.cell, 10, y, sc, (255, 176, 40), attr)
    return im


def main():
    args = list(sys.argv[1:])
    mode = "all"
    if args and args[0] in ("--fonts", "--styles"):
        mode = args.pop(0)[2:]
    out = args[0] if args else "marquee_sheet.png"
    ims = []
    if mode in ("all", "fonts"):
        ims.append(fonts_sheet())
    if mode in ("all", "styles"):
        import marquee_sheet_styles
        ims.append(marquee_sheet_styles.styles_sheet())
    W = max(i.width for i in ims)
    H = sum(i.height for i in ims)
    sheet = Image.new("RGB", (W, H), BG)
    y = 0
    for i in ims:
        sheet.paste(i, (0, y))
        y += i.height
    sheet.save(out)
    print("wrote", out, sheet.size)


if __name__ == "__main__":
    main()
