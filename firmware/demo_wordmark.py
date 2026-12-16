"""demo_wordmark.py -- The "LUMI / TRON" wordmark (coordinator scene).

Made for the gift demo on a USB power bank: on the USB rail a 21x32 panel has only ~114 mA for light once the
LEDs' own idle draw and the ESP32 are paid for. So the letters sit on black and every pattern puts most of the
light into one or two letters (or a few pixels) at a time; the rest idle at a low glow. Six patterns cycle inside
the one scene, ~8 s each, cross-fading through that glow:

  power_on  letters switch on one by one with a flash      sweep    a highlight runs across, colours drift
  wave      a breathing wave travels L -> N                 sparkle  random pixels flare and fade
  scan      a scanline wipes down through the letters       breathe  all letters breathe slowly, low

LUMI in the logo's yellow and Tron in its orange, in the minimal proportional 5-row lettering of the wordmark
(L and T tall, the rest x-height), centred, in two treatments:

  horizontal  LUMI over Tron, one blank row between: 17 x 11
  vertical    LUMI down the left, TRON down the right, in square 5x4 capitals, one blank row between letters
              and one blank column between the words: 11 x 19, 3 rows below centre

The `layout` option alternates them (the default) at the start of each power_on redraw, while every letter is
at its near-dark floor, or holds one. The horizontal one fits the 21-wide panels; narrower panels show a
clipped middle.
"""

import math
import random

import lumitron_run

TITLE = "WORDMARK"
# Sim peak ~93 mA of light: fits the 650 mA USB budget (114 mA for light on 21x32) without the current limiter,
# with margin for LED/ESP32 variance the power model doesn't see.
BRIGHTNESS = 0.20
FRAME_MS = 40

YELLOW = (255, 216, 0)   # logo yellow (#FFD800): LUMI
ORANGE = (255, 85, 0)    # logo orange (#FF5500): TRON

# The wordmark's own lettering (minimal, proportional): 5 rows, tall L and T, x-height 3 for the rest
GLYPHS = {
    "L": ("#...", "#...", "#...", "#...", "####"),
    "U": ("....", "....", "#..#", "#..#", "####"),
    "M": (".....", ".....", "##.##", "#.#.#", "#...#"),
    "I": (".", ".", "#", "#", "#"),
    "T": (".#.", "###", ".#.", ".#.", ".#."),
    "r": ("...", "...", "###", "#..", "#.."),
    "o": ("....", "....", "####", "#..#", "####"),
    "n": ("....", "....", "###.", "#..#", "#..#"),
}
WORDS = ("LUMI", "Tron")
# The vertical treatment lights 86 pixels to the horizontal's 57: its colours are scaled by V_GAIN (sRGB; ~0.8x the
# current through the 2.2 LUT) so its worst pattern stays at about the horizontal's share of the USB budget.
V_GAIN = 0.9
V_SHIFT = 3   # rows the vertical block sits below centre
# The vertical treatment's own lettering: square 5x4 capitals, stacked
VGLYPHS = (
    (("#....", "#....", "#....", "#####"),     # L
     ("#...#", "#...#", "#...#", "#####"),     # U
     ("##.##", "#.#.#", "#...#", "#...#"),     # M
     ("#####", "..#..", "..#..", "#####")),    # I
    (("#####", "..#..", "..#..", "..#.."),     # T
     ("####.", "#...#", "####.", "#...#"),     # R
     ("#####", "#...#", "#...#", "#####"),     # O
     ("####.", "#...#", "#...#", "#...#")),    # N
)
GLYPH_H = 5
LETTER_GAP = 1

PATTERNS = ("power_on", "wave", "sweep", "sparkle", "scan", "breathe")
PATTERN_S = 8.0     # each pattern's share of the cycle
CYCLE_S = PATTERN_S * len(PATTERNS)
EDGE_S = 0.6        # cross-fade through the resting glow at each end (cycling only)
REST = 0.30         # resting glow (sRGB scale; ~7 % of full current through the 2.2 LUT)
SPARKS_PER_S = 37.5  # new sparkle flares per second at speed 1 (1.5 a frame at 25 fps)
TWO_PI = 2.0 * math.pi


