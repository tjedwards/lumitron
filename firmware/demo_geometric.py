"""demo_geometric.py -- Ambient Geometric Flows & Morphing Patterns (coordinator scene)."""

import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "GEOMETRIC"
BRIGHTNESS = 0.10
FRAME_MS = 30

PATTERN_DURATION_S = 22.0
TRANSITION_DURATION_S = 2.5
LUT_SIZE = 64
LUT_MAX = 63

PATTERNS = ("mandala", "lissajous", "moire", "spirograph", "vortex", "kaleido", "chladni")
PALETTES = ("nebula", "amethyst", "emerald", "sunset", "aurora", "rosegold", "oceanic", "lotus")

# 8 curated 4-stop palettes packed as 8 * 4 * 3 RGB bytes (stops at 0.00, 0.35, 0.70, 1.00)
_PAL_RAW = (
    b"\x0a\x08\x1c\x37\x16\x73\x19\x91\xe1\xe1\xf8\xff"  # nebula
    b"\x16\x06\x1a\x78\x19\x5f\xe4\x9e\x24\xff\xf2\xb9"  # amethyst
    b"\x05\x14\x12\x12\x5c\x48\x30\xd4\x84\xd0\xff\xde"  # emerald
    b"\x19\x08\x19\xa2\x20\x48\xf6\x70\x2a\xff\xe4\x87"  # sunset
    b"\x06\x10\x20\x0c\x66\x84\x2a\xe4\x8e\xc3\xff\xf8"  # aurora
    b"\x18\x0c\x0a\x84\x2e\x24\xe8\x76\x6c\xff\xe4\xd0"  # rosegold
    b"\x04\x0a\x1e\x0e\x3a\x8e\x1c\xbc\xde\xcd\xfc\xff"  # oceanic
    b"\x0a\x0a\x20\xac\x16\x7a\x70\x3e\xf2\x69\xf2\xff"  # lotus
)
_STOP_POS = (0.0, 0.35, 0.70, 1.0)


def _build_luts():
    luts = []
    raw = _PAL_RAW
    for p in range(len(PALETTES)):
        base = p * 12
        lut = bytearray(LUT_SIZE * 3)
        for i in range(LUT_SIZE):
            val = i / float(LUT_MAX)
            s = 0 if val <= 0.35 else (1 if val <= 0.70 else 2)
            s0 = _STOP_POS[s]
            t = (val - s0) / (_STOP_POS[s + 1] - s0)
            t = t * t * (3.0 - 2.0 * t)
            o0 = base + s * 3
            o1 = o0 + 3
            lo = i * 3
            lut[lo] = int(raw[o0] + (raw[o1] - raw[o0]) * t + 0.5)
            lut[lo + 1] = int(raw[o0 + 1] + (raw[o1 + 1] - raw[o0 + 1]) * t + 0.5)
            lut[lo + 2] = int(raw[o0 + 2] + (raw[o1 + 2] - raw[o0 + 2]) * t + 0.5)
        luts.append(lut)
    return tuple(luts)


