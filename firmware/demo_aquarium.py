"""demo_aquarium.py -- Relaxing Lo-Fi Desktop Aquarium Simulation (coordinator scene)."""

import math
import random

import lumitron_run

TITLE = "AQUARIUM"
BRIGHTNESS = 0.16
FRAME_MS = 28

MOOD_DURATION_S = 75.0
MOOD_TRANSITION_S = 8.0

# 4 moods x 5 RGB triples (15 B each): surface, midwater, deep, bed, caustic
# Deep/bed channels lifted slightly above BLACK_POINT=8 so dark water stays softly visible.
_MOOD_RGB = bytes((
    # 0: Sunlit Tropical Reef
    32, 190, 220,  12, 85, 160,  10, 32, 74,  20, 26, 44,  230, 250, 235,
    # 1: Bioluminescent Twilight
    38, 55, 140,   16, 32, 92,   12, 20, 58,  18, 22, 42,  40, 215, 245,
    # 2: Emerald Kelp Lagoon
    28, 175, 130,  10, 95, 85,   10, 44, 46,  16, 34, 30,  195, 245, 180,
    # 3: Moonlit Midnight Porthole
    45, 80, 135,   14, 32, 74,   10, 18, 46,  16, 22, 38,  175, 210, 245,
))
_MOOD_AMP = (0.28, 0.22, 0.25, 0.20)
_MOOD_MAP = {"reef": 0, "twilight": 1, "kelp": 2, "midnight": 3}

# 3 giant species x 3 RGB triples (9 B each): body, belly, highlight
_GIANT_RGB = bytes((
    26, 44, 88,   58, 92, 142,   95, 145, 205,   # 0: Manta Ray
    22, 38, 76,   46, 74, 120,   120, 195, 240,  # 1: Whale Shark
    45, 32, 85,   75, 55, 125,   145, 115, 210,  # 2: Majestic Moonfish
))
# (length, speed) per giant species
_GIANT_META = ((4.5, 0.28), (5.6, 0.22), (3.8, 0.32))

# 4 cruiser species x 3 RGB triples (9 B each): head, body, tail
_CRUISER_RGB = bytes((
    255, 115, 20,  245, 248, 255,  255, 105, 15,  # 0: Clownfish
    255, 215, 30,  245, 185, 20,   255, 235, 80,  # 1: Golden Tang
    185, 35, 215,  255, 165, 25,   255, 200, 45,  # 2: Royal Gramma
    35, 230, 140,  20, 185, 175,   80, 245, 220,  # 3: Jade Guppy
))
_CRUISER_SPD = (0.85, 0.95, 1.05, 0.75)

# 3 school palettes x 3 RGB triples (9 B each): dorsal, ventral, tail
_SCHOOL_RGB = bytes((
    25, 215, 255,  255, 38, 75,   180, 240, 255,  # 0: Neon Tetras
    255, 220, 45,  255, 110, 30,  255, 245, 160,  # 1: Golden Minnows
    45, 245, 165,  20, 165, 210,  160, 255, 220,  # 2: Green Chromis
))

# High-res Moonfish disc offsets: (ox, oy, is_belly, alpha)
_MOON_DISC = (
    (1.4, 0.0, 1, 0.74), (0.5, 0.8, 0, 0.72), (0.5, 0.0, 1, 0.76), (0.5, -0.8, 0, 0.72),
    (-0.5, 0.9, 0, 0.70), (-0.5, 0.0, 0, 0.72), (-0.5, -0.9, 0, 0.70), (-1.4, 0.0, 0, 0.64),
)

# Life density presets: (max_giants_lo, max_giants_hi, max_cruisers_lo, max_cruisers_hi,
#                        max_schools_lo, max_schools_hi, spawn_delay_scale)
_LIFE_CFG = {
    "calm": (1, 1, 2, 3, 1, 2, 1.55),
    "lively": (2, 2, 3, 5, 2, 3, 1.0),
    "bustling": (2, 3, 4, 7, 3, 4, 0.62),
}


