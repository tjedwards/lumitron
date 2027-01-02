"""Tests for lumitron_host.imagefile: PNG codec, Lumitron v1 carriers, gift art, fit rules, and fuzz limits."""

from __future__ import annotations

import os
import stat
import struct
import tempfile
import time
import unittest
import zlib
from pathlib import Path

from lumitron_host import imagefile as img
from lumitron_host import sharecode as sc


def _sample_rgb(w: int, h: int) -> bytes:
    out = bytearray(w * h * 3)
    o = 0
    for y in range(h):
        for x in range(w):
            out[o] = (x * 11 + y * 3) & 0xFF
            out[o + 1] = (y * 7 + 19) & 0xFF
            out[o + 2] = ((x ^ y) * 17 + 41) & 0xFF
            o += 3
    return bytes(out)


def _strip_chunks(png: bytes, drop: set[bytes]) -> bytes:
    """Rebuild a PNG dropping chunk types in ``drop``."""
    out = bytearray(png[:8])
    pos = 8
    while pos < len(png):
        n, typ = struct.unpack_from(">I4s", png, pos)
        chunk = png[pos:pos + 12 + n]
        pos += 12 + n
        if typ not in drop:
            out += chunk
    return bytes(out)


def _make_png(w: int, h: int, depth: int, ctype: int, scanlines: bytes,
              *, plte: bytes | None = None, trns: bytes | None = None,
              extra_chunks: list[tuple[bytes, bytes]] | None = None,
              comp: int = 0, filt: int = 0, interlace: int = 0) -> bytes:
    parts = [
        img.PNG_SIG,
        img._png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ctype, comp, filt, interlace)),
    ]
    if plte is not None:
        parts.append(img._png_chunk(b"PLTE", plte))
    if trns is not None:
        parts.append(img._png_chunk(b"tRNS", trns))
    if extra_chunks:
        for typ, body in extra_chunks:
            parts.append(img._png_chunk(typ, body))
    parts.append(img._png_chunk(b"IDAT", zlib.compress(scanlines, 9)))
    parts.append(img._png_chunk(b"IEND", b""))
    return b"".join(parts)


