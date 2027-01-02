"""demo_tapestry.py -- Illuminated Evolving Scrolling Tapestry (coordinator scene)."""

import gc
import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_out
import lumitron_run

TITLE = "TAPESTRY"
BRIGHTNESS = 0.22
FRAME_MS = 40

LED_GAMMA = 2.2
HDR_PEAK = 155
BLEND_GAMMA_LIGHT = 1.6
BLEND_GAMMA = 1.25
SCROLL_SWAY = 0.14
SCROLL_SWAY_W = 6.283185307179586 / 31.0

# Palette color indices & pixel kind tags
C_BG, C_BGH, C_P1, C_P1D, C_P2, C_P2D, C_HI, C_GD, C_JW = 0, 1, 2, 3, 4, 5, 6, 7, 8
K_GROUND, K_MOTIF, K_GOLD, K_JEWEL = 0, 1, 2, 3

PALETTE_IDS = (
    "persian_silk", "kyoto_gold", "byzantine_velvet", "mughal_emerald",
    "andean_cochineal", "fez_zellige", "navajo_canyon", "nordic_fjord",
    "celtic_book", "oaxacan_coral", "aegean_lapis", "autumn_maple",
)

# 12 jewel-toned palettes packed as 12 * 9 * 3 RGB bytes:
# (bg, bg_hi, p1, p1_dk, p2, p2_dk, hi, gold, jewel)
_PAL_RAW = (
    b"\x0e\x16\x30\x18\x26\x4a\xd6\x22\x30\x7c\x12\x1e\x18\xae\xa8\x10\x62\x6c\xf4\xe0\xb6\xfc\xc2\x2c\x40\xec\xe6"
    b"\x0c\x12\x22\x18\x22\x3a\xe8\x3e\x20\x84\x1e\x12\x20\x98\x70\x12\x56\x44\xf6\xe6\xc2\xff\xca\x34\xff\x70\x38"
    b"\x22\x0c\x22\x3a\x16\x38\xc4\x1e\x4a\x6e\x10\x2e\x2c\x6e\xe2\x18\x3a\x86\xf2\xe0\xc0\xf8\xbc\x34\x36\xe2\x9a"
    b"\x0a\x1c\x16\x14\x30\x26\x1a\xb0\x7a\x0e\x62\x48\xda\x2a\x48\x7c\x14\x2a\xf4\xe8\xbe\xfc\xc6\x38\xff\x4c\x76"
    b"\x18\x0e\x14\x2c\x1a\x24\xde\x1e\x5c\x7e\x10\x36\x1c\xb8\xb6\x10\x66\x6e\xf8\xe4\xba\xff\xb4\x1c\xff\xdc\x44"
    b"\x0e\x16\x2a\x1a\x28\x48\x26\x6a\xec\x14\x3a\x90\xee\x86\x1a\x8e\x48\x10\xf4\xea\xcc\x36\xd6\xa6\xff\xc0\x30"
    b"\x1a\x10\x0e\x30\x1e\x18\xd6\x44\x22\x7c\x24\x12\x20\xb6\xae\x12\x66\x66\xf4\xe2\xc0\xf4\xb2\x2e\x48\xec\xe0"
    b"\x0a\x14\x26\x14\x26\x42\x2c\xa4\xde\x16\x5a\x8a\xcc\x2c\x42\x74\x16\x28\xbc\xe0\xf6\x98\xcc\xf0\x6e\xee\xff"
    b"\x0c\x1a\x12\x16\x2e\x20\xe0\x6a\x1e\x84\x3a\x10\x2e\x72\xce\x18\x3e\x7c\xf2\xe4\xbc\xfc\xc6\x30\x42\xde\x8e"
    b"\x14\x10\x16\x26\x1e\x2a\xec\x44\x48\x88\x22\x28\x24\xb6\x84\x12\x66\x4c\xf8\xe8\xc4\xff\xb2\x26\x40\xe8\xd6"
    b"\x0c\x14\x2c\x16\x26\x4a\x2c\x86\xe2\x16\x48\x88\x98\xb2\x30\x56\x68\x1a\xf6\xe8\xc6\xf8\xba\x30\x56\xda\xff"
    b"\x1c\x0e\x0c\x32\x1a\x14\xde\x2a\x1e\x7e\x14\x10\xee\x7e\x1a\x8a\x42\x0e\xf8\xe2\xb4\xff\xc6\x2a\x48\xd0\x76"
)


def _unpack_palettes():
    b = _PAL_RAW
    return tuple(
        tuple((b[o], b[o + 1], b[o + 2]) for o in range(p * 27, p * 27 + 27, 3))
        for p in range(12)
    )


def _lerp_rgb(c1, c2, t):
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return (
        int(c1[0] + (c2[0] - c1[0]) * t + 0.5),
        int(c1[1] + (c2[1] - c1[1]) * t + 0.5),
        int(c1[2] + (c2[2] - c1[2]) * t + 0.5),
    )


def _blend_pal(p1, p2, t):
    if t <= 0.0:
        return p1
    if t >= 1.0:
        return p2
    f = t * t * (3.0 - 2.0 * t)
    return tuple(_lerp_rgb(p1[i], p2[i], f) for i in range(9))


def _damask(x, y, pal):
    if ((x + y) % 6 == 0) or ((x - y) % 12 == 0):
        return pal[C_BGH], K_GROUND
    return pal[C_BG], K_GROUND


def _scale_rgb(c, f):
    r = int(c[0] * f + 0.5)
    g = int(c[1] * f + 0.5)
    b = int(c[2] * f + 0.5)
    return (
        255 if r > 255 else (0 if r < 0 else r),
        255 if g > 255 else (0 if g < 0 else g),
        255 if b > 255 else (0 if b < 0 else b),
    )


# --- 16 Historic Procedural Tapestry Motifs -----------------------------------

