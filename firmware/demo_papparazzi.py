"""demo_papparazzi.py -- Paparazzi Camera Flash Scrum (coordinator scene)."""

import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "PAPARAZZI"
BRIGHTNESS = 0.28
FRAME_MS = 25

_DECAY_POW = 2.4
_BURST_CHANCE = 0.28
_FRENZY_INTERVAL_S = 6.0
_FRENZY_DURATION_S = 1.8
_HDR_CORE = 220.0
_HDR_BIG = 255.0

# 4 flash tone palettes, 5 RGB colors each (15 bytes per palette)
_PALETTES = {
    "xenon": (
        b"\xff\xff\xff"  # Pure Xenon White
        b"\xeb\xf5\xff"  # Ice Cool White
        b"\xff\xfa\xf0"  # Soft Daylight White
        b"\xff\xf2\xe1"  # Warm Tungsten Strobe
        b"\xf0\xfa\xff"  # Diamond Blue-White
    ),
    "warm": (
        b"\xff\xeb\xbe"  # Warm Incandescent
        b"\xff\xdc\xa0"  # Golden Flashbulb
        b"\xff\xf4\xd7"  # Soft Tungsten
        b"\xff\xcd\x87"  # Vintage Amber
        b"\xff\xf8\xe6"  # Warm Daylight
    ),
    "cool": (
        b"\xeb\xf8\xff"  # Crisp Xenon
        b"\xcd\xeb\xff"  # Ice Blue
        b"\xff\xff\xff"  # Pure White
        b"\xb9\xe1\xff"  # Arctic Flash
        b"\xf0\xfc\xff"  # Diamond Mist
    ),
    "gala": (
        b"\xff\xff\xff"  # Pure Xenon White
        b"\xff\x96\xeb"  # Neon Magenta Gel
        b"\x8c\xf0\xff"  # Electric Cyan Gel
        b"\xff\xdc\x82"  # Gold Spotlight Gel
        b"\xc3\xa5\xff"  # Violet Gel
    ),
}

_BLOOM_STR = {
    "pinpoint": 0.0,
    "normal": 0.22,
    "studio": 0.38,
}

# Spatial optical bloom kernels: (dx, dy, relative_weight)
_BLOOM_NORM_HI = (
    (0, 1, 1.0), (0, -1, 1.0), (1, 0, 1.0), (-1, 0, 1.0),
    (1, 1, 0.55), (-1, 1, 0.55), (1, -1, 0.55), (-1, -1, 0.55),
    (0, 2, 0.30), (0, -2, 0.30), (2, 0, 0.30), (-2, 0, 0.30),
)
_BLOOM_BIG_HI = (
    (0, 1, 1.75), (0, -1, 1.75), (1, 0, 1.75), (-1, 0, 1.75),
    (1, 1, 1.15), (-1, 1, 1.15), (1, -1, 1.15), (-1, -1, 1.15),
    (0, 2, 0.75), (0, -2, 0.75), (2, 0, 0.75), (-2, 0, 0.75),
    (2, 1, 0.38), (-2, 1, 0.38), (2, -1, 0.38), (-2, -1, 0.38),
    (1, 2, 0.38), (-1, 2, 0.38), (1, -2, 0.38), (-1, -2, 0.38),
    (0, 3, 0.28), (0, -3, 0.28), (3, 0, 0.28), (-3, 0, 0.28),
)
_BLOOM_NORM_LO = (
    (0, 1, 1.0), (0, -1, 1.0), (1, 0, 1.0), (-1, 0, 1.0),
)
_BLOOM_BIG_LO = (
    (0, 1, 1.6), (0, -1, 1.6), (1, 0, 1.6), (-1, 0, 1.6),
    (1, 1, 0.72), (-1, 1, 0.72), (1, -1, 0.72), (-1, -1, 0.72),
)


