"""
demo_fire.py -- 2D turbulent hearth fire (async scene for the shared runtime).

Runs standalone (`mpremote run demo_fire.py`, `python3 demo_fire.py`) or as a
coordinator scene via `run(ctx)`. Rendering goes through lumitron_out: the scene
writes sRGB colors into ctx.fb and the shared output stage applies the LED
curve, brightness, power budget and current limiter.

Physics & speed:
  - Per-pixel convection and color rendering run on 8.8 fixed-point integers in
    two @micropython.viper kernels (packed array("i") params + buffer tuple,
    self-tested bit-for-bit against identical pure-Python fallbacks).
  - A precomputed 32x64 periodic 2-octave smooth turbulence field scrolls upward
    with the flames, carving organic valleys, wavering color boundaries, and
    pinching upper flame necks into detached rising wisps.
  - Lateral air-entrainment cooling erodes flame flanks so tongues taper cleanly
    into ragged pointed tips without any flat horizontal ceiling cutoff.
  - Persistent roaming thermal jets at the base lift bright incandescent cores
    up and down organically; sparks and wisps detach from actual flame tip heights.
  - Speed down to 0.1x uses frame-interpolated heat buffers inside the render
    kernel so slow motion stays silky smooth at full frame rate.

Options (ctx.params, live-updated via scenes.py):
  palette     classic | campfire | candle | blue | green   (default classic)
  height      0.4 .. 1.4  flame reach multiplier           (default 1.0)
  turbulence  0.3 .. 2.0  eddy churning & flare intensity  (default 1.0)
  wind        0.0 .. 2.0  horizontal breeze & gust sway    (default 1.0)
  embers      0.0 .. 2.0  rising sparks & detached wisps   (default 1.0)
  speed       0.1 .. 2.5  simulation speed multiplier      (default 1.0)
  brightness  peak for source white                        (default 0.06)
  gamma       2.2 = panel-correct sRGB curve               (default 2.2)
"""

import math
import random
from array import array

import lumitron_run

try:
    import micropython  # noqa: F401
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

TITLE = "2D CELLULAR FIRE"
BRIGHTNESS = 0.06    # peak for source white (~0.5-0.8 A on 21x32); ACL caps to budget
GAMMA = 2.2
FRAME_MS = 25        # ~40 FPS for fluid flame dancing

TURB_W = 32
TURB_H = 64
TURB_WM = TURB_W - 1
TURB_HM = TURB_H - 1

NOISE_BITS = 10
NOISE_LEN = 1 << NOISE_BITS          # 1024-byte micro-flicker table
NOISE_MASK = NOISE_LEN - 1

FLICKER_MIN_Q8 = 238                 # ~0.93 * 256
FLICKER_SPAN_Q8 = 36                 # ~0.14 * 256
SWAY_BIAS = 512                      # unsigned offset for signed sway_y in array("H")
MAX_PARTICLES = 20
MAX_JETS = 4


