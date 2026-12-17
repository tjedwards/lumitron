"""demo_newtons_cradle.py -- Multi-Ball Newton's Cradle & Harmonic Wave Engine."""

import math

import lumitron_run

TITLE = "NEWTON'S CRADLE"
BRIGHTNESS = 0.14
FRAME_MS = 25

HDR_PEAK = 170
MODE_DURATION_S = 48.0
PAL_HOLD_S = 24.0
PAL_FADE_S = 3.2
PAL_SLOT_S = PAL_HOLD_S + PAL_FADE_S

_MODES = ("pendulum_wave", "cradle_classic", "coupled_beats", "impulse_cascade")
_PAL_KEYS = ("synthwave", "aurora", "solar", "oceanic", "amethyst", "rainbow", "phosphor")
_RAINBOW_IDX = 5

# Packed per-palette RGB bytes: core(3), trail_right(3), trail_left(3), turnaround(3)
_PAL_RGB = (
    b"\xff\xff\xff\xff\x14\x96\x00\xf0\xff\xaf\x00\xff"  # synthwave
    b"\xf0\xff\xff\x00\xff\x8c\x00\xc3\xff\x96\x3c\xff"  # aurora
    b"\xff\xff\xeb\xff\x96\x00\xff\x37\x0f\xdc\x00\x1e"  # solar
    b"\xe6\xff\xff\x00\xff\xd2\x0a\x82\xff\x46\x00\xdc"  # oceanic
    b"\xff\xf5\xe1\xff\x78\xb4\xaa\x46\xff\xff\xbe\x5a"  # amethyst
    b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff"  # rainbow (dynamic)
    b"\xe1\xff\xe1\x3c\xff\x3c\x1e\xe6\x64\x0a\xaa\x2d"  # phosphor
)
_PAL_DECAY = (0.74, 0.76, 0.72, 0.76, 0.74, 0.75, 0.80)


def _hsv_rgb(h, s, v):
    h6 = (h % 1.0) * 6.0
    hi = int(h6)
    f = h6 - hi
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    if hi == 0:
        return v, t, p
    if hi == 1:
        return q, v, p
    if hi == 2:
        return p, v, t
    if hi == 3:
        return p, q, v
    if hi == 4:
        return t, p, v
    return v, p, q


def _pal_colors(idx):
    o = idx * 12
    p = _PAL_RGB
    return (
        p[o], p[o + 1], p[o + 2],
        p[o + 3], p[o + 4], p[o + 5],
        p[o + 6], p[o + 7], p[o + 8],
        p[o + 9], p[o + 10], p[o + 11],
        _PAL_DECAY[idx],
        idx == _RAINBOW_IDX,
    )


