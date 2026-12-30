"""
lumitron_glyphs.py -- pixel fonts and icons for the Marquee scene.

Fonts (printable ASCII 0x20..0x7E, proportional, column masks: bit 0 = top row):
  tiny     3x5, lowercase shown as capitals            (cell 5 rows)
  classic  5x7 with lowercase and descenders           (cell 8 rows, caps rows 0..6)
  bold     6x7, classic with double-width verticals    (cell 8 rows)
  tall     5x11 condensed                              (cell 11 rows, caps rows 0..8)
  big      classic scaled 2x (done while rendering)    (cell 16 rows, caps rows 0..13)
Letter gap 1 px in every font (big too); a space is a blank glyph of the font's average letter width (`Font.space`),
so a word gap is space + 2 px (`Font.wgap`).

Text may carry icon tokens: {sun} {moon} {cloud} {pcloud} {rain} {snow} {storm} {fog} {wind} {deg} {up} {down}
{warn} {news} {heart} {star} {note} {dot} {tree} {gift} {bell} {snowman} {smile} {fire} {check}. An unknown {token}
(or a lone brace) is DROPPED: it is never drawn, so a stray word in braces cannot show up as text.
Pasted emoji draw as the nearest icon (see _EMOJI; a UTF-16 surrogate pair, as the host's JSON escapes them, counts
as one emoji), typographic quotes / dashes / ellipsis / no-break space as their ASCII look-alikes; any other
character outside 0x20..0x7E is dropped.

API
  atoms(text)                       -> list of ints (32..126 = character, 128+n = icon n)
  measure(text_or_atoms, font)      -> width in pixels
  render(text_or_atoms, font, buf, attr=None, cells=None, x0=0, ci0=0)
                                    -> (x_end, ci_end): writes column masks into the caller's array("H") `buf`
                                       from column x0 (stops at len(buf)), the icon tint index of each column
                                       into `attr` (bytearray, 0 = text colour) and per glyph (start, width)
                                       pairs into `cells` (array("H"), a space is a cell of width 0)
  wrap(text_or_atoms, font, width)  -> list of atom lists (greedy word wrap, over-long words are cut)
  get(name)                         -> Font
"""

try:
    from array import array
except ImportError:  # pragma: no cover
    from uarray import array

FONT_NAMES = ("tiny", "classic", "bold", "tall", "big")
ICON_NAMES = ("sun", "moon", "cloud", "pcloud", "rain", "snow", "storm", "fog", "wind", "deg", "up", "down", "warn",
              "news", "heart", "star", "note", "dot", "tree", "gift", "bell", "snowman", "smile", "fire", "check")
# Icon tint colours (sRGB), None = drawn in the text colour. attr value = icon index + 1 (0 = plain text).
ICON_RGB = ((255, 200, 30), (200, 210, 255), (190, 200, 215), (240, 210, 110), (70, 150, 255), (210, 235, 255),
            (255, 220, 60), (170, 180, 190), (150, 220, 240), None, (80, 230, 110), (255, 110, 80), (255, 190, 0),
            None, (255, 60, 90), (255, 215, 70), (230, 110, 255), None, (60, 200, 80), (255, 70, 70), (255, 200, 40),
            (225, 240, 255), (255, 210, 40), (255, 120, 20), (80, 230, 110))
_ICON_IDX = {n: i for i, n in enumerate(ICON_NAMES)}

