"""
lumitron_out.py -- The single output stage shared by every scene.

Pipeline per frame (Output.present):
  fb (row-major sRGB bytes, y * cols + x)
    -> optional hue guard (dark pixels' weak channels are not shadow-lifted)
    -> LUT (gamma 2.2 + black point + shadow lift, with brightness * exposure
            * level * ACL folded into its peak)
    -> index remap into np.buf (GRB, physical chain order)
    -> overlays (draw straight into np.buf, see Overlay below)
    -> pre-transmit current check against the power rail's budget:
       over budget -> lower the ACL scale, rebuild the LUT, re-flush the SAME
       frame until it fits; blank rather than overshoot if it bottoms out
    -> HDR highlights (out.hdr) raised above the LUT peak, as a group, in what is
       left of the budget (at most HDR_BUDGET_MA)
    -> np.write()

Because brightness lives in the LUT, dimming is free and does not posterize.
Because every flush rewrites every visible pixel, overlays never leave ghosts.

Escape hatch for heavy scenes (prebaked frames, column caches): write PWM bytes
straight into np.buf using `out.lut` (already scaled) and call
`present(raw=True)`. The ACL then measures np.buf and, if needed, scales this
frame in place and lowers `out.lut` for the next one.

Options per scene (reset by reset_scene()):
  hue_guard      True for photographic / dark content (screen mirror, scenery)
  acl_per_frame  True for event-driven scenes whose frames change abruptly:
                 every frame starts from full scale instead of a slow recovery

HDR highlights (scenes flagged "hdr" in scenes.py): assign `out.hdr` a list of
(pixel, r, g, b) each frame, pixel row-major like fb and r/g/b in linear PWM levels
(0..255, past the LUT peak). present() raises those channels in np.buf (never lowers
them), scaled by level * dim * hdr_rel * ACL, skips pixels an overlay painted, puts
the bytes back after the write, and consumes the list (resets out.hdr to []).

The flush runs as a @micropython.viper kernel when the firmware supports it
(packed int params + buffer tuple, ptr8/ptr16 access, self-tested against the
Python version at import), else as pure Python bytecode.
"""

from array import array

try:
    import micropython  # noqa: F401
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

# --- Tone curve (values measured on the 21-column panels; see README) ----------
LED_GAMMA = 2.2           # 2.2 = match a screen; lower = brighter shadows
BLACK_POINT = 8           # source levels <= this are fully off
SHADOW_LIFT_MIN = 24      # channels >= this never round down to off (keeps dark detail)
HUE_GUARD_RATIO = 0.6     # see hue_guard()
HUE_GUARD_Q8 = int(HUE_GUARD_RATIO * 256)

# --- Current model -------------------------------------------------------------
LED_CHANNEL_MAX_MA = 20.0
MA_PER_LEVEL = LED_CHANNEL_MAX_MA / 255.0
MAX_LUT_SCALE = 0.98      # never drive source white to a full 255 PWM
ACL_MIN = 0.002           # lowest ACL scale before we blank instead
ACL_MAX_TRIES = 12        # re-flushes per frame while over budget
ACL_RECOVER = 1.01        # per-frame recovery factor once there is headroom
ACL_RECOVER_BELOW = 0.85  # ...only when the frame is under 85% of the budget
HDR_BUDGET_MA = 400       # most extra current a frame's HDR highlights may add (also capped by the budget)


LIFT_MIN_PEAK = 4.0       # below this LUT peak (deep fades / dims / ACL) the shadow lift is off,
                          # so fades reach true black and the ACL can always scale down

_CURVES = {}              # gamma -> normalized curve ((v - BP) / (255 - BP)) ** gamma
_CURVES_Q15 = {}          # gamma -> array("H") 0..32768 (1.0 = 32768) for zero-alloc integer LUTs
_LUT_PAR = array("i", [0, 0, 0])


def _curve(gamma):
    c = _CURVES.get(gamma)
    if c is None:
        c = array("f" if IS_MICROPYTHON else "d", [0.0] * 256)
        inv = 1.0 / (255 - BLACK_POINT)
        for v in range(BLACK_POINT + 1, 256):
            c[v] = ((v - BLACK_POINT) * inv) ** gamma
        _CURVES[gamma] = c
    return c


def _curve_q15(gamma):
    c = _CURVES_Q15.get(gamma)
    if c is None:
        cf = _curve(gamma)
        c = array("H", [0] * 256)
        for v in range(BLACK_POINT + 1, 256):
            q = int(cf[v] * 32768.0 + 0.5)
            c[v] = 32768 if q > 32768 else q
        _CURVES_Q15[gamma] = c
    return c


def make_lut(lut, scale, lift=True, gamma=LED_GAMMA):
    """Fill a 256-entry sRGB -> linear PWM LUT in place (gamma + black point).
    Uses a cached Q15 integer curve + viper kernel: zero heap allocation."""
    peak = 255.0 * scale
    if peak < 0.0:
        peak = 0.0
    elif peak > 255.0:
        peak = 255.0
    _LUT_PAR[0] = int(peak * 256.0 + 0.5)
    _LUT_PAR[1] = 0
    _LUT_PAR[2] = SHADOW_LIFT_MIN if (lift and peak >= LIFT_MIN_PEAK) else 256
    FILL_LUT(_LUT_PAR, (_curve_q15(gamma), lut))


def lift_zone_hi(scale, gamma=LED_GAMMA):
    """First sRGB level that lights a channel by itself (without the shadow lift)."""
    peak = 255.0 * scale
    if peak <= 0.0:
        return 256
    if peak > 255.0:
        peak = 255.0
    pq = int(peak * 256.0 + 0.5)
    c = _curve_q15(gamma)
    for v in range(BLACK_POINT + 1, 256):
        if ((pq * c[v] + 4194304) >> 23) >= 1:
            return v
    return 256


def hue_guard(data, hi):
    """In place on any RGB bytearray: stop the shadow lift from lighting weak channels
    of dark pixels (which turns dark reds/browns grey or purple). `hi` = lift_zone_hi().
    (Output does this on the fly with hue_guard=True; this is for prebaked art.)"""
    lo = SHADOW_LIFT_MIN
    if hi <= lo:
        return data
    ratio = HUE_GUARD_RATIO
    for o in range(0, len(data), 3):
        r = data[o]
        g = data[o + 1]
        b = data[o + 2]
        if not (lo <= r < hi or lo <= g < hi or lo <= b < hi):
            continue
        m = r if r > g else g
        if b > m:
            m = b
        lim = m * ratio
        if lo <= r < hi and r < lim:
            data[o] = lo - 1
        if lo <= g < hi and g < lim:
            data[o + 1] = lo - 1
        if lo <= b < hi and b < lim:
            data[o + 2] = lo - 1
    return data


