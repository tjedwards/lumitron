#!/usr/bin/env python3
"""
tools/export_scene_thumbs.py -- Render every scene in scenes.SCENES headless and write
one representative frame per scene as a 21x31 sRGB PNG, plus scenes_meta.json, for the
Lumitron Manager in host/.

  python3 tools/export_scene_thumbs.py                  # into ../host/src/lumitron_host/lumitron_assets/
  python3 tools/export_scene_thumbs.py --out /tmp/thumbs --seconds 8 --scale 10
  python3 tools/export_scene_thumbs.py fire clock       # only these scenes (meta is still complete)

Output:
  <name>.png          21x31 (the panel profile), static, sRGB, top row = top of the panel
  scenes_meta.json    {name: {"title", "kind", "color": "#rrggbb"}}; color is the
                      mean of the frame's lit pixels (black background left out), so dark
                      scenes still get a usable tint for the HUD icon

Fidelity:
  - normal scenes: the 8-bit sRGB frame buffer (ctx.fb), not the PWM buffer (which
    posterises dim scenes such as fire / clock); overlays are left out
  - raw scenes (present(raw=True): the parallax forest / desert) write PWM values into
    np.buf: they render with the brightness raised to near full scale (no current
    limit) and every pixel goes back through the inverse of the LUT the scene used.
    HDR cores (sun, fireflies) are added at their panel strength in PWM terms, and a
    pixel brighter than the LUT's white is scaled down as a whole before the inversion,
    so highlights keep their hue instead of clipping per channel
  - deterministic: LUMITRON_SEED (virtual clock + seeded random) per scene, the
    clock is pinned to 10:10, `mouse` is driven by tools/check_runtime.FakeMouse and
    `screen` gets a test pattern (a small desktop) from a mocked ScreenReceiver
  - representative frame: the most lit / colourful of the snapshots taken over the
    second half of the run (so fade-ins and first-frame artefacts are skipped)

Needs Pillow (system python3 has it).
"""

import argparse
import asyncio
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
PROFILE = "21x31"
os.environ["LUMITRON_HEADLESS"] = "1"
os.environ["LUMITRON_PROFILE"] = PROFILE
os.environ["LUMITRON_RAIL"] = "main"
for _k in ("LUMITRON_FRAMES", "LUMITRON_CLOCK", "LUMITRON_BRIGHTNESS", "LUMITRON_FOREST",
           "LUMITRON_DESERT", "LUMITRON_WALK", "LUMITRON_MAX", "LUMITRON_MAX_MA", "LUMITRON_SCENE_S"):
    os.environ.pop(_k, None)   # these pick themes / speeds / brightness: the export must not depend on them

import lumitron_out  # noqa: E402
import lumitron_run  # noqa: E402
import lumitron_time  # noqa: E402
import devices  # noqa: E402
import scenes  # noqa: E402
from lumitron_power import Power  # noqa: E402

REPO_ROOT = os.path.dirname(ROOT)  # ROOT is firmware/; the repo root holds firmware/ and host/
DEFAULT_OUT = os.path.join(REPO_ROOT, "host", "src", "lumitron_host", "lumitron_assets")
CLOCK_TIME = (2026, 12, 3, 10, 10, 0, 3, 337, False)   # local_time() tuple: Thursday 10:10
SNAPSHOTS = 12
# Extra ctx.params per scene for the thumbnail only. FakeMouse makes big jumps (it exercises
# edge clamping in the tests); a lower sensitivity keeps the comet swirling on the panel.
# lava / aurora bind an ephemeral UDP port (port 0) so a PC streaming telemetry (5009) or audio (5010)
# cannot change the thumbnail.
THUMB_PARAMS = {"mouse": {"sens": 0.35}, "lava": {"port": 0}, "aurora": {"port": 0}, "marquee": {"port": 0, "message": "HI {heart}", "show_time": False, "hold": 10}}


def _pin_clock():
    lumitron_time.time_valid = lambda: True
    lumitron_time.local_time = lambda tz_hours=None, use_dst=None: CLOCK_TIME


