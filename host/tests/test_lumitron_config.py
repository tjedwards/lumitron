"""lumitron_config: validators, push compiler, legacy keys, settings/clock patches, store."""

import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

from lumitron_host.lumitron_config import (
    ConfigStore,
    ConfigUnreadable,
    PcSettings,
    apply_clock_patch,
    apply_settings_patch,
    compile_panel_config,
    load_lumitron_file,
    settings_view,
    validate_clock,
    validate_config,
)


def wheres(errs):
    return sorted(e["where"] for e in errs)


class Compile(unittest.TestCase):
    def test_removed_and_pc_keys_are_stripped(self):
        old = {"version": 2, "pc": {"token": "t"}, "schedule": [], "playlist": [], "shuffle": True,
               "brightness_curve": [], "usb_scene": "x", "dim": 1, "dim_cap": 0.5, "pc_extra": 1,
               "selection": {"scene": "a"}}
        self.assertEqual(compile_panel_config(old), {"pc_extra": 1, "selection": {"scene": "a"}})

    def test_status_led_level_is_pushed_in_both_places(self):
        out = compile_panel_config({"status_led": {"level": 0.5}})
        self.assertEqual(out, {"status_led": {"level": 0.5}, "status_led_level": 0.5})

    def test_old_file_with_removed_keys_validates(self):
        self.assertEqual(validate_config({"schedule": [1], "playlist": "x", "pc": {"mouse_scene": "m"}}), [])


class Validate(unittest.TestCase):
    def test_pc_part(self):
        errs = validate_config({"pc": {"enabled": 1, "host": 3, "lease_s": -1, "device_id": 5,
                                       "screen_scene": 7, "lock_idle": {"action": "x", "level": 2}}})
        self.assertEqual(wheres(errs), sorted(["pc.enabled", "pc.host", "pc.lease_s", "pc.device_id",
                                               "pc.screen_scene", "pc.lock_idle.action", "pc.lock_idle.level"]))
        self.assertEqual(validate_config({"pc": {"device_id": None, "screen_scene": None}}), [])
        self.assertEqual(validate_config({"pc": []}), [{"where": "pc", "error": "must be an object"}])
        self.assertEqual(validate_config([]), [{"where": "", "error": "lumitron.json must be a JSON object"}])

    def test_panel_part(self):
        errs = validate_config({"fade_ms": -1, "low_heap_kb": "x", "status_led_level": 2, "version": True,
                                "selection": {"scene": "", "overlays": {"clock": {"layout": "nope"}}}})
        self.assertEqual(wheres(errs), sorted(["fade_ms", "low_heap_kb", "status_led_level", "version",
                                               "selection.scene", "selection.overlays.clock.layout"]))
        self.assertEqual(wheres(validate_config({"selection": 1, "overlays": 1})), ["overlays", "selection"])
        self.assertEqual(validate_config({"selection": {"overlays": {"clock": False}}}), [])

    def test_settings_sections(self):
        errs = validate_config({
            "brightness": {"standard": 2}, "orientation": {"invert_x": 1},
            "scenes": {"a": {"hdr": "x"}, "b": 3, "": {}, "c": None},
            "status_led": {"level": -1, "states": {"wifi": {"color": [1, 2], "n": -1}, "bogus": {},
                                                   "ok": {"n": 2}, "updating": {"n": 0}, "cmd": 4}},
        })
        self.assertEqual(wheres(errs), sorted([
            "brightness.standard", "orientation.invert_x", "scenes.a.hdr", "scenes.b", "scenes.",
            "status_led.level", "status_led.states.wifi.color", "status_led.states.wifi.n",
            "status_led.states.bogus", "status_led.states.ok.n", "status_led.states.updating.n",
            "status_led.states.cmd"]))

    def test_status_led_firmware_states_and_zero_pulse(self):
        ok_cfg = {
            "status_led": {
                "level": 0.2,
                "states": {
                    "updating": {"color": [0, 32, 255]},
                    "rolled_back": {"color": [255, 0, 128], "n": 0},
                    "abi": {"color": [128, 0, 255], "n": 9},
                    "wifi": {"color": [255, 96, 0], "n": 0},
                    "config": {"color": [200, 200, 200]},
                    "repl": {"color": [100, 100, 100]},
                },
            }
        }
        self.assertEqual(validate_config(ok_cfg), [])
        view = settings_view(ok_cfg)["status_led"]["states"]
        self.assertEqual(view["updating"], {"color": [0, 32, 255]})
        self.assertEqual(view["rolled_back"], {"color": [255, 0, 128], "n": 0})
        self.assertEqual(view["abi"], {"color": [128, 0, 255], "n": 9})
        self.assertEqual(view["wifi"], {"color": [255, 96, 0], "n": 0})
        self.assertEqual(view["config"], {"color": [200, 200, 200]})
        self.assertEqual(view["repl"], {"color": [100, 100, 100]})
        self.assertEqual(wheres(validate_config({"status_led": {"states": {"wifi": {"n": 10}}}})),
                         ["status_led.states.wifi.n"])

    def test_states_not_an_object(self):
        self.assertEqual(wheres(validate_config({"status_led": {"states": 5}})), ["status_led.states"])
        self.assertEqual(wheres(validate_config({"status_led": 5})), ["status_led"])

    def test_oversized_panel_config(self):
        errs = validate_config({"blob": "x" * 20000})
        self.assertEqual([e["where"] for e in errs], [""])
        self.assertIn("after compiling", errs[0]["error"])

    def test_clock(self):
        good = {"layout": "row", "offset": [64, -64], "colors": {"hours": [1, 2, 3]}, "box_pct": 50,
                "period_s": 5, "brightness": 0.98}
        self.assertEqual(validate_clock(good), [])
        bad = {"layout": "x", "offset": [1, 65], "colors": {"hours": [1]}, "box_pct": 101, "period_s": 0,
               "show_s": True, "brightness": 0.99, "extra": 1}
        self.assertEqual(wheres(validate_clock(bad)), sorted(
            ["clock.layout", "clock.offset", "clock.colors.hours", "clock.box_pct", "clock.period_s",
             "clock.show_s", "clock.brightness"]))
        self.assertIn("clock.extra", wheres(validate_clock(bad, strict=True)))
        self.assertEqual(validate_clock(3), [{"where": "clock", "error": "must be an object"}])


