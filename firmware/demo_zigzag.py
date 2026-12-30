"""demo_zigzag.py -- Smooth Gradient Zig-Zag & Arc Chasers with Zero-Black Reveals & HDR."""

import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "ZIG-ZAG"
BRIGHTNESS = 0.09
FRAME_MS = 25

_COS256 = array("f", [math.cos(i * (6.283185307179586 / 256.0)) for i in range(256)])
_S5_128 = array("f", [math.sin(5.0 * (-math.pi + i * (6.283185307179586 / 128.0))) for i in range(128)])
_C5_128 = array("f", [math.cos(5.0 * (-math.pi + i * (6.283185307179586 / 128.0))) for i in range(128)])

# 14 curated 7-stop palettes, packed as 14 * 21 RGB bytes
_PAL_RGB = (
    b"\x00\xf0\xff\x00\x8c\xff\x5a\x1e\xff\xaa\x0a\xf5\xff\x0a\xa0\xff\x46\x46\xff\xb9\x00"  # 0 Cyberpunk Neon
    b"\x4b\x0a\x91\xa0\x0f\x82\xe6\x19\x4b\xff\x46\x28\xff\x7d\x0f\xff\xb9\x00\xff\xe6\x3c"  # 1 Sunset Horizon
    b"\x05\x14\x73\x0a\x4b\xd7\x00\x8c\xff\x00\xd7\xf0\x00\xf5\xb4\x2d\xff\x82\x87\xff\x37"  # 2 Bioluminescent Abyss
    b"\x46\x0a\x6e\x87\x0a\xd2\xe6\x0a\x87\xff\x4b\x14\xff\x8c\x00\xff\xcd\x00\xff\xf5\x32"  # 3 Solar Synthwave
    b"\x05\x2d\x19\x0a\x5f\x2d\x00\xa5\x46\x14\xe1\x73\x50\xff\x37\xa5\xff\x14\xeb\xe1\x00"  # 4 Emerald Matrix
    b"\x0f\x0f\x6e\x41\x14\xe1\x91\x0f\xf0\xff\x0f\x8c\xff\x50\x28\xff\x8c\x00\xff\xe1\x0a"  # 5 Outrun Arcade
    b"\x3c\x05\x50\x78\x0f\xaf\xaa\x1e\xeb\xe6\x14\xa0\xe6\x14\x32\xff\x5f\x0f\xff\xb9\x14"  # 6 Amethyst Flame
    b"\x0a\x1e\x8c\x14\x69\xf0\x00\xd2\xd2\x37\xeb\xa0\xf5\xd7\x37\xff\x87\x55\xeb\x2d\x9b"  # 7 Dreamscape Pop
    b"\x41\x19\x5f\x78\x2d\xa5\xaa\x5a\xd2\xe1\xbe\x87\xeb\xaf\x2d\x5f\xc8\x41\x14\x73\x2d"  # 8 Matcha & Taro
    b"\x05\x14\x5a\x0f\x32\xa0\x32\x78\xe6\x00\xc3\xf0\x69\xe6\xff\x7d\xf5\xd7\xc3\xeb\xff"  # 9 Nordic Frost
    b"\x46\x19\x0f\xa0\x28\x19\xe1\x3c\x1e\xff\x7d\x0f\xf5\xb4\x14\xe6\xbe\x5f\x14\xb9\xaa"  # 10 Desert Mirage
    b"\x41\x0a\x37\x82\x14\x5f\xdc\x1e\x7d\xff\x46\xa0\xff\x78\x87\xff\xaf\x50\x50\xd2\x5a"  # 11 Sakura Bloom
    b"\x37\x14\x0f\x8c\x19\x19\xd2\x28\x14\xf0\x5a\x0f\xfa\xa0\x0a\xdc\xb9\x19\x23\x82\x28"  # 12 Earthy Autumn
    b"\x14\x05\x46\x32\x0f\x82\x69\x37\xeb\xa5\x1e\xf0\xe6\x19\xaf\x00\xdc\xd2\xff\xd7\x19"  # 13 Cosmic Nebula
)
_NUM_PALS = 14
_PAL_MAP = {
    "cyberpunk": 0, "sunset": 1, "abyss": 2, "synthwave": 3,
    "emerald": 4, "frost": 9, "sakura": 11, "nebula": 13,
}

_PATHS = (
    "1_sharp_bend", "2_sharp_bends", "smooth_arc", "smooth_scurve",
    "dual_racing", "closed_loop", "forked_branch", "spiral_coil",
)
_CHASERS = ("normal", "zipper", "split_palette", "contour_stripe")
_TRANSITIONS = (
    "direct_overdraw", "crossfade", "fiery_pull", "fiery_burn",
    "double_slash", "burning_paper", "retract_unzip", "shatter_drop",
    "ember_dissolve", "melt_drip",
)


def _pal_lut(p_idx, rev=False):
    """Build 64-entry cosine-eased RGB LUT (192 bytes) for palette index p_idx."""
    lut = bytearray(192)
    base = p_idx * 21
    pr = _PAL_RGB
    for i in range(64):
        t = (63 - i) / 63.0 if rev else i / 63.0
        pos = t * 6.0
        idx = int(pos)
        if idx >= 6:
            idx = 5
            sf = 1.0
        else:
            sf = 0.5 * (1.0 - math.cos((pos - idx) * math.pi))
        o0 = base + idx * 3
        o1 = o0 + 3
        d = i * 3
        lut[d] = int(pr[o0] + (pr[o1] - pr[o0]) * sf)
        lut[d + 1] = int(pr[o0 + 1] + (pr[o1 + 1] - pr[o0 + 1]) * sf)
        lut[d + 2] = int(pr[o0 + 2] + (pr[o1 + 2] - pr[o0 + 2]) * sf)
    return lut


def _lut_rgb(lut, t, dim_q8=256):
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    o = int(t * 63.0 + 0.5) * 3
    r, g, b = lut[o], lut[o + 1], lut[o + 2]
    if dim_q8 < 256:
        r = (r * dim_q8) >> 8
        g = (g * dim_q8) >> 8
        b = (b * dim_q8) >> 8
    return r, g, b


def _ping_pong(u):
    m = u % 2.0
    return m if m <= 1.0 else (2.0 - m)


def _dedup(pts):
    out = []
    for pt in pts:
        if not out or out[-1] != pt:
            out.append(pt)
    return out


def _bresenham(x0, y0, x1, y1):
    pts = []
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    cx, cy = x0, y0
    while True:
        pts.append((cx, cy))
        if cx == x1 and cy == y1:
            break
        e2 = err << 1
        if e2 > -dy:
            err -= dy
            cx += sx
        if e2 < dx:
            err += dx
            cy += sy
    return pts


def _connect(sample):
    if not sample:
        return [(0, 0)]
    dense = []
    for i in range(len(sample) - 1):
        seg = _bresenham(sample[i][0], sample[i][1], sample[i + 1][0], sample[i + 1][1])
        dense.extend(seg[1:] if dense else seg)
    return _dedup(dense if dense else sample)


def _bezier(ctrl, cols, rows, steps):
    sample = []
    n = len(ctrl) - 1
    for step in range(steps + 1):
        t = step / float(steps)
        it = 1.0 - t
        if n == 2:
            a, b, c = it * it, 2.0 * it * t, t * t
            x = a * ctrl[0][0] + b * ctrl[1][0] + c * ctrl[2][0]
            y = a * ctrl[0][1] + b * ctrl[1][1] + c * ctrl[2][1]
        else:
            it2, t2 = it * it, t * t
            a, b, c, d = it2 * it, 3.0 * it2 * t, 3.0 * it * t2, t2 * t
            x = a * ctrl[0][0] + b * ctrl[1][0] + c * ctrl[2][0] + d * ctrl[3][0]
            y = a * ctrl[0][1] + b * ctrl[1][1] + c * ctrl[2][1] + d * ctrl[3][1]
        ix = max(0, min(cols - 1, int(round(x))))
        iy = max(0, min(rows - 1, int(round(y))))
        if not sample or sample[-1] != (ix, iy):
            sample.append((ix, iy))
    return _connect(sample)


