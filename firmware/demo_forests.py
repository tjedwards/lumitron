"""
Lumitron -- Side-Scrolling Parallax Forest Walk
demo_forests.py: Procedural Multi-Layer Pixel-Art Forest Scenes

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python). Tuned for the
21x32 panel; scales down to 21x31 and 11x16.

Visual Effect:
A slow walk through endless pixel-art woods. Everything is generated
algorithmically on the fly (no stored bitmaps):
  - Sky gradient backdrop (static).
  - Far layer:   misty thin trunks, hanging light curtains.            (slowest)
  - Mid layer:   trunks with twig branches, round bushes, vines.
  - Near layer:  big textured trunks with roots, bushes, ferns, saplings.
  - Foreground:  dark silhouettes (bush clumps, twisted snags).       (fastest)
  - Overlays:    diagonal light shafts, fireflies / motes / falling leaves.

Themes ("Teal Hollow", "Blue Mist", "Verdant Grove", "Amber Autumn") rotate
every SCENE_DURATION_S seconds with a soft crossfade.

Engine (layers, caching, LUT/HDR output, current limiter, main loop) lives in
lumitron_parallax.py -- upload it once alongside devices.py.

How it stays cheap:
  - Each layer is an infinite strip of columns. A column is generated once,
    when it scrolls in from the right, then cached until it scrolls off-left.
  - Objects (trunks, bushes...) are rasterized once at spawn time into
    per-column runs of opaque RGB bytes.
  - Per frame, compositing is ~4 memoryview slice copies per screen column
    (C speed), followed by one LUT pass into np.buf.

Dual Runtime Support:
  - Runs natively on ESP32-S3 MicroPython driving WS2812 NeoPixels.
  - Runs on desktop Python (Linux/macOS/Windows) with a real-time ANSI terminal display.
"""

import random

import lumitron_parallax as P
from lumitron_parallax import lerp, rint, chance, S

FIXED_THEME = None               # e.g. "Blue Mist" to stay on one theme (or env LUMITRON_FOREST)
SPEED = 1.0                      # Scroll speed scale for every layer (0.5 = half speed, 2.0 = double)


# =============================================================================
# Object Builders (all coordinates in layer world columns / panel rows)
# =============================================================================
def bld_trunk(cv, ax, ly, p):
    pal = ly.pal
    base = pal["trunk"]
    hi = pal["trunk_hi"]
    dk = pal["trunk_dk"]
    st = pal.get("trunk_st", dk)
    mid = lerp(base, hi, 0.5)
    w = rint(p.get("w", (2, 3)), P.SX)
    x0 = ax - w // 2
    lit_u = 0 if ly.light_left else w - 1
    shd_u = w - 1 if ly.light_left else 0
    lit2_u = lit_u + (1 if ly.light_left else -1)
    tex = p.get("tex", 0.35)

    for u in range(w):
        x = x0 + u
        y = max(0, ly.ground_h(x) - 2)
        if w == 1:
            while y < P.ROWS:
                cv.put(x, y, base if not chance(0.08) else (hi if chance(0.5) else dk))
                y += 1
            continue
        if u == lit_u:
            c_main = hi if w >= 3 else mid
            alt = mid
        elif u == shd_u:
            c_main = dk if w >= 3 else base
            alt = base
        elif w >= 5 and u == lit2_u:
            c_main = mid
            alt = base
        else:
            groove = chance(tex)
            c_main = st if groove else base
            alt = base if groove else (st if chance(0.5) else dk)
        while y < P.ROWS:
            seg = random.randint(2, 7)
            c = c_main if chance(0.78) else alt
            for yy in range(y, min(P.ROWS, y + seg)):
                cv.put(x, yy, c)
            y += seg

    # Root flare
    if p.get("roots"):
        for side in (-1, 1):
            xr = x0 - 1 if side < 0 else x0 + w
            lit_side = (side < 0) == ly.light_left
            gy = ly.ground_h(xr)
            h = random.randint(1, 3)
            for y in range(max(0, gy - 1), gy + h):
                cv.put(xr, y, mid if lit_side else dk)
            if h >= 2:
                xr2 = xr + side
                gy2 = ly.ground_h(xr2)
                cv.put(xr2, gy2 - 1, base)
                cv.put(xr2, gy2, mid if lit_side else dk)

    # Branch stubs / twigs
    nb = rint(p.get("branches", (0, 1)))
    blen = p.get("blen", (2, 4))
    bc = p.get("bcol", "trunk")
    bcol = pal.get(bc, base)
    for _ in range(nb):
        side = -1 if chance(0.5) else 1
        y = random.randint(int(P.ROWS * 0.30), max(int(P.ROWS * 0.30), P.ROWS - 3))
        L = rint(blen, P.SX)
        x = x0 - 1 if side < 0 else x0 + w
        steep = chance(0.45)
        for d in range(L):
            cv.put(x, y, bcol)
            x += side
            if steep or (d & 1):
                y += 1
        # Forked tip
        cv.put(x - side, y, bcol)
        if chance(0.6):
            cv.put(x, y - 1, bcol)