# Pasted emoji -> icon. Code points only: a variation selector (U+FE0F), zero-width joiner or skin tone after one is
# dropped like any other unmapped character, so "\u2764\ufe0f" is a plain {heart}.
_EMOJI = (
    ("sun", (0x2600, 0x1F31E, 0x1F505, 0x1F506)),
    ("moon", (0x1F319, 0x1F31A, 0x1F31B, 0x1F31C, 0x1F315, 0x1F311, 0x1F312, 0x1F313, 0x1F314, 0x1F316, 0x1F317,
              0x1F318)),
    ("cloud", (0x2601,)),
    ("pcloud", (0x26C5, 0x1F324, 0x1F325, 0x1F326)),
    ("rain", (0x1F327, 0x2614, 0x1F4A7, 0x2602, 0x1F302)),
    ("snow", (0x2744, 0x2745, 0x2746, 0x1F328)),
    ("storm", (0x26C8, 0x1F329, 0x26A1)),
    ("fog", (0x1F32B,)),
    ("wind", (0x1F32C, 0x1F4A8, 0x1F32A)),
    ("deg", (0xB0, 0xBA)),
    ("up", (0x2191, 0x2B06, 0x1F53C, 0x23EB)),
    ("down", (0x2193, 0x2B07, 0x1F53D, 0x23EC)),
    ("warn", (0x26A0, 0x1F6A8, 0x26D4, 0x1F6D1)),
    ("news", (0x1F4F0, 0x1F5DE)),
    ("heart", (0x2764, 0x2665, 0x2661, 0x2763, 0x1F493, 0x1F495, 0x1F496, 0x1F497, 0x1F498, 0x1F499, 0x1F49A,
               0x1F49B, 0x1F49C, 0x1F49D, 0x1F49E, 0x1F49F, 0x1F5A4, 0x1F90D, 0x1F90E, 0x1F9E1, 0x1FA75, 0x1FA76,
               0x1FA77, 0x1F60D, 0x1F970, 0x1F618)),
    ("star", (0x2B50, 0x1F31F, 0x2728, 0x2605, 0x2606, 0x1F4AB, 0x1F320, 0x1F389, 0x1F38A, 0x1F387, 0x1F386)),
    ("note", (0x1F3B5, 0x1F3B6, 0x266A, 0x266B, 0x1F3BC)),
    ("dot", (0x2022, 0xB7, 0x2219, 0x25CF, 0x26AB, 0x26AA)),
    ("tree", (0x1F384, 0x1F332, 0x1F333)),
    ("gift", (0x1F381,)),
    ("bell", (0x1F514, 0x1F6CE)),
    ("snowman", (0x2603, 0x26C4)),
    ("smile", (0x263A, 0x1F600, 0x1F601, 0x1F602, 0x1F603, 0x1F604, 0x1F605, 0x1F606, 0x1F607, 0x1F609, 0x1F60A,
               0x1F60E, 0x1F642, 0x1F917, 0x1F923, 0x1F929, 0x1F973, 0x1F385, 0x1F936)),
    ("fire", (0x1F525,)),
    ("check", (0x2705, 0x2714, 0x2713, 0x2611, 0x1F44D)),
)
# Typographic characters phones and word processors substitute -> their ASCII look-alikes (a tuple = several atoms).
_TYPO = ((0xA0, 32), (0x2018, 39), (0x2019, 39), (0x201A, 39), (0x2032, 39), (0x201C, 34), (0x201D, 34),
         (0x201E, 34), (0x2033, 34), (0x2010, 45), (0x2011, 45), (0x2012, 45), (0x2013, 45), (0x2014, 45),
         (0x2212, 45), (0x2026, (46, 46, 46)), (0xD7, 120), (0x2044, 47), (0x2002, 32), (0x2003, 32), (0x2009, 32),
         (0x202F, 32), (0x3000, 32))
_UNI = None


def _uni():
    """Code point -> atom (or tuple of atoms) for the non-ASCII characters we draw; built on first use."""
    global _UNI
    if _UNI is None:
        t = {}
        for name, cps in _EMOJI:
            a = 128 + _ICON_IDX[name]
            for cp in cps:
                t[cp] = a
        for cp, a in _TYPO:
            t[cp] = a
        _UNI = t
    return _UNI

