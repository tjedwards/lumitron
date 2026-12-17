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

# Palette specs: (heat_stops, spark_stops_3, wisp_lo, wisp_hi)
# Dark red tips & sparks keep green/blue below SHADOW_LIFT_MIN (24) so WS2812 LEDs stay saturated.
PALETTE_SPECS = {
    "classic": (
        (
            (0, (0, 0, 0)),
            (11, (0, 0, 0)),
            (28, (98, 0, 0)),
            (60, (188, 10, 0)),
            (102, (245, 44, 0)),
            (148, (255, 116, 0)),
            (194, (255, 198, 28)),
            (232, (255, 240, 128)),
            (255, (255, 255, 228)),
        ),
        ((175, 8, 0), (255, 92, 0), (255, 218, 22)),
        (138, 6, 0), (242, 62, 0),
    ),
    "campfire": (
        (
            (0, (0, 0, 0)),
            (11, (0, 0, 0)),
            (30, (106, 0, 0)),
            (64, (196, 12, 0)),
            (108, (246, 48, 0)),
            (154, (255, 120, 0)),
            (200, (255, 196, 28)),
            (236, (255, 236, 120)),
            (255, (255, 252, 212)),
        ),
        ((190, 10, 0), (255, 102, 0), (255, 224, 24)),
        (146, 8, 0), (245, 68, 0),
    ),
    "candle": (
        (
            (0, (0, 0, 0)),
            (11, (0, 0, 0)),
            (32, (116, 8, 0)),
            (72, (218, 46, 0)),
            (122, (255, 122, 6)),
            (174, (255, 196, 40)),
            (218, (255, 236, 136)),
            (255, (255, 252, 226)),
        ),
        ((180, 14, 0), (255, 116, 0), (255, 226, 42)),
        (156, 20, 0), (245, 98, 6),
    ),
    "blue": (
        (
            (0, (0, 0, 0)),
            (11, (0, 0, 0)),
            (30, (6, 12, 112)),
            (68, (14, 50, 224)),
            (118, (24, 122, 255)),
            (172, (66, 200, 255)),
            (218, (172, 240, 255)),
            (255, (244, 252, 255)),
        ),
        ((12, 34, 185), (36, 148, 255), (185, 244, 255)),
        (10, 24, 160), (38, 142, 255),
    ),
    "green": (
        (
            (0, (0, 0, 0)),
            (11, (0, 0, 0)),
            (30, (0, 72, 12)),
            (68, (6, 152, 24)),
            (118, (26, 224, 38)),
            (172, (108, 255, 58)),
            (218, (198, 255, 148)),
            (255, (242, 255, 230)),
        ),
        ((8, 128, 16), (48, 232, 34), (196, 255, 110)),
        (4, 98, 14), (42, 224, 42),
    ),
}

_LUT_CACHE = {}


def _get_lut(name):
    if name not in PALETTE_SPECS:
        name = "classic"
    lut = _LUT_CACHE.get(name)
    if lut is not None:
        return lut
    stops = PALETTE_SPECS[name][0]
    lut = bytearray(256 * 3)
    si = 0
    last = len(stops) - 1
    for h in range(256):
        while si + 1 < last and h > stops[si + 1][0]:
            si += 1
        h0, c0 = stops[si]
        h1, c1 = stops[si + 1]
        t = 0.0 if h1 <= h0 else (h - h0) / float(h1 - h0)
        if t < 0.0:
            t = 0.0
        elif t > 1.0:
            t = 1.0
        o = h * 3
        lut[o] = int(c0[0] + (c1[0] - c0[0]) * t + 0.5)
        lut[o + 1] = int(c0[1] + (c1[1] - c0[1]) * t + 0.5)
        lut[o + 2] = int(c0[2] + (c1[2] - c0[2]) * t + 0.5)
    _LUT_CACHE[name] = lut
    return lut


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
    log_h = 6 if rows >= 24 else 3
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
                    out.append((y * cols + x, 72, 16, 2, ew, (x * 1.4 + y * 2.3) % 6.283, 1))
                else:
                    end_cut = 1.15 if (t_along < 0.12 or t_along > 0.88) else 1.0
                    br = int((46 + 22 * grain) * end_cut)
                    bg = int((21 + 10 * grain) * end_cut)
                    bb = int((9 + 4 * grain) * end_cut)
                    ew = 0.18 * center_heat * (1.0 - d_norm * 0.4)
                    out.append((y * cols + x, br, bg, bb, ew, (x * 1.1 + y * 1.9) % 6.283, 0))
            elif y <= (1 if rows >= 24 else 0) and abs(x - cx) <= cols * 0.44:
                c_prox = max(0.0, 1.0 - abs(x - cx) / (cols * 0.46))
                ew = (0.45 + 0.55 * c_prox) * (1.0 if y == 0 else 0.65)
                out.append((y * cols + x, 88, 6, 0, ew, (x * 2.1 + y * 1.7) % 6.283, 1))
    return out