class RoundTripTests(unittest.TestCase):
    def test_all_styles_and_sizes_round_trip(self) -> None:
        for w, h in ((21, 32), (21, 31), (16, 16), (42, 64), (64, 64)):
            rgb = _sample_rgb(w, h)
            for style in ("plain1x", "plain10x", "sendable"):
                png = img.render_style(w, h, rgb, style, surprise=False)
                dec = img.decode_png_bytes(png, target_size=(w, h))
                self.assertEqual((dec.w, dec.h, dec.rgb, dec.surprise), (w, h, rgb, False), (w, h, style))
                want_carrier = "text" if style == "sendable" else "pixels"
                self.assertEqual(dec.carrier, want_carrier)

            # Surprise sendable round trip
            png_s = img.render_style(w, h, rgb, "sendable", surprise=True)
            dec_s = img.decode_png_bytes(png_s, target_size=(w, h))
            self.assertEqual((dec_s.w, dec_s.h, dec_s.rgb, dec_s.surprise, dec_s.carrier),
                             (w, h, rgb, True, "text"))

    def test_text_stripped_falls_back_to_data_strip(self) -> None:
        for surprise in (False, True):
            rgb = _sample_rgb(21, 32)
            png = img.render_style(21, 32, rgb, "sendable", surprise=surprise)
            no_text = _strip_chunks(png, {b"tEXt"})
            dec = img.decode_png_bytes(no_text, target_size=(21, 32))
            self.assertEqual((dec.w, dec.h, dec.rgb, dec.surprise, dec.carrier),
                             (21, 32, rgb, surprise, "strip"))

    def test_both_carriers_stripped_plain_upscale_works_and_surprise_refused(self) -> None:
        rgb = _sample_rgb(21, 32)
        # Plain 10x PNG (no text, no strip) decodes via integer upscale
        plain10 = img.render_style(21, 32, rgb, "plain10x")
        dec = img.decode_png_bytes(plain10, target_size=(21, 32))
        self.assertEqual((dec.w, dec.h, dec.rgb, dec.surprise, dec.carrier),
                         (21, 32, rgb, False, "pixels"))

        # Solid colour 32x32 upscaled x10 (320x320) still decodes to 32x32
        solid = bytes((10, 20, 30)) * (32 * 32)
        dec_solid = img.decode_png_bytes(img.render_style(32, 32, solid, "plain10x"), target_size=(32, 32))
        self.assertEqual((dec_solid.w, dec_solid.h, dec_solid.rgb), (32, 32, solid))

        # Sendable surprise with tEXt stripped AND strip trailer corrupted:
        # 210x324 is not a uniform integer upscale, so it is refused (never shows garbage)
        surp = _strip_chunks(img.render_style(21, 32, rgb, "sendable", surprise=True), {b"tEXt"})
        # Re-decode raw image, corrupt last 8 bytes (trailer), re-encode
        body = img.encode_body(21, 32, rgb, surprise=True)
        nw, nh, up = img.upscale_nn(21, 32, img.gift_art(21, 32), 10)
        srows, sbytes = img.encode_strip(body, nw)
        bad_strip = sbytes[:-8] + b"\x00" * 8
        broken = img.write_png(nw, nh + srows, up + bad_strip)
        with self.assertRaises(img.ImageFileError):
            img.decode_png_bytes(broken, target_size=(21, 32))

        # Non-uniform photo (210x320 gradient) is never point-sampled
        photo = bytearray(210 * 320 * 3)
        for i in range(0, len(photo), 3):
            photo[i] = (i // 3) & 0xFF
        with self.assertRaises(img.ImageFileError):
            img.decode_png_bytes(img.write_png(210, 320, bytes(photo)), target_size=(21, 32))

    def test_newer_version_stops_without_falling_through_to_pixels(self) -> None:
        rgb = _sample_rgb(21, 32)
        # Craft a valid-CRC version 2 body
        head = img.MAGIC + struct.pack("<BBBBB", 2, 0, 21, 32, 0) + rgb
        body_v2 = head + struct.pack("<I", zlib.crc32(head) & 0xFFFFFFFF)

        # In tEXt over a plain 21x32 image (which WOULD otherwise decode via pixels!)
        png_text = img.write_png(21, 32, rgb, text_chunks={
            img.TEXT_KEYWORD: img.encode_text_carrier(body_v2).encode("ascii"),
        })
        with self.assertRaises(img.ImageVersionError) as ctx:
            img.decode_png_bytes(png_text)
        self.assertIn("update the app", str(ctx.exception))

        # In strip with no tEXt
        nw, nh, up = img.upscale_nn(21, 32, rgb, 10)
        srows, sbytes = img.encode_strip(body_v2, nw)
        png_strip = img.write_png(nw, nh + srows, up + sbytes)
        with self.assertRaises(img.ImageVersionError) as ctx2:
            img.decode_png_bytes(png_strip)
        self.assertIn("update the app", str(ctx2.exception))


class CodecFormatsTests(unittest.TestCase):
    def test_palette_pngs_1_2_4_8_bit_and_trns(self) -> None:
        # 4x2 image using 2 colours (0 and 1)
        pal = bytes((255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 0))
        want = bytes((255, 0, 0, 0, 255, 0, 255, 0, 0, 0, 255, 0)) * 2
        # 1-bit: 0101_0000 = 0x50 per row
        p1 = _make_png(4, 2, 1, 3, b"\x00\x50\x00\x50", plte=pal)
        self.assertEqual(img.decode_png_bytes(p1).rgb, want)
        # 2-bit: 00_01_00_01 = 0x11 per row
        p2 = _make_png(4, 2, 2, 3, b"\x00\x11\x00\x11", plte=pal)
        self.assertEqual(img.decode_png_bytes(p2).rgb, want)
        # 4-bit: 0x01, 0x01 per row
        p4 = _make_png(4, 2, 4, 3, b"\x00\x01\x01\x00\x01\x01", plte=pal)
        self.assertEqual(img.decode_png_bytes(p4).rgb, want)
        # 8-bit + tRNS (index 0 has alpha 128 -> red becomes ~128)
        p8 = _make_png(4, 2, 8, 3, b"\x00\x00\x01\x00\x01\x00\x00\x01\x00\x01", plte=pal, trns=b"\x80\xff")
        dec8 = img.decode_png_bytes(p8)
        self.assertEqual(dec8.rgb[:6], bytes((128, 0, 0, 0, 255, 0)))

    def test_rgba_composited_over_black(self) -> None:
        # 2x1 RGBA: (200, 100, 50, 128) and (255, 255, 255, 0)
        scan = b"\x00" + bytes((200, 100, 50, 128, 255, 255, 255, 0))
        png = _make_png(2, 1, 8, 6, scan)
        dec = img.decode_png_bytes(png)
        self.assertEqual(dec.rgb, bytes(((200 * 128 + 127) // 255, (100 * 128 + 127) // 255, (50 * 128 + 127) // 255, 0, 0, 0)))

    def test_all_png_filters(self) -> None:
        # 3x2 RGB image with known values
        r0 = bytes((10, 20, 30, 40, 50, 60, 70, 80, 90))
        r1 = bytes((15, 25, 35, 55, 65, 75, 95, 105, 115))
        expected = r0 + r1
        # Filter 1 (Sub) on row 0, Filter 2 (Up) on row 1
        f1_r0 = bytes((1,)) + r0[:3] + bytes((r0[i] - r0[i - 3]) & 0xFF for i in range(3, 9))
        f2_r1 = bytes((2,)) + bytes((r1[i] - r0[i]) & 0xFF for i in range(9))
        self.assertEqual(img.decode_png_bytes(_make_png(3, 2, 8, 2, f1_r0 + f2_r1)).rgb, expected)
        # Filter 3 (Avg) on row 0, Filter 4 (Paeth) on row 1
        f3_r0 = bytearray([3])
        for i in range(9):
            a = r0[i - 3] if i >= 3 else 0
            f3_r0.append((r0[i] - (a >> 1)) & 0xFF)
        f4_r1 = bytearray([4])
        for i in range(9):
            a = r1[i - 3] if i >= 3 else 0
            b = r0[i]
            c = r0[i - 3] if i >= 3 else 0
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
            f4_r1.append((r1[i] - pred) & 0xFF)
        self.assertEqual(img.decode_png_bytes(_make_png(3, 2, 8, 2, bytes(f3_r0) + bytes(f4_r1))).rgb, expected)


class FitTests(unittest.TestCase):
    def test_fit_rgb_rules(self) -> None:
        rgb_31 = _sample_rgb(21, 31)
        rgb_32 = _sample_rgb(21, 32)
        # Exact
        self.assertEqual(img.fit_rgb(21, 32, rgb_32, 21, 32), rgb_32)
        # 21x32 -> 21x31 drops bottom row
        self.assertEqual(img.fit_rgb(21, 32, rgb_32, 21, 31), rgb_32[:21 * 31 * 3])
        # 21x31 -> 21x32 pads black bottom row
        padded = img.fit_rgb(21, 31, rgb_31, 21, 32)
        self.assertEqual(len(padded), 21 * 32 * 3)
        self.assertEqual(padded[:21 * 31 * 3], rgb_31)
        self.assertEqual(padded[21 * 31 * 3:], b"\x00" * (21 * 3))
        # /2 downsample (42x64 -> 21x32)
        rgb_big = _sample_rgb(42, 64)
        half = img.fit_rgb(42, 64, rgb_big, 21, 32)
        self.assertEqual(len(half), 21 * 32 * 3)
        self.assertEqual(half[:3], rgb_big[:3])
        self.assertEqual(half[3:6], rgb_big[6:9])
        # 32x21 -> 31x21 drops rightmost column; 31x21 -> 32x21 pads black rightmost column
        rgb_32l = _sample_rgb(32, 21)
        trimmed_l = img.fit_rgb(32, 21, rgb_32l, 31, 21)
        self.assertEqual(len(trimmed_l), 31 * 21 * 3)
        self.assertEqual(trimmed_l[:31 * 3], rgb_32l[:31 * 3])
        padded_l = img.fit_rgb(31, 21, trimmed_l, 32, 21)
        self.assertEqual(len(padded_l), 32 * 21 * 3)
        self.assertEqual(padded_l[31 * 3:32 * 3], b"\x00\x00\x00")
        # Rotated mismatch mentions portrait/landscape
        with self.assertRaises(img.ImageFileError) as ctx_rot:
            img.fit_rgb(21, 32, rgb_32, 32, 21)
        self.assertIn("portrait", str(ctx_rot.exception))
        self.assertIn("landscape", str(ctx_rot.exception))
        # Never upscales or mismatches
        with self.assertRaises(img.ImageFileError) as ctx:
            img.fit_rgb(16, 16, _sample_rgb(16, 16), 21, 32)
        self.assertIn("16×16", str(ctx.exception))


class FuzzAndLimitsTests(unittest.TestCase):
    def test_malformed_chunks_crcs_and_headers(self) -> None:
        good = img.write_png(4, 4, _sample_rgb(4, 4))
        cases: list[tuple[str, bytes]] = [
            ("empty", b""),
            ("bad_sig", b"NOTAPNG!" + good[8:]),
            ("truncated_chunk", good[:-5]),
            ("trailing_after_iend", good + b"\x00"),
            ("bad_crc_ihdr", good[:29] + bytes([good[29] ^ 1]) + good[30:]),
            ("bad_crc_iend", good[:-1] + bytes([good[-1] ^ 1])),
            ("ihdr_not_first", img.PNG_SIG + img._png_chunk(b"tEXt", b"a\x00b") + good[8:]),
            ("non_empty_iend", good[:-12] + img._png_chunk(b"IEND", b"x")),
            ("unknown_critical", _make_png(2, 2, 8, 2, b"\x00" + b"\x00" * 6 + b"\x00" + b"\x00" * 6,
                                           extra_chunks=[(b"CRIT", b"123")])),
            ("bad_comp", _make_png(2, 2, 8, 2, b"\x00" * 14, comp=1)),
            ("bad_filt", _make_png(2, 2, 8, 2, b"\x00" * 14, filt=1)),
            ("interlaced", _make_png(2, 2, 8, 2, b"\x00" * 14, interlace=1)),
            ("huge_ihdr_dim", _make_png(2000, 10, 8, 2, b"\x00")),
            ("huge_ihdr_pixels", _make_png(1024, 1024, 8, 2, b"\x00")),
            ("too_many_non_idat", _make_png(2, 2, 8, 2, b"\x00" * 14,
                                            extra_chunks=[(b"tEXt", b"k\x00v")] * 70)),
            ("missing_plte", _make_png(2, 2, 8, 3, b"\x00\x00\x00\x00\x00\x00")),
            ("bad_filter_byte", _make_png(2, 2, 8, 2, b"\x09" + b"\x00" * 6 + b"\x00" + b"\x00" * 6)),
        ]
        for label, blob in cases:
            with self.subTest(label=label):
                with self.assertRaises(img.ImageFileError):
                    img.decode_png_bytes(blob)

    def test_zlib_bombs_bounded_in_time_and_memory(self) -> None:
        bomb = zlib.compress(b"\x00" * (10 * 1024 * 1024), 9)
        self.assertLess(len(bomb), 15_000)

        # 1) Zlib bomb inside IDAT
        png_idat_bomb = (
            img.PNG_SIG
            + img._png_chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + img._png_chunk(b"IDAT", bomb)
            + img._png_chunk(b"IEND", b"")
        )
        t0 = time.monotonic()
        with self.assertRaises(img.ImageFileError):
            img.decode_png_bytes(png_idat_bomb)
        self.assertLess(time.monotonic() - t0, 1.0)

        # 2) Zlib bomb inside tEXt Lumitron
        txt_bomb = ("LMTI:" + sc.b64url_encode(bomb)).encode("ascii")
        png_txt_bomb = img.write_png(4, 4, _sample_rgb(4, 4), text_chunks={img.TEXT_KEYWORD: txt_bomb})
        t0 = time.monotonic()
        # Invalid tEXt is logged and ignored; here the pixels are valid 4x4 so it falls through cleanly without OOM
        dec = img.decode_png_bytes(png_txt_bomb)
        self.assertEqual(dec.carrier, "pixels")
        self.assertLess(time.monotonic() - t0, 1.0)
        # Direct decode_text_carrier rejects the bomb
        with self.assertRaises(img.ImageFileError):
            img.decode_text_carrier(txt_bomb.decode("ascii"))

    def test_body_validation_bad_flags_version_length_crc_base64(self) -> None:
        rgb = _sample_rgb(4, 4)
        good_body = img.encode_body(4, 4, rgb)
        # Bad CRC
        with self.assertRaises(img.ImageFileError):
            img.decode_body(good_body[:-1] + bytes([good_body[-1] ^ 0xFF]))
        # Version 0
        b0 = img.MAGIC + struct.pack("<BBBBB", 0, 0, 4, 4, 0) + rgb
        b0 += struct.pack("<I", zlib.crc32(b0) & 0xFFFFFFFF)
        with self.assertRaises(img.ImageFileError):
            img.decode_body(b0)
        # Unknown flag bit
        bf = img.MAGIC + struct.pack("<BBBBB", 1, 2, 4, 4, 0) + rgb
        bf += struct.pack("<I", zlib.crc32(bf) & 0xFFFFFFFF)
        with self.assertRaises(img.ImageFileError):
            img.decode_body(bf)
        # Unknown pixfmt
        bp = img.MAGIC + struct.pack("<BBBBB", 1, 0, 4, 4, 1) + rgb
        bp += struct.pack("<I", zlib.crc32(bp) & 0xFFFFFFFF)
        with self.assertRaises(img.ImageFileError):
            img.decode_body(bp)
        # Wrong length
        bl = img.MAGIC + struct.pack("<BBBBB", 1, 0, 4, 4, 0) + rgb[:-3]
        bl += struct.pack("<I", zlib.crc32(bl) & 0xFFFFFFFF)
        with self.assertRaises(img.ImageFileError):
            img.decode_body(bl)
        # Bad base64 (padding / invalid chars / bad trailing bits)
        for bad in ("LMTI:abc=", "LMTI:not!valid", "LMTI:AB"):
            with self.assertRaises(img.ImageFileError):
                img.decode_text_carrier(bad)

    def test_file_size_limit_and_fifo_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            big = Path(tmp) / "big.png"
            big.write_bytes(img.PNG_SIG + b"\x00" * (img.MAX_PNG_BYTES + 10))
            with self.assertRaises(img.ImageFileError):
                img.read_png_file(big)
            if hasattr(os, "mkfifo"):
                fifo = Path(tmp) / "pipe.png"
                os.mkfifo(fifo)
                t0 = time.monotonic()
                with self.assertRaises(img.ImageFileError):
                    img.read_png_file(fifo)
                self.assertLess(time.monotonic() - t0, 1.0)


if __name__ == "__main__":
    unittest.main()
