"""demo_torch.py -- Wall Torch on a Stone Dungeon Wall (coordinator scene)."""

import gc
import math
import random
from array import array

import lumitron_out
import lumitron_run

TITLE = "WALL TORCH"
BRIGHTNESS = 0.30
FRAME_MS = 40

LED_GAMMA = 2.2
BLACK_POINT = 8
HDR_PEAK = 235
HDR_HEAT = 0.68

# Wall & torch materials (sRGB)
STONE_RGB = (96, 100, 108)
MORTAR_RGB = (34, 44, 74)
WOOD_RGB = (132, 80, 46)
BRASS_RGB = (214, 158, 88)
HEAD_RGB = (118, 56, 38)
IRON_RGB = (50, 52, 64)
LIP_RGB = (170, 96, 58)

# Lighting (reference 21x32 pixels)
AMBIENT_RGB = (0.28, 0.54, 1.00)
AMBIENT_K = 0.58
AMBIENT_TOP = 0.72
BOUNCE_K = 0.14
BOUNCE_R = 9.0
LIGHT_GAIN = 9.0
LIGHT_Z = 2.6
LIGHT_R = 7.0
LIGHT_POSITIONS = 7
LIGHT_SWAY = 1.7

# Flame & smoke tuning (reference 21x32 pixels)
FLAME_H = 14.4
FLAME_CORE_VAR = 0.11
FLAME_W = 4.1
FLAME_LEAN = 2.2
FLAME_RISE = 7.5
FLAME_NOISE = 0.62
TONGUE_RATE = 5.0
EMBER_RATE = 0.55
MAX_EMBERS = 4

SMOKE_EMIT_S = 0.15
SMOKE_DENSITY = 560.0
SMOKE_RISE = 3.3
SMOKE_ALPHA = 0.72
DRAFT_AMP = 2.3
TWO_PI_K = 6283.185307179586

# Flame themes:
# 0:stops_bytes (7x4: h_u8,r,g,b) 1:light_rgb 2:bounce_rgb 3:emis_head 4:emis_lip
# 5:smoke_warm 6:smoke_cool 7:hdr_rgb 8:ember_hi 9:ember_lo
THEMES = {
    "fire": (
        b"\x00\x96\x16\x04\x24\xd6\x34\x06\x52\xf6\x68\x0c\x85\xff\x9c\x1a\xb8\xff\xd2\x40\xe6\xff\xee\x96\xff\xff\xf8\xc4",
        (1.00, 0.56, 0.24), (1.00, 0.62, 0.36),
        (0.10, 0.025, 0.004), (0.16, 0.045, 0.006),
        (196, 124, 72), (122, 102, 112),
        (1.00, 0.80, 0.36), (255, 210, 30), (255, 90, 0),
    ),
    "arcane": (
        b"\x00\x44\x0c\x8a\x24\x76\x16\xc4\x52\xb0\x2a\xeb\x85\xda\x4e\xff\xb8\xf0\x94\xff\xe6\xfa\xce\xff\xff\xff\xec\xff",
        (0.86, 0.34, 1.00), (0.76, 0.40, 0.96),
        (0.07, 0.015, 0.11), (0.12, 0.030, 0.18),
        (168, 108, 192), (108, 96, 128),
        (0.92, 0.52, 1.00), (245, 150, 255), (160, 40, 220),
    ),
    "emerald": (
        b"\x00\x08\x5c\x20\x24\x10\x9a\x30\x52\x24\xd2\x40\x85\x5c\xf2\x52\xb8\xa8\xff\x70\xe6\xdc\xff\xb2\xff\xf2\xff\xde",
        (0.30, 1.00, 0.38), (0.38, 0.96, 0.48),
        (0.015, 0.10, 0.025), (0.030, 0.16, 0.045),
        (108, 184, 116), (96, 116, 112),
        (0.58, 1.00, 0.62), (185, 255, 120), (45, 190, 55),
    ),
    "frost": (
        b"\x00\x0a\x30\x88\x24\x12\x62\xc4\x52\x22\xa2\xee\x85\x4a\xd4\xff\xb8\x92\xee\xff\xe6\xce\xf8\xff\xff\xee\xfe\xff",
        (0.26, 0.78, 1.00), (0.36, 0.78, 1.00),
        (0.012, 0.065, 0.11), (0.024, 0.11, 0.17),
        (104, 166, 204), (96, 112, 132),
        (0.48, 0.88, 1.00), (180, 242, 255), (45, 145, 230),
    ),
}