# <DATA> generated by tools/gen_glyphs.py; do not edit by hand
_TINY_W = (
    b'\x00\x01\x03\x03\x03\x03\x03\x01\x02\x02\x03\x03\x02\x03\x01\x03\x03\x03\x03\x03\x03\x03\x03\x03'
    b'\x03\x03\x01\x02\x02\x03\x02\x03\x03\x03\x03\x03\x03\x03\x03\x03\x03\x03\x03\x03\x03\x05\x04\x03'
    b'\x03\x03\x03\x03\x03\x03\x03\x05\x03\x03\x03\x02\x03\x02\x03\x03\x02\x03\x03\x03\x03\x03\x03\x03'
    b'\x03\x03\x03\x03\x03\x05\x04\x03\x03\x03\x03\x03\x03\x03\x03\x05\x03\x03\x03\x03\x01\x03\x04'
)
_TINY_D = (
    b'\x17\x03\x00\x03\x1f\n\x1f\x12\x1f\t\x19\x04\x13\n\x15\x1a\x03\x0e\x11\x11\x0e\n\x04\n'
    b'\x04\x0e\x04\x10\x08\x04\x04\x04\x10\x18\x04\x03\x1f\x11\x1f\x12\x1f\x10\x1d\x15\x17\x11\x15\x1f'
    b'\x07\x04\x1f\x17\x15\x1d\x1f\x15\x1d\x01\x19\x07\x1f\x15\x1f\x17\x15\x1f\n\x10\n\x04\n\n'
    b'\n\n\n\x04\x01\x15\x02\x0f\x15\x17\x1e\x05\x1e\x1f\x15\n\x0e\x11\x11\x1f\x11\x0e\x1f\x15'
    b'\x11\x1f\x05\x01\x0e\x11\x1d\x1f\x04\x1f\x11\x1f\x11\x08\x10\x0f\x1f\x04\x1b\x1f\x10\x10\x1f\x02'
    b'\x04\x02\x1f\x1f\x02\x04\x1f\x0e\x11\x0e\x1f\x05\x02\x0e\x19\x16\x1f\x05\x1a\x12\x15\t\x01\x1f'
    b'\x01\x1f\x10\x1f\x0f\x10\x0f\x0f\x10\x0c\x10\x0f\x1b\x04\x1b\x03\x1c\x03\x19\x15\x13\x1f\x11\x03'
    b'\x04\x18\x11\x1f\x02\x01\x02\x10\x10\x10\x01\x02\x1e\x05\x1e\x1f\x15\n\x0e\x11\x11\x1f\x11\x0e'
    b'\x1f\x15\x11\x1f\x05\x01\x0e\x11\x1d\x1f\x04\x1f\x11\x1f\x11\x08\x10\x0f\x1f\x04\x1b\x1f\x10\x10'
    b'\x1f\x02\x04\x02\x1f\x1f\x02\x04\x1f\x0e\x11\x0e\x1f\x05\x02\x0e\x19\x16\x1f\x05\x1a\x12\x15\t'
    b'\x01\x1f\x01\x1f\x10\x1f\x0f\x10\x0f\x0f\x10\x0c\x10\x0f\x1b\x04\x1b\x03\x1c\x03\x19\x15\x13\x04'
    b'\x1f\x11\x1f\x11\x1f\x04\x06\x02\x04\x06'
)
_CLASSIC_W = (
    b'\x00\x01\x03\x05\x05\x05\x05\x01\x03\x03\x05\x03\x02\x03\x01\x05\x05\x03\x05\x05\x05\x05\x05\x05'
    b'\x05\x05\x01\x02\x03\x05\x03\x05\x05\x05\x05\x05\x05\x05\x05\x05\x05\x03\x05\x05\x05\x05\x05\x05'
    b'\x05\x05\x05\x05\x05\x05\x05\x05\x05\x05\x05\x03\x05\x03\x05\x05\x02\x05\x05\x05\x05\x05\x04\x05'
    b'\x05\x01\x03\x04\x02\x05\x05\x05\x05\x05\x05\x05\x04\x05\x05\x05\x05\x05\x05\x03\x01\x03\x05'
)
_CLASSIC_D = (
    b'_\x03\x00\x03\x14\x7f\x14\x7f\x14$*\x7f*\x12c\x13\x08dc6IU"P'
    b'\x03<B\x81\x81B<\x14\x08>\x08\x14\x08\x1c\x08\x80@\x08\x08\x08@@0\x08'
    b'\x06\x01>QIE>B\x7f@BaQIF"AII6\x18\x14\x12\x7f'
    b"\x10'EEE9>III0\x01q\t\x05\x036III6\x06II"
    b'I>"\x80D\x08\x14"\x14\x14\x14\x14\x14"\x14\x08\x02\x01Q\t\x06>A]'
    b'U\x1e~\t\t\t~\x7fIII6>AAA"\x7fAAA>\x7fI'
    b'IIA\x7f\t\t\t\x01>AII:\x7f\x08\x08\x08\x7fA\x7fA @A'
    b'?\x01\x7f\x08\x14"A\x7f@@@@\x7f\x02\x0c\x02\x7f\x7f\x02\x1c \x7f>A'
    b'AA>\x7f\t\t\t\x06>AQ!^\x7f\t\x19)FFIII1\x01'
    b'\x01\x7f\x01\x01?@@@?\x1f @ \x1f\x7f \x18 \x7fc\x14\x08\x14c'
    b'\x03\x04x\x04\x03aQIEC\xff\x81\x81\x01\x06\x080@\x81\x81\xff\x04\x02\x01'
    b'\x02\x04\x80\x80\x80\x80\x80\x01\x02 TTTx\x7fDDD88DDD('
    b'8DDD\x7f8TTT\x18\x04~\x05\x05\x18\xa4\xa4\xa4|\x7f\x04\x04\x04x'
    b'}@\x80}\x7f\x10(D?@|\x04x\x04x|\x04\x04\x04x8DDD'
    b'8\xfc$$$\x18\x18$$$\xfc|\x08\x04\x04\x08HTTT$\x04>D'
    b'@<@@ |\x1c @ \x1c<@0@<D(\x10(D\x1c\xa0\xa0'
    b'\xa0|DdTLD\x086A\xffA6\x08\x10\x08\x18\x10\x08'
)
_BOLD_W = (
    b'\x00\x02\x04\x06\x06\x06\x06\x02\x04\x04\x06\x04\x02\x04\x02\x06\x05\x04\x06\x06\x06\x06\x06\x06'
    b'\x06\x06\x02\x03\x04\x06\x04\x06\x06\x06\x06\x06\x06\x06\x06\x06\x06\x04\x06\x06\x06\x07\x06\x05'
    b'\x06\x06\x06\x06\x06\x06\x06\x07\x06\x06\x06\x04\x06\x04\x06\x06\x03\x06\x06\x06\x06\x06\x05\x06'
    b'\x06\x02\x04\x05\x03\x07\x06\x06\x06\x06\x06\x06\x05\x06\x06\x07\x06\x06\x06\x04\x02\x04\x06'
)
_BOLD_D = (
    b'__\x03\x03\x03\x03\x14\x7f\x7f\x7f\x7f\x14$.\x7f\x7f:\x12cs\x1blgc'
    b'6\x7f]wrP\x03\x03<~\xc3\x81\x81\xc3~<\x14\x1c>>\x1c\x14\x08\x1c'
    b'\x1c\x08\xe0`\x08\x08\x08\x08``@p8\x0e\x07\x01>\x7fA\x7f>B\x7f\x7f'
    b'@BcqYOF"cII\x7f6\x18\x1c\x16\x7f\x7f\x10\'gEE}'
    b'9>\x7fIIy0\x01qy\r\x07\x036\x7fII\x7f6\x06OII\x7f'
    b'>""\x80\xc4D\x08\x1c6"\x14\x14\x14\x14\x14\x14"6\x1c\x08\x02\x03QY'
    b'\x0f\x06>\x7f]]_\x1e~\x7f\t\t\x7f~\x7f\x7fII\x7f6>\x7fAA'
    b'c"\x7f\x7fAA\x7f>\x7f\x7fIIIA\x7f\x7f\t\t\t\x01>\x7fII'
    b'{:\x7f\x7f\x08\x08\x7f\x7fA\x7f\x7fA `A\x7f?\x01\x7f\x7f\x1c6cA'
    b'\x7f\x7f@@@@\x7f\x7f\x06\x0c\x06\x7f\x7f\x7f\x7f\x1e<\x7f\x7f>\x7fA\x7f>'
    b'\x7f\x7f\t\t\x0f\x06>\x7fQq\x7f^\x7f\x7f\x199oFFOIIy1'
    b'\x01\x01\x7f\x7f\x01\x01?\x7f@@\x7f?\x1f?``?\x1f?\x7f`8`\x7f'
    b'?cw\x1c\x1cwc\x03\x07||\x07\x03aqYMGC\xff\xff\x81\x81\x01'
    b'\x07\x0e8p@\x81\x81\xff\xff\x04\x06\x03\x03\x06\x04\x80\x80\x80\x80\x80\x80\x01\x03\x02'
    b' tTT|x\x7f\x7fDD|88|DDl(8|DD\x7f\x7f'
    b'8|TT\\\x18\x04~\x7f\x05\x05\x18\xbc\xa4\xa4\xfc|\x7f\x7f\x04\x04|x}'
    b'}@\xc0\xfd}\x7f\x7f8lD?\x7f@||\x04|\x04||||\x04\x04'
    b'|x8|DD|8\xfc\xfc$$<\x18\x18<$$\xfc\xfc||\x0c\x04'
    b'\x0c\x08H\\TTt$\x04>~D@<|@@|<\x1c<``<'
    b'\x1c<|@|@|<Dl88lD\x1c\xbc\xa0\xa0\xfc|Ddt\\'
    b'LD\x08>wA\xff\xffAw>\x08\x10\x18\x18\x18\x18\x08'
)
_TALL_W = (
    b'\x00\x01\x03\x05\x05\x05\x05\x01\x03\x03\x05\x03\x02\x03\x01\x05\x05\x03\x05\x05\x05\x05\x05\x05'
    b'\x05\x05\x01\x02\x03\x05\x03\x05\x05\x05\x05\x05\x05\x05\x05\x05\x05\x03\x05\x05\x05\x05\x05\x05'
    b'\x05\x05\x05\x05\x05\x05\x05\x05\x05\x05\x05\x03\x05\x03\x05\x05\x02\x05\x05\x05\x05\x05\x04\x05'
    b'\x05\x01\x03\x04\x02\x05\x05\x05\x05\x05\x05\x05\x04\x05\x05\x05\x05\x05\x05\x03\x01\x03\x05'
)
_TALL_D = (
    b'\x7f\x01\x03\x00\x00\x00\x03\x00(\x00\xff\x01(\x00\xff\x01(\x00\x8c\x00\x92\x00\xff\x01'
    b'\x92\x00b\x00\x83\x01c\x00\x10\x00\x8c\x01\x83\x01\xee\x00\x11\x01m\x01\x82\x00`\x01'
    b'\x03\x00\xfc\x00\x02\x01\x01\x06\x01\x06\x02\x01\xfc\x00h\x00\x10\x00\xfc\x00\x10\x00h\x00'
    b'\x10\x00x\x00\x10\x00\x00\x06\x00\x01\x10\x00\x10\x00\x10\x00\x00\x01\x00\x01\xe0\x00\x10\x00'
    b'\x0e\x00\x01\x00\xfe\x00a\x01\x11\x01\r\x01\xfe\x00\x02\x01\xff\x01\x00\x01\x02\x01\x81\x01'
    b'a\x01\x11\x01\x0e\x01\x82\x00\x01\x01\x11\x01\x11\x01\xee\x000\x00,\x00"\x00\xff\x01'
    b' \x00\x8f\x00\t\x01\t\x01\t\x01\xf1\x00\xfe\x00\x11\x01\x11\x01\x11\x01\xe0\x00\x01\x00'
    b'\xe1\x01\x11\x00\r\x00\x03\x00\xee\x00\x11\x01\x11\x01\x11\x01\xee\x00\x0e\x00\x11\x01\x11\x01'
    b'\x11\x01\xfe\x00\x84\x00\x00\x06\x08\x010\x00H\x00\x84\x00H\x00H\x00H\x00H\x00'
    b'H\x00\x84\x00H\x000\x00\x02\x00\x01\x00a\x01\x11\x00\x0e\x00\xfe\x00\x01\x019\x01'
    b')\x01>\x00\xfe\x01\x11\x00\x11\x00\x11\x00\xfe\x01\xff\x01\x11\x01\x11\x01\x11\x01\xee\x00'
    b'\xfe\x00\x01\x01\x01\x01\x01\x01\x82\x00\xff\x01\x01\x01\x01\x01\x01\x01\xfe\x00\xff\x01\x11\x01'
    b'\x11\x01\x11\x01\x01\x01\xff\x01\x11\x00\x11\x00\x11\x00\x01\x00\xfe\x00\x01\x01\x11\x01\x11\x01'
    b'\xf2\x00\xff\x01\x10\x00\x10\x00\x10\x00\xff\x01\x01\x01\xff\x01\x01\x01\x80\x00\x00\x01\x01\x01'
    b'\xff\x00\x01\x00\xff\x01\x10\x00l\x00\x82\x00\x01\x01\xff\x01\x00\x01\x00\x01\x00\x01\x00\x01'
    b'\xff\x01\x02\x00\x1c\x00\x02\x00\xff\x01\xff\x01\x02\x00|\x00\x80\x00\xff\x01\xfe\x00\x01\x01'
    b'\x01\x01\x01\x01\xfe\x00\xff\x01\x11\x00\x11\x00\x11\x00\x0e\x00\xfe\x00\x01\x01a\x01\x81\x00'
    b'~\x01\xff\x01\x11\x00q\x00\x91\x00\x0e\x01\x0e\x01\x11\x01\x11\x01\x11\x01\xe1\x00\x01\x00'
    b'\x01\x00\xff\x01\x01\x00\x01\x00\xff\x00\x00\x01\x00\x01\x00\x01\xff\x00\x7f\x00\x80\x00\x00\x01'
    b'\x80\x00\x7f\x00\xff\x01\x80\x00p\x00\x80\x00\xff\x01\x83\x01l\x00\x10\x00l\x00\x83\x01'
    b'\x03\x00\x0c\x00\xf0\x01\x0c\x00\x03\x00\x81\x01a\x01\x11\x01\r\x01\x03\x01\xff\x07\x01\x06'
    b'\x01\x06\x01\x00\x0e\x00\x10\x00\xe0\x00\x00\x01\x01\x06\x01\x06\xff\x07\x0c\x00\x02\x00\x01\x00'
    b'\x02\x00\x0c\x00\x00\x06\x00\x06\x00\x06\x00\x06\x00\x06\x01\x00\x02\x00\x80\x00H\x01H\x01'
    b'H\x01\xf0\x01\xff\x01\x08\x01\x08\x01\x08\x01\xf0\x00\xf0\x00\x08\x01\x08\x01\x08\x01\x90\x00'
    b'\xf0\x00\x08\x01\x08\x01\x08\x01\xff\x01\xf0\x00H\x01H\x01H\x01p\x00\x08\x00\xfe\x01'
    b'\t\x00\t\x00p\x00\x88\x06\x88\x06\x88\x06\xf8\x01\xff\x01\x08\x00\x08\x00\x08\x00\xf0\x01'
    b'\xfd\x01\x00\x01\x00\x06\xfd\x01\xff\x01`\x00\x90\x00\x0c\x01\xff\x00\x00\x01\xf8\x01\x08\x00'
    b'\xf0\x01\x08\x00\xf0\x01\xf8\x01\x08\x00\x08\x00\x08\x00\xf0\x01\xf0\x00\x08\x01\x08\x01\x08\x01'
    b'\xf0\x00\xf8\x07\x88\x00\x88\x00\x88\x00p\x00p\x00\x88\x00\x88\x00\x88\x00\xf8\x07\xf8\x01'
    b'\x10\x00\x08\x00\x08\x00\x10\x000\x01H\x01H\x01H\x01\x88\x00\x08\x00\xfc\x00\x08\x01'
    b'\x00\x01\xf8\x00\x00\x01\x00\x01\x80\x00\xf8\x01x\x00\x80\x00\x00\x01\x80\x00x\x00\xf8\x00'
    b'\x00\x01\xe0\x00\x00\x01\xf8\x00\x08\x01\x90\x00`\x00\x90\x00\x08\x01x\x00\x80\x06\x80\x06'
    b'\x80\x06\xf8\x01\x08\x01\x88\x01h\x01\x18\x01\x08\x01\x10\x00\xee\x00\x01\x01\xff\x07\x01\x01'
    b'\xee\x00\x10\x00`\x00\x10\x00p\x00`\x00\x10\x00'
)
_I7_W = (
    b'\x07\x07\x07\x07\x07\x07\x07\x07\x07\x03\x05\x05\x07\x07\x07\x07\x07\x03\x07\x07\x07\x07\x07\x07'
    b'\x07'
)
_I7_D = (
    b'\x08"\x1c]\x1c"\x08\x1c>cAA``\x18<>>><\x18\x02\x07\x1a'
    b"<>>\x1cT&\x07W'\x06T\x08*\x1c\x7f\x1c*\x08\x04\x16?o'\x06"
    b'\x04\x08*****\x08\x04\x15UUUb\x04\x02\x05\x02\x04\x02\x7f\x02\x04\x10'
    b' \x7f \x10`XFYFX`\x7fEWWWE\x7f\x06\x0f\x1f>\x1f\x0f'
    b'\x06\x04l>\x1f>l\x04 pp?\x01\x01\x02\x08\x1c\x08 4>\x7f>4'
    b' |}}\x06}}| <>\x7f>< 0x{\x7f{x0>o'
    b'[_[o>0|N_x|0\x180`0\x18\x0c\x06'
)
_I5_W = (
    b'\x05\x05\x05\x05\x05\x05\x05\x05\x05\x03\x05\x05\x05\x05\x05\x05\x05\x01\x05\x05\x05\x05\x05\x05'
    b'\x05'
)
_I5_D = (
    b'\x15\x0e\x1f\x0e\x15\x0e\x1f\x11\x19\x18\x0c\x1e\x1e\x1c\x0c\r\x1e\x1f\x1e\x0c\x12\x0f\x17\x0f'
    b'\x12\x15\x0e\x1f\x0e\x15\x02\x17\x0f\x07\x02\x15\x15\x15\x15\x15\x15\x15\x15\x15\x0e\x02\x05\x02'
    b'\x04\x02\x1f\x02\x04\x04\x08\x1f\x08\x04\x18\x16\x11\x16\x18\x1f\x15\x1f\x15\x1f\x06\x0f\x1e\x0f'
    b'\x06\x04\x1e\x0f\x1e\x04\x18\x18\x0f\x01\x03\x04\x14\x1e\x1f\x1e\x14\x1e\x1f\x02\x1f\x1e\x08\x0f'
    b'\x1f\x0f\x08\x08\x1d\x1f\x1d\x08\x0e\x15\x17\x15\x0e\x08\x1e\x17\x1c\x08\x0c\x18\x0c\x06\x03'
)
# </DATA>

