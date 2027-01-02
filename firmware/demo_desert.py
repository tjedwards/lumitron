"""
Lumitron -- Side-Scrolling Parallax Desert Journey
demo_desert.py: Procedural Multi-Layer Pixel-Art Desert Scenes

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Tuned for the
21x32 panel; scales down to 21x31 and 11x16.

Visual Effect:
A slow ride across endless pixel-art desert. Everything is generated
algorithmically on the fly (no stored bitmaps):
  - Sky:         multi-band gradient, screen-fixed sun/moon with baked glow
                 (HDR-bright core where it isn't hidden by terrain or clouds).
  - Clouds:      puffy cumulus or thin dusk streaks.                  (slowest)
  - Far layer:   hazy mountain ridges / distant buttes.
  - Mid layer:   mesas, buttes, mittens, spires and hoodoos (cap rock on scree cones),
                 volcanic peaks, canyon walls; distant layers fade into haze.
  - Near layer:  sand floor or lit dunes with saguaro, prickly pear, barrel
                 cactus, agave, dry brush, palms, rocks.
  - Foreground:  big cacti, palms, boulders, glowing slickrock.        (fastest)
  - Overlays:    birds, blowing sand, twinkling stars.

Themes ("Canyon Noon", "Mesa Day", "Valley Glow", "Dune Sunset", "Butte Dusk", "Desert Night")
rotate every SCENE_DURATION_S seconds with a soft crossfade.

Engine (layers, caching, sub-pixel scrolling, LUT/HDR output, current limiter,
main loop) lives in lumitron_parallax.py -- upload it once alongside devices.py.

Dual Runtime Support:
  - Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
  - Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI terminal display.
"""

import math
import random

import lumitron_parallax as P
from lumitron_parallax import lerp, rint, chance, S

FIXED_THEME = None               # e.g. "Dune Sunset" to stay on one theme (or env LUMITRON_DESERT)
SPEED = 1.0                      # Scroll speed scale for every layer (0.5 = half speed, 2.0 = double)


# =============================================================================
# Object Builders (all coordinates in layer world columns / panel rows)
# =============================================================================
def _base_y(ly, ax, p):
    """Anchor row: explicit cy (reference rows, for ground-less layers) or the ground line."""
    if "cy" in p:
        return int(random.randint(p["cy"][0], p["cy"][1]) * P.SY)
    return ly.ground_h(ax)