def bld_curtain(cv, ax, ly, p):
    pal = ly.pal
    c1 = pal["glow"]
    c0 = pal["glow_dk"]
    w = rint(p.get("w", (1, 3)), P.SX)
    L = rint(p.get("len", (12, 24)), P.SY)
    for u in range(w):
        edge = w >= 3 and (u == 0 or u == w - 1)
        Lu = max(3, L - random.randint(0, L // 2))
        for i in range(Lu):
            t = i / Lu
            if t > 0.5 and chance((t - 0.5) * 1.6):
                continue
            if chance(0.06):
                continue
            c = lerp(c1, c0, t * 0.85 + (0.3 if edge else 0.0))
            cv.put(ax + u, P.ROWS - 1 - i, c)


def bld_vine(cv, ax, ly, p):
    pal = ly.pal
    c = pal["vine"]
    lf = pal["leaf"]
    L = rint(p.get("len", (4, 12)), P.SY)
    x = ax
    for i in range(L):
        y = P.ROWS - 1 - i
        if i > 1 and chance(0.18):
            x += -1 if x > ax else (1 if x < ax else (-1 if chance(0.5) else 1))
        cv.put(x, y, c)
        if i % 3 == 1 and chance(0.75):
            cv.put(x + (1 if (i // 3) & 1 else -1), y, lf)
    cv.put(x, P.ROWS - 1 - L, lf)


def bld_fern(cv, ax, ly, p):
    pal = ly.pal
    c = pal["fern"]
    hi = pal["fern_hi"]
    gy = ly.ground_h(ax)
    h = rint(p.get("h", (2, 4)), P.SY)
    style = random.randint(0, 2)
    if style == 0:                      # Little fir / psi sprig
        for k in range(h):
            cv.put(ax, gy + k, c)
        for k in range(1, h, 2):
            cv.put(ax - 1, gy + k, c)
            cv.put(ax + 1, gy + k, c)
        cv.put(ax, gy + h, hi)
    elif style == 1:                    # Grass tuft
        for k in range(h):
            cv.put(ax, gy + k, c)
        cv.put(ax, gy + h - 1, hi)
        if h >= 2:
            cv.put(ax - 1, gy, c)
            cv.put(ax - 1, gy + h - 2, hi)
            cv.put(ax + 1, gy, c)
            cv.put(ax + 1, gy + max(0, h - 3), hi)
    else:                               # Curled frond
        side = -1 if chance(0.5) else 1
        for k in range(h):
            cv.put(ax, gy + k, c)
        cv.put(ax + side, gy + h, hi)
        cv.put(ax - side, gy + h // 2, c)


def bld_sapling(cv, ax, ly, p):
    pal = ly.pal
    c = pal["sap"]
    hi = pal["sap_hi"]
    gy = ly.ground_h(ax)
    h = rint(p.get("h", (5, 9)), P.SY)
    for k in range(h):
        cv.put(ax, gy + k, c)
    top = gy + h
    cv.put(ax, top, hi)
    for side in (-1, 1):
        x = ax
        y = top - 1
        for d in range(random.randint(2, 4)):
            if d & 1 == 0:
                x += side
            y += 1
            cv.put(x, y, c)
        cv.put(x, y + 1, hi)
    mid_y = gy + h // 2
    side = -1 if chance(0.5) else 1
    cv.put(ax + side, mid_y, c)
    cv.put(ax + side, mid_y + 1, hi)


def _leaf_cluster(cv, x, y, lf, c):
    cv.put(x, y, lf)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        cv.put(x + dx, y + dy, lf)
    for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1), (0, 2), (2, 0), (-2, 0)):
        if chance(0.4):
            cv.put(x + dx, y + dy, lf if chance(0.7) else c)


def bld_snag(cv, ax, ly, p):
    """Twisted dark foreground tree silhouette with spiky leaf clusters."""
    pal = ly.pal
    c = pal["sil"]
    lf = pal["sil_leaf"]
    x = ax
    w = 2
    top = P.ROWS if chance(0.7) else random.randint(P.ROWS // 2, max(P.ROWS // 2, P.ROWS - 4))
    for y in range(-1, top):
        for u in range(w):
            cv.put(x + u, y, c)
        if y > P.ROWS * 0.45:
            w = 1
        if y > 2 and chance(0.2):
            nx = x + (-1 if chance(0.5) else 1)
            if ax - 3 <= nx <= ax + 3:
                cv.put(nx, y, c)
                x = nx
        if y > int(P.ROWS * 0.25) and chance(0.11):
            side = -1 if chance(0.5) else 1
            bx = x if side < 0 else x + w - 1
            by = y
            for d in range(random.randint(2, 5)):
                bx += side
                if chance(0.6):
                    by += 1
                cv.put(bx, by, c)
            _leaf_cluster(cv, bx + side, by + 1, lf, c)
    if top < P.ROWS:
        _leaf_cluster(cv, x, top, lf, c)


def bld_owl(cv, ax, ly, p):
    """A rare tree with a hollow and an owl peering out (its eyes blink, see Canvas.glint)."""
    pal = ly.pal
    bld_trunk(cv, ax, ly, {"w": p.get("w", (5, 5)), "branches": (0, 1), "blen": (2, 3),
                           "tex": 0.3})
    w = rint(p.get("w", (5, 5)), P.SX)
    x0 = ax - w // 2
    hy = int(P.ROWS * random.uniform(0.35, 0.52)) if P.COLS > P.ROWS else int(P.ROWS * random.uniform(0.48, 0.68))
    hollow = pal.get("hollow", (8, 8, 10))
    owl = pal.get("owl", (60, 46, 40))
    owl_hi = pal.get("owl_hi", owl)
    cx = x0 + w // 2                            # hollow centered on the trunk
    for dy in range(5):                         # rounded dark hollow, 3 wide x 5 tall
        for dx in (-1, 0, 1):
            if (dy == 4 or dy == 0) and dx != 0:
                continue
            cv.put(cx + dx, hy + dy, hollow)
    cv.put(cx, hy + 1, owl)                     # owl: chest, face disc, ear tufts
    cv.put(cx - 1, hy + 2, owl)
    cv.put(cx, hy + 2, owl_hi)
    cv.put(cx + 1, hy + 2, owl)
    cv.put(cx - 1, hy + 4, owl)
    cv.put(cx + 1, hy + 4, owl)
    cv.glint(cx - 1, hy + 3, pal.get("owl_eye", (255, 190, 60)), "owl")


def bld_eyes(cv, ax, ly, p):
    """Nothing to draw: a pair of eyes watching from the undergrowth (rare)."""
    gy = ly.ground_h(ax)
    cv.glint(ax, gy + random.randint(0, 2), ly.pal.get("eyes", (200, 240, 110)), "eyes")


P.BUILDERS.update({
    "owl": bld_owl,
    "eyes": bld_eyes,
    "trunk": bld_trunk,
    "curtain": bld_curtain,
    "vine": bld_vine,
    "fern": bld_fern,
    "sapling": bld_sapling,
    "snag": bld_snag,
})
# Default z-order within a layer (ground is painted at z = 1)
P.Z_DEFAULT.update({"owl": 0, "eyes": 3, "curtain": 0, "trunk": 0, "vine": 0.5, "sapling": 1.5, "snag": 1.5, "fern": 3})


# =============================================================================
# Themes (palettes + layer recipes). Sizes are in 21x32 reference pixels.
# =============================================================================
THEMES = [
    {
        "name": "Teal Hollow",
        "sky": ((12, 30, 34), (34, 72, 68)),
        "light_left": True,
        "particles": (("firefly", 6, ((210, 245, 120),)),
                      ("flitter", 1, ((214, 120, 70), (120, 170, 230)), (70, 200))),
        "shafts": None,
        "layers": [
            {   # Far
                "speed": 0.6, "ground": (9, 1.0), "mist": ((40, 84, 78), 12, 0.45),
                "pal": {"trunk": (22, 50, 50), "trunk_hi": (30, 64, 62), "trunk_dk": (17, 40, 42),
                        "glow": (128, 196, 170), "glow_dk": (34, 74, 70),
                        "g": (26, 58, 54), "g_hi": (34, 72, 64), "g_dk": (22, 50, 48)},
                "spawn": [S("curtain", (6, 13), w=(1, 3), len=(12, 24)),
                          S("trunk", (4, 9), w=(1, 2), branches=(0, 2), blen=(1, 3))],
            },
            {   # Mid
                "speed": 1.6, "ground": (5, 1.0), "mist": ((30, 66, 62), 8, 0.35),
                "pal": {"trunk": (14, 32, 32), "trunk_hi": (26, 54, 48), "trunk_dk": (10, 24, 26),
                        "bush": (22, 60, 46), "bush_hi": (38, 88, 60), "bush_dk": (14, 40, 34),
                        "bush_dot": (50, 108, 70), "vine": (36, 90, 66), "leaf": (58, 128, 78),
                        "g": (16, 40, 34), "g_hi": (28, 64, 46), "g_dk": (12, 30, 28)},
                "spawn": [S("owl", (260, 560)), S("eyes", (140, 320)),
                          S("trunk", (7, 15), w=(2, 4), branches=(0, 2), blen=(2, 4)),
                          S("bush", (12, 24), r=(3, 5), lobes=(1, 2), dots=0.15),
                          S("vine", (5, 12), len=(4, 12))],
            },
            {   # Near
                "speed": 3.6, "ground": (2, 0.8),
                "pal": {"trunk": (112, 76, 38), "trunk_hi": (178, 128, 58), "trunk_dk": (66, 42, 22),
                        "trunk_st": (150, 104, 48),
                        "bush": (22, 72, 46), "bush_hi": (56, 118, 64), "bush_dk": (12, 44, 30),
                        "bush_dot": (84, 150, 84), "fern": (78, 160, 86), "fern_hi": (140, 214, 120),
                        "sap": (168, 108, 40), "sap_hi": (222, 160, 72),
                        "g": (16, 42, 30), "g_hi": (34, 82, 48), "g_dk": (10, 28, 22)},
                "spawn": [S("trunk", (16, 30), w=(4, 7), roots=True, branches=(0, 1), blen=(2, 3), tex=0.4),
                          S("bush", (14, 28), r=(4, 6), lobes=(1, 3), dots=0.1),
                          S("fern", (2, 6), h=(2, 4)),
                          S("sapling", (18, 40), h=(5, 9))],
            },
            {   # Foreground
                "speed": 7.0, "ground": None,
                "pal": {"fgb": (6, 18, 14), "fgb_hi": (12, 30, 22), "fgb_dk": (4, 12, 10)},
                "spawn": [S("bush", (28, 60), key="fgb", r=(5, 8), lobes=(2, 3), cy=(-3, 0))],
            },
        ],
    },
    {
        "name": "Blue Mist",
        "exposure": 0.5,             # Bright theme: keep typical frames under the ACL budget
        "sky": ((48, 64, 136), (118, 140, 200)),
        "light_left": False,
        "particles": (("mote", 9, ((236, 240, 255),)),
                      ("flitter", 1, ((200, 70, 60), (90, 110, 170)), (80, 220))),
        "shafts": {"n": 3, "color": (240, 246, 255), "amt": 0.5, "slope": 0.5, "w": (2.0, 3.5)},
        "layers": [
            {
                "speed": 0.6, "ground": (9, 1.0), "mist": ((150, 168, 218), 14, 0.5),
                "pal": {"trunk": (110, 130, 194), "trunk_hi": (134, 154, 210), "trunk_dk": (96, 116, 182),
                        "g": (136, 152, 206), "g_hi": (152, 168, 214), "g_dk": (124, 140, 198)},
                "spawn": [S("trunk", (3, 7), w=(1, 2), branches=(1, 3), blen=(2, 4))],
            },
            {
                "speed": 1.6, "ground": (5, 1.0), "mist": ((132, 150, 206), 9, 0.4),
                "pal": {"trunk": (66, 80, 146), "trunk_hi": (92, 108, 170), "trunk_dk": (52, 64, 128),
                        "bush": (110, 126, 186), "bush_hi": (150, 166, 214), "bush_dk": (84, 98, 160),
                        "owl": (176, 180, 206), "owl_hi": (226, 230, 244), "hollow": (24, 28, 52),
                        "g": (150, 162, 210), "g_hi": (184, 194, 228), "g_dk": (128, 140, 194)},
                "spawn": [S("owl", (300, 600)),
                          S("trunk", (6, 13), w=(2, 3), branches=(1, 3), blen=(2, 4)),
                          S("bush", (14, 26), r=(3, 5), lobes=(1, 2))],
            },
            {
                "speed": 3.6, "ground": (2, 0.8),
                "pal": {"trunk": (96, 92, 102), "trunk_hi": (158, 152, 150), "trunk_dk": (56, 54, 68),
                        "trunk_st": (74, 70, 84),
                        "bush": (184, 194, 222), "bush_hi": (232, 236, 246), "bush_dk": (130, 140, 184),
                        "bush_dot": (250, 250, 255), "fern": (206, 214, 238), "fern_hi": (250, 250, 255),
                        "g": (160, 170, 206), "g_hi": (222, 228, 244), "g_dk": (126, 136, 180)},
                "spawn": [S("trunk", (18, 32), w=(5, 7), roots=True, branches=(1, 2), blen=(2, 4), tex=0.45),
                          S("bush", (14, 28), r=(3, 5), lobes=(1, 3), dots=0.1),
                          S("fern", (2, 5), h=(2, 4))],
            },
            {
                "speed": 5.0, "ground": None,
                "pal": {"fgb": (36, 42, 78), "fgb_hi": (58, 68, 112), "fgb_dk": (24, 28, 56),
                        "fgb_snow": (128, 138, 188), "fgb_snow_dk": (88, 98, 146)},
                "spawn": [S("bush", (30, 70), key="fgb", r=(5, 8), lobes=(2, 3), cy=(-3, 0))],
            },
        ],
    },
    {
        "name": "Verdant Grove",
        "sky": ((40, 78, 76), (66, 112, 102)),
        "light_left": True,
        "particles": (("leaf", 5, ((120, 196, 96), (170, 214, 104), (90, 160, 80))),
                      ("flitter", 1, ((230, 200, 70), (200, 90, 60)), (60, 180))),
        "shafts": {"n": 2, "color": (170, 230, 190), "amt": 0.14, "slope": 0.3, "w": (1.5, 2.5)},
        "layers": [
            {
                "speed": 0.6, "ground": (9, 1.0), "mist": ((78, 124, 112), 12, 0.4),
                "pal": {"trunk": (54, 96, 92), "trunk_hi": (64, 110, 102), "trunk_dk": (46, 86, 84),
                        "g": (62, 106, 96), "g_hi": (72, 120, 104), "g_dk": (56, 98, 90)},
                "spawn": [S("trunk", (2, 5), w=(1, 1), branches=(0, 2), blen=(1, 3)),
                          S("trunk", (8, 16), w=(2, 2), branches=(0, 1))],
            },
            {
                "speed": 1.6, "ground": (5, 1.0), "mist": ((60, 104, 94), 8, 0.3),
                "pal": {"trunk": (34, 68, 66), "trunk_hi": (48, 88, 80), "trunk_dk": (26, 56, 56),
                        "bush": (34, 84, 72), "bush_hi": (56, 124, 94), "bush_dk": (24, 62, 56),
                        "bush_dot": (96, 176, 116),
                        "g": (30, 72, 60), "g_hi": (46, 100, 72), "g_dk": (24, 60, 52)},
                "spawn": [S("eyes", (160, 360)),
                          S("trunk", (5, 10), w=(1, 3), branches=(0, 2)),
                          S("bush", (18, 32), r=(5, 8), lobes=(1, 2), dots=0.3)],
            },
            {
                "speed": 3.6, "ground": (2, 0.8),
                "pal": {"trunk": (40, 62, 58), "trunk_hi": (60, 90, 76), "trunk_dk": (28, 46, 44),
                        "bush": (36, 104, 66), "bush_hi": (84, 164, 88), "bush_dk": (22, 70, 48),
                        "bush_dot": (130, 200, 110), "fern": (96, 186, 80), "fern_hi": (168, 230, 110),
                        "g": (24, 66, 46), "g_hi": (60, 128, 62), "g_dk": (18, 50, 38)},
                "spawn": [S("trunk", (26, 48), w=(3, 5), roots=True, branches=(0, 1)),
                          S("bush", (14, 28), r=(3, 5), lobes=(1, 2), dots=0.2),
                          S("fern", (2, 6), h=(2, 4))],
            },
            {
                "speed": 6.5, "ground": None,
                "pal": {"sil": (10, 20, 20), "sil_leaf": (16, 36, 30),
                        "fgb": (10, 24, 20), "fgb_hi": (16, 36, 28), "fgb_dk": (6, 16, 14)},
                "spawn": [S("snag", (22, 44)),
                          S("bush", (40, 80), key="fgb", r=(5, 7), lobes=(2, 3), cy=(-3, 0))],
            },
        ],
    },
    {
        "name": "Amber Autumn",
        "sky": ((78, 44, 60), (226, 146, 84)),
        "light_left": False,
        "particles": (("leaf", 7, ((236, 120, 40), (250, 180, 60), (200, 60, 36))),
                      ("flitter", 1, ((90, 130, 200), (230, 220, 200)), (70, 200))),
        "shafts": {"n": 2, "color": (255, 206, 130), "amt": 0.22, "slope": 0.55, "w": (1.5, 3.0)},
        "layers": [
            {
                "speed": 0.6, "ground": (9, 1.0), "mist": ((232, 160, 96), 13, 0.5),
                "pal": {"trunk": (168, 98, 74), "trunk_hi": (186, 114, 82), "trunk_dk": (150, 86, 68),
                        "g": (196, 120, 80), "g_hi": (210, 134, 88), "g_dk": (180, 108, 76)},
                "spawn": [S("trunk", (3, 7), w=(1, 2), branches=(1, 3), blen=(2, 4))],
            },
            {
                "speed": 1.6, "ground": (5, 1.0), "mist": ((200, 120, 74), 8, 0.35),
                "pal": {"trunk": (96, 50, 44), "trunk_hi": (136, 74, 54), "trunk_dk": (72, 38, 38),
                        "bush": (184, 92, 40), "bush_hi": (232, 146, 62), "bush_dk": (130, 62, 36),
                        "bush_dot": (252, 190, 90), "eyes": (255, 150, 60),
                        "g": (120, 64, 42), "g_hi": (170, 96, 50), "g_dk": (96, 50, 38)},
                "spawn": [S("owl", (300, 600)), S("eyes", (160, 360)),
                          S("trunk", (6, 13), w=(2, 3), branches=(1, 2), blen=(2, 4)),
                          S("bush", (12, 24), r=(3, 6), lobes=(1, 2), dots=0.15)],
            },
            {
                "speed": 3.6, "ground": (2, 0.8),
                "pal": {"trunk": (62, 36, 32), "trunk_hi": (128, 74, 46), "trunk_dk": (36, 20, 22),
                        "trunk_st": (46, 26, 26),
                        "bush": (150, 48, 34), "bush_hi": (214, 96, 52), "bush_dk": (94, 28, 26),
                        "bush_dot": (240, 150, 70), "fern": (206, 124, 40), "fern_hi": (244, 186, 84),
                        "g": (66, 36, 28), "g_hi": (150, 80, 40), "g_dk": (46, 24, 22)},
                "spawn": [S("trunk", (16, 30), w=(4, 6), roots=True, branches=(0, 2), blen=(2, 4)),
                          S("bush", (14, 28), r=(3, 6), lobes=(1, 3), dots=0.12),
                          S("fern", (2, 6), h=(2, 4))],
            },
            {
                "speed": 7.0, "ground": None,
                "pal": {"sil": (26, 12, 16), "sil_leaf": (40, 16, 18),
                        "fgb": (22, 10, 14), "fgb_hi": (34, 16, 18), "fgb_dk": (14, 6, 10)},
                "spawn": [S("snag", (30, 60)),
                          S("bush", (40, 80), key="fgb", r=(5, 7), lobes=(2, 3), cy=(-3, 0))],
            },
        ],
    },
]


# Coordinator scene interface (lumitron_coord / scenes.py)
TITLE = "FOREST WALK"
FRAME_MS = P.FRAME_DELAY_MS
BRIGHTNESS = P.BRIGHTNESS


async def run(ctx):
    await P.run_scene(ctx, THEMES, TITLE, ctx.param("theme", FIXED_THEME), "LUMITRON_FOREST",
                      speed=ctx.param("speed", SPEED))


def main():
    P.run(THEMES, TITLE, FIXED_THEME, "LUMITRON_FOREST", speed=SPEED)


if __name__ == "__main__":
    main()