def _splat(fb, cols, rows, fx, fy, r, g, b, alpha, additive):
    """Zero-allocation bilinear sub-pixel splat directly into ctx.fb."""
    if fx < -1.0 or fx > cols or fy < -1.0 or fy > rows:
        return
    x0 = int(fx)
    if fx < x0:
        x0 -= 1
    y0 = int(fy)
    if fy < y0:
        y0 -= 1
    wx = fx - x0
    wy = fy - y0
    omx = 1.0 - wx
    omy = 1.0 - wy

    # Row y0
    if 0 <= y0 < rows:
        row_off = y0 * cols
        if 0 <= x0 < cols:
            eff = omx * omy * alpha
            if eff > 0.01:
                o = (row_off + x0) * 3
                if additive:
                    nr = fb[o] + int(r * eff)
                    ng = fb[o + 1] + int(g * eff)
                    nb = fb[o + 2] + int(b * eff)
                else:
                    inv = 1.0 - eff
                    nr = int(fb[o] * inv + r * eff)
                    ng = int(fb[o + 1] * inv + g * eff)
                    nb = int(fb[o + 2] * inv + b * eff)
                fb[o] = 255 if nr > 255 else (0 if nr < 0 else nr)
                fb[o + 1] = 255 if ng > 255 else (0 if ng < 0 else ng)
                fb[o + 2] = 255 if nb > 255 else (0 if nb < 0 else nb)
        x1 = x0 + 1
        if 0 <= x1 < cols:
            eff = wx * omy * alpha
            if eff > 0.01:
                o = (row_off + x1) * 3
                if additive:
                    nr = fb[o] + int(r * eff)
                    ng = fb[o + 1] + int(g * eff)
                    nb = fb[o + 2] + int(b * eff)
                else:
                    inv = 1.0 - eff
                    nr = int(fb[o] * inv + r * eff)
                    ng = int(fb[o + 1] * inv + g * eff)
                    nb = int(fb[o + 2] * inv + b * eff)
                fb[o] = 255 if nr > 255 else (0 if nr < 0 else nr)
                fb[o + 1] = 255 if ng > 255 else (0 if ng < 0 else ng)
                fb[o + 2] = 255 if nb > 255 else (0 if nb < 0 else nb)

    # Row y0 + 1
    y1 = y0 + 1
    if 0 <= y1 < rows:
        row_off = y1 * cols
        if 0 <= x0 < cols:
            eff = omx * wy * alpha
            if eff > 0.01:
                o = (row_off + x0) * 3
                if additive:
                    nr = fb[o] + int(r * eff)
                    ng = fb[o + 1] + int(g * eff)
                    nb = fb[o + 2] + int(b * eff)
                else:
                    inv = 1.0 - eff
                    nr = int(fb[o] * inv + r * eff)
                    ng = int(fb[o + 1] * inv + g * eff)
                    nb = int(fb[o + 2] * inv + b * eff)
                fb[o] = 255 if nr > 255 else (0 if nr < 0 else nr)
                fb[o + 1] = 255 if ng > 255 else (0 if ng < 0 else ng)
                fb[o + 2] = 255 if nb > 255 else (0 if nb < 0 else nb)
        x1 = x0 + 1
        if 0 <= x1 < cols:
            eff = wx * wy * alpha
            if eff > 0.01:
                o = (row_off + x1) * 3
                if additive:
                    nr = fb[o] + int(r * eff)
                    ng = fb[o + 1] + int(g * eff)
                    nb = fb[o + 2] + int(b * eff)
                else:
                    inv = 1.0 - eff
                    nr = int(fb[o] * inv + r * eff)
                    ng = int(fb[o + 1] * inv + g * eff)
                    nb = int(fb[o + 2] * inv + b * eff)
                fb[o] = 255 if nr > 255 else (0 if nr < 0 else nr)
                fb[o + 1] = 255 if ng > 255 else (0 if ng < 0 else ng)
                fb[o + 2] = 255 if nb > 255 else (0 if nb < 0 else nb)


