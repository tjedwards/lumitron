"""
Lumitron -- Autonomous Breakout spectator arcade scene.

Adapts across all panel profiles (11x16, 21x31, 21x32) with 8 themed arenas,
predictive AI paddle, power-ups (TNT, Acid, Multiball, Dual Lasers, Sticky
Catch, Fireball, Mystery), kinetic sparks, and hyperspace level warps.
"""

import math
import random

import lumitron_run

TITLE = "BREAKOUT"
BRIGHTNESS = 0.14
FRAME_MS = 28

# Block types
_B_NORM = 0
_B_ARMOR = 1
_B_TNT = 2
_B_ACID = 3
_B_MULTI = 4
_B_LASER = 5
_B_CATCH = 6
_B_FIRE = 7
_B_MYST = 8

# Ball modes
_M_NORM = 0
_M_FIRE = 1
_M_ACID = 2

# Motion modes
_MOT_STATIC = 0
_MOT_SWAY = 1
_MOT_CONVOY = 2
_MOT_WAVE = 3

# Engine states
_ST_PLAY = 0
_ST_EXPLODE = 1
_ST_WARP = 2

# Level keys (order matches _LEVELS)
_LEVEL_IDS = (
    "cyber_neon",
    "sunset_synthwave",
    "toxic_reactor",
    "invader_convoy",
    "magma_chamber",
    "diamond_matrix",
    "royal_fortress",
    "quantum_chaos",
)

# (motion_id, bg_id, packed RGB theme colors)
_LEVELS = (
    (_MOT_STATIC, 0, bytes((0, 240, 255, 255, 30, 160, 255, 200, 0))),
    (_MOT_SWAY,   1, bytes((255, 50, 110, 255, 120, 20, 240, 220, 40, 140, 40, 255))),
    (_MOT_STATIC, 2, bytes((60, 255, 40, 160, 255, 20, 30, 210, 140))),
    (_MOT_CONVOY, 3, bytes((0, 255, 180, 180, 50, 255, 0, 180, 255))),
    (_MOT_WAVE,   4, bytes((255, 40, 0, 255, 110, 0, 255, 190, 20))),
    (_MOT_STATIC, 5, bytes((220, 250, 255, 0, 200, 255, 0, 120, 255))),
    (_MOT_SWAY,   6, bytes((255, 190, 0, 180, 40, 255, 255, 60, 140))),
    (_MOT_CONVOY, 7, bytes((255, 50, 50, 50, 255, 50, 50, 150, 255, 255, 220, 50))),
)

# Special block pulse color pairs for btype 2..7 (6 bytes each: r1,g1,b1, r2,g2,b2)
_SPEC_RGB = bytes((
    255, 40, 0,    255, 230, 40,   # TNT
    50, 255, 30,   180, 255, 80,   # ACID
    0, 190, 255,   220, 250, 255,  # MULTIBALL
    255, 20, 180,  255, 120, 240,  # LASER
    255, 170, 0,   255, 240, 100,  # CATCH
    255, 60, 0,    255, 210, 20,   # FIRE
))
_SPEC_SPD = (0.28, 0.25, 0.32, 0.30, 0.26, 0.35)

# Space Invader pixel-art bitmasks (MSB = left)
_INV_HI = (0x0808, 0x0410, 0x0FF8, 0x1B6C, 0x3FFE, 0x6FFB, 0x4809)  # 15 wide x 7
_INV_LO = (0x104, 0x2FA, 0x777, 0x5FD)                              # 11 wide x 4

_POWER_POOL = (_B_TNT, _B_ACID, _B_MULTI, _B_LASER, _B_CATCH, _B_FIRE, _B_MYST)
_MYST_POOL = (_B_MULTI, _B_LASER, _B_FIRE, _B_TNT)

_PLUME_HI = (
    (1, 255, 240, 180, 1.0),
    (2, 255, 170, 50, 0.85),
    (3, 255, 110, 15, 0.65),
    (4, 200, 35, 0, 0.45),
    (5, 140, 15, 0, 0.28),
)
_PLUME_LO = (
    (1, 255, 240, 180, 1.0),
    (2, 255, 130, 20, 0.75),
    (3, 200, 30, 0, 0.45),
)


def _clamp(v, lo, hi):
    return lo if v < lo else (hi if v > hi else v)


def _hsv_rgb(h):
    """Full-saturation HSV (h in 0..359) to (r, g, b) 0..255."""
    h %= 360
    s = h // 60
    f = (h % 60) * 255 // 60
    q = 255 - f
    if s == 0:
        return (255, f, 12)
    if s == 1:
        return (q, 255, 12)
    if s == 2:
        return (12, 255, f)
    if s == 3:
        return (12, q, 255)
    if s == 4:
        return (f, 12, 255)
    return (255, 12, q)


def _block_rgb(blk, fc, pal):
    bt = blk[4]
    if bt == _B_NORM:
        o = blk[6] * 3
        return (pal[o], pal[o + 1], pal[o + 2])
    if bt == _B_ARMOR:
        if blk[5] > 1:
            return (240, 240, 255)
        o = blk[6] * 3
        return ((pal[o] * 3) >> 2, (pal[o + 1] * 3) >> 2, (pal[o + 2] * 3) >> 2)
    if bt == _B_MYST:
        return _hsv_rgb(fc * 9 + int(blk[7] * 50.0))
    si = bt - 2
    p = (math.sin(fc * _SPEC_SPD[si] + blk[7]) + 1.0) * 0.5
    o = si * 6
    r1, g1, b1 = _SPEC_RGB[o], _SPEC_RGB[o + 1], _SPEC_RGB[o + 2]
    r2, g2, b2 = _SPEC_RGB[o + 3], _SPEC_RGB[o + 4], _SPEC_RGB[o + 5]
    return (
        int(r1 + (r2 - r1) * p),
        int(g1 + (g2 - g1) * p),
        int(b1 + (b2 - b1) * p),
    )


def _make_block(x, y, bt, hp, cidx, powerups):
    if not powerups and bt >= _B_TNT:
        bt = _B_NORM
        hp = 1
    return [float(x), float(y), int(x), int(y), bt, hp, cidx, random.random() * 6.283185]