def _w_persian(x, y, vx, vy, pal, dbl):
    w = 14.0
    dx = (vx % w) - 7.0
    dy = vy - 7.5
    adx = abs(dx)
    ady = abs(dy)
    r = math.sqrt(dx * dx + dy * dy * 1.08)
    ang = math.atan2(dy, dx)
    re = r - 0.48 * math.cos(8.0 * ang)
    if ady <= 1.05 and 4.6 <= adx <= 6.45:
        if ady <= 0.45 and adx >= 5.55:
            return pal[C_JW], K_JEWEL
        if ady <= 0.55:
            return pal[C_GD], K_GOLD
        return pal[C_P1], K_MOTIF
    if re <= 1.10:
        return pal[C_JW], K_JEWEL
    if re <= 1.70:
        return pal[C_GD], K_GOLD
    if re <= 3.05:
        petal = math.cos(4.0 * ang)
        if petal > 0.25:
            return pal[C_P2], K_MOTIF
        if petal > -0.20:
            return pal[C_P2D], K_MOTIF
        return pal[C_P1D], K_MOTIF
    if re <= 3.60:
        return pal[C_HI], K_MOTIF
    if re <= 4.95:
        if abs(adx - ady) <= 0.55 and 4.0 <= r <= 4.65:
            return pal[C_GD], K_GOLD
        return (pal[C_P1] if (dx - dy) < 0.8 else pal[C_P1D]), K_MOTIF
    if re <= 5.55:
        return pal[C_GD], K_GOLD
    sdx = abs(((vx + 7.0) % w) - 7.0)
    sdy = abs(ady - 5.1)
    sd = math.sqrt(sdx * sdx + sdy * sdy)
    if sd <= 0.75:
        return pal[C_GD], K_GOLD
    if sd <= 1.85:
        return (pal[C_P2] if sdy < 0.7 else pal[C_P2D]), K_MOTIF
    return _damask(x, y, pal)


def _w_seigaiha(x, y, vx, vy, pal, dbl):
    w = 10.0
    row_h = 2.65
    R = 5.0
    k_min = int(math.floor((vy - R) / row_h)) - 1
    k_max = int(math.ceil((vy + 1.0) / row_h)) + 1
    for k in range(k_min, k_max + 1):
        cy = k * row_h - 0.8
        if vy < cy - 0.10:
            continue
        u = ((vx + (5.0 if (k & 1) else 0.0)) % w) - 5.0
        dy = vy - cy
        r2 = u * u + dy * dy
        if r2 <= 25.0:
            r = math.sqrt(r2)
            if r >= 4.46:
                if abs(u) <= 1.05 and dy > 3.9:
                    return pal[C_JW], K_JEWEL
                return pal[C_GD], K_GOLD
            if r >= 3.85:
                return pal[C_BG], K_GROUND
            if r >= 2.95:
                return (pal[C_P1] if u < 0.8 else pal[C_P1D]), K_MOTIF
            if r >= 2.38:
                return pal[C_BG], K_GROUND
            if r >= 1.48:
                return (pal[C_P2] if u < 0.8 else pal[C_P2D]), K_MOTIF
            if r >= 0.92:
                return pal[C_BGH], K_GROUND
            return pal[C_BG], K_GROUND
    return pal[C_BG], K_GROUND


def _w_celtic(x, y, vx, vy, pal, dbl):
    a0 = vx * 0.40
    a1 = a0 + 2.094395
    a2 = a0 + 4.188790
    s0 = (math.cos(a0), abs(vy - (7.5 + 4.35 * math.sin(a0))), 0)
    s1 = (math.cos(a1), abs(vy - (7.5 + 4.35 * math.sin(a1))), 1)
    s2 = (math.cos(a2), abs(vy - (7.5 + 4.35 * math.sin(a2))), 2)
    if s1[0] > s0[0]:
        s0, s1 = s1, s0
    if s2[0] > s1[0]:
        s1, s2 = s2, s1
    if s1[0] > s0[0]:
        s0, s1 = s1, s0
    strands = (s0, s1, s2)
    R = 1.68
    for idx in range(3):
        z, dist, sid = strands[idx]
        if dist <= R:
            in_shadow = False
            for h in range(idx):
                if strands[h][1] <= R + 0.95:
                    in_shadow = True
                    break
            if sid == 0:
                body, dk, spine = pal[C_P1], pal[C_P1D], pal[C_GD]
            elif sid == 1:
                body, dk, spine = pal[C_P2], pal[C_P2D], pal[C_HI]
            else:
                body, dk, spine = pal[C_HI], pal[C_P2D], pal[C_JW]
            if in_shadow:
                return _scale_rgb(dk, 0.62), K_MOTIF
            if dist <= 0.44:
                if sid == 2 and z > 0.45:
                    return spine, K_JEWEL
                return spine, K_GOLD
            if dist <= 1.18:
                return body, K_MOTIF
            return dk, K_MOTIF
    if abs(vy - 7.5) <= 0.72 and abs(math.sin(a0 * 1.5)) <= 0.24:
        return pal[C_GD], K_GOLD
    return _damask(x, y, pal)


def _w_zellige(x, y, vx, vy, pal, dbl):
    px = 9.0
    py = 7.5
    dx0 = vx - int(math.floor(vx / px + 0.5)) * px
    dy0 = vy - int(math.floor(vy / py + 0.5)) * py
    adx0, ady0 = abs(dx0), abs(dy0)
    s0 = min(adx0 if adx0 > ady0 else ady0, (adx0 + ady0) * 0.707107)
    dx1 = vx - (int(math.floor((vx - 4.5) / px + 0.5)) + 0.5) * px
    dy1 = vy - (int(math.floor((vy - 3.75) / py + 0.5)) + 0.5) * py
    adx1, ady1 = abs(dx1), abs(dy1)
    s1 = min(adx1 if adx1 > ady1 else ady1, (adx1 + ady1) * 0.707107)
    if s0 <= s1:
        sd, dx, dy, par = s0, dx0, dy0, 0
    else:
        sd, dx, dy, par = s1, dx1, dy1, 1
    if sd <= 0.65:
        return pal[C_JW], K_JEWEL
    if sd <= 1.62:
        lit = (dx - dy) < 0.3
        if par == 0:
            return (pal[C_P1] if lit else pal[C_P1D]), K_MOTIF
        return (pal[C_P2] if lit else pal[C_P2D]), K_MOTIF
    if sd <= 2.02:
        if max(abs(dx), abs(dy)) > 1.92:
            return pal[C_GD], K_GOLD
        return pal[C_HI], K_MOTIF
    if sd <= 3.15:
        return pal[C_BG], K_GROUND
    lit = (dx + dy) < 0.0
    dk = pal[C_P2D] if par == 0 else pal[C_P1D]
    return (dk if lit else _scale_rgb(dk, 0.58)), K_MOTIF