def _init_pattern(pat_idx, geom):
    n, nx, ny, r2, r, aspect_x, inv_aspect_x, detail_boost, stroke_sharp = geom
    if pat_idx == 0:  # mandala
        return (
            random.choice((1.2, 1.6, 2.0)),
            random.choice((3, 4, 5, 6)),
            random.uniform(0.12, 0.24),
            random.uniform(4.5, 6.2) * detail_boost,
            random.choice((-1.0, 1.0)) * random.uniform(0.45, 0.70),
            random.choice((-1.0, 1.0)) * random.uniform(0.18, 0.32),
            random.uniform(0.05, 0.12),
            random.uniform(0.05, 0.12),
        )
    if pat_idx == 1:  # lissajous
        fx, fy = random.choice(((2, 3), (3, 4), (1, 2), (3, 5), (4, 5)))
        glow_r = random.uniform(0.24, 0.32) * stroke_sharp
        bg_phase = array("f", [0.0] * n)
        bg_env = array("f", [0.0] * n)
        atan2 = math.atan2
        exp = math.exp
        for i in range(n):
            x = nx[i]
            y = ny[i]
            bg_phase[i] = (x * 3.5) * (x * 3.5) + (y * 2.8) * (y * 2.8) + atan2(y, x + 1e-5) * 2.0
            bg_env[i] = 0.32 * exp(-0.7 * r2[i])
        return (
            fx, fy,
            random.uniform(0.55, 0.85),
            random.uniform(0.2, 1.4),
            random.uniform(0.63, 0.78) * aspect_x,
            random.uniform(0.65, 0.78),
            -0.5 / (glow_r * glow_r),
            bg_phase, bg_env,
        )
    if pat_idx == 2:  # moire
        return (
            random.uniform(3.8, 5.2) * detail_boost,
            random.uniform(0.35, 0.55),
            random.uniform(0.30, 0.50),
            random.uniform(0.20, 0.40),
            random.uniform(0.08, 0.16),
            random.choice((3, 4)),
        )
    if pat_idx == 3:  # spirograph
        thick = random.uniform(0.14, 0.20) * stroke_sharp
        return (
            random.choice((3, 4, 5, 6, 7)),
            random.choice((2, 3, 5)),
            random.choice((-1.0, 1.0)) * random.uniform(0.22, 0.38),
            random.uniform(0.48, 0.62),
            random.uniform(0.18, 0.28),
            -0.5 / (thick * thick),
            -1.0 / (0.12 * stroke_sharp * stroke_sharp),
        )
    if pat_idx == 4:  # vortex
        return (
            random.choice((2, 3, 4)),
            random.uniform(2.8, 4.2) * detail_boost,
            random.choice((-1.0, 1.0)) * random.uniform(0.45, 0.75),
            random.uniform(0.04, 0.09),
            -1.0 / (0.06 * stroke_sharp * stroke_sharp),
        )
    if pat_idx == 5:  # kaleido
        fold_ax = array("f", [0.0] * n)
        fold_ay = array("f", [0.0] * n)
        k_env = array("f", [0.0] * n)
        k_star = array("f", [0.0] * n)
        inv_svar = -1.0 / (0.09 * stroke_sharp * stroke_sharp)
        exp = math.exp
        for i in range(n):
            ax = abs(nx[i])
            ay = abs(ny[i])
            if ay > ax:
                ax, ay = ay, ax
            fold_ax[i] = ax
            fold_ay[i] = ay
            k_env[i] = exp(-0.8 * r[i]) * 0.5
            k_star[i] = exp(r2[i] * inv_svar) * 0.5
        return (
            random.choice((-1.0, 1.0)) * random.uniform(0.18, 0.30),
            random.uniform(0.40, 0.65),
            random.uniform(4.5, 6.0) * detail_boost,
            -1.0 / (0.05 * stroke_sharp * stroke_sharp),
            fold_ax, fold_ay, k_env, k_star,
        )
    # 6: chladni
    mn_n, mn_m = random.choice(((2, 3), (3, 2), (3, 4), (1, 3), (2, 5)))
    sigma = random.uniform(0.12, 0.22) * stroke_sharp
    term_nm = array("f", [0.0] * n)
    term_mn = array("f", [0.0] * n)
    half_pi = 0.5 * math.pi
    sin = math.sin
    for i in range(n):
        u = (nx[i] * inv_aspect_x + 1.0) * half_pi
        v = (ny[i] + 1.0) * half_pi
        term_nm[i] = sin(mn_n * u) * sin(mn_m * v)
        term_mn[i] = sin(mn_m * u) * sin(mn_n * v)
    return (
        random.uniform(0.20, 0.35),
        -1.0 / sigma,
        term_nm, term_mn,
    )


