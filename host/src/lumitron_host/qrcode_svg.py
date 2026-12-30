"""Minimal pure-Python QR Code encoder (ISO/IEC 18004, byte mode, ECC level L, versions 1–10).

Zero external dependencies: powers the "Phone remote" QR dialog in Lumitron Manager (SVG data URI)
and `lumitron phone` in the CLI (Unicode half-block terminal art). Handles payloads up to 271 bytes
(a local URL + 64-char control token is ~95 bytes).
"""

from __future__ import annotations

import base64

# (total_codewords, ec_codewords_per_block, blocks_group1, data_cw_group1, blocks_group2, data_cw_group2)
# ISO/IEC 18004 Table 9, Error Correction Level L, Versions 1..10.
_VER_INFO: tuple[tuple[int, int, int, int, int, int], ...] = (
    (26, 7, 1, 19, 0, 0),       # V1  (21x21, 17 B)
    (44, 10, 1, 34, 0, 0),      # V2  (25x25, 32 B)
    (70, 15, 1, 55, 0, 0),      # V3  (29x29, 53 B)
    (100, 20, 1, 80, 0, 0),     # V4  (33x33, 78 B)
    (134, 26, 1, 108, 0, 0),    # V5  (37x37, 106 B)
    (172, 18, 2, 68, 0, 0),     # V6  (41x41, 134 B)
    (196, 20, 2, 78, 0, 0),     # V7  (45x45, 154 B)
    (242, 24, 2, 97, 0, 0),     # V8  (49x49, 192 B)
    (292, 30, 2, 116, 0, 0),    # V9  (53x53, 230 B)
    (346, 18, 2, 68, 2, 69),    # V10 (57x57, 271 B)
)

_ALIGN_POS: tuple[tuple[int, ...], ...] = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
)

# Precomputed GF(256) tables with primitive polynomial 0x11D
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    return 0 if (a == 0 or b == 0) else _EXP[_LOG[a] + _LOG[b]]


def _rs_gen(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, c in enumerate(poly):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, root)
        poly = nxt
    return poly


def _rs_encode(data: bytes, ec_len: int) -> bytes:
    gen = _rs_gen(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = rem[i]
        if coef:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], coef)
    return bytes(rem[len(data):])


def _bch_format(data5: int) -> int:
    """15-bit format information (ECC L = 01, 3-bit mask) with BCH(15,5) and mask 0x5412."""
    d = data5 << 10
    for i in range(14, 9, -1):
        if d & (1 << i):
            d ^= 0x537 << (i - 10)
    return ((data5 << 10) | d) ^ 0x5412


def _bch_version(ver: int) -> int:
    """18-bit version information for versions >= 7 (BCH(18,6))."""
    d = ver << 12
    for i in range(17, 11, -1):
        if d & (1 << i):
            d ^= 0x1F25 << (i - 12)
    return (ver << 12) | d