def _gen_blocks(level_idx, cols, rows, is_hires, powerups):
    lid = level_idx % len(_LEVELS)
    pal = _LEVELS[lid][2]
    n_col = len(pal) // 3
    top_y = rows - 3
    cx = cols // 2
    blocks = []

    if is_hires:
        if lid == 0:  # cyber_neon
            for dy in range(5):
                y = top_y - 4 + dy
                ci = dy % n_col
                m = 1 if (dy == 0 or dy == 4) else 0
                for x in range(m, cols - m):
                    if dy == 2 and (x == cx - 4 or x == cx + 4):
                        continue
                    bt = _B_NORM
                    if dy == 4 and (x == m or x == cols - 1 - m):
                        bt = _B_TNT
                    elif dy == 2 and (x == cx - 1 or x == cx + 1):
                        bt = _B_MULTI
                    elif dy == 0 and (x == cx - 5 or x == cx + 5):
                        bt = _B_LASER
                    elif dy == 3 and x == cx:
                        bt = _B_MYST
                    blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 1:  # sunset_synthwave
            for dy in range(7):
                y = top_y - 6 + dy
                ci = dy % n_col
                for x in range(cols):
                    bhi = top_y - (abs(x - cx) >> 1)
                    blo = bhi - 3
                    if blo <= y <= bhi:
                        bt = _B_NORM
                        if y == top_y and x == cx:
                            bt = _B_FIRE
                        elif y == top_y - 2 and (x == cx - 4 or x == cx + 4):
                            bt = _B_TNT
                        elif y == blo and (x == 2 or x == cols - 3):
                            bt = _B_CATCH
                        elif y == top_y - 3 and x == cx:
                            bt = _B_MULTI
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 2:  # toxic_reactor
            y0 = top_y - 6
            for y in range(y0, top_y + 1):
                ci = (y - y0) % n_col
                for x in range(2, cols - 2):
                    dx = abs(x - cx)
                    dy = abs(y - (top_y - 3))
                    hp = 1
                    if dx <= 2 and dy <= 1:
                        bt = _B_ACID if (dx == 0 or dy == 0) else _B_MULTI
                    elif x == 2 or x == cols - 3 or y == y0 or y == top_y:
                        if ((x + y) & 1) == 0:
                            bt = _B_ARMOR
                            hp = 2
                        else:
                            bt = _B_NORM
                    elif dx == 4 and dy == 0:
                        bt = _B_TNT
                    else:
                        if (x + y) % 3 == 0:
                            continue
                        bt = _B_NORM
                    blocks.append(_make_block(x, y, bt, hp, ci, powerups))
        elif lid == 3:  # invader_convoy
            x_off = (cols - 15) >> 1
            for ri in range(7):
                y = top_y - ri
                ci = ri % n_col
                mask = _INV_HI[ri]
                for dx in range(15):
                    if mask & (1 << (14 - dx)):
                        x = x_off + dx
                        bt = _B_NORM
                        if ri == 3 and x == cx:
                            bt = _B_LASER
                        elif ri == 4 and (x == cx - 3 or x == cx + 3):
                            bt = _B_MULTI
                        elif ri == 5 and (dx == 0 or dx == 14):
                            bt = _B_TNT
                        elif ri == 2 and x == cx:
                            bt = _B_MYST
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 4:  # magma_chamber
            y0 = top_y - 6
            for y in range(y0, top_y + 1):
                ci = (y - y0) % n_col
                for x in range(cols):
                    if (y == top_y or (y == top_y - 3 and (x & 1) == 0)
                            or x in (1, 2, cx - 4, cx, cx + 4, cols - 3, cols - 2)):
                        bt = _B_NORM
                        if y == top_y and x == cx:
                            bt = _B_FIRE
                        elif y == top_y - 3 and (x == 2 or x == cols - 3):
                            bt = _B_TNT
                        elif y == y0 and (x == cx - 4 or x == cx + 4):
                            bt = _B_CATCH
                        elif y == top_y - 2 and x == cx:
                            bt = _B_MULTI
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 5:  # diamond_matrix
            cy = top_y - 4
            for y in range(cy - 4, cy + 5):
                if y > rows - 2:
                    continue
                ci = (y - (cy - 4)) % n_col
                for x in range(cols):
                    d = abs(x - cx) + abs(y - cy)
                    if d <= 6:
                        hp = 1
                        if d == 0:
                            bt = _B_MULTI
                        elif d == 2 and (x == cx or y == cy):
                            bt = _B_LASER if y == cy else _B_CATCH
                        elif d == 1:
                            bt = _B_ARMOR
                            hp = 2
                        elif d == 6 and (x == cx or y == cy):
                            bt = _B_TNT
                        else:
                            bt = _B_NORM
                        blocks.append(_make_block(x, y, bt, hp, ci, powerups))
        elif lid == 6:  # royal_fortress
            y0 = top_y - 6
            for y in range(y0, top_y + 1):
                ci = (y - y0) % n_col
                for x in range(cols):
                    if ((x + y) & 1) == 0:
                        bt = _B_ARMOR if y >= top_y - 2 else _B_NORM
                        hp = 2 if bt == _B_ARMOR else 1
                        if (x == cx - 3 or x == cx + 3) and y == top_y - 3:
                            bt, hp = _B_TNT, 1
                        elif x == cx and y == top_y - 4:
                            bt, hp = _B_MULTI, 1
                        elif (x == 3 or x == cols - 4) and y == y0:
                            bt, hp = _B_MYST, 1
                        elif x == cx and y == top_y:
                            bt, hp = _B_LASER, 1
                        blocks.append(_make_block(x, y, bt, hp, ci, powerups))
        else:  # quantum_chaos
            y0 = top_y - 6
            for y in range(y0, top_y + 1):
                ci = (y - y0) % n_col
                for x in range(cols):
                    if ((x * 3 + y) & 1) == 0:
                        bt = random.choice(_POWER_POOL) if random.random() < 0.30 else _B_NORM
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
    else:
        if lid == 0:  # cyber_neon (11x16)
            for y in range(top_y - 2, top_y + 1):
                ci = (y - (top_y - 2)) % n_col
                for x in range(cols):
                    bt = _B_NORM
                    if y == top_y and (x == 0 or x == cols - 1):
                        bt = _B_TNT
                    elif y == top_y - 1 and x == cx:
                        bt = _B_MULTI
                    elif y == top_y - 2 and (x == 2 or x == cols - 3):
                        bt = _B_LASER
                    blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 1:  # sunset_synthwave
            for y in range(top_y - 3, top_y + 1):
                ci = (y - (top_y - 3)) % n_col
                for x in range(cols):
                    d = abs(x - cx)
                    if (top_y + 1 - d) >= y >= (top_y - 2 - d):
                        bt = _B_NORM
                        if y == top_y and x == cx:
                            bt = _B_FIRE
                        elif y == top_y - 2 and (x == 1 or x == cols - 2):
                            bt = _B_CATCH
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 2:  # toxic_reactor
            for y in range(top_y - 3, top_y + 1):
                ci = (y - (top_y - 3)) % n_col
                for x in range(1, cols - 1):
                    hp = 1
                    if cx - 1 <= x <= cx + 1 and top_y - 2 <= y <= top_y - 1:
                        bt = _B_ACID if (x == cx and y == top_y - 2) else _B_MULTI
                    elif x == 1 or x == cols - 2 or y == top_y - 3 or y == top_y:
                        bt, hp = _B_ARMOR, 2
                    else:
                        bt = _B_NORM
                    blocks.append(_make_block(x, y, bt, hp, ci, powerups))
        elif lid == 3:  # invader_convoy
            for ri in range(4):
                y = top_y - ri
                ci = ri % n_col
                mask = _INV_LO[ri]
                for x in range(min(11, cols)):
                    if mask & (1 << (10 - x)):
                        bt = _B_NORM
                        if y == top_y - 2 and x == cx:
                            bt = _B_LASER
                        elif y == top_y - 3 and (x == 0 or x == cols - 1):
                            bt = _B_TNT
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 4:  # magma_chamber
            for y in range(top_y - 4, top_y + 1):
                ci = (y - (top_y - 4)) % n_col
                for x in range(cols):
                    if y == top_y or y == top_y - 2 or x in (0, 1, cx, cols - 2, cols - 1):
                        bt = _B_NORM
                        if y == top_y and x == cx:
                            bt = _B_FIRE
                        elif y == top_y - 2 and (x == 0 or x == cols - 1):
                            bt = _B_TNT
                        elif y == top_y - 4 and (x == 1 or x == cols - 2):
                            bt = _B_CATCH
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))
        elif lid == 5:  # diamond_matrix
            cy = top_y - 1
            for y in range(cy - 3, min(rows, cy + 3)):
                ci = (y - (cy - 3)) % n_col
                for x in range(cols):
                    m = abs(x - cx) + abs(y - cy)
                    if m <= 3:
                        if m == 0:
                            bt, hp = _B_MULTI, 1
                        elif m == 1:
                            bt, hp = _B_ARMOR, 2
                        else:
                            bt, hp = _B_NORM, 1
                        blocks.append(_make_block(x, y, bt, hp, ci, powerups))
        elif lid == 6:  # royal_fortress
            for y in range(top_y - 3, top_y + 1):
                ci = (y - (top_y - 3)) % n_col
                for x in range(cols):
                    if ((x + y) & 1) == 0:
                        bt = _B_ARMOR if y >= top_y - 1 else _B_NORM
                        hp = 2 if bt == _B_ARMOR else 1
                        if x == cx and y == top_y - 2:
                            bt, hp = _B_TNT, 1
                        elif (x == 2 or x == cols - 3) and y == top_y - 3:
                            bt, hp = _B_MYST, 1
                        blocks.append(_make_block(x, y, bt, hp, ci, powerups))
        else:  # quantum_chaos
            for y in range(top_y - 3, top_y + 1):
                ci = (y - (top_y - 3)) % n_col
                for x in range(cols):
                    if ((x * 3 + y) & 1) == 0:
                        bt = random.choice(_POWER_POOL) if random.random() < 0.35 else _B_NORM
                        blocks.append(_make_block(x, y, bt, 1, ci, powerups))

    return blocks


