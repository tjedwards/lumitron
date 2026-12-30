"""Lumitron Manager daemon side: manual dim, scene catalogue, TCP lock / suspend, config API,
scene selection and the /lumitron/* HTTP routes (fake panel on 127.0.0.1, no hardware)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from test_lumitron import FakePanel  # the fake coordinator (only the class: not its tests)

from lumitron_host.lumitron import LumitronController, LumitronSuspended, Inputs
from lumitron_host.daemon import LUMITRON_UI_QML, LGC6Daemon


class PanelCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.panel = FakePanel()
        await self.panel.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.ctls: list[LumitronController] = []

    async def asyncTearDown(self) -> None:
        for c in self.ctls:
            await c.stop()
        await self.panel.close()
        self.tmp.cleanup()

    def controller(self, inputs: dict, pc: dict | None = None, panel_cfg: dict | None = None,
                   new_fw: bool = True, write: bool = True) -> LumitronController:
        self.panel.new_fw = new_fw
        if write:
            cfg = dict(panel_cfg or {})
            cfg["pc"] = {"host": "127.0.0.1", "lease_s": 30, **(pc or {})}
            (self.dir / "lumitron.json").write_text(json.dumps(cfg))
        ctl = LumitronController(
            lambda: Inputs(**inputs),
            config_path=self.dir / "lumitron.json",
            state_path=self.dir / "state.json",
            udp_port=self.panel.udp_port,
            tcp_port=self.panel.tcp_port,
        )
        self.ctls.append(ctl)
        return ctl

    async def ready(self, ctl: LumitronController) -> float:
        """Discover, state + resume, then one full step (push, catalogue, leases). Returns the next time."""
        await ctl.client.open()
        ctl.started = True
        await ctl._step(time.monotonic())
        for _ in range(50):
            if ctl.host:
                break
            await asyncio.sleep(0.01)
        self.assertIsNotNone(ctl.host)
        t = time.monotonic()
        await ctl._step(t)
        self.assertFalse(ctl._need_resume)
        await ctl._step(t + 0.01)
        return t + 0.02

    def dims(self) -> list[dict]:
        return self.panel.cmds("dim")


class ManualDim(PanelCase):
    async def test_manual_dim_replaces_lock_idle_and_persists(self) -> None:
        ctl = self.controller({"presence": "locked"}, pc={"lock_idle": {"action": "dim", "level": 0.2}})
        t = await self.ready(ctl)
        self.assertEqual(self.dims()[-1]["level"], 0.2)
        ctl.set_manual_dim(0.6, 900)
        await ctl._step(t + 0.3)
        self.assertEqual(self.dims()[-1]["level"], 0.6)
        self.assertEqual(ctl.get_state()["manual"]["dim"]["level"], 0.6)
        self.assertEqual(self.dims()[-1].get("mode"), None)  # one replace lease, no cap lease any more
        # survives a daemon restart (state cache), and ends with the wall clock
        again = self.controller({"presence": "locked"}, write=False)
        self.assertEqual(again.active_manual()["dim"]["level"], 0.6)
        ctl.manual["dim"]["until"] = time.time() - 1
        self.assertEqual(ctl.active_manual(), {})
        ctl.set_manual_dim(0.5)
        ctl.clear_manual_dim()
        self.assertEqual(ctl.manual, {})
        with self.assertRaises(ValueError):
            ctl.set_manual_dim(0.5, float("inf"))
        # old cache entries (pin / preview) are dropped on load
        ctl.cache["manual"] = {"pin": {"scene": "fire", "until": None}, "dim": {"level": 0.3, "until": None}}
        self.assertEqual(list(ctl._load_manual()), ["dim"])


class TcpAndConfig(PanelCase):
    async def test_tcp_refused_and_cancelled_while_suspended(self) -> None:
        ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        await self.ready(ctl)
        ctl.begin_sleep()
        n = len(self.panel.tcp_log)
        with self.assertRaises(LumitronSuspended):
            await ctl._tcp_call(lambda: ctl.client.scenes("127.0.0.1"))
        cfg = ctl.config_get()
        with self.assertRaises(LumitronSuspended):
            await ctl.config_put(cfg["config"], cfg["sha"])
        self.assertEqual(len(self.panel.tcp_log), n)
        ctl.on_resume()

        # a check_config in flight is cancelled by begin_sleep(); nothing is written
        self.panel.tcp_delay = 1.0
        new = dict(cfg["config"], selection={"scene": "fire"})
        task = asyncio.create_task(ctl.config_put(new, cfg["sha"]))
        for _ in range(100):
            if self.panel.tcp_log[n:]:
                break
            await asyncio.sleep(0.01)
        self.assertEqual(self.panel.tcp_log[-1]["cmd"], "check_config")
        ctl.begin_sleep()
        with self.assertRaises(LumitronSuspended):
            await task
        self.assertEqual(ctl.store.sha(), cfg["sha"])
        m = len(self.panel.tcp_log)
        await ctl._step(time.monotonic() + 100)  # quiet while suspended
        await asyncio.sleep(1.2)
        self.assertEqual(len(self.panel.tcp_log), m)
        self.assertFalse(ctl._tcp_lock.locked())

        # a resume racing the cancelled exchange's unwind still reports LumitronSuspended
        ctl.on_resume()
        task = asyncio.create_task(ctl.config_put(new, cfg["sha"]))
        for _ in range(100):
            if ctl._tcp_tasks:
                break
            await asyncio.sleep(0.01)
        ctl.begin_sleep()
        ctl.on_resume()
        with self.assertRaises(LumitronSuspended):
            await task
        self.assertEqual(ctl._sleep_cancelled, set())

    async def test_catalogue_follows_scenes_hash_without_the_legacy_list(self) -> None:
        # newer firmware drops `scenes` from a state reply that would not fit a datagram: the names come from the
        # TCP catalogue, fetched again whenever scenes_hash changes (no reboot, same config)
        self.panel.legacy_scenes, self.panel.scenes_hash = False, "0000aaaa"
        ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        t = await self.ready(ctl)
        self.assertNotIn("scenes", ctl.panel)
        self.assertEqual(ctl.scene_names(), self.panel.scenes)
        self.assertEqual(ctl.catalog_view()["source"], "panel")
        titles = [s["title"] for s in ctl.catalog_view()["scenes"]]
        self.assertEqual(titles, sorted(titles, key=str.casefold))  # the app lists scenes A-Z by title
        self.panel.scenes = self.panel.scenes + ["lava"]
        self.panel.scenes_hash = "0000bbbb"
        for i in range(1, 40):
            await ctl._step(t + i)
            if "lava" in (ctl.scene_names() or []):
                break
        self.assertIn("lava", ctl.scene_names())
        fetches = sum(1 for h in self.panel.tcp_log if h.get("cmd") == "scenes")
        await ctl._step(t + 41)
        self.assertEqual(sum(1 for h in self.panel.tcp_log if h.get("cmd") == "scenes"), fetches)  # unchanged: no refetch

    async def test_caps_reset_when_the_panel_is_lost(self) -> None:
        ctl = self.controller({"presence": "away_idle"})
        await self.ready(ctl)
        self.assertEqual(ctl.caps, {"scenes": True, "check_config": True, "get_config": None})
        ctl._lost("test")
        self.assertEqual(ctl.caps, {"scenes": None, "check_config": None, "get_config": None})
        self.assertIsNone(ctl.catalog)

    async def test_token_is_masked_and_kept(self) -> None:
        ctl = self.controller({"presence": "present"}, pc={"token": "s3cret"}, panel_cfg={"selection": {"scene": "forest"}})
        ctl.host = None  # no panel check needed
        g = ctl.config_get()
        self.assertEqual(g["config"]["pc"]["token"], "********")
        self.assertNotIn("s3cret", json.dumps(g))
        code, _ = await ctl.config_put(dict(g["config"], fade_ms=500), g["sha"])
        self.assertEqual(code, 200)
        self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["pc"]["token"], "s3cret")

    async def test_config_put_conflict_validation(self) -> None:
        ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        t = await self.ready(ctl)
        g = ctl.config_get()
        sha0 = g["sha"]
        self.assertEqual(g["error"], "")
        self.assertNotIn("history", g)
        new = dict(g["config"], selection={"scene": "fire"})
        new["pc"] = dict(new["pc"], lock_idle={"action": "dim", "level": 0.25})

        code, body = await ctl.config_put(new, "0000")
        self.assertEqual((code, body["sha"]), (409, sha0))
        bad = dict(new, pc=dict(new["pc"], lock_idle={"action": "explode"}))
        code, body = await ctl.config_put(bad, sha0)
        self.assertEqual((code, body["errors"][0]["where"]), (422, "pc.lock_idle.action"))
        code, body = await ctl.config_put(dict(new, selection={"scene": ""}), sha0)
        self.assertEqual((code, body["errors"][0]["where"]), (422, "selection.scene"))
        self.panel.check_error = "unknown scene 'zzz'"
        code, body = await ctl.config_put(new, sha0)
        self.assertEqual((code, body["errors"][0]["where"], body["panel_check"]), (422, "panel", "refused"))
        self.panel.check_error = None
        self.assertEqual(ctl.store.sha(), sha0)  # nothing written so far

        code, body = await ctl.config_put(new, sha0)
        self.assertEqual((code, body["panel_check"]), (200, "ok"))
        self.assertEqual(ctl.store.sha(), body["sha"])
        self.assertEqual(ctl._file_sig, ctl._signature())  # our own write is not a hand edit
        self.assertEqual(ctl.file.file_sha, body["sha"])
        self.assertEqual(ctl.pc.lock_idle, {"action": "dim", "level": 0.25})
        self.assertTrue((self.dir / "lumitron.json").read_text().startswith("{\n  \""))
        await ctl._step(t + 0.1)
        self.assertEqual(json.loads(self.panel.pushes[-1])["selection"], {"scene": "fire"})
        self.assertNotIn("lock_idle", self.panel.pushes[-1].decode())  # pc.* is never pushed

        ctl.host = None  # panel not reachable: structural check only
        code, body = await ctl.config_put(dict(new, fade_ms=100), ctl.store.sha())
        self.assertEqual((code, body["panel_check"]), (200, "skipped"))

    async def test_old_panel_config_check_unsupported(self) -> None:
        ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}}, new_fw=False)
        await self.ready(ctl)
        g = ctl.config_get()
        code, body = await ctl.config_put(dict(g["config"], fade_ms=500), g["sha"])
        self.assertEqual((code, body["panel_check"]), (200, "unsupported"))


class HttpRoutes(PanelCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ctl = self.controller({"presence": "away_idle"}, panel_cfg={"selection": {"scene": "forest"}},
                                   pc={"lock_idle": {"action": "dim", "level": 0.2}})
        await self.ready(self.ctl)
        d = LGC6Daemon.__new__(LGC6Daemon)  # only the /lumitron/* routes: no D-Bus, no TV
        d.lumitron = self.ctl
        self.server = await asyncio.start_server(d._handle_http_client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def asyncTearDown(self) -> None:
        self.server.close()
        await self.server.wait_closed()
        await super().asyncTearDown()

    async def http(self, method: str, path: str, body: object = None, raw: bytes | None = None,
                   clen: int | None = None) -> tuple[int, dict]:
        data = raw if raw is not None else (b"" if body is None else json.dumps(body).encode())
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        n = len(data) if clen is None else clen
        hdr = "X-Lumitron: test\r\n" if method not in ("GET", "HEAD") else ""
        writer.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n{hdr}Content-Length: {n}\r\n\r\n".encode()
                     + (data if clen is None else b""))
        await writer.drain()
        resp = await reader.read()
        writer.close()
        head, _, payload = resp.partition(b"\r\n\r\n")
        return int(head.split()[1]), json.loads(payload or b"{}")

    async def test_routes(self) -> None:
        code, body = await self.http("GET", "/lumitron/scenes")
        self.assertEqual((code, body["source"]), (200, "panel"))
        titles = [s["title"] for s in body["scenes"]]
        self.assertIn("Fire", titles)
        self.assertEqual(titles, sorted(titles, key=str.casefold))   # A-Z by title, not the panel's order
        code, cfg = await self.http("GET", "/lumitron/config")
        self.assertEqual(code, 200)
        code, body = await self.http("PUT", "/lumitron/config", {"config": cfg["config"], "base_sha": "nope"})
        self.assertEqual(code, 409)
        code, body = await self.http("PUT", "/lumitron/config", raw=b"{oops")
        self.assertEqual(code, 400)
        code, body = await self.http("PUT", "/lumitron/config", {"base_sha": cfg["sha"]})
        self.assertEqual(code, 400)
        code, body = await self.http("PUT", "/lumitron/config", {"config": {"status_led_level": 7}, "base_sha": cfg["sha"]})
        self.assertEqual((code, body["errors"][0]["where"]), (422, "status_led_level"))
        code, body = await self.http("PUT", "/lumitron/config",
                                     {"config": dict(cfg["config"], fade_ms=300), "base_sha": cfg["sha"]})
        self.assertEqual((code, body["ok"]), (200, True))

        code, st = await self.http("POST", "/lumitron/select", {"scene": "desert"})
        self.assertEqual((code, st["selection"]), (200, "desert"))
        self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["selection"], {"scene": "desert"})
        self.assertEqual(json.loads((self.dir / "lumitron.json").read_text())["fade_ms"], 300)  # other keys ride along
        code, _ = await self.http("POST", "/lumitron/select", {"scene": "nope"})
        self.assertEqual(code, 400)
        code, _ = await self.http("POST", "/lumitron/select", {})
        self.assertEqual(code, 400)
        code, _ = await self.http("GET", "/lumitron/select")
        self.assertEqual(code, 405)

        code, st = await self.http("POST", "/lumitron/dim", {"level": 0.4})
        self.assertEqual((code, st["intent"]["dim"], st["manual"]["dim"]["level"]), (200, 0.4, 0.4))
        self.assertEqual((st["reported"]["led"], st["reported"]["time_valid"]), ("pc", True))
        code, _ = await self.http("POST", "/lumitron/dim", {"level": 2})
        self.assertEqual(code, 400)
        code, st = await self.http("DELETE", "/lumitron/dim")
        self.assertEqual((code, st["intent"]["dim"], st["manual"]), (200, 0.2, {}))

        # removed in the Lumitron refactor (Phase 1)
        for method, path in (("POST", "/lumitron/pin"), ("DELETE", "/lumitron/pin"), ("POST", "/lumitron/preview"),
                             ("POST", "/lumitron/next"), ("POST", "/lumitron/explain"), ("POST", "/lumitron/config/undo")):
            code, _ = await self.http(method, path, {})
            self.assertEqual((method, path, code), (method, path, 404))

        code, _ = await self.http("GET", "/lumitron/dim")
        self.assertEqual(code, 405)
        code, _ = await self.http("GET", "/lumitron/nope")
        self.assertEqual(code, 404)
        code, body = await self.http("PUT", "/lumitron/config", clen=70000)
        self.assertEqual(code, 413)
        code, body = await self.http("POST", "/lumitron/select", clen=40)  # promised 40 bytes, sent none
        self.assertEqual((code, body["error"]), (400, "truncated request body"))
        code, body = await self.http("POST", "/lumitron/dim", raw=b'{"level": 0.5, "for_s": Infinity}')
        self.assertEqual(code, 400)
        self.ctl.begin_sleep()  # panel reachable: the panel check would run -> 503
        code, cfg = await self.http("GET", "/lumitron/config")
        code, body = await self.http("PUT", "/lumitron/config", {"config": cfg["config"], "base_sha": cfg["sha"]})
        self.assertEqual(code, 503)
        self.ctl.on_resume()
        if not LUMITRON_UI_QML.exists():  # never spawns anything from the tests
            code, body = await self.http("POST", "/lumitron/ui", {})
            self.assertEqual(code, 404)

    async def test_unpaired_panel_reported_while_offline_and_cleared_on_pairing(self) -> None:
        from lumitron_host.lumitron_client import Pong

        ctl = self.controller({"presence": "present"}, pc={"device_id": "panel-aaa", "token": "t" * 20})
        ctl.started = True
        self.assertIsNone(ctl.get_state()["unpaired_panel"])
        ctl._on_pong("192.168.1.99", Pong(21, 32, 1, "panel-bbb", 1))
        self.assertEqual(ctl.get_state()["unpaired_panel"], {"device_id": "panel-bbb", "host": "192.168.1.99"})
        await ctl.save_pairing("panel-bbb", "n" * 22)
        self.assertIsNone(ctl.get_state()["unpaired_panel"])


if __name__ == "__main__":
    unittest.main()
