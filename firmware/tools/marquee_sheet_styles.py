"""Headless harness + style contact sheet for the Marquee scene (used by marquee_sheet.py)."""

import asyncio
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["LUMITRON_HEADLESS"] = "1"
os.environ["LUMITRON_RAIL"] = "main"



import devices  # noqa: E402
import demo_marquee  # noqa: E402
import lumitron_run  # noqa: E402
import lumitron_time  # noqa: E402
from lumitron_power import Power  # noqa: E402

CLOCK = (2026, 12, 3, 10, 10, 0, 3, 337, False)
FEED_ALERT = [("a", 9, "{warn} Wind Advisory until 6:00 PM")]
FEED = [
    ("s", 0, "icon=pcloud temp=72 unit=F hi=78 lo=61"),
    ("w", 0, "{pcloud} 72{deg}F Partly cloudy, feels 70{deg}"),
    ("f", 0, "Tomorrow {rain} 64{deg}/55{deg} 70% rain"),
    ("n", 0, "BBC: Example headline about something"),
    ("n", 0, "NPR: Another story from the news desk today"),
]


def pin_clock():
    lumitron_time.time_valid = lambda: True
    lumitron_time.local_time = lambda tz_hours=None, use_dst=None: CLOCK


class FakeLink:
    """Stands in for MarqueeReceiver: a fixed feed, no socket."""
    feed_items = None

    last = None

    def __init__(self, port=0):
        FakeLink.last = self
        self.version = 1
        self.items_ = list(FakeLink.feed_items or [])
        self.closed = False

    def configure(self, news="off", feed_url=""):
        pass

    def poll(self, now=None):
        return False

    def items(self, now=None):
        return sorted(self.items_, key=lambda t: -t[1])

    def close(self):
        self.closed = True


def run_scene(profile="21x32", params=None, frames=300, feed=None, seed=7, snap_at=(), rail="main", hook=None):
    """Run the scene headless. Returns (ctx, snaps) where snaps maps frame -> list of (r,g,b) rows from the top."""
    os.environ["LUMITRON_RAIL"] = rail
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    pin_clock()
    cfg = devices.get_device_config(profile)
    power = Power(cfg)
    ctx = lumitron_run.make_ctx("marquee", demo_marquee.BRIGHTNESS, demo_marquee.FRAME_MS,
                                params=dict(params or {}, port=0), cfg=cfg, power=power)
    ctx.coordinated = True
    ctx.max_frames = frames
    snaps = {}
    orig = ctx.out.present

    def present(raw=False):
        r = orig(raw)
        n = ctx.frame_no + 1
        if n in snap_at:
            fb = ctx.fb
            cols, rows = ctx.cols, ctx.rows
            snaps[n] = [[(fb[((rows - 1 - y) * cols + x) * 3], fb[((rows - 1 - y) * cols + x) * 3 + 1],
                          fb[((rows - 1 - y) * cols + x) * 3 + 2]) for x in range(cols)] for y in range(rows)]
        if hook:
            hook(ctx)
        return r

    ctx.out.present = present
    FakeLink.feed_items = feed
    real = demo_marquee.lumitron_marquee_link.MarqueeReceiver
    demo_marquee.lumitron_marquee_link.MarqueeReceiver = FakeLink
    real_out = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(demo_marquee.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        sys.stdout.close()
        sys.stdout = real_out
        demo_marquee.lumitron_marquee_link.MarqueeReceiver = real
    return ctx, snaps


def blit(im, img, x0, y0, scale):
    px = im.load()
    for y, row in enumerate(img):
        for x, c in enumerate(row):
            if c == (0, 0, 0):
                c = (4, 4, 6)
            for dy in range(scale - 1):
                for dx in range(scale - 1):
                    px[x0 + x * scale + dx, y0 + y * scale + dy] = c


CASES = [
    ("ticker amber", {"style": "ticker"}),
    ("ticker neon", {"style": "ticker", "theme": "neon"}),
    ("ticker rainbow classic", {"style": "ticker", "theme": "rainbow", "font": "classic"}),
    ("ticker broadway", {"style": "ticker", "theme": "broadway"}),
    ("ticker matrix", {"style": "ticker", "theme": "matrix"}),
    ("ticker sunset bold", {"style": "ticker", "theme": "sunset", "font": "bold"}),
    ("ticker ice big", {"style": "ticker", "theme": "ice", "font": "big"}),
    ("ticker vaporwave", {"style": "ticker", "theme": "vaporwave"}),
    ("cards", {"style": "cards", "message": "Hello from Lumitron {heart}"}),
    ("departure", {"style": "departure", "message": "Hello from Lumitron {heart}"}),
    ("stacked", {"style": "stacked", "message": "OPEN LATE"}),
    ("drum", {"style": "drum", "theme": "neon"}),
    ("wave", {"style": "wave", "theme": "rainbow"}),
    ("diagonal", {"style": "diagonal"}),
    ("dashboard", {"dashboard": True}),
    ("alert", {"message": "x"}),
    ("left ticker", {"orientation": "left", "message": "Hello from Lumitron {heart}"}),
    ("right drum", {"orientation": "right", "style": "drum", "theme": "sunset"}),
]
MSG = "Hello from Lumitron {heart}"


def styles_sheet(scale=6, profile="21x32"):
    from PIL import Image
    frames_per = [40, 100, 160, 220, 280, 340]
    cell_w = 21 * scale + 14
    rows_n = 32 * scale + 22
    img_w = cell_w * len(frames_per) + 10
    cases = CASES
    im = Image.new("RGB", (img_w, rows_n * len(cases) + 10), (14, 14, 18))
    for ci, (name, params) in enumerate(cases):
        p = dict({"message": MSG, "hold": 1.0}, **params)
        ctx, snaps = run_scene(profile, p, frames=max(frames_per) + 1, feed=(FEED + FEED_ALERT if name == "alert" else FEED), snap_at=frames_per)
        for k, f in enumerate(frames_per):
            img = snaps.get(f)
            if img:
                if len(img) > 32:
                    pass
                blit(im, img, 10 + k * cell_w, 8 + ci * rows_n + 14, scale)
    return im
