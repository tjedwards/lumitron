#!/usr/bin/env python3
"""
tools/calibrate_brightness.py -- Report-only power headroom check for per-scene max_brightness.

  python3 tools/calibrate_brightness.py
  python3 tools/calibrate_brightness.py --frames 300 --profile 21x31

Each scene's 100 % brightness is its own internally tuned `max_brightness` in scenes.py.
For each migrated scene (excluding blank), this tool runs the scene on the desktop mock
with the ACL disabled for N frames to report:
  - tuned_max: the scene's configured max_brightness in scenes.py (100 % on the slider)
  - p95_mA:    estimated p95 LED mA at tuned_max (100 %)
  - fit_max_b: highest brightness (in 0.01..0.98) whose p95 LED mA fits the MAIN rail budget
  - headroom:  fit_max_b / tuned_max (>1.0x = headroom above 100 %; <1.0x = ACL clamps at 100 %)

This tool is strictly report-only and never modifies scenes.py.
"""

import argparse
import asyncio
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

os.environ["LUMITRON_HEADLESS"] = "1"
os.environ["LUMITRON_RAIL"] = "main"
for _k in ("LUMITRON_FRAMES", "LUMITRON_CLOCK", "LUMITRON_BRIGHTNESS", "LUMITRON_FOREST",
           "LUMITRON_DESERT", "LUMITRON_WALK", "LUMITRON_MAX", "LUMITRON_MAX_MA", "LUMITRON_SCENE_S"):
    os.environ.pop(_k, None)

import devices  # noqa: E402
import lumitron_out  # noqa: E402
import lumitron_run  # noqa: E402
import lumitron_time  # noqa: E402
import scenes  # noqa: E402
from lumitron_power import Power  # noqa: E402

CLOCK_TIMES = (
    (2026, 12, 4, 10, 10, 0, 4, 338, False),
    (2026, 12, 4, 8, 48, 0, 4, 338, False),
    (2026, 12, 4, 12, 58, 0, 4, 338, False),
)


def _fake_mouse():
    import check_runtime
    return check_runtime.FakeMouse


def _mock_screen(cols, rows):
    import export_scene_thumbs
    return export_scene_thumbs._mock_screen_receiver(export_scene_thumbs._screen_pattern(cols, rows))


