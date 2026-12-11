"""HostUpdateSource: adapts host_update.check/apply to the UpdateNotifier source interface."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from lumitron_host import host_update
from lumitron_host.updates import ACTION_UPDATE_NOW, HostUpdateSource, UpdateNotifier


def _info(kind="command", version="0.6.0"):
    return host_update.UpdateInfo(version=version, channel="stable", current="0.5.0", kind=kind,
                                  notes="Fixes", command=("uv", "tool", "install", "lumitron@v" + version))


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def notify(self, title, body, actions=None, on_action=None):
        self.sent.append((title, body, actions, on_action))
        return True


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


class HostUpdateSourceTests(unittest.TestCase):
    def test_checks_once_per_interval_with_its_own_channel(self):
        calls, clock = [], Clock()

        def check(ch):
            calls.append(ch)
            return _info()

        src = HostUpdateSource(get_channel=lambda: "beta", check_fn=check, clock=clock, interval_s=100)
        a = asyncio.run(src.check("stable"))
        b = asyncio.run(src.check("stable"))
        self.assertEqual(calls, ["beta"])
        self.assertEqual((a.source, a.version, b.version), ("host", "0.6.0", "0.6.0"))
        clock.t = 101
        asyncio.run(src.check("stable"))
        self.assertEqual(calls, ["beta", "beta"])

    def test_check_now_skips_the_daily_wait_and_reports_status(self):
        calls, clock = [], Clock()

        def check(ch):
            calls.append(ch)
            return _info() if len(calls) > 1 else None

        src = HostUpdateSource(check_fn=check, clock=clock, interval_s=100)
        asyncio.run(src.check())
        self.assertIsNone(src.status()["available"])
        st = asyncio.run(src.check_now())
        self.assertEqual(len(calls), 2)
        self.assertEqual(st["available"], "0.6.0")
        self.assertTrue(st["enabled"])
        self.assertFalse(st["checking"])
        self.assertIsInstance(st["last_checked"], float)
        self.assertEqual(st["error"], "")

    def test_failed_check_reports_error(self):
        def check(ch):
            raise host_update.UpdateError("offline")

        src = HostUpdateSource(check_fn=check, clock=Clock())
        st = asyncio.run(src.check_now())
        self.assertEqual(st["error"], "offline")
        self.assertIsNone(st["available"])

    def test_disabled_turns_source_off(self):
        calls = []

        def check(ch):
            calls.append(ch)
            raise host_update.UpdateDisabled("no release key pinned")

        src = HostUpdateSource(check_fn=check, clock=Clock())
        self.assertIsNone(asyncio.run(src.check()))
        self.assertIsNone(asyncio.run(src.check()))
        self.assertEqual(len(calls), 1)
        self.assertFalse(src.status()["enabled"])

    def test_network_error_retries_later_and_keeps_last_result(self):
        clock, results = Clock(), [_info(), host_update.UpdateError("offline")]

        def check(ch):
            r = results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        src = HostUpdateSource(check_fn=check, clock=clock, interval_s=10, retry_s=5)
        asyncio.run(src.check())
        clock.t = 11
        self.assertEqual(asyncio.run(src.check()).version, "0.6.0")

    def test_apply_manual_and_restarting(self):
        restarted = []
        src = HostUpdateSource(check_fn=lambda ch: _info(), clock=Clock(), on_restart=lambda: restarted.append(1),
                               apply_fn=lambda info, user_confirmed: host_update.ApplyResult(
                                   "manual", info.version, command=info.command))
        asyncio.run(src.check())
        res = asyncio.run(src.apply())
        self.assertEqual(res.state, "manual")
        self.assertIn("uv tool install lumitron@v0.6.0", res.message)
        src._apply_fn = lambda info, user_confirmed: host_update.ApplyResult("restarting", info.version)
        self.assertEqual(asyncio.run(src.apply()).state, "restarting")
        self.assertEqual(restarted, [1])

    def test_notification_action_shows_command_on_linux(self):
        n = FakeNotifier()
        with tempfile.TemporaryDirectory() as d:
            un = UpdateNotifier(n, state_path=Path(d) / "n.json")
            src = HostUpdateSource(check_fn=lambda ch: _info(), clock=Clock(),
                                   apply_fn=lambda info, user_confirmed: host_update.ApplyResult(
                                       "manual", info.version, command=info.command))
            un.register_source(src)
            asyncio.run(un.poll_once())
            title, body, actions, on_action = n.sent[0]
            self.assertEqual(title, "Lumitron PC app update v0.6.0 available")
            self.assertEqual(actions, [(ACTION_UPDATE_NOW, "Update now")])
            asyncio.run(on_action(ACTION_UPDATE_NOW))
            self.assertIn("uv tool install", n.sent[-1][1])


if __name__ == "__main__":
    unittest.main()