# =============================================================================
# Flush kernels: fb (RGB, row-major) -> [hue guard] -> lut -> np.buf (chain order).
# Returns the sum of all output channel levels (for the current estimate).
# par = array("i", [num_pixels, r_off, g_off, b_off, guard_lo, guard_hi, guard_q8])
#       (guard off when guard_hi <= guard_lo)
# bufs = (fb, lut, idxb, nb)
# =============================================================================
def _flush_py(par, bufs):
    n = par[0]
    ro = par[1]
    go = par[2]
    bo = par[3]
    lo = par[4]
    hi = par[5]
    fb = bufs[0]
    lut = bufs[1]
    idxb = bufs[2]
    nb = bufs[3]
    total = 0
    s = 0
    if hi > lo:
        q8 = par[6]
        for p in range(n):
            r = fb[s]
            g = fb[s + 1]
            b = fb[s + 2]
            s += 3
            if (lo <= r < hi) or (lo <= g < hi) or (lo <= b < hi):
                m = r if r > g else g
                if b > m:
                    m = b
                lim = (m * q8) >> 8
                if lo <= r < hi and r < lim:
                    r = lo - 1
                if lo <= g < hi and g < lim:
                    g = lo - 1
                if lo <= b < hi and b < lim:
                    b = lo - 1
            o = idxb[p]
            vr = lut[r]
            vg = lut[g]
            vb = lut[b]
            nb[o + ro] = vr
            nb[o + go] = vg
            nb[o + bo] = vb
            total += vr + vg + vb
    elif ro == 1 and go == 0 and bo == 2:
        for o in idxb:
            r = lut[fb[s]]
            g = lut[fb[s + 1]]
            b = lut[fb[s + 2]]
            nb[o] = g
            nb[o + 1] = r
            nb[o + 2] = b
            total += r + g + b
            s += 3
    else:
        for o in idxb:
            r = lut[fb[s]]
            g = lut[fb[s + 1]]
            b = lut[fb[s + 2]]
            nb[o + ro] = r
            nb[o + go] = g
            nb[o + bo] = b
            total += r + g + b
            s += 3
    return total


