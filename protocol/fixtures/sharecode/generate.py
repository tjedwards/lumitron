#!/usr/bin/env python3
"""Rebuild vectors.json (SHARECODE.md section 9).

    python3 protocol/fixtures/sharecode/generate.py          # rewrite vectors.json
    python3 protocol/fixtures/sharecode/generate.py --check  # exit 1 if it would change

(--check compares zlib output byte for byte, so it can differ under another zlib build, e.g. zlib-ng.)

The expected values of the `valid` and `fit` cases come from the pictures built here, not from
decoding, and the `invalid` codes are assembled byte by byte, so a decoder bug cannot hide in the
fixture. Only stdlib (zlib, struct) is used to assemble the bytes; base64url is done locally.
"""

from __future__ import annotations

import json
import struct
import sys
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "vectors.json"
B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"

VGA16 = ("000000 0000aa 00aa00 00aaaa aa0000 aa00aa aa5500 aaaaaa "
         "555555 5555ff 55ff55 55ffff ff5555 ff55ff ffff55 ffffff").split()
GRAY16 = ["%02x%02x%02x" % (17 * i, 17 * i, 17 * i) for i in range(16)]
BUILTIN = {0: VGA16, 1: GRAY16}


def b64(b: bytes) -> str:
    out = []
    for i in range(0, len(b), 3):
        chunk = b[i:i + 3]
        n = int.from_bytes(chunk + b"\0" * (3 - len(chunk)), "big")
        out.append("".join(B64[(n >> s) & 63] for s in (18, 12, 6, 0))[:len(chunk) + 1])
    return "".join(out)


