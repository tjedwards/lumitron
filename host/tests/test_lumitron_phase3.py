"""Lumitron refactor Phase 3 (PC side): confirmed switching, debounced push, settings, orientation
preview and the new /lumitron/* routes (fake panel on 127.0.0.1, no hardware)."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
from unittest import mock

from test_lumitron_manager import PanelCase  # fake panel + controller helpers (no tests of its own)

from lumitron_host.daemon import LGC6Daemon
from lumitron_host.lumitron_config import apply_settings_patch, compile_panel_config, settings_view
from lumitron_host.lumitron_switch import SWITCH_TIMEOUT_S, Switcher


class SwitchCase(PanelCase):
    async def start(self, **panel_cfg) -> None:
        # The test clock is virtual (self.t): keep real time spent inside _step() out of it, or a slow runner
        # (Windows loopback UDP, coarse timers) pushes the next poll past the next tick.
        patcher = mock.patch("lumitron_host.lumitron._elapsed_clock", lambda: 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        cfg = {"selection": {"scene": "forest"}, **panel_cfg}
        self.ctl = self.controller({"presence": "present"}, panel_cfg=cfg)
        self.t = await self.ready(self.ctl)

    async def tick(self, dt: float = 0.2) -> None:
        self.t += dt
        await self.ctl._step(self.t)

    def status(self) -> dict:
        return self.ctl.get_state()["switching"]


class ConfirmedSwitching(SwitchCase):
    async def test_confirm_needs_seq_advance(self) -> None:
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()
        self.assertEqual(self.panel.selects(), ["fire"])
        self.assertEqual(self.status(), {"status": "switching", "target": "fire", "error": None})
        self.panel.scene = "fire"  # reports the scene, but no new first frame yet
        await self.tick()
        self.assertEqual(self.status()["status"], "switching")
        self.panel.scene_seq += 1
        await self.tick()
        self.assertEqual(self.status(), {"status": "idle", "target": "fire", "error": None})
        st = self.ctl.get_state()
        self.assertEqual((st["reported"]["scene"], st["desired"]["selection"]["scene"]), ("fire", "fire"))
        await self.tick(1.0)
        self.assertEqual(self.panel.selects(), ["fire"])  # nothing more to do

    async def test_share_picture_is_not_fought(self) -> None:
        """The panel's hidden `picture` scene runs on its own lease: no `play <selection>` over it."""
        await self.start()
        self.panel.scene = "picture"
        for _ in range(3):
            await self.tick(5.1)
        self.assertEqual(self.panel.selects(), [])
        self.panel.scene = "fire"  # the lease ran out to some other scene: back to the selection
        await self.tick(5.1)
        await self.tick()
        self.assertEqual(self.panel.selects(), ["forest"])

    async def test_polls_fast_while_switching(self) -> None:
        await self.start()
        self.panel.switch_delay = 0.3
        await self.ctl.select_scene("fire")
        await self.tick()
        n = len(self.panel.cmds("state"))
        await self.tick(0.16)  # a 150 ms poll, well inside the 5 s heartbeat
        self.assertEqual(len(self.panel.cmds("state")), n + 1)
        await asyncio.sleep(0.35)
        await self.tick(0.16)
        self.assertEqual(self.status()["status"], "idle")

    async def test_rapid_clicks_coalesce_last_wins(self) -> None:
        await self.start()
        self.panel.switch_delay = 0.3
        await self.ctl.select_scene("fire")
        await self.tick()
        await self.ctl.select_scene("desert")  # while switching: only the desired scene changes
        await self.ctl.select_scene("matrix")
        await self.tick()
        self.assertEqual(self.panel.selects(), ["fire"])
        await asyncio.sleep(0.35)
        await self.tick()  # fire confirmed -> matrix starts in the same step
        self.assertEqual(self.panel.selects(), ["fire", "matrix"])
        self.assertEqual(self.status()["target"], "matrix")
        await asyncio.sleep(0.35)
        await self.tick()
        self.assertEqual(self.status()["status"], "idle")
        self.assertEqual((self.panel.scene, self.panel.selects()), ("matrix", ["fire", "matrix"]))
        self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["selection"], {"scene": "matrix"})

    async def test_timeout_gives_up_until_the_user_selects_again(self) -> None:
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()
        await self.tick(1.0)
        self.assertEqual(self.status()["status"], "switching")
        await self.tick(SWITCH_TIMEOUT_S)
        st = self.status()
        self.assertEqual((st["status"], st["target"]), ("failed", "fire"))
        self.assertIn("no confirmation", st["error"])
        self.assertEqual(self.ctl.file.selection, "fire")  # a slow scene is not reverted ...
        await self.tick(1.0)
        await self.tick(1.0)
        self.assertEqual(self.panel.selects(), ["fire"])  # ... and not retried in a loop
        self.panel.stall, self.panel.pending = False, None  # the panel dropped the stuck switch
        await self.ctl.select_scene("fire")  # a click is an explicit retry
        await self.tick()
        await self.tick()
        self.assertEqual(self.panel.selects(), ["fire", "fire"])
        self.assertEqual(self.status()["status"], "idle")

    async def test_late_frame_after_timeout_settles(self) -> None:
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()
        await self.tick(SWITCH_TIMEOUT_S + 0.1)
        self.assertEqual(self.status()["status"], "failed")
        self.panel.stall = False
        self.panel._advance()  # the panel got there after all
        await self.tick(HEARTBEAT := 5.1)
        self.assertEqual(self.status()["status"], "idle")
        self.assertGreater(HEARTBEAT, 5)

    async def test_reboot_mid_switch_aborts_then_retries(self) -> None:
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()
        # The panel reboots onto its persisted selection (forest): the switch is lost
        self.panel.boot_id, self.panel.pending, self.panel.stall = 999, None, False
        self.panel.scene, self.panel.scene_seq = "forest", 0
        await self.tick()
        st = self.status()
        self.assertEqual((st["status"], st["target"]), ("failed", "fire"))
        self.assertIn("rebooted", st["error"])
        self.assertEqual(self.panel.received[-1].get("name"), "resume")  # resume first, nothing else
        self.assertEqual(self.panel.selects(), ["fire"])
        await self.tick(1.2)  # then the switch again (desired still differs)
        await self.tick()
        self.assertEqual(self.panel.selects(), ["fire", "fire"])
        self.assertEqual((self.status()["status"], self.panel.scene), ("idle", "fire"))

    async def test_scene_error_reverts_to_the_reported_scene(self) -> None:
        await self.start()
        self.panel.fail_scenes = {"fire"}
        await self.ctl.select_scene("fire")
        await self.tick()
        await self.tick()
        st = self.status()
        self.assertEqual((st["status"], st["target"]), ("failed", "fire"))
        self.assertIn("import error in fire", st["error"])
        self.assertEqual(self.ctl.file.selection, "forest")  # the panel's scene is the truth
        await self.tick(1.0)
        await self.tick(1.0)
        self.assertEqual(self.panel.selects(), ["fire"])
        self.assertEqual(self.ctl.get_state()["reported"]["scene_error"], "import error in fire")
        n = len(self.panel.pushes)
        await self.ctl._step(time.monotonic() + 1.5)
        self.assertEqual(len(self.panel.pushes), n)  # fire never reached the flash: nothing to push

        # The same broken scene again reports the same scene_error text: still caught at once
        await self.ctl.select_scene("fire")
        self.assertEqual(self.status()["status"], "idle")  # a click clears the failure shown
        self.t = time.monotonic() + 2.0
        await self.tick()
        await self.tick()
        st = self.status()
        self.assertEqual((st["status"], self.panel.selects()), ("failed", ["fire", "fire"]))
        self.assertIn("import error", st["error"])
        await self.tick()
        self.assertEqual(self.ctl.file.selection, "forest")

    async def test_refused_play_fails_at_once(self) -> None:
        await self.start()
        self.ctl.catalog = None  # the catalogue lists it, the panel refuses it anyway
        self.panel.scenes.remove("fire")
        self.ctl.panel["scenes"] = self.panel.scenes + ["fire"]
        await self.ctl.select_scene("fire")
        await self.tick()
        st = self.status()
        self.assertEqual((st["status"], st["target"]), ("failed", "fire"))
        await self.tick()  # the revert is written by the next step
        self.assertEqual(self.ctl.file.selection, "forest")
        self.assertEqual(self.panel.selects(), ["fire"])

    async def test_link_loss_mid_switch(self) -> None:
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()
        self.panel.silent = True
        await self.tick()  # the 150 ms poll gets no reply: the panel may just be loading the scene
        self.assertEqual(self.status()["status"], "switching")
        await self.tick(SWITCH_TIMEOUT_S)  # silent that long: lost
        st = self.status()
        self.assertEqual(st["status"], "failed")
        self.assertIn("link lost", st["error"])
        self.panel.silent, self.panel.stall, self.panel.pending = False, False, None
        await self.tick(1.1)  # retried once the panel answers again
        await self.tick()
        self.assertEqual(self.panel.selects(), ["fire", "fire"])
        self.assertEqual(self.status()["status"], "idle")

    async def _restart_diag(self, ticks: int = 60) -> dict:
        """Tick until the controller has read the new boot's diag; returns its boot record."""
        for _ in range(ticks):
            await self.tick(0.5)
            await asyncio.sleep(0.01)  # a rediscovery reply arrives on the event loop
            b = (self.ctl.diag or {}).get("boot")
            if isinstance(b, dict) and self.ctl._diag_boot == self.panel.boot_id:
                return b
        self.fail("diag of the new boot was never read")

    async def test_restart_mid_switch_names_the_target(self) -> None:
        """Rebooting in a switch (no panel record): the PC blames the scene it was switching to, and the new
        boot's view starts clean."""
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()  # play sent; no poll has seen `pending` yet
        self.panel.boot_id, self.panel.pending, self.panel.stall = 999, None, False
        self.panel.scene, self.panel.scene_seq = "forest", 0
        self.panel.diag = {"boot": {"cause": "wdt"}, "temp_c": 40, "max_c": 40, "up_s": 2}
        await self.tick()
        self.assertIsNone(self.ctl._last_seen.get("switch"))  # the old boot's switch is not the new boot's
        b = await self._restart_diag()
        self.assertEqual(b["prev_scene"], {"name": "fire", "stage": "switch", "from": "forest", "source": "pc"})

    async def test_link_lost_mid_switch_names_the_target(self) -> None:
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("fire")
        await self.tick()
        self.panel.silent = True
        for _ in range(12):  # times the switch out, then loses the panel
            await self.tick(SWITCH_TIMEOUT_S / 4)
        self.assertIsNone(self.ctl.host)
        self.panel.boot_id, self.panel.pending, self.panel.stall, self.panel.silent = 1001, None, False, False
        self.panel.diag = {"boot": {"cause": "power", "prev_up_s": None}, "temp_c": 40, "max_c": 40, "up_s": 2}
        b = await self._restart_diag()
        self.assertEqual((b["prev_scene"]["name"], b["prev_scene"]["stage"]), ("fire", "switch"))

    async def test_panel_null_scene_is_kept(self) -> None:
        """RTC memory intact and no scene recorded (a crash before the first scene): not the PC's stale view."""
        await self.start()
        self.panel.boot_id = 1002
        self.panel.diag = {"boot": {"cause": "hard", "why": "crash OSError", "prev_up_s": 0, "prev_scene": None},
                           "temp_c": 40, "max_c": 40, "up_s": 2}
        b = await self._restart_diag()
        self.assertIsNone(b["prev_scene"])
        self.assertEqual(self.ctl.get_state()["restarts"]["by_scene"], {"unknown": 1})

    async def test_panel_quiet_while_loading_the_scene(self) -> None:
        # On the board the panel answers no UDP for ~2 s while it compiles a parallax scene
        await self.start()
        self.panel.stall = True
        await self.ctl.select_scene("forest" if self.panel.scene != "forest" else "desert")
        target = self.ctl.file.selection
        await self.tick()
        self.panel.silent = True
        for _ in range(3):
            await self.tick(0.8)
            self.assertEqual(self.status()["status"], "switching")
        self.assertIsNotNone(self.ctl.host)  # not treated as a lost panel either
        self.panel.silent, self.panel.stall = False, False
        await self.tick(0.8)
        self.assertEqual((self.status()["status"], self.panel.scene), ("idle", target))
        self.assertEqual(self.panel.selects(), [target])  # one play, no retry

    async def test_no_switch_on_a_refused_state(self) -> None:
        await self.start()
        self.panel.token = "secret"  # e.g. the token changed on the panel
        await self.ctl.select_scene("fire")
        await self.tick(1.0)
        await self.tick(1.0)
        self.assertEqual(self.panel.selects(), [])
        self.assertEqual(self.status()["status"], "idle")

    async def test_pending_target_is_confirmed_not_replayed(self) -> None:
        await self.start()
        self.panel.switch_delay = 0.3
        self.panel._begin("fire")  # the panel is already on its way (e.g. a config push applied it)
        await self.ctl.select_scene("fire")
        await self.tick(1.0)
        self.assertEqual(self.status(), {"status": "switching", "target": "fire", "error": None})
        await asyncio.sleep(0.35)
        await self.tick()
        self.assertEqual((self.status()["status"], self.panel.selects()), ("idle", []))

    async def test_push_waits_for_the_switch(self) -> None:
        await self.start()
        self.panel.stall = True
        n = len(self.panel.pushes)
        await self.ctl.select_scene("fire")
        await self.tick()
        await self.ctl._step(time.monotonic() + 1.5)  # debounce over, but the switch is in flight
        self.assertEqual(len(self.panel.pushes), n)
        self.panel.stall = False
        self.panel._advance()
        self.t = time.monotonic() + 1.7
        await self.tick()  # confirmed ...
        await self.tick()  # ... then pushed
        self.assertEqual(self.status()["status"], "idle")
        self.assertEqual(len(self.panel.pushes), n + 1)

    async def test_old_firmware_confirms_on_scene_only(self) -> None:
        self.panel.seq_fw = False
        await self.start()
        self.panel.switch_delay = 0.3
        await self.ctl.select_scene("fire")
        await self.tick()
        self.assertTrue(self.ctl.switch.legacy)
        await self.tick()
        self.assertEqual(self.status()["status"], "switching")
        await asyncio.sleep(0.35)
        await self.tick()
        self.assertEqual(self.status()["status"], "idle")
        self.assertNotIn("scene_seq", self.ctl.panel)

    async def test_lease_holds_the_panel_then_selection_plays(self) -> None:
        inputs = {"presence": "present", "screen_state": "streaming"}
        self.ctl = self.controller(inputs, panel_cfg={"selection": {"scene": "forest"}})
        self.t = await self.ready(self.ctl)
        await self.tick(2.5)
        self.assertEqual(self.panel.scene, "screen")
        await self.ctl.select_scene("fire")
        await self.tick()
        self.assertEqual(self.panel.selects(), [])  # the mirror holds the panel
        self.assertEqual(self.status()["status"], "idle")
        await self.tick(1.5)  # the push carries the new selection ...
        self.assertEqual(json.loads(self.panel.pushes[-1])["selection"], {"scene": "fire"})
        await self.tick(2.5)  # ... and the screen lease is re-asserted after the panel's reload
        self.assertEqual(self.panel.cmds("play")[-1]["scene"], "screen")
        self.assertEqual(self.panel.selects(), [])
        inputs["screen_state"] = "off"
        await self.tick()  # release: the panel returns to its selection by itself
        self.assertEqual(self.panel.scene, "fire")
        await self.tick(2.0)
        self.assertEqual(self.panel.selects(), [])  # nothing to switch: it already plays fire