def _w_bargello(x, y, vx, vy, pal, dbl):
    p = (vx % 12.0) / 12.0
    tri = 1.0 - 2.0 * abs(p - 0.5)
    wave = 3.8 * (tri * tri * (3.0 - 2.0 * tri)) + math.sin(vx * 0.2618)
    band = (vy - wave + (0.25 if (x & 1) else -0.25)) % 9.0
    if band < 1.70:
        return pal[C_BG], K_GROUND
    if band < 2.85:
        return pal[C_P1D], K_MOTIF
    if band < 4.25:
        return pal[C_P1], K_MOTIF
    if band < 5.15:
        return (pal[C_JW], K_JEWEL) if tri > 0.84 else (pal[C_GD], K_GOLD)
    if band < 5.95:
        return pal[C_HI], K_MOTIF
    if band < 7.35:
        return pal[C_P2], K_MOTIF
    return pal[C_P2D], K_MOTIF


def _w_kilim(x, y, vx, vy, pal, dbl):
    w = 14.0
    q = 0.5 if dbl else 1.0
    qvx = math.floor(vx / q) * q + q * 0.5
    qvy = math.floor(vy / q) * q + q * 0.5
    dx = (qvx % w) - 7.0
    dy = qvy - 7.5
    adx = abs(dx)
    ady = abs(dy)
    d = ady + 1.15 * adx
    if d <= 1.25:
        return pal[C_JW], K_JEWEL
    if d <= 2.15:
        return pal[C_GD], K_GOLD
    if d <= 3.60:
        return (pal[C_P1] if (dx - dy) < 0.6 else pal[C_P1D]), K_MOTIF
    if d <= 4.35:
        return pal[C_HI], K_MOTIF
    if d <= 5.65:
        if abs(adx - 2.6) <= 0.45 and abs(ady - 2.4) <= 0.45:
            return pal[C_GD], K_GOLD
        return pal[C_P2], K_MOTIF
    if d <= 6.25:
        return pal[C_P2D], K_MOTIF
    sdx = abs(((qvx + 7.0) % w) - 7.0)
    sd = sdx + 1.1 * abs(ady - 4.7)
    if sd <= 0.85:
        return pal[C_JW], K_JEWEL
    if sd <= 1.75:
        return pal[C_GD], K_GOLD
    return _damask(x, y, pal)


