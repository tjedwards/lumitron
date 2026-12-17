#!/usr/bin/env python3
"""Lumitron hardware round-trip through the lumitron daemon's REST API.

Drives ``/lumitron/*`` (and ``/mouse``, ``/screen``) on a running daemon and checks what the panel
reports, both through ``GET /lumitron/state`` and straight from the panel (UDP ``state``, read only).
Needs the daemon running and the panel online. It changes the selection and the settings, then
puts lumitron.json back as it found it (``PUT /lumitron/config`` with the snapshot) and waits for
the panel to return to that selection.

  .venv/bin/python tools/lumitron_hw_roundtrip.py                 # every default check
  .venv/bin/python tools/lumitron_hw_roundtrip.py --only scenes,clock --out /tmp/r.json
  .venv/bin/python tools/lumitron_hw_roundtrip.py --only reboot   # opt-in: mpremote reset

Checks marked opt-in run only when named in ``--only``. Exit code 0 = no FAIL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from lumitron_host.lumitron_client import LumitronClient  # noqa: E402
from lumitron_host.lumitron_config import LUMITRON_CONFIG_PATH  # noqa: E402

CONFIRM_MAX_S = 1.5   # plan 5, phase 3: click-to-play target (parallax scenes take ~4 s with .py on flash)
CONFIRM_WAIT_S = 10.0  # > lumitron_switch.SWITCH_TIMEOUT_S
PUSH_MAX_S = 12.0     # debounce (1 s) + check_config + put_config, longer while the panel loads a scene
SKIP_SCENES = ("screen",)  # a lease scene: started by the screen mirror, not selected
ORIENT_WAIT_S = 12.0  # a preview restarts the scene: forest / desert reload for ~4 s
PANEL_UDP_PORT = 5007      # overridden by --panel-udp-port (the fake panel in a dry run)


class Fail(Exception):
    pass


class Abort(Fail):
    """A definite failure: wait_for stops polling at once."""


# --------------------------------------------------------------------------- transport


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, body: Any = None, timeout: float = 10.0) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "X-Lumitron": "roundtrip"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw)
            except ValueError:
                return e.code, raw.decode(errors="replace")

    def ok(self, method: str, path: str, body: Any = None) -> Any:
        code, res = self.call(method, path, body)
        if code != 200:
            raise Fail(f"{method} {path} {json.dumps(body)} -> {code} {res}")
        return res

    def state(self) -> dict[str, Any]:
        return self.ok("GET", "/lumitron/state")


def panel_token() -> str:
    try:
        pc = json.loads(LUMITRON_CONFIG_PATH.read_text()).get("pc") or {}
        return str(pc.get("token") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def panel_state(host: str) -> dict[str, Any]:
    """The panel's own UDP ``state`` reply (read only; no LED flash, no lease)."""

    async def go() -> dict[str, Any]:
        c = LumitronClient(token=panel_token(), udp_port=PANEL_UDP_PORT)
        await c.open()
        try:
            return await c.request(host, "state", timeout=0.4, tries=4)
        finally:
            c.close()

    return asyncio.run(go())


def wait_for(what: str, fn: Callable[[], Any], timeout: float, every: float = 0.05) -> tuple[Any, float]:
    """Poll ``fn`` until it returns something truthy; returns (value, seconds)."""
    t0 = time.monotonic()
    last: Any = None
    while True:
        try:
            last = fn()
        except Abort:
            raise
        except Exception as e:  # noqa: BLE001  (a lost UDP reply while the panel compiles a scene)
            last = f"error: {e.__class__.__name__}: {e}"
        else:
            if last:
                return last, time.monotonic() - t0
        if time.monotonic() - t0 > timeout:
            raise Fail(f"timeout after {timeout:.1f}s waiting for {what} (last: {str(last)[:300]})")
        time.sleep(every)


# --------------------------------------------------------------------------- the run


