"""
demo_matrix.py -- Matrix digital rain (async scene on the shared runtime).

Phosphor-green falling streams with pale leading heads and fading tails.
Runs standalone (`mpremote run demo_matrix.py`, `python3 demo_matrix.py`) or as
a coordinator scene via `run(ctx)`.

Speed: drop movement / spawning stays in Python (a few dozen objects), but the
per-pixel work -- clearing, drawing every drop's head and tail (brightest drop
wins), and the random glitch shimmer -- runs in one @micropython.viper kernel on
integers (8.8 fixed point positions, precomputed reciprocals instead of
divisions, glitch randomness from a 4 KB noise table at fresh offsets every
frame). The identical pure-Python kernel is the fallback, the desktop path and
the self-test reference.

Params (ctx.params): brightness (default 0.12), gamma (default 2.2).
"""

import random
from array import array

import lumitron_run

try:
    import micropython  # noqa: F401
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

TITLE = "MATRIX DIGITAL RAIN"
BRIGHTNESS = 0.12    # sparse scene: ~0.1-0.2 A of LED current on 21x31
GAMMA = 2.2
FRAME_MS = 30        # ~33 FPS

NOISE_BITS = 12
NOISE_LEN = 1 << NOISE_BITS
GLITCH_P8 = 9        # glitch when a noise byte < 9: 9/256 = 3.5% of lit trail pixels
GLITCH_K_MIN = 333   # 1.3 * 256
GLITCH_K_SPAN = 128  # up to 1.8 * 256
MAX_DROPS_PER_COL = 4

# Tail decay LUT (64 entries of R, G, B)
_TAIL = bytearray()
for _i in range(64):
    _f = 1.0 - _i / 63.0
    _TAIL.append(int(25 * (_f ** 1.4) * _f))
    _TAIL.append(int(255 * (_f ** 1.4)))
    _TAIL.append(int(45 * (_f ** 1.4) * _f))


class Drop:
    """A single falling stream."""

    def __init__(self, g, head_y=None):
        if head_y is None:
            self.head_y = float(g.rows) + random.uniform(0.5 * g.row_scale, 4.0 * g.row_scale)
        else:
            self.head_y = float(head_y)
        self.speed = random.uniform(g.min_speed, g.max_speed)   # rows fallen per frame
        self.length = random.uniform(g.min_trail, g.max_trail)  # trail length in rows
        self.alive = True

    def update(self, dt_scale=1.0):
        self.head_y -= self.speed * dt_scale
        if (self.head_y + self.length) < 0.0:
            self.alive = False


class Geometry:
    def __init__(self, cols, rows):
        self.cols = cols
        self.rows = rows
        self.row_scale = rs = rows / 16.0
        speed_scale = 1.0 + (rs - 1.0) * 0.55
        self.head_len = 0.9 if rows <= 20 else 1.35
        self.min_speed = 0.25 * speed_scale
        self.max_speed = 0.65 * speed_scale
        self.min_trail = 5.0 * rs
        self.max_trail = 11.0 * rs
        self.spawn_gap = 3.5 * rs
        self.cooldown_min = max(10, int(round(15 * (1.0 + (rs - 1.0) * 0.15))))
        self.cooldown_max = max(30, int(round(55 * (1.0 + (rs - 1.0) * 0.10))))


