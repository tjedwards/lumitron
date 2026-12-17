"""Temporary benchmark and frame renderer for demo_fire."""
import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.abspath("firmware"))
os.environ["LUMITRON_HEADLESS"] = "1"
os.environ["LUMITRON_RAIL"] = "main"

import devices  # noqa: E402
import lumitron_run  # noqa: E402
import demo_fire  # noqa: E402
from lumitron_power import Power  # noqa: E402


def bench(profile="21x32", frames=600, seed=7, params=None):
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    ctx = lumitron_run.make_ctx(
        "bench", demo_fire.BRIGHTNESS, demo_fire.FRAME_MS,
        params=params, cfg=cfg, power=Power(cfg),
    )
    ctx.max_frames = frames
    orig_present = ctx.out.present
    sum_ma = [0.0]
    max_ma = [0.0]

    def present(raw=False):
        r = orig_present(raw)
        sum_ma[0] += ctx.out.led_ma
        if ctx.out.led_ma > max_ma[0]:
            max_ma[0] = ctx.out.led_ma
        return r

    ctx.out.present = present
    t0 = time.perf_counter()
    try:
        asyncio.run(demo_fire.run(ctx))
    except lumitron_run.StopRun:
        pass
    dt = time.perf_counter() - t0
    avg_ms = (dt / frames) * 1000.0
    cpu_avg_ms = (ctx._cpu[0] / max(1, ctx._cpu[1])) / 1000.0
    cpu_max_ms = ctx._cpu[2] / 1000.0
    return {
        "profile": profile,
        "frames": ctx.frame_no,
        "wall_ms_per_frame": round(avg_ms, 4),
        "scene_cpu_avg_ms": round(cpu_avg_ms, 4),
        "scene_cpu_max_ms": round(cpu_max_ms, 4),
        "avg_led_ma": round(sum_ma[0] / max(1, ctx.frame_no), 1),
        "max_led_ma": round(max_ma[0], 1),
        "acl_trips": ctx.out.acl_trips,
        "hash": "%08x" % lumitron_run.frame_hash(ctx.out.nb),
    }


def render_frames(out_dir, prefix, frame_list, profile="21x32", seed=7, params=None, scale=10, led_view=False):
    from PIL import Image
    os.makedirs(out_dir, exist_ok=True)
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    ctx = lumitron_run.make_ctx(
        "render", demo_fire.BRIGHTNESS, demo_fire.FRAME_MS,
        params=params, cfg=cfg, power=Power(cfg),
    )
    wanted = set(frame_list)
    ctx.max_frames = max(frame_list)
    cols, rows = ctx.cols, ctx.rows
    orig_present = ctx.out.present
    saved = []

    def present(raw=False):
        r = orig_present(raw)
        n = ctx.frame_no + 1
        if n in wanted:
            fb = ctx.out.fb
            lut = ctx.out.lut
            peak = float(lut[255] or 1)
            inv_g = 1.0 / 2.2
            px = []
            for y in range(rows - 1, -1, -1):
                base = y * cols * 3
                for x in range(cols):
                    o = base + x * 3
                    if led_view:
                        rv = int(min(255, round(255.0 * ((lut[fb[o]] / peak) ** inv_g)))) if lut[fb[o]] else 0
                        gv = int(min(255, round(255.0 * ((lut[fb[o + 1]] / peak) ** inv_g)))) if lut[fb[o + 1]] else 0
                        bv = int(min(255, round(255.0 * ((lut[fb[o + 2]] / peak) ** inv_g)))) if lut[fb[o + 2]] else 0
                        px.append((rv, gv, bv))
                    else:
                        px.append((fb[o], fb[o + 1], fb[o + 2]))
            im = Image.new("RGB", (cols, rows))
            im.putdata(px)
            if scale > 1:
                im = im.resize((cols * scale, rows * scale), Image.NEAREST)
            path = os.path.join(out_dir, "%s_f%03d.png" % (prefix, n))
            im.save(path, optimize=True)
            saved.append(path)
        return r

    ctx.out.present = present
    try:
        asyncio.run(demo_fire.run(ctx))
    except lumitron_run.StopRun:
        pass
    return saved


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["bench", "render"], default="bench")
    ap.add_argument("--profile", default="21x32")
    ap.add_argument("--frames", type=int, default=600)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--params", default="{}")
    ap.add_argument("--out", default="previews")
    ap.add_argument("--prefix", default="fire")
    ap.add_argument("--scale", type=int, default=10)
    ap.add_argument("--at", default="120,160,200,240")
    ap.add_argument("--led", action="store_true")
    a = ap.parse_args()
    params = json.loads(a.params)
    if a.mode == "bench":
        res = bench(a.profile, a.frames, a.seed, params)
        print(json.dumps(res))
    else:
        flist = [int(x) for x in a.at.split(",")]
        paths = render_frames(a.out, a.prefix, flist, a.profile, a.seed, params, a.scale, a.led)
        for p in paths:
            print(p)


if __name__ == "__main__":
    main()
