"""demo_spin.py -- Hypnotic Spinning Pixels & Chromatic Vortex (coordinator scene)."""

import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "SPIN"
BRIGHTNESS = 0.10
FRAME_MS = 25
IS_MICROPYTHON = lumitron_run.IS_MICROPYTHON

_TWO_PI = 2.0 * math.pi
_INV_TWO_PI = 1.0 / _TWO_PI
_RAD_TO_U16 = 65536.0 / _TWO_PI
_LUT_SIZE = 128
_LUT_MASK = 127
_PATTERN_S = 20.0
_TRANS_S = 2.5
_COLOR_SHIFT_SPEED = 0.08

_MODES = ("vortex", "carousel", "pinwheel", "swarm", "radar", "yinyang", "prism", "pulsar")

_STOPS = (0.0, 0.28, 0.55, 0.80, 1.0)
# 12 palettes x 5 RGB stops (180 bytes)
_PALETTES = (
    b"\x0f\x08\x2d\x4b\x14\x82\xa5\x2d\xb9\x28\xc8\xe6\xeb\xf5\xff"  # 0: Celestial Nebula
    b"\x1e\x0a\x23\xa0\x1c\x46\xf5\x69\x28\xff\xb9\x4b\xff\xf0\xd2"  # 1: Sunset Mirage
    b"\x04\x0c\x20\x10\x41\x96\x19\xb4\xd7\x50\xe6\xaf\xd7\xff\xfa"  # 2: Oceanic Abyss
    b"\x0c\x06\x1c\xb4\x14\x78\x7d\x2d\xdc\x32\xdc\xff\xc8\xfa\xff"  # 3: Cyber Lotus
    b"\x0a\x1c\x10\x32\x6e\x37\x64\xb9\x6e\xa0\xe6\xa5\xfa\xf0\xbe"  # 4: Emerald Zen
    b"\x1c\x08\x26\x69\x1e\x91\xaa\x5f\xcd\xeb\xa5\x32\xff\xe1\x8c"  # 5: Imperial Amethyst
    b"\x1a\x0a\x08\x87\x30\x20\xc3\x5f\x34\xeb\x91\x87\xff\xeb\xe1"  # 6: Rose Gold & Cognac
    b"\x06\x12\x24\x16\x3c\x6e\x41\x87\xc3\x96\xd2\xf0\xe6\xf5\xff"  # 7: Nordic Glacier
    b"\x16\x06\x04\x91\x23\x0c\xeb\x4b\x14\xff\xb9\x23\xff\xfa\xd2"  # 8: Sunfire Ember
    b"\x20\x10\x24\x82\x30\x58\xcd\x5f\x91\xf5\xaf\xa5\xff\xf0\xf5"  # 9: Sakura Twilight
    b"\x12\x05\x20\xd7\x12\x7d\x23\x2d\xc3\x14\xe1\xf5\xbe\xff\xf5"  # 10: Electric Synthwave
    b"\x04\x0f\x1c\x0f\x73\x4b\x1e\xbe\xaa\x91\x5f\xd7\xf5\xeb\x91"  # 11: Boreal Aurora
)
_N_PALETTES = 12

_PAL_MAP = {
    "nebula": 0,
    "sunset": 1,
    "oceanic": 2,
    "lotus": 3,
    "emerald": 4,
    "amethyst": 5,
    "rosegold": 6,
    "glacier": 7,
    "sunfire": 8,
    "sakura": 9,
    "synthwave": 10,
    "aurora": 11,
}


def _build_pal_lut(pal_idx, out_r, out_g, out_b):
    base = pal_idx * 15
    p = _PALETTES
    st = _STOPS
    for i in range(_LUT_SIZE):
        v = i / float(_LUT_SIZE)
        s = 0
        while s < 3 and v > st[s + 1]:
            s += 1
        s0 = st[s]
        s1 = st[s + 1]
        t = (v - s0) / (s1 - s0)
        t = t * t * (3.0 - 2.0 * t)
        o0 = base + s * 3
        o1 = o0 + 3
        out_r[i] = int(p[o0] + (p[o1] - p[o0]) * t + 0.5)
        out_g[i] = int(p[o0 + 1] + (p[o1 + 1] - p[o0 + 1]) * t + 0.5)
        out_b[i] = int(p[o0 + 2] + (p[o1 + 2] - p[o0 + 2]) * t + 0.5)


