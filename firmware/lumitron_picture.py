"""
lumitron_picture.py -- "show picture" (share codes): the hidden `picture` scene and its badge.

The PC decodes a share code (protocol/SHARECODE.md), fits it to this panel and sends the
uncompressed format-1 body over TCP 5008 `show_picture` (PROTOCOL.md section 5). The panel never
inflates anything: it checks the body, keeps it in RAM, plays it as a lease (N loops, at most
MAX_PLAY_MS) and then shows a small pulsing badge in the top-right corner until the PC sends
`picture` with action "dismiss".

TODO(dnd): there are no do-not-disturb hours on the panel yet. When they exist, a picture that
arrives during them should only queue (badge on, no playback) and play when they end.

Body (all checked here): w h frames loops delay_ms:u16le pal(1..16) + pal*RGB + frames*ceil(w*h/2)
4bpp indices, top row first, high nibble first. Only explicit palettes (the PC expands built-ins).
"""

from lumitron_out import Overlay
from lumitron_run import ticks_ms

TITLE = "PICTURE"
BRIGHTNESS = 0.15
FRAME_MS = 20
HIDE_OVERLAYS = ("picture", "clock", "marquee")  # the badge and overlays stay off a friend's picture

FMT = 1
MAX_BODY = 16384
DEFAULT_LOOPS = 3
STILL_MS = 8000
MAX_PLAY_MS = 60000
BADGE_COLOR = (0, 150, 255)

_pic = None         # the parsed picture (dict) or None
_seq = 0
_badge = None       # Badge overlay, created on the first picture


def parse(body, cols, rows):
    """Check a show_picture body for this panel. Returns a dict or raises ValueError."""
    n = len(body)
    if n < 7 or n > MAX_BODY:
        raise ValueError("bad length")
    w, h, nfr, loops = body[0], body[1], body[2], body[3]
    delay = body[4] | (body[5] << 8)
    pal = body[6]
    if (w, h) != (cols, rows):
        raise ValueError("picture is %dx%d, this panel is %dx%d" % (w, h, cols, rows))
    if not 1 <= nfr <= 32:
        raise ValueError("bad frame count")
    if nfr == 1:
        if loops or delay:
            raise ValueError("a still picture has loops 0 and delay 0")
    elif not 20 <= delay <= 10000:
        raise ValueError("bad delay")
    if not 1 <= pal <= 16:
        raise ValueError("bad palette")
    fsize = (w * h + 1) // 2
    off = 7 + 3 * pal
    if n != off + nfr * fsize:
        raise ValueError("bad length")
    # Indices >= pal draw black (the PC has already rejected them): no per-pixel scan here
    colors = [(body[7 + 3 * i], body[8 + 3 * i], body[9 + 3 * i]) for i in range(pal)]
    colors += [(0, 0, 0)] * (16 - pal)
    return {"w": w, "h": h, "frames": nfr, "loops": loops, "delay": delay, "pal": colors,
            "data": body, "off": off, "fsize": fsize}


def play_ms(pic):
    if pic["frames"] == 1:
        ms = STILL_MS
    else:
        ms = (pic["loops"] or DEFAULT_LOOPS) * pic["frames"] * pic["delay"]
    return MAX_PLAY_MS if ms > MAX_PLAY_MS else ms


def show(coord, pic):
    """Keep `pic`, light the badge (hidden while the scene plays) and play it as a lease.
    Returns the lease length in seconds. A newer picture replaces the one playing."""
    global _pic, _seq
    _pic = pic
    _seq += 1
    badge(coord, True)
    for_s = (play_ms(pic) + coord.fade_ms * 2) / 1000.0
    err = coord.request_scene("picture", for_s, {"seq": _seq})
    if err:
        raise ValueError(err)
    return for_s


def badge(coord, on):
    global _badge
    cols, rows = coord.cfg["cols"], coord.cfg["rows"]
    if _badge is None or _badge.cols != cols or _badge.rows != rows:
        if not on:
            return
        _badge = Badge(cols, rows)
    _badge.visible = bool(on)
    keep_badge(coord)


def keep_badge(coord):
    """Put a lit badge (back) on the overlay list; a config apply or rotation rebuilds it and calls this."""
    global _badge
    b = _badge
    if b is not None and b.visible:
        cols, rows = coord.cfg["cols"], coord.cfg["rows"]
        if b.cols != cols or b.rows != rows:
            b = _badge = Badge(cols, rows)
        if b not in coord.out.overlays:
            coord.out.overlays.append(b)


def dismiss(coord):
    """Badge off, and stop the picture: playing (release its lease) or still queued behind a fade."""
    badge(coord, False)
    if coord.current == "picture":
        coord.request_release()
    if coord.pending is not None and coord.pending.get("scene") == "picture":
        coord.pending = None
    if coord.switch_to == "picture":
        coord.switch_to = "reload" if coord._reload else None


def replay(coord):
    if _pic is None:
        raise ValueError("no picture")
    return show(coord, _pic)


def state():
    """The `picture` key of the state reply."""
    if _pic is None:
        return None
    return {"w": _pic["w"], "h": _pic["h"], "frames": _pic["frames"],
            "badge": bool(_badge is not None and _badge.visible)}


def draw(fb, pic, k, cols, rows):
    """Frame k into fb (row-major, y = 0 at the bottom; the picture's row 0 is the top)."""
    pal = pic["pal"]
    data = pic["data"]
    base = pic["off"] + k * pic["fsize"]
    i = 0
    for r in range(rows):
        o = (rows - 1 - r) * cols * 3
        for _ in range(cols):
            b = data[base + (i >> 1)]
            c = pal[(b & 15) if i & 1 else (b >> 4)]
            fb[o] = c[0]
            fb[o + 1] = c[1]
            fb[o + 2] = c[2]
            o += 3
            i += 1


async def run(ctx):
    ctx.set_brightness(ctx.param("brightness", BRIGHTNESS))
    pic = _pic
    fb = ctx.fb
    if pic is None or (pic["w"], pic["h"]) != (ctx.cols, ctx.rows):
        for i in range(len(fb)):
            fb[i] = 0
        while True:
            await ctx.hold(1000)
    if pic["frames"] == 1:
        draw(fb, pic, 0, ctx.cols, ctx.rows)
        while True:                      # the lease ends it
            await ctx.hold(1000)
    while True:
        for k in range(pic["frames"]):
            draw(fb, pic, k, ctx.cols, ctx.rows)
            await ctx.hold(pic["delay"])


class Badge(Overlay):
    """A pulsing 1x1 (11-column) or 2x2 (21-column) dot in the top-right corner."""

    name = "picture"

    def __init__(self, cols, rows):
        self.cols = cols
        self.rows = rows
        n = 2 if cols >= 20 else 1
        self.px = [y * cols + x for y in range(rows - n, rows) for x in range(cols - n, cols)]
        self._step = -1
        self.visible = True

    def _level(self):
        ph = (ticks_ms() // 125) % 16          # 2 s cycle in 16 steps
        return ph if ph < 8 else 16 - ph       # 0..8

    def changed(self):
        return self._level() != self._step

    def draw(self, out):
        lv = self._level()
        self._step = lv
        r, g, b = out.ov_rgb(BADGE_COLOR, 0.01 + 0.005 * lv)   # clock-overlay range
        for p in self.px:
            out.ov_set(p, r, g, b)
