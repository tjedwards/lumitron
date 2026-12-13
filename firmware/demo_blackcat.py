"""demo_blackcat.py -- Black Cat watching a misty cityscape (coordinator scene)."""

import math
import random

import lumitron_run

TITLE = "BLACK CAT"
BRIGHTNESS = 0.15
FRAME_MS = 33

C_CAT_BASE = (12, 12, 18)
C_CAT_BODY = (14, 14, 22)
C_CAT_EAR = (18, 18, 28)

EYE_COLORS = {
    "gold": (245, 215, 45),
    "jade": (145, 235, 95),
    "cyan": (95, 225, 245),
}

# Palette tuple indices:
# 0:sky_h 1:sky_z 2:moon 3:mist 4:bld_d 5:bld_m 6:bld_a 7:spire
# 8:bcn_on 9:bcn_dim 10:foliage(5) 11:w_top 12:w_edge 13:w_under
# 14:w_face 15:w_mort 16:w_crk 17:t_shd 18:t_flr 19:t_pud
# 20:rim 21:rim_lit 22:win_w 23:win_c 24:ff
PALETTES = {
    "twilight": (
        (82, 142, 136), (62, 114, 114), (175, 212, 206), (98, 152, 148),
        (52, 92, 92), (42, 78, 80), (48, 85, 86), (56, 94, 96),
        (225, 50, 50), (50, 15, 18),
        ((16, 52, 26), (26, 76, 38), (42, 115, 52), (68, 152, 72), (86, 172, 90)),
        (48, 42, 66), (58, 52, 78), (32, 27, 44), (24, 20, 32), (19, 16, 26), (14, 12, 20),
        (20, 24, 34), (64, 85, 102), (78, 106, 126),
        (38, 48, 66), (48, 58, 80), (240, 204, 120), (158, 223, 219), (190, 245, 85),
    ),
    "midnight": (
        (36, 58, 98), (18, 28, 58), (210, 224, 245), (56, 78, 118),
        (24, 38, 66), (18, 30, 54), (22, 34, 60), (32, 48, 78),
        (225, 48, 58), (45, 14, 20),
        ((10, 32, 24), (16, 48, 36), (26, 74, 52), (42, 102, 72), (60, 128, 92)),
        (36, 38, 58), (48, 52, 76), (24, 24, 38), (18, 18, 28), (14, 14, 22), (10, 10, 16),
        (16, 20, 30), (46, 66, 92), (62, 90, 124),
        (46, 64, 96), (66, 88, 126), (240, 208, 130), (145, 205, 245), (175, 235, 130),
    ),
    "sunset": (
        (185, 92, 68), (68, 42, 92), (245, 210, 175), (165, 98, 96),
        (56, 36, 62), (44, 28, 52), (50, 32, 58), (64, 42, 70),
        (240, 58, 48), (58, 18, 18),
        ((24, 44, 18), (40, 66, 24), (66, 96, 32), (104, 128, 42), (140, 152, 54)),
        (58, 42, 56), (72, 54, 68), (38, 28, 38), (28, 20, 28), (22, 16, 22), (16, 12, 16),
        (26, 22, 30), (88, 74, 86), (118, 96, 104),
        (72, 50, 60), (102, 72, 76), (250, 200, 110), (245, 155, 125), (245, 210, 85),
    ),
    "neon": (
        (52, 36, 86), (24, 18, 52), (130, 225, 240), (84, 52, 124),
        (34, 24, 56), (26, 18, 46), (30, 22, 52), (44, 32, 72),
        (255, 45, 115), (60, 12, 32),
        ((10, 44, 38), (16, 68, 56), (24, 102, 78), (38, 140, 104), (58, 174, 132)),
        (44, 36, 68), (58, 48, 88), (28, 22, 46), (20, 16, 34), (16, 12, 26), (12, 10, 20),
        (18, 20, 36), (54, 72, 116), (74, 102, 158),
        (42, 68, 108), (62, 96, 146), (245, 95, 195), (95, 235, 245), (120, 250, 195),
    ),
}

# Building profiles: (col, dh_above_sky_start, palette_idx: 4=dist, 5=mid, 6=acc)
_HI_BLD = (
    (0, 2, 4), (1, 4, 5), (2, 5, 5), (3, 3, 4), (4, 6, 5), (5, 3, 6), (6, 2, 4),
    (7, 6, 5), (8, 7, 5), (9, 7, 6), (10, 5, 6), (11, 3, 4), (12, 4, 5), (13, 6, 5),
    (14, 6, 4), (15, 4, 4), (16, 5, 5), (17, 3, 4), (18, 4, 4), (19, 2, 6), (20, 2, 6),
)
_LO_BLD = (
    (0, 1, 4), (1, 2, 5), (2, 2, 4), (3, 0, 6), (4, 3, 5), (5, 3, 6),
    (6, 1, 4), (7, 2, 5), (8, 1, 4), (9, 1, 4), (10, 0, 6),
)

# Windows: (col, dh_above_sky_start, is_cool, speed, phase)
_HI_WIN = (
    (1, 2, 0, 1.1, 0.2), (2, 4, 0, 0.9, 1.1), (4, 3, 1, 1.5, 2.3), (7, 4, 0, 0.8, 1.4),
    (8, 5, 0, 1.2, 0.5), (8, 2, 1, 1.7, 3.8), (9, 4, 1, 1.4, 3.1), (10, 3, 0, 1.0, 4.2),
    (13, 4, 0, 0.9, 4.5), (13, 2, 0, 1.3, 5.1), (16, 3, 0, 1.1, 2.7),
)
_LO_WIN = (
    (1, 1, 0, 1.2, 0.0), (4, 2, 0, 0.8, 1.4), (5, 1, 1, 1.6, 3.1), (7, 0, 0, 0.9, 4.5),
)

# Overhanging top-right canopy: (dx_from_right, dy_from_top, foliage_idx, phase)
_HI_CANOPY = (
    (1, 1, 1, 0.0), (2, 1, 2, 0.4), (3, 1, 3, 0.8), (4, 1, 2, 1.2), (5, 1, 1, 1.6),
    (1, 2, 2, 0.2), (2, 2, 3, 0.6), (3, 2, 4, 1.0), (4, 2, 2, 1.4),
    (1, 3, 3, 0.3), (2, 3, 2, 0.7), (3, 3, 1, 1.1),
    (1, 4, 2, 0.5), (2, 4, 1, 0.9), (1, 5, 0, 0.1),
)
_LO_CANOPY = (
    (1, 1, 2, 0.0), (2, 1, 3, 0.5), (1, 2, 3, 0.2), (2, 2, 2, 0.7), (1, 3, 1, 0.1),
)

_LO_FOLIAGE = (
    b"\x00\x01\x01\x02\x00\x00\x00\x00\x00\x01\x02",
    b"\x01\x02\x02\x03\x00\x00\x01\x02\x00\x02\x03",
    b"\x02\x03\x02\x03\x00\x02\x00\x01\x00\x03\x02",
    b"\x01\x02\x03\x04\x02\x01\x02\x00\x00\x02\x03",
    b"\x02\x03\x04\x03\x03\x02\x03\x02\x03\x04\x03",
    b"\x03\x04\x03\x02\x04\x03\x04\x03\x02\x03\x04",
    b"\x02\x03\x04\x03\x02\x03\x03\x04\x03\x02\x03",
    b"\x01\x02\x03\x04\x03\x02\x02\x03\x04\x03\x02",
    b"\x00\x01\x02\x03\x02\x01\x01\x02\x03\x02\x01",
)


def _lerp(c1, c2, t):
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _scale(c, s):
    r = int(c[0] * s)
    g = int(c[1] * s)
    b = int(c[2] * s)
    return (
        255 if r > 255 else (0 if r < 0 else r),
        255 if g > 255 else (0 if g < 0 else g),
        255 if b > 255 else (0 if b < 0 else b),
    )


def _px(fb, cols, rows, x, y, c):
    if 0 <= x < cols and 0 <= y < rows:
        o = (y * cols + x) * 3
        fb[o] = c[0]
        fb[o + 1] = c[1]
        fb[o + 2] = c[2]


def _build_foliage(cols, rows, fol_start, sky_start, hi):
    if not hi:
        return _LO_FOLIAGE
    sin = math.sin
    cos = math.cos
    pi = math.pi
    n_rows = sky_start - fol_start
    denom = float(max(1, n_rows - 1))
    out = []
    for ri in range(n_rows):
        yn = ri / denom
        crown_base = 1.6 + 1.8 * sin(yn * pi * 0.88) - 0.5 * (1.0 - yn)
        row = bytearray(cols)
        for c in range(cols):
            v = (
                0.42 * sin(c * 0.58 + ri * 0.44)
                + 0.32 * cos(c * 0.92 - ri * 0.68 + 0.7)
                + 0.26 * sin(c * 0.31 + ri * 0.85 + 2.1)
            )
            cr = crown_base - (1.0 if (ri < 5 and 8 <= c <= 16) else 0.0)
            idx = int(round(cr + v * 1.45))
            row[c] = 0 if idx < 0 else (4 if idx > 4 else idx)
        out.append(bytes(row))
    return tuple(out)


def _render_balcony_lo(fb, cols, rows, pal, t):
    sin = math.sin
    w_top, w_face, w_crk = pal[11], pal[14], pal[16]
    t_shd, t_flr, t_pud = pal[17], pal[18], pal[19]
    for c in range(cols):
        _px(fb, cols, rows, c, 0, w_crk if c == 4 else (t_shd if c < 4 else w_face))
        _px(fb, cols, rows, c, 1, t_flr if c < 4 else w_top)
        if c < 3:
            _px(fb, cols, rows, c, 2, _scale(t_pud, 1.0 + 0.05 * sin(t * 2.2 + c * 1.1)))
        elif c == 3:
            _px(fb, cols, rows, c, 2, t_flr)
        else:
            _px(fb, cols, rows, c, 2, w_top)


def _render_balcony_hi(fb, cols, rows, pal, t):
    sin = math.sin
    w_top, w_edge, w_under = pal[11], pal[12], pal[13]
    w_face, w_mort, w_crk = pal[14], pal[15], pal[16]
    t_shd, t_flr, t_pud = pal[17], pal[18], pal[19]
    t_mid = (t_shd[0] + 6, t_shd[1] + 8, t_shd[2] + 10)
    for c in range(cols):
        for r in range(3):
            if c < 8:
                col_c = t_shd if (r == 0 or (c % 3 == 0 and r == 1)) else t_mid
            elif (c == 8 and r <= 2) or (c == 15 and r <= 1):
                col_c = w_crk
            elif r == 1:
                col_c = w_mort
            else:
                col_c = w_face
            _px(fb, cols, rows, c, r, col_c)

        _px(fb, cols, rows, c, 3, t_flr if c < 8 else w_under)

        if c < 8:
            if 1 <= c <= 5:
                _px(fb, cols, rows, c, 4, _scale(t_pud, 1.0 + 0.06 * sin(t * 2.2 + c * 0.85)))
            else:
                _px(fb, cols, rows, c, 4, t_flr)
        else:
            _px(fb, cols, rows, c, 4, w_top)

        if c < 7:
            _px(fb, cols, rows, c, 5, _scale(t_flr, 1.0 + 0.05 * sin(t * 1.9 + c * 0.75 + 0.6)))
        elif c == 7:
            _px(fb, cols, rows, c, 5, w_under)
        else:
            _px(fb, cols, rows, c, 5, w_edge)