def _draw_campfire_logs(fb, log_cells, sim_t):
    sin = math.sin
    for p, br, bg, bb, ew, ph, blend_fire in log_cells:
        o = p * 3
        pulse = 0.52 + 0.48 * sin(sim_t * 2.9 + ph)
        glow = ew * pulse
        r = br + int(165.0 * glow)
        g = bg + int(40.0 * glow * glow)
        b = bb
        if blend_fire:
            r = (r * 3 + fb[o]) >> 2
            g = (g * 3 + fb[o + 1]) >> 2
            b = (b * 3 + fb[o + 2]) >> 2
        fb[o] = 255 if r > 255 else r
        fb[o + 1] = 255 if g > 255 else g
        fb[o + 2] = 255 if b > 255 else b


def _draw_candle_base(fb, cols, rows, sim_t):
    """Draw centered cream wax stub, glowing wick, and rounded sapphire combustion cup."""
    cx = (cols - 1) * 0.5
    wax_top = 3 if rows >= 24 else 1
    wick_y = wax_top + (2 if rows >= 24 else 1)
    wax_hw = 2.3 if cols >= 18 else 1.4
    flick = 0.90 + 0.10 * math.sin(sim_t * 9.5)
    cxi = int(round(cx))

    # Rounded sapphire-blue base halo hugging the bright teardrop core above the wick
    for dy in range(4):
        y = wick_y + dy
        if y >= rows:
            break
        row = y * cols
        wt = 1.0 - dy * 0.28
        for dx in (-2, -1, 0, 1, 2):
            x = cxi + dx
            if 0 <= x < cols:
                adx = abs(dx)
                o = (row + x) * 3
                if dy == 0 and adx >= 2:
                    fb[o] = fb[o] >> 2
                    fb[o + 1] = fb[o + 1] >> 2
                    fb[o + 2] = fb[o + 2] >> 2
                if fb[o] > 95 and fb[o + 1] > 45:
                    k = wt * (0.58 if adx == 1 else (0.34 if adx == 0 else 0.42))
                    fb[o] = int(fb[o] * (1.0 - k * 0.88))
                    g2 = int(fb[o + 1] * (1.0 - k * 0.40) + 52.0 * k)
                    b2 = int(fb[o + 2] * (1.0 - k * 0.12) + 232.0 * k)
                    fb[o + 1] = 255 if g2 > 255 else g2
                    fb[o + 2] = 255 if b2 > 255 else b2

    # Warm translucent wax pillar with glowing top rim
    for y in range(wax_top + 1):
        row = y * cols
        yt = (y + 1.0) / (wax_top + 1.0)
        for x in range(cols):
            adx = abs(x - cx)
            if adx <= wax_hw:
                edge = 1.0 - (adx / (wax_hw + 0.65)) ** 2
                glow = (0.30 + 0.70 * yt * yt) * edge * flick
                r = int(208 * glow)
                g = int(154 * glow)
                b = int(84 * glow * (0.62 + 0.38 * yt))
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

    edge_drop = [0.0] * cols
    for x in range(cols):
        u = abs(x - cx) * inv_half_c
        edge_drop[x] = u * u * u

    # Preallocated roaming thermal jet slots (staggered phases -> always distinct leaping tongues)
    n_jets = 3 if cols < 16 else MAX_JETS
    j_x = [0.0] * MAX_JETS
    j_vx = [0.0] * MAX_JETS
    j_age = [0.0] * MAX_JETS
    j_dur = [0.0] * MAX_JETS
    j_amp = [0.0] * MAX_JETS
    j_w = [1.4] * MAX_JETS
    j_env = [0.0] * MAX_JETS

    # Preallocated particle pool: kind 0 = glowing ember spark, kind 1 = detached flame wisp
    p_active = bytearray(MAX_PARTICLES)
    p_kind = bytearray(MAX_PARTICLES)
    p_x = [0.0] * MAX_PARTICLES
    p_y = [0.0] * MAX_PARTICLES
    p_vx = [0.0] * MAX_PARTICLES
    p_vy = [0.0] * MAX_PARTICLES
    p_h = [0.0] * MAX_PARTICLES
    p_ph = [0.0] * MAX_PARTICLES

    cpar = array("i", [cols, rows, 0, 0, 0, 0, 0, 0, 110, tstep])
    rpar = array("i", [cols, rows, 0, 256, FLICKER_MIN_Q8, FLICKER_SPAN_Q8])

    fb = ctx.fb
    rand = random.random
    uniform = random.uniform
    randint = random.randint
    bits = random.getrandbits
    sin = math.sin
    cos = math.cos
    convect = CONVECT
    render = RENDER
    col_max = cols - 1
    row1 = cols
    spark_vy_scale = 1.0 + (row_scale - 1.0) * 0.42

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

        rm1 = float(max(1, rows - 1))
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
            j_x[slot] = cx + uniform(-cols * 0.30, cols * 0.30)
        else:
            j_x[slot] = uniform(0.8, cols - 1.8)
        j_vx[slot] = uniform(-0.16, 0.16) * col_scale
        j_age[slot] = 0.0
        j_dur[slot] = uniform(10.0, 22.0)
        j_amp[slot] = uniform(0.92, 1.35)
        j_w[slot] = uniform(1.10, 1.85) * (0.72 + 0.28 * col_scale)

    def spawn_particle(kind, px, py, sway_val):
        for idx in range(MAX_PARTICLES):
            if p_active[idx] == 0:
                p_active[idx] = 1
                p_kind[idx] = kind
                p_x[idx] = px
                p_y[idx] = py
                if kind == 1:
                    p_vx[idx] = uniform(-0.10, 0.10) * col_scale + sway_val * 0.22
                    p_vy[idx] = uniform(0.28, 0.46) * spark_vy_scale
                    p_h[idx] = uniform(170.0, 235.0)
                else:
                    p_vx[idx] = uniform(-0.12, 0.12) * col_scale + sway_val * 0.16
                    p_vy[idx] = uniform(0.36, 0.64) * spark_vy_scale
                    p_h[idx] = uniform(205.0, 255.0)
                p_ph[idx] = uniform(0.0, 6.283)
                return

    for j in range(MAX_JETS):
        spawn_jet(j, "classic")
        # Stagger initial phases evenly so multiple tongues are always active
        j_age[j] = j_dur[j] * ((j + 0.2) / float(MAX_JETS))

    sim_t = 0.0
    scroll1 = 0.0
    scroll2 = 0.0
    wind_scroll = 0.0
    sim_acc = 0.0
    dt_step = FRAME_MS / 1000.0
    wick_row = (3 if rows >= 24 else 1) + (2 if rows >= 24 else 1)

    def step_sim(pal, h_opt, t_opt, w_opt, e_opt):
        nonlocal scroll1, scroll2, wind_scroll
        t = sim_t

        gust = sin(t * 1.15) * 0.62 + sin(t * 2.55 + 1.2) * 0.38
        sway = gust * 0.68 * w_opt
        inv_rm1 = 1.0 / float(max(1, rows - 1))
        w_amp = 0.20 + 0.20 * t_opt
        t_wave = t * 4.4
        for y in range(rows):
            yn = y * inv_rm1
            wave = sin(yn * 5.4 - t_wave) * w_amp * yn
            sh_y = -(sway * (0.35 + 1.15 * yn) + wave)
            sy_q8 = int(sh_y * 185.0)
            if sy_q8 < -195:
                sy_q8 = -195
            elif sy_q8 > 195:
                sy_q8 = 195
            swayy[y] = SWAY_BIAS + sy_q8

        rise_mul = 0.85 + 0.25 * t_opt
        scroll1 = (scroll1 + 0.65 * rise_mul) % 64.0
        scroll2 = (scroll2 + 1.25 * rise_mul) % 64.0
        wind_scroll = (wind_scroll + sway * 0.32) % 32.0

        if pal == "candle":
            w_rad = 1.95 * (0.72 + 0.28 * col_scale)
            breath = sin(t * 5.1) * 0.08 + sin(t * 8.7 + 0.7) * 0.04
            inv_wr = 1.0 / max(1.0, w_rad)
            for x in range(cols):
                adx = abs(x - cx)
                u = adx * inv_wr
                df = 0.88 + u * u * 1.48
                dfac[x] = int(1200.0 if df * 256.0 > 1200.0 else df * 256.0)
                heat[x] = 0
            base_r = wick_row * cols
            above_r = (wick_row + 1) * cols if wick_row + 1 < rows else base_r
            fcx = cx + sway * 0.24
            inv_br = 1.0 / (w_rad * 1.18)
            for x in range(cols):
                adx = abs(x - fcx)
                u = adx * inv_br
                if u < 1.0:
                    prof = 1.0 - u * u
                    hv = int((198.0 + 60.0 * prof) * (0.95 + breath) * prof * 256.0)
                    if hv > 65280:
                        hv = 65280
                    heat[base_r + x] = hv
                    if u < 0.72:
                        h1 = int(hv * 0.94)
                        if heat[above_r + x] < h1:
                            heat[above_r + x] = h1
                else:
                    heat[base_r + x] = 0
        else:
            for j in range(n_jets):
                j_age[j] += 1.0
                j_x[j] += j_vx[j] + sway * 0.06
                if j_x[j] < 0.5:
                    j_x[j] = 0.5
                    j_vx[j] = abs(j_vx[j])
                elif j_x[j] > col_max - 0.5:
                    j_x[j] = col_max - 0.5
                    j_vx[j] = -abs(j_vx[j])
                if j_age[j] >= j_dur[j]:
                    spawn_jet(j, pal)
                j_env[j] = sin(3.1415926 * j_age[j] / j_dur[j]) * j_amp[j]

            t1 = t * 2.15
            t2 = t * 3.45
            t3 = t * 1.35
            inv_x_div = 1.0 / (1.0 + (col_scale - 1.0) * 0.52)
            turb_mod = 0.52 + 0.48 * t_opt
            ed_mul = 0.58 if pal == "campfire" else 0.28
            for x in range(cols):
                xn = x * inv_x_div
                wave = (sin(t1 + xn * 1.05) * 0.46
                        + sin(t2 - xn * 1.48 + 1.4) * 0.36
                        + cos(t3 + xn * 0.56 - 0.8) * 0.18)
                jet_boost = 0.0
                for j in range(n_jets):
                    dx = x - j_x[j]
                    jw = j_w[j]
                    if -jw * 1.6 < dx < jw * 1.6:
                        u = dx / jw
                        g = 1.0 - u * u * 0.39
                        if g > 0.0:
                            jet_boost += j_env[j] * g * g
                if jet_boost > 1.45:
                    jet_boost = 1.45

                ed = edge_drop[x] * ed_mul
                df = 1.24 - (wave * 0.44 + jet_boost * 0.56) * turb_mod + ed * 0.76
                if df < 0.35:
                    df = 0.35
                elif df > 2.25:
                    df = 2.25
                dfac[x] = int(df * 256.0 + 0.5)

                bh = 160.0 + wave * 36.0 * turb_mod + jet_boost * 84.0 - ed * 68.0 + uniform(-12.0, 14.0)
                if bh < 76.0:
                    bh = 76.0
                elif bh > 255.0:
                    bh = 255.0
                heat[x] = int(bh * 256.0)
                if jet_boost > 0.54:
                    h1 = int(min(255.0, bh * 0.96) * 256.0)
                    if heat[row1 + x] < h1:
                        heat[row1 + x] = h1

        cpar[2] = (-int(wind_scroll)) & TURB_WM
        cpar[3] = (-int(scroll1)) & TURB_HM
        cpar[4] = (-int(wind_scroll * 1.4 + 9)) & TURB_WM
        cpar[5] = (-int(scroll2)) & TURB_HM
        cpar[6] = dmin_q8
        cpar[7] = dspan_q8
        cpar[8] = curl_q8
        convect(cpar, cbufs)

        if e_opt > 0.0:
            p_mul = 1.35 if pal == "campfire" else (0.10 if pal == "candle" else 1.0)
            spark_prob = min(0.65, 0.22 * col_scale * e_opt * p_mul)
            wisp_prob = min(0.55, 0.26 * col_scale * (0.4 + 0.6 * t_opt) * (0.4 + 0.6 * e_opt)
                            * (0.15 if pal == "candle" else 1.0))
            if rand() < spark_prob or rand() < wisp_prob:
                if pal == "candle":
                    sx = int(round(cx + uniform(-1.0, 1.0)))
                    if sx < 0:
                        sx = 0
                    elif sx > col_max:
                        sx = col_max
                else:
                    sx = randint(0, col_max)
                tip_y = -1
                min_y = max(3, rows >> 2)
                for sy in range(rows - 2, min_y - 1, -1):
                    if heat[sy * cols + sx] > 9728:
                        tip_y = sy
                        break
                if tip_y >= min_y:
                    if rand() < wisp_prob and tip_y < rows - 2:
                        spawn_particle(1, float(sx), float(tip_y) + 0.35, sway)
                    elif rand() < spark_prob:
                        spawn_particle(0, float(sx), float(tip_y) + 0.5, sway)

        return sway

    cur_palette = ctx.param("palette", "classic")
    if cur_palette not in PALETTE_SPECS:
        cur_palette = "classic"
    clut = _get_lut(cur_palette)
    spec = PALETTE_SPECS[cur_palette]
    h_opt = _num_param(ctx, "height", 1.0, 0.4, 1.4)
    t_opt = _num_param(ctx, "turbulence", 1.0, 0.3, 2.0)
    w_opt = _num_param(ctx, "wind", 1.0, 0.0, 2.0)
    e_opt = _num_param(ctx, "embers", 1.0, 0.0, 2.0)
    apply_tables(cur_palette, h_opt, t_opt)
    prev_cfg = (cur_palette, h_opt, t_opt)
    rbufs = (heat, heat_prev, clut, noise, fb)

    # Warm up across the full panel height so frame 1 already shows fully formed ragged tongues
    sway_last = 0.0
    for _ in range(rows):
        sim_t = (sim_t + dt_step) % 1800.0
        sway_last = step_sim(cur_palette, h_opt, t_opt, w_opt, e_opt)
    for i in range(n_px):
        heat_prev[i] = heat[i]
    sim_t = (sim_t + dt_step) % 1800.0
    sway_last = step_sim(cur_palette, h_opt, t_opt, w_opt, e_opt)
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

        if pal != cur_palette:
            cur_palette = pal
            clut = _get_lut(pal)
            spec = PALETTE_SPECS[pal]
            rbufs = (heat, heat_prev, clut, noise, fb)

        cfg_key = (pal, h_opt, t_opt)
        if cfg_key != prev_cfg:
            prev_cfg = cfg_key
            apply_tables(pal, h_opt, t_opt)

        sim_t = (sim_t + dt_step * speed) % 1800.0
        sim_acc += speed
        if speed >= 0.999:
            steps = int(sim_acc)
            if steps > 3:
                steps = 3
            sim_acc -= steps
            for _ in range(steps):
                sway_last = step_sim(pal, h_opt, t_opt, w_opt, e_opt)
            flick_oc = bits(NOISE_BITS)
            alpha_q8 = 256
        else:
            if sim_acc >= 1.0:
                sim_acc -= 1.0
                for i in range(n_px):
                    heat_prev[i] = heat[i]
                sway_last = step_sim(pal, h_opt, t_opt, w_opt, e_opt)
                flick_oc = bits(NOISE_BITS)
            alpha_q8 = int(sim_acc * 256.0)
            if alpha_q8 < 0:
                alpha_q8 = 0
            elif alpha_q8 > 255:
                alpha_q8 = 255

        n_active = 0
        sway_dx = sway_last * 0.09 * col_scale
        for idx in range(MAX_PARTICLES):
            if p_active[idx] == 0:
                continue
            kind = p_kind[idx]
            wob = sin(sim_t * 6.5 + p_ph[idx]) * 0.06 * col_scale
            p_x[idx] += (p_vx[idx] + sway_dx + wob) * speed
            p_y[idx] += p_vy[idx] * speed
            cool_rate = (20.0 if kind == 1 else 10.5) * speed
            p_h[idx] -= cool_rate
            if 0.0 <= p_x[idx] < cols and p_y[idx] < rows and p_h[idx] > 20.0:
                n_active += 1
            else:
                p_active[idx] = 0

        rpar[2] = flick_oc
        rpar[3] = alpha_q8
        render(rpar, rbufs)

        if pal == "campfire":
            _draw_campfire_logs(fb, log_cells, sim_t)
        elif pal == "candle":
            _draw_candle_base(fb, cols, rows, sim_t)

        sp_lo, sp_mid, sp_hi = spec[1]
        wlo, whi = spec[2], spec[3]
        for idx in range(MAX_PARTICLES):
            if p_active[idx] == 0:
                continue
            sx = int(p_x[idx] + 0.5)
            sy = int(p_y[idx] + 0.5)
            if 0 <= sx < cols and 0 <= sy < rows:
                ht = p_h[idx] / 255.0
                if ht > 1.0:
                    ht = 1.0
                if p_kind[idx] == 1:
                    sr = int(wlo[0] + (whi[0] - wlo[0]) * ht)
                    sg = int(wlo[1] + (whi[1] - wlo[1]) * ht)
                    sb = int(wlo[2] + (whi[2] - wlo[2]) * ht)
                    so = (sy * cols + sx) * 3
                    if sr > fb[so]:
                        fb[so] = sr
                    if sg > fb[so + 1]:
                        fb[so + 1] = sg
                    if sb > fb[so + 2]:
                        fb[so + 2] = sb
                    if sy > 0 and ht > 0.30:
                        tx = sx - 1 if sway_last > 0.12 and sx > 0 else (sx + 1 if sway_last < -0.12 and sx < col_max else sx)
                        so2 = ((sy - 1) * cols + tx) * 3
                        tr = (sr * 3) >> 2
                        tg = (sg * 3) >> 2
                        tb_c = (sb * 3) >> 2
                        if tr > fb[so2]:
                            fb[so2] = tr
                        if tg > fb[so2 + 1]:
                            fb[so2 + 1] = tg
                        if tb_c > fb[so2 + 2]:
                            fb[so2 + 2] = tb_c
                else:
                    tw = 0.80 + 0.24 * sin(sim_t * 19.0 + p_ph[idx])
                    if ht < 0.5:
                        u = ht * 2.0
                        sr = int((sp_lo[0] + (sp_mid[0] - sp_lo[0]) * u) * tw)
                        sg = int((sp_lo[1] + (sp_mid[1] - sp_lo[1]) * u) * tw)
                        sb = int((sp_lo[2] + (sp_mid[2] - sp_lo[2]) * u) * tw)
                    else:
                        u = (ht - 0.5) * 2.0
                        sr = int((sp_mid[0] + (sp_hi[0] - sp_mid[0]) * u) * tw)
                        sg = int((sp_mid[1] + (sp_hi[1] - sp_mid[1]) * u) * tw)
                        sb = int((sp_mid[2] + (sp_hi[2] - sp_mid[2]) * u) * tw)
                    if sr > 255:
                        sr = 255
                    if sg > 255:
                        sg = 255
                    if sb > 255:
                        sb = 255
                    so = (sy * cols + sx) * 3
                    if sr > fb[so]:
                        fb[so] = sr
                    if sg > fb[so + 1]:
                        fb[so + 1] = sg
                    if sb > fb[so + 2]:
                        fb[so + 2] = sb

        ctx.status("%s | embers %d | %s kernels" % (pal, n_active, KERNEL_NAME))
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
