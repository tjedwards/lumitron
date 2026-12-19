"""Settings toggle for the PC app's own update checks: POST /lumitron/update {"source": "host", "action": "settings"}."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from lumitron_host.config import AppConfig
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.oslayer.null import NullNotifier
from lumitron_host.updates import HostUpdateSource, UpdateNotifier


class HostUpdateToggleTests(unittest.IsolatedAsyncioTestCase):
    def make(self, check_host: bool) -> LGC6Daemon:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.lumitron = SimpleNamespace(panel={})
        d.cfg = AppConfig()
        d.cfg.updates.check_host = check_host
        self.saved = []
        d.cfg.save = lambda: self.saved.append(d.cfg.updates.check_host)
        d.update_notifier = UpdateNotifier(NullNotifier(), state_path=Path(self.tmp.name) / "notified.json")
        d.host_updates = None
        d._set_host_updates(check_host)
        return d

    async def post(self, d: LGC6Daemon, body: dict) -> tuple[int, dict]:
        return await d._lumitron_http("POST", "/lumitron/update", json.dumps(body).encode())

    async def test_turn_on_and_off_live_and_saved(self) -> None:
        d = self.make(False)
        self.assertIsNone(d.host_updates)
        code, res = await self.post(d, {"source": "host", "action": "settings", "check": True})
        self.assertEqual(code, 200)
        self.assertIsInstance(d.host_updates, HostUpdateSource)
        self.assertIs(d.update_notifier.get_source("host"), d.host_updates)
        self.assertNotIn("off", res["host"])
        self.assertEqual(self.saved, [True])

        code, res = await self.post(d, {"source": "host", "action": "settings", "check": False})
        self.assertEqual(code, 200)
        self.assertIsNone(d.host_updates)
        self.assertIsNone(d.update_notifier.get_source("host"))
        self.assertEqual((res["host"]["enabled"], res["host"]["off"]), (False, True))
        self.assertEqual(self.saved, [True, False])

        # no change: nothing saved
        code, _ = await self.post(d, {"source": "host", "action": "settings", "check": False})
        self.assertEqual((code, self.saved), (200, [True, False]))

    async def test_bad_value_and_busy(self) -> None:
        d = self.make(True)
        code, _ = await self.post(d, {"source": "host", "action": "settings", "check": "yes"})
        self.assertEqual(code, 400)
        d.host_updates.installing = True
        code, _ = await self.post(d, {"source": "host", "action": "settings", "check": False})
        self.assertEqual(code, 409)
        self.assertIsNotNone(d.host_updates)
        self.assertEqual(self.saved, [])


if __name__ == "__main__":
    unittest.main()