class Patches(unittest.TestCase):
    def test_settings_patch_merges_and_validates(self):
        cfg = {"status_led_level": 0.3, "scenes": {"a": {"hdr": 0.5}}}
        new, errs = apply_settings_patch(cfg, {"status_led": {"level": 0.7}, "scenes": {"a": {"hdr": None, "brightness": 0.4}},
                                               "lock_idle": {"action": "dim"}})
        self.assertEqual(errs, [])
        self.assertEqual(new["status_led"], {"level": 0.7})
        self.assertNotIn("status_led_level", new)
        self.assertEqual(new["scenes"], {"a": {"brightness": 0.4}})
        self.assertEqual(new["pc"]["lock_idle"], {"action": "dim"})
        self.assertEqual(cfg["status_led_level"], 0.3)  # input untouched

    def test_settings_patch_drops_empty_scene_and_section(self):
        new, errs = apply_settings_patch({"scenes": {"a": {"hdr": 0.5}}}, {"scenes": {"a": None}})
        self.assertEqual((new, errs), ({}, []))

    def test_scene_params_patch_and_view(self):
        cfg = {"scenes": {"blackcat": {"brightness": 0.8}}}
        new, errs = apply_settings_patch(cfg, {"scenes": {"blackcat": {"params": {"mood": "neon", "speed": 1.5, "fireflies": False}}}})
        self.assertEqual(errs, [])
        self.assertEqual(new["scenes"]["blackcat"]["params"], {"mood": "neon", "speed": 1.5, "fireflies": False})
        self.assertEqual(settings_view(new)["scenes"]["blackcat"]["params"], {"mood": "neon", "speed": 1.5, "fireflies": False})
        # partial merge and single-key reset via null
        new2, errs = apply_settings_patch(new, {"scenes": {"blackcat": {"params": {"speed": None, "eyes": "cyan"}}}})
        self.assertEqual(errs, [])
        self.assertEqual(new2["scenes"]["blackcat"]["params"], {"mood": "neon", "fireflies": False, "eyes": "cyan"})
        # full params reset via params: null
        new3, errs = apply_settings_patch(new2, {"scenes": {"blackcat": {"params": None}}})
        self.assertEqual(errs, [])
        self.assertEqual(new3["scenes"]["blackcat"], {"brightness": 0.8})
        self.assertNotIn("params", settings_view(new3)["scenes"]["blackcat"])
        # invalid param value rejected
        bad, errs = apply_settings_patch(cfg, {"scenes": {"blackcat": {"params": {"mood": {"nested": 1}}}}})
        self.assertIs(bad, cfg)
        self.assertEqual(wheres(errs), ["scenes.blackcat.params.mood"])

    def test_settings_patch_errors(self):
        cfg = {}
        for patch, where in [({}, ""), ({"nope": {}}, "nope"), ({"brightness": 3}, "brightness"),
                             ({"brightness": {"x": 1}}, "brightness.x"), ({"lock_idle": 1}, "lock_idle"),
                             ({"lock_idle": {"action": "z", "x": 1}}, "lock_idle.action"),
                             ({"scenes": {"a": {"hdr": 2}}}, "scenes.a.hdr")]:
            new, errs = apply_settings_patch(cfg, patch)
            self.assertIs(new, cfg)
            self.assertIn(where, wheres(errs), patch)

    def test_clock_patch(self):
        cur = {"layout": "row", "colors": {"hours": [1, 2, 3], "sep": [4, 5, 6]}}
        new, errs = apply_clock_patch(cur, {"layout": None, "format": "24h", "colors": {"hours": None, "minutes": [7, 8, 9]}})
        self.assertEqual(errs, [])
        self.assertEqual(new, {"format": "24h", "colors": {"sep": [4, 5, 6], "minutes": [7, 8, 9]}})
        new, _ = apply_clock_patch({"colors": {"hours": [1, 2, 3]}}, {"colors": {"hours": None}})
        self.assertEqual(new, {})
        self.assertIs(apply_clock_patch(cur, {"layout": "bad"})[0], cur)
        self.assertEqual(apply_clock_patch(cur, {})[1][0]["where"], "")