def _w_navajo(x, y, vx, vy, pal, dbl):
    step = int(abs((vx % 16.0) - 8.0) // 2.0)
    h_bot = 1.6 + step * 1.45
    h_top = 13.4 - step * 1.45
    if vy < h_bot:
        d = h_bot - vy
        if d <= 0.65:
            return pal[C_HI], K_MOTIF
        if d <= 1.35:
            return pal[C_GD], K_GOLD
        return (pal[C_P1] if d <= 3.0 else pal[C_P1D]), K_MOTIF
    if vy > h_top:
        d = vy - h_top
        if d <= 0.65:
            return pal[C_HI], K_MOTIF
        if d <= 1.35:
            return pal[C_GD], K_GOLD
        return (pal[C_P2] if d <= 3.0 else pal[C_P2D]), K_MOTIF
    cd = abs(vy - 7.5) + 0.95 * abs(((vx + 4.0) % 8.0) - 4.0)
    if cd <= 0.90:
        return pal[C_JW], K_JEWEL
    if cd <= 1.55:
        return pal[C_GD], K_GOLD
    if cd <= 2.45:
        return pal[C_P1], K_MOTIF
    if cd <= 3.05:
        return pal[C_P2], K_MOTIF
    return _damask(x, y, pal)


def _w_vine(x, y, vx, vy, pal, dbl):
    w = 14.0
    dist_stem = abs(vy - (7.5 + 3.25 * math.sin(vx * 0.448799)))
    if dist_stem <= 0.72:
        return (pal[C_GD], K_GOLD) if dist_stem <= 0.30 else (pal[C_P2D], K_MOTIF)
    for cx, side in ((3.5, 1.0), (10.5, -1.0)):
        dx_p = ((vx - (cx + 1.8) + 7.0) % w) - 7.0
        dy_p = vy - (7.5 - side * 2.75)
        pd = math.sqrt(dx_p * dx_p + dy_p * dy_p)
        if pd <= 0.68:
            return pal[C_JW], K_JEWEL
        if pd <= 1.55:
            return (pal[C_P1] if dy_p * side < 0.2 else pal[C_P1D]), K_MOTIF
        if pd <= 2.02:
            return pal[C_GD], K_GOLD
        for lx_off, ly_off, rot_s in ((-0.9, 4.35, 1.0), (2.2, 3.65, -0.85)):
            dx_l = ((vx - (cx + lx_off) + 7.0) % w) - 7.0
            dy_l = (vy - (7.5 + side * ly_off)) * side
            u = dx_l * 0.84 + dy_l * 0.54 * rot_s
            v = -dx_l * 0.54 * rot_s + dy_l * 0.84
            if (u * u) / 4.4 + (v * v) / 1.45 <= 1.0:
                if abs(v) <= 0.28:
                    return pal[C_GD], K_GOLD
                return (pal[C_P2] if v > 0 else pal[C_P2D]), K_MOTIF
        dx_t = ((vx - (cx - 2.3) + 7.0) % w) - 7.0
        dy_t = vy - (7.5 - side * 4.55)
        if dx_t * dx_t + dy_t * dy_t <= 0.72:
            return pal[C_HI], K_MOTIF
    return _damask(x, y, pal)


def _w_byzantine(x, y, vx, vy, pal, dbl):
    w = 14.0
    dx = (vx % w) - 7.0
    dy = vy - 7.5
    r = math.sqrt(dx * dx + dy * dy)
    ang = math.atan2(dy, dx)
    sdx = ((vx + 7.0) % w) - 7.0
    jr = math.sqrt(sdx * sdx + dy * dy)
    if jr <= 0.95:
        return pal[C_JW], K_JEWEL
    if jr <= 1.65:
        return pal[C_GD], K_GOLD
    if 4.35 <= r <= 5.55:
        pearl = math.cos(16.0 * ang)
        if pearl > 0.25:
            return pal[C_HI], K_MOTIF
        if pearl > -0.35:
            return pal[C_GD], K_GOLD
        return pal[C_P1D], K_MOTIF
    if r < 4.35:
        if r <= 1.05:
            return pal[C_JW], K_JEWEL
        if r <= 1.68:
            return pal[C_GD], K_GOLD
        petal = math.cos(4.0 * ang)
        if petal > 0.20:
            return (pal[C_P1] if r > 2.6 else pal[C_HI]), K_MOTIF
        if petal > -0.25:
            return pal[C_P2], K_MOTIF
        return pal[C_P2D], K_MOTIF
    cd = math.sqrt(sdx * sdx + (abs(dy) - 5.1) ** 2)
    if cd <= 0.72:
        return pal[C_GD], K_GOLD
    if cd <= 1.65:
        return pal[C_P2D], K_MOTIF
    return _damask(x, y, pal)


def _w_chakana(x, y, vx, vy, pal, dbl):
    w = 14.0
    dx = abs((vx % w) - 7.0)
    dy = abs(vy - 7.5)
    if dx <= 0.95 and dy <= 0.95:
        return pal[C_JW], K_JEWEL
    if dx <= 1.65 and dy <= 1.65:
        return pal[C_GD], K_GOLD
    if (
        (dx <= 1.35 and dy <= 5.05) or (dx <= 5.05 and dy <= 1.35)
        or (dx <= 2.65 and dy <= 3.75) or (dx <= 3.75 and dy <= 2.65)
        or (dx <= 2.55 and dy <= 2.55)
    ):
        inner = (
            (dx <= 0.85 and dy <= 4.45) or (dx <= 4.45 and dy <= 0.85)
            or (dx <= 2.05 and dy <= 3.15) or (dx <= 3.15 and dy <= 2.05)
        )
        if not inner:
            return pal[C_HI], K_MOTIF
        return (pal[C_P2] if (dx <= 2.15 and dy <= 2.15) else pal[C_P1]), K_MOTIF
    if (
        (dx <= 1.85 and dy <= 5.55) or (dx <= 5.55 and dy <= 1.85)
        or (dx <= 3.15 and dy <= 4.25) or (dx <= 4.25 and dy <= 3.15)
    ):
        return pal[C_P1D], K_MOTIF
    sdx = abs(((vx + 7.0) % w) - 7.0)
    if sdx + (5.8 - dy) <= 2.15 and dy >= 3.8:
        if sdx <= 0.65 and dy <= 4.55:
            return pal[C_GD], K_GOLD
        return pal[C_P2D], K_MOTIF
    return _damask(x, y, pal)


def _w_tree(x, y, vx, vy, pal, dbl):
    dx = abs((vx % 16.0) - 8.0)
    arch_y = 13.75 - 0.165 * dx * dx
    if vy > arch_y + 0.45:
        if abs(dx - 5.2) <= 0.55 and abs(vy - 12.2) <= 0.55:
            return pal[C_GD], K_GOLD
        return (pal[C_P1D] if (x + y) % 4 else pal[C_BGH]), K_MOTIF
    if abs(vy - arch_y) <= 0.45 or dx >= 7.30:
        if dx <= 0.75 and vy >= 13.0:
            return pal[C_JW], K_JEWEL
        return pal[C_GD], K_GOLD
    if 1.6 <= vy <= 3.3 and dx <= (2.15 - (vy - 1.6) * 0.35):
        return (pal[C_GD], K_GOLD) if vy >= 2.85 else (pal[C_P1], K_MOTIF)
    if 3.2 <= vy <= 11.4 and dx <= 0.62:
        return (pal[C_GD] if dx <= 0.25 else pal[C_P1D]), K_GOLD
    for base_y, span in ((4.4, 3.6), (7.1, 4.4), (9.7, 2.8)):
        if 0.6 <= dx <= span + 0.8:
            by = base_y + 0.42 * dx
            if abs(vy - by) <= 0.72 and dx <= span:
                return (pal[C_P2] if vy >= by else pal[C_P2D]), K_MOTIF
            bd = math.sqrt((dx - span) ** 2 + (vy - (base_y + 0.42 * span)) ** 2)
            if bd <= 0.62:
                return pal[C_JW], K_JEWEL
            if bd <= 1.15:
                return pal[C_P1], K_MOTIF
    cd = math.sqrt(dx * dx + (vy - 11.9) ** 2)
    if cd <= 0.68:
        return pal[C_JW], K_JEWEL
    if cd <= 1.25:
        return pal[C_GD], K_GOLD
    if abs(dx - 4.6) <= 0.45 and abs(vy - 10.6) <= 0.45:
        return pal[C_HI], K_MOTIF
    return _damask(x, y, pal)


def _w_ikat(x, y, vx, vy, pal, dbl):
    fx = vx + 0.52 * math.sin(y * 2.47) + 0.26 * math.cos(y * 5.31)
    t = (
        math.sin(fx * 0.38) * math.cos((vy - 7.5) * 0.42)
        + 0.36 * math.cos(fx * 0.25 - vy * 0.34)
        + 0.24 * math.sin(fx * 0.76)
        + 1.10
    ) / 2.25
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    if t < 0.28:
        return pal[C_BG], K_GROUND
    if t < 0.44:
        return _lerp_rgb(pal[C_BGH], pal[C_P1D], (t - 0.28) / 0.16), K_MOTIF
    if t < 0.62:
        return _lerp_rgb(pal[C_P1D], pal[C_P1], (t - 0.44) / 0.18), K_MOTIF
    if t < 0.78:
        return _lerp_rgb(pal[C_P1], pal[C_P2], (t - 0.62) / 0.16), K_MOTIF
    if t < 0.90:
        return _lerp_rgb(pal[C_P2], pal[C_GD], (t - 0.78) / 0.12), K_GOLD
    if t < 0.96:
        return _lerp_rgb(pal[C_GD], pal[C_HI], (t - 0.90) / 0.06), K_GOLD
    return pal[C_JW], K_JEWEL


def _w_selburose(x, y, vx, vy, pal, dbl):
    dx = abs((vx % 16.0) - 8.0)
    dy = abs(vy - 7.5)
    s = dx + dy
    if s <= 1.25:
        return pal[C_JW], K_JEWEL
    if s <= 1.95:
        return pal[C_GD], K_GOLD
    card_h = (dx <= 4.75) and (dy <= max(0.0, 1.38 - 0.28 * abs(dx - 2.2)))
    card_v = (dy <= 4.85) and (dx <= max(0.0, 1.38 - 0.28 * abs(dy - 2.2)))
    if card_h or card_v:
        if dy <= 0.34 or dx <= 0.34:
            return pal[C_HI], K_MOTIF
        return (pal[C_P1] if s < 3.6 else pal[C_P1D]), K_MOTIF
    if abs(dx - dy) <= 1.05 and s <= 6.25 and dx >= 1.1 and dy >= 1.1:
        return (pal[C_HI] if abs(dx - dy) <= 0.32 else pal[C_P2]), K_MOTIF
    if abs(s - 6.75) <= 0.48:
        return pal[C_GD], K_GOLD
    ss = abs(((vx + 8.0) % 16.0) - 8.0) + dy
    if ss <= 1.55:
        return (pal[C_GD], K_GOLD) if ss <= 0.65 else (pal[C_P1D], K_MOTIF)
    return _damask(x, y, pal)


_GREEK_ROWS = (0b11011111, 0b01010000, 0b01011100, 0b01000100, 0b01111100)


def _w_greek(x, y, vx, vy, pal, dbl):
    if vy < 2.25 or vy > 12.75:
        if (x & 3) == 0 and (1.55 <= vy <= 2.25 or 12.75 <= vy <= 13.45):
            return pal[C_GD], K_GOLD
        return _damask(x, y, pal)
    if vy < 2.75 or vy > 12.25:
        return pal[C_GD], K_GOLD
    if vy < 3.45 or vy > 11.55:
        return pal[C_BG], K_GROUND
    gy_f = (vy - 3.45) / 1.62
    gx_f = (vx / 1.62) % 8.0
    ky = int(gy_f)
    if ky < 0:
        ky = 0
    elif ky > 4:
        ky = 4
    kx = int(gx_f) & 7
    fy = gy_f - ky
    fx = gx_f - int(gx_f)
    if (_GREEK_ROWS[ky] >> (7 - kx)) & 1:
        if 0.32 <= fx <= 0.68 and 0.32 <= fy <= 0.68:
            return pal[C_GD], K_GOLD
        if fy > 0.78 or fx < 0.22:
            return pal[C_HI], K_MOTIF
        return (pal[C_P1] if fy > 0.28 else pal[C_P1D]), K_MOTIF
    if (kx == 3 and ky == 3) or (kx == 6 and ky == 2):
        if 0.25 <= fx <= 0.75 and 0.25 <= fy <= 0.75:
            return pal[C_JW], K_JEWEL
        return pal[C_P2D], K_MOTIF
    return _damask(x, y, pal)


def _w_paisley(x, y, vx, vy, pal, dbl):
    w = 9.0
    cell = int(math.floor(vx / w))
    x_rel = (vx % w) - 4.5
    ty = (15.0 - vy) if (cell & 1) else vy
    lobe_d = math.sqrt((x_rel * 1.12) ** 2 + ((ty - 5.4) * 0.94) ** 2)
    hook_dist = abs(x_rel - 1.85 * math.sin((ty - 5.4) * 0.58)) if 5.4 <= ty <= 12.4 else 9.9
    hook_w = 1.52 * (1.0 - 0.54 * max(0.0, (ty - 5.4) / 7.0))
    in_lobe = lobe_d <= 3.15
    in_hook = (5.4 <= ty <= 12.4) and (hook_dist <= hook_w)
    if in_hook and ty >= 11.1:
        return pal[C_JW], K_JEWEL
    if in_lobe or in_hook:
        on_edge = (
            (in_lobe and lobe_d >= 2.60 and not (in_hook and hook_dist <= hook_w - 0.44))
            or (in_hook and hook_dist >= hook_w - 0.44 and not (in_lobe and lobe_d <= 2.58))
        )
        if on_edge:
            return pal[C_GD], K_GOLD
        inner_d = math.sqrt((x_rel * 1.22) ** 2 + ((ty - 5.2) * 1.06) ** 2)
        if inner_d <= 0.78:
            return pal[C_JW], K_JEWEL
        if inner_d <= 1.46:
            return pal[C_P2], K_MOTIF
        if inner_d <= 1.86:
            return pal[C_HI], K_MOTIF
        return (pal[C_P1] if x_rel < 0.35 else pal[C_P1D]), K_MOTIF
    bx = x_rel + 3.25
    by = ty - 10.8
    bd = math.sqrt(bx * bx + by * by)
    if bd <= 0.58:
        return pal[C_GD], K_GOLD
    if bd <= 1.22:
        return pal[C_P2], K_MOTIF
    return _damask(x, y, pal)


def _w_paracas(x, y, vx, vy, pal, dbl):
    w = 16.0
    y_wave = 7.5 + 3.65 * math.sin(vx * 0.392699)
    dy = vy - y_wave
    ady = abs(dy)
    if ady <= 1.95:
        if ady <= 0.62:
            if abs((vx % 4.0) - 2.0) + ady <= 0.85:
                return pal[C_JW], K_JEWEL
            return pal[C_GD], K_GOLD
        if ady <= 1.42:
            return (pal[C_P1] if dy > 0 else pal[C_P1D]), K_MOTIF
        return pal[C_HI], K_MOTIF
    cycle = vx % w
    for crest_x, side in ((4.0, 1.0), (12.0, -1.0)):
        px = abs(cycle - crest_x)
        py = (vy - y_wave) * side
        if px <= 2.3 and 1.95 < py <= 3.75:
            if px <= 0.55 or abs(px - 1.5) <= 0.45:
                return (pal[C_GD], K_GOLD) if py >= 3.15 else (pal[C_P2], K_MOTIF)
    for bay_x, side in ((4.0, -1.0), (12.0, 1.0)):
        bx = abs(cycle - bay_x)
        by = (vy - (7.5 + side * 4.4)) * side
        if bx + abs(by) <= 1.65:
            return (pal[C_GD], K_GOLD) if bx + abs(by) <= 0.72 else (pal[C_P2D], K_MOTIF)
    return _damask(x, y, pal)


# Motif table: (id, border_style [0=full, 1=braided, 2=beaded], curated_pal_indices, fn)
MOTIFS = (
    ("persian_medallion", 1, (0, 2, 3, 11), _w_persian),
    ("seigaiha",          0, (1, 10, 7, 0), _w_seigaiha),
    ("celtic_cables",     1, (8, 3, 11, 10), _w_celtic),
    ("zellige",           0, (5, 0, 3, 10), _w_zellige),
    ("bargello",          0, (11, 4, 5, 9), _w_bargello),
    ("kilim",             1, (0, 6, 4, 9), _w_kilim),
    ("navajo",            2, (6, 9, 4, 11), _w_navajo),
    ("vine",              1, (3, 8, 11, 0), _w_vine),
    ("byzantine",         2, (2, 0, 1, 8), _w_byzantine),
    ("chakana",           1, (4, 6, 9, 5), _w_chakana),
    ("tree_of_life",      2, (0, 3, 2, 1), _w_tree),
    ("ikat",              0, (5, 4, 7, 1), _w_ikat),
    ("selburose",         1, (7, 10, 2, 1), _w_selburose),
    ("greek_fret",        1, (10, 1, 2, 8), _w_greek),
    ("paisley",           1, (11, 0, 2, 9), _w_paisley),
    ("paracas",           2, (9, 4, 6, 5), _w_paracas),
)


def _selvedge(x, y, rows, dbl, pal, style):
    if style == 0:
        return None
    top = rows - 1
    if y == 0 or y == top:
        if style == 2:
            m = x & 3
            if m == 0:
                return pal[C_JW], K_JEWEL
            if m == 2:
                return pal[C_GD], K_GOLD
            return pal[C_BG], K_GROUND
        m = (x + (0 if y == 0 else 2)) & 3
        if m == 0:
            return pal[C_GD], K_GOLD
        if m == 1:
            return pal[C_HI], K_MOTIF
        if m == 2:
            return pal[C_P1D], K_MOTIF
        return pal[C_BG], K_GROUND
    if dbl and (y == 1 or y == top - 1):
        if style == 1 and (x % 6 == (0 if y == 1 else 3)):
            return pal[C_GD], K_GOLD
        return pal[C_BG], K_GROUND
    return None


def _divider(k, div_len, y, vy, pal):
    du = abs((k + 0.5) / float(div_len) - 0.5) * 2.0
    if du >= 0.80:
        return pal[C_BG], K_GROUND
    if du >= 0.60:
        return pal[C_GD], K_GOLD
    if du >= 0.42:
        return (pal[C_HI], K_MOTIF) if (y & 1) == 0 else (pal[C_BG], K_GROUND)
    dy_c = abs(vy - 7.5)
    d_dia = min(dy_c, abs(dy_c - 4.0)) + du * 2.2
    if d_dia <= 0.78:
        return pal[C_JW], K_JEWEL
    if d_dia <= 1.48:
        return pal[C_GD], K_GOLD
    if d_dia <= 2.15:
        return pal[C_P1], K_MOTIF
    return pal[C_BG], K_GROUND


def _weft_grain(rgb, kind, x, y):
    if kind == K_GROUND:
        return rgb
    mx = rgb[0] if rgb[0] > rgb[1] else rgb[1]
    if rgb[2] > mx:
        mx = rgb[2]
    if mx < 56:
        return rgb
    f = 1.0 + (0.025 if (y & 1) == 0 else -0.025) + 0.018 * math.sin(x * 0.77 + y * 1.43)
    return _scale_rgb(rgb, f)


def _make_blend_tables(g):
    fwd = array("H", [int(1023 * (v / 255.0) ** g + 0.5) for v in range(256)])
    inv = bytearray(1024)
    ig = 1.0 / g
    for i in range(1024):
        inv[i] = int(255 * (i / 1023.0) ** ig + 0.5)
    return fwd, inv


def _blit_col_py(fb, col, x, cols, rows):
    stride = cols * 3
    dst = x * 3
    src = 0
    end = rows * 3
    while src < end:
        fb[dst] = col[src]
        fb[dst + 1] = col[src + 1]
        fb[dst + 2] = col[src + 2]
        dst += stride
        src += 3


_blit_col = _blit_col_py
_IS_MP = lumitron_run.IS_MICROPYTHON


class _Deck:
    def __init__(self, n):
        self.n = n
        self.deck = []
        self.last = -1

    def next(self):
        if not self.deck:
            d = list(range(self.n))
            for i in range(self.n - 1, 0, -1):
                j = random.randint(0, i)
                d[i], d[j] = d[j], d[i]
            if d[-1] == self.last:
                d[0], d[-1] = d[-1], d[0]
            self.deck = d
        self.last = self.deck.pop()
        return self.last


def _find_motif(val):
    if not val or val == "auto":
        return -1
    for i, m in enumerate(MOTIFS):
        if m[0] == val:
            return i
    return -1


def _find_pal(val):
    if not val or val == "curated" or val == "auto":
        return -1
    for i, pid in enumerate(PALETTE_IDS):
        if pid == val:
            return i
    return -1


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    cb = rows * 3
    x_scale = (cols - 1) / 10.0 if rows >= cols else (rows - 1) / 10.0
    dbl = rows >= 24 or (cols * rows >= 400)
    vy_tab = tuple(y * 15.0 / float(rows - 1) for y in range(rows))
    scroll_speed = 2.1 * x_scale
    chap_len = max(8, int(32 * x_scale + 0.5))
    div_len = max(3, int(5 * x_scale + 0.5))

    ctx.out.hue_guard = True

    substeps = 4
    if _IS_MP:
        gc.collect()
        free = gc.mem_free()
        if free < 100000:
            substeps = 1
        elif free < 180000:
            substeps = 2

    fl, il = _make_blend_tables(BLEND_GAMMA_LIGHT)
    fm, im = _make_blend_tables(BLEND_GAMMA)

    palettes = _unpack_palettes()
    m_deck = _Deck(len(MOTIFS))
    p_deck = _Deck(len(palettes))

    motif_opt = ctx.param("motif", "auto")
    pal_opt = ctx.param("palette", "curated")
    fixed_m = _find_motif(motif_opt)
    fixed_p = _find_pal(pal_opt)

    def pick_motif():
        return fixed_m if fixed_m >= 0 else m_deck.next()

    def pick_pal(m_idx, prev_p):
        if fixed_p >= 0:
            return fixed_p
        cands = MOTIFS[m_idx][2]
        if prev_p >= 0 and len(cands) > 1:
            cands = [c for c in cands if c != prev_p]
        return cands[random.randint(0, len(cands) - 1)] if cands else p_deck.next()

    cur_m = pick_motif()
    nxt_m = pick_motif()
    cur_p = pick_pal(cur_m, -1)
    nxt_p = pick_pal(nxt_m, cur_p)
    in_div = False
    div_step = 0
    chap_cnt = 0

    col_cache = {}
    q_cache = {}
    gen_x = 0
    min_col = 0
    offset = float(cols + 1)
    icol = cols + 1
    q = 0
    sim_t = 0.0

    def gen_col(wx):
        nonlocal cur_m, nxt_m, cur_p, nxt_p, in_div, div_step, chap_cnt
        vx = wx / x_scale
        if in_div:
            pal = _blend_pal(palettes[cur_p], palettes[nxt_p], (div_step + 0.5) / float(div_len))
            div_k = div_step
            m_fn = None
            b_style = 0
        else:
            pal = palettes[cur_p]
            div_k = 0
            m_info = MOTIFS[cur_m]
            b_style = m_info[1]
            m_fn = m_info[3]

        data = bytearray(cb)
        kinds = bytearray(rows)
        meta = bytearray()
        off = 0
        for y in range(rows):
            vy = vy_tab[y]
            if in_div:
                rgb, kind = _divider(div_k, div_len, y, vy, pal)
            else:
                b = _selvedge(wx, y, rows, dbl, pal, b_style)
                if b is not None:
                    rgb, kind = b
                else:
                    rgb, kind = m_fn(wx, y, vx, vy, pal, dbl)
            rgb = _weft_grain(rgb, kind, wx, y)
            data[off] = rgb[0]
            data[off + 1] = rgb[1]
            data[off + 2] = rgb[2]
            kinds[y] = kind
            if kind >= K_GOLD:
                meta.append(y)
                meta.append(255)
                meta.append(255 if kind == K_JEWEL else 0)
            off += 3

        col_cache[wx] = (data, kinds, bytes(meta) if meta else None)

        if in_div:
            div_step += 1
            if div_step >= div_len:
                in_div = False
                div_step = 0
                chap_cnt = 0
                cur_m = nxt_m
                cur_p = nxt_p
                nxt_m = pick_motif()
                nxt_p = pick_pal(nxt_m, cur_p)
        else:
            chap_cnt += 1
            if chap_cnt >= chap_len:
                if fixed_m >= 0 and fixed_p >= 0:
                    chap_cnt = 0
                else:
                    in_div = True
                    div_step = 0

    def get_col(wx):
        nonlocal gen_x
        c = col_cache.get(wx)
        if c is None:
            while gen_x <= wx:
                gen_col(gen_x)
                gen_x += 1
            c = col_cache[wx]
        return c

    def get_qcol(wx, step_q):
        key = wx * substeps + step_q
        c = q_cache.get(key)
        if c is not None:
            return c
        mp = get_col(wx - 1 if wx > 0 else 0)[0]
        ma, ka, _ = get_col(wx)
        mb, kb, _ = get_col(wx + 1)
        mn = get_col(wx + 2)[0]
        wb = (step_q * 256) // substeps
        wa = 256 - wb
        data = bytearray(cb)
        meta = bytearray()
        o = 0
        for y in range(rows):
            ra, ga, ba = ma[o], ma[o + 1], ma[o + 2]
            rb, gb, bb = mb[o], mb[o + 1], mb[o + 2]
            k_a = ka[y]
            k_b = kb[y]
            if ra == rb and ga == gb and ba == bb:
                data[o] = ra
                data[o + 1] = ga
                data[o + 2] = ba
            elif k_a == K_GROUND and k_b == K_GROUND:
                # Ground and its damask lines sit at PWM 0..3, where a blend lights each
                # channel at a different substep (black/grey lines flash purple, blue ones
                # cyan). Snap to the nearer column instead: the line steps, never re-hues.
                if wb < 128:
                    data[o] = ra
                    data[o + 1] = ga
                    data[o + 2] = ba
                else:
                    data[o] = rb
                    data[o + 1] = gb
                    data[o + 2] = bb
            else:
                la = (2 * ra + 5 * ga + ba) >> 3
                lb = (2 * rb + 5 * gb + bb) >> 3
                if (k_a == K_GROUND) != (k_b == K_GROUND):
                    fg_lit = (la > lb) if k_b == K_GROUND else (lb > la)
                    f, iv = (fl, il) if fg_lit else (None, None)
                else:
                    dl = la - lb
                    if dl < 0:
                        dl = -dl
                    if dl < 36:
                        f, iv = fm, im
                    else:
                        lp = (2 * mp[o] + 5 * mp[o + 1] + mp[o + 2]) >> 3
                        ln = (2 * mn[o] + 5 * mn[o + 1] + mn[o + 2]) >> 3
                        l_out = (lp + ln) >> 1
                        l_mid = (la + lb) >> 1
                        if l_out > l_mid + 12:
                            f, iv = None, None
                        elif l_out < l_mid - 12:
                            f, iv = fl, il
                        else:
                            f, iv = fm, im
                if f is None:
                    data[o] = ra + (((rb - ra) * wb) >> 8)
                    data[o + 1] = ga + (((gb - ga) * wb) >> 8)
                    data[o + 2] = ba + (((bb - ba) * wb) >> 8)
                else:
                    data[o] = iv[(f[ra] * wa + f[rb] * wb) >> 8]
                    data[o + 1] = iv[(f[ga] * wa + f[gb] * wb) >> 8]
                    data[o + 2] = iv[(f[ba] * wa + f[bb] * wb) >> 8]
            if k_a >= K_GOLD or k_b >= K_GOLD:
                sw = ((255 if k_a >= K_GOLD else 0) * wa + (255 if k_b >= K_GOLD else 0) * wb) >> 8
                jw = ((255 if k_a == K_JEWEL else 0) * wa + (255 if k_b == K_JEWEL else 0) * wb) >> 8
                if sw > 24:
                    meta.append(y)
                    meta.append(sw)
                    meta.append(jw)
            o += 3
        res = (data, bytes(meta) if meta else None)
        q_cache[key] = res
        return res

    def reset_loom():
        nonlocal cur_m, nxt_m, cur_p, nxt_p, in_div, div_step, chap_cnt, gen_x, min_col
        col_cache.clear()
        q_cache.clear()
        in_div = False
        div_step = 0
        chap_cnt = 0
        cur_m = pick_motif()
        nxt_m = pick_motif()
        cur_p = pick_pal(cur_m, -1)
        nxt_p = pick_pal(nxt_m, cur_p)
        gen_x = max(0, icol - cols - 1)
        min_col = gen_x
        if _IS_MP:
            gc.collect()

    # Prewarm initial visible columns so frame 0 is full immediately
    get_col(icol + 2)
    if substeps > 1:
        for w in range(icol - cols + 1, icol + 1):
            for sq in range(1, substeps):
                get_qcol(w, sq)

    sin = math.sin
    gamma_c = lumitron_out._curve(LED_GAMMA)
    ticks_diff = lumitron_run.ticks_diff
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = ticks_diff(now, last_ms)
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 200:
            dt_ms = 200
        last_ms = now

        new_m = ctx.param("motif", "auto")
        new_p = ctx.param("palette", "curated")
        if new_m != motif_opt or new_p != pal_opt:
            motif_opt = new_m
            pal_opt = new_p
            fixed_m = _find_motif(motif_opt)
            fixed_p = _find_pal(pal_opt)
            reset_loom()

        sheen_on = ctx.param("sheen", True)
        spd = ctx.param("speed", 1.0)
        if spd < 0.1:
            spd = 0.1
        elif spd > 4.0:
            spd = 4.0

        dt = (dt_ms / 1000.0) * spd
        sim_t += dt
        sway = 1.0 + SCROLL_SWAY * sin(sim_t * SCROLL_SWAY_W)
        offset += scroll_speed * sway * dt
        ic = int(offset)
        if ic != icol:
            icol = ic
            keep_from = ic - cols - 1
            while min_col < keep_from:
                col_cache.pop(min_col, None)
                for sq in range(1, substeps):
                    q_cache.pop(min_col * substeps + sq, None)
                min_col += 1
        nq = int((offset - ic) * substeps)
        q = nq if nq < substeps else substeps - 1

        hdr = []
        frac = q / float(substeps) if substeps > 1 else 0.0
        ph1 = sim_t * 1.15
        ph2 = -sim_t * 0.72

        for x in range(cols):
            w = ic - x
            if q and substeps > 1:
                c = q_cache.get(w * substeps + q)
                if c is None:
                    c = get_qcol(w, q)
                col_buf, meta = c[0], c[1]
            else:
                c = col_cache.get(w)
                if c is None:
                    c = get_col(w)
                col_buf, meta = c[0], c[2]

            _blit_col(fb, col_buf, x, cols, rows)

            if sheen_on and meta is not None:
                xf = x + frac
                n = len(meta)
                j = 0
                while j < n:
                    y = meta[j]
                    sw = meta[j + 1]
                    jw = meta[j + 2]
                    w1 = 0.5 + 0.5 * sin(xf * 0.34 - y * 0.22 + ph1)
                    w2 = 0.5 + 0.5 * sin(xf * 0.19 + y * 0.29 + ph2)
                    wave = w1 * w1 * 0.72 + w2 * w2 * 0.28
                    if wave > 0.28:
                        p = y * cols + x
                        i = p * 3
                        lift = int(((wave - 0.28) / 0.72) * (sw * 72 >> 8))
                        if lift > 0:
                            r = fb[i]
                            g = fb[i + 1]
                            b = fb[i + 2]
                            fb[i] = r + (((255 - r) * lift) >> 8)
                            fb[i + 1] = g + (((244 - g) * lift) >> 8)
                            fb[i + 2] = b + (((210 - b) * lift) >> 8)
                        if jw > 48 and wave > 0.66:
                            k2 = HDR_PEAK * ((wave - 0.66) / 0.34) * (jw / 255.0)
                            hdr.append((
                                p,
                                int(k2 * gamma_c[fb[i]]),
                                int(k2 * gamma_c[fb[i + 1]]),
                                int(k2 * gamma_c[fb[i + 2]]),
                            ))
                    j += 3

        # Prewarm 1 upcoming column or substep ahead of icol so scroll transitions don't spike
        if gen_x <= ic + 3:
            gen_col(gen_x)
            gen_x += 1
        elif substeps > 1:
            nw = ic + 1
            base_k = nw * substeps
            for sq in range(1, substeps):
                if (base_k + sq) not in q_cache:
                    get_qcol(nw, sq)
                    break

        ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
