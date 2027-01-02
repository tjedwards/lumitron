"""Share codes (format 1): small pictures sent between friends as a text code or link.

The format is frozen in protocol/SHARECODE.md; protocol/fixtures/sharecode/vectors.json holds the shared
test vectors (the Pages preview's JS decoder must agree with this module on every one).

    decode(text) -> Picture         hardened: any input string, never more than 16 KB inflated
    encode(pic)  -> "<data>"        canonical base64url, link(data) for the preview link
    fit(pic, cols, rows) -> Picture the recipient panel's exact size, or ShareCodeError
    wire_body(pic) -> bytes         the TCP 5008 `show_picture` body (PROTOCOL.md section 5)
    from_image(path) -> Picture     Pillow if installed, else an indexed (palette) PNG only
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

VERSION = 1
MAX_INPUT_CHARS = 32768
MAX_DATA_CHARS = 22000
MAX_BODY = 16384
MAX_W = MAX_H = 64
MAX_FRAMES = 32
DELAY_MIN, DELAY_MAX = 20, 10000
HEADER_LEN = 7
LINK_PREFIX = "https://tjedwards.github.io/lumitron/p#"
APP_PREFIX = "lumitron://p/"
WHITESPACE = " \t\n\r"
_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
_B64_VAL = {c: i for i, c in enumerate(_B64)}

Color = tuple[int, int, int]


def _hex_palette(s: str) -> tuple[Color, ...]:
    return tuple(tuple(bytes.fromhex(h)) for h in s.split())  # type: ignore[misc]


BUILTIN_PALETTES: dict[int, tuple[Color, ...]] = {
    0: _hex_palette("000000 0000aa 00aa00 00aaaa aa0000 aa00aa aa5500 aaaaaa "
                    "555555 5555ff 55ff55 55ffff ff5555 ff55ff ffff55 ffffff"),  # vga16
    1: tuple((17 * i, 17 * i, 17 * i) for i in range(16)),                      # gray16
}


class ShareCodeError(ValueError):
    """The text is not a valid format-1 share code (or the picture does not fit the panel)."""


@dataclass
class Picture:
    w: int
    h: int
    palette: list[Color]
    frames: list[bytes]                  # each w*h palette indices, one byte per pixel, top row first
    loops: int = 0
    delay_ms: int = 0
    builtin: int | None = field(default=None, compare=False)   # palette id it was decoded from, if any

    def validate(self) -> None:
        """Raise ShareCodeError unless this encodes as a valid format-1 body."""
        if not (1 <= self.w <= MAX_W and 1 <= self.h <= MAX_H):
            raise ShareCodeError(f"bad size {self.w}x{self.h}")
        if not 1 <= len(self.frames) <= MAX_FRAMES:
            raise ShareCodeError(f"bad frame count {len(self.frames)}")
        if not 1 <= len(self.palette) <= 16:
            raise ShareCodeError("bad palette")
        if any(len(c) != 3 or any(not 0 <= v <= 255 for v in c) for c in self.palette):
            raise ShareCodeError("bad palette colour")
        if len(self.frames) == 1:
            if self.loops or self.delay_ms:
                raise ShareCodeError("a still picture has loops 0 and delay 0")
        else:
            if not 0 <= self.loops <= 255:
                raise ShareCodeError("bad loops")
            if not DELAY_MIN <= self.delay_ms <= DELAY_MAX:
                raise ShareCodeError(f"delay must be {DELAY_MIN}..{DELAY_MAX} ms")
        n = self.w * self.h
        for f in self.frames:
            if len(f) != n:
                raise ShareCodeError("bad frame length")
            if f and max(f) >= len(self.palette):
                raise ShareCodeError("index out of range")

    def to_dict(self) -> dict[str, Any]:
        return {"w": self.w, "h": self.h, "frames": len(self.frames), "loops": self.loops,
                "delay_ms": self.delay_ms, "palette": ["%02x%02x%02x" % c for c in self.palette],
                "frames_hex": [_pack(f).hex() for f in self.frames]}


# --- text <-> data ------------------------------------------------------------------------------

def _is_preview_path(path: str) -> bool:
    return path == "/p" or path.endswith("/p") or path.endswith("/p/") or path.endswith("/p/index.html")


def extract_data(text: str) -> str:
    """SHARECODE.md section 1 steps 1-4: the `<data>` part of a code, link or app link."""
    if not isinstance(text, str):
        raise ShareCodeError("not text")
    if len(text) > MAX_INPUT_CHARS:
        raise ShareCodeError("input too long")
    s = text
    for ch in WHITESPACE:
        s = s.replace(ch, "")
    low = s[:16].lower()
    if low.startswith("http://") or low.startswith("https://"):
        rest = s[s.index("://") + 3:]
        hash_at = rest.find("#")
        if hash_at >= 0:
            before, data = rest[:hash_at], rest[hash_at + 1:]
            q = before.find("?")
            hostpath = before if q < 0 else before[:q]
            slash = hostpath.find("/")
            host = hostpath if slash < 0 else hostpath[:slash]
            path = "" if slash < 0 else hostpath[slash:]
            if host and _is_preview_path(path):
                s = data
    elif low.startswith(APP_PREFIX):
        s = s[len(APP_PREFIX):]
        if s.endswith("/"):
            s = s[:-1]
    if not 1 <= len(s) <= MAX_DATA_CHARS:
        raise ShareCodeError("bad code length")
    if any(c not in _B64_VAL for c in s):
        raise ShareCodeError("bad base64")
    return s


def b64url_decode(s: str) -> bytes:
    """Strict canonical base64url without padding (section 1 steps 4-5)."""
    if any(c not in _B64_VAL for c in s):
        raise ShareCodeError("bad base64")
    rem = len(s) % 4
    if rem == 1:
        raise ShareCodeError("bad base64 length")
    if rem == 2 and _B64_VAL[s[-1]] & 0x0F:
        raise ShareCodeError("bad base64 trailing bits")
    if rem == 3 and _B64_VAL[s[-1]] & 0x03:
        raise ShareCodeError("bad base64 trailing bits")
    out = bytearray()
    acc = bits = 0
    for c in s:
        acc = (acc << 6) | _B64_VAL[c]
        bits += 6
        if bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    return bytes(out)


def b64url_encode(b: bytes) -> str:
    out = []
    for i in range(0, len(b), 3):
        chunk = b[i:i + 3]
        n = int.from_bytes(chunk + b"\0" * (3 - len(chunk)), "big")
        chars = [_B64[(n >> s) & 63] for s in (18, 12, 6, 0)]
        out.append("".join(chars[:len(chunk) + 1]))
    return "".join(out)


def inflate_bounded(z: bytes, limit: int = MAX_BODY) -> bytes:
    """Inflate one zlib stream (section 2) without ever producing more than `limit` bytes."""
    if len(z) < 6:
        raise ShareCodeError("bad zlib")
    cmf, flg = z[0], z[1]
    if (cmf & 0x0F) != 8 or (cmf >> 4) > 7 or ((cmf << 8) | flg) % 31 or (flg & 0x20):
        raise ShareCodeError("bad zlib header")
    d = zlib.decompressobj()
    out = bytearray()
    buf = z
    try:
        while True:
            out += d.decompress(buf, limit + 1 - len(out))
            if len(out) > limit:
                raise ShareCodeError("body too large")
            buf = d.unconsumed_tail
            if not buf or d.eof:
                break
        # input used up with <= limit bytes out and no end-of-stream: nothing is held back, it is truncated
    except zlib.error as e:
        msg = str(e)
        raise ShareCodeError("checksum mismatch" if "check" in msg else "bad zlib") from None
    if not d.eof:
        raise ShareCodeError("bad zlib (truncated)")
    if d.unused_data or d.unconsumed_tail:
        raise ShareCodeError("trailing bytes after zlib stream")
    return bytes(out)


# --- body <-> Picture -----------------------------------------------------------------------------

def _pack(indices: bytes) -> bytes:
    out = bytearray((len(indices) + 1) // 2)
    for i, v in enumerate(indices):
        out[i >> 1] |= v << 4 if not i & 1 else v
    return bytes(out)


def _unpack(packed: bytes, n: int) -> bytes:
    out = bytearray(n)
    for i in range(n):
        b = packed[i >> 1]
        out[i] = (b >> 4) if not i & 1 else (b & 0x0F)
    if n & 1 and packed[-1] & 0x0F:
        raise ShareCodeError("non-zero padding nibble")
    return bytes(out)


def parse_body(body: bytes, *, explicit_only: bool = False) -> Picture:
    """A format-1 body (section 3) -> Picture. explicit_only: the wire form (no built-in palettes)."""
    if len(body) > MAX_BODY:
        raise ShareCodeError("body too large")
    if len(body) < HEADER_LEN:
        raise ShareCodeError("bad length")
    w, h, nfr, loops, delay, pal = struct.unpack_from("<BBBBHB", body, 0)
    if not (1 <= w <= MAX_W and 1 <= h <= MAX_H):
        raise ShareCodeError(f"bad size {w}x{h}")
    if not 1 <= nfr <= MAX_FRAMES:
        raise ShareCodeError(f"bad frame count {nfr}")
    if nfr == 1:
        if loops or delay:
            raise ShareCodeError("a still picture has loops 0 and delay 0")
    elif not DELAY_MIN <= delay <= DELAY_MAX:
        raise ShareCodeError("bad delay")
    builtin = None
    if 1 <= pal <= 16:
        e = pal
    elif pal & 0x80 and (pal & 0x7F) in BUILTIN_PALETTES and not explicit_only:
        e, builtin = 0, pal & 0x7F
    else:
        raise ShareCodeError("bad palette")
    fsize = (w * h + 1) // 2
    if len(body) != HEADER_LEN + 3 * e + nfr * fsize:
        raise ShareCodeError("bad length")
    if builtin is None:
        palette = [tuple(body[HEADER_LEN + 3 * i:HEADER_LEN + 3 * i + 3]) for i in range(e)]
    else:
        palette = list(BUILTIN_PALETTES[builtin])
    off = HEADER_LEN + 3 * e
    frames = []
    for k in range(nfr):
        f = _unpack(body[off + k * fsize:off + (k + 1) * fsize], w * h)
        if max(f) >= len(palette):
            raise ShareCodeError("index out of range")
        frames.append(f)
    return Picture(w, h, palette, frames, loops, delay, builtin)  # type: ignore[arg-type]


def build_body(pic: Picture, *, use_builtin: bool = True) -> bytes:
    """Picture -> canonical format-1 body. With use_builtin, a palette that is exactly a built-in one
    (same colours, same order) is sent as its id."""
    pic.validate()
    pal_byte, entries = len(pic.palette), b"".join(bytes(c) for c in pic.palette)
    if use_builtin:
        for pid, bp in BUILTIN_PALETTES.items():
            if [tuple(c) for c in pic.palette] == list(bp):
                pal_byte, entries = 0x80 | pid, b""
                break
    head = struct.pack("<BBBBHB", pic.w, pic.h, len(pic.frames), pic.loops, pic.delay_ms, pal_byte)
    body = head + entries + b"".join(_pack(f) for f in pic.frames)
    if len(body) > MAX_BODY:
        raise ShareCodeError(f"picture too large ({len(body)} bytes, max {MAX_BODY})")
    return body


def remap_to_builtin(pic: Picture) -> Picture:
    """If every palette colour is in a built-in palette, re-index onto it (saves up to 48 bytes)."""
    for pid, bp in BUILTIN_PALETTES.items():
        lut = []
        for c in pic.palette:
            if tuple(c) not in bp:
                break
            lut.append(bp.index(tuple(c)))
        else:
            frames = [bytes(lut[v] for v in f) for f in pic.frames]
            return Picture(pic.w, pic.h, list(bp), frames, pic.loops, pic.delay_ms, pid)
    return pic


# --- public API -------------------------------------------------------------------------------------

def decode(text: str) -> Picture:
    """Any input text -> Picture, or ShareCodeError. Never inflates more than 16 KB."""
    raw = b64url_decode(extract_data(text))
    if not raw:
        raise ShareCodeError("empty code")
    if raw[0] != VERSION:
        raise ShareCodeError(f"unknown version {raw[0]}")
    return parse_body(inflate_bounded(raw[1:]))


def encode(pic: Picture, *, use_builtin: bool = True) -> str:
    """Picture -> bare `<data>` (canonical base64url)."""
    pic.validate()
    if use_builtin:
        pic = remap_to_builtin(pic)
    body = build_body(pic, use_builtin=use_builtin)
    return b64url_encode(bytes([VERSION]) + zlib.compress(body, 9))


def link(data: str) -> str:
    return LINK_PREFIX + data


def app_link(data: str) -> str:
    return APP_PREFIX + data


def fit(pic: Picture, cols: int, rows: int) -> Picture:
    """SHARECODE.md section 6: the picture at the panel's exact size (palette expanded), or ShareCodeError."""
    w, h = pic.w, pic.h
    pal = [tuple(c) for c in pic.palette]
    if (w, h) == (cols, rows):
        frames = list(pic.frames)
    elif (w, h, cols, rows) == (21, 32, 21, 31):
        frames = [f[:21 * 31] for f in pic.frames]
    elif (w, h, cols, rows) == (21, 31, 21, 32):
        dark = min(range(len(pal)), key=lambda i: (sum(pal[i]), i))
        frames = [f + bytes([dark]) * 21 for f in pic.frames]
    elif (w, h, cols, rows) == (32, 21, 31, 21):
        frames = [b"".join(f[y * 32:y * 32 + 31] for y in range(21)) for f in pic.frames]
    elif (w, h, cols, rows) == (31, 21, 32, 21):
        dark = min(range(len(pal)), key=lambda i: (sum(pal[i]), i))
        pad = bytes([dark])
        frames = [b"".join(f[y * 31:(y + 1) * 31] + pad for y in range(21)) for f in pic.frames]
    elif (w + 1) // 2 == cols and (h + 1) // 2 == rows:
        frames = [bytes(f[(2 * y) * w + 2 * x] for y in range(rows) for x in range(cols)) for f in pic.frames]
    else:
        raise ShareCodeError(f"picture is {w}x{h}, this panel is {cols}x{rows}")
    return Picture(cols, rows, pal, frames, pic.loops, pic.delay_ms)  # type: ignore[arg-type]


