"""Lumitron image files (format 1): pure-stdlib PNG codec, payload carriers, gift art and fit rules.

Used by the daemon for recent mirror captures and sendable PNGs (docs/capture-shares-plan.md).
Zero third-party dependencies (no Pillow, no numpy) so it runs in both the daemon venv and frozen builds.

Payload binary body (little-endian):
    0..4      magic "LMTI"
    4         version = 1   (0: corrupt; >1: "made by a newer Lumitron, update the app")
    5         flags         (bit 0: surprise; all other bits must be 0 in v1)
    6         w             (1..64)
    7         h             (1..64)
    8         pixfmt        (0 = sRGB888, top row first)
    9..9+3wh  pixels
    end-4..   CRC-32 of bytes 0..end-4

Carriers emitted by ``render_style(..., "sendable")`` (and tried in this order on read):
    1. ``tEXt`` chunk with keyword ``Lumitron`` and text ``LMTI:<base64url(zlib(body))>``
    2. Bottom data strip: raw body + zero padding XOR'd with counter-mode SHA-256 keystream,
       followed by an 8-byte trailer ``LMTS`` + ``u16le len`` + ``u16le rows`` XOR'd with a
       fixed trailer mask so the reader decodes the trailer first in O(1).
    3. Fallback for plain (non-surprise) PNGs: exact panel size (<= 64x64) or exact integer
       upscale where every k x k block has one uniform colour.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import stat
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import sharecode as sc

logger = logging.getLogger("lumitron_host.imagefile")

PNG_SIG = b"\x89PNG\r\n\x1a\n"
MAGIC = b"LMTI"
STRIP_MAGIC = b"LMTS"
VERSION = 1
FLAG_SURPRISE = 1
PIXFMT_SRGB888 = 0

MAX_DIM = 64
BODY_HEADER_LEN = 9
BODY_CRC_LEN = 4
MAX_BODY = BODY_HEADER_LEN + 3 * MAX_DIM * MAX_DIM + BODY_CRC_LEN  # 12301 B

TEXT_KEYWORD = b"Lumitron"
TEXT_PREFIX = "LMTI:"
MAX_TEXT_CHARS = 17_000

MAX_PNG_BYTES = 2 * 1024 * 1024
MAX_CHUNKS = 1024
MAX_NON_IDAT_CHUNKS = 64
MAX_PNG_DIM = 1024
MAX_PNG_PIXELS = 524_288

_CRITICAL_KNOWN = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND"})
_TRAILER_MASK = hashlib.sha256(b"lumitron-strip-trailer").digest()[:8]


class ImageFileError(ValueError):
    """Not a valid Lumitron PNG (or does not fit the panel)."""


class ImageVersionError(ImageFileError):
    """Valid Lumitron carrier whose version is newer than this app understands."""


@dataclass(frozen=True)
class DecodedImage:
    w: int
    h: int
    rgb: bytes
    surprise: bool = False
    carrier: str = "pixels"  # "text" | "strip" | "pixels"


# --------------------------------------------------------------------------- body


def encode_body(w: int, h: int, rgb: bytes, *, surprise: bool = False) -> bytes:
    if not (1 <= w <= MAX_DIM and 1 <= h <= MAX_DIM):
        raise ImageFileError(f"bad image size {w}x{h}")
    if len(rgb) != 3 * w * h:
        raise ImageFileError(f"bad RGB buffer length {len(rgb)} for {w}x{h}")
    flags = FLAG_SURPRISE if surprise else 0
    head = MAGIC + struct.pack("<BBBBB", VERSION, flags, w, h, PIXFMT_SRGB888)
    core = head + rgb
    crc = zlib.crc32(core) & 0xFFFFFFFF
    return core + struct.pack("<I", crc)


def decode_body(body: bytes, *, carrier: str = "text") -> DecodedImage:
    if len(body) > MAX_BODY or len(body) < BODY_HEADER_LEN + BODY_CRC_LEN:
        raise ImageFileError("bad Lumitron image length")
    if body[:4] != MAGIC:
        raise ImageFileError("bad Lumitron image magic")
    ver, flags, w, h, pixfmt = struct.unpack_from("<BBBBB", body, 4)
    if ver == 0:
        raise ImageFileError("corrupt Lumitron image (version 0)")
    if ver > VERSION:
        raise ImageVersionError("made by a newer Lumitron, update the app")
    if flags & ~FLAG_SURPRISE:
        raise ImageFileError("unsupported Lumitron image flags")
    if not (1 <= w <= MAX_DIM and 1 <= h <= MAX_DIM):
        raise ImageFileError(f"bad Lumitron image size {w}x{h}")
    if pixfmt != PIXFMT_SRGB888:
        raise ImageFileError(f"unsupported pixel format {pixfmt}")
    want_len = BODY_HEADER_LEN + 3 * w * h + BODY_CRC_LEN
    if len(body) != want_len:
        raise ImageFileError("bad Lumitron image length")
    got_crc = struct.unpack_from("<I", body, len(body) - 4)[0]
    want_crc = zlib.crc32(body[:-4]) & 0xFFFFFFFF
    if got_crc != want_crc:
        raise ImageFileError("Lumitron image checksum mismatch")
    return DecodedImage(w=w, h=h, rgb=bytes(body[BODY_HEADER_LEN:-4]), surprise=bool(flags & FLAG_SURPRISE), carrier=carrier)


# --------------------------------------------------------------------------- carriers


def encode_text_carrier(body: bytes) -> str:
    return TEXT_PREFIX + sc.b64url_encode(zlib.compress(body, 9))


def decode_text_carrier(text: str) -> DecodedImage:
    if len(text) > MAX_TEXT_CHARS:
        raise ImageFileError("Lumitron metadata too long")
    if not text.startswith(TEXT_PREFIX):
        raise ImageFileError("missing LMTI prefix")
    data = text[len(TEXT_PREFIX):]
    if not data:
        raise ImageFileError("empty LMTI payload")
    try:
        compressed = sc.b64url_decode(data)
        body = sc.inflate_bounded(compressed, limit=MAX_BODY)
    except sc.ShareCodeError as e:
        raise ImageFileError(str(e)) from None
    return decode_body(body, carrier="text")


def _strip_keystream(nbytes: int) -> bytes:
    if nbytes <= 0:
        return b""
    blocks = (nbytes + 31) // 32
    chunks = [hashlib.sha256(b"lumitron-strip" + struct.pack("<I", i)).digest() for i in range(blocks)]
    return b"".join(chunks)[:nbytes]


def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def encode_strip(body: bytes, width: int) -> tuple[int, bytes]:
    """Encode ``body`` into bottom static strip rows for an image of pixel width ``width``.
    Returns ``(strip_rows, strip_rgb_bytes)``."""
    if width < 1:
        raise ImageFileError("bad image width")
    row_bytes = width * 3
    strip_rows = (len(body) + 8 + row_bytes - 1) // row_bytes
    total = strip_rows * row_bytes
    data_len = total - 8
    plain_data = body + b"\x00" * (data_len - len(body))
    trailer = STRIP_MAGIC + struct.pack("<HH", len(body), strip_rows)
    masked_data = _xor(plain_data, _strip_keystream(data_len))
    masked_trailer = _xor(trailer, _TRAILER_MASK)
    return strip_rows, masked_data + masked_trailer


def decode_strip(width: int, height: int, rgb: bytes) -> DecodedImage | None:
    """Try to decode a Lumitron data strip at the bottom of ``rgb``.
    Returns ``DecodedImage``, ``None`` if no valid strip is present, or raises ``ImageVersionError``."""
    row_bytes = width * 3
    if height < 2 or len(rgb) != height * row_bytes or len(rgb) < 8:
        return None
    trailer = _xor(rgb[-8:], _TRAILER_MASK)
    if trailer[:4] != STRIP_MAGIC:
        return None
    body_len, strip_rows = struct.unpack_from("<HH", trailer, 4)
    if not (1 <= strip_rows < height):
        return None
    if not (BODY_HEADER_LEN + BODY_CRC_LEN <= body_len <= MAX_BODY):
        return None
    expected_rows = (body_len + 8 + row_bytes - 1) // row_bytes
    if strip_rows != expected_rows:
        return None
    strip_start = (height - strip_rows) * row_bytes
    data_end = height * row_bytes - 8
    if data_end - strip_start < body_len:
        return None
    body = _xor(rgb[strip_start:strip_start + body_len], _strip_keystream(body_len))
    try:
        return decode_body(body, carrier="strip")
    except ImageVersionError:
        raise
    except ImageFileError:
        return None


# --------------------------------------------------------------------------- PNG codec


def _png_chunk(typ: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(typ + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", crc)


def write_png(w: int, h: int, rgb: bytes, *, text_chunks: dict[bytes, bytes] | None = None) -> bytes:
    """Write an 8-bit RGB PNG (colour type 2, non-interlaced) with optional tEXt chunks."""
    if w < 1 or h < 1 or len(rgb) != w * h * 3:
        raise ImageFileError(f"bad RGB image {w}x{h} ({len(rgb)} bytes)")
    stride = w * 3
    scanlines = bytearray(h * (stride + 1))
    mv = memoryview(rgb)
    for y in range(h):
        dst = y * (stride + 1)
        scanlines[dst] = 0
        scanlines[dst + 1:dst + 1 + stride] = mv[y * stride:(y + 1) * stride]
    parts = [
        PNG_SIG,
        _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)),
    ]
    if text_chunks:
        for kw, val in text_chunks.items():
            parts.append(_png_chunk(b"tEXt", kw + b"\x00" + val))
    parts.append(_png_chunk(b"IDAT", zlib.compress(bytes(scanlines), 9)))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _unfilter_scanlines(raw: bytes, h: int, stride: int, bpp: int) -> list[bytearray]:
    rows: list[bytearray] = []
    prev = bytearray(stride)
    step = stride + 1
    for y in range(h):
        base = y * step
        ft = raw[base]
        line = bytearray(raw[base + 1:base + step])
        if ft == 0:
            pass
        elif ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ft == 3:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ft == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        else:
            raise ImageFileError(f"bad PNG filter type {ft}")
        rows.append(line)
        prev = line
    return rows


def _rows_to_rgb(w: int, h: int, depth: int, ctype: int, rows: list[bytearray], plte: bytes, trns: bytes) -> bytes:
    if ctype == 2:
        return b"".join(bytes(r) for r in rows)
    if ctype == 6:
        out = bytearray(w * h * 3)
        o = 0
        for r in rows:
            for x in range(0, w * 4, 4):
                a = r[x + 3]
                if a == 255:
                    out[o] = r[x]
                    out[o + 1] = r[x + 1]
                    out[o + 2] = r[x + 2]
                elif a == 0:
                    pass
                else:
                    out[o] = (r[x] * a + 127) // 255
                    out[o + 1] = (r[x + 1] * a + 127) // 255
                    out[o + 2] = (r[x + 2] * a + 127) // 255
                o += 3
        return bytes(out)
    # Colour type 3 (indexed palette, 1/2/4/8-bit)
    n_pal = len(plte) // 3
    pal: list[bytes] = []
    for idx in range(n_pal):
        pr, pg, pb = plte[3 * idx], plte[3 * idx + 1], plte[3 * idx + 2]
        a = trns[idx] if idx < len(trns) else 255
        if a != 255:
            pr = (pr * a + 127) // 255
            pg = (pg * a + 127) // 255
            pb = (pb * a + 127) // 255
        pal.append(bytes((pr, pg, pb)))
    out = bytearray(w * h * 3)
    o = 0
    if depth == 8:
        for line in rows:
            for idx in line[:w]:
                if idx >= n_pal:
                    raise ImageFileError("bad PNG (pixel index outside palette)")
                out[o:o + 3] = pal[idx]
                o += 3
    else:
        per = 8 // depth
        mask = (1 << depth) - 1
        for line in rows:
            for x in range(w):
                byte = line[x // per]
                shift = 8 - depth * (x % per + 1)
                idx = (byte >> shift) & mask
                if idx >= n_pal:
                    raise ImageFileError("bad PNG (pixel index outside palette)")
                out[o:o + 3] = pal[idx]
                o += 3
    return bytes(out)


def _extract_uniform_downscale(w: int, h: int, rgb: bytes, k: int) -> bytes | None:
    """If every k x k block in ``rgb`` is one uniform RGB colour, return the (w//k) x (h//k) RGB bytes; else None."""
    nw, nh = w // k, h // k
    row_bytes = w * 3
    out = bytearray(nw * nh * 3)
    mv = memoryview(rgb)
    o = 0
    for by in range(nh):
        y0 = by * k
        first_row = mv[y0 * row_bytes:(y0 + 1) * row_bytes]
        # First check every other scanline in this block band equals first_row (very fast C-level compare!)
        for dy in range(1, k):
            row = mv[(y0 + dy) * row_bytes:(y0 + dy + 1) * row_bytes]
            if row != first_row:
                return None
        # Now check each k-pixel horizontal run in first_row is uniform
        for bx in range(nw):
            x0 = bx * k * 3
            px = first_row[x0:x0 + 3]
            if first_row[x0:x0 + k * 3] != bytes(px) * k:
                return None
            out[o:o + 3] = px
            o += 3
    return bytes(out)


def _fits_size(w: int, h: int, cols: int, rows: int) -> bool:
    if (w, h) == (cols, rows):
        return True
    if (w, h, cols, rows) in ((21, 32, 21, 31), (21, 31, 21, 32)):
        return True
    if (w + 1) // 2 == cols and (h + 1) // 2 == rows:
        return True
    return False


def _decode_plain_pixels(w: int, h: int, rgb: bytes, *, target_size: tuple[int, int] | None = None) -> DecodedImage | None:
    if 1 <= w <= MAX_DIM and 1 <= h <= MAX_DIM:
        return DecodedImage(w=w, h=h, rgb=rgb, surprise=False, carrier="pixels")
    g = math.gcd(w, h)
    ks = [k for k in range(g, 1, -1) if g % k == 0 and 1 <= w // k <= MAX_DIM and 1 <= h // k <= MAX_DIM]
    if not ks:
        return None
    if target_size is not None:
        tc, tr = target_size
        exact = [k for k in ks if (w // k, h // k) == (tc, tr)]
        compat = [k for k in ks if k not in exact and _fits_size(w // k, h // k, tc, tr)]
        rest = [k for k in ks if k not in exact and k not in compat]
        ordered = exact + compat + rest
    else:
        # Prefer panel-like dimensions (>= 4px each side) over degenerate 1x1 on solid-colour images
        normal = [k for k in ks if w // k >= 4 and h // k >= 4]
        small = [k for k in ks if k not in normal]
        ordered = normal + small
    for k in ordered:
        shrunk = _extract_uniform_downscale(w, h, rgb, k)
        if shrunk is not None:
            return DecodedImage(w=w // k, h=h // k, rgb=shrunk, surprise=False, carrier="pixels")
    return None


def decode_png_bytes(data: bytes, *, target_size: tuple[int, int] | None = None) -> DecodedImage:
    """Hardened PNG decoder for untrusted input (<= 2 MB, strict chunk/CRC/inflate bounds)."""
    if len(data) > MAX_PNG_BYTES:
        raise ImageFileError("PNG file is too large (max 2 MB)")
    if len(data) < 8 or data[:8] != PNG_SIG:
        raise ImageFileError("not a PNG file")

    pos = 8
    total_chunks = 0
    non_idat_chunks = 0
    ihdr: tuple[int, int, int, int, int, int, int] | None = None
    plte = b""
    trns = b""
    idat = bytearray()
    texts: list[bytes] = []
    seen_iend = False

    while pos < len(data):
        if pos + 12 > len(data):
            raise ImageFileError("bad PNG (truncated chunk)")
        n, typ = struct.unpack_from(">I4s", data, pos)
        if n > MAX_PNG_BYTES or pos + 12 + n > len(data):
            raise ImageFileError("bad PNG (chunk length out of bounds)")
        total_chunks += 1
        if total_chunks > MAX_CHUNKS:
            raise ImageFileError("bad PNG (too many chunks)")
        if typ != b"IDAT":
            non_idat_chunks += 1
            if non_idat_chunks > MAX_NON_IDAT_CHUNKS:
                raise ImageFileError("bad PNG (too many non-IDAT chunks)")
        body = data[pos + 8:pos + 8 + n]
        crc_got = struct.unpack_from(">I", data, pos + 8 + n)[0]
        crc_want = zlib.crc32(typ + body) & 0xFFFFFFFF
        if crc_got != crc_want:
            raise ImageFileError(f"bad PNG ({typ.decode('latin-1')} checksum mismatch)")
        pos += 12 + n

        if total_chunks == 1:
            if typ != b"IHDR" or n != 13:
                raise ImageFileError("bad PNG (IHDR must be first)")
            ihdr = struct.unpack(">IIBBBBB", body)
            if ihdr[4] != 0 or ihdr[5] != 0:
                raise ImageFileError("unsupported PNG compression or filter method")
            continue
        if typ == b"IHDR":
            raise ImageFileError("bad PNG (duplicate IHDR)")
        if typ == b"IEND":
            if n != 0:
                raise ImageFileError("bad PNG (IEND must be empty)")
            if pos != len(data):
                raise ImageFileError("bad PNG (trailing data after IEND)")
            seen_iend = True
            break
        if (typ[0] & 0x20) == 0 and typ not in _CRITICAL_KNOWN:
            raise ImageFileError(f"unsupported critical PNG chunk {typ.decode('latin-1')}")
        if typ == b"PLTE":
            if not body or len(body) % 3 or len(body) > 768:
                raise ImageFileError("bad PNG palette")
            plte = body
        elif typ == b"tRNS":
            trns = body
        elif typ == b"IDAT":
            idat += body
        elif typ == b"tEXt":
            nul = body.find(b"\x00")
            if nul >= 0 and body[:nul] == TEXT_KEYWORD:
                texts.append(body[nul + 1:])

    if ihdr is None or not seen_iend:
        raise ImageFileError("bad PNG (missing IHDR or IEND)")

    # Carrier 1: tEXt Lumitron
    for raw_val in texts:
        try:
            text = raw_val.decode("ascii")
        except UnicodeDecodeError:
            logger.debug("Ignoring non-ASCII Lumitron tEXt chunk")
            continue
        try:
            return decode_text_carrier(text)
        except ImageVersionError:
            raise
        except ImageFileError as e:
            logger.debug("Ignoring invalid Lumitron tEXt chunk: %s", e)

    # Decode pixels for Carrier 2 (data strip) and Carrier 3 (integer upscale)
    w, h, depth, ctype, _comp, _filt, interlace = ihdr
    if not (1 <= w <= MAX_PNG_DIM and 1 <= h <= MAX_PNG_DIM) or w * h > MAX_PNG_PIXELS:
        raise ImageFileError(f"PNG is {w}x{h} (too large; max {MAX_PNG_DIM}x{MAX_PNG_DIM})")
    if interlace != 0:
        raise ImageFileError("unsupported PNG (interlaced)")
    if (ctype == 2 and depth == 8):
        bpp, stride = 3, w * 3
    elif (ctype == 6 and depth == 8):
        bpp, stride = 4, w * 4
    elif ctype == 3 and depth in (1, 2, 4, 8):
        if not plte:
            raise ImageFileError("bad PNG (missing PLTE)")
        bpp, stride = 1, (w * depth + 7) // 8
    else:
        raise ImageFileError("unsupported PNG colour type or bit depth")

    want = h * (1 + stride)
    try:
        raw = sc.inflate_bounded(bytes(idat), limit=want)
    except sc.ShareCodeError as e:
        raise ImageFileError(f"bad PNG image data ({e})") from None
    if len(raw) != want:
        raise ImageFileError("bad PNG image data (wrong size)")

    rows = _unfilter_scanlines(raw, h, stride, bpp)
    rgb = _rows_to_rgb(w, h, depth, ctype, rows, plte, trns)

    # Carrier 2: bottom data strip
    stripped = decode_strip(w, h, rgb)
    if stripped is not None:
        return stripped

    # Carrier 3: exact panel size or exact integer upscale
    plain = _decode_plain_pixels(w, h, rgb, target_size=target_size)
    if plain is not None:
        return plain

    raise ImageFileError("not a Lumitron image (expected a Lumitron PNG or an exact panel-sized image)")


def read_png_file(path: str | Path, *, target_size: tuple[int, int] | None = None) -> DecodedImage:
    """Safely open a regular file (no FIFOs, no stat-then-read race), read <= 2 MB, and decode."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(os.fspath(path), flags)
    except OSError as e:
        raise ImageFileError(f"cannot open file: {e.strerror or e}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ImageFileError("not a regular file")
        with os.fdopen(fd, "rb") as f:
            fd = -1
            data = f.read(MAX_PNG_BYTES + 1)
    except ImageFileError:
        raise
    except OSError as e:
        raise ImageFileError(f"cannot read file: {e.strerror or e}") from None
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(data) > MAX_PNG_BYTES:
        raise ImageFileError("PNG file is too large (max 2 MB)")
    return decode_png_bytes(data, target_size=target_size)


# --------------------------------------------------------------------------- fit & scaling


def fit_rgb(w: int, h: int, rgb: bytes, cols: int, rows: int) -> bytes:
    """Fit RGB888 pixels to ``cols x rows`` using SHARECODE.md section 6 rules (never upscales)."""
    if len(rgb) != w * h * 3:
        raise ImageFileError("bad RGB buffer length")
    if (w, h) == (cols, rows):
        return rgb
    if (w, h, cols, rows) == (21, 32, 21, 31):
        return rgb[:21 * 31 * 3]
    if (w, h, cols, rows) == (21, 31, 21, 32):
        return rgb + b"\x00" * (21 * 3)
    if (w, h, cols, rows) == (32, 21, 31, 21):
        return b"".join(rgb[y * 32 * 3:(y * 32 + 31) * 3] for y in range(21))
    if (w, h, cols, rows) == (31, 21, 32, 21):
        return b"".join(rgb[y * 31 * 3:(y + 1) * 31 * 3] + b"\x00\x00\x00" for y in range(21))
    if (w + 1) // 2 == cols and (h + 1) // 2 == rows:
        out = bytearray(cols * rows * 3)
        o = 0
        for y in range(rows):
            src_row = (2 * y) * w * 3
            for x in range(cols):
                s = src_row + (2 * x) * 3
                out[o:o + 3] = rgb[s:s + 3]
                o += 3
        return bytes(out)
    if (w, h) == (rows, cols):
        img_ori = "landscape" if w > h else "portrait"
        pan_ori = "landscape" if cols > rows else "portrait"
        raise ImageFileError(f"made for a {w}×{h} {img_ori} panel (this panel is {cols}×{rows} {pan_ori})")
    raise ImageFileError(f"made for a {w}×{h} panel (this panel is {cols}×{rows})")


def upscale_nn(w: int, h: int, rgb: bytes, scale: int) -> tuple[int, int, bytes]:
    """Nearest-neighbour integer upscale of RGB888 pixels."""
    if scale == 1:
        return w, h, rgb
    if scale < 1:
        raise ValueError("scale must be >= 1")
    nw, nh = w * scale, h * scale
    out = bytearray(nw * nh * 3)
    mv = memoryview(rgb)
    row_in = w * 3
    row_out = nw * 3
    for y in range(h):
        line = bytearray(row_out)
        src = y * row_in
        dst = 0
        for x in range(w):
            px = bytes(mv[src + 3 * x:src + 3 * x + 3]) * scale
            line[dst:dst + 3 * scale] = px
            dst += 3 * scale
        for dy in range(scale):
            o = (y * scale + dy) * row_out
            out[o:o + row_out] = line
    return nw, nh, bytes(out)


# --------------------------------------------------------------------------- gift art & output styles


def gift_art(cols: int, rows: int) -> bytes:
    """Wrapped gift box with bow pixel art at panel size ``cols x rows`` (sRGB888)."""
    if cols < 1 or rows < 1:
        raise ImageFileError(f"bad gift size {cols}x{rows}")
    # Palette: rich dark indigo backdrop, crimson gift box, warm gold ribbon + bow, subtle sparkle
    bg_top = (14, 17, 34)
    bg_bot = (24, 20, 44)
    box_main = (212, 36, 62)
    box_dark = (152, 22, 44)
    box_lid = (234, 52, 76)
    rib_main = (250, 204, 58)
    rib_hi = (255, 236, 138)
    rib_sh = (196, 144, 24)
    sparkle = (224, 238, 255)

    out = bytearray(cols * rows * 3)

    def put(x: int, y: int, c: tuple[int, int, int]) -> None:
        if 0 <= x < cols and 0 <= y < rows:
            o = (y * cols + x) * 3
            out[o], out[o + 1], out[o + 2] = c

    # Soft vertical gradient background
    for y in range(rows):
        t = y / max(1, rows - 1)
        bg = (
            int(bg_top[0] + (bg_bot[0] - bg_top[0]) * t),
            int(bg_top[1] + (bg_bot[1] - bg_top[1]) * t),
            int(bg_top[2] + (bg_bot[2] - bg_top[2]) * t),
        )
        for x in range(cols):
            put(x, y, bg)

    # Box geometry proportional to cols x rows (designed to look crisp at 21x32 / 21x31 and scale nicely)
    cx = cols // 2
    box_w = max(5, min(cols - 2, round(cols * 0.72)))
    if box_w % 2 == 0 and cols % 2 == 1:
        box_w += 1
    box_h = max(5, min(rows - 6, round(rows * 0.44)))
    lid_h = max(2, round(box_h * 0.25))
    x0 = (cols - box_w) // 2
    x1 = x0 + box_w - 1
    y1 = rows - max(2, round(rows * 0.14))
    y0 = max(3, y1 - box_h + 1)
    lid_y0 = max(2, y0 - lid_h)

    # Subtle stars in the sky above the gift
    for sx, sy in ((x0, max(1, lid_y0 - 4)), (x1, max(1, lid_y0 - 3)), (max(1, x0 - 1), max(1, lid_y0 - 1))):
        put(sx, sy, sparkle)

    # Box body + right/bottom shading
    for y in range(y0, y1 + 1):
        for x in range(x0, x1 + 1):
            c = box_dark if (x == x1 or y == y1) else box_main
            put(x, y, c)

    # Overhanging lid
    lx0 = max(0, x0 - 1)
    lx1 = min(cols - 1, x1 + 1)
    for y in range(lid_y0, y0):
        for x in range(lx0, lx1 + 1):
            c = box_dark if (x == lx1 or y == y0 - 1) else box_lid
            put(x, y, c)

    # Ribbon: vertical stripe through centre + horizontal stripe across box body
    rib_w = 3 if box_w >= 11 else 1
    rx0 = cx - rib_w // 2
    rx1 = rx0 + rib_w - 1
    hy = y0 + (y1 - y0) // 2
    for x in range(x0, x1 + 1):
        put(x, hy, rib_main)
        if box_h >= 10:
            put(x, hy - 1, rib_hi)
            put(x, hy + 1, rib_sh)
    for y in range(lid_y0, y1 + 1):
        for x in range(rx0, rx1 + 1):
            c = rib_hi if x == rx0 and rib_w > 1 else (rib_sh if x == rx1 and rib_w > 1 else rib_main)
            put(x, y, c)

    # Bow loops above the lid
    bow_y = lid_y0 - 1
    put(cx, bow_y, rib_hi)
    if bow_y - 1 >= 0:
        put(cx, bow_y - 1, rib_main)
    loop_r = max(2, min(4, box_w // 4))
    for dx in range(1, loop_r + 1):
        put(cx - dx, bow_y, rib_main)
        put(cx + dx, bow_y, rib_main)
        if bow_y - 1 >= 0:
            put(cx - dx, bow_y - 1, rib_hi if dx < loop_r else rib_main)
            put(cx + dx, bow_y - 1, rib_hi if dx < loop_r else rib_main)
        if bow_y - 2 >= 0 and dx <= loop_r - 1:
            put(cx - dx, bow_y - 2, rib_hi)
            put(cx + dx, bow_y - 2, rib_hi)
    if bow_y - 1 >= 0 and loop_r >= 3:
        # Hollow loop centres for a crisp bow silhouette
        put(cx - 2, bow_y - 1, bg_top)
        put(cx + 2, bow_y - 1, bg_top)

    return bytes(out)


def render_style(w: int, h: int, rgb: bytes, style: str, *, surprise: bool = False) -> bytes:
    """Render an RGB panel frame as a PNG in one of: ``plain1x``, ``plain10x``, ``sendable``."""
    if style == "plain1x":
        return write_png(w, h, rgb)
    if style == "plain10x":
        nw, nh, up = upscale_nn(w, h, rgb, 10)
        return write_png(nw, nh, up)
    if style == "sendable":
        body = encode_body(w, h, rgb, surprise=surprise)
        text_val = encode_text_carrier(body).encode("ascii")
        vis = gift_art(w, h) if surprise else rgb
        nw, nh, up = upscale_nn(w, h, vis, 10)
        strip_rows, strip_bytes = encode_strip(body, nw)
        return write_png(nw, nh + strip_rows, up + strip_bytes, text_chunks={TEXT_KEYWORD: text_val})
    raise ImageFileError(f"unknown save style {style!r}")