class SwitcherUnit(unittest.TestCase):
    def test_retries_then_suppresses(self) -> None:
        s = Switcher()
        st = {"scene": "forest", "scene_seq": 4, "boot_id": 1}
        self.assertTrue(s.should_start("fire", "forest"))
        s.begin("fire", st, 0.0)
        self.assertIsNone(s.check({**st, "pending": "fire"}, 0.1))
        self.assertEqual(s.abort("lost", "lost"), "lost")
        self.assertTrue(s.should_start("fire", "forest"))  # one link loss: retried
        s.begin("fire", st, 1.0)
        s.abort("lost", "lost")
        self.assertFalse(s.should_start("fire", "forest"))  # twice in a row: wait for the user
        self.assertTrue(s.should_start("desert", "forest"))
        s.user_select()
        self.assertTrue(s.should_start("fire", "forest"))
        s.begin("fire", st, 2.0)
        self.assertEqual(s.check({**st, "scene": "fire", "scene_seq": 5}, 2.2), "done")
        self.assertFalse(s.should_start("fire", "fire"))

    def test_stale_scene_error_of_another_scene_does_not_abort(self) -> None:
        # The board keeps the last scene_error until the next first frame (hardware test 2026-12-04)
        old = {"scene": "nope", "error": "unknown scene"}
        st = {"scene": "forest", "scene_seq": 4, "boot_id": 1, "pending": None, "scene_error": old}
        s = Switcher()
        s.begin("fire", {**st, "scene_error": None}, 0.0)  # the error landed after the state begin() saw
        self.assertIsNone(s.check(st, 0.15))
        self.assertIsNone(s.check({**st, "pending": "fire"}, 0.3))
        crash = {"scene": "forest", "error": "crash in forest"}  # the outgoing scene, mid-fade
        self.assertIsNone(s.check({**st, "pending": "fire", "scene_error": crash}, 0.45))
        self.assertEqual(s.check({**st, "scene": "fire", "scene_seq": 5, "scene_error": crash}, 0.6), "done")
        # an error naming the target ends it at once, stale or new
        s.begin("desert", {**st, "scene_error": {"scene": "desert", "error": "import error"}}, 1.0)
        self.assertIsNone(s.check({**st, "pending": "desert",
                                   "scene_error": {"scene": "desert", "error": "import error"}}, 1.15))
        self.assertEqual(s.check({**st, "scene_error": {"scene": "desert", "error": "import error"}}, 1.3),
                         "scene_error")
        s.user_select()
        s.begin("desert", st, 2.0)
        self.assertEqual(s.check({**st, "pending": "desert", "scene_error": {"scene": "desert", "error": "x"}},
                                 2.15), "scene_error")

    def test_slow_parallax_switch_is_not_a_timeout(self) -> None:
        st = {"scene": "fire", "scene_seq": 7, "boot_id": 1, "pending": None, "scene_error": None}
        s = Switcher()
        s.begin("forest", st, 0.0)
        for t in (0.5, 1.5, 2.5, 3.5, 4.3):  # forest took 4.0 - 4.3 s on the board
            self.assertIsNone(s.check({**st, "pending": "forest"}, t))
        self.assertEqual(s.check({**st, "scene": "forest", "scene_seq": 8}, 4.4), "done")
        self.assertGreaterEqual(SWITCH_TIMEOUT_S, 7.0)


