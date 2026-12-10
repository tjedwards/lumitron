"""
ota_ed25519.py -- Ed25519 signature verification (RFC 8032) in plain Python, for the OTA updater.

MicroPython on the ESP32-S3 has no SHA-512 and no Ed25519, so both are here, written for MicroPython's
big ints (they also run unchanged on CPython, which is how the desktop tests cross-check them).
Verify only: signing happens on the PC (tools/ota_dev.py, the release pipeline).

    ok = ota_ed25519.verify(public_key_32_bytes, message_bytes, signature_64_bytes)
    ok = await ota_ed25519.verify_async(pk, msg, sig, pause)    # yields every ~40 ms (the updater uses this)

Measured on the board: see protocol/OTA.md section 9.
"""

_M64 = 0xFFFFFFFFFFFFFFFF

_K512 = (
    0x428a2f98d728ae22, 0x7137449123ef65cd, 0xb5c0fbcfec4d3b2f, 0xe9b5dba58189dbbc, 0x3956c25bf348b538,
    0x59f111f1b605d019, 0x923f82a4af194f9b, 0xab1c5ed5da6d8118, 0xd807aa98a3030242, 0x12835b0145706fbe,
    0x243185be4ee4b28c, 0x550c7dc3d5ffb4e2, 0x72be5d74f27b896f, 0x80deb1fe3b1696b1, 0x9bdc06a725c71235,
    0xc19bf174cf692694, 0xe49b69c19ef14ad2, 0xefbe4786384f25e3, 0x0fc19dc68b8cd5b5, 0x240ca1cc77ac9c65,
    0x2de92c6f592b0275, 0x4a7484aa6ea6e483, 0x5cb0a9dcbd41fbd4, 0x76f988da831153b5, 0x983e5152ee66dfab,
    0xa831c66d2db43210, 0xb00327c898fb213f, 0xbf597fc7beef0ee4, 0xc6e00bf33da88fc2, 0xd5a79147930aa725,
    0x06ca6351e003826f, 0x142929670a0e6e70, 0x27b70a8546d22ffc, 0x2e1b21385c26c926, 0x4d2c6dfc5ac42aed,
    0x53380d139d95b3df, 0x650a73548baf63de, 0x766a0abb3c77b2a8, 0x81c2c92e47edaee6, 0x92722c851482353b,
    0xa2bfe8a14cf10364, 0xa81a664bbc423001, 0xc24b8b70d0f89791, 0xc76c51a30654be30, 0xd192e819d6ef5218,
    0xd69906245565a910, 0xf40e35855771202a, 0x106aa07032bbd1b8, 0x19a4c116b8d2d0c8, 0x1e376c085141ab53,
    0x2748774cdf8eeb99, 0x34b0bcb5e19b48a8, 0x391c0cb3c5c95a63, 0x4ed8aa4ae3418acb, 0x5b9cca4f7763e373,
    0x682e6ff3d6b2b8a3, 0x748f82ee5defb2fc, 0x78a5636f43172f60, 0x84c87814a1f0ab72, 0x8cc702081a6439ec,
    0x90befffa23631e28, 0xa4506cebde82bde9, 0xbef9a3f7b2c67915, 0xc67178f2e372532b, 0xca273eceea26619c,
    0xd186b8c721c0c207, 0xeada7dd6cde0eb1e, 0xf57d4f7fee6ed178, 0x06f067aa72176fba, 0x0a637dc5a2c898a6,
    0x113f9804bef90dae, 0x1b710b35131c471b, 0x28db77f523047d84, 0x32caab7b40c72493, 0x3c9ebe0a15c9bebc,
    0x431d67c49c100d4c, 0x4cc5d4becb3e42b6, 0x597f299cfc657e2a, 0x5fcb6fab3ad6faec, 0x6c44198c4a475817,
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