def _eval_mandala(t, st, n, nx_arr, ny_arr, out):
    p_base, petals, petal_amp, ring_freq, flow_speed, rot_speed, cx_drift, cy_drift = st
    cx = math.sin(t * 0.22) * cx_drift
    cy = math.cos(t * 0.18) * cy_drift
    rot_a = t * rot_speed
    cos_r = math.cos(rot_a)
    sin_r = math.sin(rot_a)
    p = p_base + 0.9 * math.sin(t * 0.28)
    if p < 1.1:
        p = 1.1
    inv_p = 1.0 / p
    petal_phase = t * 0.3
    flow_phase = t * flow_speed
    cos = math.cos
    exp = math.exp
    atan2 = math.atan2
    for i in range(n):
        dx = nx_arr[i] - cx
        dy = ny_arr[i] - cy
        rx = dx * cos_r - dy * sin_r
        ry = dx * sin_r + dy * cos_r
        ax = -rx if rx < 0.0 else rx
        ay = -ry if ry < 0.0 else ry
        r_p = (ax ** p + ay ** p) ** inv_p
        petal_mod = cos(petals * atan2(ry, rx) + petal_phase) * petal_amp
        wave = cos(r_p * (1.0 + petal_mod) * ring_freq - flow_phase)
        field = (wave * 0.5 + 0.5) * exp(-0.85 * r_p)
        out[i] = (field ** 1.25) if field > 0.0 else 0.0


def _eval_lissajous(t, st, n, nx_arr, ny_arr, out):
    fx, fy, spd, pd, ax, ay, inv_2sig2, bg_phase, bg_env = st
    s = t * spd
    x1 = math.sin(fx * s) * ax
    y1 = math.cos(fy * s) * ay
    x2 = math.sin(fx * (s - 1.2) + pd) * ax
    y2 = math.cos(fy * (s - 1.2) + pd) * ay
    x3 = math.sin(fx * (s - 2.4)) * ax * 0.85
    y3 = math.cos(fy * (s - 2.4)) * ay * 0.85
    st_phase = s * 0.9
    exp = math.exp
    cos = math.cos
    for i in range(n):
        nx = nx_arr[i]
        ny = ny_arr[i]
        dx1 = nx - x1
        dy1 = ny - y1
        dx2 = nx - x2
        dy2 = ny - y2
        dx3 = nx - x3
        dy3 = ny - y3
        val = (
            exp((dx1 * dx1 + dy1 * dy1) * inv_2sig2)
            + exp((dx2 * dx2 + dy2 * dy2) * inv_2sig2) * 0.75
            + exp((dx3 * dx3 + dy3 * dy3) * inv_2sig2) * 0.50
            + (0.5 + 0.5 * cos(bg_phase[i] - st_phase)) * bg_env[i]
        )
        out[i] = 1.0 if val > 1.0 else val


def _eval_moire(t, st, n, nx_arr, ny_arr, r2_arr, out):
    f, s1, s2, s3, rot_drift, sym = st
    a0 = t * rot_drift
    if sym == 3:
        a1 = a0 + 2.094395
        a2 = a0 + 4.188790
    else:
        a1 = a0 + 0.785398
        a2 = a0 + 1.570796
    kx0, ky0 = f * math.cos(a0), f * math.sin(a0)
    kx1, ky1 = f * math.cos(a1), f * math.sin(a1)
    kx2, ky2 = f * math.cos(a2), f * math.sin(a2)
    p0 = t * s1
    p1 = t * s2
    p2 = t * s3
    cos = math.cos
    inv_6 = 1.0 / 6.0
    for i in range(n):
        nx = nx_arr[i]
        ny = ny_arr[i]
        val = (
            cos(nx * kx0 + ny * ky0 - p0)
            + cos(nx * kx1 + ny * ky1 - p1)
            + cos(nx * kx2 + ny * ky2 + p2)
        ) * inv_6 + 0.5
        if val <= 0.0:
            out[i] = 0.0
        else:
            vig = 1.0 - 0.25 * r2_arr[i]
            if vig <= 0.0:
                out[i] = 0.0
            else:
                v = (val ** 1.4) * vig
                out[i] = 1.0 if v > 1.0 else v