def _render_bg(fb, cols, rows, fc, bg_id, scale_x, scale_y, is_hires):
    """Subtle dark atmospheric background in sRGB (tuned for gamma 2.2 LUT)."""
    t = fc * 0.04
    inv_sx = 1.0 / scale_x
    inv_sy = 1.0 / scale_y

    if bg_id == 0:  # matrix_scan
        shift = int(t * 1.5 * scale_y)
        for row in range(rows):
            scan = (row - shift) % rows
            g = 44 if scan == 0 else (24 if scan == 1 else 14)
            b = 54 if scan == 0 else (30 if scan == 1 else 18)
            o = row * cols * 3
            for _ in range(cols):
                fb[o] = 0
                fb[o + 1] = g
                fb[o + 2] = b
                o += 3

    elif bg_id == 1:  # sunset_glow
        cp = [int(math.sin(t + x * 0.4 * inv_sx) * 7.0) for x in range(cols)]
        hor_r = rows * 0.375
        for row in range(rows):
            hor = int((hor_r - row) * (6.5 * inv_sy))
            if hor < 0:
                hor = 0
            elif hor > 36:
                hor = 36
            bv = int(row * 1.8 * inv_sy) + 12
            if bv > 38:
                bv = 38
            o = row * cols * 3
            for col in range(cols):
                rv = hor + cp[col] + 16
                if rv < 12:
                    rv = 12
                elif rv > 50:
                    rv = 50
                fb[o] = rv
                fb[o + 1] = 10
                fb[o + 2] = bv
                o += 3

    elif bg_id == 2:  # toxic_mists
        sx = [math.sin(x * 0.5 * inv_sx + t * 0.7) for x in range(cols)]
        cy = [math.cos(y * 0.6 * inv_sy - t * 0.5) for y in range(rows)]
        for row in range(rows):
            cv = cy[row]
            o = row * cols * 3
            for col in range(cols):
                gv = int((sx[col] + cv + 2.0) * 9.5) + 12
                if gv > 48:
                    gv = 48
                fb[o] = 0
                fb[o + 1] = gv
                fb[o + 2] = 10
                o += 3

    elif bg_id == 3:  # cosmic_stars
        tw = [int((math.sin(t * 2.0 + x) + 1.0) * 18.0) + 18 for x in range(cols)]
        for row in range(rows):
            ry = row * 59
            o = row * cols * 3
            for col in range(cols):
                if (col * 37 + ry) % 31 == 7:
                    v = tw[col]
                    fb[o] = v
                    fb[o + 1] = v
                    fb[o + 2] = v + 14
                else:
                    fb[o] = 0
                    fb[o + 1] = 0
                    fb[o + 2] = 18
                o += 3

    elif bg_id == 4:  # volcanic_embers
        shift = int(t * 1.8 * scale_y)
        for row in range(rows):
            rs = row + shift
            o = row * cols * 3
            for col in range(cols):
                if (rs + col * 3) % rows < 2:
                    fb[o] = 48
                    fb[o + 1] = 22
                    fb[o + 2] = 0
                else:
                    fb[o] = 18
                    fb[o + 1] = 0
                    fb[o + 2] = 0
                o += 3

    elif bg_id == 5:  # ocean_caustics
        sx = [math.sin(x * 0.6 * inv_sx + t) for x in range(cols)]
        cy = [math.cos(y * 0.5 * inv_sy + t * 0.8) for y in range(rows)]
        for row in range(rows):
            cv = cy[row]
            o = row * cols * 3
            for col in range(cols):
                v = int((sx[col] * cv + 1.0) * 16.0) + 10
                fb[o] = 0
                fb[o + 1] = v
                fb[o + 2] = v + 14
                o += 3

    elif bg_id == 6:  # aurora_wave
        wx = [math.sin(x * 0.7 * inv_sx + t * 0.9) * (2.0 * scale_y) for x in range(cols)]
        half_r = rows >> 1
        for row in range(rows):
            o = row * cols * 3
            if row > half_r:
                dy = row - half_r
                for col in range(cols):
                    v = int((dy + wx[col]) * 5.2 * inv_sy) + 10
                    if v < 10:
                        v = 10
                    elif v > 46:
                        v = 46
                    fb[o] = v >> 1
                    fb[o + 1] = v + 6
                    fb[o + 2] = v + 8
                    o += 3
            else:
                for _ in range(cols):
                    fb[o] = 0
                    fb[o + 1] = 10
                    fb[o + 2] = 18
                    o += 3

    else:  # quantum_grid
        p = int((math.sin(t * 1.2) + 1.0) * 12.0) + 16
        step_x = 4 if is_hires else 3
        step_y = 5 if is_hires else 4
        for row in range(rows):
            ron = (row % step_y == 0)
            o = row * cols * 3
            for col in range(cols):
                if ron or (col % step_x == 0):
                    fb[o] = p
                    fb[o + 1] = 10
                    fb[o + 2] = p + 12
                else:
                    fb[o] = 0
                    fb[o + 1] = 0
                    fb[o + 2] = 12
                o += 3


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb

    scale_x = cols / 11.0
    scale_y = rows / 16.0
    speed_scale = 0.5 * (scale_x + scale_y)
    is_hires = (cols >= 18 and rows >= 28) or (cols * rows >= 400)
    wide = cols > rows

    center_x = (cols - 1) * 0.5
    paddle_home_y = 1.0 if wide else (2.0 if is_hires else 1.0)
    paddle_hw = 2 if is_hires else 1
    paddle_hit_h = 2.5 if is_hires else 1.5
    paddle_min_x = float(paddle_hw)
    paddle_max_x = float(cols - 1 - paddle_hw)
    paddle_max_spd = 0.44 * (speed_scale if wide else scale_x)
    max_x_wall = float(cols - 1)
    max_y_wall = float(rows - 1)
    two_max_x = 2.0 * max_x_wall

    bsx = speed_scale if wide else scale_x
    bsy = speed_scale if wide else scale_y
    ball_init_vx = 0.18 * bsx
    ball_init_vy = 0.28 * bsy
    ball_max_vx = 0.34 * bsx
    ball_min_vy = 0.22 * bsy
    ball_max_vy = 0.42 * bsy
    ball_launch_vy = 0.35 * bsy
    trail_max = 4 if is_hires else 2

    tnt_rad = 2 if is_hires else 1
    acid_rad = 4 if is_hires else 2
    max_parts = 60 if is_hires else 35
    top_y = rows - 3
    sway_lo = (top_y - 5) if is_hires else 10
    sway_hi = (top_y - 2) if is_hires else 12
    conv_lo = (top_y - 3) if is_hires else 12
    conv_hi = (top_y - 1) if is_hires else 13
    wave_min_y = int(rows * 0.36)
    plume_rows = _PLUME_HI if is_hires else _PLUME_LO

    def _set_px(x, y, r, g, b):
        if 0 <= x < cols and 0 <= y < rows:
            o = (y * cols + x) * 3
            fb[o] = r
            fb[o + 1] = g
            fb[o + 2] = b

    def _add_px(x, y, r, g, b):
        if 0 <= x < cols and 0 <= y < rows:
            o = (y * cols + x) * 3
            nr = fb[o] + r
            ng = fb[o + 1] + g
            nb = fb[o + 2] + b
            fb[o] = 255 if nr > 255 else nr
            fb[o + 1] = 255 if ng > 255 else ng
            fb[o + 2] = 255 if nb > 255 else nb

    def _new_ball(x=None, y=None, vx=None, vy=None, mode=_M_NORM):
        return [
            float(center_x if x is None else x),
            float((paddle_home_y + 1.0) if y is None else y),
            float(ball_init_vx if vx is None else vx),
            float(ball_init_vy if vy is None else vy),
            mode, 0, [], False, 0.0,
        ]

    # Mutable game state stored in a small dict-free closure list or locals
    fc = 0
    level_idx = 0
    init_blocks = 30
    paddle_x = center_x
    paddle_y = paddle_home_y
    paddle_vy = 0.0
    paddle_tx = center_x
    laser_timer = 0
    laser_cd = 0
    sticky_ch = 0
    sticky_hold = 0
    warp_step = 0
    warp_scroll = 0.0
    warp_spd = 0.0
    drop_off = 0.0
    next_lvl = 0
    next_blocks = []
    blocks = []
    balls = []
    parts = []
    lasers = []
    state = _ST_PLAY
    st_timer = 0

    def _resolve_level_opt(opt):
        if opt in _LEVEL_IDS:
            return _LEVEL_IDS.index(opt)
        return -1

    def _spawn_parts(x, y, r, g, b, count=5, speed=0.42, allow=True):
        if not allow:
            return
        ss = speed * speed_scale
        lhi = 9 if is_hires else 7
        for _ in range(count):
            ang = random.random() * 6.283185
            spd = ss * (0.7 + random.random() * 0.7)
            life = random.randint(4, lhi)
            parts.append([float(x), float(y), math.cos(ang) * spd, math.sin(ang) * spd, r, g, b, life, life])
        if len(parts) > max_parts:
            del parts[:-max_parts]

    def _load_level(idx, powerups):
        nonlocal level_idx, init_blocks, paddle_x, paddle_y, paddle_vy, paddle_tx
        nonlocal laser_timer, sticky_ch, sticky_hold, warp_step, warp_scroll, warp_spd
        nonlocal drop_off, state, st_timer, blocks, balls
        level_idx = idx
        blocks = _gen_blocks(idx, cols, rows, is_hires, powerups)
        init_blocks = max(1, len(blocks))
        parts.clear()
        lasers.clear()
        laser_timer = 0
        sticky_ch = 0
        sticky_hold = 0
        paddle_x = center_x
        paddle_y = paddle_home_y
        paddle_vy = 0.0
        paddle_tx = center_x
        warp_step = 0
        warp_scroll = 0.0
        warp_spd = 0.0
        drop_off = 0.0
        balls = [_new_ball()]
        state = _ST_PLAY
        st_timer = 0

    def _trigger_tnt(ox, oy, pal, show_fx):
        _spawn_parts(ox, oy, 255, 180, 20, 14 if is_hires else 10, 0.55, show_fx)
        hit = []
        for b in blocks:
            if abs(b[2] - ox) <= tnt_rad and abs(b[3] - oy) <= tnt_rad:
                b[5] = 0
                hit.append(b)
        for b in hit:
            if b in blocks:
                blocks.remove(b)
                r, g, bl = _block_rgb(b, fc, pal)
                _spawn_parts(b[2], b[3], r, g, bl, 3, 0.45, show_fx)
                if b[4] == _B_TNT and (b[2] != ox or b[3] != oy):
                    _trigger_tnt(b[2], b[3], pal, show_fx)

    def _trigger_acid(ox, oy, ball, show_fx):
        _spawn_parts(ox, oy, 60, 255, 40, 10 if is_hires else 8, 0.45, show_fx)
        if ball is not None:
            ball[4] = _M_ACID
            ball[5] = 200
        hit = [b for b in blocks if b[2] == ox and abs(b[3] - oy) <= acid_rad]
        for b in hit:
            if b in blocks:
                blocks.remove(b)
                _spawn_parts(b[2], b[3], 80, 255, 60, 3, 0.45, show_fx)

    def _trigger_powerup(bt, bx, by, ball, pal, powerups, show_fx):
        nonlocal laser_timer, sticky_ch
        if not powerups or bt < _B_TNT:
            return
        if bt == _B_TNT:
            _trigger_tnt(bx, by, pal, show_fx)
        elif bt == _B_ACID:
            _trigger_acid(bx, by, ball, show_fx)
        elif bt == _B_MULTI:
            _spawn_parts(bx, by, 0, 220, 255, 12, 0.45, show_fx)
            if len(balls) < 6:
                balls.append(_new_ball(bx, by, -0.22 * scale_x, 0.25 * scale_y))
                balls.append(_new_ball(bx, by, 0.22 * scale_x, 0.25 * scale_y))
        elif bt == _B_LASER:
            laser_timer = 240
            _spawn_parts(bx, by, 255, 30, 200, 10, 0.42, show_fx)
        elif bt == _B_CATCH:
            sticky_ch = 3
            _spawn_parts(bx, by, 255, 180, 0, 10, 0.42, show_fx)
        elif bt == _B_FIRE:
            if ball is not None:
                ball[4] = _M_FIRE
                ball[5] = 220
            _spawn_parts(bx, by, 255, 70, 0, 12, 0.42, show_fx)
        elif bt == _B_MYST:
            _trigger_powerup(random.choice(_MYST_POOL), bx, by, ball, pal, powerups, show_fx)

    def _step(powerups, show_fx, pinned_lvl):
        nonlocal fc, level_idx, init_blocks, paddle_x, paddle_y, paddle_vy, paddle_tx
        nonlocal laser_timer, laser_cd, sticky_ch, sticky_hold
        nonlocal warp_step, warp_scroll, warp_spd, drop_off, next_lvl, next_blocks
        nonlocal blocks, balls, state, st_timer

        fc += 1
        lvl_meta = _LEVELS[level_idx % len(_LEVELS)]
        mot = lvl_meta[0]
        pal = lvl_meta[2]

        if state == _ST_PLAY:
            # --- AI Controller ---
            if not balls:
                paddle_tx = center_x
            else:
                caught_handled = False
                for ball in balls:
                    if ball[7]:
                        ball[0] = _clamp(paddle_x + ball[8], 0.5, cols - 1.5)
                        ball[1] = paddle_y + 0.8
                        sticky_hold -= 1
                        tcol = center_x
                        if blocks:
                            cc = [0] * cols
                            for b in blocks:
                                bx = b[2]
                                if 0 <= bx < cols:
                                    cc[bx] += 1
                            bc, bcnt = int(center_x), -1
                            for ci in range(cols):
                                if cc[ci] > bcnt:
                                    bcnt = cc[ci]
                                    bc = ci
                            tcol = _clamp(float(bc), paddle_min_x, paddle_max_x)
                        paddle_tx = tcol
                        if sticky_hold <= 0:
                            ball[7] = False
                            ball[2] = _clamp((random.random() - 0.5) * 0.25 * scale_x, -0.22 * scale_x, 0.22 * scale_x)
                            ball[3] = ball_launch_vy
                            _spawn_parts(ball[0], ball[1], 255, 230, 80, 8, 0.42, show_fx)
                        mv = _clamp((paddle_tx - paddle_x) * 0.35, -paddle_max_spd, paddle_max_spd)
                        paddle_x = _clamp(paddle_x + mv, paddle_min_x, paddle_max_x)
                        caught_handled = True
                        break

                if not caught_handled:
                    urgent = None
                    for b in balls:
                        if b[3] < 0 and (urgent is None or b[1] < urgent[1]):
                            urgent = b
                    if urgent is None:
                        for b in balls:
                            if urgent is None or b[1] < urgent[1]:
                                urgent = b

                    best_bx = center_x
                    max_bt = 0
                    if blocks and laser_timer > 0:
                        cc = [0] * cols
                        for b in blocks:
                            bx = b[2]
                            if 0 <= bx < cols:
                                cc[bx] += 1
                        bval, bdist = -1, 999.0
                        for c in range(paddle_hw, cols - paddle_hw):
                            tg = cc[c - paddle_hw] + cc[c + paddle_hw]
                            d = abs(c - paddle_x)
                            if tg > bval or (tg == bval and d < bdist):
                                bval, bdist, best_bx = tg, d, float(c)
                        max_bt = bval

                    cur_spd = (0.54 * scale_x) if laser_timer > 0 else paddle_max_spd
                    if urgent is not None:
                        if urgent[3] < -0.01:
                            ttb = (urgent[1] - paddle_y) / abs(urgent[3])
                            px = urgent[0] + urgent[2] * ttb
                            for _ in range(12):
                                if px < 0.0:
                                    px = -px
                                elif px > max_x_wall:
                                    px = two_max_x - px
                                else:
                                    break
                            px = _clamp(px, 0.0, max_x_wall)
                            eng = 0.0
                            if blocks:
                                avg_x = sum(b[2] for b in blocks) / len(blocks)
                                e = 0.65 if is_hires else 0.4
                                eng = e if avg_x > px else -e
                            btx = _clamp(px + eng, paddle_min_x, paddle_max_x)
                            if laser_timer > 0 and max_bt > 0 and (ttb - abs(best_bx - btx) / cur_spd) > 8.0:
                                paddle_tx = best_bx
                            else:
                                paddle_tx = btx
                        else:
                            if laser_timer > 0 and max_bt > 0:
                                paddle_tx = best_bx
                            else:
                                paddle_tx = _clamp(urgent[0], paddle_min_x, paddle_max_x)

                    mv = _clamp((paddle_tx - paddle_x) * 0.35, -cur_spd, cur_spd)
                    paddle_x = _clamp(paddle_x + mv, paddle_min_x, paddle_max_x)

                    if laser_timer > 0:
                        laser_timer -= 1
                        laser_cd -= 1
                        lc = _clamp(int(round(paddle_x - paddle_hw)), 0, cols - 1)
                        rc = _clamp(int(round(paddle_x + paddle_hw)), 0, cols - 1)
                        has_t = False
                        for b in blocks:
                            if b[2] == lc or b[2] == rc:
                                has_t = True
                                break
                        if laser_cd <= 0:
                            laser_cd = 7 if has_t else 10
                            lasers.append([lc, paddle_y + 0.8, 0.9 * scale_y])
                            lasers.append([rc, paddle_y + 0.8, 0.9 * scale_y])

            # --- Block motion ---
            if mot == _MOT_SWAY:
                amp = 1.8 if is_hires else 1.4
                ymul = 0.6 if is_hires else 1.0
                for b in blocks:
                    byi = int(b[1])
                    if sway_lo <= byi <= sway_hi:
                        b[2] = _clamp(int(round(b[0] + math.sin(fc * 0.07 + b[1] * ymul) * amp)), 0, cols - 1)
            elif mot == _MOT_CONVOY:
                sh = int((fc * 0.12 * scale_x) % cols)
                for b in blocks:
                    byi = int(b[1])
                    if conv_lo <= byi <= conv_hi:
                        b[2] = int((b[0] + sh) % cols)
            elif mot == _MOT_WAVE:
                xmul = 0.5 / scale_x
                yamp = 0.7 * scale_y
                for b in blocks:
                    b[3] = _clamp(int(round(b[1] + math.sin(fc * 0.08 + b[0] * xmul) * yamp)), wave_min_y, rows - 1)

            # --- Lasers ---
            for lsr in list(lasers):
                subs = 2 if lsr[2] > 0.85 else 1
                svy = lsr[2] / subs
                for _ in range(subs):
                    lsr[1] += svy
                    if lsr[1] >= rows:
                        if lsr in lasers:
                            lasers.remove(lsr)
                        break
                    hb = None
                    for b in blocks:
                        if b[2] == lsr[0] and abs(b[3] - lsr[1]) < 0.8:
                            hb = b
                            break
                    if hb is not None:
                        if lsr in lasers:
                            lasers.remove(lsr)
                        hb[5] -= 1
                        _spawn_parts(hb[2], hb[3], 255, 50, 200, 6, 0.42, show_fx)
                        if hb[5] <= 0:
                            if hb in blocks:
                                blocks.remove(hb)
                            _trigger_powerup(hb[4], hb[2], hb[3], None, pal, powerups, show_fx)
                        break

            # --- Balls ---
            dead_balls = []
            for ball in balls:
                if ball[7]:
                    continue
                if ball[5] > 0:
                    ball[5] -= 1
                    if ball[5] == 0:
                        ball[4] = _M_NORM
                tr = ball[6]
                if show_fx:
                    tr.append((ball[0], ball[1]))
                    if len(tr) > trail_max:
                        tr.pop(0)
                elif tr:
                    tr.clear()

                subs = 2 if (abs(ball[2]) > 0.45 or abs(ball[3]) > 0.45) else 1
                for _ in range(subs):
                    svx = ball[2] / subs
                    svy = ball[3] / subs
                    py0 = ball[1]
                    ball[0] += svx
                    ball[1] += svy

                    if ball[0] <= 0.0:
                        ball[0] = 0.0
                        ball[2] = abs(ball[2])
                        _spawn_parts(0.0, ball[1], 120, 200, 255, 3, 0.2, show_fx)
                    elif ball[0] >= max_x_wall:
                        ball[0] = max_x_wall
                        ball[2] = -abs(ball[2])
                        _spawn_parts(max_x_wall, ball[1], 120, 200, 255, 3, 0.2, show_fx)
                    if ball[1] >= max_y_wall:
                        ball[1] = max_y_wall
                        ball[3] = -abs(ball[3])
                        _spawn_parts(ball[0], max_y_wall, 120, 200, 255, 4, 0.2, show_fx)

                    if ball[3] < 0 and (paddle_y - 0.35 <= ball[1] <= paddle_y + 0.75):
                        dx = ball[0] - paddle_x
                        if abs(dx) <= paddle_hit_h:
                            if sticky_ch > 0:
                                sticky_ch -= 1
                                ball[7] = True
                                ball[8] = dx
                                sticky_hold = 20
                                _spawn_parts(ball[0], ball[1], 255, 200, 40, 6, 0.42, show_fx)
                                break
                            ball[1] = paddle_y + 0.55
                            ball[3] = abs(ball[3])
                            defl = (dx / paddle_hit_h) * (0.22 * scale_x)
                            ball[2] = _clamp(ball[2] + defl, -ball_max_vx, ball_max_vx)
                            if ball[3] < ball_min_vy:
                                ball[3] = ball_min_vy
                            prog = 1.0 - (len(blocks) / float(init_blocks))
                            boost = 1.0 + _clamp(prog, 0.0, 1.0) * 0.05
                            ball[2] = _clamp(ball[2] * boost, -ball_max_vx, ball_max_vx)
                            ball[3] = _clamp(ball[3] * boost, ball_min_vy, ball_max_vy)
                            _spawn_parts(ball[0], paddle_y, 255, 255, 255, 6, 0.25, show_fx)

                    bx = int(round(ball[0]))
                    by = int(round(ball[1]))
                    hb = None
                    for b in blocks:
                        if b[2] == bx and b[3] == by:
                            hb = b
                            break
                    if hb is not None:
                        hb[5] -= 1
                        r, g, bl = _block_rgb(hb, fc, pal)
                        _spawn_parts(hb[2], hb[3], r, g, bl, 6, 0.42, show_fx)
                        if ball[4] == _M_FIRE:
                            _spawn_parts(ball[0], ball[1], 255, 120, 20, 5, 0.42, show_fx)
                        elif ball[4] == _M_ACID:
                            _spawn_parts(ball[0], ball[1], 80, 255, 40, 5, 0.42, show_fx)
                        else:
                            if int(round(py0)) != hb[3]:
                                ball[3] = -ball[3]
                            else:
                                ball[2] = -ball[2]
                        if hb[5] <= 0:
                            if hb in blocks:
                                blocks.remove(hb)
                            _trigger_powerup(hb[4], hb[2], hb[3], ball, pal, powerups, show_fx)

                    if ball[1] < 0.2:
                        dead_balls.append(ball)
                        break

            for db in dead_balls:
                if db in balls:
                    balls.remove(db)

            if not balls:
                laser_timer = 0
                sticky_ch = 0
                state = _ST_EXPLODE
                st_timer = 24
                for b in blocks:
                    r, g, bl = _block_rgb(b, fc, pal)
                    _spawn_parts(b[2], b[3], r, g, bl, 2, 0.45, show_fx)
                blocks.clear()
                lasers.clear()
                _spawn_parts(paddle_x, paddle_y, 255, 255, 255, 12, 0.55, show_fx)
                _spawn_parts(paddle_x - paddle_hw, paddle_y, 255, 140, 20, 8, 0.45, show_fx)
                _spawn_parts(paddle_x + paddle_hw, paddle_y, 255, 40, 0, 8, 0.45, show_fx)

            elif not blocks:
                state = _ST_WARP
                warp_step = 0
                warp_scroll = 0.0
                warp_spd = 1.35 * scale_y
                paddle_vy = 0.0
                drop_off = rows * 0.5
                next_lvl = pinned_lvl if pinned_lvl >= 0 else (level_idx + 1) % len(_LEVELS)
                next_blocks = _gen_blocks(next_lvl, cols, rows, is_hires, powerups)
                parts.clear()
                lasers.clear()
                balls.clear()

            # --- Particles ---
            i = len(parts) - 1
            while i >= 0:
                p = parts[i]
                p[0] += p[2]
                p[1] += p[3]
                p[3] -= 0.012 * scale_y
                p[2] *= 0.94
                p[7] -= 1
                if p[7] <= 0 or p[1] < 0 or p[0] < 0 or p[0] >= cols:
                    parts.pop(i)
                i -= 1

        elif state == _ST_EXPLODE:
            st_timer -= 1
            if st_timer % 3 == 0 and st_timer > 6 and show_fx:
                ox = paddle_x + (random.random() - 0.5) * (2.2 * scale_x)
                oy = paddle_y + (random.random() - 0.5) * (1.5 * scale_y)
                c = random.choice(((255, 240, 80), (255, 90, 20), (220, 20, 20)))
                _spawn_parts(ox, oy, c[0], c[1], c[2], 4, 0.38, show_fx)
            i = len(parts) - 1
            while i >= 0:
                p = parts[i]
                p[0] += p[2]
                p[1] += p[3]
                p[3] -= 0.012 * scale_y
                p[2] *= 0.94
                p[7] -= 1
                if p[7] <= 0:
                    parts.pop(i)
                i -= 1
            if st_timer <= 0:
                parts.clear()
                state = _ST_WARP
                warp_step = 47
                warp_scroll = 0.0
                warp_spd = 1.35 * scale_y
                paddle_y = float(rows + 4)
                paddle_vy = 0.0
                drop_off = rows * 0.5
                next_lvl = pinned_lvl if pinned_lvl >= 0 else (level_idx + 1) % len(_LEVELS)
                next_blocks = _gen_blocks(next_lvl, cols, rows, is_hires, powerups)

        else:  # _ST_WARP
            warp_step += 1
            if warp_step <= 16:
                paddle_x += (center_x - paddle_x) * 0.25
                paddle_y = paddle_home_y
                paddle_vy = 0.0
                if warp_step >= 8 and show_fx:
                    parts.append([
                        paddle_x, paddle_home_y - 0.6,
                        (random.random() - 0.5) * 0.18 * scale_x,
                        (-0.25 - random.random() * 0.15) * scale_y,
                        255, 210, 40, 8, 8,
                    ])
            elif warp_step <= 46:
                paddle_vy += 0.045 * scale_y
                paddle_y += paddle_vy
                if show_fx:
                    for _ in range(3 if is_hires else 2):
                        c = random.choice(((255, 240, 180), (255, 130, 20), (210, 40, 0)))
                        parts.append([
                            paddle_x + (random.random() - 0.5) * (1.6 if is_hires else 1.0),
                            paddle_y - 1.0,
                            (random.random() - 0.5) * 0.14 * scale_x,
                            (-0.35 - random.random() * 0.25) * scale_y,
                            c[0], c[1], c[2], 9, 9,
                        ])
            elif warp_step <= 78:
                paddle_y = float(rows + 4)
                warp_spd = 1.35 * scale_y
                warp_scroll += warp_spd
            elif warp_step <= 106:
                dp = (warp_step - 79) / 27.0
                warp_spd = max(0.18 * scale_y, (1.35 * scale_y) * (1.0 - dp * 0.82))
                warp_scroll += warp_spd
                ease = 0.5 * (1.0 - math.cos(dp * math.pi))
                dtop = float(rows + 1)
                paddle_y = dtop - ease * (dtop - paddle_home_y)
                drop_off = (1.0 - ease) * (rows * 0.5)
                if warp_step >= 98 and show_fx:
                    parts.append([
                        paddle_x + (random.random() - 0.5) * (2.0 if is_hires else 1.4),
                        paddle_home_y - 0.6,
                        (random.random() - 0.5) * 0.25 * scale_x,
                        (-0.15 - random.random() * 0.15) * scale_y,
                        200, 240, 255, 6, 6,
                    ])
            else:
                level_idx = next_lvl
                blocks = next_blocks
                next_blocks = []
                init_blocks = max(1, len(blocks))
                paddle_x = center_x
                paddle_y = paddle_home_y
                paddle_vy = 0.0
                warp_scroll = 0.0
                warp_spd = 0.0
                drop_off = 0.0
                parts.clear()
                lasers.clear()
                balls = [_new_ball()]
                _spawn_parts(center_x, paddle_home_y + 1.0, 255, 255, 255, 8, 0.35, show_fx)
                state = _ST_PLAY

            max_py = float(rows + 6)
            i = len(parts) - 1
            while i >= 0:
                p = parts[i]
                p[1] -= warp_spd * 0.6
                p[0] += p[2]
                p[1] += p[3]
                p[3] -= 0.012 * scale_y
                p[2] *= 0.94
                p[7] -= 1
                if p[7] <= 0 or p[1] < -3.0 or p[1] > max_py:
                    parts.pop(i)
                i -= 1

    # Initial options & level setup
    last_lvl_opt = ctx.param("level", "auto")
    pinned = _resolve_level_opt(last_lvl_opt)
    powerups = bool(ctx.param("powerups", True))
    show_fx = bool(ctx.param("trails", True))
    _load_level(pinned if pinned >= 0 else 0, powerups)

    # Pre-warm ~45 ticks so frame 0 shows an active mid-game rally
    for _ in range(45):
        _step(powerups, show_fx, pinned)

    step_acc = 0.0
    ctx.set_brightness(BRIGHTNESS)

    while True:
        lvl_opt = ctx.param("level", "auto")
        powerups = bool(ctx.param("powerups", True))
        show_fx = bool(ctx.param("trails", True))
        spd = _clamp(float(ctx.param("speed", 1.0)), 0.1, 2.5)

        if lvl_opt != last_lvl_opt:
            last_lvl_opt = lvl_opt
            pinned = _resolve_level_opt(lvl_opt)
            if pinned >= 0:
                _load_level(pinned, powerups)

        if not powerups:
            if laser_timer > 0:
                laser_timer = 0
                lasers.clear()
            if sticky_ch > 0:
                sticky_ch = 0
            for ball in balls:
                if ball[4] != _M_NORM:
                    ball[4] = _M_NORM
                    ball[5] = 0

        step_acc += spd
        n_steps = int(step_acc)
        if n_steps > 0:
            step_acc -= n_steps
            for _ in range(n_steps):
                _step(powerups, show_fx, pinned)

        # --- Render into ctx.fb (+ HDR highlights) ---
        lvl_meta = _LEVELS[level_idx % len(_LEVELS)]
        pal = lvl_meta[2]
        _render_bg(fb, cols, rows, fc, lvl_meta[1], scale_x, scale_y, is_hires)
        hdr = []

        # Warp streaks
        if state == _ST_WARP and 22 <= warp_step <= 104:
            if warp_step < 55:
                wf = (warp_step - 22) / 33.0
            elif warp_step < 79:
                wf = 1.0
            else:
                wf = max(0.0, 1.0 - (warp_step - 79) / 26.0)
            npal = _LEVELS[next_lvl % len(_LEVELS)][2]
            cb = _clamp((warp_step - 22) / 70.0, 0.0, 1.0)
            wr = int(pal[0] + (npal[0] - pal[0]) * cb)
            wg = int(pal[1] + (npal[1] - pal[1]) * cb)
            wb = int(pal[2] + (npal[2] - pal[2]) * cb)
            tlen = 7 if is_hires else 4
            wspan = float(rows + tlen)
            for col in range(cols):
                hy = float(rows - 1) - ((warp_scroll + (col * 17 + 5) % rows) % wspan)
                for tail in range(tlen):
                    sy = int(round(hy + tail))
                    if 0 <= sy < rows:
                        tf = (1.0 - tail / float(tlen)) * wf * 0.72
                        if tail == 0:
                            sr = int((wr + (200 - wr) * 0.45) * tf)
                            sg = int((wg + (225 - wg) * 0.45) * tf)
                            sb = int((wb + (255 - wb) * 0.45) * tf)
                        else:
                            sr = int(wr * 0.6 * tf)
                            sg = int(wg * 0.6 * tf)
                            sb = int(wb * 0.6 * tf)
                        _add_px(col, sy, sr, sg, sb)

        # Blocks
        if state == _ST_WARP and warp_step >= 79:
            npal = _LEVELS[next_lvl % len(_LEVELS)][2]
            for b in next_blocks:
                by = int(round(b[3] + drop_off))
                if 0 <= b[2] < cols and 0 <= by < rows:
                    r, g, bl = _block_rgb(b, fc, npal)
                    _set_px(b[2], by, r, g, bl)
        elif state == _ST_PLAY:
            for b in blocks:
                if 0 <= b[2] < cols and 0 <= b[3] < rows:
                    r, g, bl = _block_rgb(b, fc, pal)
                    _set_px(b[2], b[3], r, g, bl)

        # Lasers
        for lsr in lasers:
            ly = int(round(lsr[1]))
            lc = lsr[0]
            if 0 <= lc < cols and 0 <= ly < rows:
                _set_px(lc, ly, 255, 30, 240)
                hdr.append((ly * cols + lc, 200, 25, 190))
                if is_hires and ly > 0:
                    _add_px(lc, ly - 1, 140, 12, 160)

        # Particles
        if show_fx:
            for p in parts:
                px = int(round(p[0]))
                py = int(round(p[1]))
                if 0 <= px < cols and 0 <= py < rows:
                    f = p[7] / float(p[8])
                    fade = f * f
                    _add_px(px, py, int(p[4] * fade), int(p[5] * fade), int(p[6] * fade))
                    if f > 0.78:
                        hdr.append((py * cols + px, int(p[4] * 0.55), int(p[5] * 0.55), int(p[6] * 0.55)))

        # Ball trails & balls
        for ball in balls:
            if show_fx:
                tr = ball[6]
                tl = len(tr)
                if ball[4] == _M_FIRE:
                    tr_r, tr_g, tr_b = 220, 80, 0
                elif ball[4] == _M_ACID:
                    tr_r, tr_g, tr_b = 40, 200, 40
                else:
                    tr_r, tr_g, tr_b = 60, 140, 200
                for ti in range(tl):
                    tx, ty = tr[ti]
                    itx = int(round(tx))
                    ity = int(round(ty))
                    if 0 <= itx < cols and 0 <= ity < rows:
                        ta = 0.25 + 0.35 * ((ti + 1) / float(tl))
                        _add_px(itx, ity, int(tr_r * ta), int(tr_g * ta), int(tr_b * ta))

            bx = int(round(ball[0]))
            by = int(round(ball[1]))
            if 0 <= bx < cols and 0 <= by < rows:
                if ball[4] == _M_FIRE:
                    _set_px(bx, by, 255, 160, 20)
                    hdr.append((by * cols + bx, 210, 125, 15))
                elif ball[4] == _M_ACID:
                    _set_px(bx, by, 90, 255, 60)
                    hdr.append((by * cols + bx, 70, 210, 45))
                else:
                    _set_px(bx, by, 255, 255, 255)
                    hdr.append((by * cols + bx, 200, 200, 200))

        # Paddle & warp thruster plume
        px = int(round(paddle_x))
        py = int(round(paddle_y))
        if state == _ST_WARP and 15 <= warp_step <= 46:
            for dy, fr, fg, fb_c, inten in plume_rows:
                fy = py - dy
                if 0 <= fy < rows:
                    if 0 <= px < cols:
                        _add_px(px, fy, int(fr * inten), int(fg * inten), int(fb_c * inten))
                        if dy == 1:
                            hdr.append((fy * cols + px, 210, 180, 90))
                    if is_hires and dy <= 2:
                        s = inten * 0.55
                        _add_px(px - 1, fy, int(fr * s), int(fg * s), int(fb_c * s))
                        _add_px(px + 1, fy, int(fr * s), int(fg * s), int(fb_c * s))

        if state != _ST_EXPLODE and 0 <= py < rows:
            if state == _ST_WARP:
                cr, cg, cb = 250, 255, 255
                er, eg, eb = 120, 210, 255
            elif laser_timer > 0:
                cr, cg, cb = 240, 240, 255
                er, eg, eb = 255, 20, 180
            elif sticky_ch > 0:
                cr, cg, cb = 255, 210, 40
                er, eg, eb = 255, 140, 0
            else:
                cr, cg, cb = 240, 240, 255
                er, eg, eb = 0, 200, 255
            for off in range(-paddle_hw, paddle_hw + 1):
                c = px + off
                if 0 <= c < cols:
                    if off == -paddle_hw or off == paddle_hw:
                        _set_px(c, py, er, eg, eb)
                    else:
                        _set_px(c, py, cr, cg, cb)

        if hdr:
            ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