# =============================================================================
# Render kernel
# par  = [cols, rows, n_drops, head_len_q8, inv_head_q16, noise_off_a, noise_off_b]
# bufs = (drops array("i"): col, head_q8, length_q8, inv_span_q16 per drop,
#         tail LUT (64 x RGB), noise, fb)
#   inv_head_q16 = (256 << 16) // head_len_q8   (head fade 0..255)
#   inv_span_q16 = (63 << 16) // (length_q8 - head_len_q8), 0 = no tail
# =============================================================================
def _render_py(par, bufs):
    cols = par[0]
    rows = par[1]
    nd = par[2]
    hl = par[3]
    inv_hl = par[4]
    oa = par[5]
    ob = par[6]
    drops, tail, nz, fb = bufs
    n3 = cols * rows * 3
    for i in range(n3):
        fb[i] = 0
    d = 0
    while d < nd:
        col = drops[d * 4]
        head = drops[d * 4 + 1]
        ln = drops[d * 4 + 2]
        inv_span = drops[d * 4 + 3]
        y0 = (head + 255) >> 8
        if y0 < 0:
            y0 = 0
        y1 = (head + ln) >> 8
        if y1 > rows - 1:
            y1 = rows - 1
        y = y0
        while y <= y1:
            dist = (y << 8) - head
            if 0 <= dist < ln:
                if dist < hl:
                    f = (dist * inv_hl) >> 16
                    r = (220 * (256 - ((f * 154) >> 8))) >> 8
                    g = 255
                    b = (220 * (256 - ((f * 179) >> 8))) >> 8
                    ok = True
                elif inv_span:
                    idx = ((dist - hl) * inv_span) >> 16
                    if idx > 63:
                        idx = 63
                    t = idx * 3
                    r = tail[t]
                    g = tail[t + 1]
                    b = tail[t + 2]
                    ok = True
                else:
                    ok = False
                if ok:
                    o = (y * cols + col) * 3
                    if g > fb[o + 1]:
                        fb[o] = r
                        fb[o + 1] = g
                        fb[o + 2] = b
            y += 1
        d += 1
    # Digital glitch / shimmer in active trails
    i = 0
    o = 0
    while o < n3:
        g = fb[o + 1]
        if g > 20 and nz[(oa + i) & 4095] < GLITCH_P8:
            k = GLITCH_K_MIN + ((nz[(ob + i) & 4095] * GLITCH_K_SPAN) >> 8)
            g = (g * k) >> 8
            fb[o + 1] = 255 if g > 255 else g
            r = ((fb[o] * k) >> 8) + 30
            fb[o] = 200 if r > 200 else r
            b = ((fb[o + 2] * k) >> 8) + 30
            fb[o + 2] = 200 if b > 200 else b
        i += 1
        o += 3


