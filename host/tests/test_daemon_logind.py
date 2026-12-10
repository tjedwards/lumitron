"""Only the current owner of org.freedesktop.login1 may trigger the sleep / shutdown path."""

import asyncio
import sys
import unittest

from lumitron_host.daemon import LGC6Daemon

LINUX = sys.platform.startswith("linux")
linux_only = unittest.skipUnless(LINUX, "logind / D-Bus (Linux adapter)")
if LINUX:
    from dbus_fast import Message, MessageType

    from lumitron_host.oslayer.linux.power import (
        LOGIND_MANAGER,
        LOGIND_PATH,
        LogindPowerEvents,
        logind_owner_change,
        logind_signal,
    )
else:  # the logind classes are skipped; keep the module importable
    LOGIND_MANAGER, LOGIND_PATH = "org.freedesktop.login1.Manager", "/org/freedesktop/login1"

OWNER = ":1.7"


def signal(member="PrepareForSleep", sender=OWNER, path=LOGIND_PATH, interface=LOGIND_MANAGER, body=(True,)):
    return Message(message_type=MessageType.SIGNAL, sender=sender, path=path, interface=interface,
                   member=member, signature="b" if body else "", body=list(body))


def owner_changed(name="org.freedesktop.login1", new=":1.99", sender="org.freedesktop.DBus"):
    return Message(message_type=MessageType.SIGNAL, sender=sender, path="/org/freedesktop/DBus",
                   interface="org.freedesktop.DBus", member="NameOwnerChanged", signature="sss",
                   body=[name, OWNER, new])


@linux_only
class LogindSignal(unittest.TestCase):
    def test_genuine_signals_from_the_owner(self):
        self.assertEqual(logind_signal(signal("PrepareForSleep"), OWNER), "PrepareForSleep")
        self.assertEqual(logind_signal(signal("PrepareForShutdown", body=(False,)), OWNER), "PrepareForShutdown")

    def test_spoofed_sender_is_ignored(self):
        self.assertIsNone(logind_signal(signal(sender=":1.666"), OWNER))
        self.assertIsNone(logind_signal(signal(sender=None), OWNER))

    def test_unknown_owner_trusts_nobody(self):
        self.assertIsNone(logind_signal(signal(), None))
        self.assertIsNone(logind_signal(signal(sender=None), None))

    def test_wrong_path_interface_member_or_body(self):
        self.assertIsNone(logind_signal(signal(path="/org/freedesktop/login1/session/1"), OWNER))
        self.assertIsNone(logind_signal(signal(interface="org.freedesktop.login1.Session"), OWNER))
        self.assertIsNone(logind_signal(signal(member="SessionNew"), OWNER))
        self.assertIsNone(logind_signal(signal(body=()), OWNER))


@linux_only
class LogindOwnerChange(unittest.TestCase):
    def test_new_and_released_owner(self):
        self.assertEqual(logind_owner_change(owner_changed(new=":1.99")), ":1.99")
        self.assertEqual(logind_owner_change(owner_changed(new="")), "")

    def test_other_names_and_spoofed_bus_are_ignored(self):
        self.assertIsNone(logind_owner_change(owner_changed(name="org.bluez")))
        self.assertIsNone(logind_owner_change(owner_changed(sender=":1.666")))
        self.assertIsNone(logind_owner_change(signal()))


@linux_only
class HelperEdges(unittest.TestCase):
    def test_empty_owner_non_signal_and_well_known_sender(self):
        self.assertIsNone(logind_signal(signal(), ""))
        call = Message(message_type=MessageType.METHOD_CALL, sender=OWNER, path=LOGIND_PATH,
                       interface=LOGIND_MANAGER, member="PrepareForSleep", signature="b", body=[True])
        self.assertIsNone(logind_signal(call, OWNER))
        self.assertIsNone(logind_signal(signal(sender="org.freedesktop.login1"), OWNER))

    def test_owner_change_needs_the_bus_path(self):
        msg = owner_changed()
        msg.path = "/elsewhere"
        self.assertIsNone(logind_owner_change(msg))


@linux_only
class HandlerLifecycle(unittest.IsolatedAsyncioTestCase):
    """`LogindPowerEvents._handle_system_msg` across a logind restart: :1.7 -> gone -> :1.99."""

    async def asyncSetUp(self):
        self.d = LogindPowerEvents(None)  # no buses: only the handler is under test
        self.d._logind_owner, self.d._logind_owner_seen = OWNER, False
        self.calls = []

        async def sleep(v):
            self.calls.append(("sleep", v))

        async def shutdown(v):
            self.calls.append(("shutdown", v))

        self.d._on_sleep, self.d._on_shutdown = sleep, shutdown

    async def deliver(self, msg):
        self.d._handle_system_msg(msg)
        await asyncio.sleep(0)  # let the created task run

    async def test_restart_lifecycle(self):
        await self.deliver(signal("PrepareForSleep", body=(True,)))
        await self.deliver(signal("PrepareForShutdown", sender=":1.666"))
        self.assertEqual(self.calls, [("sleep", True)])

        await self.deliver(owner_changed(new=""))  # logind gone: nobody is trusted
        self.assertTrue(self.d._logind_owner_seen)
        self.assertIsNone(self.d._logind_owner)
        await self.deliver(signal("PrepareForSleep", body=(False,)))
        self.assertEqual(self.calls, [("sleep", True)])

        await self.deliver(owner_changed(new=":1.99"))  # back under a new name: only that one counts
        await self.deliver(signal("PrepareForSleep", body=(False,)))
        await self.deliver(signal("PrepareForShutdown", sender=":1.99", body=(True,)))
        self.assertEqual(self.calls, [("sleep", True), ("shutdown", True)])


class ResumeRestoresBlackout(unittest.IsolatedAsyncioTestCase):
    """Suspending while in OLED 0% blackout must restore display dimming on resume."""

    async def test_resume_restores_oled_blackout(self):
        from types import SimpleNamespace

        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = SimpleNamespace(power=SimpleNamespace(wake_on_boot=True))
        d.suspending = True
        d._oled_black_active = True
        d._sync_mouse_pause = lambda: None

        events = []

        class FakeLumitron:
            def on_resume(self):
                events.append("lumitron_resume")

        class FakeDisplayMgr:
            blacked_out = True

            async def restore(self):
                self.blacked_out = False
                events.append("display_restore")

        async def acquire():
            events.append("acquire_lock")

        async def wake(reason, max_wait_s=20.0):
            events.append(("wake_tv", reason))

        d.lumitron = FakeLumitron()
        d.display_mgr = FakeDisplayMgr()
        d._acquire_sleep_delay_lock = acquire
        d._wake_tv = wake

        await d._on_prepare_for_sleep(False)

        self.assertFalse(d.suspending)
        self.assertFalse(d._oled_black_active)
        self.assertFalse(d.display_mgr.blacked_out)
        self.assertEqual(events, ["lumitron_resume", "acquire_lock", ("wake_tv", "resume"), "display_restore"])


if __name__ == "__main__":
    unittest.main()