def _gen_paths(mode, cols, rows, xs, ys, ss, lead_spd):
    def rx(a, b):
        lo = max(0, min(cols - 1, int(round(a * xs))))
        hi = max(lo, min(cols - 1, int(round(b * xs))))
        return random.randint(lo, hi)

    def ry(a, b):
        lo = max(0, min(rows - 1, int(round(a * ys))))
        hi = max(lo, min(rows - 1, int(round(b * ys))))
        return random.randint(lo, hi)

    steps = max(28, int(round(28 * ss)))
    if mode == "1_sharp_bend":
        if random.random() < 0.6:
            y0, y2 = (0, rows - 1) if random.random() < 0.5 else (rows - 1, 0)
            x0 = rx(1, 3)
            x1 = rx(8, 10) if random.random() < 0.5 else rx(0, 2)
            if x1 == x0:
                x1 = cols - 1 - x0
            y1 = ry(5, 10)
            x2 = rx(1, 3) if x1 > (cols >> 1) else rx(8, 10)
            pts = _bresenham(x0, y0, x1, y1)[:-1] + _bresenham(x1, y1, x2, y2)
        else:
            x0, x2 = (0, cols - 1) if random.random() < 0.5 else (cols - 1, 0)
            y0, y1, x1, y2 = ry(2, 5), ry(11, 15), rx(3, 7), ry(2, 5)
            pts = _bresenham(x0, y0, x1, y1)[:-1] + _bresenham(x1, y1, x2, y2)
        return [(_dedup(pts), 0)]

    if mode == "2_sharp_bends":
        if random.random() < 0.65:
            y0, y3 = (0, rows - 1) if random.random() < 0.5 else (rows - 1, 0)
            x0, x1 = rx(1, 3), rx(8, 10)
            y1 = ry(4, 7) if y0 < y3 else ry(8, 11)
            x2 = rx(0, 2)
            y2 = ry(8, 11) if y0 < y3 else ry(4, 7)
            x3 = rx(8, 10)
            pts = _bresenham(x0, y0, x1, y1)[:-1] + _bresenham(x1, y1, x2, y2)[:-1] + _bresenham(x2, y2, x3, y3)
        else:
            x0, x3 = (0, cols - 1) if random.random() < 0.5 else (cols - 1, 0)
            y0, y1, x1, y2, x2, y3 = ry(2, 5), ry(11, 15), rx(3, 5), ry(1, 4), rx(6, 8), ry(11, 15)
            pts = _bresenham(x0, y0, x1, y1)[:-1] + _bresenham(x1, y1, x2, y2)[:-1] + _bresenham(x2, y2, x3, y3)
        return [(_dedup(pts), 0)]

    if mode == "smooth_arc":
        if random.random() < 0.55:
            y0, y2 = (0, rows - 1) if random.random() < 0.5 else (rows - 1, 0)
            x0, x2 = rx(1, 4), rx(1, 4)
            pad = int(round(2.0 * xs))
            x1 = random.randint(cols - pad, cols + pad) if random.random() < 0.5 else random.randint(-pad, pad)
            pts = _bezier([(x0, y0), (x1, ry(5, 10)), (x2, y2)], cols, rows, steps)
        else:
            p0 = (0, ry(2, 6)) if random.random() < 0.5 else (cols - 1, ry(2, 6))
            p2 = (cols - 1 - p0[0], ry(9, 14))
            p1 = (rx(2, 8), ry(0, 3) if random.random() < 0.5 else ry(12, 15))
            pts = _bezier([p0, p1, p2], cols, rows, steps)
        return [(pts, 0)]

    if mode == "smooth_scurve":
        y0, y3 = (0, rows - 1) if random.random() < 0.5 else (rows - 1, 0)
        p1x = int(round(1.0 * xs))
        p2x = int(round(2.0 * xs))
        ctrl = [
            (rx(1, 3), y0),
            (random.randint(cols - p2x, cols + p1x), ry(3, 6) if y0 < y3 else ry(9, 12)),
            (random.randint(-p1x, p2x), ry(9, 12) if y0 < y3 else ry(3, 6)),
            (rx(7, 10), y3),
        ]
        return [(_bezier(ctrl, cols, rows, steps), 0)]

    if mode == "dual_racing":
        if random.random() < 0.5:
            pa = _bezier([(rx(0, 2), 0), (rx(2, 5), ry(5, 10)), (rx(0, 3), rows - 1)], cols, rows, steps)
            pb = _bezier([(rx(8, 10), rows - 1), (rx(5, 8), ry(5, 10)), (rx(7, 10), 0)], cols, rows, steps)
        else:
            pa = _bezier([(0, ry(0, 4)), (rx(3, 7), ry(3, 7)), (cols - 1, ry(1, 5))], cols, rows, steps)
            pb = _bezier([(cols - 1, ry(11, 15)), (rx(3, 7), ry(8, 12)), (0, ry(10, 14))], cols, rows, steps)
        return [(pa, 0), (pb, 0)]

    if mode == "closed_loop":
        cx, cy = rx(4, 6), ry(6, 9)
        rad_x = max(2.2, random.uniform(2.6, 3.6) * xs)
        rad_y = max(3.0, random.uniform(3.6, 5.2) * ys)
        if random.random() < 0.5:
            sample = []
            sa = random.uniform(0.0, 6.283)
            d = 1.0 if random.random() < 0.5 else -1.0
            for i in range(steps + 1):
                ang = sa + d * (6.283185 * i / float(steps))
                ix = max(0, min(cols - 1, int(round(cx + rad_x * math.cos(ang)))))
                iy = max(0, min(rows - 1, int(round(cy + rad_y * math.sin(ang)))))
                if not sample or sample[-1] != (ix, iy):
                    sample.append((ix, iy))
            return [(_connect(sample), 0)]
        corners = [
            (cx, min(rows - 1, int(round(cy + rad_y)))),
            (min(cols - 1, int(round(cx + rad_x))), cy),
            (cx, max(0, int(round(cy - rad_y)))),
            (max(0, int(round(cx - rad_x))), cy),
        ]
        rot = random.randint(0, 3)
        corners = corners[rot:] + corners[:rot]
        corners.append(corners[0])
        return [(_connect(corners), 0)]

    if mode == "forked_branch":
        if random.random() < 0.65:
            y0, ye = (0, rows - 1) if random.random() < 0.5 else (rows - 1, 0)
            x0, jx = rx(4, 6), rx(4, 6)
            jy = ry(5, 7) if y0 < ye else ry(8, 10)
            trunk = _bezier([(x0, y0), (rx(3, 7), (y0 + jy) >> 1), (jx, jy)], cols, rows, steps)
            bl = _bezier([(jx, jy), (rx(1, 3), (jy + ye) >> 1), (rx(0, 2), ye)], cols, rows, steps)
            br = _bezier([(jx, jy), (rx(7, 9), (jy + ye) >> 1), (rx(8, 10), ye)], cols, rows, steps)
        else:
            x0, xe = (0, cols - 1) if random.random() < 0.5 else (cols - 1, 0)
            y0, jy = ry(6, 9), ry(6, 9)
            jx = rx(3, 5) if x0 < xe else rx(5, 7)
            trunk = _bezier([(x0, y0), ((x0 + jx) >> 1, ry(5, 10)), (jx, jy)], cols, rows, steps)
            bl = _bezier([(jx, jy), ((jx + xe) >> 1, ry(10, 14)), (xe, ry(12, 15))], cols, rows, steps)
            br = _bezier([(jx, jy), ((jx + xe) >> 1, ry(1, 5)), (xe, ry(0, 3))], cols, rows, steps)
        ft = max(1, (len(trunk) - 1) // max(1, lead_spd))
        return [(trunk, 0), (bl[1:], ft), (br[1:], ft)]

    # spiral_coil
    cx = (cols - 1) * 0.5 + random.uniform(-0.8, 0.8) * xs
    cy = (rows - 1) * 0.5 + random.uniform(-1.0, 1.0) * ys
    turns = random.uniform(1.35, 1.85)
    sa = random.uniform(0.0, 6.283)
    d = 1.0 if random.random() < 0.5 else -1.0
    mrx, mry = cols * 0.48, rows * 0.48
    sp_steps = max(36, int(round(44 * ss)))
    sample = []
    for i in range(sp_steps + 1):
        f = i / float(sp_steps)
        ang = sa + d * (6.283185 * turns * f)
        ix = max(0, min(cols - 1, int(round(cx + mrx * f * math.cos(ang)))))
        iy = max(0, min(rows - 1, int(round(cy + mry * f * math.sin(ang)))))
        if not sample or sample[-1] != (ix, iy):
            sample.append((ix, iy))
    pts = _connect(sample)
    if random.random() < 0.35:
        pts.reverse()
    return [(pts, 0)]


def _build_tracks(lead_paths, lut_a, lut_b, flow_out, c_style, cols, rows, n, lead_spd, chaser_spd, stagger,
                  px_x, px_y, raster_dst=None):
    """Multi-source BFS track builder; when raster_dst is set, paints directly without sorting."""
    vis = bytearray(n)
    use_split = c_style == "split_palette"
    need_near = raster_dst is None or use_split
    if need_near:
        sx, sy, stx, sty, spid, sord = [], [], [], [], [], []
        near = array("H", [0] * n)
    frontier = []
    vc = 0

    for pid, (pts, st) in enumerate(lead_paths):
        np_ = len(pts)
        for i in range(np_):
            px, py = pts[i]
            p = py * cols + px
            if need_near:
                if i < np_ - 1:
                    tx, ty = pts[i + 1][0] - px, pts[i + 1][1] - py
                elif i > 0:
                    tx, ty = px - pts[i - 1][0], py - pts[i - 1][1]
                else:
                    tx, ty = 0, 1
                si = len(sx)
                sx.append(px)
                sy.append(py)
                stx.append(tx)
                sty.append(ty)
                spid.append(pid)
                sord.append(st * lead_spd + i)
                if not vis[p]:
                    vis[p] = 1
                    near[p] = si
                    frontier.append(p)
                    vc += 1
            elif not vis[p]:
                vis[p] = 1
                frontier.append(p)
                vc += 1

    layers = []
    cmax = cols - 1
    rmax = rows - 1
    while vc < n:
        nxt = []
        if need_near:
            for p in frontier:
                x = px_x[p]
                y = px_y[p]
                ns = near[p]
                if x > 0 and not vis[p - 1]:
                    vis[p - 1] = 1
                    near[p - 1] = ns
                    nxt.append(p - 1)
                if x < cmax and not vis[p + 1]:
                    vis[p + 1] = 1
                    near[p + 1] = ns
                    nxt.append(p + 1)
                if y > 0 and not vis[p - cols]:
                    vis[p - cols] = 1
                    near[p - cols] = ns
                    nxt.append(p - cols)
                if y < rmax and not vis[p + cols]:
                    vis[p + cols] = 1
                    near[p + cols] = ns
                    nxt.append(p + cols)
        else:
            for p in frontier:
                x = px_x[p]
                y = px_y[p]
                if x > 0 and not vis[p - 1]:
                    vis[p - 1] = 1
                    nxt.append(p - 1)
                if x < cmax and not vis[p + 1]:
                    vis[p + 1] = 1
                    nxt.append(p + 1)
                if y > 0 and not vis[p - cols]:
                    vis[p - cols] = 1
                    nxt.append(p - cols)
                if y < rmax and not vis[p + cols]:
                    vis[p + cols] = 1
                    nxt.append(p + cols)
        if not nxt:
            for p in range(n):
                if not vis[p]:
                    vis[p] = 1
                    if need_near:
                        near[p] = 0
                    nxt.append(p)
        vc += len(nxt)
        layers.append(nxt)
        frontier = nxt

    max_lvl = max(1, len(layers))
    use_zipper = c_style == "zipper"
    use_stripe = c_style == "contour_stripe"
    dual = len(lead_paths) == 2
    lead_t = 0.0 if flow_out else 1.0

    # Fast direct rasterization path for _seed_buf (skips sorting & track allocations)
    if raster_dst is not None:
        dst = raster_dst
        for pid, (pts, _) in enumerate(lead_paths):
            if not pts:
                continue
            cr, cg, cb = _lut_rgb(lut_b if (use_split and dual and pid == 1) else lut_a, lead_t)
            for px, py in pts:
                bo = (py * cols + px) * 3
                dst[bo] = cr
                dst[bo + 1] = cg
                dst[bo + 2] = cb
        inv_ml = 1.0 / float(max_lvl)
        for li, cells in enumerate(layers):
            lvl = li + 1
            frac = lvl * inv_ml
            tv = frac if flow_out else (1.0 - frac)
            dim_q8 = 158 if (use_stripe and (lvl % 3 == 0)) else 256
            ca = _lut_rgb(lut_a, tv, dim_q8)
            if not use_split:
                cr, cg, cb = ca
                for p in cells:
                    bo = p * 3
                    dst[bo] = cr
                    dst[bo + 1] = cg
                    dst[bo + 2] = cb
            else:
                cb_ = _lut_rgb(lut_b, tv, dim_q8)
                for p in cells:
                    ns = near[p]
                    if dual:
                        is_alt = spid[ns] == 1
                    else:
                        vx = px_x[p] - sx[ns]
                        vy = px_y[p] - sy[ns]
                        is_alt = (stx[ns] * vy - sty[ns] * vx) < 0
                    cr, cg, cb = cb_ if is_alt else ca
                    bo = p * 3
                    dst[bo] = cr
                    dst[bo + 1] = cg
                    dst[bo + 2] = cb
        return None, None

    # Track list item: (offs, cr, cg, cb, sr, sg, sb, start_tick, speed, level)
    # Layer group item: (offs, base_t, is_alt, dim_q8)
    tracks = []
    groups = []

    for pid, (pts, st) in enumerate(lead_paths):
        if not pts:
            continue
        is_alt = use_split and dual and pid == 1
        cr, cg, cb = _lut_rgb(lut_b if is_alt else lut_a, lead_t)
        sr = (cr * 141 + 255 * 115) >> 8
        sg = (cg * 141 + 255 * 115) >> 8
        sb = (cb * 141 + 255 * 115) >> 8
        offs = array("H", [(py * cols + px) * 3 for (px, py) in pts])
        tracks.append((offs, cr, cg, cb, sr, sg, sb, st, lead_spd, 0))
        groups.append((offs, lead_t, is_alt, 256))

    stag_acc = stagger
    inv_ml = 1.0 / float(max_lvl)
    for li, cells in enumerate(layers):
        lvl = li + 1
        frac = lvl * inv_ml
        tv = frac if flow_out else (1.0 - frac)
        dim_q8 = 158 if (use_stripe and (lvl % 3 == 0)) else 256
        buckets = {}
        for p in cells:
            ns = near[p]
            vx = px_x[p] - sx[ns]
            vy = px_y[p] - sy[ns]
            dsq = vx * vx + vy * vy
            side = 0 if (stx[ns] * vy - sty[ns] * vx) >= 0 else 1
            bp = spid[ns] if dual else 0
            bk = (bp << 1) | side
            # Pack into a 29-bit MicroPython small int for zero-tuple sorting
            packed = (sord[ns] << 19) | ((dsq if dsq < 511 else 511) << 10) | p
            lst = buckets.get(bk)
            if lst is None:
                buckets[bk] = [packed]
            else:
                lst.append(packed)

        for bk, items in buckets.items():
            items.sort()
            side = bk & 1
            bp = bk >> 1
            if use_zipper and ((lvl + side) & 1):
                items.reverse()
            is_alt = use_split and ((bp == 1) if dual else (side == 1))
            cr, cg, cb = _lut_rgb(lut_b if is_alt else lut_a, tv, dim_q8)
            sr = (cr * 141 + 255 * 115) >> 8
            sg = (cg * 141 + 255 * 115) >> 8
            sb = (cb * 141 + 255 * 115) >> 8
            offs = array("H", [(it & 1023) * 3 for it in items])
            tracks.append((offs, cr, cg, cb, sr, sg, sb, stag_acc, chaser_spd, lvl))
            groups.append((offs, tv, is_alt, dim_q8))
        stag_acc += stagger

    return tracks, groups


def _rasterize(tracks, dst):
    for t in tracks:
        offs, cr, cg, cb = t[0], t[1], t[2], t[3]
        for bo in offs:
            dst[bo] = cr
            dst[bo + 1] = cg
            dst[bo + 2] = cb


def _crossfade_step(src_a, src_b, dst, n3, tq8):
    inv = 256 - tq8
    i = 0
    while i < n3:
        dst[i] = (src_a[i] * inv + src_b[i] * tq8 + 128) >> 8
        i += 1


def _burn_step(base, bg, fb, dist_q8, n, rad_q8, hdr_out):
    alive = 0
    p = 0
    bo = 0
    while p < n:
        d = rad_q8 - dist_q8[p]
        if d < -205:
            fb[bo] = base[bo]
            fb[bo + 1] = base[bo + 1]
            fb[bo + 2] = base[bo + 2]
            alive += 1
        elif d < 51:
            fb[bo] = (base[bo] * 77 + 45645) >> 8
            fb[bo + 1] = (base[bo + 1] * 77 + 25955) >> 8
            fb[bo + 2] = (base[bo + 2] * 77 + 4475) >> 8
            alive += 1
        elif d < 358:
            fb[bo] = 255
            fb[bo + 1] = 215
            fb[bo + 2] = 55
            hdr_out.append((p, 210, 165, 35))
            alive += 1
        elif d < 717:
            fb[bo] = 255
            fb[bo + 1] = 70
            fb[bo + 2] = 0
            hdr_out.append((p, 155, 45, 0))
            alive += 1
        elif d < 1075:
            ct = ((d - 717) * 256) // 358
            inv = 256 - ct
            fb[bo] = (205 * inv + bg[bo] * ct + 128) >> 8
            fb[bo + 1] = (40 * inv + bg[bo + 1] * ct + 128) >> 8
            fb[bo + 2] = (bg[bo + 2] * ct + 128) >> 8
            alive += 1
        else:
            fb[bo] = bg[bo]
            fb[bo + 1] = bg[bo + 1]
            fb[bo + 2] = bg[bo + 2]
        p += 1
        bo += 3
    return alive


def _dissolve_step(base, bg, fb, thr, n, front, hdr_out):
    p = 0
    bo = 0
    while p < n:
        d = front - thr[p]
        if d < 0:
            fb[bo] = base[bo]
            fb[bo + 1] = base[bo + 1]
            fb[bo + 2] = base[bo + 2]
        elif d < 75:
            fb[bo] = 255
            fb[bo + 1] = 240
            fb[bo + 2] = 175
            hdr_out.append((p, 215, 195, 130))
        elif d < 165:
            ct = ((d - 75) * 256) // 90
            inv = 256 - ct
            fb[bo] = (255 * inv + bg[bo] * ct + 128) >> 8
            fb[bo + 1] = (210 * inv + bg[bo + 1] * ct + 128) >> 8
            fb[bo + 2] = (120 * inv + bg[bo + 2] * ct + 128) >> 8
        else:
            fb[bo] = bg[bo]
            fb[bo + 1] = bg[bo + 1]
            fb[bo + 2] = bg[bo + 2]
        p += 1
        bo += 3


def _pick_slash(cols, rows, xs, ys, ss, forced=None):
    n = cols * rows
    min_h = int(n * 0.20)
    seam_w = 1.6 * ss

    def rx(a, b):
        lo = max(0, min(cols - 1, int(round(a * xs))))
        hi = max(lo, min(cols - 1, int(round(b * xs))))
        return random.randint(lo, hi)

    def ry(a, b):
        lo = max(0, min(rows - 1, int(round(a * ys))))
        hi = max(lo, min(rows - 1, int(round(b * ys))))
        return random.randint(lo, hi)

    for _ in range(30):
        ct = forced if forced else ("vertical", "horizontal", "diagonal")[random.randint(0, 2)]
        if ct == "vertical":
            x1, y1, x2, y2 = rx(2, 8), 0, rx(2, 8), rows - 1
        elif ct == "horizontal":
            x1, y1, x2, y2 = 0, ry(3, 12), cols - 1, ry(3, 12)
        elif ct == "diag_up":
            x1, y1, x2, y2 = 0, ry(1, 5), cols - 1, ry(10, 14)
        elif ct == "diag_down":
            x1, y1, x2, y2 = 0, ry(10, 14), cols - 1, ry(1, 5)
        elif random.random() < 0.5:
            x1, y1, x2, y2 = 0, ry(1, 5), cols - 1, ry(10, 14)
        else:
            x1, y1, x2, y2 = 0, ry(10, 14), cols - 1, ry(1, 5)
        dx, dy = x2 - x1, y2 - y1
        ln = math.sqrt(dx * dx + dy * dy)
        if ln < 1e-4:
            continue
        nx, ny = -dy / ln, dx / ln
        ha, hb = [], []
        for y in range(rows):
            ro = y * cols
            for x in range(cols):
                d = (x - x1) * nx + (y - y1) * ny
                sm = 1 if abs(d) < seam_w else 0
                (ha if d >= 0.0 else hb).append((x, y, (ro + x) * 3, sm))
        if len(ha) >= min_h and len(hb) >= min_h:
            return x1, y1, nx, ny, dx / ln, dy / ln, ha, hb, _bresenham(x1, y1, x2, y2)

    cx = cols >> 1
    ha, hb = [], []
    for y in range(rows):
        ro = y * cols
        for x in range(cols):
            d = float(x - cx)
            sm = 1 if abs(d) < seam_w else 0
            (ha if d >= 0.0 else hb).append((x, y, (ro + x) * 3, sm))
    return cx, 0, -1.0, 0.0, 0.0, 1.0, ha, hb, _bresenham(cx, 0, cx, rows - 1)


def _make_hole(cx, cy, low_o2, delay_s, cols, rows, ss):
    n = cols * rows
    if low_o2:
        ign = random.uniform(0.18, 0.28)
        spd = random.uniform(11.0, 14.5) * ss
        wi, wf, ws = 1.60 * ss, 1.30 * ss, 1.05 * ss
    else:
        ign = random.uniform(0.14, 0.22)
        spd = random.uniform(15.0, 19.5) * ss
        wi, wf, ws = 1.45 * ss, 1.35 * ss, 0.95 * ss
    harms = (
        (2, random.uniform(0.12, 0.18), random.uniform(0.0, 6.283)),
        (3, random.uniform(0.08, 0.14), random.uniform(0.0, 6.283)),
        (5, random.uniform(0.05, 0.10), random.uniform(0.0, 6.283)),
        (7, random.uniform(0.03, 0.07), random.uniform(0.0, 6.283)),
    )
    mj = 1.0 + sum(a for _, a, _ in harms)
    # Precompute 128-entry angular jag LUT using _COS256 (0 trig calls per pixel)
    cos_l = _COS256
    rad256 = 256.0 / 6.283185307179586
    p0 = int((-math.pi * 2.0 + harms[0][2]) * rad256 + 0.5) & 255
    p1 = int((-math.pi * 3.0 + harms[1][2]) * rad256 + 0.5) & 255
    p2 = int((-math.pi * 5.0 + harms[2][2]) * rad256 + 0.5) & 255
    p3 = int((-math.pi * 7.0 + harms[3][2]) * rad256 + 0.5) & 255
    a0, a1, a2, a3 = harms[0][1], harms[1][1], harms[2][1], harms[3][1]
    jag_l = array("f", [0.0] * 128)
    for k in range(128):
        jag_l[k] = (
            1.0
            + a0 * cos_l[(p0 + (k << 2)) & 255]
            + a1 * cos_l[(p1 + k * 6) & 255]
            + a2 * cos_l[(p2 + k * 10) & 255]
            + a3 * cos_l[(p3 + k * 14) & 255]
        )
    dists = array("f", [0.0] * n)
    jags = array("f", [0.0] * n)
    aidx = bytearray(n)
    sqrt = math.sqrt
    atan2 = math.atan2
    pi = math.pi
    ang_k = 128.0 / 6.283185307179586
    md = 0.0
    p = 0
    for y in range(rows):
        dy = y - cy
        dy2 = dy * dy
        for x in range(cols):
            dx = x - cx
            dist = sqrt(dx * dx + dy2)
            ai = int((atan2(dy, dx) + pi) * ang_k) & 127
            dists[p] = dist
            jags[p] = jag_l[ai]
            aidx[p] = ai
            if dist > md:
                md = dist
            p += 1
    return [
        float(cx), float(cy), low_o2, float(delay_s), 0.0, False,
        ign, spd, wi, wf, ws, harms, mj, dists, jags, aidx,
        md + 4.2 * ss, 0.0, [],
    ]


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    n = ctx.n
    n3 = n * 3
    fb = ctx.fb
    ctx.out.hue_guard = True

    xs = (cols - 1) / 10.0
    ys = (rows - 1) / 15.0
    ss = 0.5 * (xs + ys)
    dbl = ss >= 1.45
    lead_spd = max(1, int(round(1.0 * ss)))
    chaser_spd = max(1, int(round(1.0 * ss)))
    stagger = 2 if dbl else 3
    shoulder_span = 2 if dbl else 1

    base = bytearray(n3)
    bg = bytearray(n3)
    px_x = bytes(p % cols for p in range(n))
    px_y = bytes(p // cols for p in range(n))
    last_ms = [ctx.now_ms()]

    def _speed():
        sp = float(ctx.param("speed", 1.0))
        return 0.1 if sp < 0.1 else (3.0 if sp > 3.0 else sp)

    async def _step(hdr=None):
        ctx.out.hdr = hdr if hdr else None
        await ctx.present()
        now = ctx.now_ms()
        dt = now - last_ms[0]
        last_ms[0] = now
        if dt <= 0:
            dt = FRAME_MS
        elif dt > 80:
            dt = 80
        return (dt / 1000.0) * _speed()

    def _pick_pal(exclude):
        opt = ctx.param("palette", "auto")
        if opt in _PAL_MAP:
            return _PAL_MAP[opt]
        cands = [i for i in range(_NUM_PALS) if i not in exclude]
        return cands[random.randint(0, len(cands) - 1)] if cands else 0

    def _pick_path(p_idx):
        opt = ctx.param("path", "auto")
        if opt == "sharp":
            return _PATHS[random.randint(0, 1)], p_idx
        if opt == "curves":
            return _PATHS[random.randint(2, 3)], p_idx
        if opt in _PATHS:
            return opt, p_idx
        return _PATHS[p_idx % len(_PATHS)], p_idx + 1

    def _pick_trans(t_idx):
        opt = ctx.param("transition", "auto")
        if opt == "fiery":
            return ("fiery_pull", "fiery_burn", "double_slash")[random.randint(0, 2)], t_idx
        if opt in _TRANSITIONS:
            return opt, t_idx
        return _TRANSITIONS[t_idx % len(_TRANSITIONS)], t_idx + 1

    def _seed_buf(dst, exclude, locked_pal=None):
        pi = locked_pal if locked_pal is not None else _pick_pal(exclude)
        st = _PATHS[random.randint(0, len(_PATHS) - 1)]
        fo = random.random() < 0.5
        cs = _CHASERS[random.randint(0, 3)]
        la = _pal_lut(pi)
        lb = _pal_lut(_pick_pal((pi,)), False) if cs == "split_palette" else _pal_lut(pi, True)
        lp = _gen_paths(st, cols, rows, xs, ys, ss, lead_spd)
        _build_tracks(lp, la, lb, fo, cs, cols, rows, n, lead_spd, chaser_spd, stagger, px_x, px_y, dst)
        return pi

    async def _slash_anim(slash_pts, frames, scar_pts=None):
        smask = bytearray(n)
        for sx, sy in slash_pts:
            smask[sy * cols + sx] = 1
        tpts = len(slash_pts)
        spk_n = max(4, int(round(4 * ss)))
        halos = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)) if dbl else ((-1, 0), (1, 0), (0, -1), (0, 1))
        hcols = ((255, 160, 20), (255, 80, 0), (255, 210, 50))
        dur = (frames + 2) * 0.025
        el = 0.0
        while el < dur:
            prog = min(1.0, (el + 0.025) / (frames * 0.025))
            clen = int(prog * tpts)
            fb[:] = base
            hdr = []
            if scar_pts is not None:
                for scx, scy in scar_pts:
                    sp = scy * cols + scx
                    sbo = sp * 3
                    fb[sbo], fb[sbo + 1], fb[sbo + 2] = 255, 195, 65
                    hdr.append((sp, 185, 130, 35))
            for i in range(clen):
                sx, sy = slash_pts[i]
                pc = sy * cols + sx
                bo = pc * 3
                fb[bo] = fb[bo + 1] = fb[bo + 2] = 255
                hdr.append((pc, 240, 240, 240))
                for dx, dy in halos:
                    nxp, nyp = sx + dx, sy + dy
                    if 0 <= nxp < cols and 0 <= nyp < rows:
                        p = nyp * cols + nxp
                        if not smask[p]:
                            hr, hg, hb = hcols[random.randint(0, 2)]
                            nbo = p * 3
                            fb[nbo] = (fb[nbo] * 77 + hr * 179) >> 8
                            fb[nbo + 1] = (fb[nbo + 1] * 77 + hg * 179) >> 8
                            fb[nbo + 2] = (fb[nbo + 2] * 77 + hb * 179) >> 8
                            hdr.append((p, 160, 95, 20))
            if clen > 0:
                for _ in range(spk_n):
                    si = random.randint(0, clen - 1)
                    spx = slash_pts[si][0] + random.randint(-1, 1)
                    spy = slash_pts[si][1] + random.randint(-1, 1)
                    if 0 <= spx < cols and 0 <= spy < rows:
                        sp = spy * cols + spx
                        sbo = sp * 3
                        fb[sbo], fb[sbo + 1], fb[sbo + 2] = 255, 230, 140
                        hdr.append((sp, 240, 210, 110))
            el += await _step(hdr)

    async def _run_crossfade():
        dur = 0.45
        el = 0.0
        while el < dur:
            el += await _step()
            rt = min(1.0, el / dur)
            et = rt * rt * (3.0 - 2.0 * rt)
            _crossfade_step(base, bg, fb, n3, int(et * 256.0 + 0.5))

    async def _run_fiery_pull():
        _, _, nx, ny, tx, ty, ha, hb, spts = _pick_slash(cols, rows, xs, ys, ss)
        await _slash_anim(spts, 5)
        dur = 0.40
        el = 0.0
        while el < dur:
            f = (el / dur) * 16.0
            s = 1.1 * ss * ((f + 1.0) ** 1.35)
            sax = int(round(s * nx + 0.25 * s * tx))
            say = int(round(s * ny + 0.25 * s * ty))
            fb[:] = bg
            hdr = []
            rem = 0
            he = f < 9.0
            if he:
                ef = f / 9.0
                er = int(255 - 65 * ef)
                eg = int(135 - 100 * ef)
                eb = int(15 * (1.0 - ef))
                eh = int(200 * (1.0 - ef))
            for half, sx_, sy_ in ((ha, sax, say), (hb, -sax, -say)):
                for ox, oy, sbo, sm in half:
                    rx_, ry_ = ox + sx_, oy + sy_
                    if 0 <= rx_ < cols and 0 <= ry_ < rows:
                        rem += 1
                        dp = ry_ * cols + rx_
                        dbo = dp * 3
                        if he and sm:
                            fb[dbo], fb[dbo + 1], fb[dbo + 2] = er, eg, eb
                            if eh > 30:
                                hdr.append((dp, (er * eh) >> 8, (eg * eh) >> 8, (eb * eh) >> 8))
                        else:
                            fb[dbo] = base[sbo]
                            fb[dbo + 1] = base[sbo + 1]
                            fb[dbo + 2] = base[sbo + 2]
            el += await _step(hdr)
            if rem == 0:
                break

    async def _run_fiery_burn():
        x1s, y1s, nx, ny, _, _, _, _, spts = _pick_slash(cols, rows, xs, ys, ss)
        await _slash_anim(spts, 5)
        inv_s = 1.0 / ss
        dq = array("i", [0] * n)
        mdq = 0
        p = 0
        for y in range(rows):
            for x in range(cols):
                wob = ((x * 37 + y * 73) & 31) * 4 - 64
                v = int(round(abs((x - x1s) * nx + (y - y1s) * ny) * inv_s * 256.0)) + wob
                if v < 0:
                    v = 0
                dq[p] = v
                if v > mdq:
                    mdq = v
                p += 1
        spks = max(3, int(round(4 * ss)))
        dur = 0.50
        el = 0.0
        while el < dur:
            rad = int((el / (dur * 0.80)) * (mdq + 1180))
            hdr = []
            alive = _burn_step(base, bg, fb, dq, n, rad, hdr)
            for _ in range(spks):
                sp = random.randint(0, n - 1)
                if -80 < rad - dq[sp] < 760:
                    sbo = sp * 3
                    fb[sbo], fb[sbo + 1], fb[sbo + 2] = 255, 245, 160
                    hdr.append((sp, 235, 220, 120))
            el += await _step(hdr)
            if alive == 0:
                break

    async def _run_double_slash():
        if random.random() < 0.5:
            s1 = _pick_slash(cols, rows, xs, ys, ss, "diag_up")
            s2 = _pick_slash(cols, rows, xs, ys, ss, "diag_down")
        else:
            s1 = _pick_slash(cols, rows, xs, ys, ss, "vertical")
            s2 = _pick_slash(cols, rows, xs, ys, ss, "horizontal")
        await _slash_anim(s1[8], 4)
        await _slash_anim(s2[8], 4, s1[8])
        x1a, y1a, nxa, nya = s1[0], s1[1], s1[2], s1[3]
        x1b, y1b, nxb, nyb = s2[0], s2[1], s2[2], s2[3]
        ndirs = []
        for vx, vy in ((nxa + nxb, nya + nyb), (nxa - nxb, nya - nyb), (-nxa + nxb, -nya + nyb), (-nxa - nxb, -nya - nyb)):
            m = math.sqrt(vx * vx + vy * vy)
            ndirs.append((1.0, 0.0) if m < 1e-4 else (vx / m, vy / m))
        qmap = bytearray(n)
        nboth = bytearray(n)
        cw = 1.35 * ss
        p = 0
        for y in range(rows):
            for x in range(cols):
                da = (x - x1a) * nxa + (y - y1a) * nya
                db = (x - x1b) * nxb + (y - y1b) * nyb
                qmap[p] = (0 if da >= 0.0 else 2) + (0 if db >= 0.0 else 1)
                if abs(da) < cw and abs(db) < cw:
                    nboth[p] = 1
                p += 1
        quads = ([], [], [], [])
        for y in range(rows):
            ro = y * cols
            for x in range(cols):
                pi = ro + x
                q = qmap[pi]
                ie = 0
                if (x > 0 and qmap[pi - 1] != q) or (x + 1 < cols and qmap[pi + 1] != q) or (y > 0 and qmap[pi - cols] != q) or (y + 1 < rows and qmap[pi + cols] != q):
                    ie = 2 if nboth[pi] else 1
                quads[q].append((x, y, pi * 3, ie))
        dur = 0.40
        el = 0.0
        while el < dur:
            f = (el / dur) * 16.0
            s = 1.05 * ss * ((f + 1.0) ** 1.32)
            fb[:] = bg
            hdr = []
            tf = f / 13.0
            if tf < 0.35:
                u = tf / 0.35
                er, eg, eb = 255, int(248 - 73 * u), int(200 - 160 * u)
                eh = int(225 - 55 * u)
            elif tf < 1.0:
                u = (tf - 0.35) / 0.65
                er, eg, eb = int(255 - 50 * u), int(175 - 130 * u), int(40 - 28 * u)
                eh = int(170 * (1.0 - u))
            else:
                er, eg, eb, eh = 180, 35, 10, 0
            rem = 0
            for qi in range(4):
                dxq = int(round(s * ndirs[qi][0]))
                dyq = int(round(s * ndirs[qi][1]))
                for ox, oy, sbo, ie in quads[qi]:
                    rx_, ry_ = ox + dxq, oy + dyq
                    if 0 <= rx_ < cols and 0 <= ry_ < rows:
                        rem += 1
                        dp = ry_ * cols + rx_
                        dbo = dp * 3
                        if ie and eh > 25:
                            if ie == 2 and f < 7.0:
                                fb[dbo], fb[dbo + 1], fb[dbo + 2] = 255, 250, 215
                                hdr.append((dp, 235, 225, 185))
                            else:
                                fb[dbo], fb[dbo + 1], fb[dbo + 2] = er, eg, eb
                                hdr.append((dp, (er * eh) >> 8, (eg * eh) >> 8, (eb * eh) >> 8))
                        else:
                            fb[dbo] = base[sbo]
                            fb[dbo + 1] = base[sbo + 1]
                            fb[dbo + 2] = base[sbo + 2]
            el += await _step(hdr)
            if rem == 0:
                break

    async def _run_burning_paper():
        holes = []
        pending = []
        if random.random() < 0.55:
            if random.random() < 0.35:
                holes.append(_make_hole(cols * 0.24, rows * 0.26, True, 0.0, cols, rows, ss))
                pending.append([cols * 0.76, rows * 0.30, True, random.uniform(0.08, 0.16)])
                pending.append([cols * 0.50, rows * 0.76, False, random.uniform(0.14, 0.24)])
            else:
                if random.random() < 0.5:
                    c1 = (random.uniform(cols * 0.18, cols * 0.38), random.uniform(rows * 0.20, rows * 0.40))
                    c2 = (random.uniform(cols * 0.62, cols * 0.82), random.uniform(rows * 0.60, rows * 0.80))
                else:
                    c1 = (random.uniform(cols * 0.18, cols * 0.38), random.uniform(rows * 0.60, rows * 0.80))
                    c2 = (random.uniform(cols * 0.62, cols * 0.82), random.uniform(rows * 0.20, rows * 0.40))
                holes.append(_make_hole(c1[0], c1[1], random.random() < 0.65, 0.0, cols, rows, ss))
                pending.append([c2[0], c2[1], random.random() < 0.5, random.uniform(0.10, 0.22)])
        else:
            holes.append(_make_hole(random.uniform(cols * 0.25, cols * 0.75), random.uniform(rows * 0.25, rows * 0.75), random.random() < 0.4, 0.0, cols, rows, ss))

        vmask = bytearray(n)
        exp = math.exp
        s5_lut = _S5_128
        c5_lut = _C5_128
        el = 0.0
        dt = 0.025
        while el < 1.5:
            ahd = []
            all_fin = not pending
            if pending:
                w_p = 0
                spawned = False
                for pd in pending:
                    pd[3] -= dt
                    if pd[3] <= 0.0 and not spawned:
                        holes.append(_make_hole(pd[0], pd[1], pd[2], 0.0, cols, rows, ss))
                        spawned = True
                    else:
                        pending[w_p] = pd
                        w_p += 1
                if w_p < len(pending):
                    del pending[w_p:]
            for h in holes:
                if h[3] > 0.0:
                    h[3] -= dt
                    all_fin = False
                    continue
                h[4] += dt
                age, idur = h[4], h[6]
                ign = age < idur
                if ign:
                    fr = age / idur
                    h[17] = (0.25 + 0.55 * fr) * ss
                    ds = (0.45 + 0.35 * fr) * ss
                    i2s = -0.5 / (ds * ds)
                    isc = 0.35 + 0.65 * fr
                    mr, ct, st_ = ds * 2.5, 1.0, 0.0
                    all_fin = False
                else:
                    h[17] = 0.80 * ss + (age - idur) * h[7]
                    if h[17] > h[16]:
                        h[5] = True
                    else:
                        all_fin = False
                    t5 = 5.5 * age
                    ct, st_ = math.cos(t5), math.sin(t5)
                    i2s = isc = 0.0
                    mr = h[17] * h[12] + h[9] + h[10] + 0.4
                    spks = h[18]
                    if not h[5] and len(spks) < 5 and random.random() < 0.35:
                        ang = random.uniform(0.0, 6.283)
                        jg = 1.0
                        for fq, amp, ph in h[11]:
                            jg += amp * math.cos(fq * ang + ph)
                        re = h[17] * jg
                        spx = h[0] + math.cos(ang) * re
                        spy = h[1] + math.sin(ang) * re
                        if 0.0 <= spx < cols and 0.0 <= spy < rows:
                            spks.append([spx, spy, math.cos(ang) * random.uniform(2.5, 6.0), math.sin(ang) * random.uniform(2.5, 6.0) + random.uniform(1.5, 4.0), 255.0])
                if h[18]:
                    asp = []
                    for sp in h[18]:
                        sp[0] += sp[2] * dt
                        sp[1] += sp[3] * dt
                        sp[4] -= 420.0 * dt
                        if 0.0 <= sp[0] < cols and 0.0 <= sp[1] < rows and sp[4] > 35.0:
                            asp.append(sp)
                    h[18] = asp
                ahd.append((h[13], h[14], h[15], h[17], h[8], h[9], h[2], ign, i2s, isc, ct, st_, mr, 1.0 / h[8], 1.0 / h[9], 1.0 / h[10], h[9] + h[10]))

            unb = 0
            hdr = []
            rim = []
            rband = 0.48 * ss
            p = 0
            bo = 0
            while p < n:
                if vmask[p]:
                    fb[bo], fb[bo + 1], fb[bo + 2] = bg[bo], bg[bo + 1], bg[bo + 2]
                    p += 1
                    bo += 3
                    continue
                is_v = False
                bh = 0.0
                fr = fg = fb_ = 0
                sw = 0.0
                eb = 0.0
                on_r = False
                r_lo = False
                for dists, jags, aidx, rad, wi, wf, lo2, ign, i2s, isc, ct, st_, mr, iin, ifl, isc_, wo in ahd:
                    dist = dists[p]
                    if dist > mr:
                        continue
                    if ign:
                        en = exp(dist * dist * i2s)
                        if en < 0.08:
                            continue
                        ef = min(1.0, en * isc)
                        if ef > bh:
                            bh = ef
                            fr, fg, fb_ = (255, int(115 * ef), int(25 * ef)) if lo2 else (255, int(235 * ef), int(150 * ef))
                    else:
                        ai = aidx[p]
                        re = rad * jags[p] + 0.18 * ss * (s5_lut[ai] * ct - c5_lut[ai] * st_)
                        dl = dist - re
                        if dl < -wi:
                            is_v = True
                            if dl < -wi - 0.25 * ss:
                                vmask[p] = 1
                            break
                        elif dl < 0.0:
                            t = max(0.0, min(1.0, (dl + wi) * iin))
                            if -dl <= rband:
                                on_r, r_lo = True, lo2
                            ht = 0.35 + 0.65 * t
                            if ht > bh:
                                bh, eb = ht, t
                                if lo2:
                                    fr, fg, fb_ = 215 + int(40 * t), int(12 + 78 * t * t), int(10 * t * t)
                                else:
                                    fr, fg, fb_ = 235 + int(20 * t), int(35 + 150 * t), int(10 + 75 * t * t)
                        elif dl <= wf:
                            t = min(1.0, dl * ifl)
                            if dl <= rband:
                                on_r, r_lo = True, lo2
                            ht = 1.0 - 0.55 * t
                            if ht > bh:
                                bh, eb = ht, 0.0
                                if lo2:
                                    fr, fg, fb_ = 255 - int(45 * t), int(110 * (1.0 - t) + 15), int(20 * (1.0 - t))
                                else:
                                    fr, fg, fb_ = 255, int(225 - 150 * t), int(130 * (1.0 - t) * (1.0 - t))
                        elif dl <= wo:
                            t = (dl - wf) * isc_
                            w = (1.0 - t) * (1.0 - t)
                            if w > sw:
                                sw = w
                if is_v:
                    fb[bo], fb[bo + 1], fb[bo + 2] = bg[bo], bg[bo + 1], bg[bo + 2]
                elif bh > 0.0:
                    unb += 1
                    if on_r:
                        rim.append((p, r_lo))
                    if 0.0 < eb < 0.72:
                        k = int((eb / 0.72) * 256.0)
                        ik = 256 - k
                        fb[bo] = (fr * k + bg[bo] * ik + 128) >> 8
                        fb[bo + 1] = (fg * k + bg[bo + 1] * ik + 128) >> 8
                        fb[bo + 2] = (fb_ * k + bg[bo + 2] * ik + 128) >> 8
                    else:
                        fb[bo], fb[bo + 1], fb[bo + 2] = fr, fg, fb_
                elif sw > 0.02:
                    unb += 1
                    sq = int(sw * 150.0)
                    isq = 256 - sq
                    fb[bo] = (base[bo] * isq + 185 * sq + 128) >> 8
                    fb[bo + 1] = (base[bo + 1] * isq + 42 * sq + 128) >> 8
                    fb[bo + 2] = (base[bo + 2] * isq + 6 * sq + 128) >> 8
                else:
                    unb += 1
                    fb[bo], fb[bo + 1], fb[bo + 2] = base[bo], base[bo + 1], base[bo + 2]
                p += 1
                bo += 3

            nr = len(rim)
            if nr > 0:
                ec = min(max(4, int(round(9 * ss))), max(2, nr // 6))
                for _ in range(ec):
                    ep, elo = rim[random.randint(0, nr - 1)]
                    ebo = ep * 3
                    if elo:
                        fb[ebo], fb[ebo + 1], fb[ebo + 2] = 255, 195, 55
                        hdr.append((ep, 220, 145, 25))
                    else:
                        fb[ebo], fb[ebo + 1], fb[ebo + 2] = 255, 235, 115
                        hdr.append((ep, 235, 200, 75))
            for h in holes:
                for sp in h[18]:
                    sx_, sy_ = int(sp[0]), int(sp[1])
                    if 0 <= sx_ < cols and 0 <= sy_ < rows:
                        sp_p = sy_ * cols + sx_
                        sbo = sp_p * 3
                        fb[sbo], fb[sbo + 1], fb[sbo + 2] = 255, 220, 110
                        hdr.append((sp_p, 225, 185, 80))

            dt = await _step(hdr)
            el += dt
            if unb == 0 or all_fin:
                break

    async def _run_retract_unzip(tracks):
        fb[:] = base
        ml = 0
        for t in tracks:
            if t[9] > ml:
                ml = t[9]
        inw = random.random() < 0.5
        stg = 1 if dbl else 2
        spd = max(1, int(round(1.35 * ss)))
        zips = [[t[0], len(t[0]), -1, (ml - t[9]) * stg if inw else t[9] * stg, False] for t in tracks]
        tf = 0.0
        while True:
            hdr = []
            done = True
            tick = int(tf)
            for z in zips:
                if not z[4]:
                    done = False
                    if tick >= z[3]:
                        offs, tl = z[0], z[1]
                        h = (tick - z[3]) * spd
                        prev_h = z[2]
                        z[2] = h
                        if h >= tl + shoulder_span:
                            z[4] = True
                        lim = tl - 1 if h >= tl else h
                        si = max(0, prev_h - shoulder_span - 1)
                        for idx in range(si, lim + 1):
                            bo = offs[tl - 1 - idx]
                            p = bo // 3
                            if idx == h or (dbl and idx == h - 1):
                                fb[bo], fb[bo + 1], fb[bo + 2] = 255, 245, 210
                                hdr.append((p, 225, 210, 175))
                            elif idx >= h - shoulder_span:
                                fb[bo] = (bg[bo] + 255) >> 1
                                fb[bo + 1] = (bg[bo + 1] + 215) >> 1
                                fb[bo + 2] = (bg[bo + 2] + 130) >> 1
                            else:
                                fb[bo], fb[bo + 1], fb[bo + 2] = bg[bo], bg[bo + 1], bg[bo + 2]
            dt = await _step(hdr)
            tf += dt / 0.025
            if done:
                break

    async def _run_shatter_drop():
        gx = 4 if dbl else 3
        gy = 5 if dbl else 4
        cw, ch = cols / float(gx), rows / float(gy)
        ctrs = []
        for ty in range(gy):
            for tx in range(gx):
                ctrs.append((
                    (tx + 0.5) * cw + random.uniform(-0.22, 0.22) * cw,
                    (ty + 0.5) * ch + random.uniform(-0.22, 0.22) * ch,
                    ty * 1.3 + random.uniform(0.0, 2.2),
                    random.uniform(-0.20, 0.20) * ss,
                    random.uniform(0.32, 0.48) * ss,
                ))
        nt = len(ctrs)
        cx_l = [c[0] for c in ctrs]
        cy_l = [c[1] for c in ctrs]
        # Nearest Voronoi center is guaranteed within the 3x3 cell neighborhood (jitter <= 0.22 cell)
        nbrs = []
        for ty in range(gy):
            y0 = 0 if ty == 0 else ty - 1
            y1 = gy - 1 if ty == gy - 1 else ty + 1
            for tx in range(gx):
                x0 = 0 if tx == 0 else tx - 1
                x1 = gx - 1 if tx == gx - 1 else tx + 1
                nbrs.append(tuple(ny * gx + nx for ny in range(y0, y1 + 1) for nx in range(x0, x1 + 1)))
        inv_cw = 1.0 / cw
        inv_ch = 1.0 / ch
        col_tx = tuple(min(gx - 1, int(x * inv_cw)) for x in range(cols))
        tmap = bytearray(n)
        for y in range(rows):
            ro = y * cols
            ty = min(gy - 1, int(y * inv_ch)) * gx
            for x in range(cols):
                bi = 0
                bd = 1e9
                for i in nbrs[ty + col_tx[x]]:
                    dx = x - cx_l[i]
                    dy = y - cy_l[i]
                    d = dx * dx + dy * dy
                    if d < bd:
                        bd = d
                        bi = i
                tmap[ro + x] = bi
        tiles = [[] for _ in range(nt)]
        cracks = []
        for y in range(rows):
            ro = y * cols
            for x in range(cols):
                pi = ro + x
                tid = tmap[pi]
                ic = 1 if ((x + 1 < cols and tmap[pi + 1] != tid) or (y + 1 < rows and tmap[pi + cols] != tid)) else 0
                tiles[tid].append((x, y, pi * 3, ic))
                if ic:
                    cracks.append(pi)
        for f in range(3):
            fb[:] = base
            hdr = []
            for pi in cracks:
                bo = pi * 3
                fb[bo] = (base[bo] + 255) >> 1
                fb[bo + 1] = (base[bo + 1] + 240) >> 1
                fb[bo + 2] = (base[bo + 2] + 205) >> 1
                hdr.append((pi, 130, 120, 95))
            await _step(hdr)
        dur = 0.55
        el = 0.0
        while el < dur:
            f = (el / dur) * 22.0
            fb[:] = bg
            rem = 0
            for i in range(nt):
                _, _, dl, vx, gr = ctrs[i]
                tf = f - dl
                if tf <= 0.0:
                    dxt = dyt = 0
                else:
                    dxt = int(round(vx * tf))
                    dyt = -int(round(gr * tf * tf))
                for ox, oy, sbo, _ in tiles[i]:
                    rx_, ry_ = ox + dxt, oy + dyt
                    if 0 <= rx_ < cols and 0 <= ry_ < rows:
                        rem += 1
                        dbo = (ry_ * cols + rx_) * 3
                        fb[dbo] = base[sbo]
                        fb[dbo + 1] = base[sbo + 1]
                        fb[dbo + 2] = base[sbo + 2]
            el += await _step()
            if rem == 0:
                break

    async def _run_ember_dissolve():
        wm = random.randint(0, 3)
        thr = array("H", [0] * n)
        cx, cy = (cols - 1) * 0.5, (rows - 1) * 0.5
        mr = math.sqrt(cx * cx + cy * cy) + 0.01
        ic = 1.0 / max(1, cols - 1)
        ir = 1.0 / max(1, rows - 1)
        p = 0
        for y in range(rows):
            for x in range(cols):
                if wm == 0:
                    u = (x * ic + y * ir) * 0.5
                elif wm == 1:
                    u = y * ir
                elif wm == 2:
                    u = x * ic
                else:
                    u = math.sqrt((x - cx) * (x - cx) + (y - cy) * (y - cy)) / mr
                thr[p] = int((u * 0.62 + random.random() * 0.38) * 1000.0)
                p += 1
        if random.random() < 0.5:
            for i in range(n):
                thr[i] = 1000 - thr[i]
        dur = 0.55
        el = 0.0
        while el < dur:
            el += await _step(None) if el == 0.0 else 0.0
            front = int((el / (dur * 0.90)) * 1160.0)
            hdr = []
            _dissolve_step(base, bg, fb, thr, n, front, hdr)
            el += await _step(hdr)

    async def _run_melt_drip():
        rspd = [random.uniform(0.75, 1.45) for _ in range(cols)]
        rdel = [random.uniform(0.0, 4.5) for _ in range(cols)]
        cspd = [(rspd[max(0, x - 1)] + 2.0 * rspd[x] + rspd[min(cols - 1, x + 1)]) * 0.25 for x in range(cols)]
        cdel = [(rdel[max(0, x - 1)] + 2.0 * rdel[x] + rdel[min(cols - 1, x + 1)]) * 0.25 for x in range(cols)]
        dur = 0.55
        el = 0.0
        while el < dur:
            f = (el / dur) * 22.0
            fb[:] = bg
            hdr = []
            rem = 0
            for x in range(cols):
                tm = f - cdel[x]
                drop = 0 if tm <= 0.0 else int(round(0.14 * rows * cspd[x] * (tm ** 1.38) / 9.9))
                if drop >= rows:
                    continue
                lipy = rows - 1 - drop
                for oy in range(drop, rows):
                    ry_ = oy - drop
                    rem += 1
                    sbo = (oy * cols + x) * 3
                    dp = ry_ * cols + x
                    dbo = dp * 3
                    if drop > 0 and ry_ >= lipy - 1:
                        fb[dbo] = min(255, (base[sbo] * 170 + 21930) >> 8)
                        fb[dbo + 1] = min(255, (base[sbo + 1] * 170 + 19780) >> 8)
                        fb[dbo + 2] = min(255, (base[sbo + 2] * 170 + 15910) >> 8)
                        if ry_ == lipy:
                            hdr.append((dp, 165, 145, 115))
                    else:
                        fb[dbo] = base[sbo]
                        fb[dbo + 1] = base[sbo + 1]
                        fb[dbo + 2] = base[sbo + 2]
            el += await _step(hdr)
            if rem == 0:
                break

    # Pre-seed canvas immediately (zero-black startup)
    pal_opt = ctx.param("palette", "auto")
    vis_pal = _seed_buf(fb, (), _PAL_MAP.get(pal_opt))
    p_idx = random.randint(0, len(_PATHS) - 1)
    c_idx = random.randint(0, len(_CHASERS) - 1)
    t_idx = random.randint(0, len(_TRANSITIONS) - 1)
    pal_idx = (vis_pal + 1) % _NUM_PALS
    await _step()

    while True:
        pal_opt = ctx.param("palette", "auto")
        if pal_opt in _PAL_MAP:
            pi = _PAL_MAP[pal_opt]
            locked = pi
        else:
            locked = None
            pi = pal_idx % _NUM_PALS
            pal_idx += 1
            if pi == vis_pal:
                pi = pal_idx % _NUM_PALS
                pal_idx += 1

        p_style, p_idx = _pick_path(p_idx)
        c_style = _CHASERS[c_idx % len(_CHASERS)]
        c_idx += 1
        t_mode, t_idx = _pick_trans(t_idx)
        flow_out = random.random() < 0.5
        hold_wave = random.random() < 0.5

        lut_a = _pal_lut(pi)
        alt_pi = _pick_pal((pi,)) if (c_style == "split_palette" and locked is None) else pi
        lut_b = _pal_lut(alt_pi, alt_pi == pi)

        lead_paths = _gen_paths(p_style, cols, rows, xs, ys, ss, lead_spd)
        tracks, groups = _build_tracks(
            lead_paths, lut_a, lut_b, flow_out, c_style, cols, rows, n, lead_spd, chaser_spd, stagger, px_x, px_y
        )

        # 1. Live Overdraw: Lead Line(s) & Parallel Chasers with HDR white-hot tips
        t_state = [[-1, False] for _ in tracks]
        tf = 0.0
        while True:
            hdr = []
            done = True
            tick = int(tf)
            for ti, tr in enumerate(tracks):
                st = t_state[ti]
                if not st[1]:
                    done = False
                    if tick >= tr[7]:
                        offs = tr[0]
                        tl = len(offs)
                        h = (tick - tr[7]) * tr[8]
                        prev_h = st[0]
                        st[0] = h
                        if h >= tl + shoulder_span:
                            st[1] = True
                        lim = tl - 1 if h >= tl else h
                        si = max(0, prev_h - shoulder_span - 1)
                        cr, cg, cb, sr, sg, sb = tr[1], tr[2], tr[3], tr[4], tr[5], tr[6]
                        for idx in range(si, lim + 1):
                            bo = offs[idx]
                            p = bo // 3
                            if idx == h or (dbl and idx == h - 1):
                                fb[bo] = fb[bo + 1] = fb[bo + 2] = 255
                                hdr.append((p, 225, 225, 225))
                            elif idx >= h - shoulder_span:
                                fb[bo], fb[bo + 1], fb[bo + 2] = sr, sg, sb
                                hdr.append((p, (sr * 135) >> 8, (sg * 135) >> 8, (sb * 135) >> 8))
                            else:
                                fb[bo], fb[bo + 1], fb[bo + 2] = cr, cg, cb
            dt = await _step(hdr)
            tf += dt / 0.025
            if done:
                _rasterize(tracks, fb)
                await _step()
                break

        # 2. Hold Phase: Steady admire OR Breathing Contour Wave
        # Pre-seed bg during the hold phase so it never stacks with transition setup on one frame
        bg_pal = None
        if hold_wave:
            wdir = 1.0 if flow_out else -1.0
            dur = 0.70
            el = 0.0
            while el < dur:
                el += await _step()
                if bg_pal is None and t_mode != "direct_overdraw":
                    bg_pal = _seed_buf(bg, (pi, alt_pi), locked)
                u = min(1.0, el / dur)
                ph = wdir * 0.75 * 0.5 * (1.0 - math.cos(u * math.pi))
                for offs, bt, is_alt, dq8 in groups:
                    cr, cg, cb = _lut_rgb(lut_b if is_alt else lut_a, _ping_pong(bt + ph), dq8)
                    for bo in offs:
                        fb[bo], fb[bo + 1], fb[bo + 2] = cr, cg, cb
        else:
            el = 0.0
            while el < 0.40:
                if bg_pal is None and t_mode != "direct_overdraw":
                    bg_pal = _seed_buf(bg, (pi, alt_pi), locked)
                el += await _step()

        base[:] = fb

        # 3. Zero-Black Reveal Transition
        if t_mode == "direct_overdraw":
            el = 0.0
            while el < 0.25:
                el += await _step()
            vis_pal = pi
        else:
            if bg_pal is None:
                bg_pal = _seed_buf(bg, (pi, alt_pi), locked)
            if t_mode == "crossfade":
                await _run_crossfade()
            elif t_mode == "fiery_pull":
                await _run_fiery_pull()
            elif t_mode == "fiery_burn":
                await _run_fiery_burn()
            elif t_mode == "double_slash":
                await _run_double_slash()
            elif t_mode == "burning_paper":
                await _run_burning_paper()
            elif t_mode == "retract_unzip":
                await _run_retract_unzip(tracks)
            elif t_mode == "shatter_drop":
                await _run_shatter_drop()
            elif t_mode == "ember_dissolve":
                await _run_ember_dissolve()
            elif t_mode == "melt_drip":
                await _run_melt_drip()
            else:
                await _run_fiery_pull()

            fb[:] = bg
            el = 0.0
            while el < 0.35:
                el += await _step()
            vis_pal = bg_pal


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
