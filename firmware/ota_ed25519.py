"""
ota_ed25519.py -- Ed25519 signature verification (RFC 8032) in plain Python, for the OTA updater.

MicroPython on the ESP32-S3 has no SHA-512 and no Ed25519, so both are here, written for MicroPython's
big ints (they also run unchanged on CPython, which is how the desktop tests cross-check them).
Verify only: signing happens on the PC (tools/ota_dev.py, the release pipeline).

    ok = ota_ed25519.verify(public_key_32_bytes, message_bytes, signature_64_bytes)
    ok = await ota_ed25519.verify_async(pk, msg, sig, pause)    # yields every ~40 ms (the updater uses this)

Measured on the board: see protocol/OTA.md section 9.
"""

import struct

_M64 = 0xFFFFFFFFFFFFFFFF

_K512 = struct.unpack(
    ">80Q",
    b'B\x8a/\x98\xd7(\xae"q7D\x91#\xefe\xcd\xb5\xc0\xfb\xcf\xecM;/\xe9\xb5\xdb\xa5\x81\x89\xdb\xbc'
    b'9V\xc2[\xf3H\xb58Y\xf1\x11\xf1\xb6\x05\xd0\x19\x92?\x82\xa4\xaf\x19O\x9b\xab\x1c^\xd5\xdam\x81\x18'
    b'\xd8\x07\xaa\x98\xa3\x03\x02B\x12\x83[\x01Epo\xbe$1\x85\xbeN\xe4\xb2\x8cU\x0c}\xc3\xd5\xff\xb4\xe2'
    b'r\xbe]t\xf2{\x89o\x80\xde\xb1\xfe;\x16\x96\xb1\x9b\xdc\x06\xa7%\xc7\x125\xc1\x9b\xf1t\xcfi&\x94'
    b'\xe4\x9bi\xc1\x9e\xf1J\xd2\xef\xbeG\x868O%\xe3\x0f\xc1\x9d\xc6\x8b\x8c\xd5\xb5$\x0c\xa1\xccw\xac\x9ce'
    b'-\xe9,oY+\x02uJt\x84\xaan\xa6\xe4\x83\\\xb0\xa9\xdc\xbdA\xfb\xd4v\xf9\x88\xda\x83\x11S\xb5'
    b"\x98>QR\xeef\xdf\xab\xa81\xc6m-\xb42\x10\xb0\x03'\xc8\x98\xfb!?\xbfY\x7f\xc7\xbe\xef\x0e\xe4"
    b'\xc6\xe0\x0b\xf3=\xa8\x8f\xc2\xd5\xa7\x91G\x93\n\xa7%\x06\xcacQ\xe0\x03\x82o\x14))g\n\x0enp'
    b"'\xb7\n\x85F\xd2/\xfc.\x1b!8\\&\xc9&M,m\xfcZ\xc4*\xedS8\r\x13\x9d\x95\xb3\xdf"
    b'e\nsT\x8b\xafc\xdevj\n\xbb<w\xb2\xa8\x81\xc2\xc9.G\xed\xae\xe6\x92r,\x85\x14\x825;'
    b'\xa2\xbf\xe8\xa1L\xf1\x03d\xa8\x1afK\xbcB0\x01\xc2K\x8bp\xd0\xf8\x97\x91\xc7lQ\xa3\x06T\xbe0'
    b'\xd1\x92\xe8\x19\xd6\xefR\x18\xd6\x99\x06$Ue\xa9\x10\xf4\x0e5\x85Wq *\x10j\xa0p2\xbb\xd1\xb8'
    b"\x19\xa4\xc1\x16\xb8\xd2\xd0\xc8\x1e7l\x08QA\xabS'HwL\xdf\x8e\xeb\x994\xb0\xbc\xb5\xe1\x9bH\xa8"
    b'9\x1c\x0c\xb3\xc5\xc9ZcN\xd8\xaaJ\xe3A\x8a\xcb[\x9c\xcaOwc\xe3sh.o\xf3\xd6\xb2\xb8\xa3'
    b't\x8f\x82\xee]\xef\xb2\xfcx\xa5coC\x17/`\x84\xc8x\x14\xa1\xf0\xabr\x8c\xc7\x02\x08\x1ad9\xec'
    b'\x90\xbe\xff\xfa#c\x1e(\xa4Pl\xeb\xde\x82\xbd\xe9\xbe\xf9\xa3\xf7\xb2\xc6y\x15\xc6qx\xf2\xe3rS+'
    b"\xca'>\xce\xea&a\x9c\xd1\x86\xb8\xc7!\xc0\xc2\x07\xea\xda}\xd6\xcd\xe0\xeb\x1e\xf5}O\x7f\xeen\xd1x"
    b'\x06\xf0g\xaar\x17o\xba\nc}\xc5\xa2\xc8\x98\xa6\x11?\x98\x04\xbe\xf9\r\xae\x1bq\x0b5\x13\x1cG\x1b'
    b'(\xdbw\xf5#\x04}\x842\xca\xab{@\xc7$\x93<\x9e\xbe\n\x15\xc9\xbe\xbcC\x1dg\xc4\x9c\x10\rL'
    b'L\xc5\xd4\xbe\xcb>B\xb6Y\x7f)\x9c\xfce~*_\xcbo\xab:\xd6\xfa\xeclD\x19\x8cJGX\x17',
)