def bld_cloud(cv, ax, ly, p):
    """Flat-bottomed puffy cumulus: overlapping bumps, lit tops, shaded base."""
    pal = ly.pal
    base = pal["cloud"]
    hi = pal["cloud_hi"]
    dk = pal["cloud_dk"]
    W = rint(p.get("w", (6, 12)), P.SX)
    cy = _base_y(ly, ax, p)
    n = max(2, W // 3)
    circ = []
    for i in range(n):
        t = (i + 0.5) / n
        cx = ax - W * 0.5 + t * W + random.uniform(-0.6, 0.6)
        mid = 1.0 - abs(t - 0.5) * 1.6
        r = (1.2 + random.uniform(0.2, 1.1) + mid * W * 0.12) * P.SY
        circ.append((cx, cy + r * 0.2, r))
    ll = 1 if ly.light_left else -1
    x0 = int(ax - W * 0.5 - 3)
    x1 = int(ax + W * 0.5 + 3)
    lit_x = x0 if ll > 0 else x1
    body = []
    for x in range(x0, x1 + 1):
        top = -1.0
        for cx, ccy, r in circ:
            dx = x - cx
            if -r < dx < r:
                tt = ccy + math.sqrt(r * r - dx * dx)
                if tt > top:
                    top = tt
        if top < cy:
            continue
        yt = int(top)
        near_lit = abs(x - lit_x) < (x1 - x0) * 0.3
        for y in range(cy, yt + 1):
            d = yt - y
            if y == cy:
                c = dk
            elif d == 0:
                c = hi
            elif d == 1 and (near_lit or (x + y) & 1):
                c = hi
            elif y == cy + 1 and (x + y) & 1:
                c = dk
            else:
                c = base
            cv.put(x, y, c)
            body.append(x)
    spread = p.get("spread", 0.0)               # base skirt length, as a fraction of the width
    sky = ly.bg                                 # plain sky gradient behind layer 0 (or None)
    if spread and body and sky is not None:
        bx0 = min(body)
        bx1 = max(body)
        n = int(W * spread + 1.5)
        for row, cc, nn in ((cy, dk, n), (cy + 1, base, n // 2)):
            if not 0 <= row < P.ROWS:
                continue
            o = row * 3
            sc = (sky[o], sky[o + 1], sky[o + 2])
            for d in range(1, nn + 1):          # fades gently into the sky
                f = d / (nn + 1.0)
                cl = lerp(cc, sc, f * f * 0.6 + f * 0.4)
                cv.put(bx0 - d, row, cl)
                cv.put(bx1 + d, row, cl)


def bld_streak(cv, ax, ly, p):
    """Thin horizontal dusk cloud streak with a few puffs on top."""
    pal = ly.pal
    c = pal["streak"]
    c2 = pal.get("streak_dk", c)
    L = rint(p.get("len", (5, 12)), P.SX)
    y = _base_y(ly, ax, p)
    x0 = ax - L // 2
    for i in range(L):
        edge = i == 0 or i == L - 1
        if edge and chance(0.5):
            continue
        cv.put(x0 + i, y, c2 if edge else c)
        if 2 <= i < L - 3 and chance(0.3):
            cv.put(x0 + i, y + 1, c2)
    if chance(0.5):                               # trailing wisp below
        L2 = max(2, L // 2)
        xo = x0 + random.randint(-2, L // 2)
        for i in range(L2):
            cv.put(xo + i, y - 1, c2)


def _peak(cv, ax, ly, p):
    """Volcanic / eroded cone with sunlit and shadowed flanks and gullies."""
    pal = ly.pal
    W = rint(p.get("w", (6, 12)), P.SX)
    H = rint(p.get("h", (6, 14)), P.SY)
    ll = 1 if ly.light_left else -1
    gy = ly.ground_h(ax)
    half = W * 0.5
    span = half + 3
    flat = H * random.uniform(0.82, 1.0) if chance(0.5) else H
    for x in range(int(ax - span), int(ax + span) + 1):
        if x <= ax - P.MAX_EXT:
            continue
        u = abs(x - ax) / span
        if u >= 1.0:
            continue
        h = H * (1.0 - u) ** 1.15 + random.uniform(-0.5, 0.5)
        h = int((h if h < flat else flat) + 0.5)
        side = (x - ax) * ll
        for k in range(-1, h):
            y = gy + k
            if k == h - 1:
                c = pal["mesa_hi"] if side < 0 else pal["mesa"]
            elif side < -0.5:
                c = pal["mesa_hi"] if (x * 2 + y) % 5 else pal["mesa"]
            elif side > 0.5:
                c = pal["mesa_dk"] if (x * 2 - y) % 5 else pal["mesa"]
            else:
                c = pal["mesa"]
            cv.put(x, y, c)


def bld_mesa(cv, ax, ly, p):
    """Monument-valley landform: sheer, fluted cap rock standing on a broad concave
    talus cone (scree pedestal), lit face warm, shadow face cool.

    styles: "mesa" (wide flat cap), "butte" (blocky cap), "mitten" (butte plus a
    detached thumb spire), "spire" (totem column), "spires" (cluster of columns),
    "hoodoos" (knobby low group), "peak" (volcanic cone).
    """
    pal = ly.pal
    style = random.choice(p.get("styles", ("mesa", "butte")))
    if style == "peak":
        _peak(cv, ax, ly, p)
        return
    W = rint(p.get("w", (6, 12)), P.SX)
    H = rint(p.get("h", (6, 14)), P.SY)
    ll = 1 if ly.light_left else -1
    gy = ly.ground_h(ax)
    tal_f = random.uniform(0.36, 0.48)
    cw = 0
    if style == "mesa":
        cw = W
        tal_f *= 0.8
    elif style == "butte":
        cw = max(3, int(W * 0.5 + 0.5))
    elif style == "mitten":
        cw = max(3, int(W * 0.45 + 0.5))
    elif style == "spire":
        cw = random.randint(1, 2)
        H += H // 4
        tal_f = random.uniform(0.3, 0.42)
    elif style == "hoodoos":
        H = max(3, H // 2)
        tal_f = 0.3
    th = max(1, int(H * tal_f + 0.5))           # pedestal height

    caps = {}                                   # x -> cap top (rows above base)
    cl = ax - cw // 2
    cr = cl + cw - 1
    for x in range(cl, cr + 1):
        h = H
        if cw >= 4 and (x == cl or x == cr) and chance(0.6):
            h -= random.randint(1, 2)           # weathered shoulders
        caps[x] = h
    if cw >= 5 and chance(0.45):                # notch / stepped top
        nx = random.randint(cl + 1, cr - 1)
        for x in range(nx, min(cr, nx + random.randint(0, 1)) + 1):
            caps[x] -= random.randint(1, 2)
    if style == "mitten":                       # thumb: thin spire beside the hand
        side = -1 if chance(0.5) else 1
        tx = cl - 2 if side < 0 else cr + 2
        caps[tx] = int(H * random.uniform(0.78, 0.95))
        if chance(0.4):
            caps[tx + side] = caps[tx] - random.randint(1, 3)
    elif style in ("spires", "hoodoos"):
        n = random.randint(2, 4)
        x = ax - n
        for _ in range(n):
            caps[x] = int(H * random.uniform(0.55, 1.0))
            if style == "spires" and chance(0.4):
                caps[x + 1] = caps[x] - random.randint(0, 2)
                x += 1
            x += random.randint(2, 3) if style == "spires" else random.randint(1, 2)
    xs = sorted(caps)
    c0 = xs[0]
    c1 = xs[-1]

    # Concave scree cone spreading out from the cap footprint
    sp = p.get("spread", (1.0, 1.35))           # scree run per unit of pedestal height
    spread = max(2, int(th * random.uniform(sp[0], sp[1]) + 0.5))
    tal = {}
    for x in range(c0 - spread, c1 + spread + 1):
        d = c0 - x if x < c0 else (x - c1 if x > c1 else 0)
        f = 1.0 - d / (spread + 1.0)
        tal[x] = int(th * f ** 1.6 + 0.5)

    hi = pal["mesa_hi"]
    base = pal["mesa"]
    dk = pal["mesa_dk"]
    st = pal.get("mesa_st", dk)
    top_c = pal.get("mesa_top", hi)
    t_c = pal.get("mesa_talus", base)
    t_hi = pal.get("mesa_talus_hi", lerp(t_c, hi, 0.45))
    t_dk = pal.get("mesa_talus_dk", lerp(t_c, dk, 0.6))

    # Cap blocks (runs of adjacent cap columns) -> lit fraction across each block
    lit_u = {}
    run = [xs[0]]
    for x in xs[1:] + [None]:
        if x is not None and x == run[-1] + 1:
            run.append(x)
            continue
        n = len(run)
        for i, rx in enumerate(run):
            u = i / (n - 1.0) if n > 1 else 0.3
            lit_u[rx] = u if ll > 0 else (1.0 - u if n > 1 else 0.3)
        if x is not None:
            run = [x]
    kinds = {}                                  # fluting: 0 = face, 1 = dithered, 2 = crevice
    for x in xs:
        r = random.random()
        kinds[x] = 0 if r < 0.55 else (1 if r < 0.82 else 2)

    lim = ax - P.MAX_EXT
    for x in tal:
        if x <= lim:
            continue
        tk = tal[x]
        side = (x - ax) * ll                    # < 0: sun side of the cone
        under = x in caps
        for k in range(-1, tk):
            y = gy + k
            dtop = tk - 1 - k
            if under and dtop == 0:
                c = st                          # shadow line where cliff meets scree
            elif dtop == 0:
                c = t_hi if side < 0 else t_c
            elif (x * 3 + k * 2) % 7 == 0:
                c = t_dk                        # gullies
            elif side < 0:
                c = t_hi if (k % 3 == 1 and (x + k) & 1) else t_c
            else:
                c = t_dk if (side > 1 or (x + k) & 1) else t_c
            cv.put(x, y, c)
        if not under:
            continue
        ct = caps[x]
        u = lit_u[x]
        kd = kinds[x]
        for k in range(tk, ct):
            y = gy + k
            if k == ct - 1:
                c = top_c if u < 0.7 else base
            elif u < 0.5:
                if kd == 0:
                    c = hi
                elif kd == 1:
                    c = hi if y % 3 else base
                else:
                    c = st if y % 4 else base
            elif u < 0.62:
                c = base
            else:
                c = dk if kd != 2 else st
            cv.put(x, y, c)


def bld_slick(cv, ax, ly, p):
    """Foreground slickrock: rounded sandstone swells with sun-glow rims, strata, alcoves."""
    pal = ly.pal
    base = pal["slick"]
    hi = pal["slick_hi"]
    dk = pal["slick_dk"]
    glow = pal.get("slick_glow", hi)
    deep = pal.get("slick_deep", dk)
    W = rint(p.get("w", (10, 18)), P.SX)
    H = rint(p.get("h", (4, 9)), P.SY)
    cy = _base_y(ly, ax, p)
    ll = 1 if ly.light_left else -1
    n = random.randint(3, 5)
    lobes = []
    for i in range(n):
        t = (i + 0.5) / n
        lobes.append((ax - W * 0.5 + t * W + random.uniform(-1.0, 1.0),
                      W / n * random.uniform(0.8, 1.3) + 1.0,
                      H * random.uniform(0.5, 1.0)))
    tops = {}
    for x in range(max(ax - P.MAX_EXT + 1, int(ax - W * 0.5 - 4)), int(ax + W * 0.5 + 5)):
        t = -1.0
        for cx, rx, ry in lobes:
            dx = (x - cx) / rx
            if dx * dx < 1.0:
                v = cy + ry * math.sqrt(1.0 - dx * dx)
                if v > t:
                    t = v
        if t >= cy:
            tops[x] = int(t)
    alc = []
    for _ in range(random.randint(0, 2)):
        alc.append((ax + random.uniform(-W / 3.0, W / 3.0), cy + H * random.uniform(0.15, 0.45),
                    random.uniform(1.2, 2.6), random.uniform(0.7, 1.4)))
    bp = random.randint(0, 2)
    for x in tops:
        yt = tops[x]
        lit = tops.get(x - ll, -99) <= yt       # surface faces the sun (or is flat-topped)
        for y in range(cy - 3, yt + 1):
            d = yt - y
            inside = False
            for ex, ey, rx, ry in alc:
                dx = (x - ex) / rx
                dy = (y - ey) / ry
                if dx * dx + dy * dy < 1.0:
                    inside = True
                    break
            if d == 0:
                c = glow if lit else hi if (x + y) & 1 else base
            elif inside and d > 1:
                c = deep
            elif d == 1 and lit:
                c = hi
            elif d == 2 and lit and (x + y) & 1:
                c = hi
            elif (y + bp) % 3 == 0 and (x + y) & 1:
                c = dk
            elif not lit and d < 3:
                c = dk
            else:
                c = base
            cv.put(x, y, c)


def bld_wall(cv, ax, ly, p):
    """Canyon wall / stacked tower: stepped ledges, lit shelf tops, strata, flat lit cap rock."""
    pal = ly.pal
    hi = pal["mesa_hi"]
    base = pal["mesa"]
    dk = pal["mesa_dk"]
    st = pal.get("mesa_st", dk)
    W = rint(p.get("w", (5, 9)), P.SX)
    gy = ly.ground_h(ax)
    ph1 = random.uniform(0, 6.283)
    ph2 = random.uniform(0, 6.283)
    ledge = random.randint(3, 5)
    ll = 1 if ly.light_left else -1
    H = rint(p.get("h", (11, 16)), P.SY)
    top_c = pal.get("mesa_top", hi)
    for y in range(gy - 1, min(P.ROWS, gy + H + 1)):
        k = y - gy
        step = k // ledge
        jl = int(1.5 * math.sin(step * 1.7 + ph1) + 1.5)
        jr = int(1.5 * math.sin(step * 2.3 + ph2) + 1.5)
        xl = ax - W // 2 - jl
        xr = ax + W // 2 + jr
        if k < 3:                               # rubble at the foot
            xl -= 3 - k
            xr += 3 - k
        if k == H:                              # cap rock: one row, slightly set back
            xl += 1
            xr -= 1
        span = max(1, xr - xl)
        shelf = k % ledge == ledge - 1
        under = k % ledge == 0
        for x in range(xl, xr + 1):
            u = (x - xl) / span
            if ll < 0:
                u = 1.0 - u
            if k == H:
                c = top_c if u < 0.75 else base
            elif u < 0.18:
                c = hi
            elif u > 0.62:
                c = dk if not shelf else base
            elif shelf:
                c = hi if (x + k) & 3 else base
            elif under and (x & 1):
                c = st
            else:
                c = base if chance(0.85) else st
            cv.put(x, y, c)


def bld_saguaro(cv, ax, ly, p):
    """Saguaro: ribbed trunk (1-3 px), rounded top, 0-3 elbow arms."""
    pal = ly.pal
    base = pal["cac"]
    hi = pal["cac_hi"]
    dk = pal["cac_dk"]
    gy = _base_y(ly, ax, p)
    H = rint(p.get("h", (6, 11)), P.SY)
    w = rint(p["w"]) if "w" in p else (2 if H >= 7 else 1)
    ll = 1 if ly.light_left else -1
    x0 = ax - w // 2
    lit_u = 0 if ll > 0 else w - 1

    def px(x, y, u_lit):
        if w == 1:
            c = base if y & 1 else hi
        elif u_lit:
            c = hi if y & 1 or w == 2 else base
        else:
            c = dk if w <= 2 or chance(0.85) else base
        cv.put(x, y, c)

    for k in range(H):
        for u in range(w):
            x = x0 + u
            if w >= 3 and 0 < u < w - 1:
                cv.put(x, gy + k, base if (k + u) & 1 else (hi if ll > 0 and u == 1 else base))
            else:
                px(x, gy + k, u == lit_u)
    if w >= 2:
        cv.put(x0 + lit_u, gy + H, hi)          # rounded crown
        if w >= 3:
            cv.put(x0 + 1, gy + H, hi)
    else:
        cv.put(x0, gy + H, hi)

    na = rint(p.get("arms", (0, 3)))
    sides = [-1, 1] if chance(0.5) else [1, -1]
    used = []
    for i in range(na):
        side = sides[i & 1]
        ya = gy + random.randint(int(H * 0.25), max(int(H * 0.25), int(H * 0.6)))
        if any(abs(ya - u) < 3 and s == side for s, u in used):
            continue
        used.append((side, ya))
        aw = 1 if w <= 2 else 2
        reach = 1 if w == 1 else random.randint(1, 2)
        xe = x0 - 1 if side < 0 else x0 + w
        for j in range(reach):
            for v in range(aw):
                cv.put(xe + side * j, ya + v, dk if (side * ll > 0) else base)
        xa = xe + side * (reach - 1) + (side if aw == 1 else 0)
        L = random.randint(2, max(2, H // 2))
        lit = side * ll < 0
        for k in range(1, L + 1):
            for v in range(aw):
                xx = xa + (v * side if aw == 2 else 0)
                c = hi if (lit and (v == 0 or aw == 1)) else (dk if not lit else base)
                cv.put(xx, ya + k, c)
        cv.put(xa, ya + L + 1, hi if lit else base)


def bld_pear(cv, ax, ly, p):
    """Prickly pear: stacked oval pads, spine specks, magenta fruit."""
    pal = ly.pal
    base = pal["pear"]
    hi = pal["pear_hi"]
    dk = pal["pear_dk"]
    fruit = pal.get("pear_fruit")
    gy = _base_y(ly, ax, p)
    ll = 1 if ly.light_left else -1
    pads = [(ax, gy + 1)]
    for _ in range(rint(p.get("pads", (2, 4))) - 1):
        bx, by = random.choice(pads)
        pads.append((bx + random.choice((-2, -1, 1, 2)), by + random.randint(2, 3)))
    pads.sort(key=lambda q: q[1])
    for cx, cy in pads:
        rx = 1.3
        ry = 1.7
        for y in range(cy - 2, cy + 3):
            for x in range(cx - 2, cx + 3):
                dx = (x - cx) / rx
                dy = (y - cy) / ry
                if dx * dx + dy * dy > 1.05:
                    continue
                s = dy * 0.6 - dx * 0.6 * ll
                c = hi if s > 0.35 else (dk if s < -0.35 else base)
                if c is base and (x + y * 2) % 5 == 0:
                    c = hi
                cv.put(x, y, c)
        if fruit and chance(0.45):
            cv.put(cx + random.choice((-1, 0, 1)), cy + 2, fruit)


def bld_barrel(cv, ax, ly, p):
    """Squat ribbed barrel cactus with a flower on top."""
    pal = ly.pal
    base = pal["cac"]
    hi = pal["cac_hi"]
    dk = pal["cac_dk"]
    fl = pal.get("flower")
    gy = _base_y(ly, ax, p)
    w = random.randint(2, 3)
    h = random.randint(2, 3)
    ll = 1 if ly.light_left else -1
    for u in range(w):
        x = ax + u
        lit = (u == 0) == (ll > 0)
        for k in range(h):
            c = hi if lit else (dk if (u == w - 1 or u == 0) else base)
            cv.put(x, gy + k, c)
    if fl:
        cv.put(ax + w // 2, gy + h, fl)
        if w == 3 and chance(0.5):
            cv.put(ax + (0 if ll > 0 else 2), gy + h, fl)


def bld_agave(cv, ax, ly, p):
    """Spiky agave / yucca rosette: leaves fanning out from a low center."""
    pal = ly.pal
    c = pal["agave"]
    hi = pal["agave_hi"]
    dk = pal.get("agave_dk", c)
    gy = _base_y(ly, ax, p)
    L = rint(p.get("len", (2, 4)), P.SY)
    ll = 1 if ly.light_left else -1
    angs = (-1.25, -0.8, -0.35, 0.0, 0.35, 0.8, 1.25)
    for a in angs:
        if a != 0.0 and chance(0.25):
            continue
        n = L + (1 if abs(a) < 0.5 else 0) - (1 if abs(a) > 1.0 else 0)
        sa = math.sin(a)
        ca = math.cos(a)
        lit = a * ll < 0
        for i in range(n + 1):
            x = ax + int(round(i * sa * 1.2))
            y = gy + int(round(i * ca))
            if i == n:
                col = hi
            elif i == 0:
                col = dk
            else:
                col = hi if lit and i == n - 1 else c
            cv.put(x, y, col)
    cv.put(ax, gy, dk)


def bld_brush(cv, ax, ly, p):
    """Dry twiggy desert shrub."""
    pal = ly.pal
    c = pal["brush"]
    hi = pal["brush_hi"]
    gy = _base_y(ly, ax, p)
    H = rint(p.get("h", (2, 4)), P.SY)
    for _ in range(random.randint(3, 5)):
        x = ax + random.randint(-1, 1)
        out = -1 if x < ax else (1 if x > ax else random.choice((-1, 1)))
        y = gy
        for k in range(H + random.randint(-1, 1)):
            cv.put(x, y, c)
            y += 1
            if chance(0.45):
                x += out
        cv.put(x, y, hi)


def bld_grass(cv, ax, ly, p):
    """Little dry grass tuft."""
    pal = ly.pal
    c = pal["grass"]
    hi = pal.get("grass_hi", c)
    gy = _base_y(ly, ax, p)
    for dx in (-1, 0, 1):
        if dx and chance(0.35):
            continue
        h = random.randint(1, 2) + (1 if dx == 0 else 0)
        for k in range(h):
            cv.put(ax + dx, gy + k, hi if k == h - 1 else c)


def _frond(cv, x0, y0, side, ang, L, drop, cols):
    """One arching frond: leaves the crown at `ang` degrees above horizontal (negative = hangs
    down toward the viewer), then droops so its tip ends `drop` rows below the crown.
    Leaflets hang from the underside of the outer part, alternating, so fronds stay distinct."""
    fr_hi, fr, fr_dk = cols
    th = math.radians(ang)
    ca = math.cos(th)
    sa = math.sin(th)
    g = (sa * L + drop) / (L * L) if ang > 0 else 0.0
    seen = set()
    t = 0.0
    n = 0
    while t <= L:
        x = int(round(x0 + side * ca * t))
        y = int(round(y0 + sa * t - g * t * t))
        if (x, y) not in seen:
            seen.add((x, y))
            u = t / L
            cv.put(x, y, fr_dk if u > 0.85 else (fr_hi if u < 0.45 else fr))
            n += 1
            if u > 0.3 and n & 1:               # feathery leaflets, every other step
                if drop < 0:                    # reaching up: leaflets fan outward
                    cv.put(x + side, y, fr_dk if u > 0.7 else fr)
                elif ang > 0:
                    cv.put(x, y - 1, fr_dk if u > 0.7 else fr)
                else:
                    cv.put(x + (1 if (n >> 1) & 1 else -1), y, fr_dk)
        t += 0.35


def bld_palm(cv, ax, ly, p):
    """Coconut/date palm: curved, tapering ringed trunk and a starburst crown of arching,
    feathery fronds (some arching up, some sweeping out and down, some hanging in front)."""
    pal = ly.pal
    tr = pal["palm_tr"]
    tr_hi = pal.get("palm_tr_hi", tr)
    cols = (pal["palm_hi"], pal["palm"], pal["palm_dk"])
    gy = _base_y(ly, ax, p)
    H = rint(p.get("h", (7, 12)), P.SY)
    big = H >= 10
    side = random.choice((-1, 1))
    lean = side * random.uniform(0.8, 2.6) * H / 12.0
    bow = random.uniform(-1.2, 1.2) * H / 12.0
    px = ax
    x = ax
    for k in range(H):
        f = k / float(H)
        x = ax + int(round(lean * f * f + bow * math.sin(math.pi * f)))
        ring = tr_hi if (k % 2) else tr
        cv.put(x, gy + k, ring)
        if x != px:                             # stair-step so the curved trunk stays joined
            cv.put(px, gy + k, ring)
        if big and f < 0.4:                     # thicker base
            cv.put(x - side, gy + k, tr)
        px = x
    cx = x
    top = gy + H
    R = H * 0.6 + 1.5                           # crown reach
    # (angle above horizontal, length factor, tip drop as a fraction of length) per side;
    # a negative drop means the tip stays above the crown: those fronds reach upward
    if big:
        fronds = ((68, 0.85, -0.5), (32, 1.0, 0.6), (2, 0.85, 0.95))
    else:
        fronds = ((66, 0.85, -0.45), (25, 1.0, 0.75))
    for s in (-1, 1):
        for ang, lf, df in fronds:
            L = R * lf * random.uniform(0.85, 1.1)
            _frond(cv, cx, top, s, ang + random.uniform(-7, 7), L, L * df, cols)
    _frond(cv, cx, top, random.choice((-1, 1)), 86, R * 0.5, -R * 0.35, cols)  # new spear
    for s in ((-1, 1) if big else (random.choice((-1, 1)),)):  # hanging toward the viewer
        _frond(cv, cx, top - 1, s, -78 + random.uniform(-6, 6), R * random.uniform(0.5, 0.7),
               0.0, cols)
    cv.put(cx, top, cols[0])                    # crown heart
    cv.put(cx, top - 1, cols[1])


def bld_rock(cv, ax, ly, p):
    """Boulder: chunky oval, lit top/side, optional rim light, sinks into the ground."""
    pal = ly.pal
    base = pal["rock"]
    hi = pal["rock_hi"]
    dk = pal["rock_dk"]
    rim = pal.get("rock_rim")
    R = rint(p.get("r", (1, 3)), P.SX)
    cy = _base_y(ly, ax, p)
    ll = 1 if ly.light_left else -1
    lobes = [(ax, cy, R)]
    if R >= 2 and chance(0.5):
        r2 = max(1, R - 1)
        lobes.insert(0, (ax + random.choice((-1, 1)) * R, cy - 1, r2))
    for cx, ccy, r in lobes:
        rx = r * 1.35 + 0.4
        ry = r + 0.4
        for y in range(int(ccy - ry) - 1, int(ccy + ry) + 2):
            for x in range(int(cx - rx) - 1, int(cx + rx) + 2):
                dx = (x - cx) / rx
                dy = (y - ccy) / ry
                d2 = dx * dx + dy * dy
                if d2 > 1.0:
                    continue
                s = dy * 0.7 - dx * 0.55 * ll
                if rim and d2 > 0.5 and dx * ll < 0 and dy > -0.3:
                    c = rim
                elif s > 0.3:
                    c = hi
                elif s < -0.25:
                    c = dk
                else:
                    c = base
                cv.put(x, y, c)


P.BUILDERS.update({
    "cloud": bld_cloud,
    "streak": bld_streak,
    "mesa": bld_mesa,
    "wall": bld_wall,
    "saguaro": bld_saguaro,
    "pear": bld_pear,
    "barrel": bld_barrel,
    "agave": bld_agave,
    "brush": bld_brush,
    "grass": bld_grass,
    "palm": bld_palm,
    "rock": bld_rock,
    "slick": bld_slick,
})
# z < 1 is drawn before the layer's ground, so the ground hides the object's base
P.Z_DEFAULT.update({"cloud": 0, "streak": 0, "mesa": 0, "wall": 0, "rock": 0.8, "slick": 2,
                    "brush": 1.4, "saguaro": 1.5, "palm": 1.5, "pear": 1.6, "barrel": 1.7,
                    "agave": 2, "grass": 2.5})


# =============================================================================
# Themes (palettes + layer recipes). Sizes are in 21x32 reference pixels.
# Layer order: clouds, far, mid, near, foreground -> particles ride mid/near.
# =============================================================================
THEMES = [
    {
        "name": "Canyon Noon",
        "exposure": 0.5,             # Bright daylight: keep frames inside the current budget
        "sky": ((0.0, (176, 214, 222)), (0.45, (92, 176, 218)), (1.0, (40, 118, 196))),
        "light_left": True,
        "p_layers": (2, 3),
        "particles": (("bird", 1, ((50, 44, 52),), (40, 120)), ("sand", 3, ((236, 196, 140),))),
        "layers": [
            {   # Clouds
                "speed": 0.2, "ground": None,
                "pal": {"cloud": (232, 238, 240), "cloud_hi": (255, 255, 255), "cloud_dk": (178, 198, 214)},
                "spawn": [S("cloud", (12, 24), w=(5, 11), cy=(22, 28), spread=0.35)],
            },
            {   # Far: hazy distant canyon
                "speed": 0.45, "ground": (10, 0.4), "mist": ((214, 196, 186), 12, 0.35),
                "pal": {"mesa": (206, 160, 138), "mesa_hi": (226, 186, 160), "mesa_dk": (186, 140, 126),
                        "mesa_st": (194, 148, 130),
                        "g": (206, 162, 128), "g_hi": (218, 178, 140), "g_dk": (194, 150, 120)},
                "spawn": [S("mesa", (7, 14), w=(4, 9), h=(4, 9), styles=("mesa", "butte", "spire"))],
            },
            {   # Mid: towering red canyon walls
                "speed": 1.1, "ground": (6, 0.4),
                "pal": {"mesa": (168, 78, 46), "mesa_hi": (214, 122, 70), "mesa_dk": (112, 48, 36),
                        "mesa_st": (138, 60, 40), "mesa_top": (236, 152, 92),
                        "g": (212, 146, 88), "g_hi": (228, 170, 108), "g_dk": (190, 124, 74)},
                "spawn": [S("wall", (20, 34), w=(4, 8), h=(11, 16))],
            },
            {   # Near: sand floor with cacti
                "speed": 2.8, "ground": (4, 0.8),
                "pal": {"g": (224, 160, 94), "g_hi": (240, 190, 120), "g_dk": (196, 130, 76),
                        "cac": (44, 140, 96), "cac_hi": (82, 186, 120), "cac_dk": (26, 96, 74),
                        "agave": (40, 150, 140), "agave_hi": (96, 206, 180), "agave_dk": (24, 100, 98),
                        "brush": (150, 90, 40), "brush_hi": (212, 150, 60),
                        "rock": (176, 96, 56), "rock_hi": (214, 136, 80), "rock_dk": (120, 60, 40),
                        "flower": (246, 210, 80)},
                "spawn": [S("saguaro", (14, 28), h=(6, 11)),
                          S("agave", (10, 20), len=(2, 3)),
                          S("rock", (10, 20), r=(1, 2)),
                          S("brush", (14, 28)),
                          S("barrel", (20, 40))],
            },
            {   # Foreground
                "speed": 4.6, "ground": None,
                "pal": {"rock": (130, 62, 40), "rock_hi": (176, 92, 56), "rock_dk": (86, 40, 30),
                        "agave": (30, 112, 108), "agave_hi": (70, 170, 150), "agave_dk": (18, 74, 74)},
                "spawn": [S("rock", (26, 50), r=(2, 4), cy=(-2, 0)),
                          S("agave", (20, 44), len=(3, 5), cy=(-1, 1))],
            },
        ],
    },
    {
        "name": "Mesa Day",
        "exposure": 0.45,
        "sky": ((0.0, (206, 224, 212)), (0.3, (128, 198, 210)), (1.0, (42, 140, 172))),
        "light_left": True,
        "p_layers": (2, 3),
        "particles": (("bird", 1, ((44, 40, 50), (60, 50, 58)), (40, 120)),),
        "layers": [
            {   # Clouds
                "speed": 0.18, "ground": None,
                "pal": {"cloud": (248, 238, 220), "cloud_hi": (255, 252, 240), "cloud_dk": (222, 192, 168)},
                "spawn": [S("cloud", (10, 22), w=(6, 12), cy=(21, 28), spread=0.35)],
            },
            {   # Far: lavender ranges
                "speed": 0.4, "ground": (12, 2.6), "profile": "ridge",
                "pal": {"g": (192, 150, 166), "g_hi": (214, 172, 176), "g_dk": (172, 134, 156),
                        "g_crest": (226, 190, 186), "g_far": (200, 168, 180)},
            "spawn": []},
            {   # Mid: red mesas and buttes
                "speed": 1.0, "ground": (8, 0.3),
                "pal": {"mesa": (186, 80, 50), "mesa_hi": (226, 124, 72), "mesa_dk": (126, 50, 42),
                        "mesa_st": (156, 64, 44), "mesa_top": (236, 146, 88), "mesa_talus": (172, 86, 56),
                        "g": (216, 150, 92), "g_hi": (230, 170, 110), "g_dk": (196, 130, 80)},
                "spawn": [S("mesa", (20, 36), w=(8, 13), h=(8, 14), styles=("butte", "mesa", "mitten", "peak"))],
            },
            {   # Near: sand with cacti
                "speed": 2.6, "ground": (4, 0.8),
                "pal": {"g": (232, 176, 108), "g_hi": (246, 204, 140), "g_dk": (206, 146, 86),
                        "cac": (52, 146, 92), "cac_hi": (96, 192, 116), "cac_dk": (30, 100, 70),
                        "pear": (70, 150, 84), "pear_hi": (120, 196, 104), "pear_dk": (40, 104, 64),
                        "pear_fruit": (220, 60, 110),
                        "rock": (176, 104, 70), "rock_hi": (216, 146, 100), "rock_dk": (124, 70, 52),
                        "grass": (170, 140, 70), "grass_hi": (214, 190, 110),
                        "agave": (60, 150, 120), "agave_hi": (120, 204, 160)},
                "spawn": [S("saguaro", (12, 24), h=(6, 10)),
                          S("pear", (11, 22)),
                          S("rock", (8, 16), r=(1, 2)),
                          S("grass", (4, 9)),
                          S("agave", (12, 26), len=(2, 3))],
            },
            {   # Foreground: big saguaros, boulders
                "speed": 4.6, "ground": None,
                "pal": {"cac": (34, 112, 72), "cac_hi": (70, 160, 96), "cac_dk": (20, 74, 54),
                        "rock": (148, 82, 56), "rock_hi": (190, 120, 80), "rock_dk": (100, 54, 42),
                        "agave": (36, 112, 92), "agave_hi": (84, 168, 130)},
                "spawn": [S("saguaro", (34, 70), h=(16, 24), w=(3, 3), arms=(1, 2), cy=(-3, -1)),
                          S("rock", (22, 46), r=(2, 3), cy=(-2, 0)),
                          S("agave", (18, 40), len=(3, 5), cy=(-1, 1))],
            },
        ],
    },
    {
        "name": "Valley Glow",       # Monument Valley at golden hour: hazy layered buttes, glowing slickrock
        "exposure": 0.45,
        "sky": ((0.0, (248, 226, 178)), (0.3, (240, 212, 172)), (0.65, (208, 180, 172)),
                (1.0, (150, 130, 160))),
        "light_left": True,
        "sun": {"x": -4.0, "y": 12.0, "r": 0.0, "core": (255, 240, 200),
                "glow": ((255, 236, 196), 18.0, 0.45), "stretch": 0.6, "hdr": 0},
        "p_layers": (2, 3),
        "particles": (("bird", 1, ((96, 56, 84),), (40, 120)),),
        "layers": [
            {   # Far: flat plateau horizon, distant buttes deep in haze
                "speed": 0.3, "ground": (10, 0.15), "haze": ((234, 200, 186), 0.6),
                "pal": {"mesa": (190, 96, 76), "mesa_hi": (240, 150, 92), "mesa_dk": (126, 72, 104),
                        "mesa_st": (150, 80, 92), "mesa_top": (250, 176, 110), "mesa_talus": (166, 92, 100),
                        "g": (150, 110, 132), "g_hi": (170, 128, 140), "g_dk": (136, 98, 124)},
                "spawn": [S("mesa", (5, 12), w=(4, 8), h=(5, 9),
                            styles=("mesa", "butte", "spire", "mitten", "spires"))],
            },
            {   # Mid-far: mittens and buttes in lavender haze
                "speed": 0.7, "ground": (8, 0.3), "haze": ((206, 160, 182), 0.32),
                "pal": {"mesa": (178, 82, 66), "mesa_hi": (238, 140, 82), "mesa_dk": (110, 58, 96),
                        "mesa_st": (140, 66, 82), "mesa_top": (250, 170, 100), "mesa_talus": (150, 78, 92),
                        "g": (126, 90, 120), "g_hi": (146, 106, 128), "g_dk": (110, 78, 110)},
                "spawn": [S("mesa", (12, 24), w=(6, 10), h=(8, 13), styles=("butte", "mitten", "mesa", "spire"))],
            },
            {   # Mid: a big lit butte now and then
                "speed": 1.2, "ground": (6, 0.4), "haze": ((196, 146, 170), 0.1),
                "pal": {"mesa": (170, 70, 58), "mesa_hi": (240, 132, 70), "mesa_dk": (96, 46, 84),
                        "mesa_st": (128, 56, 72), "mesa_top": (255, 172, 96), "mesa_talus": (138, 66, 82),
                        "mesa_talus_hi": (196, 104, 86),
                        "g": (104, 74, 104), "g_hi": (126, 92, 112), "g_dk": (88, 62, 94)},
                "spawn": [S("mesa", (26, 44), w=(8, 11), h=(13, 18), styles=("butte", "mesa", "mitten"))],
            },
            {   # Near: scrubby valley floor, hoodoo clusters
                "speed": 2.3, "ground": (4, 0.6),
                "pal": {"g": (96, 70, 96), "g_hi": (124, 94, 110), "g_dk": (76, 56, 84),
                        "mesa": (150, 66, 66), "mesa_hi": (226, 124, 72), "mesa_dk": (88, 44, 76),
                        "mesa_st": (116, 52, 68), "mesa_talus": (120, 64, 80),
                        "brush": (88, 62, 84), "brush_hi": (140, 96, 96),
                        "grass": (104, 80, 96), "grass_hi": (140, 108, 108)},
                "spawn": [S("mesa", (16, 34), w=(4, 6), h=(5, 8), styles=("hoodoos", "spires")),
                          S("brush", (12, 24)),
                          S("grass", (8, 16))],
            },
            {   # Foreground: glowing slickrock swells
                "speed": 3.8, "ground": None,
                "pal": {"slick": (148, 68, 80), "slick_hi": (222, 112, 72), "slick_glow": (255, 164, 76),
                        "slick_dk": (110, 52, 78), "slick_deep": (84, 40, 68)},
                "spawn": [S("slick", (14, 28), w=(10, 18), h=(6, 11), cy=(-2, 0))],
            },
        ],
    },
    {
        "name": "Dune Sunset",
        "exposure": 0.55,
        "sky": ((0.0, (252, 206, 128)), (0.22, (238, 160, 112)), (0.55, (132, 116, 138)),
                (1.0, (52, 74, 108))),
        "light_left": False,
        "sun": {"x": 14.5, "y": 13.0, "r": 3.0, "core": (255, 248, 200), "rim": (255, 216, 118),
                "glow": ((255, 202, 104), 13.0, 0.8), "stretch": 0.45, "hdr": 125},
        "p_layers": (2, 3),
        "particles": (("bird", 1, ((60, 40, 52),), (40, 120)), ("sand", 3, ((252, 214, 150),))),
        "layers": [
            {   # Sunset-lit clouds
                "speed": 0.16, "ground": None,
                "pal": {"cloud": (240, 156, 116), "cloud_hi": (255, 206, 150), "cloud_dk": (196, 112, 106)},
                "spawn": [S("cloud", (12, 26), w=(6, 12), cy=(20, 28))],
            },
            {   # Far: hazy violet ranges
                "speed": 0.4, "ground": (11, 2.2), "profile": "ridge", "freq": 1.2,
                "pal": {"g": (150, 108, 124), "g_hi": (196, 136, 128), "g_dk": (128, 92, 116),
                        "g_crest": (230, 168, 136), "g_far": (176, 128, 136)},
                "spawn": []},
            {   # Mid: volcanic peak + far dunes
                "speed": 1.0, "ground": (8, 1.3), "profile": "dune", "freq": 0.7, "rip_per": 0,
                "pal": {"mesa": (148, 84, 82), "mesa_hi": (206, 126, 96), "mesa_dk": (104, 62, 74),
                        "mesa_st": (124, 72, 78),
                        "g": (206, 132, 84), "g_hi": (236, 170, 110), "g_dk": (160, 96, 78),
                        "g_crest": (248, 196, 130)},
                "spawn": [S("mesa", (24, 44), w=(9, 14), h=(6, 10), styles=("peak", "peak", "mesa"))],
            },
            {   # Near: lit dunes with palms
                "speed": 2.6, "ground": (6, 2.0), "profile": "dune", "rip_per": 0,
                "pal": {"g": (226, 148, 80), "g_hi": (252, 196, 118), "g_dk": (150, 82, 60),
                        "g_crest": (255, 226, 156),
                        "palm_tr": (90, 56, 44), "palm_tr_hi": (130, 86, 60),
                        "palm": (60, 110, 60), "palm_hi": (110, 160, 74), "palm_dk": (40, 76, 50),
                        "grass": (170, 120, 60), "grass_hi": (220, 170, 90),
                        "rock": (170, 96, 66), "rock_hi": (220, 148, 96), "rock_dk": (120, 66, 54)},
                "spawn": [S("palm", (24, 48), h=(7, 11)),
                          S("grass", (6, 12)),
                          S("rock", (14, 30), r=(1, 2))],
            },
            {   # Foreground: palm silhouettes, grass
                "speed": 4.4, "ground": None,
                "pal": {"palm_tr": (70, 44, 40), "palm_tr_hi": (96, 60, 48),
                        "palm": (40, 70, 48), "palm_hi": (70, 104, 58), "palm_dk": (28, 48, 40),
                        "grass": (110, 70, 46), "grass_hi": (170, 110, 60)},
                "spawn": [S("palm", (40, 80), h=(12, 16), cy=(-3, -1)),
                          S("grass", (8, 18), cy=(0, 1))],
            },
        ],
    },
    {
        "name": "Butte Dusk",
        "exposure": 1.3,             # Dark palette: lift it so shadows keep their hue on the LEDs
        "sky": ((0.0, (255, 156, 72)), (0.14, (244, 112, 70)), (0.38, (152, 72, 92)),
                (0.7, (64, 50, 82)), (1.0, (28, 30, 54))),
        "light_left": True,
        "sun": {"x": 4.5, "y": 9.0, "r": 2.3, "core": (255, 236, 180), "rim": (255, 180, 100),
                "glow": ((255, 170, 90), 13.0, 0.75), "stretch": 0.35, "hdr": 140},
        "p_layers": (2, 3),
        "particles": ("star", 7, ((210, 196, 214), (240, 220, 200))),
        "layers": [
            {   # Streaky dusk clouds
                "speed": 0.15, "ground": None,
                "pal": {"streak": (236, 118, 86), "streak_dk": (150, 76, 96)},
                "spawn": [S("streak", (5, 12), len=(5, 12), cy=(15, 29))],
            },
            {   # Far: low dark hills
                "speed": 0.4, "ground": (9, 1.0), "profile": "ridge", "freq": 0.8,
                "pal": {"g": (62, 40, 56), "g_hi": (110, 58, 62), "g_dk": (50, 34, 50),
                        "g_crest": (170, 84, 66),
                        "mesa": (56, 38, 54), "mesa_hi": (150, 76, 64), "mesa_dk": (46, 32, 48)},
                "spawn": [S("mesa", (12, 30), w=(3, 6), h=(3, 6), styles=("butte", "spire"))],
            },
            {   # Mid: monument silhouettes with rim light
                "speed": 0.9, "ground": (7, 0.3),
                "pal": {"mesa": (66, 42, 60), "mesa_hi": (196, 92, 56), "mesa_dk": (46, 30, 46),
                        "mesa_st": (84, 50, 66), "mesa_top": (226, 116, 62), "mesa_talus": (58, 38, 52),
                        "g": (46, 32, 42), "g_hi": (96, 52, 46), "g_dk": (36, 26, 36)},
                "spawn": [S("mesa", (16, 30), w=(8, 13), h=(12, 18), spread=(0.7, 1.0),
                            styles=("butte", "mitten", "mesa", "spires"))],
            },
            {   # Near: dark ground with rim-lit ripples
                "speed": 2.4, "ground": (6, 0.6), "profile": "dune", "freq": 1.4, "rip_per": 4,
                "pal": {"g": (40, 30, 40), "g_hi": (92, 50, 46), "g_dk": (30, 22, 32),
                        "g_crest": (228, 116, 54), "g_rip": (150, 72, 48),
                        "rock": (40, 30, 38), "rock_hi": (66, 44, 48), "rock_dk": (28, 22, 30),
                        "rock_rim": (210, 104, 56),
                        "brush": (52, 36, 40), "brush_hi": (170, 86, 52)},
                "spawn": [S("rock", (10, 22), r=(1, 2)),
                          S("brush", (14, 30))],
            },
            {   # Foreground: dark boulders
                "speed": 4.2, "ground": None,
                "pal": {"rock": (30, 22, 30), "rock_hi": (46, 34, 40), "rock_dk": (22, 16, 24),
                        "rock_rim": (170, 86, 50)},
                "spawn": [S("rock", (24, 50), r=(2, 4), cy=(-2, 0))],
            },
        ],
    },
    {
        "name": "Desert Night",
        "exposure": 1.8,
        "sky": ((0.0, (44, 54, 96)), (0.2, (28, 36, 76)), (1.0, (10, 12, 32))),
        "light_left": False,
        "moon": {"x": 15.0, "y": 25.0, "r": 1.5, "disc": 3, "core": (244, 242, 222), "rim": (186, 192, 196),
                 "glow": ((70, 84, 140), 7.0, 0.4), "hdr": 110},
        "p_layers": (2, 3),
        "particles": ("star", 22, ((220, 222, 255), (255, 240, 214), (196, 210, 255))),
        "layers": [
            {   # Faint moonlit cloud streaks
                "speed": 0.15, "ground": None,
                "pal": {"streak": (56, 64, 104), "streak_dk": (38, 44, 82)},
                "spawn": [S("streak", (10, 24), len=(5, 10), cy=(16, 27))],
            },
            {   # Far: moonlit ranges
                "speed": 0.4, "ground": (11, 2.2), "profile": "ridge",
                "pal": {"g": (32, 38, 74), "g_hi": (52, 60, 100), "g_dk": (26, 30, 62),
                        "g_crest": (84, 94, 138)},
                "spawn": []},
            {   # Mid: mesa silhouettes
                "speed": 0.9, "ground": (7, 0.3),
                "pal": {"mesa": (28, 30, 58), "mesa_hi": (66, 74, 114), "mesa_dk": (22, 24, 48),
                        "mesa_st": (34, 36, 66), "mesa_top": (86, 96, 140),
                        "g": (30, 32, 62), "g_hi": (48, 54, 90), "g_dk": (24, 26, 52)},
                "spawn": [S("mesa", (18, 34), w=(8, 12), h=(7, 13), styles=("mesa", "butte", "mitten", "spire"))],
            },
            {   # Near: moonlit dunes, saguaros
                "speed": 2.4, "ground": (5, 1.6), "profile": "dune", "rip_per": 0,
                "pal": {"g": (48, 54, 94), "g_hi": (88, 98, 146), "g_dk": (30, 34, 66),
                        "g_crest": (132, 142, 188),
                        "cac": (28, 46, 56), "cac_hi": (60, 86, 104), "cac_dk": (20, 32, 44),
                        "rock": (40, 44, 72), "rock_hi": (70, 78, 112), "rock_dk": (28, 30, 54),
                        "grass": (50, 54, 80), "grass_hi": (86, 92, 124)},
                "spawn": [S("saguaro", (10, 22), h=(6, 10)),
                          S("rock", (9, 18), r=(1, 2)),
                          S("grass", (6, 12))],
            },
            {   # Foreground: saguaro silhouettes
                "speed": 4.2, "ground": None,
                "pal": {"cac": (20, 28, 40), "cac_hi": (44, 60, 80), "cac_dk": (14, 20, 30),
                        "rock": (24, 26, 44), "rock_hi": (42, 46, 70), "rock_dk": (16, 18, 32)},
                "spawn": [S("saguaro", (36, 70), h=(16, 24), w=(3, 3), arms=(1, 2), cy=(-3, -1)),
                          S("rock", (24, 50), r=(2, 3), cy=(-2, 0))],
            },
        ],
    },
]


# Coordinator scene interface (lumitron_coord / scenes.py)
TITLE = "DESERT JOURNEY"
FRAME_MS = P.FRAME_DELAY_MS
BRIGHTNESS = P.BRIGHTNESS


async def run(ctx):
    await P.run_scene(ctx, THEMES, TITLE, ctx.param("theme", FIXED_THEME), "LUMITRON_DESERT",
                      speed=ctx.param("speed", SPEED))


def main():
    P.run(THEMES, TITLE, FIXED_THEME, "LUMITRON_DESERT", speed=SPEED)


if __name__ == "__main__":
    main()