class Run:
    def __init__(self, api: Api):
        self.api = api
        self.results: list[dict[str, Any]] = []
        self.host: str | None = None
        self.names: list[str] = []
        self.snapshot: dict[str, Any] | None = None
        self.mouse_saved: bool | None = None

    # -- helpers
    def rec(self, check: str, status: str, evidence: str) -> None:
        self.results.append({"check": check, "status": status, "evidence": evidence})
        print(f"  [{status}] {check}: {evidence}", flush=True)

    def pstate(self) -> dict[str, Any]:
        assert self.host
        return panel_state(self.host)

    def idle(self, st: dict[str, Any]) -> bool:
        if st["switching"]["status"] == "failed":
            raise Abort(f"switch failed: {st['switching']}")
        return st["switching"]["status"] == "idle"

    def pushed(self, before_hash: Any = None, timeout: float = PUSH_MAX_S) -> tuple[str, float]:
        """Wait until the debounced push has landed (no push pending, no error). With
        ``before_hash``: the panel's config_hash must also have changed."""
        def done() -> Any:
            st = self.api.state()
            if st["push"]["error"]:
                raise Abort(f"push error: {st['push']['error']}")
            h = st["reported"]["config_hash"]
            if st["push"]["pending"] or (before_hash is not None and h == before_hash):
                return None
            # the panel itself agrees (not just the daemon's cache)
            return h if self.pstate().get("config_hash") == h else None
        time.sleep(0.2)
        return wait_for("config push", done, timeout)

    def select(self, scene: str) -> dict[str, Any]:
        return self.api.ok("POST", "/lumitron/select", {"scene": scene})

    def confirm(self, scene: str, seq_before: Any, timeout: float = CONFIRM_WAIT_S) -> tuple[dict[str, Any], float]:
        def ok() -> Any:
            st = self.api.state()
            if st["switching"]["status"] == "failed":
                raise Abort(f"switch failed: {st['switching']}")
            r = st["reported"]
            if r["scene"] != scene or not self.idle(st):
                return None
            seq = r.get("scene_seq")
            if isinstance(seq_before, int) and isinstance(seq, int) and seq <= seq_before:
                return None
            return st
        return wait_for(f"scene {scene} confirmed", ok, timeout, every=0.03)

    def settings(self, patch: dict[str, Any], expect: int = 200) -> Any:
        code, res = self.api.call("PUT", "/lumitron/settings", patch)
        if code != expect:
            raise Fail(f"PUT /lumitron/settings {json.dumps(patch)} -> {code} {res} (expected {expect})")
        return res

    def clock(self, patch: dict[str, Any], expect: int = 200) -> Any:
        code, res = self.api.call("PUT", "/lumitron/overlay/clock", patch)
        if code != expect:
            raise Fail(f"PUT /lumitron/overlay/clock {json.dumps(patch)} -> {code} {res} (expected {expect})")
        return res

    def est_ma(self, n: int = 8) -> float:
        vals = []
        for _ in range(n):
            try:
                vals.append(float(self.pstate().get("est_ma") or 0))
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.15)
        if not vals:
            raise Fail("no est_ma readings")
        vals.sort()
        return vals[len(vals) // 2]

    def go_scene(self, scene: str) -> None:
        st = self.api.state()
        if st["reported"]["scene"] == scene and st["desired"]["selection"]["scene"] == scene \
                and st["switching"]["status"] == "idle":
            return
        self.select(scene)
        self.confirm(scene, None)

    def clock_on(self) -> bool:
        return self.api.state()["desired"]["selection"].get("overlays", {}).get("clock") not in (None, False)

    def overlay(self, show: bool) -> str:
        """Turn the clock overlay on / off through the API and wait for the panel to show it."""
        was = self.clock_on()
        h0 = self.api.state()["reported"]["config_hash"]
        self.api.ok("POST", "/lumitron/select", {"overlay": "clock", "show": show})
        if was != show:
            self.pushed(h0)
        v, dt = wait_for(f"panel clock overlay {'on' if show else 'off'}",
                         lambda: bool((self.pstate().get("overlays") or {}).get("clock")) == show, 4.0, 0.2)
        return f"clock {'on' if show else 'off'}: panel overlays {self.pstate().get('overlays')}"

    def mouse(self) -> dict[str, Any]:
        return self.api.ok("GET", "/mouse")

    def packets_grow(self, secs: float) -> int:
        a = self.mouse().get("packets_sent", 0)
        time.sleep(secs)
        return self.mouse().get("packets_sent", 0) - a

    def mouse_peer(self, timeout: float = 8.0) -> float:
        """The tracker found the panel's mouse port (UDP 5005 answers only once the scene runs)."""
        return wait_for("mouse peer", lambda: self.mouse().get("peers"), timeout, 0.2)[1]

    # -- checks
    def c_preflight(self) -> None:
        st = self.api.state()
        r = st["reported"]
        if not (st["enabled"] and st["host"] and r["online"]):
            raise Fail(f"panel not online: enabled={st['enabled']} host={st['host']} online={r['online']}")
        if st["suspended"]:
            raise Fail("the daemon thinks the system is suspended")
        self.host = st["host"]
        p = self.pstate()
        cat = self.api.ok("GET", "/lumitron/scenes")
        self.names = [s["name"] for s in cat["scenes"]]
        cfg = self.api.ok("GET", "/lumitron/config")
        if cfg.get("error") or not isinstance(cfg.get("config"), dict):
            raise Fail(f"GET /lumitron/config: {cfg.get('error')}")
        self.snapshot = cfg
        self.mouse_saved = self.mouse().get("enabled")
        self.rec("preflight", "PASS",
                 f"host {self.host} boot_id {r['boot_id']} scene {r['scene']} seq {r.get('scene_seq')} "
                 f"selection {st['desired']['selection']} panel selection {p.get('selection')} "
                 f"config_hash {r['config_hash']} (panel {p.get('config_hash')}) rail {r['rail']} "
                 f"led {r['led']} time_valid {r['time_valid']} orientation {p.get('orientation')} "
                 f"overlays {p.get('overlays')} catalog({cat['source']}) {self.names}; "
                 f"push {st['push']} switching {st['switching']} error {st['error']!r}")

    def c_scenes(self) -> None:
        names = [n for n in self.names if n not in SKIP_SCENES]
        times, slow = [], []
        for name in names + [names[0]]:
            st = self.api.state()
            seq0 = st["reported"].get("scene_seq") if st["reported"]["scene"] != name else None
            t0 = time.monotonic()
            self.select(name)
            st2, _ = self.confirm(name, seq0)
            dt = time.monotonic() - t0
            err = st2["reported"].get("scene_error")
            times.append(f"{name} {dt:.2f}s (seq {seq0}->{st2['reported'].get('scene_seq')})")
            if dt > CONFIRM_MAX_S:
                slow.append(f"{name} {dt:.2f}s")
            if isinstance(err, dict) and err.get("scene") == name:
                raise Fail(f"{name}: scene_error {err}")
        h, dt = self.pushed()
        sel = self.pstate().get("selection")
        if not sel or sel.get("scene") != names[0]:
            raise Fail(f"panel selection {sel} after the pushes, expected {names[0]}")
        ev = "; ".join(times) + f"; panel selection {sel}, config_hash {h} agreed by panel + daemon"
        if slow:
            ev += f". Over the {CONFIRM_MAX_S} s target (no switch failed): {', '.join(slow)}"
        self.rec("scenes", "PASS", ev)

    def c_fast_clicks(self) -> None:
        cur = self.api.state()["reported"]["scene"]
        fast = [n for n in ("blank", "clock", "matrix", "fire") if n in self.names and n != cur]
        pick = (fast + [n for n in self.names if n not in SKIP_SCENES + (cur, "mouse") and n not in fast])[:3]
        if len(pick) < 3:
            raise Fail(f"need 3 scenes besides {cur}: {self.names}")
        seen: list[Any] = []
        t0 = time.monotonic()
        for n in pick:
            self.select(n)
            time.sleep(0.08)
        last = pick[-1]

        def ok() -> Any:
            st = self.api.state()
            seen.append(st["reported"]["scene"])
            return st if st["reported"]["scene"] == last and self.idle(st) \
                and st["desired"]["selection"]["scene"] == last else None
        st, _ = wait_for(f"last click {last} wins", ok, 2 * CONFIRM_WAIT_S, every=0.05)
        dt = time.monotonic() - t0
        h, _ = self.pushed()
        sel = (self.pstate().get("selection") or {}).get("scene")
        if sel != last:
            raise Fail(f"panel selection {sel}, expected {last}")
        order = [s for i, s in enumerate(seen) if i == 0 or s != seen[i - 1]]
        self.rec("fast_clicks", "PASS", f"clicked {pick} 80 ms apart -> {last} in {dt:.2f}s, "
                 f"reported sequence {order}, switching {st['switching']}, panel selection {sel}, hash {h}")

    def c_scene_error(self) -> None:
        """A scene the panel refuses: 400/404 from the API, nothing switches, no stuck state."""
        cur = self.api.state()["reported"]["scene"]
        code, res = self.api.call("POST", "/lumitron/select", {"scene": "does_not_exist"})
        st = self.api.state()
        if code == 200 or st["reported"]["scene"] != cur or st["desired"]["selection"]["scene"] != cur:
            raise Fail(f"unknown scene -> {code} {res}; reported {st['reported']['scene']}, "
                       f"desired {st['desired']['selection']}")
        self.rec("scene_error", "PASS", f"unknown scene -> {code} {json.dumps(res)}; panel stays on {cur}")

    def c_clock(self) -> None:
        self.go_scene("blank" if "blank" in self.names else self.names[0])
        api = self.api
        ev = [f"time_valid {self.pstate().get('time_valid')}"]
        ev.append(self.overlay(False))
        h0 = api.state()["reported"]["config_hash"]
        self.clock({"layout": "stack"})  # while off: only remembered
        time.sleep(1.5)
        st = api.state()
        if st["desired"]["selection"].get("overlays", {}).get("clock") is not False or st["push"]["pending"] \
                or st["reported"]["config_hash"] != h0:
            raise Fail(f"a patch while off changed the panel: {st['desired']['selection']} push {st['push']} "
                       f"hash {h0} -> {st['reported']['config_hash']}")
        ev.append(self.overlay(True))
        clk = api.state()["desired"]["selection"]["overlays"]["clock"]
        if clk.get("layout") != "stack":
            raise Fail(f"remembered layout not brought back: {clk}")
        ev.append(f"patch while off: remembered (layout stack), config_hash {h0} unchanged until on")
        for patch in ({"layout": "large", "seconds": "bar", "sep": "blink"},
                      {"layout": "row", "seconds": "below", "anchor": "bl", "offset": [1, 0]},
                      {"colors": {"hours": [255, 0, 0]}},
                      {"blocking": "box", "box_pct": 60, "format": "12h"},
                      {"behavior": "periodic", "period_s": 20, "show_s": 5},
                      {"behavior": "always", "brightness": 0.2, "format": "24h"},
                      {"colors": {"hours": None}, "offset": None, "blocking": "shadow", "brightness": None}):
            h0 = api.state()["reported"]["config_hash"]
            self.clock(patch)
            h, dt = self.pushed(h0)
            clk = api.state()["desired"]["selection"]["overlays"]["clock"]
            p = self.pstate()
            if p.get("scene_error") or p.get("boot_id") != api.state()["reported"]["boot_id"]:
                raise Fail(f"{patch}: panel {p.get('scene_error')} boot {p.get('boot_id')}")
            ev.append(f"{json.dumps(patch)} -> hash {h} in {dt:.1f}s, overlays {p.get('overlays')}")
        if "hours" in clk.get("colors", {}) or "offset" in clk or "brightness" in clk:
            raise Fail(f"null did not drop keys: {clk}")
        if (self.pstate().get("overlays") or {}).get("clock") is not True:
            raise Fail(f"clock not visible after patches: {self.pstate().get('overlays')}")
        for bad in ({"layout": "huge"}, {"bogus": 1}, {"colors": {"hours": [300, 0, 0]}}, {"offset": [99, 0]}, {}):
            res = self.clock(bad, expect=422)
            ev.append(f"{json.dumps(bad)} -> 422")
        ev.append(f"final clock {json.dumps(clk)}")
        self.rec("clock", "PASS", " | ".join(ev))

    def drawn_clock(self, label: str, want: dict[str, Any], timeout: float = 12.0) -> str:
        """Wait until the panel's state reply says the clock is drawn with ``want`` (its ``clock`` field)."""
        v, dt = wait_for(label, lambda: (c := self.pstate().get("clock") or {})
                         and all(c.get(k) == x for k, x in want.items()) and c, timeout, 0.25)
        return f"{label}: {json.dumps(v)} ({dt:.1f}s)"

    def c_clock_scenes(self) -> None:
        """Per-scene clock options: a scene's own options on that scene, the global ones on the others,
        global edits do not leak into the customized scene, "use global" (null) drops them."""
        api = self.api
        own_sc = "blank" if "blank" in self.names else self.names[0]
        other = next(n for n in ("fire", "matrix", "forest", "desert") if n in self.names and n != own_sc)
        self.go_scene(own_sc)
        ev = [self.overlay(True)]
        self.settings({"scenes": {own_sc: {"clock": None}, other: {"clock": None}}})
        self.clock({"layout": "row", "anchor": "tr", "blocking": "box", "opacity": 50})
        self.pushed()
        ev.append(self.drawn_clock(f"{own_sc} global", {"layout": "row", "anchor": "tr", "opacity": 50}))
        h0 = api.state()["reported"]["config_hash"]
        self.clock({"scene": own_sc, "layout": "large", "blocking": "shadow", "opacity": 80})
        self.pushed(h0)
        own = api.state()["desired"]["settings"]["scenes"][own_sc]["clock"]
        if own.get("anchor") != "tr" or own.get("layout") != "large":
            raise Fail(f"the first scene edit should start from the global options: {own}")
        ev.append(self.drawn_clock(f"{own_sc} own", {"layout": "large", "blocking": "shadow", "opacity": 80}))
        self.go_scene(other)
        ev.append(self.drawn_clock(f"{other} global", {"layout": "row", "blocking": "box", "opacity": 50}))
        h0 = api.state()["reported"]["config_hash"]
        self.clock({"anchor": "bl"})
        self.pushed(h0)
        ev.append(self.drawn_clock(f"{other} global edit", {"layout": "row", "anchor": "bl"}))
        self.go_scene(own_sc)
        ev.append(self.drawn_clock(f"{own_sc} own, no leak", {"layout": "large", "anchor": "tr", "opacity": 80}))
        h0 = api.state()["reported"]["config_hash"]
        self.settings({"scenes": {own_sc: {"clock": None}}})
        self.pushed(h0)
        ev.append(self.drawn_clock(f"{own_sc} use global", {"layout": "row", "anchor": "bl", "opacity": 50}))
        if api.state()["desired"]["settings"]["scenes"].get(own_sc, {}).get("clock") is not None:
            raise Fail("use global did not drop the scene's clock options")
        self.clock({"scene": "no-such-scene", "layout": "row"}, expect=422)
        self.clock({"scene": own_sc, "opacity": 101}, expect=422)
        ev.append("unknown scene / bad option -> 422")
        self.rec("clock_scenes", "PASS", " | ".join(ev))

    def c_clock_opacity(self) -> None:
        """Opacity darkens the scene behind the box / shadow: the LED current falls as it rises; a legacy
        box_pct patch is stored and drawn as opacity = 100 - box_pct."""
        api = self.api
        scene = "forest" if "forest" in self.names else self.names[0]
        self.go_scene(scene)
        ev = [self.overlay(True)]
        self.settings({"scenes": {scene: {"clock": None}}})
        if self.pstate().get("rail") != "main":
            raise Fail(f"rail {self.pstate().get('rail')}: the ACL would flatten the comparison")
        ma = {}
        for label, patch in (("box 0 %", {"layout": "large", "anchor": "center", "blocking": "box", "opacity": 0,
                                          "brightness": 0.02}),
                             ("box 100 %", {"opacity": 100}), ("shadow 100 %", {"blocking": "shadow"})):
            self.clock(patch)
            self.pushed()
            ev.append(self.drawn_clock(label, {"opacity": patch.get("opacity", 100)}))
            time.sleep(1.5)
            ma[label] = self.est_ma(16)
        self.clock({"box_pct": 25, "blocking": "box"})
        self.pushed()
        clk = api.state()["desired"]["selection"]["overlays"]["clock"]
        if clk.get("opacity") != 75 or "box_pct" in clk:
            raise Fail(f"legacy box_pct 25 should be stored as opacity 75: {clk}")
        ev.append(self.drawn_clock("legacy box_pct 25", {"blocking": "box", "opacity": 75}))
        ev.append("est mA " + ", ".join(f"{k} {v:.0f}" for k, v in ma.items()))
        # the scene animates: only the big, certain differences (the shadow covers far fewer pixels)
        if not (ma["box 100 %"] < 0.92 * ma["box 0 %"] and ma["shadow 100 %"] < ma["box 0 %"]):
            raise Fail(f"LED current did not follow the opacity (box 100 % and shadow 100 % < box 0 %). {' | '.join(ev)}")
        self.rec("clock_opacity", "PASS", " | ".join(ev) + " (look of shadow / opacity: NEEDS-USER)")

    def c_brightness(self) -> None:
        """est_ma includes ~0.6 mA per LED at rest: compare above the blank floor, clock off, main rail."""
        scene = "forest" if "forest" in self.names else self.names[0]
        if self.clock_on():
            self.overlay(False)
        self.settings({"brightness": {"standard": 1.0, "hdr": 1.0}, "scenes": {scene: None}})
        self.pushed()
        self.go_scene("blank")
        time.sleep(1.0)
        floor = self.est_ma()
        self.go_scene(scene)
        if self.pstate().get("rail") != "main":
            raise Fail(f"rail {self.pstate().get('rail')}: the ACL would flatten the comparison")
        time.sleep(1.5)
        steps = []

        def step(label: str, patch: dict[str, Any]) -> float:
            h0 = self.api.state()["reported"]["config_hash"]
            self.settings(patch)
            self.pushed(h0)
            time.sleep(1.5)
            v = self.est_ma() - floor
            steps.append(f"{label} {v:.0f}")
            return v

        full = self.est_ma() - floor
        steps.append(f"global 1.0 {full:.0f}")
        low = step("global 0.3", {"brightness": {"standard": 0.3}})
        over = step("per-scene 1.0 over global 0.3", {"scenes": {scene: {"brightness": 1.0}}})
        hdr0 = step("+ per-scene hdr 0", {"scenes": {scene: {"hdr": 0.0}}})
        back = step("per-scene reset (null) -> global 0.3", {"scenes": {scene: None}})
        self.settings({"brightness": {"standard": 1.0, "hdr": 1.0}})
        self.pushed()
        sets = self.api.state()["desired"]["settings"]
        bad = []
        for patch in ({"brightness": {"standard": 1.5}}, {"scenes": {scene: {"brightness": -0.1}}},
                      {"brightness": {"nope": 1}}):
            code, _ = self.api.call("PUT", "/lumitron/settings", patch)
            if code != 422:
                bad.append(f"{patch} -> {code}")
        ev = (f"{scene} LED mA above the blank floor ({floor:.0f} mA): " + ", ".join(steps)
              + f"; settings back to {sets['brightness']} scenes {sets['scenes']}; invalid patches 422")
        if bad:
            raise Fail(f"invalid patches accepted: {bad}. {ev}")
        if not (low < 0.6 * full and over > 1.5 * low and back < 0.7 * over):
            raise Fail(f"LED current did not follow the brightness settings. {ev}")
        self.rec("brightness", "PASS", ev + " (HDR look: NEEDS-USER)")

    def c_orientation(self) -> None:
        api = self.api
        ev = []

        def orient() -> tuple[bool, bool, bool]:
            p = self.pstate()
            o = p.get("orientation") or {}
            return bool(o.get("invert_x")), bool(o.get("invert_y")), bool((p.get("overlays") or {}).get("orientation"))

        saved = api.state()["desired"]["settings"]["orientation"]
        base = (bool(saved["invert_x"]), bool(saved["invert_y"]))
        flip = (not base[0], base[1])
        # preview, change the flags, cancel
        for flags in (flip, (base[0], not base[1])):
            api.ok("POST", "/lumitron/orientation-preview", {"show": True, "invert_x": flags[0], "invert_y": flags[1]})
            v, dt = wait_for(f"preview {flags}", lambda: (o := orient()) == (*flags, True) and o, ORIENT_WAIT_S, 0.1)
            ev.append(f"preview {flags} -> panel {v} in {dt:.2f}s")
        api.ok("POST", "/lumitron/orientation-preview", {"show": False})
        v, dt = wait_for("cancel reverts", lambda: (o := orient()) == (*base, False) and o, ORIENT_WAIT_S, 0.1)
        ev.append(f"cancel -> panel {v} in {dt:.2f}s")
        # preview + confirm, the manager's order: save the flags, then end the preview
        both = (not base[0], not base[1])
        api.ok("POST", "/lumitron/orientation-preview", {"show": True, "invert_x": both[0], "invert_y": both[1]})
        wait_for("preview both", lambda: orient() == (*both, True), ORIENT_WAIT_S, 0.1)
        h0 = api.state()["reported"]["config_hash"]
        self.settings({"orientation": {"invert_x": both[0], "invert_y": both[1]}})
        api.ok("POST", "/lumitron/orientation-preview", {"show": False})
        seen = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < ORIENT_WAIT_S:
            try:
                o = orient()
            except Exception:  # noqa: BLE001
                continue
            if not seen or seen[-1][1] != o:
                seen.append((round(time.monotonic() - t0, 2), o))
            time.sleep(0.1)
        self.pushed(h0)
        v = orient()
        ev.append(f"confirm -> panel sequence {seen}")
        if v != (*both, False):
            raise Fail(f"confirmed flags not kept after the preview ended: {v}. {ev}")
        flicker = any(o[:2] == base for _, o in seen)
        # back to the saved flags
        h0 = api.state()["reported"]["config_hash"]
        self.settings({"orientation": {"invert_x": base[0], "invert_y": base[1]}})
        self.pushed(h0)
        v, dt = wait_for("back to the saved flags", lambda: (o := orient()) == (*base, False) and o, ORIENT_WAIT_S, 0.1)
        ev.append(f"reset -> panel {v}")
        if flicker:
            raise Fail("confirm flickers: the panel went back to the old flags before the push landed. "
                       + "; ".join(ev))
        self.rec("orientation", "PASS", "; ".join(ev) + " (letters / edges: NEEDS-USER)")

    def c_status_led(self) -> None:
        h0 = self.api.state()["reported"]["config_hash"]
        self.settings({"status_led": {"level": 0.5, "states": {"ok_pc": {"color": [0, 0, 255]},
                                                               "wifi": {"n": 3}}}})
        h, dt = self.pushed(h0)
        st = self.api.state()
        bad = []
        for patch in ({"status_led": {"states": {"ok": {"n": 2}}}},
                      {"status_led": {"states": {"ok": {"color": [256, 0, 0]}}}},
                      {"status_led": {"states": {"nope": {"color": [1, 2, 3]}}}},
                      {"status_led": {"level": 2}}):
            code, _ = self.api.call("PUT", "/lumitron/settings", patch)
            if code != 422:
                bad.append(f"{patch} -> {code}")
        if bad:
            raise Fail(f"invalid LED patches accepted: {bad}")
        time.sleep(0.5)
        self.rec("status_led", "PASS",
                 f"level 0.5 + ok_pc blue + wifi n=3 pushed {h} in {dt:.1f}s; panel led {self.pstate().get('led')} "
                 f"(REST {st['reported']['led']}); desired {json.dumps(st['desired']['settings']['status_led'])[:160]}; "
                 f"invalid patches 422 (the colors: NEEDS-USER)")

    def c_lock_idle(self) -> None:
        st0 = self.api.state()
        h0 = st0["reported"]["config_hash"]
        self.settings({"lock_idle": {"action": "dim", "level": 0.3}})
        st = self.api.state()
        if st["desired"]["settings"]["lock_idle"] != {"action": "dim", "level": 0.3}:
            raise Fail(f"lock_idle not stored: {st['desired']['settings']['lock_idle']}")
        time.sleep(PUSH_MAX_S / 2)
        st = self.api.state()
        if st["push"]["pending"] or st["reported"]["config_hash"] != h0:
            raise Fail(f"lock_idle (PC-only) changed the panel config: {h0} -> {st['reported']['config_hash']}")
        if st["intent"]["dim"] is not None:
            raise Fail(f"intent dim {st['intent']} while unlocked")
        code, _ = self.api.call("PUT", "/lumitron/settings", {"lock_idle": {"action": "off"}})
        if code != 422:
            raise Fail(f"lock_idle action off -> {code}")

        def dim_near(x: float) -> Any:
            d = self.pstate().get("dim")
            return isinstance(d, (int, float)) and abs(d - x) < 0.05 and {"dim": d}

        # the lease path the lock setting uses: a manual dim lease, then its release
        self.api.ok("POST", "/lumitron/dim", {"level": 0.3, "for_s": 30})
        d, dt = wait_for("panel dim 0.3", lambda: dim_near(0.3), 6.0, 0.2)
        self.api.ok("DELETE", "/lumitron/dim")
        d2, dt2 = wait_for("panel dim back to 1", lambda: dim_near(1.0), 6.0, 0.2)
        self.settings({"lock_idle": st0["desired"]["settings"]["lock_idle"]})
        self.rec("lock_idle", "PASS",
                 f"stored dim 0.3, panel config untouched ({h0}), intent unchanged while unlocked; manual dim lease "
                 f"-> panel {d} in {dt:.1f}s, released -> {d2} in {dt2:.1f}s (a real lock / idle: NEEDS-USER)")

    def c_mouse(self) -> None:
        if "mouse" not in self.names:
            raise Fail(f"no mouse scene in {self.names}")
        other = "blank" if "blank" in self.names else self.names[0]
        self.go_scene(other)
        if self.mouse().get("enabled"):
            raise Fail(f"mouse streaming on while {other} is selected: {self.mouse()}")
        self.select("mouse")
        m, dt = wait_for("mouse streaming on", lambda: self.mouse().get("enabled") and self.mouse(), 3.0, 0.1)
        self.confirm("mouse", None)
        pdt = self.mouse_peer()
        grow = self.packets_grow(3.0)
        if grow < 1:
            raise Fail(f"mouse scene selected, streaming on, but no packets (keepalive) in 3 s: {self.mouse()}")
        ev = (f"select mouse -> streaming on in {dt:.2f}s, panel peer after {pdt:.1f}s, {grow} packets in 3 s "
              f"(keepalive while idle)")
        self.select(other)
        self.confirm(other, None)
        m2, dt2 = wait_for("mouse streaming off", lambda: not self.mouse().get("enabled") and self.mouse(), 3.0, 0.1)
        grow2 = self.packets_grow(2.0)
        if grow2:
            raise Fail(f"{grow2} packets after deselecting mouse. {ev}")
        self.rec("mouse", "PASS", f"{ev}; select {other} -> off in {dt2:.2f}s, no packets after")

    def c_mouse_restart(self) -> None:
        """Stream stop / restart while the mouse scene is selected. The offline bounce itself is not in
        the panel's state reply: watch the panel (NEEDS-USER)."""
        self.go_scene("mouse")
        wait_for("mouse streaming on", lambda: self.mouse().get("enabled"), 3.0, 0.1)
        self.mouse_peer()
        try:
            self.api.ok("POST", "/mouse", {"enabled": False})
            quiet = self.packets_grow(5.0)
            st = self.api.state()
        finally:
            self.api.ok("POST", "/mouse", {"enabled": True})  # also what config.toml had (checked in preflight)
        pdt = self.mouse_peer()
        grow = self.packets_grow(2.5)
        st2 = self.api.state()
        if quiet or grow < 1 or st["reported"]["scene"] != "mouse" or st2["reported"]["scene"] != "mouse":
            raise Fail(f"stop: {quiet} packets, scene {st['reported']['scene']}; restart: {grow} packets, "
                       f"scene {st2['reported']['scene']}")
        self.rec("mouse_restart", "PASS",
                 f"stream stopped 5 s (0 packets, panel stays on mouse, scene_error {st['reported']['scene_error']}), "
                 f"restarted: peer after {pdt:.1f}s, {grow} packets in 2.5 s; offline bounce + hand-back: NEEDS-USER")
        self.go_scene("blank" if "blank" in self.names else self.names[0])

    def c_screen_tile(self) -> None:
        cat = {s["name"]: s for s in self.api.ok("GET", "/lumitron/scenes")["scenes"]}
        if "screen" not in cat:
            raise Fail(f"no screen tile in the catalogue: {list(cat)}")
        scr = self.api.ok("GET", "/screen")
        self.rec("screen_tile", "PASS",
                 f"catalogue entry {json.dumps(cat['screen'])}; /screen state {scr.get('state')} "
                 f"(starting the mirror runs the region picker: NEEDS-USER)")

    def reset_panel(self) -> str:
        r = subprocess.run(["mpremote", "connect", "/dev/ttyACM0", "reset"], capture_output=True, text=True,
                           timeout=30)
        if r.returncode != 0:
            raise Abort(f"mpremote reset failed ({r.returncode}): {r.stderr.strip()[:200]}")
        return f"mpremote reset rc 0"

    def c_reboot(self) -> None:
        """Opt-in: panel reboot mid-use (mpremote reset) -> daemon re-adopts, selection survives."""
        # Baseline only once earlier checks' debounced pushes have landed, or the panel's hash is stale.
        st0, _ = wait_for("push settled", lambda: (s := self.api.state()) and self.idle(s)
                          and not s["push"]["pending"] and s, 30.0, 0.25)
        boot0, want = st0["reported"]["boot_id"], st0["desired"]["selection"]["scene"]
        t0 = time.monotonic()
        how = self.reset_panel()
        st, dt = wait_for("new boot_id", lambda: (s := self.api.state())["reported"]["boot_id"] not in (None, boot0)
                          and s["reported"]["online"] and s, 60.0, 0.5)
        st, dt2 = wait_for(f"back on {want}", lambda: (s := self.api.state())["reported"]["scene"] == want
                           and self.idle(s) and not s["push"]["pending"] and s, 30.0, 0.25)
        p = self.pstate()
        if (p.get("selection") or {}).get("scene") != want or p.get("config_hash") != st0["reported"]["config_hash"]:
            raise Fail(f"panel selection {p.get('selection')} hash {p.get('config_hash')} after reboot, "
                       f"desired {want} hash {st0['reported']['config_hash']}")
        self.rec("reboot", "PASS",
                 f"{how}; boot {boot0} -> {st['reported']['boot_id']} seen after {dt:.1f}s, scene {want} + idle "
                 f"{time.monotonic() - t0:.1f}s after the reset; config_hash {p.get('config_hash')} unchanged (no "
                 f"re-push needed), rail {p.get('rail')}, led {p.get('led')}, overlays {p.get('overlays')}")

    def c_reboot_mid_switch(self) -> None:
        """Opt-in: select a new scene and reset the panel while it switches -> the new selection wins."""
        cur = self.api.state()["reported"]["scene"]
        want = next(n for n in ("desert", "forest", "fire", "matrix") if n in self.names and n != cur)
        boot0 = self.api.state()["reported"]["boot_id"]
        self.select(want)
        wait_for("switch in flight", lambda: self.api.state()["switching"]["status"] == "switching", 3.0, 0.02)
        how = self.reset_panel()
        wait_for("new boot_id", lambda: self.api.state()["reported"]["boot_id"] not in (None, boot0), 60.0, 0.5)
        st, dt = wait_for(f"{want} after reboot", lambda: (s := self.api.state())["reported"]["scene"] == want
                          and s["switching"]["status"] == "idle" and not s["push"]["pending"] and s, 40.0, 0.25)
        p = self.pstate()
        if (p.get("selection") or {}).get("scene") != want:
            raise Fail(f"panel selection {p.get('selection')}, expected {want}")
        self.rec("reboot_mid_switch", "PASS", f"selected {want}, {how} while switching: panel on {want} "
                 f"{dt:.1f}s after it came back, selection {p.get('selection')}, hash {p.get('config_hash')}, "
                 f"switching {st['switching']}")

    # -- restore
    def restore(self) -> None:
        if not self.snapshot:
            return
        try:
            for method, path, body in (("POST", "/lumitron/orientation-preview", {"show": False}),
                                       ("DELETE", "/lumitron/dim", None)):
                self.api.call(method, path, body)  # leases a failed check may have left
            cur = self.api.ok("GET", "/lumitron/config")
            code, res = self.api.call("PUT", "/lumitron/config",
                                      {"config": self.snapshot["config"], "base_sha": cur["sha"]})
            if code != 200:
                raise Fail(f"PUT /lumitron/config -> {code} {res}")
            want = (self.snapshot["config"].get("selection") or {}).get("scene")
            if want:
                self.select(want)
                self.confirm(want, None)
            self.pushed()
            mouse = self.mouse().get("enabled")
            if mouse != (want == "mouse"):
                raise Fail(f"mouse streaming {mouse} after restore (selection {want})")
            p = self.pstate()
            self.rec("restore", "PASS", f"lumitron.json back to the snapshot (sha {res.get('sha')}), panel on "
                     f"{p.get('scene')} selection {p.get('selection')} overlays {p.get('overlays')} orientation "
                     f"{p.get('orientation')} dim {p.get('dim')} config_hash {p.get('config_hash')}")
        except Exception as e:  # noqa: BLE001
            self.rec("restore", "FAIL", f"{e.__class__.__name__}: {e}")


DEFAULT = ["preflight", "scenes", "fast_clicks", "scene_error", "clock", "clock_scenes", "clock_opacity", "brightness",
           "orientation", "status_led",
           "lock_idle", "mouse", "mouse_restart", "screen_tile"]
OPT_IN = ["reboot", "reboot_mid_switch"]


def main() -> int:
    global PANEL_UDP_PORT
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default="http://127.0.0.1:49152", help="lumitron daemon HTTP base URL")
    ap.add_argument("--only", help=f"comma list from {DEFAULT + OPT_IN} (preflight always runs)")
    ap.add_argument("--out", help="write the results as JSON here")
    ap.add_argument("--no-restore", action="store_true", help="leave lumitron.json as the checks left it")
    ap.add_argument("--panel-udp-port", type=int, default=PANEL_UDP_PORT, help=argparse.SUPPRESS)  # dry runs
    a = ap.parse_args()
    PANEL_UDP_PORT = a.panel_udp_port
    checks = DEFAULT if not a.only else ["preflight"] + [c for c in a.only.split(",") if c and c != "preflight"]
    unknown = [c for c in checks if c not in DEFAULT + OPT_IN]
    if unknown:
        ap.error(f"unknown checks {unknown}")
    run = Run(Api(a.api))
    print(f"Lumitron hardware round-trip via {a.api}: {', '.join(checks)}")
    try:
        for c in checks:
            try:
                getattr(run, f"c_{c}")()
            except Exception as e:  # noqa: BLE001
                run.rec(c, "FAIL", f"{e.__class__.__name__}: {e}")
                if c == "preflight":
                    break
    finally:
        if not a.no_restore:
            run.restore()
        if a.out:
            Path(a.out).write_text(json.dumps(run.results, indent=2) + "\n")
    fails = [r["check"] for r in run.results if r["status"] == "FAIL"]
    print(f"\n{len(run.results) - len(fails)} passed, {len(fails)} failed{': ' + ', '.join(fails) if fails else ''}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
