"""Clock overlay: per-scene options (``scenes.<name>.clock``) and the ``opacity`` option with its
legacy ``box_pct`` form (fake panel on 127.0.0.1, no hardware)."""

from __future__ import annotations

import json
import time
import unittest

from test_lumitron_phase4 import OverlaySelectAndUiTab

from lumitron_host.lumitron_config import (
    apply_clock_patch,
    apply_settings_patch,
    settings_view,
    validate_clock,
    validate_config,
)


class Opacity(unittest.TestCase):
    def test_valid_and_bad(self) -> None:
        self.assertEqual(validate_clock({"opacity": 0}, strict=True), [])
        self.assertEqual(validate_clock({"opacity": 100, "box_pct": 10}, strict=True), [])
        for bad in (-1, 101, True, "70", None):
            self.assertTrue(validate_clock({"opacity": bad}, strict=True), bad)

    def test_patch_stores_only_opacity(self) -> None:
        new, errs = apply_clock_patch({"box_pct": 40, "layout": "row"}, {"opacity": 55})
        self.assertEqual((errs, new), ([], {"layout": "row", "opacity": 55}))
        new, errs = apply_clock_patch({"layout": "row"}, {"box_pct": 25})  # the legacy key
        self.assertEqual((errs, new), ([], {"layout": "row", "opacity": 75}))
        new, errs = apply_clock_patch({"box_pct": 40, "opacity": 60}, {"opacity": None})
        self.assertEqual((errs, new), ([], {}))  # back to the default, no legacy left behind
        new, errs = apply_clock_patch({"opacity": 60, "layout": "row"}, {"box_pct": None})  # a legacy reset
        self.assertEqual((errs, new), ([], {"layout": "row"}))
        new, errs = apply_clock_patch({}, {"box_pct": 10, "opacity": 20})
        self.assertEqual(new, {"opacity": 20})  # opacity wins
        _, errs = apply_clock_patch({}, {"box_pct": 150})
        self.assertEqual([e["where"] for e in errs], ["clock.box_pct"])

    def test_per_mode_offsets_merge_and_validate(self) -> None:
        self.assertEqual(validate_clock({"offsets": {"row:tr": [2, -1], "large:center": [0, 3]}}, strict=True), [])
        for bad in ("bad", {"": [0, 0]}, {"row:tr": [1, 2, 3]}, {"row:tr": [65, 0]}, {"row:tr": [True, 0]}):
            self.assertTrue(validate_clock({"offsets": bad}, strict=True), bad)
        new, errs = apply_clock_patch({"offset": [1, 0], "layout": "stack"},
                                      {"offsets": {"stack:tr": [2, 0]}, "offset": None})
        self.assertEqual((errs, new), ([], {"layout": "stack", "offsets": {"stack:tr": [2, 0]}}))
        new2, errs = apply_clock_patch(new, {"offsets": {"row:tr": [-1, 2]}})
        self.assertEqual((errs, new2), ([], {"layout": "stack", "offsets": {"stack:tr": [2, 0], "row:tr": [-1, 2]}}))
        new3, errs = apply_clock_patch(new2, {"offsets": {"stack:tr": None}})
        self.assertEqual((errs, new3), ([], {"layout": "stack", "offsets": {"row:tr": [-1, 2]}}))
        new4, errs = apply_clock_patch(new3, {"offsets": {"row:tr": None}})
        self.assertEqual((errs, new4), ([], {"layout": "stack"}))


class SceneClockConfig(unittest.TestCase):
    def test_validation(self) -> None:
        ok = {"selection": {"scene": "forest", "overlays": {"clock": {"layout": "row"}}},
              "scenes": {"forest": {"brightness": 0.5, "clock": {"layout": "large", "opacity": 40}},
                         "fire": {"clock": None}}}
        self.assertEqual(validate_config(ok), [])
        bad = {"scenes": {"forest": {"clock": {"layout": "huge"}}, "fire": {"clock": "row"},
                          "desert": {"clock": True}}}
        self.assertEqual({e["where"] for e in validate_config(bad)},
                         {"scenes.forest.clock.layout", "scenes.fire.clock", "scenes.desert.clock"})

    def test_settings_view_and_patch(self) -> None:
        cfg = {"scenes": {"forest": {"brightness": 0.5, "clock": {"layout": "large"}}, "fire": {"hdr": 0.2}}}
        view = settings_view(cfg)["scenes"]
        self.assertEqual(view["forest"], {"brightness": 0.5, "hdr": None, "clock": {"layout": "large"}})
        self.assertIsNone(view["fire"]["clock"])
        new, errs = apply_settings_patch(cfg, {"scenes": {"forest": {"clock": None}}})  # reset
        self.assertEqual((errs, new["scenes"]["forest"]), ([], {"brightness": 0.5}))
        new, errs = apply_settings_patch(cfg, {"scenes": {"fire": {"clock": {"anchor": "bl"}}}})
        self.assertEqual((errs, new["scenes"]["fire"]["clock"]), ([], {"anchor": "bl"}))
        _, errs = apply_settings_patch(cfg, {"scenes": {"fire": {"clock": {"bogus": 1}}}})
        self.assertEqual([e["where"] for e in errs], ["scenes.fire.clock.bogus"])  # strict API


