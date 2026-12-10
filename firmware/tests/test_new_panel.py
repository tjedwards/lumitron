"""
Lumitron -- Panel Orientation Identifier
test_new_panel.py: Startup Winding Traversal + Top / Right / Bottom / Left Animation

Auto-loads the installed panel geometry from devices.py (via machine.unique_id()
on MicroPython, or LUMITRON_PROFILE on desktop Python).

Startup & animation sequence:
  0. Startup winding traversal (runs once at boot):
       - Marks LED 0 (origin) in green, sweeps a cyan comet across all raw LEDs
         from 0 -> NUM_LEDS-1 along the physical wire, flashes the last pixel in
         magenta, sweeps back in gold to LED 0, and flashes the origin again.
  1. Repeating orientation showcase:
       - A glowing pixel sprite launches from the center to boop each edge:
           * TOP    (sky cyan   + 'T' + bobbing up arrow)
           * RIGHT  (warm gold  + 'R' + bobbing right arrow)
           * BOTTOM (mint green + 'B' + bobbing down arrow)
           * LEFT   (coral pink + 'L' + bobbing left arrow)
       - Compass finale holds all 4 color-coded edges with T, R, B, L and a
         twinkling center star so orientation and mirroring are unmistakable.
"""

import math
import sys
import time

try:
    import machine
    import neopixel
    IS_MICROPYTHON = True
except ImportError:
    IS_MICROPYTHON = False

if not IS_MICROPYTHON:
    if not hasattr(time, "sleep_ms"):
        time.sleep_ms = lambda ms: time.sleep(ms / 1000.0)
    if not hasattr(time, "ticks_ms"):
        time.ticks_ms = lambda: int(time.time() * 1000)
    if not hasattr(time, "ticks_diff"):
        time.ticks_diff = lambda a, b: a - b

import devices

CFG = devices.get_device_config()
IDX_FLAT = devices.build_index_table(CFG)

PIN_NUM = CFG["pin"]
NUM_COLS = CFG["cols"]
NUM_ROWS = CFG["rows"]
NUM_LEDS = CFG["num_leds"]
BRIGHTNESS = 0.02

# --- Bitmap Glyphs (top-to-bottom rows) ---
FONT_5X7 = {
    "T": (
        "#####",
        "  #  ",
        "  #  ",
        "  #  ",
        "  #  ",
        "  #  ",
        "  #  ",
    ),
    "B": (
        "#### ",
        "#   #",
        "#   #",
        "#### ",
        "#   #",
        "#   #",
        "#### ",
    ),
    "L": (
        "#    ",
        "#    ",
        "#    ",
        "#    ",
        "#    ",
        "#    ",
        "#####",
    ),
    "R": (
        "#### ",
        "#   #",
        "#   #",
        "#### ",
        "#  # ",
        "#   #",
        "#   #",
    ),
}

FONT_3X5 = {
    "T": (
        "###",
        " # ",
        " # ",
        " # ",
        " # ",
    ),
    "B": (
        "## ",
        "# #",
        "## ",
        "# #",
        "## ",
    ),
    "L": (
        "#  ",
        "#  ",
        "#  ",
        "#  ",
        "###",
    ),
    "R": (
        "## ",
        "# #",
        "## ",
        "# #",
        "# #",
    ),
}

CHEVRONS = {
    "TOP": (
        "  #  ",
        " # # ",
        "#   #",
    ),
    "BOTTOM": (
        "#   #",
        " # # ",
        "  #  ",
    ),
    "RIGHT": (
        "#  ",
        " # ",
        "  #",
        " # ",
        "#  ",
    ),
    "LEFT": (
        "  #",
        " # ",
        "#  ",
        " # ",
        "  #",
    ),
}

SIDE_COLORS = {
    "TOP":    (  0, 210, 255),  # Sky cyan
    "RIGHT":  (255, 175,   0),  # Warm gold
    "BOTTOM": (  0, 255, 110),  # Mint green
    "LEFT":   (255,  50, 140),  # Coral pink
}


