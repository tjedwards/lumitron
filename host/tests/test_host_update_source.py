"""HostUpdateSource: adapts host_update.check/apply to the UpdateNotifier source interface."""

import asyncio
import shlex
import tempfile
import unittest
from pathlib import Path

from lumitron_host import host_update
from lumitron_host.updates import ACTION_UPDATE_AT_START, ACTION_UPDATE_NOW, HostUpdateSource, UpdateNotifier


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

    def test_beta_build_follows_the_beta_feed(self):
        calls = []

        def check(ch):
            calls.append(ch)
            return None

        cur = ["0.5.1-beta.1"]
        src = HostUpdateSource(get_channel=lambda: "stable", check_fn=check, current_fn=lambda: cur[0])
        asyncio.run(src.check())
        self.assertEqual((calls, src.status()["channel"]), (["beta"], "beta"))  # newer betas and the stable release
        cur[0] = "0.5.1"   # after installing the stable release: back on the configured channel
        self.assertEqual(src.channel(), "stable")
        cur[0] = None      # unknown version: the configured channel
        self.assertEqual(src.channel(), "stable")
        beta_cfg = HostUpdateSource(get_channel=lambda: "beta", check_fn=check, current_fn=lambda: "0.5.1")
        self.assertEqual(beta_cfg.channel(), "beta")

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
        real = host_update.ApplyResult("manual", "0.6.0", command=host_update.install_command("0.6.0"))
        src._apply_fn = lambda info, user_confirmed: real
        msg = asyncio.run(src.apply()).message
        cmd = msg.split("run: ", 1)[1]
        self.assertEqual(shlex.split(cmd), list(host_update.install_command("0.6.0")))   # pastes as one argument
        src._apply_fn = lambda info, user_confirmed: host_update.ApplyResult("restarting", info.version)
        self.assertEqual(asyncio.run(src.apply()).state, "restarting")
        self.assertEqual(restarted, [1])

    def test_installed_but_cannot_restart(self):
        src = HostUpdateSource(check_fn=lambda ch: _info(), clock=Clock(), on_restart=lambda: "not started by systemd",
                               apply_fn=lambda info, user_confirmed: host_update.ApplyResult("restarting", info.version))
        asyncio.run(src.check())
        res = asyncio.run(src.apply())
        self.assertEqual(res.state, "installed")
        self.assertIn("restart Lumitron", res.message)
        self.assertIn("not started by systemd", res.message)
        self.assertFalse(src.status()["installing"])

    def test_checkout_message_is_shown_as_is(self):
        steps = host_update.checkout_steps("/src/lumitron")
        src = HostUpdateSource(check_fn=lambda ch: _info(), clock=Clock(),
                               apply_fn=lambda info, user_confirmed: host_update.ApplyResult(
                                   "manual", info.version, message=steps))
        asyncio.run(src.check())
        self.assertEqual(asyncio.run(src.apply()).message, steps)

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

    def test_installer_toast_offers_install_at_next_start(self):
        n = FakeNotifier()
        calls = []

        def schedule(info, user_confirmed):
            calls.append((info.version, user_confirmed))
            return host_update.ApplyResult("scheduled", info.version, message="later")

        with tempfile.TemporaryDirectory() as d:
            un = UpdateNotifier(n, state_path=Path(d) / "n.json")
            src = HostUpdateSource(check_fn=lambda ch: _info(kind="installer"), clock=Clock(), schedule_fn=schedule)
            un.register_source(src)
            asyncio.run(un.poll_once())
            _, _, actions, on_action = n.sent[0]
            self.assertEqual(actions, [(ACTION_UPDATE_NOW, "Update now"),
                                       (ACTION_UPDATE_AT_START, "Install at next start")])
            self.assertIsNone(src.status()["scheduled"])
            asyncio.run(on_action(ACTION_UPDATE_AT_START))
            self.assertEqual(calls, [("0.6.0", True)])
            self.assertEqual(src.status()["scheduled"], "0.6.0")
            self.assertIn("next time", n.sent[-1][1])
            self.assertEqual(un.last_apply["host"].state, "scheduled")

    def test_update_now_and_at_next_start_never_overlap(self):
        import threading

        gate, started = threading.Event(), threading.Event()

        def slow_schedule(info, user_confirmed):
            started.set()
            gate.wait(5)
            return host_update.ApplyResult("scheduled", info.version)

        src = HostUpdateSource(check_fn=lambda ch: _info(kind="installer"), clock=Clock(), schedule_fn=slow_schedule,
                               apply_fn=lambda info, user_confirmed: host_update.ApplyResult("restarting", info.version))

        async def scenario():
            await src.check()
            first = asyncio.create_task(src.schedule())
            await asyncio.to_thread(started.wait, 5)
            self.assertTrue(src.status()["installing"])
            busy = await src.apply()  # "Update now" while "At next start" is still downloading
            gate.set()
            return busy, await first

        busy, sched = asyncio.run(scenario())
        self.assertEqual((busy.ok, busy.reason), (False, "busy"))
        self.assertEqual((sched.state, src.scheduled), ("scheduled", "0.6.0"))
        self.assertEqual(asyncio.run(src.apply()).state, "restarting")  # now allowed; clears the schedule
        self.assertIsNone(src.scheduled)
        self.assertEqual(asyncio.run(src.schedule()).reason, "busy")    # nothing after the installer started
        self.assertTrue(src.status()["installing"])

    def test_failed_schedule_from_the_toast_says_so(self):
        n = FakeNotifier()

        def boom(info, user_confirmed):
            raise host_update.UpdateError("disk full")

        with tempfile.TemporaryDirectory() as d:
            un = UpdateNotifier(n, state_path=Path(d) / "n.json")
            un.register_source(HostUpdateSource(check_fn=lambda ch: _info(kind="installer"), clock=Clock(),
                                                schedule_fn=boom))
            asyncio.run(un.poll_once())
            asyncio.run(n.sent[0][3](ACTION_UPDATE_AT_START))
            self.assertEqual(n.sent[-1][0], "Lumitron update could not start")
            self.assertIn("disk full", n.sent[-1][1])

    def test_schedule_failure_and_command_kind(self):
        n = FakeNotifier()
        with tempfile.TemporaryDirectory() as d:
            un = UpdateNotifier(n, state_path=Path(d) / "n.json")

            def boom(info, user_confirmed):
                raise host_update.UpdateError("hash mismatch")

            src = HostUpdateSource(check_fn=lambda ch: _info(kind="installer"), clock=Clock(), schedule_fn=boom)
            un.register_source(src)
            asyncio.run(un.poll_once())
            res = asyncio.run(un.schedule("host"))
            self.assertFalse(res.ok)
            self.assertIn("hash mismatch", res.message)
            self.assertIsNone(src.status()["scheduled"])
            # Linux (command kind): no toast action, and scheduling falls back to showing the command
            src2 = HostUpdateSource(check_fn=lambda ch: _info(), clock=Clock(),
                                    apply_fn=lambda info, user_confirmed: host_update.ApplyResult(
                                        "manual", info.version, command=info.command))
            asyncio.run(src2.check())
            self.assertFalse(src2._view().can_schedule)
            self.assertEqual(asyncio.run(src2.schedule()).state, "manual")
            # A source without schedule() is refused
            un.register_source(type("P", (), {"name": "panel", "check": lambda self, ch: None})())
            self.assertFalse(asyncio.run(un.schedule("panel")).ok)


if __name__ == "__main__":
    unittest.main()
