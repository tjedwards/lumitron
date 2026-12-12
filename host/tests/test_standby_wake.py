"""Corner-click standby: a TV still shutting down isn't 'awake'; pointer activity wakes it."""

from __future__ import annotations

import asyncio
import os
import struct
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from lumitron_host import webos

if sys.platform.startswith("linux"):
    from lumitron_host.oslayer.linux import mouse  # the evdev tests (PointerActivity) are Linux-only
from lumitron_host.config import TVConfig
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.webos import tv_power_going_down, wake_and_wait

EV = struct.Struct("llHHi")


class PowerState(unittest.TestCase):
    def test_on_states(self):
        self.assertFalse(tv_power_going_down({"state": "Active"}))
        self.assertFalse(tv_power_going_down({"state": "Screen Off"}))
        self.assertFalse(tv_power_going_down({}))

    def test_going_down(self):
        self.assertTrue(tv_power_going_down({"state": "Active", "processing": "Request Power Off"}))
        self.assertTrue(tv_power_going_down({"state": "Active", "processing": "Request Suspend"}))
        self.assertTrue(tv_power_going_down({"state": "Active Standby"}))
        self.assertTrue(tv_power_going_down({"state": "Suspend"}))


class FakeTV:
    """Answers 'powering off' for the first `down` connections, then 'Active'."""

    connects = 0
    down = 2

    def __init__(self, *_a, **_kw):
        pass

    async def __aenter__(self):
        FakeTV.connects += 1
        return self

    async def __aexit__(self, *exc):
        return None

    async def get_power_state(self):
        if FakeTV.connects <= FakeTV.down:
            return {"state": "Active", "processing": "Request Power Off"}
        return {"state": "Active"}

    async def is_pc_input_active(self):
        return True, "com.webos.app.hdmi1"


class WakeWaitsOutShutdown(unittest.IsolatedAsyncioTestCase):
    async def test_powering_down_is_not_awake(self):
        FakeTV.connects = 0
        wol = mock.Mock()
        cfg = TVConfig(ip="192.0.2.1", mac="00:11:22:33:44:55")
        with mock.patch.object(webos, "WebOSClient", FakeTV), mock.patch.object(webos, "send_wol", wol):
            ok = await wake_and_wait(cfg, switch_input=False, max_wait_s=5.0)
        self.assertTrue(ok)
        self.assertEqual(FakeTV.connects, 3)  # two shutdown answers rejected, third accepted
        self.assertGreaterEqual(wol.call_count, 2)  # WoL kept going meanwhile