def _eval_spirograph(t, st, n, nx_arr, ny_arr, out):
    petals, petals_sub, rot_speed, r_base, r_amp, inv_2sig2, inv_center = st
    cx = math.sin(t * 0.2) * 0.06
    cy = math.cos(t * 0.25) * 0.08
    breath = 1.0 + 0.15 * math.sin(t * 0.45)
    rb1 = r_base * breath
    ra1 = r_amp * breath
    rb2 = rb1 * 0.65
    ra2 = ra1 * 0.5
    rot1 = t * rot_speed
    rot2 = rot1 * 1.3
    sqrt = math.sqrt
    atan2 = math.atan2
    cos = math.cos
    exp = math.exp
    for i in range(n):
        dx = nx_arr[i] - cx
        dy = ny_arr[i] - cy
        r2 = dx * dx + dy * dy
        r = sqrt(r2)
        theta = atan2(dy, dx)
        d1 = r - (rb1 + ra1 * cos(petals * theta - rot1))
        d2 = r - (rb2 + ra2 * cos(petals_sub * theta + rot2))
        val = (
            exp(d1 * d1 * inv_2sig2)
            + exp(d2 * d2 * inv_2sig2) * 0.70
            + exp(r2 * inv_center) * 0.45
        )
        out[i] = 1.0 if val > 1.0 else val


def _eval_vortex(t, st, n, nx_arr, ny_arr, out):
    arms, spiral_k, spin_speed, cx_drift, inv_core = st
    cx = math.sin(t * 0.16) * cx_drift
    cy = math.cos(t * 0.19) * cx_drift
    spin_phase = t * spin_speed
    sqrt = math.sqrt
    atan2 = math.atan2
    cos = math.cos
    exp = math.exp
    for i in range(n):
        dx = nx_arr[i] - cx
        dy = ny_arr[i] - cy
        r2 = dx * dx + dy * dy
        r = sqrt(r2)
        phase = arms * atan2(dy, dx) - spiral_k * sqrt(r + 0.04) - spin_phase
        envelope = exp(-0.75 * r) * (1.0 - exp(-6.0 * r))
        field = (cos(phase) * 0.5 + 0.5) * envelope + exp(r2 * inv_core) * 0.6
        if field <= 0.0:
            out[i] = 0.0
        else:
            v = field ** 1.2
            out[i] = 1.0 if v > 1.0 else v


def _eval_kaleido(t, st, n, r_arr, out):
    rot_speed, pulse_speed, band_freq, inv_dvar, ax_arr, ay_arr, env_arr, star_arr = st
    rot_a = t * rot_speed
    cos_r = math.cos(rot_a)
    sin_r = math.sin(rot_a)
    c_plus_s = cos_r + sin_r
    c_minus_s = cos_r - sin_r
    pulse = 0.5 + 0.18 * math.sin(t * pulse_speed)
    wave_phase = t * pulse_speed * 1.5
    cos = math.cos
    exp = math.exp
    for i in range(n):
        d = ax_arr[i] * c_plus_s + ay_arr[i] * c_minus_s - pulse
        val = (
            exp(d * d * inv_dvar) * 0.7
            + (cos(r_arr[i] * band_freq - wave_phase) * 0.5 + 0.5) * env_arr[i]
            + star_arr[i]
        )
        out[i] = 1.0 if val > 1.0 else val


def _eval_chladni(t, st, n, r2_arr, out):
    morph_speed, inv_sigma, t_nm, t_mn = st
    alpha = math.cos(t * morph_speed)
    beta = math.sin(t * morph_speed)
    exp = math.exp
    for i in range(n):
        psi = alpha * t_nm[i] - beta * t_mn[i]
        vig = 1.0 - 0.20 * r2_arr[i]
        if vig <= 0.0:
            out[i] = 0.0
        else:
            v = exp(psi * psi * inv_sigma) * vig
            out[i] = 1.0 if v > 1.0 else v


def _eval_field(pat_idx, t, st, geom, out):
    n, nx, ny, r2, r = geom[0], geom[1], geom[2], geom[3], geom[4]
    if pat_idx == 0:
        _eval_mandala(t, st, n, nx, ny, out)
    elif pat_idx == 1:
        _eval_lissajous(t, st, n, nx, ny, out)
    elif pat_idx == 2:
        _eval_moire(t, st, n, nx, ny, r2, out)
    elif pat_idx == 3:
        _eval_spirograph(t, st, n, nx, ny, out)
    elif pat_idx == 4:
        _eval_vortex(t, st, n, nx, ny, out)
    elif pat_idx == 5:
        _eval_kaleido(t, st, n, r, out)
    else:
        _eval_chladni(t, st, n, r2, out)