# Draft presets: (lean_mul, flicker_mul, curl_mul)
DRAFTS = {
    "calm": (0.40, 0.55, 0.55),
    "breeze": (1.00, 1.00, 1.00),
    "gusty": (1.55, 1.60, 1.55),
}

_INV_G = 1.0 / LED_GAMMA
LIN_TO_SRGB = bytes(
    0 if v == 0 else min(255, int(BLACK_POINT + (255 - BLACK_POINT) * ((v / 255.0) ** _INV_G) + 0.5))
    for v in range(256)
)
_RAD_U8 = 256.0 / 6.283185307179586
SIN_LUT = array("i", [int(round(math.sin(i * 6.283185307179586 / 256.0) * 256.0)) for i in range(256)])
_PROF_LUT = bytes(min(255, int(((i / 63.0) ** 0.8) * 256.0 + 0.5)) for i in range(64))


def _srgb_lin(r, g, b):
    r = 0.0 if r < 0.0 else (255.0 if r > 255.0 else r)
    g = 0.0 if g < 0.0 else (255.0 if g > 255.0 else g)
    b = 0.0 if b < 0.0 else (255.0 if b > 255.0 else b)
    return (r / 255.0) ** 2.2, (g / 255.0) ** 2.2, (b / 255.0) ** 2.2


def _lin_u8(v):
    return 0 if v <= 0.0 else (255 if v >= 1.0 else int(v * 255.0 + 0.5))


def _make_flame_lut(stops):
    out = bytearray(64 * 4)
    n = len(stops) >> 2
    for i in range(64):
        hv = (i * 255) / 63.0
        for j in range(n - 1):
            b0 = j << 2
            b1 = b0 + 4
            h0, h1 = stops[b0], stops[b1]
            if hv <= h1:
                t = (hv - h0) / (h1 - h0)
                o = i << 2
                out[o] = int(stops[b0 + 1] + (stops[b1 + 1] - stops[b0 + 1]) * t + 0.5)
                out[o + 1] = int(stops[b0 + 2] + (stops[b1 + 2] - stops[b0 + 2]) * t + 0.5)
                out[o + 2] = int(stops[b0 + 3] + (stops[b1 + 3] - stops[b0 + 3]) * t + 0.5)
                out[o + 3] = 255 if i >= 8 else int(40 + 215 * i / 7.56)
                break
    return bytes(out)


def _noise_tex():
    W = 16
    H = 64
    out = bytearray(W * H)
    acc = [0.0] * (W * H)
    for cell, amp in ((4, 0.65), (2, 0.35)):
        gw = W // cell
        gh = H // cell
        grid = [random.random() for _ in range(gw * gh)]
        for y in range(H):
            gy = y / cell
            y0 = int(gy)
            fy = gy - y0
            fy = fy * fy * (3.0 - 2.0 * fy)
            y0 %= gh
            y1 = (y0 + 1) % gh
            for x in range(W):
                gx = x / cell
                x0 = int(gx)
                fx = gx - x0
                fx = fx * fx * (3.0 - 2.0 * fx)
                x0 %= gw
                x1 = (x0 + 1) % gw
                a = grid[y0 * gw + x0] + (grid[y0 * gw + x1] - grid[y0 * gw + x0]) * fx
                b = grid[y1 * gw + x0] + (grid[y1 * gw + x1] - grid[y1 * gw + x0]) * fx
                acc[y * W + x] += amp * (a + (b - a) * fy)
    lo = min(acc)
    hi = max(acc)
    k = 255.0 / max(1e-6, hi - lo)
    for i in range(W * H):
        out[i] = int((acc[i] - lo) * k)
    return bytes(out)


