"""Lumitron refactor Phase 4 (PC side): overlay selection REST and UI tab argument."""

from __future__ import annotations

import asyncio
import json
import time
import sys
import unittest
from unittest import mock

from test_lumitron_manager import PanelCase

from lumitron_host.daemon import LGC6Daemon


class OverlaySelectAndUiTab(PanelCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.ctl = self.controller({"presence": "present"}, panel_cfg={"selection": {"scene": "forest"}})
        self.t = await self.ready(self.ctl)
        self.daemon = LGC6Daemon.__new__(LGC6Daemon)
        self.daemon.lumitron = self.ctl
        self.server = await asyncio.start_server(self.daemon._handle_http_client, "127.0.0.1", 0)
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

    async def test_overlay_clock_toggle_persists_and_pushes_debounced(self) -> None:
        n_push = len(self.panel.pushes)
        code, st = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        self.assertEqual(code, 200)
        self.assertEqual(st["desired"]["selection"], {"scene": "forest", "overlays": {"clock": {"layout": "row"}}})
        disk = json.loads((self.dir / "lumitron.json").read_text())
        self.assertEqual(disk["selection"]["overlays"]["clock"], {"layout": "row"})

        # Debounced: not pushed immediately, pushed after debounce window
        await self.ctl._step(self.t + 0.2)
        self.assertEqual(len(self.panel.pushes), n_push)
        self.assertTrue(self.ctl.get_state()["push"]["pending"])

        self.t = time.monotonic() + 1.2
        await self.ctl._step(self.t)
        self.assertEqual(len(self.panel.pushes), n_push + 1)
        pushed = json.loads(self.panel.pushes[-1])
        self.assertEqual(pushed["selection"]["overlays"]["clock"], {"layout": "row"})

        # Turn off -> selection.overlays.clock = False, pushed after debounce
        code, st = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": False})
        self.assertEqual(code, 200)
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], False)
        disk = json.loads((self.dir / "lumitron.json").read_text())
        self.assertEqual(disk["selection"]["overlays"]["clock"], False)

        self.t = time.monotonic() + 1.2
        await self.ctl._step(self.t)
        self.assertEqual(len(self.panel.pushes), n_push + 2)
        self.assertEqual(json.loads(self.panel.pushes[-1])["selection"]["overlays"]["clock"], False)

    async def test_overlay_keeps_existing_clock_cfg(self) -> None:
        cfg_path = self.dir / "lumitron.json"
        disk = json.loads(cfg_path.read_text())
        disk["selection"]["overlays"] = {"clock": {"layout": "stack", "anchor": "tl"}}
        cfg_path.write_text(json.dumps(disk))
        self.ctl._adopt_own_write()

        # Re-enabling preserves existing dict
        code, st = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        self.assertEqual(code, 200)
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], {"layout": "stack", "anchor": "tl"})

        # Toggling off then back on still restores the customized clock config
        code, _ = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": False})
        self.assertEqual(code, 200)
        code, st = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        self.assertEqual(code, 200)
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], {"layout": "stack", "anchor": "tl"})

    async def test_overlay_inherits_legacy_top_level_cfg(self) -> None:
        cfg_path = self.dir / "lumitron.json"
        disk = json.loads(cfg_path.read_text())
        disk["overlays"] = {"clock": {"layout": "stack", "format": "24h"}}
        cfg_path.write_text(json.dumps(disk))
        self.ctl._adopt_own_write()

        code, st = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        self.assertEqual(code, 200)
        self.assertEqual(st["desired"]["selection"]["overlays"]["clock"], {"layout": "stack", "format": "24h"})

    async def test_overlay_validation_and_unreadable(self) -> None:
        code, _ = await self.http("POST", "/lumitron/select", {"overlay": "weather", "show": True})
        self.assertEqual(code, 400)
        code, _ = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": "yes"})
        self.assertEqual(code, 400)
        code, _ = await self.http("POST", "/lumitron/select", {"overlay": "clock"})
        self.assertEqual(code, 400)
        code, _ = await self.http("POST", "/lumitron/select", {"scene": "fire", "overlay": "clock", "show": True})
        self.assertEqual(code, 400)

        (self.dir / "lumitron.json").write_text("{oops")
        code, _ = await self.http("POST", "/lumitron/select", {"overlay": "clock", "show": True})
        self.assertEqual(code, 409)

    @unittest.skipIf(sys.platform == "win32", "systemd-run launcher (Linux); Windows path: test_desktop_app")
    async def test_ui_tab_argument_passed_to_qml6(self) -> None:
        calls: list[tuple[str, ...]] = []

        class _FakeProc:
            def __init__(self, rc: int) -> None:
                self.returncode = rc

            async def communicate(self) -> tuple[bytes, bytes]:
                return b"", b""

        async def fake_exec(*argv: str, **kw: object) -> _FakeProc:
            calls.append(argv)
            # First call: systemctl is-active -> 3 (inactive); second: systemd-run -> 0
            return _FakeProc(3 if argv[0] == "systemctl" else 0)

        with mock.patch("lumitron_host.daemon.asyncio.create_subprocess_exec", fake_exec), \
                mock.patch.dict("os.environ", {"LUMITRON_UI_HOST": "qml6"}):
            code, body = await self.http("POST", "/lumitron/ui", {"tab": "scenes"})
        self.assertEqual((code, body["action"]), (200, "spawned"))
        self.assertEqual(calls[1][-5:], ("--", "--api", "http://127.0.0.1:49152", "--tab", "scenes"))

        code, _ = await self.http("POST", "/lumitron/ui", {"tab": "invalid"})
        self.assertEqual(code, 400)


if __name__ == "__main__":
    unittest.main()
