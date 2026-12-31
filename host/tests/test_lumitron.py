"""Unit tests for lumitron_host.lumitron (stdlib unittest; a fake coordinator runs on 127.0.0.1).

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from lumitron_host.lumitron import (
    DIAG_RETRY_S,
    LumitronClient,
    LumitronController,
    LumitronError,
    Inputs,
    LeaseKeeper,
    PcSettings,
    load_lumitron_file,
    migrate_legacy_files,
    parse_pong,
)
from lumitron_host.lumitron_rules import resolve
from lumitron_host.lumitron_state import (
    describe_boot, health_view, record_restart, restart_counts, restart_log, restart_tally, scene_text, temp_band,
    temp_view, unexpected_restart,
)


# --------------------------------------------------------------------------- fake panel


class FakePanel(asyncio.DatagramProtocol):
    """Just enough of the firmware's lumitron_control.py to exercise the PC side."""

    def __init__(self) -> None:
        self.received: list[dict] = []  # every command datagram, answered or not
        self.log: list[dict] = []       # commands that were answered
        self.drop_next = 0
        self.drop_cmds: set[str] = set()  # e.g. {"event:resume"} or {"state"}
        self.silent = False
        self.token = ""
        self.boot_id = 1234
        self.device_id = "desktop"
        self.scene = "forest"
        self.selection = "forest"       # the persisted selection (play without for_s sets it)
        self.refuse_blank = False       # a panel without the blank scene refuses `play blank`
        self.scenes = ["fire", "matrix", "forest", "desert", "screen", "clock", "mouse"]
        self.scenes_hash: str | None = None  # set: state carries it (newer firmware)
        self.legacy_scenes = True       # False: state leaves out the name list (it would not fit a datagram)
        self.dim = 1.0
        self.rail = "main"
        self.config_hash = "00000000"
        self.pushes: list[bytes] = []
        self.new_fw = False             # True: TCP scenes / check_config
        self.check_error: str | None = None
        self.tcp_log: list[dict] = []
        self.tcp_delay = 0.0
        # contract v2 confirmed switching: scene_seq / pending / scene_error
        self.seq_fw = True              # False: an older firmware without them (and no `preview`)
        self.scene_seq = 0
        self.pending: str | None = None
        self.scene_error: str | None = None
        self.switch_delay = 0.0         # seconds from `play` to the first frame (checked on `state`)
        self.stall = False              # a queued switch never presents a frame
        self.fail_scenes: set[str] = set()  # these are queued, then fail with scene_error
        self.catalog_extra: dict[str, dict] = {}  # extra catalogue fields per scene (max_brightness, ...)
        self.diag: dict | None = None   # the `diag` reply (lumitron_diag); None: older firmware ("unknown cmd")
        self.diag_error: str | None = None  # `diag` answers {"ok": false, "error": this} (a transient failure)
        self._switch_at = 0.0
        self.transport: asyncio.DatagramTransport | None = None
        self.udp_port = 0
        self.tcp_port = 0
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=("127.0.0.1", 0))
        self.udp_port = self.transport.get_extra_info("sockname")[1]
        self._server = await asyncio.start_server(self._tcp, "127.0.0.1", 0)
        self.tcp_port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.transport:
            self.transport.close()
        if self._server:
            self._server.close()
            await self._server.wait_closed()

    def cmds(self, name: str) -> list[dict]:
        return [r for r in self.log if r.get("cmd") == name]

    def selects(self) -> list[str]:
        """Scenes played as the selection (`play` without a lease)."""
        return [r["scene"] for r in self.cmds("play") if "for_s" not in r]

    def _begin(self, scene: str) -> None:
        self.pending = scene
        self._switch_at = time.monotonic() + self.switch_delay
        self._advance()

    def _advance(self) -> None:
        """Finish a queued switch once its first frame is due."""
        if self.pending is None or self.stall or time.monotonic() < self._switch_at:
            return
        if self.pending in self.fail_scenes:
            self.scene_error = f"import error in {self.pending}"  # the old scene keeps playing
        else:
            self.scene = self.pending
            self.scene_seq += 1
        self.pending = None

    def events(self) -> list[str]:
        return [r["name"] for r in self.cmds("event")]

    def datagram_received(self, data: bytes, addr) -> None:
        if self.silent:
            return
        if data.startswith(b"BPING"):
            self.transport.sendto(f"BPONG C 21 31 {self.boot_id} {self.device_id} 1\n".encode(), addr)
            return
        req = json.loads(data)
        self.received.append(req)
        key = req.get("cmd") + (":" + req["name"] if req.get("cmd") == "event" else "")
        if self.drop_next > 0 or key in self.drop_cmds or req.get("cmd") in self.drop_cmds:
            self.drop_next = max(0, self.drop_next - 1)
            return
        self.log.append(req)
        cmd = req.get("cmd")
        res: dict = {"ok": True}
        if self.token and req.get("token") != self.token:
            res = {"ok": False, "error": "bad token"}
        elif cmd in ("state", "hello"):
            self._advance()
            res.update(scene=self.scene, selection=self.selection, dim=self.dim, rail=self.rail,
                       config_hash=self.config_hash, boot_id=self.boot_id, device_id=self.device_id,
                       led="pc", time_valid=True, orientation={"invert_x": False, "invert_y": False})
            if self.legacy_scenes:
                res["scenes"] = self.scenes
            if self.scenes_hash is not None:
                res["scenes_hash"] = self.scenes_hash
            if self.seq_fw:
                res.update(scene_seq=self.scene_seq, pending=self.pending, scene_error=self.scene_error)
        elif cmd == "play":
            if req["scene"] not in self.scenes or (req["scene"] == "blank" and self.refuse_blank):
                res = {"ok": False, "error": "unknown scene"}
            else:
                if "for_s" not in req:
                    self.selection = req["scene"]
                self._begin(req["scene"])
        elif cmd == "release":
            self._begin(self.selection)
        elif cmd == "preview" and self.seq_fw:
            pass
        elif cmd == "dim":
            self.dim = 1.0 if req.get("level") is None else req["level"]
        elif cmd == "overlay":
            pass
        elif cmd == "event":
            if req["name"] in ("sleep", "shutdown"):
                self.rail = "usb"
            elif req["name"] == "resume":
                self.rail = "main"
            res["rail"] = self.rail
        elif cmd == "diag" and self.diag_error:
            res = {"ok": False, "error": self.diag_error}
        elif cmd == "diag" and self.diag is not None:
            res.update(self.diag)
        else:
            res = {"ok": False, "error": "unknown cmd"}
        res.update(id=req.get("id"), v=1)
        self.transport.sendto(json.dumps(res).encode(), addr)

    async def _tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        hdr = json.loads(await reader.readline())
        self.tcp_log.append(hdr)
        body = await reader.readexactly(int(hdr["len"])) if "len" in hdr else b""
        if self.tcp_delay:
            await asyncio.sleep(self.tcp_delay)
        cmd = hdr.get("cmd")
        if cmd == "put_config":
            sel = (json.loads(body).get("selection") or {}).get("scene")
            if sel in self.scenes:
                self.selection = sel
            self.pushes.append(body)
            self.config_hash = "%08x" % (len(self.pushes) * 7919)
            res: dict = {"ok": True, "hash": self.config_hash}
        elif cmd == "scenes" and self.new_fw:
            res = {"ok": True, "scenes": [
                {"name": n, "title": n.title(), "kind": "live" if n == "screen" else "ambient",
                 **self.catalog_extra.get(n, {})}
                for n in self.scenes]}
        elif cmd == "check_config" and self.new_fw:
            json.loads(body)
            res = {"ok": False, "error": self.check_error} if self.check_error else {"ok": True}
        else:
            res = {"ok": False, "error": "unknown cmd"}
        writer.write((json.dumps(res) + "\n").encode())
        await writer.drain()
        writer.close()