def _render_frame(
    flashes, frame_r, frame_g, frame_b, touched, prev_lit, fb,
    cols, rows, bloom_str, bloom_norm, bloom_big,
):
    curr_lit = []
    hdr = []
    do_bloom = bloom_str > 0.0

    for f in flashes:
        age = f[2]
        dur = f[3]
        if age >= dur:
            continue
        iv = (1.0 - age / dur) ** _DECAY_POW
        if iv <= 0.002:
            continue

        fx = f[0]
        fy = f[1]
        is_big = f[4]
        r0 = f[5]
        g0 = f[6]
        b0 = f[7]

        cr = r0 * iv
        cg = g0 * iv
        cb = b0 * iv

        c_idx = fy * cols + fx
        if not touched[c_idx]:
            touched[c_idx] = 1
            curr_lit.append(c_idx)
        frame_r[c_idx] += cr
        frame_g[c_idx] += cg
        frame_b[c_idx] += cb

        if iv > 0.14:
            hs = (iv * iv) * ((_HDR_BIG if is_big else _HDR_CORE) / 255.0)
            hdr.append((c_idx, int(r0 * hs), int(g0 * hs), int(b0 * hs)))

        if do_bloom:
            sr = cr * bloom_str
            sg = cg * bloom_str
            sb = cb * bloom_str
            kernel = bloom_big if is_big else bloom_norm
            for dx, dy, w in kernel:
                nx = fx + dx
                ny = fy + dy
                if 0 <= nx < cols and 0 <= ny < rows:
                    n_idx = ny * cols + nx
                    if not touched[n_idx]:
                        touched[n_idx] = 1
                        curr_lit.append(n_idx)
                    frame_r[n_idx] += sr * w
                    frame_g[n_idx] += sg * w
                    frame_b[n_idx] += sb * w

    for p_idx in prev_lit:
        if not touched[p_idx]:
            o = p_idx * 3
            fb[o] = 0
            fb[o + 1] = 0
            fb[o + 2] = 0

    for p_idx in curr_lit:
        rv = int(frame_r[p_idx] + 0.5)
        gv = int(frame_g[p_idx] + 0.5)
        bv = int(frame_b[p_idx] + 0.5)
        o = p_idx * 3
        fb[o] = 255 if rv > 255 else rv
        fb[o + 1] = 255 if gv > 255 else gv
        fb[o + 2] = 255 if bv > 255 else bv
        frame_r[p_idx] = 0.0
        frame_g[p_idx] = 0.0
        frame_b[p_idx] = 0.0
        touched[p_idx] = 0

    return curr_lit, hdr


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    n = ctx.n
    fb = ctx.fb

    area_scale = n / 176.0
    is_hi_res = cols >= 18 or rows >= 24
    density_scale = 1.0 + (area_scale - 1.0) * 0.45
    max_bursts = max(3, int(round(3.0 * density_scale)))
    frenzy_bursts = 4 if is_hi_res else 2
    burst_jitter = (-2, -1, 0, 0, 1, 2) if is_hi_res else (-1, 0, 0, 1)
    bloom_norm = _BLOOM_NORM_HI if is_hi_res else _BLOOM_NORM_LO
    bloom_big = _BLOOM_BIG_HI if is_hi_res else _BLOOM_BIG_LO

    frame_r = array("f", [0.0] * n)
    frame_g = array("f", [0.0] * n)
    frame_b = array("f", [0.0] * n)
    touched = bytearray(n)
    prev_lit = []

    flashes = []  # [x, y, age_ms, dur_ms, is_big, r, g, b]
    bursts = []   # [x, y, shots_left, delay_ms, r, g, b]

    def _pick_color(pal):
        o = random.randint(0, 4) * 3
        return pal[o], pal[o + 1], pal[o + 2]

    def _spawn_burst(pal):
        r, g, b = _pick_color(pal)
        bursts.append([
            random.randint(0, cols - 1),
            random.randint(0, rows - 1),
            random.randint(3, 5),
            0.0,
            r, g, b,
        ])

    # Pre-seed active flashes so frame 0 is immediately unmistakable
    pal0 = _PALETTES.get(ctx.param("palette", "xenon"), _PALETTES["xenon"])
    seed_count = 5 if is_hi_res else 3
    for i in range(seed_count):
        r, g, b = _pick_color(pal0)
        dur = float(random.randint(80, 135))
        age = float(i * 14)
        flashes.append([
            random.randint(0, cols - 1),
            random.randint(0, rows - 1),
            age, dur, i == 0, r, g, b,
        ])

    next_solo_ms = 25.0
    frenzy_timer_s = 0.0
    is_in_frenzy = False
    frenzy_left_s = 0.0
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0:
            dt_ms = FRAME_MS
        elif dt_ms > 100:
            dt_ms = 100

        mode = ctx.param("mode", "red_carpet")
        bloom_str = _BLOOM_STR.get(ctx.param("bloom", "normal"), 0.22)
        pal = _PALETTES.get(ctx.param("palette", "xenon"), _PALETTES["xenon"])
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.5:
            speed = 0.5
        elif speed > 2.5:
            speed = 2.5

        dt_sim_ms = dt_ms * speed
        dt_sim_s = dt_sim_ms * 0.001

        if mode == "motor_bursts":
            mode_rate = 1.2
        elif mode == "frenzy":
            mode_rate = 2.0
        else:
            mode_rate = 1.0
        rate_mul = mode_rate * density_scale

        # 1. Advance active flashes and prune expired
        i = 0
        while i < len(flashes):
            f = flashes[i]
            f[2] += dt_sim_ms
            if f[2] >= f[3]:
                flashes[i] = flashes[-1]
                flashes.pop()
            else:
                i += 1

        # 2. Advance motor-drive burst photographers
        i = 0
        while i < len(bursts):
            b = bursts[i]
            b[3] -= dt_sim_ms
            if b[3] <= 0.0:
                jx = b[0] + random.choice(burst_jitter)
                jy = b[1] + random.choice(burst_jitter)
                if jx < 0:
                    jx = 0
                elif jx >= cols:
                    jx = cols - 1
                if jy < 0:
                    jy = 0
                elif jy >= rows:
                    jy = rows - 1
                flashes.append([
                    jx, jy, 0.0, float(random.randint(65, 135)), False,
                    b[4], b[5], b[6],
                ])
                b[2] -= 1
                if b[2] <= 0:
                    bursts[i] = bursts[-1]
                    bursts.pop()
                    continue
                b[3] = float(random.randint(75, 115))
            i += 1

        # 3. Manage frenzy surges
        if mode == "red_carpet":
            frenzy_timer_s += dt_sim_s
            if not is_in_frenzy and frenzy_timer_s >= _FRENZY_INTERVAL_S:
                is_in_frenzy = True
                frenzy_left_s = _FRENZY_DURATION_S
                frenzy_timer_s = 0.0
                for _ in range(frenzy_bursts):
                    _spawn_burst(pal)
            if is_in_frenzy:
                frenzy_left_s -= dt_sim_s
                if frenzy_left_s <= 0.0:
                    is_in_frenzy = False
        elif mode == "frenzy":
            is_in_frenzy = True
        else:
            is_in_frenzy = False

        # 4. Spawn solo flashes and occasional bursts
        next_solo_ms -= dt_sim_ms
        if next_solo_ms <= 0.0:
            r, g, b = _pick_color(pal)
            flashes.append([
                random.randint(0, cols - 1),
                random.randint(0, rows - 1),
                0.0,
                float(random.randint(65, 135)),
                random.random() < 0.12,
                r, g, b,
            ])
            if mode in ("red_carpet", "motor_bursts", "frenzy") and random.random() < _BURST_CHANCE:
                if len(bursts) < max_bursts:
                    _spawn_burst(pal)

            if is_in_frenzy:
                base_delay = random.randint(15, 45)
            elif mode == "motor_bursts":
                base_delay = random.randint(40, 110)
            else:
                base_delay = random.randint(65, 210)
            next_solo_ms = max(8.0, base_delay / max(0.2, rate_mul))

        # 5. Render sparse flashes + optical bloom + HDR cores
        prev_lit, hdr = _render_frame(
            flashes, frame_r, frame_g, frame_b, touched, prev_lit, fb,
            cols, rows, bloom_str, bloom_norm, bloom_big,
        )
        ctx.out.hdr = hdr if hdr else None

        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