def _run_samples(name, mod, brightness, cfg, frames, seed):
    """Return list of unthrottled per-frame led_ma values for `name` at `brightness`."""
    reg = scenes.SCENES[name]
    frame_ms = getattr(mod, "FRAME_MS", 40)
    is_parallax = reg["module"] in ("demo_forests", "demo_desert")

    if is_parallax:
        import lumitron_parallax as P
        themes = mod.THEMES
        per_theme = max(20, frames // len(themes))
        all_ma = []
        for idx_t, th in enumerate(themes):
            os.environ["LUMITRON_SEED"] = str(seed + idx_t)
            lumitron_run._NP = None
            ctx = lumitron_run.make_ctx(name, brightness, frame_ms, params=dict(reg.get("params") or {}),
                                        cfg=cfg, power=Power(cfg))
            ctx.coordinated = True
            ctx.max_frames = per_theme
            out = ctx.out
            out.reset_scene(brightness)
            out.rel = 1.0
            out.hdr_rel = 1.0
            out.power.led_budget_ma = lambda: 1e9
            orig_present = out.present

            def present(raw=False, _orig=orig_present, _out=out, _acc=all_ma):
                r = _orig(raw)
                _acc.append(_out.led_ma)
                return r

            out.present = present
            real_out = sys.stdout
            sys.stdout = open(os.devnull, "w")
            try:
                asyncio.run(P.run_scene(ctx, themes, getattr(mod, "TITLE", name), fixed_theme=th["name"]))
            except lumitron_run.StopRun:
                pass
            finally:
                sys.stdout.close()
                sys.stdout = real_out
        return all_ma

    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    ctx = lumitron_run.make_ctx(name, brightness, frame_ms, params=dict(reg.get("params") or {}),
                                cfg=cfg, power=Power(cfg))
    ctx.coordinated = True
    ctx.max_frames = frames
    out = ctx.out
    out.reset_scene(brightness)
    out.rel = 1.0
    out.hdr_rel = 1.0
    out.power.led_budget_ma = lambda: 1e9
    samples = []
    orig_present = out.present

    def present(raw=False):
        r = orig_present(raw)
        samples.append(out.led_ma)
        return r

    out.present = present

    restore = []
    if reg["module"] == "demo_mouse":
        real_mr = mod.lumitron_mouse.MouseReceiver
        mod.lumitron_mouse.MouseReceiver = _fake_mouse()
        restore.append(lambda: setattr(mod.lumitron_mouse, "MouseReceiver", real_mr))
    elif reg["module"] == "demo_screenshot":
        real_sr = mod.ScreenReceiver
        mod.ScreenReceiver = _mock_screen(ctx.cols, ctx.rows)
        restore.append(lambda: setattr(mod, "ScreenReceiver", real_sr))
    elif reg["module"] == "demo_clock":
        sv = lumitron_time.time_valid
        sl = lumitron_time.local_time
        lumitron_time.time_valid = lambda: True
        lumitron_time.local_time = lambda tz_hours=None, use_dst=None: CLOCK_TIMES[(ctx.frame_no // max(1, frames // 3)) % len(CLOCK_TIMES)]
        restore.append(lambda: (setattr(lumitron_time, "time_valid", sv), setattr(lumitron_time, "local_time", sl)))

    real_out = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(mod.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        sys.stdout.close()
        sys.stdout = real_out
        for fn in restore:
            fn()
    return samples


def _p95(vals):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = int(0.95 * (len(s) - 1))
    return s[idx]


def measure_scene(name, cfg, budget, frames, seed):
    reg = scenes.SCENES[name]
    mod = __import__(reg["module"])
    tuned = float(reg.get("max_brightness", getattr(mod, "BRIGHTNESS", 0.30)))
    p95_tuned = _p95(_run_samples(name, mod, tuned, cfg, frames, seed)) if tuned > 0 else 0.0

    hi_b = lumitron_out.MAX_LUT_SCALE
    lo_b = 0.01

    p95_hi = _p95(_run_samples(name, mod, hi_b, cfg, frames, seed))
    if p95_hi <= budget:
        return tuned, p95_tuned, round(hi_b, 2), p95_hi

    best_b = lo_b
    lo, hi = lo_b, hi_b
    for _ in range(14):
        mid = (lo + hi) * 0.5
        p95 = _p95(_run_samples(name, mod, mid, cfg, frames, seed))
        if p95 <= budget:
            best_b = mid
            lo = mid
        else:
            hi = mid

    # Round down to 2 decimals so the rounded value still fits the budget
    rounded = int(best_b * 100.0) / 100.0
    if rounded < 0.01:
        rounded = round(best_b, 3)
    fit_p95 = _p95(_run_samples(name, mod, rounded, cfg, frames, seed))
    return tuned, p95_tuned, rounded, fit_p95


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", default="21x31", help="panel profile (default: 21x31)")
    ap.add_argument("--frames", type=int, default=300, help="frames per candidate brightness (default: 300)")
    ap.add_argument("--seed", type=int, default=7, help="RNG seed (default: 7)")
    args = ap.parse_args()

    os.environ["LUMITRON_PROFILE"] = args.profile
    cfg = devices.get_device_config(args.profile)
    budget = Power(cfg).led_budget_ma()

    print("Profile: %s (%dx%d, %d LEDs) | MAIN LED budget: %.1f mA | frames/step: %d"
          % (args.profile, cfg["cols"], cfg["rows"], cfg["num_leds"], budget, args.frames))
    print("")
    print("%-10s %9s %11s %10s %11s %12s"
          % ("scene", "tuned_max", "p95_mA@100%", "fit_max_b", "fit_p95_mA", "headroom"))
    print("-" * 68)

    for name in scenes.SCENES:
        if name == "blank":
            print("%-10s %9.2f %11.1f %10s %11s %12s" % (name, 0.0, 0.0, "-", "-", "-"))
            continue
        tuned, p95_tuned, fit_b, fit_p95 = measure_scene(name, cfg, budget, args.frames, args.seed)
        if tuned > 0:
            ratio = fit_b / tuned
            tag = "%.2fx%s" % (ratio, " (ACL)" if p95_tuned > budget else "")
        else:
            tag = "-"
        print("%-10s %9.2f %11.1f %10.2f %11.1f %12s"
              % (name, tuned, p95_tuned, fit_b, fit_p95, tag))

    print("-" * 68)
    print("Report-only: scenes.py was not modified. ACL enforces the power budget at runtime.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