def _fake_mouse():
    import check_runtime   # FakeMouse: scripted motion, wheel and clicks
    return check_runtime.FakeMouse


def _screen_pattern(cols, rows):
    """A tiny desktop, image rows from the top: wallpaper gradient, a window with a
    title bar and some 'text', a taskbar."""
    img = []
    for y in range(rows):
        row = []
        for x in range(cols):
            t = y / (rows - 1)
            r, g, b = int(30 + 60 * t), int(60 + 50 * t), int(140 + 80 * (1 - t))  # wallpaper
            if y >= rows - 3:                                  # taskbar
                r, g, b = 35, 38, 48
                if y == rows - 2 and x in (1, 2):
                    r, g, b = 60, 170, 255                     # start button
                elif y == rows - 2 and x in (5, 7, 9):
                    r, g, b = 200, 200, 210                    # task icons
            elif 3 <= x <= cols - 3 and 5 <= y <= 19:          # window
                if y == 5:
                    r, g, b = 70, 130, 220                     # title bar
                    if x == cols - 4:
                        r, g, b = 230, 70, 60                  # close button
                else:
                    r, g, b = 235, 235, 238                    # window body
                    if y in (8, 10, 12, 14) and 5 <= x <= (cols - 6 if y != 14 else 11):
                        r, g, b = 90, 90, 100                  # text lines
                    if 16 <= y <= 18 and 5 <= x <= 9:
                        r, g, b = (60, 180, 90) if y < 18 else (40, 140, 70)   # a picture
            row.append((r, g, b))
        img.append(row)
    return img


def _mock_screen_receiver(pattern):
    class PatternReceiver:
        """Stands in for demo_screenshot.ScreenReceiver: every poll delivers one full frame."""

        def __init__(self, cols, rows, fb, port=0):
            self.cols, self.rows, self.fb = cols, rows, fb
            self.port = port
            self.frames = self.bands = self.bad = 0
            self.last_seq = 0

        def poll(self):
            cols, rows, fb = self.cols, self.rows, self.fb
            for y in range(rows):
                dst = (rows - 1 - y) * cols * 3      # wire row 0 = top; fb row 0 = bottom
                for x in range(cols):
                    r, g, b = pattern[y][x]
                    o = dst + x * 3
                    fb[o], fb[o + 1], fb[o + 2] = r, g, b
            self.frames += 1
            self.bands += 1
            return True, True

        def close(self):
            pass

    return PatternReceiver


class InverseLut:
    """PWM value -> sRGB level for the LUT a raw scene last built (lumitron_out.make_lut)."""

    def __init__(self):
        self.lut = None
        self.first = None

    def capture(self, lut):
        if self.first is None:
            self.first = lut     # run_scene builds its current-theme LUT (la) first
        if lut is self.first:    # never the crossfade's second LUT (lb)
            self.lut = bytes(lut)

    def peak(self):
        return max(self.lut) if self.lut else 255

    def table(self):
        lut = self.lut
        if lut is None:
            return list(range(256))
        sums = {}
        for v, o in enumerate(lut):
            if o:
                s = sums.setdefault(o, [0, 0])
                s[0] += v
                s[1] += 1
        inv = [0] * 256
        known = sorted(sums)
        for o in range(1, 256):
            if o in sums:
                inv[o] = int(round(sums[o][0] / sums[o][1]))
            elif not known or o > known[-1]:
                inv[o] = 255                         # HDR cores above the LUT's white
            else:                                    # a gap between LUT steps: interpolate
                lo = max([k for k in known if k < o] or [0])
                hi = min(k for k in known if k > o)
                vlo = inv[lo] if lo else 0
                vhi = int(round(sums[hi][0] / sums[hi][1]))
                inv[o] = int(round(vlo + (vhi - vlo) * (o - lo) / (hi - lo)))
        return inv