class PushAndSettings(SwitchCase):
    async def test_settings_burst_pushes_once_with_check(self) -> None:
        await self.start()
        n_push, n_tcp = len(self.panel.pushes), len(self.panel.tcp_log)
        for v in (0.5, 0.6, 0.7, 0.8, 0.9):
            code, body = await self.ctl.settings_put({"brightness": {"standard": v}})
            self.assertEqual((code, body["settings"]["brightness"]["standard"]), (200, v))
        await self.tick(0.3)
        self.assertEqual(len(self.panel.pushes), n_push)  # debounced
        self.assertTrue(self.ctl.get_state()["push"]["pending"])
        self.t = time.monotonic() + 1.2
        await self.ctl._step(self.t)
        self.assertEqual(len(self.panel.pushes), n_push + 1)
        self.assertEqual(json.loads(self.panel.pushes[-1])["brightness"], {"standard": 0.9})
        self.assertEqual([h["cmd"] for h in self.panel.tcp_log[n_tcp:n_tcp + 2]], ["check_config", "put_config"])
        await self.tick(2.0)
        self.assertEqual(len(self.panel.pushes), n_push + 1)
        self.assertFalse(self.ctl.get_state()["push"]["pending"])

    async def test_a_config_without_a_scene_keeps_the_panels_own(self) -> None:
        """A new PC's config has no selection: its first settings push must not send the panel to its default
        scene (it keeps the one set at provisioning, e.g. the gift wordmark)."""
        patcher = mock.patch("lumitron_host.lumitron._elapsed_clock", lambda: 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.panel.selection = self.panel.scene = "desert"
        self.ctl = self.controller({"presence": "present"}, panel_cfg={})
        self.t = await self.ready(self.ctl)
        self.assertEqual(self.panel.pushes, [])   # nothing to push yet
        await self.ctl.settings_put({"brightness": {"standard": 0.5}})
        self.t = time.monotonic() + 1.2
        for _ in range(4):
            await self.ctl._step(self.t)
            self.t += 0.3
        self.assertTrue(self.panel.pushes)
        pushed = json.loads(self.panel.pushes[-1])
        self.assertEqual((pushed["selection"], pushed["brightness"]), ({"scene": "desert"}, {"standard": 0.5}))
        self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["selection"], {"scene": "desert"})
        self.assertEqual(self.panel.selection, "desert")

    async def test_first_push_is_checked_too(self) -> None:
        self.ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        await self.ready(self.ctl)
        cmds = [h["cmd"] for h in self.panel.tcp_log]
        self.assertEqual(cmds[:2], ["check_config", "put_config"])  # before the catalogue is known

    async def test_old_firmware_push_without_check(self) -> None:
        self.ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}},
                                   new_fw=False)
        await self.ready(self.ctl)
        self.assertEqual(len(self.panel.pushes), 1)  # "unknown cmd" -> put_config alone
        self.assertIs(self.ctl.caps["check_config"], False)

    async def test_settings_write_keeps_leases_and_holds(self) -> None:
        await self.start()
        self.ctl._hold["scene"] = self.t + 2.0
        self.ctl.keeper.mark_sent("dim", 0.5, self.t)
        await self.ctl.settings_put({"brightness": {"standard": 0.5}})
        self.assertIn("scene", self.ctl._hold)
        self.assertEqual(self.ctl.keeper.sent["dim"], (0.5, self.t))
        await self.ctl.settings_put({"lock_idle": {"action": "dim"}})  # a pc change re-evaluates leases
        self.assertEqual(self.ctl.keeper.sent["dim"][1], float("-inf"))

    async def test_push_error_clears_once_in_step(self) -> None:
        await self.start()
        before = self.ctl.store.load()["config"]
        self.panel.check_error = "panel busy"
        await self.ctl.settings_put({"brightness": {"standard": 0.5}})
        await self.ctl._step(time.monotonic() + 1.5)
        self.assertIn("panel busy", self.ctl.get_state()["push"]["error"])
        self.panel.check_error = None
        code, _ = await self.ctl.config_put(before, self.ctl.store.sha())  # undone: what the panel has
        self.assertEqual(code, 200)
        await self.tick()
        self.assertIsNone(self.ctl.get_state()["push"]["error"])

    async def test_check_refusal_blocks_the_push(self) -> None:
        await self.start()
        n = len(self.panel.pushes)
        self.panel.check_error = "brightness.standard out of range"
        await self.ctl.settings_put({"brightness": {"hdr": 0.5}})
        self.t = time.monotonic() + 1.2
        await self.ctl._step(self.t)
        self.assertEqual(len(self.panel.pushes), n)
        self.assertIn("brightness.standard out of range", self.ctl.get_state()["push"]["error"])

    async def test_settings_round_trip(self) -> None:
        await self.start()
        code, body = await self.ctl.settings_put({
            "scenes": {"forest": {"brightness": 0.4}},
            "orientation": {"invert_y": True},
            "status_led": {"level": 0.3, "states": {"wifi": {"color": [1, 2, 3], "n": 4}}},
            "lock_idle": {"action": "dim", "level": 0.1},
        })
        self.assertEqual(code, 200)
        s = body["settings"]
        self.assertEqual(s["scenes"], {"forest": {"brightness": 0.4, "hdr": None, "clock": None}})
        self.assertEqual(s["orientation"], {"invert_x": False, "invert_y": True, "landscape": False})
        self.assertEqual(s["status_led"]["states"]["wifi"], {"color": [1, 2, 3], "n": 4})
        self.assertEqual(s["status_led"]["states"]["ok"], {"color": [0, 255, 0]})  # default
        self.assertEqual(self.ctl.pc.lock_idle, {"action": "dim", "level": 0.1})
        disk = json.loads((self.dir / "lumitron.json").read_text())
        self.assertEqual(disk["pc"]["lock_idle"], {"action": "dim", "level": 0.1})
        self.assertEqual(disk["pc"]["host"], "127.0.0.1")  # the rest rides along
        self.assertNotIn("lock_idle", disk)
        # null = back to the global value; a null scene drops its overrides
        code, body = await self.ctl.settings_put({"scenes": {"forest": {"brightness": None}}})
        self.assertNotIn("scenes", json.loads((self.dir / "lumitron.json").read_text()))
        code, body = await self.ctl.settings_put({"scenes": {"fire": {"hdr": 0.5}, "forest": None}})
        self.assertEqual(body["settings"]["scenes"], {"fire": {"brightness": None, "hdr": 0.5, "clock": None}})
        st = self.ctl.get_state()
        self.assertEqual(st["desired"]["settings"], body["settings"])

    async def test_settings_on_unreadable_file(self) -> None:
        await self.start()
        (self.dir / "lumitron.json").write_text("{oops")
        code, body = await self.ctl.settings_put({"brightness": {"standard": 0.5}})
        self.assertEqual(code, 409)
        self.assertEqual((self.dir / "lumitron.json").read_text(), "{oops")

    async def test_own_write_does_not_log_reloaded(self) -> None:
        await self.start()
        with self.assertLogs("lumitron_host.lumitron", level="INFO") as logs:
            await self.ctl.select_scene("fire")
            await self.ctl.settings_put({"brightness": {"standard": 0.5}})
        self.assertFalse(any("Reloaded" in m for m in logs.output))
        cfg = json.loads((self.dir / "lumitron.json").read_text())
        cfg["fade_ms"] = 123
        (self.dir / "lumitron.json").write_text(json.dumps(cfg))
        with self.assertLogs("lumitron_host.lumitron", level="INFO") as logs:
            self.ctl._reload_file(self.t + 5.0)
        self.assertTrue(any("Reloaded" in m for m in logs.output))