_SPREAD = None


def _spread_table():
    """8-bit mask -> the same bits doubled vertically (every bit becomes two)."""
    global _SPREAD
    if _SPREAD is None:
        t = array("H", [0] * 256)
        for m in range(256):
            v = 0
            for b in range(8):
                if (m >> b) & 1:
                    v |= 3 << (2 * b)
            t[m] = v
        _SPREAD = t
    return _SPREAD


def _offsets(widths, bpc):
    out = array("H", [0] * (len(widths) + 1))
    o = 0
    for i in range(len(widths)):
        out[i] = o
        o += widths[i] * bpc
    out[len(widths)] = o
    return out


class Font:
    def __init__(self, name, cell, cap, w, d, bpc, icon_set, ishift, scale=1):
        self.name = name
        self.scale = scale
        self.cell = cell * scale          # rows of one glyph cell (descenders included)
        self.cap = cap * scale            # rows of a capital
        self.w = w
        self.d = d
        self.bpc = bpc
        self.off = _offsets(w, bpc)
        self.iw, self.id = icon_set
        self.ioff = _offsets(self.iw, 1)
        self.ishift = ishift              # rows the 7-row icons are lowered by (tall)
        self.gap = 1                      # always one blank column between glyphs (big too)
        # a space is a blank glyph of the average letter / digit width, with the usual gap on each side
        al = [w[c - 32] for c in range(48, 58)] + [w[c - 32] for c in range(65, 91)] + [w[c - 32] for c in range(97, 123)]
        self.space = int(sum(al) / len(al) + 0.5) * scale
        self.wgap = self.space + 2 * self.gap   # columns between two words
        self.x_height = (cap - 2) * scale