_H512 = (
    0x6a09e667f3bcc908, 0xbb67ae8584caa73b, 0x3c6ef372fe94f82b, 0xa54ff53a5f1d36f1,
    0x510e527fade682d1, 0x9b05688c2b3e6c1f, 0x1f83d9abfb41bd6b, 0x5be0cd19137e2179,
)


def _compress(h, block):
    w = [int.from_bytes(block[i:i + 8], "big") for i in range(0, 128, 8)]
    M = _M64
    for t in range(16, 80):
        x = w[t - 15]
        s0 = ((x >> 1) | (x << 63)) ^ ((x >> 8) | (x << 56)) ^ (x >> 7)
        x = w[t - 2]
        s1 = ((x >> 19) | (x << 45)) ^ ((x >> 61) | (x << 3)) ^ (x >> 6)
        w.append((w[t - 16] + (s0 & M) + w[t - 7] + (s1 & M)) & M)
    a, b, c, d, e, f, g, hh = h
    K = _K512
    for t in range(80):
        s1 = (((e >> 14) | (e << 50)) ^ ((e >> 18) | (e << 46)) ^ ((e >> 41) | (e << 23))) & M
        ch = (e & f) ^ (~e & g)
        t1 = hh + s1 + ch + K[t] + w[t]
        s0 = (((a >> 28) | (a << 36)) ^ ((a >> 34) | (a << 30)) ^ ((a >> 39) | (a << 25))) & M
        maj = (a & b) ^ (a & c) ^ (b & c)
        hh = g
        g = f
        f = e
        e = (d + t1) & M
        d = c
        c = b
        b = a
        a = (t1 + s0 + maj) & M
    return [(x + y) & M for x, y in zip(h, (a, b, c, d, e, f, g, hh))]


def _sha512_steps(data, out):
    """Generator: SHA-512 of `data` into out[0], yielding after every 128-byte block (~37 ms on the board)."""
    data = bytes(data)
    n = len(data)
    pad = b"\x80" + b"\x00" * ((111 - n) % 128) + (n * 8).to_bytes(16, "big")
    h = list(_H512)
    full = n - n % 128
    for i in range(0, full, 128):
        h = _compress(h, data[i:i + 128])
        yield
    tail = data[full:] + pad
    for i in range(0, len(tail), 128):
        h = _compress(h, tail[i:i + 128])
        yield
    out[0] = b"".join(x.to_bytes(8, "big") for x in h)