def wire_body(pic: Picture) -> bytes:
    """The `show_picture` TCP body: a format-1 body with an explicit palette (PROTOCOL.md section 5)."""
    return build_body(pic, use_builtin=False)


async def send_to_panel(client: Any, host: str, cols: int, rows: int, text_or_pic: str | Picture,
                        timeout: float = 5.0) -> dict[str, Any]:
    """Decode (if text), fit to cols x rows and push with `show_picture`. Returns the panel's reply.
    Raises ShareCodeError for a bad code / size; the caller handles LumitronError / OSError."""
    pic = decode(text_or_pic) if isinstance(text_or_pic, str) else text_or_pic
    body = wire_body(fit(pic, cols, rows))
    old_fw = {"ok": False, "error": "this panel's firmware cannot show pictures yet (update it)"}
    try:
        reply = await client.tcp_command(host, "show_picture", body, timeout, extra={"fmt": VERSION})
    except ConnectionResetError:
        return old_fw  # old firmware answers "unknown cmd" and closes without reading the body (TCP RST)
    if not reply.get("ok") and reply.get("error") == "unknown cmd":
        return old_fw
    return reply


# --- images -> Picture ------------------------------------------------------------------------------

def _read_indexed_png(data: bytes) -> Picture:
    """Minimal reader for a palette (colour type 3), non-interlaced PNG; used when Pillow is absent."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ShareCodeError("not a PNG (install Pillow for other image types)")
    pos, idat, plte, ihdr = 8, bytearray(), b"", None
    while pos + 8 <= len(data):
        n, typ = struct.unpack_from(">I4s", data, pos)
        if pos + 12 + n > len(data):
            raise ShareCodeError("bad PNG (truncated chunk)")
        chunk = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if typ == b"IHDR":
            if n != 13:
                raise ShareCodeError("bad PNG header")
            ihdr = struct.unpack(">IIBBBBB", chunk)
        elif typ == b"PLTE":
            plte = chunk
        elif typ == b"IDAT":
            idat += chunk
        elif typ == b"IEND":
            break
    if ihdr is None:
        raise ShareCodeError("bad PNG")
    w, h, depth, ctype, _, _, interlace = ihdr
    if ctype != 3 or interlace or depth not in (1, 2, 4, 8):
        raise ShareCodeError("only palette PNGs are supported without Pillow")
    if not (1 <= w <= MAX_W and 1 <= h <= MAX_H):
        raise ShareCodeError(f"image is {w}x{h}, max {MAX_W}x{MAX_H}")
    if not plte or len(plte) % 3:
        raise ShareCodeError("bad PNG palette")
    stride = (w * depth + 7) // 8
    want = h * (stride + 1)
    try:
        d = zlib.decompressobj()
        raw = d.decompress(bytes(idat), want + 1)
    except zlib.error:
        raise ShareCodeError("bad PNG data") from None
    if len(raw) != want:
        raise ShareCodeError("bad PNG data (wrong size)")
    rows, prev = [], bytearray(stride)
    for y in range(h):
        ft = raw[y * (stride + 1)]
        if ft > 4:
            raise ShareCodeError("bad PNG filter")
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - 1] if i else 0
            b, c = prev[i], (prev[i - 1] if i else 0)
            if ft == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ft == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ft == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif ft == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        rows.append(line)
        prev = line
    px = bytearray()
    per = 8 // depth
    for line in rows:
        for x in range(w):
            byte = line[x // per]
            shift = 8 - depth * (x % per + 1)
            px.append((byte >> shift) & ((1 << depth) - 1))
    full = [tuple(plte[i:i + 3]) for i in range(0, len(plte), 3)]
    used = sorted(set(px))
    if used[-1] >= len(full):
        raise ShareCodeError("bad PNG (pixel outside the palette)")
    if len(used) > 16:
        raise ShareCodeError(f"image uses {len(used)} colours, max 16")
    lut = {old: new for new, old in enumerate(used)}
    return Picture(w, h, [full[i] for i in used], [bytes(lut[v] for v in px)])  # type: ignore[misc]


def from_image(path: str | Path, size: tuple[int, int] | None = None, loops: int = 0,
               delay_ms: int | None = None) -> Picture:
    """Load a still or animated image as a Picture (≤16 colours shared by all frames).
    With Pillow: any format; frames of a GIF/APNG; quantized to 16 colours without dithering;
    `size` resizes with nearest-neighbour. Without Pillow: a palette PNG at its own size."""
    data = Path(path).read_bytes()
    try:
        from PIL import Image, ImageSequence
    except ImportError:
        if size is not None:
            raise ShareCodeError("resizing needs Pillow") from None
        return _read_indexed_png(data)
    import io

    im = Image.open(io.BytesIO(data))
    frames_rgb, durations = [], []
    for fr in ImageSequence.Iterator(im):
        durations.append(int(fr.info.get("duration") or 0))
        rgba = fr.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (0, 0, 0, 255))
        rgb = Image.alpha_composite(bg, rgba).convert("RGB")
        if size is not None and rgb.size != size:
            rgb = rgb.resize(size, Image.NEAREST)
        frames_rgb.append(rgb)
        if len(frames_rgb) > MAX_FRAMES:
            raise ShareCodeError(f"more than {MAX_FRAMES} frames")
    w, h = frames_rgb[0].size
    if not (1 <= w <= MAX_W and 1 <= h <= MAX_H):
        raise ShareCodeError(f"image is {w}x{h}, max {MAX_W}x{MAX_H} (use --size)")
    sheet = Image.new("RGB", (w, h * len(frames_rgb)))
    for i, fr in enumerate(frames_rgb):
        sheet.paste(fr, (0, i * h))
    colors = sheet.getcolors(16)
    if colors is not None:  # ≤16 exact colours: keep them exactly
        palette = sorted(c for _, c in colors)
        lut = {c: i for i, c in enumerate(palette)}
        rgb = sheet.tobytes()
        flat = bytes(lut[tuple(rgb[i:i + 3])] for i in range(0, len(rgb), 3))
    else:
        q = sheet.quantize(colors=16, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        raw_pal = q.getpalette()[:48]
        flat0 = q.tobytes()
        used = sorted(set(flat0))
        palette = [tuple(raw_pal[3 * i:3 * i + 3]) for i in used]
        lut2 = {old: new for new, old in enumerate(used)}
        flat = bytes(lut2[v] for v in flat0)
    n = w * h
    frames = [flat[i * n:(i + 1) * n] for i in range(len(frames_rgb))]
    if len(frames) == 1:
        return Picture(w, h, palette, frames)  # type: ignore[arg-type]
    if delay_ms is None:
        delay_ms = durations[0] or 100
    delay_ms = max(DELAY_MIN, min(DELAY_MAX, delay_ms))
    return Picture(w, h, palette, frames, loops, delay_ms)  # type: ignore[arg-type]