class MockNeoPixel:
    """Real-time ANSI truecolor terminal simulator for desktop testing."""
    def __init__(self, pin, num_leds):
        self.num_leds = num_leds
        self.pixels = [(0, 0, 0)] * num_leds
        self.status = ""
        sys.stdout.write("\033[?25l\033[2J\033[H")
        sys.stdout.flush()

    def __del__(self):
        sys.stdout.write("\033[?25h\n")
        sys.stdout.flush()

    def __setitem__(self, index, val):
        self.pixels[index] = val

    def __getitem__(self, index):
        return self.pixels[index]

    def set_status(self, text):
        self.status = text

    def write(self):
        hdr = (
            "\033[H=== LUMITRON: PANEL ORIENTATION (%dx%d, %s) ===\n"
            % (NUM_COLS, NUM_ROWS, CFG["origin"])
        )
        lines = [hdr]
        lines.append("Status: %s\033[K\n\n" % self.status)
        inv_b = 1.0 / max(0.01, BRIGHTNESS)

        for row in range(NUM_ROWS - 1, -1, -1):
            row_str = ["%2d |" % row]
            row_off = row * NUM_COLS
            for col in range(NUM_COLS):
                r, g, b = self.pixels[IDX_FLAT[row_off + col]]
                if r == 0 and g == 0 and b == 0:
                    row_str.append("..")
                else:
                    cr = min(255, int(r * inv_b))
                    cg = min(255, int(g * inv_b))
                    cb = min(255, int(b * inv_b))
                    row_str.append("\033[38;2;%d;%d;%dm##\033[0m" % (cr, cg, cb))
            row_str.append("|\n")
            lines.append("".join(row_str))

        lines.append("   +" + "--" * NUM_COLS + "+\n")
        lines.append("Press Ctrl+C to exit.\n")
        sys.stdout.write("".join(lines))
        sys.stdout.flush()


if IS_MICROPYTHON:
    pin = machine.Pin(PIN_NUM, machine.Pin.OUT)
    np = neopixel.NeoPixel(pin, NUM_LEDS)
else:
    np = MockNeoPixel(None, NUM_LEDS)


def scale(rgb, factor=1.0):
    s = BRIGHTNESS * factor
    return (
        min(255, max(0, int(rgb[0] * s + 0.5))),
        min(255, max(0, int(rgb[1] * s + 0.5))),
        min(255, max(0, int(rgb[2] * s + 0.5))),
    )


def blend(c1, c2, t):
    inv = 1.0 - t
    return (
        int(c1[0] * inv + c2[0] * t + 0.5),
        int(c1[1] * inv + c2[1] * t + 0.5),
        int(c1[2] * inv + c2[2] * t + 0.5),
    )


def clear():
    off = (0, 0, 0)
    for i in range(NUM_LEDS):
        np[i] = off
    np.write()


def set_status(msg):
    if IS_MICROPYTHON:
        print(msg)
    else:
        np.set_status(msg)


# --- Lightweight Frame Helpers ---
_prev_lit = set()
_curr_lit = set()


def frame_begin():
    global _curr_lit
    _curr_lit = set()


def set_px(x, y, rgb, factor=1.0):
    if 0 <= x < NUM_COLS and 0 <= y < NUM_ROWS:
        idx = IDX_FLAT[y * NUM_COLS + x]
        np[idx] = scale(rgb, factor)
        _curr_lit.add(idx)


def frame_show(frame_ms=36, t_start=None):
    global _prev_lit
    off = (0, 0, 0)
    for idx in _prev_lit:
        if idx not in _curr_lit:
            np[idx] = off
    _prev_lit = _curr_lit
    np.write()
    if t_start is not None:
        elapsed = time.ticks_diff(time.ticks_ms(), t_start)
        rem = frame_ms - elapsed
        if rem > 0:
            time.sleep_ms(rem)
    else:
        time.sleep_ms(frame_ms)


def draw_bitmap(bitmap, x0, y_bottom, rgb, factor=1.0):
    """Draw a list of strings (top row first) with bottom-left at (x0, y_bottom)."""
    h = len(bitmap)
    for r, row_str in enumerate(bitmap):
        py = y_bottom + (h - 1 - r)
        for c, ch in enumerate(row_str):
            if ch != " ":
                set_px(x0 + c, py, rgb, factor)


def draw_corner_ticks(factor=0.35):
    """Subtle cool-white corner dots so the full panel boundary stays visible."""
    c = (180, 190, 220)
    for cx, cy in (
        (0, 0),
        (NUM_COLS - 1, 0),
        (0, NUM_ROWS - 1),
        (NUM_COLS - 1, NUM_ROWS - 1),
    ):
        set_px(cx, cy, c, factor)


def draw_sprite(bx, by, rgb, twinkle=0.0):
    """Cute glowing 3x3 pixel sprite centered at (bx, by)."""
    core = blend(rgb, (255, 255, 255), 0.7)
    halo = 0.45 + 0.25 * math.sin(twinkle)
    set_px(bx, by, core, 1.0)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        set_px(bx + dx, by + dy, rgb, halo)