def layout(cols, rows, vertical=False):
    """Lit pixels of each letter (LUMI then TRON): a list of 8 lists of (fb offset, row from the top).

    Horizontal: the words one above the other. Vertical: each word's letters stacked top to bottom, side by side.
    Either way the whole block is centred and 1 blank pixel separates letters and words."""
    places = []   # (glyph rows, x, y) per letter, block-relative
    if vertical:
        x = 0
        for word in VGLYPHS:
            w = max(len(g[0]) for g in word)
            y = 0
            for g in word:
                places.append((g, x + (w - len(g[0])) // 2, y))
                y += len(g) + LETTER_GAP
            x += w + LETTER_GAP
    else:
        for wi, word in enumerate(WORDS):
            x = 0
            for ch in word:
                places.append((GLYPHS[ch], x, wi * (GLYPH_H + LETTER_GAP)))
                x += len(GLYPHS[ch][0]) + LETTER_GAP
        # centre each line on its own (the words differ in width)
        for wi, word in enumerate(WORDS):
            idx = range(wi * 4, wi * 4 + len(word))
            wid = max(places[i][1] + len(places[i][0][0]) for i in idx)
            full = max(p[1] + len(p[0][0]) for p in places)
            for i in idx:
                g, x, y = places[i]
                places[i] = (g, x + (full - wid) // 2, y)
    bw = max(x + len(g[0]) for g, x, _ in places)
    bh = max(y + len(g) for g, _, y in places)
    x0, y0 = (cols - bw) // 2, (rows - bh) // 2
    if vertical:
        y0 = max(0, min(y0 + V_SHIFT, rows - bh))   # sits a little low, if the panel has the room
    letters = []
    for glyph, gx, gy in places:
        px = []
        for dy, line in enumerate(glyph):
            yt = y0 + gy + dy
            for dx, c in enumerate(line):
                xx = x0 + gx + dx
                if c == "#" and 0 <= xx < cols and 0 <= yt < rows:
                    px.append((((rows - 1 - yt) * cols + xx) * 3, yt))  # fb row 0 is the bottom
        letters.append(px)
    return letters


def _gauss(d):
    return math.exp(-d * d)


def letter_levels(pattern, tp, out):
    """Per-letter level (0..1) for the letter-wide patterns, `tp` seconds into the pattern."""
    for i in range(8):
        if pattern == "power_on":
            start = 0.7 + i * 0.55          # after the fade-in, so the first letter flashes at full strength
            v = 0.04 if tp < start else REST + (1.0 - REST) * math.exp(-(tp - start) * 2.5)
        elif pattern == "wave":
            c = 0.5 + 0.5 * math.cos(TWO_PI * (tp / 2.0 - i / 8.0))   # 2 s period: whole waves per pattern
            v = 0.12 + 0.88 * c ** 6
        elif pattern == "sweep":
            pos = tp / PATTERN_S * 12.0 - 2.0
            v = 0.8 * REST + 0.8 * _gauss((i - pos) / 0.9)
        else:  # breathe
            v = 0.12 + 0.33 * (0.5 - 0.5 * math.cos(TWO_PI * tp / 4.0))
        out[i] = v if v < 1.0 else 1.0


def _row_span(letters, rows):
    first, last = rows, 0
    for p in letters:
        for _, yt in p:
            first = yt if yt < first else first
            last = yt if yt > last else last
    return first, last


def mix(a, b, f):
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)


def _speed(ctx):
    try:
        s = float(ctx.param("speed", 1.0))
    except (TypeError, ValueError):
        return 1.0
    return 0.25 if s < 0.25 else (3.0 if s > 3.0 else s)


async def run(ctx):
    cols, rows, fb = ctx.cols, ctx.rows, ctx.fb
    ctx.out.hue_guard = True      # keep the dim orange orange (the shadow lift would grey its weak green)
    for i in range(len(fb)):
        fb[i] = 0
    mode = ctx.param("layout", "alternate")
    vertical = mode == "vertical"
    letters = layout(cols, rows, vertical)
    npx = sum(len(p) for p in letters)
    gain = V_GAIN if vertical else 1.0
    first_row, last_row = _row_span(letters, rows)
    prev_k, pass_n, swap_pass = None, 0, 1   # pattern passes seen; the pass that last switched (not the first)
    sparks = [0.0] * npx          # sparkle: per-pixel flare, decays each frame
    row_lv = [0.0] * rows         # scan: level per panel row
    lv = [0.0] * 8
    t = 0.0                       # seconds into the cycle; wrapped (MicroPython floats are 32-bit)
    spawn = 0.0
    prev_pattern = None
    last = ctx.now_ms()

    while True:
        now = ctx.now_ms()
        dt = lumitron_run.ticks_diff(now, last) / 1000.0
        last = now
        if dt <= 0 or dt > 0.25:
            dt = FRAME_MS / 1000.0
        speed = _speed(ctx)
        t += dt * speed
        if t >= CYCLE_S:
            t -= CYCLE_S * int(t // CYCLE_S)

        fixed = ctx.param("pattern", "cycle")
        k = int(t // PATTERN_S)
        tp = t - k * PATTERN_S
        cycling = fixed not in PATTERNS
        pattern = PATTERNS[k % len(PATTERNS)] if cycling else fixed
        env = 1.0
        if cycling or pattern == "power_on":   # a single steady pattern doesn't dip every 8 s
            if tp < EDGE_S:
                env = tp / EDGE_S
            elif tp > PATTERN_S - EDGE_S:
                env = (PATTERN_S - tp) / EDGE_S
            env = env * env * (3.0 - 2.0 * env)   # smoothstep
        if pattern != prev_pattern:
            prev_pattern = pattern
            for j in range(npx):
                sparks[j] = 0.0
            spawn = 0.0
        if k != prev_k:
            prev_k = k
            pass_n += 1
        if pattern == "power_on" and mode == "alternate" and pass_n != swap_pass and tp >= EDGE_S:
            # Switch treatment once per redraw, after the fade-in while every letter is still at its dark floor
            swap_pass = pass_n
            for i in range(len(fb)):
                fb[i] = 0
            vertical = not vertical
            letters = layout(cols, rows, vertical)
            first_row, last_row = _row_span(letters, rows)
            npx = sum(len(p) for p in letters)   # the two letterings light different counts
            sparks = [0.0] * npx
            gain = V_GAIN if vertical else 1.0

        per_pixel = pattern in ("sparkle", "scan")
        if pattern == "sparkle":
            decay = 0.88 ** (dt * speed * 25.0)
            for j in range(npx):
                sparks[j] *= decay
            spawn += SPARKS_PER_S * dt * speed       # flare rate follows speed, like the decay
            while spawn >= 1.0:
                spawn -= 1.0
                if npx:
                    sparks[random.getrandbits(16) % npx] = 1.0
        elif pattern == "scan":
            span = last_row - first_row + 7
            sy = first_row - 3 + (tp / 2.0 % 1.0) * span
            for y in range(first_row, last_row + 1):
                row_lv[y] = 0.1 + 0.9 * _gauss((y - sy) / 1.2)
        else:
            letter_levels(pattern, tp, lv)

        j = 0
        for i in range(8):
            px = letters[i]
            base = YELLOW if i < 4 else ORANGE
            if pattern == "sweep":   # colours drift between the two logo colours, from and back to their own
                f = 0.5 + 0.5 * math.sin(TWO_PI * (tp / 4.0 - i / 8.0))
                base = mix(base, mix(YELLOW, ORANGE, f), env)
            r, g, b = base[0] * gain, base[1] * gain, base[2] * gain
            for o, yt in px:
                if per_pixel:
                    if pattern == "sparkle":
                        s = sparks[j]
                        v = 0.2 if s < 0.2 else s
                    else:
                        v = row_lv[yt]
                    j += 1
                else:
                    v = lv[i]
                v = REST + env * (v - REST)
                fb[o] = int(r * v)
                fb[o + 1] = int(g * v)
                fb[o + 2] = int(b * v)
            if not per_pixel:
                j += len(px)
        await ctx.present()


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
