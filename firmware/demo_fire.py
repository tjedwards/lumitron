"""
demo_fire.py -- 2D cellular gas fire (async scene, pilot for the shared runtime).

Runs standalone (`mpremote run demo_fire.py`, `python3 demo_fire.py`) or as a
coordinator scene via `run(ctx)`. Rendering goes through lumitron_out: the scene
writes sRGB colors into ctx.fb and the shared output stage applies the LED
curve, brightness, power budget and current limiter.

Speed: the per-pixel work (heat convection + color render) runs on integers --
heat is 8.8 fixed point in an array("H"), randomness comes from a 4 KB noise
table read at a fresh random offset every frame -- inside two
@micropython.viper kernels (packed params + buffer tuple, self-tested against
the identical pure-Python kernels, which are the fallback and the desktop path).
Only per-column work (draft, coal feed, flares, clefts) and the sparks stay in
regular Python.

Params (ctx.params, or edit the constants below):
  brightness  peak for source white          (default 0.06)
  gamma       2.2 = panel-correct sRGB curve (default); 1.0 = the pre-runtime
              look (linear scaling, as when this demo ran at BRIGHTNESS 0.02)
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
BRIGHTNESS = 0.06    # peak for source white (~0.8 A on 21x31; 0.12 ~1.6 A); ACL caps to budget
GAMMA = 2.2
FRAME_MS = 25        # ~40 FPS for fluid flame dancing

NOISE_BITS = 12
NOISE_LEN = 1 << NOISE_BITS          # 4096-byte noise table
NOISE_MASK = NOISE_LEN - 1
DRIFT_LEFT_Q8 = 72                   # 0.28 * 256: below -> sample from the left
DRIFT_RIGHT_Q8 = 184                 # 0.72 * 256: above -> sample from the right
FLICKER_MIN_Q8 = 236                 # 0.92 * 256
FLICKER_SPAN_Q8 = 40                 # (1.08 - 0.92) * 256


def lerp_color(c1, c2, t):
    """Linearly interpolate between RGB tuples c1 and c2 by factor t (0.0 to 1.0)."""
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return (
        int(c1[0] + (c2[0] - c1[0]) * t),
        int(c1[1] + (c2[1] - c1[1]) * t),
        int(c1[2] + (c2[2] - c1[2]) * t),
    )


def _build_flame_lut():
    """One bytearray: 3 zones (blue base, transition, body) x 256 heat levels x RGB."""
    lut = bytearray(3 * 256 * 3)
    for h in range(9, 256):
        t = h / 255.0
        # Zone 0: gas blue burner base
        if t > 0.5:
            c0 = lerp_color((15, 60, 230), (35, 130, 255), (t - 0.5) * 2.0)
        else:
            c0 = lerp_color((0, 8, 90), (15, 60, 230), t * 2.0)
        # Zone 1: gas blue transitioning into the white-hot core
        if t > 0.55:
            c1 = lerp_color((50, 140, 255), (255, 255, 255), (t - 0.55) / 0.45)
        else:
            c1 = lerp_color((15, 55, 210), (50, 140, 255), t / 0.55)
        # Zone 2: main body, white -> yellow -> orange -> red -> ember -> black
        if h >= 205:
            c2 = lerp_color((255, 235, 130), (255, 255, 255), (h - 205) / 50.0)
        elif h >= 150:
            c2 = lerp_color((255, 175, 0), (255, 235, 130), (h - 150) / 55.0)
        elif h >= 95:
            c2 = lerp_color((255, 50, 0), (255, 175, 0), (h - 95) / 55.0)
        elif h >= 45:
            c2 = lerp_color((180, 10, 0), (255, 50, 0), (h - 45) / 50.0)
        else:
            c2 = lerp_color((40, 0, 0), (180, 10, 0), (h - 8) / 37.0)
        for z, c in ((0, c0), (1, c1), (2, c2)):
            o = (z * 256 + h) * 3
            lut[o] = c[0]
            lut[o + 1] = c[1]
            lut[o + 2] = c[2]
    return lut


FLAME_LUT = _build_flame_lut()


# =============================================================================
# Kernels. Heat H is 8.8 fixed point (heat * 256), row-major (y * cols + x).
#
# convect: par = [cols, rows, flame_top, noise_off_a, noise_off_b, sway_q8,
#                 decay_min_q8, decay_span_q8]
#          bufs = (H, gap_cutoff[cols], draft_factor_q8[cols], y_cool_q8[rows],
#                  diffuse_half_q8[rows], noise)
# render:  par = [cols, rows, noise_off_c]
#          bufs = (H, zone[rows], FLAME_LUT, noise, fb)
# =============================================================================
def _convect_py(par, bufs):
    cols = par[0]
    rows = par[1]
    ftop = par[2]
    oa = par[3]
    ob = par[4]
    sway = par[5]
    dmin = par[6]
    dspan = par[7]
    H, gap, dfac, ycool, dwh, nz = bufs
    cmax = cols - 1
    y = rows - 1
    while y >= 1:
        row = y * cols
        if y >= ftop:
            for x in range(cols):
                H[row + x] = 0
        else:
            below = row - cols
            w = dwh[y]
            iw = 256 - w
            yc = ycool[y]
            for x in range(cols):
                cut = gap[x]
                if y >= cut:
                    H[row + x] = 0
                    continue
                d = nz[(oa + row + x) & NOISE_MASK] + sway
                lx = x - 1 if x > 0 else 0
                rx = x + 1 if x < cmax else cmax
                if d < DRIFT_LEFT_Q8:
                    sx = lx
                elif d > DRIFT_RIGHT_Q8:
                    sx = rx
                else:
                    sx = x
                nbr = (H[below + lx] + H[below + rx]) >> 1
                dif = (H[below + sx] * iw + nbr * w) >> 8
                dec = ((dmin + ((nz[(ob + row + x) & NOISE_MASK] * dspan) >> 8) + yc) * dfac[x]) >> 8
                nv = dif - dec
                if nv <= 0:
                    nv = 0
                elif y == cut - 1:
                    nv >>= 1
                H[row + x] = nv
        y -= 1


def _render_py(par, bufs):
    cols = par[0]
    rows = par[1]
    oc = par[2]
    H, zone, clut, nz, fb = bufs
    i = 0
    o = 0
    for y in range(rows):
        zb = zone[y] * 768
        for x in range(cols):
            hi = H[i] >> 8
            if hi <= 8:
                fb[o] = 0
                fb[o + 1] = 0
                fb[o + 2] = 0
            else:
                if hi > 255:
                    hi = 255
                c = zb + hi * 3
                k = FLICKER_MIN_Q8 + ((nz[(oc + i) & NOISE_MASK] * FLICKER_SPAN_Q8) >> 8)
                r = (clut[c] * k) >> 8
                g = (clut[c + 1] * k) >> 8
                b = (clut[c + 2] * k) >> 8
                fb[o] = r if r < 255 else 255
                fb[o + 1] = g if g < 255 else 255
                fb[o + 2] = b if b < 255 else 255
            i += 1
            o += 3


def _build_kernels():
    if not IS_MICROPYTHON:
        return _convect_py, _render_py, "python"
    try:
        import micropython

        @micropython.viper
        def _convect_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            cols = int(par[0])
            rows = int(par[1])
            ftop = int(par[2])
            oa = int(par[3])
            ob = int(par[4])
            sway = int(par[5])
            dmin = int(par[6])
            dspan = int(par[7])
            H = ptr16(bufs[0])  # noqa: F821
            gap = ptr16(bufs[1])  # noqa: F821
            dfac = ptr16(bufs[2])  # noqa: F821
            ycool = ptr16(bufs[3])  # noqa: F821
            dwh = ptr16(bufs[4])  # noqa: F821
            nz = ptr8(bufs[5])  # noqa: F821
            cmax = cols - 1
            y = rows - 1
            while y >= 1:
                row = y * cols
                if y >= ftop:
                    x = 0
                    while x < cols:
                        H[row + x] = 0
                        x += 1
                else:
                    below = row - cols
                    w = int(dwh[y])
                    iw = 256 - w
                    yc = int(ycool[y])
                    x = 0
                    while x < cols:
                        cut = int(gap[x])
                        if y >= cut:
                            H[row + x] = 0
                        else:
                            d = int(nz[(oa + row + x) & 4095]) + sway
                            lx = x - 1
                            if lx < 0:
                                lx = 0
                            rx = x + 1
                            if rx > cmax:
                                rx = cmax
                            sx = x
                            if d < 72:
                                sx = lx
                            elif d > 184:
                                sx = rx
                            nbr = (int(H[below + lx]) + int(H[below + rx])) >> 1
                            dif = (int(H[below + sx]) * iw + nbr * w) >> 8
                            dec = ((dmin + ((int(nz[(ob + row + x) & 4095]) * dspan) >> 8) + yc)
                                   * int(dfac[x])) >> 8
                            nv = dif - dec
                            if nv <= 0:
                                nv = 0
                            elif y == cut - 1:
                                nv = nv >> 1
                            H[row + x] = nv
                        x += 1
                y -= 1

        @micropython.viper
        def _render_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821
            cols = int(par[0])
            rows = int(par[1])
            oc = int(par[2])
            H = ptr16(bufs[0])  # noqa: F821
            zone = ptr8(bufs[1])  # noqa: F821
            clut = ptr8(bufs[2])  # noqa: F821
            nz = ptr8(bufs[3])  # noqa: F821
            fb = ptr8(bufs[4])  # noqa: F821
            i = 0
            o = 0
            y = 0
            while y < rows:
                zb = int(zone[y]) * 768
                x = 0
                while x < cols:
                    hi = int(H[i]) >> 8
                    if hi <= 8:
                        fb[o] = 0
                        fb[o + 1] = 0
                        fb[o + 2] = 0
                    else:
                        if hi > 255:
                            hi = 255
                        c = zb + hi * 3
                        k = 236 + ((int(nz[(oc + i) & 4095]) * 40) >> 8)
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
                    x += 1
                y += 1

        # Self-test: both kernels must match the Python versions bit for bit
        cols, rows = 5, 7
        nz = bytearray([(i * 97 + 13) & 255 for i in range(NOISE_LEN)])
        h_v = array("H", [(i * 7919) & 0xFFFF for i in range(cols * rows)])
        h_p = array("H", h_v)
        gap = array("H", [rows + 10, 4, rows + 10, 5, rows + 10])
        dfac = array("H", [200, 256, 300, 230, 280])
        ycool = array("H", [i * 9 for i in range(rows)])
        dwh = array("H", [128 - i * 5 for i in range(rows)])
        cpar = array("i", [cols, rows, rows - 1, 17, 900, -40, 2000, 1500])
        _convect_viper(cpar, (h_v, gap, dfac, ycool, dwh, nz))
        _convect_py(cpar, (h_p, gap, dfac, ycool, dwh, nz))
        zone = bytearray([0, 1, 2, 2, 2, 2, 2])
        h_v[cols + 1] = 65535  # cover the high bit of ptr16 and the > 255 clamp
        h_p[cols + 1] = 65535
        fb_v = bytearray(cols * rows * 3)
        fb_p = bytearray(cols * rows * 3)
        rpar = array("i", [cols, rows, 333])
        _render_viper(rpar, (h_v, zone, FLAME_LUT, nz, fb_v))
        _render_py(rpar, (h_p, zone, FLAME_LUT, nz, fb_p))
        if h_v != h_p or fb_v != fb_p:
            raise ValueError("fire kernel self-test mismatch")
        return _convect_viper, _render_viper, "viper"
    except Exception as e:
        print("[demo_fire] viper kernels unavailable (%s); using Python" % e)
        return _convect_py, _render_py, "python"


CONVECT, RENDER, KERNEL_NAME = _build_kernels()


async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    ctx.set_gamma(ctx.param("gamma", GAMMA))

    NUM_COLS = ctx.cols
    NUM_ROWS = ctx.rows
    ROW_SCALE = NUM_ROWS / 16.0
    COL_SCALE = NUM_COLS / 11.0

    # Height-scaled flame zones so flames reach proportionally up 16, 31, or 32 rows
    BLUE_BASE_ROWS = max(1, int(round(1.0 * ROW_SCALE)))
    TRANSITION_ROWS = max(1, int(round(1.0 * ROW_SCALE)))
    SPARK_TOP_ROWS = max(2, int(round(2.0 * ROW_SCALE)))
    FLAME_TOP_ROW = NUM_ROWS - SPARK_TOP_ROWS
    FLAME_STEPS = max(1, FLAME_TOP_ROW - 1)
    STEP_SCALE = 13.0 / FLAME_STEPS
    TRANS_END_ROW = BLUE_BASE_ROWS + TRANSITION_ROWS

    # Scaled cooling preserves cumulative heat loss (~179 units) from base to flame tips
    DECAY_MIN = 8.5 * STEP_SCALE
    DECAY_MAX = 15.5 * STEP_SCALE
    DECAY_HEIGHT_COEFF = 0.26 * STEP_SCALE * STEP_SCALE

    # Scaled horizontal draft wavelength, vertical clefts, and sparks
    DRAFT_X_DIV = 1.0 + (COL_SCALE - 1.0) * 0.65
    FLARE_CHANCE = min(0.80, 0.35 * COL_SCALE)
    GAP_MIN_ROW = max(BLUE_BASE_ROWS + TRANSITION_ROWS + 1, int(round(7.0 * ROW_SCALE)))
    GAP_MAX_ROW = min(FLAME_TOP_ROW - 2, int(round(10.0 * ROW_SCALE)))
    GAP_SPAWN_CHANCE = min(0.80, 0.45 * COL_SCALE)
    MAX_SPARKS = max(5, int(round(5.0 * COL_SCALE)))
    SPARK_VY_SCALE = 1.0 + (ROW_SCALE - 1.0) * 0.55

    # Per-row tables (fixed point) for the convection kernel
    diffuse_half = array("H", [
        int((max(0.15, 1.0 - ((y / ROW_SCALE) - 4.0) * 0.12) if (y / ROW_SCALE) >= 4.0 else 1.0) * 128.0 + 0.5)
        for y in range(NUM_ROWS)
    ])
    y_cool = array("H", [int(y * DECAY_HEIGHT_COEFF * 256.0 + 0.5) for y in range(NUM_ROWS)])
    zone = bytearray([0 if y < BLUE_BASE_ROWS else (1 if y < TRANS_END_ROW else 2) for y in range(NUM_ROWS)])

    heat = array("H", [0] * (NUM_COLS * NUM_ROWS))
    no_gap = NUM_ROWS + 10
    gap_cutoff = array("H", [no_gap] * NUM_COLS)  # row where a vertical cleft begins
    gap_frames = [0] * NUM_COLS                   # remaining frames of an active cleft
    draft_q8 = array("H", [256] * NUM_COLS)
    noise = bytearray(random.getrandbits(8) for _ in range(NOISE_LEN))
    sparks = []  # airborne embers: [x, y, vx, vy, heat]

    cpar = array("i", [NUM_COLS, NUM_ROWS, FLAME_TOP_ROW, 0, 0, 0,
                       int(DECAY_MIN * 256.0 + 0.5), int((DECAY_MAX - DECAY_MIN) * 256.0 + 0.5)])
    cbufs = (heat, gap_cutoff, draft_q8, y_cool, diffuse_half, noise)
    rpar = array("i", [NUM_COLS, NUM_ROWS, 0])
    rbufs = (heat, zone, FLAME_LUT, noise, ctx.fb)

    fb = ctx.fb
    rand = random.random
    uniform = random.uniform
    randint = random.randint
    bits = random.getrandbits
    sin = math.sin
    cos = math.cos
    convect = CONVECT
    render = RENDER
    row1 = NUM_COLS
    spark_lo = max(1, FLAME_TOP_ROW - 2) * NUM_COLS
    spark_hi = max(1, FLAME_TOP_ROW - 1) * NUM_COLS
    spark_spawn_y = float(max(1, FLAME_TOP_ROW - 1))
    col_max = NUM_COLS - 1
    start_ms = ctx.now_ms()

    ticks_diff = lumitron_run.ticks_diff
    while True:
        # Wrapped so float32 sin() keeps its precision on long runs (one tiny draft jump / 30 min)
        elapsed = (ticks_diff(ctx.now_ms(), start_ms) % 1800000) / 1000.0

        # 1. Vertical draft channels; 2. continuous hot coal feed at row 0
        t_w1 = elapsed * 2.0
        t_w2 = elapsed * 1.4
        for x in range(NUM_COLS):
            xn = x / DRAFT_X_DIV
            draft = (sin(t_w1 + xn * 1.6) + cos(t_w2 - xn * 1.2)) * 0.5
            draft_q8[x] = int(256.0 - draft * 0.28 * 256.0)
            heat[x] = int(uniform(220.0 + draft * 18.0, 255.0) * 256.0)

        # Occasional localized flare that sends a licking tongue upward
        if rand() < FLARE_CHANCE:
            fx = randint(0, col_max)
            heat[fx] = 65280
            if heat[row1 + fx] < 63488:
                heat[row1 + fx] = 63488
            if NUM_COLS >= 18:
                # Slightly wider hot core on double-resolution panels
                if fx > 0 and heat[fx - 1] < 62720:
                    heat[fx - 1] = 62720
                if fx < col_max and heat[fx + 1] < 62720:
                    heat[fx + 1] = 62720

        # 3. Gentle natural breeze sway
        sway = sin(elapsed * 1.5) * 0.35

        # 4. Flickering vertical clefts in the upper rows
        for c in range(NUM_COLS):
            if gap_frames[c] > 0:
                gap_frames[c] -= 1
                if gap_frames[c] == 0:
                    gap_cutoff[c] = no_gap
        if rand() < GAP_SPAWN_CHANCE:
            gx = randint(0, col_max)
            if gap_cutoff[gx] == no_gap:
                cut = randint(GAP_MIN_ROW, GAP_MAX_ROW)
                dur = randint(2, 6)
                gap_cutoff[gx] = cut
                gap_frames[gx] = dur
                if NUM_COLS >= 18 and gx + 1 < NUM_COLS and rand() < 0.45 and gap_cutoff[gx + 1] == no_gap:
                    gap_cutoff[gx + 1] = min(FLAME_TOP_ROW - 1, cut + 1)
                    gap_frames[gx + 1] = dur

        # 5. Heat convection (kernel), fresh noise offsets every frame
        cpar[3] = bits(NOISE_BITS)
        cpar[4] = bits(NOISE_BITS)
        cpar[5] = int(sway * 256.0)
        convect(cpar, cbufs)

        # 6. Sparks from the tips of the taller tongues
        if len(sparks) < MAX_SPARKS and rand() < 0.45:
            hot_cols = [c for c in range(NUM_COLS) if heat[spark_lo + c] > 7680 or heat[spark_hi + c] > 5120]
            if hot_cols:
                sx = random.choice(hot_cols)
                sparks.append([
                    float(sx),
                    spark_spawn_y,
                    uniform(-0.14 * COL_SCALE, 0.14 * COL_SCALE),
                    uniform(0.35 * SPARK_VY_SCALE, 0.65 * SPARK_VY_SCALE),
                    uniform(190.0, 255.0),
                ])
        alive = []
        sway_dx = sway * 0.10 * COL_SCALE
        for sp in sparks:
            sp[0] += sp[2] + sway_dx
            sp[1] += sp[3]
            sp[4] -= uniform(14.0, 22.0)
            if 0.0 <= sp[0] < NUM_COLS and sp[1] < NUM_ROWS and sp[4] > 15.0:
                alive.append(sp)
        sparks = alive

        # 7. Render heat -> sRGB framebuffer with per-pixel flicker (kernel)
        rpar[2] = bits(NOISE_BITS)
        render(rpar, rbufs)

        # 8. Flying sparks on top
        for sp in sparks:
            sx = int(round(sp[0]))
            sy = int(round(sp[1]))
            if 0 <= sx < NUM_COLS and 0 <= sy < NUM_ROWS:
                sr, sg, sb = lerp_color((255, 45, 0), (255, 215, 85), sp[4] / 255.0)
                k = uniform(0.90, 1.30)
                so = (sy * NUM_COLS + sx) * 3
                sr = int(sr * k)
                sg = int(sg * k)
                sb = int(sb * k)
                fb[so] = sr if sr < 255 else 255
                fb[so + 1] = sg if sg < 255 else 255
                fb[so + 2] = sb if sb < 255 else 255

        ctx.status("sparks %d | %s kernels" % (len(sparks), KERNEL_NAME))
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