def _encode_codewords(payload: bytes) -> tuple[int, list[int]]:
    n = len(payload)
    ver = 0
    for idx, (_tot, _ec, b1, d1, b2, d2) in enumerate(_VER_INFO, start=1):
        cap = b1 * d1 + b2 * d2
        cc_bits = 8 if idx <= 9 else 16
        needed_bits = 4 + cc_bits + n * 8
        if needed_bits <= cap * 8:
            ver = idx
            break
    if ver == 0:
        raise ValueError(f"QR payload too long ({n} bytes; max 271)")

    _tot, ec_len, b1, d1, b2, d2 = _VER_INFO[ver - 1]
    data_cap = b1 * d1 + b2 * d2
    bits: list[int] = []

    def push(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(n, 8 if ver <= 9 else 16)
    for byte in payload:
        push(byte, 8)
    rem = data_cap * 8 - len(bits)
    push(0, min(4, rem))
    while len(bits) % 8:
        bits.append(0)
    cw = [sum(bits[i + k] << (7 - k) for k in range(8)) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    pi = 0
    while len(cw) < data_cap:
        cw.append(pad[pi & 1])
        pi += 1

    # Split into RS blocks and interleave
    data_blocks: list[bytes] = []
    ec_blocks: list[bytes] = []
    pos = 0
    for count, length in ((b1, d1), (b2, d2)):
        for _ in range(count):
            blk = bytes(cw[pos:pos + length])
            pos += length
            data_blocks.append(blk)
            ec_blocks.append(_rs_encode(blk, ec_len))

    out: list[int] = []
    max_d = max(len(b) for b in data_blocks)
    for i in range(max_d):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            out.append(blk[i])
    return ver, out


def _place_function_patterns(ver: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 17 + 4 * ver
    grid = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def put(r: int, c: int, val: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = val
            func[r][c] = True

    # Finder patterns + 1-module white separators
    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = fr + dr, fc + dc
                if 0 <= r < size and 0 <= c < size:
                    dark = (
                        0 <= dr <= 6 and 0 <= dc <= 6
                        and (dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4))
                    )
                    put(r, c, dark)

    # Timing patterns
    for i in range(8, size - 8):
        put(6, i, (i & 1) == 0)
        put(i, 6, (i & 1) == 0)

    # Alignment patterns
    apos = _ALIGN_POS[ver - 1]
    for ar in apos:
        for ac in apos:
            if func[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) != 1
                    put(ar + dr, ac + dc, dark)

    # Reserve format info areas + dark module
    for i in range(9):
        if i != 6:
            func[8][i] = True
            func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        func[size - 1 - i][8] = True
    put(size - 8, 8, True)

    # Version info for V7+
    if ver >= 7:
        vbits = _bch_version(ver)
        for i in range(18):
            val = bool((vbits >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            put(r, c, val)
            put(c, r, val)

    return grid, func


def _apply_format(grid: list[list[bool]], mask: int) -> None:
    size = len(grid)
    fbits = _bch_format((0b01 << 3) | mask)  # ECC L = 01
    coords1 = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    coords2 = (
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    )
    for i in range(15):
        val = bool((fbits >> (14 - i)) & 1)
        r1, c1 = coords1[i]
        r2, c2 = coords2[i]
        grid[r1][c1] = val
        grid[r2][c2] = val


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _penalty(grid: list[list[bool]]) -> int:
    n = len(grid)
    score = 0
    # Rule 1: runs of >= 5 same color
    for line in grid:
        run = 1
        for i in range(1, n):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(n):
        run = 1
        for r in range(1, n):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    # Rule 2: 2x2 blocks
    for r in range(n - 1):
        row0, row1 = grid[r], grid[r + 1]
        for c in range(n - 1):
            v = row0[c]
            if v == row0[c + 1] == row1[c] == row1[c + 1]:
                score += 3
    # Rule 3: finder-like patterns
    pat1 = (True, False, True, True, True, False, True, False, False, False, False)
    pat2 = (False, False, False, False, True, False, True, True, True, False, True)
    for r in range(n):
        row = grid[r]
        for c in range(n - 10):
            seg = tuple(row[c:c + 11])
            if seg == pat1 or seg == pat2:
                score += 40
    for c in range(n):
        col = [grid[r][c] for r in range(n)]
        for r in range(n - 10):
            seg = tuple(col[r:r + 11])
            if seg == pat1 or seg == pat2:
                score += 40
    # Rule 4: dark balance
    dark = sum(sum(1 for v in row if v) for row in grid)
    pct = dark * 100 // (n * n)
    score += abs(pct - 50) // 5 * 10
    return score


def qr_matrix(text: str) -> list[list[bool]]:
    """Return a square boolean matrix (True = dark module) for `text`."""
    ver, codewords = _encode_codewords(text.encode("utf-8"))
    base_grid, func = _place_function_patterns(ver)
    size = len(base_grid)

    # Place data bits in upward/downward 2-column zig-zag
    bit_idx = 0
    total_bits = len(codewords) * 8
    up = True
    c = size - 1
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                cc = c + dc
                if not func[r][cc]:
                    if bit_idx < total_bits:
                        bit = bool((codewords[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
                    else:
                        bit = False
                    base_grid[r][cc] = bit
        up = not up
        c -= 2

    best_grid: list[list[bool]] | None = None
    best_score = 1 << 30
    for mask in range(8):
        cand = [
            [
                (base_grid[r][c] ^ _mask_bit(mask, r, c)) if not func[r][c] else base_grid[r][c]
                for c in range(size)
            ]
            for r in range(size)
        ]
        _apply_format(cand, mask)
        sc = _penalty(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand
    assert best_grid is not None
    return best_grid


def qr_svg(text: str, scale: int = 4, border: int = 3) -> str:
    """Crisp standalone SVG for `text` (black modules on white quiet zone)."""
    m = qr_matrix(text)
    n = len(m)
    dim = (n + 2 * border) * scale
    parts: list[str] = []
    for r, row in enumerate(m):
        y = (r + border) * scale
        for c, dark in enumerate(row):
            if dark:
                x = (c + border) * scale
                parts.append(f"M{x},{y}h{scale}v{scale}h-{scale}z")
    d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" shape-rendering="crispEdges">'
        f'<rect width="100%" height="100%" fill="#ffffff"/>'
        f'<path fill="#000000" d="{d}"/></svg>'
    )


def qr_data_uri(text: str, scale: int = 4, border: int = 3) -> str:
    """Base64 SVG data URI suitable for QML Image.source."""
    raw = qr_svg(text, scale=scale, border=border).encode("utf-8")
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")


def qr_ascii(text: str, border: int = 2) -> str:
    """Compact Unicode half-block QR for terminals (2 rows per text line)."""
    m = qr_matrix(text)
    n = len(m)
    full = n + 2 * border

    def at(r: int, c: int) -> bool:
        rr, cc = r - border, c - border
        return m[rr][cc] if 0 <= rr < n and 0 <= cc < n else False

    lines: list[str] = []
    # White background = '█', dark module = ' ' (so it scans on dark terminals!)
    for r in range(0, full, 2):
        chars: list[str] = []
        for c in range(full):
            top = not at(r, c)
            bot = (not at(r + 1, c)) if r + 1 < full else True
            chars.append("█" if top and bot else "▀" if top else "▄" if bot else " ")
        lines.append("".join(chars))
    return "\n".join(lines)