_I7 = (_I7_W, _I7_D)
_I5 = (_I5_W, _I5_D)
_FONTS = {}


def get(name):
    if not _FONTS:
        _FONTS["tiny"] = Font("tiny", 5, 5, _TINY_W, _TINY_D, 1, _I5, 0, 1)
        _FONTS["classic"] = Font("classic", 8, 7, _CLASSIC_W, _CLASSIC_D, 1, _I7, 0)
        _FONTS["bold"] = Font("bold", 8, 7, _BOLD_W, _BOLD_D, 1, _I7, 0)
        _FONTS["tall"] = Font("tall", 11, 9, _TALL_W, _TALL_D, 2, _I7, 1)
        _FONTS["big"] = Font("big", 8, 7, _CLASSIC_W, _CLASSIC_D, 1, _I7, 0, 2)
    return _FONTS.get(name) or _FONTS["classic"]


def atoms(text):
    """Text -> list of atoms (see the module doc for the token rules)."""
    out = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "{":
            j = text.find("}", i + 1, i + 10)
            if j > 0:
                idx = _ICON_IDX.get(text[i + 1:j])
                if idx is not None:
                    out.append(128 + idx)
                i = j + 1
                continue
            i += 1
            continue
        o = ord(c)
        if 32 <= o <= 126:
            out.append(o)
        elif o > 126:
            if 0xD800 <= o < 0xDC00 and i + 1 < n:
                # a UTF-16 surrogate pair: MicroPython's json keeps "\ud83c\udf84" as two characters
                lo = ord(text[i + 1])
                if 0xDC00 <= lo < 0xE000:
                    o = 0x10000 + ((o - 0xD800) << 10) + (lo - 0xDC00)
                    i += 1
            a = _uni().get(o)
            if a is not None:
                if isinstance(a, int):
                    out.append(a)
                else:
                    out.extend(a)
        i += 1
    return out