class SceneClockRest(OverlaySelectAndUiTab):
    def disk(self) -> dict:
        return json.loads((self.dir / "lumitron.json").read_text())

    async def test_first_scene_edit_copies_global_then_replaces_it(self) -> None:
        await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        await self.http("PUT", "/lumitron/overlay/clock", {"layout": "row", "colors": {"hours": [255, 0, 0]}})
        n = len(self.panel.pushes)
        code, st = await self.http("PUT", "/lumitron/overlay/clock", {"scene": "forest", "anchor": "bl"})
        self.assertEqual(code, 200)
        own = {"layout": "row", "colors": {"hours": [255, 0, 0]}, "anchor": "bl"}
        self.assertEqual(st["desired"]["settings"]["scenes"]["forest"]["clock"], own)
        self.assertEqual(self.disk()["selection"]["overlays"]["clock"], {"layout": "row", "colors": {"hours": [255, 0, 0]}})
        # later global edits do not leak into the customized scene
        await self.http("PUT", "/lumitron/overlay/clock", {"layout": "large"})
        self.assertEqual(self.disk()["scenes"]["forest"]["clock"], own)
        code, st = await self.http("PUT", "/lumitron/overlay/clock", {"scene": "forest", "opacity": 30, "colors": {"sep": [0, 0, 255]}})
        self.assertEqual(st["desired"]["settings"]["scenes"]["forest"]["clock"],
                         {**own, "opacity": 30, "colors": {"hours": [255, 0, 0], "sep": [0, 0, 255]}})
        self.t = time.monotonic() + 1.2
        await self.ctl._step(self.t)
        self.assertEqual(len(self.panel.pushes), n + 1)  # one debounced push carries both layers
        pushed = json.loads(self.panel.pushes[-1])
        self.assertEqual(pushed["scenes"]["forest"]["clock"]["anchor"], "bl")
        self.assertEqual(pushed["selection"]["overlays"]["clock"]["layout"], "large")

    async def test_reset_and_errors(self) -> None:
        await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        await self.http("PUT", "/lumitron/overlay/clock", {"scene": "forest", "layout": "large"})
        await self.http("PUT", "/lumitron/settings", {"scenes": {"forest": {"brightness": 0.4}}})
        code, _ = await self.http("PUT", "/lumitron/settings", {"scenes": {"forest": {"clock": None}}})
        self.assertEqual(code, 200)
        self.assertEqual(self.disk()["scenes"]["forest"], {"brightness": 0.4})  # brightness kept
        before = (self.dir / "lumitron.json").read_text()
        for body, where in (({"scene": "nope", "layout": "row"}, "scene"), ({"scene": "", "layout": "row"}, "scene"),
                            ({"scene": "forest", "layout": "huge"}, "scenes.forest.clock.layout")):
            code, err = await self.http("PUT", "/lumitron/overlay/clock", body)
            self.assertEqual(code, 422, body)
            self.assertEqual([e["where"] for e in err["errors"]], [where])
        code, _ = await self.http("PUT", "/lumitron/overlay/clock", {"scene": "forest"})
        self.assertEqual(code, 422)  # no options to change
        self.assertEqual((self.dir / "lumitron.json").read_text(), before)

    async def test_scene_edit_while_clock_is_off_is_stored(self) -> None:
        code, st = await self.http("PUT", "/lumitron/overlay/clock", {"scene": "fire", "layout": "stack"})
        self.assertEqual(code, 200)
        self.assertEqual(self.disk()["scenes"]["fire"]["clock"], {"layout": "stack"})
        self.assertNotIn("overlays", st["desired"]["selection"])  # show/hide stays global: still off


if __name__ == "__main__":
    unittest.main()
