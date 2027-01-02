"""
Lumitron -- Autonomous Tetris spectator scene.

Adapts across all panel profiles:
- 11x16: 1x1 cells (10x16 + 1px HUD sidebar, or 11x16 full-width when HUD is off).
- 21x31: 2x2 bevel-shaded blocks on a 10x15 playfield + 1px HUD rail + top danger rim.
- 21x32: 2x2 bevel-shaded blocks on a 10x16 playfield + 1px HUD rail.
"""

from array import array
import random

import lumitron_run

TITLE = "TETRIS"
BRIGHTNESS = 0.14
FRAME_MS = 30

# 7 tetrominoes (IDs 1..7: I, O, T, S, Z, J, L), each rotation as tuple of (dx, dy)
_SHAPES = (
    # 1: I
    (((0, 0), (1, 0), (2, 0), (3, 0)), ((0, 0), (0, 1), (0, 2), (0, 3))),
    # 2: O
    (((0, 0), (1, 0), (0, 1), (1, 1)),),
    # 3: T
    (((0, 0), (1, 0), (2, 0), (1, 1)), ((1, 0), (0, 1), (1, 1), (1, 2)),
     ((1, 0), (0, 1), (1, 1), (2, 1)), ((0, 0), (0, 1), (1, 1), (0, 2))),
    # 4: S
    (((0, 0), (1, 0), (1, 1), (2, 1)), ((1, 0), (0, 1), (1, 1), (0, 2))),
    # 5: Z
    (((1, 0), (2, 0), (0, 1), (1, 1)), ((0, 0), (0, 1), (1, 1), (1, 2))),
    # 6: J
    (((0, 0), (1, 0), (2, 0), (0, 1)), ((0, 0), (1, 0), (1, 1), (1, 2)),
     ((2, 0), (0, 1), (1, 1), (2, 1)), ((0, 0), (0, 1), (0, 2), (1, 2))),
    # 7: L
    (((0, 0), (1, 0), (2, 0), (2, 1)), ((1, 0), (1, 1), (0, 2), (1, 2)),
     ((0, 0), (0, 1), (1, 1), (2, 1)), ((0, 0), (1, 0), (0, 1), (0, 2))),
)


def _build_rot_meta():
    out = []
    for rots in _SHAPES:
        rm = []
        for shape in rots:
            mdx = max(dx for dx, _ in shape)
            mdy = max(dy for _, dy in shape)
            by_row = {}
            for dx, dy in shape:
                by_row[dy] = by_row.get(dy, 0) | (1 << dx)
            pairs = tuple((dy, by_row[dy]) for dy in sorted(by_row))
            rm.append((shape, mdx, mdy, pairs))
        out.append(tuple(rm))
    return tuple(out)


_ROT_META = _build_rot_meta()
_POP8 = bytes(bin(i).count("1") for i in range(256))
_CLEAR_BONUS = (0.0, 0.95, 0.95 * (2.0 ** 1.5), 0.95 * (3.0 ** 1.5), 0.95 * (4.0 ** 1.5))

# Packed 7*3 RGB bytes per theme (order: I, O, T, S, Z, J, L)
_PALETTES = {
    "classic": bytes((
        0, 240, 255,    255, 220, 0,    180, 0, 255,    0, 255, 50,
        255, 25, 25,    0, 80, 255,     255, 120, 0,
    )),
    "neon": bytes((
        0, 255, 230,    255, 245, 40,   255, 0, 200,    120, 255, 0,
        255, 30, 100,   50, 70, 255,    255, 110, 20,
    )),
    "pastel": bytes((
        80, 235, 245,   255, 225, 105,  205, 130, 255,  95, 245, 145,
        255, 105, 135,  110, 155, 255,  255, 165, 100,
    )),
    "gameboy": bytes((
        155, 215, 28,   195, 242, 42,   110, 175, 20,   140, 200, 28,
        82, 145, 16,    125, 188, 24,   170, 228, 36,
    )),
}

# Arcade base timings (ms at 1.0x speed)
_SLIDE_MS = 75
_URGENT_MS = 22
_ROT_MS = 45
_DROP_MS = 35
_LOCK_MS = 50
_CLEAR_FLASH_MS = 55