def _build_flush():
    if not IS_MICROPYTHON:
        return _flush_py, "python"
    try:
        import micropython

        @micropython.viper
        def _flush_viper(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821 (viper builtin)
            n = int(par[0])
            ro = int(par[1])
            go = int(par[2])
            bo = int(par[3])
            lo = int(par[4])
            hi = int(par[5])
            q8 = int(par[6])
            fb = ptr8(bufs[0])  # noqa: F821
            lut = ptr8(bufs[1])  # noqa: F821
            idxb = ptr16(bufs[2])  # noqa: F821
            nb = ptr8(bufs[3])  # noqa: F821
            guard = 0
            if hi > lo:
                guard = 1
            total = 0
            s = 0
            p = 0
            while p < n:
                r = int(fb[s])
                g = int(fb[s + 1])
                b = int(fb[s + 2])
                s += 3
                if guard != 0:
                    inz = 0
                    if r >= lo:
                        if r < hi:
                            inz |= 1
                    if g >= lo:
                        if g < hi:
                            inz |= 2
                    if b >= lo:
                        if b < hi:
                            inz |= 4
                    if inz != 0:
                        m = r
                        if g > m:
                            m = g
                        if b > m:
                            m = b
                        lim = (m * q8) >> 8
                        if (inz & 1) != 0:
                            if r < lim:
                                r = lo - 1
                        if (inz & 2) != 0:
                            if g < lim:
                                g = lo - 1
                        if (inz & 4) != 0:
                            if b < lim:
                                b = lo - 1
                o = int(idxb[p])
                vr = int(lut[r])
                vg = int(lut[g])
                vb = int(lut[b])
                nb[o + ro] = vr
                nb[o + go] = vg
                nb[o + bo] = vb
                total += vr + vg + vb
                p += 1
            return total

        # Self-test against the Python kernel (guard off and on) on a scrambled frame
        n = 6
        t_fb = bytearray([(i * 37 + 11) & 255 for i in range(n * 3)])
        t_fb[3:6] = bytearray([30, 90, 26])   # a dark pixel the guard must touch
        t_lut = bytearray([(v * 3) & 255 for v in range(256)])
        t_idx = array("H", [12, 0, 6, 3, 9, 15])
        for lo_hi in ((0, 0), (24, 60)):
            t_par = array("i", [n, 1, 0, 2, lo_hi[0], lo_hi[1], HUE_GUARD_Q8])
            nb_v = bytearray(n * 3)
            nb_p = bytearray(n * 3)
            tv = _flush_viper(t_par, (t_fb, t_lut, t_idx, nb_v))
            tp = _flush_py(t_par, (t_fb, t_lut, t_idx, nb_p))
            if tv != tp or nb_v != nb_p:
                raise ValueError("viper flush self-test mismatch")
        return _flush_viper, "viper"
    except Exception as e:
        print("[lumitron_out] viper flush unavailable (%s); using Python" % e)
        return _flush_py, "python"


FLUSH, KERNEL_NAME = _build_flush()


def _sum_py(buf, n):
    return sum(buf)


def _build_sum():
    """Sum of a byte buffer (the raw-path current estimate). MicroPython's builtin sum()
    walks a bytearray through the iterator protocol: several ms for np.buf."""
    if not IS_MICROPYTHON:
        return _sum_py
    try:
        import micropython

        @micropython.viper
        def _sum_viper(buf, n: int) -> int:
            p = ptr8(buf)  # noqa: F821 (viper builtin)
            t = 0
            i = 0
            while i < n:
                t += int(p[i])
                i += 1
            return t

        test = bytearray([(i * 77 + 5) & 255 for i in range(300)])
        if _sum_viper(test, len(test)) != sum(test):
            raise ValueError("self-test mismatch")
        return _sum_viper
    except Exception as e:
        print("[lumitron_out] viper sum unavailable (%s); using Python" % e)
        return _sum_py


SUMBUF = _build_sum()


# =============================================================================
# Shared buffer & overlay batch kernels (pure-Python fallbacks + viper on ESP32).
# =============================================================================
def _clear_py(buf, n):
    for i in range(n):
        buf[i] = 0


def _scale_py(buf, n, k_q8):
    for i in range(n):
        v = buf[i]
        if v:
            buf[i] = (v * k_q8) >> 8


def _restore_ov_py(nb, offs, old, n):
    for j in range(n - 1, -1, -1):
        nb[offs[j]] = old[j]


def _ov_dim_batch_py(par, bufs):
    cnt = par[0]
    kq8 = par[1]
    j = par[2]
    gen = par[3]
    px = bufs[0]
    idxb = bufs[1]
    nb = bufs[2]
    offs = bufs[3]
    old = bufs[4]
    mark = bufs[5]
    d = 0
    for k in range(cnt):
        p = px[k]
        mark[p] = gen
        o = idxb[p]
        v0 = nb[o]
        v1 = nb[o + 1]
        v2 = nb[o + 2]
        offs[j] = o
        old[j] = v0
        offs[j + 1] = o + 1
        old[j + 1] = v1
        offs[j + 2] = o + 2
        old[j + 2] = v2
        j += 3
        n0 = (v0 * kq8) >> 8
        n1 = (v1 * kq8) >> 8
        n2 = (v2 * kq8) >> 8
        nb[o] = n0
        nb[o + 1] = n1
        nb[o + 2] = n2
        d += (n0 - v0) + (n1 - v1) + (n2 - v2)
    par[2] = j
    return d


def _ov_set_batch_py(par, bufs):
    cnt = par[0]
    ro = par[1]
    go = par[2]
    bo = par[3]
    r = par[4]
    g = par[5]
    b = par[6]
    j = par[7]
    gen = par[8]
    px = bufs[0]
    idxb = bufs[1]
    nb = bufs[2]
    offs = bufs[3]
    old = bufs[4]
    mark = bufs[5]
    d = 0
    for k in range(cnt):
        p = px[k]
        mark[p] = gen
        o = idxb[p]
        i0 = o + ro
        i1 = o + go
        i2 = o + bo
        v0 = nb[i0]
        v1 = nb[i1]
        v2 = nb[i2]
        offs[j] = i0
        old[j] = v0
        offs[j + 1] = i1
        old[j + 1] = v1
        offs[j + 2] = i2
        old[j + 2] = v2
        j += 3
        nb[i0] = r
        nb[i1] = g
        nb[i2] = b
        d += (r - v0) + (g - v1) + (b - v2)
    par[7] = j
    return d


def _lerp_py(par, bufs):
    n = par[0]
    w0 = par[1]
    w1 = par[2]
    a = bufs[0]
    b = bufs[1]
    dst = bufs[2]
    for i in range(n):
        dst[i] = (a[i] * w0 + b[i] * w1) >> 8


def _compose_lut2_py(par, bufs):
    n = par[0]
    w0 = par[1]
    w1 = par[2]
    amb = bufs[0]
    l0 = bufs[1]
    l1 = bufs[2]
    lut = bufs[3]
    dst = bufs[4]
    for i in range(n):
        v = amb[i] + ((l0[i] * w0 + l1[i] * w1) >> 8)
        dst[i] = lut[255 if v > 255 else v]


def _ov_marquee_batch_py(par, bufs):
    cnt = par[0]
    ro = par[1]
    go = par[2]
    bo = par[3]
    mode = par[4]
    j = par[5]
    gen = par[6]
    tq = par[7]
    tou, cov, atr, tag, pmap, lut, pal, tint, idxb, nb, offs, old, mark = bufs
    d = 0
    for k in range(cnt):
        i = tou[k]
        v = cov[i]
        cov[i] = 0
        if not v:
            continue
        at = atr[i]
        if mode == 0:
            if at & 0x40:
                r, g, b = par[11], par[12], par[13]
            else:
                r, g, b = par[8], par[9], par[10]
        else:
            ci = (i if mode == 1 else tag[i]) * 3
            r, g, b = pal[ci], pal[ci + 1], pal[ci + 2]
        tn = at & 0x3F
        if tn:
            ti = (tn - 1) * 3
            itq = 256 - tq
            r = (r * itq + tint[ti] * tq) >> 8
            g = (g * itq + tint[ti + 1] * tq) >> 8
            b = (b * itq + tint[ti + 2] * tq) >> 8
        r = lut[r]
        g = lut[g]
        b = lut[b]
        px = pmap[i]
        mark[px] = gen
        o = idxb[px]
        iv = 256 - v
        oc = o + ro
        c = nb[oc]
        offs[j] = oc
        old[j] = c
        if v < 256:
            r = (r * v + c * iv) >> 8
        nb[oc] = r
        d += r - c
        oc = o + go
        c = nb[oc]
        offs[j + 1] = oc
        old[j + 1] = c
        if v < 256:
            g = (g * v + c * iv) >> 8
        nb[oc] = g
        d += g - c
        oc = o + bo
        c = nb[oc]
        offs[j + 2] = oc
        old[j + 2] = c
        if v < 256:
            b = (b * v + c * iv) >> 8
        nb[oc] = b
        d += b - c
        j += 3
    par[5] = j
    return d


def _fill_lut_py(par, bufs):
    pq = par[0]
    fq = par[1]
    lo = par[2]
    cq = bufs[0]
    lut = bufs[1]
    for v in range(256):
        cv = cq[v]
        o = (pq * cv + 4194304) >> 23
        if o == 0:
            if v >= lo or (fq and ((fq * cv + 4194304) >> 23) >= 1):
                o = 1
        elif o > 255:
            o = 255
        lut[v] = o


def _build_ops():
    if not IS_MICROPYTHON:
        return (_clear_py, _scale_py, _restore_ov_py,
                _ov_dim_batch_py, _ov_set_batch_py, _lerp_py, _compose_lut2_py, _ov_marquee_batch_py, _fill_lut_py)
    import micropython

    def _chk(name, fn):
        try:
            return fn()
        except Exception as e:
            print("[lumitron_out] viper %s (%s)" % (name, e))
            return None

    def _mk_clear():
        @micropython.viper
        def _v(buf, n: int):
            p = ptr8(buf)  # noqa: F821
            i = 0
            while i < n:
                p[i] = 0
                i += 1
        bv = bytearray([5, 9, 255, 1, 7, 3])
        bp = bytearray(bv)
        _v(bv, 5)
        _clear_py(bp, 5)
        if bv != bp:
            raise ValueError()
        return _v

    def _mk_scale():
        @micropython.viper
        def _v(buf, n: int, k_q8: int):
            p = ptr8(buf)  # noqa: F821
            i = 0
            while i < n:
                v = int(p[i])
                if v != 0:
                    p[i] = (v * k_q8) >> 8
                i += 1
        bv = bytearray([0, 1, 77, 128, 255, 200])
        bp = bytearray(bv)
        _v(bv, 5, 173)
        _scale_py(bp, 5, 173)
        if bv != bp:
            raise ValueError()
        return _v

    def _mk_restore():
        @micropython.viper
        def _v(nb_o, offs_o, old_o, n: int):
            nb = ptr8(nb_o)  # noqa: F821
            offs = ptr16(offs_o)  # noqa: F821
            old = ptr8(old_o)  # noqa: F821
            j = n - 1
            while j >= 0:
                nb[int(offs[j])] = int(old[j])
                j -= 1
        bv = bytearray([9] * 6)
        bp = bytearray(bv)
        to = array("H", [1, 4, 1])
        tl = bytearray([20, 30, 50])
        _v(bv, to, tl, 3)
        _restore_ov_py(bp, to, tl, 3)
        if bv != bp:
            raise ValueError()
        return _v

    def _test_batch(vfn, pfn, par_init, j_idx):
        px = array("H", [2, 0])
        ix = array("H", [3, 6, 0])
        nv = bytearray([100, 150, 200, 50, 60, 70, 10, 20, 30])
        np_ = bytearray(nv)
        ov, op = array("H", [0] * 9), array("H", [0] * 9)
        lv, lp = bytearray(9), bytearray(9)
        mv, mp = bytearray(3), bytearray(3)
        pv, pp = array("i", par_init), array("i", par_init)
        dv = vfn(pv, (px, ix, nv, ov, lv, mv))
        dp = pfn(pp, (px, ix, np_, op, lp, mp))
        if dv != dp or pv[j_idx] != pp[j_idx] or nv != np_ or ov != op or lv != lp or mv != mp:
            raise ValueError()
        return vfn

    def _mk_dim():
        @micropython.viper
        def _v(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821
            cnt = int(par[0])
            kq8 = int(par[1])
            j = int(par[2])
            gen = int(par[3])
            px = ptr16(bufs[0])  # noqa: F821
            idxb = ptr16(bufs[1])  # noqa: F821
            nb = ptr8(bufs[2])  # noqa: F821
            offs = ptr16(bufs[3])  # noqa: F821
            old = ptr8(bufs[4])  # noqa: F821
            mark = ptr8(bufs[5])  # noqa: F821
            d = 0
            k = 0
            while k < cnt:
                p = int(px[k])
                mark[p] = gen
                o = int(idxb[p])
                e = o + 3
                while o < e:
                    v = int(nb[o])
                    offs[j] = o
                    old[j] = v
                    nv = (v * kq8) >> 8
                    nb[o] = nv
                    d += nv - v
                    j += 1
                    o += 1
                k += 1
            par[2] = j
            return d
        return _test_batch(_v, _ov_dim_batch_py, [2, 128, 1, 7], 2)

    def _mk_set():
        @micropython.viper
        def _v(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821
            cnt = int(par[0])
            ro = int(par[1])
            go = int(par[2])
            bo = int(par[3])
            r = int(par[4])
            g = int(par[5])
            b = int(par[6])
            j = int(par[7])
            gen = int(par[8])
            px = ptr16(bufs[0])  # noqa: F821
            idxb = ptr16(bufs[1])  # noqa: F821
            nb = ptr8(bufs[2])  # noqa: F821
            offs = ptr16(bufs[3])  # noqa: F821
            old = ptr8(bufs[4])  # noqa: F821
            mark = ptr8(bufs[5])  # noqa: F821
            d = 0
            k = 0
            while k < cnt:
                p = int(px[k])
                mark[p] = gen
                o = int(idxb[p])
                i = o + ro
                v = int(nb[i])
                offs[j] = i
                old[j] = v
                nb[i] = r
                d += r - v
                i = o + go
                v = int(nb[i])
                offs[j + 1] = i
                old[j + 1] = v
                nb[i] = g
                d += g - v
                i = o + bo
                v = int(nb[i])
                offs[j + 2] = i
                old[j + 2] = v
                nb[i] = b
                d += b - v
                j += 3
                k += 1
            par[7] = j
            return d
        return _test_batch(_v, _ov_set_batch_py, [2, 1, 0, 2, 12, 34, 56, 1, 9], 7)

    def _mk_lerp():
        @micropython.viper
        def _v(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            n = int(par[0])
            w0 = int(par[1])
            w1 = int(par[2])
            a = ptr8(bufs[0])  # noqa: F821
            b = ptr8(bufs[1])  # noqa: F821
            dst = ptr8(bufs[2])  # noqa: F821
            i = 0
            while i < n:
                dst[i] = (int(a[i]) * w0 + int(b[i]) * w1) >> 8
                i += 1
        ta = bytearray([0, 100, 255, 42])
        tb = bytearray([255, 200, 10, 99])
        dv, dp = bytearray(4), bytearray(4)
        tp = array("i", [4, 100, 156])
        _v(tp, (ta, tb, dv))
        _lerp_py(tp, (ta, tb, dp))
        if dv != dp:
            raise ValueError()
        return _v

    def _mk_comp():
        @micropython.viper
        def _v(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            n = int(par[0])
            w0 = int(par[1])
            w1 = int(par[2])
            amb = ptr8(bufs[0])  # noqa: F821
            l0 = ptr8(bufs[1])  # noqa: F821
            l1 = ptr8(bufs[2])  # noqa: F821
            lut = ptr8(bufs[3])  # noqa: F821
            dst = ptr8(bufs[4])  # noqa: F821
            i = 0
            while i < n:
                v = int(amb[i]) + ((int(l0[i]) * w0 + int(l1[i]) * w1) >> 8)
                if v > 255:
                    v = 255
                dst[i] = int(lut[v])
                i += 1
        ta = bytearray([10, 200, 250, 0])
        t0 = bytearray([100, 200, 100, 50])
        t1 = bytearray([50, 100, 200, 255])
        tl = bytearray([(v * 3 + 7) & 255 for v in range(256)])
        dv, dp = bytearray(4), bytearray(4)
        tp = array("i", [4, 180, 76])
        _v(tp, (ta, t0, t1, tl, dv))
        _compose_lut2_py(tp, (ta, t0, t1, tl, dp))
        if dv != dp:
            raise ValueError()
        return _v

    def _mk_marquee():
        @micropython.viper
        def _v(par_o, bufs) -> int:
            par = ptr32(par_o)  # noqa: F821
            cnt = int(par[0])
            j = int(par[5])
            tou = ptr16(bufs[0])  # noqa: F821
            cov = ptr16(bufs[1])  # noqa: F821
            atr = ptr8(bufs[2])  # noqa: F821
            tag = ptr8(bufs[3])  # noqa: F821
            pmap = ptr16(bufs[4])  # noqa: F821
            lut = ptr8(bufs[5])  # noqa: F821
            pal = ptr8(bufs[6])  # noqa: F821
            tint = ptr8(bufs[7])  # noqa: F821
            idxb = ptr16(bufs[8])  # noqa: F821
            nb = ptr8(bufs[9])  # noqa: F821
            offs = ptr16(bufs[10])  # noqa: F821
            old = ptr8(bufs[11])  # noqa: F821
            mark = ptr8(bufs[12])  # noqa: F821
            d = 0
            k = 0
            while k < cnt:
                i = int(tou[k])
                v = int(cov[i])
                cov[i] = 0
                if v != 0:
                    o = int(atr[i])
                    t = int(par[4])
                    if t == 0:
                        if (o & 0x40) != 0:
                            r = int(par[11])
                            g = int(par[12])
                            b = int(par[13])
                        else:
                            r = int(par[8])
                            g = int(par[9])
                            b = int(par[10])
                    else:
                        if t == 1:
                            t = i * 3
                        else:
                            t = int(tag[i]) * 3
                        r = int(pal[t])
                        g = int(pal[t + 1])
                        b = int(pal[t + 2])
                    t = o & 0x3F
                    if t != 0:
                        t = (t - 1) * 3
                        c = int(par[7])
                        iv = 256 - c
                        r = (r * iv + int(tint[t]) * c) >> 8
                        g = (g * iv + int(tint[t + 1]) * c) >> 8
                        b = (b * iv + int(tint[t + 2]) * c) >> 8
                    r = int(lut[r])
                    g = int(lut[g])
                    b = int(lut[b])
                    t = int(pmap[i])
                    mark[t] = int(par[6])
                    o = int(idxb[t])
                    iv = 256 - v
                    t = o + int(par[1])
                    c = int(nb[t])
                    offs[j] = t
                    old[j] = c
                    if v < 256:
                        r = (r * v + c * iv) >> 8
                    nb[t] = r
                    d += r - c
                    t = o + int(par[2])
                    c = int(nb[t])
                    offs[j + 1] = t
                    old[j + 1] = c
                    if v < 256:
                        g = (g * v + c * iv) >> 8
                    nb[t] = g
                    d += g - c
                    t = o + int(par[3])
                    c = int(nb[t])
                    offs[j + 2] = t
                    old[j + 2] = c
                    if v < 256:
                        b = (b * v + c * iv) >> 8
                    nb[t] = b
                    d += b - c
                    j += 3
                k += 1
            par[5] = j
            return d

        tu = array("H", [0, 1, 2])
        at = bytearray([0, 0x41, 2])
        tg = bytearray([1, 0, 2])
        pm = array("H", [2, 0, 1])
        ix = array("H", [3, 6, 0])
        lt = bytearray([(v * 3 + 5) & 255 for v in range(256)])
        pl = bytearray([20, 40, 60, 80, 100, 120, 140, 160, 180])
        tn = bytearray([255, 60, 90, 80, 230, 110])
        for md in (0, 1, 2):
            cv, cp = array("H", [256, 128, 256]), array("H", [256, 128, 256])
            nv = bytearray([10, 20, 30, 40, 50, 60, 70, 80, 90])
            np_ = bytearray(nv)
            ov, op = array("H", [0] * 12), array("H", [0] * 12)
            lv, lp = bytearray(12), bytearray(12)
            mv, mp = bytearray(3), bytearray(3)
            pv = array("i", [3, 1, 0, 2, md, 1, 7, 159, 250, 180, 40, 50, 225, 255])
            pp = array("i", pv)
            dv = _v(pv, (tu, cv, at, tg, pm, lt, pl, tn, ix, nv, ov, lv, mv))
            dp = _ov_marquee_batch_py(pp, (tu, cp, at, tg, pm, lt, pl, tn, ix, np_, op, lp, mp))
            if dv != dp or pv[5] != pp[5] or cv != cp or nv != np_ or ov != op or lv != lp or mv != mp:
                raise ValueError()
        return _v

    def _mk_fill_lut():
        @micropython.viper
        def _v(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            pq = int(par[0])
            fq = int(par[1])
            lo = int(par[2])
            cq = ptr16(bufs[0])  # noqa: F821
            lut = ptr8(bufs[1])  # noqa: F821
            v = 0
            while v < 256:
                cv = int(cq[v])
                o = (pq * cv + 4194304) >> 23
                if o == 0:
                    if v >= lo:
                        o = 1
                    elif fq != 0:
                        if ((fq * cv + 4194304) >> 23) >= 1:
                            o = 1
                elif o > 255:
                    o = 255
                lut[v] = o
                v += 1
        tc = _curve_q15(LED_GAMMA)
        lv, lp = bytearray(256), bytearray(256)
        for tl in ((12800, 0, SHADOW_LIFT_MIN), (512, 12800, 256), (0, 0, 256)):
            tp = array("i", tl)
            _v(tp, (tc, lv))
            _fill_lut_py(tp, (tc, lp))
            if lv != lp:
                raise ValueError()
        return _v

    return (
        _chk("clear", _mk_clear) or _clear_py,
        _chk("scale", _mk_scale) or _scale_py,
        _chk("restore", _mk_restore) or _restore_ov_py,
        _chk("dim", _mk_dim) or _ov_dim_batch_py,
        _chk("set", _mk_set) or _ov_set_batch_py,
        _chk("lerp", _mk_lerp) or _lerp_py,
        _chk("comp", _mk_comp) or _compose_lut2_py,
        _chk("marquee", _mk_marquee) or _ov_marquee_batch_py,
        _chk("fill_lut", _mk_fill_lut) or _fill_lut_py,
    )


CLEARBUF, SCALEBUF, RESTORE_OV, OV_DIM_BATCH, OV_SET_BATCH, LERPBUF, COMPOSE_LUT2, OV_MARQUEE_BATCH, FILL_LUT = _build_ops()


class Overlay:
    """Base class for things drawn on top of every scene (clock, weather, ...).

    draw(out) paints into np.buf only through out.ov_set() / out.ov_dim(), which record the
    original bytes (restored after the frame is sent, so scenes that do not rewrite every
    pixel never see overlay ghosts) and the exact change in output current (counted by the
    ACL before transmitting). Overlay colors should go through out.ov_rgb(color, scale) so
    they follow the global brightness, the coordinator's fades, the master dim and the
    current limiter.
    Set `name` so the coordinator / PC can address it (and scenes can hide it).
    """

    visible = True

    def changed(self):
        """True if the overlay would look different now (event-driven scenes re-present)."""
        return False

    def frame_ms(self):
        """Desired frame interval in ms while this overlay is animating, or None."""
        return None

    def draw(self, out):
        pass


class Output:
    def __init__(self, cfg, idx_flat, np, power, brightness=0.30, lift=True, gamma=LED_GAMMA):
        self.cfg = cfg
        self.cols = cfg["cols"]
        self.rows = cfg["rows"]
        self.n = self.cols * self.rows
        self.np = np
        self.nb = np.buf
        self.power = power
        order = getattr(np, "ORDER", (1, 0, 2, 3))
        self.ro, self.go, self.bo = order[0], order[1], order[2]
        self.idxb = array("H", [i * 3 for i in idx_flat])
        self.fb = bytearray(self.n * 3)
        self.lut = bytearray(256)
        self.brightness = brightness  # scene's nominal peak for source white (max_brightness under coord)
        self.rel = 1.0                # effective standard brightness 0..1 (per-scene x global)
        self.hdr_rel = 1.0            # effective HDR peak 0..1 (per-scene x global)
        self.ov_master = 1.0          # global standard brightness 0..1: master for overlay peaks
        self.exposure = 1.0           # scene/theme exposure
        self.level = 1.0              # coordinator scene fade (0..1)
        self.dim = 1.0                # master dim from the PC / schedule (0..1), survives scenes
        self.acl = 1.0                # current limiter scale (0..1)
        self.lift = lift
        self.gamma = gamma            # 2.2 for sRGB palettes; 1.0 = legacy linear look
        self.hue_guard = False
        self.acl_per_frame = False
        self.hdr = []                 # this frame's HDR highlights: (pixel, r, g, b) PWM, see above
        self.overlays = []
        self.scene_hidden = ()        # overlay names the current scene hides (HIDE_OVERLAYS)
        self._last_ov_vis = None      # overlay visibility signature at the last present
        self._last_rail = power.rail
        self.est_ma = 0.0             # last frame's estimate incl. quiescent draw
        self.led_ma = 0.0             # last frame's lit-LED estimate
        self.blanked = 0              # frames blanked because nothing fit
        self.acl_trips = 0
        self.emergency_fits = 0       # lit frames re-sent at once because the rail dropped
        self._presenting = False      # inside present(): it re-checks the budget before sending
        power.on_drop = self.emergency_fit  # fast current protection (lumitron_power)
        self._lut_s = -1
        self._lut_g = -1.0
        self._lut_l = False
        self._lut_h = False
        self._ov_cap = self.n * 3
        self._ov_offs = array("H", [0] * self._ov_cap)  # np.buf byte offsets touched by overlays/HDR
        self._ov_old = bytearray(self._ov_cap)           # their original values (restored after write)
        self._ov_len = 0
        self._ov_mark = bytearray(self.n)                # per-pixel overlay ownership stamp
        self._ov_gen = 1
        self._ov_delta = 0
        self._ov_par = array("i", [0, self.ro, self.go, self.bo, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
        self._dim_par = array("i", [0, 0, 0, 0])
        self._ov_lut = bytearray(256)
        self._ov_lut_p = -1
        self._ov_lut_f = -1
        self._ov_lut_g = 0.0
        self._par = array("i", [self.n, self.ro, self.go, self.bo, SHADOW_LIFT_MIN, 0, HUE_GUARD_Q8])
        self._bufs = (self.fb, self.lut, self.idxb, self.nb)
        self.kernel = KERNEL_NAME

    def _ov_grow(self, need):
        cap = self._ov_cap
        step = self.n * 3
        while cap < need:
            cap += step
        no = array("H", [0] * cap)
        nv = bytearray(cap)
        k = self._ov_len
        oo = self._ov_offs
        ol = self._ov_old
        for i in range(k):
            no[i] = oo[i]
            nv[i] = ol[i]
        self._ov_offs = no
        self._ov_old = nv
        self._ov_cap = cap

    def set_index_table(self, idx_flat):
        """Update logical-pixel -> np.buf byte offsets in place (runtime orientation change)."""
        idxb = self.idxb
        for i, p in enumerate(idx_flat):
            idxb[i] = p * 3
        self._lut_s = -1

    def reset_scene(self, brightness=0.30):
        """Back to defaults before a new scene starts (the coordinator keeps level/overlays)."""
        self.brightness = brightness
        self.exposure = 1.0
        self.gamma = LED_GAMMA
        self.lift = True
        self.hue_guard = False
        self.acl_per_frame = False
        self.acl = 1.0
        self.hdr = []
        self._lut_s = -1
        self.clear()
        CLEARBUF(self.nb, len(self.nb))  # raw scenes write np.buf directly: start them from black too

    # --- LUT ------------------------------------------------------------------
    def scale(self):
        # Clamp the nominal peak first, then apply the ACL, so the limiter always bites
        # even when brightness * exposure exceeds the LUT ceiling.
        s = self.brightness
        if self.rel != 1.0:
            s *= self.rel
        if self.exposure != 1.0:
            s *= self.exposure
        if self.level != 1.0:
            s *= self.level
        if self.dim != 1.0:
            s *= self.dim
        if s > MAX_LUT_SCALE:
            s = MAX_LUT_SCALE
        elif s < 0.0:
            s = 0.0
        return s if self.acl == 1.0 else s * self.acl

    def lut_key(self):
        return (int(self.scale() * 4000), self.gamma, self.lift, self.hue_guard)

    def update_lut(self):
        """Rebuild the LUT (and hue guard zone) only when the effective scale changed noticeably."""
        s = self.scale()
        si = int(s * 4000)
        if si != self._lut_s or self.gamma != self._lut_g or self.lift != self._lut_l or self.hue_guard != self._lut_h:
            self._lut_s = si
            self._lut_g = self.gamma
            self._lut_l = self.lift
            self._lut_h = self.hue_guard
            make_lut(self.lut, s, self.lift, self.gamma)
            if self.hue_guard and self.lift and 255.0 * s >= LIFT_MIN_PEAK:
                self._par[5] = lift_zone_hi(s, self.gamma)
            else:
                self._par[5] = 0
        return self.lut

    def _ov_shown(self, ov):
        return ov.visible and getattr(ov, "name", None) not in self.scene_hidden

    def _ov_signature(self):
        # ov_master is part of it: a global change must re-present overlays even when the
        # scene scale (lut_key) stays the same (blank scene, held frames, rel x global unchanged)
        mask = 1
        hidden = self.scene_hidden
        for ov in self.overlays:
            mask = (mask << 1) | (1 if (ov.visible and getattr(ov, "name", None) not in hidden) else 0)
        return (mask << 13) | (int(self.ov_master * 4000) & 0x1FFF)

    def overlay_frame_ms(self):
        """Minimum requested frame interval (ms) across visible overlays, or None."""
        best = None
        for ov in self.overlays:
            if self._ov_shown(ov):
                ms = ov.frame_ms()
                if ms is not None and (best is None or ms < best):
                    best = ms
        return best

    def needs_refresh(self):
        """True when a re-present would change the output: fade/dim level, overlay content or
        visibility, or a power-rail change / over-budget frame (event-driven scenes that hold
        a still image must re-present so the current limiter sees the new budget)."""
        rail = self.power.poll()
        if rail != self._last_rail or self.led_ma > self.power.led_budget_ma():
            return True
        if (int(self.scale() * 4000) != self._lut_s or self.gamma != self._lut_g
                or self.lift != self._lut_l or self.hue_guard != self._lut_h):
            return True
        if self._ov_signature() != self._last_ov_vis:
            return True
        for ov in self.overlays:
            if self._ov_shown(ov) and ov.changed():
                return True
        return False

    # --- Overlay helpers (used by Overlay.draw) --------------------------------------
    def _ov_pq(self, scale):
        s = scale
        if self.level != 1.0:
            s *= self.level
        if self.dim != 1.0:
            s *= self.dim
        if s > MAX_LUT_SCALE:
            s = MAX_LUT_SCALE
        elif s < 0.0:
            s = 0.0
        full = 255.0 * (s if self.acl == 1.0 else s * self.acl)
        m = self.ov_master
        peak = full * (m if m < 1.0 else 1.0) if m > 0.0 else 0.0
        pq = int(peak * 256.0 + 0.5)
        fq = int(full * 256.0 + 0.5) if (peak > 0.0 and full >= LIFT_MIN_PEAK) else 0
        return pq, fq

    def ov_lut(self, scale, gamma=LED_GAMMA):
        """Cached 256-byte sRGB -> PWM LUT matching ov_rgb() bit-for-bit."""
        pq, fq = self._ov_pq(scale)
        lut = self._ov_lut
        if pq != self._ov_lut_p or fq != self._ov_lut_f or gamma != self._ov_lut_g:
            self._ov_lut_p = pq
            self._ov_lut_f = fq
            self._ov_lut_g = gamma
            _LUT_PAR[0] = pq
            _LUT_PAR[1] = fq
            _LUT_PAR[2] = 256
            FILL_LUT(_LUT_PAR, (_curve_q15(gamma), lut))
        return lut

    def ov_rgb(self, color, scale, gamma=LED_GAMMA):
        """PWM (r, g, b) for an overlay color at its own peak `scale`, times the global
        brightness (ov_master), fade level, master dim and ACL (no LUT allocation: three
        lookups in the cached Q15 curve).

        A channel the overlay lights without the global dimmer keeps at least PWM 1 (the
        make_lut shadow lift, gated by the same LIFT_MIN_PEAK on the undimmed peak), so a
        low global brightness dims the clock instead of dropping channels (no hue shift or
        vanishing digits); fades and the ACL still reach black. Global 0 is black."""
        pq, fq = self._ov_pq(scale)
        c = _curve_q15(gamma)
        c0 = c[color[0]]
        o0 = (pq * c0 + 4194304) >> 23
        if o0 == 0 and fq and ((fq * c0 + 4194304) >> 23) >= 1:
            o0 = 1
        elif o0 > 255:
            o0 = 255
        c1 = c[color[1]]
        o1 = (pq * c1 + 4194304) >> 23
        if o1 == 0 and fq and ((fq * c1 + 4194304) >> 23) >= 1:
            o1 = 1
        elif o1 > 255:
            o1 = 255
        c2 = c[color[2]]
        o2 = (pq * c2 + 4194304) >> 23
        if o2 == 0 and fq and ((fq * c2 + 4194304) >> 23) >= 1:
            o2 = 1
        elif o2 > 255:
            o2 = 255
        return o0, o1, o2

    def ov_set(self, px, r, g, b):
        """Set visible pixel px (row-major y * cols + x) to PWM (r, g, b)."""
        j = self._ov_len
        if j + 3 > self._ov_cap:
            self._ov_grow(j + 3)
        o = self.idxb[px]
        nb = self.nb
        offs = self._ov_offs
        old = self._ov_old
        self._ov_mark[px] = self._ov_gen
        i0 = o + self.ro
        i1 = o + self.go
        i2 = o + self.bo
        c0 = nb[i0]
        c1 = nb[i1]
        c2 = nb[i2]
        offs[j] = i0
        old[j] = c0
        offs[j + 1] = i1
        old[j + 1] = c1
        offs[j + 2] = i2
        old[j + 2] = c2
        self._ov_len = j + 3
        nb[i0] = r
        nb[i1] = g
        nb[i2] = b
        self._ov_delta += (r - c0) + (g - c1) + (b - c2)

    def ov_dim(self, px, k_q8):
        """Darken visible pixel px to k_q8 / 256 of its current output."""
        j = self._ov_len
        if j + 3 > self._ov_cap:
            self._ov_grow(j + 3)
        o = self.idxb[px]
        nb = self.nb
        offs = self._ov_offs
        old = self._ov_old
        self._ov_mark[px] = self._ov_gen
        v0 = nb[o]
        v1 = nb[o + 1]
        v2 = nb[o + 2]
        offs[j] = o
        old[j] = v0
        offs[j + 1] = o + 1
        old[j + 1] = v1
        offs[j + 2] = o + 2
        old[j + 2] = v2
        self._ov_len = j + 3
        n0 = (v0 * k_q8) >> 8
        n1 = (v1 * k_q8) >> 8
        n2 = (v2 * k_q8) >> 8
        nb[o] = n0
        nb[o + 1] = n1
        nb[o + 2] = n2
        self._ov_delta += (n0 - v0) + (n1 - v1) + (n2 - v2)

    def ov_blend(self, px, r, g, b, alpha_q8):
        """Blend PWM (r, g, b) over visible pixel px at alpha_q8 / 256 in linear light."""
        if alpha_q8 <= 0:
            return
        if alpha_q8 >= 256:
            self.ov_set(px, r, g, b)
            return
        j = self._ov_len
        if j + 3 > self._ov_cap:
            self._ov_grow(j + 3)
        o = self.idxb[px]
        nb = self.nb
        offs = self._ov_offs
        old = self._ov_old
        self._ov_mark[px] = self._ov_gen
        ia = 256 - alpha_q8
        i0 = o + self.ro
        i1 = o + self.go
        i2 = o + self.bo
        c0 = nb[i0]
        c1 = nb[i1]
        c2 = nb[i2]
        offs[j] = i0
        old[j] = c0
        offs[j + 1] = i1
        old[j + 1] = c1
        offs[j + 2] = i2
        old[j + 2] = c2
        self._ov_len = j + 3
        n0 = (r * alpha_q8 + c0 * ia) >> 8
        n1 = (g * alpha_q8 + c1 * ia) >> 8
        n2 = (b * alpha_q8 + c2 * ia) >> 8
        nb[i0] = n0
        nb[i1] = n1
        nb[i2] = n2
        self._ov_delta += (n0 - c0) + (n1 - c1) + (n2 - c2)

    def ov_dim_px(self, px_arr, k_q8, cnt=None):
        """Batch darken logical pixel indices in px_arr (array('H') or sequence) to k_q8 / 256."""
        if cnt is None:
            cnt = len(px_arr)
        if not cnt:
            return
        if not isinstance(px_arr, array):
            for i in range(cnt):
                self.ov_dim(px_arr[i], k_q8)
            return
        j = self._ov_len
        need = j + cnt * 3
        if need > self._ov_cap:
            self._ov_grow(need)
        par = self._dim_par
        par[0] = cnt
        par[1] = k_q8
        par[2] = j
        par[3] = self._ov_gen
        self._ov_delta += OV_DIM_BATCH(par, (px_arr, self.idxb, self.nb, self._ov_offs, self._ov_old, self._ov_mark))
        self._ov_len = par[2]

    def ov_paint_marquee(self, cnt, tou, cov, atr, tag, pmap, lut, pal, tint, mode, fc, fc2, tq):
        """Batch-paint touched marquee overlay pixels through `lut` into np.buf, clearing `cov`."""
        if not cnt:
            return
        j = self._ov_len
        need = j + cnt * 3
        if need > self._ov_cap:
            self._ov_grow(need)
        par = self._ov_par
        par[0] = cnt
        par[4] = mode
        par[5] = j
        par[6] = self._ov_gen
        par[7] = tq
        par[8] = fc[0]
        par[9] = fc[1]
        par[10] = fc[2]
        par[11] = fc2[0]
        par[12] = fc2[1]
        par[13] = fc2[2]
        self._ov_delta += OV_MARQUEE_BATCH(
            par,
            (tou, cov, atr, tag, pmap, lut, lut if pal is None else pal, tint,
             self.idxb, self.nb, self._ov_offs, self._ov_old, self._ov_mark),
        )
        self._ov_len = par[5]

    def ov_set_px(self, px_arr, r, g, b):
        """Batch set logical pixel indices in px_arr (array('H') or sequence) to PWM (r, g, b)."""
        cnt = len(px_arr)
        if not cnt:
            return
        if not isinstance(px_arr, array):
            for p in px_arr:
                self.ov_set(p, r, g, b)
            return
        j = self._ov_len
        need = j + cnt * 3
        if need > self._ov_cap:
            self._ov_grow(need)
        par = self._ov_par
        par[0] = cnt
        par[4] = r
        par[5] = g
        par[6] = b
        par[7] = j
        par[8] = self._ov_gen
        self._ov_delta += OV_SET_BATCH(par, (px_arr, self.idxb, self.nb, self._ov_offs, self._ov_old, self._ov_mark))
        self._ov_len = par[7]

    # --- Frame output ------------------------------------------------------------
    def clear(self):
        CLEARBUF(self.fb, len(self.fb))

    def blank(self):
        """All LEDs off, immediately."""
        self.clear()
        CLEARBUF(self.nb, len(self.nb))
        if hasattr(self.np, "last_render"):
            self.np.last_render = 0.0  # desktop simulator: never rate-limit a blank
        self.np.write()

    def _draw_overlays(self):
        """Paint every visible overlay; returns the change in output levels."""
        self._ov_delta = 0
        self._ov_len = 0
        gen = self._ov_gen + 1
        if gen > 255:
            CLEARBUF(self._ov_mark, self.n)
            gen = 1
        self._ov_gen = gen
        self._last_ov_vis = self._ov_signature()
        for ov in self.overlays:
            if self._ov_shown(ov):
                try:
                    ov.draw(self)
                except Exception as e:
                    # A broken overlay must never take the scene down: switch it off
                    ov.visible = False
                    print("[lumitron_out] overlay %s disabled: %r" % (getattr(ov, "name", ov), e))
        return self._ov_delta

    def _restore_overlays(self):
        """Put back the scene's bytes under the overlays (newest first)."""
        n = self._ov_len
        if not n:
            return
        RESTORE_OV(self.nb, self._ov_offs, self._ov_old, n)
        self._ov_len = 0

    def _apply_hdr(self, headroom_ma):
        """Raise this frame's HDR highlights in np.buf (see the module docstring); returns the
        output levels added. The bytes they change are recorded with the overlays' so the
        post-write restore puts them back (raw scenes never see HDR ghosts)."""
        lst = self.hdr
        w = self.level * self.dim * self.hdr_rel * self.acl
        cap = (HDR_BUDGET_MA if headroom_ma > HDR_BUDGET_MA else headroom_ma) / MA_PER_LEVEL
        if w <= 0.0 or cap <= 0.0:
            return 0
        want = 0
        for _, r, g, b in lst:
            want += r + g + b
        want *= w
        if want <= 0:
            return 0
        if want > cap:
            w *= cap / want
        need = self._ov_len + len(lst) * 3
        if need > self._ov_cap:
            self._ov_grow(need)
        nb = self.nb
        idxb = self.idxb
        offs = self._ov_offs
        old = self._ov_old
        j = self._ov_len
        has_ov = j > 0
        mark = self._ov_mark
        gen = self._ov_gen
        ro = self.ro
        go = self.go
        bo = self.bo
        n = self.n
        added = 0
        for p, r, g, b in lst:
            if p < 0 or p >= n:
                continue
            if has_ov and mark[p] == gen:
                continue  # an overlay owns this pixel
            o = idxb[p]
            v = int(r * w)
            if v > 255:
                v = 255
            i = o + ro
            cur = nb[i]
            if v > cur:
                offs[j] = i
                old[j] = cur
                j += 1
                nb[i] = v
                added += v - cur
            v = int(g * w)
            if v > 255:
                v = 255
            i = o + go
            cur = nb[i]
            if v > cur:
                offs[j] = i
                old[j] = cur
                j += 1
                nb[i] = v
                added += v - cur
            v = int(b * w)
            if v > 255:
                v = 255
            i = o + bo
            cur = nb[i]
            if v > cur:
                offs[j] = i
                old[j] = cur
                j += 1
                nb[i] = v
                added += v - cur
        self._ov_len = j
        return added

    def _scale_nb(self, k):
        if k <= 0.0:
            CLEARBUF(self.nb, len(self.nb))
        else:
            SCALEBUF(self.nb, len(self.nb), int(k * 256))

    def emergency_fit(self):
        """Fast current protection (Power.on_drop): the main rail just dropped, so the LEDs
        lit now may draw more than the USB rail can give. Scale the last frame into the new
        budget and re-send it at once instead of waiting for the scene's next frame. During
        present() the frame is not finished yet: present() re-checks the budget before it
        transmits, so nothing is sent from here."""
        if self._presenting:
            return
        budget = self.power.led_budget_ma()
        est = self.led_ma
        if est <= budget:
            return
        k = (budget / est) * 0.97 if budget > 0 else 0.0
        self._fit_now(k)
        self.led_ma = est * k
        self.est_ma = self.led_ma + self.power.quiescent_ma
        self.np.write()

    def _fit_now(self, k):
        self._scale_nb(k)
        a = self.acl * k
        self.acl = ACL_MIN if a < ACL_MIN else a  # the next frames start from the cut, not 1.0
        self.emergency_fits += 1

    def present(self, raw=False):
        """Flush (unless raw), apply overlays, enforce the budget, transmit."""
        self._presenting = True
        try:
            return self._present(raw)
        finally:
            self._presenting = False

    def _present(self, raw):
        self._last_rail = self.power.poll()
        budget = self.power.led_budget_ma()
        if self.acl_per_frame:
            self.acl = 1.0
        self.update_lut()
        if raw:
            total = SUMBUF(self.nb, len(self.nb)) + self._draw_overlays()
        else:
            total = FLUSH(self._par, self._bufs) + self._draw_overlays()
        est = total * MA_PER_LEVEL
        blanked = False

        if est > budget:
            self.acl_trips += 1
            tries = 0
            while est > budget:
                if tries >= ACL_MAX_TRIES or self.acl <= ACL_MIN or budget <= 0:
                    # Cannot fit (tiny budget or extreme frame): blank rather than overshoot
                    CLEARBUF(self.nb, len(self.nb))
                    self._ov_len = 0            # nothing to restore over a blanked frame
                    est = 0.0
                    self.blanked += 1
                    blanked = True
                    break
                ratio = (budget / est) * 0.97  # headroom so it doesn't re-trip
                if ratio > 0.97:
                    ratio = 0.97
                a = self.acl * ratio
                self.acl = ACL_MIN if a < ACL_MIN else a
                self.update_lut()
                if raw:
                    self._restore_overlays()
                    self._scale_nb(ratio)
                    total = SUMBUF(self.nb, len(self.nb)) + self._draw_overlays()
                else:
                    self._ov_len = 0
                    total = FLUSH(self._par, self._bufs) + self._draw_overlays()
                est = total * MA_PER_LEVEL
                tries += 1
        elif self.acl < 1.0 and est < budget * ACL_RECOVER_BELOW:
            a = self.acl * ACL_RECOVER
            self.acl = 1.0 if a > 1.0 else a

        if self.hdr:
            if not blanked:
                est += self._apply_hdr(budget - est) * MA_PER_LEVEL
            self.hdr = []

        late = self.power.led_budget_ma()
        if late < budget and est > late:
            # The rail dropped while this frame was composed (sense pin IRQ): fit it now.
            k = (late / est) * 0.97 if late > 0 else 0.0
            self._fit_now(k)
            est *= k

        self.led_ma = est
        self.est_ma = est + self.power.quiescent_ma
        self.np.write()
        self._restore_overlays()
        return est
