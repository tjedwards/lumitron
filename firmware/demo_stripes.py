"""demo_stripes.py -- Peaceful Harmonious Horizontal Stripes (coordinator scene)."""

import math
import random

try:
    from array import array
except ImportError:
    from uarray import array

import lumitron_run

TITLE = "STRIPES"
BRIGHTNESS = 0.10
FRAME_MS = 25

# 10 monochromatic tonal sequences, 6 RGB stops each (10 * 18 bytes)
_SHADES = (
    b"\x16\x26\x4b\x1c\x3e\x78\x26\x64\xa5\x36\x96\xc0\x52\xc0\xc6\x82\xe1\xd7"  # Oceanic Azure
    b"\x16\x2e\x1c\x1c\x4c\x2c\x2a\x76\x40\x44\xa2\x55\x62\xc3\x78\x98\xe1\xa8"  # Emerald Pine
    b"\x26\x16\x3a\x41\x1e\x5f\x66\x30\x8e\x91\x4b\xb9\xb4\x7a\xd4\xd6\xac\xe8"  # Imperial Amethyst
    b"\x41\x20\x18\x73\x34\x20\xa5\x4e\x2d\xcd\x70\x46\xe2\x9a\x70\xee\xc4\xa5"  # Warm Terracotta
    b"\x3e\x28\x10\x6e\x44\x16\xa8\x6a\x1c\xd6\x94\x23\xeb\xba\x37\xf2\xdc\x80"  # Golden Honey
    b"\x3c\x12\x1c\x70\x1c\x30\xa8\x2c\x46\xd0\x4e\x69\xe4\x82\x98\xf0\xba\xca"  # Crimson Garnet
    b"\x20\x26\x30\x34\x40\x50\x52\x62\x78\x7c\x8e\xa4\xaa\xbc\xcd\xd7\xe2\xeb"  # Nordic Slate
    b"\x23\x2e\x18\x3a\x4e\x24\x58\x76\x34\x7c\x9e\x4b\xa0\xc2\x69\xca\xe0\xa0"  # Matcha Tea
    b"\x18\x1e\x3e\x24\x30\x66\x36\x50\x98\x50\x7a\xc3\x78\xa6\xde\xaf\xd2\xee"  # Twilight Cobalt
    b"\x2e\x1c\x14\x52\x30\x1e\x82\x4e\x2d\xac\x6e\x41\xd0\x9a\x69\xea\xce\xaf"  # Roasted Espresso
)
_N_SHADES = 10

# 12 harmonious multi-color themes, 6 RGB stops each (12 * 18 bytes)
_MULTI = (
    b"\x23\x1c\x41\x4e\x26\x58\x9b\x34\x58\xcd\x5a\x41\xe1\x96\x34\xeb\xcd\x8c"  # Sunset Horizon
    b"\x18\x20\x3e\x20\x5c\x6a\x34\xa2\x8a\x66\xcd\xac\x94\x8e\xc6\xba\xa6\xda"  # Scandinavian Aurora
    b"\x38\x24\x18\x80\x2c\x20\xbc\x56\x26\xd6\x8c\x30\xe1\xb6\x4b\xea\xd6\xbe"  # Autumn Hearth
    b"\x1c\x34\x24\x3e\x5c\x30\x70\x8c\x4e\xcd\xaf\x3e\x9c\x60\x7e\xd2\xcd\xc6"  # Forest Moss
    b"\x34\x22\x18\x9e\x44\x23\xca\x8e\x2a\x6c\x7c\x38\xb6\xa4\x80\xe2\xd7\xc3"  # Retro 70s Velvet
    b"\x36\x1e\x20\x98\x44\x32\xc6\x82\x44\x68\x86\x74\x44\x98\x9c\xe2\xd2\xb6"  # Desert Mesa
    b"\x48\x20\x26\x8a\x3a\x4c\x50\x6a\x3a\x88\xa0\x5c\xb6\x8c\x58\xe4\xdc\xca"  # Kyoto Garden
    b"\x1c\x2c\x52\x2a\x5c\xa0\x44\x94\xcc\xda\xc2\x44\xb4\x55\x38\xe4\xe8\xe6"  # Mediterranean Azure
    b"\x84\xb0\x8e\xa5\x8e\xc6\xd8\x94\xa8\xe4\xaa\x8a\xea\xd6\x98\xf0\xea\xde"  # Pastel Macaron
    b"\x18\x1c\x30\x20\x3c\x8a\x34\x66\xb4\x3a\x9c\xa6\xd6\xa4\x34\xeb\xca\x62"  # Lapis & Gold
    b"\x24\x32\x28\x4a\x66\x52\x74\x92\x84\xcc\xae\x5a\x98\x82\xa8\xe4\xda\xc6"  # Botanical Herbarium
    b"\x2a\x1a\x44\x88\x2e\x6e\xc4\x48\x76\xe2\x7a\x48\xe8\xb4\x52\x70\xd8\xd0"  # Synthwave Twilight
)
_N_MULTI = 12


