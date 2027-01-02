"""demo_falling.py -- Falling Sand Cellular Automaton (coordinator scene)."""

import random
from array import array

import lumitron_out
import lumitron_run

TITLE = "FALLING SAND"
BRIGHTNESS = 0.09
FRAME_MS = 25

# 8 harmonious palettes packed as flat RGB bytes (27 colors = 81 bytes).
# Each entry in _PAL_META is (color_offset, num_colors).
_PAL_RGB = bytes((
    # 0: Sunset Dunes (3)
    245, 175, 45,   30, 200, 190,   235, 85, 110,
    # 1: Bioluminescent Quartz (3)
    35, 175, 245,   170, 70, 230,   40, 220, 140,
    # 2: Nordic Prism (4)
    56, 217, 169,   77, 171, 247,   151, 117, 250,  247, 131, 172,
    # 3: Zen Garden (3)
    247, 131, 172,  105, 219, 124,  255, 224, 102,
    # 4: Autumn Hearth (3)
    232, 89, 12,    250, 176, 5,    190, 75, 219,
    # 5: Cyberpunk Neon (4)
    247, 37, 133,   114, 9, 183,    67, 97, 238,    76, 201, 240,
    # 6: Pastel Meadow (4)
    255, 160, 122,  152, 251, 152,  135, 206, 235,  215, 160, 235,
    # 7: Desert Oasis (3)
    224, 90, 71,    32, 178, 170,   230, 184, 0,
))
_PAL_META = (
    (0, 3), (3, 3), (6, 4), (10, 3),
    (13, 3), (16, 4), (20, 4), (24, 3),
)
_PAL_MAP = {
    "sunset": 0, "quartz": 1, "nordic": 2, "zen": 3,
    "hearth": 4, "cyberpunk": 5, "meadow": 6, "oasis": 7,
}
_MODES = ("depth_piles", "horizontal_layers", "simultaneous_piles")
_DRAINS = ("hourglass", "trapdoor", "dissolve")

# 4 quartz mineral variants: (scale_q8, dr, dg, db)
_VARIANTS = (
    (236, -4, -2, 4),
    (248, 3, -3, -2),
    (264, -2, 4, -2),
    (276, 5, 3, -4),
)

_FULL_HOLD_S = 1.6
_PHYS_HZ = 20.0


def _scale_col(c_ref, cols):
    if cols <= 1:
        return 0
    v = int(c_ref * (cols - 1) / 10.0 + 0.5)
    return 0 if v < 0 else (cols - 1 if v >= cols else v)


def _build_pal_lut(pal_idx, pal_lut):
    """Fill 48-byte RGB LUT: 4 color slots x 4 mineral variants x 3 bytes."""
    off0, count = _PAL_META[pal_idx]
    for slot in range(4):
        base = (off0 + (slot % count)) * 3
        br = _PAL_RGB[base]
        bg = _PAL_RGB[base + 1]
        bb = _PAL_RGB[base + 2]
        for v in range(4):
            sq, dr, dg, db = _VARIANTS[v]
            r = ((br * sq) >> 8) + dr
            g = ((bg * sq) >> 8) + dg
            b = ((bb * sq) >> 8) + db
            o = (slot * 4 + v) * 3
            pal_lut[o] = 0 if r < 0 else (255 if r > 255 else r)
            pal_lut[o + 1] = 0 if g < 0 else (255 if g > 255 else g)
            pal_lut[o + 2] = 0 if b < 0 else (255 if b > 255 else b)
    return count


def _shuffle(lst):
    for i in range(len(lst) - 1, 0, -1):
        j = random.randint(0, i)
        lst[i], lst[j] = lst[j], lst[i]