def _sample_palette(pal_opt, pal_t):
    if pal_opt != "cycle":
        for i, k in enumerate(_PAL_KEYS):
            if k == pal_opt:
                return _pal_colors(i)
        return _pal_colors(0)

    slot = int(pal_t // PAL_SLOT_S)
    rem = pal_t - slot * PAL_SLOT_S
    i0 = slot % len(_PAL_KEYS)
    if rem < PAL_HOLD_S:
        return _pal_colors(i0)

    i1 = (i0 + 1) % len(_PAL_KEYS)
    u = (rem - PAL_HOLD_S) / PAL_FADE_S
    ease = 0.5 * (1.0 - math.cos(math.pi * u))
    inv = 1.0 - ease
    a = _pal_colors(i0)
    b = _pal_colors(i1)
    return (
        inv * a[0] + ease * b[0], inv * a[1] + ease * b[1], inv * a[2] + ease * b[2],
        inv * a[3] + ease * b[3], inv * a[4] + ease * b[4], inv * a[5] + ease * b[5],
        inv * a[6] + ease * b[6], inv * a[7] + ease * b[7], inv * a[8] + ease * b[8],
        inv * a[9] + ease * b[9], inv * a[10] + ease * b[10], inv * a[11] + ease * b[11],
        inv * a[12] + ease * b[12],
        b[13] if ease > 0.5 else a[13],
    )


def _decay_fb(fb, decay_u8):
    for i in range(len(fb)):
        v = fb[i]
        if v:
            fb[i] = (v * decay_u8) >> 8


def _eval_mode(mode, t, dt, rows, cx, amp, col_scale, row_scale, omegas, pos, vel, prev_x, reset_vel):
    sin = math.sin
    cos = math.cos
    if mode == "pendulum_wave":
        for r in range(rows):
            w = omegas[r]
            wt = w * t
            p = cx + amp * cos(wt)
            pos[r] = p
            vel[r] = -amp * w * sin(wt)
            prev_x[r] = p
        return

    if mode == "cradle_classic":
        swing_freq = 0.65
        phase = (t * swing_freq * math.pi) % (2.0 * math.pi)
        kick_unit = max(1, int(row_scale + 0.5))
        num_kick = min(rows // 2, ((int(t * swing_freq * 0.5) % 3) + 1) * kick_unit)
        for r in range(rows):
            pos[r] = cx
        if phase < math.pi:
            disp = -amp * sin(phase)
            for r in range(num_kick):
                pos[r] = cx + disp
        else:
            disp = amp * sin(phase - math.pi)
            for r in range(rows - num_kick, rows):
                pos[r] = cx + disp
    elif mode == "coupled_beats":
        inv_rows = math.pi / float(max(1, rows - 1))
        beat_t = 0.28 * t
        carr_t = 2.0 * t
        for r in range(rows):
            k = r * inv_rows
            pos[r] = cx + amp * sin(beat_t + k) * cos(carr_t - k * 0.5)
    else:  # impulse_cascade
        spd = 8.5 * row_scale
        period = (rows - 1) * 2.0 / spd
        tb = t % period
        half = period * 0.5
        pulse_row = tb * spd if tb < half else (rows - 1) - (tb - half) * spd
        sigma = 1.0 * row_scale
        inv_2s2 = -0.5 / (sigma * sigma)
        cutoff = 2.5 * row_scale
        amb_amp = 0.3 * col_scale
        step = 0.3 / row_scale
        p_sin = sin(t * 6.5)
        amb_t = t * 1.2
        exp = math.exp
        for r in range(rows):
            d = r - pulse_row
            if d < 0.0:
                d = -d
            if d < cutoff:
                pos[r] = cx + amp * exp(d * d * inv_2s2) * p_sin
            else:
                pos[r] = cx + amb_amp * sin(amb_t + r * step)

    if reset_vel or dt <= 0.0:
        for r in range(rows):
            prev_x[r] = pos[r]
            vel[r] = 0.0
    else:
        inv_dt = 1.0 / dt
        for r in range(rows):
            cur = pos[r]
            vel[r] = (cur - prev_x[r]) * inv_dt
            prev_x[r] = cur


def _render_balls(fb, cols, rows, pos, vel, inv_vmax, rad, inv_rad, pal, sim_t):
    cr_c, cg_c, cb_c = pal[0], pal[1], pal[2]
    rr_c, rg_c, rb_c = pal[3], pal[4], pal[5]
    lr_c, lg_c, lb_c = pal[6], pal[7], pal[8]
    nr_c, ng_c, nb_c = pal[9], pal[10], pal[11]
    is_rainbow = pal[13]
    inv_rows = 1.0 / float(rows)
    hdr_scale = HDR_PEAK / 255.0
    hdr = []

    for r in range(rows):
        x = pos[r]
        v = vel[r]
        spd = (-v if v < 0.0 else v) * inv_vmax
        if spd > 1.0:
            spd = 1.0

        if is_rainbow:
            bh = r * inv_rows + sim_t * 0.08
            if v >= 0.0:
                dr, dg, db = _hsv_rgb(bh + 0.05, 0.95, 255.0)
            else:
                dr, dg, db = _hsv_rgb(bh + 0.55, 0.95, 255.0)
            nr, ng, nb = _hsv_rgb(bh, 0.85, 210.0)
            cr, cg, cb = 255.0, 255.0, 255.0
        else:
            if v >= 0.0:
                dr, dg, db = rr_c, rg_c, rb_c
            else:
                dr, dg, db = lr_c, lg_c, lb_c
            nr, ng, nb = nr_c, ng_c, nb_c
            cr, cg, cb = cr_c, cg_c, cb_c

        mix = spd * 0.85 + 0.15
        inv_mix = 1.0 - mix
        tr = inv_mix * nr + mix * dr
        tg = inv_mix * ng + mix * dg
        tb = inv_mix * nb + mix * db

        c0 = int(x - rad)
        if c0 < 0:
            c0 = 0
        c1 = int(x + rad) + 1
        if c1 >= cols:
            c1 = cols - 1

        row_off = r * cols
        core_gain = 0.22 + 0.20 * spd

        for col in range(c0, c1 + 1):
            dist = col - x
            if dist < 0.0:
                dist = -dist
            if dist < rad:
                u = 1.0 - dist * inv_rad
                s = u * u * (3.0 - 2.0 * u)
                cf = s * s * s * core_gain
                tf = s * 0.92

                o = (row_off + col) * 3
                dep_r = int(cf * cr + tf * tr)
                dep_g = int(cf * cg + tf * tg)
                dep_b = int(cf * cb + tf * tb)
                if dep_r > 255:
                    dep_r = 255
                if dep_g > 255:
                    dep_g = 255
                if dep_b > 255:
                    dep_b = 255
                if dep_r > fb[o]:
                    fb[o] = dep_r
                if dep_g > fb[o + 1]:
                    fb[o + 1] = dep_g
                if dep_b > fb[o + 2]:
                    fb[o + 2] = dep_b

        if spd > 0.15:
            ci = int(x + 0.5)
            if 0 <= ci < cols:
                g = (0.40 + 0.60 * spd) * hdr_scale
                hdr.append((row_off + ci, int(cr * g), int(cg * g), int(cb * g)))

    return hdr


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb

    col_scale = (cols - 1) / 10.0
    row_scale = (rows - 1) / 15.0
    cycle_period = 88.0 if rows > 20 else 54.0
    base_osc = 16 if rows > 20 else 20

    cx = (cols - 1) * 0.5
    amp = (cols - 1) * 0.46
    rad = 1.20 if cols >= 18 else 1.05
    inv_rad = 1.0 / rad
    omegas = tuple(2.0 * math.pi * ((base_osc + r) / cycle_period) for r in range(rows))
    inv_vmax = 1.0 / max(1.0, amp * omegas[-1])

    pos = [cx] * rows
    vel = [0.0] * rows
    prev_x = [cx] * rows

    ctx.out.hue_guard = True
    ctx.out.clear()

    # Start mid-swing in a sweeping sinusoidal snake wave so frame 0 / thumbnail is iconic
    sim_t = cycle_period * 0.045
    pal_t = 0.0
    mode_t = 0.0

    def _pick_mode(opt, mt):
        if opt == "cycle":
            return _MODES[int(mt // MODE_DURATION_S) % len(_MODES)]
        if opt in _MODES:
            return opt
        return "pendulum_wave"

    cur_mode = _pick_mode(ctx.param("mode", "pendulum_wave"), mode_t)

    # Pre-warm 6 frames so directional comet trails are visible from frame 0
    dt0 = FRAME_MS / 1000.0
    pal0 = _sample_palette(ctx.param("palette", "cycle"), pal_t)
    trails0 = bool(ctx.param("trails", True))
    _eval_mode(cur_mode, sim_t - 6 * dt0, dt0, rows, cx, amp, col_scale, row_scale, omegas, pos, vel, prev_x, True)
    for step in range(5, 0, -1):
        if trails0:
            du8 = int((pal0[12] ** (dt0 * 40.0)) * 256.0 + 0.5)
            _decay_fb(fb, 248 if du8 > 248 else du8)
        else:
            ctx.out.clear()
        _eval_mode(cur_mode, sim_t - step * dt0, dt0, rows, cx, amp, col_scale, row_scale, omegas, pos, vel, prev_x, False)
        _render_balls(fb, cols, rows, pos, vel, inv_vmax, rad, inv_rad, pal0, sim_t - step * dt0)

    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 60:
            dt_ms = 60
        dt_real = dt_ms / 1000.0

        mode_opt = ctx.param("mode", "pendulum_wave")
        pal_opt = ctx.param("palette", "cycle")
        trails = bool(ctx.param("trails", True))
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.1:
            speed = 0.1
        elif speed > 3.0:
            speed = 3.0

        dt_sim = dt_real * speed
        sim_t += dt_sim
        pal_t += dt_real
        mode_t += dt_real

        active_mode = _pick_mode(mode_opt, mode_t)
        reset_vel = active_mode != cur_mode
        cur_mode = active_mode

        pal = _sample_palette(pal_opt, pal_t)

        if trails:
            dt_dec = dt_sim if dt_sim < 0.1 else 0.1
            if dt_dec < 0.005:
                dt_dec = 0.005
            du8 = int((pal[12] ** (dt_dec * 40.0)) * 256.0 + 0.5)
            _decay_fb(fb, 248 if du8 > 248 else du8)
        else:
            ctx.out.clear()

        _eval_mode(cur_mode, sim_t, dt_sim, rows, cx, amp, col_scale, row_scale, omegas, pos, vel, prev_x, reset_vel)
        ctx.out.hdr = _render_balls(fb, cols, rows, pos, vel, inv_vmax, rad, inv_rad, pal, sim_t)

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
