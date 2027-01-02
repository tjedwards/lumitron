"""demo_skycolor.py -- Retro Sunset Beach, Starlit Night & Shimmering Ocean (coordinator scene)."""

import math
import random
from array import array

import lumitron_run

TITLE = "SUNSET BEACH"
BRIGHTNESS = 0.16
FRAME_MS = 25

HDR_MAX = 1023
HDR_PEAK_PWM = 92
DAY_CYCLE_S = 140.0
SKY_REFRESH_S = 0.16
SKY_LUT_SIZE = 64
IS_MICROPYTHON = lumitron_run.IS_MICROPYTHON

SIN_LUT = array("i", [int(round(math.sin(i * 2.0 * math.pi / 256.0) * 256.0)) for i in range(256)])

# 6 sky phases packed into flat bytes (44 bytes each):
# 0..20: 7 RGB triples (sun, halo, cloud_top, cloud_lit, deep, glint, foam)
# 21..23: cloud_vis, star_vis, glint_str (0..100)
# 24..43: 5 gradient stops x 4 bytes (pos_pct, r, g, b)
_PHASE_BYTES = (
    b"\xff\xdc\x5f\xff\x6e\x2d\x7d\x30\x58\xff\xa5\x55\x10\x16\x3a\xff\xd7\x6e\xff\xd2\xaf\x41\x00\x55\x00\xf5\x82\x20\x14\xd7\x44\x2a\x2e\x87\x1e\x52\x4a\x44\x14\x58\x64\x1c\x0e\x3e"  # 0: Golden Sunset
    b"\xff\x82\x50\xd2\x41\x5f\x37\x18\x48\xc3\x55\x73\x0c\x12\x30\xf5\x91\x73\xcd\xaf\xd7\x32\x2a\x37\x00\xaf\x3e\x3a\x16\x76\x24\x52\x32\x3e\x18\x58\x4e\x1a\x12\x42\x64\x0c\x0c\x2a"  # 1: Purple Twilight
    b"\xeb\xf5\xff\x55\x82\xcd\x12\x1c\x38\x55\x76\xaf\x06\x10\x2a\xcd\xe8\xff\x9b\xcd\xeb\x1c\x64\x4e\x00\x24\x38\x6c\x18\x14\x22\x4c\x36\x0c\x14\x34\x50\x08\x0c\x22\x64\x04\x06\x14"  # 2: Starlit Midnight
    b"\xff\xa5\x5c\xe1\x5f\x6e\x3e\x22\x4e\xeb\x82\x73\x0c\x18\x36\xff\xb4\x78\xe1\xc3\xcd\x37\x23\x3c\x00\xcd\x62\x36\x18\x91\x3a\x5c\x34\x4a\x26\x60\x4e\x1e\x1c\x4c\x64\x0e\x14\x36"  # 3: Pre-Dawn Glow
    b"\xff\xf0\x87\xff\x9b\x46\x78\x58\x7d\xff\xc6\x87\x0e\x2a\x4e\xff\xee\x91\xff\xeb\xd2\x44\x00\x55\x00\xfa\xb2\x3a\x16\xdc\x73\x4b\x30\x87\x56\x7d\x4c\x38\x5c\x98\x64\x1a\x3e\x80"  # 4: Golden Sunrise
    b"\xff\xfa\xc8\xaf\xe1\xf5\xcd\xe6\xf5\xff\xfc\xf0\x0c\x44\x76\xff\xfc\xd7\xe1\xfa\xff\x48\x00\x48\x00\xb9\xd7\xd2\x18\x6e\xbc\xda\x34\x36\x94\xd4\x4e\x1e\x6c\xc3\x64\x14\x4a\xa5"  # 5: Coastal Day
)
_N_PHASES = 6

PHASE_MAP = {
    "sunset": 0.0,
    "twilight": 1.0,
    "midnight": 2.0,
    "sunrise": 4.0,
    "day": 5.0,
}


def _lerp_rgb(c1, c2, t):
    return (
        int(c1[0] + (c2[0] - c1[0]) * t + 0.5),
        int(c1[1] + (c2[1] - c1[1]) * t + 0.5),
        int(c1[2] + (c2[2] - c1[2]) * t + 0.5),
    )


def _sample_stops(base, pos100):
    pb = _PHASE_BYTES
    for i in range(4):
        o0 = base + (i << 2)
        o1 = o0 + 4
        p0, p1 = pb[o0], pb[o1]
        if pos100 <= p1:
            t = (pos100 - p0) / (p1 - p0) if p1 > p0 else 0.0
            return (
                int(pb[o0 + 1] + (pb[o1 + 1] - pb[o0 + 1]) * t + 0.5),
                int(pb[o0 + 2] + (pb[o1 + 2] - pb[o0 + 2]) * t + 0.5),
                int(pb[o0 + 3] + (pb[o1 + 3] - pb[o0 + 3]) * t + 0.5),
            )
    o = base + 16
    return (pb[o + 1], pb[o + 2], pb[o + 3])


def _orb_vis(oy, rad):
    low = -rad * 1.15
    if oy <= low:
        return 0.0
    span = rad * 1.65
    if oy >= low + span:
        return 1.0
    u = (oy - low) / span
    return u * u * (3.0 - 2.0 * u)


def _horizon_half_w(oy, rad, px_per_norm):
    r_px = rad * px_per_norm
    if oy < 0.0:
        r_outer = rad * 1.15
        if (-oy) >= r_outer:
            return 0.25
        chord = math.sqrt(max(0.0, r_outer * r_outer - oy * oy)) / r_outer
        return max(0.35, r_px * 1.12 * chord)
    return r_px * (1.12 - 0.14 * min(1.0, oy / 0.70))