def _eval_engine(params, geom, out_int, out_col):
    eid = params[0]
    n = params[1]
    dx_a = geom[0]
    dy_a = geom[1]
    r_a = geom[2]
    rp11_a = geom[3]
    nr_a = geom[4]
    ang_a = geom[5]
    sin_l = geom[6]
    exp_l = geom[7]
    sq_l = geom[8]
    halo_a = geom[9]

    p = 0
    if eid == 0:
        arms = params[2]
        spin_arms = params[3]
        tight_u16 = params[4]
        t_wave = params[5]
        while p < n:
            rv = r_a[p]
            sp = (ang_a[p] * arms - spin_arms - ((tight_u16 * rv) >> 8)) & 65535
            c = (256 + sin_l[((sp >> 8) + 64) & 255]) >> 1
            iv = (c * c) >> 8
            rw = (256 + sin_l[(((rv * 12516) >> 16) - t_wave) & 255]) >> 1
            iv = (iv * (90 + ((166 * rw) >> 8))) >> 8
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = (((nr_a[p] * 58) >> 8) + (((sp >> 9) * 141) >> 8)) & 127
            p += 1

    elif eid == 1:
        num_tr = params[2]
        ring_w = params[3]
        inv_rw = params[4]
        while p < n:
            rv = r_a[p]
            av = ang_a[p]
            nrv = nr_a[p]
            max_i = 0
            best_c = 0
            base = 5
            k = 0
            while k < num_tr:
                dr = rv - params[base]
                if dr < 0:
                    dr = -dr
                if dr < ring_w:
                    rf = 256 - ((dr * inv_rw) >> 8)
                    sec = params[base + 2]
                    rel = (av - params[base + 1]) & 65535
                    while rel >= sec:
                        rel -= sec
                    nw = (rel * params[base + 3]) >> 8
                    eu = (nw * 149) >> 8
                    if eu > 255:
                        eu = 255
                    ti = (rf * (38 + ((218 * exp_l[eu]) >> 8))) >> 8
                    if ti > max_i:
                        max_i = ti
                        best_c = (((nrv * 38) >> 8) + params[base + 4]) & 127
                base += 5
                k += 1
            out_int[p] = 255 if max_i > 255 else max_i
            out_col[p] = best_c
            p += 1

    elif eid == 2:
        spin_u16 = params[2]
        twist_u16 = params[3]
        span_u16 = params[4]
        inv_span = params[5]
        t_pulse = params[6]
        while p < n:
            rv = r_a[p]
            nrv = nr_a[p]
            ba = (spin_u16 + ((twist_u16 * rp11_a[p]) >> 8)) & 65535
            rel = (ang_a[p] - ba) & 65535
            while rel >= span_u16:
                rel -= span_u16
            bp = (rel * inv_span) >> 8
            if bp < 51:
                iv = bp * 5
            else:
                eu = ((bp - 51) * 136) >> 8
                if eu > 255:
                    eu = 255
                iv = exp_l[eu]
            pulse = 205 + ((51 * sin_l[(t_pulse - ((rv * 8344) >> 16)) & 255]) >> 8)
            iv = (iv * pulse) >> 8
            nr2 = (nrv * nrv) >> 8
            iv = (iv * (256 - (nr2 >> 2))) >> 8
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = (((bp * 51) >> 8) + ((nrv * 77) >> 8)) & 127
            p += 1

    elif eid == 3:
        count = params[2]
        hr2 = params[3]
        inv_hr2 = params[4]
        tw = params[5]
        inv_tw = params[6]
        max_dr = params[7]
        while p < n:
            rv = r_a[p]
            dxv = dx_a[p]
            dyv = dy_a[p]
            av = ang_a[p]
            nrv = nr_a[p]
            max_l = 0
            best_c = 0
            base = 8
            k = 0
            while k < count:
                dr = rv - params[base]
                if dr < 0:
                    dr = -dr
                if dr < max_dr:
                    ddx = dxv - params[base + 1]
                    ddy = dyv - params[base + 2]
                    d2 = ddx * ddx + ddy * ddy
                    if d2 < hr2:
                        su = (d2 * inv_hr2) >> 16
                        hi = sq_l[255 if su > 255 else su]
                    else:
                        hi = 0
                    if dr < tw:
                        th = params[base + 3]
                        da = ((th - av) if params[base + 4] else (av - th)) & 65535
                        eu = (da * 587) >> 16
                        if eu > 255:
                            eu = 255
                        rf = 256 - ((dr * inv_tw) >> 8)
                        ti = (((exp_l[eu] * rf) >> 8) * 166) >> 8
                    else:
                        ti = 0
                    tot = hi if hi >= ti else ti
                    if tot > max_l:
                        max_l = tot
                        best_c = (params[base + 5] + ((nrv * 38) >> 8)) & 127
                base += 6
                k += 1
            out_int[p] = 255 if max_l > 255 else max_l
            out_col[p] = best_c
            p += 1

    elif eid == 4:
        spin_u16 = params[2]
        span_mask = params[3]
        decay_u = params[4]
        while p < n:
            av = ang_a[p]
            nrv = nr_a[p]
            lag = (spin_u16 - av) & span_mask
            eu = (lag * decay_u) >> 16
            if eu > 255:
                eu = 255
            wake = exp_l[eu]
            hp = (255 - ((lag * 10678) >> 16)) if lag < 1565 else 0
            raw_i = ((wake * 218) >> 8) + ((hp * 102) >> 8)
            iv = (raw_i * (102 + ((154 * nrv) >> 8))) >> 8
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = ((av >> 9) + ((nrv * 32) >> 8)) & 127
            p += 1

    elif eid == 5:
        spin_u16 = params[2]
        twist_u16 = params[3]
        e1x = params[4]
        e1y = params[5]
        while p < n:
            dxv = dx_a[p]
            dyv = dy_a[p]
            nrv = nr_a[p]
            la = (ang_a[p] - spin_u16 + ((twist_u16 * r_a[p]) >> 8)) & 65535
            lc = sin_l[((la >> 8) + 64) & 255]
            ddx1 = dxv - e1x
            ddy1 = dyv - e1y
            d1s = ddx1 * ddx1 + ddy1 * ddy1
            if d1s < 110756:
                u1 = (d1s * 151) >> 16
                eg1 = sq_l[255 if u1 > 255 else u1]
            else:
                eg1 = 0
            ddx2 = dxv + e1x
            ddy2 = dyv + e1y
            d2s = ddx2 * ddx2 + ddy2 * ddy2
            if d2s < 110756:
                u2 = (d2s * 151) >> 16
                eg2 = sq_l[255 if u2 > 255 else u2]
            else:
                eg2 = 0
            field = (256 + lc) >> 1
            me = eg1 if eg1 >= eg2 else eg2
            iv = 77 + ((154 * field) >> 8) + ((102 * me) >> 8)
            out_int[p] = 255 if iv > 255 else iv
            if lc >= 0:
                out_col[p] = (19 + ((nrv * 45) >> 8) + ((eg1 * 26) >> 8)) & 127
            else:
                out_col[p] = (83 + ((nrv * 45) >> 8) + ((eg2 * 26) >> 8)) & 127
            p += 1

    elif eid == 6:
        spin_u16 = params[2]
        spin_u7 = params[3]
        harm = params[4]
        t_rip = params[5]
        while p < n:
            av = ang_a[p]
            rip = (256 + sin_l[(((r_a[p] * 14602) >> 16) - t_rip) & 255]) >> 1
            ah = sin_l[((((av * harm + spin_u16) >> 8) + 64) & 255)]
            iv = 115 + ((90 * rip) >> 8) + ((51 * ah) >> 8)
            if iv < 0:
                iv = 0
            elif iv > 255:
                iv = 255
            out_int[p] = iv
            out_col[p] = ((av >> 9) + spin_u7 + ((rip * 19) >> 8)) & 127
            p += 1

    else:
        spin_u16 = params[2]
        curv_u16 = params[3]
        t_pkt = params[4]
        while p < n:
            rv = r_a[p]
            nrv = nr_a[p]
            ja = (spin_u16 + ((curv_u16 * rv) >> 8)) & 32767
            ad = (((ang_a[p] & 32767) - ja + 16384) & 32767) - 16384
            if ad < 0:
                ad = -ad
            bw = 2295 + ((834 * nrv) >> 8)
            if ad < bw:
                bf = 256 - ((ad * 256) // bw)
                bi = (bf * bf) >> 8
                pkt = (256 + sin_l[(((rv * 20861) >> 16) - t_pkt) & 255]) >> 1
                bi = (bi * (102 + ((154 * pkt) >> 8))) >> 8
            else:
                bf = 0
                bi = 0
            iv = ((bi * 230) >> 8) + halo_a[p]
            out_int[p] = 255 if iv > 255 else iv
            out_col[p] = (((nrv * 77) >> 8) + ((bf * 51) >> 8)) & 127
            p += 1


def _composite_py(par, bufs):
    n = par[0]
    phase_off = par[1]
    mix_q8 = par[2]
    int1 = bufs[0]
    col1 = bufs[1]
    r1 = bufs[2]
    g1 = bufs[3]
    b1 = bufs[4]
    int2 = bufs[5]
    col2 = bufs[6]
    r2 = bufs[7]
    g2 = bufs[8]
    b2 = bufs[9]
    fb = bufs[10]
    o = 0
    p = 0
    if mix_q8 == 0:
        while p < n:
            iv = int1[p]
            li = (col1[p] + phase_off) & 127
            fb[o] = (r1[li] * iv + 128) >> 8
            fb[o + 1] = (g1[li] * iv + 128) >> 8
            fb[o + 2] = (b1[li] * iv + 128) >> 8
            o += 3
            p += 1
    else:
        inv_m = 256 - mix_q8
        while p < n:
            iv1 = int1[p]
            li1 = (col1[p] + phase_off) & 127
            iv2 = int2[p]
            li2 = (col2[p] + phase_off) & 127
            rv = (((r1[li1] * iv1) >> 8) * inv_m + ((r2[li2] * iv2) >> 8) * mix_q8 + 128) >> 8
            gv = (((g1[li1] * iv1) >> 8) * inv_m + ((g2[li2] * iv2) >> 8) * mix_q8 + 128) >> 8
            bv = (((b1[li1] * iv1) >> 8) * inv_m + ((b2[li2] * iv2) >> 8) * mix_q8 + 128) >> 8
            fb[o] = 255 if rv > 255 else rv
            fb[o + 1] = 255 if gv > 255 else gv
            fb[o + 2] = 255 if bv > 255 else bv
            o += 3
            p += 1


def _build_composite():
    if not IS_MICROPYTHON:
        return _composite_py, "python"
    try:
        import micropython

        @micropython.viper
        def _composite_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            n = int(par[0])
            phase_off = int(par[1])
            mix_q8 = int(par[2])
            int1 = ptr8(bufs[0])  # noqa: F821
            col1 = ptr8(bufs[1])  # noqa: F821
            r1 = ptr8(bufs[2])  # noqa: F821
            g1 = ptr8(bufs[3])  # noqa: F821
            b1 = ptr8(bufs[4])  # noqa: F821
            int2 = ptr8(bufs[5])  # noqa: F821
            col2 = ptr8(bufs[6])  # noqa: F821
            r2 = ptr8(bufs[7])  # noqa: F821
            g2 = ptr8(bufs[8])  # noqa: F821
            b2 = ptr8(bufs[9])  # noqa: F821
            fb = ptr8(bufs[10])  # noqa: F821
            o = 0
            p = 0
            if mix_q8 == 0:
                while p < n:
                    iv = int(int1[p])
                    li = (int(col1[p]) + phase_off) & 127
                    fb[o] = (int(r1[li]) * iv + 128) >> 8
                    fb[o + 1] = (int(g1[li]) * iv + 128) >> 8
                    fb[o + 2] = (int(b1[li]) * iv + 128) >> 8
                    o += 3
                    p += 1
            else:
                inv_m = 256 - mix_q8
                while p < n:
                    iv1 = int(int1[p])
                    li1 = (int(col1[p]) + phase_off) & 127
                    iv2 = int(int2[p])
                    li2 = (int(col2[p]) + phase_off) & 127
                    rv = (((int(r1[li1]) * iv1) >> 8) * inv_m + ((int(r2[li2]) * iv2) >> 8) * mix_q8 + 128) >> 8
                    gv = (((int(g1[li1]) * iv1) >> 8) * inv_m + ((int(g2[li2]) * iv2) >> 8) * mix_q8 + 128) >> 8
                    bv = (((int(b1[li1]) * iv1) >> 8) * inv_m + ((int(b2[li2]) * iv2) >> 8) * mix_q8 + 128) >> 8
                    if rv > 255:
                        rv = 255
                    if gv > 255:
                        gv = 255
                    if bv > 255:
                        bv = 255
                    fb[o] = rv
                    fb[o + 1] = gv
                    fb[o + 2] = bv
                    o += 3
                    p += 1

        tn = 8
        ti1 = bytearray([(i * 37 + 13) & 255 for i in range(tn)])
        tc1 = bytearray([(i * 19 + 5) & 127 for i in range(tn)])
        ti2 = bytearray([(i * 53 + 29) & 255 for i in range(tn)])
        tc2 = bytearray([(i * 23 + 11) & 127 for i in range(tn)])
        tr1 = bytearray([(i * 3) & 255 for i in range(128)])
        tg1 = bytearray([(i * 5 + 17) & 255 for i in range(128)])
        tb1 = bytearray([(i * 7 + 31) & 255 for i in range(128)])
        tr2 = bytearray([(i * 11 + 7) & 255 for i in range(128)])
        tg2 = bytearray([(i * 13 + 3) & 255 for i in range(128)])
        tb2 = bytearray([(i * 2 + 99) & 255 for i in range(128)])
        for mq in (0, 137):
            tp = array("i", [tn, 29, mq])
            fv, fp = bytearray(tn * 3), bytearray(tn * 3)
            _composite_viper(tp, (ti1, tc1, tr1, tg1, tb1, ti2, tc2, tr2, tg2, tb2, fv))
            _composite_py(tp, (ti1, tc1, tr1, tg1, tb1, ti2, tc2, tr2, tg2, tb2, fp))
            if fv != fp:
                raise ValueError("spin composite self-test mismatch")
        return _composite_viper, "viper"
    except Exception as e:
        print("[demo_spin] viper composite unavailable (%s); using Python" % e)
        return _composite_py, "python"


_composite, KERNEL_NAME = _build_composite()


def _init_engine(eid, n, is_double):
    if eid == 0:
        arms = random.choice((2, 3, 4))
        tight = random.uniform(0.35, 0.65)
        wspd = random.uniform(1.2, 1.8)
        par = array("i", [0, n, arms, 0, int(tight * _RAD_TO_U16 + 0.5), 0])
        return par, (arms, wspd)

    if eid == 1:
        if is_double:
            rw = 0.85
            tracks = (
                (1.5, 2.3, 2, 0.0, 0.0),
                (3.0, 1.6, 3, 0.7, 0.20),
                (4.5, 1.15, 4, 1.4, 0.40),
                (6.0, 0.85, 4, 2.1, 0.60),
                (7.5, 0.60, 5, 2.8, 0.80),
            )
        else:
            rw = 1.15
            tracks = (
                (1.8, 2.2, 2, 0.0, 0.0),
                (3.6, 1.4, 3, 0.8, 0.25),
                (5.4, 0.9, 4, 1.6, 0.50),
                (7.2, 0.6, 3, 2.4, 0.75),
            )
        rw_q8 = int(rw * 256.0 + 0.5)
        par = array("i", [0] * (5 + len(tracks) * 5))
        par[0] = 1
        par[1] = n
        par[2] = len(tracks)
        par[3] = rw_q8
        par[4] = int(65536.0 / max(1, rw_q8) + 0.5)
        base = 5
        cfg = []
        for tr_r, spd, nb, po, co in tracks:
            sec = int(65536.0 / nb + 0.5)
            par[base] = int(tr_r * 256.0 + 0.5)
            par[base + 2] = sec
            par[base + 3] = int(65536.0 / sec + 0.5)
            par[base + 4] = int(co * 128.0 + 0.5) & 127
            cfg.append((spd, po))
            base += 5
        return par, tuple(cfg)

    if eid == 2:
        nb = random.choice((3, 4, 5))
        twist = random.uniform(0.28, 0.45)
        pfreq = random.uniform(1.0, 1.6)
        span = int(65536.0 / nb + 0.5)
        par = array("i", [2, n, 0, int(twist * _RAD_TO_U16 + 0.5), span, int(65536.0 / span + 0.5), 0])
        return par, pfreq

    if eid == 3:
        if is_double:
            cnt, r0, rs, hr, tw = 9, 1.3, 0.80, 0.88, 0.82
        else:
            cnt, r0, rs, hr, tw = 7, 1.5, 0.95, 1.10, 1.00
        hr_q8 = int(hr * 256.0 + 0.5)
        hr2 = hr_q8 * hr_q8
        tw_q8 = int(tw * 256.0 + 0.5)
        par = array("i", [0] * (8 + cnt * 6))
        par[0] = 3
        par[1] = n
        par[2] = cnt
        par[3] = hr2
        par[4] = int(255.0 * 65536.0 / max(1, hr2) + 0.5)
        par[5] = tw_q8
        par[6] = int(65536.0 / max(1, tw_q8) + 0.5)
        par[7] = hr_q8 if hr_q8 >= tw_q8 else tw_q8
        cfg = []
        base = 8
        for i in range(cnt):
            cr = r0 + i * rs
            spd = (1.85 - i * (1.25 / cnt)) * random.choice((1.0, -1.0))
            ph = random.uniform(0.0, _TWO_PI)
            cfg.append((cr, spd, ph))
            par[base] = int(cr * 256.0 + 0.5)
            par[base + 4] = 1 if spd >= 0.0 else 0
            par[base + 5] = int((i / float(cnt)) * 128.0 + 0.5) & 127
            base += 6
        return par, tuple(cfg)

    if eid == 4:
        dual = random.choice((True, False))
        decay = random.uniform(1.8, 2.6)
        decay_k = decay if dual else decay * 0.5
        par = array("i", [4, n, 0, 32767 if dual else 65535, int(_TWO_PI * decay_k * (255.0 / 6.0) + 0.5)])
        return par, None

    if eid == 5:
        twist = random.uniform(0.30, 0.50)
        eye = random.uniform(3.0, 4.0)
        par = array("i", [5, n, 0, int(twist * _RAD_TO_U16 + 0.5), 0, 0])
        return par, eye

    if eid == 6:
        harm = random.choice((1, 2, 3))
        rspd = random.uniform(1.8, 2.5)
        par = array("i", [6, n, 0, 0, harm, 0])
        return par, rspd

    curv = random.uniform(0.38, 0.55)
    par = array("i", [7, n, 0, int(curv * _RAD_TO_U16 + 0.5), 0])
    return par, None


def _step_engine(eid, par, cfg, spin_angle, t, geom, out_int, out_col):
    if eid == 0:
        arms, wspd = cfg
        par[3] = int(round((spin_angle * arms) * _RAD_TO_U16)) & 65535
        par[5] = int(round((t * wspd) * 256.0 * _INV_TWO_PI)) & 255
    elif eid == 1:
        base = 5
        for spd, po in cfg:
            par[base + 1] = int(round((spin_angle * spd + po) * _RAD_TO_U16)) & 65535
            base += 5
    elif eid == 2:
        par[2] = int(round(spin_angle * _RAD_TO_U16)) & 65535
        par[6] = int(round((t * cfg) * 256.0 * _INV_TWO_PI)) & 255
    elif eid == 3:
        base = 8
        for cr, spd, ph in cfg:
            th = (spin_angle * spd + ph) % _TWO_PI
            par[base + 1] = int(round(cr * math.cos(th) * 256.0))
            par[base + 2] = int(round(cr * math.sin(th) * 256.0))
            par[base + 3] = int(round(th * _RAD_TO_U16)) & 65535
            base += 6
    elif eid == 4:
        par[2] = int(round(spin_angle * _RAD_TO_U16)) & 65535
    elif eid == 5:
        par[2] = int(round(spin_angle * _RAD_TO_U16)) & 65535
        par[4] = int(round(cfg * math.cos(spin_angle) * 256.0))
        par[5] = int(round(cfg * math.sin(spin_angle) * 256.0))
    elif eid == 6:
        su = int(round(spin_angle * _RAD_TO_U16)) & 65535
        par[2] = su
        par[3] = (su >> 9) & 127
        par[5] = int(round((t * cfg) * 256.0 * _INV_TWO_PI)) & 255
    else:
        par[2] = int(round(spin_angle * _RAD_TO_U16)) & 65535
        par[4] = int(round((t * 4.5) * 256.0 * _INV_TWO_PI)) & 255
    _eval_engine(par, geom, out_int, out_col)


def _resolve_mode(opt, cur_eid):
    if opt == "cycle":
        return (cur_eid + 1) % len(_MODES)
    if opt == "random":
        return random.randrange(len(_MODES))
    try:
        return _MODES.index(opt)
    except ValueError:
        return 0


def _resolve_pal(opt, cur_pal):
    if opt in _PAL_MAP:
        return _PAL_MAP[opt]
    return (cur_pal + 1) % _N_PALETTES


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    n = ctx.n
    fb = ctx.fb

    cx = (cols - 1) * 0.5
    cy = (rows - 1) * 0.5
    max_r = math.sqrt(cx * cx + cy * cy)
    rad_scale = max_r / 9.01387818866
    is_double = rad_scale >= 1.45
    pc_x = int(round(cx))
    pc_y1 = int(math.ceil(cy))
    pc_y2 = int(math.floor(cy))

    dx_q8 = array("i", [0] * n)
    dy_q8 = array("i", [0] * n)
    r_q8 = array("i", [0] * n)
    rp11_q8 = array("i", [0] * n)
    nr_q8 = array("i", [0] * n)
    ang_u16 = array("i", [0] * n)
    halo_u8 = bytearray(n)
    center_px = []

    p = 0
    for row in range(rows):
        dy = row - cy
        dy_s = dy / rad_scale
        for col in range(cols):
            dx = col - cx
            dx_s = dx / rad_scale
            r = math.sqrt(dx * dx + dy * dy)
            r_s = r / rad_scale
            nr = 1.0 if r >= max_r else (r / max_r)
            ang = math.atan2(dy, dx)

            dx_q8[p] = int(round(dx_s * 256.0))
            dy_q8[p] = int(round(dy_s * 256.0))
            r_q8[p] = int(round(r_s * 256.0))
            rp11_q8[p] = int(round((r_s ** 1.1) * 256.0))
            nr_q8[p] = min(255, int(round(nr * 255.0)))
            ang_u16[p] = int(round((ang % _TWO_PI) * _RAD_TO_U16)) & 65535
            halo_u8[p] = min(255, int(round(math.exp(-r_s * 0.6) * 127.5)))

            if not is_double:
                if col == pc_x and row == pc_y1:
                    cw = 1.0
                elif col == pc_x and row == pc_y2:
                    cw = 0.75
                else:
                    cw = 0.0
            else:
                if r <= 0.60:
                    cw = 1.0
                elif r <= 1.25:
                    cw = 0.72
                else:
                    cw = 0.0
            if cw > 0.0:
                center_px.append((p, cw))
            p += 1
    center_px = tuple(center_px)

    sin_lut = array("i", [int(round(math.sin(_TWO_PI * i / 256.0) * 256.0)) for i in range(256)])
    exp_lut = bytearray(int(round(math.exp(-i * 6.0 / 255.0) * 255.0)) for i in range(256))
    sq_lut = bytearray(int(round((1.0 - math.sqrt(i / 255.0)) * 255.0)) for i in range(256))
    geom = (dx_q8, dy_q8, r_q8, rp11_q8, nr_q8, ang_u16, sin_lut, exp_lut, sq_lut, halo_u8)

    int1 = bytearray(n)
    col1 = bytearray(n)
    int2 = bytearray(n)
    col2 = bytearray(n)

    r1 = bytearray(_LUT_SIZE)
    g1 = bytearray(_LUT_SIZE)
    b1 = bytearray(_LUT_SIZE)
    r2 = bytearray(_LUT_SIZE)
    g2 = bytearray(_LUT_SIZE)
    b2 = bytearray(_LUT_SIZE)
    comp_par = array("i", [n, 0, 0])
    comp_bufs = (int1, col1, r1, g1, b1, int2, col2, r2, g2, b2, fb)
    comp_bufs_alt = (int1, col1, r2, g2, b2, int2, col2, r1, g1, b1, fb)
    composite = _composite

    last_mode = ctx.param("mode", "cycle")
    last_pal = ctx.param("palette", "auto")

    cur_eid = 0 if last_mode == "cycle" else _resolve_mode(last_mode, 0)
    cur_pal = 0 if last_pal == "auto" else _resolve_pal(last_pal, 0)
    cur_par, cur_cfg = _init_engine(cur_eid, n, is_double)
    _build_pal_lut(cur_pal, r1, g1, b1)

    next_eid = cur_eid
    next_pal = cur_pal
    next_par = None
    next_cfg = None
    cached_p2 = -1
    in_trans = False
    trans_t = 0.0
    hold_t = 0.0

    # Start at an active rotational phase so motion is immediately graceful
    sim_t = 2.5
    spin_angle = 0.0
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0 or dt_ms > 150:
            dt_ms = FRAME_MS
        dt_s = dt_ms / 1000.0

        mode_opt = ctx.param("mode", "cycle")
        pal_opt = ctx.param("palette", "auto")
        dir_opt = ctx.param("direction", "alternating")
        core_pulse = bool(ctx.param("core_pulse", True))
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.1:
            speed = 0.1
        elif speed > 2.5:
            speed = 2.5

        dt_sim = dt_s * speed
        sim_t += dt_sim
        hold_t += dt_s

        # Live option switch -> smooth cross-dissolve
        if mode_opt != last_mode or pal_opt != last_pal:
            last_mode = mode_opt
            last_pal = pal_opt
            want_e = cur_eid if mode_opt in ("cycle", "random") else _resolve_mode(mode_opt, cur_eid)
            want_p = cur_pal if pal_opt == "auto" else _resolve_pal(pal_opt, cur_pal)
            if want_e != cur_eid or want_p != cur_pal:
                next_eid = want_e
                next_pal = want_p
                if want_e != cur_eid:
                    next_par, next_cfg = _init_engine(want_e, n, is_double)
                else:
                    next_par, next_cfg = cur_par, cur_cfg
                if next_pal != cached_p2:
                    _build_pal_lut(next_pal, r2, g2, b2)
                    cached_p2 = next_pal
                in_trans = True
                trans_t = 0.0

        if not in_trans and hold_t >= _PATTERN_S:
            if mode_opt in ("cycle", "random") or pal_opt == "auto":
                next_eid = _resolve_mode(mode_opt, cur_eid) if mode_opt in ("cycle", "random") else cur_eid
                next_pal = _resolve_pal(pal_opt, cur_pal) if pal_opt == "auto" else cur_pal
                if mode_opt in ("cycle", "random"):
                    next_par, next_cfg = _init_engine(next_eid, n, is_double)
                else:
                    next_par, next_cfg = cur_par, cur_cfg
                if next_pal != cached_p2:
                    _build_pal_lut(next_pal, r2, g2, b2)
                    cached_p2 = next_pal
                in_trans = True
                trans_t = 0.0
            else:
                hold_t = 0.0

        mix = 0.0
        if in_trans:
            trans_t += dt_s
            if trans_t >= _TRANS_S:
                cur_eid = next_eid
                cur_par, cur_cfg = next_par, next_cfg
                if next_pal != cur_pal:
                    cur_pal = next_pal
                    r1, r2 = r2, r1
                    g1, g2 = g2, g1
                    b1, b2 = b2, b1
                    comp_bufs, comp_bufs_alt = comp_bufs_alt, comp_bufs
                    cached_p2 = -1
                next_par = None
                next_cfg = None
                in_trans = False
                hold_t = 0.0
            else:
                s = trans_t / _TRANS_S
                mix = s * s * (3.0 - 2.0 * s)

        if dir_opt == "clockwise":
            omega = -2.2
        elif dir_opt == "counterclockwise":
            omega = 2.2
        else:
            osc = math.sin(sim_t * (_TWO_PI / 14.0))
            omega = 2.5 * (osc * (abs(osc) ** 0.5) if osc >= 0.0 else -(abs(osc) ** 1.5))
        spin_angle += omega * dt_sim

        phase_off = int(((sim_t * _COLOR_SHIFT_SPEED) % 1.0) * _LUT_SIZE) & _LUT_MASK
        _step_engine(cur_eid, cur_par, cur_cfg, spin_angle, sim_t, geom, int1, col1)

        mix_q8 = int(mix * 256.0 + 0.5) if (in_trans and next_par is not None) else 0
        if mix_q8 > 256:
            mix_q8 = 256
        if mix_q8 > 0:
            _step_engine(next_eid, next_par, next_cfg, spin_angle, sim_t, geom, int2, col2)

        comp_par[1] = phase_off
        comp_par[2] = mix_q8
        composite(comp_par, comp_bufs)

        if core_pulse:
            pulse = 0.70 + 0.30 * math.sin(sim_t * 4.0)
            core_li = (122 + phase_off) & _LUT_MASK
            if mix_q8 > 0:
                inv_m = 256 - mix_q8
                rc = (r1[core_li] * inv_m + r2[core_li] * mix_q8 + 128) >> 8
                gc_ = (g1[core_li] * inv_m + g2[core_li] * mix_q8 + 128) >> 8
                bc = (b1[core_li] * inv_m + b2[core_li] * mix_q8 + 128) >> 8
            else:
                rc, gc_, bc = r1[core_li], g1[core_li], b1[core_li]
            hdr = []
            for cp, cw in center_px:
                sc = pulse * cw
                vr = int(rc * sc + 0.5)
                vg = int(gc_ * sc + 0.5)
                vb = int(bc * sc + 0.5)
                if vr > 255:
                    vr = 255
                if vg > 255:
                    vg = 255
                if vb > 255:
                    vb = 255
                o = cp * 3
                fb[o] = vr
                fb[o + 1] = vg
                fb[o + 2] = vb
                hdr.append((cp, (vr * 72) >> 8, (vg * 72) >> 8, (vb * 72) >> 8))
            ctx.out.hdr = hdr
        else:
            ctx.out.hdr = None

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