def _mood_colors(t, mood_key, out_rgb):
    """Fill 15-element int list out_rgb (surf, mid, deep, bed, caustic) and return caustic_amp."""
    rgb = _MOOD_RGB
    fixed = _MOOD_MAP.get(mood_key)
    if fixed is not None:
        base = fixed * 15
        for i in range(15):
            out_rgb[i] = rgb[base + i]
        return _MOOD_AMP[fixed]

    num = 4
    cycle_t = t % (MOOD_DURATION_S * num)
    idx = int(cycle_t // MOOD_DURATION_S)
    elapsed = cycle_t - idx * MOOD_DURATION_S
    base_a = idx * 15
    if elapsed > (MOOD_DURATION_S - MOOD_TRANSITION_S):
        mix = (elapsed - (MOOD_DURATION_S - MOOD_TRANSITION_S)) / MOOD_TRANSITION_S
        mix = mix * mix * (3.0 - 2.0 * mix)
        nxt = (idx + 1) % num
        base_b = nxt * 15
        for i in range(15):
            va = rgb[base_a + i]
            out_rgb[i] = int(va + (rgb[base_b + i] - va) * mix)
        return _MOOD_AMP[idx] * (1.0 - mix) + _MOOD_AMP[nxt] * mix

    for i in range(15):
        out_rgb[i] = rgb[base_a + i]
    return _MOOD_AMP[idx]


def _spawn_bubble(cols, sx, sy, start_y=None):
    roll = random.random()
    if roll < 0.50:
        ax = 1.2 * sx
    elif roll < 0.90:
        ax = 8.8 * sx
    else:
        ax = 5.0 * sx
    ax += random.uniform(-0.35, 0.35) * sx
    if ax < 0.5:
        ax = 0.5
    elif ax > cols - 1.5:
        ax = cols - 1.5
    by = (0.5 * sy) if start_y is None else start_y
    return [
        ax,
        by,
        random.uniform(0.85, 1.5) * sy,
        random.uniform(1.8, 3.2),
        random.uniform(0.0, 6.28),
    ]


def _spawn_giant(cols, rows, sx, size_scale, start_x=None):
    kind = random.randint(0, 2)
    d = 1 if random.randint(0, 1) == 0 else -1
    length, spd = _GIANT_META[kind]
    scaled_len = length * size_scale
    speed = spd * sx * random.uniform(0.85, 1.15)
    depth_y = random.uniform(rows * 0.28, rows * 0.72)
    if start_x is None:
        x = (-scaled_len - 1.0) if d == 1 else (cols + scaled_len + 1.0)
    else:
        x = start_x
    # [kind, dir, x, y, depth_y, speed, scaled_len, phase_seed]
    return [kind, d, x, depth_y, depth_y, speed, scaled_len, random.uniform(0.0, 6.28)]


def _spawn_cruiser(cols, rows, sx, size_scale, start_x=None):
    kind = random.randint(0, 3)
    d = 1 if random.randint(0, 1) == 0 else -1
    base_spd = _CRUISER_SPD[kind] * sx * random.uniform(0.9, 1.2)
    depth_y = random.uniform(rows * 0.19, rows * 0.81)
    margin = 3.0 * size_scale
    if start_x is None:
        x = -margin if d == 1 else (cols + margin)
    else:
        x = start_x
    # [kind, dir, x, y, depth_y, base_spd, phase_seed, tail_phase]
    return [kind, d, x, depth_y, depth_y, base_spd, random.uniform(0.0, 6.28), random.uniform(0.0, 6.28)]


def _spawn_school(cols, rows, sx, sy, hi, start_x=None):
    pal = random.randint(0, 2)
    d = 1 if random.randint(0, 1) == 0 else -1
    base_spd = random.uniform(1.05, 1.45) * sx
    depth_y = random.uniform(rows * 0.25, rows * 0.78)
    margin = 4.5 * sx
    if start_x is None:
        x = -margin if d == 1 else (cols + margin)
    else:
        x = start_x
    count = random.randint(7, 12) if hi else random.randint(4, 7)
    members = []
    for _ in range(count):
        ox = -d * random.uniform(0.3, 2.2) * sx
        oy = random.uniform(-0.85, 0.85) * sy
        members.append((ox, oy, random.uniform(0.0, 6.28)))
    # [pal, dir, x, y, depth_y, base_spd, swim_phase, members]
    return [pal, d, x, depth_y, depth_y, base_spd, random.uniform(0.0, 6.28), members]


def _render_giant(fb, hdr, cols, rows, hi, g, t):
    kind, d, cx, cy, _, _, _, phase = g
    off = kind * 9
    rgb = _GIANT_RGB
    br, bg, bb = rgb[off], rgb[off + 1], rgb[off + 2]
    lr, lg, lb = rgb[off + 3], rgb[off + 4], rgb[off + 5]
    hr, hg, hb = rgb[off + 6], rgb[off + 7], rgb[off + 8]
    stroke = math.sin(t * 1.6 + phase)
    splat = _splat

    if not hi:
        if kind == 0:  # Manta
            wf = stroke * 0.65
            splat(fb, cols, rows, cx, cy, br, bg, bb, 0.68, False)
            splat(fb, cols, rows, cx + d * 0.8, cy, lr, lg, lb, 0.72, False)
            splat(fb, cols, rows, cx - d * 0.7, cy + 1.1 + wf, br, bg, bb, 0.62, False)
            splat(fb, cols, rows, cx - d * 0.7, cy - 1.1 - wf, lr, lg, lb, 0.62, False)
            splat(fb, cols, rows, cx - d * 1.4, cy + 1.4 + wf * 1.2, hr, hg, hb, 0.55, False)
            splat(fb, cols, rows, cx - d * 1.4, cy - 1.4 - wf * 1.2, hr, hg, hb, 0.55, False)
            splat(fb, cols, rows, cx - d * 1.8, cy + stroke * 0.3, br, bg, bb, 0.45, False)
        elif kind == 1:  # Whale Shark
            tw = stroke * 0.55
            splat(fb, cols, rows, cx + d * 1.8, cy, lr, lg, lb, 0.74, False)
            splat(fb, cols, rows, cx + d * 0.6, cy + 0.3, br, bg, bb, 0.72, False)
            splat(fb, cols, rows, cx - d * 0.5, cy + 0.2, br, bg, bb, 0.68, False)
            splat(fb, cols, rows, cx + d * 0.6, cy - 0.4, lr, lg, lb, 0.65, False)
            splat(fb, cols, rows, cx + d * 0.2, cy + 1.1, br, bg, bb, 0.58, False)
            splat(fb, cols, rows, cx + d * 0.3, cy + 0.6, hr, hg, hb, 0.65, False)
            splat(fb, cols, rows, cx - d * 0.4, cy + 0.5, hr, hg, hb, 0.60, False)
            tx = cx - d * 1.6
            splat(fb, cols, rows, tx, cy + tw * 0.5, br, bg, bb, 0.62, False)
            splat(fb, cols, rows, tx - d * 0.8, cy + 0.7 + tw, hr, hg, hb, 0.52, False)
            splat(fb, cols, rows, tx - d * 0.8, cy - 0.7 + tw, br, bg, bb, 0.52, False)
        else:  # Moonfish
            fw = stroke * 0.4
            splat(fb, cols, rows, cx + d * 0.8, cy, lr, lg, lb, 0.75, False)
            splat(fb, cols, rows, cx, cy, br, bg, bb, 0.72, False)
            splat(fb, cols, rows, cx - d * 0.8, cy, br, bg, bb, 0.65, False)
            splat(fb, cols, rows, cx - d * 0.2, cy + 1.1, br, bg, bb, 0.65, False)
            splat(fb, cols, rows, cx - d * 0.4, cy + 1.8 + fw, hr, hg, hb, 0.55, False)
            splat(fb, cols, rows, cx - d * 0.2, cy - 1.1, br, bg, bb, 0.65, False)
            splat(fb, cols, rows, cx - d * 0.4, cy - 1.8 - fw, hr, hg, hb, 0.55, False)
        return

    # High-resolution silhouettes (21x31 / 21x32)
    if kind == 0:  # Manta
        flap = stroke * 1.15
        splat(fb, cols, rows, cx + d * 1.8, cy, lr, lg, lb, 0.70, False)
        splat(fb, cols, rows, cx + d * 0.9, cy, lr, lg, lb, 0.74, False)
        splat(fb, cols, rows, cx, cy, br, bg, bb, 0.72, False)
        splat(fb, cols, rows, cx - d * 0.9, cy, br, bg, bb, 0.68, False)
        splat(fb, cols, rows, cx - d * 1.8, cy + stroke * 0.2, br, bg, bb, 0.60, False)
        splat(fb, cols, rows, cx + d * 0.1, cy + 1.0 + flap * 0.35, br, bg, bb, 0.68, False)
        splat(fb, cols, rows, cx + d * 0.1, cy - 1.0 - flap * 0.35, lr, lg, lb, 0.66, False)
        splat(fb, cols, rows, cx - d * 0.8, cy + 1.9 + flap * 0.75, br, bg, bb, 0.64, False)
        splat(fb, cols, rows, cx - d * 0.8, cy - 1.9 - flap * 0.75, lr, lg, lb, 0.62, False)
        splat(fb, cols, rows, cx - d * 1.6, cy + 2.7 + flap * 1.15, hr, hg, hb, 0.58, False)
        splat(fb, cols, rows, cx - d * 1.6, cy - 2.7 - flap * 1.15, hr, hg, hb, 0.56, False)
        splat(fb, cols, rows, cx - d * 2.7, cy + stroke * 0.45, br, bg, bb, 0.48, False)
        splat(fb, cols, rows, cx - d * 3.5, cy + stroke * 0.70, br, bg, bb, 0.35, False)
    elif kind == 1:  # Whale Shark
        wag = stroke * 0.95
        splat(fb, cols, rows, cx + d * 3.2, cy + 0.1, lr, lg, lb, 0.72, False)
        splat(fb, cols, rows, cx + d * 2.2, cy + 0.4, br, bg, bb, 0.74, False)
        splat(fb, cols, rows, cx + d * 2.2, cy - 0.5, lr, lg, lb, 0.68, False)
        seg = 0
        for ox in (1.1, 0.0, -1.1, -2.1):
            splat(fb, cols, rows, cx + d * ox, cy + 0.5, br, bg, bb, 0.72 - seg * 0.03, False)
            splat(fb, cols, rows, cx + d * ox, cy - 0.5, lr, lg, lb, 0.66 - seg * 0.03, False)
            seg += 1
        splat(fb, cols, rows, cx + d * 0.4, cy + 1.4, br, bg, bb, 0.64, False)
        splat(fb, cols, rows, cx + d * 0.1, cy + 2.2, br, bg, bb, 0.52, False)
        splat(fb, cols, rows, cx + d * 1.1, cy - 1.4, lr, lg, lb, 0.55, False)
        for ox in (1.4, 0.4, -0.6, -1.5):
            sx_p = cx + d * ox
            sy_p = cy + 0.85
            splat(fb, cols, rows, sx_p, sy_p, hr, hg, hb, 0.65, False)
            ix = int(sx_p + 0.5)
            iy = int(sy_p + 0.5)
            if 0 <= ix < cols and 0 <= iy < rows:
                hdr.append((iy * cols + ix, 30, 56, 74))
        tx = cx - d * 3.1
        splat(fb, cols, rows, tx, cy + wag * 0.45, br, bg, bb, 0.64, False)
        splat(fb, cols, rows, tx - d * 0.9, cy + 0.9 + wag * 0.85, br, bg, bb, 0.58, False)
        splat(fb, cols, rows, tx - d * 1.4, cy + 1.6 + wag, hr, hg, hb, 0.50, False)
        splat(fb, cols, rows, tx - d * 0.9, cy - 0.9 + wag * 0.85, br, bg, bb, 0.55, False)
    else:  # Moonfish
        fw = stroke * 0.70
        for ox, oy, is_b, a in _MOON_DISC:
            if is_b:
                splat(fb, cols, rows, cx + d * ox, cy + oy, lr, lg, lb, a, False)
            else:
                splat(fb, cols, rows, cx + d * ox, cy + oy, br, bg, bb, a, False)
        splat(fb, cols, rows, cx - d * 0.3, cy + 1.9, br, bg, bb, 0.64, False)
        splat(fb, cols, rows, cx - d * 0.7, cy + 2.9 + fw * 0.7, hr, hg, hb, 0.58, False)
        splat(fb, cols, rows, cx - d * 1.0, cy + 3.6 + fw, hr, hg, hb, 0.45, False)
        splat(fb, cols, rows, cx - d * 0.3, cy - 1.9, br, bg, bb, 0.64, False)
        splat(fb, cols, rows, cx - d * 0.7, cy - 2.9 - fw * 0.7, hr, hg, hb, 0.58, False)
        splat(fb, cols, rows, cx - d * 1.0, cy - 3.6 - fw, hr, hg, hb, 0.45, False)


def _render_cruiser(fb, cols, rows, hi, c, t):
    kind, d, cx, cy, _, _, _, tail_phase = c
    off = kind * 9
    rgb = _CRUISER_RGB
    hr, hg, hb = rgb[off], rgb[off + 1], rgb[off + 2]
    br, bg, bb = rgb[off + 3], rgb[off + 4], rgb[off + 5]
    stroke = math.sin(t * 3.5 + tail_phase)
    glow = 0.70 + 0.30 * (stroke if stroke > 0.0 else 0.0)
    tr = int(rgb[off + 6] * glow)
    tg = int(rgb[off + 7] * glow)
    tb = int(rgb[off + 8] * glow)
    splat = _splat

    if not hi:
        wag = stroke * 0.28
        splat(fb, cols, rows, cx + d * 0.6, cy, hr, hg, hb, 0.92, False)
        splat(fb, cols, rows, cx, cy, br, bg, bb, 0.88, False)
        splat(fb, cols, rows, cx - d * 0.7, cy + wag, tr, tg, tb, 0.78, False)
    else:
        wag = stroke * 0.48
        splat(fb, cols, rows, cx + d * 1.15, cy, hr, hg, hb, 0.94, False)
        splat(fb, cols, rows, cx + d * 0.25, cy + 0.38, br, bg, bb, 0.90, False)
        splat(fb, cols, rows, cx + d * 0.25, cy - 0.38, br, bg, bb, 0.86, False)
        splat(fb, cols, rows, cx - d * 0.55, cy, hr, hg, hb, 0.88, False)
        splat(fb, cols, rows, cx - d * 1.35, cy + 0.35 + wag, tr, tg, tb, 0.76, False)
        splat(fb, cols, rows, cx - d * 1.35, cy - 0.35 + wag, tr, tg, tb, 0.76, False)


def _render_school(fb, hdr, cols, rows, hi, s, t):
    pal, d, sx, sy, _, _, _, members = s
    off = pal * 9
    rgb = _SCHOOL_RGB
    dr, dg, db = rgb[off], rgb[off + 1], rgb[off + 2]
    vr, vg, vb = rgb[off + 3], rgb[off + 4], rgb[off + 5]
    tr0, tg0, tb0 = rgb[off + 6], rgb[off + 7], rgb[off + 8]
    body_s = 1.35 if hi else 1.0
    amp_y = 0.24 if hi else 0.18
    amp_x = 0.18 if hi else 0.12
    sin = math.sin
    cos = math.cos
    splat = _splat

    # Subtle iridescent dorsal glint for HDR
    hdr_r = (dr * 3) >> 4
    hdr_g = (dg * 3) >> 4
    hdr_b = (db * 3) >> 4

    for ox, oy, ph in members:
        fx = sx + ox + cos(t * 2.0 + ph) * amp_x
        fy = sy + oy + sin(t * 3.8 + ph) * amp_y
        splat(fb, cols, rows, fx, fy + 0.15 * body_s, dr, dg, db, 0.98, False)
        splat(fb, cols, rows, fx - d * 0.35 * body_s, fy - 0.20 * body_s, vr, vg, vb, 0.88, False)
        tglow = 0.55 + 0.45 * sin(t * 5.0 + ph)
        splat(fb, cols, rows, fx - d * 0.70 * body_s, fy,
              int(tr0 * tglow), int(tg0 * tglow), int(tb0 * tglow), 0.60, False)
        ix = int(fx + 0.5)
        iy = int(fy + 0.15 * body_s + 0.5)
        if 0 <= ix < cols and 0 <= iy < rows:
            hdr.append((iy * cols + ix, hdr_r, hdr_g, hdr_b))


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    ctx.set_brightness(BRIGHTNESS)
    ctx.out.hue_guard = True

    sx = cols / 11.0
    sy = rows / 16.0
    size_scale = (sx + sy) * 0.5
    hi = cols >= 20 and rows >= 28
    inv_sx = 1.0 / sx
    inv_sy = 1.0 / sy
    inv_rm = 1.0 / float(max(1, rows - 1))

    # Precomputed per-column trig & pebble luminance
    sinA = tuple(math.sin(c * inv_sx * 0.72) for c in range(cols))
    cosA = tuple(math.cos(c * inv_sx * 0.72) for c in range(cols))
    sinC = tuple(math.sin(c * inv_sx * 0.48) for c in range(cols))
    cosC = tuple(math.cos(c * inv_sx * 0.48) for c in range(cols))
    pebble = tuple(0.86 + 0.28 * ((c * 7 + 3) % 5) / 4.0 for c in range(cols))

    # Precomputed per-row metrics
    row_yn = tuple(r * inv_rm for r in range(rows))
    row_r1 = tuple(r * inv_sy * 0.35 for r in range(rows))
    row_r2 = tuple(r * inv_sy * 0.42 for r in range(rows))
    row_dw = tuple(0.25 + 0.75 * (r * inv_rm) for r in range(rows))
    row_scan = tuple(0.96 if (r & 1) else 1.0 for r in range(rows))
    bed_max_r = 1 if hi else 0

    # Swaying kelp stalks: (base_col, height, phase, sway_scale)
    if hi:
        wx_s = cols / 21.0
        kelp_stalks = (
            (1.0 * wx_s, int(round(4.5 * sy)), 0.0, 0.42 * sx),
            (2.4 * wx_s, int(round(3.6 * sy)), 1.2, 0.34 * sx),
            (4.2 * wx_s, int(round(2.8 * sy)), 2.5, 0.28 * sx),
            (9.2 * wx_s, int(round(3.2 * sy)), 3.4, 0.32 * sx),
            (11.0 * wx_s, int(round(2.6 * sy)), 0.5, 0.28 * sx),
            (16.2 * wx_s, int(round(3.8 * sy)), 2.1, 0.36 * sx),
            (18.0 * wx_s, int(round(5.2 * sy)), 0.8, 0.46 * sx),
            (19.4 * wx_s, int(round(4.0 * sy)), 1.9, 0.38 * sx),
        )
    else:
        kelp_stalks = (
            (1.0, 4, 0.0, 0.40),
            (2.0, 3, 1.2, 0.32),
            (8.0, 4, 2.1, 0.38),
            (9.0, 5, 0.8, 0.45),
            (5.0, 3, 3.4, 0.30),
        )

    # Pre-warm ecosystem so frame 0 / thumbnail is immediately lively
    giants = [_spawn_giant(cols, rows, sx, size_scale, start_x=cols * random.uniform(0.25, 0.75))]
    cruisers = [
        _spawn_cruiser(cols, rows, sx, size_scale, start_x=cols * 0.24),
        _spawn_cruiser(cols, rows, sx, size_scale, start_x=cols * 0.74),
    ]
    if hi:
        cruisers.append(_spawn_cruiser(cols, rows, sx, size_scale, start_x=cols * 0.52))
    schools = [_spawn_school(cols, rows, sx, sy, hi, start_x=cols * 0.58)]
    if hi:
        schools.append(_spawn_school(cols, rows, sx, sy, hi, start_x=cols * 0.28))

    bubbles = []
    if ctx.param("bubbles", True):
        nb = 4 if hi else 2
        for i in range(nb):
            by = rows * (0.18 + 0.62 * (i + 0.5) / nb)
            bubbles.append(_spawn_bubble(cols, sx, sy, start_y=by))

    next_bubble_t = 0.6
    next_giant_t = random.uniform(12.0, 20.0)
    next_cruiser_t = random.uniform(2.5, 5.5)
    next_school_t = random.uniform(4.5, 9.0)

    mood_rgb = [0] * 15
    surface_pop_y = rows - 0.4
    wobble_amp = 0.16 * sx
    fade_in_base = 0.5 * sy
    fade_in_h = 2.0 * sy
    inv_fade_in = 1.0 / max(0.5, fade_in_h - fade_in_base)
    fade_out_start = rows - 2.5 * sy
    inv_fade_out = 1.0 / max(0.5, surface_pop_y - fade_out_start)
    cruiser_margin = 3.2 * size_scale
    school_margin = 5.0 * sx
    caustic_hdr_row = int(rows * 0.55)

    sin = math.sin
    cos = math.cos
    splat = _splat

    last_ms = ctx.now_ms()
    sim_t = 0.0

    while True:
        now_ms = ctx.now_ms()
        dt_ms = lumitron_run.ticks_diff(now_ms, last_ms)
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 250:
            dt_ms = 250
        last_ms = now_ms

        speed = ctx.param("speed", 1.0)
        if speed < 0.25:
            speed = 0.25
        elif speed > 3.0:
            speed = 3.0
        dt = (dt_ms / 1000.0) * speed
        sim_t += dt

        mood_key = ctx.param("mood", "auto")
        life_key = ctx.param("life", "lively")
        show_bubbles = ctx.param("bubbles", True)
        lcfg = _LIFE_CFG.get(life_key, _LIFE_CFG["lively"])
        max_giants = lcfg[1] if hi else lcfg[0]
        max_cruisers = lcfg[3] if hi else lcfg[2]
        max_schools = lcfg[5] if hi else lcfg[4]
        spawn_mul = lcfg[6]

        # --- Update bubbles ---
        if show_bubbles:
            if sim_t >= next_bubble_t:
                bubbles.append(_spawn_bubble(cols, sx, sy))
                next_bubble_t = sim_t + (random.uniform(0.75, 1.65) if hi else random.uniform(1.2, 2.6))
            dead = False
            for b in bubbles:
                b[1] += b[2] * dt
                b[0] += sin(sim_t * b[3] + b[4]) * (wobble_amp * dt)
                if b[1] >= surface_pop_y:
                    dead = True
            if dead:
                bubbles = [b for b in bubbles if b[1] < surface_pop_y]
        elif bubbles:
            bubbles = []

        # --- Spawn & update creatures ---
        if sim_t >= next_giant_t:
            if len(giants) < max_giants:
                giants.append(_spawn_giant(cols, rows, sx, size_scale))
            next_giant_t = sim_t + random.uniform(16.0, 28.0) * spawn_mul

        if sim_t >= next_cruiser_t:
            if len(cruisers) < max_cruisers:
                cruisers.append(_spawn_cruiser(cols, rows, sx, size_scale))
            base_d = random.uniform(4.5, 9.5) if hi else random.uniform(7.0, 14.0)
            next_cruiser_t = sim_t + base_d * spawn_mul

        if sim_t >= next_school_t:
            if len(schools) < max_schools:
                schools.append(_spawn_school(cols, rows, sx, sy, hi))
            base_d = random.uniform(8.0, 16.0) if hi else random.uniform(11.0, 20.0)
            next_school_t = sim_t + base_d * spawn_mul

        dead = False
        for g in giants:
            g[2] += g[1] * g[5] * dt
            g[3] = g[4] + sin(sim_t * 0.45 + g[7]) * (0.55 * sy)
            m = g[6] + 2.0
            if (g[1] == 1 and g[2] > cols + m) or (g[1] == -1 and g[2] < -m):
                g[1] = 0
                dead = True
        if dead:
            giants = [g for g in giants if g[1] != 0]

        dead = False
        for c in cruisers:
            st = sin(sim_t * 3.5 + c[7])
            thrust = 1.0 + 0.35 * (st if st > 0.0 else 0.0)
            c[2] += c[1] * (c[5] * thrust) * dt
            c[3] = c[4] + sin(sim_t * 1.1 + c[6]) * (0.42 * sy)
            if (c[1] == 1 and c[2] > cols + cruiser_margin) or (c[1] == -1 and c[2] < -cruiser_margin):
                c[1] = 0
                dead = True
        if dead:
            cruisers = [c for c in cruisers if c[1] != 0]

        dead = False
        for s in schools:
            glide = 1.0 + 0.28 * sin(sim_t * 2.2 + s[6])
            s[2] += s[1] * (s[5] * glide) * dt
            s[3] = s[4] + sin(sim_t * 0.9 + s[6]) * (0.65 * sy)
            if (s[1] == 1 and s[2] > cols + school_margin) or (s[1] == -1 and s[2] < -school_margin):
                s[1] = 0
                dead = True
        if dead:
            schools = [s for s in schools if s[1] != 0]

        # --- Render 1: Water column & factored caustics ---
        caustic_amp = _mood_colors(sim_t, mood_key, mood_rgb)
        sr, sg, sb = mood_rgb[0], mood_rgb[1], mood_rgb[2]
        mr, mg, mb = mood_rgb[3], mood_rgb[4], mood_rgb[5]
        dr, dg, db = mood_rgb[6], mood_rgb[7], mood_rgb[8]
        bdr, bdg, bdb = mood_rgb[9], mood_rgb[10], mood_rgb[11]
        cr0, cg0, cb0 = mood_rgb[12], mood_rgb[13], mood_rgb[14]

        t1 = sim_t * 1.15
        t2 = sim_t * 0.85
        hdr = []

        for r in range(rows):
            yn = row_yn[r]
            if yn <= 0.10:
                u = yn * 10.0
                br = int(bdr + (dr - bdr) * u)
                bg = int(bdg + (dg - bdg) * u)
                bb = int(bdb + (db - bdb) * u)
            elif yn <= 0.53:
                u = (yn - 0.10) * 2.3255814
                br = int(dr + (mr - dr) * u)
                bg = int(dg + (mg - dg) * u)
                bb = int(db + (mb - db) * u)
            else:
                u = (yn - 0.53) * 2.1276596
                br = int(mr + (sr - mr) * u)
                bg = int(mg + (sg - mg) * u)
                bb = int(mb + (sb - mb) * u)

            dw_amp = row_dw[r] * caustic_amp
            scan = row_scan[r]
            is_bed = r <= bed_max_r
            do_hdr_c = r >= caustic_hdr_row

            br_a = row_r1[r] + t1
            sinB = sin(br_a)
            cosB = cos(br_a)
            dr_a = row_r2[r] - t2
            sinD = sin(dr_a)
            cosD = cos(dr_a)

            row_off = r * cols
            o = row_off * 3
            for c in range(cols):
                w1 = sinA[c] * cosB + cosA[c] * sinB
                w2 = cosC[c] * cosD + sinC[c] * sinD
                caustic = 0.5 * (w1 + w2)
                if caustic > 0.0:
                    caustic = (caustic ** 1.8) * dw_amp
                else:
                    caustic = 0.0

                pm = scan * (pebble[c] if is_bed else 1.0)
                vr = int((br + cr0 * caustic) * pm)
                vg = int((bg + cg0 * caustic) * pm)
                vb = int((bb + cb0 * caustic) * pm)
                fb[o] = 255 if vr > 255 else vr
                fb[o + 1] = 255 if vg > 255 else vg
                fb[o + 2] = 255 if vb > 255 else vb
                o += 3

                if do_hdr_c and caustic > 0.17:
                    hs = (caustic - 0.17) * 1.1
                    hdr.append((row_off + c, int(cr0 * hs), int(cg0 * hs), int(cb0 * hs)))

        # --- Render 2: Swaying kelp fronds ---
        for base_c, max_h, ph, sway_s in kelp_stalks:
            max_h_f = float(max(2, max_h))
            max_h_m1 = float(max(1, max_h - 1))
            for seg_y in range(max_h):
                sway_f = (seg_y + 1.0) / max_h_f
                kx = base_c + sin(sim_t * 1.2 + ph + seg_y * 0.5 * inv_sy) * (sway_s * sway_f)
                tip_t = seg_y / max_h_m1
                lr = int(12 + 18 * tip_t)
                lg = int(68 + 75 * tip_t)
                lb = int(24 + 32 * tip_t)
                splat(fb, cols, rows, kx, float(seg_y), lr, lg, lb, 0.82, False)
                if hi and 2 <= seg_y < max_h - 1 and (seg_y & 1) == 0:
                    side = 0.65 if ((seg_y >> 1) & 1) == 0 else -0.65
                    splat(fb, cols, rows, kx + side, seg_y + 0.15, lr + 6, lg + 16, lb + 8, 0.52, False)

        # --- Render 3: Rising air bubbles ---
        if show_bubbles:
            for b in bubbles:
                bx, by = b[0], b[1]
                fade = 1.0
                if by < fade_in_h:
                    fade = (by - fade_in_base) * inv_fade_in
                elif by > fade_out_start:
                    fade = (surface_pop_y - by) * inv_fade_out
                if fade <= 0.0:
                    continue
                if fade > 1.0:
                    fade = 1.0
                ba = 0.45 * fade
                splat(fb, cols, rows, bx, by, 110, 205, 235, ba, True)
                if hi:
                    splat(fb, cols, rows, bx - 0.25, by + 0.30, 170, 235, 255, ba * 0.55, True)
                ix = int(bx + 0.5)
                iy = int(by + 0.5)
                if 0 <= ix < cols and 0 <= iy < rows:
                    hdr.append((iy * cols + ix, int(46 * fade), int(78 * fade), int(96 * fade)))

        # --- Render 4: Back-to-front aquatic life ---
        for g in giants:
            _render_giant(fb, hdr, cols, rows, hi, g, sim_t)
        for c in cruisers:
            _render_cruiser(fb, cols, rows, hi, c, sim_t)
        for s in schools:
            _render_school(fb, hdr, cols, rows, hi, s, sim_t)

        ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