class _FallingSim:
    def __init__(self, cols, rows, mode_param, pal_param, drain_param):
        self.cols = cols
        self.rows = rows
        self.n = cols * rows
        self.hi_res = (cols >= 20 and rows >= 28) or (cols * rows >= 400)
        self.area_scale = self.n / 176.0
        self.row_scale = rows / 16.0
        self.drop_interval = 1 if self.hi_res else 2
        self.drops_per_emit = 2 if self.hi_res else 1

        offs = [0]
        for d in range(1, cols):
            offs.append(d)
            offs.append(-d)
        self.spawn_offsets = tuple(offs)
        self._col_order = list(range(cols))

        half_w = max(1.0, (cols - 1) * 0.5)
        self.trapdoor_lags = tuple(
            ((abs(x - half_w) / half_w) ** 2) * 0.14 for x in range(cols)
        )
        self.trapdoor_accel = rows * 2.4

        self.pal_lut = bytearray(48)
        self.prev_buf = bytearray(self.n * 3)
        self.curr_buf = bytearray(self.n * 3)
        self.trail_rgb = bytearray(self.n * 3)
        self.trail_mark = bytearray(self.n)
        self._active_trails = []
        self._shimmer = []

        # Reusable grids (4 layers max)
        self._grids = [bytearray(self.n) for _ in range(4)]

        self.mode_param = mode_param
        self.pal_param = pal_param
        self.drain_param = drain_param

        self.pal_idx = _PAL_MAP.get(pal_param, random.randint(0, len(_PAL_META) - 1))
        self.mode_idx = _MODES.index(mode_param) if mode_param in _MODES else random.randint(0, len(_MODES) - 1)
        self.drain_idx = _DRAINS.index(drain_param) if drain_param in _DRAINS else random.randint(0, len(_DRAINS) - 1)

        self.reset(advance=False)

    def _clear_trails(self):
        tr = self.trail_rgb
        tm = self.trail_mark
        for p in self._active_trails:
            o = p * 3
            tr[o] = 0
            tr[o + 1] = 0
            tr[o + 2] = 0
            tm[p] = 0
        self._active_trails = []

    def apply_palette(self, pal_idx):
        self.pal_idx = pal_idx
        self.num_layers = _build_pal_lut(pal_idx, self.pal_lut)
        cols = self.cols
        if self.num_layers == 4:
            self.emitter_cols = tuple(_scale_col(c, cols) for c in (1, 4, 7, 10))
            self.depth_spouts = tuple(_scale_col(c, cols) for c in (2, 8, 4, 7))
            self.strata_spouts = tuple(_scale_col(c, cols) for c in (3, 7, 4, 8))
        else:
            self.emitter_cols = tuple(_scale_col(c, cols) for c in (1, 5, 9))
            self.depth_spouts = tuple(_scale_col(c, cols) for c in (2, 8, 5))
            self.strata_spouts = tuple(_scale_col(c, cols) for c in (4, 7, 3))

    def reset(self, advance=True):
        if advance:
            if self.pal_param in _PAL_MAP:
                self.pal_idx = _PAL_MAP[self.pal_param]
            else:
                self.pal_idx = (self.pal_idx + 1) % len(_PAL_META)

            if self.mode_param in _MODES:
                self.mode_idx = _MODES.index(self.mode_param)
            else:
                self.mode_idx = (self.mode_idx + 1) % len(_MODES)

            if self.drain_param in _DRAINS:
                self.drain_idx = _DRAINS.index(self.drain_param)
            else:
                self.drain_idx = (self.drain_idx + 1) % len(_DRAINS)

        self.sim_mode = _MODES[self.mode_idx]
        self.drain_mode = _DRAINS[self.drain_idx]
        self.apply_palette(self.pal_idx)

        n = self.n
        zero = bytes(n)
        if self.sim_mode == "depth_piles":
            for lid in range(self.num_layers):
                self._grids[lid][:] = zero
        else:
            self._grids[0][:] = zero

        self._clear_trails()
        self._shimmer = []
        self.layer_drops = [0, 0, 0, 0]
        self._drop_seq = 0
        self.frame_count = 0
        self.state = 0  # 0=FALLING, 1=FULL_PAUSE, 2=DRAINING
        self.pause_t = 0.0
        self.drain_ticks = 0
        self.trapdoor_buf = None
        self.trapdoor_t = 0.0

    def count_sand(self):
        n = self.n
        if self.sim_mode == "depth_piles":
            grids = self._grids
            nl = self.num_layers
            c = 0
            for p in range(n):
                for lid in range(nl - 1, -1, -1):
                    if grids[lid][p]:
                        c += 1
                        break
            return c
        g = self._grids[0]
        c = 0
        for p in range(n):
            if g[p]:
                c += 1
        return c

    def is_full(self):
        if self.sim_mode != "depth_piles":
            return 0 not in self._grids[0]
        grids = self._grids
        nl = self.num_layers
        for p in range(self.n):
            ok = False
            for lid in range(nl - 1, -1, -1):
                if grids[lid][p]:
                    ok = True
                    break
            if not ok:
                return False
        return True

    def _spawn(self, g, lid, target_col):
        cols = self.cols
        top_off = (self.rows - 1) * cols
        for off in self.spawn_offsets:
            c = target_col + off
            if 0 <= c < cols and g[top_off + c] == 0:
                v = random.randint(0, 3)
                g[top_off + c] = (lid + 1) | (v << 3) | 32
                self.layer_drops[lid] += 1
                return

    def emit_grains(self):
        mode = self.sim_mode
        cols = self.cols
        n = self.n
        hi = self.hi_res
        jit_max = 2 if hi else 1
        fc = self.frame_count

        if mode == "depth_piles":
            start_th = cols * 2
            ramp1 = max(8, int(8 * self.area_scale + 0.5))
            ramp2 = max(18, int(18 * self.area_scale + 0.5))
            jit_p = 0.40 if hi else 0.25
            for lid in range(self.num_layers):
                spout = self.depth_spouts[lid]
                curr = self.layer_drops[lid]
                if curr >= n:
                    continue
                if lid == 0:
                    if fc % self.drop_interval == 0:
                        g = self._grids[0]
                        for _ in range(self.drops_per_emit):
                            tc = spout
                            if random.random() < jit_p:
                                t = spout + random.randint(-jit_max, jit_max)
                                if 0 <= t < cols:
                                    tc = t
                            self._spawn(g, 0, tc)
                elif self.layer_drops[lid - 1] >= start_th:
                    if hi:
                        if curr < ramp1:
                            iv, dr = 3, 1
                        elif curr < ramp2:
                            iv, dr = 2, 1
                        else:
                            iv, dr = 1, self.drops_per_emit
                    else:
                        if curr < ramp1:
                            iv, dr = 6, 1
                        elif curr < ramp2:
                            iv, dr = 4, 1
                        else:
                            iv, dr = 2, 1
                    if fc % iv == 0:
                        g = self._grids[lid]
                        for _ in range(dr):
                            tc = spout
                            if random.random() < jit_p:
                                t = spout + random.randint(-jit_max, jit_max)
                                if 0 <= t < cols:
                                    tc = t
                            self._spawn(g, lid, tc)

        elif mode == "horizontal_layers":
            if fc % self.drop_interval != 0:
                return
            nl = self.num_layers
            quota = n // nl
            overlap = int(quota * 0.55)
            jit_p = 0.45 if hi else 0.35
            g = self._grids[0]
            drops = self.layer_drops
            for _ in range(self.drops_per_emit):
                active = []
                for i in range(nl):
                    if i == 0:
                        if drops[0] < quota:
                            active.append(0)
                    elif drops[i - 1] >= overlap:
                        if i < nl - 1:
                            if drops[i] < quota:
                                active.append(i)
                        else:
                            active.append(i)
                if not active:
                    active.append(nl - 1)
                lid = active[self._drop_seq % len(active)]
                self._drop_seq += 1
                tc = self.strata_spouts[lid]
                if random.random() < jit_p:
                    tc += random.randint(-jit_max, jit_max)
                    if tc < 0:
                        tc = 0
                    elif tc >= cols:
                        tc = cols - 1
                self._spawn(g, lid, tc)

        else:  # simultaneous_piles
            if fc % self.drop_interval != 0:
                return
            nl = self.num_layers
            jit_p = 0.35 if hi else 0.20
            g = self._grids[0]
            for _ in range(self.drops_per_emit):
                lid = self._drop_seq % nl
                self._drop_seq += 1
                tc = self.emitter_cols[lid]
                if random.random() < jit_p:
                    t = tc + random.randint(-jit_max, jit_max)
                    if 0 <= t < cols:
                        tc = t
                self._spawn(g, lid, tc)

    def _update_grid(self, g, do_trails):
        cols = self.cols
        rows = self.rows
        last_col = cols - 1
        last_row = rows - 1
        order = self._col_order
        pal = self.pal_lut
        tr = self.trail_rgb
        tm = self.trail_mark
        act = self._active_trails

        for y in range(1, rows):
            _shuffle(order)
            row_off = y * cols
            below_off = row_off - cols
            above_off = row_off + cols if y < last_row else -1

            for x in order:
                p = row_off + x
                cell = g[p]
                if cell == 0:
                    continue

                pb = below_off + x
                if g[pb] == 0:
                    g[pb] = (cell & 31) | 32
                    g[p] = 0
                    if do_trails and (above_off < 0 or g[above_off + x] == 0):
                        po = (((cell & 7) - 1) * 4 + ((cell >> 3) & 3)) * 3
                        to = p * 3
                        tr[to] = (pal[po] * 90) >> 8
                        tr[to + 1] = (pal[po + 1] * 90) >> 8
                        tr[to + 2] = (pal[po + 2] * 90) >> 8
                        if not tm[p]:
                            tm[p] = 1
                            act.append(p)
                    continue

                can_l = x > 0 and g[pb - 1] == 0
                can_r = x < last_col and g[pb + 1] == 0
                if can_l or can_r:
                    if can_l and can_r:
                        dst = pb - 1 if random.random() < 0.5 else pb + 1
                    elif can_l:
                        dst = pb - 1
                    else:
                        dst = pb + 1
                    g[dst] = (cell & 31) | 32
                    g[p] = 0
                    if do_trails and (above_off < 0 or g[above_off + x] == 0):
                        po = (((cell & 7) - 1) * 4 + ((cell >> 3) & 3)) * 3
                        to = p * 3
                        tr[to] = pal[po] >> 2
                        tr[to + 1] = pal[po + 1] >> 2
                        tr[to + 2] = pal[po + 2] >> 2
                        if not tm[p]:
                            tm[p] = 1
                            act.append(p)
                elif cell & 32:
                    g[p] = cell & ~32

    def update_physics(self, do_fx=True):
        if self.sim_mode == "depth_piles":
            for lid in range(self.num_layers):
                if self.layer_drops[lid]:
                    self._update_grid(self._grids[lid], do_fx)
        else:
            self._update_grid(self._grids[0], do_fx)

        if not do_fx:
            return

        # Fade active motion trails
        if self._active_trails:
            tr = self.trail_rgb
            tm = self.trail_mark
            nxt = []
            for p in self._active_trails:
                o = p * 3
                nr = tr[o] >> 1
                ng = tr[o + 1] >> 1
                nb = tr[o + 2] >> 1
                tr[o] = nr
                tr[o + 1] = ng
                tr[o + 2] = nb
                if nr or ng or nb:
                    nxt.append(p)
                else:
                    tm[p] = 0
            self._active_trails = nxt

        # Decay existing quartz twinkles
        if self._shimmer:
            grids = self._grids
            nxt = []
            for code in self._shimmer:
                lid = code >> 12
                p = code & 4095
                cell = grids[lid][p]
                if cell >= 64:
                    cell -= 64
                    grids[lid][p] = cell
                    if cell >= 64:
                        nxt.append(code)
            self._shimmer = nxt

        # Spawn new ambient quartz twinkles on resting grains
        tries = max(2, int(2 * self.area_scale + 0.5))
        n = self.n
        grids = self._grids
        if self.sim_mode == "depth_piles":
            nl = self.num_layers
            for _ in range(tries):
                p = random.randint(0, n - 1)
                for lid in range(nl - 1, -1, -1):
                    cell = grids[lid][p]
                    if cell:
                        if (cell & 32) == 0 and cell < 64 and random.random() < 0.35:
                            grids[lid][p] = cell | (random.randint(2, 3) << 6)
                            self._shimmer.append((lid << 12) | p)
                        break
        else:
            g = grids[0]
            for _ in range(tries):
                p = random.randint(0, n - 1)
                cell = g[p]
                if cell and (cell & 32) == 0 and cell < 64 and random.random() < 0.35:
                    g[p] = cell | (random.randint(2, 3) << 6)
                    self._shimmer.append(p)

    def step_drain(self):
        self.drain_ticks += 1
        cols = self.cols
        nl = self.num_layers if self.sim_mode == "depth_piles" else 1
        grids = self._grids

        if self.drain_mode == "hourglass":
            phase1 = int(35 * self.row_scale + 0.5)
            hi = self.hi_res
            for lid in range(nl):
                g = grids[lid]
                for hx in self.emitter_cols:
                    g[hx] = 0
                    if hi and hx + 1 < cols:
                        g[hx + 1] = 0
            if self.drain_ticks > phase1:
                for lid in range(nl):
                    g = grids[lid]
                    for x in range(cols):
                        g[x] = 0
            self.update_physics(True)
            if self.count_sand() == 0:
                self.reset(advance=True)

        elif self.drain_mode == "dissolve":
            picks = max(6, int(6 * self.area_scale + 0.5))
            n = self.n
            for _ in range(picks):
                p = random.randint(0, n - 1)
                for lid in range(nl):
                    grids[lid][p] = 0
            rem = self.count_sand()
            if 0 < rem <= cols * 2:
                limit = 4 if self.hi_res else 2
                removed = 0
                for p in range(n):
                    for lid in range(nl):
                        if grids[lid][p]:
                            grids[lid][p] = 0
                            removed += 1
                    if removed >= limit:
                        break
                rem = self.count_sand()
            if rem == 0:
                self.reset(advance=True)

    def step_physics(self):
        self.frame_count += 1
        if self.state == 0:
            self.emit_grains()
            self.update_physics(True)
            if sum(self.layer_drops) >= self.n and self.is_full():
                self.state = 1
                self.pause_t = 0.0
        elif self.state == 2 and self.drain_mode != "trapdoor":
            self.step_drain()

    def prewarm(self):
        target = (self.n * 42) // 100
        max_steps = 220
        for step in range(max_steps):
            self.frame_count += 1
            self.emit_grains()
            self.update_physics(do_fx=(step >= max_steps - 8))
            if step >= 40 and (step & 7) == 0 and self.count_sand() >= target:
                # Run a few extra ticks with FX so trails/twinkles are live on frame 0
                for _ in range(6):
                    self.frame_count += 1
                    self.emit_grains()
                    self.update_physics(True)
                break

    def render_to_buf(self, buf):
        """Render current state into RGB bytearray `buf`; return HDR highlight list."""
        cols = self.cols
        rows = self.rows
        pal = self.pal_lut
        tr = self.trail_rgb
        is_depth = self.sim_mode == "depth_piles"
        is_pause = self.state == 1
        hdr = []
        fall_hdr = 0

        sweep_y = -10.0
        sweep_r = 2.6 if self.hi_res else 1.6
        if is_pause:
            phase = min(1.0, self.pause_t / _FULL_HOLD_S)
            sweep_y = (1.0 - phase) * (rows + 2) - 1.0

        grids = self._grids
        nl = self.num_layers
        inv_lm = 1.0 / max(1, nl - 1) if is_depth else 0.0
        g0 = grids[0]

        p = 0
        off = 0
        for y in range(rows):
            pboost = 1.0
            sweep_crest = False
            if is_pause:
                dist = abs(y - sweep_y)
                if dist < sweep_r:
                    pboost = 1.0 + 0.45 * (1.0 - dist / sweep_r)
                    sweep_crest = dist < 0.85

            for _ in range(cols):
                cell = 0
                df = 1.0
                if is_depth:
                    for lid in range(nl - 1, -1, -1):
                        c = grids[lid][p]
                        if c:
                            cell = c
                            df = 0.82 + 0.18 * (lid * inv_lm)
                            break
                else:
                    cell = g0[p]

                if cell == 0:
                    buf[off] = tr[off]
                    buf[off + 1] = tr[off + 1]
                    buf[off + 2] = tr[off + 2]
                else:
                    po = (((cell & 7) - 1) * 4 + ((cell >> 3) & 3)) * 3
                    r = pal[po]
                    g = pal[po + 1]
                    b = pal[po + 2]
                    mult = df * pboost
                    if cell & 32:
                        mult *= 1.25
                        if fall_hdr < 24:
                            hdr.append((p, (r * 52) >> 8, (g * 52) >> 8, (b * 52) >> 8))
                            fall_hdr += 1
                    elif cell >= 64:
                        mult *= 1.35
                        hdr.append((p, (r * 92) >> 8, (g * 92) >> 8, (b * 92) >> 8))
                    elif sweep_crest:
                        hdr.append((p, (r * 68) >> 8, (g * 68) >> 8, (b * 68) >> 8))

                    if mult != 1.0:
                        r = int(r * mult)
                        g = int(g * mult)
                        b = int(b * mult)
                        if r > 255:
                            r = 255
                        if g > 255:
                            g = 255
                        if b > 255:
                            b = 255
                    buf[off] = r
                    buf[off + 1] = g
                    buf[off + 2] = b
                p += 1
                off += 3
        return hdr

    def render_trapdoor(self, fb):
        """Sub-pixel gravity chute renderer writing directly into ctx.fb."""
        src = self.trapdoor_buf
        cols = self.cols
        rows = self.rows
        stride = cols * 3
        accel = self.trapdoor_accel
        t_now = self.trapdoor_t
        lags = self.trapdoor_lags

        for x in range(cols):
            ct = t_now - lags[x]
            drop = 0.0 if ct <= 0.0 else (0.5 * accel * ct * ct)
            idrop = int(drop)
            w1 = int((drop - idrop) * 256.0 + 0.5)
            if w1 >= 256:
                idrop += 1
                w1 = 0
            x3 = x * 3
            if idrop >= rows:
                o = x3
                for _ in range(rows):
                    fb[o] = 0
                    fb[o + 1] = 0
                    fb[o + 2] = 0
                    o += stride
            elif w1 == 0:
                o = x3
                for y in range(rows):
                    sy = y + idrop
                    if sy < rows:
                        s0 = sy * stride + x3
                        fb[o] = src[s0]
                        fb[o + 1] = src[s0 + 1]
                        fb[o + 2] = src[s0 + 2]
                    else:
                        fb[o] = 0
                        fb[o + 1] = 0
                        fb[o + 2] = 0
                    o += stride
            else:
                w0 = 256 - w1
                o = x3
                for y in range(rows):
                    sy = y + idrop
                    if sy >= rows:
                        fb[o] = 0
                        fb[o + 1] = 0
                        fb[o + 2] = 0
                    elif sy + 1 < rows:
                        s0 = sy * stride + x3
                        s1 = s0 + stride
                        fb[o] = (src[s0] * w0 + src[s1] * w1) >> 8
                        fb[o + 1] = (src[s0 + 1] * w0 + src[s1 + 1] * w1) >> 8
                        fb[o + 2] = (src[s0 + 2] * w0 + src[s1 + 2] * w1) >> 8
                    else:
                        s0 = sy * stride + x3
                        fb[o] = (src[s0] * w0) >> 8
                        fb[o + 1] = (src[s0 + 1] * w0) >> 8
                        fb[o + 2] = (src[s0 + 2] * w0) >> 8
                    o += stride


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    n3 = ctx.n * 3
    fb = ctx.fb

    mode_p = ctx.param("mode", "cycle")
    pal_p = ctx.param("palette", "auto")
    drain_p = ctx.param("drain", "cycle")

    sim = _FallingSim(cols, rows, mode_p, pal_p, drain_p)
    sim.prewarm()
    hdr = sim.render_to_buf(sim.prev_buf)
    sim.step_physics()
    hdr = sim.render_to_buf(sim.curr_buf)

    lerpbuf = lumitron_out.LERPBUF
    lerp_par = array("i", [n3, 0, 0])
    lerp_bufs = (sim.prev_buf, sim.curr_buf, fb)
    lerp_bufs_alt = (sim.curr_buf, sim.prev_buf, fb)

    phys_accum = 0.0
    last_ms = ctx.now_ms()

    while True:
        now_ms = ctx.now_ms()
        dt_ms = now_ms - last_ms
        last_ms = now_ms
        if dt_ms < 0 or dt_ms > 200:
            dt_ms = FRAME_MS
        dt_s = dt_ms * 0.001

        # Live option updates
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.1:
            speed = 0.1
        elif speed > 3.0:
            speed = 3.0

        cur_mode = ctx.param("mode", "cycle")
        cur_pal = ctx.param("palette", "auto")
        cur_drain = ctx.param("drain", "cycle")

        if cur_drain != sim.drain_param:
            sim.drain_param = cur_drain
            if cur_drain in _DRAINS and sim.state != 2:
                sim.drain_idx = _DRAINS.index(cur_drain)
                sim.drain_mode = cur_drain

        if cur_pal != sim.pal_param:
            sim.pal_param = cur_pal
            if cur_pal in _PAL_MAP:
                sim.apply_palette(_PAL_MAP[cur_pal])
                hdr = sim.render_to_buf(sim.curr_buf)
                sim.prev_buf[:] = sim.curr_buf

        if cur_mode != sim.mode_param:
            sim.mode_param = cur_mode
            if cur_mode in _MODES and sim.sim_mode != cur_mode:
                sim.mode_idx = _MODES.index(cur_mode)
                sim.reset(advance=False)
                sim.prewarm()
                sim.render_to_buf(sim.prev_buf)
                sim.step_physics()
                hdr = sim.render_to_buf(sim.curr_buf)
                phys_accum = 0.0

        if sim.state == 1:
            # FULL_PAUSE: sunlight shimmer wave
            sim.pause_t += dt_s * speed
            hdr = sim.render_to_buf(fb)
            if sim.pause_t >= _FULL_HOLD_S:
                sim.state = 2
                sim.drain_ticks = 0
                if sim.drain_mode == "trapdoor":
                    sim.state = 0
                    sim.render_to_buf(sim.curr_buf)
                    sim.state = 2
                    sim.trapdoor_buf = bytearray(sim.curr_buf)
                    sim.trapdoor_t = 0.0
                else:
                    sim.prev_buf[:] = fb
                    sim.curr_buf[:] = fb
                phys_accum = 0.0
            ctx.out.hdr = hdr if hdr else None
            await ctx.present()
            continue

        if sim.state == 2 and sim.drain_mode == "trapdoor":
            sim.trapdoor_t += dt_s * speed
            sim.render_trapdoor(fb)
            ctx.out.hdr = None
            await ctx.present()
            ct_edge = sim.trapdoor_t - sim.trapdoor_lags[0]
            if ct_edge > 0.0 and (0.5 * sim.trapdoor_accel * ct_edge * ct_edge) >= (rows + 1.0):
                sim.prev_buf[:] = bytes(n3)
                sim.reset(advance=True)
                sim.step_physics()
                hdr = sim.render_to_buf(sim.curr_buf)
                phys_accum = 0.0
            continue

        # FALLING or hourglass/dissolve DRAINING with smooth temporal blending
        phys_accum += dt_s * _PHYS_HZ * speed
        if phys_accum >= 1.0:
            steps = int(phys_accum)
            phys_accum -= steps
            if steps > 3:
                steps = 3
            sim.prev_buf, sim.curr_buf = sim.curr_buf, sim.prev_buf
            lerp_bufs, lerp_bufs_alt = lerp_bufs_alt, lerp_bufs
            for _ in range(steps):
                sim.step_physics()
                if sim.state == 1:
                    break
            hdr = sim.render_to_buf(sim.curr_buf)

        w1 = int(phys_accum * 256.0)
        if w1 <= 0:
            fb[:] = sim.prev_buf
        elif w1 >= 256:
            fb[:] = sim.curr_buf
        else:
            lerp_par[1] = 256 - w1
            lerp_par[2] = w1
            lerpbuf(lerp_par, lerp_bufs)

        ctx.out.hdr = hdr if hdr else None
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