def _render_single(buf, lut, n, fb):
    hdr = []
    for p in range(n):
        v = buf[p]
        if v <= 0.0:
            lo = 0
        elif v >= 1.0:
            lo = 189
        else:
            lo = int(v * 63.0) * 3
        r = lut[lo]
        g = lut[lo + 1]
        b = lut[lo + 2]
        po = p * 3
        fb[po] = r
        fb[po + 1] = g
        fb[po + 2] = b
        if v > 0.92:
            s = int(42.0 + 48.0 * (v - 0.92) * 12.5)
            hdr.append((p, (r * s) >> 8, (g * s) >> 8, (b * s) >> 8))
    return hdr


def _render_blend(buf1, buf2, lut1, lut2, m2, n, fb):
    m1 = 256 - m2
    hdr = []
    for p in range(n):
        v1 = buf1[p]
        if v1 <= 0.0:
            lo1 = 0
        elif v1 >= 1.0:
            lo1 = 189
        else:
            lo1 = int(v1 * 63.0) * 3
        v2 = buf2[p]
        if v2 <= 0.0:
            lo2 = 0
        elif v2 >= 1.0:
            lo2 = 189
        else:
            lo2 = int(v2 * 63.0) * 3
        r = (lut1[lo1] * m1 + lut2[lo2] * m2) >> 8
        g = (lut1[lo1 + 1] * m1 + lut2[lo2 + 1] * m2) >> 8
        b = (lut1[lo1 + 2] * m1 + lut2[lo2 + 2] * m2) >> 8
        po = p * 3
        fb[po] = r
        fb[po + 1] = g
        fb[po + 2] = b
        vm = v1 if v1 > v2 else v2
        if vm > 0.92:
            s = int(42.0 + 48.0 * (vm - 0.92) * 12.5)
            hdr.append((p, (r * s) >> 8, (g * s) >> 8, (b * s) >> 8))
    return hdr


def _resolve_pat(opt, cur_idx):
    if opt == "cycle":
        return (cur_idx + 1) % len(PATTERNS)
    if opt == "random":
        return random.randint(0, len(PATTERNS) - 1)
    try:
        return PATTERNS.index(opt)
    except ValueError:
        return 0