def _unpack_palindrome(buf, idx):
    o = idx * 18
    stops = [
        (float(buf[o + i]), float(buf[o + i + 1]), float(buf[o + i + 2]))
        for i in range(0, 18, 3)
    ]
    return stops + [stops[4], stops[3], stops[2], stops[1]]


def _lerp_rgb(c1, c2, t):
    return (
        c1[0] + (c2[0] - c1[0]) * t,
        c1[1] + (c2[1] - c1[1]) * t,
        c1[2] + (c2[2] - c1[2]) * t,
    )


def _bar_height(width_opt, row_scale):
    if width_opt == "narrow":
        return 1.8 * row_scale
    if width_opt == "wide":
        return 4.2 * row_scale
    return 2.8 * row_scale


def _sample_rows(segs, scroll_y, rows, ease_lut, row_r, row_g, row_b):
    n_segs = len(segs)
    seg_cursor = 0
    for row in range(rows - 1, -1, -1):
        y_tape = scroll_y - row
        win_min = y_tape - 0.5
        win_max = y_tape + 0.5

        while seg_cursor < n_segs and segs[seg_cursor][1] <= win_min:
            seg_cursor += 1

        acc_r = 0.0
        acc_g = 0.0
        acc_b = 0.0
        acc_w = 0.0

        j = seg_cursor
        while j < n_segs:
            seg = segs[j]
            s_start = seg[0]
            if s_start >= win_max:
                break
            s_end = seg[1]
            ov_s = s_start if s_start > win_min else win_min
            ov_e = s_end if s_end < win_max else win_max
            ov = ov_e - ov_s
            if ov > 0.0:
                prog = (0.5 * (ov_s + ov_e) - s_start) * seg[2]
                if prog < 0.0:
                    prog = 0.0
                elif prog > 1.0:
                    prog = 1.0

                if seg[9]:
                    if prog < 0.25:
                        blend = 0.0
                    elif prog > 0.75:
                        blend = 1.0
                    else:
                        blend = ease_lut[int((prog - 0.25) * 510.0 + 0.5)]
                else:
                    blend = ease_lut[int(prog * 255.0 + 0.5)]

                acc_r += (seg[3] + seg[6] * blend) * ov
                acc_g += (seg[4] + seg[7] * blend) * ov
                acc_b += (seg[5] + seg[8] * blend) * ov
                acc_w += ov
            j += 1

        if acc_w > 0.001:
            inv_w = 1.0 / acc_w
            vr = int(acc_r * inv_w + 0.5)
            vg = int(acc_g * inv_w + 0.5)
            vb = int(acc_b * inv_w + 0.5)
        elif n_segs:
            vr = int(segs[0][3] + 0.5)
            vg = int(segs[0][4] + 0.5)
            vb = int(segs[0][5] + 0.5)
        else:
            vr = vg = vb = 0

        row_r[row] = 0 if vr < 0 else (255 if vr > 255 else vr)
        row_g[row] = 0 if vg < 0 else (255 if vg > 255 else vg)
        row_b[row] = 0 if vb < 0 else (255 if vb > 255 else vb)


def _broadcast_fb(fb, row_r, row_g, row_b, cols, rows):
    o = 0
    row = 0
    while row < rows:
        r = row_r[row]
        g = row_g[row]
        b = row_b[row]
        col = 0
        while col < cols:
            fb[o] = r
            fb[o + 1] = g
            fb[o + 2] = b
            o += 3
            col += 1
        row += 1