def draw_edge_ripple(side, rgb, progress):
    """Ripple light outward from the midpoint of an edge (progress 0.0 -> 1.0)."""
    cx = NUM_COLS // 2
    cy = NUM_ROWS // 2
    white = (255, 255, 255)

    if side in ("TOP", "BOTTOM"):
        ey = NUM_ROWS - 1 if side == "TOP" else 0
        reach = progress * (NUM_COLS * 0.55)
        for x in range(NUM_COLS):
            d = abs(x - cx)
            if d <= reach:
                front = max(0.0, 1.0 - abs(reach - d) * 0.65)
                set_px(x, ey, blend(rgb, white, front * 0.75), 1.0)
    else:
        ex = NUM_COLS - 1 if side == "RIGHT" else 0
        reach = progress * (NUM_ROWS * 0.55)
        for y in range(NUM_ROWS):
            d = abs(y - cy)
            if d <= reach:
                front = max(0.0, 1.0 - abs(reach - d) * 0.65)
                set_px(ex, y, blend(rgb, white, front * 0.75), 1.0)


def animate_side(side, letter, rgb):
    """
    3-beat showcase for one edge:
      1. Sprite launches from center toward the edge with a comet trail.
      2. Boop! Edge ripples outward with two tiny bouncing sparks.
      3. Letter + gently bobbing directional chevron glow beside the lit edge.
    """
    cx = NUM_COLS // 2
    cy = NUM_ROWS // 2
    use_small = NUM_COLS < 16 or NUM_ROWS < 22
    glyph = (FONT_3X5 if use_small else FONT_5X7)[letter]
    gw = len(glyph[0])
    gh = len(glyph)
    chev = CHEVRONS[side]
    cw = len(chev[0])
    ch = len(chev)

    if side == "TOP":
        tx, ty = cx, NUM_ROWS - 1
    elif side == "BOTTOM":
        tx, ty = cx, 0
    elif side == "RIGHT":
        tx, ty = NUM_COLS - 1, cy
    else:
        tx, ty = 0, cy

    set_status("%s (%s)" % (side, letter))

    # Beat 1: Sprite hops from center to the edge with a fading trail
    trail = []
    launch_steps = 14
    for step in range(launch_steps + 1):
        t0 = time.ticks_ms()
        u = step / float(launch_steps)
        e = 1.0 - (1.0 - u) * (1.0 - u)
        bx = int(cx + (tx - cx) * e + 0.5)
        by = int(cy + (ty - cy) * e + 0.5)
        trail.append((bx, by))
        if len(trail) > 6:
            trail.pop(0)

        frame_begin()
        draw_corner_ticks(0.35)
        n_tr = len(trail)
        for i, (px, py) in enumerate(trail[:-1]):
            frac = (i + 1) / float(n_tr)
            set_px(px, py, rgb, 0.35 + 0.4 * frac)
        draw_sprite(bx, by, rgb, step * 0.6)
        frame_show(34, t0)

    # Beat 2: Boop ripple + bouncing sparks
    ripple_steps = 14
    for step in range(ripple_steps):
        t0 = time.ticks_ms()
        prog = (step + 1) / float(ripple_steps)
        frame_begin()
        draw_corner_ticks(0.35)
        draw_edge_ripple(side, rgb, prog)

        bounce = int(math.sin(prog * math.pi) * 3.0 + 0.5)
        spread = 1 + int(prog * 4)
        spark_c = blend(rgb, (255, 255, 255), 0.65)
        if side == "TOP":
            set_px(cx - spread, NUM_ROWS - 1 - bounce, spark_c, 0.85)
            set_px(cx + spread, NUM_ROWS - 1 - bounce, spark_c, 0.85)
        elif side == "BOTTOM":
            set_px(cx - spread, bounce, spark_c, 0.85)
            set_px(cx + spread, bounce, spark_c, 0.85)
        elif side == "RIGHT":
            set_px(NUM_COLS - 1 - bounce, cy - spread, spark_c, 0.85)
            set_px(NUM_COLS - 1 - bounce, cy + spread, spark_c, 0.85)
        else:
            set_px(bounce, cy - spread, spark_c, 0.85)
            set_px(bounce, cy + spread, spark_c, 0.85)

        frame_show(36, t0)

    # Beat 3: Letter + gently bobbing chevron + gliding edge shimmer
    hold_steps = 44
    chev_col = blend(rgb, (255, 255, 255), 0.5)
    for step in range(hold_steps):
        t0 = time.ticks_ms()
        bob = 1 if ((step // 6) % 2 == 0) else 0
        pulse = 0.82 + 0.18 * math.sin(step * 0.32)

        frame_begin()
        draw_corner_ticks(0.35)
        draw_edge_ripple(side, rgb, 1.0)

        if side in ("TOP", "BOTTOM"):
            ey = NUM_ROWS - 1 if side == "TOP" else 0
            set_px((step * 2) % NUM_COLS, ey, (255, 255, 255), 1.0)
        else:
            ex = NUM_COLS - 1 if side == "RIGHT" else 0
            set_px(ex, (step * 2) % NUM_ROWS, (255, 255, 255), 1.0)

        if side == "TOP":
            gy = max(2, NUM_ROWS - 3 - ch - 2 - gh)
            draw_bitmap(glyph, cx - gw // 2, gy, rgb, pulse)
            draw_bitmap(chev, cx - cw // 2, NUM_ROWS - 2 - ch + bob - 1, chev_col, 1.0)
        elif side == "BOTTOM":
            gy = min(NUM_ROWS - gh - 2, 2 + ch + 2)
            draw_bitmap(glyph, cx - gw // 2, gy, rgb, pulse)
            draw_bitmap(chev, cx - cw // 2, 2 + (1 - bob), chev_col, 1.0)
        elif side == "RIGHT":
            gx = max(2, NUM_COLS - 3 - cw - 2 - gw)
            draw_bitmap(glyph, gx, cy - gh // 2, rgb, pulse)
            draw_bitmap(chev, NUM_COLS - 2 - cw + bob - 1, cy - ch // 2, chev_col, 1.0)
        else:
            gx = min(NUM_COLS - gw - 2, 2 + cw + 2)
            draw_bitmap(glyph, gx, cy - gh // 2, rgb, pulse)
            draw_bitmap(chev, 2 + (1 - bob), cy - ch // 2, chev_col, 1.0)

        frame_show(38, t0)


def run_compass():
    """Identify TOP, RIGHT, BOTTOM, and LEFT, then hold a 4-way compass finale."""
    for side, letter in (("TOP", "T"), ("RIGHT", "R"), ("BOTTOM", "B"), ("LEFT", "L")):
        animate_side(side, letter, SIDE_COLORS[side])

    set_status("TOP=Cyan(T)  RIGHT=Gold(R)  BOTTOM=Green(B)  LEFT=Pink(L)")
    cx = NUM_COLS // 2
    cy = NUM_ROWS // 2
    use_small = NUM_COLS < 16 or NUM_ROWS < 22
    font = FONT_3X5 if use_small else FONT_5X7
    gw = len(font["T"][0])
    gh = len(font["T"])

    finale_steps = 80
    for step in range(finale_steps):
        t0 = time.ticks_ms()
        frame_begin()

        for x in range(1, NUM_COLS - 1):
            set_px(x, NUM_ROWS - 1, SIDE_COLORS["TOP"], 0.85)
            set_px(x, 0, SIDE_COLORS["BOTTOM"], 0.85)
        for y in range(1, NUM_ROWS - 1):
            set_px(NUM_COLS - 1, y, SIDE_COLORS["RIGHT"], 0.85)
            set_px(0, y, SIDE_COLORS["LEFT"], 0.85)
        draw_corner_ticks(0.75)

        pulse = 0.85 + 0.15 * math.sin(step * 0.25)
        draw_bitmap(font["T"], cx - gw // 2, NUM_ROWS - 2 - gh, SIDE_COLORS["TOP"], pulse)
        draw_bitmap(font["B"], cx - gw // 2, 2, SIDE_COLORS["BOTTOM"], pulse)
        draw_bitmap(font["L"], 2, cy - gh // 2, SIDE_COLORS["LEFT"], pulse)
        draw_bitmap(font["R"], NUM_COLS - 2 - gw, cy - gh // 2, SIDE_COLORS["RIGHT"], pulse)

        # Twinkling center star (alternates between + and x on larger panels)
        star_col = (255, 245, 200)
        set_px(cx, cy, (255, 255, 255), 1.0)
        if not use_small:
            if (step // 5) % 2 == 0:
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    set_px(cx + dx, cy + dy, star_col, 0.75)
            else:
                for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
                    set_px(cx + dx, cy + dy, star_col, 0.65)

        frame_show(40, t0)


def run_traversal():
    """
    Quick startup sweep along all raw LEDs in physical wire order (0 -> last -> 0).
    Reveals the ribbon winding pattern and highlights the first (green) and
    last (magenta) pixels before clearing for the compass animation.
    """
    last_idx = NUM_LEDS - 1
    step = max(1, (NUM_LEDS + 60) // 115)   # ~2.5s per direction on 672-693 LEDs
    tail_len = max(10, step * 3)
    frame_ms = 22

    first_col = (  0, 255,  90)  # Green marker for LED 0 (origin)
    last_col  = (255,  40, 200)  # Magenta marker for last LED
    fwd_head  = (220, 255, 255)  # Bright cyan-white forward head
    fwd_tail  = (  0, 170, 255)  # Cyan-blue forward tail
    rev_head  = (255, 245, 200)  # Warm white-gold reverse head
    rev_tail  = (255, 130,   0)  # Amber-gold reverse tail
    off = (0, 0, 0)

    prev = set()

    def show_raw(curr, wait_ms=frame_ms, t_start=None):
        nonlocal prev
        for idx in prev:
            if idx not in curr:
                np[idx] = off
        prev = curr
        np.write()
        if t_start is not None:
            rem = wait_ms - time.ticks_diff(time.ticks_ms(), t_start)
            if rem > 0:
                time.sleep_ms(rem)
        else:
            time.sleep_ms(wait_ms)

    def pulse_endpoint(idx, col, keep_other=None, other_col=None, pulses=8):
        for p in range(pulses):
            t0 = time.ticks_ms()
            curr = set()
            if keep_other is not None:
                np[keep_other] = scale(other_col, 0.55)
                curr.add(keep_other)
            boost = 0.65 + 0.35 * math.sin(p * 0.9)
            c = blend(col, (255, 255, 255), 0.5 if (p % 2 == 0) else 0.0)
            np[idx] = scale(c, boost)
            curr.add(idx)
            show_raw(curr, 55, t0)

    # 1. Highlight LED 0 (first pixel / origin)
    set_status("[TRAVERSAL] Origin: LED 0 (green)")
    pulse_endpoint(0, first_col, pulses=7)

    # 2. Forward sweep: 0 -> NUM_LEDS - 1
    set_status("[TRAVERSAL] Forward: LED 0 -> %d" % last_idx)
    pos = 0
    while True:
        t0 = time.ticks_ms()
        curr = set()
        # Keep origin subtly lit as a reference anchor
        np[0] = scale(first_col, 0.55)
        curr.add(0)
        for k in range(tail_len):
            idx = pos - k
            if idx < 0:
                break
            frac = 1.0 - (k / float(tail_len))
            col = fwd_head if k == 0 else blend(fwd_tail, fwd_head, frac * 0.4)
            np[idx] = scale(col, 0.3 + 0.7 * frac)
            curr.add(idx)
        show_raw(curr, frame_ms, t0)
        if pos >= last_idx:
            break
        pos = min(last_idx, pos + step)

    # 3. Highlight last pixel (keep origin softly lit so both endpoints are visible)
    set_status("[TRAVERSAL] End: LED %d (magenta) | Origin: LED 0 (green)" % last_idx)
    pulse_endpoint(last_idx, last_col, keep_other=0, other_col=first_col, pulses=10)

    # 4. Reverse sweep: NUM_LEDS - 1 -> 0
    set_status("[TRAVERSAL] Reverse: LED %d -> 0" % last_idx)
    pos = last_idx
    while True:
        t0 = time.ticks_ms()
        curr = set()
        np[last_idx] = scale(last_col, 0.55)
        curr.add(last_idx)
        for k in range(tail_len):
            idx = pos + k
            if idx > last_idx:
                break
            frac = 1.0 - (k / float(tail_len))
            col = rev_head if k == 0 else blend(rev_tail, rev_head, frac * 0.4)
            np[idx] = scale(col, 0.3 + 0.7 * frac)
            curr.add(idx)
        show_raw(curr, frame_ms, t0)
        if pos <= 0:
            break
        pos = max(0, pos - step)

    # 5. Arrive back at LED 0
    set_status("[TRAVERSAL] Back at Origin: LED 0 (green)")
    pulse_endpoint(0, first_col, pulses=7)

    # Clear every raw LED (including sacrificial U-turn LEDs) before compass mode
    clear()
    _prev_lit.clear()


def main():
    clear()
    try:
        run_traversal()
        while True:
            run_compass()
    except KeyboardInterrupt:
        clear()
        print("\nOrientation test stopped.")


if __name__ == "__main__":
    main()