class SettingsValidation(unittest.TestCase):
    def bad(self, patch: object) -> list[str]:
        _, errs = apply_settings_patch({"pc": {"host": "x"}}, patch)
        return [e["where"] for e in errs]

    def test_rejects(self) -> None:
        self.assertEqual(self.bad({}), [""])
        self.assertEqual(self.bad([1]), [""])
        self.assertEqual(self.bad({"bright": 1}), ["bright"])
        self.assertEqual(self.bad({"brightness": {"standard": 1.5}}), ["brightness.standard"])
        self.assertEqual(self.bad({"brightness": {"standard": True}}), ["brightness.standard"])
        self.assertEqual(self.bad({"brightness": {"std": 0.5}}), ["brightness.std"])
        self.assertEqual(self.bad({"brightness": None}), ["brightness"])
        self.assertEqual(self.bad({"brightness": 0.5}), ["brightness"])
        self.assertEqual(self.bad({"scenes": None}), ["scenes"])
        self.assertEqual(self.bad({"scenes": {"fire": {"hdr": -0.1}}}), ["scenes.fire.hdr"])
        self.assertEqual(self.bad({"scenes": {"fire": 0.5}}), ["scenes.fire"])
        self.assertEqual(self.bad({"orientation": {"invert_x": 1}}), ["orientation.invert_x"])
        self.assertEqual(self.bad({"status_led": {"level": 2}}), ["status_led.level"])
        self.assertEqual(self.bad({"status_led": {"states": {"disco": {}}}}), ["status_led.states.disco"])
        self.assertEqual(self.bad({"status_led": {"states": None}}), ["status_led.states"])
        self.assertEqual(self.bad({"status_led": {"states": {"ok": {"n": 2}}}}), ["status_led.states.ok.n"])
        self.assertEqual(self.bad({"status_led": {"states": {"wifi": {"n": -1}}}}), ["status_led.states.wifi.n"])
        self.assertEqual(self.bad({"status_led": {"states": {"wifi": {"n": 10}}}}), ["status_led.states.wifi.n"])
        self.assertEqual(apply_settings_patch({}, {"status_led": {"states": {"wifi": {"n": 0}}}})[1], [])
        self.assertEqual(self.bad({"status_led": {"states": {"wifi": {"color": [1, 2]}}}}),
                         ["status_led.states.wifi.color"])
        self.assertEqual(self.bad({"status_led": {"states": {"wifi": {"color": [1, 2, 256]}}}}),
                         ["status_led.states.wifi.color"])
        self.assertEqual(self.bad({"lock_idle": {"action": "explode"}}), ["lock_idle.action"])
        self.assertEqual(self.bad({"lock_idle": {"level": 3}}), ["lock_idle.level"])

    def test_merge_and_push_shape(self) -> None:
        cfg = {"status_led_level": 0.7, "brightness": {"hdr": 0.5}}
        self.assertEqual(settings_view(cfg)["status_led"]["level"], 0.7)  # the older key is read
        new, errs = apply_settings_patch(cfg, {"brightness": {"standard": 0.6}, "status_led": {"level": 0.2}})
        self.assertEqual(errs, [])
        self.assertEqual(new["brightness"], {"hdr": 0.5, "standard": 0.6})
        self.assertNotIn("status_led_level", new)  # one source of truth on disk ...
        self.assertEqual(compile_panel_config(new)["status_led_level"], 0.2)  # ... pushed both ways
        self.assertEqual(cfg, {"status_led_level": 0.7, "brightness": {"hdr": 0.5}})  # input untouched
        view = settings_view({"brightness": {"standard": 7}, "orientation": {"invert_x": "yes"}})
        self.assertEqual((view["brightness"]["standard"], view["orientation"]["invert_x"]), (1.0, False))