def _glyph_w(font, a):
    if a >= 128:
        return font.iw[a - 128] * font.scale
    return font.w[a - 32] * font.scale


def measure(text, font):
    at = atoms(text) if isinstance(text, str) else text
    x = 0
    first = True
    pend = 0
    for a in at:
        if a == 32:
            if not first:
                pend = (pend or font.gap) + font.space + font.gap
            continue
        if not first:
            x += pend if pend else font.gap
        pend = 0
        first = False
        x += _glyph_w(font, a)
    return x


def render(text, font, buf, attr=None, cells=None, x0=0, ci0=0):
    at = atoms(text) if isinstance(text, str) else text
    sc = font.scale
    nb = len(buf)
    nc = (len(cells) // 2) if cells is not None else 0
    x = x0
    ci = ci0
    first = True
    pend = 0
    sp = _spread_table() if sc == 2 else None
    for a in at:
        if a == 32:
            if not first:
                pend = (pend or font.gap) + font.space + font.gap
                if cells is not None and ci < nc:
                    cells[2 * ci] = x + pend
                    cells[2 * ci + 1] = 0
                    ci += 1
            continue
        if a >= 128:
            k = a - 128
            w = font.iw[k]
            base = font.ioff[k]
            data = font.id
            bpc = 1
            shift = font.ishift
            tint = k + 1 if ICON_RGB[k] else 0
        else:
            k = a - 32
            w = font.w[k]
            base = font.off[k]
            data = font.d
            bpc = font.bpc
            shift = 0
            tint = 0
        if not first:
            # blank the letter gap / word space: the caller's buffer is reused, and a stale column from an earlier
            # (taller) run would draw as stray strokes between the glyphs and below them
            x1 = x + (pend if pend else font.gap)
            while x < x1 and x < nb:
                buf[x] = 0
                if attr is not None:
                    attr[x] = 0
                x += 1
            x = x1
        pend = 0
        first = False
        if x + w * sc > nb:
            x = min(x, nb)
            break
        if cells is not None and ci < nc:
            cells[2 * ci] = x
            cells[2 * ci + 1] = w * sc
            ci += 1
        for j in range(w):
            m = data[base + j] if bpc == 1 else (data[base + 2 * j] | (data[base + 2 * j + 1] << 8))
            if shift:
                m <<= shift
            if sc == 2:
                m = sp[m & 255]
                buf[x] = m
                buf[x + 1] = m
                if attr is not None:
                    attr[x] = tint
                    attr[x + 1] = tint
                x += 2
            else:
                buf[x] = m
                if attr is not None:
                    attr[x] = tint
                x += 1
    return x, ci


def _split_words(at):
    words = []
    cur = []
    for a in at:
        if a == 32:
            if cur:
                words.append(cur)
                cur = []
        else:
            cur.append(a)
    if cur:
        words.append(cur)
    return words


def wrap(text, font, width, keep_words=False):
    """Greedy word wrap into lines of at most `width` pixels (cut unless keep_words)."""
    at = atoms(text) if isinstance(text, str) else text
    lines = []
    line = []
    for word in _split_words(at):
        if measure(word, font) > width:
            if keep_words:
                if line:
                    lines.append(line)
                    line = []
                lines.append(word)
                continue
            piece = []
            for a in word:
                cand = piece + [a]
                if piece and measure(cand, font) > width:
                    if line:
                        lines.append(line)
                        line = []
                    lines.append(piece)
                    piece = [a]
                else:
                    piece = cand
            if line:
                cand = line + [32] + piece
                if measure(cand, font) <= width:
                    line = cand
                else:
                    lines.append(line)
                    line = piece
            else:
                line = piece
            continue
        cand = (line + [32] + word) if line else word
        if measure(cand, font) <= width:
            line = cand
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines
