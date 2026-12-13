"""demo_spinlines.py -- Converging & Rotating Gradient Lines (coordinator scene)."""

import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "SPIN LINES"
BRIGHTNESS = 0.10
FRAME_MS = 25

_LUT_SIZE = 128
_SAT_BOOST = 1.18
_HALF_PI = math.pi * 0.5
_TWO_PI = math.pi * 2.0

# 12 curated palettes, 3 RGB stops each (12 * 9 = 108 bytes), wrapping 0 -> 1 -> 2 -> 0
_PALETTES = (
    b"\x08\x26\x78\x10\x66\xb6\x1a\xa8\xd0"  # 0: Oceanic Twilight
    b"\x37\x10\x7d\x76\x30\xb9\xb2\x58\xeb"  # 1: Lavender Mist
    b"\x0a\x37\x18\x24\x84\x32\x48\xbc\x55"  # 2: Zen Bamboo & Moss
    b"\x73\x16\x2a\xb9\x34\x20\xeb\x62\x26"  # 3: Sunset Mirage
    b"\x06\x34\x4b\x0e\x94\x8a\x2d\xcd\xa2"  # 4: Boreal Aurora
    b"\x69\x19\x34\xb9\x44\x62\xeb\x7a\x7d"  # 5: Rose Gold & Cashmere
    b"\x5f\x26\x0a\xb2\x62\x16\xeb\x98\x23"  # 6: Earthy Sandstone
    b"\x0c\x2d\x62\x26\x69\xa8\x50\xa2\xdc"  # 7: Misty Morning
    b"\x34\x10\x69\x70\x36\xb2\xac\x62\xe6"  # 8: Wisteria Twilight
    b"\x55\x14\x50\xb9\x3a\x3c\x52\xa8\x69"  # 9: Desert Dusk
    b"\x0a\x1a\x5a\x1a\x52\xa5\x41\x98\xe6"  # 10: Moonlit Horizon
    b"\x69\x20\x0c\xaf\x3e\x12\xeb\x76\x16"  # 11: Autumn Hearth
)
_N_PALETTES = 12

_PAL_MAP = {
    "ocean": 0,
    "lavender": 1,
    "bamboo": 2,
    "sunset": 3,
    "aurora": 4,
    "rosegold": 5,
    "sandstone": 6,
    "desert": 9,
}

# Shape codes: 0=crest, 1=linear, 2=inv_linear, 3=inverted
# (vert_dir, vert_focus_frac, vert_shape, spin_dir, horiz_dir, horiz_focus_frac, horiz_shape)
_SUITES = (
    (1.0, -0.60, 0, 1.0, 1.0, 0.60, 0),
    (-1.0, 0.60, 0, -1.0, -1.0, -0.60, 0),
    (1.0, 0.0, 0, -1.0, 1.0, 0.0, 0),
    (-1.0, 0.0, 1, 1.0, -1.0, 0.0, 1),
    (1.0, 0.36, 0, 1.0, -1.0, 0.33, 0),
    (-1.0, -0.36, 0, -1.0, 1.0, -0.33, 0),
    (1.0, 0.0, 3, 1.0, -1.0, 0.0, 3),
    (-1.0, 0.0, 2, -1.0, 1.0, 0.0, 2),
)


def _cosine_ease(t):
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    return 0.5 - 0.5 * math.cos(math.pi * t)


def _dispersion(u, focus, span, shape):
    d = (u - focus) / span
    if d < -1.0:
        d = -1.0
    elif d > 1.0:
        d = 1.0
    if shape == 1:
        return d
    if shape == 2:
        return -d
    if shape == 3:
        return 1.0 - math.cos(d * _HALF_PI)
    return math.cos(d * _HALF_PI)


def _build_pal_lut(pal_idx, out_r, out_g, out_b):
    base = pal_idx * 9
    p = _PALETTES
    for i in range(_LUT_SIZE):
        v = (i / float(_LUT_SIZE)) * 3.0
        s = int(v)
        if s > 2:
            s = 2
        t = 0.5 - 0.5 * math.cos(math.pi * (v - s))
        o0 = base + s * 3
        o1 = base + ((s + 1) % 3) * 3
        r = p[o0] + (p[o1] - p[o0]) * t
        g = p[o0 + 1] + (p[o1 + 1] - p[o0 + 1]) * t
        b = p[o0 + 2] + (p[o1 + 2] - p[o0 + 2]) * t
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        r = lum + (r - lum) * _SAT_BOOST
        g = lum + (g - lum) * _SAT_BOOST
        b = lum + (b - lum) * _SAT_BOOST
        out_r[i] = 0 if r < 0.0 else (255 if r > 255.0 else int(r + 0.5))
        out_g[i] = 0 if g < 0.0 else (255 if g > 255.0 else int(g + 0.5))
        out_b[i] = 0 if b < 0.0 else (255 if b > 255.0 else int(b + 0.5))


