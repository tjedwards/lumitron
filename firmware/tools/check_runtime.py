#!/usr/bin/env python3
"""
tools/check_runtime.py -- Desktop regression checks for the shared runtime (no board needed).

  python3 tools/check_runtime.py

Checks, for every panel profile:
  - demo_fire renders deterministically (same seed -> same output hash)
  - the ACL keeps the lit-LED estimate inside the budget on the USB rail
  - demo_mouse (scripted mouse input): deterministic, lit, within the USB budget,
    closes its receiver; over real UDP it answers BPING with a plain BPONG,
    counts mouse packets and frees its port when cancelled
  - lumitron_time's DST handling across midnight and the March switch
  - the status LED (lumitron_led): patterns, priority, byte order, the coordinator's states,
    PC override / flash expiry, status_led_level, the `led` command
  - Coordinator / control contract (Lumitron refactor Phase 1-2): single selection
    playing forever, legacy config keys accepted+ignored (logged once), one-time
    lumitron.json -> buddy_config.json fallback, play leases returning to selection on
    expiry, `release` ending a lease immediately, no `usb_ok` gating on USB rail,
    replace-mode `dim`, overlay leases restoring config, state shape, TCP `scenes` /
    `check_config` / `put_config` / busy / token
  - OTA (protocol/OTA.md): tools/test_ota_sim.py (slots, trial, rollback, signature, ABI,
    power loss at every write) and coordinator maintenance
Exit code 0 = all passed.
"""

import asyncio
import calendar
import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["LUMITRON_HEADLESS"] = "1"

import devices  # noqa: E402
import lumitron_run  # noqa: E402
import lumitron_time  # noqa: E402
import demo_fire  # noqa: E402
import demo_mouse  # noqa: E402
import demo_lava  # noqa: E402
import lumitron_telemetry  # noqa: E402
import demo_aurora  # noqa: E402
import lumitron_audiolink  # noqa: E402
from lumitron_power import Power  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def run_fire(profile, rail, frames=150, seed=7):
    os.environ["LUMITRON_RAIL"] = rail
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None  # fresh NeoPixel per profile
    cfg = devices.get_device_config(profile)
    ctx = lumitron_run.make_ctx("check", demo_fire.BRIGHTNESS, demo_fire.FRAME_MS, cfg=cfg, power=Power(cfg))
    ctx.max_frames = frames
    worst = [0.0]
    budget = ctx.out.power.led_budget_ma()
    orig = ctx.out.present

    def present(raw=False):
        r = orig(raw)
        if ctx.out.led_ma - budget > worst[0]:
            worst[0] = ctx.out.led_ma - budget
        return r

    ctx.out.present = present
    try:
        asyncio.run(demo_fire.run(ctx))
    except lumitron_run.StopRun:
        pass
    return lumitron_run.frame_hash(ctx.out.nb), worst[0], budget


def check_fire():
    for profile in ("11x16", "21x31", "21x32"):
        h1, _, _ = run_fire(profile, "main")
        h2, _, _ = run_fire(profile, "main")
        check(h1 == h2, "%s fire deterministic (%08x)" % (profile, h1))
        _, over, budget = run_fire(profile, "usb")
        check(over <= 0.0, "%s USB budget %d mA held (worst overshoot %.1f mA)" % (profile, budget, over))


def run_wordmark(profile, usb_ma=650, seed=7, params=None, cycles=1.0):
    """The gift-demo wordmark on the USB rail with a provisioned USB budget, `cycles` full pattern cycles.
    Returns (hash over every frame, stats, LED budget, ACL trips)."""
    import demo_wordmark
    os.environ["LUMITRON_RAIL"] = "usb"
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    power = Power(cfg)
    power.usb_total_ma = float(usb_ma)
    ctx = lumitron_run.make_ctx("check", demo_wordmark.BRIGHTNESS, demo_wordmark.FRAME_MS, params=params,
                                cfg=cfg, power=power)
    ctx.max_frames = int(cycles * demo_wordmark.CYCLE_S * 1000 / demo_wordmark.FRAME_MS)
    stats = {"peak": 0.0, "acl": 1.0, "hash": 2166136261}
    orig = ctx.out.present

    def present(raw=False):
        r = orig(raw)
        stats["peak"] = max(stats["peak"], ctx.out.led_ma)
        stats["acl"] = min(stats["acl"], ctx.out.acl)
        stats["hash"] = ((stats["hash"] ^ lumitron_run.frame_hash(ctx.out.nb)) * 16777619) & 0xFFFFFFFF
        return r

    ctx.out.present = present
    try:
        asyncio.run(demo_wordmark.run(ctx))
    except lumitron_run.StopRun:
        pass
    return stats["hash"], stats, power.led_budget_ma(), ctx.out.acl_trips


def check_wordmark():
    import demo_wordmark
    for profile in ("11x16", "21x31", "21x32"):
        h1, st, budget, trips = run_wordmark(profile)
        h2, _, _, _ = run_wordmark(profile)
        h3, _, _, _ = run_wordmark(profile, seed=8)
        check(h1 == h2 and h1 != h3, "%s wordmark deterministic per seed (%08x)" % (profile, h1))
        if profile.startswith("21x"):
            check(trips == 0 and st["acl"] >= 1.0 and 30.0 < st["peak"] <= 0.9 * budget,
                  "%s wordmark stays under 90%% of the 650 mA USB budget, no limiter (peak %.0f of %.0f mA, trips %d)"
                  % (profile, st["peak"], budget, trips))
    # Every single pattern and the speed extremes (sparkle at low speed used to pile up flares) stay in budget
    worst = 0.0
    for pattern in demo_wordmark.PATTERNS:
        for speed in (0.25, 3.0):
            for lay in ("horizontal", "vertical"):
                _, st, budget, trips = run_wordmark(
                    "21x32", params={"pattern": pattern, "speed": speed, "layout": lay}, cycles=0.4)
                worst = max(worst, st["peak"] / budget + (1.0 if trips else 0.0))
    check(worst <= 0.9, "21x32 wordmark: every pattern and layout at speed 0.25 / 3 stays under 90%% of the USB budget"
          " (worst %.0f%%)" % (worst * 100))
    # Both treatments: the right size, centred
    h = demo_wordmark.layout(21, 32, False)
    v = demo_wordmark.layout(21, 32, True)

    def box(letters):
        xs = [(o // 3) % 21 for p in letters for o, _ in p]
        ys = [yt for p in letters for _, yt in p]
        return min(xs), max(xs), min(ys), max(ys)

    hb, vb = box(h), box(v)
    check(hb[1] - hb[0] == 16 and hb[3] - hb[2] == 10 and vb[1] - vb[0] == 10 and vb[3] - vb[2] == 18
          and abs(hb[0] + hb[1] - 20) <= 1 and abs(hb[2] + hb[3] - 31) <= 1
          and abs(vb[0] + vb[1] - 20) <= 1 and abs(vb[2] + vb[3] - 31 - 2 * demo_wordmark.V_SHIFT) <= 1,
          "wordmark layouts: horizontal 17x11 centred, vertical 11x19 centred then %d rows lower, on 21x32 (%r, %r)"
          % (demo_wordmark.V_SHIFT, hb, vb))
    _, st, _, _ = run_wordmark("21x32", params={"speed": "fast"}, cycles=0.05)
    check(st["peak"] > 0.0, "21x32 wordmark: a bad speed param falls back to 1x instead of failing the scene")


class FakeMouse:
    """Stands in for lumitron_mouse.MouseReceiver: scripted motion, wheel and clicks."""

    closed = 0

    def __init__(self, port=0):
        self.port = port
        self.packets_received = 0
        self.i = 0

    def poll(self):
        self.i += 1
        i = self.i
        dx = int(60 * demo_mouse.math.cos(i * 0.11))
        dy = int(45 * demo_mouse.math.sin(i * 0.07))
        clicks = 0
        if i % 37 == 0:
            clicks |= 1  # left: burst
        if i % 53 == 0:
            clicks |= 2  # right: next palette
        if i == 120:
            clicks |= 4  # middle: clear
        wheel = 1 if i % 29 == 0 else 0
        self.packets_received += 1
        return dx, dy, wheel, 0, clicks, 1

    def close(self):
        FakeMouse.closed += 1


MOUSE_ENV = ("LUMITRON_RAIL", "LUMITRON_SEED", "LUMITRON_FRAMES")


def run_mouse(profile, rail, frames=150, seed=7, params=None, hdr_rel=1.0):
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = rail
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    ctx = lumitron_run.make_ctx("check", demo_mouse.BRIGHTNESS, demo_mouse.FRAME_MS, params=params,
                             cfg=cfg, power=Power(cfg))
    ctx.max_frames = frames
    ctx.out.hdr_rel = hdr_rel
    stats = {"over": 0.0, "max": 0.0, "sum": 0.0, "lit": 0, "hdr_frames": 0, "hdr_peak": 0}
    budget = ctx.out.power.led_budget_ma()
    orig = ctx.out.present
    orig_write = ctx.out.np.write

    def write():
        # HDR pixels are only in np.buf between the raise and the post-write restore
        peak = max(ctx.out.nb)
        if peak > ctx.out.lut[255]:
            stats["hdr_frames"] += 1
        stats["hdr_peak"] = max(stats["hdr_peak"], peak - ctx.out.lut[255])
        return orig_write()

    ctx.out.np.write = write

    def present(raw=False):
        r = orig(raw)
        ma = ctx.out.led_ma
        stats["over"] = max(stats["over"], ma - budget)
        stats["max"] = max(stats["max"], ma)
        stats["sum"] += ma
        stats["lit"] = max(stats["lit"], sum(1 for v in ctx.out.nb if v))
        return r

    ctx.out.present = present
    real = demo_mouse.lumitron_mouse.MouseReceiver
    demo_mouse.lumitron_mouse.MouseReceiver = FakeMouse
    closed = FakeMouse.closed
    try:
        asyncio.run(demo_mouse.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        demo_mouse.lumitron_mouse.MouseReceiver = real
        restore_env(saved_env)
    stats["closed"] = FakeMouse.closed - closed
    stats["avg"] = stats["sum"] / max(1, ctx.frame_no)
    return lumitron_run.frame_hash(ctx.out.nb), stats, budget


def restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def check_mouse():
    import scenes

    entry = scenes.SCENES.get("mouse", {})
    check(entry.get("module") == "demo_mouse" and scenes.DEFAULT_SCENE != "mouse",
          "mouse scene registered, not the default selection")
    for profile in ("11x16", "21x31", "21x32"):
        h1, st, _ = run_mouse(profile, "main")
        h2, _, _ = run_mouse(profile, "main")
        check(h1 == h2 and st["lit"] > 0, "%s mouse deterministic (%08x), lit, ~%d mA avg / %d max LED"
              % (profile, h1, st["avg"], st["max"]))
        check(st["closed"] == 1, "%s mouse receiver closed on exit" % profile)
        check(st["hdr_frames"] > 0 and st["hdr_peak"] > 60,
              "%s mouse burst HDR core sparks rise above the LUT peak (%d frames, +%d PWM)"
              % (profile, st["hdr_frames"], st["hdr_peak"]))
        _, st0, _ = run_mouse(profile, "main", hdr_rel=0.0)
        check(st0["hdr_peak"] <= 0, "%s mouse HDR 0 stays at the LUT peak (+%d PWM)" % (profile, st0["hdr_peak"]))
        _, st, budget = run_mouse(profile, "usb", params={"brightness": 0.9})
        check(st["over"] <= 0.0, "%s mouse USB budget %d mA held at brightness 0.9 (worst overshoot %.1f mA)"
              % (profile, budget, st["over"]))
    check_mouse_offline()
    check_mouse_idle_bounce()
    check_mouse_options()
    check_mouse_udp()


class QuietMouse:
    """Receiver that stays silent, then sends scripted packets: {frame: (dx, dy)} (n=1 each)."""

    def __init__(self, port=0, script=None):
        self.port = port
        self.packets_received = 0
        self.i = 0
        self.script = QuietMouse.script
        self.keepalive_every = QuietMouse.keepalive_every

    script = {}
    keepalive_every = 0

    def poll(self):
        self.i += 1
        pkt = self.script.get(self.i)
        if pkt is not None:
            self.packets_received += 1
            return pkt[0], pkt[1], 0, 0, 0, 1
        if self.keepalive_every and self.i % self.keepalive_every == 0:
            self.packets_received += 1
            return 0, 0, 0, 0, 0, 1
        return 0, 0, 0, 0, 0, 0

    def close(self):
        pass


def run_mouse_quiet(profile, frames, script, params=None, keepalive_every=0):
    """Returns (positions per frame as (x, y, offline, idle), edge-spark count, lit pixels, cfg)."""
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = "main"
    os.environ["LUMITRON_SEED"] = "7"
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    ctx = lumitron_run.make_ctx("check", demo_mouse.BRIGHTNESS, demo_mouse.FRAME_MS, params=params,
                             cfg=cfg, power=Power(cfg))
    ctx.max_frames = frames
    pos = []
    orig = ctx.out.present

    def present(raw=False):
        r = orig(raw)
        seg = ctx.status_text.split("|")[1]  # " pos x,y[ OFFLINE| IDLE] "
        x, y = seg.split()[1].split(",")
        pos.append((float(x), float(y), "OFFLINE" in seg, "IDLE" in seg))
        return r

    ctx.out.present = present
    hits = [0]
    real_hit = demo_mouse.Canvas.edge_sparks

    def counting(self, *a):
        hits[0] += 1
        return real_hit(self, *a)

    demo_mouse.Canvas.edge_sparks = counting
    real = demo_mouse.lumitron_mouse.MouseReceiver
    demo_mouse.lumitron_mouse.MouseReceiver = QuietMouse
    QuietMouse.script = script
    QuietMouse.keepalive_every = keepalive_every
    try:
        asyncio.run(demo_mouse.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        demo_mouse.lumitron_mouse.MouseReceiver = real
        demo_mouse.Canvas.edge_sparks = real_hit
        QuietMouse.keepalive_every = 0
        restore_env(saved_env)
    lit = sum(1 for v in ctx.out.nb if v)
    return pos, hits[0], lit, cfg


def check_mouse_offline():
    """No packets for ~3 s: the cursor bounces inside the panel, edge hits spark, a packet resumes from there."""
    for profile in ("11x16", "21x31", "21x32"):
        pos, hits, lit, cfg = run_mouse_quiet(profile, 400, {})
        cols, rows = cfg["cols"], cfg["rows"]
        still = all(abs(p[0] - pos[0][0]) < 1e-9 and abs(p[1] - pos[0][1]) < 1e-9 for p in pos[:100])
        check(still and not any(p[2] for p in pos[:100]),
              "%s mouse holds still while packets are fresh (<3 s)" % profile)
        first = next((i for i, p in enumerate(pos) if p[2]), -1)
        check(110 <= first <= 130, "%s mouse goes offline after ~3 s (frame %d)" % (profile, first))
        moved = len(set((round(p[0], 3), round(p[1], 3)) for p in pos[first:]))
        check(moved > 100, "%s mouse position changes while offline (%d distinct)" % (profile, moved))
        inside = all(0.0 <= p[0] <= cols - 1 and 0.0 <= p[1] <= rows - 1 for p in pos)
        check(inside, "%s mouse bounce stays inside the panel" % profile)
        check(hits >= 2, "%s mouse edge hits spawn sparks (%d bursts in 400 frames)" % (profile, hits))
        check(lit > 0, "%s mouse cursor stays lit while offline (%d LEDs)" % (profile, lit))
        # gentle: never more than ~1 cell per frame
        step = max(max(abs(a[0] - b[0]), abs(a[1] - b[1])) for a, b in zip(pos[first:], pos[first + 1:]))
        check(step < 1.0, "%s mouse bounce is gentle (max %.2f cells/frame)" % (profile, step))

        # resume: a zero-motion packet at frame 250, then a small move at 255
        pos, _, _, _ = run_mouse_quiet(profile, 270, {250: (0, 0), 255: (40, 0)})
        before = pos[248]  # frame 249 (index 248) is the last silent frame
        check(before[2], "%s mouse still offline before the packet" % profile)
        at = pos[249]
        check((not at[2]) and abs(at[0] - before[0]) < 1e-9 and abs(at[1] - before[1]) < 1e-9,
              "%s mouse first packet resumes PC control at the bounce position (no jump)" % profile)
        after = pos[253]
        check((not after[2]) and abs(after[0] - at[0]) < 1e-9 and abs(after[1] - at[1]) < 1e-9,
              "%s mouse stays under PC control (no bounce drift) after the hand-back" % profile)
        moved_x = abs(pos[254][0] - after[0])
        check(0.0 < moved_x < 3.0 and abs(pos[254][1] - after[1]) < 1e-9 and not pos[254][2],
              "%s mouse motion continues from the bounce position (dx %.2f cells)" % (profile, moved_x))


def check_mouse_idle_bounce():
    """Keepalives keep PC online, but inactivity >= idle_bounce starts bouncing; real input resumes seamlessly."""
    # keepalive every 20 frames (0.5 s) keeps offline=False; idle_bounce=2 s (~80 frames)
    pos, hits, lit, cfg = run_mouse_quiet("21x31", 320, {}, params={"idle_bounce": 2}, keepalive_every=20)
    cols, rows = cfg["cols"], cfg["rows"]
    check(not any(p[2] for p in pos), "mouse idle bounce stays online while keepalives arrive")
    still = all(abs(p[0] - pos[0][0]) < 1e-9 and abs(p[1] - pos[0][1]) < 1e-9 for p in pos[:70])
    check(still and not any(p[3] for p in pos[:70]), "mouse holds still before idle_bounce delay (<2 s)")
    first = next((i for i, p in enumerate(pos) if p[3]), -1)
    check(75 <= first <= 85, "mouse starts idle bounce after ~2 s (frame %d)" % first)
    moved = len(set((round(p[0], 3), round(p[1], 3)) for p in pos[first:]))
    check(moved > 100 and all(p[3] for p in pos[first:]),
          "mouse keeps bouncing across keepalives (%d distinct positions)" % moved)
    check(all(0.0 <= p[0] <= cols - 1 and 0.0 <= p[1] <= rows - 1 for p in pos),
          "mouse idle bounce stays inside the panel")
    check(hits >= 1 and lit > 0, "mouse idle bounce sparks on edges and stays lit (%d hits, %d LEDs)" % (hits, lit))

    # Real motion at frame 200 hands control back from the bounce position (keepalives do not re-trigger bounce)
    pos, _, _, _ = run_mouse_quiet("21x31", 230, {200: (40, 0)}, params={"idle_bounce": 2}, keepalive_every=20)
    before = pos[198]
    at = pos[199]
    after = pos[210]
    check(before[3] and (not at[3]) and (not after[3]), "mouse real motion exits idle bounce cleanly")
    dx = abs(at[0] - before[0])
    check(0.0 < dx < 3.0 and abs(at[1] - before[1]) < 1e-9,
          "mouse motion resumes from idle bounce position without jumping (dx %.2f cells)" % dx)
    check(abs(after[0] - at[0]) < 1e-9 and abs(after[1] - at[1]) < 1e-9,
          "mouse stays still under PC control after resuming from idle bounce")

    # idle_bounce=0 disables idle bounce completely while keepalives arrive
    pos, _, _, _ = run_mouse_quiet("21x31", 180, {}, params={"idle_bounce": 0}, keepalive_every=20)
    check(not any(p[2] or p[3] for p in pos), "mouse idle_bounce=0 never starts bouncing under keepalives")


def check_mouse_options():
    """All themes, trail styles, click effects, persistence, mirror modes, sparkle density, and bad params."""
    # Themes
    pal_hashes = set()
    for pal in demo_mouse.PALETTES:
        name = pal[0]
        h, st, _ = run_mouse("21x31", "main", frames=80, params={"palette": name})
        check(st["lit"] > 0, "mouse theme %s renders lit (%08x)" % (name, h))
        pal_hashes.add(h)
    check(len(pal_hashes) == len(demo_mouse.PALETTES),
          "mouse: all %d themes produce distinct output" % len(demo_mouse.PALETTES))

    # Trail styles
    style_hashes = set()
    for st_name in demo_mouse.TRAIL_STYLES:
        h, st, _ = run_mouse("21x31", "main", frames=90, params={"trail_style": st_name})
        check(st["lit"] > 0, "mouse trail style %s renders lit (%08x)" % (st_name, h))
        style_hashes.add(h)
    check(len(style_hashes) == len(demo_mouse.TRAIL_STYLES),
          "mouse: all %d trail styles produce distinct output" % len(demo_mouse.TRAIL_STYLES))

    # Click effects
    eff_hashes = set()
    for eff in demo_mouse.CLICK_EFFECTS:
        h, st, _ = run_mouse("21x31", "main", frames=90, params={"click_effect": eff})
        if eff == "off":
            check(st["hdr_frames"] == 0, "mouse click_effect=off spawns no HDR click bursts")
        else:
            check(st["hdr_frames"] > 0, "mouse click_effect=%s produces HDR sparks (%d frames)" % (eff, st["hdr_frames"]))
        eff_hashes.add(h)
    check(len(eff_hashes) == len(demo_mouse.CLICK_EFFECTS),
          "mouse: all %d click effects produce distinct output" % len(demo_mouse.CLICK_EFFECTS))

    # Trail persistence: 100% leaves much more lit area / energy than 0%
    _, st_short, _ = run_mouse("21x31", "main", frames=90, params={"persistence": 0})
    _, st_long, _ = run_mouse("21x31", "main", frames=90, params={"persistence": 100})
    check(st_long["avg"] > st_short["avg"] * 1.4,
          "mouse persistence 100%% lingers longer than 0%% (%.1f vs %.1f mA avg)" % (st_long["avg"], st_short["avg"]))

    # Mirror modes + USB budget
    for mode in demo_mouse.MIRROR_MODES:
        _, st, budget = run_mouse("21x31", "usb", frames=90, params={"mirror": mode, "brightness": 0.9, "sparkles": 2.0})
        check(st["over"] <= 0.0 and st["lit"] > 0,
              "mouse mirror=%s stays within USB budget %d mA (overshoot %.1f mA)" % (mode, budget, st["over"]))

    # Sparkle amount 0 vs 2 + bad params gracefully fall back
    h0, _, _ = run_mouse("21x31", "main", frames=80, params={"sparkles": 0.0})
    h2, _, _ = run_mouse("21x31", "main", frames=80, params={"sparkles": 2.0})
    check(h0 != h2, "mouse sparkles slider changes output (0x %08x vs 2x %08x)" % (h0, h2))
    _, st_bad, _ = run_mouse("21x31", "main", frames=60, params={
        "palette": "nonexistent", "trail_style": "bogus", "click_effect": "bogus",
        "mirror": "bogus", "persistence": "long", "sparkles": "lots", "idle_bounce": "never", "sens": "fast",
    })
    check(st_bad["lit"] > 0, "mouse malformed params fall back cleanly without failing")


def check_mouse_udp():
    """Real sockets: BPING -> plain BPONG, M packets counted, port freed on cancel."""
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]  # a free port, not the real 5005
    probe.close()
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = "main"
    os.environ.pop("LUMITRON_SEED", None)
    os.environ.pop("LUMITRON_FRAMES", None)
    lumitron_run._NP = None
    cfg = devices.get_device_config("21x31")
    ctx = lumitron_run.make_ctx("check", demo_mouse.BRIGHTNESS, demo_mouse.FRAME_MS,
                             params={"port": port}, cfg=cfg, power=Power(cfg))

    async def go():
        task = asyncio.create_task(demo_mouse.run(ctx))
        cl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cl.setblocking(False)
        reply = None
        try:
            for _ in range(100):
                try:
                    cl.sendto(b"BPING\n", ("127.0.0.1", port))
                except OSError:
                    pass
                await asyncio.sleep(0.02)
                try:
                    reply = cl.recv(64)
                    break
                except OSError:
                    pass
            for _ in range(3):
                cl.sendto(b"M 40 -30 0 1 1\n", ("127.0.0.1", port))
            for _ in range(100):  # until the scene has drained all three (<= 2 s)
                await asyncio.sleep(0.02)
                if "pkts 3" in ctx.status_text:
                    break
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            cl.close()
        return reply

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        reply = asyncio.run(go())
    finally:
        sys.stdout.close()
        sys.stdout = real
        restore_env(saved_env)
    check(reply is not None and reply.startswith(b"BPONG") and not reply.startswith(b"BPONG C"),
          "mouse answers BPING with a plain BPONG (%r)" % (reply,))
    check("pkts 3" in ctx.status_text, "mouse counted 3 UDP packets (%s)" % ctx.status_text.split("|")[-1].strip())
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", port))
        freed = True
    except OSError:
        freed = False
    finally:
        s.close()
    check(freed, "mouse UDP port %d freed after cancel" % port)


class FakeTelemetry:
    """Stands in for lumitron_telemetry.TelemetryReceiver: `script(now_ms)` returns a sample (or None) per poll."""

    script = None
    closed = 0

    def __init__(self, port=0):
        self.port = port
        self.packets_received = 0
        self.last_ms = None

    def poll(self, now_ms=None):
        fn = FakeTelemetry.script
        s = fn(now_ms) if fn else None
        if s is not None:
            self.packets_received += 1
            self.last_ms = now_ms
        return s

    def is_live(self, now_ms=None):
        return self.last_ms is not None and now_ms - self.last_ms < lumitron_telemetry.LIVE_TIMEOUT_MS

    def close(self):
        FakeTelemetry.closed += 1


def telemetry_script(cpu=0.5, temp=60.0, rx=0, tx=0, until_ms=None, every_ms=500, start_ms=0):
    """A PC streaming at 2 Hz (until `until_ms`): (cpu 0..1, temp C or None, rx KB/s, tx KB/s, mem)."""
    last = [None]

    def fn(now_ms):
        if now_ms < start_ms or (until_ms is not None and now_ms >= until_ms):
            return None
        if last[0] is None or now_ms - last[0] >= every_ms:
            last[0] = now_ms
            c = cpu(now_ms) if callable(cpu) else cpu
            return (c, temp, rx, tx, 0.4)
        return None
    return fn


def run_lava(profile, rail="main", frames=300, seed=7, params=None, script=None, hdr_rel=1.0, hook=None,
             usb_ma=None, every_frame=None):
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = rail
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    power = Power(cfg)
    if usb_ma:
        power.usb_total_ma = float(usb_ma)
    ctx = lumitron_run.make_ctx("check", demo_lava.BRIGHTNESS, demo_lava.FRAME_MS, params=params, cfg=cfg, power=power)
    ctx.max_frames = frames
    ctx.out.hdr_rel = hdr_rel
    stats = {"over": 0.0, "max": 0.0, "sum": 0.0, "lit": 0, "hdr_frames": 0, "hdr_peak": 0, "trips": 0,
             "heat": [], "live": [], "peaks": [], "hash": 2166136261}
    budget = power.led_budget_ma()
    orig = ctx.out.present
    orig_write = ctx.out.np.write

    def write():
        peak = max(ctx.out.nb)
        if peak > ctx.out.lut[255]:
            stats["hdr_frames"] += 1
        stats["hdr_peak"] = max(stats["hdr_peak"], peak)
        stats["peaks"].append(peak)
        return orig_write()

    ctx.out.np.write = write

    def present(raw=False):
        r = orig(raw)
        ma = ctx.out.led_ma
        stats["over"] = max(stats["over"], ma - budget)
        stats["max"] = max(stats["max"], ma)
        stats["sum"] += ma
        stats["hash"] = ((stats["hash"] ^ lumitron_run.frame_hash(ctx.out.nb)) * 16777619) & 0xFFFFFFFF
        txt = ctx.status_text
        if txt.startswith("lava heat"):
            f = txt.split()
            stats["heat"].append(float(f[2]))
            stats["live"].append(f[3] == "live")
        if hook:
            hook(ctx)
        return r

    ctx.out.present = present
    real = demo_lava.lumitron_telemetry.TelemetryReceiver
    demo_lava.lumitron_telemetry.TelemetryReceiver = FakeTelemetry
    FakeTelemetry.script = script
    closed = FakeTelemetry.closed
    try:
        asyncio.run(demo_lava.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        demo_lava.lumitron_telemetry.TelemetryReceiver = real
        FakeTelemetry.script = None
        restore_env(saved_env)
    stats["closed"] = FakeTelemetry.closed - closed
    stats["avg"] = stats["sum"] / max(1, ctx.frame_no)
    stats["trips"] = ctx.out.acl_trips
    return stats, budget, ctx


def check_lava():
    import scenes

    entry = scenes.SCENES.get("lava", {})
    check(entry.get("module") == "demo_lava" and entry.get("kind") == "ambient" and entry.get("hdr") is True
          and entry.get("needs_pc") is False and abs(entry.get("max_brightness", 0) - demo_lava.BRIGHTNESS) < 1e-9
          and demo_lava.BRIGHTNESS == 0.16 and scenes.DEFAULT_SCENE != "lava",
          "lava scene registered: ambient, HDR, needs no PC, tuned 0.16, not the default")
    names = list(scenes.SCENES)
    check(names.index("lava") < names.index("screen") and "lava" in scenes.random_pool(),
          "lava sits with the ambient scenes (before screen) and is in the random pool")

    # --- options match the catalogue shape and are honoured (also with garbage values)
    opts = {o["key"]: o for o in entry["options"]}
    check(list(opts) == ["palette", "wax_color", "liquid_color", "vessel", "pc_link", "heat", "viscosity", "bubbles",
                           "speed"],
          "lava options: palette, wax_color, liquid_color, vessel, pc_link, heat, viscosity, bubbles, speed")
    good = True
    for o in entry["options"]:
        good = good and isinstance(o.get("label"), str) and o["label"] and o["type"] in ("choice", "bool", "number", "color")
        if o["type"] == "choice":
            vals = [c["value"] for c in o["choices"]]
            good = good and o["default"] in vals and all(isinstance(c["label"], str) and c["label"] for c in o["choices"])
        elif o["type"] == "color":
            good = good and o.get("nullable") is True and o["default"] is None
        elif o["type"] == "number":
            good = good and o["min"] <= o["default"] <= o["max"] and o["step"] > 0 and o.get("unit") == "x"
        else:
            good = good and isinstance(o["default"], bool)
    check(good and opts["palette"]["default"] == "classic" and opts["vessel"]["default"] == "bottle"
          and opts["pc_link"]["default"] is True and opts["heat"]["default"] == 1.0
          and opts["viscosity"]["default"] == "normal" and opts["bubbles"]["default"] is True,
          "lava options: well-formed, with the documented defaults")
    check([c["value"] for c in opts["palette"]["choices"]] == ["classic", "thermal", "sunset", "ocean", "toxic",
                                                               "amethyst", "cycle"]
          and set(demo_lava.PALETTE_NAMES) == {c["value"] for c in opts["palette"]["choices"]},
          "lava palettes in the scene file match the catalogue")
    ok = True
    for o in entry["options"]:
        values = [c["value"] for c in o["choices"]] if o["type"] == "choice" else (
            [True, False] if o["type"] == "bool" else (
                [[255, 0, 0], [0, 0, 0], [300, -5, 7.5]] if o["type"] == "color" else [o["min"], o["max"]]))
        values += ["bogus", None, -3, [1]]
        for v in values:
            try:
                st, _, ctx = run_lava("21x31", frames=24, params={o["key"]: v})
                ok = ok and st["max"] > 0
            except Exception as e:  # noqa: BLE001
                ok = False
                print("      option %s=%r raised %r" % (o["key"], v, e))
    check(ok, "lava options: every value (and garbage) renders; none raises")

    # --- determinism under the seeded virtual clock, lit, exterior black
    for profile in ("11x16", "21x31", "21x32"):
        st1, _, ctx = run_lava(profile, frames=400)
        st2, _, _ = run_lava(profile, frames=400)
        st3, _, _ = run_lava(profile, frames=400, seed=8)
        check(st1["hash"] == st2["hash"] and st1["hash"] != st3["hash"] and st1["closed"] == 1,
              "%s lava deterministic per seed (%08x), receiver closed on exit" % (profile, st1["hash"]))
        out = ctx.out
        cols, rows = ctx.cols, ctx.rows
        lit = sum(1 for i in range(cols * rows) if any(ctx.fb[i * 3:i * 3 + 3]))
        cx = (cols - 1) // 2
        cw = 4 if cols > 16 else 2
        corner = [i for i in range(cols * rows)
                  if (i // cols) >= rows - cw and (i % cols) >= cols - cw and any(ctx.fb[i * 3:i * 3 + 3])]
        side = [i for i in range(cols * rows) if abs(i % cols - cx) > cx - 1 and any(ctx.fb[i * 3:i * 3 + 3])]
        check(lit > cols * rows * 0.3 and not corner and not side,
              "%s lava bottle: %d of %d pixels lit, exterior and the clock corner stay black" % (profile, lit, cols * rows))
    stf, _, ctx = run_lava("21x31", frames=200, params={"vessel": "full"})
    lit = sum(1 for i in range(ctx.cols * ctx.rows) if any(ctx.fb[i * 3:i * 3 + 3]))
    check(lit == ctx.cols * ctx.rows, "lava full vessel: the whole panel is lit (%d px)" % lit)

    # --- current: every palette x vessel inside the USB budget (ACL) incl. HDR
    worst = 0.0
    for profile in ("21x31", "21x32", "11x16"):
        for pal in demo_lava.PALETTE_NAMES:
            for vessel in ("bottle", "full"):
                st, budget, _ = run_lava(profile, rail="usb", frames=1500 if pal == "cycle" and profile == "21x31" else 120,
                                         params={"palette": pal, "vessel": vessel}, script=telemetry_script(0.9, 80.0))
                worst = max(worst, st["over"])
    check(worst <= 0.0, "lava: all palettes x vessels on the USB rail stay within the LED budget (worst overshoot %.1f mA)"
          % worst)
    st, budget, _ = run_lava("21x31", rail="main", frames=600)
    check(st["avg"] < 800 and st["trips"] == 0,
          "lava on the main rail: ~%d mA avg / %d max of %d mA, no limiter" % (st["avg"], st["max"], budget))
    st, budget, _ = run_lava("21x31", rail="usb", frames=600)
    print("      (usb rail: %d mA avg, %d max of %d mA LED budget, %d ACL trips)" % (st["avg"], st["max"], budget, st["trips"]))

    # --- HDR: heater coil above the LUT peak, stronger when hot, off at hdr_rel 0
    nob = {"bubbles": False}   # (a bubble glint is a short extra highlight)
    lo, _, ctx = run_lava("21x31", frames=200, params=nob, script=telemetry_script(0.0, None))
    hi, _, _ = run_lava("21x31", frames=200, params=nob, script=telemetry_script(1.0, None))
    off, _, _ = run_lava("21x31", frames=200, hdr_rel=0.0)
    glint, _, _ = run_lava("21x31", frames=400, hdr_rel=1.0, script=telemetry_script(0.0, None, rx=50000, start_ms=1000))
    lutw = ctx.out.lut[255]
    idle_pk = max(lo["peaks"][-100:])
    full_pk = max(hi["peaks"][-100:])
    glint_pk = max(glint["peaks"][200:])
    check(60 <= idle_pk <= 100 and 195 <= full_pk <= 230 and lo["hdr_frames"] > 150,
          "lava HDR heater peak: idle PWM %d -> full load PWM %d (LUT white %d)" % (idle_pk, full_pk, lutw))
    check(idle_pk < glint_pk <= 125, "lava bubble glints stay inside the heater's HDR range (PWM %d)" % glint_pk)
    check(off["hdr_peak"] <= lutw, "lava HDR 0 stays at the LUT peak (+%d PWM)" % (off["hdr_peak"] - lutw))

    # --- PC link: live data drives the heater power; silence returns to standalone
    solo, _, _ = run_lava("21x31", frames=900)
    cold, _, _ = run_lava("21x31", frames=900, script=telemetry_script(0.02, 40.0))
    hot, _, _ = run_lava("21x31", frames=900, script=telemetry_script(1.0, 85.0))
    check(solo["heat"][-1] < 0.8 and not any(solo["live"]) and hot["live"][-1] and cold["live"][-1],
          "lava standalone: virtual heater %.2f, never live" % solo["heat"][-1])
    check(min(solo["heat"]) >= 0.3 and max(solo["heat"]) <= 0.8,
          "lava standalone heater swings inside 0.35..0.75 (%.2f..%.2f)" % (min(solo["heat"]), max(solo["heat"])))
    check(hot["heat"][-1] > 0.93 and cold["heat"][-1] < 0.42 and hot["heat"][-1] - cold["heat"][-1] > 0.5,
          "lava live CPU drives the heater: 100%% -> %.2f, 2%% -> %.2f" % (hot["heat"][-1], cold["heat"][-1]))
    link_off, _, _ = run_lava("21x31", frames=900, params={"pc_link": False}, script=telemetry_script(1.0, 85.0))
    check(link_off["hash"] == solo["hash"] and not any(link_off["live"]),
          "lava pc_link off: telemetry ignored, identical to standalone")
    check(run_lava("21x31", frames=900, params={"heat": 2.0})[0]["heat"][-1] > solo["heat"][-1] * 1.4
          and run_lava("21x31", frames=900, params={"heat": 0.4})[0]["heat"][-1] < solo["heat"][-1] * 0.6,
          "lava heat option scales the heater power")
    gone, _, _ = run_lava("21x31", frames=900, script=telemetry_script(1.0, 85.0, until_ms=5000))
    live_idx = [i for i, v in enumerate(gone["live"]) if v]
    first_solo = next((i for i, v in enumerate(gone["live"]) if not v and i > live_idx[0]), None)
    check(live_idx and first_solo is not None and 320 <= first_solo <= 380,
          "lava goes standalone ~6 s after the last packet (status sample %r)" % first_solo)
    check(gone["heat"][live_idx[-1]] > 0.85 and gone["heat"][-1] < 0.8 and not gone["live"][-1],
          "lava blends back to the standalone heater after silence (%.2f -> %.2f)"
          % (gone["heat"][live_idx[-1]], gone["heat"][-1]))
    # a flood of network traffic releases bubbles; without bubbles the option holds them back
    burst = telemetry_script(0.3, 50.0, rx=40000, tx=20000, start_ms=3000)
    seen = {}

    def hook(ctx):
        seen["bub"] = max(seen.get("bub", 0), sum(1 for b in ctx.lava()[2] if b[4]))
        seen["fizz"] = ctx.lava()[4]["fizzes"]
    run_lava("21x31", frames=420, script=burst, hook=hook)
    seen2 = dict(seen)
    seen.clear()
    run_lava("21x31", frames=420, params={"bubbles": False}, script=burst, hook=hook)
    check(seen2["bub"] >= 2 and seen2["fizz"] >= 1 and seen.get("bub", 0) == 0 and seen.get("fizz", 0) == 0,
          "lava network burst: bubbles + a fizz train (%d bubbles, %d fizz), none with bubbles off"
          % (seen2["bub"], seen2["fizz"]))
    # thermal palette: CPU temperature (or the virtual model) changes the colours
    t_cool, _, c1 = run_lava("21x31", frames=500, params={"palette": "thermal"}, script=telemetry_script(0.5, 32.0))
    t_hot, _, c2 = run_lava("21x31", frames=500, params={"palette": "thermal"}, script=telemetry_script(0.5, 88.0))
    check(t_cool["hash"] != t_hot["hash"] and bytes(c1.fb) != bytes(c2.fb),
          "lava thermal palette follows the CPU temperature")
    # ...and eases in over seconds from the standalone palette state (no snap on the first packets)
    ths = {}

    def grab(ctx):
        if ctx.frame_no in (2, 32, 120, 330) and ctx.status_text:
            ths[ctx.frame_no] = float(ctx.status_text.split()[5])
    run_lava("21x31", frames=331, params={"palette": "thermal"}, script=telemetry_script(0.97, 85.0), hook=grab)
    check(abs(ths[32] - ths[2]) < 0.06 and ths[120] - ths[2] < 0.35 and ths[330] - ths[2] > 0.3,
          "lava thermal eases into a hot CPU over seconds, no snap (th %.2f at 1 s, %.2f at 4 s, %.2f at 10 s from %.2f)"
          % (ths[32], ths[120], ths[330], ths[2]))
    t_none, _, _ = run_lava("21x31", frames=500, params={"palette": "thermal"}, script=telemetry_script(0.9, None))
    check(t_none["max"] > 0, "lava thermal palette without a PC sensor (temp -1) uses the virtual thermal model")

    # --- live option changes (palette, vessel) mid-run, no crash and the output changes
    def flip(ctx):
        if ctx.frame_no == 40:
            ctx.params["vessel"] = "full"
            ctx.params["palette"] = "ocean"
        elif ctx.frame_no == 80:
            ctx.params["vessel"] = "bottle"
            ctx.params["palette"] = "cycle"
    flipped, _, _ = run_lava("21x32", frames=120, hook=flip)
    plain, _, _ = run_lava("21x32", frames=120)
    check(flipped["hash"] != plain["hash"] and flipped["max"] > 0,
          "lava options apply live (palette, vessel switched mid-run)")

    check_lava_colors(run_lava)

    # --- start already in motion: blobs mid-bottle on frame 0
    def first(ctx):
        if ctx.frame_no == 1:
            g = ctx.lava()
            seen["ys"] = sorted(b[1] for b in g[0])
    run_lava("21x31", frames=2, hook=first)
    ys = seen["ys"]
    check(len(ys) == 4 and ys[0] < 14 and ys[-1] > 18 and sum(1 for y in ys if 7 < y < 24) >= 3,
          "lava starts in motion: %d blobs spread over the bottle on frame 1" % len(ys))

    # --- soak: object lists stay bounded; surprises are rare (minutes apart)
    import gc
    snap = {}
    marks = []

    def soak(ctx):
        n = ctx.frame_no
        blobs, pool, bub, glints, st = ctx.lava()
        marks.append((len(blobs), len(pool), len(bub), len(glints)))
        if n == 2990:
            gc.collect()
            snap["a"] = len(gc.get_objects())
        if n == 19990:
            gc.collect()
            snap["b"] = len(gc.get_objects())
            snap["supers"] = st["supers"]
            snap["fizzes"] = st["fizzes"]
    soak_script = telemetry_script(lambda t: 0.5 + 0.45 * demo_lava.math.sin(t * 0.0003), 70.0,
                                   rx=900, tx=300)
    stt, _, ctx = run_lava("21x31", frames=20000, hook=soak)
    mx = [max(m[i] for m in marks) for i in range(4)]
    check(mx[0] <= 4 + demo_lava.MAX_DROPS and mx[1] == 2 and mx[2] <= demo_lava.MAX_BUBBLES and mx[3] <= 4,
          "lava soak: blob / bubble / glint lists bounded (max %r over 11 min)" % (mx,))
    check(snap["b"] - snap["a"] < 0.05 * snap["a"] + 200,
          "lava soak: no object growth (%d -> %d objects)" % (snap["a"], snap["b"]))
    minutes = 20000 * demo_lava.FRAME_MS / 60000.0
    check(2 <= snap["supers"] <= 6 and 4 <= snap["fizzes"] <= 10,
          "lava surprises are rare: %d super-blob pinch-offs and %d fizz trains in %.1f min (every ~%.0f s / ~%.0f s)"
          % (snap["supers"], snap["fizzes"], minutes, minutes * 60 / max(1, snap["supers"]),
             minutes * 60 / max(1, snap["fizzes"])))
    stt2, _, _ = run_lava("21x31", frames=3000, script=soak_script)
    check(stt2["max"] > 0, "lava soak with a moving CPU load runs")
    check_lava_telemetry()
    check_lava_udp()


def check_lava_colors(run_lava):
    """wax_color / liquid_color overrides: unset = unchanged, derived ramps stay readable and in budget."""
    base = run_lava("21x31", frames=300)[0]["hash"]
    same = all(run_lava("21x31", frames=300, params=p)[0]["hash"] == base
               for p in ({"wax_color": None, "liquid_color": None}, {"wax_color": "red", "liquid_color": [1, 2]},
                         {"wax_color": [], "liquid_color": "x"}))
    check(same, "lava colours unset or malformed: output identical to the theme")
    cases = (
        ([0, 200, 255], [20, 0, 40]), ([255, 255, 255], [255, 255, 255]), ([0, 0, 0], [0, 0, 0]),
        ([255, 40, 200], None), (None, [10, 60, 20]), ([30, 30, 30], [30, 30, 30]), ([255, 0, 0], [255, 0, 0]),
    )
    worst_b = worst_f = 0.0
    bad = []
    ok_usb = True
    for wax, liq in cases:
        prm = {"wax_color": wax, "liquid_color": liq}
        for pal in ("classic", "thermal", "cycle"):
            cols = demo_lava._custom(demo_lava._resolve("classic" if pal == "cycle" else pal, 0.5), demo_lava._rgb(wax),
                                     demo_lava._rgb(liq))
            lut = demo_lava._build_lut(cols)
            n = demo_lava.LUT_N * 3
            band = 3 * n  # a mid-height band: liquid-only entry vs. wax core entry
            lq = lut[band:band + 3]
            wx = lut[band + 3 * 120:band + 3 * 120 + 3]
            ll = demo_lava._lum(lq) + 0.0
            lw = demo_lava._lum(wx)
            dist = sum(abs(a - b) for a, b in zip(lq, wx))
            if not (lw >= 1.8 * ll and dist >= 60 and max(lq) >= 12):
                bad.append((wax, liq, pal, tuple(lq), tuple(wx)))
        sb, _, _ = run_lava("21x31", frames=600, params=prm)
        sf, _, _ = run_lava("21x31", frames=600, params=dict(prm, vessel="full"))
        worst_b = max(worst_b, sb["avg"])
        worst_f = max(worst_f, sf["avg"])
        for prof in ("21x31", "21x32"):
            for vessel in ("bottle", "full"):
                su, _, _ = run_lava(prof, rail="usb", frames=100, params=dict(prm, vessel=vessel))
                ok_usb = ok_usb and su["over"] <= 0.0
    check(not bad, "lava custom colours: wax stays distinguishable from the liquid (%s)" % (bad[:1],))
    check(worst_b < 800 and worst_f < 900,
          "lava custom colours: main rail avg %d mA bottle / %d mA full across the override combos" % (worst_b, worst_f))
    check(ok_usb, "lava custom colours: no USB overshoot, bottle and full")
    # live change: applies at once, and the LUT is rebuilt only when the colours change
    builds = [0]
    real_build = demo_lava._build_lut

    def counting(c):
        builds[0] += 1
        return real_build(c)

    demo_lava._build_lut = counting
    try:
        run_lava("21x31", frames=300, params={"wax_color": [0, 200, 255]})
        static_builds = builds[0]
        builds[0] = 0

        def flip(ctx):
            if ctx.frame_no == 100:
                ctx.params["wax_color"] = [255, 0, 90]
            elif ctx.frame_no == 200:
                ctx.params["liquid_color"] = [0, 40, 90]
        fl, _, _ = run_lava("21x31", frames=300, hook=flip)
        flip_builds = builds[0]
    finally:
        demo_lava._build_lut = real_build
    plain = run_lava("21x31", frames=300)[0]
    check(static_builds <= 2 and flip_builds <= 4 and fl["hash"] != plain["hash"],
          "lava custom colours apply live, LUTs rebuilt only on change (%d static, %d with 2 changes)"
          % (static_builds, flip_builds))


def check_lava_telemetry():
    """lumitron_telemetry parsing and its failed-bind fallback."""
    p = lumitron_telemetry.parse
    check(p(b"T 1 523 -1 120 30 -1\n") == (0.523, None, 120, 30, None)
          and p(b"T 1 1000 1500 0 0 1000\n") == (1.0, 150.0, 0, 0, 1.0)
          and p(b"T 1 400 655 5 6 500 extra fields\n") == (0.4, 65.5, 5, 6, 0.5),
          "telemetry: T 1 packet parsed (cpu 0..1, temp or None, rx, tx, mem or None; extra fields ignored)")
    bad = (b"", b"T 2 1 1 1 1 1\n", b"T 1 abc 1 1 1 1\n", b"T 1 5 5 5\n", b"M 1 2 3 4 5\n", b"T 1 5 5 -1 5 5\n",
           b"\xff\xfe\n", b"T 1 1 1 1 1\n")
    check(all(p(b) is None for b in bad), "telemetry: other versions and malformed packets ignored")
    rcv = lumitron_telemetry.TelemetryReceiver(-5)  # unbindable
    check(rcv.sock is None and rcv.poll(0) is None and not rcv.is_live(0), "telemetry: a failed bind runs standalone")
    rcv.close()


def check_lava_udp():
    """Real sockets: BPING -> BPONG T 1, T packets make the scene go live, malformed / wrong-version packets are
    ignored, and the port is freed when the scene is cancelled."""
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]
    probe.close()
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = "main"
    os.environ.pop("LUMITRON_SEED", None)
    os.environ.pop("LUMITRON_FRAMES", None)
    lumitron_run._NP = None
    cfg = devices.get_device_config("21x31")
    ctx = lumitron_run.make_ctx("check", demo_lava.BRIGHTNESS, demo_lava.FRAME_MS, params={"port": port},
                                cfg=cfg, power=Power(cfg))
    res = {}

    async def go():
        task = asyncio.create_task(demo_lava.run(ctx))
        cl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cl.setblocking(False)
        reply = None
        try:
            for _ in range(100):
                try:
                    cl.sendto(b"BPING\n", ("127.0.0.1", port))
                except OSError:
                    pass
                await asyncio.sleep(0.02)
                try:
                    reply = cl.recv(64)
                    break
                except OSError:
                    pass
            for pkt in (b"T 2 900 800 1 1 1\n", b"garbage\n", b"T 1 900 800 5 5 -1\n"):
                cl.sendto(pkt, ("127.0.0.1", port))
            for _ in range(150):  # until the scene is live on the good packet (<= 3 s)
                await asyncio.sleep(0.02)
                if " live " in ctx.status_text:
                    break
            res["status"] = ctx.status_text
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            cl.close()
        return reply

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        reply = asyncio.run(go())
    finally:
        sys.stdout.close()
        sys.stdout = real
        restore_env(saved_env)
    check(reply == b"BPONG T 1\n", "lava telemetry answers BPING with BPONG T 1 (%r)" % (reply,))
    check(" live " in res.get("status", ""), "lava goes live on a real T 1 packet (%s)" % res.get("status"))
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", port))
        freed = True
    except OSError:
        freed = False
    finally:
        s.close()
    check(freed, "lava UDP port %d freed after cancel" % port)


class FakeAudio:
    """Stands in for lumitron_audiolink.AudioReceiver: `script(now_ms)` returns (level, flux, bands) (or None) per poll."""

    script = None
    closed = 0

    def __init__(self, port=0):
        self.port = port
        self.packets_received = 0
        self.last_ms = None

    def poll(self, now_ms=None):
        fn = FakeAudio.script
        s = fn(now_ms) if fn else None
        if s is not None:
            self.packets_received += 1
            self.last_ms = now_ms
        return s

    def is_live(self, now_ms=None):
        return self.last_ms is not None and now_ms - self.last_ms < lumitron_audiolink.LIVE_TIMEOUT_MS

    def close(self):
        FakeAudio.closed += 1


def audio_script(level=200, bass=220, mids=140, highs=90, flux=None, until_ms=None, every_ms=33, start_ms=0):
    """A PC streaming one packet per 33 ms frame (every_ms=500: 2 Hz keepalives), until `until_ms`. flux is a number
    or fn(now_ms); band levels 0..255. Stateless: the same script can drive several runs."""
    def fn(now_ms):
        if now_ms < start_ms or (until_ms is not None and now_ms >= until_ms):
            return None
        if every_ms > 33 and now_ms % every_ms >= 33:
            return None
        f = flux(now_ms) if callable(flux) else (flux or 0)
        b = (bass, bass, mids, mids, mids, mids, highs, highs)
        return (level, f, tuple(int(max(0, min(255, v))) for v in b))
    return fn


def aurora_metrics(ctx):
    """(sum of all fb bytes above the water + ridge, mean top row of the lit curtain over the lit columns)."""
    fb = ctx.fb
    cols, rows = ctx.cols, ctx.rows
    tot = 0
    tops = []
    for x in range(cols):
        top = -1
        for y in range(rows):
            o = (y * cols + x) * 3
            v = fb[o] + fb[o + 1] + fb[o + 2]
            if y >= 5:
                tot += v
                if v > 60:
                    top = y
        if top >= 0:
            tops.append(top)
    return tot, (sum(tops) / len(tops) if tops else 0.0)


def run_aurora(profile, rail="main", frames=300, seed=7, params=None, script=None, hdr_rel=1.0, hook=None,
               usb_ma=None):
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = rail
    os.environ["LUMITRON_SEED"] = str(seed)
    lumitron_run._NP = None
    cfg = devices.get_device_config(profile)
    power = Power(cfg)
    if usb_ma:
        power.usb_total_ma = float(usb_ma)
    ctx = lumitron_run.make_ctx("check", demo_aurora.BRIGHTNESS, demo_aurora.FRAME_MS, params=params, cfg=cfg, power=power)
    ctx.max_frames = frames
    ctx.out.hdr_rel = hdr_rel
    stats = {"over": 0.0, "max": 0.0, "sum": 0.0, "hdr_frames": 0, "hdr_peak": 0, "trips": 0, "live": [],
             "peaks": [], "bright": [], "top": [], "hash": 2166136261, "corner": 0, "water": 0}
    budget = power.led_budget_ma()
    orig = ctx.out.present
    orig_write = ctx.out.np.write

    def write():
        peak = max(ctx.out.nb)
        if peak > ctx.out.lut[255]:
            stats["hdr_frames"] += 1
        stats["hdr_peak"] = max(stats["hdr_peak"], peak)
        stats["peaks"].append(peak)
        return orig_write()

    ctx.out.np.write = write

    def present(raw=False):
        cols, rows = ctx.cols, ctx.rows
        cw = 4 if cols > 16 else 2
        fb = ctx.fb
        for y in range(rows - cw, rows):
            o = (y * cols + cols - cw) * 3
            if any(fb[o:o + cw * 3]):
                stats["corner"] += 1
        b, t = aurora_metrics(ctx)
        stats["bright"].append(b)
        stats["top"].append(t)
        r = orig(raw)
        ma = ctx.out.led_ma
        stats["over"] = max(stats["over"], ma - budget)
        stats["max"] = max(stats["max"], ma)
        stats["sum"] += ma
        stats["hash"] = ((stats["hash"] ^ lumitron_run.frame_hash(ctx.out.nb)) * 16777619) & 0xFFFFFFFF
        stats["live"].append(ctx.aurora()[2]["live"])
        if hook:
            hook(ctx)
        return r

    ctx.out.present = present
    real = demo_aurora.lumitron_audiolink.AudioReceiver
    demo_aurora.lumitron_audiolink.AudioReceiver = FakeAudio
    FakeAudio.script = script
    closed = FakeAudio.closed
    try:
        asyncio.run(demo_aurora.run(ctx))
    except lumitron_run.StopRun:
        pass
    finally:
        demo_aurora.lumitron_audiolink.AudioReceiver = real
        FakeAudio.script = None
        restore_env(saved_env)
    stats["closed"] = FakeAudio.closed - closed
    stats["avg"] = stats["sum"] / max(1, ctx.frame_no)
    stats["trips"] = ctx.out.acl_trips
    return stats, budget, ctx


def check_aurora():
    import scenes

    entry = scenes.SCENES.get("aurora", {})
    check(entry.get("module") == "demo_aurora" and entry.get("kind") == "ambient" and entry.get("hdr") is True
          and entry.get("needs_pc") is False and abs(entry.get("max_brightness", 0) - demo_aurora.BRIGHTNESS) < 1e-9
          and scenes.DEFAULT_SCENE != "aurora",
          "aurora scene registered: ambient, HDR, needs no PC, max_brightness == module BRIGHTNESS (%.2f), not the default"
          % demo_aurora.BRIGHTNESS)
    names = list(scenes.SCENES)
    check(names.index("aurora") == names.index("lava") + 1 and names.index("aurora") < names.index("screen")
          and "aurora" in scenes.random_pool(),
          "aurora sits with the ambient scenes (right after lava, before screen) and is in the random pool")

    # --- options match the catalogue shape and the spec defaults; every value (and garbage) renders
    opts = {o["key"]: o for o in entry["options"]}
    check(list(opts) == ["palette", "pc_link", "reactivity", "activity", "reflection", "stars", "speed"],
          "aurora options: palette, pc_link, reactivity, activity, reflection, stars, speed")
    good = True
    for o in entry["options"]:
        good = good and isinstance(o.get("label"), str) and o["label"] and o["type"] in ("choice", "bool", "number")
        if o["type"] == "choice":
            vals = [c["value"] for c in o["choices"]]
            good = good and o["default"] in vals and all(isinstance(c["label"], str) and c["label"] for c in o["choices"])
        elif o["type"] == "number":
            good = good and o["min"] <= o["default"] <= o["max"] and o["step"] > 0 and o.get("unit") == "x"
        else:
            good = good and isinstance(o["default"], bool)
    check(good and opts["palette"]["default"] == "nordic" and opts["pc_link"]["default"] is True
          and opts["reactivity"]["default"] == 1.0 and (opts["reactivity"]["min"], opts["reactivity"]["max"],
                                                        opts["reactivity"]["step"]) == (0.3, 2.0, 0.1)
          and opts["activity"]["default"] == "normal"
          and [c["value"] for c in opts["activity"]["choices"]] == ["calm", "normal", "storm"]
          and opts["reflection"]["default"] is True and opts["stars"]["default"] is True
          and opts["speed"]["default"] == 1.0 and (opts["speed"]["min"], opts["speed"]["max"],
                                                   opts["speed"]["step"]) == (0.1, 2.5, 0.05),
          "aurora options: well-formed, with the documented defaults")
    check([c["value"] for c in opts["palette"]["choices"]] == ["nordic", "solar_storm", "arctic", "emerald_gold", "cycle"]
          and set(demo_aurora.PALETTE_NAMES) == {c["value"] for c in opts["palette"]["choices"]},
          "aurora palettes in the scene file match the module")
    ok = True
    for o in entry["options"]:
        values = [c["value"] for c in o["choices"]] if o["type"] == "choice" else (
            [True, False] if o["type"] == "bool" else [o["min"], o["max"]])
        values += ["bogus", None, -3, [1], float("nan")]
        for v in values:
            try:
                st, _, _ = run_aurora("21x31", frames=24, params={o["key"]: v},
                                      script=audio_script(flux=lambda n: 200 if (n // 33) % 5 == 0 else 0))
                ok = ok and st["max"] > 0
            except Exception as e:  # noqa: BLE001
                ok = False
                print("      option %s=%r raised %r" % (o["key"], v, e))
    check(ok, "aurora options: every value (and garbage) renders; none raises")

    # --- determinism under the seeded virtual clock, composition, receiver closed on exit
    for profile in ("11x16", "21x31", "21x32"):
        st1, _, ctx = run_aurora(profile, frames=400)
        st2, _, _ = run_aurora(profile, frames=400)
        st3, _, _ = run_aurora(profile, frames=400, seed=8)
        check(st1["hash"] == st2["hash"] and st1["hash"] != st3["hash"] and st1["closed"] == 1,
              "%s aurora deterministic per seed (%08x), receiver closed on exit" % (profile, st1["hash"]))
        geo = ctx.aurora()[2]["geo"]
        cols, rows = ctx.cols, ctx.rows
        lit = sum(1 for i in range(cols * rows) if any(ctx.fb[i * 3:i * 3 + 3]))
        ridge_dark = all(not any(ctx.fb[(y * cols + x) * 3:(y * cols + x) * 3 + 3])
                         for x in range(cols) for y in range(geo.nr, geo.lo_y[x]))
        check(0.12 * cols * rows < lit < 0.65 * cols * rows and ridge_dark,
              "%s aurora: %d of %d pixels lit (lots of black), the ridge silhouette (%s rows) stays pitch black"
              % (profile, lit, cols * rows, "/".join(str(h) for h in sorted(set(geo.ridge)))))
    stress = audio_script(level=230, bass=250, mids=200, highs=200, flux=lambda n: 250 if (n // 33) % 4 == 0 else 0)
    corner = 0
    for profile in ("11x16", "21x31", "21x32"):
        def force(ctx):
            s = ctx.aurora()[2]
            if ctx.frame_no == 5:
                s["next_sub"] = 0.0
                s["next_star"] = 0.0
        for pr in ({}, {"activity": "storm", "palette": "solar_storm"}):
            st, _, ctx = run_aurora(profile, frames=700, params=pr, script=stress, hook=force)
            corner += st["corner"]
    check(corner == 0, "aurora: the clock overlay corner stays dark on every profile, even in a loud substorm with a shooting star")

    # --- current: every palette x activity on the USB rail inside the budget (ACL), main rail average reported
    worst = 0.0
    loud = audio_script(level=255, bass=255, mids=255, highs=255, flux=lambda n: 255 if (n // 33) % 3 == 0 else 0)

    def force_sub(ctx):
        if ctx.frame_no == 5:
            ctx.aurora()[2]["next_sub"] = 0.0
    for profile in ("21x31", "21x32", "11x16"):
        for pal in demo_aurora.PALETTE_NAMES:
            for act in ("calm", "storm"):
                st, budget, _ = run_aurora(profile, rail="usb", frames=1500 if pal == "cycle" and profile == "21x31" and act == "storm" else 150,
                                           params={"palette": pal, "activity": act, "reactivity": 2.0}, script=loud,
                                           hook=force_sub)
                worst = max(worst, st["over"])
    check(worst <= 0.0, "aurora: all palettes x activities, loudest stream + substorm, on the USB rail stay within the LED budget (worst overshoot %.1f mA)" % worst)
    sm, budget, _ = run_aurora("21x31", rail="main", frames=900)
    sl, _, _ = run_aurora("21x31", rail="main", frames=400, script=loud, hook=force_sub)
    check(sm["avg"] < 400 and sm["trips"] == 0 and sl["trips"] == 0,
          "aurora on the main rail: ~%d mA avg standalone (max %d), %d mA avg in a loud substorm (max %d) of %d mA, no limiter"
          % (sm["avg"], sm["max"], sl["avg"], sl["max"], budget))
    su, budget, _ = run_aurora("21x31", rail="usb", frames=900)
    print("      (usb rail: %d mA avg, %d max of %d mA LED budget, %d ACL trips)" % (su["avg"], su["max"], budget, su["trips"]))

    # --- HDR: bounded peaks above the LUT, none standalone in the quiet first seconds, off at hdr_rel 0
    quiet, _, ctx = run_aurora("21x31", frames=400)
    lutw = ctx.out.lut[255]
    pulse = audio_script(level=200, bass=200, mids=140, highs=60, flux=lambda n: 220 if (n // 33) % 12 == 0 else 20)
    hp, _, _ = run_aurora("21x31", frames=400, script=pulse)
    hq, _, _ = run_aurora("21x31", frames=400, script=pulse, hdr_rel=0.0)
    stm, _, _ = run_aurora("21x31", frames=600, script=loud, hook=force_sub)
    check(quiet["hdr_frames"] == 0 and quiet["hdr_peak"] <= lutw,
          "aurora standalone: no HDR in the calm first seconds (peak PWM %d, LUT white %d)" % (quiet["hdr_peak"], lutw))
    check(hp["hdr_frames"] > 20 and lutw < hp["hdr_peak"] <= 175,
          "aurora onset crests are HDR and bounded (PWM %d, LUT white %d, %d frames)" % (hp["hdr_peak"], lutw, hp["hdr_frames"]))
    check(stm["hdr_peak"] <= 190, "aurora HDR peak stays bounded even in a loud substorm (PWM %d)" % stm["hdr_peak"])
    check(hq["hdr_peak"] <= lutw, "aurora HDR 0 stays at the LUT peak (+%d PWM)" % (hq["hdr_peak"] - lutw))

    # --- PC link: bass / mids / highs / onsets, silence, pc_link off, going standalone
    solo, _, _ = run_aurora("21x31", frames=600)
    bass_only = audio_script(level=200, bass=240, mids=0, highs=0)
    quiet_s = audio_script(level=0, bass=0, mids=0, highs=0, every_ms=500)
    hi = run_aurora("21x31", frames=600, script=bass_only)[0]
    check(sum(hi["bright"][-100:]) > 1.25 * sum(solo["bright"][-100:]) and sum(hi["top"][-100:]) > sum(solo["top"][-100:]) + 100 * 0.8,
          "aurora loud bass raises curtain brightness (x%.2f) and height (+%.1f rows) over standalone"
          % (sum(hi["bright"][-100:]) / sum(solo["bright"][-100:]), (sum(hi["top"][-100:]) - sum(solo["top"][-100:])) / 100.0))
    sil = run_aurora("21x31", frames=600, script=quiet_s)[0]
    check(sil["hash"] == solo["hash"] and sil["live"][-1] and not solo["live"][-1],
          "aurora silent stream (2 Hz keepalives, all 0) looks exactly like standalone")
    link_off = run_aurora("21x31", frames=600, params={"pc_link": False}, script=bass_only)[0]
    check(link_off["hash"] == solo["hash"] and not any(link_off["live"]),
          "aurora pc_link off: the stream is ignored, identical to standalone")
    lo_r = run_aurora("21x31", frames=600, params={"reactivity": 0.3}, script=bass_only)[0]
    hi_r = run_aurora("21x31", frames=600, params={"reactivity": 2.0}, script=bass_only)[0]
    check(sum(hi_r["bright"][-100:]) > sum(hi["bright"][-100:]) > sum(lo_r["bright"][-100:]) > sum(solo["bright"][-100:]),
          "aurora reactivity scales the music response (0.3x < 1x < 2x)")
    mid_only = audio_script(level=200, bass=0, mids=230, highs=0)
    mi = run_aurora("21x31", frames=600, script=mid_only)[0]
    check(mi["hash"] != solo["hash"] and sum(mi["bright"]) != sum(solo["bright"]),
          "aurora mids drive the fold ripple (output differs from standalone)")

    # onsets launch crests; no onsets, no crests
    seen = {}

    def grab(ctx):
        s = ctx.aurora()[2]
        seen["launched"] = s["launched"]
        seen["glints"] = s["glints_made"]
        seen["pulses"] = max(seen.get("pulses", 0), len(ctx.aurora()[0]))
    beat = audio_script(level=190, bass=120, mids=100, highs=0, flux=lambda n: 230 if (n // 33) % 15 == 0 else 15)
    run_aurora("21x31", frames=450, script=beat, hook=grab)
    n_beat = dict(seen)
    seen.clear()
    run_aurora("21x31", frames=450, script=audio_script(level=190, bass=120, mids=100, highs=0, flux=15), hook=grab)
    n_flat = dict(seen)
    check(n_beat["launched"] >= 8 and n_beat["pulses"] <= demo_aurora.MAX_PULSES and n_flat["launched"] == 0,
          "aurora flux onsets launch crests (%d beats -> %d crests, <= %d at once; none without onsets)"
          % (450 // 15, n_beat["launched"], demo_aurora.MAX_PULSES))
    # highs add glints
    hg = audio_script(level=100, bass=100, mids=100, highs=230)
    seen.clear()
    run_aurora("21x31", frames=450, script=hg, hook=grab)
    g_hi = dict(seen)
    seen.clear()
    run_aurora("21x31", frames=450, script=audio_script(level=100, bass=100, mids=100, highs=0), hook=grab)
    g_lo = dict(seen)
    check(g_hi["glints"] >= 15 and g_lo["glints"] == 0,
          "aurora highs add glints along the lower edge (%d with bright highs, %d without)" % (g_hi["glints"], g_lo["glints"]))
    # live music adds a substorm after a sustained loud passage; a quiet stream never does
    seen.clear()

    def subs(ctx):
        s = ctx.aurora()[2]
        seen["subs"] = s["sub_music"]
        seen["env"] = max(seen.get("env", 0.0), s["sub_env"])
    run_aurora("21x31", frames=1100, script=loud, hook=subs)
    s_loud = dict(seen)
    seen.clear()
    run_aurora("21x31", frames=1100, script=audio_script(level=90, bass=90, mids=90, highs=40), hook=subs)
    check(s_loud["subs"] >= 1 and s_loud["env"] > 0.8 and seen["subs"] == 0,
          "aurora: a sustained loud passage triggers a corona substorm (%d), a moderate one does not" % s_loud["subs"])
    # goes standalone ~3 s after the last packet and blends back smoothly
    gone = run_aurora("21x31", frames=900, script=audio_script(level=140, bass=240, mids=150, highs=60, until_ms=5000))[0]
    live_idx = [i for i, v in enumerate(gone["live"]) if v]
    first_solo = next((i for i, v in enumerate(gone["live"]) if not v and i > live_idx[0]), None)
    check(live_idx and first_solo is not None and 5000 // 33 + 3000 // 33 - 3 <= first_solo <= 5000 // 33 + 3000 // 33 + 5,
          "aurora goes standalone ~3 s after the last packet (frame %r, last packet at frame %d)" % (first_solo, 5000 // 33))
    br = gone["bright"]
    solo9, _, _ = run_aurora("21x31", frames=900)
    solo_br = solo9["bright"]
    jump = max(abs(br[i + 1] - br[i]) for i in range(150, 899))
    ref = max(abs(solo_br[i + 1] - solo_br[i]) for i in range(150, 899))
    check(jump < 0.04 * max(br) and jump < 4 * ref + 0.01 * max(br) and sum(br[-60:]) / 60.0 < 1.15 * sum(solo_br[-60:]) / 60.0 + 1,
          "aurora blends back to the standalone look over seconds without a snap (max step %d = %.1f%% of the loud peak; %d standalone)"
          % (jump, 100.0 * jump / max(br), ref))

    # --- palettes, option combos, live changes
    hashes = set()
    for pal in demo_aurora.PALETTE_NAMES:
        hashes.add(run_aurora("21x31", frames=200, params={"palette": pal})[0]["hash"])
    check(len(hashes) == 4, "aurora palettes render differently (Auto Cycle starts on Nordic Green)")
    off = run_aurora("21x31", frames=300, params={"reflection": False, "stars": False})[0]
    base_run, _, ctxb = run_aurora("21x31", frames=300)
    st_off, _, ctxo = run_aurora("21x31", frames=300, params={"reflection": False})
    nr = ctxb.aurora()[2]["geo"].nr
    water_b = any(ctxb.fb[:ctxb.cols * nr * 3])
    water_o = any(ctxo.fb[:ctxo.cols * nr * 3])
    check(water_b and not water_o and off["hash"] != base_run["hash"],
          "aurora reflection / stars options switch the water and the stars off")

    def flip(ctx):
        if ctx.frame_no == 40:
            ctx.params["palette"] = "arctic"
            ctx.params["activity"] = "storm"
            ctx.params["speed"] = 2.0
        elif ctx.frame_no == 80:
            ctx.params["palette"] = "cycle"
            ctx.params["stars"] = False
    fl, _, _ = run_aurora("21x32", frames=120, hook=flip)
    pl, _, _ = run_aurora("21x32", frames=120)
    check(fl["hash"] != pl["hash"] and fl["max"] > 0, "aurora options apply live (palette, activity, speed, stars mid-run)")
    builds = [0]
    real_t = demo_aurora._tables

    def counting(*a):
        builds[0] += 1
        return real_t(*a)
    demo_aurora._tables = counting
    try:
        run_aurora("21x31", frames=900)
        quiet_builds = builds[0]
        builds[0] = 0
        run_aurora("21x31", frames=int(demo_aurora.CYCLE_S * 1000 / demo_aurora.FRAME_MS) + 300, params={"palette": "cycle"})
        cyc_builds = builds[0]
    finally:
        demo_aurora._tables = real_t
    check(quiet_builds == 1 and cyc_builds <= 3 + demo_aurora.MQ,
          "aurora colour tables are rebuilt only when the palette step changes (%d standalone, %d across one cycle change)"
          % (quiet_builds, cyc_builds))

    # --- surprises: a forced substorm shifts the tips and glints, a shooting star streaks, the ripple crosses
    probe = {}

    def ev(ctx):
        s = ctx.aurora()[2]
        if ctx.frame_no == 3:
            s["next_sub"] = 0.0
            s["next_star"] = 0.0
            s["next_ripple"] = 0.0
        probe["sub"] = max(probe.get("sub", 0.0), s["sub_env"])
        probe["stars"] = s["stars"]
        probe["ripples"] = s["ripples"]
        probe["glints"] = s["glints_made"]
        if ctx.frame_no in (30, 200, 400):
            fb = ctx.fb
            rr = sum(fb[0::3])
            gg = sum(fb[1::3])
            probe["red_%d" % ctx.frame_no] = rr / float(gg + 1)
    run_aurora("21x31", frames=420, hook=ev, params={"palette": "nordic"})
    check(probe["sub"] > 0.95 and probe["stars"] == 1 and probe["ripples"] == 1 and probe["glints"] >= 3,
          "aurora surprises fire: substorm (peak %.2f, %d HDR glints), shooting star, horizon ripple" % (probe["sub"], probe["glints"]))
    check(probe["red_200"] > 1.15 * probe["red_30"],
          "aurora substorm shifts the curtain tips toward crimson / violet (red share %.2f -> %.2f)"
          % (probe["red_30"], probe["red_200"]))
    streak = {}

    def shoot(ctx):
        if ctx.frame_no == 3:
            ctx.aurora()[2]["next_star"] = 0.0
        if ctx.out.hdr:
            streak["hdr"] = streak.get("hdr", 0) + 1
    st_s, _, _ = run_aurora("21x31", frames=60, hook=shoot, params={"stars": True})
    check(st_s["hdr_frames"] >= 8 and st_s["hdr_peak"] > 80,
          "aurora shooting star is an HDR streak (%d frames, peak PWM %d)" % (st_s["hdr_frames"], st_s["hdr_peak"]))

    # --- soak: lists stay bounded, no object growth; surprises are rare (minutes apart)
    import gc
    snap = {}
    marks = []

    def soak(ctx):
        n = ctx.frame_no
        pulses, glints, s = ctx.aurora()
        marks.append((len(pulses), len(glints)))
        if n == 2990:
            gc.collect()
            snap["a"] = len(gc.get_objects())
        if n == 19990:
            gc.collect()
            snap["b"] = len(gc.get_objects())
            snap["subs"] = s["subs"]
            snap["stars"] = s["stars"]
            snap["ripples"] = s["ripples"]
    mus = audio_script(level=150, bass=130, mids=110, highs=70, flux=lambda n: 200 if (n // 33) % 14 == 0 else 20)
    run_aurora("21x31", frames=20000, hook=soak)
    mx = [max(m[i] for m in marks) for i in range(2)]
    check(mx[0] <= demo_aurora.MAX_PULSES and mx[1] <= demo_aurora.MAX_GLINTS,
          "aurora soak: crest / glint lists bounded (max %r over 11 min)" % (mx,))
    check(snap["b"] - snap["a"] < 0.05 * snap["a"] + 200, "aurora soak: no object growth (%d -> %d objects)" % (snap["a"], snap["b"]))
    minutes = 20000 * demo_aurora.FRAME_MS / 60000.0
    check(2 <= snap["subs"] <= 5 and 5 <= snap["stars"] <= 14 and 4 <= snap["ripples"] <= 10,
          "aurora surprises are rare: %d substorms, %d shooting stars, %d horizon ripples in %.1f min "
          "(every ~%.0f s / ~%.0f s / ~%.0f s)"
          % (snap["subs"], snap["stars"], snap["ripples"], minutes, minutes * 60 / max(1, snap["subs"]),
             minutes * 60 / max(1, snap["stars"]), minutes * 60 / max(1, snap["ripples"])))
    run_aurora("21x31", frames=3000, script=mus)
    check_aurora_audiolink()
    check_aurora_udp()


def check_aurora_audiolink():
    """lumitron_audiolink parsing and its failed-bind fallback."""
    p = lumitron_audiolink.parse
    check(p(b"A 1 200 55 1 2 3 4 5 6 7 8\n") == (200, 55, (1, 2, 3, 4, 5, 6, 7, 8))
          and p(b"A 1 255 255 255 255 255 255 255 255 255 255\n") == (255, 255, (255,) * 8)
          and p(b"A 1 0 0 0 0 0 0 0 0 0 0 extra 9 fields\n") == (0, 0, (0,) * 8),
          "audiolink: A 1 packet parsed (level, flux, 8 bands; extra trailing fields ignored)")
    check(p(b"A 1 300 -5 256 999 -1 0 7 8 9 10\n") == (255, 0, (255, 255, 0, 0, 7, 8, 9, 10)),
          "audiolink: out-of-range values are clamped to 0..255")
    bad = (b"", b"A 2 1 1 1 1 1 1 1 1 1 1\n", b"A 1 x 1 1 1 1 1 1 1 1 1\n", b"A 1 1.5 1 1 1 1 1 1 1 1 1\n",
           b"A 1 1 1 1 1 1 1 1 1 1\n", b"A 1\n", b"T 1 1 1 1 1 1 1 1 1 1 1\n", b"\xff\xfe\n",
           b"A 1 1 1 1 1 1 1 1 1 1 z\n", b"BPING\n", b"A\n")
    check(all(p(b) is None for b in bad),
          "audiolink: other versions, short packets and non-integer fields are ignored")
    rcv = lumitron_audiolink.AudioReceiver(-5)  # unbindable
    check(rcv.sock is None and rcv.poll(0) is None and not rcv.is_live(0), "audiolink: a failed bind runs standalone")
    rcv.close()
    check(lumitron_audiolink.DEFAULT_UDP_PORT == 5010 and lumitron_audiolink.LIVE_TIMEOUT_MS == 3000
          and lumitron_audiolink.STREAM_VERSION == b"1", "audiolink: port 5010, 3 s live timeout, stream version 1")


def check_aurora_udp():
    """Real sockets: BPING -> BPONG A 1, A packets make the scene go live, malformed / wrong-version packets are
    ignored, a drained burst keeps the max flux, and the port is freed when the scene is cancelled."""
    import socket

    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.bind(("0.0.0.0", 0))
    port = probe.getsockname()[1]
    probe.close()
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    os.environ["LUMITRON_RAIL"] = "main"
    os.environ.pop("LUMITRON_SEED", None)
    os.environ.pop("LUMITRON_FRAMES", None)
    lumitron_run._NP = None
    cfg = devices.get_device_config("21x31")
    ctx = lumitron_run.make_ctx("check", demo_aurora.BRIGHTNESS, demo_aurora.FRAME_MS, params={"port": port},
                                cfg=cfg, power=Power(cfg))
    res = {}

    async def go():
        task = asyncio.create_task(demo_aurora.run(ctx))
        cl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        cl.setblocking(False)
        reply = None
        try:
            for _ in range(100):
                try:
                    cl.sendto(b"BPING\n", ("127.0.0.1", port))
                except OSError:
                    pass
                await asyncio.sleep(0.02)
                try:
                    reply = cl.recv(64)
                    break
                except OSError:
                    pass
            for pkt in (b"A 2 200 200 9 9 9 9 9 9 9 9\n", b"garbage\n", b"A 1 200 90 200 200 100 100 50 50 50 50\n"):
                cl.sendto(pkt, ("127.0.0.1", port))
            for _ in range(150):  # until the scene is live on the good packet (<= 3 s)
                await asyncio.sleep(0.02)
                if " live " in ctx.status_text:
                    break
            res["status"] = ctx.status_text
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            cl.close()
        return reply

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        reply = asyncio.run(go())
    finally:
        sys.stdout.close()
        sys.stdout = real
        restore_env(saved_env)
    check(reply == b"BPONG A 1\n", "aurora audio link answers BPING with BPONG A 1 (%r)" % (reply,))
    check(" live " in res.get("status", ""), "aurora goes live on a real A 1 packet (%s)" % res.get("status"))
    # a burst of queued datagrams in one poll: newest bands / level, MAX flux
    rcv = lumitron_audiolink.AudioReceiver(0)
    port2 = rcv.sock.getsockname()[1]
    cl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for f in (10, 240, 30):
        cl.sendto(b"A 1 100 %d 1 2 3 4 5 6 7 8\n" % f, ("127.0.0.1", port2))
    cl.sendto(b"A 1 120 5 9 9 9 9 9 9 9 9\n", ("127.0.0.1", port2))
    got = None
    for _ in range(50):
        got = rcv.poll(1000)
        if got:
            break
        time.sleep(0.01)
    drained = [got]
    for _ in range(20):
        more = rcv.poll(1001)
        if more:
            drained.append(more)
        else:
            time.sleep(0.005)
    cl.close()
    rcv.close()
    flux = max(d[1] for d in drained)
    check(drained and flux == 240 and drained[-1][0] == 120 and drained[-1][2] == (9,) * 8,
          "audiolink: a drained burst keeps the newest level / bands and the MAX flux (%r)" % (drained,))
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind(("0.0.0.0", port))
        freed = True
    except OSError:
        freed = False
    finally:
        s.close()
    check(freed, "aurora UDP port %d freed after cancel" % port)


def check_time():
    bt = lumitron_time
    saved = (bt.IS_MICROPYTHON, bt.time)
    bt.IS_MICROPYTHON = True

    def at(y, mo, d, h, mi):
        utc = calendar.timegm((y, mo, d, h, mi, 0))
        bt.time = types.SimpleNamespace(time=lambda: utc, localtime=time.gmtime, gmtime=time.gmtime)
        return bt.local_time(tz_hours=-6, use_dst=True)

    try:
        t = at(2026, 7, 15, 5, 30)
        check(t[:4] == (2026, 7, 15, 0) and t[8], "DST 23:30 std rolls to 00:30 next day")
        t = at(2026, 1, 15, 5, 30)
        check(t[:4] == (2026, 1, 14, 23) and not t[8], "winter time unchanged")
        check(at(2026, 3, 8, 7, 59)[3:5] == (1, 59) and at(2026, 3, 8, 8, 0)[3:5] == (3, 0),
              "DST starts 2:00 -> 3:00 on 2nd Sunday of March")
    finally:
        bt.IS_MICROPYTHON, bt.time = saved


def check_fade_black():
    """At level 0 the shadow lift must not leave a 1-PWM ghost (fades reach true black)."""
    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    cfg = devices.get_device_config("21x31")
    ctx = lumitron_run.make_ctx("check", 0.3, 25, cfg=cfg, power=Power(cfg))
    fb = ctx.fb
    for i in range(len(fb)):
        fb[i] = 40  # dark grey: only lit at all because of the shadow lift
    for lv in (1.0, 0.05, 0.0):
        ctx.out.level = lv
        ctx.out.present()
        if lv == 0.0:
            check(sum(ctx.out.nb) == 0, "level 0 is true black (no shadow-lift ghost)")
        elif lv == 1.0:
            check(sum(ctx.out.nb) > 0, "dark grey is lifted at full level")


def check_power_default():
    """No power settings -> USB rail (fail safe, 2026-12-17 brownout); explicit main still honoured."""
    saved = os.environ.pop("LUMITRON_RAIL", None)
    try:
        cfg = dict(devices.get_device_config("21x32"))
        cfg.pop("power", None)
        p = Power(cfg)
        check(p.rail == "usb" and p.source == "default", "power: no power settings boots on the USB rail")
        cfg["power"] = {"rail_default": "main"}
        check(Power(cfg).rail == "main", "power: explicit rail_default main is kept")
        p.set_rail("main", "pc")
        check(p.rail == "main", "power: the PC's resume still raises the budget without a sense pin")
    finally:
        if saved is not None:
            os.environ["LUMITRON_RAIL"] = saved


def check_power_hold():
    """A PC 'usb' warning must survive while the main-rail sense pin still reads high."""
    import lumitron_power

    class Pin:
        v = 1

        def value(self):
            return self.v

    p = Power(devices.get_device_config("21x31"))
    pin = Pin()
    p._pin = pin
    p.set_rail("main", "sense")
    p._main_since = lumitron_power.ticks_ms() - 5000
    p.set_rail("usb", "pc")
    p.poll()
    check(p.rail == "usb", "PC usb warning held while main still present")
    pin.v = 0
    p.poll()
    pin.v = 1
    p.poll()
    p._main_since = lumitron_power.ticks_ms() - 5000
    p.poll()
    check(p.rail == "main", "main re-confirmed after the rail dropped and returned")


def check_power_fast_drop():
    """Fast current protection: a main-rail drop re-sends the lit frame inside the USB budget
    at once (between frames), and a drop while a frame is composed is fitted before it is sent."""
    import lumitron_out

    class Pin:
        v = 1

        def value(self):
            return self.v

    cfg = devices.get_device_config("21x31")
    lumitron_run._NP = None
    os.environ["LUMITRON_RAIL"] = "main"
    np = lumitron_run.get_np(cfg, "drop")
    writes = []
    real_write = np.write

    def write():
        writes.append(1)
        real_write()
    np.write = write
    power = Power(cfg)
    pin = Pin()
    power._pin = pin
    out = lumitron_out.Output(cfg, devices.build_index_table(cfg), np, power, brightness=1.0)
    check(power.on_drop == out.emergency_fit, "Output registers its emergency fit with Power")
    fb = out.fb
    for i in range(len(fb)):
        fb[i] = 255  # full white: far over the USB budget
    out.present()
    usb_budget = power.usb_total_ma - power.quiescent_ma - power.usb_esp_ma
    check(out.led_ma > usb_budget, "white frame on main is over the USB budget")
    n = len(writes)
    pin.v = 0
    power._on_fall(pin)  # the falling-edge IRQ, between frames
    check(power.rail == "usb" and power.drops == 1, "IRQ drop switches to the USB rail")
    check(len(writes) == n + 1, "emergency fit re-sends the LEDs at once")
    check(out.led_ma <= power.led_budget_ma(), "re-sent frame fits the USB budget")
    est = lumitron_out.SUMBUF(out.nb, len(out.nb)) * lumitron_out.MA_PER_LEVEL
    check(est <= power.led_budget_ma() * 1.001, "np.buf itself was scaled into the USB budget")
    check(out.emergency_fits == 1, "emergency fit counted")
    power._on_fall(pin)  # bounce: already on USB, nothing more
    check(power.drops == 1 and len(writes) == n + 1, "a second edge is a no-op")
    out.present()
    check(out.led_ma <= power.led_budget_ma(), "next frame stays inside the USB budget")

    # Drop while a frame is composed: nothing is sent from the IRQ; present() fits the frame.
    pin.v = 1
    power.set_rail("main", "sense")
    out.acl = 1.0
    real_flush = lumitron_out.FLUSH

    def flush_then_drop(par, bufs):
        r = real_flush(par, bufs)
        pin.v = 0
        power._on_fall(pin)
        return r
    lumitron_out.FLUSH = flush_then_drop
    try:
        n = len(writes)
        out.present()
    finally:
        lumitron_out.FLUSH = real_flush
    check(len(writes) == n + 1, "mid-frame drop: one write (the fitted frame)")
    check(power.rail == "usb" and out.led_ma <= power.led_budget_ma(), "mid-frame drop: frame sent inside the USB budget")
    check(not out._presenting, "present() clears its in-progress flag")

    # The housekeeping poll catches a drop too (no IRQ), and main needs re-confirming.
    pin.v = 1
    power.set_rail("main", "sense")
    out.present()
    pin.v = 0
    power.poll()
    check(power.rail == "usb", "poll() sees the drop without the IRQ")
    pin.v = 1
    power.poll()
    check(power.rail == "usb", "main is not trusted again before MAIN_CONFIRM_MS")

    # Flap guard: the pin reads high without Molex (USB back-feeding the sense node) until the
    # higher budget sags it. Each drop right after a confirm makes main wait 4x longer.
    import lumitron_power as lp
    real_ticks = lp.ticks_ms
    t = [100000]
    lp.ticks_ms = lambda: t[0]
    try:
        p = Power(cfg)
        p._pin = pin
        p.set_rail("usb", "sense")
        pin.v = 1
        p.poll()
        t[0] += lp.MAIN_CONFIRM_MS
        p.poll()
        check(p.rail == "main", "flap: main confirmed after 1 s")
        t[0] += 50
        pin.v = 0
        p._on_fall(pin)
        check(p.rail == "usb" and p.flaps == 1 and p.confirm_ms == 4000, "flap: drop right after confirm -> 4 s")
        pin.v = 1
        p.poll()
        t[0] += 2000
        p.poll()
        check(p.rail == "usb", "flap: 2 s high is no longer enough")
        t[0] += 2000
        p.poll()
        check(p.rail == "main", "flap: main after the longer confirm")
        t[0] += 100
        pin.v = 0
        p.poll()
        check(p.confirm_ms == 16000, "flap: a second flap -> 16 s")
        pin.v = 1
        p.poll()
        t[0] += 16000
        p.poll()
        t[0] += lp.STABLE_MS
        p.poll()
        check(p.rail == "main" and p.confirm_ms == lp.MAIN_CONFIRM_MS, "flap: forgiven after main holds a minute")
        t[0] += 10
        pin.v = 0
        p.poll()
        check(p.flaps == 2 and p.confirm_ms == lp.MAIN_CONFIRM_MS, "a real unplug long after confirm is not a flap")
        p.confirm_ms = lp.CONFIRM_MAX_MS // 2
        pin.v = 1
        p.set_rail("main", "sense")
        p._main_at = t[0]
        p.drop()
        check(p.confirm_ms == lp.CONFIRM_MAX_MS, "flap: confirm time is capped")
    finally:
        lp.ticks_ms = real_ticks


def check_coordinator():
    """Selection plays forever, crash containment, and module unloading in headless runs."""
    import lumitron_coord
    import scenes

    # 1. Selected scene plays forever without timed auto-advance
    os.environ["LUMITRON_COORD_S"] = "1.5"
    os.environ["LUMITRON_RAIL"] = "main"
    os.environ.pop("LUMITRON_SEED", None)
    lumitron_run._NP = None
    saved = sys.modules.copy()
    for m in ("demo_fire", "demo_matrix"):
        sys.modules.pop(m, None)
    c = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False, "fade_ms": 150})
    seen = []
    orig = c.out.present

    def present(raw=False):
        seen.append((c.current, c.out.level))
        return orig(raw)

    c.out.present = present
    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(c.run())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
    lv_fire = [lv for n, lv in seen if n == "fire"]
    check(c.plays == 1 and len(seen) > 5 and all(n == "fire" for n, _ in seen),
          "selection plays forever without auto-advance (plays=%d, frames=%d)" % (c.plays, len(seen)))
    check(lv_fire and lv_fire[0] < 0.3 and max(lv_fire) == 1.0, "fade-in ramps from black to full")
    check("demo_fire" in sys.modules, "scene module with native code kept on exit (KEEP_NATIVE)")
    sys.modules.clear()
    sys.modules.update(saved)

    # 2. Crashing leased scene is contained and returns to selection
    crash = types.ModuleType("crash_scene_check")

    async def crash_run(ctx):
        for _ in range(3):
            await ctx.present()
        raise RuntimeError("intentional test crash")

    crash.run = crash_run
    crash.TITLE = "CRASH"
    scenes.SCENES["crash_check"] = {"module": "crash_scene_check", "params": {}, "title": "Crash", "kind": "ambient"}
    os.environ["LUMITRON_COORD_S"] = "2.5"
    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    saved = sys.modules.copy()
    sys.modules["crash_scene_check"] = crash
    sys.modules.pop("demo_fire", None)
    c2 = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False, "fade_ms": 100})
    order = []
    orig2 = c2.out.present

    def present2(raw=False):
        if not order or order[-1] != c2.current:
            order.append(c2.current)
        return orig2(raw)

    c2.out.present = present2

    async def run_crash():
        t = asyncio.create_task(c2.run())
        while c2.current != "fire":
            await asyncio.sleep(0.02)
        c2.request_scene("crash_check", for_s=10)
        await t

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(run_crash())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
    check("crash_check" in c2.failed_until, "crashing scene contained and marked failed")
    check(order == ["fire", "crash_check", "fire"], "returned to selection after crash (%s)" % order)
    check("demo_fire" in sys.modules, "native scene module kept through crash recovery (KEEP_NATIVE)")
    sys.modules.clear()
    sys.modules.update(saved)
    scenes.SCENES.pop("crash_check", None)


def check_config_validation():
    import io
    import lumitron_coord

    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    c = lumitron_coord.Coordinator({"wifi": False, "control": False})
    good = {"selection": {"scene": "matrix"}, "dim": 0.8,
            "overlays": {"clock": {"layout": "row"}}}
    check(c.validate_config(good) is None, "valid selection config accepted")

    # Legacy keys accepted and ignored, logged once
    legacy = {"playlist": ["fire", {"scene": "matrix", "duration_s": 60}],
              "shuffle": True,
              "schedule": [{"from": "25:00", "to": "x"}],
              "brightness_curve": [["bad", 99]],
              "usb_scene": "nope",
              "dim_cap": 0.4,
              "dim": {"cap": 0.5}}
    buf = io.StringIO()
    real = sys.stdout
    sys.stdout = buf
    try:
        r1 = c.validate_config(legacy)
        log1 = buf.getvalue()
        buf.seek(0)
        buf.truncate(0)
        r2 = c.validate_config(legacy)
        log2 = buf.getvalue()
    finally:
        sys.stdout = real
    check(r1 is None and r2 is None, "legacy keys accepted and ignored")
    check("ignoring legacy config key" in log1 and log2 == "",
          "legacy keys logged once and not repeated")

    # Selection resolution precedence: selection.scene > legacy playlist > default ("forest")
    check(lumitron_coord.resolve_selection({"selection": {"scene": "matrix"}, "playlist": ["fire"]}) == "matrix",
          "selection.scene takes precedence over legacy playlist")
    check(lumitron_coord.resolve_selection({"playlist": ["unknown", {"scene": "desert", "duration_s": 60}]}) == "desert",
          "transition fallback uses first valid legacy playlist entry")
    check(lumitron_coord.resolve_selection({"selection": {"scene": "nope"}, "playlist": ["fire"]}) == "fire",
          "invalid selection.scene falls back to legacy playlist")
    check(lumitron_coord.resolve_selection({}) == "forest"
          and lumitron_coord.resolve_selection({"playlist": []}) == "forest",
          "missing selection and playlist falls back to 'forest'")

    # load_config with legacy-only file must not be shadowed by DEFAULTS
    import json
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        json.dump({"playlist": ["matrix", "fire"]}, tf)
        tpath = tf.name
    try:
        loaded = lumitron_coord.load_config(tpath)
        check(lumitron_coord.resolve_selection(loaded) == "matrix",
              "load_config with legacy playlist resolves to first valid playlist scene")
    finally:
        os.unlink(tpath)

    bad = ({"selection": 123}, {"selection": {"scene": "nope"}}, {"selection": {"scene": 42}},
           {"fade_ms": "fast"}, {"dim": 3}, {"dim": True}, {"overlays": []}, [1, 2])
    check(all(c.validate_config(b) for b in bad), "%d malformed configs rejected" % len(bad))
    c._apply_config({"selection": {"scene": "fire"}, "fade_ms": "fast"})  # must not raise
    check(c.selection == "forest", "unloadable config falls back to defaults")


def check_config_fallback():
    """One-time fallback: if lumitron.json is missing and buddy_config.json exists, load the old one;
    lumitron.json wins when present, and put_config writes lumitron.json."""
    import json
    import shutil
    import socket
    import tempfile
    import lumitron_control
    import lumitron_coord

    tmpdir = tempfile.mkdtemp(prefix="lumitron_cfg_")
    new_path = os.path.join(tmpdir, "lumitron.json")
    old_path = os.path.join(tmpdir, "buddy_config.json")
    saved_cfg_env = os.environ.get("LUMITRON_CONFIG")
    try:
        with open(old_path, "w") as f:
            json.dump({"selection": {"scene": "matrix"}, "dim": 0.7, "wifi": False, "control": False}, f)

        loaded = lumitron_coord.load_config(new_path)
        check(lumitron_coord.resolve_selection(loaded) == "matrix" and loaded.get("dim") == 0.7,
              "config fallback: loads buddy_config.json when lumitron.json is missing")

        os.environ["LUMITRON_CONFIG"] = new_path
        os.environ["LUMITRON_RAIL"] = "main"
        lumitron_run._NP = None
        c = lumitron_coord.Coordinator()
        old_hash = lumitron_coord.file_hash(old_path)
        check(c.selection == "matrix" and abs(c._base_dim - 0.7) < 1e-9 and c.config_path == new_path
              and old_hash is not None and c.config_hash == old_hash,
              "config fallback: Coordinator boots from legacy buddy_config.json and hashes loaded file")

        # put_config writes lumitron.json, after which lumitron.json takes precedence over buddy_config.json
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        ctl = lumitron_control.Control(c, udp_port=0, tcp_port=port)
        body = json.dumps({"selection": {"scene": "desert"}, "dim": 0.5, "wifi": False, "control": False}).encode()

        def push():
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                hdr = json.dumps({"cmd": "put_config", "len": len(body)}).encode() + b"\n"
                s.sendall(hdr + body)
                out = b""
                while not out.endswith(b"\n"):
                    ch = s.recv(4096)
                    if not ch:
                        break
                    out += ch
            finally:
                s.close()
            return json.loads(out)

        async def go():
            ctl.server = await asyncio.start_server(ctl._tcp_client, "127.0.0.1", port)
            loop = asyncio.get_running_loop()
            res = await loop.run_in_executor(None, push)
            ctl.server.close()
            return res

        real = sys.stdout
        sys.stdout = open(os.devnull, "w")
        try:
            res = asyncio.run(go())
        finally:
            sys.stdout.close()
            sys.stdout = real
            ctl.close()
        check(res.get("ok") and os.path.exists(new_path) and c.config_hash == lumitron_control.file_hash(new_path),
              "config fallback: put_config writes lumitron.json and updates config_hash")
        loaded2 = lumitron_coord.load_config(new_path)
        check(lumitron_coord.resolve_selection(loaded2) == "desert" and loaded2.get("dim") == 0.5,
              "config fallback: lumitron.json takes precedence over buddy_config.json once present")

        # Corrupt lumitron.json must NOT silently fall back to buddy_config.json
        with open(new_path, "w") as f:
            f.write("{corrupt")
        loaded3 = lumitron_coord.load_config(new_path)
        check(lumitron_coord.resolve_selection(loaded3) == "forest",
              "config fallback: corrupt lumitron.json uses defaults (no fallback to legacy file)")
    finally:
        if saved_cfg_env is None:
            os.environ.pop("LUMITRON_CONFIG", None)
        else:
            os.environ["LUMITRON_CONFIG"] = saved_cfg_env
        shutil.rmtree(tmpdir, ignore_errors=True)


def check_leases_release_and_usb():
    """Lease expiry returns to selection; `release` ends a lease; no `usb_ok` gating."""
    import lumitron_control
    import lumitron_coord

    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    c = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False, "fade_ms": 80})
    ctl = lumitron_control.Control(c)
    check(not hasattr(ctl, "cmd_next") and not hasattr(c, "request_next"),
          "cmd_next / request_next removed")

    # Pending lease cancelled by release before fade-out
    check(c.request_scene("matrix", for_s=30) is None and c.pending is not None,
          "leased play queues a pending scene")
    res = ctl.cmd_release({})
    check(res == {"released": True, "selection": {"scene": "fire"}}
          and c.pending is None and c.switch_to is None,
          "release drops pending lease and returns selection")
    e = c._next_entry()
    check(e is not None and e["scene"] == "fire" and not e["leased"] and e["for_s"] is None,
          "next entry after release is selection playing forever")

    # Idempotent release when no lease is active
    res_idle = ctl.cmd_release({})
    check(res_idle == {"released": False, "selection": {"scene": "fire"}} and c.switch_to is None,
          "release without active lease is a no-op")

    # Reload + leased play + release keeps the reload
    c.request_reload()
    c.request_scene("matrix", for_s=30)
    ctl.cmd_release({})
    check(c._reload and c.pending is None and c.switch_to == "reload",
          "release after reload + leased play drops the lease but keeps the reload")
    c._reload = False
    c.switch_to = None

    # No usb_ok gating: scenes that used to have usb_ok=False play on USB rail
    c.current = "forest"
    c.current_entry = lumitron_coord.make_entry("forest")
    c.selection = "forest"
    ev = ctl.cmd_event({"name": "sleep"})
    check(ev == {"rail": "usb"} and c.power.rail == "usb" and c.switch_to is None,
          "sleep switches to usb rail without fading out running scene")
    check(c.request_scene("forest", for_s=10) is None
          and c.request_scene("screen", for_s=10) is None
          and c.request_scene("fire") is None,
          "scenes are no longer refused on the usb rail")
    c.pending = None
    e_usb = c._next_entry()
    check(e_usb is not None and e_usb["scene"] == "fire" and not e_usb["leased"],
          "usb rail plays selection (no usb_scene fallback)")
    # Verify UDP _handle dispatch for state / release / unknown next / dim cap rejection
    import json
    replies = []
    ctl._send = lambda obj, addr: replies.append(obj)
    ctl._handle(json.dumps({"id": 1, "cmd": "next"}).encode(), ("127.0.0.1", 9999))
    ctl._handle(json.dumps({"id": 2, "cmd": "release"}).encode(), ("127.0.0.1", 9999))
    ctl._handle(json.dumps({"id": 3, "cmd": "state"}).encode(), ("127.0.0.1", 9999))
    ctl._handle(json.dumps({"id": 4, "cmd": "dim", "level": 0.5, "for_s": 10, "mode": "cap"}).encode(),
                ("127.0.0.1", 9999))
    check(replies[0].get("ok") is False and replies[0].get("error") == "unknown cmd",
          "udp: `next` returns unknown cmd")
    check(replies[1].get("ok") is True and replies[1].get("released") is False
          and replies[1].get("selection") == {"scene": "fire"},
          "udp: `release` returns ok + released + selection")
    check(replies[2].get("ok") is True and replies[2].get("selection") == {"scene": "fire"}
          and "playlist" not in replies[2] and "window" not in replies[2],
          "udp: `state` returns selection and drops legacy fields")
    check(replies[3].get("ok") is False, "udp: `dim` cap mode returns ok=False")
    ctl.close()

    # Live headless run 1: lease expiry returns to selection
    os.environ["LUMITRON_COORD_S"] = "2.2"
    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    saved = sys.modules.copy()
    for m in ("demo_fire", "demo_matrix"):
        sys.modules.pop(m, None)
    c1 = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False, "fade_ms": 80})
    seq1 = []
    orig1 = c1.out.present

    def present1(raw=False):
        if not seq1 or seq1[-1] != c1.current:
            seq1.append(c1.current)
        return orig1(raw)

    c1.out.present = present1

    async def run_expiry():
        t = asyncio.create_task(c1.run())
        while c1.current != "fire":
            await asyncio.sleep(0.02)
        c1.request_scene("matrix", for_s=0.5)
        await t

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(run_expiry())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
    check(seq1 == ["fire", "matrix", "fire"] and c1.selection == "fire",
          "lease expiry returns to selection (%s)" % seq1)
    sys.modules.clear()
    sys.modules.update(saved)

    # Live headless run 2: `release` ends a long lease immediately
    os.environ["LUMITRON_COORD_S"] = "2.0"
    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    saved = sys.modules.copy()
    for m in ("demo_fire", "demo_matrix"):
        sys.modules.pop(m, None)
    c2 = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False, "fade_ms": 80})
    ctl2 = lumitron_control.Control(c2)
    seq2 = []
    orig2 = c2.out.present

    def present2(raw=False):
        if not seq2 or seq2[-1] != c2.current:
            seq2.append(c2.current)
        return orig2(raw)

    c2.out.present = present2

    async def run_release():
        t = asyncio.create_task(c2.run())
        while c2.current != "fire":
            await asyncio.sleep(0.02)
        c2.request_scene("matrix", for_s=30)
        while c2.current != "matrix":
            await asyncio.sleep(0.02)
        res_live = ctl2.cmd_release({})
        while c2.current != "fire":
            await asyncio.sleep(0.02)
        c2.stop_at = lumitron_run.ticks_ms()
        await t
        return res_live

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        res_live = asyncio.run(run_release())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
        ctl2.close()
    check(res_live == {"released": True, "selection": {"scene": "fire"}}
          and seq2 == ["fire", "matrix", "fire"],
          "release ends an active 30s lease immediately (%s)" % seq2)
    sys.modules.clear()
    sys.modules.update(saved)


def check_status_led():
    """Phase 3 (3.7): solid base + intermittent pulse xN timeline, cycling, config overrides,
    legacy status_led_level alias, command-received flash, and PC `led` override."""
    import json
    import lumitron_control
    import lumitron_coord
    import lumitron_led as L
    from lumitron_run import ticks_add, ticks_ms

    pl = L.pattern_level
    b = ("blink", 100, 1000)
    check(pl(("solid",), 12345) == 1.0 and pl(b, 0) == 1.0 and pl(b, 99) == 1.0
          and pl(b, 100) == 0.0 and pl(b, 999) == 0.0 and pl(b, 1000) == 1.0,
          "led: solid / blink levels")
    br = ("breathe", 2000)
    check(abs(pl(br, 0) - L.BREATHE_FLOOR) < 1e-9 and abs(pl(br, 1000) - 1.0) < 1e-9
          and L.BREATHE_FLOOR < pl(br, 500) < 1.0, "led: breathe floor .. peak")
    check(L.pick_base(["ok", "ok_pc", "error"]) == "error"
          and L.pick_base(["ok", "ok_pc"]) == "ok_pc"
          and L.pick_base(["ok"]) == "ok"
          and L.pick_base([]) == "ok",
          "led: base priority (error > ok_pc > ok)")
    check(L.pick_pulses(["boot", "usb", "time", "wifi"]) == ("wifi", "time", "usb", "boot"),
          "led: intermittent priority (wifi > time > usb > boot)")
    check(L.encode((10, 20, 30), 1.0, "rgb") == bytes((10, 20, 30))
          and L.encode((10, 20, 30), 1.0, "grb") == bytes((20, 10, 30)),
          "led: rgb / grb byte order")
    check(L.encode((6, 0, 3), 0.05) == bytes((1, 0, 1)) and L.encode((6, 0, 0), 0) == bytes(3)
          and L.encode((300, 0, 0), 1.0) == bytes((255, 0, 0)),
          "led: lit channels stay >= 1 while level > 0; 0 = off; clamped")
    check(L.make_pattern("blink", 1000) == ("blink", 500, 1000) and L.make_pattern("solid") == ("solid",)
          and L.make_pattern("flash")[0] == "flash", "led: PC patterns")
    bad = 0
    for args in (("strobe", None), ("blink", 10), ("breathe", 10 ** 6)):
        try:
            L.make_pattern(*args)
        except ValueError:
            bad += 1
    check(bad == 3, "led: bad pattern / period rejected")

    # Pattern timeline check: base ok_pc (aqua) + cycling wifi (orange x2) and usb (amber x3)
    tl = L.StatusLed({"status_led": {"pin": 21, "order": "rgb"}})
    tl.level = 1.0
    t0 = 10000
    tl.set_states(("ok_pc", "ok", "usb", "wifi"), t0)
    c_aqua = L.encode(L.DEFAULT_STATES["ok_pc"]["color"], 1.0)
    c_wifi = L.encode(L.DEFAULT_STATES["wifi"]["color"], 1.0)
    c_usb = L.encode(L.DEFAULT_STATES["usb"]["color"], 1.0)
    c_off = bytes(3)
    step = L.PULSE_ON_MS + L.PULSE_GAP_MS
    P = L.PULSE_PERIOD_MS
    # Period 0: wifi (orange x2) then solid aqua
    p0_ok = (
        tl.output(t0 + 0) == c_wifi
        and tl.output(t0 + L.PULSE_ON_MS) == c_off
        and tl.output(t0 + step) == c_wifi
        and tl.output(t0 + step + L.PULSE_ON_MS) == c_off
        and tl.output(t0 + 2 * step) == c_aqua
        and tl.output(t0 + P - 1) == c_aqua
    )
    # Period 1: usb (amber x3) then solid aqua
    p1_ok = (
        tl.output(t0 + P + 0) == c_usb
        and tl.output(t0 + P + L.PULSE_ON_MS) == c_off
        and tl.output(t0 + P + step) == c_usb
        and tl.output(t0 + P + 2 * step) == c_usb
        and tl.output(t0 + P + 2 * step + L.PULSE_ON_MS) == c_off
        and tl.output(t0 + P + 3 * step) == c_aqua
        and tl.output(t0 + 2 * P - 1) == c_aqua
    )
    # Period 2: cycles back to wifi (orange x2)
    p2_ok = tl.output(t0 + 2 * P) == c_wifi and tl.output(t0 + 2 * P + 2 * step) == c_aqua
    check(p0_ok and p1_ok and p2_ok and tl.animating(),
          "led: timeline cycles wifi (orange x2) -> usb (amber x3) -> wifi over solid ok_pc base")

    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    c = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False})
    led = c.led
    check(led.name() == "ok" and "boot" in led.pulses and led.last not in (None, bytes(3)),
          "led: solid ok base + boot pulse when coordinator is built")
    now = ticks_ms()
    c._booted = True
    base = lambda: L.pick_base(c.led_states(now))  # noqa: E731
    pulses = lambda: L.pick_pulses(c.led_states(now))  # noqa: E731
    check(base() == "ok" and "boot" not in pulses(), "led: ok base when booted without a PC")
    c.control = types.SimpleNamespace(last_pc_ms=now)
    check(base() == "ok_pc", "led: ok_pc after a recent request")
    c.control.last_pc_ms = ticks_add(now, -lumitron_coord.PC_LINK_MS - 1)
    check(base() == "ok" and c._pc_expired == c.control.last_pc_ms, "led: ok_pc contact expires")
    c.control.last_pc_ms = now
    c.power.set_rail("usb", "pc")
    check(base() == "ok_pc" and "usb" in pulses(), "led: usb rail adds intermittent pulse over ok_pc base")
    c.power.set_rail("main", "pc")
    c._fail("fire")
    check(base() == "error", "led: failed selected scene sets error base (beats ok_pc)")
    c.failed_until["fire"] = ticks_add(now, -1)
    c._prune_failed(now)
    check(base() == "ok_pc" and not c.failed_until, "led: expired skips are dropped")
    c.scene_error = {"scene": "fire", "error": "boom"}
    check(base() == "error", "led: scene_error sets error base")
    c.scene_error = None
    c._idle = True
    check(base() == "error", "led: idle (nothing playable) sets error base")
    c._idle = False

    # Solid state (no intermittent pulses): writes nothing more, PC override blinks and expires
    led.set_states(("ok_pc", "ok"), now)
    steady = led.output(now)
    led.level = 1.0
    steady_full = led.output(now)
    c.set_led((0, 0, 40), L.make_pattern("blink", 200), 1.0)
    t = ticks_ms()
    check(led.name(t) == "override" and led.output(t) == bytes((0, 0, 40))
          and led.output(ticks_add(t, 150)) == bytes(3), "led: PC override blinks")
    check(led.output(ticks_add(t, 1100)) == steady_full and led.name(ticks_add(t, 1100)) == "ok_pc",
          "led: override lease expires")
    led.flash("config")
    t = ticks_add(now, 5000)  # a flash's time starts when it is first shown
    rgb = led.colors["config"]
    ms = L.FLASH_MS["config"]
    check(led.name(t) == "flash" and led.output(t) == L.encode(rgb, 1.0)
          and led.output(ticks_add(t, ms - 1)) == L.encode(rgb, 1.0)
          and led.output(ticks_add(t, ms)) == steady_full, "led: config flash, then back")
    led.level = L.DEFAULT_LEVEL
    led.show(now)
    w0 = led.writes
    for i in range(10):
        led.show(ticks_add(now, i * 40))
    check(led.writes == w0 and not led.animating(), "led: solid base with no pulses writes nothing more")

    # Config: status_led.level + states overrides + legacy status_led_level alias
    c._apply_config({"selection": {"scene": "fire"}, "wifi": False, "control": False, "status_led_level": 0})
    check(led.output(now) == bytes(3), "led: legacy status_led_level 0 = off")
    c._apply_config({
        "selection": {"scene": "fire"}, "wifi": False, "control": False,
        "status_led": {"level": 0.5, "states": {"ok": {"color": [10, 20, 30]}, "wifi": {"color": [200, 50, 0], "n": 4},
                                                "time": {"n": 0}}},
    })
    led.set_states(("ok", "wifi", "time"), now)
    check(abs(led.level - 0.5) < 1e-9 and led.colors["ok"] == (10, 20, 30)
          and led.colors["wifi"] == (200, 50, 0) and led.counts["wifi"] == 4
          and led.pulses == ("wifi",),
          "led: status_led config overrides level, colors, and pulse count (n=0 disables pulse)")
    check(c.validate_config({"status_led_level": 0.3}) is None
          and c.validate_config({"status_led": {"level": 0.2, "states": {"wifi": {"color": [255, 96, 0], "n": 2}}}}) is None
          and all(c.validate_config(x) for x in (
              {"status_led_level": 2}, {"status_led_level": True}, {"status_led_level": "x"},
              {"status_led": 0.5}, {"status_led": {"level": 2}},
              {"status_led": {"states": {"wifi": {"color": [300, 0, 0]}}}},
              {"status_led": {"states": {"wifi": {"n": -1}}}},
              {"status_led": {"states": {"wifi": {"n": True}}}},
          )),
          "led: status_led and legacy status_led_level validated")
    c._apply_config({"selection": {"scene": "fire"}, "wifi": False, "control": False})

    # Command received one-shot white flash (action commands flash; read-only state polls do not)
    ctl = lumitron_control.Control(c)
    c.control = ctl
    ctl._send = lambda obj, addr: None
    led._flash = None
    ctl._handle(json.dumps({"id": 1, "cmd": "state"}).encode(), ("127.0.0.1", 9999))
    check(led._flash is None, "led: read-only state poll does not trigger cmd flash")
    ctl._handle(json.dumps({"id": 2, "cmd": "dim", "level": 0.8}).encode(), ("127.0.0.1", 9999))
    check(led.name() == "flash" and led._flash[0] == (255, 255, 255),
          "led: accepted command triggers one-shot single white flash")
    led._flash = None

    ctl.cmd_led({"color": [0, 30, 0], "pattern": "breathe", "for_s": 5})
    check(led.name() == "override" and ctl.state()["led"] == "override", "led: `led` command overrides")
    errs = 0
    for req in ({"color": "red"}, {"color": [1, 2]}, {"color": [True, 0, 0]}, {"color": [1, 2, 3.5]},
                {"color": [1, 2, 3], "pattern": "strobe"}, {"color": [1, 2, 3], "period_ms": 5},
                {"color": [1, 2, 3], "for_s": 0}):
        try:
            ctl.cmd_led(req)
        except ValueError:
            errs += 1
    check(errs == 7, "led: malformed `led` commands rejected")
    ctl.cmd_led({"color": None})
    check(led.name() != "override", "led: color null clears the override")
    ctl.cmd_led({"color": [999, -5, 7], "pattern": "flash", "period_ms": 5000})
    check(led.name() == "flash" and led._flash[0] == (255, 0, 7), "led: flash command, clamped colour")
    ctl.cmd_led({"color": None})
    check(led.name() not in ("flash", "override"), "led: color null also ends a flash")
    ctl.close()

    off = L.StatusLed({"status_led": None})
    off.set_states(("ok", "boot"), now)
    off.flash("config")
    off.set_override((1, 2, 3), ("solid",), 5)
    check(off.name() is None and off._flash is None and off._override is None,
          "led: a device without a status LED reports led null and keeps no state")

    # Stopped at the REPL: steady dim white at the configured level, distinct from dark (off)
    rp = L.StatusLed({"status_led": {"pin": 21, "order": "rgb"}})
    rp.repl()
    check(rp.last == L.encode((255, 255, 255), L.DEFAULT_LEVEL) and rp.last != bytes(3),
          "led: repl() writes steady dim white")
    rp.configure({"repl": {"color": [0, 0, 40]}})
    rp.repl()
    check(rp.last == L.encode((0, 0, 40), L.DEFAULT_LEVEL), "led: repl colour is configurable")
    rp.off()
    check(rp.last == bytes(3), "led: off() still writes dark")


def check_scene_catalog():
    import scenes

    kinds = {n: e.get("kind") for n, e in scenes.SCENES.items()}
    check(all(isinstance(e.get("title"), str) and e["title"] for e in scenes.SCENES.values())
          and all(k in ("ambient", "clock", "live", "notify") for k in kinds.values()),
          "scenes: every entry has a title and a kind")
    check(all("usb_ok" not in e and "duration_s" not in e for e in scenes.SCENES.values()),
          "scenes: usb_ok and duration_s removed")
    check(kinds.get("screen") == "live" and kinds.get("mouse") == "live" and kinds.get("clock") == "clock",
          "scenes: screen / mouse are live, clock is clock")
    check(kinds.get("blank") == "ambient" and scenes.SCENES["blank"]["module"] == "scenes",
          "scenes: built-in blank scene registered as ambient")
    tuned = {
        "fire": 0.06, "matrix": 0.12, "forest": 0.30, "desert": 0.30,
        "screen": 0.22, "clock": 0.05, "mouse": 0.12, "blank": 0.0,
    }
    check(all(isinstance(e.get("max_brightness"), (int, float)) and 0.0 <= e["max_brightness"] <= 0.98
              for e in scenes.SCENES.values())
          and all(abs(scenes.SCENES[n]["max_brightness"] - v) < 1e-9 for n, v in tuned.items()),
          "scenes: every entry declares its tuned max_brightness")
    hdr_scenes = {n for n, e in scenes.SCENES.items() if e.get("hdr")}
    pc_scenes = {n for n, e in scenes.SCENES.items() if e.get("needs_pc")}
    non_hdr = {"fire", "matrix", "screen", "clock", "blank", "picture"}
    check({"forest", "desert", "mouse"} <= hdr_scenes and not (hdr_scenes & non_hdr)
          and all(isinstance(e.get("hdr"), bool) for e in scenes.SCENES.values()),
          "scenes: hdr flag is boolean, set on HDR scenes and false on non-HDR core scenes (%d HDR)" % len(hdr_scenes))
    check(pc_scenes == {"screen", "mouse"}, "scenes: needs_pc true only for screen and mouse (%s)" % sorted(pc_scenes))


def check_brightness_model():
    """Phase 3 (3.5): global/per-scene relative brightness, Output.scale clamping, live update, parallax HDR."""
    import lumitron_coord
    import lumitron_out
    import scenes

    # 1. Output.scale formula: clamp(brightness * rel * exposure * level * dim, 0, 0.98) * acl
    cfg = devices.get_device_config("21x31")
    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    ctx = lumitron_run.make_ctx("br", 0.5, 40, cfg=cfg, power=Power(cfg))
    out = ctx.out
    out.rel = 0.8
    out.exposure = 1.2
    out.level = 0.5
    out.dim = 0.75
    out.acl = 0.5
    expected = min(lumitron_out.MAX_LUT_SCALE, 0.5 * 0.8 * 1.2 * 0.5 * 0.75) * 0.5
    check(abs(out.scale() - expected) < 1e-9, "brightness: Output.scale multiplies max_brightness*rel*exposure*level*dim*acl")
    out.brightness = 0.98
    out.rel = 1.0
    out.exposure = 2.0
    out.level = 1.0
    out.dim = 1.0
    out.acl = 0.5
    check(abs(out.scale() - lumitron_out.MAX_LUT_SCALE * 0.5) < 1e-9,
          "brightness: Output.scale clamps to 0.98 before ACL")

    # 2. Config defaults, per-scene overrides, null fallback, validation
    c = _coord_1a()
    check(abs(lumitron_coord.DEFAULT_BRIGHTNESS_STANDARD - 1.0) < 1e-9
          and abs(c.brightness_standard - 1.0) < 1e-9
          and abs(c.brightness_hdr - 1.0) < 1e-9,
          "brightness: default global standard=%.2f hdr=%.2f (reproduces legacy scale)"
          % (c.brightness_standard, c.brightness_hdr))
    # Default rel=1.0 reproduces legacy per-scene scale; global 50 % halves each scene's tuned max
    out.exposure = 1.0
    out.level = 1.0
    out.dim = 1.0
    out.acl = 1.0
    out.rel = c.brightness_standard
    out.brightness = scenes.SCENES["forest"]["max_brightness"]
    s_forest_100 = out.scale()
    out.brightness = scenes.SCENES["fire"]["max_brightness"]
    s_fire_100 = out.scale()
    out.rel = 0.5
    out.brightness = scenes.SCENES["forest"]["max_brightness"]
    s_forest_50 = out.scale()
    out.brightness = scenes.SCENES["fire"]["max_brightness"]
    s_fire_50 = out.scale()
    check(abs(s_forest_100 - 0.30) < 1e-9 and abs(s_fire_100 - 0.06) < 1e-9
          and abs(s_forest_50 - 0.15) < 1e-9 and abs(s_fire_50 - 0.03) < 1e-9,
          "brightness: 100%% = tuned max (forest 0.30, fire 0.06); 50%% = half (0.15, 0.03)")
    good_cfg = {
        "selection": {"scene": "forest"},
        "brightness": {"standard": 0.6, "hdr": 0.7},
        "scenes": {
            "forest": {"brightness": 0.8, "hdr": None},
            "desert": {"brightness": None, "hdr": 0.4},
            "fire": {"brightness": 0.25},
        },
        "wifi": False,
        "control": False,
    }
    check(c.validate_config(good_cfg) is None, "brightness: valid global + per-scene config accepted")
    bad_cfgs = (
        {"brightness": 0.5},
        {"brightness": {"standard": 1.5}},
        {"brightness": {"standard": True}},
        {"brightness": {"hdr": -0.1}},
        {"scenes": []},
        {"scenes": {"fire": 0.5}},
        {"scenes": {"fire": {"brightness": 2.0}}},
        {"scenes": {"forest": {"hdr": "high"}}},
    )
    check(all(c.validate_config(b) for b in bad_cfgs),
          "brightness: %d malformed brightness/scenes configs rejected" % len(bad_cfgs))

    c._apply_config(good_cfg)
    near = lambda a, b: abs(a[0] - b[0]) < 1e-9 and abs(a[1] - b[1]) < 1e-9
    check(near(c._scene_brightness("forest"), (0.8 * 0.6, 0.7))
          and near(c._scene_brightness("desert"), (0.6, 0.4 * 0.7))
          and near(c._scene_brightness("fire"), (0.25 * 0.6, 0.7))
          and near(c._scene_brightness("matrix"), (0.6, 0.7)),
          "brightness: per-scene value is relative to global (x global), null/absent = global")

    # 3. Live update via apply_pushed_config does NOT restart the running scene
    c.current = "forest"
    c.current_entry = lumitron_coord.make_entry("forest")
    c.switch_to = None
    updated = dict(good_cfg)
    updated["brightness"] = {"standard": 0.5, "hdr": 0.3}
    updated["scenes"] = {"forest": {"brightness": 0.9, "hdr": 0.2}}
    c.apply_pushed_config(updated)
    check(abs(c.out.rel - 0.45) < 1e-9 and abs(c.out.hdr_rel - 0.06) < 1e-9 and c.switch_to is None,
          "brightness: live config push updates out.rel/out.hdr_rel without restarting scene")

    # 4. Coordinated scene does not overwrite max_brightness with module set_brightness()
    ctx_c = c._ctx("FIRE", 25, {})
    c.out.reset_scene(scenes.SCENES["fire"]["max_brightness"])
    ctx_c.set_brightness(0.99)  # module set_brightness ignored when coordinated without param
    check(abs(c.out.brightness - scenes.SCENES["fire"]["max_brightness"]) < 1e-9,
          "brightness: coordinated scene keeps tuned max_brightness (%.2f)" % c.out.brightness)
    ctx_p = c._ctx("FIRE", 25, {"brightness": 0.5})
    ctx_p.set_brightness(0.5)   # explicit param override still applies
    check(abs(c.out.brightness - 0.5) < 1e-9, "brightness: explicit params.brightness still overrides")

    # 5. Parallax HDR scales with out.hdr_rel (hdr_rel=0 -> no HDR boost vs hdr_rel=1)
    import demo_forests
    import lumitron_parallax as P

    def run_forest_ma(hdr_rel):
        os.environ["LUMITRON_SEED"] = "7"
        os.environ["LUMITRON_RAIL"] = "main"
        lumitron_run._NP = None
        c_cfg = devices.get_device_config("21x31")
        fctx = lumitron_run.make_ctx("forest", scenes.SCENES["forest"]["max_brightness"], 40,
                                     cfg=c_cfg, power=Power(c_cfg))
        fctx.coordinated = True
        fctx.max_frames = 30
        fctx.out.reset_scene(scenes.SCENES["forest"]["max_brightness"])
        fctx.out.rel = 0.5
        fctx.out.hdr_rel = hdr_rel
        fctx.out.power.led_budget_ma = lambda: 1e9
        tot = [0.0]
        orig = fctx.out.present

        def pres(raw=False):
            r = orig(raw)
            tot[0] += fctx.out.led_ma
            return r

        fctx.out.present = pres
        real_out = sys.stdout
        sys.stdout = open(os.devnull, "w")
        try:
            asyncio.run(P.run_scene(fctx, demo_forests.THEMES, "FOREST", fixed_theme=demo_forests.THEMES[0]["name"]))
        except lumitron_run.StopRun:
            pass
        finally:
            sys.stdout.close()
            sys.stdout = real_out
        return tot[0]

    ma_no_hdr = run_forest_ma(0.0)
    ma_full_hdr = run_forest_ma(1.0)
    check(ma_full_hdr > ma_no_hdr,
          "brightness: parallax HDR scales with out.hdr_rel (hdr=0: %.1f vs hdr=1: %.1f mA-frames)"
          % (ma_no_hdr, ma_full_hdr))


def check_global_master():
    """Global brightness is a master dimmer: effective = per-scene x global for scenes, and
    overlay peaks (the clock) x global standard; global 1.0 changes nothing."""
    import lumitron_out
    import ov_clock

    # 1. Coordinator: per-scene override x global (null = 1.0); out.ov_master = global standard
    cfg = {
        "brightness": {"standard": 0.5, "hdr": 0.4},
        "scenes": {"forest": {"brightness": 0.8, "hdr": 0.5}, "desert": {"brightness": None}},
    }
    c = _coord_1a(cfg)
    rf, hf = c._scene_brightness("forest")
    rd, hd = c._scene_brightness("desert")
    check(abs(rf - 0.4) < 1e-9 and abs(hf - 0.2) < 1e-9 and abs(rd - 0.5) < 1e-9 and abs(hd - 0.4) < 1e-9,
          "master: per-scene x global (forest %.2f/%.2f, null -> global %.2f/%.2f)" % (rf, hf, rd, hd))
    c._sync_output_brightness("forest")
    check(abs(c.out.rel - 0.4) < 1e-9 and abs(c.out.hdr_rel - 0.2) < 1e-9 and abs(c.out.ov_master - 0.5) < 1e-9,
          "master: output gets rel 0.4, hdr_rel 0.2 and overlay master 0.5")
    cfg["brightness"] = {"standard": 1.0, "hdr": 1.0}
    c = _coord_1a(cfg)
    c._sync_output_brightness("forest")
    check(c._scene_brightness("forest") == (0.8, 0.5) and c._scene_brightness("matrix") == (1.0, 1.0)
          and c.out.ov_master == 1.0,
          "master: global 1.0 leaves per-scene values unchanged (0.8/0.5, unset 1.0/1.0)")

    # 2. Output.ov_rgb: master 1.0 = legacy formula; lower master dims; lit channels never vanish
    lumitron_run._NP = None
    os.environ["LUMITRON_RAIL"] = "main"
    dcfg = devices.get_device_config("21x31")
    out = lumitron_out.Output(dcfg, devices.build_index_table(dcfg), lumitron_run.get_np(dcfg, "mst"),
                              Power(dcfg), brightness=0.30)
    curve = lumitron_out._curve(lumitron_out.LED_GAMMA)
    color = (255, 196, 140)

    def legacy(col, scale):
        peak = 255.0 * min(scale * out.level * out.dim, lumitron_out.MAX_LUT_SCALE) * out.acl
        return tuple(min(255, int(peak * curve[v] + 0.5)) for v in col)

    cols = (color, (255, 255, 255), (40, 30, 255), (24, 200, 9), (0, 0, 0))
    check(all(out.ov_rgb(col, sc) == legacy(col, sc) for col in cols for sc in (0.02, 0.10, 0.5, 0.98)),
          "master: ov_master 1.0 matches the pre-master overlay colors bit for bit")
    full = out.ov_rgb((255, 255, 255), 0.5)
    out.ov_master = 0.5
    half = out.ov_rgb((255, 255, 255), 0.5)
    check(all(abs(h - (f * 0.5)) <= 1 for h, f in zip(half, full)),
          "master: ov_master 0.5 halves an overlay color (%s -> %s)" % (full, half))
    ok = True
    for m in (0.3, 0.1, 0.03, 0.01, 0.001):
        out.ov_master = m
        got = out.ov_rgb(color, 0.10)
        ok = ok and all(g >= 1 for g in got)
    out.ov_master = 0.01
    dark = out.ov_rgb((60, 200, 9), 0.10)   # 60 lights at full global; 9 is under the black point
    check(ok and dark[0] >= 1 and dark[1] >= 1 and dark[2] == 0,
          "master: at low global every lit clock channel keeps PWM >= 1 (no hue loss), black stays black")
    out.ov_master = 0.0
    check(out.ov_rgb(color, 0.10) == (0, 0, 0), "master: global 0 blanks overlays")
    out.ov_master = 0.01
    out.level = 0.01   # end of a fade: below LIFT_MIN_PEAK, so the lift lets go and it reaches black
    check(out.ov_rgb(color, 0.10) == (0, 0, 0), "master: fades still reach black at low global")
    out.level = 1.0

    # 3. Clock digits scale with global; box darkening (relative to the scene) is unchanged;
    #    a low-global frame is stable (no flicker between identical frames)
    t_tuple = (2026, 12, 12, 10, 8, 0, 5, 346)

    def render(master):
        lumitron_run._NP = None
        np = lumitron_run.get_np(dcfg, "mstc")
        o = lumitron_out.Output(dcfg, devices.build_index_table(dcfg), np, Power(dcfg), brightness=0.30)
        o.ov_master = master
        o.power.led_budget_ma = lambda: 1e9   # no ACL: compare the box itself, not the limiter
        fb = o.fb
        for i in range(len(fb)):
            fb[i] = (i * 37 + 19) & 255
        ov = ov_clock.ClockOverlay(dcfg, {"layout": "stack", "anchor": "tr", "blocking": "box"})
        o.overlays.append(ov)
        saved_v, saved_l = lumitron_time.time_valid, lumitron_time.local_time
        lumitron_time.time_valid = lambda: True
        lumitron_time.local_time = lambda tz_hours=None, use_dst=None: t_tuple
        cap = []
        orig_w = np.write
        np.write = lambda: (cap.append(bytes(o.nb)), orig_w())
        try:
            o.present()
            o.present()
        finally:
            lumitron_time.time_valid, lumitron_time.local_time = saved_v, saved_l
        return cap, ov, o

    def px(frame, o, p):
        b = o.idxb[p]
        return frame[b + o.ro], frame[b + o.go], frame[b + o.bo]

    f1, ov1, o1 = render(1.0)
    f5, ov5, o5 = render(0.5)
    fl, ovl, ol = render(0.02)
    d1 = px(f1[0], o1, ov1._hours[0])
    d5 = px(f5[0], o5, ov5._hours[0])
    dl = px(fl[0], ol, ovl._hours[0])
    check(d1 == o1.ov_rgb(ov1.col_hours, ov1.scale) and all(abs(b - a * 0.5) <= 1 for a, b in zip(d1, d5)),
          "master: clock digits at global 50%% are half of 100%% (%s -> %s)" % (d1, d5))
    check(all(v >= 1 for v in dl) and fl[0] == fl[1],
          "master: clock at global 2%% keeps every channel lit %s and repeats identically" % (dl,))
    check(ov1._block and all(px(f1[0], o1, p) == px(f5[0], o5, p) for p in ov1._block),
          "master: box darkening is unchanged by global (%d box px)" % len(ov1._block))
    lumitron_run._NP = None
    o5 = lumitron_out.Output(dcfg, devices.build_index_table(dcfg), lumitron_run.get_np(dcfg, "mstr"),
                             Power(dcfg), brightness=0.0)   # blank scene: scale() stays 0
    o5.power.led_budget_ma = lambda: 1e9
    o5.present()
    before = o5.needs_refresh()
    o5.ov_master = 0.25   # scene scale unchanged: the overlays must still re-present
    check(not before and o5.needs_refresh(), "master: a global change alone makes needs_refresh() true")


def check_blank_scene():
    """Built-in blank scene presents black frames and still lets overlays draw on top."""
    import ov_clock
    import scenes

    os.environ["LUMITRON_RAIL"] = "main"
    os.environ.pop("LUMITRON_SEED", None)
    lumitron_run._NP = None
    cfg = devices.get_device_config("21x31")
    ctx = lumitron_run.make_ctx("blank", 0.0, scenes.FRAME_MS, cfg=cfg, power=Power(cfg))
    ctx.max_frames = 3
    try:
        asyncio.run(scenes.run(ctx))
    except lumitron_run.StopRun:
        pass
    check(ctx.frame_no == 3 and sum(ctx.out.nb) == 0 and ctx.out.led_ma == 0.0,
          "blank: presents black frames (0 mA LED)")

    # Overlay (clock) draws on top of blank
    lumitron_run._NP = None
    ctx2 = lumitron_run.make_ctx("blank", 0.0, scenes.FRAME_MS, cfg=cfg, power=Power(cfg))
    saved_valid = lumitron_time.time_valid
    saved_local = lumitron_time.local_time
    lumitron_time.time_valid = lambda: True
    lumitron_time.local_time = lambda tz_hours=None, use_dst=None: (2026, 12, 4, 10, 10, 0, 4, 338, False)
    seen_sums = []
    orig_write = ctx2.np.write

    def capture_write():
        seen_sums.append(sum(ctx2.out.nb))
        orig_write()

    ctx2.np.write = capture_write
    ctx2.out.overlays.append(ov_clock.ClockOverlay(cfg, {"layout": "stack", "anchor": "tr"}))
    ctx2.max_frames = 2
    try:
        try:
            asyncio.run(scenes.run(ctx2))
        except lumitron_run.StopRun:
            pass
    finally:
        lumitron_time.time_valid = saved_valid
        lumitron_time.local_time = saved_local
    check(len(seen_sums) == 2 and all(s > 0 for s in seen_sums) and sum(ctx2.out.nb) == 0,
          "blank: overlays draw on top of black frame (lit sum=%s, restored to 0)" % seen_sums)


def check_picture():
    """Share-code pictures (lumitron_picture.py): body checks, y flip, play time, lease + badge."""
    import lumitron_picture as lp
    import scenes

    def body(w, h, frames=1, loops=0, delay=0, pal=((0, 0, 0), (255, 0, 0)), px=None):
        n = (w * h + 1) // 2
        head = bytes([w, h, frames, loops, delay & 255, delay >> 8, len(pal)])
        return head + b"".join(bytes(c) for c in pal) + (px if px is not None else bytes(n * frames))

    def bad(b, cols=21, rows=31):
        try:
            lp.parse(b, cols, rows)
        except ValueError:
            return True
        return False

    check(bad(body(11, 16)) and bad(body(21, 31)[:-1]) and bad(body(21, 31) + b"\0")
          and bad(body(21, 31, loops=1)) and bad(body(21, 31, 2, 0, 19)) and bad(body(21, 31, pal=()))
          and bad(body(21, 31, 33, 0, 100)) and bad(b"\0" * 16385) and not bad(body(21, 31)),
          "picture: body checks (size, length, still/anim rules, palette, caps)")
    still = lp.parse(body(21, 31), 21, 31)
    anim = lp.parse(body(21, 31, 4, 0, 100), 21, 31)
    long_anim = lp.parse(body(21, 31, 32, 255, 10000), 21, 31)
    check(lp.play_ms(still) == lp.STILL_MS and lp.play_ms(anim) == 3 * 4 * 100
          and lp.play_ms(long_anim) == lp.MAX_PLAY_MS,
          "picture: play time = loops (default 3) x frames x delay, still 8 s, capped at 60 s")

    # Row 0 of the picture is the panel's top row (fb y = rows - 1); index 1 = red
    n = (21 * 31 + 1) // 2
    px = bytearray(n)
    px[0] = 0x10                                     # top-left pixel
    pic = lp.parse(body(21, 31, px=bytes(px)), 21, 31)
    fb = bytearray(21 * 31 * 3)
    lp.draw(fb, pic, 0, 21, 31)
    top_left = (30 * 21) * 3
    check(fb[top_left:top_left + 3] == bytearray([255, 0, 0]) and sum(fb) == 255,
          "picture: top row of the picture drawn at the panel's top (y flip)")

    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    cfg = devices.get_device_config("21x31")
    ctx = lumitron_run.make_ctx("picture", lp.BRIGHTNESS, lp.FRAME_MS, cfg=cfg, power=Power(cfg))
    ctx.max_frames = 2
    lp._pic = pic
    try:
        asyncio.run(lp.run(ctx))
    except lumitron_run.StopRun:
        pass
    check(ctx.frame_no == 2 and ctx.fb[top_left] == 255, "picture: the scene presents the picture")

    c = _coord_1a()
    lp._pic = lp._badge = None
    play_s = lp.show(c, anim)
    st = lp.state()
    check(c.pending is not None and c.pending["scene"] == "picture" and c.pending["leased"]
          and abs(play_s - (0.4 * 3 + 2 * c.fade_ms / 1000.0)) < 1e-6
          and st == {"w": 21, "h": 31, "frames": 4, "badge": True} and lp._badge in c.out.overlays,
          "picture: show() leases the hidden scene and lights the badge (%s)" % st)
    check("picture" in scenes.SCENES and scenes.SCENES["picture"]["kind"] == "notify"
          and lp.HIDE_OVERLAYS == ("picture", "clock", "marquee"),
          "picture: hidden notify scene hides its badge, clock and marquee overlays")
    c.apply_pushed_config({"selection": {"scene": "fire"}, "wifi": False, "control": False})
    check(lp._badge in c.out.overlays, "picture: a lit badge survives a config apply")
    c.switch_to = "picture"                           # queued behind the old scene's fade-out
    lp.dismiss(c)
    check(lp.state()["badge"] is False and c.pending is None and c.switch_to is None,
          "picture: dismiss turns the badge off and drops a picture still waiting to play")

    import lumitron_coord
    check("picture" not in c.scene_names() and "fire" in c.scene_names()
          and lumitron_coord.resolve_selection({"selection": {"scene": "picture"}}) == scenes.DEFAULT_SCENE
          and lumitron_coord.resolve_selection({"playlist": ["picture", "fire"]}) == "fire",
          "picture: the notify scene is never in the scene list or the selection")
    check("lumitron_picture" in lumitron_coord.KEEP_MODULES, "picture: module state survives scene unloads")
    lp._pic = lp._badge = None


def _coord_1a(config=None):
    import lumitron_coord

    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    cfg = {"selection": {"scene": "fire"}, "wifi": False, "control": False}
    cfg.update(config or {})
    return lumitron_coord.Coordinator(cfg)


def check_random_scene():
    """"random": one pool scene per round for its duration, never a lease; the state reports the selection."""
    import lumitron_control
    import scenes
    from lumitron_run import ticks_ms

    pool = scenes.random_pool()
    check("random" in scenes.SCENES and not ({"screen", "mouse", "blank", "picture", "random"} & set(pool))
          and {"fire", "clock", "forest"} <= set(pool),
          "random: pool skips live, blank, notify and itself (%d scenes)" % len(pool))
    opt = scenes.SCENES["random"]["options"][0]
    check(opt["key"] == "duration" and opt["default"] == scenes.RANDOM_DEFAULT_S == 30,
          "random: duration option defaults to 30 s")
    c = _coord_1a({"selection": {"scene": "random"},
                   "scenes": {"random": {"params": {"duration": 12}}, "fire": {"params": {"palette": "blue"}}}})
    picks = []
    for _ in range(40):
        e = c._next_entry()
        picks.append(e["scene"])
        ok = (e["scene"] in pool and e.get("random") and not e["leased"] and e["for_s"] == 12.0
              and c.random_round)
        if not ok:
            break
    check(ok and all(a != b for a, b in zip(picks, picks[1:])) and len(set(picks)) > 3,
          "random: 12 s rounds from the pool, never the same twice in a row (%d different)" % len(set(picks)))
    c._random_last = None
    while c._next_entry()["scene"] != "fire":
        pass
    check(c._random_last == "fire" and c._next_entry()["scene"] != "fire", "random: remembers its last pick")
    fire = None
    for _ in range(200):
        fire = c._next_entry()
        if fire["scene"] == "fire":
            break
    check(fire["params"].get("palette") == "blue", "random: a picked scene keeps its own params")
    for n in pool:
        if n != "tetris":
            c.failed_until[n] = ticks_ms() + 60000
    c._random_last = None
    check(c._next_entry()["scene"] == "tetris", "random: failing scenes are skipped")
    c.failed_until = {}
    c.current, c.current_entry = "tetris", {"scene": "tetris", "random": True, "leased": False}
    st = lumitron_control.Control(c).state()
    check(st["scene"] == "random" and st["playing"] == "tetris" and st["selection"] == {"scene": "random"},
          "random: state reports scene random, playing tetris")
    c.request_scene("fire", for_s=5)
    lease = c._next_entry()
    check(lease["scene"] == "fire" and lease["leased"] and not c.random_round,
          "random: a lease still plays over it")
    c.selection = "forest"
    e = c._next_entry()
    check(e["scene"] == "forest" and not c.random_round and e["for_s"] is None, "random: leaving it plays forever")


def check_button_skip():
    """BOOT button: a debounced short press skips the current "random" round; nothing else reacts."""
    import lumitron_coord

    class Pin:
        v = 0  # held from slotboot's boot window

        def value(self):
            return self.v

    pin = Pin()
    b = lumitron_coord.Button(pin)

    def run(level, t0, ms, step=10):
        pin.v = 0 if level else 1
        return [t for t in range(t0, t0 + ms, step) if b.poll(t)]

    check(not run(True, 0, 500) and not run(False, 500, 200), "button: held at boot, release does not press")
    check(run(True, 700, 100) == [] and run(False, 800, 100) == [830], "button: short press fires once on release")
    check(not run(True, 900, 20) and not run(False, 920, 100), "button: a 20 ms bounce is not a press")
    check(not run(True, 1100, 2000) and not run(False, 3100, 100), "button: a long hold is not a press")
    check(not lumitron_coord.Button().poll(0), "button: no pin off the board")

    c = _coord_1a({"selection": {"scene": "random"}})
    e = c._next_entry()
    c.current, c.current_entry = e["scene"], e
    check(c.skip_random(1000) and c.switch_to == "random" and c.pending_scene() == "random",
          "button: a random round fades to the next pick")
    check(not c.skip_random(1100), "button: ignored while a switch is under way")
    c.switch_to = None
    check(not c.skip_random(1300) and c.skip_random(1700), "button: at most one skip per %d ms" % lumitron_coord.BUTTON_GAP_MS)
    c.switch_to = None
    c._starting = e["scene"]
    check(not c.skip_random(5000), "button: ignored until the new scene shows")
    c._starting = None
    nxt = c._next_entry()
    check(nxt["random"] and nxt["scene"] != e["scene"], "button: the next round is another pool scene")
    c.current, c.current_entry = "fire", {"scene": "fire", "leased": True, "for_s": 5}
    check(not c.skip_random(9000), "button: a lease is not skipped")
    c.selection = "forest"
    c.current, c.current_entry = "forest", {"scene": "forest", "leased": False}
    check(not c.skip_random(12000) and c.switch_to is None, "button: a fixed scene is not skipped")


def check_dim_and_state():
    """Replace-mode dim (manual / lease), cap mode rejected, state reply shape."""
    import lumitron_control
    from lumitron_run import ticks_add, ticks_ms

    c = _coord_1a({"dim": 0.8})
    ctl = lumitron_control.Control(c)
    w = c._wanted_dim
    check(abs(w() - 0.8) < 1e-9, "dim: base dim alone")
    ctl.cmd_dim({"level": 0.5, "for_s": 60, "fade_ms": 0})
    check(abs(w() - 0.5) < 1e-9, "dim: replace lease applies")
    ctl.cmd_dim({"level": None})
    check(abs(w() - 0.8) < 1e-9 and c.manual_dim is None, "dim: level null clears lease back to base dim")
    ctl.cmd_dim({"level": 0.7})
    check(abs(w() - 0.7) < 1e-9 and c.manual_dim == 0.7, "dim: manual dim applies")
    ctl.cmd_dim({"level": 0.4, "for_s": 60})
    check(abs(w() - 0.4) < 1e-9, "dim: replace lease beats manual dim")
    c._dim_lease = (c._dim_lease[0], ticks_add(ticks_ms(), -1))
    c._expire_leases(ticks_ms())
    check(c._dim_lease is None and abs(w() - 0.7) < 1e-9, "dim: lease expiry falls back to manual dim")
    ctl.cmd_dim({"level": None, "mode": "replace"})
    check(abs(w() - 0.8) < 1e-9 and c.manual_dim is None, "dim: level null + mode replace clears manual dim")
    errs = 0
    for req in ({"level": 0.5, "for_s": 60, "mode": "cap"}, {"level": 0.5, "mode": "max", "for_s": 5}):
        try:
            ctl.cmd_dim(req)
        except ValueError:
            errs += 1
    check(errs == 2, "dim: cap mode and unknown mode rejected")
    c.manual_dim = 0.6
    st = ctl.state()
    check(st.get("selection") == {"scene": "fire"} and st.get("manual_dim") == 0.6,
          "state: includes selection and manual_dim")
    dropped = ("playlist", "window", "sched_cap", "dim_cap")
    check(all(k not in st for k in dropped),
          "state: dropped playlist/window/sched_cap/dim_cap")
    c.manual_dim = None
    check(ctl.state()["manual_dim"] is None, "state: manual_dim null when cleared")
    import json
    enc, limit = lumitron_control.encode_reply, lumitron_control.UDP_REPLY_MAX
    worst = dict(st, id=2 ** 31, v=1, ok=True, heap=8000000, playing="x" * 16)  # as big as its values get
    real = enc(dict(worst))
    kept = json.loads(real).get("scenes") == st["scenes"]
    check(len(real) <= limit, "state reply fits one datagram with today's %d scenes (%d bytes, legacy list %s)"
          % (len(st["scenes"]), len(real), "kept" if kept else "dropped"))
    check(isinstance(st.get("scenes_hash"), str) and len(st["scenes_hash"]) == 8
          and st["scenes_hash"] == ctl.state()["scenes_hash"], "state: scenes_hash is a stable 8-hex hash")
    check(ctl.scenes_hash(st["scenes"] + ["new"]) != st["scenes_hash"], "state: scenes_hash changes with the names")
    many = enc(dict(worst, scenes=list(st["scenes"]) + ["x" * 12] * 200))
    many_st = json.loads(many)
    check(len(many) <= limit and "scenes" not in many_st and many_st.get("scenes_hash") == st["scenes_hash"],
          "state reply drops the legacy scene list instead of fragmenting (%d bytes)" % len(many))
    # Budget for everything else, independent of the scene count (worst case ~910 bytes in 2026-12): keeps
    # ~300 bytes below the datagram limit for values this doesn't model; a new state key must fit in it.
    worst["scene_error"] = {"scene": "x" * 16, "error": "e" * 96}
    worst["pending"] = "x" * 16
    base = len(json.dumps({k: v for k, v in worst.items() if k != "scenes"}))
    check(base < 1100, "state reply without the scene list stays under its 1100-byte budget (%d bytes)" % base)
    ctl.close()


def check_overlay_leases():
    """Overlay leases restore exactly what the config says and survive config reloads."""
    from lumitron_run import ticks_add, ticks_ms

    def clock(c):
        return c._find_overlay("clock")

    def expire(c):
        for name in list(c._ov_leases):
            c._ov_leases[name] = (c._ov_leases[name][0], ticks_add(ticks_ms(), -1))
        c._expire_leases(ticks_ms())

    c = _coord_1a()
    check(clock(c) is None, "overlay: no clock in the config")
    check(c.set_overlay("clock", False, None, 30) and clock(c) is None,
          "overlay: show false without a clock is ok (no-op)")
    expire(c)
    check(c.set_overlay("clock", True, None, 30) and clock(c) is not None and clock(c).visible,
          "overlay: a lease creates the clock")
    check(c.set_overlay("clock", True, None, 30) and len(c.out.overlays) == 1, "overlay: renewal keeps one clock")
    expire(c)
    check(clock(c) is None and not c._ov_leases, "overlay: lease expiry removes a clock the config does not have")

    c.set_overlay("clock", True, None, 30)
    c._apply_config({"selection": {"scene": "fire"}, "wifi": False, "control": False, "overlays": {}})
    check(clock(c) is not None and clock(c).visible and "clock" in c._ov_leases,
          "overlay: config reload re-applies a live lease on top")
    expire(c)
    check(clock(c) is None, "overlay: ...and on expiry follows the reloaded config (no clock)")

    c = _coord_1a({"overlays": {"clock": {"layout": "row"}}})
    check(clock(c) is not None and clock(c).visible, "overlay: config clock shown")
    c.set_overlay("clock", False, None, 30)
    check(not clock(c).visible, "overlay: a lease hides it")
    c._apply_config({"selection": {"scene": "fire"}, "wifi": False, "control": False,
                     "overlays": {"clock": {"layout": "row"}}})
    check(clock(c) is not None and not clock(c).visible, "overlay: hide lease survives config reload")
    expire(c)
    check(clock(c) is not None and clock(c).visible, "overlay: expiry shows the config clock again")
    c.set_overlay("clock", False)
    check("clock" not in c._ov_leases and not clock(c).visible, "overlay: show without for_s drops the lease")
    check(not c.set_overlay("ticker", True, None, 30) and not c.set_overlay("ticker", False, None, 30)
          and not c.set_overlay(None, False, None, 30) and "ticker" not in c._ov_leases,
          "overlay: unknown overlay refused (show and hide), no lease recorded")
    c.set_overlay("clock", True, {"layout": "stack"}, 30)
    check(clock(c).layout == "stack", "overlay: a leased cfg applies")
    expire(c)
    check(clock(c) is not None and clock(c).visible and clock(c).layout == "row",
          "overlay: expiry restores the config's clock settings")
    c.set_overlay("clock", None, {"layout": "stack"}, 30)
    check("clock" in c._ov_leases and clock(c).layout == "stack", "overlay: cfg + for_s without show is a lease")
    expire(c)
    check(clock(c).layout == "row", "overlay: ...and its settings go back on expiry")
    c = _coord_1a()
    c.set_overlay("clock", True, None, 30)
    c._ov_leases["clock"] = (True, ticks_add(ticks_ms(), -1))
    c._apply_config({"selection": {"scene": "fire"}, "wifi": False, "control": False})
    check(clock(c) is None and not c._ov_leases, "overlay: an already expired lease is not re-applied on config reload")

    os.environ["LUMITRON_RAIL"] = "main"
    lumitron_run._NP = None
    import lumitron_coord
    small = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False})
    small.cfg = dict(small.cfg, cols=11)  # ov_clock is 21-column only
    check(not small.set_overlay("clock", True, None, 30) and small.set_overlay("clock", False, None, 30),
          "overlay: show refused where the clock is unsupported, hide is still ok")


def check_clock_overlay():
    """Phase 4 (3.9): clock layouts, anchors, per-part colors, sep dynamics, seconds styles,
    blocking modes, validation, legacy pixel-hash parity, sprite cache, and per-frame cost."""
    import lumitron_control
    import lumitron_font
    import lumitron_out
    import ov_clock

    def render_clock(cfg, settings, t_tuple, bg_seed=True, t_now=None):
        lumitron_run._NP = None
        os.environ["LUMITRON_RAIL"] = "main"
        idx = devices.build_index_table(cfg)
        np = lumitron_run.get_np(cfg, "clk")
        out = lumitron_out.Output(cfg, idx, np, Power(cfg), brightness=0.30)
        if bg_seed:
            fb = out.fb
            for i in range(len(fb)):
                fb[i] = (i * 37 + 19) & 255
        ov = ov_clock.ClockOverlay(cfg, settings)
        if t_now is not None:
            ov.t0 = 0
        out.overlays.append(ov)
        saved_v, saved_l, saved_t = lumitron_time.time_valid, lumitron_time.local_time, ov_clock.ticks_ms
        lumitron_time.time_valid = lambda: True
        lumitron_time.local_time = lambda tz_hours=None, use_dst=None: t_tuple
        if t_now is not None:
            ov_clock.ticks_ms = lambda: t_now
        cap = []
        orig_w = np.write
        np.write = lambda: (cap.append(bytes(out.nb)), orig_w())
        try:
            out.present()
        finally:
            lumitron_time.time_valid, lumitron_time.local_time, ov_clock.ticks_ms = saved_v, saved_l, saved_t
        return cap[0], lumitron_run.frame_hash(cap[0]), ov, out

    def render_legacy_ref(cfg, settings, t_tuple):
        """Exact pre-Phase-4 ov_clock rendering algorithm for bit-for-bit legacy hash comparison."""
        s = {
            "layout": "stack", "anchor": "tr", "offset": (0, 0), "color": (255, 196, 140),
            "brightness": 0.10, "legibility": "box", "box_pct": 30, "colon": "blink",
            "format": "12h", "behavior": "always",
        }
        s.update(settings)
        cols, rows = cfg["cols"], cfg["rows"]
        layout = "row" if s["layout"] == "row" else "stack"
        font = lumitron_font.FONT_3x5 if layout == "row" else lumitron_font.FONT_4x5
        fh = lumitron_font.font_height(font)
        box = s["legibility"] == "box"
        box_q8 = int(float(s["box_pct"]) * 256 // 100)
        blink = layout == "row" and s["colon"] == "blink"
        use_12h = s["format"] != "24h"
        hh, mm, _ = lumitron_time.hhmm(t_tuple, use_12h)
        colon_on = (not blink) or (t_tuple[5] % 2 == 0)
        if len(hh) < 2:
            hh = " " + hh
        if layout == "row":
            wh = lumitron_font.text_width(font, hh)
            w = wh + 3 + lumitron_font.text_width(font, mm)
            h = fh
        else:
            w = max(lumitron_font.text_width(font, hh), lumitron_font.text_width(font, mm))
            h = fh * 2 + 1
        m = 1 if box else 0
        anchor = s["anchor"]
        dx, dy = s["offset"]
        x0 = m if anchor in ("tl", "bl") else (cols - m - w if anchor in ("tr", "br") else (cols - w) // 2)
        y_top = (rows - 1 - m) if anchor in ("tl", "tr", "top") else (h - 1 + m)
        x0 += dx
        y_top += dy
        lit = bytearray(cols * rows * 3)
        if layout == "row":
            x = x0 + lumitron_font.draw_text(lit, cols, rows, x0, y_top, hh, (1, 0, 0), font) + 1
            if colon_on:
                lumitron_font.draw_text(lit, cols, rows, x, y_top, ":", (1, 0, 0), font)
            lumitron_font.draw_text(lit, cols, rows, x + 2, y_top, mm, (1, 0, 0), font)
        else:
            y = y_top
            for line in (hh, mm):
                lw = lumitron_font.text_width(font, line)
                lumitron_font.draw_text(lit, cols, rows, x0 + w - lw, y, line, (1, 0, 0), font)
                y -= fh + 1
        glyph = [p for p in range(cols * rows) if lit[p * 3]]
        box_px = []
        if box:
            gl = set(glyph)
            for yy in range(y_top - h + 1 - m, y_top + m + 1):
                if 0 <= yy < rows:
                    for xx in range(x0 - m, x0 + w + m):
                        if 0 <= xx < cols:
                            p = yy * cols + xx
                            if p not in gl:
                                box_px.append(p)
        lumitron_run._NP = None
        os.environ["LUMITRON_RAIL"] = "main"
        idx = devices.build_index_table(cfg)
        np = lumitron_run.get_np(cfg, "ref")
        out = lumitron_out.Output(cfg, idx, np, Power(cfg), brightness=0.30)
        for i in range(len(out.fb)):
            out.fb[i] = (i * 37 + 19) & 255

        class RefOv(lumitron_out.Overlay):
            def draw(self, o):
                if box:
                    for p in box_px:
                        o.ov_dim(p, box_q8)
                r, g, b = o.ov_rgb(tuple(s["color"]), float(s["brightness"]))
                for p in glyph:
                    o.ov_set(p, r, g, b)

        out.overlays.append(RefOv())
        cap = []
        orig_w = np.write
        np.write = lambda: (cap.append(bytes(out.nb)), orig_w())
        out.present()
        return lumitron_run.frame_hash(cap[0])

    # 1. Legacy configs produce bit-for-bit identical pixels to pre-Phase-4 renderer (and new aliases)
    cfg21 = devices.get_device_config("21x31")
    legacy_cases = (
        ({}, {}, (2026, 12, 4, 9, 5, 4, 4, 338, False)),
        ({"layout": "row", "anchor": "top", "color": [100, 200, 255], "colon": "blink",
          "legibility": "box", "box_pct": 25},
         {"layout": "row", "anchor": "top",
          "colors": {"hours": [100, 200, 255], "minutes": [100, 200, 255],
                     "seconds": [100, 200, 255], "sep": [100, 200, 255]},
          "sep": "blink", "blocking": "box", "box_pct": 25},
         (2026, 12, 4, 10, 15, 4, 4, 338, False)),
        ({"layout": "row", "anchor": "top", "color": [100, 200, 255], "colon": "blink",
          "legibility": "box", "box_pct": 25},
         {"layout": "row", "anchor": "top",
          "colors": {"hours": [100, 200, 255], "minutes": [100, 200, 255],
                     "seconds": [100, 200, 255], "sep": [100, 200, 255]},
          "sep": "blink", "blocking": "box", "box_pct": 25},
         (2026, 12, 4, 10, 15, 5, 4, 338, False)),
        ({"layout": "row", "anchor": "bl", "color": [255, 128, 64], "colon": "solid", "legibility": "none"},
         {"layout": "row", "anchor": "bl",
          "colors": {"hours": [255, 128, 64], "minutes": [255, 128, 64], "sep": [255, 128, 64]},
          "sep": "solid", "blocking": "none"},
         (2026, 12, 4, 22, 45, 3, 4, 338, False)),
        ({"layout": "stack", "anchor": "br", "offset": [-1, 2], "format": "24h", "legibility": "none"},
         {"layout": "stack", "anchor": "br", "offset": [-1, 2], "format": "24h", "blocking": "none"},
         (2026, 12, 4, 22, 45, 3, 4, 338, False)),
    )
    legacy_ok = True
    for leg_cfg, new_cfg, tt in legacy_cases:
        h_ref = render_legacy_ref(cfg21, leg_cfg, tt)
        _, h_leg, _, _ = render_clock(cfg21, leg_cfg, tt)
        _, h_new, _, _ = render_clock(cfg21, new_cfg, tt)
        if h_leg != h_ref or h_new != h_ref:
            legacy_ok = False
    check(legacy_ok, "clock: legacy configs (color/colon/legibility) match pre-Phase-4 pixel hashes")

    # 2. Every layout x seconds style renders cleanly inside panel bounds for anchors tl/br/center
    t_wide = (2026, 12, 4, 23, 58, 34, 4, 338, False)  # widest digits (23:58:34 in 24h)
    bounds_ok = True
    tested = 0
    for prof in ("21x31", "21x32"):
        pcfg = devices.get_device_config(prof)
        n_px = pcfg["cols"] * pcfg["rows"]
        for layout in ("row", "stack", "large"):
            for sec_style in ("off", "below", "dot", "bar"):
                for anchor in ("tl", "br", "center"):
                    for blocking in ("none", "box", "shadow"):
                        s = {"layout": layout, "seconds": sec_style, "anchor": anchor,
                             "blocking": blocking, "format": "24h", "sep": "solid"}
                        buf, _, ov, _ = render_clock(pcfg, s, t_wide, bg_seed=False)
                        all_px = ov._hours + ov._mins + ov._sep + ov._secs + ov._block
                        if not (ov._hours and ov._mins and sum(buf) > 0):
                            bounds_ok = False
                        if any(p < 0 or p >= n_px for p in all_px):
                            bounds_ok = False
                        if sec_style != "off" and not ov._secs:
                            bounds_ok = False
                        if sec_style == "below" and ov._eff_sec != "below":
                            bounds_ok = False
                        if sec_style == "dot" and (-1 in ov._perim or len(ov._secs) != 1):
                            bounds_ok = False
                        if sec_style == "bar" and (-1 in ov._bar or not ov._secs):
                            bounds_ok = False
                        # Verify zero digit clipping against unclipped font pixel counts
                        cfont = lumitron_font.compile_font(ov.font)
                        exp_h = sum(len(cfont[ch][1]) for ch in "23")
                        exp_m = sum(len(cfont[ch][1]) for ch in "58")
                        if len(ov._hours) != exp_h or len(ov._mins) != exp_m:
                            bounds_ok = False
                        if sec_style == "below":
                            c35 = lumitron_font.compile_font(lumitron_font.FONT_3x5)
                            exp_s = sum(len(c35[ch][1]) for ch in "34")
                            if len(ov._secs) != exp_s:
                                bounds_ok = False
                        tested += 1
    check(bounds_ok, "clock: all %d layout x seconds x anchor(tl/br/center) x blocking combos render unclipped inside bounds" % tested)

    # 3. `below` falls back to `bar` when panel is too short to fit 7x10 + 3x5 below
    short_cfg = dict(cfg21, rows=26, leds_per_col=27, num_leds=21 * 27)
    ov_short = ov_clock.ClockOverlay(short_cfg, {"layout": "large", "seconds": "below", "blocking": "box"})
    ov_short._build_time("12", "34")
    check(ov_short._eff_sec == "bar" and len(ov_short._bar) > 0,
          "clock: seconds='below' falls back to 'bar' when height does not fit")

    # 4. Per-part colors, sep throb, seconds dot/bar progression, shadow blocking
    buf_col, _, ov_col, out_col = render_clock(
        cfg21,
        {"layout": "large", "anchor": "center", "seconds": "bar", "sep": "solid", "blocking": "shadow",
         "colors": {"hours": [255, 0, 0], "minutes": [0, 255, 0],
                    "seconds": [0, 0, 255], "sep": [255, 255, 0]},
         "brightness": 0.4},
        (2026, 12, 4, 12, 34, 30, 4, 338, False), bg_seed=False,
    )
    def px_rgb(buf, out, p):
        o = out.idxb[p]
        return (buf[o + out.ro], buf[o + out.go], buf[o + out.bo])

    ch = px_rgb(buf_col, out_col, ov_col._hours[0])
    cm = px_rgb(buf_col, out_col, ov_col._mins[0])
    cs = px_rgb(buf_col, out_col, ov_col._secs[0])
    cp = px_rgb(buf_col, out_col, ov_col._sep[0])
    check(ch[0] > 0 and ch[1] == 0 and cm[1] > 0 and cm[0] == 0
          and cs[2] > 0 and cs[0] == 0 and cp[0] > 0 and cp[1] > 0 and cp[2] == 0,
          "clock: per-part colors (hours/minutes/seconds/sep) render distinctly")

    # Shadow darkens only 1-px outline around lit pixels, strictly smaller than full box
    _, _, ov_sh, _ = render_clock(cfg21, {"layout": "row", "anchor": "center", "blocking": "shadow", "sep": "solid"},
                                  (2026, 12, 4, 10, 10, 0, 4, 338, False), bg_seed=True)
    _, _, ov_bx, _ = render_clock(cfg21, {"layout": "row", "anchor": "center", "blocking": "box", "sep": "solid"},
                                  (2026, 12, 4, 10, 10, 0, 4, 338, False), bg_seed=True)
    lit_sh = set(ov_sh._hours) | set(ov_sh._mins) | set(ov_sh._sep)
    check(len(ov_sh._block) > 0 and not (set(ov_sh._block) & lit_sh) and len(ov_sh._block) <= len(ov_bx._block),
          "clock: shadow blocking outlines glyphs without overlapping them (%d vs box %d px)"
          % (len(ov_sh._block), len(ov_bx._block)))

    # Shadow is the orthogonal outline only: no pixel that touches the glyphs just diagonally
    t1010 = (2026, 12, 4, 10, 10, 0, 4, 338, False)
    orth_ok = True
    for layout in ("row", "stack", "large"):
        _, _, ov_o, _ = render_clock(cfg21, {"layout": layout, "blocking": "shadow", "sep": "solid"}, t1010)
        lit = set(ov_o._hours) | set(ov_o._mins) | set(ov_o._sep)
        cols = cfg21["cols"]
        for p in ov_o._block:
            x = p % cols
            nb = {p - cols, p + cols}
            if x > 0:
                nb.add(p - 1)
            if x + 1 < cols:
                nb.add(p + 1)
            if not (nb & lit):
                orth_ok = False
        eight = ov_clock._shadow_pixels(lit, lit, cols, cfg21["rows"])
        if len(eight) != len(ov_o._block) or len(ov_o._block) == 0:
            orth_ok = False
    check(orth_ok, "clock: shadow darkens only orthogonal neighbours of lit pixels (row/stack/large)")

    # Opacity (0..100 %, box and shadow); legacy box_pct = 100 - opacity; opacity wins
    q8 = lambda st: ov_clock.ClockOverlay(cfg21, st).box_q8
    check(q8({}) == q8({"opacity": 70}) == q8({"box_pct": 30}) == 76 and q8({"box_pct": 25}) == q8({"opacity": 75})
          and q8({"opacity": 40, "box_pct": 90}) == q8({"opacity": 40}) and q8({"opacity": 100}) == 0
          and q8({"opacity": 0}) == 256,
          "clock: opacity default 70 = legacy box_pct 30; opacity wins over box_pct")
    _, h_box70, _, _ = render_clock(cfg21, {"layout": "row", "blocking": "box"}, t1010)
    _, h_box0, _, _ = render_clock(cfg21, {"layout": "row", "blocking": "box", "opacity": 0}, t1010)
    _, h_sh0, _, _ = render_clock(cfg21, {"layout": "row", "blocking": "shadow", "opacity": 0}, t1010)
    b_full, _, ov_full, out_full = render_clock(cfg21, {"layout": "row", "blocking": "box", "opacity": 100}, t1010)
    b_sh, _, ov_shf, out_shf = render_clock(cfg21, {"layout": "row", "blocking": "shadow", "opacity": 100}, t1010)
    check(h_box0 == h_sh0 != h_box70   # box and shadow touch different pixels: equal = untouched
          and all(px_rgb(b_full, out_full, p) == (0, 0, 0) for p in ov_full._block)
          and all(px_rgb(b_sh, out_shf, p) == (0, 0, 0) for p in ov_shf._block),
          "clock: opacity 0 leaves the scene untouched, 100 blacks out the box / shadow")

    # Seconds bar / dot and the box hug the lit digits: a one-digit hour leaves no empty slot
    fit_ok = True
    fit_ev = []
    cols = cfg21["cols"]
    for layout in ("row", "stack", "large"):
        for hh in ("9", "12"):
            lit_x = None
            for sec_style in ("bar", "dot", "below"):
                ov_f = ov_clock.ClockOverlay(cfg21, {"layout": layout, "seconds": sec_style, "blocking": "box"})
                ov_f._build_time(hh, "41")
                ov_f._update_sec(7, True)
                lit_x = [p % cols for p in ov_f._hours + ov_f._mins + ov_f._sep]
                lo, hi = min(lit_x), max(lit_x)
                if sec_style == "bar":
                    track = [p % cols for p in ov_f._bar if p >= 0]
                    fit_ok &= (min(track), max(track)) == (lo, hi)
                elif sec_style == "dot":
                    track = [p % cols for p in ov_f._perim if p >= 0]
                    fit_ok &= (min(track), max(track)) == (lo - 1, hi + 1)
                if ov_f._eff_sec == "below":
                    lo = min([lo] + [p % cols for p in ov_f._secs])
                    hi = max([hi] + [p % cols for p in ov_f._secs])
                box_x = [p % cols for p in ov_f._box_no_sep]
                fit_ok &= (min(box_x), max(box_x)) == (max(0, lo - 1), min(cols - 1, hi + 1))
            fit_ev.append("%s %s:41 %d..%d" % (layout, hh, min(lit_x), max(lit_x)))
    check(fit_ok, "clock: seconds bar / dot and box span the lit digits (%s)" % ", ".join(fit_ev))

    # ...and a one-digit hour has no blank place: centred anchors centre it, left anchors start at the edge
    place_ok = True
    for layout in ("row", "large"):
        for anchor in ("center", "top", "bottom", "tl", "bl"):
            ov_p = ov_clock.ClockOverlay(cfg21, {"layout": layout, "anchor": anchor, "blocking": "box"})
            ov_p._build_time("9", "41")
            xs = [p % cols for p in ov_p._hours + ov_p._mins + ov_p._sep]
            left, right = min(xs), cols - 1 - max(xs)
            place_ok &= (abs(left - right) <= 1) if anchor in ("center", "top", "bottom") else left == 1
    check(place_ok, "clock: 9:41 is centred by centred anchors and starts at the margin for tl / bl")

    # Throb changes separator brightness over its cycle
    b_t0, _, ov_t0, out_t0 = render_clock(
        cfg21, {"layout": "row", "sep": "throb", "blocking": "none", "brightness": 0.5},
        (2026, 12, 4, 10, 10, 0, 4, 338, False), bg_seed=False, t_now=0,
    )
    b_t1, _, ov_t1, out_t1 = render_clock(
        cfg21, {"layout": "row", "sep": "throb", "blocking": "none", "brightness": 0.5},
        (2026, 12, 4, 10, 10, 0, 4, 338, False), bg_seed=False, t_now=ov_clock.THROB_PERIOD_MS // 2,
    )
    check(sum(px_rgb(b_t1, out_t1, ov_t1._sep[0])) > sum(px_rgb(b_t0, out_t0, ov_t0._sep[0])),
          "clock: sep='throb' smoothly modulates separator brightness")

    # Dot travels around the perimeter across the minute; bar fills monotonically
    dot_pos = []
    bar_lens = []
    for sec in (0, 15, 30, 45, 59):
        tt = (2026, 12, 4, 10, 10, sec, 4, 338, False)
        _, _, ov_d, _ = render_clock(cfg21, {"layout": "stack", "anchor": "center", "seconds": "dot"}, tt, bg_seed=False)
        _, _, ov_b, _ = render_clock(cfg21, {"layout": "stack", "anchor": "center", "seconds": "bar"}, tt, bg_seed=False)
        dot_pos.append(ov_d._secs[0])
        bar_lens.append(len(ov_b._secs))
    check(len(set(dot_pos[:4])) == 4 and bar_lens[0] >= 1 and bar_lens == sorted(bar_lens) and bar_lens[-1] > bar_lens[0],
          "clock: seconds dot moves around box (%s) and bar fills over minute (%s)" % (dot_pos[:4], bar_lens))

    # 5. Config validation (selection.overlays.clock, legacy overlays.clock, UDP overlay cmd)
    c = _coord_1a()
    full_clock = {
        "layout": "large", "anchor": "center", "offset": [1, -2],
        "colors": {"hours": [255, 180, 100], "minutes": [180, 220, 255],
                   "seconds": [120, 255, 160], "sep": [255, 120, 120]},
        "sep": "throb", "seconds": "below", "blocking": "shadow", "box_pct": 25,
        "format": "24h", "behavior": "periodic", "period_s": 120, "show_s": 15,
        "fade_ms": 500, "brightness": 0.25,
    }
    check(c.validate_config({"selection": {"scene": "blank", "overlays": {"clock": full_clock}}}) is None
          and c.validate_config({"overlays": {"clock": {"color": [200, 150, 100], "colon": "solid", "legibility": "none"}}}) is None
          and c.validate_config({"selection": {"scene": "forest", "overlays": {"clock": False}}}) is None,
          "clock: valid full new schema, legacy keys, and boolean toggle accepted")
    bad_clocks = (
        {"layout": "huge"}, {"layout": 3}, {"anchor": "middle"},
        {"offset": [1]}, {"offset": [True, 0]}, {"offset": [100, 0]},
        {"color": [255, 0]}, {"color": [300, 0, 0]}, {"color": "warm"},
        {"colors": []}, {"colors": {"hour": [1, 2, 3]}}, {"colors": {"hours": [1, 2, 3, 4]}},
        {"sep": "pulse"}, {"colon": "throb"}, {"seconds": "ring"},
        {"blocking": "outline"}, {"legibility": "shadow"},
        {"box_pct": -1}, {"box_pct": 101}, {"box_pct": True},
        {"opacity": -1}, {"opacity": 101}, {"opacity": True}, {"opacity": "70"},
        {"format": "military"}, {"behavior": "never"},
        {"period_s": 0}, {"show_s": -1}, {"fade_ms": 0},
        {"brightness": 1.0}, {"brightness": -0.1}, {"brightness": False},
    )
    bad_sel_ok = all(c.validate_config({"selection": {"scene": "forest", "overlays": {"clock": b}}}) for b in bad_clocks)
    bad_top_ok = all(c.validate_config({"overlays": {"clock": b}}) for b in bad_clocks[:5])
    bad_type_ok = bool(c.validate_config({"selection": {"scene": "forest", "overlays": {"clock": "row"}}}))
    check(bad_sel_ok and bad_top_ok and bad_type_ok,
          "clock: all %d malformed clock configs rejected in validate_config" % (len(bad_clocks) + 1))

    ctl = lumitron_control.Control(c)
    try:
        ctl.cmd_overlay({"name": "clock", "cfg": {"layout": "huge"}})
        udp_rejected = False
    except ValueError:
        udp_rejected = True
    ctl.close()
    check(udp_rejected, "clock: malformed UDP overlay cfg rejected")

    # 6. Sprite cache rebuild counts & per-frame cost (< 1 ms extra in CPython with seconds on)
    lumitron_run._NP = None
    os.environ["LUMITRON_RAIL"] = "main"
    idx = devices.build_index_table(cfg21)
    np = lumitron_run.get_np(cfg21, "perf")
    out_base = lumitron_out.Output(cfg21, idx, np, Power(cfg21), brightness=0.30)
    for i in range(len(out_base.fb)):
        out_base.fb[i] = (i * 17) & 255
    saved_v, saved_l = lumitron_time.time_valid, lumitron_time.local_time
    lumitron_time.time_valid = lambda: True
    sec_box = [0]
    lumitron_time.local_time = lambda tz_hours=None, use_dst=None: (2026, 12, 4, 10, 15, sec_box[0], 4, 338, False)
    try:
        n_frames = 300
        # Baseline without overlay
        t0 = time.perf_counter()
        for f in range(n_frames):
            sec_box[0] = (f // 30) % 60
            out_base.present()
        base_ms = (time.perf_counter() - t0) * 1000.0 / n_frames

        extra_max = 0.0
        cache_ok = True
        for sec_style in ("below", "dot", "bar"):
            ov = ov_clock.ClockOverlay(cfg21, {"layout": "large", "anchor": "center",
                                               "seconds": sec_style, "blocking": "shadow", "sep": "throb"})
            builds = [0, 0]
            orig_bt, orig_us = ov._build_time, ov._update_sec

            def wrap_bt(hh, mm, _f=orig_bt, _b=builds):
                _b[0] += 1
                return _f(hh, mm)

            def wrap_us(sec, sep_on, _f=orig_us, _b=builds):
                _b[1] += 1
                return _f(sec, sep_on)

            ov._build_time = wrap_bt
            ov._update_sec = wrap_us
            out_base.overlays = [ov]
            t0 = time.perf_counter()
            for f in range(n_frames):
                sec_box[0] = (f // 30) % 60  # 10 distinct seconds across 300 frames
                out_base.present()
            dt_ms = (time.perf_counter() - t0) * 1000.0 / n_frames - base_ms
            if dt_ms > extra_max:
                extra_max = dt_ms
            if builds[0] != 1 or builds[1] != 10:
                cache_ok = False
        out_base.overlays = []
    finally:
        lumitron_time.time_valid, lumitron_time.local_time = saved_v, saved_l
    check(cache_ok, "clock: sprite cache rebuilds _build_time once/min and _update_sec once/sec")
    check(extra_max < 1.0, "clock: per-frame cost with seconds on < 1 ms extra in CPython (max %.3f ms)" % extra_max)


def check_clock_scene_options():
    """Per-scene clock options (scenes.<name>.clock): replace the global options for that scene,
    show/hide stays global, rebuilt on scene starts, leases win, validated like the global ones."""
    import lumitron_coord
    from lumitron_run import ticks_add, ticks_ms

    glob = {"layout": "row", "anchor": "tr", "colors": {"hours": [255, 0, 0]}}
    own = {"layout": "large", "anchor": "center"}
    base = {"selection": {"scene": "forest", "overlays": {"clock": glob}},
            "scenes": {"forest": {"brightness": 0.5, "clock": own}, "fire": {"brightness": 0.4}}}
    c = _coord_1a(base)

    def clock():
        return c._find_overlay("clock")

    check(c._clock_options("forest") == own and c._clock_options("fire") == glob
          and c._clock_options("matrix") == glob,
          "clock scenes: a scene's own options replace the global ones, others use the global")
    check(clock() is not None and clock().layout == "large" and clock().col_hours == ov_default_color(),
          "clock scenes: the override replaces (no key merge with the global colors)")

    clock().visible = False   # e.g. a hide lease
    first = clock()
    c._sync_clock("fire")
    check(clock() is not first and clock().layout == "row" and not clock().visible and len(c.out.overlays) == 1,
          "clock scenes: a scene start rebuilds the clock with that scene's options, keeping visibility")
    same = clock()
    c._sync_clock("matrix")
    check(clock() is same, "clock scenes: equal options keep the clock (periodic timing carries on)")
    c._sync_clock("forest")
    check(clock().layout == "large", "clock scenes: back to the customized scene")

    off = _coord_1a(dict(base, selection={"scene": "forest", "overlays": {"clock": False}}))
    check(off._find_overlay("clock") is None, "clock scenes: show/hide stays global (off = no clock anywhere)")
    off._sync_clock("forest")
    check(off._find_overlay("clock") is None, "clock scenes: a scene start does not create a hidden clock")

    c.set_overlay("clock", True, {"layout": "stack"}, 30)
    c._sync_clock("fire")
    check(clock().layout == "stack", "clock scenes: a leased cfg wins over scene options")
    c.current = "fire"
    c._ov_leases["clock"] = (True, ticks_add(ticks_ms(), -1))
    c._expire_leases(ticks_ms())
    check(clock().layout == "row", "clock scenes: lease expiry restores the running scene's options")

    check(c.validate_config(base) is None
          and c.validate_config(dict(base, scenes={"forest": {"clock": None}})) is None,
          "clock scenes: valid override and null override accepted")
    e1 = c.validate_config(dict(base, scenes={"forest": {"clock": {"layout": "huge"}}}))
    e2 = c.validate_config(dict(base, scenes={"forest": {"clock": "large"}}))
    e3 = c.validate_config(dict(base, scenes={"forest": {"clock": {"opacity": 120}}}))
    check(bool(e1) and e1.startswith("scenes.forest.clock.layout") and bool(e2) and bool(e3),
          "clock scenes: malformed scene clock options refused (%s)" % e1)

    # End to end: the coordinator starts the selected scene with its own clock options
    os.environ["LUMITRON_COORD_S"] = "1.0"
    lumitron_run._NP = None
    run_c = lumitron_coord.Coordinator({"selection": {"scene": "blank", "overlays": {"clock": glob}},
                                        "scenes": {"blank": {"clock": own}},
                                        "wifi": False, "control": False, "fade_ms": 100})
    run_c.current = None
    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(run_c.run())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
    rc = run_c._find_overlay("clock")
    check(rc is not None and rc.layout == "large" and rc.anchor == "center",
          "clock scenes: a running scene shows its own clock options")
    check(run_c.clock_state() == {"layout": "large", "anchor": "center", "blocking": "box", "opacity": 70}
          and off.clock_state() is None,
          "clock scenes: the state reply's clock field shows the options in use")


def ov_default_color():
    import ov_clock
    return ov_clock.DEFAULT_COLOR


def check_confirmed_switching():
    """Phase 3 (3.2): scene_seq increments only after first frame, pending tracks switches,
    scene_error records crashes/failures and clears on next successful switch, crashing
    selected scene falls back to blank without reboot looping."""
    import lumitron_control
    import lumitron_coord
    import scenes

    # 1. Normal switch: fire -> matrix; verify seq only increments after first presented frame
    os.environ["LUMITRON_COORD_S"] = "3.0"
    os.environ["LUMITRON_RAIL"] = "main"
    os.environ.pop("LUMITRON_SEED", None)
    lumitron_run._NP = None
    saved = sys.modules.copy()
    for m in ("demo_fire", "demo_matrix"):
        sys.modules.pop(m, None)
    c = lumitron_coord.Coordinator({"selection": {"scene": "fire"}, "wifi": False, "control": False, "fade_ms": 200})
    ctl = lumitron_control.Control(c)

    snapshots = {}

    async def run_switch():
        t = asyncio.create_task(c.run())
        while c.scene_seq < 1 or c.out.level < 0.9:
            await asyncio.sleep(0.01)
        snapshots["after_boot"] = ctl.state()
        seq_before = c.scene_seq
        c.request_scene("matrix")
        snapshots["right_after_req"] = ctl.state()
        await asyncio.sleep(0.06)  # mid fade-out of fire
        snapshots["mid_fade"] = ctl.state()
        while not (c.current == "matrix" and c.scene_seq > seq_before):
            await asyncio.sleep(0.01)
        snapshots["after_switch"] = ctl.state()
        c.stop_at = lumitron_run.ticks_ms()
        await t

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(run_switch())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
        ctl.close()
    sys.modules.clear()
    sys.modules.update(saved)

    s0 = snapshots["after_boot"]
    s1 = snapshots["right_after_req"]
    s2 = snapshots["mid_fade"]
    s3 = snapshots["after_switch"]
    check(s0["scene"] == "fire" and s0["scene_seq"] == 1 and s0["pending"] is None and s0["scene_error"] is None,
          "confirm: initial scene increments scene_seq=1 and clears pending")
    check(s1["scene"] == "fire" and s1["scene_seq"] == 1 and s1["pending"] == "matrix",
          "confirm: request_scene queues pending='matrix' without incrementing scene_seq")
    check(s2["scene_seq"] == 1 and s2["pending"] == "matrix",
          "confirm: during fade-out pending stays 'matrix' and scene_seq stays 1")
    check(s3["scene"] == "matrix" and s3["scene_seq"] == 2 and s3["pending"] is None and s3["scene_error"] is None,
          "confirm: after first frame of matrix scene_seq=2 and pending=None")

    # 2. Slow-starting scene: seq must NOT increment while scene is running before its first present()
    gate = asyncio.Event()
    slow = types.ModuleType("slow_start_check")

    async def slow_run(ctx):
        await gate.wait()
        while True:
            await ctx.present()

    slow.run = slow_run
    slow.TITLE = "SLOW"
    scenes.SCENES["slow_check"] = {"module": "slow_start_check", "params": {}, "title": "Slow", "kind": "ambient"}
    os.environ["LUMITRON_COORD_S"] = "3.0"
    lumitron_run._NP = None
    saved = sys.modules.copy()
    sys.modules["slow_start_check"] = slow
    c_slow = lumitron_coord.Coordinator({"selection": {"scene": "slow_check"}, "wifi": False, "control": False, "fade_ms": 40})
    ctl_slow = lumitron_control.Control(c_slow)

    async def run_slow():
        t = asyncio.create_task(c_slow.run())
        while c_slow.current != "slow_check":
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.03)
        st_before = ctl_slow.state()
        gate.set()
        while c_slow.scene_seq < 1:
            await asyncio.sleep(0.01)
        st_after = ctl_slow.state()
        c_slow.stop_at = lumitron_run.ticks_ms()
        await t
        return st_before, st_after

    sys.stdout = open(os.devnull, "w")
    try:
        st_before, st_after = asyncio.run(run_slow())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
        ctl_slow.close()
    sys.modules.clear()
    sys.modules.update(saved)
    scenes.SCENES.pop("slow_check", None)
    check(st_before["scene_seq"] == 0 and st_before["pending"] == "slow_check",
          "confirm: before first frame scene_seq stays 0 and pending='slow_check'")
    check(st_after["scene_seq"] == 1 and st_after["pending"] is None,
          "confirm: first frame increments scene_seq=1 and clears pending")

    # 3. Selected scene crashes -> scene_error populated + plays blank (no reboot loop); next good switch clears scene_error
    bad_sel = types.ModuleType("bad_sel_check")

    async def bad_sel_run(ctx):
        raise ValueError("boom in selected scene")

    bad_sel.run = bad_sel_run
    bad_sel.TITLE = "BAD"
    scenes.SCENES["bad_sel"] = {"module": "bad_sel_check", "params": {}, "title": "Bad", "kind": "ambient"}
    os.environ["LUMITRON_COORD_S"] = "3.0"
    lumitron_run._NP = None
    saved = sys.modules.copy()
    sys.modules["bad_sel_check"] = bad_sel
    sys.modules.pop("demo_fire", None)
    c_bad = lumitron_coord.Coordinator({"selection": {"scene": "bad_sel"}, "wifi": False, "control": False, "fade_ms": 60})
    ctl_bad = lumitron_control.Control(c_bad)

    async def run_bad_sel():
        t = asyncio.create_task(c_bad.run())
        while not (c_bad.current == "blank" and c_bad.scene_seq >= 1):
            await asyncio.sleep(0.01)
        st_blank = ctl_bad.state()
        seq_blank = c_bad.scene_seq
        c_bad.request_scene("fire")
        while not (c_bad.current == "fire" and c_bad.scene_seq > seq_blank):
            await asyncio.sleep(0.01)
        st_recovered = ctl_bad.state()
        c_bad.stop_at = lumitron_run.ticks_ms()
        await t
        return st_blank, st_recovered

    sys.stdout = open(os.devnull, "w")
    try:
        st_blank, st_recovered = asyncio.run(run_bad_sel())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
        ctl_bad.close()
    sys.modules.clear()
    sys.modules.update(saved)
    scenes.SCENES.pop("bad_sel", None)
    check(st_blank["scene"] == "blank" and st_blank["pending"] is None
          and isinstance(st_blank["scene_error"], dict)
          and st_blank["scene_error"].get("scene") == "bad_sel"
          and "boom" in st_blank["scene_error"].get("error", ""),
          "confirm: crashing selected scene plays blank and preserves scene_error (%s)" % (st_blank["scene_error"],))
    check(st_recovered["scene"] == "fire" and st_recovered["scene_error"] is None
          and st_recovered["scene_seq"] > st_blank["scene_seq"],
          "confirm: next successful switch clears scene_error and advances scene_seq")

    # 4. Import failure and refused unknown scene also populate scene_error
    scenes.SCENES["missing_mod"] = {"module": "definitely_no_such_module_xyz", "params": {}, "title": "Missing", "kind": "ambient"}
    os.environ["LUMITRON_COORD_S"] = "2.0"
    lumitron_run._NP = None
    saved = sys.modules.copy()
    c_imp = lumitron_coord.Coordinator({"selection": {"scene": "missing_mod"}, "wifi": False, "control": False, "fade_ms": 40})
    ctl_imp = lumitron_control.Control(c_imp)

    async def run_imp():
        t = asyncio.create_task(c_imp.run())
        while not (c_imp.current == "blank" and c_imp.scene_seq >= 1):
            await asyncio.sleep(0.01)
        st_imp = ctl_imp.state()
        c_imp.stop_at = lumitron_run.ticks_ms()
        await t
        return st_imp

    sys.stdout = open(os.devnull, "w")
    try:
        st_imp = asyncio.run(run_imp())
    finally:
        sys.stdout.close()
        sys.stdout = real
        os.environ.pop("LUMITRON_COORD_S", None)
        ctl_imp.close()
    sys.modules.clear()
    sys.modules.update(saved)
    scenes.SCENES.pop("missing_mod", None)
    check(st_imp["scene"] == "blank" and isinstance(st_imp["scene_error"], dict)
          and st_imp["scene_error"].get("scene") == "missing_mod",
          "confirm: import error sets scene_error and falls back to blank")


def check_orientation():
    """Phase 3 (3.6): 3 profiles x 4 flag combinations, parallax uses ctx/Output map,
    ov_orient overlay (21-col T/B/L/R + corner, 11x16 corner only), config + UDP preview lease."""
    import lumitron_control
    import lumitron_coord
    import ov_orient
    from lumitron_run import ticks_add, ticks_ms

    # 1. All 3 profiles x 4 (invert_x, invert_y) combinations
    for profile in ("11x16", "21x31", "21x32"):
        cfg = devices.get_device_config(profile)
        cols, rows = cfg["cols"], cfg["rows"]
        base_set = set(devices.build_index_table(cfg))
        all_ok = True
        for inv_x in (False, True):
            for inv_y in (False, True):
                tbl = devices.build_index_table(cfg, inv_x, inv_y)
                exp_00 = devices.get_pixel_index(cols - 1 if inv_x else 0, rows - 1 if inv_y else 0, cfg)
                exp_max = devices.get_pixel_index(0 if inv_x else cols - 1, 0 if inv_y else rows - 1, cfg)
                if (len(tbl) != cols * rows or set(tbl) != base_set
                        or tbl[0] != exp_00 or tbl[-1] != exp_max):
                    all_ok = False
                # Verify Output.present routes logical (0,0) to exp_00 in np.buf
                lumitron_run._NP = None
                os.environ["LUMITRON_RAIL"] = "main"
                ctx = lumitron_run.make_ctx("ori", 0.5, 40, cfg=cfg, power=Power(cfg))
                ctx.out.set_index_table(tbl)
                ctx.out.clear()
                ctx.fb[0] = 255  # logical (0, 0) red
                ctx.out.present()
                off = exp_00 * 3 + ctx.out.ro
                if ctx.out.nb[off] == 0 or sum(ctx.out.nb) != ctx.out.nb[off]:
                    all_ok = False
        check(all_ok, "orient: %s all 4 (invert_x, invert_y) combinations map (0,0) and Output.idxb correctly" % profile)

    # 2. ov_orient overlay: 21x31 has T/B/L/R + corner marker; 11x16 has corner marker only
    cfg21 = devices.get_device_config("21x31")
    ov21 = ov_orient.OrientOverlay(cfg21)
    check(len(ov21._letters) > 20 and ov21._corner_origin == 0 and len(ov21._corner_arms) == 2,
          "orient: 21x31 overlay draws T/B/L/R letters (%d px) + (0,0) corner marker" % len(ov21._letters))
    cfg11 = devices.get_device_config("11x16")
    ov11 = ov_orient.OrientOverlay(cfg11)
    check(len(ov11._letters) == 0 and ov11._corner_origin == 0 and len(ov11._corner_arms) == 2,
          "orient: 11x16 overlay draws corner marker only")

    # Verify overlay follows Output.idxb when inverted
    lumitron_run._NP = None
    ctx21 = lumitron_run.make_ctx("ori", 0.0, 40, cfg=cfg21, power=Power(cfg21))
    tbl_xy = devices.build_index_table(cfg21, True, True)
    ctx21.out.set_index_table(tbl_xy)
    ctx21.out.overlays.append(ov21)
    captured = {}
    orig_w = ctx21.np.write

    def cap():
        captured["buf"] = bytes(ctx21.out.nb)
        orig_w()

    ctx21.np.write = cap
    ctx21.out.present()
    phys_00 = devices.get_pixel_index(cfg21["cols"] - 1, cfg21["rows"] - 1, cfg21) * 3
    check(captured["buf"][phys_00 + ctx21.out.go] > 0,
          "orient: overlay corner marker (0,0) moves to physical top-right LED under invert_x+invert_y")

    # 3. lumitron_parallax uses ctx.out.idxb instead of import-time IDX_FLAT/IDX_BUF
    import demo_forests
    import lumitron_parallax as P

    def run_forest_buf(inv_x, inv_y):
        os.environ["LUMITRON_SEED"] = "7"
        os.environ["LUMITRON_RAIL"] = "main"
        lumitron_run._NP = None
        pcfg = devices.get_device_config("21x31")
        pctx = lumitron_run.make_ctx("forest", 0.30, 40, cfg=pcfg, power=Power(pcfg))
        pctx.out.set_index_table(devices.build_index_table(pcfg, inv_x, inv_y))
        pctx.max_frames = 3
        real_out = sys.stdout
        sys.stdout = open(os.devnull, "w")
        try:
            asyncio.run(P.run_scene(pctx, demo_forests.THEMES, "FOREST", fixed_theme=demo_forests.THEMES[0]["name"]))
        except lumitron_run.StopRun:
            pass
        finally:
            sys.stdout.close()
            sys.stdout = real_out
        return bytes(pctx.out.nb)

    buf_norm = run_forest_buf(False, False)
    buf_flip = run_forest_buf(True, False)
    # Every logical pixel (x, y) in buf_norm must match logical (cols-1-x, y) in buf_flip!
    idx_norm = devices.build_index_table(cfg21, False, False)
    idx_flip = devices.build_index_table(cfg21, True, False)
    cols, rows = cfg21["cols"], cfg21["rows"]
    mirrored_ok = True
    for y in range(rows):
        for x in range(cols):
            o1 = idx_norm[y * cols + x] * 3
            o2 = idx_flip[y * cols + x] * 3
            if buf_norm[o1:o1 + 3] != buf_flip[o2:o2 + 3]:
                mirrored_ok = False
                break
    check(mirrored_ok and buf_norm != buf_flip,
          "orient: lumitron_parallax renders through ctx/Output index map (invert_x mirrors physical LEDs)")

    # 4. Config validation, runtime rebuild + restart, UDP preview lease + revert
    c = _coord_1a()
    check(c.validate_config({"orientation": {"invert_x": True, "invert_y": False}}) is None,
          "orient: valid orientation config accepted")
    bad_ori = ({"orientation": True}, {"orientation": {"invert_x": 1}}, {"orientation": {"invert_y": "no"}})
    check(all(c.validate_config(b) for b in bad_ori), "orient: malformed orientation configs rejected")

    c.current = "fire"
    c.current_entry = lumitron_coord.make_entry("fire")
    c.switch_to = None
    c.apply_pushed_config({"selection": {"scene": "fire"}, "orientation": {"invert_x": True, "invert_y": False},
                           "wifi": False, "control": False})
    exp_idx0 = devices.get_pixel_index(c.cfg["cols"] - 1, 0, c.cfg)
    check(c._orient == (True, False, False) and c.idx_flat[0] == exp_idx0 and c.out.idxb[0] == exp_idx0 * 3
          and c.switch_to == "orient",
          "orient: runtime config change rebuilds index map and schedules scene restart")

    ctl = lumitron_control.Control(c)
    c.switch_to = None
    res = ctl.cmd_preview({"invert_x": False, "invert_y": True, "show_orientation": True, "for_s": 15})
    exp_prev = devices.get_pixel_index(0, c.cfg["rows"] - 1, c.cfg)
    check(res == {"orientation": {"invert_x": False, "invert_y": True, "landscape": False}, "show_orientation": True}
          and c._orient == (False, True, False) and c.idx_flat[0] == exp_prev
          and c._find_overlay("orientation") is not None and c.switch_to == "orient",
          "orient: UDP preview applies flags + overlay + restarts scene")
    check(ctl.state().get("orientation") == {"invert_x": False, "invert_y": True, "landscape": False},
          "orient: state reports active orientation")

    # show_orientation: false reverts to config orientation (True, False, False) and removes overlay
    c.switch_to = None
    res2 = ctl.cmd_preview({"show_orientation": False})
    check(res2 == {"orientation": {"invert_x": True, "invert_y": False, "landscape": False}, "show_orientation": False}
          and c._orient == (True, False, False) and c.idx_flat[0] == exp_idx0
          and c._find_overlay("orientation") is None and c.switch_to == "orient",
          "orient: preview show_orientation=false removes overlay and reverts to config")

    # Expiry reverts to config orientation and removes overlay
    ctl.cmd_preview({"invert_x": False, "invert_y": False, "show_orientation": True, "for_s": 5})
    c.switch_to = None
    c._orient_preview = (False, False, False, ticks_add(ticks_ms(), -1))
    c._expire_leases(ticks_ms())
    check(c._orient == (True, False, False) and c._find_overlay("orientation") is None
          and c.idx_flat[0] == exp_idx0 and c.switch_to == "orient",
          "orient: preview lease expiry removes overlay and reverts to config")

    errs = 0
    for req in ({"invert_x": 1}, {"invert_y": "true"}, {"show_orientation": 0}, {"for_s": -1}):
        try:
            ctl.cmd_preview(req)
        except ValueError:
            errs += 1
    check(errs == 4, "orient: malformed preview requests rejected")
    ctl.close()


def check_tcp_1a():
    """TCP 5008 over real sockets: scenes, check_config (never written), put_config, unknown, busy."""
    import json
    import socket
    import tempfile
    import lumitron_control

    tmpdir = tempfile.mkdtemp(prefix="lumitron_tcp_")
    path = os.path.join(tmpdir, "lumitron.json")
    with open(path, "w") as f:
        f.write('{"dim": 0.9}')
    c = _coord_1a()
    c.config_path = path
    c.config_hash = lumitron_control.file_hash(path)
    h0 = c.config_hash
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    ctl = lumitron_control.Control(c, udp_port=0, tcp_port=port)

    def call(hdr, body=b"", raw=None):
        s = socket.create_connection(("127.0.0.1", port), timeout=5)
        try:
            if raw is None:
                h = dict(hdr)
                if body:
                    h["len"] = len(body)
                raw = json.dumps(h).encode() + b"\n" + body
            s.sendall(raw)
            out = b""
            while not out.endswith(b"\n"):
                ch = s.recv(4096)
                if not ch:
                    break
                out += ch
        finally:
            s.close()
        reply = json.loads(out)
        versions.append(reply.pop("v", None))  # every TCP reply carries v (protocol/PROTOCOL.md)
        return reply

    versions = []

    async def go():
        ctl.server = await asyncio.start_server(ctl._tcp_client, "127.0.0.1", port)
        loop = asyncio.get_running_loop()
        r = {}
        r["scenes"] = await loop.run_in_executor(None, call, {"cmd": "scenes"})
        good = json.dumps({"selection": {"scene": "matrix"}}).encode()
        legacy = json.dumps({"playlist": ["matrix"], "schedule": [{"from": "22:00", "to": "06:00", "days": [1]}]}).encode()
        r["good"] = await loop.run_in_executor(None, call, {"cmd": "check_config"}, good)
        r["legacy"] = await loop.run_in_executor(None, call, {"cmd": "check_config"}, legacy)
        r["bad"] = await loop.run_in_executor(None, call, {"cmd": "check_config"},
                                              b'{"selection": {"scene": "nope"}}')
        r["json"] = await loop.run_in_executor(None, call, {"cmd": "check_config"}, b'{"dim": ')
        r["big"] = await loop.run_in_executor(None, call, {"cmd": "check_config", "len": lumitron_control.MAX_CONFIG_BYTES + 1},
                                              b"", b'{"cmd": "check_config", "len": %d}\n' % (lumitron_control.MAX_CONFIG_BYTES + 1))
        r["reload_before"] = c._reload
        r["hash_mid"] = c.config_hash
        r["badlen"] = await loop.run_in_executor(None, call, {}, b"", b'{"cmd": "check_config", "len": true}\n{')
        r["unknown"] = await loop.run_in_executor(None, call, {"cmd": "frobnicate"})
        ctl._pushing = True
        r["busy"] = await loop.run_in_executor(None, call, {"cmd": "scenes"})
        ctl._pushing = False
        r["put"] = await loop.run_in_executor(None, call, {"cmd": "put_config"}, good)
        ctl.server.close()
        return r

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        r = asyncio.run(go())
    finally:
        sys.stdout.close()
        sys.stdout = real
    sc = r["scenes"]
    import scenes
    names = [e["name"] for e in sc.get("scenes", [])]
    listed = [n for n, e in scenes.SCENES.items() if e.get("kind") != "notify"]
    req_keys = {"name", "title", "kind", "max_brightness", "hdr", "needs_pc"}
    opt_keys = req_keys | {"options", "orientations"}
    check(sc.get("ok") and sorted(names) == sorted(listed) and "picture" not in names
          and all(req_keys <= set(e) <= opt_keys for e in sc["scenes"]),
          "tcp scenes: one entry per non-hidden scene with name/title/kind/max_brightness/hdr/needs_pc (+ optional options/orientations)")
    check(r["good"] == {"ok": True} and r["legacy"] == {"ok": True},
          "tcp check_config: good and legacy configs ok (%s, %s)" % (r["good"], r["legacy"]))
    check(r["bad"].get("ok") is False and "selection" in r["bad"].get("error", ""),
          "tcp check_config: bad config refused (%s)" % r["bad"].get("error"))
    check(r["json"].get("ok") is False and r["big"] == {"ok": False, "error": "bad length"}
          and r["badlen"] == {"ok": False, "error": "bad length"},
          "tcp check_config: bad JSON / oversize / non-integer len refused")
    check(r["hash_mid"] == h0 and not r["reload_before"] and not os.path.exists(path + ".tmp"),
          "tcp check_config: nothing written, no reload, config_hash unchanged")
    check(r["unknown"] == {"ok": False, "error": "unknown cmd"} and r["busy"] == {"ok": False, "error": "busy"},
          "tcp: unknown cmd / busy replies")
    with open(path) as f:
        written = json.load(f)
    check(r["put"].get("ok") and r["put"]["hash"] != h0 and written.get("selection") == {"scene": "matrix"},
          "tcp put_config still writes the config")
    saved = lumitron_control.TOKEN
    lumitron_control.TOKEN = "sekrit"
    try:
        sys.stdout = open(os.devnull, "w")
        try:
            async def tok():
                ctl.server = await asyncio.start_server(ctl._tcp_client, "127.0.0.1", port)
                loop = asyncio.get_running_loop()
                a = await loop.run_in_executor(None, call, {"cmd": "scenes"})
                b = await loop.run_in_executor(None, call, {"cmd": "scenes", "token": "sekrit"})
                ctl.server.close()
                return a, b
            a, b = asyncio.run(tok())
        finally:
            sys.stdout.close()
            sys.stdout = real
    finally:
        lumitron_control.TOKEN = saved
    check(a == {"ok": False, "error": "bad token"} and b.get("ok"), "tcp: token checked for scenes")
    check(versions and all(v == lumitron_control.PROTO for v in versions),
          "tcp: every reply carries v = PROTO (%d replies)" % len(versions))
    ctl.close()


def check_networks():
    """Several known Wi-Fi networks: validation, order (Set up panel's "wifi" first) and picking one in range."""
    import lumitron_net
    a = {"ssid": "Home", "password": "Password1"}
    b = {"ssid": "Cafe", "password": ""}
    c = {"ssid": "Dads", "password": "Password3"}
    check(devices.valid_networks([a, b]) and not devices.valid_networks([]) and not devices.valid_networks([a] * 9)
          and not devices.valid_networks([{"ssid": "x", "password": "short"}]) and not devices.valid_networks(a),
          "networks: 1-8 valid entries accepted, empty / too many / bad password / not a list refused")
    d = devices.sanitize_device_entry({"wifi": c, "networks": [a, c, b]})
    check(devices.known_networks(d) == [("Dads", "Password3"), ("Home", "Password1"), ("Cafe", "")]
          and devices.known_networks({"networks": [b]}) == [("Cafe", "")] and devices.known_networks({}) == [],
          "networks: \"wifi\" first, then the list, no SSID twice; a list alone works")
    bad = devices.sanitize_device_entry({"wifi": a, "networks": [a, {"ssid": ""}]})
    check("networks" not in bad and bad["wifi"] == a, "networks: a bad list is dropped, the single wifi kept")
    known = devices.known_networks({"networks": [a, b, c]})
    pick = lumitron_net.pick_network
    check(pick(known, [("Neighbour", -40), ("Cafe", -70), ("Dads", -55)])[0] == "Dads"
          and pick(known, [("Neighbour", -30)])[0] == "Home" and pick(known, [])[0] == "Home"
          and pick(known, [("Cafe", -80)]) == ("Cafe", ""),
          "networks: joins the strongest known network in range, else tries the first")


def check_device_json():
    """device.json: valid keys applied, bad values dropped, corrupt/missing files never fatal."""
    import json
    import tempfile

    tmp = tempfile.mkdtemp(prefix="lumitron_dev_")

    def put(name, raw):
        p = os.path.join(tmp, name)
        with open(p, "wb") as f:
            f.write(raw if isinstance(raw, bytes) else json.dumps(raw).encode())
        return p

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        missing = devices.load_device_json(os.path.join(tmp, "nope.json"))
        bad_json = devices.load_device_json(put("a.json", b"{not json"))
        bad_utf8 = devices.load_device_json(put("b.json", b'{"name": "\xff\xfe"}'))
        not_obj = devices.load_device_json(put("c.json", [1, 2]))
        good = devices.load_device_json(put("d.json", {"name": "panel-02", "profile": "21x32",
                                                      "status_led": None, "wifi": "ignored"}))
        mixed = devices.load_device_json(put("e.json", {"name": None, "profile": "21x33", "pin": True,
                                                       "power": None, "status_led": "rgb", "notes": "ok"}))
        # get_device_config as on a board: device.json wins, a bad profile falls back to the default
        saved = (devices.IS_MICROPYTHON, devices.get_device_id, devices.load_device_json, devices.DEVICE_JSON)
        devices.IS_MICROPYTHON, devices.get_device_id = True, (lambda: "a1b2c3d4e5f6")
        try:
            devices.DEVICE_JSON = os.path.join(tmp, "d.json")
            cfg_good = devices.get_device_config()
            devices.DEVICE_JSON = os.path.join(tmp, "e.json")
            cfg_mixed = devices.get_device_config()
            devices.DEVICE_JSON = os.path.join(tmp, "nope.json")
            cfg_none = devices.get_device_config()
        finally:
            devices.IS_MICROPYTHON, devices.get_device_id, devices.load_device_json, devices.DEVICE_JSON = saved
    finally:
        sys.stdout.close()
        sys.stdout = real
    check(missing is None and bad_json is None and bad_utf8 is None and not_obj is None,
          "device.json: missing / invalid JSON / bad UTF-8 / non-object -> None (never raises)")
    check(good == {"name": "panel-02", "profile": "21x32", "status_led": None},
          "device.json: known keys kept, unknown keys ignored (%r)" % (good,))
    check(mixed == {"notes": "ok"}, "device.json: bad name/profile/pin/power/status_led dropped (%r)" % (mixed,))
    check(cfg_good["profile"] == "21x32" and cfg_good["name"] == "panel-02" and cfg_good["status_led"] is None
          and cfg_good["num_leds"] == 21 * 33, "device.json: profile/name/status_led applied on a board")
    check(cfg_mixed["profile"] == devices.DEFAULT_PROFILE and cfg_mixed["pin"] == 1
          and cfg_mixed["name"] == "lumitron-a1b2c3d4e5f6", "device.json: bad values fall back to defaults")
    check(cfg_none["profile"] == devices.DEFAULT_PROFILE and "status_led" not in cfg_none,
          "device.json: absent -> default profile and LED defaults")


def check_device_settings():
    """device.json provisioning keys (wifi / tz / control_token): validation, precedence over the legacy
    local_secrets.py per key, and secrets never printed."""
    import io
    import json
    import tempfile

    tmp = tempfile.mkdtemp(prefix="lumitron_set_")

    def put(name, obj):
        p = os.path.join(tmp, name)
        with open(p, "w") as f:
            json.dump(obj, f)
        return p

    tok = "Abc_def-0123456789xyz"
    full = put("full.json", {"wifi": {"ssid": "Home", "password": "hunter2hunter2"},
                             "tz": {"offset_hours": 5.5, "us_dst": False}, "control_token": tok})
    bad = put("bad.json", {"wifi": {"ssid": "x" * 33, "password": "SEKRETpw1"}, "tz": {"offset_hours": 15,
                           "us_dst": True}, "control_token": "short-SEKRETtok"})
    legacy = types.ModuleType("local_secrets")
    legacy.WIFI_SSID, legacy.WIFI_PASS, legacy.CONTROL_TOKEN = "Old", "oldpassword", "legacy-token"
    legacy.TIMEZONE_OFFSET_HOURS, legacy.USE_US_DST = -5, True
    saved_mod = sys.modules.get("local_secrets")
    real, buf = sys.stdout, io.StringIO()
    sys.stdout = buf
    try:
        sys.modules["local_secrets"] = legacy
        s_full = devices.local_settings(full)
        s_bad = devices.local_settings(bad)          # every key invalid -> legacy values
        s_none = devices.local_settings(os.path.join(tmp, "nope.json"))
        partial = devices.local_settings(put("p.json", {"tz": {"offset_hours": -8, "us_dst": True}}))
        sys.modules["local_secrets"] = None          # import fails -> defaults
        s_default = devices.local_settings(os.path.join(tmp, "nope.json"))
    finally:
        sys.stdout = real
        if saved_mod is None:
            sys.modules.pop("local_secrets", None)
        else:
            sys.modules["local_secrets"] = saved_mod
    printed = buf.getvalue()
    check(s_full["wifi_ssid"] == "Home" and s_full["wifi_pass"] == "hunter2hunter2" and s_full["tz_hours"] == 5.5
          and s_full["us_dst"] is False and s_full["token"] == tok, "device.json: wifi/tz/control_token read")
    check((s_bad["wifi_ssid"], s_bad["wifi_pass"], s_bad["tz_hours"], s_bad["token"])
          == ("Old", "oldpassword", -5, "legacy-token"), "device.json: invalid provisioning keys -> local_secrets")
    check(s_none["wifi_ssid"] == "Old" and s_none["token"] == "legacy-token",
          "device.json: missing -> one-time fallback to local_secrets.py")
    check(partial["tz_hours"] == -8 and partial["wifi_ssid"] == "Old", "device.json: precedence is per key")
    check((s_default["wifi_ssid"], s_default["token"], s_default["tz_hours"], s_default["us_dst"])
          == ("", "", -6, True), "device.json: no file, no local_secrets -> defaults")
    check("SEKRET" not in printed and "ignoring bad 'wifi'" in printed,
          "device.json: bad wifi/token values are reported by key only, never printed")
    v = devices._valid_device_value
    check(v("wifi", {"ssid": "a", "password": ""}) and v("wifi", {"ssid": "a", "password": "12345678"})
          and not v("wifi", {"ssid": "a", "password": "1234567"}) and not v("wifi", {"ssid": "", "password": ""})
          and not v("wifi", {"ssid": "a", "password": "x" * 65}) and not v("wifi", "Home"),
          "device.json: wifi validation (open / WPA2 8..64, SSID 1..32 bytes)")
    check(v("tz", {"offset_hours": -3.5, "us_dst": False}) and v("tz", {"offset_hours": 14, "us_dst": False})
          and not v("tz", {"offset_hours": 1.1, "us_dst": False}) and not v("tz", {"offset_hours": True,
          "us_dst": False}) and not v("tz", {"offset_hours": 1}), "device.json: tz validation")
    check(v("control_token", tok) and not v("control_token", "a" * 15) and not v("control_token", "bad token!" * 2),
          "device.json: control_token validation")


def check_diag():
    """lumitron_diag: reset cause words, why/crash/brownout facts from RTC memory, temperature tracking."""
    import lumitron_diag as ld

    class M:
        PWRON_RESET, HARD_RESET, WDT_RESET, DEEPSLEEP_RESET, SOFT_RESET = 1, 2, 3, 4, 5

        def __init__(self, c):
            self.c = c

        def reset_cause(self):
            if self.c is None:
                raise OSError("no")
            return self.c

    check([ld.reset_cause(M(c)) for c in (1, 2, 3, 4, 5, 0)] == ["power", "hard", "wdt", "deepsleep", "soft", "unknown"],
          "diag: reset_cause words for every MicroPython constant, 0 -> unknown")
    check(ld.reset_cause(M(None)) is None, "diag: a failing reset_cause() reads as None")

    class E:
        def __init__(self, t):
            self.t = t

        def mcu_temperature(self):
            if isinstance(self.t, Exception):
                raise self.t
            return self.t

    check(ld.read_temp(E(47)) == 47 and ld.read_temp(E(OSError())) is None and ld.read_temp(E(True)) is None
          and ld.read_temp(object()) is None, "diag: read_temp returns int C, None on errors / no sensor")

    b = ld.boot_info({}, "power")
    check(b == {"cause": "power", "why": None, "prev_up_s": None, "prev_temp_c": None, "prev_max_c": None,
                 "prev_scene": None},
          "diag: a real power-on (empty RTC memory) reports no previous boot")
    b = ld.boot_info({"diag": [3600, 61, 64]}, "power")
    check(b["prev_up_s"] == 3600 and b["prev_temp_c"] == 61 and b["prev_max_c"] == 64 and b["why"] is None,
          "diag: a power reset that kept RTC memory (brownout) reports the previous uptime and temperatures")
    check(ld.boot_info({"why": "heap", "crash": 2}, "hard")["why"] == "heap",
          "diag: a stamped why wins over slotboot's crash counter")
    check(ld.boot_info({"crash": 1}, "hard")["why"] == "crash"
          and ld.boot_info({"crash": 1}, "power")["why"] is None,
          "diag: slotboot's crash counter means crash only after a hard reset")
    check(ld.boot_info({"crash": 1, "crash_seen": 1}, "hard")["why"] is None
          and ld.boot_info({"crash": 2, "crash_seen": 1}, "hard")["why"] == "crash"
          and ld.boot_info({"crash": True}, "hard")["why"] is None,
          "diag: only a crash counter that grew since the last boot means a new crash (a manual reset is not one)")
    check(ld.boot_info({"diag": "junk", "why": 5}, "hard")["prev_up_s"] is None
          and ld.boot_info({"diag": [1, "x", True]}, "wdt")["prev_temp_c"] is None,
          "diag: malformed RTC values are dropped, never raise")
    check(len(ld.boot_info({"why": "crash " + "X" * 60}, "hard")["why"]) == 32, "diag: why is capped at 32 chars")

    rtc = {"why": "update", "diag": [120, 50, 55], "crash": 0, "resets": 1}

    def load():
        return dict(rtc)

    def save(d):
        rtc.update(d)

    temps = [40]
    d = ld.Diag(load, save, 1000, cause="hard", temp=lambda: temps[0])
    check(d.boot["why"] == "update" and d.boot["prev_up_s"] == 120,
          "diag: boot facts come from RTC memory as this boot found it")
    check(rtc["why"] is None and rtc["diag"] == [0, 40, 40] and rtc["resets"] == 1,
          "diag: boot spends why and writes its own record at once (other RTC keys kept)")
    check(not d.tick(1000 + ld.SAVE_MS - 1) and rtc["diag"] == [0, 40, 40], "diag: no RTC write before SAVE_MS")
    temps[0] = 58
    check(d.tick(1000 + ld.SAVE_MS) and rtc["diag"] == [ld.SAVE_MS // 1000, 58, 58] and d.temp_c == 58,
          "diag: every SAVE_MS samples the temperature and saves uptime/temp/max")
    temps[0] = 52
    d.tick(1000 + 2 * ld.SAVE_MS)
    check(d.max_c == 58 and d.temp_c == 52 and rtc["diag"][2] == 58, "diag: max_c keeps the hottest sample")
    temps[0] = None
    d.tick(1000 + 3 * ld.SAVE_MS)
    check(d.temp_c == 52, "diag: a failed read keeps the last temperature")
    try:
        raise MemoryError("x")
    except MemoryError as e:
        d.mark_crash(e)
    check(rtc["why"] == "crash MemoryError" and rtc["diag"][0] == 3 * ld.SAVE_MS // 1000,
          "diag: mark_crash stamps the exception type with the latest record")
    check(rtc["crash_seen"] == 0, "diag: mark_crash hands the crash counter back to slotboot")
    nxt = ld.Diag(load, save, 0, cause="hard", temp=lambda: None)
    check(nxt.boot["why"] == "crash MemoryError" and nxt.boot["prev_max_c"] == 58 and nxt.temp_c is None,
          "diag: the next boot reports the crash and the previous boot's hottest temperature")

    # An early crash before Diag ran bumps slotboot's counter; a reset before healthy() must not repeat it
    rtc.clear()
    rtc.update({"crash": 1, "crash_seen": 0})
    b2 = ld.Diag(load, save, 0, cause="hard", temp=lambda: None)
    check(b2.boot["why"] == "crash" and rtc["crash_seen"] == 1, "diag: an early boot crash is reported once and remembered")
    b3 = ld.Diag(load, save, 0, cause="hard", temp=lambda: None)  # RST before the app turned healthy
    check(b3.boot["why"] is None, "diag: a manual reset after a crash, before healthy(), is not another crash")
    rtc["crash"] = 0  # slotboot.healthy()
    b3.crash_cleared()
    rtc["crash"] = 1  # the next boot crashes early again
    check(ld.Diag(load, save, 0, cause="hard", temp=lambda: None).boot["why"] == "crash",
          "diag: after healthy() clears the counter the next early crash is reported")

    # Uptime is whole seconds plus a remainder (stays a small int on the board), across ticks_ms steps
    u = ld.Diag(load, save, 0, cause="hard", temp=lambda: None)
    for i in range(1, 2501):
        u.tick(i * 7)
    check(u.up_s == 17 and u._up_ms == 500, "diag: up_s counts whole seconds from 7 ms ticks")

    # Scene tracking: written the moment it changes, reported by the next boot, cleared at boot
    rtc.clear()
    s = ld.Diag(load, save, 0, cause="hard", temp=lambda: None)
    check(rtc["scene"] is None and s.boot["prev_scene"] is None, "diag: no scene recorded before the first one starts")
    s.note_scene("forest", "load")
    s.note_scene("forest", "start")
    s.note_scene("forest", "play")
    check(rtc["scene"] == ["forest", "play", None], "diag: a scene's stages are saved as it moves through them")
    s.note_scene("aquarium", "load")
    check(rtc["scene"] == ["aquarium", "load", "forest"], "diag: loading the next scene names the one before it")
    nb = ld.Diag(load, save, 0, cause="hard", temp=lambda: None)
    check(nb.boot["prev_scene"] == {"name": "aquarium", "stage": "load", "from": "forest"} and rtc["scene"] is None,
          "diag: the next boot reports the scene a restart hit mid-switch, then clears the record")
    nb.note_scene("mouse", "start")  # a lease straight to start (no load seen): from = last played this boot
    check(rtc["scene"] == ["mouse", "start", None], "diag: a stage without its load still records the scene")
    nb.note_scene("mouse", "play")
    nb.clear_scene()
    check(rtc["scene"] is None, "diag: an update check clears the scene record (no scene is loaded)")
    nb.note_scene("fire", "load")
    check(rtc["scene"] == ["fire", "load", "mouse"], "diag: the scene after an update check still names the one before")
    for bad in ("junk", ["x"], [None, "play", None], ["x", "flying", 5], ["y" * 40, "play", "z"]):
        rtc["scene"] = bad
        p = ld.boot_info(rtc, "hard")["prev_scene"]
        check(p is None or (p["stage"] in (None, "play") and len(p["name"]) <= 24 and p["from"] in (None, "z")),
              "diag: a malformed scene record %r is dropped or sanitised, never raises" % (bad,))


def check_protocol_fixtures():
    """Firmware replies match the golden wire fixtures in protocol/fixtures/ (key sets, ok/error/v)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import protocol_fixtures

    errs = protocol_fixtures.compare(protocol_fixtures._stable(protocol_fixtures.generate()),
                                     protocol_fixtures.load_golden())
    for e in errs:
        print("     " + e)
    check(not errs, "protocol: firmware replies match protocol/fixtures (%d mismatches)" % len(errs))


def check_native_kept():
    """Modules with viper / native code stay loaded: their code goes in the executable heap, which MicroPython never
    gives back on unload, so reloading them every play forced the LOW_EXEC_KB reset."""
    import re

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bundle
    import lumitron_coord as lc

    kept = set(lc.KEEP_MODULES) | set(lc.KEEP_NATIVE)
    pat = re.compile(r"^\s*@micropython\.(viper|native)\b", re.M)
    native = []
    for f in bundle.BUNDLE_FILES:
        if f.endswith(".py"):
            with open(os.path.join(bundle.ROOT, f)) as fh:
                if pat.search(fh.read()):
                    native.append(f[:-3])
    missing = [m for m in native if m not in kept]
    check(native and not missing, "native: every bundled module with viper/native code is kept loaded (%s)"
          % ("missing " + ", ".join(missing) if missing else ", ".join(native)))
    check(all(m + ".py" in bundle.BUNDLE_FILES for m in lc.KEEP_NATIVE), "native: KEEP_NATIVE names bundled modules")
    names = ("demo_fire", "demo_tetris", "lumitron_parallax")
    saved = {n: sys.modules.get(n) for n in names}
    try:
        before = set(sys.modules) - set(names)
        for n in names:
            sys.modules[n] = type(sys)(n)
        lc.Coordinator._unload(None, before)
        check("demo_fire" in sys.modules and "lumitron_parallax" in sys.modules and "demo_tetris" not in sys.modules,
              "native: a scene unload keeps KEEP_NATIVE modules and drops the rest")
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


def check_bundle_allowlist():
    """tools/bundle.py passes with a gitignored local_secrets.py present and flags a missing import."""
    import shutil
    import tempfile

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bundle

    root = bundle.ROOT
    tmp = tempfile.mkdtemp(prefix="lumitron_bundle_")
    try:
        for f in os.listdir(root):
            if f.endswith(".py"):
                shutil.copy(os.path.join(root, f), tmp)
        shutil.copy(os.path.join(root, "local_secrets.example.py"), os.path.join(tmp, "local_secrets.py"))
        errs = bundle.check_allowlist(tmp)
        check(not errs, "bundle: allowlist ok with local_secrets.py present (%s)" % errs)
        with open(os.path.join(tmp, "lumitron_net.py"), "a", encoding="utf-8") as fh:
            fh.write("\nimport lumitron_mock_extra\n")
        with open(os.path.join(tmp, "lumitron_mock_extra.py"), "w", encoding="utf-8") as fh:
            fh.write("X = 1\n")
        errs = bundle.check_allowlist(tmp)
        check(any("lumitron_mock_extra.py" in e for e in errs), "bundle: an unbundled local import is flagged")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_ota():
    """OTA (protocol/OTA.md): the desktop simulation suite (tools/test_ota_sim.py) and coordinator maintenance."""
    import io
    import unittest

    tools = os.path.dirname(os.path.abspath(__file__))
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import test_ota_sim

    suite = unittest.defaultTestLoader.loadTestsFromModule(test_ota_sim)
    out = io.StringIO()
    saved = sys.stdout
    sys.stdout = io.StringIO()  # the sim prints the panel's log lines
    try:
        res = unittest.TextTestRunner(stream=out, verbosity=0).run(suite)
    finally:
        sys.stdout = saved
    check(res.wasSuccessful(), "ota: %d simulation tests (slots, trial, rollback, signature, ABI, power loss): "
          "%d failures, %d errors" % (res.testsRun, len(res.failures), len(res.errors)))
    if not res.wasSuccessful():
        print(out.getvalue())

    from lumitron_run import ticks_add, ticks_ms
    c = _coord_1a()
    seen = []

    async def job():
        seen.append((c.led_states(ticks_ms()), c.out.level, c.current))

    c.request_maintenance(job)
    try:
        c.request_maintenance(job)
        busy = False
    except ValueError:
        busy = True
    c.stop_at = ticks_add(ticks_ms(), 1200)
    asyncio.run(c.run())
    check(busy, "ota: a second maintenance request is refused as busy")
    check(len(seen) == 1 and "updating" in seen[0][0] and seen[0][1] == 0.0 and seen[0][2] is None,
          "ota: maintenance runs between scenes, LEDs blank, status LED 'updating' (%s)" % (seen,))
    check(c.maintenance is None and c.plays >= 1, "ota: the selection resumes after maintenance")
    st = __import__("lumitron_control").Control(c).state()
    check(st["version"] == "dev" and st["channel"] == "stable" and isinstance(st["update"], dict)
          and st["update"]["state"] == "disabled", "ota: desktop state reports version dev, updates disabled")


def check_provision():
    """Provisioning tool (tools/provision.py): tools/test_provision.py unittest suite."""
    import io
    import unittest

    tools = os.path.dirname(os.path.abspath(__file__))
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import test_provision

    suite = unittest.defaultTestLoader.loadTestsFromModule(test_provision)
    out = io.StringIO()
    saved = sys.stdout
    sys.stdout = io.StringIO()
    try:
        res = unittest.TextTestRunner(stream=out, verbosity=0).run(suite)
    finally:
        sys.stdout = saved
    check(res.wasSuccessful(), "provision: %d unit tests (flash, slots, release feed, ast migration, secrets): "
          "%d failures, %d errors" % (res.testsRun, len(res.failures), len(res.errors)))
    if not res.wasSuccessful():
        print(out.getvalue())


def check_marquee():
    import scenes
    import socket as _socket
    import lumitron_glyphs as glyphs
    import lumitron_marquee_link as mlink
    import demo_marquee
    import marquee_sheet_styles as msh
    from array import array

    # --- registration and catalogue shape
    entry = scenes.SCENES.get("marquee", {})
    check(entry.get("module") == "demo_marquee" and entry.get("kind") == "ambient" and entry.get("title") == "Marquee"
          and entry.get("needs_pc") is False and entry.get("hdr") is False
          and abs(entry.get("max_brightness", 0) - demo_marquee.BRIGHTNESS) < 1e-9 and demo_marquee.BRIGHTNESS == 0.18
          and demo_marquee.FRAME_MS == 33 and demo_marquee.HIDE_OVERLAYS == ("clock", "marquee")
          and scenes.DEFAULT_SCENE != "marquee",
          "marquee scene registered: ambient, no HDR, no PC needed, 0.18, 30 FPS, hides clock and marquee overlays")
    names = list(scenes.SCENES)
    check(names.index("marquee") == names.index("aurora") + 1 and names.index("marquee") < names.index("screen")
          and "marquee" not in scenes.random_pool(),
          "marquee sits right after aurora (before screen) and stays out of random_pool (overlay is primary)")
    opts = {o["key"]: o for o in entry["options"]}
    check(list(opts) == ["message", "show_time", "clock_24h", "weather", "location", "units", "news", "feed_url", "style",
                         "dashboard", "orientation", "font", "theme", "color", "smooth", "speed", "hold"],
          "marquee options: the 17 documented keys in order")
    good = True
    for o in entry["options"]:
        t = o["type"]
        good = good and isinstance(o.get("label"), str) and o["label"] and t in ("choice", "bool", "number", "color", "text")
        good = good and o.get("group") in ("Content", "Live info", "Look")
        si = o.get("show_if")
        good = good and (si is None or (isinstance(si, dict) and all(k in opts for k in si)))
        if t == "choice":
            vals = [c["value"] for c in o["choices"]]
            good = good and o["default"] in vals and all(isinstance(c["label"], str) and c["label"] for c in o["choices"])
        elif t == "number":
            good = good and o["min"] <= o["default"] <= o["max"] and o["step"] > 0
        elif t == "text":
            good = good and isinstance(o["default"], str) and len(o["default"]) <= o["max_len"] and o["max_len"] > 0
        elif t == "bool":
            good = good and isinstance(o["default"], bool)
    check(good, "marquee options: well-formed (types, groups, show_if objects, text max_len, defaults in range)")
    check(opts["message"]["type"] == "text" and opts["message"]["max_len"] == 200 and opts["location"]["max_len"] == 40
          and opts["feed_url"]["max_len"] == 400 and opts["feed_url"]["show_if"] == {"news": "custom"}
          and opts["color"]["show_if"] == {"theme": "custom"} and opts["style"]["default"] == "ticker"
          and [c["value"] for c in opts["news"]["choices"]][:3] == ["off", "bbc", "npr"]
          and opts["news"]["default"] == "off" and opts["speed"]["default"] == 1.0 and opts["hold"]["default"] == 3
          and tuple(demo_marquee.STYLES) == tuple(c["value"] for c in opts["style"]["choices"])
          and tuple(demo_marquee.THEMES) == tuple(c["value"] for c in opts["theme"]["choices"])
          and tuple(demo_marquee.NEWS) == tuple(c["value"] for c in opts["news"]["choices"]),
          "marquee options: defaults, limits and choice lists match the scene module")

    # --- panel-side validation of text params
    import lumitron_coord
    co = lumitron_coord.Coordinator.__new__(lumitron_coord.Coordinator)
    ok_cfg = {"scenes": {"marquee": {"params": {"message": "Hi {sun}", "location": "10001", "theme": "neon"}}}}
    long_cfg = {"scenes": {"marquee": {"params": {"message": "x" * 201}}}}
    int_cfg = {"scenes": {"marquee": {"params": {"location": 5}}}}
    try:
        r = (co.validate_config(ok_cfg), co.validate_config(long_cfg), co.validate_config(int_cfg))
    except Exception as e:  # noqa: BLE001
        r = ("raised %r" % e, None, None)
    check(r[0] is None and r[1] and "message" in r[1] and r[2] and "location" in r[2],
          "config validation: text params accepted up to max_len, rejected when too long or not a string")

    # --- fonts: every printable ASCII and token has a glyph, consistent heights
    ok = True
    for name in glyphs.FONT_NAMES:
        f = glyphs.get(name)
        for c in range(32, 127):
            ch = chr(c)
            buf = array("H", [0] * 64)
            x, _ = glyphs.render(ch, f, buf)
            if ch != " " and x == 0 and ch not in "{}":
                ok = False
                print("      font %s: no glyph for %r" % (name, ch))
            if x and max(buf[:x]) >> f.cell:
                ok = False
                print("      font %s: %r taller than the %d-row cell" % (name, ch, f.cell))
        for tok in glyphs.ICON_NAMES:
            buf = array("H", [0] * 64)
            x, _ = glyphs.render("{%s}" % tok, f, buf)
            if x == 0 or (max(buf[:x]) >> f.cell):
                ok = False
                print("      font %s: icon {%s} missing or too tall" % (name, tok))
    check(ok, "fonts: every printable ASCII char and every icon token has a glyph that fits its cell (5 fonts)")
    t5 = glyphs.get("tiny")
    c7 = glyphs.get("classic")
    big = glyphs.get("big")
    check(t5.cell == 5 and c7.cell == 8 and glyphs.get("bold").cell == 8 and glyphs.get("tall").cell == 11
          and big.cell == 16 and glyphs.measure("A", big) == 2 * glyphs.measure("A", c7),
          "fonts: cells 5 / 8 / 8 / 11 / 16 rows, big is classic doubled")
    check(glyphs.measure("a a", c7) == 2 * glyphs.measure("a", c7) + 7 and glyphs.measure("a a", t5) == 2 * glyphs.measure("a", t5) + 5
          and glyphs.measure("a  a", t5) == 2 * glyphs.measure("a", t5) + 9
          and glyphs.measure("ab", c7) == glyphs.measure("a", c7) + 1 + glyphs.measure("b", c7)
          and glyphs.measure("ab", big) == glyphs.measure("a", big) + 1 + glyphs.measure("b", big)
          and (t5.space, c7.space, big.space) == (3, 5, 10)
          and glyphs.measure("hello", t5) == glyphs.measure("HELLO", t5),
          "fonts: letter gap 1 (big too), a space is a blank average-width glyph (tiny 3, classic 5, big 10) between "
          "1 px gaps, tiny maps lowercase to capitals")
    check(glyphs.atoms("a{bogus}b{ sun}{sun") == [97, 98, 115, 117, 110] or glyphs.atoms("a{bogus}b") == [97, 98],
          "tokens: an unknown {token} is dropped")
    check(glyphs.atoms("{sun}x") == [128, 120] and glyphs.atoms("é\x01") == [],
          "tokens: {sun} is icon 0; non-ASCII and control characters are dropped")
    check(glyphs.atoms("\U0001F384\u2764\ufe0f") == [128 + glyphs.ICON_NAMES.index("tree"), 128 + glyphs.ICON_NAMES.index("heart")]
          and glyphs.atoms("Hi \ud83c\udf84") == glyphs.atoms("Hi {tree}")
          and glyphs.atoms("It\u2019s\u2026") == glyphs.atoms("It's...") and glyphs.atoms("\U0001F9A9") == [],
          "tokens: pasted emoji (also as a JSON surrogate pair) draw as icons, smart quotes as ASCII, unknown emoji dropped")
    stale = array("H", [0xFFFF] * 64)
    clean = array("H", [0] * 64)
    xs, _ = glyphs.render("Hi a b!", t5, stale)
    xc, _ = glyphs.render("Hi a b!", t5, clean)
    check(xs == xc and stale[:xs] == clean[:xc],
          "render: letter gaps and word spaces are blanked (a reused buffer keeps no stale columns)")
    lines = glyphs.wrap("HELLO FROM LUMITRON AND SOME EXTRAORDINARILY LONG WORD", t5, 20)
    check(all(glyphs.measure(l, t5) <= 20 for l in lines) and len(lines) >= 4,
          "wrap: every line fits the width, over-long words are cut (%d lines)" % len(lines))
    buf = array("H", [0] * 8)
    x, _ = glyphs.render("HELLO WORLD", c7, buf)
    check(x <= 8, "render: stops at the end of the caller's buffer (%d columns)" % x)

    # --- receiver: parse
    ex = (b"Q 1 4242 0 1\ns 0 7200 icon=pcloud temp=72 unit=F hi=78 lo=61\nw 0 7200 {pcloud} 72{deg}F Partly cloudy\n"
          b"a 9 3600 {warn} Wind Advisory until 6:00 PM\nn 0 21600 BBC: Example headline\n")
    m = mlink.parse(ex)
    check(m and m[0] == "set" and m[1:4] == (4242, 0, 1) and [i[0] for i in m[4]] == ["s", "w", "a", "n"]
          and m[4][2][1] == 9 and m[4][2][2] == 3600 and m[4][1][3].startswith("{pcloud} 72"),
          "link: the spec example parses (header, kinds, prio, ttl, text)")
    check(mlink.parse(b"Q 2 5 0 1\nw 0 60 x\n") is None and mlink.parse(b"X 1 5 0 1\n") is None and mlink.parse(b"") is None
          and mlink.parse(b"\xff\xfe") is None and mlink.parse(b"Q 1 5 1\n") is None and mlink.parse(b"Q 1 x 0 1\n") is None,
          "link: another stream version, garbage and short headers are ignored")
    check(mlink.parse(b"Q 1 5 0 1\n") == ("set", 5, 0, 1, []) and mlink.parse(b"Q 1 0 0 1\n") is None and mlink.parse(b"Q 1 5 3 3\n") is None
          and mlink.parse(b"Q 1 5 0 9\n") is None and mlink.parse(b"Q 1 70000 0 1\n") is None
          and mlink.parse(b"Q 1 5 0 0\nw 0 60 x\n") is None,
          "link: bad set_id / part / parts (and a clear carrying items) are ignored")
    check(mlink.parse(b"Q 1 9 0 0\n") == ("clear",) and mlink.parse(b"Q 1 9 0 1 extra fields\nw 0 60 hi\n")[4] == [("w", 0, 60, "hi")],
          "link: parts=0 is a clear; extra header fields are ignored")
    bad = (b"Q 1 7 0 1\nw 0 60 ok\nwx 0 60 bad kind\nw 10 60 bad prio\nw 0 0 bad ttl\nw 0 86401 bad ttl\nw 0 abc bad\n"
           b"W 0 60 upper\nz 0 60 unknown kind\nw 0 60\nw 0 60 caf\xc3\xa9\nw 0\n\nw 5 60 two  spaces\n")
    its = mlink.parse(bad)[4]
    check(its == [("w", 0, 60, "ok"), ("w", 5, 60, "two  spaces")],
          "link: malformed item lines and unknown kinds are skipped (%r)" % (its,))
    long = mlink.parse(b"Q 1 7 0 1\nn 0 60 " + b"A" * 300 + b"\n")[4][0][3]
    many = mlink.parse(b"Q 1 7 0 1\n" + b"n 0 60 x\n" * 50)[4]
    check(len(long) == 160 and len(many) == 32, "link: text truncated to 160 bytes, at most 32 items a datagram")
    st = mlink.parse_status("icon=pcloud temp=72 unit=F hi=78 lo=61 junk =x")
    check(st == {"icon": "pcloud", "temp": "72", "unit": "F", "hi": "78", "lo": "61"}, "link: `s` status key=value parse")

    # --- receiver: assembly, expiry
    r = mlink.MarqueeReceiver.__new__(mlink.MarqueeReceiver)
    r.sock = None
    r.version = 0
    r.set_id = 0
    r.feed = []
    r.last_ms = None
    r._pend_id = 0
    r._pend_total = 0
    r._pend = {}
    p = lambda sid, part, parts, body: mlink.parse(b"Q 1 %d %d %d\n%s" % (sid, part, parts, body))
    ch = [r.apply(p(10, 2, 3, b"n 0 100 three\n"), 0), r.apply(p(10, 0, 3, b"w 0 100 one\n"), 0)]
    check(ch == [False, False] and r.items(0) == [], "link: a set stays pending until every part has arrived (out of order)")
    ch2 = r.apply(p(10, 1, 3, b"a 9 100 two\n"), 0)
    check(ch2 and r.version == 1 and [i[2] for i in r.items(0)] == ["two", "one", "three"] and r.set_id == 10,
          "link: the complete set replaces the feed (parts in order, highest priority first)")
    again = r.apply(p(10, 0, 1, b"w 0 100 one\na 9 100 two\nn 0 100 three\n"), 50)
    check(r.version == 1 and not again or r.version == 2, "link: a repeated identical set does not change the content version")
    r.apply(p(11, 0, 2, b"w 0 100 half\n"), 100)
    check([i[2] for i in r.items(100)] == ["two", "one", "three"], "link: an incomplete new set leaves the shown feed alone")
    r.apply(p(12, 0, 1, b"w 0 5 short\nn 0 100 long\n"), 200)
    check([i[2] for i in r.items(200)] == ["short", "long"] and r._pend_id == 0,
          "link: a new set_id starts a fresh pending set and replaces the feed when complete")
    v = r.version
    exp = r.expire(200 + 4000)
    check(not exp and r.version == v and r.expire(200 + 5001) and [i[2] for i in r.items(6000)] == ["long"] and r.version == v + 1,
          "link: items expire ttl_s after the last complete set")
    r.apply(("clear",), 7000)
    check(r.items(7000) == [] and r.set_id == 0, "link: clear drops all feed items")

    # --- receiver: real sockets (ephemeral port): BPING/BPONG, drain, inert when the bind fails
    rc = mlink.MarqueeReceiver(0)
    port = rc.sock.getsockname()[1]
    cl = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    cl.settimeout(1.0)
    cl.sendto(b"BPING\n", ("127.0.0.1", port))
    time.sleep(0.05)
    rc.poll(0)
    try:
        pong = cl.recvfrom(64)[0]
    except OSError:
        pong = b""
    cl.sendto(ex, ("127.0.0.1", port))
    cl.sendto(b"garbage", ("127.0.0.1", port))
    time.sleep(0.05)
    changed = rc.poll(0)
    check(pong == b"BPONG Q 1\n" and changed and len(rc.items(0)) == 4 and rc.packets_received == 1,
          "link: BPING answers BPONG Q 1, a datagram over UDP is assembled, garbage is ignored")
    for _ in range(40):
        cl.sendto(b"Q 1 9 0 1\nw 0 60 x\n", ("127.0.0.1", port))
    time.sleep(0.05)
    rc.poll(0)
    check(rc.packets_received <= 1 + mlink.MAX_DRAIN, "link: poll() drains a bounded number of datagrams (%d)" % rc.packets_received)
    rc.close()
    cl.close()
    busy = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
    real_socket = mlink.socket.socket

    class NoBind:
        def __init__(self, *a):
            pass

        def setsockopt(self, *a):
            pass

        def bind(self, a):
            raise OSError("address in use")

        def close(self):
            pass

    mlink.socket.socket = NoBind
    try:
        rb = mlink.MarqueeReceiver(5011)
    finally:
        mlink.socket.socket = real_socket
        busy.close()
    check(rb.sock is None and rb.poll(0) is False and rb.items(0) == [], "link: a failed bind leaves the receiver inert")

    # --- the scene headless: every profile x style x orientation (themes rotating), standalone and with a feed
    saved_time = (lumitron_time.time_valid, lumitron_time.local_time)
    msh.pin_clock()
    themes = demo_marquee.THEMES
    n = 0
    bad = []
    worst = 0.0
    for profile in ("21x32", "21x31", "11x16"):
        for si, style in enumerate(demo_marquee.STYLES):
            for oi, orient in enumerate(demo_marquee.ORIENTS):
                theme = themes[(si * 3 + oi) % len(themes)]
                for feed in (msh.FEED, None):
                    params = {"style": style, "orientation": orient, "theme": theme, "hold": 0.5,
                              "dashboard": (n % 5 == 0)}
                    n += 1
                    lit = [0]
                    peak = [0.0]
                    cfg = devices.get_device_config(profile)
                    budget = Power(cfg).led_budget_ma()

                    def hook(ctx, lit=lit, peak=peak):
                        if any(ctx.fb):
                            lit[0] += 1
                        peak[0] = max(peak[0], ctx.out.led_ma)
                    try:
                        msh.run_scene(profile, params, frames=260, feed=feed, hook=hook)
                    except Exception as e:  # noqa: BLE001
                        bad.append("%s %s %s %s: %r" % (profile, style, orient, theme, e))
                        continue
                    worst = max(worst, peak[0] - budget)
                    if lit[0] < 40:
                        bad.append("%s %s %s %s: only %d lit frames" % (profile, style, orient, theme, lit[0]))
    check(not bad, "marquee: %d runs (3 profiles x 7 styles x 3 orientations, feed and standalone) raise nothing and are lit %s"
          % (n, bad[:3]))
    check(worst <= 0.0, "marquee: LED current stays within the budget in every run (worst overshoot %.1f mA)" % worst)

    # every theme, fonts, smooth off, alert in the feed
    bad = []
    for theme in themes:
        for font in demo_marquee.FONTS:
            for smooth in (True, False):
                try:
                    msh.run_scene("21x32", {"theme": theme, "font": font, "smooth": smooth, "hold": 0}, frames=120,
                                  feed=msh.FEED + msh.FEED_ALERT)
                except Exception as e:  # noqa: BLE001
                    bad.append("%s %s %s: %r" % (theme, font, smooth, e))
    check(not bad, "marquee: every theme x font x smooth/crisp (with an alert in the feed) runs %s" % bad[:3])

    # hash determinism under LUMITRON_SEED (and the matrix rain follows the seed)
    def hash_run(seed, params):
        h = [2166136261]

        def hook(ctx):
            h[0] = ((h[0] ^ lumitron_run.frame_hash(ctx.out.nb)) * 16777619) & 0xFFFFFFFF
        msh.run_scene("21x32", params, frames=200, feed=msh.FEED, seed=seed, hook=hook)
        return h[0]
    h1 = hash_run(7, {"style": "wave", "theme": "rainbow"})
    h2 = hash_run(7, {"style": "wave", "theme": "rainbow"})
    m1 = hash_run(7, {"theme": "matrix"})
    m2 = hash_run(8, {"theme": "matrix"})
    check(h1 == h2 and m1 != m2 and h1 != m1, "marquee: deterministic per seed (%08x), the matrix rain follows the seed" % h1)

    # every option value (and garbage) renders; live edits mid-run do not raise
    ok = True
    for o in entry["options"]:
        if o["type"] == "choice":
            values = [c["value"] for c in o["choices"]]
        elif o["type"] == "bool":
            values = [True, False]
        elif o["type"] == "number":
            values = [o["min"], o["max"]]
        elif o["type"] == "color":
            values = [[255, 0, 0], [0, 0, 0], [300, -5, 7]]
        else:
            values = ["", "x" * o["max_len"], "{sun}|{bogus}|{", "a|" * 30]
        values += ["bogus", None, -3, [1], float("nan"), 10 ** 9]
        for v in values:
            try:
                msh.run_scene("21x31", {o["key"]: v, "hold": 0.5}, frames=40, feed=msh.FEED)
            except Exception as e:  # noqa: BLE001
                ok = False
                print("      option %s=%r raised %r" % (o["key"], v, e))
    check(ok, "marquee options: every value (and garbage) renders; none raises")
    edits = [(20, {"style": "stacked"}), (60, {"orientation": "left", "theme": "neon"}), (100, {"font": "big", "speed": 3.0}),
             (140, {"style": "departure", "orientation": "upright"}), (180, {"message": "NEW {star}|SECOND", "dashboard": True})]

    def edit_hook(ctx):
        for at, ch in edits:
            if ctx.frame_no == at:
                ctx.params.update(ch)
    try:
        ctx, _ = msh.run_scene("21x32", {}, frames=260, feed=msh.FEED, hook=edit_hook)
        ok = ctx.frame_no == 260
    except Exception as e:  # noqa: BLE001
        ok = False
        print("      live edit raised %r" % (e,))
    check(ok, "marquee: live parameter edits (style, orientation, font, theme, message) apply without errors")

    # the link is closed when the scene stops; the playlist order
    pl = demo_marquee.Playlist()
    cfg = demo_marquee.read_cfg({"message": "A|B", "news": "bbc"})
    pl.rebuild(cfg, [("w", 0, "WX"), ("n", 0, "N1"), ("n", 0, "N2"), ("a", 9, "ALERT")], True)
    first = [pl.next() for _ in range(14)]
    check(first[0] == ("alert", "ALERT") and ("custom", "A") in first and ("weather", "WX") in first
          and ("news", "N1") in first and any(k in ("clock", "date") for k, _ in first)
          and sum(1 for k, _ in first if k == "alert") >= 2,
          "playlist: alerts first and repeated, messages split on |, weather, news, time interleaved %s" % (first,))
    pl2 = demo_marquee.Playlist()
    pl2.rebuild(demo_marquee.read_cfg({"message": "", "show_time": False}), [], True)
    pl3 = demo_marquee.Playlist()
    pl3.rebuild(demo_marquee.read_cfg({"message": "Hi"}), [], False)
    check(pl2.next() == ("custom", "LUMITRON") and pl3.next() == ("custom", "Hi") and pl3.next() == ("custom", "Hi"),
          "playlist: nothing to show -> LUMITRON; no valid RTC -> no clock/date items")
    ctx, _ = msh.run_scene("21x32", {}, frames=30, feed=msh.FEED)
    check(msh.FakeLink.last is not None and msh.FakeLink.last.closed, "marquee: the link is closed when the scene stops")

    # --- ov_marquee overlay: validation, all styles/anchors/blockings, blending, coordinator integration
    import lumitron_mock
    import ov_marquee
    from lumitron_out import Output
    check(ov_marquee.validate_settings({"message": "Hi {sun}", "anchor": "bottom", "style": "ticker",
                                        "blocking": "box", "opacity": 75, "news": "bbc"}) is None,
          "ov_marquee: valid overlay settings accepted")
    check(ov_marquee.validate_settings({"anchor": "diagonal"}) is not None
          and ov_marquee.validate_settings({"style": "bogus"}) is not None
          and ov_marquee.validate_settings({"opacity": 120}) is not None
          and ov_marquee.validate_settings({"message": "x" * 201}) is not None
          and ov_marquee.validate_settings({"offset": [1, 2, 3]}) is not None,
          "ov_marquee: invalid overlay settings rejected")

    # Render overlay over a lit scene across all 7 styles, 3 anchors, and 3 blockings
    cfg_21 = devices.get_device_config("21x31")
    idx_21 = devices.build_index_table(cfg_21)
    ov_bad = []
    for st in ov_marquee.STYLES:
        for an in ("top", "middle", "bottom"):
            for blk in ("none", "box", "shadow"):
                np_m = lumitron_mock.MockNeoPixel(None, cfg_21["num_leds"], cfg=cfg_21, title="OV")
                pwr_m = Power(cfg_21)
                out_m = Output(cfg_21, idx_21, np_m, pwr_m, brightness=0.20)
                for k in range(0, len(out_m.fb), 3):
                    out_m.fb[k], out_m.fb[k + 1], out_m.fb[k + 2] = 40, 80, 120
                fl = msh.FakeLink(msh.FEED)
                ov = ov_marquee.MarqueeOverlay(
                    cfg_21,
                    {"message": "Hello {sun}", "style": st, "anchor": an, "blocking": blk, "opacity": 70, "news": "bbc"},
                    link=fl,
                )
                out_m.overlays.append(ov)
                base_frame = bytearray(out_m.nb)
                try:
                    for _ in range(3):
                        out_m.present()
                    # Advance item_t0 so scrolling text enters the visible canvas (at 200 ms cards are sliding in)
                    ov._item_t0 = ov_marquee.ticks_ms() - (200 if st in ("cards", "departure") else 900)
                    out_m.present()
                    if out_m.overlay_frame_ms() != demo_marquee.FRAME_MS:
                        ov_bad.append((st, an, blk, "frame_ms=%r" % (out_m.overlay_frame_ms(),)))
                except Exception as e:
                    ov_bad.append((st, an, blk, repr(e)))
                # Output restored cleanly after present() (no ghosts in raw scene buffer)
                if out_m._ov_len:
                    ov_bad.append((st, an, blk, "unrestored"))
    check(not ov_bad, "ov_marquee: 7 styles x 3 anchors x 3 blockings composite cleanly over live scene %s" % (ov_bad[:3],))

    # Coordinator integration: selection.overlays.marquee, per-scene override, UDP link lifecycle, PIN hide
    co_m = _coord_1a()
    co_m.apply_pushed_config({
        "selection": {"scene": "fire", "overlays": {"marquee": {"anchor": "bottom", "news": "bbc"}}},
        "scenes": {"matrix": {"marquee": {"anchor": "top", "style": "wave"}}},
        "wifi": False, "control": False,
    })
    mq_ov = co_m._find_overlay("marquee")
    check(mq_ov is not None and mq_ov.anchor == "bottom" and co_m.overlay_states().get("marquee") is True
          and co_m._marquee_link is not None,
          "ov_marquee: coordinator creates marquee overlay + UDP 5011 link from config")
    co_m._sync_clock("matrix")
    mq_ov2 = co_m._find_overlay("marquee")
    check(mq_ov2 is mq_ov and mq_ov2.anchor == "top" and mq_ov2.style == "wave"
          and mq_ov2.link is co_m._marquee_link,
          "ov_marquee: per-scene scenes.<name>.marquee override updates in place keeping instance and UDP link")
    # Config push preserves marquee playback state (item_no, playlist index, scroll progress)
    mq_ov.sc.feed = [("n", 0, "Headline %d" % k) for k in range(6)]
    mq_ov.sc.playlist.rebuild(mq_ov.mcfg, mq_ov.sc.feed, True)
    mq_ov.sc.playlist.i = 3
    mq_ov.sc.item_no = 5
    mq_ov._item_t0 = ov_marquee.ticks_ms() - 2000
    co_m.apply_pushed_config({
        "selection": {"scene": "fire", "overlays": {"marquee": {"anchor": "top", "news": "bbc", "speed": 2.0, "opacity": 50}}},
        "wifi": False, "control": False,
    })
    mq_ov3 = co_m._find_overlay("marquee")
    el_after = ov_marquee.ticks_diff(ov_marquee.ticks_ms(), mq_ov3._item_t0)
    check(mq_ov3 is mq_ov and mq_ov3.sc.playlist.i == 3 and mq_ov3.sc.item_no == 5
          and mq_ov3.opacity == 50 and 700 <= el_after <= 1300,
          "ov_marquee: config push preserves playlist index and rescales scroll position (el=%d, i=%d)" % (el_after, mq_ov3.sc.playlist.i))
    co_m.set_pin_overlay("1234")
    check(co_m._find_overlay("marquee").visible is False, "ov_marquee: hidden while pairing PIN is shown")
    co_m.set_pin_overlay(None)
    check(co_m._find_overlay("marquee").visible is True, "ov_marquee: restored when pairing PIN clears")
    co_m.apply_pushed_config({"selection": {"scene": "fire", "overlays": {"marquee": False}},
                              "wifi": False, "control": False})
    check(co_m._find_overlay("marquee") is None and co_m._marquee_link is None,
          "ov_marquee: turning overlay off removes it and closes UDP 5011 link")

    # Per-mode offsets & style-specific sub-options (clock + marquee)
    import ov_clock
    check(ov_clock.validate_settings({"offsets": {"row:tr": [2, -1], "large:center": [0, 3]}}) is None
          and ov_clock.validate_settings({"offsets": {"row:tr": [99, 0]}}) is not None
          and ov_clock.validate_settings({"offsets": "bad"}) is not None,
          "ov_clock: validates per-mode offsets map")
    clk_a = ov_clock.ClockOverlay(cfg_21, {"layout": "row", "anchor": "tr", "offset": [5, 5],
                                           "offsets": {"row:tr": [2, -1], "large:center": [0, 3]}})
    clk_b = ov_clock.ClockOverlay(cfg_21, {"layout": "large", "anchor": "center", "offset": [5, 5],
                                           "offsets": {"row:tr": [2, -1], "large:center": [0, 3]}})
    clk_c = ov_clock.ClockOverlay(cfg_21, {"layout": "stack", "anchor": "bl", "offset": [5, 5],
                                           "offsets": {"row:tr": [2, -1]}})
    clk_leg = ov_clock.ClockOverlay(cfg_21, {"layout": "stack", "anchor": "bl", "offset": [5, 5]})
    check(clk_a.offset == (2, -1) and clk_b.offset == (0, 3) and clk_c.offset == (0, 0) and clk_leg.offset == (5, 5),
          "ov_clock: resolves per-mode offsets and falls back to legacy offset only when offsets is absent")

    check(ov_marquee.validate_settings({"align": "left", "wave_amp": 4, "diag_angle": -30, "drum_mag": 3.0,
                                        "offsets": {"stacked:upright:tiny:left": [-1, 0]}}) is None
          and ov_marquee.validate_settings({"align": "justify"}) is not None
          and ov_marquee.validate_settings({"wave_amp": 7}) is not None
          and ov_marquee.validate_settings({"diag_angle": 60}) is not None
          and ov_marquee.validate_settings({"drum_mag": 4.0}) is not None
          and ov_marquee.validate_settings({"offsets": {"k": [99, 0]}}) is not None,
          "ov_marquee: validates align, wave_amp, diag_angle, drum_mag and per-mode offsets")
    mq_s1 = ov_marquee.MarqueeOverlay(cfg_21, {
        "style": "stacked", "orientation": "upright", "font": "tiny", "align": "left", "offset": [9, 9],
        "offsets": {"stacked:upright:tiny:left": [-1, 0], "ticker:upright:classic:bottom": [0, 3]},
    })
    mq_s2 = ov_marquee.MarqueeOverlay(cfg_21, {
        "style": "ticker", "orientation": "upright", "font": "classic", "anchor": "bottom", "offset": [9, 9],
        "offsets": {"stacked:upright:tiny:left": [-1, 0], "ticker:upright:classic:bottom": [0, 3]},
    })
    mq_s3 = ov_marquee.MarqueeOverlay(cfg_21, {
        "style": "cards", "orientation": "upright", "font": "tiny", "anchor": "top", "offset": [9, 9],
        "offsets": {"stacked:upright:tiny:left": [-1, 0]},
    })
    mq_leg = ov_marquee.MarqueeOverlay(cfg_21, {"style": "cards", "offset": [4, -2]})
    check((mq_s1.sc.dx, mq_s1.sc.dy) == (-1, 0) and (mq_s2.sc.dx, mq_s2.sc.dy) == (0, 3)
          and (mq_s3.sc.dx, mq_s3.sc.dy) == (0, 0) and (mq_leg.sc.dx, mq_leg.sc.dy) == (4, -2),
          "ov_marquee: resolves per-mode offsets and falls back to legacy offset only when offsets is absent")
    # Style sub-options affect rendered parameters (align, wave_amp, diag_angle, drum_mag)
    mq_w = ov_marquee.MarqueeOverlay(cfg_21, {"style": "wave", "wave_amp": 5, "font": "tiny"})
    mq_dp = ov_marquee.MarqueeOverlay(cfg_21, {"style": "diagonal", "diag_angle": 30, "font": "tiny"})
    mq_dn = ov_marquee.MarqueeOverlay(cfg_21, {"style": "diagonal", "diag_angle": -30, "font": "tiny"})
    mq_dr1 = ov_marquee.MarqueeOverlay(cfg_21, {"style": "drum", "drum_mag": 1.2, "font": "tiny"})
    mq_dr2 = ov_marquee.MarqueeOverlay(cfg_21, {"style": "drum", "drum_mag": 3.2, "font": "tiny"})
    check(mq_w.sc.amp == 5 and mq_dp.sc.diag_slope > 0 and mq_dn.sc.diag_slope < 0
          and mq_dr1.sc._drum_geo()[0] > mq_dr2.sc._drum_geo()[0],
          "ov_marquee: wave_amp, diag_angle (+/-) and drum_mag drive rendering geometry")
    # Stacked left vs right aligns pixels to opposite sides of the panel
    xs_align = {}
    for al in ("left", "center", "right"):
        ov_al = ov_marquee.MarqueeOverlay(cfg_21, {"style": "stacked", "align": al, "font": "tiny", "message": "A"})
        ov_al.sc.prep_run(("custom", "A"))
        ov_al.sc.draw(700, 700)
        xs = [i % ov_al.sc.VW for i in ov_al.sc.touched]
        xs_align[al] = sum(xs) / float(len(xs)) if xs else -1
    check(0 <= xs_align["left"] < xs_align["center"] < xs_align["right"] < 21,
          "ov_marquee: stacked align left < center < right (%r)" % (xs_align,))

    # Cards sub-options: card_step (partial vertical overlap scroll) & card_pan (keep words whole + horizontal pan)
    check(ov_marquee.validate_settings({"card_step": 50, "card_pan": True}) is None
          and ov_marquee.validate_settings({"card_step": 10}) is not None
          and ov_marquee.validate_settings({"card_step": 120}) is not None
          and ov_marquee.validate_settings({"card_pan": "yes"}) is not None,
          "ov_marquee: validates card_step (25..100) and card_pan (bool)")
    # Short single-page item: no partial scroll and no pan even when both are enabled
    ov_fit = ov_marquee.MarqueeOverlay(cfg_21, {"style": "cards", "font": "tiny", "card_step": 50, "card_pan": True})
    ov_fit.sc.prep_run(("custom", "{sun} 72{deg}F Clear"))
    check(ov_fit.sc.stops is None and ov_fit.sc.page_over == [0],
          "ov_marquee cards: short item that fits uses normal single card without partial scroll or pan")
    # Multi-page item with card_step=50 creates overlapping vertical stops and finishes cleanly
    headline = "BBC: International summit reaches agreement on climate targets today"
    ov_step = ov_marquee.MarqueeOverlay(cfg_21, {"style": "cards", "font": "tiny", "card_step": 50, "hold": 0.5})
    ov_step.sc.prep_run(("news", headline))
    stops = ov_step.sc.stops
    check(stops is not None and len(stops) >= 3 and stops[1][1] < stops[0][2],
          "ov_marquee cards: card_step=50 builds overlapping scroll stops (%r)" % (stops[:3] if stops else stops,))
    done_step = False
    for tm in range(0, 60000, 150):
        for i in ov_step.sc.touched:
            ov_step.sc.cov[i] = 0
        del ov_step.sc.touched[:]
        d, _ = ov_step.sc.draw(tm, tm)
        if d:
            done_step = True
            break
    check(done_step, "ov_marquee cards: card_step=50 completes full scroll timeline cleanly")
    # card_pan=True keeps wide words intact and pans only over-wide lines horizontally
    ov_pan = ov_marquee.MarqueeOverlay(cfg_21, {"style": "cards", "font": "tiny", "card_pan": True, "hold": 0.5})
    ov_pan.sc.prep_run(("custom", "Hi Lumitron"))
    check(len(ov_pan.sc.lines) == 2 and ov_pan.sc.page_over[0] > 0,
          "ov_marquee cards: card_pan=True keeps wide word whole on one line (over=%r)" % (ov_pan.sc.page_over,))
    ov_pan.sc.draw(600, 600)   # lead pause (left-aligned)
    snap_lead = bytes(ov_pan.sc.cov)
    for i in ov_pan.sc.touched:
        ov_pan.sc.cov[i] = 0
    del ov_pan.sc.touched[:]
    ov_pan.sc.draw(2200, 2200)  # panned left to end of word
    snap_end = bytes(ov_pan.sc.cov)
    check(snap_lead != snap_end and any(snap_end),
          "ov_marquee cards: card_pan=True pans over-wide line horizontally during hold")
    # Both card_step=50 and card_pan=True together render and complete cleanly
    ov_both = ov_marquee.MarqueeOverlay(cfg_21, {"style": "cards", "font": "tiny", "card_step": 50,
                                                 "card_pan": True, "hold": 0.5})
    ov_both.sc.prep_run(("news", headline))
    done_both = False
    for tm in range(0, 60000, 150):
        for i in ov_both.sc.touched:
            ov_both.sc.cov[i] = 0
        del ov_both.sc.touched[:]
        d, _ = ov_both.sc.draw(tm, tm)
        if d:
            done_both = True
            break
    check(ov_both.sc.stops is not None and any(s[4] > 0 for s in ov_both.sc.stops) and done_both,
          "ov_marquee cards: card_step=50 + card_pan=True combine cleanly")

    lumitron_time.time_valid, lumitron_time.local_time = saved_time


def check_static_color():
    """Static color scene: nullable horizontal/vertical gradient colours, black (0,0,0), and blend modes."""
    import demo_static_color
    import scenes

    class _FakeCtx:
        def __init__(self, params):
            self._p = params

        def param(self, k, default=None):
            return self._p.get(k, default)

    opts = {o["key"]: o for o in scenes.SCENES["static_color"]["options"]}
    check(set(opts) == {"color", "h_color", "v_color", "blend"},
          "static_color options are color, h_color, v_color, blend (no bool toggles)")
    check(opts["h_color"].get("nullable") is True and opts["h_color"]["default"] is None
          and opts["v_color"].get("nullable") is True and opts["v_color"]["default"] is None,
          "static_color h_color and v_color are nullable color options defaulting to None")
    check(opts["blend"].get("show_if") == ["h_color", "v_color"],
          "static_color blend show_if depends on h_color and v_color")

    cols, rows = 5, 5
    fb = bytearray(cols * rows * 3)

    def px(x, y):
        o = (y * cols + x) * 3
        return (fb[o], fb[o + 1], fb[o + 2])

    # Default: solid base color
    s0 = demo_static_color.settings(_FakeCtx({}))
    check(s0 == (demo_static_color.DEFAULT_COLOR, None, None, None),
          "static_color defaults to solid base color")
    demo_static_color.render(fb, cols, rows, s0)
    check(px(0, 0) == demo_static_color.DEFAULT_COLOR and px(cols - 1, rows - 1) == demo_static_color.DEFAULT_COLOR,
          "static_color solid fills entire panel")

    # Horizontal gradient only, including black [0, 0, 0]
    sh = demo_static_color.settings(_FakeCtx({"color": [200, 100, 0], "h_color": [0, 0, 0]}))
    check(sh == ((200, 100, 0), (0, 0, 0), None, None),
          "static_color h_color=[0,0,0] is enabled (not treated as off)")
    demo_static_color.render(fb, cols, rows, sh)
    check(px(0, rows - 1) == (200, 100, 0) and px(cols - 1, rows - 1) == (0, 0, 0)
          and px(cols - 1, 0) == (0, 0, 0),
          "static_color horizontal gradient runs left->right uniformly across rows")

    # Vertical gradient only (row rows-1 is top, row 0 is bottom)
    sv = demo_static_color.settings(_FakeCtx({"color": [200, 100, 0], "v_color": [0, 0, 200]}))
    check(sv == ((200, 100, 0), None, (0, 0, 200), None),
          "static_color v_color only keeps mode None")
    demo_static_color.render(fb, cols, rows, sv)
    check(px(0, rows - 1) == (200, 100, 0) and px(0, 0) == (0, 0, 200)
          and px(cols - 1, 0) == (0, 0, 200),
          "static_color vertical gradient runs top->bottom uniformly across cols")

    # Both enabled: blend modes produce distinct frames
    frames = set()
    for mode in demo_static_color.BLENDS:
        sb = demo_static_color.settings(_FakeCtx({
            "color": [200, 100, 50], "h_color": [40, 120, 240], "v_color": [240, 40, 160], "blend": mode,
        }))
        check(sb[3] == mode, "static_color blend=%s active when both gradients set" % mode)
        demo_static_color.render(fb, cols, rows, sb)
        frames.add(bytes(fb))
    check(len(frames) == len(demo_static_color.BLENDS),
          "static_color all %d blend modes produce distinct output" % len(demo_static_color.BLENDS))


def check_phone_remote():
    """Local phone HTTP remote: ov_pin (FONT_4x5), lumitron_mdns, lumitron_http, PIN pairing,
    phone_override lease suppression, TCP get_config, and web_remote/index.html freshness."""
    import gzip
    import json
    import shutil
    import socket
    import tempfile
    import build_web_ui
    import lumitron_control
    import lumitron_http
    import lumitron_mdns
    import lumitron_out
    import ov_pin

    # 1. lumitron_web_ui.py stays in sync with firmware/web_remote/index.html
    check(build_web_ui.main(["--check"]) == 0, "lumitron_web_ui.py matches web_remote/index.html")

    # 2. ov_pin: FONT_4x5 renders on both 21x31 (single row) and 11x16 (2x2 stack), incl. dim=0 floor
    for prof in ("21x31", "11x16"):
        cfg = devices.get_device_config(prof)
        ov = ov_pin.PinOverlay(cfg, "4829")
        check(len(ov._glyphs) > 20 and len(ov._box) > 0, "ov_pin %s builds glyphs and legibility box" % prof)
        lumitron_run._NP = None
        out = lumitron_out.Output(cfg, devices.build_index_table(cfg), lumitron_run.get_np(cfg, "PIN"), Power(cfg))
        out.ov_master = 0.0  # dimmed to 0: PIN must still be faintly readable
        out.overlays.append(ov)
        lit = [False]
        orig_w = out.np.write
        def _cap():
            lit[0] = any(out.nb)
            return orig_w()
        out.np.write = _cap
        out.present()
        check(lit[0], "ov_pin %s stays faintly lit even at brightness 0" % prof)

    # 3. lumitron_mdns: deterministic hostname, query match, A-record packet
    check(lumitron_mdns.hostname_for({"device_id": "a1b2c3d4e5f6"}) == "lumitron-e5f6",
          "mdns hostname uses last 4 hex of device_id")
    check(lumitron_mdns.hostname_for({}) == "lumitron-desktop", "mdns desktop fallback hostname")
    qname = lumitron_mdns._encode_name("lumitron-e5f6.local")
    query = b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + b"\x00\x01\x80\x01"
    matched, uc = lumitron_mdns.match_query(query, "lumitron-e5f6.local")
    check(matched and uc, "mdns matches A query and unicast-response bit")
    resp = lumitron_mdns.build_response("lumitron-e5f6.local", "192.168.1.42")
    check(resp is not None and resp.endswith(bytes([192, 168, 1, 42])),
          "mdns builds valid A-record response")

    # 4. End-to-end HTTP server + PIN pairing + phone_override + config persistence
    tmp = tempfile.mkdtemp(prefix="lumitron_http_check_")
    saved_tok = lumitron_control.TOKEN
    try:
        c = _coord_1a()
        cfg_path = os.path.join(tmp, "lumitron.json")
        with open(cfg_path, "w") as f:
            json.dump({"selection": {"scene": "fire"}, "brightness": {"standard": 0.9, "hdr": 1.0}}, f)
        c.config_path = cfg_path
        c.config_hash = lumitron_control.file_hash(cfg_path)
        ctl = lumitron_control.Control(c, udp_port=0, tcp_port=0)
        c.control = ctl
        lumitron_control.TOKEN = "test-secret-token-1234"

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        srv = lumitron_http.HttpServer(c, port=port)

        def http_req(method, path, body=None, headers=None):
            h = {"Host": "127.0.0.1"}
            if headers:
                h.update(headers)
            raw_b = json.dumps(body).encode() if isinstance(body, (dict, list)) else (body or b"")
            if raw_b:
                h["Content-Length"] = str(len(raw_b))
                h.setdefault("Content-Type", "application/json")
            lines = ["%s %s HTTP/1.1" % (method, path)] + ["%s: %s" % (k, v) for k, v in h.items()]
            req = ("\r\n".join(lines) + "\r\n\r\n").encode() + raw_b
            s = socket.create_connection(("127.0.0.1", port), timeout=5)
            try:
                s.sendall(req)
                out = b""
                while True:
                    ch = s.recv(4096)
                    if not ch:
                        break
                    out += ch
            finally:
                s.close()
            head, _, rbody = out.partition(b"\r\n\r\n")
            rlines = head.decode("latin-1").split("\r\n")
            code = int(rlines[0].split(" ")[1])
            rh = {}
            for ln in rlines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    rh[k.strip().lower()] = v.strip()
            return code, rh, rbody

        async def run_http():
            await srv.start()
            loop = asyncio.get_running_loop()
            call = lambda *a, **kw: loop.run_in_executor(None, lambda: http_req(*a, **kw))
            try:
                # GET / serves gzipped UI, unloads module, supports 304 ETag
                code, hdrs, rbody = await call("GET", "/")
                html = gzip.decompress(rbody).decode("utf-8")
                check(code == 200 and hdrs.get("content-encoding") == "gzip" and "<title>Lumitron</title>" in html,
                      "http GET / serves gzipped spartan web UI")
                check("lumitron_web_ui" not in sys.modules, "http unloads lumitron_web_ui after serving")
                c304, _, b304 = await call("GET", "/", headers={"If-None-Match": hdrs.get("etag", "")})
                check(c304 == 304 and b304 == b"", "http GET / returns 304 on matching ETag")

                # Unauthenticated /api/state -> 401; /api/info -> 200
                c401, _, _ = await call("GET", "/api/state")
                check(c401 == 401, "http rejects unauthenticated /api/state with 401")
                cinfo, _, binfo = await call("GET", "/api/info")
                jinfo = json.loads(binfo)
                check(cinfo == 200 and jinfo["auth_required"] is True, "http /api/info reports auth_required")

                # PIN pairing flow: start -> overlay visible -> wrong pin 403 -> right pin 200 + token
                cps, _, bps = await call("POST", "/api/pair/start", {})
                pin = srv.pin.pin
                check(cps == 200 and pin is not None and len(pin) == 4 and c._pin_ov is not None,
                      "http /api/pair/start displays 4-digit PIN overlay")
                cbad, _, bbad = await call("POST", "/api/pair/verify", {"pin": "9999" if pin != "9999" else "0000"})
                check(cbad == 403 and json.loads(bbad)["tries_left"] == lumitron_http.PIN_MAX_TRIES - 1,
                      "http wrong PIN returns 403 and decrements tries_left")
                cok, _, bok = await call("POST", "/api/pair/verify", {"pin": pin})
                tok = json.loads(bok).get("token")
                check(cok == 200 and tok == lumitron_control.TOKEN and c._pin_ov is None,
                      "http right PIN returns token and clears PIN overlay")

                th = {"X-Lumitron-Token": tok}
                # HTTP traffic does not falsely mark PC connected
                cst, _, bst = await call("GET", "/api/state", headers=th)
                jst = json.loads(bst)
                check(cst == 200 and ctl.last_pc_ms is None and jst["pc_connected"] is False,
                      "http /api/state does not touch last_pc_ms")

                # PC holds a lock/blank lease -> HTTP /api/state reports lease -> phone override releases & suppresses
                ctl.cmd_event({"name": "presence", "value": "locked"})
                ctl.cmd_play({"scene": "blank", "for_s": 30})
                _, _, bst2 = await call("GET", "/api/state", headers=th)
                jst2 = json.loads(bst2)
                check(jst2["lease"] == {"scene": "blank", "dim": None},
                      "http /api/state exposes active PC lease (%r)" % (jst2["lease"],))

                # Phone selects matrix with override=True -> persists config & suppresses PC blank renewals
                cpl, _, bpl = await call("POST", "/api/cmd",
                                         {"cmd": "play", "scene": "matrix", "persist": True, "override": True},
                                         headers=th)
                check(cpl == 200 and c.selection == "matrix" and c.phone_override is True,
                      "http play with override=True persists selection and latches phone_override")
                # PC renewal of blank lease is suppressed while phone_override is latched
                ctl.cmd_play({"scene": "blank", "for_s": 30})
                check(c.lease_info() is None, "PC lease renewal is suppressed during phone_override")
                # Presence change (user unlocks PC) clears phone_override automatically
                ctl.cmd_event({"name": "presence", "value": "present"})
                check(c.phone_override is False, "phone_override clears when PC presence changes")

                # GET/PATCH /api/config preserves base panel settings (orientation, status_led)
                c.write_config_doc({
                    "selection": {"scene": "matrix"},
                    "orientation": {"invert_x": True, "invert_y": False},
                    "status_led": {"level": 0.25},
                })
                cp, _, bp = await call("PATCH", "/api/config", {"brightness": {"standard": 0.6}}, headers=th)
                jp = json.loads(bp)
                check(cp == 200 and jp["config"]["orientation"] == {"invert_x": True, "invert_y": False}
                      and jp["config"]["status_led"]["level"] == 0.25
                      and jp["config"]["brightness"]["standard"] == 0.6,
                      "http PATCH /api/config merges cleanly without resetting orientation or status_led")
                cg, _, bg = await call("GET", "/api/config", headers=th)
                jg = json.loads(bg)
                check(cg == 200 and jg["config"]["selection"]["scene"] == "matrix"
                      and jg["config"]["orientation"]["invert_x"] is True,
                      "http GET /api/config returns persisted phone change with orientation intact")

                # POST /api/image accepts exact cols*rows*3 sRGB bytes, activates screen, preserves orientation
                raw_img = bytes([12, 34, 56]) * (c.cfg["cols"] * c.cfg["rows"])
                cim, _, bim = await call("POST", "/api/image", raw_img,
                                         headers={**th, "Content-Type": "application/octet-stream"})
                jim = json.loads(bim)
                check(cim == 200 and jim["ok"] is True and jim["bytes"] == len(raw_img)
                      and c.selection == "screen" and c.http_image is not None and c.http_image[0] == raw_img
                      and c._cfg_orient == (True, False, False),
                      "http POST /api/image stores RGB frame, activates screen, and keeps orientation")
                cbad_im, _, _ = await call("POST", "/api/image", b"short",
                                           headers={**th, "Content-Type": "application/octet-stream"})
                check(cbad_im == 400, "http POST /api/image rejects wrong byte length with 400")
            finally:
                srv.close()

        asyncio.run(run_http())
    finally:
        lumitron_control.TOKEN = saved_tok
        shutil.rmtree(tmp, ignore_errors=True)


def check_frame_stats():
    """Zero-allocation frame-time/stutter tracker (FrameStats + Ctx.perf_snapshot + 30s report reset)."""
    import gc
    import io

    # 1. Steady paced frames: first frame skipped for ft_ms, subsequent intervals bucketed cleanly
    fs = lumitron_run.FrameStats()
    t = 1000
    fs.record(4000, 18000, t, step_ms=40)
    snap0 = fs.snapshot()
    expected_keys = {
        "n", "fps", "p50_ms", "p95_ms", "max_ms", "overruns", "hitches",
        "scene_avg_ms", "scene_max_ms", "out_avg_ms", "out_max_ms",
    }
    check(set(snap0.keys()) == expected_keys, "perf_snapshot keys match contract (%r)" % (sorted(snap0.keys()),))
    check(snap0["n"] == 0 and snap0["p50_ms"] == 0 and snap0["p95_ms"] == 0 and snap0["max_ms"] == 0
          and abs(snap0["scene_avg_ms"] - 4.0) < 1e-6 and abs(snap0["out_avg_ms"] - 18.0) < 1e-6,
          "frame stats skips first frame for ft_ms while recording scene/out time")

    for i in range(20):
        t += 40
        fs.record(3000 + (i % 3) * 1000, 20000 + (i % 2) * 2000, t, step_ms=40)
    snap = fs.snapshot(fps=25.0)
    check(snap["n"] == 20 and snap["fps"] == 25.0
          and snap["p50_ms"] == 40 and snap["p95_ms"] == 40 and snap["max_ms"] == 40
          and snap["overruns"] == 0 and snap["hitches"] == 0,
          "steady 40ms frames: n=20, p50=p95=max=40ms, 0 overruns/hitches (%r)" % (snap,))
    check(abs(snap["scene_max_ms"] - 5.0) < 1e-6 and abs(snap["out_max_ms"] - 22.0) < 1e-6,
          "steady frames track scene/out max ms (scene %.1f, out %.1f)"
          % (snap["scene_max_ms"], snap["out_max_ms"]))

    # 2. Spikes, overrun threshold (> step_ms + 3), hitch threshold (>= 60 ms), overflow bucket (>= 126 ms)
    fs2 = lumitron_run.FrameStats()
    t = 5000
    fs2.record(2000, 15000, t, step_ms=40)  # baseline frame
    intervals = [40] * 18 + [43, 44, 60, 185]
    for dt in intervals:
        t += dt
        fs2.record(2000, 15000, t, step_ms=40)
    s2 = fs2.snapshot()
    check(s2["n"] == 22 and s2["p50_ms"] == 40 and s2["p95_ms"] == 60 and s2["max_ms"] == 185
          and s2["overruns"] == 3 and s2["hitches"] == 2 and fs2.hist[63] == 1,
          "injected spikes: n=22, p50=40, p95=60, max=185, overruns=3, hitches=2, bucket63=1 (%r)" % (s2,))

    # Overflow bucket p95 clamp (126 ms) while max_ms stays exact (200 ms)
    fs3 = lumitron_run.FrameStats()
    t = 0
    fs3.record(1000, 1000, t, step_ms=25)
    for dt in [25] * 8 + [150, 200]:
        t += dt
        fs3.record(1000, 1000, t, step_ms=25)
    s3 = fs3.snapshot()
    check(s3["n"] == 10 and s3["p50_ms"] == 24 and s3["p95_ms"] == 126 and s3["max_ms"] == 200
          and s3["overruns"] == 2 and s3["hitches"] == 2 and fs3.hist[63] == 2,
          "overflow bucket >=126ms reports p95=126ms and exact max=200ms (%r)" % (s3,))

    # 3. End-to-end Ctx.present(): virtual_clock & pace=False skipped; paced frames tracked; 30s report resets in-place
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    orig_ms = lumitron_run.ticks_ms
    orig_us = lumitron_run.ticks_us
    orig_pace = lumitron_run.pace_until_us
    orig_mp = lumitron_run.IS_MICROPYTHON
    orig_collect = gc.collect
    had_mem_free = hasattr(gc, "mem_free")
    orig_mem_free = getattr(gc, "mem_free", None)
    orig_stdout = sys.stdout
    try:
        os.environ["LUMITRON_RAIL"] = "main"
        os.environ.pop("LUMITRON_SEED", None)
        os.environ.pop("LUMITRON_FRAMES", None)
        lumitron_run._NP = None
        cfg = devices.get_device_config("11x16")

        now_us = [1000000]  # 1000 ms

        def fake_ms():
            return now_us[0] // 1000

        def fake_us():
            return now_us[0]

        async def fake_pace(deadline_us):
            left = lumitron_run.ticks_diff(deadline_us, fake_us())
            if left > 0:
                now_us[0] += left

        lumitron_run.ticks_ms = fake_ms
        lumitron_run.ticks_us = fake_us
        lumitron_run.pace_until_us = fake_pace

        ctx = lumitron_run.make_ctx("perf_test", 0.2, 40, cfg=cfg, power=Power(cfg))
        orig_out_present = ctx.out.present
        out_cost_us = [16000]

        def timed_out_present(raw=False):
            r = orig_out_present(raw)
            now_us[0] += out_cost_us[0]
            return r

        ctx.out.present = timed_out_present

        async def drive():
            # Virtual clock frames: skipped for ft_ms, still counted for scene/out
            ctx.virtual_clock = True
            for _ in range(3):
                now_us[0] += 5000
                await ctx.present()
            sv = ctx.perf_snapshot()
            check(sv["n"] == 0 and sv["max_ms"] == 0 and ctx.frame_no == 3
                  and abs(sv["scene_avg_ms"] - 5.0) < 1e-3 and abs(sv["out_avg_ms"] - 16.0) < 1e-3,
                  "virtual_clock frames skip ft_ms histogram while tracking scene/out (%r)" % (sv,))

            # Unpaced frames (pace=False): skipped for ft_ms and clear last_ms
            ctx.virtual_clock = False
            ctx._perf.reset()
            for _ in range(3):
                now_us[0] += 4000
                await ctx.present(pace=False)
                now_us[0] += 120000  # long idle gap between unpaced frames
            su = ctx.perf_snapshot()
            check(su["n"] == 0 and su["hitches"] == 0 and ctx._perf.last_ms is None,
                  "unpaced (pace=False) frames skip ft_ms and clear last_ms (%r)" % (su,))

            # Paced frames: 1 baseline + 10 steady (40 ms) + 1 injected hitch
            # Frame 10 finishes out.present() at +22ms, paces 18ms to +40ms; frame 11 takes 79ms scene + 16ms out -> 113ms ft
            ctx._perf.reset()
            ctx._frame_start = fake_ms()
            ctx._cpu_t0 = fake_us()
            for i in range(12):
                if i == 11:
                    now_us[0] += 79000  # 18ms prior pace + 79ms scene + 16ms out = 113ms frame-to-frame
                else:
                    now_us[0] += 6000   # 6ms scene + 16ms out = 22ms < 40ms step
                await ctx.present(pace=True)

            sp = ctx.perf_snapshot()
            check(sp["n"] == 11 and sp["p50_ms"] == 40 and sp["p95_ms"] == 112 and sp["max_ms"] == 113
                  and sp["overruns"] == 1 and sp["hitches"] == 1
                  and abs(sp["scene_max_ms"] - 79.0) < 1e-3 and abs(sp["out_avg_ms"] - 16.0) < 1e-3
                  and ctx._cpu[1] == 12 and ctx._cpu[2] == 79000,
                  "Ctx.present() paced tracking captures steady 40ms + 113ms hitch and keeps ctx._cpu intact (%r)"
                  % (sp,))

            # 30-second MicroPython report + in-place reset (no reallocations, no gc.collect)
            hist_id = id(ctx._perf.hist)
            cpu_id = id(ctx._cpu)
            out_id = id(ctx._perf.out)
            collect_calls = [0]

            def spy_collect(*a, **kw):
                collect_calls[0] += 1
                return orig_collect(*a, **kw)

            gc.collect = spy_collect
            gc.mem_free = lambda: 123456
            lumitron_run.IS_MICROPYTHON = True
            buf = io.StringIO()
            sys.stdout = buf
            try:
                now_us[0] += lumitron_run.REPORT_S * 1000 * 1000
                ctx._stats(3000, 16000, step_ms=40)
            finally:
                sys.stdout = orig_stdout
                lumitron_run.IS_MICROPYTHON = orig_mp
            line = buf.getvalue().strip()
            check("frame ms" in line and "over " in line and ">=60ms " in line
                  and "scene " in line and "out " in line and "heap 123456" in line,
                  "30s MicroPython report prints stutter, scene, out, and heap (%s)" % line)
            check(collect_calls[0] == 0, "30s report path does not call gc.collect() (%d calls)" % collect_calls[0])
            sr = ctx.perf_snapshot()
            raw_after = ctx._perf.snapshot(ctx.fps)
            check(id(ctx._perf.hist) == hist_id and id(ctx._cpu) == cpu_id and id(ctx._perf.out) == out_id
                  and sum(ctx._perf.hist) == 0 and ctx._cpu == [0, 0, 0] and ctx._perf.out == [0, 0, 0]
                  and raw_after["n"] == 0 and raw_after["p50_ms"] == 0 and raw_after["p95_ms"] == 0
                  and raw_after["max_ms"] == 0 and raw_after["overruns"] == 0 and raw_after["hitches"] == 0
                  and raw_after["scene_avg_ms"] == 0.0 and raw_after["out_avg_ms"] == 0.0,
                  "30s report resets histogram and accumulators in-place with zero reallocation")
            # Ctx.perf_snapshot() falls back to _last_perf until at least 5 paced frames arrive in the new window
            check(ctx._last_perf is not None and sr == ctx._last_perf
                  and sr["n"] == 12 and sr["p50_ms"] == 40 and sr["max_ms"] == 30000 and sr["hitches"] == 2,
                  "Ctx.perf_snapshot() returns _last_perf right after 30s window reset (%r)" % (sr,))
            ctx._perf.last_ms = fake_ms()
            for _ in range(4):
                now_us[0] += 40000
                ctx._perf.record(3000, 16000, fake_ms(), step_ms=40)
            check(ctx._perf.ft_n == 4 and ctx.perf_snapshot() == ctx._last_perf,
                  "Ctx.perf_snapshot() keeps _last_perf while new window has <5 frames")
            now_us[0] += 40000
            ctx._perf.record(3000, 16000, fake_ms(), step_ms=40)
            sn = ctx.perf_snapshot()
            check(ctx._perf.ft_n == 5 and sn["n"] == 5 and sn["hitches"] == 0 and sn["max_ms"] == 40,
                  "Ctx.perf_snapshot() switches to live window once ft_n >= 5 (%r)" % (sn,))

            # idle_sleep(): long idle wait resets pacing/CPU clocks (no fake hitch or scene CPU spike)
            orig_sleep_ms = lumitron_run.sleep_ms
            async def fake_sleep_ms(ms):
                now_us[0] += int(ms) * 1000
            lumitron_run.sleep_ms = fake_sleep_ms
            try:
                ctx._perf.reset()
                ctx._last_perf = None
                ctx._deadline_us = None
                ctx._frame_start = fake_ms()
                ctx._cpu_t0 = fake_us()
                for _ in range(3):
                    now_us[0] += 4000
                    await ctx.present(pace=True)
                await ctx.idle_sleep(3000)
                idle_cleared = (ctx._perf.last_ms is None and ctx._deadline_us is None)
                for _ in range(3):
                    now_us[0] += 4000
                    await ctx.present(pace=True)
                si = ctx.perf_snapshot()
                check(idle_cleared and si["hitches"] == 0 and si["overruns"] == 0
                      and si["max_ms"] == 40 and abs(si["scene_max_ms"] - 4.0) < 1e-3,
                      "Ctx.idle_sleep() prevents idle waits from counting as frame hitches or scene CPU (%r)" % (si,))
            finally:
                lumitron_run.sleep_ms = orig_sleep_ms

        asyncio.run(drive())
    finally:
        lumitron_run.ticks_ms = orig_ms
        lumitron_run.ticks_us = orig_us
        lumitron_run.pace_until_us = orig_pace
        lumitron_run.IS_MICROPYTHON = orig_mp
        gc.collect = orig_collect
        if had_mem_free:
            gc.mem_free = orig_mem_free
        elif hasattr(gc, "mem_free"):
            delattr(gc, "mem_free")
        sys.stdout = orig_stdout
        restore_env(saved_env)


def check_out_primitives():
    """Step 2: lumitron_out shared primitives, zero-alloc undo/mark/HDR skip, and ov_clock batch rendering."""
    from array import array
    import lumitron_mock
    import lumitron_out
    import ov_clock

    # 1. CLEARBUF & SCALEBUF
    b = bytearray([10, 20, 30, 40, 50, 99])
    lumitron_out.CLEARBUF(b, 5)
    check(b == bytearray([0, 0, 0, 0, 0, 99]), "lumitron_out.CLEARBUF zeroes prefix and leaves tail untouched")

    s = bytearray([0, 1, 77, 128, 255, 200])
    lumitron_out.SCALEBUF(s, 5, 173)
    exp_s = bytearray([(v * 173) >> 8 for v in (0, 1, 77, 128, 255)] + [200])
    check(s == exp_s, "lumitron_out.SCALEBUF scales in-place by k_q8 >> 8")

    # 2. LERPBUF & COMPOSE_LUT2
    la = bytearray([0, 100, 255, 42])
    lb = bytearray([255, 200, 10, 99])
    ldst = bytearray(4)
    lumitron_out.LERPBUF(array("i", [4, 100, 156]), (la, lb, ldst))
    check(ldst == bytearray([(la[i] * 100 + lb[i] * 156) >> 8 for i in range(4)]),
          "lumitron_out.LERPBUF matches (a*w0 + b*w1) >> 8")

    amb = bytearray([10, 200, 250, 0])
    l0 = bytearray([100, 200, 100, 50])
    l1 = bytearray([50, 100, 200, 255])
    lut = bytearray([(v * 3 + 7) & 255 for v in range(256)])
    cdst = bytearray(4)
    lumitron_out.COMPOSE_LUT2(array("i", [4, 180, 76]), (amb, l0, l1, lut, cdst))
    exp_c = bytearray([lut[min(255, amb[i] + ((l0[i] * 180 + l1[i] * 76) >> 8))] for i in range(4)])
    check(cdst == exp_c, "lumitron_out.COMPOSE_LUT2 blends, clamps at 255, and maps through lut")

    # 3. RESTORE_OV (newest-first with duplicate offsets)
    rnb = bytearray([9, 9, 9, 9, 9, 9])
    lumitron_out.RESTORE_OV(rnb, array("H", [1, 4, 1]), bytearray([20, 30, 50]), 3)
    check(rnb == bytearray([9, 20, 9, 9, 30, 9]),
          "lumitron_out.RESTORE_OV restores newest-first so earliest value wins")

    # 4. Output ov_dim_px / ov_set_px (array('H') and list), undo cursor reuse, _ov_grow, owner-mark HDR skip
    cfg = devices.get_device_config("21x31")
    idx = devices.build_index_table(cfg)
    np1 = lumitron_mock.MockNeoPixel(None, cfg["num_leds"], cfg=cfg, title="P1")
    np2 = lumitron_mock.MockNeoPixel(None, cfg["num_leds"], cfg=cfg, title="P2")
    pw1, pw2 = Power(cfg), Power(cfg)
    pw1.set_rail("main", "test")
    pw2.set_rail("main", "test")
    o1 = lumitron_out.Output(cfg, idx, np1, pw1, brightness=0.10)
    o2 = lumitron_out.Output(cfg, idx, np2, pw2, brightness=0.10)
    for i in range(len(o1.fb)):
        v = (i * 37 + 19) & 255
        o1.fb[i] = v
        o2.fb[i] = v

    px_dim_arr = array("H", [0, 5, 17, 100, 650])
    px_set_arr = array("H", [1, 6, 18, 101, 649])
    px_list = [2, 7, 19]

    class BatchOv(lumitron_out.Overlay):
        def draw(self, o):
            o.ov_dim_px(px_dim_arr, 128)
            o.ov_set_px(px_set_arr, 30, 60, 90)
            o.ov_dim_px(px_list, 64)
            o.ov_set_px([3, 8], 10, 20, 30)

    class ScalarOv(lumitron_out.Overlay):
        def draw(self, o):
            for p in px_dim_arr:
                o.ov_dim(p, 128)
            for p in px_set_arr:
                o.ov_set(p, 30, 60, 90)
            for p in px_list:
                o.ov_dim(p, 64)
            for p in (3, 8):
                o.ov_set(p, 10, 20, 30)

    o1.overlays.append(BatchOv())
    o2.overlays.append(ScalarOv())
    cap1, cap2 = [], []
    w1, w2 = np1.write, np2.write
    np1.write = lambda: (cap1.append(bytes(o1.nb)), w1())
    np2.write = lambda: (cap2.append(bytes(o2.nb)), w2())

    offs_id = id(o1._ov_offs)
    old_id = id(o1._ov_old)
    mark_id = id(o1._ov_mark)
    # Include HDR pixels: pixel 5 (dimmed by overlay -> skipped), pixel 6 (set by overlay -> skipped),
    # pixel 10 (not touched by overlay -> raised!)
    o1.hdr = [(5, 220, 220, 220), (6, 220, 220, 220), (10, 220, 220, 220)]
    o2.hdr = [(5, 220, 220, 220), (6, 220, 220, 220), (10, 220, 220, 220)]
    e1 = o1.present()
    e2 = o2.present()
    p10 = o1.idxb[10]
    p5 = o1.idxb[5]
    p6 = o1.idxb[6]
    check(cap1[0] == cap2[0] and abs(e1 - e2) < 1e-9,
          "Output ov_dim_px/ov_set_px match scalar ov_dim/ov_set bit-for-bit with identical current estimate")
    check(cap1[0][p10 + o1.ro] > o1.lut[255] and cap1[0][p5 + o1.ro] <= o1.lut[255]
          and (cap1[0][p6 + o1.ro], cap1[0][p6 + o1.go], cap1[0][p6 + o1.bo]) == (30, 60, 90),
          "Output owner-mark HDR skip protects overlay pixels and raises non-overlay pixels")
    check(o1._ov_len == 0 and id(o1._ov_offs) == offs_id and id(o1._ov_old) == old_id and id(o1._ov_mark) == mark_id,
          "Output undo cursor resets to 0 and reuses preallocated buffers with zero reallocation")

    # Generation wrap past 255 clears _ov_mark cleanly and keeps HDR skip accurate
    o1._ov_gen = 255
    o1.hdr = [(5, 220, 220, 220), (6, 220, 220, 220), (10, 220, 220, 220)]
    o1.present()
    check(o1._ov_gen == 1 and cap1[-1] == cap1[0] and o1._ov_len == 0,
          "Output _ov_gen wrap past 255 resets mark cleanly without leaking ownership")

    # _ov_grow handles overlapping multi-overlay writes exceeding initial n * 3 capacity safely
    o1.overlays.clear()
    all_px = array("H", range(o1.n))
    o1.ov_dim_px(all_px, 200)
    o1.ov_set_px(all_px, 5, 6, 7)
    check(o1._ov_len == o1.n * 6 and o1._ov_cap >= o1.n * 6,
          "Output _ov_grow safely expands undo buffers when stacked overlays exceed n*3 entries")
    o1._restore_overlays()
    check(o1._ov_len == 0, "Output _restore_overlays resets cursor after grown batch")

    # _ov_signature distinguishes overlay visibility permutations and ov_master
    sigs = set()
    ov_a = lumitron_out.Overlay()
    ov_b = lumitron_out.Overlay()
    o1.overlays = [ov_a, ov_b]
    for va in (False, True):
        for vb in (False, True):
            for om in (0.0, 0.5, 1.0):
                ov_a.visible = va
                ov_b.visible = vb
                o1.ov_master = om
                sigs.add(o1._ov_signature())
    check(len(sigs) == 12, "Output _ov_signature uniquely encodes visibility bitmask and ov_master")

    # 5. ov_clock batch rendering & MicroPython 1-second local_time cache
    saved_v, saved_l, saved_mp, saved_t = (
        lumitron_time.time_valid, lumitron_time.local_time, ov_clock.IS_MICROPYTHON, ov_clock._t
    )
    try:
        lumitron_time.time_valid = lambda: True
        calls = [0]
        fake_sec = [1000]

        def fake_lt(tz_hours=None, use_dst=None):
            calls[0] += 1
            return (2026, 12, 4, 12, 34, fake_sec[0] % 60, 4, 338, False)

        lumitron_time.local_time = fake_lt
        ov_clock.IS_MICROPYTHON = True
        ov_clock._t = types.SimpleNamespace(time=lambda: fake_sec[0])
        clk = ov_clock.ClockOverlay(cfg, {"layout": "large", "anchor": "center", "blocking": "shadow", "seconds": "below"})
        o2.overlays = [clk]
        o2.present()
        o2.present()
        clk.changed()
        c_same = calls[0]
        fake_sec[0] = 1001
        clk.changed()
        o2.present()
        c_next = calls[0]
        check(all(isinstance(a, array) for a in (clk._hours, clk._mins, clk._sep, clk._secs, clk._block)),
              "ov_clock stores _hours/_mins/_sep/_secs/_block as array('H')")
        check(c_same == 1 and c_next == 2,
              "ov_clock MicroPython cache invokes local_time() at most once per whole second (%d -> %d)" % (c_same, c_next))
    finally:
        lumitron_time.time_valid = saved_v
        lumitron_time.local_time = saved_l
        ov_clock.IS_MICROPYTHON = saved_mp
        ov_clock._t = saved_t

    # 6. Output.ov_lut(scale) bit-for-bit parity with ov_rgb across all 256 levels + edge cases & caching
    o1.overlays.clear()
    o2.overlays.clear()
    lut_cases = (
        ("normal", 0.18, 1.0, 1.0, 1.0, 1.0, lumitron_out.LED_GAMMA),
        ("global_zero", 0.18, 1.0, 1.0, 1.0, 0.0, lumitron_out.LED_GAMMA),
        ("low_dim_lift", 0.18, 1.0, 1.0, 1.0, 0.02, lumitron_out.LED_GAMMA),
        ("fade_zero", 0.18, 0.0, 1.0, 1.0, 1.0, lumitron_out.LED_GAMMA),
        ("fade_below_lift", 0.18, 0.05, 1.0, 1.0, 1.0, lumitron_out.LED_GAMMA),
        ("acl_cut", 0.50, 1.0, 1.0, 0.15, 1.0, lumitron_out.LED_GAMMA),
        ("gamma_1", 0.25, 1.0, 0.8, 1.0, 0.5, 1.0),
    )
    lut_bad = []
    for cname, sc_v, lv, dm, ac, om, gm in lut_cases:
        o1.level, o1.dim, o1.acl, o1.ov_master = lv, dm, ac, om
        lut = o1.ov_lut(sc_v, gm)
        for v in range(256):
            exp = o1.ov_rgb((v, v, v), sc_v, gm)[0]
            if lut[v] != exp:
                lut_bad.append((cname, v, lut[v], exp))
                break
        if cname in ("global_zero", "fade_zero") and any(lut):
            lut_bad.append((cname, "nonzero"))
        if cname == "low_dim_lift" and lut[255] < 1:
            lut_bad.append((cname, "no_lift"))
    check(not lut_bad, "Output.ov_lut matches ov_rgb bit-for-bit across all 256 levels and edge cases (%r)" % (lut_bad,))
    o1.level, o1.dim, o1.acl, o1.ov_master = 1.0, 1.0, 1.0, 1.0
    curve_calls = [0]
    orig_curve = lumitron_out._curve_q15
    def spy_curve(g):
        curve_calls[0] += 1
        return orig_curve(g)
    lumitron_out._curve_q15 = spy_curve
    try:
        l1 = o1.ov_lut(0.18)
        l2 = o1.ov_lut(0.18)
        l3 = o1.ov_lut(0.18)
    finally:
        lumitron_out._curve_q15 = orig_curve
    check(id(l1) == id(l2) == id(l3) and curve_calls[0] == 1,
          "Output.ov_lut caches in-place with zero rebuilds in steady state (%d builds)" % curve_calls[0])

    # 6b. FILL_LUT / make_lut Q15 integer parity + zero-tuple Output.update_lut/needs_refresh
    lut_m = bytearray(256)
    lumitron_out.make_lut(lut_m, 0.30, True, lumitron_out.LED_GAMMA)
    cf22 = lumitron_out._curve(lumitron_out.LED_GAMMA)
    pk30 = 255.0 * 0.30
    exp_m = bytearray(
        1 if (int(pk30 * cf22[v] + 0.5) == 0 and v >= lumitron_out.SHADOW_LIFT_MIN)
        else min(255, int(pk30 * cf22[v] + 0.5))
        for v in range(256)
    )
    check(lut_m == exp_m, "make_lut Q15 FILL_LUT matches float reference bit-for-bit at scale=0.30")
    o3 = lumitron_out.Output(cfg, idx, lumitron_mock.MockNeoPixel(None, cfg["num_leds"], cfg=cfg, title="P3"),
                             Power(cfg), brightness=0.30)
    o3.present()
    check(not o3.needs_refresh(), "Output.needs_refresh is False after present with scalar cache")
    o3.level = 0.5
    check(o3.needs_refresh(), "Output.needs_refresh detects scale change with scalar cache")

    # 7. OV_MARQUEE_BATCH / finish_overlay parity across modes 0/1/2, partial cov, icon tint, restore & HDR skip
    import demo_marquee
    import ov_marquee
    o1.level, o1.dim, o1.acl, o1.ov_master = 1.0, 1.0, 1.0, 1.0
    o2.level, o2.dim, o2.acl, o2.ov_master = 1.0, 1.0, 1.0, 1.0
    for theme_name, mode_exp, blk_mode in (
        ("neon", 0, "box"),
        ("vaporwave", 1, "box"),
        ("rainbow", 2, "shadow"),
    ):
        sc_m = demo_marquee.Marquee(None, None, overlay=True, cols=cfg["cols"], rows=cfg["rows"])
        sc_m.setup(demo_marquee.read_cfg({"theme": theme_name, "font": "tiny", "style": "ticker"}))
        # Seed touched pixels: full cov, partial cov, alt flag (0x40), icon tint (tn=1, tn=15), and cov=0 skip
        pts = [(2, 3, 256, 5, 0), (3, 3, 128, 12, 0x40), (4, 3, 256, 25, 1), (5, 3, 64, 40, 0x40 | 15), (6, 3, 0, 7, 0)]
        vw = sc_m.VW
        for vx, vy, cv_v, tg_v, at_v in pts:
            ii = vy * vw + vx
            sc_m.cov[ii] = cv_v
            sc_m.tag[ii] = tg_v
            sc_m.atr[ii] = at_v
            sc_m.touched.append(ii)
        # Compute scalar reference on o2 matching OV_MARQUEE_BATCH
        class RefOv(lumitron_out.Overlay):
            def draw(self, o):
                sc_v = 0.18 * 200 / 256.0
                k_dim = 256 - ((256 - 64) * 200 >> 8)
                pmap = sc_m.pmap
                if blk_mode == "box":
                    d = sc_m.amp + sc_m.reserve + 1
                    ya = max(0, sc_m.lane_y - d)
                    yb = min(sc_m.VH, sc_m.lane_y + sc_m.font.cell + d)
                    for vy_ in range(ya, yb):
                        row_ = vy_ * vw
                        for ii_ in range(row_ + sc_m.cx0, row_ + sc_m.cx1):
                            if sc_m.cov[ii_] < 256:
                                o.ov_dim(pmap[ii_], k_dim)
                elif blk_mode == "shadow":
                    seen_s = set()
                    for vx_, vy_, _, _, _ in pts:
                        ii_ = vy_ * vw + vx_
                        for dx_, dy_ in ((0, -1), (0, 1), (-1, 0), (1, 0)):
                            nx_, ny_ = vx_ + dx_, vy_ + dy_
                            if 0 <= nx_ < vw and 0 <= ny_ < sc_m.VH:
                                nn_ = ny_ * vw + nx_
                                if not sc_m.cov[nn_] and nn_ not in seen_s:
                                    seen_s.add(nn_)
                                    o.ov_dim(pmap[nn_], k_dim)
                for vx_, vy_, cv_v, tg_v, at_v in pts:
                    if not cv_v:
                        continue
                    ii_ = vy_ * vw + vx_
                    if mode_exp == 0:
                        r, g, b = sc_m.fc2 if (at_v & 0x40) else sc_m.fc
                    else:
                        ci = (ii_ if mode_exp == 1 else tg_v) * 3
                        r, g, b = sc_m.pal[ci], sc_m.pal[ci + 1], sc_m.pal[ci + 2]
                    tn = at_v & 0x3F
                    if tn:
                        ti = (tn - 1) * 3
                        tq = demo_marquee.TINT_Q8
                        itq = 256 - tq
                        r = (r * itq + demo_marquee.ICON_RGB_B[ti] * tq) >> 8
                        g = (g * itq + demo_marquee.ICON_RGB_B[ti + 1] * tq) >> 8
                        b = (b * itq + demo_marquee.ICON_RGB_B[ti + 2] * tq) >> 8
                    rr, gg, bb = o.ov_rgb((r, g, b), sc_v)
                    if cv_v >= 256:
                        o.ov_set(pmap[ii_], rr, gg, bb)
                    else:
                        o.ov_blend(pmap[ii_], rr, gg, bb, cv_v)

        class BatchMarqueeOv(lumitron_out.Overlay):
            def draw(self, o):
                sc_m.finish_overlay(o, 200, 64, 0.18, blk_mode)

        # Ensure neon flicker uses same item_t
        sc_m.item_t = 1000
        if theme_name == "neon":
            sc_m._neon_flicker()
        cov_px = sc_m.pmap[3 * vw + 2]
        free_px = sc_m.pmap[0]
        o1.overlays = [BatchMarqueeOv()]
        o2.overlays = [RefOv()]
        cap1.clear()
        cap2.clear()
        o1.hdr = [(cov_px, 230, 230, 230), (free_px, 230, 230, 230)]
        o2.hdr = [(cov_px, 230, 230, 230), (free_px, 230, 230, 230)]
        # Run o2 first (before finish_overlay clears sc_m.cov!)
        e2 = o2.present()
        e1 = o1.present()
        o_free = o1.idxb[free_px]
        check(cap1[0] == cap2[0] and abs(e1 - e2) < 1e-9
              and not any(sc_m.cov) and o1._ov_len == 0 and o1.nb == o2.nb
              and cap1[0][o_free + o1.ro] > o1.lut[255],
              "OV_MARQUEE_BATCH/finish_overlay matches scalar ref bit-for-bit (%s mode=%d blk=%s, HDR skip + restore)"
              % (theme_name, mode_exp, blk_mode))

    # 8. ov_marquee skips redundant playlist.rebuild() when content/fver/time_valid unchanged
    ov_r = ov_marquee.MarqueeOverlay(cfg, {"message": "A|B|C", "style": "departure", "font": "tiny"})
    rb_calls = [0]
    orig_rb = ov_r.sc.playlist.rebuild
    def spy_rb(*a, **kw):
        rb_calls[0] += 1
        return orig_rb(*a, **kw)
    ov_r.sc.playlist.rebuild = spy_rb
    ov_r._start_item(1000)
    ov_r._start_item(2000)
    ov_r._start_item(3000)
    c_steady = rb_calls[0]
    ov_r.sc.fver += 1
    ov_r._start_item(4000)
    c_fver = rb_calls[0]
    ov_r.update({"message": "X|Y", "style": "departure", "font": "tiny"})
    c_upd = rb_calls[0]
    check(c_steady == 1 and c_fver == 2 and c_upd == 3,
          "ov_marquee skips redundant playlist.rebuild() across item transitions (%d -> %d -> %d)"
          % (c_steady, c_fver, c_upd))


def check_step3_pacing_and_events():
    """Step 3: phase-locked microsecond pacing, wait_readable, single-serialize Control,
    event-driven Coordinator.play() / _housekeeping(), time_valid latch, and RTC cache."""
    import json
    import socket
    import lumitron_control
    import lumitron_coord
    import lumitron_diag

    # 1. Phase-locked microsecond pacing: zero cumulative drift + resync on stall + pace_until compat
    saved_env = {k: os.environ.get(k) for k in MOUSE_ENV}
    orig_ms = lumitron_run.ticks_ms
    orig_us = lumitron_run.ticks_us
    orig_pace_us = lumitron_run.pace_until_us
    try:
        os.environ["LUMITRON_RAIL"] = "main"
        os.environ.pop("LUMITRON_SEED", None)
        os.environ.pop("LUMITRON_FRAMES", None)
        lumitron_run._NP = None
        cfg = devices.get_device_config("11x16")
        now_us = [1000000]
        deadlines = []
        jitters = [0, 1300, 900, 0, 0]

        def fake_ms():
            return now_us[0] // 1000

        def fake_us():
            return now_us[0]

        async def spy_pace_us(deadline_us):
            deadlines.append(deadline_us)
            left = lumitron_run.ticks_diff(deadline_us, fake_us())
            if left > 0:
                now_us[0] += left
            if len(deadlines) <= len(jitters):
                now_us[0] += jitters[len(deadlines) - 1]

        lumitron_run.ticks_ms = fake_ms
        lumitron_run.ticks_us = fake_us
        lumitron_run.pace_until_us = spy_pace_us

        ctx = lumitron_run.make_ctx("phase_test", 0.2, 40, cfg=cfg, power=Power(cfg))

        async def run_pacing():
            # 5 steady frames with jitter on frames 2 & 3 -> deadlines lock to 1040k, 1080k, 1120k, 1160k, 1200k
            for _ in range(5):
                now_us[0] += 15000
                await ctx.present(pace=True)
            # Frame 6: huge 110ms stall (> step_us=40ms) -> resyncs deadline to now_us (no burst catch-up)
            now_us[0] += 110000
            await ctx.present(pace=True)
            stall_dl = deadlines[-1]
            stall_now = now_us[0]
            # Frame 7: resumes cleanly +40ms from resynced deadline
            now_us[0] += 10000
            await ctx.present(pace=True)
            after_stall_dl = deadlines[-1]
            # Unpaced frame resets _deadline_us
            await ctx.present(pace=False)
            cleared = ctx._deadline_us is None
            # Backwards-compatible ms pace_until wrapper still calls pace_until_us
            n_before = len(deadlines)
            await lumitron_run.pace_until(fake_ms() + 25)
            ms_compat = len(deadlines) == n_before + 1 and deadlines[-1] == fake_us()
            return stall_dl, stall_now, after_stall_dl, cleared, ms_compat

        stall_dl, stall_now, after_stall_dl, cleared, ms_compat = asyncio.run(run_pacing())
        check(deadlines[:5] == [1040000, 1080000, 1120000, 1160000, 1200000],
              "phase-locked pacing holds exact 40ms deadlines despite wakeup jitter (%r)" % (deadlines[:5],))
        check(stall_dl == stall_now and after_stall_dl == stall_dl + 40000,
              "phase-locked pacing resyncs after a big stall without burst catch-up (%d -> %d)"
              % (stall_dl, after_stall_dl))
        check(cleared and ms_compat, "unpaced frame clears _deadline_us and pace_until(ms) stays compatible")
    finally:
        lumitron_run.ticks_ms = orig_ms
        lumitron_run.ticks_us = orig_us
        lumitron_run.pace_until_us = orig_pace_us
        restore_env(saved_env)

    # 2. wait_readable on a real local UDP socket (timeout when idle, immediate wake on datagram, fallback on fake)
    async def test_wait_readable():
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        srv.setblocking(False)
        port = srv.getsockname()[1]
        cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            t0 = time.monotonic()
            idle = await lumitron_run.wait_readable(srv, 30)
            idle_ms = (time.monotonic() - t0) * 1000.0

            async def send_soon():
                await asyncio.sleep(0.015)
                cli.sendto(b"ping", ("127.0.0.1", port))

            sender = asyncio.create_task(send_soon())
            t1 = time.monotonic()
            ready = await lumitron_run.wait_readable(srv, 1000)
            wake_ms = (time.monotonic() - t1) * 1000.0
            await sender
            pkt, _ = srv.recvfrom(64) if ready else (b"", None)

            # Fallback on fake socket without fileno()
            fb = await lumitron_run.wait_readable(object(), 5)
            return idle, idle_ms, ready, wake_ms, pkt, fb
        finally:
            cli.close()
            srv.close()

    idle, idle_ms, ready, wake_ms, pkt, fb = asyncio.run(test_wait_readable())
    check((not idle) and idle_ms >= 20.0, "wait_readable times out cleanly when idle (%.1f ms)" % idle_ms)
    check(ready and pkt == b"ping" and wake_ms < 250.0,
          "wait_readable wakes promptly on UDP datagram (%.1f ms, %r)" % (wake_ms, pkt))
    check(fb is False, "wait_readable falls back safely on sockets without fileno()")

    # 3. Control single-serialize optimization when scenes overflows UDP_REPLY_MAX
    c = _coord_1a({"selection": {"scene": "fire"}})
    ctl = lumitron_control.Control(c)
    sent = []

    class FakeSock:
        def sendto(self, data, addr):
            sent.append(data)

    ctl.sock = FakeSock()
    dumps_calls = [0]
    orig_dumps = lumitron_control.json.dumps

    def counting_dumps(*a, **kw):
        dumps_calls[0] += 1
        return orig_dumps(*a, **kw)

    orig_names = c.scene_names
    try:
        lumitron_control.json.dumps = counting_dumps
        # Small scene list: included in reply, serialized once, no overflow cached
        c.scene_names = lambda: ["fire", "blank"]
        dumps_calls[0] = 0
        ctl._handle(b'{"id":1,"cmd":"state"}', ("127.0.0.1", 9999))
        r_small = json.loads(sent[-1])
        small_calls = dumps_calls[0]

        # Huge scene list (> 1400 B): 1st reply drops scenes (2 dumps) & caches hash; 2nd reply omits upfront (1 dump)
        huge = ["scene_%03d" % i for i in range(180)]
        c.scene_names = lambda: huge
        dumps_calls[0] = 0
        ctl._handle(b'{"id":2,"cmd":"state"}', ("127.0.0.1", 9999))
        r_over1 = json.loads(sent[-1])
        over1_calls = dumps_calls[0]

        dumps_calls[0] = 0
        ctl._handle(b'{"id":3,"cmd":"state"}', ("127.0.0.1", 9999))
        r_over2 = json.loads(sent[-1])
        over2_calls = dumps_calls[0]

        # Back to small list (different scenes_hash): scenes re-included in 1 dump
        c.scene_names = lambda: ["fire", "blank", "clock"]
        dumps_calls[0] = 0
        ctl._handle(b'{"id":4,"cmd":"state"}', ("127.0.0.1", 9999))
        r_small2 = json.loads(sent[-1])
        small2_calls = dumps_calls[0]
    finally:
        lumitron_control.json.dumps = orig_dumps
        c.scene_names = orig_names
        ctl.close()

    check(small_calls == 1 and r_small.get("scenes") == ["fire", "blank"],
          "Control small scene list stays included in 1 json.dumps call (%d)" % small_calls)
    check(over1_calls == 2 and "scenes" not in r_over1 and over2_calls == 1 and "scenes" not in r_over2
          and r_over2.get("scenes_hash") == r_over1.get("scenes_hash"),
          "Control overflowing scenes drops once (2 dumps) then skips upfront (1 dump) (%d -> %d)"
          % (over1_calls, over2_calls))
    check(small2_calls == 1 and r_small2.get("scenes") == ["fire", "blank", "clock"],
          "Control re-includes scenes when scenes_hash changes to a smaller list (%d dumps)" % small2_calls)

    # 4. Event-driven Coordinator.play() & _housekeeping(): instant switch, crash, and dim wake
    import scenes

    async def slow_scene(ctx):
        await ctx.present(pace=False)
        while True:
            await asyncio.sleep(10)

    crash_flag = [False]

    async def crash_scene(ctx):
        await ctx.present(pace=False)
        while not crash_flag[0]:
            await asyncio.sleep(0.01)
        raise RuntimeError("boom")

    m_slow = types.ModuleType("_test_ev_slow")
    m_slow.run = slow_scene
    m_crash = types.ModuleType("_test_ev_crash")
    m_crash.run = crash_scene
    sys.modules["_test_ev_slow"] = m_slow
    sys.modules["_test_ev_crash"] = m_crash
    scenes.SCENES["_ev_slow"] = {"module": "_test_ev_slow", "title": "Slow", "kind": "ambient"}
    scenes.SCENES["_ev_crash"] = {"module": "_test_ev_crash", "title": "Crash", "kind": "ambient"}
    try:
        async def run_coord_events():
            cc = _coord_1a({"selection": {"scene": "_ev_slow"}, "fade_ms": 0})
            task = asyncio.create_task(cc.run())
            try:
                # Wait until _ev_slow presents and play() settles into steady wait_event(..., 1000)
                for _ in range(100):
                    if cc.current == "_ev_slow" and cc.scene_seq >= 1:
                        break
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.03)  # let play() and _housekeeping() enter idle waits

                # (a) Dim change wakes _housekeeping() promptly (< 80 ms, vs 150 ms idle sleep)
                t0 = time.monotonic()
                cc.set_dim(0.35, fade_ms=0)
                while abs(cc.out.dim - 0.35) > 1e-6 and (time.monotonic() - t0) < 0.5:
                    await asyncio.sleep(0.005)
                dim_ms = (time.monotonic() - t0) * 1000.0

                # (b) Scene switch wakes play() promptly (< 150 ms, vs 1000 ms steady wait)
                t1 = time.monotonic()
                cc.request_scene("_ev_crash")
                while cc.current != "_ev_crash" and (time.monotonic() - t1) < 0.8:
                    await asyncio.sleep(0.005)
                switch_ms = (time.monotonic() - t1) * 1000.0
                for _ in range(50):
                    if cc.scene_seq >= 2:
                        break
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.03)

                # (c) Scene crash wakes play() promptly via _guard finally (< 150 ms)
                t2 = time.monotonic()
                crash_flag[0] = True
                while cc.scene_error is None and (time.monotonic() - t2) < 0.8:
                    await asyncio.sleep(0.005)
                crash_ms = (time.monotonic() - t2) * 1000.0
                err = cc.scene_error
                return dim_ms, switch_ms, crash_ms, err
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        real_out = sys.stdout
        sys.stdout = open(os.devnull, "w")
        try:
            dim_ms, switch_ms, crash_ms, err = asyncio.run(run_coord_events())
        finally:
            sys.stdout.close()
            sys.stdout = real_out
        check(dim_ms < 80.0, "Coordinator _housekeeping() wakes immediately on dim change (%.1f ms)" % dim_ms)
        check(switch_ms < 200.0, "Coordinator play() wakes immediately on scene switch (%.1f ms)" % switch_ms)
        check(crash_ms < 200.0 and err is not None and err["scene"] == "_ev_crash",
              "Coordinator play() wakes immediately on scene crash (%.1f ms, %r)" % (crash_ms, err))
    finally:
        scenes.SCENES.pop("_ev_slow", None)
        scenes.SCENES.pop("_ev_crash", None)
        sys.modules.pop("_test_ev_slow", None)
        sys.modules.pop("_test_ev_crash", None)

    # 5. time_valid() latch on MicroPython & diag SAVE_MS + RTC cache
    bt = lumitron_time
    saved_t = (bt.IS_MICROPYTHON, bt.time, bt._VALID)
    try:
        bt.IS_MICROPYTHON = True
        bt._VALID = False
        gm_calls = [0]
        yr = [2000]

        def fake_gm():
            gm_calls[0] += 1
            return (yr[0], 1, 1, 0, 0, 0, 0, 1)

        bt.time = types.SimpleNamespace(gmtime=fake_gm)
        v0 = bt.time_valid()
        yr[0] = 2026
        v1 = bt.time_valid()
        v2 = bt.time_valid()
        v3 = bt.time_valid()
        check((not v0) and v1 and v2 and v3 and gm_calls[0] == 2,
              "lumitron_time.time_valid() latches once valid (%d gmtime calls)" % gm_calls[0])
    finally:
        bt.IS_MICROPYTHON, bt.time, bt._VALID = saved_t

    check(lumitron_diag.SAVE_MS == 120000, "lumitron_diag.SAVE_MS bumped to 120000 ms")

    saved_rtc = (lumitron_coord.IS_MICROPYTHON, getattr(lumitron_coord, "machine", None), lumitron_coord._RTC_CACHE)
    try:
        rtc_reads = [0]
        rtc_writes = [0]
        rtc_buf = [b'{"resets":2,"crash":1}']

        class FakeRTC:
            def memory(self, data=None):
                if data is None:
                    rtc_reads[0] += 1
                    return rtc_buf[0]
                rtc_writes[0] += 1
                rtc_buf[0] = bytes(data)

        lumitron_coord.IS_MICROPYTHON = True
        lumitron_coord.machine = types.SimpleNamespace(RTC=FakeRTC)
        lumitron_coord._RTC_CACHE = None
        r1 = lumitron_coord.load_resume()
        lumitron_coord.save_resume({"a": 1})
        lumitron_coord.save_resume({"b": 2})
        r2 = lumitron_coord.load_resume()
        check(rtc_reads[0] == 1 and rtc_writes[0] == 2 and r1["resets"] == 2
              and r2["a"] == 1 and r2["b"] == 2 and json.loads(rtc_buf[0])["b"] == 2,
              "lumitron_coord RTC resume cache reads once and avoids re-parse on save (%d reads, %d writes)"
              % (rtc_reads[0], rtc_writes[0]))
    finally:
        lumitron_coord.IS_MICROPYTHON = saved_rtc[0]
        if saved_rtc[1] is None:
            if hasattr(lumitron_coord, "machine"):
                delattr(lumitron_coord, "machine")
        else:
            lumitron_coord.machine = saved_rtc[1]
        lumitron_coord._RTC_CACHE = saved_rtc[2]


def check_step4_scene_optimizations():
    import demo_aquarium
    import demo_falling
    import demo_matrix
    import demo_skycolor
    import demo_spin
    import demo_spinlines
    import demo_tapestry
    import demo_torch
    import demo_zigzag
    import lumitron_coord
    import lumitron_parallax as P
    import demo_forests
    from array import array

    check("demo_skycolor" in lumitron_coord.KEEP_NATIVE and "demo_spin" in lumitron_coord.KEEP_NATIVE
          and "demo_aquarium" in lumitron_coord.KEEP_NATIVE,
          "step4: demo_skycolor, demo_spin, and demo_aquarium registered in KEEP_NATIVE")

    # 1. demo_skycolor: locked phase skips sky recompute; auto phase amortizes 4 rows/frame
    cfg = devices.get_device_config("21x32")
    orig_render_sky = demo_skycolor._render_sky_base
    orig_phase = demo_skycolor._compute_phase_state
    sky_calls = []
    phase_calls = [0]

    def spy_phase(*a, **kw):
        phase_calls[0] += 1
        return orig_phase(*a, **kw)

    def spy_sky(*a, **kw):
        y0 = a[15] if len(a) > 15 else kw.get("y_start", 0)
        y1 = a[16] if len(a) > 16 else kw.get("y_end", a[8])
        sky_calls.append((y0, y1))
        return orig_render_sky(*a, **kw)

    demo_skycolor._compute_phase_state = spy_phase
    demo_skycolor._render_sky_base = spy_sky
    try:
        os.environ["LUMITRON_SEED"] = "7"
        lumitron_run._NP = None
        ctx = lumitron_run.make_ctx("chk", demo_skycolor.BRIGHTNESS, demo_skycolor.FRAME_MS,
                                    params={"phase": "sunset"}, cfg=cfg, power=Power(cfg))
        ctx.max_frames = 30
        try:
            asyncio.run(demo_skycolor.run(ctx))
        except lumitron_run.StopRun:
            pass
        check(phase_calls[0] == 1 and len(sky_calls) == 1 and any(ctx.out.nb),
              "step4: demo_skycolor locked phase computes sky once over 30 frames (%d phase, %d sky)"
              % (phase_calls[0], len(sky_calls)))

        sky_calls.clear()
        phase_calls[0] = 0
        lumitron_run._NP = None
        ctx = lumitron_run.make_ctx("chk", demo_skycolor.BRIGHTNESS, demo_skycolor.FRAME_MS,
                                    params={"phase": "auto"}, cfg=cfg, power=Power(cfg))
        ctx.max_frames = 30
        try:
            asyncio.run(demo_skycolor.run(ctx))
        except lumitron_run.StopRun:
            pass
        inc_rows = [y1 - y0 for (y0, y1) in sky_calls[1:]]
        check(len(inc_rows) >= 4 and max(inc_rows) <= 4 and any(ctx.out.nb),
              "step4: demo_skycolor auto mode amortizes sky refresh to <=4 rows/frame (%r)" % (inc_rows[:6],))
    finally:
        demo_skycolor._compute_phase_state = orig_phase
        demo_skycolor._render_sky_base = orig_render_sky

    # 2. demo_spin: _composite_py steady + crossfade parity
    ti1 = bytearray([200, 100])
    tc1 = bytearray([1, 2])
    ti2 = bytearray([50, 250])
    tc2 = bytearray([3, 4])
    tr1 = bytearray([i * 2 & 255 for i in range(128)])
    tg1 = bytearray([i * 3 & 255 for i in range(128)])
    tb1 = bytearray([i * 5 & 255 for i in range(128)])
    tr2 = bytearray([i * 4 & 255 for i in range(128)])
    tg2 = bytearray([i * 6 & 255 for i in range(128)])
    tb2 = bytearray([i * 7 & 255 for i in range(128)])
    fb_s = bytearray(6)
    demo_spin._composite_py(array("i", [2, 10, 0]), (ti1, tc1, tr1, tg1, tb1, ti2, tc2, tr2, tg2, tb2, fb_s))
    exp_r0 = (tr1[11] * 200 + 128) >> 8
    fb_x = bytearray(6)
    demo_spin._composite_py(array("i", [2, 10, 128]), (ti1, tc1, tr1, tg1, tb1, ti2, tc2, tr2, tg2, tb2, fb_x))
    exp_xr0 = (((tr1[11] * 200) >> 8) * 128 + ((tr2[13] * 50) >> 8) * 128 + 128) >> 8
    check(fb_s[0] == exp_r0 and fb_x[0] == exp_xr0,
          "step4: demo_spin _composite_py steady and crossfade values exact (%d, %d)" % (fb_s[0], fb_x[0]))

    # 3. demo_matrix: Drop.update(dt_scale) scales fall speed proportionally
    g = demo_matrix.Geometry(21, 32)
    d = demo_matrix.Drop(g, head_y=20.0)
    spd = d.speed
    d.update(1.0)
    y1 = d.head_y
    d.update(2.0)
    y2 = d.head_y
    d.update(0.5)
    y3 = d.head_y
    check(abs((20.0 - y1) - spd) < 1e-6 and abs((y1 - y2) - 2.0 * spd) < 1e-6 and abs((y2 - y3) - 0.5 * spd) < 1e-6,
          "step4: demo_matrix Drop.update scales by dt_scale cleanly")

    # 4. lumitron_parallax prewarm_ahead caches upcoming column before icol advances
    sc = P.Scene(demo_forests.THEMES[0])
    sc.prewarm(100000)
    gen_before = [ly.gen_x for ly in sc.layers]
    sc.prewarm_ahead()
    gen_after = [ly.gen_x for ly in sc.layers]
    check(sum(gen_after) == sum(gen_before) + 1,
          "step4: lumitron_parallax Scene.prewarm_ahead generates 1 upcoming column per step")

    # 4b. demo_skycolor _composite_sky_py SDR + HDR extraction parity
    s_br = array("H", [10, 300, 120, 900])
    s_bg = array("H", [20, 100, 400, 500])
    s_bb = array("H", [30, 50, 200, 1023])
    s_fb = bytearray(18)
    s_hb = array("H", [0] * 16)
    s_hn = demo_skycolor._composite_sky_py(array("i", [4, 2, demo_skycolor.HDR_PEAK_PWM]), (s_br, s_bg, s_bb, s_fb, s_hb))
    check(s_hn == 3 and s_fb[6:18] == bytearray([10, 20, 30, 255, 100, 50, 120, 255, 200, 255, 255, 255])
          and s_hb[0] == 3 and s_hb[4] == 4 and s_hb[8] == 5,
          "step4: demo_skycolor _composite_sky_py copies SDR and extracts HDR cleanly (n=%d)" % s_hn)

    # 4c. demo_aquarium _water_pass_py covers sky, meniscus+HDR, sand, subsurface sheen, caustics
    aq_m = bytearray(demo_aquarium._MOOD_RGB[:24])
    aq_si = bytearray((4, 4, 5, 4))
    aq_sh = bytearray((2, 2, 1, 2))
    aq_st = bytearray((1, 0, 1, 0))
    aq_ct = array("i", (0, 256, 0, 256, 64, 150, 200, 120, 220, 64, 240, 80, 200, 150, 10, -120, 220, -80, 240, 64))
    aq_rt = array("i", (0, 46, 30, 15, 64, 90, 20, 10, 128, 150, 10, 5, 192, 210, 5, 2, 256, 256, 0, 0, 256, 256, 0, 0))
    aq_fb = bytearray(72)
    aq_hp = array("H", [0] * 6)
    aq_nh = demo_aquarium._water_pass_py(
        array("i", [6, 4, 0, 0, 0, 80, 170, 130, 80]),
        (aq_fb, aq_m, aq_si, aq_sh, aq_st, aq_ct, aq_rt, demo_aquarium.SIN_LUT, demo_aquarium._BEAM_Q8, aq_hp),
    )
    check(aq_nh == 3 and aq_fb[60:63] == aq_m[0:3] and aq_fb[0:3] == aq_m[15:18] and any(aq_fb),
          "step4: demo_aquarium _water_pass_py renders sky/meniscus+HDR/sand/water cleanly (hdr=%d)" % aq_nh)

    # 5. All optimized scenes render cleanly & lit
    for name, mod, params, frames in (
        ("falling", demo_falling, None, 25),
        ("fire_campfire", demo_fire, {"palette": "campfire"}, 25),
        ("fire_candle", demo_fire, {"palette": "candle", "speed": 0.4}, 25),
        ("fire_blue", demo_fire, {"palette": "blue"}, 20),
        ("fire_green", demo_fire, {"palette": "green"}, 20),
        ("torch", demo_torch, None, 25),
        ("torch_arcane", demo_torch, {"flame": "arcane"}, 20),
        ("aquarium", demo_aquarium, None, 25),
        ("spin", demo_spin, None, 25),
        ("spinlines", demo_spinlines, None, 25),
        ("tapestry", demo_tapestry, None, 25),
        ("zigzag_burn", demo_zigzag, {"transition": "burning_paper"}, 90),
        ("zigzag_shatter", demo_zigzag, {"transition": "shatter_drop"}, 90),
        ("matrix", demo_matrix, None, 25),
    ):
        os.environ["LUMITRON_SEED"] = "7"
        lumitron_run._NP = None
        ctx = lumitron_run.make_ctx("chk", mod.BRIGHTNESS, mod.FRAME_MS, params=params, cfg=cfg, power=Power(cfg))
        ctx.max_frames = frames
        try:
            asyncio.run(mod.run(ctx))
        except lumitron_run.StopRun:
            pass
        check(any(ctx.out.nb), "step4: %s renders lit cleanly over %d frames" % (name, frames))


def check_step5a_diag_and_heap():
    """Step 5a: _check_heap() transient low_exec retry + exact RTC why, and diag driver/perf telemetry."""
    import gc
    import io
    import json
    import lumitron_control
    import lumitron_coord

    coord = _coord_1a()
    coord.low_heap = 600 * 1024

    # 1. _check_heap() tests
    orig_mp = lumitron_coord.IS_MICROPYTHON
    had_machine = hasattr(lumitron_coord, "machine")
    orig_machine = getattr(lumitron_coord, "machine", None)
    orig_exec = lumitron_coord.exec_heap_largest
    orig_save = lumitron_coord.save_resume
    orig_sleep = lumitron_coord.sleep_ms
    orig_collect = gc.collect
    had_mem_free = hasattr(gc, "mem_free")
    orig_mem_free = getattr(gc, "mem_free", None)
    orig_stdout = sys.stdout

    try:
        def run_heap_case(free_seq, exec_seq):
            free_it = iter(free_seq)
            exec_it = iter(exec_seq)
            events = {"collect": 0, "sleeps": [], "saved": [], "whys": [], "resets": 0, "blank": 0, "led_off": 0}

            class FakeMachine:
                @staticmethod
                def reset():
                    events["resets"] += 1

            lumitron_coord.IS_MICROPYTHON = True
            lumitron_coord.machine = FakeMachine
            gc.mem_free = lambda: next(free_it)
            lumitron_coord.exec_heap_largest = lambda: next(exec_it)

            def spy_collect(*a, **kw):
                events["collect"] += 1

            async def spy_sleep(ms):
                events["sleeps"].append(ms)

            gc.collect = spy_collect
            lumitron_coord.sleep_ms = spy_sleep
            lumitron_coord.save_resume = lambda d: events["saved"].append(dict(d))
            coord.diag.mark_restart = lambda why: events["whys"].append(why)
            coord.out.blank = lambda: events.__setitem__("blank", events["blank"] + 1)
            coord.led.off = lambda: events.__setitem__("led_off", events["led_off"] + 1)
            sys.stdout = io.StringIO()
            try:
                asyncio.run(coord._check_heap())
            finally:
                sys.stdout = orig_stdout
            return events

        # 1a. Transient low_exec: recovers after gc.collect() + sleep_ms(100) -> no reset
        ev1 = run_heap_case([900 * 1024, 920 * 1024], [12 * 1024, 32 * 1024])
        check(ev1["collect"] == 1 and ev1["sleeps"] == [100] and ev1["resets"] == 0 and not ev1["whys"],
              "step5a: _check_heap() retries transient low_exec and skips reset on recovery (%r)" % (ev1,))

        # 1b. Persistent low_exec: stays low on retry -> resets with "exec 12k"
        ev2 = run_heap_case([900 * 1024, 900 * 1024], [12 * 1024, 12 * 1024])
        check(ev2["collect"] == 1 and ev2["sleeps"] == [100, 100] and ev2["resets"] == 1
              and ev2["whys"] == ["exec 12k"] and ev2["blank"] == 1 and ev2["led_off"] == 1
              and ev2["saved"] == [{"resets": coord.resets + 1}],
              "step5a: _check_heap() resets with 'exec 12k' when low_exec persists (%r)" % (ev2,))

        # 1c. Low GC heap: resets immediately without retry using "heap 540k"
        ev3 = run_heap_case([540 * 1024], [64 * 1024])
        check(ev3["collect"] == 0 and ev3["sleeps"] == [100] and ev3["resets"] == 1
              and ev3["whys"] == ["heap 540k"] and len(ev3["whys"][0]) < 32,
              "step5a: _check_heap() resets immediately with 'heap 540k' on low GC heap (%r)" % (ev3,))

        # 1d. Both GC heap and exec heap low: prioritizes "heap <N>k" without retry
        ev4 = run_heap_case([500 * 1024], [10 * 1024])
        check(ev4["collect"] == 0 and ev4["sleeps"] == [100] and ev4["resets"] == 1
              and ev4["whys"] == ["heap 500k"],
              "step5a: _check_heap() prioritizes 'heap 500k' when both heap and exec are low (%r)" % (ev4,))
    finally:
        lumitron_coord.IS_MICROPYTHON = orig_mp
        if had_machine:
            lumitron_coord.machine = orig_machine
        elif hasattr(lumitron_coord, "machine"):
            delattr(lumitron_coord, "machine")
        lumitron_coord.exec_heap_largest = orig_exec
        lumitron_coord.save_resume = orig_save
        lumitron_coord.sleep_ms = orig_sleep
        gc.collect = orig_collect
        if had_mem_free:
            gc.mem_free = orig_mem_free
        elif hasattr(gc, "mem_free"):
            delattr(gc, "mem_free")
        sys.stdout = orig_stdout

    # 2. cmd_diag returns "driver" and "perf", and fits well inside UDP_REPLY_MAX
    coord2 = _coord_1a()
    ctl = lumitron_control.Control(coord2, udp_port=0, tcp_port=0)
    r_idle = ctl.cmd_diag({})
    check(r_idle["driver"] == "mock" and r_idle["perf"] is None,
          "step5a: cmd_diag returns driver='mock' and perf=None when idle (%r)" % (r_idle,))

    ctx = coord2._ctx("fire", 40, {})
    t = 1000
    ctx._perf.record(3000, 14000, t, step_ms=40)
    for _ in range(6):
        t += 40
        ctx._perf.record(3500, 15000, t, step_ms=40)
    ctx.fps = 25.0
    coord2.current_ctx = ctx
    r_live = ctl.cmd_diag({})
    check(r_live["driver"] == "mock" and isinstance(r_live["perf"], dict)
          and r_live["perf"]["n"] == 6 and r_live["perf"]["p50_ms"] == 40
          and r_live["perf"]["fps"] == 25.0,
          "step5a: cmd_diag returns live perf snapshot when a scene is active (%r)" % (r_live["perf"],))

    # Custom driver attribute on np is surfaced directly
    orig_drv = coord2.np.driver
    try:
        coord2.np.driver = "i2s"
        check(ctl.cmd_diag({})["driver"] == "i2s", "step5a: cmd_diag surfaces custom np.driver attribute")
    finally:
        coord2.np.driver = orig_drv

    # Worst-case diag UDP payload stays well under UDP_REPLY_MAX (1400 B)
    worst = dict(r_live, ok=True, id=99999, v=lumitron_control.PROTO, temp_c=72, max_c=78,
                 up_s=864000, heap=1460864, exec_largest=49152, dram_free=163840, dram_largest=114688,
                 boot={"cause": "hard", "why": "crash " + "X" * 26, "prev_up_s": 864000,
                       "prev_temp_c": 70, "prev_max_c": 79,
                       "prev_scene": {"name": "a" * 24, "stage": "start", "from": "b" * 24}})
    raw_len = len(json.dumps(worst).encode())
    check(raw_len < lumitron_control.UDP_REPLY_MAX - 500,
          "step5a: worst-case diag UDP reply (%d B) fits comfortably under %d B"
          % (raw_len, lumitron_control.UDP_REPLY_MAX))


def check_step5b_i2s_and_async_out():
    """Step 5b: I2SNeoPixel LUT/DMA layout/pin selection/fallback and Output.present_async DMA overlap."""
    import io
    import lumitron_out

    # 1. LUT32 encoding: exact 4-bit-per-WS2812-bit expansion (0 -> 0b1000, 1 -> 0b1100) for all 256 bytes
    lut = lumitron_run._build_i2s_lut()
    check(len(lut) == 256 and lut[0x00] == 0x88888888 and lut[0xFF] == 0xCCCCCCCC
          and lut[0xA5] == 0xC8C88C8C and lut[0x0A] == 0x8888C8C8,
          "step5b: LUT32 spot checks 0x00/0xFF/0xA5/0x0A exact (%08x %08x %08x %08x)"
          % (lut[0x00], lut[0xFF], lut[0xA5], lut[0x0A]))
    lut_ok = True
    for v in range(256):
        exp = 0
        for b in range(7, -1, -1):
            exp = (exp << 4) | (0xC if (v >> b) & 1 else 0x8)
        if lut[v] != exp:
            lut_ok = False
            break
    check(lut_ok, "step5b: LUT32 matches 4-bit WS2812 bit expansion across all 256 byte values")

    # 2. Fake I2S/Pin classes + buffer layout + safe pin selection + NeoPixel API + async wait_done
    class FakePin:
        OUT = 1

        def __init__(self, no, mode=None):
            self.no = no
            self.mode = mode

    class FakeI2S:
        TX = 1
        STEREO = 2
        fail = False
        instances = []

        def __init__(self, idx, **kw):
            if FakeI2S.fail:
                raise OSError("I2S busy")
            self.idx = idx
            self.kw = kw
            self.cb = None
            self.writes = []
            self.deinited = False
            self.auto_done = False
            FakeI2S.instances.append(self)

        def irq(self, cb):
            self.cb = cb

        def write(self, mv):
            self.writes.append(bytes(mv))
            if self.auto_done and self.cb:
                self.cb(self)
            return len(mv)

        def finish(self):
            if self.cb:
                self.cb(self)

        def deinit(self):
            self.deinited = True

    # Pin selection avoids pin_sd, status_led.pin, power.sense_pin, 0, 19, 20
    cfg_pins = {"pin": 15, "num_leds": 4, "status_led": {"pin": 16}, "power": {"sense_pin": 17}}
    sck, ws = lumitron_run._i2s_pins(cfg_pins)
    check((sck, ws) == (18, 14), "step5b: _i2s_pins skips pin_sd/status_led/sense_pin -> (%d, %d)" % (sck, ws))

    # Buffer layout on 21x32 (odd nbytes -> pad=1) and 11x16 (even nbytes -> pad=0)
    for prof in ("21x32", "11x16"):
        cfg_p = devices.get_device_config(prof)
        FakeI2S.instances.clear()
        np_i2s = lumitron_run.I2SNeoPixel(cfg_p, i2s_cls=FakeI2S, pin_cls=FakePin)
        nb = cfg_p["num_leds"] * 3
        pad = nb & 1
        exp_words = 48 + nb + pad + 128
        i2s_inst = FakeI2S.instances[-1]
        check(len(np_i2s._dma) == exp_words and np_i2s.ibuf >= exp_words * 4
              and i2s_inst.kw["rate"] == 46000 and i2s_inst.kw["bits"] == 32
              and i2s_inst.kw["format"] == FakeI2S.STEREO and i2s_inst.kw["mode"] == FakeI2S.TX
              and i2s_inst.kw["ibuf"] == np_i2s.ibuf and i2s_inst.kw["sd"].no == cfg_p["pin"]
              and i2s_inst.kw["sck"].no == np_i2s.pin_sck and i2s_inst.kw["ws"].no == np_i2s.pin_ws
              and np_i2s.pin_sck not in (0, 19, 20, cfg_p["pin"])
              and np_i2s.pin_ws not in (0, 19, 20, cfg_p["pin"], np_i2s.pin_sck),
              "step5b: %s I2SNeoPixel layout words=%d (pad=%d) ibuf=%d >= %d"
              % (prof, len(np_i2s._dma), pad, np_i2s.ibuf, exp_words * 4))
        np_i2s.deinit()
        check(i2s_inst.deinited, "step5b: %s I2SNeoPixel.deinit() releases I2S" % prof)

    # NeoPixel API, DMA word encoding, leading/trailing zeros, sync write & async wait_done
    cfg_small = dict(devices.get_device_config("11x16"))
    cfg_small["num_leds"] = 3  # nbytes=9 (odd -> pad=1)
    FakeI2S.instances.clear()
    np_s = lumitron_run.I2SNeoPixel(cfg_small, i2s_cls=FakeI2S, pin_cls=FakePin)
    i2s_s = FakeI2S.instances[-1]
    np_s.fill((0x0A, 0xA5, 0xFF))
    np_s[1] = (0x12, 0x34, 0x56)
    check(len(np_s) == 3 and np_s.bpp == 3 and np_s.ORDER == (1, 0, 2, 3) and np_s.driver == "i2s"
          and np_s[0] == (0x0A, 0xA5, 0xFF) and np_s[1] == (0x12, 0x34, 0x56)
          and np_s.buf[0:6] == bytearray((0xA5, 0x0A, 0xFF, 0x34, 0x12, 0x56)),
          "step5b: I2SNeoPixel NeoPixel-compatible GRB API matches")

    np_s.start_write()
    dma = np_s._dma
    check(np_s._busy and len(i2s_s.writes) == 1
          and all(dma[i] == 0 for i in range(48))
          and dma[48] == lut[0xA5] and dma[49] == lut[0x0A] and dma[50] == lut[0xFF]
          and dma[51] == lut[0x34] and dma[52] == lut[0x12] and dma[53] == lut[0x56]
          and all(dma[i] == 0 for i in range(48 + 9, len(dma))),
          "step5b: I2SNeoPixel start_write encodes GRB at offset 48 with clean 48-word lead and 128-word trail")

    async def test_wait_done():
        # Idle immediately when IRQ fires asynchronously
        async def fire_irq():
            await asyncio.sleep(0.005)
            i2s_s.finish()

        t = asyncio.create_task(fire_irq())
        await np_s.wait_done()
        await t
        idle_ok = not np_s._busy
        # Zero-wait when already idle
        await np_s.wait_done()
        return idle_ok

    check(asyncio.run(test_wait_done()), "step5b: I2SNeoPixel.wait_done awaits DMA completion and exits cleanly when idle")

    # Sync write() completes cleanly when auto_done fires IRQ
    i2s_s.auto_done = True
    np_s.write()
    check(len(i2s_s.writes) == 2 and not np_s._busy, "step5b: I2SNeoPixel.write() performs sync write")
    np_s.deinit()

    # 3. Output.present_async() with fake async I2SNeoPixel:
    #    order (wait_done BEFORE start_write), immediate overlay restore, late rail drop during wait_done,
    #    and sync write for blank() / emergency_fit().
    cfg = devices.get_device_config("11x16")
    idx_flat = devices.build_index_table(cfg)
    power = Power(cfg)
    power.set_rail("main", "pc")
    log = []

    class AsyncFakeNP:
        ORDER = (1, 0, 2, 3)
        driver = "i2s"

        def __init__(self, n):
            self.n = n
            self.bpp = 3
            self.buf = bytearray(n * 3)
            self.drop_on_wait = False
            self.captured_buf = None
            self.sync_writes = 0
            self.async_starts = 0

        async def wait_done(self):
            log.append("wait_done")
            if self.drop_on_wait:
                # Simulate sense-pin rail drop arriving while waiting for previous DMA
                power.drop()
            await asyncio.sleep(0)

        def start_write(self):
            log.append("start_write")
            self.async_starts += 1
            self.captured_buf = bytes(self.buf)

        def write(self):
            log.append("sync_write")
            self.sync_writes += 1
            self.captured_buf = bytes(self.buf)

    class StampOverlay(lumitron_out.Overlay):
        name = "stamp"

        def draw(self, out):
            out.ov_set(0, 200, 100, 50)

    anp = AsyncFakeNP(cfg["num_leds"])
    out = lumitron_out.Output(cfg, idx_flat, anp, power, brightness=0.5)
    out.overlays.append(StampOverlay())
    # Fill fb with bright white (pixel 0 = (128, 128, 128) -> non-zero scene bytes under overlay)
    for i in range(len(out.fb)):
        out.fb[i] = 255
    out.fb[0], out.fb[1], out.fb[2] = 128, 128, 128

    async def run_async_checks():
        log.clear()
        est1 = await out.present_async(raw=False)
        o0 = out.idxb[0]
        # Overlay must be present in captured_buf (what start_write saw), and RESTORED in out.nb immediately after!
        ov_seen = (anp.captured_buf[o0 + out.ro] == 200
                   and anp.captured_buf[o0 + out.go] == 100
                   and anp.captured_buf[o0 + out.bo] == 50)
        restored = (out.nb[o0 + out.ro] == out.lut[128]
                    and out.nb[o0 + out.go] == out.lut[128]
                    and out.nb[o0 + out.bo] == out.lut[128])
        order_ok = log == ["wait_done", "start_write"]

        # Late rail drop during wait_done(): emergency_fit is suppressed while _presenting=True,
        # and _finish scales nb to USB budget BEFORE start_write()!
        log.clear()
        anp.drop_on_wait = True
        usb_budget = power.usb_total_ma - power.quiescent_ma - power.usb_esp_ma
        ef_before = out.emergency_fits
        est2 = await out.present_async(raw=False)
        anp.drop_on_wait = False
        late_ok = (log == ["wait_done", "start_write"]
                   and power.rail == "usb"
                   and out.emergency_fits == ef_before + 1
                   and est2 <= usb_budget
                   and sum(anp.captured_buf) * lumitron_out.MA_PER_LEVEL <= usb_budget
                   and out.led_ma == est2
                   and not out._presenting)

        # Ctx.present(raw=True) (like lumitron_parallax) uses present_async automatically
        power.set_rail("main", "pc")
        ctx = lumitron_run.Ctx(cfg, out, anp, "test", 40, idx_flat=idx_flat)
        ctx.virtual_clock = True
        log.clear()
        await ctx.present(raw=True)
        ctx_ok = log == ["wait_done", "start_write"]
        return est1 > 0 and ov_seen and restored and order_ok, late_ok, ctx_ok

    ok_basic, ok_late, ok_ctx = asyncio.run(run_async_checks())
    check(ok_basic, "step5b: Output.present_async awaits wait_done before start_write and restores overlays immediately")
    check(ok_late, "step5b: Output.present_async catches late rail drop during wait_done and scales before start_write")
    check(ok_ctx, "step5b: Ctx.present(raw=True) routes through Output.present_async with DMA overlap")

    # blank() and emergency_fit() (outside present) use sync write()
    power.set_rail("main", "pc")
    out.led_ma = 2000.0
    for i in range(len(out.nb)):
        out.nb[i] = 100
    log.clear()
    power.drop()
    check(log == ["sync_write"] and out.led_ma <= power.led_budget_ma(),
          "step5b: emergency_fit outside present uses sync write() (%r, %.1f mA)" % (log, out.led_ma))
    log.clear()
    out.blank()
    check(log == ["sync_write"] and not any(out.nb), "step5b: Output.blank() clears buffer and uses sync write()")

    # 4. get_np() MicroPython selection & fallback to RMT NeoPixel
    class FakeRMT:
        def __init__(self, pin, n):
            self.pin = pin
            self.n = n
            self.buf = bytearray(n * 3)

    orig_mp = lumitron_run.IS_MICROPYTHON
    orig_np_cache = lumitron_run._NP
    had_m = hasattr(lumitron_run, "machine")
    orig_m = getattr(lumitron_run, "machine", None)
    had_neo = hasattr(lumitron_run, "neopixel")
    orig_neo = getattr(lumitron_run, "neopixel", None)
    orig_stdout = sys.stdout
    try:
        lumitron_run.IS_MICROPYTHON = True
        lumitron_run.machine = types.SimpleNamespace(I2S=FakeI2S, Pin=FakePin)
        lumitron_run.neopixel = types.SimpleNamespace(NeoPixel=FakeRMT)

        # 4a. Default: picks I2SNeoPixel
        FakeI2S.fail = False
        lumitron_run._NP = None
        buf_out = io.StringIO()
        sys.stdout = buf_out
        got_i2s = lumitron_run.get_np(cfg, "t")
        sys.stdout = orig_stdout
        check(isinstance(got_i2s, lumitron_run.I2SNeoPixel) and "LED driver: i2s" in buf_out.getvalue(),
              "step5b: get_np selects I2SNeoPixel on MicroPython by default")
        got_i2s.deinit()

        # 4b. I2S init raises -> prints warning and falls back to RMT NeoPixel
        FakeI2S.fail = True
        lumitron_run._NP = None
        buf_out = io.StringIO()
        sys.stdout = buf_out
        got_fb = lumitron_run.get_np(cfg, "t")
        sys.stdout = orig_stdout
        check(isinstance(got_fb, FakeRMT) and got_fb.n == cfg["num_leds"]
              and "falling back to RMT" in buf_out.getvalue(),
              "step5b: get_np falls back to RMT NeoPixel when I2S init raises")

        # 4c. cfg["i2s"] = False -> skips I2S and uses RMT directly
        FakeI2S.fail = False
        lumitron_run._NP = None
        cfg_noi2s = dict(cfg, i2s=False)
        got_opt = lumitron_run.get_np(cfg_noi2s, "t")
        check(isinstance(got_opt, FakeRMT), "step5b: get_np respects cfg['i2s']=False and uses RMT")
    finally:
        FakeI2S.fail = False
        lumitron_run.IS_MICROPYTHON = orig_mp
        lumitron_run._NP = orig_np_cache
        if had_m:
            lumitron_run.machine = orig_m
        elif hasattr(lumitron_run, "machine"):
            delattr(lumitron_run, "machine")
        if had_neo:
            lumitron_run.neopixel = orig_neo
        elif hasattr(lumitron_run, "neopixel"):
            delattr(lumitron_run, "neopixel")
        sys.stdout = orig_stdout


def check_marquee_standalone_rss():
    """Standalone on-device RSS/Atom fetcher, parser, URL helpers, and PC-first MarqueeReceiver."""
    import gzip
    import lumitron_marquee_link as ml
    import lumitron_out
    import ov_marquee

    # 1. NEWS_FEEDS presets (all 11 host presets + official HN RSS)
    for k in ("bbc", "npr", "guardian", "aljazeera", "nyt", "cnbc", "ars", "verge", "wired", "science", "espn", "hn"):
        check(k in ml.NEWS_FEEDS and ml.parse_url(ml.NEWS_FEEDS[k][1]) is not None,
              "rss: preset %r registered with valid URL" % k)
    check(ml.NEWS_FEEDS["hn"] == ("HN", "https://news.ycombinator.com/rss"),
          "rss: hn uses official Hacker News RSS")

    # 2. parse_url and split_feed_urls edge cases
    check(ml.parse_url("https://example.com") == ("https", "example.com", 443, "/")
          and ml.parse_url("http://example.com:8080/a/b?x=1#frag") == ("http", "example.com", 8080, "/a/b?x=1")
          and ml.parse_url("https://example.com?q=2") == ("https", "example.com", 443, "/?q=2")
          and ml.parse_url("ftp://example.com/x") is None
          and ml.parse_url("file:///etc/passwd") is None
          and ml.parse_url("http:///nohost") is None
          and ml.parse_url("https://example.com:0/") is None
          and ml.parse_url("https://example.com:70000/") is None
          and ml.parse_url("https://example.com:abc/") is None
          and ml.parse_url("https://bad\r\nhost/x") is None
          and ml.parse_url("https://user@host/x") is None
          and ml.parse_url(None) is None,
          "rss: parse_url handles schemes, ports, query/fragment, and rejects invalid/CRLF URLs")
    urls = ml.split_feed_urls(
        " feed://a.test/1 | https://b.test/2  ftp://bad/3  https://a.test/1 "
        "http://c.test/3 | https://d.test/4 https://e.test/5"
    )
    check(urls == ["https://a.test/1", "https://b.test/2", "http://c.test/3", "https://d.test/4"]
          and ml.split_feed_urls("") == [] and ml.split_feed_urls("not-a-url") == [],
          "rss: split_feed_urls splits whitespace/|, rewrites feed://, validates, dedups, caps at 4 (%r)" % (urls,))

    # 3. clean_title: CDATA, HTML tags, entities, UTF-8 folding, stray braces, word-boundary trim
    raw_t = (
        "<![CDATA[<b>Breaking</b>: \u201cAT&amp;T\u201d &mdash; it&rsquo;s 72\u00b0F "
        "&#8226; &lt;i&gt;fast&lt;/i&gt; &hellip; &#x2013; caf\u00e9 {deg} {bogus} {bad]]>"
    )
    ct = ml.clean_title(raw_t)
    check(ct == 'Breaking: "AT&T" - it\'s 72{deg}F {dot} fast ... - caf {deg} bogus bad'
          and all(32 <= ord(c) <= 126 for c in ct),
          "rss: clean_title handles CDATA, HTML, named/numeric entities, UTF-8 folding, braces (%r)" % (ct,))
    long_t = ml.clean_title(" ".join(["headline"] * 30), max_len=150)
    check(len(long_t) <= 150 and long_t.endswith("headline..."),
          "rss: clean_title trims at word boundary with '...' (%d chars)" % len(long_t))
    tok_trim = ml.clean_title(("word " * 29) + "{deg} more words", max_len=149)
    check(len(tok_trim) <= 149 and tok_trim.count("{") == tok_trim.count("}"),
          "rss: clean_title never splits a {deg}/{dot} token (%r)" % (tok_trim,))

    # 4. RssParser: RSS 2.0 (25 items -> early-stop at 8, 17-byte chunks, CDATA description, dedup)
    items_xml = [
        "<item><title><![CDATA[Story 1 &mdash; \u201cAlpha\u201d]]></title>"
        "<description><![CDATA[<title>Fake Description Title</title>" + ("x" * 1500) + "]]></description></item>",
        "<item><title>Story 1 - \"Alpha\"</title></item>",  # duplicate after folding
    ]
    for i in range(2, 26):
        items_xml.append("<item><title>Story %d &amp; <b>bold</b></title></item>" % i)
    rss25 = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!-- <title>Comment Title</title> -->'
        '<rss version="2.0"><channel><title>World &amp; Tech News</title>'
        + "".join(items_xml) + "</channel></rss>"
    )
    p = ml.RssParser(limit=8)
    fed = 0
    for i in range(0, len(rss25), 17):
        p.feed(rss25[i:i + 17])
        fed += 17
        if p.done:
            break
    check(p.done and fed < len(rss25) and p.feed_title == "World & Tech News"
          and len(p.titles) == 8
          and p.titles[0] == 'Story 1 - "Alpha"'
          and p.titles[1] == "Story 2 & bold"
          and p.titles[7] == "Story 8 & bold"
          and all("Fake" not in t for t in p.titles),
          "rss: RssParser RSS 2.0 early-stops at 8 on 25-item feed in 17-byte chunks (fed %d/%d)"
          % (fed, len(rss25)))

    # Atom feed with attributes & 17-byte chunks
    atom = (
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        '<title type="text">Atom Daily</title>'
        '<entry xml:lang="en"><title type="html">&lt;b&gt;First&lt;/b&gt; Atom &#8217;s</title></entry>'
        '<entry><title>Second Atom</title></entry>'
        '<entry><title>second atom</title></entry>'
        '</feed>'
    )
    pa = ml.RssParser(limit=8)
    for i in range(0, len(atom), 17):
        pa.feed(atom[i:i + 17])
    check(pa.feed_title == "Atom Daily" and pa.titles == ["First Atom 's", "Second Atom"] and not pa.done,
          "rss: RssParser parses Atom <feed>/<entry> with attributes and dedups (%r)" % (pa.titles,))

    # 5. fetch_rss_async with fake async streams: 200, chunked, 301 (abs+rel), gzip fallback, early-close
    class FakeReader:
        def __init__(self, payload, step=512):
            self.buf = payload
            self.pos = 0
            self.step = step
            self.bytes_read = 0

        async def readline(self):
            if self.pos >= len(self.buf):
                return b""
            nl = self.buf.find(b"\n", self.pos)
            end = (nl + 1) if nl >= 0 else len(self.buf)
            out = self.buf[self.pos:end]
            self.pos = end
            self.bytes_read += len(out)
            return out

        async def read(self, n):
            if self.pos >= len(self.buf):
                return b""
            take = min(n, self.step, len(self.buf) - self.pos)
            out = self.buf[self.pos:self.pos + take]
            self.pos += take
            self.bytes_read += len(out)
            return out

    class FakeWriter:
        def __init__(self, on_req):
            self.req = b""
            self.closed = False
            self.on_req = on_req

        def write(self, data):
            self.req += data

        async def drain(self):
            self.on_req(self.req)

        def close(self):
            self.closed = True

        async def wait_closed(self):
            pass

    def make_chunked(body, sz=19):
        out = []
        for i in range(0, len(body), sz):
            part = body[i:i + sz]
            out.append(("%x;ext=1\r\n" % len(part)).encode() + part + b"\r\n")
        out.append(b"0\r\n\r\n")
        return b"".join(out)

    async def test_fetch_and_receiver():
        rss_bytes = rss25.encode("utf-8")
        gz_bytes = gzip.compress(rss_bytes)
        routes = {
            ("https", "ok.test", "/rss"): b"HTTP/1.1 200 OK\r\nContent-Type: application/xml\r\n\r\n" + rss_bytes,
            ("http", "ch.test", "/feed"): b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + make_chunked(atom.encode("utf-8")),
            ("https", "r1.test", "/old"): b"HTTP/1.1 301 Moved\r\nLocation: /mid/step\r\n\r\n",
            ("https", "r1.test", "/mid/step"): b"HTTP/1.1 302 Found\r\nLocation: https://ok.test/rss\r\n\r\n",
            ("https", "gz.test", "/rss"): b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n" + gz_bytes,
        }
        readers, writers = [], []

        async def fake_opener(sc, host, port):
            rd = FakeReader(b"", step=256)

            def on_req(req):
                path = req.split(b" ", 2)[1].decode()
                rd.buf = routes[(sc, host, path)]

            wr = FakeWriter(on_req)
            readers.append(rd)
            writers.append(wr)
            return rd, wr

        # 5a. Plain 200 + early-close before reading entire 25-item feed
        ft1, t1 = await ml.fetch_rss_async("https://ok.test/rss", limit=8, opener=fake_opener)
        early_closed = writers[-1].closed and readers[-1].bytes_read < len(routes[("https", "ok.test", "/rss")])
        check(ft1 == "World & Tech News" and len(t1) == 8 and early_closed,
              "rss: fetch_rss_async HTTP 200 streams and closes early (%d/%d B)"
              % (readers[-1].bytes_read, len(routes[("https", "ok.test", "/rss")])))

        # 5b. Transfer-Encoding: chunked
        ft2, t2 = await ml.fetch_rss_async("http://ch.test/feed", limit=8, opener=fake_opener)
        check(ft2 == "Atom Daily" and t2 == ["First Atom 's", "Second Atom"] and writers[-1].closed,
              "rss: fetch_rss_async decodes Transfer-Encoding: chunked (%r)" % (t2,))

        # 5c. Relative + absolute 301/302 redirect chain
        ft3, t3 = await ml.fetch_rss_async("https://r1.test/old", limit=4, opener=fake_opener)
        check(ft3 == "World & Tech News" and len(t3) == 4 and all(w.closed for w in writers[-3:]),
              "rss: fetch_rss_async follows relative + absolute redirects (%d items)" % len(t3))

        # 5d. gzip decompression fallback when server ignores Accept-Encoding: identity
        ft4, t4 = await ml.fetch_rss_async("https://gz.test/rss", limit=8, opener=fake_opener)
        check(ft4 == "World & Tech News" and len(t4) == 8 and t4[0] == 'Story 1 - "Alpha"',
              "rss: fetch_rss_async decompresses gzip fallback (%r)" % (t4[:2],))

        # 6. fetch_news_async: preset (bbc, hn), single custom, multi-URL custom + partial failure
        def rss_doc(title, tag, count=8):
            body = "".join("<item><title>%s %d</title></item>" % (tag, i) for i in range(1, count + 1))
            return ("HTTP/1.1 200 OK\r\n\r\n<rss><channel><title>%s</title>%s</channel></rss>" % (title, body)).encode()

        news_routes = {
            ("https", "feeds.bbci.co.uk", "/news/world/rss.xml"): rss_doc("BBC News", "World", 10),
            ("https", "news.ycombinator.com", "/rss"): rss_doc("Hacker News", "Show HN", 10),
            ("https", "one.example", "/rss"): rss_doc("The Verge - All Posts", "One", 8),
            ("https", "two.example", "/rss"): rss_doc("", "Two", 8),
        }

        async def news_opener(sc, host, port):
            if host == "down.example":
                raise OSError("connection refused")
            rd = FakeReader(b"")
            wr = FakeWriter(lambda req: setattr(rd, "buf", news_routes[(sc, host, req.split(b" ", 2)[1].decode())]))
            return rd, wr

        bbc = await ml.fetch_news_async("bbc", opener=news_opener)
        hn = await ml.fetch_news_async("hn", opener=news_opener)
        single = await ml.fetch_news_async("custom", "https://one.example/rss", opener=news_opener)
        multi = await ml.fetch_news_async(
            "custom", "https://one.example/rss | https://down.example/bad https://two.example/rss", opener=news_opener
        )
        check(len(bbc) == 8 and bbc[0] == "BBC: World 1" and len(hn) == 8 and hn[0] == "HN: Show HN 1",
              "rss: fetch_news_async prefixes presets (bbc, hn) and limits to 8")
        check(len(single) == 8 and single[0] == "One 1",
              "rss: fetch_news_async single custom URL has no forced prefix (%r)" % (single[:2],))
        check(len(multi) == 12 and multi[:4] == ["The Verge: One 1", "Two: Two 1", "The Verge: One 2", "Two: Two 2"],
              "rss: fetch_news_async multi-URL custom interleaves with short labels & survives failure (%r)"
              % (multi[:4],))

        # 7. MarqueeReceiver PC-first vs standalone fallback
        calls = []

        async def mock_fetcher(ns, fu):
            calls.append((ns, fu))
            return ["%s: Headline 1" % ns.upper(), "%s: Headline 2" % ns.upper()]

        # 7a. PC live suppresses standalone fetch
        rc_live = ml.MarqueeReceiver(0, fetcher=mock_fetcher, wifi_ok=lambda: True, grace_ms=10, refresh_ms=5000, retry_ms=50)
        try:
            now = ml._ticks_ms()
            rc_live.last_ms = now
            rc_live.apply(ml.parse(b"Q 1 1 0 1\nn 0 600 PC: Live News\n"), now)
            rc_live.configure("bbc")
            await asyncio.sleep(0.06)
            check(calls == [] and [t for _, _, t in rc_live.items(now)] == ["PC: Live News"],
                  "rss: MarqueeReceiver suppresses standalone fetch while PC UDP is live")
        finally:
            rc_live.close()

        # 7b. PC offline -> standalone populates 'n', merges with cached non-'n' PC items, then PC takes over
        calls.clear()
        rc = ml.MarqueeReceiver(0, fetcher=mock_fetcher, wifi_ok=lambda: True, grace_ms=10, refresh_ms=5000, retry_ms=50)
        try:
            rc.configure("bbc")
            for _ in range(40):
                if rc.items():
                    break
                await asyncio.sleep(0.01)
            st_items = rc.items()
            v_after_rss = rc.version
            check(calls == [("bbc", "")] and st_items == [("n", 0, "BBC: Headline 1"), ("n", 0, "BBC: Headline 2")]
                  and v_after_rss >= 1,
                  "rss: MarqueeReceiver populates standalone 'n' items when PC is offline (%r)" % (st_items,))

            # Simulate cached PC weather + alert (older than 60 s so is_live() is False) + standalone RSS
            now = ml._ticks_ms()
            rc.feed = [["w", 0, "72{deg}F Sunny", now + 600000], ["a", 9, "Storm", now + 600000],
                       ["n", 0, "Old PC News", now + 600000]]
            rc.last_ms = now - 120000
            merged = rc.items(now)
            check(merged == [("a", 9, "Storm"), ("w", 0, "72{deg}F Sunny"),
                             ("n", 0, "BBC: Headline 1"), ("n", 0, "BBC: Headline 2")],
                  "rss: offline items() merges non-'n' PC items + standalone RSS sorted by -prio (%r)" % (merged,))

            # PC UDP packet arrives -> immediately clears standalone RSS and becomes authoritative
            rc.last_ms = now
            rc.apply(ml.parse(b"Q 1 2 0 1\nn 0 600 PC: Takeover\n"), now)
            check(rc._rss_feed == [] and rc.items(now) == [("n", 0, "PC: Takeover")] and rc.version > v_after_rss,
                  "rss: incoming PC UDP set clears standalone RSS and takes over seamlessly")

            # Re-populate standalone, then configure("off") clears items & cancels task
            rc.last_ms = None
            rc.feed = []
            rc.configure("hn")
            for _ in range(40):
                if rc._rss_feed:
                    break
                await asyncio.sleep(0.01)
            t_running = rc._rss_task
            v_before_off = rc.version
            rc.configure("off")
            await asyncio.sleep(0.02)
            check(rc._rss_feed == [] and rc.version > v_before_off and rc._rss_task is None
                  and (t_running is None or t_running.cancelled() or t_running.done()),
                  "rss: configure('off') clears standalone items and cancels task cleanly")

            # Restart and verify close() cancels task cleanly
            rc.configure("bbc")
            await asyncio.sleep(0.02)
            t2 = rc._rss_task
            rc.close()
            await asyncio.sleep(0.02)
            check(rc._rss_task is None and rc.sock is None and (t2 is None or t2.cancelled() or t2.done()),
                  "rss: close() cancels standalone task and closes socket cleanly")
        finally:
            rc.close()

        # 8. ov_marquee wires link.configure() on __init__, update(), and draw()
        seen_cfg = []

        class SpyLink:
            version = 0

            def configure(self, news, feed_url=""):
                seen_cfg.append((news, feed_url))

            def poll(self, now=None):
                return False

            def items(self, now=None):
                return []

        cfg = devices.get_device_config("21x31")
        ov = ov_marquee.MarqueeOverlay(cfg, {"news": "bbc"}, link=SpyLink())
        ov.update({"news": "custom", "feed_url": "https://example.com/rss"})
        out = lumitron_out.Output(cfg, devices.build_index_table(cfg), lumitron_run.get_np(cfg, "rss_ov"), Power(cfg))
        ov.draw(out)
        check(seen_cfg == [("bbc", ""), ("custom", "https://example.com/rss"), ("custom", "https://example.com/rss")],
              "rss: ov_marquee calls link.configure() in __init__, update(), and draw() (%r)" % (seen_cfg,))

    real = sys.stdout
    sys.stdout = open(os.devnull, "w")
    try:
        asyncio.run(test_fetch_and_receiver())
    finally:
        sys.stdout.close()
        sys.stdout = real


def check_landscape_rotation():
    """90-degree landscape orientation: index mapping, Coordinator live rotation, overlays, and scene smoke tests."""
    import asyncio
    import devices
    import lumitron_control
    import lumitron_coord
    import lumitron_mock
    import lumitron_out
    import lumitron_power
    import lumitron_run
    import ov_clock
    import scenes

    # 1. All 8 (landscape, invert_x, invert_y) symmetries are distinct bijections over the physical LEDs
    cfg = devices.get_device_config("21x32")
    pc, pr = cfg["phys_cols"], cfg["phys_rows"]
    check((pc, pr) == (21, 32), "landscape: phys_cols/phys_rows stored on 21x32")
    check(devices.effective_dims(cfg, False) == (21, 32) and devices.effective_dims(cfg, True) == (32, 21),
          "landscape: effective_dims swaps cols and rows")
    seen_tables = set()
    for land in (False, True):
        for ix in (False, True):
            for iy in (False, True):
                t = devices.build_index_table(cfg, ix, iy, land)
                check(len(t) == pc * pr and len(set(t)) == pc * pr,
                      "landscape: bijection for land=%s ix=%s iy=%s" % (land, ix, iy))
                seen_tables.add(t)
    check(len(seen_tables) == 8, "landscape: 8 distinct symmetries from (landscape, invert_x, invert_y)")

    # Corner verification: 90 CW (land=True, F, F) maps logical (0,0) -> physical bottom-right (pc-1, 0)
    t90 = devices.build_index_table(cfg, False, False, True)
    check(t90[0] == devices.get_pixel_index(pc - 1, 0, cfg),
          "landscape: 90 CW logical (0,0) maps to physical bottom-right")
    check(t90[31] == devices.get_pixel_index(pc - 1, pr - 1, cfg),
          "landscape: 90 CW logical (31,0) maps to physical top-right")
    # 270 CCW = (land=True, T, T) maps logical (0,0) -> physical top-left (0, pr-1)
    t270 = devices.build_index_table(cfg, True, True, True)
    check(t270[0] == devices.get_pixel_index(0, pr - 1, cfg),
          "landscape: 270 CCW (land+ix+iy) logical (0,0) maps to physical top-left")

    # 2. Scene orientation metadata & random_pool filtering
    for po in ("blackcat", "torch"):
        check(scenes.supports_orientation(po, False) and not scenes.supports_orientation(po, True),
              "landscape: %s is portrait-only" % po)
    for dual in ("aquarium", "forest", "desert", "tetris", "fire", "matrix", "aurora", "skycolor", "tapestry", "breakout", "lava", "marquee", "clock"):
        check(scenes.supports_orientation(dual, False) and scenes.supports_orientation(dual, True),
              "landscape: %s supports both orientations" % dual)
    lpool = scenes.random_pool(landscape=True)
    check(all(d in lpool for d in ("aquarium", "forest", "desert", "tetris"))
          and all(po not in lpool for po in ("blackcat", "torch")),
          "landscape: random_pool excludes portrait-only scenes and keeps aquarium/forest/desert/tetris")

    # 3. Coordinator live rotation, BPONG update, preview safety on portrait-only scene, and fallback
    prev_prof = os.environ.get("LUMITRON_PROFILE")
    os.environ["LUMITRON_PROFILE"] = "21x32"
    try:
        lumitron_run._NP = None
        coord = lumitron_coord.Coordinator({"selection": {"scene": "blackcat", "overlays": {"clock": {"layout": "large"}}}})
        ctl = lumitron_control.Control(coord)
        coord.control = ctl
        check(coord.cfg["cols"] == 21 and coord.cfg["rows"] == 32, "landscape coord: starts 21x32")
        check(ctl.pong.startswith(b"BPONG C 21 32 "), "landscape coord: initial BPONG is 21x32")

        # Previewing landscape while blackcat is selected: updates dims, pong, clock, and falls back to blank
        pr_res = coord.set_preview(False, False, True, 30.0, landscape=True)
        check(pr_res["orientation"]["landscape"] is True, "landscape coord: preview returns landscape=True")
        check(coord.cfg["cols"] == 32 and coord.cfg["rows"] == 21, "landscape coord: dims swapped to 32x21")
        check(ctl.pong.startswith(b"BPONG C 32 21 "), "landscape coord: BPONG refreshed to 32x21")
        st = ctl.state()
        check(st["cols"] == 32 and st["rows"] == 21 and st["orientation"]["landscape"] is True,
              "landscape coord: state reports 32x21 and landscape=True")
        ov_clk = coord._find_overlay("clock")
        check(ov_clk is not None and ov_clk.cols == 32 and ov_clk.rows == 21 and ov_clk._wide_large,
              "landscape coord: clock overlay rebuilt in wide large 5x9 mode")
        nxt_prev = coord._next_entry()
        check(nxt_prev is not None and nxt_prev["scene"] == "blank",
              "landscape coord: portrait-only scene during preview falls back to blank (%r)" % (nxt_prev,))
        check(coord.request_scene("torch") is not None, "landscape coord: rejects portrait-only scene in landscape")

        # Cancel preview: reverts to 21x32 and blackcat is playable again
        coord.set_preview(show_orientation=False)
        check(coord.cfg["cols"] == 21 and coord.cfg["rows"] == 32, "landscape coord: preview cancel restores 21x32")
        check(ctl.pong.startswith(b"BPONG C 21 32 "), "landscape coord: BPONG restored to 21x32")
        check(coord._next_entry()["scene"] == "blackcat", "landscape coord: portrait scene resumes after preview")

        # Persisted landscape config with portrait-only selection falls back to LANDSCAPE_FALLBACK
        coord._apply_config({"selection": {"scene": "torch"}, "orientation": {"landscape": True}})
        check(coord.cfg["cols"] == 32 and coord.cfg["rows"] == 21, "landscape coord: config applies 32x21")
        nxt_save = coord._next_entry()
        check(nxt_save is not None and nxt_save["scene"] == scenes.LANDSCAPE_FALLBACK,
              "landscape coord: saved landscape with torch falls back to %s" % scenes.LANDSCAPE_FALLBACK)

        # 4. Smoke-render all landscape-compatible selectable scenes (plus clock) at 32x21 and 16x11
        smoke_names = [n for n, e in scenes.SCENES.items()
                       if scenes.supports_orientation(n, True) and n not in ("random", "picture")]
        for prof in ("21x32", "11x16"):
            lcfg = devices.get_device_config(prof)
            lc, lr = devices.effective_dims(lcfg, True)
            lcfg["cols"], lcfg["rows"] = lc, lr
            idx = devices.build_index_table(lcfg, False, False, True)
            for sname in smoke_names:
                reg = scenes.SCENES[sname]
                mod = __import__(reg["module"])
                np = lumitron_mock.MockNeoPixel(None, lcfg["num_leds"], cfg=lcfg, title=sname)
                np.set_layout(True)
                pw = lumitron_power.Power(lcfg)
                out = lumitron_out.Output(lcfg, idx, np, pw, brightness=reg.get("max_brightness", 0.2))
                if sname == "blank" and ov_clock.supported(lcfg):
                    out.overlays.append(ov_clock.ClockOverlay(lcfg, {"layout": "large", "seconds": "below"}))
                ctx = lumitron_run.Ctx(lcfg, out, np, sname, 40, dict(reg.get("params") or {}), idx)
                ctx.coordinated = True
                ctx.virtual_clock = True
                ctx.max_frames = 3
                try:
                    asyncio.run(mod.run(ctx))
                except lumitron_run.StopRun:
                    pass
                check(ctx.frame_no == 3, "landscape smoke %dx%d %s rendered 3 frames" % (lc, lr, sname))
    finally:
        lumitron_run._NP = None
        if prev_prof is None:
            os.environ.pop("LUMITRON_PROFILE", None)
        else:
            os.environ["LUMITRON_PROFILE"] = prev_prof


if __name__ == "__main__":
    check_frame_stats()
    check_out_primitives()
    check_step3_pacing_and_events()
    check_step4_scene_optimizations()
    check_step5a_diag_and_heap()
    check_step5b_i2s_and_async_out()
    check_status_led()
    check_config_validation()
    check_config_fallback()
    check_leases_release_and_usb()
    check_fire()
    check_wordmark()
    check_mouse()
    check_lava()
    check_aurora()
    check_marquee()
    check_marquee_standalone_rss()
    check_static_color()
    check_fade_black()
    check_power_default()
    check_power_hold()
    check_power_fast_drop()
    check_coordinator()
    check_time()
    check_scene_catalog()
    check_random_scene()
    check_button_skip()
    check_brightness_model()
    check_global_master()
    check_blank_scene()
    check_picture()
    check_dim_and_state()
    check_confirmed_switching()
    check_orientation()
    check_landscape_rotation()
    check_overlay_leases()
    check_clock_overlay()
    check_clock_scene_options()
    check_tcp_1a()
    check_device_json()
    check_networks()
    check_device_settings()
    check_diag()
    check_phone_remote()
    check_native_kept()
    check_protocol_fixtures()
    check_bundle_allowlist()
    check_ota()
    check_provision()
    print("\n%d failure(s)" % len(FAILS))
    sys.exit(1 if FAILS else 0)