# --------------------------------------------------------------------------- pure helpers


class PureHelpers(unittest.TestCase):
    def test_describe_boot(self) -> None:
        def boot(cause, why=None, up=None, t=None, mx=None):
            return {"cause": cause, "why": why, "prev_up_s": up, "prev_temp_c": t, "prev_max_c": mx}

        line = describe_boot({"boot": boot("power", up=3720, t=58, mx=61), "temp_c": 44, "max_c": 44, "up_s": 240})
        self.assertEqual(line, "booted 4 min ago: lost power briefly (likely a brownout: the supply dipped); "
                               "before that it ran 62 min, chip 58 C (hottest 61 C); chip now 44 C")
        self.assertIn("powered on (or a brownout", describe_boot({"boot": boot("power"), "up_s": 30}))
        self.assertIn("crashed (MemoryError)", describe_boot({"boot": boot("hard", "crash MemoryError", 5400, 50, 50)}))
        self.assertIn("ran 3 h 10 min, chip 50 C;", describe_boot({"boot": boot("hard", "crash X", 11400, 50, 50),
                                                                   "temp_c": 41}))
        self.assertIn("restarted to install or roll back an update", describe_boot({"boot": boot("hard", "update")}))
        self.assertIn("restarted itself (low memory)", describe_boot({"boot": boot("hard", "heap")}))
        self.assertIn("restarted itself (low heap: 540k)", describe_boot({"boot": boot("hard", "heap 540k")}))
        self.assertIn("restarted itself (low exec heap: 12k)", describe_boot({"boot": boot("hard", "exec 12k")}))
        self.assertIn("restarted itself (mystery)", describe_boot({"boot": boot("hard", "mystery")}))
        self.assertIn("watchdog reset", describe_boot({"boot": boot("wdt")}))
        self.assertIn("reset cause not reported", describe_boot({"boot": boot(None)}))
        self.assertIn("reset cause unknown", describe_boot({"boot": boot("unknown")}))
        self.assertEqual(describe_boot({}), "booted: reset cause not reported")  # malformed: never raises
        self.assertIn("reset cause unknown", describe_boot({"boot": {"cause": ["hard"]}}))  # unhashable cause
        self.assertIn("booted 3 d 2 h ago", describe_boot({"boot": None, "up_s": 266400}))
        sc = {"name": "aquarium", "stage": "load", "from": "forest"}
        self.assertIn("crashed (MemoryError) while loading aquarium (after forest);",
                      describe_boot({"boot": dict(boot("hard", "crash MemoryError", 60, 50, 52), prev_scene=sc)}))

    def test_temp_bands(self) -> None:
        self.assertEqual([temp_band(c) for c in (25, 69, 70, 84, 85, 120)],
                         ["normal", "normal", "warm", "warm", "hot", "hot"])
        self.assertIsNone(temp_band(None))
        self.assertIsNone(temp_band(True))
        v = temp_view({"temp_c": 61, "max_c": 72}, at=5.0)
        self.assertEqual((v["c"], v["band"], v["max_c"], v["max_band"], v["at"]), (61, "normal", 72, "warm", 5.0))
        self.assertEqual((v["warm_c"], v["hot_c"]), (70, 85))
        none = temp_view(None, at=5.0)  # no diag (older firmware, panel lost): no reading, no time
        self.assertEqual((none["c"], none["band"], none["at"]), (None, None, None))

    def test_restart_counts_and_health_view(self) -> None:
        now = time.mktime(time.strptime("2026-12-20 12:00:00", "%Y-%m-%d %H:%M:%S"))
        at = lambda h: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - h * 3600))
        cache = {"restarts": {"log": [
            {"at": at(30), "device": "a"}, {"at": at(20), "device": "a"}, {"at": at(5), "device": "a"},
            {"at": at(0.5), "device": "a"}, {"at": at(0.2), "device": "b"}, {"at": "junk", "device": "a"},
        ], "seen": []}}
        self.assertEqual(restart_counts(cache, "a", now), {"1h": 1, "8h": 2, "24h": 3})
        self.assertEqual(restart_counts(cache, None, now), {"1h": 2, "8h": 3, "24h": 4})
        self.assertEqual(restart_counts({}, "a", now), {"1h": 0, "8h": 0, "24h": 0})
        b0 = (int(now // 300) - 1) * 300  # one full 5-minute step before now
        log = [(now - 90000, 40, 900000, 50000),  # older than 24 h: dropped
               (b0 + 10, 55, 1500000, 40960), (b0 + 70, 61, 1400000, 30720), (b0 + 130, None, None, None),
               (now, 58, 1450000, None), "junk"]
        v = health_view(log, cache, "a", now)
        self.assertEqual(v["history"][0], [b0, 61, 1400000 // 1024, 30])  # hottest, lowest memory per step
        self.assertEqual(v["history"][-1][1:], [58, 1450000 // 1024, None])
        self.assertEqual(len(v["history"]), 2)
        self.assertEqual(len(v["restart_at"]), 3)  # device a, last 24 h
        self.assertEqual((v["restarts"]["24h"], v["low_exec_kb"], v["step_s"]), (3, 16, 300))
        self.assertEqual(health_view(None, {}, None, now)["history"], [])

    def test_scene_text(self) -> None:
        self.assertEqual(scene_text({"name": "fire", "stage": "play", "from": None}), "playing fire")
        self.assertEqual(scene_text({"name": "mouse", "stage": "switch", "from": "forest", "source": "pc"}),
                         "switching to mouse (after forest), as last seen by the PC")
        self.assertEqual(scene_text({"name": "x", "stage": 3, "from": "x"}), "on x")
        self.assertIsNone(scene_text(None))
        self.assertIsNone(scene_text({"name": ""}))

    def test_restart_tally(self) -> None:
        def boot(cause, why=None, prev_up=None, scene=None):
            b = {"cause": cause, "why": why, "prev_up_s": prev_up}
            if scene:
                b["prev_scene"] = {"name": scene, "stage": "play", "from": None}
            return {"boot": b}

        self.assertTrue(unexpected_restart(boot("hard", "crash OSError")["boot"]))
        self.assertTrue(unexpected_restart(boot("power", prev_up=300)["boot"]))   # likely brownout
        self.assertTrue(unexpected_restart(boot("wdt")["boot"]))
        self.assertTrue(unexpected_restart(boot("hard", "heap")["boot"]))
        self.assertTrue(unexpected_restart(boot("hard", "heap 540k")["boot"]))
        self.assertTrue(unexpected_restart(boot("hard", "exec 12k")["boot"]))
        self.assertTrue(unexpected_restart(boot("hard")["boot"]))
        self.assertFalse(unexpected_restart(boot("power")["boot"]))               # a real power-on
        self.assertFalse(unexpected_restart(boot("hard", "update")["boot"]))
        self.assertFalse(unexpected_restart(boot("soft")["boot"]))
        self.assertFalse(unexpected_restart(None))
        cache: dict = {}
        self.assertEqual(record_restart(cache, "d", 1, boot("hard", "crash X", scene="aquarium"), "0.5.1", at=0),
                         {"aquarium": 1})
        self.assertIsNone(record_restart(cache, "d", 1, boot("hard", "crash X", scene="aquarium")))  # same boot
        self.assertIsNone(record_restart(cache, "d", 2, boot("hard", "update", scene="fire")))       # expected
        record_restart(cache, "d", 3, boot("wdt", scene="aquarium"))
        record_restart(cache, "d", 4, boot("power", prev_up=10))
        record_restart(cache, "d", 5, boot("hard", "heap 540k", scene="fire"))
        record_restart(cache, "d", 6, boot("hard", "exec 12k", scene="fire"))
        self.assertEqual(restart_tally(cache), {"aquarium": 2, "fire": 2, "unknown": 1})
        self.assertEqual(cache["restarts"]["log"][0]["version"], "0.5.1")
        for i in range(100):
            record_restart(cache, "d", 100 + i, boot("wdt", scene="fire"))
        self.assertEqual(len(cache["restarts"]["log"]), 50)
        self.assertEqual(len(cache["restarts"]["seen"]), 20)
        self.assertEqual(restart_tally({"restarts": "junk"}), {})
        junk: dict = {"restarts": "junk"}  # a hand-edited cache never breaks recording or the state view
        self.assertIsNone(record_restart(junk, "d", 1, boot("soft")))
        self.assertEqual(junk, {"restarts": "junk"})  # untouched by an expected restart
        self.assertEqual(record_restart(junk, "d", 2, boot("wdt", scene="fire")), {"fire": 1})
        bad_log: dict = {"restarts": {"log": 5, "seen": "x"}}
        self.assertEqual(restart_log(bad_log), [])
        self.assertEqual(record_restart(bad_log, "d", 3, boot("wdt")), {"unknown": 1})
        self.assertEqual(restart_tally({"restarts": {"log": [{"scene": ""}, "x"]}}), {"unknown": 2})

    def test_parse_pong(self) -> None:
        p = parse_pong(b"BPONG C 21 31 987654 desktop 1\n")
        self.assertIsNotNone(p)
        assert p is not None
        self.assertEqual((p.cols, p.rows, p.boot_id, p.device_id, p.proto), (21, 31, 987654, "desktop", 1))
        self.assertIsNone(parse_pong(b"BPONG 21 31\n"))  # mouse/screen pong, not a coordinator
        self.assertIsNone(parse_pong(b"BPONG C 21 x 1 d 1\n"))
        self.assertIsNone(parse_pong(b"BPONG C 21 31\n"))

    def test_settings_defaults_and_clamps(self) -> None:
        s = PcSettings.from_dict({"lease_s": 1, "sleep_ack_timeout_s": 99,
                                  "screen_scene": None, "lock_idle": {"action": "dim", "level": 3}})
        self.assertEqual(s.lease_s, 6.0)
        self.assertEqual(s.sleep_ack_timeout_s, 4.0)
        self.assertIsNone(s.screen_scene)
        self.assertEqual(s.lock_idle, {"action": "dim", "level": 1.0})
        self.assertEqual(PcSettings().lock_idle["action"], "nothing")
        self.assertEqual(PcSettings.from_dict({"lock_idle": {"action": "zzz"}}).lock_idle["action"], "nothing")
        self.assertEqual(PcSettings.from_dict({"presence": {"locked": {"dim": 0.1}}}).lock_idle["action"], "nothing")
        self.assertEqual(PcSettings.from_dict("junk").screen_scene, "screen")
        self.assertIsNone(PcSettings.from_dict({"host": "auto"}).fixed_host)
        self.assertEqual(PcSettings.from_dict({"host": "10.0.0.9"}).fixed_host, "10.0.0.9")

    def test_load_lumitron_file(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lumitron.json"
            f = load_lumitron_file(p)
            self.assertIsNone(f.panel_body)
            self.assertEqual(f.error, "")
            self.assertFalse(f.unreadable)

            p.write_text(json.dumps({"selection": {"scene": "fire"}, "pc": {"host": "10.0.0.5"}}))
            f = load_lumitron_file(p)
            self.assertEqual(f.pc.host, "10.0.0.5")
            self.assertEqual(f.selection, "fire")
            assert f.panel_body is not None
            self.assertNotIn(b'"pc"', f.panel_body)
            self.assertEqual(json.loads(f.panel_body), {"selection": {"scene": "fire"}})
            sha = f.sha

            # keys the panel dropped (playlist, schedule, ...) are not pushed
            p.write_text(json.dumps({"selection": {"scene": "fire"}, "playlist": ["x"], "schedule": [], "dim": 0.5,
                                     "shuffle": True, "brightness_curve": [], "usb_scene": "x"}))
            self.assertEqual(json.loads(load_lumitron_file(p).panel_body or b"{}"), {"selection": {"scene": "fire"}})
            p.write_text(json.dumps({"playlist": ["x"], "pc": {"host": "10.0.0.5"}}))
            self.assertIsNone(load_lumitron_file(p).panel_body)

            p.write_text(json.dumps({"pc": {"host": "10.0.0.5"}, "selection": {"scene": "fire"}}, indent=4))
            self.assertEqual(load_lumitron_file(p).sha, sha)  # formatting / pc-only edits do not re-push

            p.write_text(json.dumps({"pc": {}}))
            self.assertIsNone(load_lumitron_file(p).panel_body)

            p.write_text("{not json")
            f = load_lumitron_file(p)
            self.assertIn("invalid", f.error)
            self.assertTrue(f.unreadable)

            p.write_text(json.dumps({"blob": "x" * 20000}))
            f = load_lumitron_file(p)
            self.assertIsNone(f.panel_body)
            self.assertIn("max", f.error)

    def test_resolve(self) -> None:
        pc = PcSettings()
        self.assertEqual(resolve(pc, Inputs("present")).scene, None)
        # lock / idle: nothing by default, then dim / blank
        self.assertEqual((resolve(pc, Inputs("locked")).scene, resolve(pc, Inputs("locked")).dim), (None, None))
        pc.lock_idle = {"action": "dim", "level": 0.3}
        for presence in ("away_idle", "locked"):
            r = resolve(pc, Inputs(presence))
            self.assertEqual((r.scene, r.dim), (None, 0.3))
        r = resolve(pc, Inputs("away_parked"))
        self.assertEqual((r.scene, r.dim), (None, None))
        pc.lock_idle = {"action": "blank", "level": 0.3}
        r = resolve(pc, Inputs("locked"))
        self.assertEqual((r.scene, r.dim), ("blank", None))
        r = resolve(pc, Inputs("locked"), blank_ok=False)  # the panel has no blank scene
        self.assertEqual((r.scene, r.dim), (None, 0.0))
        # a manual dim replaces the lock / idle dim
        pc.lock_idle = {"action": "dim", "level": 0.3}
        self.assertEqual(resolve(pc, Inputs("locked"), manual_dim=0.6).dim, 0.6)
        self.assertEqual(resolve(pc, Inputs("present"), manual_dim=0.6).dim, 0.6)
        # screen mirror (selecting / streaming / held still) beats everything
        for st in ("starting", "selecting", "streaming"):
            self.assertEqual(resolve(pc, Inputs("present", st)).scene, "screen")
        self.assertEqual(resolve(pc, Inputs("present", "off", still_active=True)).scene, "screen")
        # a paused stream (locked session) no longer holds the scene
        r = resolve(pc, Inputs("locked", "streaming", screen_paused=True))
        self.assertEqual((r.scene, r.dim), (None, 0.3))
        # no rules, no presence scenes: a legacy file's rules / presence are ignored
        legacy = PcSettings.from_dict({"rules": [{"id": "r"}], "presence": {"locked": {"scene": "clock"}}})
        self.assertIsNone(resolve(legacy, Inputs("locked")).scene)

    def test_lease_keeper(self) -> None:
        k = LeaseKeeper(30.0)
        self.assertIsNone(k.plan("dim", None, 0.0))
        self.assertEqual(k.plan("dim", 0.2, 0.0), ("send", 0.2))
        k.mark_sent("dim", 0.2, 0.0)
        self.assertIsNone(k.plan("dim", 0.2, 9.9))
        self.assertEqual(k.plan("dim", 0.2, 10.0), ("send", 0.2))  # renew at lease/3
        self.assertEqual(k.plan("dim", 0.05, 1.0), ("send", 0.05))  # changed level: now
        self.assertEqual(k.plan("dim", None, 1.0), ("release", 0.2))
        k.mark_released("dim")
        self.assertIsNone(k.plan("dim", None, 2.0))
        k.mark_sent("scene", "screen", 0.0)
        k.reset()
        self.assertEqual(k.plan("scene", "screen", 0.1), ("send", "screen"))
        # stale(): re-evaluate now, but a lease no longer wanted is still released
        k.mark_sent("other", 0.6, 5.0)
        k.stale()
        self.assertEqual(k.plan("other", 0.6, 5.1), ("send", 0.6))
        self.assertEqual(k.plan("other", None, 5.1), ("release", 0.6))


# --------------------------------------------------------------------------- client + controller


class WithFakePanel(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.panel = FakePanel()
        await self.panel.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    async def asyncTearDown(self) -> None:
        await self.panel.close()
        self.tmp.cleanup()

    def client(self) -> LumitronClient:
        return LumitronClient(udp_port=self.panel.udp_port, tcp_port=self.panel.tcp_port)

    async def test_request_reply_and_retry(self) -> None:
        async with self.client() as c:
            r = await c.request("127.0.0.1", "state", timeout=0.2)
            self.assertTrue(r["ok"])
            self.assertEqual(r["scene"], "forest")
            self.panel.drop_next = 1  # first datagram lost: the resend gets through
            r = await c.request("127.0.0.1", "play", timeout=0.2, scene="fire", for_s=10)
            self.assertTrue(r["ok"])
            self.assertEqual(self.panel.scene, "fire")
            self.panel.silent = True
            with self.assertRaises(LumitronError):
                await c.request("127.0.0.1", "state", timeout=0.05, tries=2)

    async def test_malformed_reply_ids_are_ignored(self) -> None:
        async with self.client() as c:
            for junk in (b'{"id": []}', b'{"id": {}}', b'[1,2]', b"\xff\xfe", b'{"id": "7"}'):
                c._on_datagram(junk, ("127.0.0.1", 1))  # must not raise

    async def test_close_mid_request(self) -> None:
        self.panel.silent = True
        c = self.client()
        await c.open()
        task = asyncio.create_task(c.request("127.0.0.1", "state", timeout=0.2, tries=3))
        await asyncio.sleep(0.05)
        c.close()
        with self.assertRaises(LumitronError):
            await task

    async def test_discover_and_push(self) -> None:
        async with self.client() as c:
            found = await c.discover(["127.0.0.1"], sweep=False, wait_s=0.2)
            self.assertIn("127.0.0.1", found)
            self.assertEqual(found["127.0.0.1"].boot_id, 1234)
            r = await c.push_config("127.0.0.1", b'{"selection":{}}')
            self.assertTrue(r["ok"])
            self.assertEqual(self.panel.pushes, [b'{"selection":{}}'])

    # ---------------------------------------------------------------- controller helpers
    def controller(self, inputs: dict, pc: dict | None = None, panel_cfg: dict | None = None) -> LumitronController:
        cfg = dict(panel_cfg or {})
        cfg["pc"] = {"host": "127.0.0.1", "lease_s": 30, **(pc or {})}
        (self.dir / "lumitron.json").write_text(json.dumps(cfg))
        return LumitronController(
            lambda: Inputs(**inputs),
            config_path=self.dir / "lumitron.json",
            state_path=self.dir / "state.json",
            udp_port=self.panel.udp_port,
            tcp_port=self.panel.tcp_port,
        )

    async def found(self, ctl: LumitronController) -> None:
        """Open the client and discover the fake panel, without the background loop."""
        await ctl.client.open()
        ctl.started = True
        await ctl._step(time.monotonic())  # probe
        for _ in range(50):
            if ctl.host:
                return
            await asyncio.sleep(0.01)
        self.fail("controller did not discover the fake panel")

    async def settle(self, ctl: LumitronController, t: float) -> float:
        """First contact: state + resume, then a fresh state poll. Returns the next time."""
        await ctl._step(t)
        self.assertFalse(ctl._need_resume)
        return t + 0.01

    # ---------------------------------------------------------------- controller behaviour
    async def test_controller_presence_screen_sleep(self) -> None:
        inputs = {"presence": "present", "screen_state": "off"}
        ctl = self.controller(inputs, pc={"lock_idle": {"action": "dim", "level": 0.2}},
                              panel_cfg={"selection": {"scene": "forest"}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            self.assertEqual(self.panel.events(), ["resume"])  # nothing else in the resume step
            await ctl._step(t)
            # then: state, config push, presence; no leases while present
            self.assertEqual(self.panel.events(), ["resume", "presence"])
            self.assertEqual(len(self.panel.pushes), 1)
            self.assertEqual(self.panel.cmds("dim"), [])
            self.assertEqual(self.panel.cmds("play"), [])

            inputs["presence"] = "away_idle"
            await ctl._step(t + 0.3)
            dims = self.panel.cmds("dim")
            self.assertEqual(len(dims), 1)
            self.assertEqual((dims[-1]["level"], dims[-1]["for_s"]), (0.2, 30))
            await ctl._step(t + 1.0)
            self.assertEqual(len(self.panel.cmds("dim")), 1)  # no resend before renewal
            await ctl._step(t + 10.5)
            self.assertEqual(len(self.panel.cmds("dim")), 2)  # renewed

            inputs["presence"] = "present"
            await ctl._step(t + 11.0)
            rel = self.panel.cmds("dim")[-1]
            self.assertLess(rel["for_s"], 1.0)  # handed back with a near-instant lease

            inputs["screen_state"] = "streaming"
            await ctl._step(t + 11.3)
            play = self.panel.cmds("play")[-1]
            self.assertEqual((play["scene"], play["for_s"]), ("screen", 30))
            inputs["screen_state"] = "off"
            await ctl._step(t + 11.6)
            self.assertEqual(len(self.panel.cmds("release")), 1)  # screen lease released early
            self.assertEqual(self.panel.cmds("next"), [])  # `next` is gone from the contract
            self.assertEqual(self.panel.scene, "forest")  # the panel is back on its selection

            # a still holds the screen scene
            ctl.note_screen_still()
            await ctl._step(t + 11.9)
            self.assertEqual(self.panel.cmds("play")[-1]["scene"], "screen")

            # same config is not re-pushed; a panel-side change is, and the scene is re-asserted
            await ctl._step(t + 16.5)
            self.assertEqual(len(self.panel.pushes), 1)
            self.panel.config_hash = "deadbeef"
            n_play = len(self.panel.cmds("play"))
            await ctl._step(t + 22.0)
            self.assertEqual(len(self.panel.pushes), 2)
            self.assertEqual(len(self.panel.cmds("play")), n_play)  # held while the panel reloads
            await ctl._step(t + 24.5)
            self.assertEqual(len(self.panel.cmds("play")), n_play + 1)

            ok = await ctl.on_sleep("sleep")
            self.assertTrue(ok)
            self.assertEqual(self.panel.rail, "usb")
            self.assertEqual(ctl.still_until, 0.0)  # no stale still hold across S3
            n = len(self.panel.received)
            await ctl._step(t + 25.0)
            self.assertEqual(len(self.panel.received), n)  # quiet while suspended

            inputs["screen_state"] = "streaming"
            ctl.on_resume()
            await ctl._step(t + 30.0)  # state + resume (and nothing else)
            self.assertEqual(self.panel.rail, "main")
            self.assertEqual(self.panel.received[-1]["name"], "resume")
            await ctl._step(t + 30.01)
            self.assertEqual(self.panel.cmds("play")[-1]["scene"], "screen")  # leases re-sent
        finally:
            await ctl.stop()

    async def test_sleep_cancels_inflight_resume_retry(self) -> None:
        """Blocker 1: a resume retry in flight must never reach the panel after `sleep`."""
        ctl = self.controller({"presence": "away_idle"})
        self.panel.drop_cmds = {"event:resume"}  # the loop keeps retrying resume
        try:
            await ctl.start()
            for _ in range(100):
                if any(r.get("name") == "resume" for r in self.panel.received):
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(any(r.get("name") == "resume" for r in self.panel.received))
            self.assertTrue(await ctl.on_sleep("sleep"))
            i = max(i for i, r in enumerate(self.panel.received) if r.get("name") == "sleep")
            await asyncio.sleep(1.5)  # longer than a full resume retry cycle
            self.assertEqual(self.panel.received[i + 1:], [])
            self.assertEqual(self.panel.rail, "usb")
        finally:
            await ctl.stop()

    async def test_resume_after_outage_applies_leases_when_back(self) -> None:
        """Blocker 2: commands lost while WiFi is down are not recorded as held leases."""
        inputs = {"presence": "locked"}
        ctl = self.controller(inputs, pc={"lock_idle": {"action": "dim", "level": 0.05}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            self.assertEqual(self.panel.cmds("dim")[-1]["level"], 0.05)
            await ctl.on_sleep("sleep")
            ctl.on_resume()
            self.panel.silent = True  # WiFi still coming up
            await ctl._step(t + 40.0)  # state poll fails
            await ctl._step(t + 40.3)  # nothing else is attempted without a resume
            # nothing counts as held: every remembered lease is due to be re-sent
            self.assertTrue(all(ts == float("-inf") for _, ts in ctl.keeper.sent.values()))
            self.panel.silent = False
            n_dim = len(self.panel.cmds("dim"))
            await ctl._step(t + 45.1)  # state + resume
            self.assertEqual(self.panel.rail, "main")
            await ctl._step(t + 45.2)  # fresh state, then the lease at once
            self.assertEqual(len(self.panel.cmds("dim")), n_dim + 1)
        finally:
            await ctl.stop()

    async def test_lost_lease_is_retried_quickly(self) -> None:
        inputs = {"presence": "present"}
        ctl = self.controller(inputs, pc={"lock_idle": {"action": "dim", "level": 0.2}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            inputs["presence"] = "away_idle"
            self.panel.drop_cmds = {"dim"}
            await ctl._step(t + 0.3)
            self.assertNotIn("dim", ctl.keeper.sent)
            self.panel.drop_cmds = set()
            await ctl._step(t + 0.4)  # held for RETRY_S
            self.assertEqual(self.panel.cmds("dim"), [])
            await ctl._step(t + 1.4)
            self.assertEqual(self.panel.cmds("dim")[-1]["level"], 0.2)
        finally:
            await ctl.stop()

    async def test_reboot_sends_resume_then_leases(self) -> None:
        """Blocker 3: a rebooted panel (default USB rail) gets `resume` before leases."""
        inputs = {"presence": "present", "screen_state": "streaming"}
        ctl = self.controller(inputs)
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            self.assertEqual(self.panel.scene, "screen")
            self.panel.boot_id, self.panel.rail, self.panel.scene = 999, "usb", "forest"
            await ctl._step(t + 5.5)  # state sees the new boot -> resume, nothing else
            self.assertEqual(self.panel.received[-1].get("name"), "resume")
            self.assertEqual(self.panel.rail, "main")
            await ctl._step(t + 5.6)
            self.assertEqual(self.panel.scene, "screen")
        finally:
            await ctl.stop()

    async def test_diag_read_once_per_boot_and_logged(self) -> None:
        """The panel's `diag` is read once after discovery and again after a reboot, never on every poll."""
        self.panel.diag = {"boot": {"cause": "power", "why": None, "prev_up_s": 600, "prev_temp_c": 55,
                                    "prev_max_c": 57}, "temp_c": 42, "max_c": 42, "up_s": 20}
        ctl = self.controller({"presence": "present", "screen_state": "off"})
        try:
            await self.found(ctl)
            with self.assertLogs("lumitron_host.lumitron", "INFO") as logs:
                t = await self.settle(ctl, time.monotonic())
                await ctl._step(t)
                await ctl._step(t + 5.5)
            self.assertEqual(len(self.panel.cmds("diag")), 1)
            self.assertTrue(any("likely a brownout" in m and "chip 55 C (hottest 57 C)" in m for m in logs.output))
            self.assertEqual(ctl.get_state()["diag"]["temp_c"], 42)
            self.panel.boot_id = 4321
            self.panel.diag = dict(self.panel.diag, boot={"cause": "hard", "why": "crash OSError"})
            await ctl._step(t + 11.0)  # new boot: resume
            await ctl._step(t + 11.1)  # then diag again
            self.assertEqual(len(self.panel.cmds("diag")), 2)
            self.assertEqual(ctl.diag["boot"]["why"], "crash OSError")
            ctl._lost("test")  # no stale diag beside "online": false, and read again once found
            self.assertIsNone(ctl.get_state()["diag"])
        finally:
            await ctl.stop()

    async def test_diag_error_retried_later(self) -> None:
        """A `diag` error other than "unknown cmd" is retried after DIAG_RETRY_S, not given up for the boot."""
        self.panel.diag_error = "busy"
        ctl = self.controller({"presence": "present", "screen_state": "off"})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            await ctl._step(t + 5.5)
            self.assertEqual(len(self.panel.cmds("diag")), 1)
            self.assertIsNone(ctl.diag)
            self.panel.diag_error = None
            self.panel.diag = {"boot": {"cause": "wdt"}, "temp_c": 40, "max_c": 41, "up_s": 90}
            await ctl._step(t + DIAG_RETRY_S + 1)
            self.assertEqual(len(self.panel.cmds("diag")), 2)
            self.assertEqual(ctl.diag["max_c"], 41)
        finally:
            await ctl.stop()

    async def test_restart_scene_from_panel_and_pc_fallback(self) -> None:
        """A restart is tallied by the scene the panel recorded; without that record, by what the PC last saw."""
        ctl = self.controller({"presence": "present", "screen_state": "off"})
        try:
            self.panel.diag = {"boot": {"cause": "power"}, "temp_c": 40, "max_c": 40, "up_s": 9}
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            self.assertEqual(ctl.get_state()["restarts"]["by_scene"], {})  # a normal power-on: not tallied
            self.panel.boot_id = 2001
            self.panel.diag = {"boot": {"cause": "hard", "why": "crash MemoryError",
                                        "prev_scene": {"name": "desert", "stage": "load", "from": "forest"}},
                               "temp_c": 45, "max_c": 45, "up_s": 3}
            with self.assertLogs("lumitron_host.lumitron", "INFO") as logs:
                await ctl._step(t + 5.5)
                await ctl._step(t + 5.6)
            self.assertTrue(any("while loading desert (after forest)" in m for m in logs.output))
            self.assertTrue(any("unexpected restarts by scene (last 1): desert 1" in m for m in logs.output))
            self.panel.scene = "matrix"
            await ctl._step(t + 11.0)
            self.panel.boot_id = 2002  # crashed with no record of its own (e.g. older boot): the PC's view
            self.panel.diag = {"boot": {"cause": "wdt"}, "temp_c": 45, "max_c": 45, "up_s": 3}
            await ctl._step(t + 16.5)
            await ctl._step(t + 16.6)
            self.assertEqual(ctl.diag["boot"]["prev_scene"]["source"], "pc")
            self.assertEqual(ctl.get_state()["restarts"]["by_scene"], {"desert": 1, "matrix": 1})
            again = self.controller({"presence": "present", "screen_state": "off"})  # app restart: same boot
            try:
                await self.found(again)
                await self.settle(again, time.monotonic())
                await again._step(time.monotonic() + 0.1)
                self.assertEqual(again.get_state()["restarts"]["by_scene"], {"desert": 1, "matrix": 1})
            finally:
                await again.stop()
        finally:
            await ctl.stop()

    async def test_live_temperature_refresh(self) -> None:
        """After the boot's `diag`, the temperature is re-read every TEMP_REFRESH_S for the Manager; once per boot
        stays the only INFO log."""
        from lumitron_host.lumitron import TEMP_REFRESH_S

        ctl = self.controller({"presence": "present", "screen_state": "off"})
        try:
            self.panel.diag = {"boot": {"cause": "power"}, "temp_c": 52, "max_c": 55, "up_s": 9}
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            self.assertEqual(len(self.panel.cmds("diag")), 1)
            tv = ctl.get_state()["temp"]
            self.assertEqual((tv["c"], tv["max_c"], tv["band"]), (52, 55, "normal"))
            self.assertIsInstance(tv["at"], float)
            self.panel.diag = {"boot": {"cause": "power"}, "temp_c": 78, "max_c": 86, "up_s": 70,
                               "heap": 1400000, "exec_largest": 20480}
            await ctl._step(t + TEMP_REFRESH_S / 2)
            self.assertEqual(ctl.get_state()["temp"]["c"], 52)  # not yet
            with self.assertNoLogs("lumitron_host.lumitron", "INFO"):
                await ctl._step(t + TEMP_REFRESH_S + 0.5)
            self.assertEqual(len(self.panel.cmds("diag")), 2)
            tv = ctl.get_state()["temp"]
            self.assertEqual((tv["c"], tv["band"], tv["max_c"], tv["max_band"]), (78, "warm", 86, "hot"))
            self.assertEqual(ctl.diag["boot"], {"cause": "power"})  # the boot record is kept
            self.assertEqual([s[1:] for s in ctl.health_log], [(52, None, None), (78, 1400000, 20480)])
            hv = ctl.get_health()
            self.assertEqual(hv["history"][-1][1:], [78, 1400000 // 1024, 20])
            self.assertEqual(hv["restarts"], {"1h": 0, "8h": 0, "24h": 0})
        finally:
            await ctl.stop()

    async def test_diag_older_firmware_asked_once(self) -> None:
        """Firmware without `diag` answers "unknown cmd": asked once per boot, nothing logged at INFO."""
        ctl = self.controller({"presence": "present", "screen_state": "off"})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            for i in range(4):
                await ctl._step(t + 5.5 * i)
            self.assertEqual(len(self.panel.cmds("diag")), 1)
            self.assertIsNone(ctl.diag)
            self.assertIsNone(ctl.get_state()["diag"])
        finally:
            await ctl.stop()

    async def test_unknown_scene_and_pc_only_file(self) -> None:
        inputs = {"presence": "present", "screen_state": "streaming"}
        ctl = self.controller(inputs, pc={"screen_scene": "nightlight"})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            self.assertEqual(self.panel.cmds("play"), [])  # panel has no such scene: skipped
            self.assertEqual(self.panel.pushes, [])  # pc-only lumitron.json: nothing to push
            self.assertNotIn("scene", ctl.keeper.sent)
        finally:
            await ctl.stop()

    async def test_refused_state_does_not_spin(self) -> None:
        """A bad token: only the 5 s state poll is sent, no 4 Hz command storm."""
        self.panel.token = "secret"
        ctl = self.controller({"presence": "away_idle"})
        try:
            await self.found(ctl)
            t = time.monotonic()
            for i in range(20):  # 5 s of ticks
                await ctl._step(t + i * 0.25)
            self.assertEqual({r["cmd"] for r in self.panel.received}, {"state"})
            self.assertLessEqual(len(self.panel.received), 2)
            self.assertIn("bad token", ctl.last_error)
        finally:
            await ctl.stop()

    async def test_bad_token_clears_once_the_panel_answers(self) -> None:
        """Re-paired (or a different panel): the old "bad token" must not stay in /lumitron/state."""
        self.panel.token = "secret"
        ctl = self.controller({"presence": "away_idle"})
        try:
            await self.found(ctl)
            t = time.monotonic()
            await ctl._step(t)
            self.assertIn("bad token", ctl.get_state()["error"])
            self.panel.token = None  # the panel now accepts this PC
            for i in range(1, 30):
                await ctl._step(t + i * 0.25)
            self.assertEqual(ctl.get_state()["error"], "")
            self.assertTrue(ctl.get_state()["reported"]["online"])
        finally:
            await ctl.stop()

    async def test_pairing_state_none_ok_refused(self) -> None:
        """/lumitron/state.pairing drives the Manager's "Pair over USB": none (new PC), ok, refused (bad token)."""
        ctl = self.controller({"presence": "present"})
        try:
            self.assertEqual(ctl.get_state()["pairing"], "none")
            ctl.last_error = "bad token"  # the panel refuses a PC without a pairing too: still "none"
            self.assertEqual(ctl.get_state()["pairing"], "none")
        finally:
            await ctl.stop()
        self.panel.token = "secret"
        ctl = self.controller({"presence": "away_idle"}, pc={"device_id": "abc123", "token": "old"})
        try:
            self.assertEqual(ctl.get_state()["pairing"], "ok")
            ctl.last_error = "bad token"  # what the panel answers once it was set up again
            self.assertEqual(ctl.get_state()["pairing"], "refused")
            ctl.last_error = "timeout"
            self.assertEqual(ctl.get_state()["pairing"], "ok")
        finally:
            await ctl.stop()

    async def test_reload_error_keeps_settings(self) -> None:
        ctl = self.controller({"presence": "present"}, pc={"token": "secret"})
        try:
            self.assertEqual(ctl.client.token, "secret")
            (self.dir / "lumitron.json").write_text('{"pc": {"token": "sec')  # mid-save
            ctl._reload_file(time.monotonic() + 5)
            self.assertEqual(ctl.client.token, "secret")
            self.assertEqual(ctl.pc.token, "secret")
            self.assertIn("invalid", ctl.file.error)
            (self.dir / "lumitron.json").write_text(json.dumps({"pc": {"host": "127.0.0.1", "token": "new"}}))
            ctl._reload_file(time.monotonic() + 10)
            self.assertEqual(ctl.client.token, "new")
        finally:
            await ctl.stop()

    async def test_device_id_and_fixed_host_filter(self) -> None:
        ctl = self.controller({"presence": "present"}, pc={"device_id": "other"})
        try:
            await ctl.client.open()
            ctl.started = True
            await ctl._step(time.monotonic())
            await asyncio.sleep(0.2)
            self.assertIsNone(ctl.host)  # the fake is "desktop"
            from lumitron_host.lumitron import Pong

            ctl.file.pc.device_id = None
            ctl._on_pong("10.9.9.9", Pong(21, 31, 1, "desktop", 1))  # not the fixed host
            self.assertIsNone(ctl.host)
            ctl._on_pong("127.0.0.1", Pong(21, 31, 1, "desktop", 3))  # unknown protocol
            self.assertIsNone(ctl.host)
            ctl._on_pong("127.0.0.1", Pong(21, 31, 1, "desktop", 2))  # not yet supported (skew rule)
            self.assertIsNone(ctl.host)
            ctl._on_pong("127.0.0.1", Pong(21, 31, 1, "desktop", 1))
            self.assertEqual(ctl.host, "127.0.0.1")
        finally:
            await ctl.stop()

    async def test_controller_loses_and_finds_panel(self) -> None:
        ctl = self.controller({"presence": "present"})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            self.panel.silent = True
            for i in range(1, 4):
                await ctl._step(t + 5.5 * i)
            self.assertIsNone(ctl.host)
            self.assertTrue(ctl._need_resume)
            self.panel.silent = False
            await ctl._step(t + 30)
            for _ in range(50):
                if ctl.host:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(ctl.host, "127.0.0.1")
        finally:
            await ctl.stop()

    async def test_sleep_without_panel_is_bounded(self) -> None:
        ctl = self.controller({"presence": "present"})
        try:
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            self.panel.silent = True
            t0 = time.monotonic()
            ok = await ctl.on_sleep("sleep")
            self.assertFalse(ok)
            self.assertLess(time.monotonic() - t0, 1.3)
        finally:
            await ctl.stop()

    async def test_resume_cancels_pending_shutdown_event(self) -> None:
        ctl = self.controller({"presence": "present"})
        try:
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            self.panel.drop_cmds = {"event:shutdown"}
            sleeper = asyncio.create_task(ctl.on_sleep("shutdown"))
            await asyncio.sleep(0.1)
            ctl.on_resume()  # shutdown cancelled
            self.assertFalse(await sleeper)
            n = len(self.panel.received)
            await asyncio.sleep(1.2)
            self.assertEqual(len(self.panel.received), n)  # no late shutdown resend
        finally:
            await ctl.stop()

    # ---------------------------------------------------------------- Phase 1: selection, release, lock / idle
    async def test_select_persists_plays_and_pushes(self) -> None:
        self.panel.new_fw = True  # TCP scene catalogue
        ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)  # first push + catalogue
            await ctl._step(t + 0.1)
            self.assertEqual(len(self.panel.pushes), 1)
            self.assertEqual(json.loads(self.panel.pushes[0]), {"selection": {"scene": "forest"}})

            with self.assertRaises(ValueError):
                await ctl.select_scene("nope")  # not in the catalogue
            with self.assertRaises(ValueError):
                await ctl.select_scene("")
            self.assertEqual(ctl.file.selection, "forest")

            st = await ctl.select_scene("fire")
            self.assertEqual(st["selection"], "fire")
            self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["selection"], {"scene": "fire"})
            self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["pc"]["host"], "127.0.0.1")
            await ctl.select_scene("desert")  # a burst of clicks: one push, the last one
            now = time.monotonic()
            await ctl._step(now + 0.3)
            self.assertEqual(len(self.panel.pushes), 1)  # debounced
            play = self.panel.cmds("play")[-1]
            self.assertEqual((play["scene"], "for_s" in play), ("desert", False))  # selection, not a lease
            self.assertEqual(self.panel.selection, "desert")
            await ctl._step(now + 1.5)
            self.assertEqual(len(self.panel.pushes), 2)
            self.assertEqual(json.loads(self.panel.pushes[-1]), {"selection": {"scene": "desert"}})
            n = len(self.panel.pushes)
            await ctl._step(now + 3.0)
            self.assertEqual(len(self.panel.pushes), n)  # pushed once (config_hash matches)
            self.assertEqual(ctl.get_state()["selection"], "desert")
        finally:
            await ctl.stop()

    async def test_select_ends_a_held_still(self) -> None:
        self.panel.new_fw = True
        ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)
            await ctl._step(t + 0.1)
            ctl.note_screen_still()
            await ctl._step(t + 2.5)
            self.assertEqual(self.panel.cmds("play")[-1]["scene"], "screen")
            await ctl.select_scene("fire")
            self.assertEqual(ctl.still_until, 0.0)
            for dt in (3.0, 4.5, 6.0, 8.0):
                await ctl._step(t + dt)
            self.assertGreaterEqual(len(self.panel.cmds("release")), 1)  # the still's lease is ended
            self.assertEqual(self.panel.selection, "fire")
            self.assertNotEqual(self.panel.scene, "screen")
        finally:
            await ctl.stop()

    async def test_select_does_not_override_a_screen_lease(self) -> None:
        inputs = {"presence": "present", "screen_state": "streaming"}
        ctl = self.controller(inputs, panel_cfg={"selection": {"scene": "forest"}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            await ctl._step(t)  # config push (holds the scene lease for a moment)
            await ctl._step(t + 2.5)
            self.assertEqual(self.panel.scene, "screen")
            await ctl.select_scene("fire")
            await ctl._step(t + 2.6)
            self.assertEqual(self.panel.scene, "screen")  # the mirror keeps the panel ...
            self.assertEqual([p for p in self.panel.cmds("play") if "for_s" not in p], [])  # no RAM selection
            self.assertEqual(json.loads(self.panel.pushes[-1])["selection"], {"scene": "fire"})  # ... but it persists
            self.assertEqual(self.panel.selection, "fire")  # and applies when the lease ends
        finally:
            await ctl.stop()

    async def test_lock_idle_actions(self) -> None:
        inputs = {"presence": "present"}
        ctl = self.controller(inputs)  # default: nothing
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            inputs["presence"] = "locked"
            await ctl._step(t)
            await ctl._step(t + 0.3)
            self.assertEqual((self.panel.cmds("dim"), self.panel.cmds("play")), ([], []))

            ctl.pc.lock_idle = {"action": "dim", "level": 0.15}
            await ctl._step(t + 0.6)
            dim = self.panel.cmds("dim")[-1]
            self.assertEqual((dim["level"], dim["for_s"]), (0.15, 30))
            self.assertEqual(self.panel.cmds("play"), [])

            ctl.pc.lock_idle = {"action": "blank", "level": 0.15}
            self.panel.scenes.append("blank")
            ctl.panel["scenes"] = self.panel.scenes
            await ctl._step(t + 0.9)
            play = self.panel.cmds("play")[-1]
            self.assertEqual((play["scene"], play["for_s"]), ("blank", 30))
            self.assertEqual(self.panel.cmds("dim")[-1]["for_s"] < 1.0, True)  # the dim lease is handed back

            inputs["presence"] = "present"  # unlocked: the blank lease ends with `release`
            await ctl._step(t + 1.2)
            self.assertEqual(len(self.panel.cmds("release")), 1)
            self.assertEqual(self.panel.scene, self.panel.selection)
        finally:
            await ctl.stop()

    async def test_blank_refused_falls_back_to_dim_zero(self) -> None:
        self.panel.scenes.append("blank")
        self.panel.refuse_blank = True
        inputs = {"presence": "locked"}
        ctl = self.controller(inputs, pc={"lock_idle": {"action": "blank", "level": 0.4}})
        try:
            await self.found(ctl)
            t = await self.settle(ctl, time.monotonic())
            with self.assertLogs("lumitron_host.lumitron", level="WARNING") as logs:
                await ctl._step(t)  # play blank -> refused
                await ctl._step(t + 0.3)  # falls back to dim 0
                await ctl._step(t + 15.0)  # lease renewal: no second attempt, no second log
            self.assertEqual(len([r for r in self.panel.cmds("play") if r["scene"] == "blank"]), 1)
            self.assertEqual(len([m for m in logs.output if "blank scene" in m]), 1)
            dim = self.panel.cmds("dim")[-1]
            self.assertEqual(dim["level"], 0.0)
            self.assertNotIn("scene", ctl.keeper.sent)
            ctl._lost("test")  # a replaced panel may know blank
            self.assertFalse(ctl._blank_unsupported)
        finally:
            await ctl.stop()


if __name__ == "__main__":
    unittest.main()


class MigrationTests(unittest.TestCase):
    def test_copies_old_files_and_keeps_bak(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            cfg, state = d / "cfg" / "lumitron.json", d / "cache" / "lumitron_state.json"
            (d / "cfg").mkdir()
            (d / "cache").mkdir()
            (d / "cfg" / "buddy.json").write_text('{"selection": {"scene": "fire"}}')
            (d / "cache" / "buddy_state.json").write_text('{"last_host": "1.2.3.4"}')
            migrate_legacy_files(cfg, state)
            self.assertEqual(json.loads(cfg.read_text())["selection"]["scene"], "fire")
            self.assertEqual(json.loads(state.read_text())["last_host"], "1.2.3.4")
            self.assertFalse((d / "cfg" / "buddy.json").exists())
            self.assertTrue((d / "cfg" / "buddy.json.bak").exists())
            self.assertTrue((d / "cache" / "buddy_state.json.bak").exists())
            migrate_legacy_files(cfg, state)  # idempotent

    def test_existing_new_file_wins_and_old_is_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "buddy.json").write_text('{"old": 1}')
            (d / "lumitron.json").write_text('{"new": 1}')
            migrate_legacy_files(d / "lumitron.json", d / "lumitron_state.json")
            self.assertEqual(json.loads((d / "lumitron.json").read_text()), {"new": 1})
            self.assertTrue((d / "buddy.json").exists())
            self.assertFalse((d / "buddy.json.bak").exists())

    def test_nothing_to_migrate(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            migrate_legacy_files(d / "lumitron.json", d / "lumitron_state.json")
            self.assertEqual(list(d.iterdir()), [])