async def run(ctx):
    cols = ctx.cols
    rows = ctx.rows
    fb = ctx.fb

    row_scale = rows / 16.0
    base_speed = 1.02 * row_scale
    ease_lut = array("f", (0.5 - 0.5 * math.cos(math.pi * i / 255.0) for i in range(256)))

    row_r = bytearray(rows)
    row_g = bytearray(rows)
    row_b = bytearray(rows)

    pal_opt = ctx.param("palette", "alternate")
    style_opt = ctx.param("style", "smooth")
    width_opt = ctx.param("width", "medium")
    prev_pal = pal_opt
    prev_style = style_opt

    scroll_y = 0.0
    tape_head_y = -float(rows + 4)
    segs = []

    shade_idx = random.randint(0, _N_SHADES - 1)
    multi_idx = random.randint(0, _N_MULTI - 1)
    cycle_soft = random.randint(0, 1)

    if pal_opt == "shades":
        suite_type = 0
    elif pal_opt == "multi":
        suite_type = 1
    else:
        suite_type = random.randint(0, 1)

    active_soft = 1 if style_opt == "bands" else 0
    cur_colors = []
    color_idx = 0
    bars_left = 0
    last_color = None

    def start_suite(p_mode, s_mode):
        nonlocal suite_type, shade_idx, multi_idx, cycle_soft, active_soft
        nonlocal cur_colors, color_idx, bars_left

        if s_mode == "cycle":
            active_soft = cycle_soft
            cycle_soft = 1 - cycle_soft
        elif s_mode == "bands":
            active_soft = 1
        else:
            active_soft = 0

        if p_mode == "alternate":
            if suite_type == 0:
                suite_type = 1
                target = _unpack_palindrome(_MULTI, multi_idx)
                multi_idx = (multi_idx + 1) % _N_MULTI
            else:
                suite_type = 0
                target = _unpack_palindrome(_SHADES, shade_idx)
                shade_idx = (shade_idx + 1) % _N_SHADES
        elif p_mode == "random":
            if random.random() < 0.5:
                suite_type = 0
                target = _unpack_palindrome(_SHADES, random.randint(0, _N_SHADES - 1))
            else:
                suite_type = 1
                target = _unpack_palindrome(_MULTI, random.randint(0, _N_MULTI - 1))
        elif p_mode == "shades":
            suite_type = 0
            target = _unpack_palindrome(_SHADES, shade_idx)
            shade_idx = (shade_idx + 1) % _N_SHADES
        else:
            suite_type = 1
            target = _unpack_palindrome(_MULTI, multi_idx)
            multi_idx = (multi_idx + 1) % _N_MULTI

        if last_color is not None:
            c_next = target[0]
            cur_colors = [
                _lerp_rgb(last_color, c_next, 0.25),
                _lerp_rgb(last_color, c_next, 0.50),
                _lerp_rgb(last_color, c_next, 0.75),
            ] + target
        else:
            cur_colors = target

        color_idx = 0
        bars_left = random.randint(12, 16)

    def fill_tape(max_y, p_mode, s_mode, w_mode):
        nonlocal tape_head_y, color_idx, bars_left, last_color
        bh = _bar_height(w_mode, row_scale)
        inv_bh = 1.0 / bh
        while tape_head_y < max_y:
            if bars_left <= 0:
                start_suite(p_mode, s_mode)
            c1 = cur_colors[color_idx]
            nxt = (color_idx + 1) % len(cur_colors)
            c2 = cur_colors[nxt]
            end_y = tape_head_y + bh
            segs.append([
                tape_head_y, end_y, inv_bh,
                c1[0], c1[1], c1[2],
                c2[0] - c1[0], c2[1] - c1[1], c2[2] - c1[2],
                active_soft,
            ])
            tape_head_y = end_y
            last_color = c2
            color_idx = nxt
            bars_left -= 1

    start_suite(pal_opt, style_opt)
    fill_tape(float(rows) * 1.5, pal_opt, style_opt, width_opt)

    last_ms = ctx.now_ms()
    while True:
        now = ctx.now_ms()
        dt_ms = now - last_ms
        last_ms = now
        if dt_ms <= 0 or dt_ms > 150:
            dt_ms = FRAME_MS

        pal_opt = ctx.param("palette", "alternate")
        style_opt = ctx.param("style", "smooth")
        width_opt = ctx.param("width", "medium")
        speed = float(ctx.param("speed", 1.0))
        if speed < 0.25:
            speed = 0.25
        elif speed > 3.0:
            speed = 3.0

        if style_opt != prev_style:
            prev_style = style_opt
            if style_opt == "smooth":
                active_soft = 0
                for seg in segs:
                    seg[9] = 0
            elif style_opt == "bands":
                active_soft = 1
                for seg in segs:
                    seg[9] = 1

        if pal_opt != prev_pal:
            prev_pal = pal_opt
            if (pal_opt == "shades" and suite_type != 0) or (pal_opt == "multi" and suite_type != 1):
                bars_left = 0

        scroll_y += base_speed * (dt_ms / 1000.0) * speed
        fill_tape(scroll_y + 4.0 * row_scale, pal_opt, style_opt, width_opt)

        min_y = scroll_y - (rows + 2.0)
        while len(segs) > 1 and segs[0][1] < min_y:
            segs.pop(0)

        _sample_rows(segs, scroll_y, rows, ease_lut, row_r, row_g, row_b)
        _broadcast_fb(fb, row_r, row_g, row_b, cols, rows)
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