def _resolve_pal(opt, cur_idx):
    if opt == "auto":
        return (cur_idx + 1) % len(PALETTES)
    try:
        return PALETTES.index(opt)
    except ValueError:
        return 0


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    n = cols * rows
    fb = ctx.fb

    cx = (cols - 1) * 0.5
    cy = (rows - 1) * 0.5
    half_h = (cx if cols > rows else cy)
    half_h = half_h if half_h > 1.0 else 1.0
    aspect_x = cx / half_h
    inv_aspect_x = 1.0 / (aspect_x if aspect_x > 0.001 else 0.001)
    res_scale = half_h / 7.5
    detail_boost = min(1.30, 1.0 + 0.25 * (res_scale - 1.0))
    stroke_sharp = max(0.76, 1.0 - 0.20 * (res_scale - 1.0))

    nx_arr = array("f", [0.0] * n)
    ny_arr = array("f", [0.0] * n)
    r2_arr = array("f", [0.0] * n)
    r_arr = array("f", [0.0] * n)
    sqrt = math.sqrt
    p = 0
    for row in range(rows):
        ny = (row - cy) / half_h
        ny2 = ny * ny
        for col in range(cols):
            nx = (col - cx) / half_h
            r2 = nx * nx + ny2
            nx_arr[p] = nx
            ny_arr[p] = ny
            r2_arr[p] = r2
            r_arr[p] = sqrt(r2)
            p += 1

    geom = (n, nx_arr, ny_arr, r2_arr, r_arr, aspect_x, inv_aspect_x, detail_boost, stroke_sharp)
    luts = _build_luts()
    buf1 = array("f", [0.0] * n)
    buf2 = array("f", [0.0] * n)

    pat_opt = ctx.param("pattern", "cycle")
    pal_opt = ctx.param("palette", "auto")

    if pat_opt == "cycle":
        cur_pat_idx = 5  # start on iconic Kaleidoscopic Star
    elif pat_opt == "random":
        cur_pat_idx = random.randint(0, len(PATTERNS) - 1)
    else:
        cur_pat_idx = _resolve_pat(pat_opt, 0)

    if pal_opt == "auto":
        cur_pal_idx = 0 if pat_opt == "cycle" else random.randint(0, len(PALETTES) - 1)
    else:
        cur_pal_idx = _resolve_pal(pal_opt, 0)

    cur_state = _init_pattern(cur_pat_idx, geom)
    next_pat_idx = -1
    next_pal_idx = cur_pal_idx
    next_state = None
    in_trans = False
    trans_t = 0.0
    hold_t = 0.0
    sim_t = 3.5

    last_pat_opt = pat_opt
    last_pal_opt = pal_opt

    ctx.out.hue_guard = True
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 100:
            dt_ms = 100
        dt_s = dt_ms / 1000.0

        pat_opt = ctx.param("pattern", "cycle")
        pal_opt = ctx.param("palette", "auto")
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.1:
            speed = 0.1
        elif speed > 2.5:
            speed = 2.5

        sim_t += dt_s * speed
        hold_t += dt_s

        # Live option switch: smoothly cross-dissolve to newly selected pattern or palette
        if pat_opt != last_pat_opt or pal_opt != last_pal_opt:
            last_pat_opt = pat_opt
            last_pal_opt = pal_opt
            want_pat = cur_pat_idx if pat_opt in ("cycle", "random") else _resolve_pat(pat_opt, cur_pat_idx)
            want_pal = cur_pal_idx if pal_opt == "auto" else _resolve_pal(pal_opt, cur_pal_idx)
            if want_pat != cur_pat_idx or want_pal != cur_pal_idx:
                next_pat_idx = want_pat
                next_pal_idx = want_pal
                next_state = cur_state if want_pat == cur_pat_idx else _init_pattern(want_pat, geom)
                in_trans = True
                trans_t = 0.0

        if not in_trans and hold_t >= PATTERN_DURATION_S:
            # Advance pattern/palette if either is cycling (or randomize locked pattern params on random)
            want_pat = _resolve_pat(pat_opt, cur_pat_idx) if pat_opt in ("cycle", "random") else cur_pat_idx
            want_pal = _resolve_pal(pal_opt, cur_pal_idx) if pal_opt == "auto" else cur_pal_idx
            if pat_opt in ("cycle", "random") or pal_opt == "auto":
                next_pat_idx = want_pat
                next_pal_idx = want_pal
                next_state = _init_pattern(want_pat, geom) if pat_opt in ("cycle", "random") else cur_state
                in_trans = True
                trans_t = 0.0
            else:
                hold_t = 0.0

        mix = 0.0
        if in_trans:
            trans_t += dt_s
            if trans_t >= TRANSITION_DURATION_S:
                cur_pat_idx = next_pat_idx
                cur_pal_idx = next_pal_idx
                cur_state = next_state
                next_state = None
                in_trans = False
                hold_t = 0.0
            else:
                s = trans_t / TRANSITION_DURATION_S
                mix = s * s * (3.0 - 2.0 * s)

        _eval_field(cur_pat_idx, sim_t, cur_state, geom, buf1)

        if in_trans and next_state is not None:
            _eval_field(next_pat_idx, sim_t, next_state, geom, buf2)
            m2 = int(mix * 256.0 + 0.5)
            ctx.out.hdr = _render_blend(buf1, buf2, luts[cur_pal_idx], luts[next_pal_idx], m2, n, fb)
        else:
            ctx.out.hdr = _render_single(buf1, luts[cur_pal_idx], n, fb)

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