def sha512(data):
    """SHA-512 digest (64 bytes) of a bytes-like object."""
    out = [None]
    for _ in _sha512_steps(data, out):
        pass
    return out[0]


# --- edwards25519 -----------------------------------------------------------------------------
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = 37095705934669439343138083508754565189542113879843219016388785533085940283555      # -121665/121666
_D2 = (2 * _D) % _P
_SQRT_M1 = 19681161376707505956807079304988542015446066515923890162744021073123829784752  # sqrt(-1)
_BX = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BY = 46316835694926478169428394003475163141307993866256225615783033603165251855960
_B = (_BX, _BY, 1, (_BX * _BY) % _P)


def _add(p1, p2):
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    P = _P
    a = (y1 - x1) * (y2 - x2) % P
    b = (y1 + x1) * (y2 + x2) % P
    c = t1 * _D2 * t2 % P
    d = 2 * z1 * z2 % P
    e = b - a
    f = d - c
    g = d + c
    h = b + a
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _double(p1):
    x1, y1, z1, _ = p1
    P = _P
    a = x1 * x1 % P
    b = y1 * y1 % P
    c = 2 * z1 * z1 % P
    h = a + b
    s = x1 + y1
    e = h - s * s % P
    g = a - b
    f = c + g
    return (e * f % P, g * h % P, f * g % P, e * h % P)


def _decompress(s):
    """32 bytes -> extended point, or None if not a valid encoding."""
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    P = _P
    if y >= P:
        return None
    y2 = y * y % P
    u = (y2 - 1) % P
    v = (_D * y2 + 1) % P
    v3 = v * v % P * v % P
    x = u * v3 % P * pow(u * v3 % P * v3 % P * v % P, (P - 5) // 8, P) % P
    vx2 = v * x % P * x % P
    if vx2 != u:
        if vx2 != (P - u) % P:
            return None
        x = x * _SQRT_M1 % P
    if x == 0 and sign:
        return None
    if (x & 1) != sign:
        x = P - x
    return (x, y, 1, x * y % P)


def _encode(p):
    x, y, z, _ = p
    zi = pow(z, _P - 2, _P)
    x = x * zi % _P
    y = y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _verify_steps(public_key, message, signature, out):
    """Generator doing the verify in slices of <= ~40 ms on the board; result in out[0]."""
    out[0] = False
    if len(public_key) != 32 or len(signature) != 64:
        return
    a = _decompress(bytes(public_key))
    if a is None:
        return
    yield
    r_enc = bytes(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return
    hd = [None]
    yield from _sha512_steps(r_enc + bytes(public_key) + bytes(message), hd)
    h = int.from_bytes(hd[0], "little") % _L
    # R' = [s]B + [h](-A), one shared double-and-add ladder (Straus/Shamir); valid iff R' encodes to R
    neg_a = ((_P - a[0]) % _P, a[1], a[2], (_P - a[3]) % _P)
    both = _add(_B, neg_a)
    q = (0, 1, 1, 0)
    for i in range(255, -1, -1):
        q = _double(q)
        bs = (s >> i) & 1
        bh = (h >> i) & 1
        if bs and bh:
            q = _add(q, both)
        elif bs:
            q = _add(q, _B)
        elif bh:
            q = _add(q, neg_a)
        if i & 15 == 0:
            yield
    out[0] = _encode(q) == r_enc


def verify(public_key, message, signature):
    """True if `signature` (64 bytes) is a valid Ed25519 signature of `message` by `public_key` (32 bytes)."""
    out = [False]
    for _ in _verify_steps(public_key, message, signature, out):
        pass
    return out[0]


async def verify_async(public_key, message, signature, pause):
    """verify(), awaiting `pause()` (e.g. lambda: asyncio.sleep_ms(0)) between slices, so UDP keeps answering."""
    out = [False]
    for _ in _verify_steps(public_key, message, signature, out):
        await pause()
    return out[0]
