"""Lumitron refactor Phase 5 (PC side): clock overlay settings and mouse streaming tied to the mouse
scene (fake panel on 127.0.0.1, no hardware)."""

from __future__ import annotations

import json
import time
import unittest

from test_lumitron_phase4 import OverlaySelectAndUiTab

from lumitron_host.lumitron_config import apply_clock_patch, validate_clock, validate_config

FULL = {
    "layout": "large", "anchor": "center", "offset": [-10, 10],
    "colors": {"hours": [255, 0, 0], "minutes": [0, 255, 0], "seconds": [0, 0, 255], "sep": [1, 2, 3]},
    "sep": "throb", "seconds": "bar", "blocking": "shadow", "box_pct": 0, "format": "24h",
    "behavior": "periodic", "period_s": 60, "show_s": 5.5, "brightness": 0.98,
}


class ClockValidation(unittest.TestCase):
    def test_full_and_empty_are_valid(self) -> None:
        self.assertEqual(validate_clock(FULL, strict=True), [])
        self.assertEqual(validate_clock({}, strict=True), [])

    def test_bad_values(self) -> None:
        bad = {
            "layout": "huge", "anchor": "left", "offset": [11, 0], "colors": {"hours": [256, 0, 0], "x": [1, 2, 3]},
            "sep": 1, "seconds": "ring", "blocking": True, "box_pct": 101, "format": "13h", "behavior": "never",
            "period_s": 0, "show_s": -1, "brightness": 0.99, "bogus": 1,
        }
        wheres = {e["where"] for e in validate_clock(bad, strict=True)}
        self.assertEqual(wheres, {f"clock.{k}" for k in bad if k != "colors"} | {"clock.colors.hours", "clock.colors.x"})
        self.assertTrue(validate_clock({"offset": [1.5, 0]}))
        self.assertTrue(validate_clock({"offset": [True, 0]}))
        self.assertTrue(validate_clock({"offset": [1]}))
        self.assertTrue(validate_clock([]))
        # a hand-edited file may carry unknown keys: not strict
        self.assertEqual(validate_clock({"bogus": 1, "colors": {"x": [1, 2, 3]}}), [])

    def test_patch_merges_colors_and_drops_nulls(self) -> None:
        cur = {"layout": "row", "colors": {"hours": [1, 1, 1], "sep": [2, 2, 2]}, "offset": [1, 1]}
        new, errs = apply_clock_patch(cur, {"colors": {"hours": [9, 9, 9], "sep": None}, "layout": None, "offset": [0, 2]})
        self.assertEqual(errs, [])
        self.assertEqual(new, {"colors": {"hours": [9, 9, 9]}, "offset": [0, 2]})
        self.assertEqual(cur["layout"], "row")  # input untouched
        new, _ = apply_clock_patch({"colors": {"sep": [2, 2, 2]}}, {"colors": {"sep": None}})
        self.assertEqual(new, {})
        _, errs = apply_clock_patch({}, {})
        self.assertTrue(errs)

    def test_file_validation_reaches_the_clock(self) -> None:
        errs = validate_config({"selection": {"scene": "a", "overlays": {"clock": {"layout": "x"}}}})
        self.assertEqual([e["where"] for e in errs], ["selection.overlays.clock.layout"])
        self.assertEqual(validate_config({"selection": {"scene": "a", "overlays": {"clock": False}}}), [])