def _render_cat_lo(fb, cols, rows, pal, rim_b, eye_open, eye_col, ear_tw, tip):
    rim = pal[20]
    for c in (5, 6, 7, 8):
        _px(fb, cols, rows, c, 2, C_CAT_BASE)
    _px(fb, cols, rows, 5, 3, C_CAT_BODY)
    _px(fb, cols, rows, 6, 3, rim_b)
    _px(fb, cols, rows, 7, 3, rim_b)
    _px(fb, cols, rows, 8, 3, C_CAT_BODY)

    if eye_open > 0.05:
        ec = _lerp(C_CAT_BODY, eye_col, eye_open)
        _px(fb, cols, rows, 4, 4, ec)
        _px(fb, cols, rows, 5, 4, ec)
    else:
        _px(fb, cols, rows, 4, 4, C_CAT_BODY)
        _px(fb, cols, rows, 5, 4, _lerp(C_CAT_BODY, rim, 0.65))

    _px(fb, cols, rows, 4, 5, _lerp(C_CAT_EAR, C_CAT_BODY, 0.5) if ear_tw else C_CAT_EAR)
    _px(fb, cols, rows, 6, 5, C_CAT_EAR)

    _px(fb, cols, rows, 8, 4, C_CAT_BODY)
    _px(fb, cols, rows, 8, 5, C_CAT_BODY)
    tc = _lerp(C_CAT_BODY, rim, 0.40)
    _px(fb, cols, rows, 8, 6, tc)
    if tip == -1:
        _px(fb, cols, rows, 7, 6, tc)
    elif tip == 0:
        _px(fb, cols, rows, 8, 7, tc)
    else:
        _px(fb, cols, rows, 9, 6, tc)