def _compute_phase_state(phase_pos, sky_r, sky_g, sky_b, cols, sky_rows, center_x, hi):
    pb = _PHASE_BYTES
    idx0 = int(phase_pos) % _N_PHASES
    idx1 = (idx0 + 1) % _N_PHASES
    frac = phase_pos - int(phase_pos)
    t = 0.5 * (1.0 - math.cos(math.pi * frac))

    b1 = idx0 * 44
    b2 = idx1 * 44
    inv_m = 100.0 / float(SKY_LUT_SIZE - 1)

    for i in range(SKY_LUT_SIZE):
        pos100 = i * inv_m
        r, g, b = _lerp_rgb(_sample_stops(b1 + 24, pos100), _sample_stops(b2 + 24, pos100), t)
        sky_r[i] = r
        sky_g[i] = g
        sky_b[i] = b

    def _c(off):
        o1, o2 = b1 + off, b2 + off
        return (
            int(pb[o1] + (pb[o2] - pb[o1]) * t + 0.5),
            int(pb[o1 + 1] + (pb[o2 + 1] - pb[o1 + 1]) * t + 0.5),
            int(pb[o1 + 2] + (pb[o2 + 2] - pb[o1 + 2]) * t + 0.5),
        )

    day_ang = (phase_pos - 3.35) * (math.pi / 3.0)
    s_sin = math.sin(day_ang)
    s_cos = math.cos(day_ang)

    sun_y = 0.96 * s_sin - 0.24
    moon_y = -0.88 * s_sin - 0.24
    sun_elev = max(0.0, min(1.0, sun_y / 0.72))
    sun_rad = 0.24 - 0.04 * sun_elev
    moon_rad = 0.16

    drift_amp = (cols * 0.14) if hi else (cols * 0.10)
    sun_x = center_x - drift_amp * s_cos
    moon_x = center_x + drift_amp * s_cos

    sun_vis = _orb_vis(sun_y, sun_rad)
    moon_vis = _orb_vis(moon_y, moon_rad)
    if sun_vis > 0.0 and sun_y < 0.42:
        sun_sliced = max(0.0, min(1.0, (0.42 - sun_y) / 0.30))
    else:
        sun_sliced = 0.0

    aspect_x = float(cols) / float(max(1, sky_rows))
    px_per_norm = center_x / max(0.1, 0.5 * aspect_x)
    base_glint = (pb[b1 + 23] + (pb[b2 + 23] - pb[b1 + 23]) * t) * 0.01
    if sun_vis >= moon_vis:
        refl_x = sun_x
        refl_str = base_glint * sun_vis
        refl_half_w = _horizon_half_w(sun_y, sun_rad, px_per_norm)
    else:
        refl_x = moon_x
        refl_str = base_glint * moon_vis
        refl_half_w = _horizon_half_w(moon_y, moon_rad, px_per_norm)

    return (
        sun_x, sun_y, sun_rad, sun_vis, sun_sliced,         # 0..4
        _c(0), _c(3),                                       # 5: sun_col, 6: halo_col
        moon_x, moon_y, moon_rad, moon_vis,                 # 7..10
        _c(6), _c(9),                                       # 11: cloud_top, 12: cloud_lit
        (pb[b1 + 21] + (pb[b2 + 21] - pb[b1 + 21]) * t) * 0.01,  # 13: cloud_vis
        (pb[b1 + 22] + (pb[b2 + 22] - pb[b1 + 22]) * t) * 0.01,  # 14: star_vis
        _c(12), _c(15),                                     # 15: deep_col, 16: glint_col
        refl_str, refl_x, refl_half_w,                      # 17..19
        _c(18),                                             # 20: foam_col
    )


def _render_sky_base(st, sky_r, sky_g, sky_b, base_r, base_g, base_b,
                     cols, sky_rows, horizon, center_x, cx_norm_tbl, sky_norm_tbl,
                     sky_lut_idx_tbl, aspect_x, y_start=0, y_end=None):
    sun_x, sun_y, sun_rad, sun_vis, sun_sliced = st[0], st[1], st[2], st[3], st[4]
    moon_x, moon_y, moon_rad, moon_vis = st[7], st[8], st[9], st[10]
    inv_cx = 1.0 / max(1.0, center_x)
    orbs = []
    if sun_vis > 0.01:
        orbs.append((
            (sun_x - center_x) * inv_cx, sun_y, 1.0 / max(0.05, sun_rad),
            1.0 / max(0.04, (sun_rad * 2.4) ** 2), sun_vis, 3.8 * sun_vis,
            0.52, 0.68, 0.52, 0.70, st[5], st[6], True,
        ))
    if moon_vis > 0.01:
        orbs.append((
            (moon_x - center_x) * inv_cx, moon_y, 1.0 / max(0.05, moon_rad),
            1.0 / max(0.04, (moon_rad * 2.4) ** 2), moon_vis, 3.0 * moon_vis,
            0.42, 0.55, 0.35, 0.75, (235, 245, 255), (85, 130, 210), False,
        ))
    exp = math.exp
    sqrt = math.sqrt
    half_ax = 0.5 * aspect_x
    if y_end is None:
        y_end = sky_rows
    p = y_start * cols
    for si in range(y_start, y_end):
        r_abs = horizon + si
        li = sky_lut_idx_tbl[si]
        br, bg, bb = sky_r[li], sky_g[li], sky_b[li]
        ny = sky_norm_tbl[si]
        for c in range(cols):
            cn = cx_norm_tbl[c]
            pr, pg, pb = float(br), float(bg), float(bb)
            for ox, oy, inv_r, inv_h2, vis, ohdr, hk, hcap, hadd_k, ck, oc, hc, can_slice in orbs:
                dy = ny - oy
                dx = (cn - ox) * half_ax
                d2 = dx * dx + dy * dy
                halo = exp(-d2 * inv_h2) * vis
                if halo > 0.01:
                    h_sdr = halo * hk
                    if h_sdr > hcap:
                        h_sdr = hcap
                    ih = 1.0 - h_sdr
                    h_add = h_sdr + halo * hadd_k
                    pr = pr * ih + hc[0] * h_add
                    pg = pg * ih + hc[1] * h_add
                    pb = pb * ih + hc[2] * h_add
                d = sqrt(d2) * inv_r
                if d < 1.15:
                    if d <= 0.72:
                        core = 1.0
                    else:
                        core = (1.15 - d) / 0.43
                        core = 0.0 if core < 0.0 else core * core * (3.0 - 2.0 * core)
                    sm = 1.0
                    if can_slice and sun_sliced > 0.15 and dy < 0.0 and (r_abs & 1) == 0:
                        sm = 1.0 - sun_sliced * (0.65 * min(1.0, (-dy) * inv_r))
                    gain = core * ohdr * sm
                    ic = 1.0 - core * ck
                    pr = pr * ic + oc[0] * gain
                    pg = pg * ic + oc[1] * gain
                    pb = pb * ic + oc[2] * gain
            ir = int(pr + 0.5)
            ig = int(pg + 0.5)
            ib = int(pb + 0.5)
            base_r[p] = HDR_MAX if ir > HDR_MAX else ir
            base_g[p] = HDR_MAX if ig > HDR_MAX else ig
            base_b[p] = HDR_MAX if ib > HDR_MAX else ib
            p += 1