@unittest.skipUnless(sys.platform.startswith("linux"), "evdev over a FIFO (Linux adapter)")
class PointerActivity(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.fifo = os.path.join(self.dir.name, "event0")
        os.mkfifo(self.fifo)
        patcher = mock.patch.object(mouse, "discover_mouse_devices", return_value=[self.fifo])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _writer(self) -> int:
        fd = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        return fd

    async def test_small_jitter_ignored_then_motion_seen(self):
        task = asyncio.create_task(mouse.wait_for_pointer_activity(min_travel=12))
        await asyncio.sleep(0.05)  # reader open first
        w = self._writer()
        os.write(w, EV.pack(0, 0, 0x02, 0x00, 3) + EV.pack(0, 0, 0x02, 0x01, -2))
        await asyncio.sleep(0.05)
        self.assertFalse(task.done())
        os.write(w, EV.pack(0, 0, 0x02, 0x00, 9))
        self.assertTrue(await asyncio.wait_for(task, 1.0))

    async def test_button_press_counts(self):
        task = asyncio.create_task(mouse.wait_for_pointer_activity())
        await asyncio.sleep(0.05)
        os.write(self._writer(), EV.pack(0, 0, 0x01, 0x110, 1))
        self.assertTrue(await asyncio.wait_for(task, 1.0))

    async def test_no_devices(self):
        with mock.patch.object(mouse, "discover_mouse_devices", return_value=[]):
            self.assertFalse(await mouse.wait_for_pointer_activity())


class UnparkGrace(unittest.IsolatedAsyncioTestCase):
    def daemon(self, standby_age_s: float) -> tuple[LGC6Daemon, list[str]]:
        d = LGC6Daemon.__new__(LGC6Daemon)  # only the corner-standby bits are under test
        d.cfg = SimpleNamespace(corner=SimpleNamespace(standby_wake_grace_s=1.0))
        d.corner_parked = True
        d.parked_since = time.monotonic()
        d.standby_by_corner = True
        d._standby_at = time.monotonic() - standby_age_s
        d._standby_watch_task = None
        d.panel_off_by_daemon = False
        d.popup_held = True  # skip the popup-hide path

        async def restore():
            return None

        d.display_mgr = SimpleNamespace(restore=restore)  # unpark always lifts the dim
        d.inhibitor = None
        d._update_away_timestamp = lambda: None
        woken: list[str] = []

        async def wake(reason, max_wait_s=20.0):
            woken.append(reason)

        d._wake_tv = wake
        return d, woken

    async def test_leaving_within_grace_does_not_wake(self):
        d, woken = self.daemon(standby_age_s=0.3)
        await d._on_corner_unpark()
        await asyncio.sleep(0)
        self.assertEqual(woken, [])
        self.assertTrue(d.standby_by_corner)  # still armed for later movement

    async def test_leaving_after_grace_wakes(self):
        d, woken = self.daemon(standby_age_s=2.0)
        await d._on_corner_unpark()
        await asyncio.sleep(0)
        self.assertEqual(woken, ["corner_unpark"])
        self.assertFalse(d.standby_by_corner)

    async def test_pointer_activity_after_grace_wakes_once(self):
        d, woken = self.daemon(standby_age_s=2.0)

        async def activity(*_a, **_kw):
            return True

        with mock.patch("lumitron_host.daemon.wait_for_pointer_activity", activity):
            d._arm_standby_wake_watch()
            await d._standby_watch_task
            await asyncio.sleep(0)
        self.assertEqual(woken, ["pointer_activity"])
        d._wake_from_corner_standby("again")  # already woken: no second wake
        await asyncio.sleep(0)
        self.assertEqual(woken, ["pointer_activity"])


class ManualOffPointerWake(unittest.IsolatedAsyncioTestCase):
    """TV manually turned off (tv_connected=False) wakes on pointer activity, even while locked."""

    def daemon(
        self,
        *,
        enabled: bool = True,
        grace_s: float = 0.0,
        blacked_out: bool = False,
        wake_results: list[bool] | None = None,
    ) -> tuple[LGC6Daemon, list[str]]:
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = SimpleNamespace(
            power=SimpleNamespace(
                wake_on_pointer_when_off=enabled,
                pointer_wake_grace_s=grace_s,
            )
        )
        d.tv_connected = False
        d.suspending = False
        d.standby_by_corner = False
        d.screen_locked = True  # verify it works with lock screen active
        d._stop_event = asyncio.Event()
        d._manual_off_watch_task = None
        d._oled_black_active = blacked_out

        events: list[str] = []

        class FakeDisplayMgr:
            def __init__(self, b: bool):
                self.blacked_out = b

            async def restore(self):
                self.blacked_out = False
                events.append("display_restore")

        results = list(wake_results) if wake_results is not None else [True]

        async def wake(reason, max_wait_s=20.0):
            events.append(f"wake:{reason}")
            return results.pop(0) if results else True

        d.display_mgr = FakeDisplayMgr(blacked_out)
        d._wake_tv = wake
        return d, events

    async def test_wakes_tv_and_restores_blackout_on_pointer_activity(self):
        d, events = self.daemon(blacked_out=True)

        async def activity(*_a, **_kw):
            return True

        with mock.patch("lumitron_host.daemon.wait_for_pointer_activity", activity):
            d._arm_manual_off_wake_watch()
            self.assertIsNotNone(d._manual_off_watch_task)
            await d._manual_off_watch_task

        self.assertEqual(events, ["wake:pointer_activity", "display_restore"])
        self.assertFalse(d._oled_black_active)
        self.assertFalse(d.display_mgr.blacked_out)
        self.assertIsNone(d._manual_off_watch_task)

    async def test_does_not_arm_when_disabled_or_connected_or_corner_standby(self):
        d, _ = self.daemon(enabled=False)
        d._arm_manual_off_wake_watch()
        self.assertIsNone(d._manual_off_watch_task)

        d, _ = self.daemon()
        d.tv_connected = True
        d._arm_manual_off_wake_watch()
        self.assertIsNone(d._manual_off_watch_task)

        d, _ = self.daemon()
        d.standby_by_corner = True
        d._arm_manual_off_wake_watch()
        self.assertIsNone(d._manual_off_watch_task)

    async def test_cancelled_if_tv_reconnects_during_grace_window(self):
        d, events = self.daemon(grace_s=5.0)
        called = False

        async def activity(*_a, **_kw):
            nonlocal called
            called = True
            return True

        with mock.patch("lumitron_host.daemon.wait_for_pointer_activity", activity):
            d._arm_manual_off_wake_watch()
            task = d._manual_off_watch_task
            self.assertIsNotNone(task)
            await asyncio.sleep(0)
            d.tv_connected = True
            d._cancel_manual_off_wake_watch()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertFalse(called)
        self.assertEqual(events, [])
        self.assertIsNone(d._manual_off_watch_task)

    async def test_arm_is_idempotent_while_watch_running(self):
        d, _ = self.daemon(grace_s=5.0)
        d._arm_manual_off_wake_watch()
        first = d._manual_off_watch_task
        d._arm_manual_off_wake_watch()
        self.assertIs(d._manual_off_watch_task, first)
        d._cancel_manual_off_wake_watch()
        try:
            await first
        except asyncio.CancelledError:
            pass

    async def test_active_standby_power_state_arms_wake_even_while_ws_open(self):
        d, events = self.daemon(grace_s=0.0)
        d.tv_connected = True
        d.tv_power_on = True

        async def activity(*_a, **_kw):
            return True

        with mock.patch("lumitron_host.daemon.wait_for_pointer_activity", activity):
            d._handle_tv_power_state({"state": "Active Standby", "returnValue": True})
            self.assertFalse(d.tv_power_on)
            self.assertIsNotNone(d._manual_off_watch_task)
            await d._manual_off_watch_task

        self.assertEqual(events, ["wake:pointer_activity"])

    async def test_active_power_state_cancels_watch(self):
        d, _ = self.daemon(grace_s=5.0)
        d.tv_connected = True
        d.tv_power_on = True
        d._handle_tv_power_state({"state": "Active", "processing": "Request Power Off"})
        task = d._manual_off_watch_task
        self.assertIsNotNone(task)
        await asyncio.sleep(0)
        d._handle_tv_power_state({"state": "Active"})
        self.assertTrue(d.tv_power_on)
        self.assertIsNone(d._manual_off_watch_task)
        with self.assertRaises(asyncio.CancelledError):
            await task


if __name__ == "__main__":
    unittest.main()