# Game states
_ST_SPAWN = 0
_ST_ROTATE = 1
_ST_SLIDE = 2
_ST_PRE_DROP = 3
_ST_DROP = 4
_ST_LOCK = 5
_ST_CLEAR = 6
_ST_GAMEOVER = 7


def _build_shade_tables(pal):
    """Build flat 8*3 bytearrays (index 0 unused) for hi, mid, lo bevels and ghost."""
    hi = bytearray(24)
    mid = bytearray(24)
    lo = bytearray(24)
    ghost = bytearray(24)
    for p in range(7):
        s = p * 3
        d = (p + 1) * 3
        r, g, b = pal[s], pal[s + 1], pal[s + 2]
        mid[d], mid[d + 1], mid[d + 2] = r, g, b
        hi[d] = min(255, r + ((255 - r) * 72 >> 8))
        hi[d + 1] = min(255, g + ((255 - g) * 72 >> 8))
        hi[d + 2] = min(255, b + ((255 - b) * 72 >> 8))
        lo[d] = (r * 133) >> 8
        lo[d + 1] = (g * 133) >> 8
        lo[d + 2] = (b * 133) >> 8
        # Ghost at ~30% sRGB so it stays visible under gamma 2.2 LUT
        gr, gg, gb = (r * 76) >> 8, (g * 76) >> 8, (b * 76) >> 8
        ghost[d] = gr if gr >= 26 or r == 0 else 26
        ghost[d + 1] = gg if gg >= 26 or g == 0 else 26
        ghost[d + 2] = gb if gb >= 26 or b == 0 else 26
    return hi, mid, lo, ghost


def _next_from_bag(bag):
    if not bag:
        bag.extend((1, 2, 3, 4, 5, 6, 7))
        for i in range(6, 0, -1):
            j = random.randint(0, i)
            bag[i], bag[j] = bag[j], bag[i]
    return bag.pop()


def _peek_bag(bag):
    if not bag:
        bag.extend((1, 2, 3, 4, 5, 6, 7))
        for i in range(6, 0, -1):
            j = random.randint(0, i)
            bag[i], bag[j] = bag[j], bag[i]
    return bag[-1]


def _can_place(board, fw, fh, shape, px, py):
    for dx, dy in shape:
        x = px + dx
        y = py + dy
        if x < 0 or x >= fw or y < 0 or y >= fh or board[y][x]:
            return False
    return True


def _find_drop_y(board, fw, fh, shape, px, start_y):
    if not _can_place(board, fw, fh, shape, px, start_y):
        return -1
    py = start_y
    while py > 0 and _can_place(board, fw, fh, shape, px, py - 1):
        py -= 1
    return py


def _max_height(board, fw, fh):
    for y in range(fh - 1, -1, -1):
        row = board[y]
        for x in range(fw):
            if row[x]:
                return y + 1
    return 0


def _eval_move(row_masks, pairs, px, py, fw, fh, full_m, warn_h, crit_h, comp, col_h, pop8):
    cleared = 0
    dst_y = 0
    npairs = len(pairs)
    for y in range(fh):
        m = row_masks[y]
        if py <= y < py + 4:
            for k in range(npairs):
                dy, pm = pairs[k]
                if py + dy == y:
                    m |= pm << px
        if m == full_m:
            cleared += 1
        else:
            comp[dst_y] = m
            dst_y += 1

    covered = 0
    holes = 0
    unseen = full_m
    for x in range(fw):
        col_h[x] = 0

    for y in range(dst_y - 1, -1, -1):
        m = comp[y]
        if m:
            newly = unseen & m
            if newly:
                unseen ^= newly
                x = 0
                b = newly
                hv = y + 1
                while b:
                    if b & 1:
                        col_h[x] = hv
                    b >>= 1
                    x += 1
        covered |= m
        hb = covered & (full_m ^ m)
        if hb:
            holes += pop8[hb & 255] + pop8[hb >> 8]

    prev_h = col_h[0]
    sum_h = prev_h
    max_h = prev_h
    bump = 0
    for x in range(1, fw):
        h = col_h[x]
        sum_h += h
        if h > max_h:
            max_h = h
        d = prev_h - h
        bump += -d if d < 0 else d
        prev_h = h

    score = -0.51 * sum_h + _CLEAR_BONUS[cleared if cleared <= 4 else 4] - 4.20 * holes - 0.22 * bump
    if max_h > warn_h:
        score -= (max_h - warn_h) * 8.0
    if max_h > crit_h:
        score -= (max_h - crit_h) * 28.0
    return score