def pack(idx: list[int]) -> bytes:
    out = bytearray((len(idx) + 1) // 2)
    for i, v in enumerate(idx):
        out[i >> 1] |= (v << 4) if i % 2 == 0 else v
    return bytes(out)


def body(w, h, frames, loops=0, delay=0, palette=None, builtin=None, pal_byte=None, raw_frames=None):
    """frames: list of index lists. palette: list of 'rrggbb'. Returns the body bytes."""
    if pal_byte is None:
        pal_byte = (0x80 | builtin) if builtin is not None else len(palette)
    entries = b"" if builtin is not None or palette is None else b"".join(bytes.fromhex(c) for c in palette)
    px = raw_frames if raw_frames is not None else b"".join(pack(f) for f in frames)
    return struct.pack("<BBBBHB", w, h, len(frames) if raw_frames is None else frames, loops, delay, pal_byte) + entries + px


def code(b: bytes, version=1, level=9) -> str:
    return b64(bytes([version]) + zlib.compress(b, level))


def expect(w, h, frames, loops, delay, palette):
    return {"w": w, "h": h, "frames": len(frames), "loops": loops, "delay_ms": delay,
            "palette": list(palette), "frames_hex": [pack(f).hex() for f in frames]}


def pattern(w, h, k=0, n=16):
    return [((x + 2 * y + k) % n) for y in range(h) for x in range(w)]


def main() -> int:
    valid, invalid, fit = [], [], []

    def ok(name, text, w, h, frames, loops=0, delay=0, palette=None):
        valid.append({"name": name, "text": text, **expect(w, h, frames, loops, delay, palette)})

    def bad(name, text, why):
        invalid.append({"name": name, "text": text, "why": why})

    # --- valid -----------------------------------------------------------------------------
    f1 = [[0]]
    c_min = code(body(1, 1, f1, builtin=0))
    ok("min_1x1_vga16", c_min, 1, 1, f1, palette=VGA16)
    pal3 = ["ff0000", "00ff00", "0000ff"]
    heart = [0, 1, 0, 1, 0,
             1, 2, 1, 2, 1,
             1, 2, 2, 2, 1,
             0, 1, 2, 1, 0,
             0, 0, 1, 0, 0]
    c_heart = code(body(5, 5, [heart], palette=pal3))
    ok("heart_5x5_explicit3", c_heart, 5, 5, [heart], palette=pal3)
    ok("link_form", "https://tjedwards.github.io/lumitron/p#" + c_heart, 5, 5, [heart], palette=pal3)
    ok("link_form_slash", "https://tjedwards.github.io/lumitron/p/#" + c_heart, 5, 5, [heart], palette=pal3)
    ok("link_form_index", "https://tjedwards.github.io/lumitron/p/index.html#" + c_heart, 5, 5, [heart], palette=pal3)
    ok("link_form_query_case", "HTTPS://TJEdwards.GitHub.io/lumitron/p?fbclid=xyz#" + c_heart, 5, 5, [heart], palette=pal3)
    ok("link_form_http_fork", "http://example.org/p#" + c_heart, 5, 5, [heart], palette=pal3)
    ok("app_link", "lumitron://p/" + c_heart, 5, 5, [heart], palette=pal3)
    ok("app_link_trailing_slash", "LUMITRON://p/" + c_heart + "/", 5, 5, [heart], palette=pal3)
    wrapped = "  https://tjedwards.github.io/lumitron/p#" + c_heart[:10] + "\r\n" + c_heart[10:20] + "\t" + c_heart[20:] + "\n"
    ok("wrapped_whitespace", wrapped, 5, 5, [heart], palette=pal3)
    g = pattern(4, 4)
    ok("gray16_4x4", code(body(4, 4, [g], builtin=1)), 4, 4, [g], palette=GRAY16)
    pal16 = ["%02x%02x%02x" % (i * 16, 255 - i * 16, (i * 37) % 256) for i in range(16)]
    a = pattern(11, 16)
    ok("explicit16_11x16", code(body(11, 16, [a], palette=pal16)), 11, 16, [a], palette=pal16)
    pal1 = ["123456"]
    z = [0] * 6
    ok("explicit1_3x2_stored", code(body(3, 2, [z], palette=pal1), level=0), 3, 2, [z], palette=pal1)
    anim = [pattern(21, 31, k) for k in range(3)]   # odd w*h: each frame byte-aligned, pad nibble 0
    ok("anim_21x31_3f", code(body(21, 31, anim, 2, 120, builtin=0)), 21, 31, anim, 2, 120, VGA16)
    anim32 = [pattern(21, 32, k) for k in range(32)]
    ok("anim_21x32_32f_default_loops", code(body(21, 32, anim32, 0, 20, builtin=0)), 21, 32, anim32, 0, 20, VGA16)
    # exactly 16384-byte body: 33x62 = 2046 px -> 1023 B/frame; 16 frames + 7 + 3*3 = 16384
    pal3b = ["000000", "808080", "ffffff"]
    mx = [pattern(33, 62, k, 3) for k in range(16)]
    b_max = body(33, 62, mx, 1, 50, palette=pal3b)
    assert len(b_max) == 16384, len(b_max)
    ok("max_body_16384", code(b_max), 33, 62, mx, 1, 50, pal3b)

    # --- invalid ----------------------------------------------------------------------------
    good = body(5, 5, [heart], palette=pal3)
    z_good = zlib.compress(good, 9)
    bad("empty", "", "empty <data>")
    bad("only_whitespace", " \r\n\t ", "empty <data>")
    bad("raw_input_cap", c_heart + " " * 32769, "input over 32768 chars before stripping")
    bad("data_cap", "A" * 22004, "<data> over 22000 chars")
    bad("padding", c_heart + "=" * ((-len(c_heart)) % 4 or 4), "'=' not allowed")
    bad("plus_slash", c_heart[:-2] + "+/", "standard base64 alphabet")
    bad("len_mod4_1", c_heart + "A" * ((1 - len(c_heart)) % 4), "length 1 mod 4")
    raw2 = bytes([1]) + z_good
    while len(raw2) % 3 != 1:   # make the encoding length 2 mod 4
        raw2 += b"\0"
    s2 = b64(raw2)
    bad("trailing_bits_mod2", s2[:-1] + B64[B64.index(s2[-1]) | 1], "non-zero unused bits (len 2 mod 4)")
    raw3 = bytes([1]) + z_good
    while len(raw3) % 3 != 2:
        raw3 += b"\0"
    s3 = b64(raw3)
    bad("trailing_bits_mod3", s3[:-1] + B64[B64.index(s3[-1]) | 1], "non-zero unused bits (len 3 mod 4)")
    bad("vertical_tab", c_heart[:5] + "\x0b" + c_heart[5:], "only SP/HT/CR/LF are stripped")
    bad("nbsp", c_heart[:5] + " " + c_heart[5:], "only SP/HT/CR/LF are stripped")
    bad("javascript_scheme", "javascript://x/p#" + c_heart, "only http(s) links")
    bad("text_before_link", "look https://tjedwards.github.io/lumitron/p#" + c_heart, "prefix collapses into the scheme")
    bad("wrong_path", "https://tjedwards.github.io/lumitron/q#" + c_heart, "path must end in /p")
    bad("uppercase_path", "https://tjedwards.github.io/lumitron/P#" + c_heart, "path is case-sensitive")
    bad("no_host", "https:///p#" + c_heart, "empty host")
    bad("percent_encoded", "https://x.org/p#" + c_heart[:4] + "%41" + c_heart[4:], "no percent-decoding")
    bad("version_0", b64(bytes([0]) + z_good), "unknown version 0")
    bad("version_2", b64(bytes([2]) + z_good), "unknown version 2")
    bad("version_only", b64(bytes([1])), "no zlib stream")
    zd = bytearray(z_good)
    zd[1] |= 0x20
    zd[1] = (zd[1] & 0xE0) | (31 - ((zd[0] << 8) | (zd[1] & 0xE0)) % 31) % 31
    bad("fdict", b64(bytes([1]) + bytes(zd)), "preset dictionary flag")
    zc = bytearray(z_good)
    zc[1] ^= 0x01
    bad("bad_fcheck", b64(bytes([1]) + bytes(zc)), "header check")
    zm = bytearray(z_good)
    zm[0] = (zm[0] & 0xF0) | 0x07
    zm[1] = (zm[1] & 0xE0) | (31 - ((zm[0] << 8) | (zm[1] & 0xE0)) % 31) % 31
    bad("cm_not_deflate", b64(bytes([1]) + bytes(zm)), "compression method 7")
    zw = bytearray(z_good)
    zw[0] = 0x88
    zw[1] = (zw[1] & 0xE0) | (31 - ((zw[0] << 8) | (zw[1] & 0xE0)) % 31) % 31
    bad("window_64k", b64(bytes([1]) + bytes(zw)), "CINFO 8")
    bad("truncated_no_adler", b64(bytes([1]) + z_good[:-4]), "missing Adler-32")
    bad("truncated_deflate", b64(bytes([1]) + z_good[:len(z_good) // 2]), "deflate cut short")
    za = bytearray(z_good)
    za[-1] ^= 0xFF
    bad("bad_adler", b64(bytes([1]) + bytes(za)), "checksum mismatch")
    bad("trailing_zero", b64(bytes([1]) + z_good + b"\0"), "byte after the Adler-32")
    bad("trailing_adler_copy", b64(bytes([1]) + z_good + b"\0" + z_good[-4:]), "junk ending in a copy of the Adler-32")
    bad("bomb_16385", code(b"\0" * 16385), "body over 16384 bytes")
    bad("bomb_100k", code(b"\0" * 100000), "body far over 16384 bytes")
    bad("body_short", code(bytes([5, 5, 1, 0, 0, 0])), "body under 7 bytes")
    bad("w0", code(body(0, 5, [[]], palette=pal3)), "w = 0")
    bad("w65", code(body(65, 1, [[0] * 65], palette=pal3)), "w = 65")
    bad("h65", code(body(1, 65, [[0] * 65], palette=pal3)), "h = 65")
    bad("frames0", code(body(2, 2, 0, palette=pal3, raw_frames=b"")), "frames = 0")
    bad("frames33", code(body(1, 1, 33, 1, 100, palette=pal3, raw_frames=b"\0" * 33)), "frames = 33")
    bad("still_loops1", code(body(5, 5, [heart], 1, 0, palette=pal3)), "still with loops")
    bad("still_delay", code(body(5, 5, [heart], 0, 20, palette=pal3)), "still with delay")
    two = [heart, heart]
    bad("anim_delay0", code(body(5, 5, two, 0, 0, palette=pal3)), "animation delay 0")
    bad("anim_delay19", code(body(5, 5, two, 0, 19, palette=pal3)), "animation delay 19")
    bad("anim_delay10001", code(body(5, 5, two, 0, 10001, palette=pal3)), "animation delay 10001")
    bad("pal0", code(body(1, 1, [[0]], pal_byte=0)), "pal = 0")
    bad("pal17", code(body(1, 1, [[0]], palette=["000000"] * 17)), "pal = 0x11")
    bad("pal_builtin_unknown", code(body(1, 1, [[0]], pal_byte=0x82, palette=[])), "built-in id 2")
    bad("pal_0x40", code(body(1, 1, [[0]], pal_byte=0x40, palette=[])), "pal = 0x40")
    bad("index_eq_pal", code(body(5, 5, [[3] + heart[1:]], palette=pal3)), "index 3 with 3 colours")
    f1b = pack(heart)
    bad("pad_nibble_f0", code(body(5, 5, 1, palette=pal3, raw_frames=f1b[:-1] + bytes([f1b[-1] | 1]))),
        "non-zero pad nibble, frame 0")
    bad("pad_nibble_f1", code(body(5, 5, 2, 0, 100, palette=pal3, raw_frames=f1b + f1b[:-1] + bytes([f1b[-1] | 2]))),
        "non-zero pad nibble, frame 1")
    bad("extra_byte", code(good + b"\0"), "body one byte long")
    bad("missing_byte", code(good[:-1]), "body one byte short")

    # --- fit --------------------------------------------------------------------------------
    def fit_case(name, text, panel, result):
        fit.append({"name": name, "text": text, "panel": list(panel), "result": result})

    p32 = [pattern(21, 32, k) for k in range(2)]
    c32 = code(body(21, 32, p32, 0, 100, builtin=0))
    fit_case("21x32_on_21x32", c32, (21, 32), {"w": 21, "h": 32, "palette": VGA16, "frames_hex": [pack(f).hex() for f in p32]})
    fit_case("21x32_on_21x31", c32, (21, 31),
             {"w": 21, "h": 31, "palette": VGA16, "frames_hex": [pack(f[:21 * 31]).hex() for f in p32]})
    half = [[f[(2 * y) * 21 + 2 * x] for y in range(16) for x in range(11)] for f in p32]
    fit_case("21x32_on_11x16", c32, (11, 16), {"w": 11, "h": 16, "palette": VGA16, "frames_hex": [pack(f).hex() for f in half]})
    pdark = ["404040", "ff0000", "101010", "101010", "ffffff"]   # darkest: index 2 (tie with 3 -> lowest)
    p31 = [pattern(21, 31, k, 5) for k in range(2)]
    c31 = code(body(21, 31, p31, 3, 200, palette=pdark))
    fit_case("21x31_on_21x32_darkest", c31, (21, 32),
             {"w": 21, "h": 32, "palette": pdark, "frames_hex": [pack(f + [2] * 21).hex() for f in p31]})
    half31 = [[f[(2 * y) * 21 + 2 * x] for y in range(16) for x in range(11)] for f in p31]
    fit_case("21x31_on_11x16", c31, (11, 16), {"w": 11, "h": 16, "palette": pdark, "frames_hex": [pack(f).hex() for f in half31]})
    g31 = pattern(21, 31, 0)
    cg = code(body(21, 31, [g31], builtin=1))
    fit_case("21x31_gray16_on_21x32", cg, (21, 32),
             {"w": 21, "h": 32, "palette": GRAY16, "frames_hex": [pack(g31 + [0] * 21).hex()]})
    p22 = pattern(22, 32, 1)
    fit_case("22x32_on_11x16", code(body(22, 32, [p22], builtin=0)), (11, 16),
             {"w": 11, "h": 16, "palette": VGA16,
              "frames_hex": [pack([p22[(2 * y) * 22 + 2 * x] for y in range(16) for x in range(11)]).hex()]})
    c11 = code(body(11, 16, [a], palette=pal16))
    fit_case("11x16_on_11x16", c11, (11, 16), {"w": 11, "h": 16, "palette": pal16, "frames_hex": [pack(a).hex()]})
    fit_case("11x16_on_21x31_rejected", c11, (21, 31), None)
    fit_case("11x17_on_11x16_rejected", code(body(11, 17, [pattern(11, 17)], builtin=0)), (11, 16), None)
    fit_case("20x32_on_11x16_rejected", code(body(20, 32, [pattern(20, 32)], builtin=0)), (11, 16), None)
    fit_case("21x32_on_11x15_rejected", c32, (11, 15), None)

    doc = {"format": 1, "generated_by": "protocol/fixtures/sharecode/generate.py",
           "valid": valid, "invalid": invalid, "fit": fit}
    text = json.dumps(doc, indent=1) + "\n"
    if "--check" in sys.argv:
        same = OUT.exists() and OUT.read_text() == text
        print("vectors.json up to date" if same else "vectors.json is stale: run generate.py")
        return 0 if same else 1
    OUT.write_text(text)
    print(f"wrote {OUT} ({len(valid)} valid, {len(invalid)} invalid, {len(fit)} fit)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