class ClockRest(OverlaySelectAndUiTab):
    async def test_put_merges_pushes_debounced_and_keeps_on(self) -> None:
        await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        n = len(self.panel.pushes)
        code, st = await self.http("PUT", "/lumitron/overlay/clock", {"layout": "large", "colors": {"hours": [255, 0, 0]}})
        self.assertEqual(code, 200)
        clock = {"layout": "large", "colors": {"hours": [255, 0, 0]}}
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], clock)
        code, st = await self.http("PUT", "/lumitron/overlay/clock", {"colors": {"minutes": [0, 255, 0]}, "sep": "throb"})
        self.assertEqual(code, 200)
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], {
            "layout": "large", "sep": "throb", "colors": {"hours": [255, 0, 0], "minutes": [0, 255, 0]}})
        disk = json.loads((self.dir / "lumitron.json").read_text())
        self.assertEqual(disk["selection"]["overlays"]["clock"]["layout"], "large")
        self.assertEqual(len(self.panel.pushes), n)  # debounced
        self.t = time.monotonic() + 1.2
        await self.ctl._step(self.t)
        self.assertEqual(len(self.panel.pushes), n + 1)
        self.assertEqual(json.loads(self.panel.pushes[-1])["selection"]["overlays"]["clock"]["sep"], "throb")

    async def test_put_errors_and_methods(self) -> None:
        await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        before = (self.dir / "lumitron.json").read_text()
        code, body = await self.http("PUT", "/lumitron/overlay/clock", {"layout": "huge", "box_pct": 500, "x": 1})
        self.assertEqual(code, 422)
        self.assertEqual({e["where"] for e in body["errors"]}, {"clock.layout", "clock.box_pct", "clock.x"})
        code, _ = await self.http("PUT", "/lumitron/overlay/clock", {})
        self.assertEqual(code, 422)
        code, _ = await self.http("POST", "/lumitron/overlay/clock", {"layout": "row"})
        self.assertEqual(code, 405)
        self.assertEqual((self.dir / "lumitron.json").read_text(), before)
        (self.dir / "lumitron.json").write_text("{oops")
        code, _ = await self.http("PUT", "/lumitron/overlay/clock", {"layout": "row"})
        self.assertEqual(code, 409)

    async def test_put_while_off_is_remembered_not_shown(self) -> None:
        code, st = await self.http("PUT", "/lumitron/overlay/clock", {"layout": "stack", "anchor": "bl"})
        self.assertEqual(code, 200)
        self.assertNotIn("overlays", st["desired"]["selection"])  # still off
        code, st = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], {"layout": "stack", "anchor": "bl"})


class MouseFollowsSelection(OverlaySelectAndUiTab):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.calls: list[bool] = []
        self.fail = False

        async def cb(want: bool) -> None:
            if self.fail:
                raise OSError("no input devices")
            self.calls.append(want)

        self.ctl.on_mouse_want = cb

    async def tick(self) -> None:
        self.t += 0.2
        await self.ctl._step(self.t)

    async def test_select_mouse_starts_other_stops(self) -> None:
        await self.tick()
        self.assertEqual(self.calls, [False])  # first sync: the selection is forest
        await self.tick()
        self.assertEqual(self.calls, [False])  # edge-triggered
        code, _ = await self.http("POST", "/lumitron/select", {"scene": "mouse"})
        self.assertEqual(code, 200)
        await self.tick()
        self.assertEqual(self.calls, [False, True])
        code, _ = await self.http("POST", "/lumitron/select", {"scene": "fire"})
        await self.tick()
        self.assertEqual(self.calls, [False, True, False])

    async def test_failed_start_is_retried(self) -> None:
        await self.http("POST", "/lumitron/select", {"scene": "mouse"})
        self.fail = True
        await self.tick()
        self.assertEqual(self.calls, [])
        self.fail = False
        await self.tick()
        self.assertEqual(self.calls, [True])

    async def test_pc_disabled_means_off(self) -> None:
        await self.http("POST", "/lumitron/select", {"scene": "mouse"})
        await self.tick()
        self.assertTrue(self.ctl.wants_mouse())
        self.ctl.file.pc.enabled = False
        self.assertFalse(self.ctl.wants_mouse())
        await self.tick()
        self.assertEqual(self.calls[-1], False)

    async def test_mouse_http_override_does_not_save_config(self) -> None:
        saved: list[bool] = []

        class _FakeCfg:
            def save(self) -> None:
                saved.append(True)

        class _FakeMouse:
            enabled = False

            async def set_enabled(self, want: bool) -> dict:
                self.enabled = want
                return {"enabled": self.enabled}

            def get_state(self) -> dict:
                return {"enabled": self.enabled}

        self.daemon.cfg = _FakeCfg()
        self.daemon.mouse_tracker = _FakeMouse()
        code, body = await self.http("POST", "/mouse", {"enabled": True})
        self.assertEqual((code, body["enabled"]), (200, True))
        code, body = await self.http("POST", "/mouse", {"enabled": False})
        self.assertEqual((code, body["enabled"]), (200, False))
        self.assertEqual(saved, [])