def _render_ocean_py(par, bufs):
    ocean_rows = par[0]
    ncols = par[1]
    t_swell = par[2]
    t_shear1 = par[3]
    t_shear2 = par[4]
    t_shimmer = par[5]
    surf_phase = par[6]
    center_x_q8 = par[7]
    deep_r = par[8]
    deep_g = par[9]
    deep_b = par[10]
    glint_r = par[11]
    glint_g = par[12]
    glint_b = par[13]
    glint_str = par[14]
    foam_r = par[15]
    foam_g = par[16]
    foam_b = par[17]
    horiz_w_q8 = par[18]

    row_tbl = bufs[0]
    col_tbl = bufs[1]
    sky_r = bufs[2]
    sky_g = bufs[3]
    sky_b = bufs[4]
    sin_lut = bufs[5]
    fb = bufs[6]
    hdr_buf = bufs[7]
    hdr_peak = HDR_PEAK_PWM
    ho = 0

    r = 0
    while r < ocean_rows:
        rb = r * 8
        prox_q8 = row_tbl[rb]
        fres_q8 = row_tbl[rb + 1]
        inv_fres = 256 - fres_q8
        width_q8 = (horiz_w_q8 * row_tbl[rb + 2]) >> 8
        if width_q8 < 64:
            width_q8 = 64
        gain_q8 = row_tbl[rb + 3]
        shear_amp = row_tbl[rb + 4]
        ph_a = row_tbl[rb + 5]
        ph_b = row_tbl[rb + 6]
        shore_q8 = row_tbl[rb + 7]

        sa = sin_lut[(ph_a + t_shear1) & 255]
        sb = sin_lut[(ph_b - t_shear2) & 255]
        row_cx_q8 = center_x_q8 + ((((sa * 165 + sb * 91) >> 8) * shear_amp) >> 8)

        sh_wave = sin_lut[(ph_b + t_shimmer) & 255]
        swell_ph = ((r * 28) + t_swell) & 255
        sw_val = sin_lut[swell_ph]
        trough_depth = (prox_q8 * 245) >> 8
        mod_raw = 256 - (((256 - sh_wave) * trough_depth) >> 9)
        row_shim = (mod_raw * (224 + ((sw_val * 32) >> 8))) >> 8
        if row_shim < 0:
            row_shim = 0
        elif row_shim > 256:
            row_shim = 256

        surf_reach = 0
        if shore_q8 > 0:
            sv = sin_lut[surf_phase & 255]
            surf_reach = ((sv + 256) * shore_q8) >> 9

        row_col_str = (((glint_str * gain_q8) >> 8) * row_shim) >> 8
        row_off = r * ncols
        o = row_off * 3

        c = 0
        while c < ncols:
            cb = c * 2
            a_sw = (swell_ph - col_tbl[cb]) & 255
            s_sw = sin_lut[a_sw]
            c_sw = sin_lut[(a_sw + 64) & 255]
            tilt = (c_sw * (36 + ((prox_q8 * 100) >> 8))) >> 8

            li = ((prox_q8 + (tilt >> 2)) * 63) >> 8
            if li < 0:
                li = 0
            elif li > 63:
                li = 63

            rr = (deep_r * inv_fres + sky_r[li] * fres_q8) >> 8
            rg = (deep_g * inv_fres + sky_g[li] * fres_q8) >> 8
            rb_v = (deep_b * inv_fres + sky_b[li] * fres_q8) >> 8

            if s_sw > 40:
                sw_hi = ((s_sw - 40) * prox_q8 * 28) >> 16
                if sw_hi > 45:
                    sw_hi = 45
                isw = 256 - sw_hi
                rr = (rr * isw + foam_r * sw_hi) >> 8
                rg = (rg * isw + foam_g * sw_hi) >> 8
                rb_v = (rb_v * isw + foam_b * sw_hi) >> 8

            if row_col_str > 4:
                dx = (c << 8) - row_cx_q8
                if dx < 0:
                    dx = -dx
                if dx < width_q8:
                    u = 256 - ((dx << 8) // width_q8)
                    u_flat = (u * 3) >> 1
                    if u_flat > 256:
                        u_flat = 256
                    u_sharp = (u * u) >> 8
                    prof = (u_flat * (256 - prox_q8) + u_sharp * prox_q8) >> 8
                    x_rip = sin_lut[(col_tbl[cb + 1] + ph_a - t_shimmer) & 255]
                    shard_depth = (prox_q8 * 150) >> 8
                    shard_mod = 256 - (((256 - x_rip) * shard_depth) >> 9)
                    gm = (((row_col_str * prof) >> 8) * shard_mod) >> 8
                    if gm > 2:
                        rr += (glint_r * gm * 18) >> 10
                        rg += (glint_g * gm * 18) >> 10
                        rb_v += (glint_b * gm * 18) >> 10

            if surf_reach > 0:
                x_edge = sin_lut[(col_tbl[cb + 1] + t_shear2) & 255]
                edge = surf_reach + (x_edge >> 4)
                if edge > 185:
                    foam_m = edge - 150
                    if foam_m > 180:
                        foam_m = 180
                    ifm = 256 - foam_m
                    rr = ((rr * ifm + foam_r * foam_m) >> 8) + ((foam_r * foam_m) >> 11)
                    rg = ((rg * ifm + foam_g * foam_m) >> 8) + ((foam_g * foam_m) >> 11)
                    rb_v = ((rb_v * ifm + foam_b * foam_m) >> 8) + ((foam_b * foam_m) >> 11)
                elif r == 0:
                    rr = (rr * 175) >> 8
                    rg = (rg * 165) >> 8
                    rb_v = (rb_v * 155) >> 8

            if rr > 255 or rg > 255 or rb_v > 255:
                if rr > HDR_MAX:
                    rr = HDR_MAX
                if rg > HDR_MAX:
                    rg = HDR_MAX
                if rb_v > HDR_MAX:
                    rb_v = HDR_MAX
                hdr_buf[ho] = row_off + c
                hdr_buf[ho + 1] = (rr * hdr_peak) >> 10
                hdr_buf[ho + 2] = (rg * hdr_peak) >> 10
                hdr_buf[ho + 3] = (rb_v * hdr_peak) >> 10
                ho += 4
                fb[o] = 255 if rr > 255 else rr
                fb[o + 1] = 255 if rg > 255 else rg
                fb[o + 2] = 255 if rb_v > 255 else rb_v
            else:
                fb[o] = rr
                fb[o + 1] = rg
                fb[o + 2] = rb_v
            o += 3
            c += 1
        r += 1
    return ho >> 2


def _build_ocean():
    if not IS_MICROPYTHON:
        return _render_ocean_py, "python"
    try:
        import micropython

        @micropython.viper
        def _render_ocean_viper(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821
            ocean_rows = int(par[0])
            ncols = int(par[1])
            row_tbl = ptr32(bufs[0])  # noqa: F821
            col_tbl = ptr32(bufs[1])  # noqa: F821
            sky_r = ptr8(bufs[2])  # noqa: F821
            sky_g = ptr8(bufs[3])  # noqa: F821
            sky_b = ptr8(bufs[4])  # noqa: F821
            sin_lut = ptr32(bufs[5])  # noqa: F821
            fb = ptr8(bufs[6])  # noqa: F821
            hdr_buf = ptr16(bufs[7])  # noqa: F821
            ho = 0
            r = 0
            while r < ocean_rows:
                rb = r * 8
                prox_q8 = int(row_tbl[rb])
                fres_q8 = int(row_tbl[rb + 1])
                inv_fres = 256 - fres_q8
                width_q8 = (int(par[18]) * int(row_tbl[rb + 2])) >> 8
                if width_q8 < 64:
                    width_q8 = 64
                ph_a = int(row_tbl[rb + 5])
                ph_b = int(row_tbl[rb + 6])
                shore_q8 = int(row_tbl[rb + 7])

                sa = int(sin_lut[(ph_a + int(par[3])) & 255])
                sb = int(sin_lut[(ph_b - int(par[4])) & 255])
                row_cx_q8 = int(par[7]) + ((((sa * 165 + sb * 91) >> 8) * int(row_tbl[rb + 4])) >> 8)

                sh_wave = int(sin_lut[(ph_b + int(par[5])) & 255])
                swell_ph = ((r * 28) + int(par[2])) & 255
                sw_val = int(sin_lut[swell_ph])
                trough_depth = (prox_q8 * 245) >> 8
                mod_raw = 256 - (((256 - sh_wave) * trough_depth) >> 9)
                row_shim = (mod_raw * (224 + ((sw_val * 32) >> 8))) >> 8
                if row_shim < 0:
                    row_shim = 0
                elif row_shim > 256:
                    row_shim = 256

                surf_reach = 0
                if shore_q8 > 0:
                    sv = int(sin_lut[int(par[6]) & 255])
                    surf_reach = ((sv + 256) * shore_q8) >> 9

                row_col_str = (((int(par[14]) * int(row_tbl[rb + 3])) >> 8) * row_shim) >> 8
                row_off = r * ncols
                o = row_off * 3

                c = 0
                while c < ncols:
                    cb = c * 2
                    a_sw = (swell_ph - int(col_tbl[cb])) & 255
                    s_sw = int(sin_lut[a_sw])
                    c_sw = int(sin_lut[(a_sw + 64) & 255])
                    tilt = (c_sw * (36 + ((prox_q8 * 100) >> 8))) >> 8

                    li = ((prox_q8 + (tilt >> 2)) * 63) >> 8
                    if li < 0:
                        li = 0
                    elif li > 63:
                        li = 63

                    rr = (int(par[8]) * inv_fres + int(sky_r[li]) * fres_q8) >> 8
                    rg = (int(par[9]) * inv_fres + int(sky_g[li]) * fres_q8) >> 8
                    rb_v = (int(par[10]) * inv_fres + int(sky_b[li]) * fres_q8) >> 8

                    if s_sw > 40:
                        sw_hi = ((s_sw - 40) * prox_q8 * 28) >> 16
                        if sw_hi > 45:
                            sw_hi = 45
                        isw = 256 - sw_hi
                        rr = (rr * isw + int(par[15]) * sw_hi) >> 8
                        rg = (rg * isw + int(par[16]) * sw_hi) >> 8
                        rb_v = (rb_v * isw + int(par[17]) * sw_hi) >> 8

                    if row_col_str > 4:
                        dx = (c << 8) - row_cx_q8
                        if dx < 0:
                            dx = -dx
                        if dx < width_q8:
                            u = 256 - ((dx << 8) // width_q8)
                            u_flat = (u * 3) >> 1
                            if u_flat > 256:
                                u_flat = 256
                            u_sharp = (u * u) >> 8
                            prof = (u_flat * (256 - prox_q8) + u_sharp * prox_q8) >> 8
                            x_rip = int(sin_lut[(int(col_tbl[cb + 1]) + ph_a - int(par[5])) & 255])
                            shard_depth = (prox_q8 * 150) >> 8
                            shard_mod = 256 - (((256 - x_rip) * shard_depth) >> 9)
                            gm = (((row_col_str * prof) >> 8) * shard_mod) >> 8
                            if gm > 2:
                                rr += (int(par[11]) * gm * 18) >> 10
                                rg += (int(par[12]) * gm * 18) >> 10
                                rb_v += (int(par[13]) * gm * 18) >> 10

                    if surf_reach > 0:
                        x_edge = int(sin_lut[(int(col_tbl[cb + 1]) + int(par[4])) & 255])
                        edge = surf_reach + (x_edge >> 4)
                        if edge > 185:
                            foam_m = edge - 150
                            if foam_m > 180:
                                foam_m = 180
                            ifm = 256 - foam_m
                            rr = ((rr * ifm + int(par[15]) * foam_m) >> 8) + ((int(par[15]) * foam_m) >> 11)
                            rg = ((rg * ifm + int(par[16]) * foam_m) >> 8) + ((int(par[16]) * foam_m) >> 11)
                            rb_v = ((rb_v * ifm + int(par[17]) * foam_m) >> 8) + ((int(par[17]) * foam_m) >> 11)
                        elif r == 0:
                            rr = (rr * 175) >> 8
                            rg = (rg * 165) >> 8
                            rb_v = (rb_v * 155) >> 8

                    is_hdr = 0
                    if rr > 255:
                        is_hdr = 1
                    if rg > 255:
                        is_hdr = 1
                    if rb_v > 255:
                        is_hdr = 1
                    if is_hdr != 0:
                        if rr > 1023:
                            rr = 1023
                        if rg > 1023:
                            rg = 1023
                        if rb_v > 1023:
                            rb_v = 1023
                        hdr_buf[ho] = row_off + c
                        hdr_buf[ho + 1] = (rr * 92) >> 10
                        hdr_buf[ho + 2] = (rg * 92) >> 10
                        hdr_buf[ho + 3] = (rb_v * 92) >> 10
                        ho += 4
                        if rr > 255:
                            fb[o] = 255
                        else:
                            fb[o] = rr
                        if rg > 255:
                            fb[o + 1] = 255
                        else:
                            fb[o + 1] = rg
                        if rb_v > 255:
                            fb[o + 2] = 255
                        else:
                            fb[o + 2] = rb_v
                    else:
                        fb[o] = rr
                        fb[o + 1] = rg
                        fb[o + 2] = rb_v
                    o += 3
                    c += 1
                r += 1
            return ho >> 2

        # Self-test against pure-Python kernel (covers swells, glints, HDR, foam, r==0 shore)
        tr, tc = 4, 6
        rt = array("i", [
            256, 87, 338, 41, 538, 19, 71, 255,
            171, 133, 310, 120, 320, 116, 228, 170,
            85, 179, 283, 190, 140, 213, 129, 0,
            0, 225, 256, 256, 0, 54, 30, 0,
        ])
        ct = array("i", [c * 7 for c in range(tc * 2)])
        sr = bytearray([(i * 4) & 255 for i in range(64)])
        sg = bytearray([(i * 3 + 20) & 255 for i in range(64)])
        sb = bytearray([(i * 2 + 60) & 255 for i in range(64)])
        tp = array("i", [tr, tc, 33, 77, 111, 190, 64, 640, 16, 22, 58, 255, 215, 110, 220, 255, 210, 175, 512])
        fv, fp = bytearray(tr * tc * 3), bytearray(tr * tc * 3)
        hv, hp = array("H", [0] * (tr * tc * 4)), array("H", [0] * (tr * tc * 4))
        nv = _render_ocean_viper(tp, (rt, ct, sr, sg, sb, SIN_LUT, fv, hv))
        np_ = _render_ocean_py(tp, (rt, ct, sr, sg, sb, SIN_LUT, fp, hp))
        if nv != np_ or fv != fp or hv[:nv * 4] != hp[:np_ * 4]:
            raise ValueError("skycolor ocean self-test mismatch")
        return _render_ocean_viper, "viper"
    except Exception as e:
        print("[demo_skycolor] viper ocean unavailable (%s); using Python" % e)
        return _render_ocean_py, "python"


def _composite_sky_py(par, bufs):
    sky_px = par[0]
    base_p_off = par[1]
    hdr_peak = par[2]
    base_r, base_g, base_b, fb, hdr_buf = bufs
    o = base_p_off * 3
    ho = 0
    for p in range(sky_px):
        rr = base_r[p]
        rg = base_g[p]
        rb = base_b[p]
        if rr > 255 or rg > 255 or rb > 255:
            hdr_buf[ho] = base_p_off + p
            hdr_buf[ho + 1] = (rr * hdr_peak) >> 10
            hdr_buf[ho + 2] = (rg * hdr_peak) >> 10
            hdr_buf[ho + 3] = (rb * hdr_peak) >> 10
            ho += 4
            fb[o] = 255 if rr > 255 else rr
            fb[o + 1] = 255 if rg > 255 else rg
            fb[o + 2] = 255 if rb > 255 else rb
        else:
            fb[o] = rr
            fb[o + 1] = rg
            fb[o + 2] = rb
        o += 3
    return ho >> 2


def _build_sky():
    if not IS_MICROPYTHON:
        return _composite_sky_py
    try:
        import micropython

        @micropython.viper
        def _composite_sky_viper(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821
            sky_px = int(par[0])
            base_p_off = int(par[1])
            hdr_peak = int(par[2])
            base_r = ptr16(bufs[0])  # noqa: F821
            base_g = ptr16(bufs[1])  # noqa: F821
            base_b = ptr16(bufs[2])  # noqa: F821
            fb = ptr8(bufs[3])  # noqa: F821
            hdr_buf = ptr16(bufs[4])  # noqa: F821
            o = base_p_off * 3
            ho = 0
            p = 0
            while p < sky_px:
                rr = int(base_r[p])
                rg = int(base_g[p])
                rb = int(base_b[p])
                is_h = 0
                if rr > 255:
                    is_h = 1
                if rg > 255:
                    is_h = 1
                if rb > 255:
                    is_h = 1
                if is_h != 0:
                    hdr_buf[ho] = base_p_off + p
                    hdr_buf[ho + 1] = (rr * hdr_peak) >> 10
                    hdr_buf[ho + 2] = (rg * hdr_peak) >> 10
                    hdr_buf[ho + 3] = (rb * hdr_peak) >> 10
                    ho += 4
                    if rr > 255:
                        fb[o] = 255
                    else:
                        fb[o] = rr
                    if rg > 255:
                        fb[o + 1] = 255
                    else:
                        fb[o + 1] = rg
                    if rb > 255:
                        fb[o + 2] = 255
                    else:
                        fb[o + 2] = rb
                else:
                    fb[o] = rr
                    fb[o + 1] = rg
                    fb[o + 2] = rb
                o += 3
                p += 1
            return ho >> 2

        br = array("H", (10, 300, 120, 900))
        bg = array("H", (20, 100, 400, 500))
        bb = array("H", (30, 50, 200, 1023))
        fv, fp = bytearray(18), bytearray(18)
        hv, hp = array("H", (0,) * 16), array("H", (0,) * 16)
        tp = array("i", (4, 2, HDR_PEAK_PWM))
        nv = _composite_sky_viper(tp, (br, bg, bb, fv, hv))
        np_ = _composite_sky_py(tp, (br, bg, bb, fp, hp))
        if nv != np_ or fv != fp or hv[:nv * 4] != hp[:np_ * 4]:
            raise ValueError()
        return _composite_sky_viper
    except Exception as e:
        print("[demo_skycolor] viper sky:", e)
        return _composite_sky_py


_render_ocean, KERNEL_NAME = _build_ocean()
_composite_sky_base = _build_sky()


def _composite_sky(st, base_r, base_g, base_b, stars, clouds, show_clouds, meteor,
                   sim_t, cols, rows, horizon, fb, hdr, sky_par, hdr_buf):
    hdr_peak = HDR_PEAK_PWM
    hn = _composite_sky_base(sky_par, (base_r, base_g, base_b, fb, hdr_buf))
    if hn:
        j = 0
        end = hn << 2
        while j < end:
            hdr.append((hdr_buf[j], hdr_buf[j + 1], hdr_buf[j + 2], hdr_buf[j + 3]))
            j += 4

    star_vis = st[14]
    if star_vis > 0.03:
        sin_lut = SIN_LUT
        st_q8 = int(star_vis * 256.0 + 0.5)
        t_q4 = int(sim_t * 16.0) & 65535
        for sx, sy, ph, spd_q4, sr, sg, sb in stars:
            tw = sin_lut[(ph + ((t_q4 * spd_q4) >> 8)) & 255]
            gain_q8 = ((220 + ((tw * 290) >> 8)) * st_q8) >> 8
            if gain_q8 > 16:
                sp = (sy - horizon) * cols + sx
                rr = base_r[sp] + ((sr * gain_q8) >> 8)
                rg = base_g[sp] + ((sg * gain_q8) >> 8)
                rb = base_b[sp] + ((sb * gain_q8) >> 8)
                if rr > HDR_MAX:
                    rr = HDR_MAX
                if rg > HDR_MAX:
                    rg = HDR_MAX
                if rb > HDR_MAX:
                    rb = HDR_MAX
                px = sy * cols + sx
                o = px * 3
                fb[o] = 255 if rr > 255 else rr
                fb[o + 1] = 255 if rg > 255 else rg
                fb[o + 2] = 255 if rb > 255 else rb
                if rr > 255 or rg > 255 or rb > 255:
                    hdr.append((px, (rr * hdr_peak) >> 10, (rg * hdr_peak) >> 10, (rb * hdr_peak) >> 10))

    c_vis = st[13]
    if show_clouds and c_vis > 0.05:
        ct_r, ct_g, ct_b = st[11]
        cl_r, cl_g, cl_b = st[12]
        vis_q8 = int(c_vis * 200.0)
        for cx, cy, rx, ry, _ in clouds:
            x0 = int(cx - rx - 1.0)
            if x0 < 0:
                x0 = 0
            x1 = int(cx + rx + 1.0)
            if x1 >= cols:
                x1 = cols - 1
            y0 = int(cy - ry - 1.0)
            if y0 <= horizon:
                y0 = horizon + 1
            y1 = int(cy + ry + 1.0)
            if y1 >= rows:
                y1 = rows - 1
            cx_q8 = int(cx * 256.0 + 0.5)
            cy_q8 = int(cy * 256.0 + 0.5)
            inv_rx_q8 = int(256.0 / rx + 0.5)
            inv_ry_q8 = int(256.0 / ry + 0.5)
            for y in range(y0, y1 + 1):
                ny_q8 = (((y << 8) - cy_q8) * inv_ry_q8) >> 8
                ny2_q8 = (ny_q8 * ny_q8) >> 8
                if ny2_q8 >= 256:
                    continue
                under = 128 - ((ny_q8 * 166) >> 8)
                if under < 0:
                    under = 0
                elif under > 256:
                    under = 256
                i_u = 256 - under
                cr_c = (ct_r * i_u + cl_r * under) >> 8
                cg_c = (ct_g * i_u + cl_g * under) >> 8
                cb_c = (ct_b * i_u + cl_b * under) >> 8
                sp_row = (y - horizon) * cols
                px_row = y * cols
                for x in range(x0, x1 + 1):
                    nx_q8 = (((x << 8) - cx_q8) * inv_rx_q8) >> 8
                    d2_q8 = ((nx_q8 * nx_q8) >> 8) + ny2_q8
                    if d2_q8 < 256:
                        w = ((256 - d2_q8) * vis_q8) >> 8
                        if w > 8:
                            sp = sp_row + x
                            br0, bg0, bb0 = base_r[sp], base_g[sp], base_b[sp]
                            if br0 > 320 or bg0 > 320 or bb0 > 320:
                                w = w >> 1
                            iw = 256 - w
                            rr = (br0 * iw + cr_c * w) >> 8
                            rg = (bg0 * iw + cg_c * w) >> 8
                            rb = (bb0 * iw + cb_c * w) >> 8
                            o = (px_row + x) * 3
                            fb[o] = 255 if rr > 255 else rr
                            fb[o + 1] = 255 if rg > 255 else rg
                            fb[o + 2] = 255 if rb > 255 else rb

    if meteor[0] > 0.0:
        mx, my, mvx, mvy = meteor[1], meteor[2], meteor[3], meteor[4]
        for k in range(4):
            px_c = int(mx - mvx * k * 0.045 + 0.5)
            py_c = int(my - mvy * k * 0.045 + 0.5)
            if 0 <= px_c < cols and horizon + 1 <= py_c < rows:
                hdr_v = 920 - k * 210
                px = py_c * cols + px_c
                o = px * 3
                s_add = 255 if hdr_v > 255 else hdr_v
                nr = fb[o] + s_add
                ng = fb[o + 1] + s_add
                nbv = fb[o + 2] + s_add
                fb[o] = 255 if nr > 255 else nr
                fb[o + 1] = 255 if ng > 255 else ng
                fb[o + 2] = 255 if nbv > 255 else nbv
                hp = (hdr_v * hdr_peak) >> 10
                hp_b = ((HDR_MAX if hdr_v + 80 > HDR_MAX else hdr_v + 80) * hdr_peak) >> 10
                hdr.append((px, hp, hp, hp_b))


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    horizon = rows // 2
    sky_rows = rows - horizon
    ocean_rows = horizon
    sky_px = sky_rows * cols
    center_x = (cols - 1) * 0.5
    hi = (cols >= 18 and rows >= 24) or (cols * rows >= 400)

    sky_r = bytearray(SKY_LUT_SIZE)
    sky_g = bytearray(SKY_LUT_SIZE)
    sky_b = bytearray(SKY_LUT_SIZE)
    base_r = array("H", [0] * sky_px)
    base_g = array("H", [0] * sky_px)
    base_b = array("H", [0] * sky_px)
    stg_sky_r = bytearray(SKY_LUT_SIZE)
    stg_sky_g = bytearray(SKY_LUT_SIZE)
    stg_sky_b = bytearray(SKY_LUT_SIZE)
    stg_base_r = array("H", [0] * sky_px)
    stg_base_g = array("H", [0] * sky_px)
    stg_base_b = array("H", [0] * sky_px)

    inv_cx = 1.0 / max(1.0, center_x)
    cx_norm_tbl = tuple((c - center_x) * inv_cx for c in range(cols))
    rad_to_u8 = 256.0 / (2.0 * math.pi)
    col_tbl = array("i", [0] * (cols * 2))
    for c in range(cols):
        cn = cx_norm_tbl[c]
        col_tbl[c * 2] = int(round(0.75 * (cn * cn) * rad_to_u8))
        col_tbl[c * 2 + 1] = (c * 43) & 255

    sky_denom = float(max(1, sky_rows - 1))
    sky_norm_tbl = tuple((r - horizon) / sky_denom for r in range(horizon, rows))
    sky_lut_idx_tbl = tuple(
        max(0, min(SKY_LUT_SIZE - 1, int(ns * (SKY_LUT_SIZE - 1) + 0.5)))
        for ns in sky_norm_tbl
    )
    aspect_x = float(cols) / float(max(1, sky_rows))

    ocean_denom = float(max(1, ocean_rows - 1))
    shore_rows = 3 if hi else 2
    row_tbl = array("i", [0] * (ocean_rows * 8))
    for r in range(ocean_rows):
        prox = (ocean_rows - 1 - r) / ocean_denom
        hdist = r / ocean_denom
        fresnel = 0.34 + 0.54 * hdist
        width_mul = 1.0 + 0.32 * prox
        col_gain = (1.0 - 0.62 * (prox ** 1.15)) if r > 0 else 0.16
        shear_cols = (2.1 * (prox ** 1.25)) * (1.0 if hi else 0.65)
        shore_w = int(round((1.0 - r / float(shore_rows)) * 255.0)) if r < shore_rows else 0
        rb = r * 8
        row_tbl[rb] = int(round(prox * 256.0))
        row_tbl[rb + 1] = int(round(fresnel * 256.0))
        row_tbl[rb + 2] = int(round(width_mul * 256.0))
        row_tbl[rb + 3] = int(round(col_gain * 256.0))
        row_tbl[rb + 4] = int(round(shear_cols * 256.0))
        row_tbl[rb + 5] = (r * 97 + 19) & 255
        row_tbl[rb + 6] = (r * 157 + 71) & 255
        row_tbl[rb + 7] = shore_w

    ocean_params = array("i", [0] * 19)
    ocean_params[0] = ocean_rows
    ocean_params[1] = cols
    sky_params = array("i", [sky_px, horizon * cols, HDR_PEAK_PWM])
    hdr_buf = array("H", [0] * (max(ocean_rows, sky_rows) * cols * 4))
    ocean_bufs = (row_tbl, col_tbl, sky_r, sky_g, sky_b, SIN_LUT, fb, hdr_buf)
    ocean_bufs_stg = (row_tbl, col_tbl, stg_sky_r, stg_sky_g, stg_sky_b, SIN_LUT, fb, hdr_buf)
    render_ocean = _render_ocean

    # Stars
    n_stars = 18 if hi else 7
    stars = []
    used = set()
    y_min = horizon + max(2, sky_rows // 4)
    tries = 0
    while len(stars) < n_stars and tries < 200:
        tries += 1
        sx = random.randint(0, cols - 1)
        sy = random.randint(y_min, rows - 1)
        if (sx, sy) in used:
            continue
        used.add((sx, sy))
        tint = random.choice(((255, 255, 255), (210, 232, 255), (255, 240, 210)))
        stars.append((sx, sy, random.randint(0, 255), int(round(random.uniform(0.7, 1.8) * 640.0)),
                      tint[0], tint[1], tint[2]))

    # Drifting clouds
    if hi:
        clouds = [
            [random.uniform(0, cols), horizon + sky_rows * 0.72, 3.6, 1.5, 0.16],
            [random.uniform(0, cols), horizon + sky_rows * 0.48, 2.9, 1.2, 0.11],
            [random.uniform(0, cols), horizon + sky_rows * 0.85, 2.5, 1.1, 0.21],
        ]
    else:
        clouds = [
            [random.uniform(0, cols), horizon + sky_rows * 0.68, 2.2, 1.0, 0.13],
        ]

    meteor = [0.0, 0.0, 0.0, 0.0, 0.0]
    next_meteor_s = random.uniform(6.0, 12.0)

    ticks_diff = lumitron_run.ticks_diff
    last_ms = ctx.now_ms()
    sim_t = 0.0
    sky_t = 0.0             # the day cycle's own clock ("sky_speed"); waves, clouds and meteors use sim_t
    sky_accum = SKY_REFRESH_S
    last_phase_opt = None
    st = None
    nxt_st = None
    stg_row = sky_rows
    # Start auto cycle right entering Golden Sunset (phase ~5.82 -> 0.0..0.16 in first 8s)
    auto_offset_s = DAY_CYCLE_S * (5.82 / _N_PHASES)

    while True:
        now = ctx.now_ms()
        dt_ms = ticks_diff(now, last_ms)
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 250:
            dt_ms = 250
        last_ms = now

        phase_opt = ctx.param("phase", "auto")
        show_clouds = ctx.param("clouds", True)
        show_meteors = ctx.param("meteors", True)
        spd = ctx.param("speed", 1.0)
        if spd < 0.1:
            spd = 0.1
        elif spd > 4.0:
            spd = 4.0

        sky_spd = ctx.param("sky_speed", 1.0)
        if sky_spd < 0.1:
            sky_spd = 0.1
        elif sky_spd > 4.0:
            sky_spd = 4.0

        dt_s = (dt_ms / 1000.0) * spd
        sky_dt = (dt_ms / 1000.0) * sky_spd
        sim_t += dt_s
        sky_t += sky_dt
        sky_accum += sky_dt

        locked = PHASE_MAP.get(phase_opt)
        if st is None or phase_opt != last_phase_opt:
            last_phase_opt = phase_opt
            sky_accum = 0.0
            stg_row = sky_rows
            nxt_st = None
            if locked is not None:
                phase_pos = locked
            else:
                day_s = (sky_t + auto_offset_s) % DAY_CYCLE_S
                phase_pos = (day_s / DAY_CYCLE_S) * _N_PHASES
            st = _compute_phase_state(phase_pos, sky_r, sky_g, sky_b, cols, sky_rows, center_x, hi)
            _render_sky_base(
                st, sky_r, sky_g, sky_b, base_r, base_g, base_b,
                cols, sky_rows, horizon, center_x, cx_norm_tbl, sky_norm_tbl,
                sky_lut_idx_tbl, aspect_x,
            )
        elif locked is None:
            if stg_row >= sky_rows and sky_accum >= SKY_REFRESH_S:
                sky_accum = 0.0
                day_s = (sky_t + auto_offset_s) % DAY_CYCLE_S
                phase_pos = (day_s / DAY_CYCLE_S) * _N_PHASES
                nxt_st = _compute_phase_state(
                    phase_pos, stg_sky_r, stg_sky_g, stg_sky_b, cols, sky_rows, center_x, hi
                )
                stg_row = 0
            elif stg_row < sky_rows:
                y_end = stg_row + 4
                if y_end > sky_rows:
                    y_end = sky_rows
                _render_sky_base(
                    nxt_st, stg_sky_r, stg_sky_g, stg_sky_b, stg_base_r, stg_base_g, stg_base_b,
                    cols, sky_rows, horizon, center_x, cx_norm_tbl, sky_norm_tbl,
                    sky_lut_idx_tbl, aspect_x, stg_row, y_end,
                )
                stg_row = y_end
                if stg_row >= sky_rows:
                    base_r, stg_base_r = stg_base_r, base_r
                    base_g, stg_base_g = stg_base_g, base_g
                    base_b, stg_base_b = stg_base_b, base_b
                    sky_r, stg_sky_r = stg_sky_r, sky_r
                    sky_g, stg_sky_g = stg_sky_g, sky_g
                    sky_b, stg_sky_b = stg_sky_b, sky_b
                    ocean_bufs, ocean_bufs_stg = ocean_bufs_stg, ocean_bufs
                    st = nxt_st
                    nxt_st = None

        for cld in clouds:
            cld[0] += cld[4] * dt_s
            if cld[0] > cols + cld[2] + 1.0:
                cld[0] = -cld[2] - 1.0

        if not show_meteors:
            meteor[0] = 0.0
        elif meteor[0] > 0.0:
            meteor[0] -= dt_s
            meteor[1] += meteor[3] * dt_s
            meteor[2] += meteor[4] * dt_s
        elif st[14] > 0.45:
            next_meteor_s -= dt_s
            if next_meteor_s <= 0.0:
                dir_x = 1.0 if random.randint(0, 1) == 0 else -1.0
                meteor[0] = 0.65
                meteor[1] = 1.0 if dir_x > 0 else float(cols - 2)
                meteor[2] = float(random.randint(horizon + max(3, sky_rows // 2), rows - 1))
                meteor[3] = dir_x * random.uniform(14.0, 20.0)
                meteor[4] = -random.uniform(5.0, 9.0)
                next_meteor_s = random.uniform(9.0, 17.0)

        hdr = []
        _composite_sky(st, base_r, base_g, base_b, stars, clouds, show_clouds, meteor,
                       sim_t, cols, rows, horizon, fb, hdr, sky_params, hdr_buf)

        dr, dg, db = st[15]
        gr, gg, gb = st[16]
        fr, fg, fb_c = st[20]
        ocean_params[2] = int(sim_t * 0.42 * rad_to_u8) & 255
        ocean_params[3] = int(sim_t * 0.52 * rad_to_u8) & 255
        ocean_params[4] = int(sim_t * 0.31 * rad_to_u8) & 255
        ocean_params[5] = int(sim_t * 0.68 * rad_to_u8) & 255
        ocean_params[6] = int(sim_t * 0.45 * rad_to_u8) & 255
        ocean_params[7] = int(round(st[18] * 256.0))
        ocean_params[8] = dr
        ocean_params[9] = dg
        ocean_params[10] = db
        ocean_params[11] = gr
        ocean_params[12] = gg
        ocean_params[13] = gb
        ocean_params[14] = int(st[17] * 256.0)
        ocean_params[15] = fr
        ocean_params[16] = fg
        ocean_params[17] = fb_c
        ocean_params[18] = int(round(st[19] * 256.0))
        hn = render_ocean(ocean_params, ocean_bufs)
        if hn:
            j = 0
            end = hn * 4
            while j < end:
                hdr.append((hdr_buf[j], hdr_buf[j + 1], hdr_buf[j + 2], hdr_buf[j + 3]))
                j += 4

        ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