def _render_cat_hi(fb, cols, rows, pal, rim_b, eye_open, eye_col, ear_tw, tip):
    rim = pal[20]
    h_rim = _lerp(C_CAT_BODY, rim, 0.65)
    s_rim = _lerp(C_CAT_BODY, rim_b, 0.65)
    t_rim = _lerp(C_CAT_BODY, rim, 0.45)

    for c in range(10, 17):
        _px(fb, cols, rows, c, 5, C_CAT_BASE)
    for c in range(10, 16):
        _px(fb, cols, rows, c, 6, C_CAT_BODY)
    _px(fb, cols, rows, 16, 6, s_rim)

    for c in range(10, 14):
        _px(fb, cols, rows, c, 7, C_CAT_BODY)
    _px(fb, cols, rows, 14, 7, s_rim)
    _px(fb, cols, rows, 15, 7, rim_b)
    _px(fb, cols, rows, 16, 7, s_rim)

    for c in range(10, 13):
        _px(fb, cols, rows, c, 8, C_CAT_BODY)
    _px(fb, cols, rows, 13, 8, rim_b)
    _px(fb, cols, rows, 14, 8, rim_b)
    _px(fb, cols, rows, 15, 8, s_rim)

    _px(fb, cols, rows, 8, 9, C_CAT_BASE)
    for c in range(9, 13):
        _px(fb, cols, rows, c, 9, C_CAT_BODY)
    _px(fb, cols, rows, 13, 9, s_rim)

    _px(fb, cols, rows, 8, 10, C_CAT_BODY)
    if eye_open > 0.05:
        ec = _lerp(C_CAT_BODY, eye_col, eye_open)
        _px(fb, cols, rows, 9, 10, ec)
        _px(fb, cols, rows, 10, 10, C_CAT_BODY)
        _px(fb, cols, rows, 11, 10, ec)
    else:
        _px(fb, cols, rows, 9, 10, C_CAT_BODY)
        _px(fb, cols, rows, 10, 10, C_CAT_BODY)
        _px(fb, cols, rows, 11, 10, h_rim)
    _px(fb, cols, rows, 12, 10, h_rim)

    _px(fb, cols, rows, 9, 11, C_CAT_BODY)
    _px(fb, cols, rows, 10, 11, h_rim)
    _px(fb, cols, rows, 11, 11, h_rim)
    _px(fb, cols, rows, 12, 11, C_CAT_BODY)

    for c in (8, 9, 11, 12):
        _px(fb, cols, rows, c, 12, C_CAT_EAR)
    if ear_tw:
        _px(fb, cols, rows, 9, 13, _lerp(C_CAT_EAR, rim, 0.35))
    else:
        _px(fb, cols, rows, 8, 13, C_CAT_EAR)
    _px(fb, cols, rows, 12, 13, C_CAT_EAR)

    for ty in range(7, 12):
        _px(fb, cols, rows, 17, ty, C_CAT_BODY if ty < 11 else t_rim)
    if tip == -1:
        _px(fb, cols, rows, 16, 12, t_rim)
        _px(fb, cols, rows, 15, 13, t_rim)
        _px(fb, cols, rows, 14, 13, t_rim)
    elif tip == 0:
        _px(fb, cols, rows, 17, 12, t_rim)
        _px(fb, cols, rows, 17, 13, t_rim)
        _px(fb, cols, rows, 16, 14, t_rim)
    else:
        _px(fb, cols, rows, 18, 12, t_rim)
        _px(fb, cols, rows, 18, 13, t_rim)
        _px(fb, cols, rows, 19, 13, t_rim)


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    hi = cols >= 20 and rows >= 28

    fol_start = 6 if hi else 3
    sky_start = (rows - 9) if hi else 12
    sky_span = float(max(1, rows - 1 - sky_start))

    blds = [b for b in (_HI_BLD if hi else _LO_BLD) if b[0] < cols]
    wins = _HI_WIN if hi else _LO_WIN
    canopy = _HI_CANOPY if hi else _LO_CANOPY
    fol_map = _build_foliage(cols, rows, fol_start, sky_start, hi)

    # Behavior state
    tail_mode = 0       # 0=rest, 1=swish, 2=flick
    tail_t = 0.0
    tail_next = 2.5
    tail_tip = -1

    gaze_mode = 0       # 0=away, 1=turn, 2=blink, 3=fade
    gaze_t = 0.0
    gaze_next = 14.0
    eye_open = 0.0
    auto_eye = EYE_COLORS["gold"]

    ear_t = 0.0
    ear_next = 8.5
    ear_tw = False

    # Fireflies: [active, x, y, vx, vy, life, max_life, next_spawn, timer]
    ffs = [
        [False, 0.0, 0.0, 0.0, 0.0, 0.0, 5.0, 4.0 + i * 5.0, 0.0]
        for i in range(2 if hi else 1)
    ]
    vel_scale = 1.6 if hi else 1.0
    win_t = 0.0
    win_idx = -1
    win_on = True

    sin = math.sin
    cos = math.cos
    pi = math.pi
    ticks_diff = lumitron_run.ticks_diff
    last_ms = ctx.now_ms()
    sim_t = 0.0

    fc1 = 0.35 if hi else 0.55
    fr1 = 0.25 if hi else 0.35
    fc2 = 0.25 if hi else 0.40
    fr2 = 0.32 if hi else 0.50

    while True:
        now = ctx.now_ms()
        dt_ms = ticks_diff(now, last_ms)
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 250:
            dt_ms = 250
        last_ms = now

        mood = ctx.param("mood", "twilight")
        pal = PALETTES.get(mood, PALETTES["twilight"])
        eyes_opt = ctx.param("eyes", "auto")
        show_ff = ctx.param("fireflies", True)
        spd = ctx.param("speed", 1.0)
        if spd < 0.25:
            spd = 0.25
        elif spd > 4.0:
            spd = 4.0

        dt_s = (dt_ms / 1000.0) * spd
        sim_t += dt_s

        # 1. Update tail
        tail_t += dt_s
        if tail_t >= tail_next:
            tail_t = 0.0
            rv = random.random()
            if rv < 0.40:
                tail_mode = 1
                tail_next = random.uniform(3.0, 5.0)
            elif rv < 0.70:
                tail_mode = 2
                tail_next = random.uniform(1.2, 2.0)
            else:
                tail_mode = 0
                tail_next = random.uniform(2.5, 4.5)
                tail_tip = random.choice((-1, 0, 1))
        if tail_mode == 1:
            sw = sin(tail_t * 2.8)
            tail_tip = -1 if sw < -0.30 else (1 if sw > 0.30 else 0)
        elif tail_mode == 2:
            tail_tip = 1 if (int(tail_t * 6.0) & 1) == 0 else -1

        # 2. Update gaze / blink
        gaze_t += dt_s
        if gaze_mode == 0:
            eye_open = 0.0
            if gaze_t >= gaze_next:
                gaze_mode = 1
                gaze_t = 0.0
                auto_eye = EYE_COLORS["gold"] if random.random() < 0.65 else EYE_COLORS["jade"]
        elif gaze_mode == 1:
            eye_open = 1.0 if gaze_t >= 0.40 else gaze_t / 0.40
            if gaze_t >= 1.6:
                gaze_mode = 2
                gaze_t = 0.0
        elif gaze_mode == 2:
            if gaze_t < 0.14:
                eye_open = 0.0
            elif gaze_t < 0.90:
                eye_open = 1.0
            else:
                gaze_mode = 3
                gaze_t = 0.0
        else:
            eye_open = 0.0 if gaze_t >= 0.50 else 1.0 - gaze_t / 0.50
            if gaze_t >= 0.50:
                gaze_mode = 0
                gaze_t = 0.0
                gaze_next = random.uniform(12.0, 22.0)

        # 3. Update ear twitch
        ear_t += dt_s
        if not ear_tw:
            if ear_t >= ear_next:
                ear_tw = True
                ear_t = 0.0
        elif ear_t >= 0.22:
            ear_tw = False
            ear_t = 0.0
            ear_next = random.uniform(6.0, 14.0)

        # 4. Update fireflies
        for ff in ffs:
            ff[8] += dt_s
            if not ff[0]:
                if ff[8] >= ff[7]:
                    ff[0] = True
                    ff[8] = 0.0
                    ff[5] = 0.0
                    ff[6] = random.uniform(4.5, 7.5)
                    ff[1] = random.uniform(1.0, cols - 2.0)
                    ff[2] = random.uniform(fol_start + 0.5, fol_start + (6.0 if hi else 3.0))
                    ff[3] = random.uniform(-0.4, 0.4) * vel_scale
                    ff[4] = random.uniform(0.3, 0.7) * vel_scale
            else:
                ff[5] += dt_s
                ff[1] += (ff[3] + 0.18 * vel_scale * sin(sim_t * 2.0 + ff[6])) * dt_s
                ff[2] += ff[4] * dt_s
                if ff[5] >= ff[6] or ff[2] >= sky_start - 0.5:
                    ff[0] = False
                    ff[8] = 0.0
                    ff[7] = random.uniform(6.0, 14.0)

        # 5. Window toggle
        win_t += dt_s
        if win_t >= (9.0 if hi else 12.0):
            win_t = 0.0
            win_idx = random.randint(0, len(wins) - 1)
            win_on = not win_on

        # --- Render Sky & Cityscape ---
        sky_h, sky_z, moon_c, mist_c = pal[0], pal[1], pal[2], pal[3]
        for r in range(sky_start, rows):
            sr, sg, sb = _lerp(sky_h, sky_z, (r - sky_start) / sky_span)
            o = r * cols * 3
            for _ in range(cols):
                fb[o] = sr
                fb[o + 1] = sg
                fb[o + 2] = sb
                o += 3

        if hi:
            my = rows - 2
            _px(fb, cols, rows, 1, my, moon_c)
            _px(fb, cols, rows, 2, my, _lerp(sky_z, moon_c, 0.55))
            _px(fb, cols, rows, 1, my - 1, _lerp(sky_z, moon_c, 0.40))

            cx0 = int((sim_t * 0.25) % (cols + 6.0) - 3.0)
            cy = rows - 3
            mr, mg, mb = mist_c
            for dx in range(-2, 3):
                cx = cx0 + dx
                if 0 <= cx < cols:
                    w = 0.35 * (1.0 - abs(dx) / 3.0)
                    iw = 1.0 - w
                    o = (cy * cols + cx) * 3
                    fb[o] = int(fb[o] * iw + mr * w)
                    fb[o + 1] = int(fb[o + 1] * iw + mg * w)
                    fb[o + 2] = int(fb[o + 2] * iw + mb * w)

        for col, dh, pidx in blds:
            cr, cg, cb = pal[pidx]
            top = sky_start + dh + 1
            if top > rows:
                top = rows
            for r in range(sky_start, top):
                o = (r * cols + col) * 3
                fb[o] = cr
                fb[o + 1] = cg
                fb[o + 2] = cb

        bc = (sim_t % 1.6) / 1.6
        bi = (sin(bc * pi) ** 6) if bc < 0.50 else 0.0
        bcn_c = _lerp(pal[9], pal[8], bi)
        if hi:
            _px(fb, cols, rows, 4, sky_start + 7, pal[7])
            _px(fb, cols, rows, 4, rows - 1, bcn_c)
            b2c = ((sim_t + 0.75) % 2.2) / 2.2
            b2i = (sin(b2c * pi) ** 6) if b2c < 0.45 else 0.0
            _px(fb, cols, rows, 14, sky_start + 7, _lerp(pal[9], pal[8], b2i))
        else:
            _px(fb, cols, rows, 2, 15, bcn_c)

        win_w, win_c, bld_m = pal[22], pal[23], pal[5]
        for i, w in enumerate(wins):
            wc, wr = w[0], sky_start + w[1]
            if i == win_idx and not win_on:
                _px(fb, cols, rows, wc, wr, bld_m)
            else:
                wb = 0.85 + 0.15 * sin(sim_t * w[3] + w[4])
                base_w = win_c if w[2] else win_w
                _px(fb, cols, rows, wc, wr, (int(base_w[0] * wb), int(base_w[1] * wb), int(base_w[2] * wb)))

        fol_pal = pal[10]
        for dx, dy, fidx, ph in canopy:
            _px(fb, cols, rows, cols - dx, rows - dy, _scale(fol_pal[fidx], 1.0 + 0.12 * sin(sim_t * 1.8 + ph)))

        # --- Render Foliage Canopy ---
        t1 = sim_t * 1.7
        t2 = sim_t * 2.5
        for r in range(fol_start, sky_start):
            rmap = fol_map[r - fol_start]
            r1 = t1 + r * fr1
            r2 = t2 + r * fr2
            o = r * cols * 3
            for c in range(cols):
                bg = fol_pal[rmap[c]]
                ws = 0.12 * sin(r1 + c * fc1) + 0.06 * cos(r2 - c * fc2)
                rv = int(bg[0] * (1.0 + ws * 0.8))
                gv = int(bg[1] * (1.0 + ws))
                bv = int(bg[2] * (1.0 + ws * 1.1))
                fb[o] = 255 if rv > 255 else (0 if rv < 0 else rv)
                fb[o + 1] = 255 if gv > 255 else (0 if gv < 0 else gv)
                fb[o + 2] = 255 if bv > 255 else (0 if bv < 0 else bv)
                o += 3

        if show_ff:
            ff_r, ff_g, ff_b = pal[24]
            for ff in ffs:
                if ff[0]:
                    fx = int(ff[1] + 0.5)
                    fy = int(ff[2] + 0.5)
                    if 0 <= fx < cols and fol_start <= fy < sky_start:
                        fp = 0.6 + 0.4 * sin(ff[5] * 5.0)
                        o = (fy * cols + fx) * 3
                        nr = fb[o] + int(ff_r * fp)
                        ng = fb[o + 1] + int(ff_g * fp)
                        nb = fb[o + 2] + int(ff_b * fp)
                        fb[o] = 255 if nr > 255 else nr
                        fb[o + 1] = 255 if ng > 255 else ng
                        fb[o + 2] = 255 if nb > 255 else nb

        # --- Render Balcony ---
        if hi:
            _render_balcony_hi(fb, cols, rows, pal, sim_t)
        else:
            _render_balcony_lo(fb, cols, rows, pal, sim_t)

        # --- Render Black Cat ---
        breath = 0.5 * (1.0 + sin(sim_t * (2.0 * pi / 3.6)))
        rim_b = _lerp(pal[20], pal[21], breath)
        eye_col = auto_eye if eyes_opt == "auto" else EYE_COLORS.get(eyes_opt, EYE_COLORS["gold"])
        if hi:
            _render_cat_hi(fb, cols, rows, pal, rim_b, eye_open, eye_col, ear_tw, tail_tip)
        else:
            _render_cat_lo(fb, cols, rows, pal, rim_b, eye_open, eye_col, ear_tw, tail_tip)

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