def _build_turb():
    """Deterministic 32x64 periodic 2-octave smooth value-noise tile (0..255)."""
    s = 0x13579BDF

    def nxt():
        nonlocal s
        s = (s * 1103515245 + 12345) & 0x7FFFFFFF
        return (s >> 16) & 255

    acc = [0.0] * (TURB_W * TURB_H)
    for gw, gh, amp in ((8, 16, 0.58), (16, 32, 0.42)):
        grid = [nxt() for _ in range(gw * gh)]
        sx = TURB_W // gw
        sy = TURB_H // gh
        for y in range(TURB_H):
            gy0 = (y // sy) % gh
            gy1 = (gy0 + 1) % gh
            fy = (y % sy) / float(sy)
            fy = fy * fy * (3.0 - 2.0 * fy)
            r0 = gy0 * gw
            r1 = gy1 * gw
            row = y * TURB_W
            for x in range(TURB_W):
                gx0 = (x // sx) % gw
                gx1 = (gx0 + 1) % gw
                fx = (x % sx) / float(sx)
                fx = fx * fx * (3.0 - 2.0 * fx)
                v00 = grid[r0 + gx0]
                v10 = grid[r0 + gx1]
                v01 = grid[r1 + gx0]
                v11 = grid[r1 + gx1]
                a = v00 + (v10 - v00) * fx
                b = v01 + (v11 - v01) * fx
                acc[row + x] += (a + (b - a) * fy) * amp

    lo = min(acc)
    hi = max(acc)
    span = hi - lo if hi > lo else 1.0
    out = bytearray(TURB_W * TURB_H)
    for i in range(TURB_W * TURB_H):
        v = int((acc[i] - lo) * 255.0 / span + 0.5)
        out[i] = 255 if v > 255 else (0 if v < 0 else v)
    return out


TURB = _build_turb()
_RAD_U8 = 256.0 / 6.283185307179586
SIN_LUT = array("i", [int(round(math.sin(i * 6.283185307179586 / 256.0) * 256.0)) for i in range(256)])

# Palette specs: (heat_stops_bytes [h,r,g,b,...], spark_wisp_bytes [sp_lo,sp_mid,sp_hi,wlo,whi])
# Dark red tips & sparks keep green/blue below SHADOW_LIFT_MIN (24) so WS2812 LEDs stay saturated.
PALETTE_SPECS = {
    "classic": (
        b"\x00\x00\x00\x00\x0b\x00\x00\x00\x1c\x62\x00\x00\x3c\xbc\x0a\x00\x66\xf5\x2c\x00\x94\xff\x74\x00\xc2\xff\xc6\x1c\xe8\xff\xf0\x80\xff\xff\xff\xe4",
        b"\xaf\x08\x00\xff\x5c\x00\xff\xda\x16\x8a\x06\x00\xf2\x3e\x00",
    ),
    "campfire": (
        b"\x00\x00\x00\x00\x0b\x00\x00\x00\x1e\x6a\x00\x00\x40\xc4\x0c\x00\x6c\xf6\x30\x00\x9a\xff\x78\x00\xc8\xff\xc4\x1c\xec\xff\xec\x78\xff\xff\xfc\xd4",
        b"\xbe\x0a\x00\xff\x66\x00\xff\xe0\x18\x92\x08\x00\xf5\x44\x00",
    ),
    "candle": (
        b"\x00\x00\x00\x00\x0b\x00\x00\x00\x20\x74\x08\x00\x48\xda\x2e\x00\x7a\xff\x7a\x06\xae\xff\xc4\x28\xda\xff\xec\x88\xff\xff\xfc\xe2",
        b"\xb4\x0e\x00\xff\x74\x00\xff\xe2\x2a\x9c\x14\x00\xf5\x62\x06",
    ),
    "blue": (
        b"\x00\x00\x00\x00\x0b\x00\x00\x00\x1e\x06\x0c\x70\x44\x0e\x32\xe0\x76\x18\x7a\xff\xac\x42\xc8\xff\xda\xac\xf0\xff\xff\xf4\xfc\xff",
        b"\x0c\x22\xb9\x24\x94\xff\xb9\xf4\xff\x0a\x18\xa0\x26\x8e\xff",
    ),
    "green": (
        b"\x00\x00\x00\x00\x0b\x00\x00\x00\x1e\x00\x48\x0c\x44\x06\x98\x18\x76\x1a\xe0\x26\xac\x6c\xff\x3a\xda\xc6\xff\x94\xff\xf2\xff\xe6",
        b"\x08\x80\x10\x30\xe8\x22\xc4\xff\x6e\x04\x62\x0e\x2a\xe0\x2a",
    ),
}

_LUT_CACHE = {}


def _get_lut(name):
    if name not in PALETTE_SPECS:
        name = "classic"
    lut = _LUT_CACHE.get(name)
    if lut is not None:
        return lut
    st = PALETTE_SPECS[name][0]
    lut = bytearray(256 * 3)
    si = 0
    last = (len(st) >> 2) - 1
    for h in range(256):
        while si + 1 < last and h > st[(si + 1) << 2]:
            si += 1
        b0 = si << 2
        b1 = b0 + 4
        h0, h1 = st[b0], st[b1]
        t = 0.0 if h1 <= h0 else (h - h0) / float(h1 - h0)
        if t < 0.0:
            t = 0.0
        elif t > 1.0:
            t = 1.0
        o = h * 3
        lut[o] = int(st[b0 + 1] + (st[b1 + 1] - st[b0 + 1]) * t + 0.5)
        lut[o + 1] = int(st[b0 + 2] + (st[b1 + 2] - st[b0 + 2]) * t + 0.5)
        lut[o + 2] = int(st[b0 + 3] + (st[b1 + 3] - st[b0 + 3]) * t + 0.5)
    _LUT_CACHE[name] = lut
    return lut


def _max_px(fb, o, r, g, b):
    if r > fb[o]:
        fb[o] = 255 if r > 255 else r
    if g > fb[o + 1]:
        fb[o + 1] = 255 if g > 255 else g
    if b > fb[o + 2]:
        fb[o + 2] = 255 if b > 255 else b


# =============================================================================
# Kernels. Heat H is 8.8 fixed point (heat * 256), row-major (y * cols + x).
#
# convect: par = [cols, rows, tx1, ty1, tx2, ty2, dmin_q8, dspan_q8,
#                 curl_q8, tstep]
#          bufs = (H, dfac_q8[cols], ycool_q8[rows], dwh_half[rows],
#                  edge_q8[rows], sway_y[rows], turb[32*64])
# render:  par = [cols, rows, oc, alpha_q8, flick_min_q8, flick_span_q8]
#          bufs = (H, H_prev, clut[256*3], noise[1024], fb)
# =============================================================================
def _convect_py(par, bufs):
    cols = par[0]
    rows = par[1]
    tx1 = par[2]
    ty1 = par[3]
    tx2 = par[4]
    ty2 = par[5]
    dmin = par[6]
    dspan = par[7]
    curl = par[8]
    tstep = par[9]
    tstep2 = tstep << 1
    H, dfac, ycool, dwh, edgek, swayy, turb = bufs
    cmax = cols - 1
    y = rows - 1
    while y >= 1:
        row = y * cols
        below = row - cols
        wh = dwh[y]
        yc = ycool[y]
        ek = edgek[y]
        sy = swayy[y] - SWAY_BIAS
        r1 = ((y * tstep + ty1) & TURB_HM) << 5
        r2 = ((y * tstep2 + ty2) & TURB_HM) << 5
        u1 = tx1 & TURB_WM
        u2 = tx2 & TURB_WM
        hl = H[below]
        hc = hl
        for x in range(cols):
            hr = H[below + x + 1] if x < cmax else hc
            if (hl | hc | hr) == 0:
                H[row + x] = 0
            else:
                t1 = turb[r1 + u1]
                t2 = turb[r2 + u2]
                tb = (t1 + t2) >> 1
                sh = sy + (((t2 - 128) * curl) >> 8)
                if sh < -215:
                    sh = -215
                elif sh > 215:
                    sh = 215
                if sh < 0:
                    wl = wh - sh
                    wr = wh
                else:
                    wl = wh
                    wr = wh + sh
                dif = (hl * wl + hc * (256 - wl - wr) + hr * wr) >> 8
                lo = hl if hl < hr else hr
                ec = ((hc - lo) * ek) >> 8 if hc > lo else 0
                dec = ((dmin + ((tb * dspan) >> 8) + yc) * dfac[x]) >> 8
                nv = dif - dec - ec
                H[row + x] = nv if nv > 0 else 0
            hl = hc
            hc = hr
            u1 = (u1 + tstep) & TURB_WM
            u2 = (u2 + tstep2) & TURB_WM
        y -= 1


def _render_py(par, bufs):
    cols = par[0]
    rows = par[1]
    oc = par[2]
    alpha = par[3]
    fmin = par[4]
    fspan = par[5]
    H, Hp, clut, nz, fb = bufs
    n = cols * rows
    o = 0
    if alpha >= 256:
        for i in range(n):
            hv = H[i]
            if hv < 3072:
                fb[o] = 0
                fb[o + 1] = 0
                fb[o + 2] = 0
            else:
                hi = hv >> 8
                if hi > 255:
                    hi = 255
                c = hi * 3
                k = fmin + ((nz[(oc + i) & NOISE_MASK] * fspan) >> 8)
                r = (clut[c] * k) >> 8
                g = (clut[c + 1] * k) >> 8
                b = (clut[c + 2] * k) >> 8
                fb[o] = r if r < 255 else 255
                fb[o + 1] = g if g < 255 else 255
                fb[o + 2] = b if b < 255 else 255
            o += 3
    else:
        ia = 256 - alpha
        for i in range(n):
            hi = (Hp[i] * ia + H[i] * alpha) >> 16
            if hi <= 11:
                fb[o] = 0
                fb[o + 1] = 0
                fb[o + 2] = 0
            else:
                if hi > 255:
                    hi = 255
                c = hi * 3
                k = fmin + ((nz[(oc + i) & NOISE_MASK] * fspan) >> 8)
                r = (clut[c] * k) >> 8
                g = (clut[c + 1] * k) >> 8
                b = (clut[c + 2] * k) >> 8
                fb[o] = r if r < 255 else 255
                fb[o + 1] = g if g < 255 else 255
                fb[o + 2] = b if b < 255 else 255
            o += 3


def _build_kernels():
    if not IS_MICROPYTHON:
        return _convect_py, _render_py, "python"
    try:
        import micropython

        @micropython.viper
        def _convect_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            cols = int(par[0])
            rows = int(par[1])
            tx1 = int(par[2])
            ty1 = int(par[3])
            tx2 = int(par[4])
            ty2 = int(par[5])
            dmin = int(par[6])
            dspan = int(par[7])
            curl = int(par[8])
            tstep = int(par[9])
            tstep2 = tstep << 1
            H = ptr16(bufs[0])  # noqa: F821
            dfac = ptr16(bufs[1])  # noqa: F821
            ycool = ptr16(bufs[2])  # noqa: F821
            dwh = ptr16(bufs[3])  # noqa: F821
            edgek = ptr16(bufs[4])  # noqa: F821
            swayy = ptr16(bufs[5])  # noqa: F821
            turb = ptr8(bufs[6])  # noqa: F821
            cmax = cols - 1
            y = rows - 1
            while y >= 1:
                row = y * cols
                below = row - cols
                wh = int(dwh[y])
                yc = int(ycool[y])
                ek = int(edgek[y])
                sy = int(swayy[y]) - 512
                r1 = ((y * tstep + ty1) & 63) << 5
                r2 = ((y * tstep2 + ty2) & 63) << 5
                u1 = tx1 & 31
                u2 = tx2 & 31
                hl = int(H[below])
                hc = hl
                x = 0
                while x < cols:
                    if x < cmax:
                        hr = int(H[below + x + 1])
                    else:
                        hr = hc
                    if (hl | hc | hr) == 0:
                        H[row + x] = 0
                    else:
                        t1 = int(turb[r1 + u1])
                        t2 = int(turb[r2 + u2])
                        tb = (t1 + t2) >> 1
                        sh = sy + (((t2 - 128) * curl) >> 8)
                        if sh < -215:
                            sh = -215
                        elif sh > 215:
                            sh = 215
                        if sh < 0:
                            wl = wh - sh
                            wr = wh
                        else:
                            wl = wh
                            wr = wh + sh
                        dif = (hl * wl + hc * (256 - wl - wr) + hr * wr) >> 8
                        lo = hl
                        if hr < lo:
                            lo = hr
                        ec = 0
                        if hc > lo:
                            ec = ((hc - lo) * ek) >> 8
                        dec = ((dmin + ((tb * dspan) >> 8) + yc) * int(dfac[x])) >> 8
                        nv = dif - dec - ec
                        if nv <= 0:
                            nv = 0
                        H[row + x] = nv
                    hl = hc
                    hc = hr
                    u1 = (u1 + tstep) & 31
                    u2 = (u2 + tstep2) & 31
                    x += 1
                y -= 1

        @micropython.viper
        def _render_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            cols = int(par[0])
            rows = int(par[1])
            oc = int(par[2])
            alpha = int(par[3])
            fmin = int(par[4])
            fspan = int(par[5])
            H = ptr16(bufs[0])  # noqa: F821
            Hp = ptr16(bufs[1])  # noqa: F821
            clut = ptr8(bufs[2])  # noqa: F821
            nz = ptr8(bufs[3])  # noqa: F821
            fb = ptr8(bufs[4])  # noqa: F821
            n = cols * rows
            ia = 256 - alpha
            i = 0
            o = 0
            while i < n:
                if alpha >= 256:
                    hi = int(H[i]) >> 8
                else:
                    hi = (int(Hp[i]) * ia + int(H[i]) * alpha) >> 16
                if hi <= 11:
                    fb[o] = 0
                    fb[o + 1] = 0
                    fb[o + 2] = 0
                else:
                    if hi > 255:
                        hi = 255
                    c = hi * 3
                    k = fmin + ((int(nz[(oc + i) & 1023]) * fspan) >> 8)
                    r = (int(clut[c]) * k) >> 8
                    g = (int(clut[c + 1]) * k) >> 8
                    b = (int(clut[c + 2]) * k) >> 8
                    if r > 255:
                        r = 255
                    if g > 255:
                        g = 255
                    if b > 255:
                        b = 255
                    fb[o] = r
                    fb[o + 1] = g
                    fb[o + 2] = b
                i += 1
                o += 3

        # Self-test: both kernels must match the Python versions bit for bit
        cols, rows = 5, 7
        nz = bytearray([(i * 97 + 13) & 255 for i in range(NOISE_LEN)])
        h_v = array("H", [(i * 7919) & 0xFFFF for i in range(cols * rows)])
        h_v[cols * (rows - 2) + 2] = 0
        h_p = array("H", h_v)
        hp = array("H", [(i * 4211) & 0xFFFF for i in range(cols * rows)])
        dfac = array("H", [200, 256, 300, 230, 280])
        ycool = array("H", [i * 140 for i in range(rows)])
        dwh = array("H", [18 - i * 2 for i in range(rows)])
        edgek = array("H", [16 + i * 7 for i in range(rows)])
        swayy = array("H", [SWAY_BIAS - 90 + i * 30 for i in range(rows)])
        cpar = array("i", [cols, rows, 5, 19, 11, 41, 1400, 2800, 120, 1])
        _convect_viper(cpar, (h_v, dfac, ycool, dwh, edgek, swayy, TURB))
        _convect_py(cpar, (h_p, dfac, ycool, dwh, edgek, swayy, TURB))
        h_v[cols + 1] = 65535  # cover ptr16 high bit and >255 clamp
        h_p[cols + 1] = 65535
        clut = _get_lut("classic")
        fb_v = bytearray(cols * rows * 3)
        fb_p = bytearray(cols * rows * 3)
        for alpha in (256, 128):
            rpar = array("i", [cols, rows, 333, alpha, FLICKER_MIN_Q8, FLICKER_SPAN_Q8])
            _render_viper(rpar, (h_v, hp, clut, nz, fb_v))
            _render_py(rpar, (h_p, hp, clut, nz, fb_p))
            if h_v != h_p or fb_v != fb_p:
                raise ValueError("fire kernel self-test mismatch")
        return _convect_viper, _render_viper, "viper"
    except Exception as e:
        print("[demo_fire] viper kernels unavailable (%s); using Python" % e)
        return _convect_py, _render_py, "python"


CONVECT, RENDER, KERNEL_NAME = _build_kernels()


def _num_param(ctx, key, default, lo, hi):
    v = ctx.param(key, default)
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v < lo:
        return lo
    if v > hi:
        return hi
    return v


def _build_campfire_logs(cols, rows):
    """Precompute natural asymmetric crossed logs + glowing ember bed at the bottom.
    Returns list of (pixel_index, base_r, base_g, base_b, ember_weight, phase, blend_fire)."""
    out = []
    if rows < 12:
        return out
    cx = (cols - 1) * 0.5
    log_h = 6 if rows >= 24 else (4 if cols >= 24 else 3)
    sx = cols / 21.0
    sy = rows / 32.0
    ax0, ay0, ax1, ay1 = 1.5 * sx, 0.7 * sy, 18.0 * sx, 3.8 * sy
    bx0, by0, bx1, by1 = 19.2 * sx, 0.5 * sy, 3.2 * sx, 4.1 * sy
    rad_a = 1.15 * sy
    rad_b = 1.05 * sy

    def seg_dist(px, py, x0, y0, x1, y1):
        dx = x1 - x0
        dy = y1 - y0
        l2 = dx * dx + dy * dy
        t = ((px - x0) * dx + (py - y0) * dy) / l2
        if t < 0.0:
            t = 0.0
        elif t > 1.0:
            t = 1.0
        cxp = x0 + dx * t
        cyp = y0 + dy * t
        ddx = px - cxp
        ddy = py - cyp
        return math.sqrt(ddx * ddx + ddy * ddy), py - cyp, t

    for y in range(log_h):
        for x in range(cols):
            da, sya, ta = seg_dist(float(x), float(y), ax0, ay0, ax1, ay1)
            db, syb, tb = seg_dist(float(x), float(y), bx0, by0, bx1, by1)
            in_a = da <= rad_a
            in_b = db <= rad_b
            if in_a or in_b:
                if in_b and (not in_a or db <= da + 0.2):
                    d_norm = db / rad_b
                    up_side = syb
                    t_along = tb
                else:
                    d_norm = da / rad_a
                    up_side = sya
                    t_along = ta
                center_heat = max(0.0, 1.0 - abs(x - cx) / (cols * 0.42))
                grain = ((x * 41 + y * 83) & 15) / 15.0
                is_rim = (up_side > 0.28 and d_norm > 0.48) or (in_a and in_b and center_heat > 0.45 and y >= 1)
                if is_rim:
                    ew = (0.45 + 0.55 * center_heat) * (0.7 + 0.3 * grain)
                    out.append((y * cols + x, 72, 16, 2, int(ew * 256.0 + 0.5), int((x * 1.4 + y * 2.3) * _RAD_U8) & 255, 1))
                else:
                    end_cut = 1.15 if (t_along < 0.12 or t_along > 0.88) else 1.0
                    br = int((46 + 22 * grain) * end_cut)
                    bg = int((21 + 10 * grain) * end_cut)
                    bb = int((9 + 4 * grain) * end_cut)
                    ew = 0.18 * center_heat * (1.0 - d_norm * 0.4)
                    out.append((y * cols + x, br, bg, bb, int(ew * 256.0 + 0.5), int((x * 1.1 + y * 1.9) * _RAD_U8) & 255, 0))
            elif y <= (1 if rows >= 24 else 0) and abs(x - cx) <= cols * 0.44:
                c_prox = max(0.0, 1.0 - abs(x - cx) / (cols * 0.46))
                ew = (0.45 + 0.55 * c_prox) * (1.0 if y == 0 else 0.65)
                out.append((y * cols + x, 88, 6, 0, int(ew * 256.0 + 0.5), int((x * 2.1 + y * 1.7) * _RAD_U8) & 255, 1))
    return out


def _draw_campfire_logs(fb, log_cells, sim_ms):
    sin_lut = SIN_LUT
    t_u8 = (sim_ms * 121) >> 10
    for p, br, bg, bb, ew_q8, ph_u8, blend_fire in log_cells:
        o = p * 3
        pulse_q8 = 133 + ((sin_lut[(t_u8 + ph_u8) & 255] * 123) >> 8)
        glow_q8 = (ew_q8 * pulse_q8) >> 8
        r = br + ((165 * glow_q8) >> 8)
        g = bg + ((40 * ((glow_q8 * glow_q8) >> 8)) >> 8)
        b = bb
        if blend_fire:
            r = (r * 3 + fb[o]) >> 2
            g = (g * 3 + fb[o + 1]) >> 2
            b = (b * 3 + fb[o + 2]) >> 2
        fb[o] = 255 if r > 255 else r
        fb[o + 1] = 255 if g > 255 else g
        fb[o + 2] = 255 if b > 255 else b


def _draw_candle_base(fb, cols, rows, sim_ms):
    """Draw centered cream wax stub, glowing wick, and rounded sapphire combustion cup."""
    cx2 = cols - 1
    wax_top = 3 if rows >= 24 else (2 if cols >= 24 else 1)
    wick_y = wax_top + (2 if rows >= 24 else 1)
    wax_hw2 = 5 if cols >= 18 else 3
    flick_q8 = 230 + ((SIN_LUT[((sim_ms * 396) >> 10) & 255] * 26) >> 8)
    cxi = (cx2 + 1) >> 1

    # Rounded sapphire-blue base halo hugging the bright teardrop core above the wick
    for dy in range(4):
        y = wick_y + dy
        if y >= rows:
            break
        row = y * cols
        wt = 256 - dy * 72
        for dx in (-2, -1, 0, 1, 2):
            x = cxi + dx
            if 0 <= x < cols:
                adx = -dx if dx < 0 else dx
                o = (row + x) * 3
                if dy == 0 and adx >= 2:
                    fb[o] = fb[o] >> 2
                    fb[o + 1] = fb[o + 1] >> 2
                    fb[o + 2] = fb[o + 2] >> 2
                if fb[o] > 95 and fb[o + 1] > 45:
                    k = (wt * (148 if adx == 1 else (87 if adx == 0 else 108))) >> 8
                    fb[o] = (fb[o] * (256 - ((k * 225) >> 8))) >> 8
                    g2 = ((fb[o + 1] * (256 - ((k * 102) >> 8))) >> 8) + ((52 * k) >> 8)
                    b2 = ((fb[o + 2] * (256 - ((k * 31) >> 8))) >> 8) + ((232 * k) >> 8)
                    fb[o + 1] = 255 if g2 > 255 else g2
                    fb[o + 2] = 255 if b2 > 255 else b2

    # Warm translucent wax pillar with glowing top rim
    den_y = wax_top + 1
    den_x = wax_hw2 + 1
    for y in range(wax_top + 1):
        row = y * cols
        yt_q8 = ((y + 1) << 8) // den_y
        yb_q8 = 77 + ((179 * ((yt_q8 * yt_q8) >> 8)) >> 8)
        b_yt = 159 + ((97 * yt_q8) >> 8)
        for x in range(cols):
            adx2 = (x << 1) - cx2
            if adx2 < 0:
                adx2 = -adx2
            if adx2 <= wax_hw2:
                ux = (adx2 << 8) // den_x
                edge_q8 = 256 - ((ux * ux) >> 8)
                glow_q8 = (((yb_q8 * edge_q8) >> 8) * flick_q8) >> 8
                r = (208 * glow_q8) >> 8
                g = (154 * glow_q8) >> 8
                b = (((84 * glow_q8) >> 8) * b_yt) >> 8
                o = (row + x) * 3
                fb[o] = 255 if r > 255 else r
                fb[o + 1] = 255 if g > 255 else g
                fb[o + 2] = 255 if b > 255 else b

    # Dark charred wick with glowing orange tip
    for y in range(wax_top + 1, min(rows, wick_y + 1)):
        o = (y * cols + cxi) * 3
        if y == wick_y:
            fb[o] = 220
            fb[o + 1] = 74
            fb[o + 2] = 8
        else:
            fb[o] = 52
            fb[o + 1] = 24
            fb[o + 2] = 12


async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    ctx.set_gamma(ctx.param("gamma", GAMMA))

    cols = ctx.cols
    rows = ctx.rows
    n_px = cols * rows
    row_scale = rows / 16.0
    col_scale = cols / 11.0
    tstep = 2 if rows <= 20 else 1
    cx = (cols - 1) * 0.5
    inv_half_c = 1.0 / max(1.0, cx)

    # Preallocated buffers (zero per-frame allocations in the hot loop)
    heat = array("H", [0] * n_px)
    heat_prev = array("H", [0] * n_px)
    dfac = array("H", [256] * cols)
    ycool = array("H", [0] * rows)
    dwh = array("H", [0] * rows)
    edgek = array("H", [0] * rows)
    swayy = array("H", [SWAY_BIAS] * rows)
    noise = bytearray(random.getrandbits(8) for _ in range(NOISE_LEN))
    log_cells = _build_campfire_logs(cols, rows)

    edge_drop_q8 = array("i", [0] * cols)
    inv_x_div = 1.0 / (1.0 + (col_scale - 1.0) * 0.52)
    xn_t1 = array("i", [0] * cols)
    xn_t2 = array("i", [0] * cols)
    xn_t3 = array("i", [0] * cols)
    w_rad_c = 1.95 * (0.72 + 0.28 * col_scale)
    inv_wr_c = 1.0 / max(1.0, w_rad_c)
    candle_dfac = array("H", [0] * cols)
    for x in range(cols):
        u = abs(x - cx) * inv_half_c
        edge_drop_q8[x] = int(round(u * u * u * 256.0))
        xn = x * inv_x_div
        xn_t1[x] = int(round(xn * 1.05 * _RAD_U8)) & 255
        xn_t2[x] = int(round(xn * 1.48 * _RAD_U8)) & 255
        xn_t3[x] = int(round(xn * 0.56 * _RAD_U8)) & 255
        uc = abs(x - cx) * inv_wr_c
        dfc = int((0.88 + uc * uc * 1.48) * 256.0)
        candle_dfac[x] = 1200 if dfc > 1200 else dfc

    rm1 = float(max(1, rows - 1))
    y_wave_ph = array("i", [int(round((y / rm1) * 5.4 * _RAD_U8)) & 255 for y in range(rows)])
    y_sway_k = array("i", [int(round((0.35 + 1.15 * (y / rm1)) * 185.0)) for y in range(rows)])
    y_wave_k = array("i", [int(round((y / rm1) * 185.0)) for y in range(rows)])
    cx_q8 = int(round(cx * 256.0))
    candle_inv_br_q8 = int(round(256.0 / (w_rad_c * 1.18)))

    # Preallocated roaming thermal jet slots in Q8 fixed-point (zero per-frame float allocs)
    max_jets = 6 if cols >= 28 else MAX_JETS
    n_jets = 6 if cols >= 28 else (3 if cols < 16 else MAX_JETS)
    j_x = array("i", [0] * max_jets)
    j_vx = array("i", [0] * max_jets)
    j_age = array("i", [0] * max_jets)
    j_dur = array("i", [10] * max_jets)
    j_amp = array("i", [256] * max_jets)
    j_w16 = array("i", [512] * max_jets)
    j_inv_w = array("i", [256] * max_jets)
    j_env = array("i", [0] * max_jets)

    # Preallocated particle pool in Q8 fixed-point: kind 0 = ember spark, kind 1 = flame wisp
    p_active = bytearray(MAX_PARTICLES)
    p_kind = bytearray(MAX_PARTICLES)
    p_x = array("i", [0] * MAX_PARTICLES)
    p_y = array("i", [0] * MAX_PARTICLES)
    p_vx = array("i", [0] * MAX_PARTICLES)
    p_vy = array("i", [0] * MAX_PARTICLES)
    p_h = array("i", [0] * MAX_PARTICLES)
    p_ph = array("i", [0] * MAX_PARTICLES)

    cpar = array("i", [cols, rows, 0, 0, 0, 0, 0, 0, 110, tstep])
    rpar = array("i", [cols, rows, 0, 256, FLICKER_MIN_Q8, FLICKER_SPAN_Q8])

    fb = ctx.fb
    randint = random.randint
    bits = random.getrandbits
    sin_lut = SIN_LUT
    convect = CONVECT
    render = RENDER
    col_max = cols - 1
    row1 = cols
    spark_vy_scale = 1.0 + (row_scale - 1.0) * 0.42
    j_camp_lo = int(round((cx - cols * 0.30) * 256.0))
    j_camp_hi = int(round((cx + cols * 0.30) * 256.0))
    j_norm_lo = 205
    j_norm_hi = max(206, int(round((cols - 1.8) * 256.0)))
    j_vx_lim = max(1, int(round(0.16 * col_scale * 256.0)))
    j_w_lo = max(128, int(round(1.10 * (0.72 + 0.28 * col_scale) * 256.0)))
    j_w_hi = max(j_w_lo + 1, int(round(1.85 * (0.72 + 0.28 * col_scale) * 256.0)))
    j_xmax_q8 = (col_max << 8) - 128
    p_vx1_lim = max(1, int(round(0.10 * col_scale * 256.0)))
    p_vy1_lo = int(round(0.28 * spark_vy_scale * 256.0))
    p_vy1_hi = max(p_vy1_lo + 1, int(round(0.46 * spark_vy_scale * 256.0)))
    p_vx0_lim = max(1, int(round(0.12 * col_scale * 256.0)))
    p_vy0_lo = int(round(0.36 * spark_vy_scale * 256.0))
    p_vy0_hi = max(p_vy0_lo + 1, int(round(0.64 * spark_vy_scale * 256.0)))
    sway_col_k = int(round(0.09 * col_scale * 256.0))
    wob_col_k = int(round(0.06 * col_scale * 256.0))
    cols_q8 = cols << 8
    rows_q8 = rows << 8
    min_tip_y = max(3, rows >> 2)
    cxi_c = int(round(cx))

    cur_palette = None
    clut = _get_lut("classic")
    spec = PALETTE_SPECS["classic"]
    prev_cfg = None
    cbufs = (heat, dfac, ycool, dwh, edgek, swayy, TURB)
    rbufs = (heat, heat_prev, clut, noise, fb)

    dmin_q8 = 0
    dspan_q8 = 0
    curl_q8 = 110

    def apply_tables(pal, h_opt, t_opt):
        nonlocal dmin_q8, dspan_q8, curl_q8
        inv_rs = 1.0 / row_scale
        h_scale = 1.0 / h_opt
        if pal == "candle":
            base_dmin = 3.1 * inv_rs * h_scale
            base_dspan = 6.2 * inv_rs * h_scale * (0.65 + 0.35 * t_opt)
            curl_q8 = int(38 + 44 * t_opt)
            w_base, w_top = 14.0, 4.0
            ek_base, ek_top = 15.0, 72.0
        elif pal == "blue":
            base_dmin = 2.2 * inv_rs * h_scale
            base_dspan = 16.0 * inv_rs * h_scale * (0.60 + 0.40 * t_opt)
            curl_q8 = int(84 + 62 * t_opt)
            w_base, w_top = 14.0, 3.0
            ek_base, ek_top = 20.0, 86.0
        else:
            # classic, campfire, green: tall ragged leaping tongues with deep dark valleys
            base_dmin = 1.9 * inv_rs * h_scale
            base_dspan = 16.4 * inv_rs * h_scale * (0.56 + 0.44 * t_opt)
            curl_q8 = int(90 + 68 * t_opt)
            w_base, w_top = 14.0, 3.0
            ek_base, ek_top = 20.0, 88.0

        dmin_q8 = int(base_dmin * 256.0 + 0.5)
        dspan_q8 = int(base_dspan * 256.0 + 0.5)

        for y in range(rows):
            yn = y / rm1
            dwh[y] = int(w_base + (w_top - w_base) * yn + 0.5)
            ek = ek_base + (ek_top - ek_base) * (yn * 0.45 + yn * yn * 0.55)
            if y >= rows - 2:
                ek += 26.0 * (y - (rows - 3))
            edgek[y] = int(ek + 0.5)
            yc = (2.0 * yn + 4.8 * yn * yn) * inv_rs * h_scale
            if yn > 0.88:
                u = (yn - 0.88) / 0.12
                yc += 14.0 * u * u * inv_rs
            ycool[y] = int(yc * 256.0 + 0.5)

    def spawn_jet(slot, pal):
        if pal == "campfire":
            j_x[slot] = randint(j_camp_lo, j_camp_hi)
        else:
            j_x[slot] = randint(j_norm_lo, j_norm_hi)
        j_vx[slot] = randint(-j_vx_lim, j_vx_lim)
        j_age[slot] = 0
        j_dur[slot] = randint(10, 22)
        j_amp[slot] = randint(235, 346)
        jw = randint(j_w_lo, j_w_hi)
        j_w16[slot] = (jw * 410) >> 8
        j_inv_w[slot] = 65536 // jw

    def spawn_particle(kind, px_q8, py_q8, sway_q8):
        for idx in range(MAX_PARTICLES):
            if p_active[idx] == 0:
                p_active[idx] = 1
                p_kind[idx] = kind
                p_x[idx] = px_q8
                p_y[idx] = py_q8
                if kind == 1:
                    p_vx[idx] = randint(-p_vx1_lim, p_vx1_lim) + ((sway_q8 * 56) >> 8)
                    p_vy[idx] = randint(p_vy1_lo, p_vy1_hi)
                    p_h[idx] = randint(43520, 60160)
                else:
                    p_vx[idx] = randint(-p_vx0_lim, p_vx0_lim) + ((sway_q8 * 41) >> 8)
                    p_vy[idx] = randint(p_vy0_lo, p_vy0_hi)
                    p_h[idx] = randint(52480, 65280)
                p_ph[idx] = bits(8)
                return

    for j in range(max_jets):
        spawn_jet(j, "classic")
        # Stagger initial phases evenly so multiple tongues are always active
        j_age[j] = (j_dur[j] * (j * 5 + 1)) // (max_jets * 5)

    sim_ms = 0
    scroll1_q8 = 0
    scroll2_q8 = 0
    wind_scroll_q8 = 0
    sim_acc_q8 = 0
    wick_row = (3 if rows >= 24 else (2 if cols >= 24 else 1)) + (2 if rows >= 24 else 1)

    def step_sim(pal, t_q8, w_q8, e_q8):
        nonlocal scroll1_q8, scroll2_q8, wind_scroll_q8
        ms = sim_ms

        gust_q8 = (sin_lut[((ms * 48) >> 10) & 255] * 159
                   + sin_lut[(((ms * 106) >> 10) + 49) & 255] * 97) >> 8
        sway_q8 = (((gust_q8 * 174) >> 8) * w_q8) >> 8
        w_amp_q8 = 51 + ((51 * t_q8) >> 8)
        t_wave_u8 = (ms * 184) >> 10
        for y in range(rows):
            wave_q8 = (sin_lut[(y_wave_ph[y] - t_wave_u8) & 255] * w_amp_q8) >> 8
            sy_q8 = -(((sway_q8 * y_sway_k[y]) + (wave_q8 * y_wave_k[y])) >> 8)
            if sy_q8 < -195:
                sy_q8 = -195
            elif sy_q8 > 195:
                sy_q8 = 195
            swayy[y] = SWAY_BIAS + sy_q8

        rise_q8 = 218 + ((64 * t_q8) >> 8)
        scroll1_q8 = (scroll1_q8 + ((166 * rise_q8) >> 8)) & 16383
        scroll2_q8 = (scroll2_q8 + ((320 * rise_q8) >> 8)) & 16383
        wind_scroll_q8 = (wind_scroll_q8 + ((sway_q8 * 82) >> 8)) & 8191

        if pal == "candle":
            breath_q8 = (sin_lut[((ms * 213) >> 10) & 255] * 20
                         + sin_lut[(((ms * 363) >> 10) + 29) & 255] * 10) >> 8
            b_mul_q8 = 243 + breath_q8
            for x in range(cols):
                dfac[x] = candle_dfac[x]
                heat[x] = 0
            base_r = wick_row * cols
            above_r = (wick_row + 1) * cols if wick_row + 1 < rows else base_r
            fcx_q8 = cx_q8 + ((sway_q8 * 61) >> 8)
            for x in range(cols):
                adx_q8 = (x << 8) - fcx_q8
                if adx_q8 < 0:
                    adx_q8 = -adx_q8
                u_q8 = (adx_q8 * candle_inv_br_q8) >> 8
                if u_q8 < 256:
                    prof_q8 = 256 - ((u_q8 * u_q8) >> 8)
                    hv = ((((198 + ((60 * prof_q8) >> 8)) * b_mul_q8) >> 8) * prof_q8)
                    if hv > 65280:
                        hv = 65280
                    heat[base_r + x] = hv
                    if u_q8 < 184:
                        h1 = (hv * 241) >> 8
                        if heat[above_r + x] < h1:
                            heat[above_r + x] = h1
                else:
                    heat[base_r + x] = 0
        else:
            sw_j = (sway_q8 * 15) >> 8
            for j in range(n_jets):
                ja = j_age[j] + 1
                jx = j_x[j] + j_vx[j] + sw_j
                if jx < 128:
                    jx = 128
                    if j_vx[j] < 0:
                        j_vx[j] = -j_vx[j]
                elif jx > j_xmax_q8:
                    jx = j_xmax_q8
                    if j_vx[j] > 0:
                        j_vx[j] = -j_vx[j]
                j_x[j] = jx
                if ja >= j_dur[j]:
                    spawn_jet(j, pal)
                    ja = 0
                else:
                    j_age[j] = ja
                j_env[j] = (sin_lut[(ja * 128) // j_dur[j]] * j_amp[j]) >> 8

            t1_u8 = (ms * 90) >> 10
            t2_u8 = ((ms * 144) >> 10) + 57
            t3_u8 = ((ms * 56) >> 10) + 31
            turb_mod_q8 = 133 + ((123 * t_q8) >> 8)
            ed_mul_q8 = 148 if pal == "campfire" else 72
            for x in range(cols):
                wave_q8 = (sin_lut[(t1_u8 + xn_t1[x]) & 255] * 118
                           + sin_lut[(t2_u8 - xn_t2[x]) & 255] * 92
                           + sin_lut[(t3_u8 + xn_t3[x]) & 255] * 46) >> 8
                jb_q8 = 0
                xq8 = x << 8
                for j in range(n_jets):
                    dx = xq8 - j_x[j]
                    w16 = j_w16[j]
                    if -w16 < dx < w16:
                        u = (dx * j_inv_w[j]) >> 8
                        g = 256 - ((((u * u) >> 8) * 100) >> 8)
                        if g > 0:
                            jb_q8 += (j_env[j] * ((g * g) >> 8)) >> 8
                if jb_q8 > 371:
                    jb_q8 = 371

                ed_q8 = (edge_drop_q8[x] * ed_mul_q8) >> 8
                df_q8 = 317 - ((((wave_q8 * 113 + jb_q8 * 143) >> 8) * turb_mod_q8) >> 8) + ((ed_q8 * 195) >> 8)
                if df_q8 < 90:
                    df_q8 = 90
                elif df_q8 > 576:
                    df_q8 = 576
                dfac[x] = df_q8

                bh_q8 = (40960 + ((wave_q8 * 36 * turb_mod_q8) >> 8) + jb_q8 * 84
                         - ed_q8 * 68 + (bits(8) - 120) * 26)
                if bh_q8 < 19456:
                    bh_q8 = 19456
                elif bh_q8 > 65280:
                    bh_q8 = 65280
                heat[x] = bh_q8
                if jb_q8 > 138:
                    h1 = (bh_q8 * 246) >> 8
                    if heat[row1 + x] < h1:
                        heat[row1 + x] = h1

        cpar[2] = (-(wind_scroll_q8 >> 8)) & TURB_WM
        cpar[3] = (-(scroll1_q8 >> 8)) & TURB_HM
        cpar[4] = (-(((wind_scroll_q8 * 358) >> 16) + 9)) & TURB_WM
        cpar[5] = (-(scroll2_q8 >> 8)) & TURB_HM
        cpar[6] = dmin_q8
        cpar[7] = dspan_q8
        cpar[8] = curl_q8
        convect(cpar, cbufs)

        if e_q8 > 0:
            p_mul_q8 = 346 if pal == "campfire" else (26 if pal == "candle" else 256)
            sp_thr = (int(56 * col_scale) * e_q8 * p_mul_q8) >> 16
            if sp_thr > 166:
                sp_thr = 166
            wp_mul = 38 if pal == "candle" else 256
            wp_thr = (int(67 * col_scale) * (102 + ((154 * t_q8) >> 8))
                      * (102 + ((154 * e_q8) >> 8)) * wp_mul) >> 24
            if wp_thr > 141:
                wp_thr = 141
            if bits(8) < sp_thr or bits(8) < wp_thr:
                if pal == "candle":
                    sx = cxi_c + randint(-1, 1)
                    if sx < 0:
                        sx = 0
                    elif sx > col_max:
                        sx = col_max
                else:
                    sx = randint(0, col_max)
                tip_y = -1
                for sy in range(rows - 2, min_tip_y - 1, -1):
                    if heat[sy * cols + sx] > 9728:
                        tip_y = sy
                        break
                if tip_y >= min_tip_y:
                    if bits(8) < wp_thr and tip_y < rows - 2:
                        spawn_particle(1, sx << 8, (tip_y << 8) + 90, sway_q8)
                    elif bits(8) < sp_thr:
                        spawn_particle(0, sx << 8, (tip_y << 8) + 128, sway_q8)

        return sway_q8

    cur_palette = ctx.param("palette", "classic")
    if cur_palette not in PALETTE_SPECS:
        cur_palette = "classic"
    clut = _get_lut(cur_palette)
    spec = PALETTE_SPECS[cur_palette]
    h_opt = _num_param(ctx, "height", 1.0, 0.4, 1.4)
    t_opt = _num_param(ctx, "turbulence", 1.0, 0.3, 2.0)
    w_opt = _num_param(ctx, "wind", 1.0, 0.0, 2.0)
    e_opt = _num_param(ctx, "embers", 1.0, 0.0, 2.0)
    t_q8 = int(t_opt * 256.0 + 0.5)
    w_q8 = int(w_opt * 256.0 + 0.5)
    e_q8 = int(e_opt * 256.0 + 0.5)
    apply_tables(cur_palette, h_opt, t_opt)
    prev_cfg = (cur_palette, h_opt, t_opt)
    rbufs = (heat, heat_prev, clut, noise, fb)

    # Warm up across the full panel height so frame 1 already shows fully formed ragged tongues
    sway_last = 0
    for _ in range(rows):
        sim_ms = (sim_ms + FRAME_MS) % 360000
        sway_last = step_sim(cur_palette, t_q8, w_q8, e_q8)
    for i in range(n_px):
        heat_prev[i] = heat[i]
    sim_ms = (sim_ms + FRAME_MS) % 360000
    sway_last = step_sim(cur_palette, t_q8, w_q8, e_q8)
    flick_oc = bits(NOISE_BITS)

    while True:
        pal = ctx.param("palette", "classic")
        if pal not in PALETTE_SPECS:
            pal = "classic"
        h_opt = _num_param(ctx, "height", 1.0, 0.4, 1.4)
        t_opt = _num_param(ctx, "turbulence", 1.0, 0.3, 2.0)
        w_opt = _num_param(ctx, "wind", 1.0, 0.0, 2.0)
        e_opt = _num_param(ctx, "embers", 1.0, 0.0, 2.0)
        speed = _num_param(ctx, "speed", 1.0, 0.1, 2.5)
        t_q8 = int(t_opt * 256.0 + 0.5)
        w_q8 = int(w_opt * 256.0 + 0.5)
        e_q8 = int(e_opt * 256.0 + 0.5)
        speed_q8 = int(speed * 256.0 + 0.5)

        if pal != cur_palette:
            cur_palette = pal
            clut = _get_lut(pal)
            spec = PALETTE_SPECS[pal]
            rbufs = (heat, heat_prev, clut, noise, fb)

        cfg_key = (pal, h_opt, t_opt)
        if cfg_key != prev_cfg:
            prev_cfg = cfg_key
            apply_tables(pal, h_opt, t_opt)

        dt_ms_s = (FRAME_MS * speed_q8 + 128) >> 8
        if dt_ms_s < 1:
            dt_ms_s = 1
        sim_ms += dt_ms_s
        if sim_ms >= 360000:
            sim_ms -= 360000
        sim_acc_q8 += speed_q8
        if speed_q8 >= 256:
            steps = sim_acc_q8 >> 8
            if steps > 3:
                steps = 3
            sim_acc_q8 -= steps << 8
            for _ in range(steps):
                sway_last = step_sim(pal, t_q8, w_q8, e_q8)
            flick_oc = bits(NOISE_BITS)
            alpha_q8 = 256
        else:
            if sim_acc_q8 >= 256:
                sim_acc_q8 -= 256
                for i in range(n_px):
                    heat_prev[i] = heat[i]
                sway_last = step_sim(pal, t_q8, w_q8, e_q8)
                flick_oc = bits(NOISE_BITS)
            alpha_q8 = sim_acc_q8
            if alpha_q8 > 255:
                alpha_q8 = 255

        n_active = 0
        sway_dx_q8 = (sway_last * sway_col_k) >> 8
        t_wob_u8 = (sim_ms * 271) >> 10
        cool1_q8 = (5120 * speed_q8) >> 8
        cool0_q8 = (2688 * speed_q8) >> 8
        for idx in range(MAX_PARTICLES):
            if p_active[idx] == 0:
                continue
            wob_q8 = (sin_lut[(t_wob_u8 + p_ph[idx]) & 255] * wob_col_k) >> 8
            px = p_x[idx] + (((p_vx[idx] + sway_dx_q8 + wob_q8) * speed_q8) >> 8)
            py = p_y[idx] + ((p_vy[idx] * speed_q8) >> 8)
            ph_v = p_h[idx] - (cool1_q8 if p_kind[idx] == 1 else cool0_q8)
            p_x[idx] = px
            p_y[idx] = py
            p_h[idx] = ph_v
            if 0 <= px < cols_q8 and py < rows_q8 and ph_v > 5120:
                n_active += 1
            else:
                p_active[idx] = 0

        rpar[2] = flick_oc
        rpar[3] = alpha_q8
        render(rpar, rbufs)

        if pal == "campfire":
            _draw_campfire_logs(fb, log_cells, sim_ms)
        elif pal == "candle":
            _draw_candle_base(fb, cols, rows, sim_ms)

        sb_p = spec[1]
        t_tw_u8 = (sim_ms * 793) >> 10
        for idx in range(MAX_PARTICLES):
            if p_active[idx] == 0:
                continue
            sx = (p_x[idx] + 128) >> 8
            sy = (p_y[idx] + 128) >> 8
            if 0 <= sx < cols and 0 <= sy < rows:
                ht_q8 = (p_h[idx] + 128) >> 8
                if ht_q8 > 256:
                    ht_q8 = 256
                so = (sy * cols + sx) * 3
                if p_kind[idx] == 1:
                    sr = sb_p[9] + (((sb_p[12] - sb_p[9]) * ht_q8) >> 8)
                    sg = sb_p[10] + (((sb_p[13] - sb_p[10]) * ht_q8) >> 8)
                    sb = sb_p[11] + (((sb_p[14] - sb_p[11]) * ht_q8) >> 8)
                    _max_px(fb, so, sr, sg, sb)
                    if sy > 0 and ht_q8 > 77:
                        tx = sx - 1 if sway_last > 31 and sx > 0 else (sx + 1 if sway_last < -31 and sx < col_max else sx)
                        _max_px(fb, ((sy - 1) * cols + tx) * 3, (sr * 3) >> 2, (sg * 3) >> 2, (sb * 3) >> 2)
                else:
                    tw_q8 = 205 + ((sin_lut[(t_tw_u8 + p_ph[idx]) & 255] * 61) >> 8)
                    if ht_q8 < 128:
                        u, ci = ht_q8 << 1, 0
                    else:
                        u, ci = (ht_q8 - 128) << 1, 3
                    sr = ((sb_p[ci] + (((sb_p[ci + 3] - sb_p[ci]) * u) >> 8)) * tw_q8) >> 8
                    sg = ((sb_p[ci + 1] + (((sb_p[ci + 4] - sb_p[ci + 1]) * u) >> 8)) * tw_q8) >> 8
                    sb = ((sb_p[ci + 2] + (((sb_p[ci + 5] - sb_p[ci + 2]) * u) >> 8)) * tw_q8) >> 8
                    _max_px(fb, so, sr, sg, sb)

        if not IS_MICROPYTHON:
            ctx.status("%s | embers %d | %s kernels" % (pal, n_active, KERNEL_NAME))
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