def _find_best_move(board, pid, fw, fh, full_m, warn_h, crit_h, row_masks, comp, col_h):
    for y in range(fh):
        row = board[y]
        m = 0
        bit = 1
        for x in range(fw):
            if row[x]:
                m |= bit
            bit <<= 1
        row_masks[y] = m

    meta = _ROT_META[pid - 1]
    pop8 = _POP8
    best_score = -1e9
    best = None

    for rot_idx in range(len(meta)):
        shape, max_dx, max_dy, pairs = meta[rot_idx]
        start_y = fh - 1 - max_dy
        for px in range(fw - max_dx):
            blocked = False
            for dy, pm in pairs:
                if row_masks[start_y + dy] & (pm << px):
                    blocked = True
                    break
            if blocked:
                continue

            py = start_y
            while py > 0:
                ny = py - 1
                hit = False
                for dy, pm in pairs:
                    if row_masks[ny + dy] & (pm << px):
                        hit = True
                        break
                if hit:
                    break
                py = ny

            sc = _eval_move(row_masks, pairs, px, py, fw, fh, full_m, warn_h, crit_h, comp, col_h, pop8)
            if sc > best_score:
                best_score = sc
                best = (rot_idx, px, py, shape)
    return best


def _warmup_board(board, bag, fw, fh, full_m, warn_h, crit_h, row_masks, comp, col_h, pieces=16):
    """Silently play a few AI moves so the scene opens in active mid-game."""
    for _ in range(pieces):
        pid = _next_from_bag(bag)
        mv = _find_best_move(board, pid, fw, fh, full_m, warn_h, crit_h, row_masks, comp, col_h)
        if mv is None:
            break
        _, tx, ty, shape = mv
        for dx, dy in shape:
            x, y = tx + dx, ty + dy
            if 0 <= x < fw and 0 <= y < fh:
                board[y][x] = pid
        cleared = [y for y in range(fh) if all(board[y])]
        if cleared:
            nb = [board[y] for y in range(fh) if y not in cleared]
            for _ in range(len(cleared)):
                nb.append(bytearray(fw))
            board[:] = nb


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb
    n_bytes = ctx.n * 3
    zero_fb = bytearray(n_bytes)

    cell_size = 2 if ((cols >= 20 and rows >= 30) or (cols >= 28 and rows >= 20)) else 1

    def _layout(show_hud):
        if cell_size == 2:
            if cols > rows:
                fw = min(16, (cols - (1 if show_hud else 0)) // 2)
            else:
                fw = 10
            fh = rows // 2
            has_rail = show_hud and (cols > fw * 2)
            has_rim = show_hud and (rows > fh * 2)
            has_side = False
        else:
            has_side = show_hud and (cols > 10)
            fw = min(16, (cols - 1) if has_side else cols)
            fh = rows
            has_rail = False
            has_rim = False
        return fw, fh, has_rail, has_rim, has_side

    # Helper closures writing straight into ctx.fb
    def draw_px(col, row, r, g, b):
        if 0 <= col < cols and 0 <= row < rows:
            o = (row * cols + col) * 3
            fb[o] = r
            fb[o + 1] = g
            fb[o + 2] = b

    def draw_cell_pid(cx, cy, pid, hi, mid, lo, shaded, fw, fh):
        if cx < 0 or cx >= fw or cy < 0 or cy >= fh:
            return
        d = pid * 3
        if cell_size == 1:
            o = (cy * cols + cx) * 3
            fb[o] = mid[d]
            fb[o + 1] = mid[d + 1]
            fb[o + 2] = mid[d + 2]
            return
        bx = cx * 2
        by = cy * 2
        o_bl = (by * cols + bx) * 3
        o_br = o_bl + 3
        o_tl = o_bl + cols * 3
        o_tr = o_tl + 3
        if shaded:
            fb[o_tl], fb[o_tl + 1], fb[o_tl + 2] = hi[d], hi[d + 1], hi[d + 2]
            fb[o_tr], fb[o_tr + 1], fb[o_tr + 2] = mid[d], mid[d + 1], mid[d + 2]
            fb[o_bl], fb[o_bl + 1], fb[o_bl + 2] = mid[d], mid[d + 1], mid[d + 2]
            fb[o_br], fb[o_br + 1], fb[o_br + 2] = lo[d], lo[d + 1], lo[d + 2]
        else:
            r, g, b = mid[d], mid[d + 1], mid[d + 2]
            fb[o_bl] = fb[o_br] = fb[o_tl] = fb[o_tr] = r
            fb[o_bl + 1] = fb[o_br + 1] = fb[o_tl + 1] = fb[o_tr + 1] = g
            fb[o_bl + 2] = fb[o_br + 2] = fb[o_tl + 2] = fb[o_tr + 2] = b

    def draw_cell_rgb(cx, cy, r, g, b, fw, fh):
        if cx < 0 or cx >= fw or cy < 0 or cy >= fh:
            return
        if cell_size == 1:
            o = (cy * cols + cx) * 3
            fb[o], fb[o + 1], fb[o + 2] = r, g, b
            return
        bx = cx * 2
        by = cy * 2
        o_bl = (by * cols + bx) * 3
        o_br = o_bl + 3
        o_tl = o_bl + cols * 3
        o_tr = o_tl + 3
        fb[o_bl] = fb[o_br] = fb[o_tl] = fb[o_tr] = r
        fb[o_bl + 1] = fb[o_br + 1] = fb[o_tl + 1] = fb[o_tr + 1] = g
        fb[o_bl + 2] = fb[o_br + 2] = fb[o_tl + 2] = fb[o_tr + 2] = b

    def add_cell_hdr(hdr, cx, cy, r, g, b):
        if cell_size == 1:
            hdr.append((cy * cols + cx, r, g, b))
        else:
            bx = cx * 2
            by = cy * 2
            p0 = by * cols + bx
            p1 = p0 + cols
            hdr.append((p0, r, g, b))
            hdr.append((p0 + 1, r, g, b))
            hdr.append((p1, r, g, b))
            hdr.append((p1 + 1, r, g, b))

    def draw_hud(board, next_pid, mid, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h):
        max_h = _max_height(board, fw, fh)
        has_rail = has_rail and bool(ctx.param("hint", True))   # right column: next piece + stack height
        if has_rail:
            rc = cols - 1
            div_row = rows - 5
            for r in range(rows):
                draw_px(rc, r, 28, 34, 52)
            if next_pid:
                d = next_pid * 3
                nr, ng, nb = mid[d], mid[d + 1], mid[d + 2]
                for r in range(div_row + 1, rows):
                    draw_px(rc, r, nr, ng, nb)
                draw_px(rc, div_row, 65, 80, 115)
            gpx = min(div_row, max_h * 2)
            wpx = warn_h * 2
            cpx = crit_h * 2
            for r in range(gpx):
                if r < wpx // 2:
                    draw_px(rc, r, 0, 190, 50)
                elif r < wpx:
                    draw_px(rc, r, 235, 165, 0)
                elif r < cpx:
                    draw_px(rc, r, 255, 75, 18)
                else:
                    draw_px(rc, r, 255, 28, 28)
        if has_rim:
            tr = rows - 1
            if max_h >= crit_h:
                rr, rg, rb = 220, 30, 30
            elif max_h >= warn_h:
                rr, rg, rb = 150, 95, 20
            else:
                rr, rg, rb = 30, 38, 60
            for x in range(fw * 2):
                draw_px(x, tr, rr, rg, rb)
        if has_side:
            sc = fw
            gtop = rows - 4
            if next_pid:
                d = next_pid * 3
                nr, ng, nb = mid[d], mid[d + 1], mid[d + 2]
                for r in range(gtop + 1, rows):
                    draw_px(sc, r, nr, ng, nb)
                draw_px(sc, gtop, 45, 55, 85)
            glen = min(gtop, max_h)
            for r in range(glen):
                if r <= gtop // 3:
                    draw_px(sc, r, 0, 190, 50)
                elif r <= (gtop * 2) // 3:
                    draw_px(sc, r, 235, 165, 0)
                else:
                    draw_px(sc, r, 255, 30, 20)

    def render_board(board, active, ghost_y, next_pid, hi, mid, lo, ghost,
                     show_ghost, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h):
        fb[:] = zero_fb
        shaded = bool(ctx.param("bevel", True))   # dimensional blocks, or flat colour
        for y in range(fh):
            row = board[y]
            for x in range(fw):
                pid = row[x]
                if pid:
                    draw_cell_pid(x, y, pid, hi, mid, lo, shaded, fw, fh)
        if active is not None:
            apid, _, apx, apy, ashape = active
            if show_ghost and ghost_y >= 0 and ghost_y < apy:
                for dx, dy in ashape:
                    draw_cell_pid(apx + dx, ghost_y + dy, apid, ghost, ghost, ghost, False, fw, fh)
            for dx, dy in ashape:
                draw_cell_pid(apx + dx, apy + dy, apid, hi, mid, lo, shaded, fw, fh)
        draw_hud(board, next_pid, mid, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h)

    # Dynamic palette & geometry state
    cur_pal_name = None
    hi = mid = lo = ghost = None
    cur_hud = bool(ctx.param("hud", True))
    fw, fh, has_rail, has_rim, has_side = _layout(cur_hud)
    full_m = (1 << fw) - 1
    warn_h = int(fh * 0.625)
    crit_h = int(fh * 0.8125)
    urgent_h = int(fh * 0.5625)

    row_masks = array("H", [0] * fh)
    comp = array("H", [0] * fh)
    col_h = bytearray(fw)
    board = [bytearray(fw) for _ in range(fh)]
    bag = []
    _warmup_board(board, bag, fw, fh, full_m, warn_h, crit_h, row_masks, comp, col_h, pieces=16)

    state = _ST_SPAWN
    timer_ms = 0.0
    wait_ms = 0.0
    cur_pid = _next_from_bag(bag)
    next_pid = _peek_bag(bag)
    curr_rot = 0
    curr_x = 0
    curr_y = 0
    curr_shape = None
    target_rot = 0
    target_x = 0
    target_y = 0
    is_urgent = False
    slid = False
    cleared_rows = []
    anim_step = 0
    last_ms = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt = now - last_ms
        last_ms = now
        if dt < 0 or dt > 200:
            dt = FRAME_MS

        pal_name = str(ctx.param("palette", "classic"))
        if pal_name not in _PALETTES:
            pal_name = "classic"
        if pal_name != cur_pal_name:
            cur_pal_name = pal_name
            hi, mid, lo, ghost = _build_shade_tables(_PALETTES[pal_name])

        speed = float(ctx.param("speed", 1.0))
        if speed < 0.1:
            speed = 0.1
        elif speed > 4.0:
            speed = 4.0
        show_ghost = bool(ctx.param("ghost", True))
        show_hud = bool(ctx.param("hud", True))

        if show_hud != cur_hud:
            cur_hud = show_hud
            nfw, nfh, has_rail, has_rim, has_side = _layout(cur_hud)
            if nfw != fw or nfh != fh:
                fw, fh = nfw, nfh
                full_m = (1 << fw) - 1
                warn_h = int(fh * 0.625)
                crit_h = int(fh * 0.8125)
                urgent_h = int(fh * 0.5625)
                row_masks = array("H", [0] * fh)
                comp = array("H", [0] * fh)
                col_h = bytearray(fw)
                board = [bytearray(fw) for _ in range(fh)]
                bag = []
                _warmup_board(board, bag, fw, fh, full_m, warn_h, crit_h, row_masks, comp, col_h, pieces=16)
                cur_pid = _next_from_bag(bag)
                next_pid = _peek_bag(bag)
                state = _ST_SPAWN
                timer_ms = 0.0
                wait_ms = 0.0

        timer_ms += dt * speed

        # Advance state machine (possibly multiple sub-steps at high speed)
        steps_guard = 0
        while timer_ms >= wait_ms and steps_guard < 8:
            timer_ms -= wait_ms
            steps_guard += 1

            if state == _ST_SPAWN:
                next_pid = _peek_bag(bag)
                mv = _find_best_move(board, cur_pid, fw, fh, full_m, warn_h, crit_h, row_masks, comp, col_h)
                if mv is None:
                    state = _ST_GAMEOVER
                    anim_step = 0
                    wait_ms = 0.0
                    continue
                target_rot, target_x, target_y, _ = mv
                curr_rot = 0
                s_shape, mdx, mdy, _ = _ROT_META[cur_pid - 1][0]
                curr_x = (fw - (mdx + 1)) // 2
                curr_y = fh - 1 - mdy
                if not _can_place(board, fw, fh, s_shape, curr_x, curr_y):
                    state = _ST_GAMEOVER
                    anim_step = 0
                    wait_ms = 0.0
                    continue
                curr_shape = s_shape
                max_h = _max_height(board, fw, fh)
                is_urgent = (max_h >= urgent_h) or ((curr_y - target_y) <= 3)
                slid = False
                if curr_rot != target_rot:
                    state = _ST_ROTATE
                    wait_ms = _URGENT_MS if is_urgent else _ROT_MS
                elif curr_x != target_x:
                    state = _ST_SLIDE
                    wait_ms = _URGENT_MS if is_urgent else _SLIDE_MS
                else:
                    state = _ST_DROP
                    wait_ms = _DROP_MS

            elif state == _ST_ROTATE:
                meta = _ROT_META[cur_pid - 1]
                nrot = len(meta)
                nxt = (curr_rot + 1) % nrot
                nshape, ndx, ndy, _ = meta[nxt]
                ty = min(curr_y, fh - 1 - ndy)
                tx = min(max(0, curr_x), fw - 1 - ndx)
                if _can_place(board, fw, fh, nshape, tx, ty):
                    curr_x, curr_y = tx, ty
                    curr_rot = nxt
                    curr_shape = nshape
                else:
                    curr_rot = target_rot
                    curr_shape, tdx, tdy, _ = meta[target_rot]
                    curr_x = min(max(0, curr_x), fw - 1 - tdx)
                    curr_y = min(curr_y, fh - 1 - tdy)
                if curr_rot != target_rot:
                    wait_ms = _URGENT_MS if is_urgent else _ROT_MS
                elif curr_x != target_x:
                    state = _ST_SLIDE
                    wait_ms = _URGENT_MS if is_urgent else _SLIDE_MS
                else:
                    state = _ST_DROP
                    wait_ms = _DROP_MS

            elif state == _ST_SLIDE:
                step = 1 if target_x > curr_x else -1
                if curr_x != target_x and _can_place(board, fw, fh, curr_shape, curr_x + step, curr_y):
                    curr_x += step
                    slid = True
                    if curr_x != target_x:
                        wait_ms = _URGENT_MS if is_urgent else _SLIDE_MS
                    elif not is_urgent and slid:
                        state = _ST_PRE_DROP
                        wait_ms = 35
                    else:
                        state = _ST_DROP
                        wait_ms = _DROP_MS
                else:
                    state = _ST_DROP
                    wait_ms = _DROP_MS

            elif state == _ST_PRE_DROP:
                state = _ST_DROP
                wait_ms = _DROP_MS

            elif state == _ST_DROP:
                if curr_y > 0 and _can_place(board, fw, fh, curr_shape, curr_x, curr_y - 1):
                    curr_y -= 1
                    wait_ms = _DROP_MS
                else:
                    for dx, dy in curr_shape:
                        x, y = curr_x + dx, curr_y + dy
                        if 0 <= x < fw and 0 <= y < fh:
                            board[y][x] = cur_pid
                    state = _ST_LOCK
                    wait_ms = _LOCK_MS

            elif state == _ST_LOCK:
                cleared_rows = [y for y in range(fh) if all(board[y])]
                if cleared_rows:
                    state = _ST_CLEAR
                    anim_step = 0
                    wait_ms = _CLEAR_FLASH_MS
                else:
                    cur_pid = _next_from_bag(bag)
                    state = _ST_SPAWN
                    wait_ms = 0.0

            elif state == _ST_CLEAR:
                anim_step += 1
                total_steps = 5 if len(cleared_rows) >= 4 else 4
                if anim_step < 4:
                    wait_ms = _CLEAR_FLASH_MS if (anim_step & 1) == 0 else (_CLEAR_FLASH_MS // 2)
                elif anim_step == 4 and total_steps == 5:
                    wait_ms = 90
                else:
                    nb = [board[y] for y in range(fh) if y not in cleared_rows]
                    for _ in range(len(cleared_rows)):
                        nb.append(bytearray(fw))
                    board = nb
                    cleared_rows = []
                    cur_pid = _next_from_bag(bag)
                    state = _ST_SPAWN
                    wait_ms = 0.0

            elif state == _ST_GAMEOVER:
                anim_step += 1
                dissolve_end = 6 + rows
                wipe_end = dissolve_end + 1 + rows
                if anim_step < 6:
                    wait_ms = 80 if (anim_step & 1) == 0 else 50
                elif anim_step < dissolve_end:
                    wait_ms = max(22, 40 // cell_size)
                elif anim_step == dissolve_end:
                    wait_ms = 180
                elif anim_step < wipe_end:
                    wait_ms = max(22, 30 // cell_size)
                elif anim_step == wipe_end:
                    wait_ms = 240
                else:
                    board = [bytearray(fw) for _ in range(fh)]
                    bag = []
                    cur_pid = _next_from_bag(bag)
                    next_pid = _peek_bag(bag)
                    state = _ST_SPAWN
                    wait_ms = 0.0

        # Render current frame into ctx.fb (+ optional HDR flashes)
        hdr = []
        if state in (_ST_ROTATE, _ST_SLIDE, _ST_PRE_DROP, _ST_DROP):
            gy = _find_drop_y(board, fw, fh, curr_shape, curr_x, curr_y) if show_ghost else -1
            active = (cur_pid, curr_rot, curr_x, curr_y, curr_shape)
            render_board(board, active, gy, next_pid, hi, mid, lo, ghost,
                         show_ghost, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h)
        elif state == _ST_LOCK:
            render_board(board, None, -1, next_pid, hi, mid, lo, ghost,
                         False, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h)
        elif state == _ST_CLEAR:
            if anim_step == 4 and len(cleared_rows) >= 4:
                # 4-line Tetris gold celebration flash
                for y in range(rows):
                    for x in range(cols):
                        draw_px(x, y, 255, 200, 50)
                for p in range(0, ctx.n, 2):
                    hdr.append((p, 190, 145, 35))
            else:
                render_board(board, None, -1, next_pid, hi, mid, lo, ghost,
                             False, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h)
                on = (anim_step & 1) == 0
                for y in cleared_rows:
                    for x in range(fw):
                        if on:
                            draw_cell_rgb(x, y, 255, 255, 255, fw, fh)
                            add_cell_hdr(hdr, x, y, 170, 170, 170)
                        else:
                            draw_cell_rgb(x, y, 0, 0, 0, fw, fh)
                    if on and has_rail:
                        for dy in range(cell_size):
                            draw_px(cols - 1, y * cell_size + dy, 255, 255, 255)
                    elif on and has_side:
                        draw_px(fw, y, 255, 255, 255)
        elif state == _ST_GAMEOVER:
            dissolve_end = 6 + rows
            if anim_step < 6:
                if (anim_step & 1) == 0:
                    for y in range(rows):
                        for x in range(cols):
                            draw_px(x, y, 255, 25, 25)
                    for p in range(0, ctx.n, 3):
                        hdr.append((p, 160, 15, 15))
                else:
                    fb[:] = zero_fb
            elif anim_step <= dissolve_end:
                # Top-down crimson dissolve
                done_rows = min(rows, anim_step - 5)
                fb[:] = zero_fb
                for r in range(rows - done_rows, rows):
                    for x in range(cols):
                        draw_px(x, r, 180, 0, 60)
            else:
                # Bottom-up black wipe
                wiped = min(rows, anim_step - dissolve_end)
                fb[:] = zero_fb
                for r in range(wiped, rows):
                    for x in range(cols):
                        draw_px(x, r, 180, 0, 60)
        else:
            render_board(board, None, -1, next_pid, hi, mid, lo, ghost,
                         False, fw, fh, has_rail, has_rim, has_side, warn_h, crit_h)

        if hdr:
            ctx.out.hdr = hdr
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