class OrientationPreview(SwitchCase):
    def previews(self) -> list[dict]:
        return self.panel.cmds("preview")

    async def test_lease_renewal_and_stop(self) -> None:
        await self.start(orientation={"invert_x": False, "invert_y": True})
        v = self.ctl.orientation_preview(True, True, False)
        self.assertEqual((v["active"], v["invert_x"], v["invert_y"]), (True, True, False))
        await self.tick()
        p = self.previews()[-1]
        self.assertEqual((p["invert_x"], p["invert_y"], p["show_orientation"], p["for_s"]), (True, False, True, 30))
        await self.tick(5.0)
        self.assertEqual(len(self.previews()), 1)
        await self.tick(5.5)  # renewed while the preview is open
        self.assertEqual(len(self.previews()), 2)
        self.ctl.orientation_preview(True, False, False)  # the user flips a box: sent at once
        await self.tick()
        self.assertEqual((len(self.previews()), self.previews()[-1]["invert_x"]), (3, False))
        self.ctl.orientation_preview(False)
        await self.tick()
        p = self.previews()[-1]
        self.assertEqual((p["show_orientation"], p["invert_x"], p["invert_y"]), (False, False, True))  # saved flags
        self.assertLess(p["for_s"], 1)
        await self.tick(11)
        self.assertEqual(len(self.previews()), 4)
        self.assertEqual(self.ctl.preview_view()["active"], False)

    async def test_confirm_releases_after_the_push(self) -> None:
        # The manager saves the flags, then ends the preview: the release must follow the push, or
        # the panel shows its old orientation until the push lands (seen on the board)
        await self.start()
        self.ctl.orientation_preview(True, True, True)
        await self.tick()
        st, _ = await self.ctl.settings_put({"orientation": {"invert_x": True, "invert_y": True}})
        self.assertEqual(st, 200)
        self.ctl.orientation_preview(False)
        n = len(self.panel.pushes)
        await self.tick(0.3)  # push still debounced: the preview stays
        self.assertEqual(self.previews()[-1]["show_orientation"], True)
        await self.ctl._step(time.monotonic() + 1.5)  # push lands, then the release
        self.assertEqual(len(self.panel.pushes), n + 1)
        self.assertIn(b'"invert_x":true', self.panel.pushes[-1])
        p = self.previews()[-1]
        self.assertEqual((p["show_orientation"], p["invert_x"], p["invert_y"]), (False, True, True))

    async def test_cancel_releases_at_once_despite_a_pending_push(self) -> None:
        await self.start()
        await self.ctl.settings_put({"brightness": {"standard": 0.5}})  # an unrelated push is due
        self.ctl.orientation_preview(True, True, False)
        await self.tick()
        self.ctl.orientation_preview(False)  # cancel: the saved flags are not the previewed ones
        await self.tick(0.1)
        p = self.previews()[-1]
        self.assertEqual((p["show_orientation"], p["invert_x"], p["invert_y"]), (False, False, False))

    async def test_ends_when_the_ui_stops_calling(self) -> None:
        await self.start()
        self.ctl.orientation_preview(True, True, True)
        await self.tick()
        await self.ctl._step(time.monotonic() + 31)
        p = self.previews()[-1]
        self.assertEqual((len(self.previews()), p["show_orientation"]), (2, False))

    async def test_defaults_to_saved_flags_and_survives_reboot(self) -> None:
        await self.start(orientation={"invert_x": True})
        self.ctl.orientation_preview(True)
        await self.tick()
        self.assertEqual((self.previews()[-1]["invert_x"], self.previews()[-1]["invert_y"]), (True, False))
        self.panel.boot_id = 4321
        await self.tick(5.1)  # reboot seen -> resume
        await self.tick()
        self.assertEqual(len(self.previews()), 2)  # re-sent to the rebooted panel