def render_scene(name, seconds, seed):
    """Returns (rows of (r, g, b) from the top, was_raw)."""
    reg = scenes.SCENES[name]
    os.environ["LUMITRON_SEED"] = str(seed)
    cfg = devices.get_device_config(PROFILE)
    mod = __import__(reg["module"])
    frame_ms = getattr(mod, "FRAME_MS", 40)
    ctx = lumitron_run.make_ctx(name, getattr(mod, "BRIGHTNESS", 0.30), frame_ms,
                             params=dict(reg.get("params") or {}, **THUMB_PARAMS.get(name, {})),
                             cfg=cfg, power=Power(cfg))
    ctx.coordinated = True        # as under the coordinator: no WiFi / NTP of its own
    out = ctx.out
    out.reset_scene(getattr(mod, "BRIGHTNESS", 0.30))
    out.power.led_budget_ma = lambda: 1e9          # no current limit: the image, not the LEDs
    cols, rows = ctx.cols, ctx.rows
    idx = devices.build_index_table(cfg)
    inv = InverseLut()

    restore = []
    if reg["module"] in ("demo_forests", "demo_desert"):
        import lumitron_parallax as P
        orig_make_lut = P.make_lut

        def make_lut(lut, scale, lift):
            orig_make_lut(lut, scale, lift)
            if lut is not None and scale > 0:
                inv.capture(lut)   # m == 0 (no crossfade yet): only the current theme's LUT
        boost = 1.0 / P.BRIGHTNESS                 # near-full LUT scale: fine PWM steps to invert
        orig_hdr = P.apply_hdr

        def apply_hdr(srcs, headroom, ro, go, bo):  # HDR at its panel strength, not boosted
            return orig_hdr([(h, w / boost) for h, w in srcs], headroom, ro, go, bo)
        P.make_lut = make_lut
        P.apply_hdr = apply_hdr
        restore.append(lambda: setattr(P, "make_lut", orig_make_lut))
        restore.append(lambda: setattr(P, "apply_hdr", orig_hdr))
        out.level = boost
    if name == "mouse" or reg["module"] == "demo_mouse":
        real = mod.lumitron_mouse.MouseReceiver
        mod.lumitron_mouse.MouseReceiver = _fake_mouse()
        restore.append(lambda: setattr(mod.lumitron_mouse, "MouseReceiver", real))
    if reg["module"] == "demo_screenshot":
        real = mod.ScreenReceiver
        mod.ScreenReceiver = _mock_screen_receiver(_screen_pattern(cols, rows))
        restore.append(lambda: setattr(mod, "ScreenReceiver", real))

    total = max(4, int(seconds * 1000 / frame_ms))
    every = max(1, (total // 2) // SNAPSHOTS)
    ctx.max_frames = total
    snaps = []
    orig_present = out.present

    def present(raw=False):
        r = orig_present(raw)
        n = ctx.frame_no + 1                       # ctx counts this frame after out.present
        if n > total // 2 and (n - total // 2) % every == 0:
            snaps.append(snapshot(raw))
        return r

    def snapshot(raw):
        if raw:
            t = inv.table()
            top = inv.peak()
            nb = out.nb
            ro, go, bo = out.ro, out.go, out.bo
            px = []
            for i in range(cols * rows):
                p = idx[i] * 3
                r, g, b = nb[p + ro], nb[p + go], nb[p + bo]
                m = max(r, g, b)
                if m > top:      # brighter than white (HDR): keep the hue, not per-channel clips
                    r, g, b = (int(round(v * top / m)) for v in (r, g, b))
                px.append((t[r], t[g], t[b]))
        else:
            fb = out.fb
            px = [(fb[i * 3], fb[i * 3 + 1], fb[i * 3 + 2]) for i in range(cols * rows)]
        img = [[px[(rows - 1 - y) * cols + x] for x in range(cols)] for y in range(rows)]
        return img, raw

    out.present = present
    real_stdout = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(mod.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        sys.stdout.close()
        sys.stdout = real_stdout
        for fn in restore:
            fn()
    if not snaps:
        raise RuntimeError("scene %s presented no frames" % name)
    return max(snaps, key=lambda s: score(s[0]))


def score(img):
    """Lit area x brightness x a bit of colourfulness: prefers busy, colourful frames."""
    lit = 0
    tot = 0.0
    sat = 0.0
    for row in img:
        for r, g, b in row:
            m = max(r, g, b)
            if m >= 16:
                lit += 1
                tot += m
                sat += m - min(r, g, b)
    if not lit:
        return 0.0
    return lit * (tot / lit) * (1.0 + sat / tot)


def mean_color(img):
    lit = [(r, g, b) for row in img for (r, g, b) in row if max(r, g, b) >= 16]
    px = lit or [p for row in img for p in row]
    n = float(len(px))
    return "#%02x%02x%02x" % tuple(int(round(sum(p[i] for p in px) / n)) for i in range(3))


RANDOM_MIX = ("fire", "aquarium", "forest", "tetris", "skycolor")


def random_collage(out_dir):
    """Thumbnail for "random" (no module of its own): diagonal bands cut from other scenes' thumbnails."""
    from PIL import Image
    srcs = []
    for n in RANDOM_MIX:
        try:
            with Image.open(os.path.join(out_dir, n + ".png")) as im:
                srcs.append(im.convert("RGB").copy())
        except OSError:
            pass
    if not srcs:
        raise SystemExit("random: render %s first" % ", ".join(RANDOM_MIX))
    cols, rows = srcs[0].size
    span = cols + rows
    return [[srcs[min(len(srcs) - 1, (x + y) * len(srcs) // span)].getpixel((x, y)) for x in range(cols)]
            for y in range(rows)]


def write_png(img, path, scale=1):
    from PIL import Image
    rows, cols = len(img), len(img[0])
    im = Image.new("RGB", (cols, rows))
    im.putdata([p for row in img for p in row])
    if scale > 1:
        im = im.resize((cols * scale, rows * scale), Image.NEAREST)
    im.save(path, optimize=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenes", nargs="*", help="scene names (default: all of scenes.SCENES)")
    ap.add_argument("--out", default=DEFAULT_OUT, help="output directory (default: %(default)s)")
    ap.add_argument("--seconds", type=float, default=6.0, help="virtual seconds rendered per scene")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--scale", type=int, default=1, help="also write <name>@<N>x.png upscaled (preview)")
    a = ap.parse_args()
    names = a.scenes or list(scenes.SCENES)
    for n in names:
        if n not in scenes.SCENES:
            sys.exit("unknown scene %r" % n)
    os.makedirs(a.out, exist_ok=True)
    meta_path = os.path.join(a.out, "scenes_meta.json")
    try:
        with open(meta_path) as f:
            meta = json.load(f)
    except (OSError, ValueError):
        meta = {}
    _pin_clock()
    names.sort(key=lambda n: n == "random")  # its collage reuses the other thumbnails
    for name in names:
        if name == "random":
            img, raw = random_collage(a.out), False
        else:
            img, raw = render_scene(name, a.seconds, a.seed)
        write_png(img, os.path.join(a.out, name + ".png"))
        if a.scale > 1:
            write_png(img, os.path.join(a.out, "%s@%dx.png" % (name, a.scale)), a.scale)
        reg = scenes.SCENES[name]
        entry = {"title": reg.get("title", name), "kind": reg.get("kind", "ambient"),
                 "color": mean_color(img)}
        if reg.get("options"):
            entry["options"] = reg["options"]
        meta[name] = entry
        print("%-8s %s%s -> %s.png" % (name, meta[name]["color"], " (raw, LUT inverted)" if raw else "", name))
    meta = {k: meta[k] for k in scenes.SCENES if k in meta}   # registry order, drop removed scenes
    with open(meta_path, "w") as f:
        json.dump(meta, f, indent=2)
        f.write("\n")
    print("wrote %d thumbnail(s) + scenes_meta.json to %s" % (len(names), a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
