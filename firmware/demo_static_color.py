"""demo_static_color.py -- "Static color": the whole panel in one colour, or a gradient (coordinator scene).

Options (scenes.py):
  color             the base colour
  h_grad / h_color  horizontal gradient: base on the left -> h_color on the right
  v_grad / v_color  vertical gradient: base at the top -> v_color at the bottom
  blend             how the two gradients combine when both are on: average, multiply, screen, add

The frame is redrawn only when an option changes; otherwise it is re-presented when the coordinator asks
(overlays, brightness), like Blank. The power limiter scales it to the rail's budget every frame.
"""

import lumitron_run

TITLE = "STATIC COLOR"
BRIGHTNESS = 0.10
FRAME_MS = 100

DEFAULT_COLOR = (255, 140, 60)
DEFAULT_H = (60, 120, 255)
DEFAULT_V = (255, 60, 160)
BLENDS = ("average", "multiply", "screen", "add")


def _rgb(v, default):
    try:
        r, g, b = v
        return (max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b))))
    except (TypeError, ValueError):
        return default


def _lerp(a, b, f):
    return (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f)


def _blend(h, v, mode):
    if mode == "multiply":
        return (h[0] * v[0] / 255.0, h[1] * v[1] / 255.0, h[2] * v[2] / 255.0)
    if mode == "screen":
        return tuple(255.0 - (255.0 - h[i]) * (255.0 - v[i]) / 255.0 for i in range(3))
    if mode == "add":
        return tuple(min(255.0, h[i] + v[i]) for i in range(3))
    return ((h[0] + v[0]) * 0.5, (h[1] + v[1]) * 0.5, (h[2] + v[2]) * 0.5)


def settings(ctx):
    """The options that shape the frame, as a comparable tuple."""
    base = _rgb(ctx.param("color", DEFAULT_COLOR), DEFAULT_COLOR)
    hg = bool(ctx.param("h_grad", False))
    vg = bool(ctx.param("v_grad", False))
    hc = _rgb(ctx.param("h_color", DEFAULT_H), DEFAULT_H) if hg else None
    vc = _rgb(ctx.param("v_color", DEFAULT_V), DEFAULT_V) if vg else None
    mode = ctx.param("blend", "average")
    if mode not in BLENDS:
        mode = "average"
    return (base, hc, vc, mode if hg and vg else None)


def render(fb, cols, rows, s):
    """fb rows run bottom-up: row rows-1 is the top of the panel."""
    base, hc, vc, mode = s
    for y in range(rows):
        fy = (rows - 1 - y) / (rows - 1) if rows > 1 else 0.0       # 0 at the top, 1 at the bottom
        vcol = _lerp(base, vc, fy) if vc else None
        for x in range(cols):
            if hc:
                hcol = _lerp(base, hc, x / (cols - 1) if cols > 1 else 0.0)
                c = _blend(hcol, vcol, mode) if vcol else hcol
            else:
                c = vcol or base
            o = (y * cols + x) * 3
            fb[o] = int(c[0])
            fb[o + 1] = int(c[1])
            fb[o + 2] = int(c[2])


async def run(ctx):
    cols, rows, fb = ctx.cols, ctx.rows, ctx.fb
    cur = None
    while True:
        s = settings(ctx)
        if s != cur:
            cur = s
            render(fb, cols, rows, s)
            await ctx.present()
        elif ctx.virtual_clock or ctx.max_frames or ctx.needs_refresh():
            await ctx.present()
        else:
            await lumitron_run.sleep_ms(FRAME_MS)


if __name__ == "__main__":
    lumitron_run.standalone(run, TITLE, brightness=BRIGHTNESS, frame_ms=FRAME_MS)