class Views(unittest.TestCase):
    def test_settings_view_defaults_and_invalid(self):
        d = settings_view({"brightness": {"standard": "x", "hdr": 0.5}, "scenes": {"a": {"hdr": 0.2}},
                           "status_led_level": 0.4, "pc": {"lock_idle": {"action": "blank", "level": 9}}})
        self.assertEqual(d["brightness"], {"standard": 1.0, "hdr": 0.5})
        self.assertEqual(d["scenes"], {"a": {"brightness": None, "hdr": 0.2, "clock": None}})
        self.assertEqual(d["status_led"]["level"], 0.4)
        self.assertEqual(d["lock_idle"], {"action": "blank", "level": 1.0})

    def test_pc_settings_clamps_and_defaults(self):
        pc = PcSettings.from_dict({"lease_s": 1, "dim_fade_ms": "x", "device_id": "", "screen_scene": "",
                                   "host": "1.2.3.4", "sleep_ack_timeout_s": 99})
        self.assertEqual((pc.lease_s, pc.dim_fade_ms, pc.device_id, pc.screen_scene), (6.0, 1500, None, None))
        self.assertEqual((pc.sleep_ack_timeout_s, pc.fixed_host), (4.0, "1.2.3.4"))
        self.assertEqual(PcSettings.from_dict(None), PcSettings())
        self.assertIsNone(PcSettings.from_dict({"host": "auto"}).fixed_host)


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = self.dir / "lumitron.json"

    def test_load_states(self):
        f = load_lumitron_file(self.path)
        self.assertEqual((f.panel_body, f.error, f.unreadable, f.file_sha), (None, "", False, None))
        self.path.write_text("[1]")
        f = load_lumitron_file(self.path)
        self.assertTrue(f.unreadable)
        self.assertEqual(f.error, "invalid lumitron.json: top level must be an object")
        self.assertIsNotNone(f.file_sha)
        self.path.write_text(json.dumps({"pc": {"token": "t"}}))
        f = load_lumitron_file(self.path)
        self.assertEqual((f.panel_body, f.error, f.pc.token), (None, "", "t"))

    def test_load_selection_and_body(self):
        self.path.write_text(json.dumps({"selection": {"scene": "s"}, "overlays": {"clock": {}}, "schedule": [1]}))
        f = load_lumitron_file(self.path)
        self.assertEqual((f.selection, f.selection_overlays), ("s", {"clock": {}}))
        self.assertEqual(json.loads(f.panel_body), {"selection": {"scene": "s"}, "overlays": {"clock": {}}})
        self.path.write_text(json.dumps({"blob": "x" * 20000}))
        self.assertIn("max 16384", load_lumitron_file(self.path).error)

    def test_orientation_landscape(self):
        cfg, errs = apply_settings_patch({}, {"orientation": {"landscape": True, "invert_x": True}})
        self.assertEqual(errs, [])
        self.assertEqual(cfg["orientation"], {"landscape": True, "invert_x": True})
        self.assertEqual(settings_view(cfg)["orientation"], {"invert_x": True, "invert_y": False, "landscape": True})
        _, bad = apply_settings_patch({}, {"orientation": {"landscape": "yes"}})
        self.assertTrue(bad)

    def test_store_write_and_writable(self):
        store = ConfigStore(self.path)
        self.assertEqual(store.load_writable(), {})
        sha = store.write({"a": 1})
        self.assertEqual(store.sha(), sha)
        if os.name == "posix":  # Windows has no POSIX modes
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(store.load_writable(), {"a": 1})
        self.assertEqual([p.name for p in self.dir.iterdir()], ["lumitron.json"])
        self.path.write_text("{oops")
        with self.assertRaises(ConfigUnreadable):
            store.load_writable()


if __name__ == "__main__":
    unittest.main()