class Phase3Routes(PanelCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel.catalog_extra = {"forest": {"max_brightness": 0.3, "hdr": True, "needs_pc": False}}
        self.ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        await self.ready(self.ctl)
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.lumitron = self.ctl
        self.server = await asyncio.start_server(d._handle_http_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        await super().asyncTearDown()

    async def http(self, method: str, path: str, body: object = None) -> tuple[int, dict]:
        data = b"" if body is None else json.dumps(body).encode()
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        hdr = "X-Lumitron: test\r\n" if method not in ("GET", "HEAD") else ""
        writer.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n{hdr}Content-Length: {len(data)}\r\n\r\n".encode() + data)
        await writer.drain()
        resp = await reader.read()
        writer.close()
        head, _, payload = resp.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(payload or b"{}")

    async def test_state_settings_preview_scenes(self) -> None:
        code, st = await self.http("GET", "/lumitron/state")
        self.assertEqual(code, 200)
        self.assertEqual(st["switching"], {"status": "idle", "target": None, "error": None})
        self.assertEqual(st["desired"]["selection"], {"scene": "forest"})
        self.assertEqual(st["desired"]["settings"]["brightness"], {"standard": 1.0, "hdr": 1.0})
        self.assertEqual((st["reported"]["scene"], st["reported"]["scene_seq"], st["reported"]["online"]),
                         ("forest", 0, True))
        self.assertEqual(st["reported"]["orientation"], {"invert_x": False, "invert_y": False})
        self.assertNotIn("settings_hash", st["reported"])
        self.assertEqual(st["orientation_preview"]["active"], False)
        self.assertEqual(st["push"], {"pending": False, "error": None})
        code, _ = await self.http("POST", "/lumitron/state")
        self.assertEqual(code, 405)

        code, body = await self.http("PUT", "/lumitron/settings", {"brightness": {"hdr": 0.25}})
        self.assertEqual((code, body["settings"]["brightness"]["hdr"]), (200, 0.25))
        code, body = await self.http("PUT", "/lumitron/settings", {"brightness": {"hdr": 4}})
        self.assertEqual((code, body["errors"][0]["where"]), (422, "brightness.hdr"))
        code, body = await self.http("PUT", "/lumitron/settings", {})
        self.assertEqual(code, 422)

        code, body = await self.http("POST", "/lumitron/orientation-preview", {"invert_x": True, "show": True})
        self.assertEqual((code, body["preview"]["active"], body["preview"]["invert_x"]), (200, True, True))
        code, body = await self.http("POST", "/lumitron/orientation-preview", {"invert_x": "yes"})
        self.assertEqual(code, 400)
        code, body = await self.http("POST", "/lumitron/orientation-preview", {"show": False})
        self.assertEqual((code, body["preview"]["active"]), (200, False))

        code, body = await self.http("GET", "/lumitron/scenes")
        forest = next(s for s in body["scenes"] if s["name"] == "forest")
        self.assertEqual((forest["max_brightness"], forest["hdr"], forest["needs_pc"]), (0.3, True, False))
        self.assertNotIn("max_brightness", next(s for s in body["scenes"] if s["name"] == "fire"))

        code, st = await self.http("POST", "/lumitron/select", {"scene": "fire"})
        self.assertEqual((code, st["desired"]["selection"]["scene"], st["selection"]), (200, "fire", "fire"))
        code, st = await self.http("GET", "/lumitron")
        self.assertEqual((code, st["selection"]), (200, "fire"))

        (self.dir / "lumitron.json").write_text("{oops")  # a broken hand edit is never written over
        code, _ = await self.http("POST", "/lumitron/select", {"scene": "desert"})
        self.assertEqual(code, 409)
        code, _ = await self.http("PUT", "/lumitron/settings", {"brightness": {"hdr": 0.5}})
        self.assertEqual(code, 409)
        self.assertEqual((self.dir / "lumitron.json").read_text(), "{oops")


if __name__ == "__main__":
    unittest.main()
