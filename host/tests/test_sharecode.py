"""Share codes: the shared vectors (protocol/fixtures/sharecode/vectors.json), encode round trips,
image import and the push to the panel."""

import asyncio
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from lumitron_host import sharecode as sc

VECTORS = Path(__file__).resolve().parents[2] / "protocol" / "fixtures" / "sharecode" / "vectors.json"

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def _filter(ft, line, prev):
    out = bytearray(len(line))
    for i, v in enumerate(line):
        a, b, c = (line[i - 1] if i else 0), prev[i], (prev[i - 1] if i else 0)
        pred = (0, a, b, (a + b) // 2, _paeth(a, b, c))[ft]
        out[i] = (v - pred) & 0xFF
    return out


def _png(w, h, palette, rows, depth=8, filters=(0,)):
    """A palette PNG (colour type 3), row filters cycling through `filters`, written with stdlib only."""
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    raw = bytearray()
    per = 8 // depth
    prev = bytearray((w * depth + 7) // 8)
    for y, r in enumerate(rows):
        ft = filters[y % len(filters)]
        line = bytearray((w * depth + 7) // 8)
        for x, v in enumerate(r):
            line[x // per] |= v << (8 - depth * (x % per + 1))
        raw.append(ft)
        raw += _filter(ft, line, prev)
        prev = line
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, 3, 0, 0, 0))
            + chunk(b"PLTE", b"".join(bytes(c) for c in palette)) + chunk(b"IDAT", zlib.compress(bytes(raw)))
            + chunk(b"IEND", b""))


class Vectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = json.loads(VECTORS.read_text())

    def test_format(self):
        self.assertEqual(self.v["format"], 1)
        self.assertGreater(len(self.v["valid"]), 10)
        self.assertGreater(len(self.v["invalid"]), 40)

    def test_valid(self):
        for case in self.v["valid"]:
            with self.subTest(case["name"]):
                got = sc.decode(case["text"]).to_dict()
                want = {k: case[k] for k in ("w", "h", "frames", "loops", "delay_ms", "palette", "frames_hex")}
                self.assertEqual(got, want)

    def test_invalid(self):
        for case in self.v["invalid"]:
            with self.subTest(case["name"], why=case["why"]):
                with self.assertRaises(sc.ShareCodeError):
                    sc.decode(case["text"])

    def test_fit(self):
        for case in self.v["fit"]:
            with self.subTest(case["name"]):
                pic = sc.decode(case["text"])
                cols, rows = case["panel"]
                if case["result"] is None:
                    with self.assertRaises(sc.ShareCodeError):
                        sc.fit(pic, cols, rows)
                    continue
                got = sc.fit(pic, cols, rows).to_dict()
                for k, v in case["result"].items():
                    self.assertEqual(got[k], v, k)
                self.assertEqual((got["loops"], got["delay_ms"]), (pic.loops, pic.delay_ms))


class EncodeDecode(unittest.TestCase):
    def test_round_trip_and_builtin_remap(self):
        pal = [(0, 0, 0), (255, 255, 255), (170, 0, 0)]       # all in vga16
        pic = sc.Picture(3, 3, pal, [bytes([0, 1, 2, 1, 0, 1, 2, 1, 0])])
        data = sc.encode(pic)
        back = sc.decode(data)
        self.assertEqual(back.builtin, 0)                     # sent as the built-in id
        self.assertEqual([back.palette[i] for i in back.frames[0]], [pal[i] for i in pic.frames[0]])
        explicit = sc.decode(sc.encode(pic, use_builtin=False))
        self.assertEqual(explicit.palette, pal)
        self.assertEqual(explicit.frames, pic.frames)
        for form in (sc.link(data), sc.app_link(data), "  " + data[:7] + "\n" + data[7:]):
            self.assertEqual(sc.decode(form).frames, back.frames)

    def test_encode_is_canonical_base64(self):
        for n in range(1, 10):
            b = bytes(range(n))
            self.assertEqual(sc.b64url_decode(sc.b64url_encode(b)), b)

    def test_encode_refuses_invalid(self):
        with self.assertRaises(sc.ShareCodeError):
            sc.encode(sc.Picture(2, 1, [(0, 0, 0)], [bytes([0, 1])]))       # index out of range
        with self.assertRaises(sc.ShareCodeError):
            sc.encode(sc.Picture(1, 1, [(0, 0, 0)], [b"\0", b"\0"], delay_ms=5))
        with self.assertRaises(sc.ShareCodeError):
            sc.encode(sc.Picture(1, 1, [(0, 0, 0)], [b"\0"], loops=2))       # still with loops

    def test_wire_body_always_explicit(self):
        pic = sc.decode(sc.encode(sc.Picture(2, 1, [(0, 0, 0), (255, 255, 255)], [bytes([0, 1])])))
        body = sc.wire_body(pic)
        self.assertEqual(body[6], 16)                          # built-in expanded to 16 explicit entries
        self.assertEqual(sc.parse_body(body, explicit_only=True).palette, pic.palette)
        with self.assertRaises(sc.ShareCodeError):
            sc.parse_body(sc.build_body(pic), explicit_only=True)

    def test_inflate_bomb_stops_early(self):
        z = zlib.compress(b"\0" * 5_000_000)
        with self.assertRaises(sc.ShareCodeError):
            sc.inflate_bounded(z)


class Images(unittest.TestCase):
    def test_indexed_png_without_pillow(self):
        pal = [(9, 9, 9), (200, 0, 0), (0, 0, 0), (1, 2, 3)]
        rows = [[0, 1, 1], [1, 0, 3]]
        for depth in (2, 4, 8):
            with self.subTest(depth=depth):
                pic = sc._read_indexed_png(_png(3, 2, pal, rows, depth))
                self.assertEqual((pic.w, pic.h), (3, 2))
                self.assertEqual(pic.palette, [(9, 9, 9), (200, 0, 0), (1, 2, 3)])   # unused entry 2 dropped
                self.assertEqual(pic.frames[0], bytes([0, 1, 1, 1, 0, 2]))

    def test_indexed_png_filters_1_to_4(self):
        pal = [(i * 16, 255 - i * 16, i) for i in range(16)]
        rows = [[(x * 7 + y * 3) % 16 for x in range(9)] for y in range(8)]
        want = sc._read_indexed_png(_png(9, 8, pal, rows)).frames[0]
        for filters in ((1,), (2,), (3,), (4,), (0, 1, 2, 3, 4)):
            with self.subTest(filters=filters):
                self.assertEqual(sc._read_indexed_png(_png(9, 8, pal, rows, 8, filters)).frames[0], want)

    def test_corrupt_png_is_a_share_code_error(self):
        pal = [(0, 0, 0), (255, 0, 0)]
        good = _png(3, 2, pal, [[0, 1, 1], [1, 0, 1]])
        idat = good.index(b"IDAT")
        bad_filter = bytearray(zlib.decompress(good[idat + 4:good.index(b"IEND") - 8]))
        bad_filter[0] = 9
        cases = {
            "truncated": good[:40],
            "bad filter": good[:idat - 4] + struct.pack(">I", len(zlib.compress(bytes(bad_filter))))
            + b"IDAT" + zlib.compress(bytes(bad_filter)) + b"\0\0\0\0" + good[good.index(b"IEND") - 4:],
            "index past palette": _png(3, 2, pal, [[0, 1, 2], [1, 0, 1]]),
            "bomb": _png(3, 2, pal, [[0, 1, 1], [1, 0, 1]])[:idat - 4]
            + struct.pack(">I", len(zlib.compress(bytes(1 << 20)))) + b"IDAT" + zlib.compress(bytes(1 << 20))
            + b"\0\0\0\0" + good[good.index(b"IEND") - 4:],
            "no palette": good.replace(b"PLTE", b"pLTE"),
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(sc.ShareCodeError):
                sc._read_indexed_png(data)

    def test_fit_landscape_32_31(self):
        pal = [(255, 0, 0), (1, 1, 1)]
        p32 = sc.Picture(32, 21, pal, [bytes([0] * (32 * 21))])
        p31 = sc.fit(p32, 31, 21)
        self.assertEqual((p31.w, p31.h, len(p31.frames[0])), (31, 21, 31 * 21))
        back = sc.fit(p31, 32, 21)
        self.assertEqual((back.w, back.h, len(back.frames[0])), (32, 21, 32 * 21))
        # Rightmost column of every row padded with darkest entry (index 1)
        for y in range(21):
            self.assertEqual(back.frames[0][y * 32 + 31], 1)

    def test_rgb_png_without_pillow_is_refused(self):
        with self.assertRaises(sc.ShareCodeError):
            sc._read_indexed_png(b"GIF89a....")

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_pillow_animated_gif_quantized(self):
        from PIL import Image

        frames = []
        for k in range(3):
            im = Image.new("RGB", (8, 6))
            for x in range(8):
                for y in range(6):
                    im.putpixel((x, y), ((x * 30 + k * 10) % 256, y * 40, 128))   # 48+ colours
            frames.append(im)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.gif"
            frames[0].save(p, save_all=True, append_images=frames[1:], duration=150, loop=0)
            pic = sc.from_image(p)
            self.assertEqual((pic.w, pic.h, len(pic.frames), pic.delay_ms), (8, 6, 3, 150))
            self.assertLessEqual(len(pic.palette), 16)
            self.assertEqual(sc.decode(sc.encode(pic)).frames, sc.remap_to_builtin(pic).frames)
            small = sc.from_image(p, size=(4, 3))
            self.assertEqual((small.w, small.h), (4, 3))

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_pillow_exact_colours_kept(self):
        from PIL import Image

        im = Image.new("RGBA", (2, 2), (10, 20, 30, 255))
        im.putpixel((1, 1), (0, 0, 0, 0))          # transparent -> black
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.png"
            im.save(p)
            pic = sc.from_image(p)
        self.assertEqual(pic.palette, [(0, 0, 0), (10, 20, 30)])
        self.assertEqual(pic.frames[0], bytes([1, 1, 1, 0]))


class FakeClient:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls = reply or {"ok": True, "v": 1}, exc, []

    async def tcp_command(self, host, cmd, body=None, timeout=5.0, limit=1 << 18, extra=None):
        self.calls.append((host, cmd, body, extra))
        if self.exc:
            raise self.exc
        return self.reply


class SendToPanel(unittest.TestCase):
    def setUp(self):
        self.v = json.loads(VECTORS.read_text())
        self.c32 = next(c for c in self.v["fit"] if c["name"] == "21x32_on_11x16")["text"]

    def test_fits_and_sends_explicit_body(self):
        cl = FakeClient()
        r = asyncio.run(sc.send_to_panel(cl, "10.0.0.5", 11, 16, self.c32))
        self.assertTrue(r["ok"])
        host, cmd, body, extra = cl.calls[0]
        self.assertEqual((host, cmd, extra), ("10.0.0.5", "show_picture", {"fmt": 1}))
        pic = sc.parse_body(body, explicit_only=True)
        self.assertEqual((pic.w, pic.h, len(pic.frames)), (11, 16, 2))

    def test_wrong_size_never_sent(self):
        cl = FakeClient()
        with self.assertRaises(sc.ShareCodeError):
            asyncio.run(sc.send_to_panel(cl, "h", 11, 15, self.c32))
        self.assertEqual(cl.calls, [])

    def test_old_firmware(self):
        for cl in (FakeClient({"ok": False, "error": "unknown cmd", "v": 1}), FakeClient(exc=ConnectionResetError())):
            r = asyncio.run(sc.send_to_panel(cl, "h", 21, 32, self.c32))
            self.assertFalse(r["ok"])
            self.assertIn("firmware", r["error"])


if __name__ == "__main__":
    unittest.main()