def _blend_lut(r1, g1, b1, r2, g2, b2, st_q8, out_r, out_g, out_b):
    if st_q8 <= 0:
        for i in range(_LUT_SIZE):
            out_r[i] = r1[i]
            out_g[i] = g1[i]
            out_b[i] = b1[i]
    elif st_q8 >= 256:
        for i in range(_LUT_SIZE):
            out_r[i] = r2[i]
            out_g[i] = g2[i]
            out_b[i] = b2[i]
    else:
        inv_st = 256 - st_q8
        for i in range(_LUT_SIZE):
            out_r[i] = (r1[i] * inv_st + r2[i] * st_q8 + 128) >> 8
            out_g[i] = (g1[i] * inv_st + g2[i] * st_q8 + 128) >> 8
            out_b[i] = (b1[i] * inv_st + b2[i] * st_q8 + 128) >> 8


def _render_fb(fb, row_p, col_p, lut_r, lut_g, lut_b, cols, rows):
    o = 0
    row = 0
    while row < rows:
        rp = row_p[row]
        col = 0
        while col < cols:
            li = ((rp + col_p[col]) >> 9) & 127
            fb[o] = lut_r[li]
            fb[o + 1] = lut_g[li]
            fb[o + 2] = lut_b[li]
            o += 3
            col += 1
        row += 1


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb

    cx = (cols - 1) * 0.5
    cy = (rows - 1) * 0.5
    col_span = cx if cx > 1.0 else 1.0
    row_span = cy if cy > 1.0 else 1.0

    diag_scale = math.sqrt(cols * cols + rows * rows) / math.sqrt(11.0 * 11.0 + 16.0 * 16.0)
    base_wave = 18.0 * diag_scale

    dx_cols = array("f", (c - cx for c in range(cols)))
    dy_rows = array("f", (r - cy for r in range(rows)))
    row_p = array("i", [0] * rows)
    col_p = array("i", [0] * cols)

    lut1_r = bytearray(_LUT_SIZE)
    lut1_g = bytearray(_LUT_SIZE)
    lut1_b = bytearray(_LUT_SIZE)
    lut2_r = bytearray(_LUT_SIZE)
    lut2_g = bytearray(_LUT_SIZE)
    lut2_b = bytearray(_LUT_SIZE)
    lut_r = bytearray(_LUT_SIZE)
    lut_g = bytearray(_LUT_SIZE)
    lut_b = bytearray(_LUT_SIZE)
    cached_p1 = -1
    cached_p2 = -1
    lut_key = (-1, -1, -1)

    pal_offset = random.randint(0, _N_PALETTES - 1)
    suite_idx = random.randint(0, len(_SUITES) - 1)

    # Stages: 0=v_flow, 1=v_stop, 2=h_spin, 3=h_flow, 4=h_stop, 5=v_spin
    stage = 0
    stage_start = 0.0
    phi_base = 0.0
    angle = 0.0
    spin_start = 0.0
    spin_target = 0.0
    sim_t = 0.0
    prev_motion = ctx.param("motion", "cycle")

    last_ms = ctx.now_ms()
    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0 or dt_ms > 150:
            dt_ms = FRAME_MS

        speed = float(ctx.param("speed", 1.0))
        if speed < 0.25:
            speed = 0.25
        elif speed > 2.5:
            speed = 2.5

        dt_sim = (dt_ms / 1000.0) * speed
        sim_t += dt_sim

        pal_opt = ctx.param("palette", "auto")
        motion = ctx.param("motion", "cycle")
        scale_opt = ctx.param("scale", "medium")

        if scale_opt == "fine":
            inv_wave_q16 = 65536.0 / (base_wave * 0.65)
        elif scale_opt == "wide":
            inv_wave_q16 = 65536.0 / (base_wave * 1.50)
        else:
            inv_wave_q16 = 65536.0 / base_wave

        # Palette selection / smooth 45s auto-cycle
        if pal_opt in _PAL_MAP:
            p1 = _PAL_MAP[pal_opt]
            p2 = p1
            st_q8 = 0
        else:
            cyc = int(sim_t / 45.0) + pal_offset
            p1 = cyc % _N_PALETTES
            p2 = (cyc + 1) % _N_PALETTES
            prog = (sim_t % 45.0) / 45.0
            st_q8 = int(_cosine_ease(prog) * 256.0 + 0.5) if prog > 0.001 else 0

        if p1 != cached_p1:
            _build_pal_lut(p1, lut1_r, lut1_g, lut1_b)
            cached_p1 = p1
        if p2 != cached_p2 and st_q8 > 0:
            _build_pal_lut(p2, lut2_r, lut2_g, lut2_b)
            cached_p2 = p2
        key = (p1, p2, st_q8)
        if key != lut_key:
            _blend_lut(lut1_r, lut1_g, lut1_b, lut2_r, lut2_g, lut2_b, st_q8, lut_r, lut_g, lut_b)
            lut_key = key

        if motion != prev_motion:
            prev_motion = motion
            stage = 0
            stage_start = sim_t
            if motion != "spin":
                angle = 0.0

        suite = _SUITES[suite_idx]
        diff_amp = 0.0
        focus_u = 0.0
        span_u = col_span
        shape = 0
        flow_axis = 0  # 0=none, 1=vertical, 2=horizontal

        if motion == "spin":
            angle = (angle + 0.35 * dt_sim) % _TWO_PI
            phi_base = (phi_base + 0.12 * dt_sim) % 1.0
        elif motion == "flow":
            elapsed = sim_t - stage_start
            if elapsed >= 14.0:
                stage_start = sim_t
                elapsed = 0.0
                suite_idx = (suite_idx + 1) % len(_SUITES)
                suite = _SUITES[suite_idx]
            angle = 0.0
            bell = math.sin(math.pi * (elapsed / 14.0))
            phi_base = (phi_base + 0.50 * suite[0] * bell * dt_sim) % 1.0
            diff_amp = 0.35 * bell
            focus_u = suite[1] * col_span
            span_u = col_span
            shape = suite[2]
            flow_axis = 1
        else:
            # Full 6-stage choreography
            elapsed = sim_t - stage_start
            if stage == 0 and elapsed >= 14.0:
                stage = 1
                stage_start = sim_t
                elapsed = 0.0
            elif stage == 1 and elapsed >= 3.0:
                stage = 2
                stage_start = sim_t
                elapsed = 0.0
                spin_start = 0.0
                spin_target = _HALF_PI * suite[3]
            elif stage == 2 and elapsed >= 5.0:
                stage = 3
                stage_start = sim_t
                elapsed = 0.0
                angle = spin_target
            elif stage == 3 and elapsed >= 14.0:
                stage = 4
                stage_start = sim_t
                elapsed = 0.0
            elif stage == 4 and elapsed >= 3.0:
                stage = 5
                stage_start = sim_t
                elapsed = 0.0
                spin_start = spin_target
                spin_target = 0.0
            elif stage == 5 and elapsed >= 5.0:
                stage = 0
                stage_start = sim_t
                elapsed = 0.0
                angle = 0.0
                suite_idx = (suite_idx + 1) % len(_SUITES)
                suite = _SUITES[suite_idx]

            if stage == 0:
                angle = 0.0
                bell = math.sin(math.pi * min(1.0, elapsed / 14.0))
                phi_base = (phi_base + 0.50 * suite[0] * bell * dt_sim) % 1.0
                diff_amp = 0.35 * bell
                focus_u = suite[1] * col_span
                span_u = col_span
                shape = suite[2]
                flow_axis = 1
            elif stage == 1:
                angle = 0.0
            elif stage == 2:
                ease = _cosine_ease(elapsed / 5.0)
                angle = spin_start + (spin_target - spin_start) * ease
            elif stage == 3:
                angle = spin_target
                bell = math.sin(math.pi * min(1.0, elapsed / 14.0))
                phi_base = (phi_base + 0.50 * suite[4] * bell * dt_sim) % 1.0
                diff_amp = 0.35 * bell
                focus_u = suite[5] * row_span
                span_u = row_span
                shape = suite[6]
                flow_axis = 2
            elif stage == 4:
                angle = spin_target
            else:
                ease = _cosine_ease(elapsed / 5.0)
                angle = spin_start + (spin_target - spin_start) * ease

        base_phase = (phi_base + sim_t * 0.0125) % 1.0

        if diff_amp > 0.0001 and flow_axis == 1:
            for r in range(rows):
                row_p[r] = int(dy_rows[r] * inv_wave_q16)
            for c in range(cols):
                phi = base_phase + diff_amp * _dispersion(dx_cols[c], focus_u, span_u, shape)
                col_p[c] = int(phi * 65536.0)
        elif diff_amp > 0.0001 and flow_axis == 2:
            sin_t = math.sin(angle)
            col_scale = -sin_t * inv_wave_q16
            for c in range(cols):
                col_p[c] = int(dx_cols[c] * col_scale)
            for r in range(rows):
                phi = base_phase + diff_amp * _dispersion(dy_rows[r] * sin_t, focus_u, span_u, shape)
                row_p[r] = int(phi * 65536.0)
        else:
            cos_t = math.cos(angle)
            sin_t = math.sin(angle)
            base_q16 = base_phase * 65536.0
            row_scale = cos_t * inv_wave_q16
            col_scale = -sin_t * inv_wave_q16
            for r in range(rows):
                row_p[r] = int(base_q16 + dy_rows[r] * row_scale)
            for c in range(cols):
                col_p[c] = int(dx_cols[c] * col_scale)

        _render_fb(fb, row_p, col_p, lut_r, lut_g, lut_b, cols, rows)
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