def _build_static(cols, rows, theme):
    """Build row-major linear-light ambient and torch-light frames for the wall & torch."""
    sx = cols / 21.0
    sy = rows / 32.0
    cx = cols // 2
    hw = 1
    ry3 = int(3 * sy + 0.5)
    handle_h = ry3 if ry3 > 2 else 2
    band_y = handle_h
    head_y0 = band_y + 1
    ry4 = int(4 * sy + 0.5)
    head_h = ry4 if ry4 > 1 else 1
    lip_y = head_y0 + head_h
    flame_y0 = lip_y + 0.55
    light_y = flame_y0 + 0.36 * FLAME_H * sy

    # Deterministic local LCG so the stone wall stays identical across theme switches
    st = 1337

    def rnd():
        nonlocal st
        st = (st * 1103515245 + 12345) & 0x7FFFFFFF
        return st / 2147483648.0

    def rint(a, b):
        return a + int(rnd() * (b - a + 1))

    def uni(a, b):
        return a + (b - a) * rnd()

    bh = max(3, int(6 * sy + 0.5))
    bw = max(4, int(9 * sx + 0.5))
    courses = []
    for c in range(rows // bh + 2):
        x = -rint(1, bw - 1) if (c & 1) else -rint(bw // 2, bw - 1)
        bounds = []
        tints = []
        while x < cols + bw:
            bounds.append(x)
            w = rint(-4, 4)
            tints.append((uni(0.84, 1.12), w, 0, -w))
            x += rint(max(3, bw - 2), bw + 2)
        bounds.append(x)
        courses.append((bounds, tints))
    y_off = rint(0, bh - 1)

    light_xs = [cx + (k / (LIGHT_POSITIONS - 1) * 2.0 - 1.0) * LIGHT_SWAY * sx
                for k in range(LIGHT_POSITIONS)]

    nbytes = cols * rows * 3
    amb = bytearray(nbytes)
    lits = [bytearray(nbytes) for _ in range(LIGHT_POSITIONS)]
    lrgb = theme[1]
    brgb = theme[2]
    emis_head = theme[3]
    emis_lip = theme[4]
    stone = STONE_RGB
    lr2 = LIGHT_R * LIGHT_R
    lz = LIGHT_Z
    inv_sx = 1.0 / sx
    inv_sy = 1.0 / sy
    bnc_r2 = BOUNCE_R * BOUNCE_R
    sqrt = math.sqrt

    for y in range(rows):
        row_o = y * cols * 3
        ly_ = (light_y - y) * inv_sy
        dyr_ = -ly_
        dyr2 = dyr_ * dyr_
        amb_y = AMBIENT_K * (1.0 - AMBIENT_TOP * y / rows)
        yy = y + y_off
        c_idx = yy // bh
        v = yy - c_idx * bh
        bounds, tints = courses[c_idx]
        for x in range(cols):
            nx = 0.0
            ny = 0.0
            ao = 1.0
            emis = None
            spec = 0.0
            dx = x - cx
            if y < handle_h and -hw <= dx <= hw:
                g = 1.0 + 0.10 * ((y * 7 + x * 3) % 3 - 1)
                br, bg, bb = WOOD_RGB[0] * g, WOOD_RGB[1] * g, WOOD_RGB[2] * g
                nx = 0.75 * dx
                ny = 0.15
            elif y == band_y and -hw <= dx <= hw:
                br, bg, bb = BRASS_RGB
                nx = 0.7 * dx
                ny = 0.55
                spec = 1.0
            elif head_y0 <= y < lip_y and -hw <= dx <= hw:
                br, bg, bb = HEAD_RGB
                nx = 0.6 * dx
                ny = 0.25
                if y == lip_y - 1:
                    emis = emis_head
            elif head_y0 <= y < lip_y and (dx == -hw - 1 or dx == hw + 1):
                br, bg, bb = IRON_RGB
                nx = 0.8 if dx > 0 else -0.8
            elif y == lip_y and -hw - 1 <= dx <= hw + 1:
                br, bg, bb = LIP_RGB
                ny = 1.4
                nx = 0.5 * dx / (hw + 1)
                if -hw <= dx <= hw:
                    emis = emis_lip
            else:
                bi = 0
                while bounds[bi + 1] <= x:
                    bi += 1
                left = bounds[bi]
                right = bounds[bi + 1]
                if v == bh - 1 or x == left:
                    br, bg, bb = MORTAR_RGB
                    ao = 0.70
                else:
                    tk, tr, tg, tb = tints[bi]
                    n = uni(0.92, 1.08)
                    if rnd() < 0.04:
                        n *= 0.62
                    k = tk * n
                    br = stone[0] * k + tr
                    bg = stone[1] * k + tg
                    bb = stone[2] * k + tb
                    dyt = bh - 2 - v
                    dxl = x - left - 1
                    dxr = right - 1 - x
                    if dyt == 0:
                        ny += 0.55
                    elif v == 0:
                        ny -= 0.45
                    if dxl == 0:
                        nx -= 0.45
                    elif dxr == 0:
                        nx += 0.45
                    if (dyt == 0 or v == 0) and (dxl == 0 or dxr == 0):
                        br *= 0.82
                        bg *= 0.82
                        bb *= 0.82
                    nx += uni(-0.14, 0.14)
                    ny += uni(-0.14, 0.14)

            nl = sqrt(nx * nx + ny * ny + 1.0)
            nx /= nl
            ny /= nl
            nz = 1.0 / nl
            ar, ag, ab = _srgb_lin(br, bg, bb)

            dxr_ = dx * inv_sx
            d2 = dxr_ * dxr_ + dyr2
            amb_k = amb_y * ao
            bnc = BOUNCE_K / (1.0 + d2 / bnc_r2) * ao
            lr = ar * (AMBIENT_RGB[0] * amb_k + brgb[0] * bnc)
            lg = ag * (AMBIENT_RGB[1] * amb_k + brgb[1] * bnc)
            lb = ab * (AMBIENT_RGB[2] * amb_k + brgb[2] * bnc)
            if emis is not None:
                lr += emis[0]
                lg += emis[1]
                lb += emis[2]
            o = row_o + x * 3
            amb[o] = _lin_u8(lr)
            amb[o + 1] = _lin_u8(lg)
            amb[o + 2] = _lin_u8(lb)

            for k in range(LIGHT_POSITIONS):
                lx_ = (light_xs[k] - x) * inv_sx
                r2 = lx_ * lx_ + ly_ * ly_ + lz * lz
                ndl = (nx * lx_ + ny * ly_ + nz * lz) / sqrt(r2)
                if ndl <= 0.0:
                    continue
                fall = 1.0 / (1.0 + r2 / lr2)
                e = LIGHT_GAIN * ndl * fall * fall * (0.55 + 0.45 * ao)
                if spec:
                    e *= 1.0 + 1.6 * (ndl ** 6)
                fr = lits[k]
                fr[o] = _lin_u8(ar * lrgb[0] * e)
                fr[o + 1] = _lin_u8(ag * lrgb[1] * e)
                fr[o + 2] = _lin_u8(ab * lrgb[2] * e)

    return bytes(amb), tuple(bytes(f) for f in lits), cx, flame_y0


def _blend(fb, o, r, g, b, al):
    v = fb[o]
    fb[o] = v + (((r - v) * al) >> 8)
    v = fb[o + 1]
    fb[o + 1] = v + (((g - v) * al) >> 8)
    v = fb[o + 2]
    fb[o + 2] = v + (((b - v) * al) >> 8)


def _splat(fb, cols, rows, px, py, r, g, b, al):
    if px < 0.0 or py < 0.0:
        return
    x0 = int(px)
    y0 = int(py)
    fx = px - x0
    fy = py - y0
    for yy, wy in ((y0, 1.0 - fy), (y0 + 1, fy)):
        if yy >= rows:
            continue
        ro = yy * cols
        for xx, wx in ((x0, 1.0 - fx), (x0 + 1, fx)):
            if xx >= cols:
                continue
            a = int(al * wx * wy)
            if a > 6:
                _blend(fb, (ro + xx) * 3, r, g, b, a)


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    nbytes = ctx.n * 3
    sx = cols / 21.0
    sy = rows / 32.0
    inv_sy = 1.0 / sy

    ctx.out.hue_guard = True

    tex = _noise_tex()
    dens = bytearray(ctx.n)
    H0 = FLAME_H * sy
    W0 = FLAME_W * sx

    last_flame = None
    amb = None
    lits = None
    wall_bufs = None
    flame_lut = None
    theme = None
    cx = cols // 2
    fy0 = 6.0
    lin_lut = LIN_TO_SRGB
    compose_wall = lumitron_out.COMPOSE_LUT2
    wall_par = array("i", [nbytes, 0, 0])

    def load_theme(name):
        nonlocal last_flame, amb, lits, wall_bufs, flame_lut, theme, cx, fy0
        last_flame = name
        theme = THEMES.get(name, THEMES["fire"])
        amb = lits = wall_bufs = None
        gc.collect()
        amb, lits, cx, fy0 = _build_static(cols, rows, theme)
        wall_bufs = tuple((amb, lits[k], lits[k + 1], lin_lut, fb) for k in range(LIGHT_POSITIONS - 1))
        flame_lut = _make_flame_lut(theme[0])
        gc.collect()

    load_theme(ctx.param("flame", "fire"))

    # Simulation state
    sim_t = 0.0
    I = 1.0
    I_tgt = 1.0
    I_timer = 0.0
    lean = 0.0
    lean_tgt = 0.0
    lean_timer = 0.0
    scroll1 = 0.0
    scroll2 = 0.0
    draft_ph = 0.0
    wind = 0.0
    H = H0
    tip_x = float(cx)
    tip_y = fy0 + H0
    light_pos = (LIGHT_POSITIONS - 1) * 0.5
    light_i = 1.0

    smoke = []
    smoke_acc = 0.0
    tongues = []
    embers = []

    sin_lut = SIN_LUT
    prof_lut = _PROF_LUT
    half_lp = (LIGHT_POSITIONS - 1) * 0.5
    max_lp = LIGHT_POSITIONS - 1.0

    def step(dt, draft_cfg, show_smoke):
        nonlocal sim_t, I, I_tgt, I_timer, lean, lean_tgt, lean_timer
        nonlocal scroll1, scroll2, draft_ph, wind, H, tip_x, tip_y
        nonlocal light_pos, light_i, smoke, smoke_acc, tongues, embers

        lean_mul, flk_mul, curl_mul = draft_cfg
        sim_t += dt
        if sim_t >= TWO_PI_K:
            sim_t -= TWO_PI_K
        t = sim_t

        I_timer -= dt
        if I_timer <= 0.0:
            I_timer = random.uniform(0.06, 0.18)
            if random.random() < 0.035 * flk_mul:
                I_tgt = 1.0 - random.uniform(0.18, 0.28) * flk_mul
                if I_tgt < 0.58:
                    I_tgt = 0.58
            else:
                I_tgt = 1.0 + (random.random() + random.random() - 1.0) * 0.14 * flk_mul
        a = dt * 13.0
        I += (I_tgt - I) * (a if a < 1.0 else 1.0)
        breathe = (0.035 * sin_lut[int(t * 29.74) & 255] + 0.02 * sin_lut[int(t * 94.12) & 255]) * 0.00390625 * flk_mul
        intensity = I + breathe
        if intensity < 0.45:
            intensity = 0.45

        lean_timer -= dt
        if lean_timer <= 0.0:
            lean_timer = random.uniform(0.7, 2.4)
            lean_tgt = random.uniform(-0.85, 0.85) * lean_mul
        a = dt * 1.8
        lean += (lean_tgt - lean) * (a if a < 1.0 else 1.0)
        wind = lean * 0.55

        H = H0 * (0.52 + 0.48 * intensity)
        scroll1 = (scroll1 + dt * FLAME_RISE * sy) % 64.0
        scroll2 = (scroll2 + dt * FLAME_RISE * 1.7 * sy) % 64.0
        draft_ph = (draft_ph + dt * 0.55) % 6.283185307179586

        wob = (0.18 * sin_lut[int(t * 354.47) & 255] + 0.10 * sin_lut[int(t * 533.74) & 255]) * 0.00390625
        lp = half_lp + (lean * 0.62 + wob) * half_lp
        light_pos = 0.0 if lp < 0.0 else (max_lp if lp > max_lp else lp)
        light_i = intensity

        tip_x = cx + lean * FLAME_LEAN * sx + 0.25 * (sin_lut[int(t * 240.39) & 255] * 0.00390625) * sx
        tip_y = fy0 + H * 0.98

        # Smoke
        if show_smoke:
            smoke_acc += dt
            while smoke_acc >= SMOKE_EMIT_S:
                smoke_acc -= SMOKE_EMIT_S
                life = (rows + 2 - tip_y) / (SMOKE_RISE * sy) * random.uniform(0.95, 1.25)
                smoke.append([
                    tip_x + random.uniform(-0.25, 0.25) * sx,
                    tip_y + random.uniform(-0.3, 0.3),
                    0.0, life, random.uniform(0.85, 1.15),
                ])
            ph_u8 = int(draft_ph * _RAD_U8)
            ph2_u8 = int(draft_ph * 1.7 * _RAD_U8)
            k_yr1 = 0.42 * inv_sy * _RAD_U8
            k_yr2 = 0.93 * inv_sy * _RAD_U8
            w_sx = wind * sx
            rise = SMOKE_RISE * sy * dt
            amp = DRAFT_AMP * curl_mul * sx * 0.00390625
            lim = rows + 1.5
            w = 0
            for p in smoke:
                age = p[2] + dt
                p[2] = age
                if age >= p[3] or p[1] > lim:
                    continue
                py = p[1]
                p[1] = py + rise * (1.0 - 0.3 * age / p[3])
                ease = age * 1.5
                if ease > 1.0:
                    ease = 1.0
                s_val = sin_lut[(int(py * k_yr1) - ph_u8) & 255] + ((sin_lut[(int(py * k_yr2) + ph2_u8) & 255] * 115) >> 8)
                p[0] += (amp * s_val + w_sx) * dt * ease
                smoke[w] = p
                w += 1
            if w < len(smoke):
                del smoke[w:]
        elif smoke:
            del smoke[:]
            smoke_acc = 0.0

        # Detached flame tongues
        if random.random() < TONGUE_RATE * dt:
            side = random.uniform(-1.0, 1.0)
            hh = random.uniform(0.5, 0.95)
            tongues.append([
                cx + lean * FLAME_LEAN * sx * hh * hh + side * W0 * (1.1 - hh),
                fy0 + H * hh,
                random.uniform(6.0, 10.0) * sy,
                0.0, random.uniform(0.16, 0.32), random.uniform(0.38, 0.56),
            ])
        w = 0
        for g in tongues:
            g[3] += dt
            if g[3] < g[4]:
                g[1] += g[2] * dt
                g[0] += wind * 0.8 * sx * dt
                tongues[w] = g
                w += 1
        if w < len(tongues):
            del tongues[w:]

        # Rising embers / sparks
        if len(embers) < MAX_EMBERS and random.random() < EMBER_RATE * dt:
            embers.append([
                tip_x + random.uniform(-0.8, 0.8) * sx,
                fy0 + H * random.uniform(0.55, 0.9),
                random.uniform(-1.2, 1.2) * sx,
                random.uniform(4.5, 8.0) * sy,
                0.0, random.uniform(0.8, 1.7), random.randint(0, 255),
            ])
        w = 0
        for e in embers:
            e[4] += dt
            if e[4] >= e[5]:
                continue
            sw_e = sin_lut[(int(e[4] * 285.21) + e[6]) & 255] * 0.003515625
            e[0] += (e[2] + wind * sx + sw_e) * dt
            e[1] += e[3] * dt
            e[3] *= 1.0 - 0.6 * dt
            if -1.0 < e[0] < cols and e[1] < rows:
                embers[w] = e
                w += 1
        if w < len(embers):
            del embers[w:]

    # Pre-roll 5s so smoke ribbon is established on frame 0
    init_draft = DRAFTS.get(ctx.param("draft", "breeze"), DRAFTS["breeze"])
    init_smoke = ctx.param("smoke", True)
    for _ in range(125):
        step(0.04, init_draft, init_smoke)

    ticks_diff = lumitron_run.ticks_diff
    last_ms = ctx.now_ms()
    touched = []

    while True:
        now = ctx.now_ms()
        dt_ms = ticks_diff(now, last_ms)
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 200:
            dt_ms = 200
        last_ms = now

        flame_opt = ctx.param("flame", "fire")
        if flame_opt != last_flame:
            load_theme(flame_opt)

        draft_cfg = DRAFTS.get(ctx.param("draft", "breeze"), DRAFTS["breeze"])
        show_smoke = ctx.param("smoke", True)
        spd = ctx.param("speed", 1.0)
        if spd < 0.1:
            spd = 0.1
        elif spd > 4.0:
            spd = 4.0

        step((dt_ms / 1000.0) * spd, draft_cfg, show_smoke)

        # 1. Composite lit stone wall + torch into ctx.fb
        k = int(light_pos)
        if k >= LIGHT_POSITIONS - 1:
            k = LIGHT_POSITIONS - 2
        frac = light_pos - k
        w1 = int(light_i * frac * 256.0 + 0.5)
        w0 = int(light_i * (1.0 - frac) * 256.0 + 0.5)
        wall_par[1] = w0
        wall_par[2] = w1
        compose_wall(wall_par, wall_bufs[k])

        # 2. Smoke ribbon
        if show_smoke and smoke:
            del touched[:]
            spread_k = 1.1 * sx
            wk = SMOKE_DENSITY
            for p in smoke:
                py = p[1]
                if py < 0.0:
                    continue
                age = p[2]
                r = age / p[3]
                fade = age * 3.0
                if fade > 1.0:
                    fade = 1.0
                w = wk * p[4] * fade * (1.0 - r) * (1.0 - 0.5 * r)
                if w < 4.0:
                    continue
                sp = r * spread_k
                if sp > 0.35:
                    xs = (p[0] - sp, p[0] + sp)
                    w *= 0.55
                else:
                    xs = (p[0],)
                y0 = int(py)
                if y0 >= rows:
                    continue
                fy_q8 = int((py - y0) * 256.0)
                wi = int(w)
                w1s = (wi * fy_q8) >> 8
                w0s = wi - w1s
                top_ok = y0 + 1 < rows
                ro = y0 * cols
                for px in xs:
                    if px < 0.0:
                        continue
                    x0 = int(px)
                    fx = int((px - x0) * 256.0)
                    for xx, wx in ((x0, 256 - fx), (x0 + 1, fx)):
                        if xx >= cols:
                            continue
                        q = ro + xx
                        v = (w0s * wx) >> 8
                        if v > 0:
                            d = dens[q]
                            if d == 0:
                                touched.append(q)
                            d += v
                            dens[q] = d if d < 255 else 255
                        if top_ok:
                            v = (w1s * wx) >> 8
                            if v > 0:
                                q2 = q + cols
                                d = dens[q2]
                                if d == 0:
                                    touched.append(q2)
                                d += v
                                dens[q2] = d if d < 255 else 255
            if touched:
                span_q8 = int(256.0 / max(1.0, rows - tip_y) + 0.5)
                tip_y_q8 = int(tip_y * 256.0 + 0.5)
                wr, wg, wb = theme[5]
                cr, cg, cb = theme[6]
                dr, dg, db = cr - wr, cg - wg, cb - wb
                amax_q8 = int(SMOKE_ALPHA * 65536.0 / 255.0 + 0.5)
                for q in touched:
                    d = dens[q]
                    dens[q] = 0
                    hq = (((q // cols) << 8) - tip_y_q8) * span_q8 >> 16
                    if hq < 0:
                        hq = 0
                    elif hq > 256:
                        hq = 256
                    al = (((d * amax_q8) >> 8) * (256 - ((90 * hq) >> 8))) >> 8
                    if al >= 4:
                        _blend(fb, q * 3, wr + ((dr * hq) >> 8), wg + ((dg * hq) >> 8), wb + ((db * hq) >> 8), al)

        # 3. Procedural flame body + HDR core
        hdr = []
        hr_c, hg_c, hb_c = theme[7]
        hr_q8 = int(hr_c * 256.0 + 0.5)
        hg_q8 = int(hg_c * 256.0 + 0.5)
        hb_q8 = int(hb_c * 256.0 + 0.5)
        lean_px = lean * FLAME_LEAN * sx
        nk0 = FLAME_NOISE / 510.0
        hdr_k_i = int(HDR_PEAK * (0.75 + 0.25 * light_i) / (1.0 - HDR_HEAT) + 0.5)
        hdr_heat_q8 = int(HDR_HEAT * 256.0 + 0.5)
        y_lo = int(fy0)
        y_hi = int(fy0 + H * 1.06) + 1
        if y_hi > rows - 1:
            y_hi = rows - 1
        t = sim_t
        wob_u8 = int(t * 354.47)
        breath_u8 = int(t * 460.40)
        wob_amp = 0.55 * sx * 0.00390625
        core_var = FLAME_CORE_VAR * (0.8 + 0.4 * light_i) * 0.00390625
        core_u8 = int(t * 248.54)
        core_skew = (0.22 * sin_lut[int(t * 93.71) & 255] + 0.12 * sin_lut[int(t * 150.75) & 255]) * 0.00390625
        s1 = scroll1
        s2 = scroll2
        flut = flame_lut

        for y in range(y_lo, y_hi + 1):
            h = (y + 0.5 - fy0) / H
            if h < 0.0:
                continue
            if h < 0.32:
                prof = 0.66 + 1.06 * h - h * h
            else:
                kk = 1.0 - (h - 0.32) * 1.38
                if kk <= 0.0:
                    break
                ki = int(kk * 63.0 + 0.5)
                prof = prof_lut[63 if ki > 63 else ki] * 0.00390625
            w = W0 * prof * (1.0 + 0.07 * sin_lut[(breath_u8 + y * 69) & 255] * 0.00390625)
            if w < 0.45:
                w = 0.45
            fcx = cx + lean_px * h * h + wob_amp * h * sin_lut[(int(h * 244.46) - wob_u8) & 255]
            low = 1.0 - h if h < 1.0 else 0.0
            hc = 1.10 - 0.66 * h + core_var * low * sin_lut[(int(h * 346.32) - core_u8) & 255]
            skew_q8 = int(core_skew * low * 256.0 + 0.5)
            nk_q16 = int((0.22 + 0.9 * h) * nk0 * 65536.0 + 0.5)

            yy = (y * inv_sy - s1) % 64.0
            yi = int(yy)
            f1 = int((yy - yi) * 256)
            r0 = (yi & 63) << 4
            r1 = ((yi + 1) & 63) << 4
            yy = (y * inv_sy * 1.9 - s2) % 64.0
            yi = int(yy)
            f2 = int((yy - yi) * 256)
            r2 = (yi & 63) << 4
            r3 = ((yi + 1) & 63) << 4

            fcx_q8 = int(fcx * 256.0 + 0.5)
            inv_w_q8 = int(256.0 / w + 0.5)
            hc_q8 = int(hc * 256.0 + 0.5)
            xa = int(fcx - w + 0.5)
            xb = int(fcx + w + 0.5)
            if xa < 0:
                xa = 0
            if xb > cols - 1:
                xb = cols - 1
            ro = y * cols
            for x in range(xa, xb + 1):
                u_q8 = (((x << 8) - fcx_q8) * inv_w_q8) >> 8
                q_q8 = 256 - ((u_q8 * u_q8) >> 8) + ((skew_q8 * u_q8) >> 8)
                if q_q8 <= 0:
                    continue
                xi = x & 15
                a = tex[r0 + xi]
                n = a + (((tex[r1 + xi] - a) * f1) >> 8)
                xi = (x + 7) & 15
                a = tex[r2 + xi]
                n += a + (((tex[r3 + xi] - a) * f2) >> 8)
                heat_q8 = ((hc_q8 * q_q8) >> 8) - ((n * nk_q16) >> 8)
                if heat_q8 <= 0:
                    continue
                li = (heat_q8 * 63) >> 8
                if li > 63:
                    li = 63
                lo = li << 2
                cr = flut[lo]
                cg = flut[lo + 1]
                cb = flut[lo + 2]
                ca = flut[lo + 3]
                p = ro + x
                o = p * 3
                if ca >= 248:
                    fb[o] = cr
                    fb[o + 1] = cg
                    fb[o + 2] = cb
                else:
                    _blend(fb, o, cr, cg, cb, ca)
                if heat_q8 > hdr_heat_q8:
                    ev = ((heat_q8 - hdr_heat_q8) * hdr_k_i) >> 8
                    hdr.append((p, (ev * hr_q8) >> 8, (ev * hg_q8) >> 8, (ev * hb_q8) >> 8))

        # 4. Detached flame tongues
        for g in tongues:
            f = 1.0 - g[3] / g[4]
            li = int(g[5] * f * 63.0)
            if li > 63:
                li = 63
            lo = li * 4
            _splat(fb, cols, rows, g[0], g[1],
                   flut[lo], flut[lo + 1], flut[lo + 2], int(250 * (0.4 + 0.6 * f)))

        # 5. Rising embers + HDR sparks
        ehi = theme[8]
        elo = theme[9]
        for e in embers:
            f = 1.0 - e[4] / e[5]
            tw = 0.75 + 0.25 * (sin_lut[(int(e[4] * 937.10) + e[6]) & 255] * 0.00390625)
            er = int(elo[0] + (ehi[0] - elo[0]) * f)
            eg = int(elo[1] + (ehi[1] - elo[1]) * f)
            eb = int(elo[2] + (ehi[2] - elo[2]) * f)
            _splat(fb, cols, rows, e[0], e[1], er, eg, eb, int(255 * min(1.0, 1.6 * f) * tw))
            if f > 0.25:
                ex = int(e[0] + 0.5)
                ey = int(e[1] + 0.5)
                if 0 <= ex < cols and 0 <= ey < rows:
                    ek = HDR_PEAK * 0.85 * (f - 0.25) / 0.75 * tw
                    hdr.append((ey * cols + ex, int(ek * hr_c), int(ek * hg_c), int(ek * hb_c)))

        ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