def _build_kernel():
    if not IS_MICROPYTHON:
        return _render_py, "python"
    try:
        import micropython

        @micropython.viper
        def _render_viper(par_o, bufs):
            par = ptr32(par_o)  # noqa: F821 (viper builtins)
            cols = int(par[0])
            rows = int(par[1])
            nd = int(par[2])
            hl = int(par[3])
            inv_hl = int(par[4])
            oa = int(par[5])
            ob = int(par[6])
            drops = ptr32(bufs[0])  # noqa: F821
            tail = ptr8(bufs[1])  # noqa: F821
            nz = ptr8(bufs[2])  # noqa: F821
            fb = ptr8(bufs[3])  # noqa: F821
            n3 = cols * rows * 3
            i = 0
            while i < n3:
                fb[i] = 0
                i += 1
            d = 0
            while d < nd:
                col = int(drops[d * 4])
                head = int(drops[d * 4 + 1])
                ln = int(drops[d * 4 + 2])
                inv_span = int(drops[d * 4 + 3])
                y0 = (head + 255) >> 8
                if y0 < 0:
                    y0 = 0
                y1 = (head + ln) >> 8
                if y1 > rows - 1:
                    y1 = rows - 1
                y = y0
                while y <= y1:
                    dist = (y << 8) - head
                    if dist >= 0:
                        if dist < ln:
                            ok = 0
                            r = 0
                            g = 0
                            b = 0
                            if dist < hl:
                                f = (dist * inv_hl) >> 16
                                r = (220 * (256 - ((f * 154) >> 8))) >> 8
                                g = 255
                                b = (220 * (256 - ((f * 179) >> 8))) >> 8
                                ok = 1
                            elif inv_span != 0:
                                idx = ((dist - hl) * inv_span) >> 16
                                if idx > 63:
                                    idx = 63
                                t = idx * 3
                                r = int(tail[t])
                                g = int(tail[t + 1])
                                b = int(tail[t + 2])
                                ok = 1
                            if ok != 0:
                                o = (y * cols + col) * 3
                                if g > int(fb[o + 1]):
                                    fb[o] = r
                                    fb[o + 1] = g
                                    fb[o + 2] = b
                    y += 1
                d += 1
            i = 0
            o = 0
            while o < n3:
                g = int(fb[o + 1])
                if g > 20:
                    if int(nz[(oa + i) & 4095]) < 9:
                        k = 333 + ((int(nz[(ob + i) & 4095]) * 128) >> 8)
                        g = (g * k) >> 8
                        if g > 255:
                            g = 255
                        fb[o + 1] = g
                        r = ((int(fb[o]) * k) >> 8) + 30
                        if r > 200:
                            r = 200
                        fb[o] = r
                        b = ((int(fb[o + 2]) * k) >> 8) + 30
                        if b > 200:
                            b = 200
                        fb[o + 2] = b
                i += 1
                o += 3

        # Self-test against the Python kernel: heads, tails, overlaps, off-panel drops, glitches
        cols, rows = 4, 12
        nz = bytearray([(i * 61 + 7) & 255 for i in range(NOISE_LEN)])
        for i in range(0, NOISE_LEN, 5):
            nz[i] = 3  # plenty of glitches
        drops = array("i", [
            0, 2600, 1800, (63 << 16) // (1800 - 300),
            0, 1300, 900, (63 << 16) // (900 - 300),
            2, -200, 1500, (63 << 16) // (1500 - 300),
            3, 3000, 1000, 0,
        ])
        par = array("i", [cols, rows, 4, 300, (256 << 16) // 300, 11, 222])
        fb_v = bytearray(cols * rows * 3)
        fb_p = bytearray(cols * rows * 3)
        _render_viper(par, (drops, _TAIL, nz, fb_v))
        _render_py(par, (drops, _TAIL, nz, fb_p))
        if fb_v != fb_p:
            raise ValueError("matrix kernel self-test mismatch")
        return _render_viper, "viper"
    except Exception as e:
        print("[demo_matrix] viper kernel unavailable (%s); using Python" % e)
        return _render_py, "python"


RENDER, KERNEL_NAME = _build_kernel()


async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    ctx.set_gamma(ctx.param("gamma", GAMMA))
    g = Geometry(ctx.cols, ctx.rows)
    cols = g.cols
    rows = g.rows

    column_drops = [[] for _ in range(cols)]
    spawn_cooldown = [random.randint(0, 25) for _ in range(cols)]
    for col in range(cols):
        if random.random() < 0.75:
            head = random.uniform(2.0 * g.row_scale, float(rows) + 3.0 * g.row_scale)
            column_drops[col].append(Drop(g, head_y=head))
            # On double-height panels, occasionally seed a second lower drop for depth
            if g.row_scale > 1.3 and head > rows * 0.65 and random.random() < 0.40:
                column_drops[col].append(Drop(g, head_y=random.uniform(1.0, rows * 0.42)))

    rand = random.random
    bits = random.getrandbits
    spawn_threshold = rows - g.spawn_gap
    hl_q8 = int(g.head_len * 256.0 + 0.5)
    max_drops = cols * MAX_DROPS_PER_COL
    drops_arr = array("i", [0] * (max_drops * 4))
    noise = bytearray(random.getrandbits(8) for _ in range(NOISE_LEN))
    par = array("i", [cols, rows, 0, hl_q8, (256 << 16) // hl_q8, 0, 0])
    bufs = (drops_arr, _TAIL, noise, ctx.fb)
    render = RENDER
    ticks_diff = lumitron_run.ticks_diff
    inv_fms = 1.0 / FRAME_MS
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = ticks_diff(now, last_ms)
        last_ms = now
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        dt_scale = dt_ms * inv_fms
        if dt_scale < 0.25:
            dt_scale = 0.25
        elif dt_scale > 3.0:
            dt_scale = 3.0

        # 1. Spawn and advance drops per column; pack them for the kernel
        n = 0
        for col in range(cols):
            cd = column_drops[col]
            highest = -999.0
            w = 0
            for d in cd:
                d.update(dt_scale)
                if d.alive:
                    cd[w] = d
                    w += 1
                    if d.head_y > highest:
                        highest = d.head_y
            if w < len(cd):
                del cd[w:]
            if highest < spawn_threshold:
                if spawn_cooldown[col] <= 0:
                    if rand() < 0.40:
                        cd.append(Drop(g))
                        spawn_cooldown[col] = random.randint(g.cooldown_min, g.cooldown_max)
                else:
                    spawn_cooldown[col] -= 1
            for d in cd:
                if n < max_drops:
                    ln = int(d.length * 256.0)
                    span = ln - hl_q8
                    o = n * 4
                    drops_arr[o] = col
                    drops_arr[o + 1] = int(d.head_y * 256.0)
                    drops_arr[o + 2] = ln
                    drops_arr[o + 3] = (63 << 16) // span if span > 0 else 0
                    n += 1

        # 2. Render (kernel): clear, heads + tails (brightest wins), glitch shimmer
        par[2] = n
        par[5] = bits(NOISE_BITS)
        par[6] = bits(NOISE_BITS)
        render(par, bufs)

        ctx.status("drops %d | %s kernel" % (n, KERNEL_NAME))
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
