"""Tests for host/src/lumitron_host/updates.py, notifier actions, away flag reporting, and /lumitron/update."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from test_lumitron import FakePanel

from lumitron_host import oslayer
from lumitron_host.config import AppConfig, PowerConfig
from lumitron_host.daemon import LGC6Daemon
from lumitron_host.lumitron import Inputs, LumitronController
from lumitron_host.lumitron_client import LumitronError
from lumitron_host.oslayer.base import ActionCallback, Notifier
from lumitron_host.oslayer.null import NullNotifier
from lumitron_host.updates import (
    ACTION_UPDATE_NOW,
    ApplyResult,
    PanelUpdateSource,
    UpdateInfo,
    UpdateNotifier,
    UpdateSource,
    human_reason,
    panel_update_view,
)

LINUX = sys.platform.startswith("linux")
linux_only = unittest.skipUnless(LINUX, "Linux D-Bus adapter (dbus_fast)")


class FakeUpdatePanel(FakePanel):
    """FakePanel extended with OTA state, TCP/UDP `update`, and recorded `state` away flags."""

    def __init__(self) -> None:
        super().__init__()
        self.new_fw = True
        self.version = "0.4.0"
        self.channel = "beta"
        self.update_status: dict = {
            "state": "available",
            "available": "0.4.1",
            "reason": None,
            "last_check": 1765400000,
            "progress": None,
            "auto": "notify",
            "slot": "a",
            "trial": False,
            "event": None,
            "hold": False,
            "key": "release",
        }
        self.tcp_update_supported = True
        self.udp_update_supported = True
        self.include_update_in_state = True
        self.update_reply_override: dict | None = None

    def datagram_received(self, data: bytes, addr) -> None:
        if data.startswith(b"BPING") or self.silent:
            super().datagram_received(data, addr)
            return
        req = json.loads(data)
        cmd = req.get("cmd")
        if cmd in ("state", "hello"):
            self.received.append(req)
            self.log.append(req)
            self._advance()
            res: dict = {
                "ok": True,
                "id": req.get("id"),
                "v": 1,
                "scene": self.scene,
                "scenes": self.scenes,
                "selection": {"scene": self.selection},
                "dim": self.dim,
                "rail": self.rail,
                "config_hash": self.config_hash,
                "boot_id": self.boot_id,
                "device_id": self.device_id,
                "led": "pc",
                "time_valid": True,
                "orientation": {"invert_x": False, "invert_y": False},
                "scene_seq": self.scene_seq,
                "pending": self.pending,
                "scene_error": self.scene_error,
            }
            if self.include_update_in_state:
                res["version"] = self.version
                res["channel"] = self.channel
                res["update"] = dict(self.update_status)
            self.transport.sendto(json.dumps(res).encode(), addr)
            return
        if cmd == "update":
            self.received.append(req)
            self.log.append(req)
            if not self.udp_update_supported:
                res = {"ok": False, "error": "unknown cmd"}
            else:
                res = self._handle_update(req)
            res.update(id=req.get("id"), v=1)
            self.transport.sendto(json.dumps(res).encode(), addr)
            return
        super().datagram_received(data, addr)

    def _handle_update(self, req: dict) -> dict:
        if self.update_reply_override is not None:
            return dict(self.update_reply_override)
        action = req.get("action")
        if action in ("check", "install"):
            self.update_status = {**self.update_status, "state": "checking", "reason": None}
            return {"ok": True, "update": dict(self.update_status)}
        if action == "dismiss":
            self.update_status = {**self.update_status, "event": None}
            return {"ok": True, "update": dict(self.update_status)}
        if action == "settings":  # firmware Updater.set_settings: a new channel drops what the old feed offered
            if req.get("channel") not in ("stable", "beta"):
                return {"ok": False, "error": "channel must be stable or beta"}
            if req["channel"] != self.channel:
                self.channel = req["channel"]
                self.update_status = {**self.update_status, "available": None, "state": "idle", "reason": None}
            return {"ok": True, "update": dict(self.update_status)}
        return {"ok": False, "error": "action must be check, install, dismiss or settings"}

    async def _tcp(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        hdr = json.loads(await reader.readline())
        self.tcp_log.append(hdr)
        body = await reader.readexactly(int(hdr["len"])) if "len" in hdr else b""
        if self.tcp_delay:
            await asyncio.sleep(self.tcp_delay)
        cmd = hdr.get("cmd")
        if cmd == "update" and self.tcp_update_supported:
            res = self._handle_update(hdr)
            res["v"] = 1
        elif cmd == "put_config":
            self.pushes.append(body)
            self.config_hash = "%08x" % (len(self.pushes) * 7919)
            res = {"ok": True, "hash": self.config_hash, "v": 1}
        elif cmd == "scenes":
            res = {"ok": True, "scenes": [{"name": n, "title": n.title(), "kind": "ambient"} for n in self.scenes], "v": 1}
        elif cmd == "check_config":
            res = {"ok": True, "v": 1}
        else:
            res = {"ok": False, "error": "unknown cmd", "v": 1}
        writer.write((json.dumps(res) + "\n").encode())
        await writer.drain()
        writer.close()


class RecordingNotifier(Notifier):
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def notify(
        self,
        title: str,
        body: str,
        actions=None,
        on_action: ActionCallback | None = None,
    ) -> bool:
        self.sent.append({
            "title": title,
            "body": body,
            "actions": list(actions or ()),
            "on_action": on_action,
        })
        return True


class FakeHostSource:
    """Minimal fake for a future host_update.py source."""

    name = "host"

    def __init__(self, info: UpdateInfo | None = None, result: ApplyResult | None = None) -> None:
        self.info = info
        self.result = result or ApplyResult(ok=True, state="installing", message="Updating host")
        self.channels_checked: list[str] = []
        self.apply_calls = 0

    def check(self, channel: str = "stable") -> UpdateInfo | None:
        self.channels_checked.append(channel)
        return self.info

    def apply(self) -> ApplyResult:
        self.apply_calls += 1
        return self.result


class HumanReasonTests(unittest.TestCase):
    def test_known_gate_and_failure_reasons(self) -> None:
        self.assertEqual(human_reason("rail usb"), "The panel's main power (its Molex cable) isn't connected, so it can't update")
        self.assertEqual(human_reason("no time"), "Panel clock not set yet")
        self.assertEqual(human_reason("bad signature"), "Update signature could not be verified")
        self.assertEqual(human_reason("no wifi"), "Panel has no Wi-Fi connection")
        self.assertEqual(human_reason("outside window"), "Outside automatic update window")
        self.assertEqual(human_reason("user present"), "Waiting until you're away")
        self.assertEqual(human_reason("abi"), "Update requires a newer MicroPython image (USB update needed)")
        self.assertEqual(human_reason("boot layer too old"), "Update requires a newer boot layer (USB update needed)")
        self.assertEqual(human_reason("updates disabled: no slot"), "Panel is not set up for over-the-air updates")
        self.assertEqual(human_reason("http 404"), "Update server error (http 404)")
        self.assertEqual(human_reason("net: ECONNREFUSED"), "Could not reach the update server")
        self.assertEqual(human_reason("hash lumitron_coord.mpy"), "Downloaded update file failed verification")
        self.assertEqual(human_reason("short read foo.mpy"), "Update download was interrupted")
        self.assertEqual(human_reason(None), "")
        self.assertEqual(human_reason("custom reason"), "custom reason")

    def test_panel_update_view(self) -> None:
        view = panel_update_view({
            "version": "0.4.0",
            "update": {"state": "available", "available": "0.4.1", "reason": "rail usb", "progress": None},
        })
        self.assertEqual(view["state"], "available")
        self.assertEqual(view["available"], "0.4.1")
        self.assertEqual(view["current"], "0.4.0")
        self.assertEqual(view["reason"], "rail usb")
        self.assertEqual(view["reason_text"], "The panel's main power (its Molex cable) isn't connected, so it can't update")
        self.assertEqual(panel_update_view({})["state"], "unknown")
        self.assertIsNone(view["channel"])  # older firmware: not reported
        self.assertEqual(panel_update_view({"channel": "beta", "update": {}})["channel"], "beta")
        self.assertIsNone(panel_update_view({"channel": "nightly"})["channel"])


class UpdateNotifierTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "updates_notified.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def test_once_per_version_and_persists_across_restarts(self) -> None:
        rec = RecordingNotifier()
        src = FakeHostSource(UpdateInfo(source="panel", current="0.4.0", version="0.4.1"))
        src.name = "panel"
        notifier = UpdateNotifier(rec, state_path=self.state_path)
        notifier.register_source(src)

        found = await notifier.poll_once("beta")
        self.assertEqual(len(found), 1)
        self.assertEqual(len(rec.sent), 1)
        self.assertEqual(rec.sent[0]["title"], "Lumitron panel update v0.4.1 available")
        self.assertEqual(rec.sent[0]["actions"], [(ACTION_UPDATE_NOW, "Update now")])

        # Second poll: same (source, version) must not notify again
        await notifier.poll_once("beta")
        self.assertEqual(len(rec.sent), 1)
        self.assertTrue(self.state_path.exists())

        # New UpdateNotifier instance reloads persisted notified set -> still no duplicate
        rec2 = RecordingNotifier()
        notifier2 = UpdateNotifier(rec2, state_path=self.state_path)
        notifier2.register_source(src)
        await notifier2.poll_once("beta")
        self.assertEqual(len(rec2.sent), 0)

        # Newer version notifies once
        src.info = UpdateInfo(source="panel", current="0.4.0", version="0.4.2")
        await notifier2.poll_once("beta")
        self.assertEqual(len(rec2.sent), 1)
        self.assertEqual(rec2.sent[0]["title"], "Lumitron panel update v0.4.2 available")

    async def test_register_source_with_fake_host_source_and_action_apply(self) -> None:
        rec = RecordingNotifier()
        host_src = FakeHostSource(UpdateInfo(source="host", current="1.0.0", version="1.1.0", notes="Bug fixes"))
        self.assertIsInstance(host_src, UpdateSource)

        notifier = UpdateNotifier(rec, state_path=self.state_path)
        notifier.register_source(host_src)
        await notifier.poll_once("stable")
        self.assertEqual(host_src.channels_checked, ["stable"])
        self.assertEqual(len(rec.sent), 1)
        self.assertEqual(rec.sent[0]["title"], "Lumitron PC app update v1.1.0 available")
        self.assertEqual(rec.sent[0]["body"], "Bug fixes")

        cb = rec.sent[0]["on_action"]
        self.assertIsNotNone(cb)
        await cb(ACTION_UPDATE_NOW)
        self.assertEqual(host_src.apply_calls, 1)
        self.assertTrue(notifier.last_apply["host"].ok)

    async def test_blocked_apply_sends_human_reason_followup(self) -> None:
        rec = RecordingNotifier()
        blocked = ApplyResult(ok=False, state="available", reason="rail usb", message=human_reason("rail usb"))
        src = FakeHostSource(UpdateInfo(source="panel", current="0.4.0", version="0.4.1"), result=blocked)
        src.name = "panel"
        notifier = UpdateNotifier(rec, state_path=self.state_path)
        notifier.register_source(src)
        await notifier.poll_once("beta")
        await rec.sent[0]["on_action"](ACTION_UPDATE_NOW)
        self.assertEqual(len(rec.sent), 2)
        self.assertIn("The panel's main power (its Molex cable) isn't connected, so it can't update", rec.sent[1]["body"])

    async def test_panel_source_tcp_apply_gate_reason_and_udp_fallback(self) -> None:
        panel = FakeUpdatePanel()
        await panel.start()
        try:
            cfg_path = Path(self.tmp.name) / "lumitron.json"
            cfg_path.write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
            ctl = LumitronController(
                lambda: Inputs(away=False),
                config_path=cfg_path,
                state_path=Path(self.tmp.name) / "state.json",
                udp_port=panel.udp_port,
                tcp_port=panel.tcp_port,
            )
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            await ctl._poll("127.0.0.1", time.monotonic())

            src = PanelUpdateSource(ctl)
            info = src.check("beta")
            self.assertEqual(info, UpdateInfo(source="panel", current="0.4.0", version="0.4.1", can_apply=True))

            # Gate blocked response over TCP -> human reason
            panel.update_reply_override = {
                "ok": True,
                "update": {**panel.update_status, "state": "available", "reason": "rail usb"},
            }
            res = await src.apply()
            self.assertFalse(res.ok)
            self.assertEqual(res.reason, "rail usb")
            self.assertEqual(res.message, "The panel's main power (its Molex cable) isn't connected, so it can't update")
            self.assertEqual(panel.tcp_log[-1], {"cmd": "update", "action": "install"})

            # The user's "Update on USB power" override is sent as usb_ok
            await src.apply(usb_ok=True)
            self.assertEqual(panel.tcp_log[-1], {"cmd": "update", "action": "install", "usb_ok": True})

            # Successful TCP install
            panel.update_reply_override = None
            res2 = await src.apply()
            self.assertTrue(res2.ok)
            self.assertEqual(res2.state, "checking")

            # Older proto-1 firmware without TCP update -> falls back to UDP update
            panel.tcp_update_supported = False
            res3 = await src.apply()
            self.assertTrue(res3.ok)
            self.assertEqual(panel.cmds("update")[-1]["action"], "install")
            await ctl.stop()
        finally:
            await panel.close()

    async def test_async_panel_apply_gate_and_failure_notifications(self) -> None:
        panel = FakeUpdatePanel()
        await panel.start()
        try:
            cfg_path = Path(self.tmp.name) / "lumitron.json"
            cfg_path.write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
            ctl = LumitronController(
                lambda: Inputs(away=False),
                config_path=cfg_path,
                state_path=Path(self.tmp.name) / "state.json",
                udp_port=panel.udp_port,
                tcp_port=panel.tcp_port,
            )
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            await ctl._poll("127.0.0.1", time.monotonic())

            rec = RecordingNotifier()
            src = PanelUpdateSource(ctl)
            notifier = UpdateNotifier(rec, state_path=self.state_path)
            notifier.register_source(src)

            await notifier.poll_once("beta")
            self.assertEqual(len(rec.sent), 1)

            # Real firmware returns state="checking" immediately; failure happens asynchronously later
            await rec.sent[0]["on_action"](ACTION_UPDATE_NOW)
            self.assertTrue(notifier.last_apply["panel"].ok)
            self.assertEqual(notifier.last_apply["panel"].state, "checking")
            self.assertEqual(len(rec.sent), 1)

            # Still checking on next poll -> no error notification yet
            await notifier.poll_once("beta")
            self.assertEqual(len(rec.sent), 1)

            # Panel finishes check and lands on available + rail usb
            panel.update_status = {**panel.update_status, "state": "available", "reason": "rail usb"}
            await ctl._poll("127.0.0.1", time.monotonic())
            await notifier.poll_once("beta")
            self.assertEqual(len(rec.sent), 2)
            self.assertEqual(rec.sent[1]["title"], "Lumitron update could not start")
            self.assertEqual(rec.sent[1]["body"], "The panel's main power (its Molex cable) isn't connected, so it can't update")
            self.assertFalse(notifier.last_apply["panel"].ok)
            self.assertEqual(notifier.last_apply["panel"].reason, "rail usb")

            # Subsequent poll does not repeat the failure notice
            await notifier.poll_once("beta")
            self.assertEqual(len(rec.sent), 2)

            # Async transition to state="failed" (e.g. bad signature) also notifies once
            await rec.sent[0]["on_action"](ACTION_UPDATE_NOW)
            panel.update_status = {**panel.update_status, "state": "failed", "reason": "bad signature"}
            await ctl._poll("127.0.0.1", time.monotonic())
            await notifier.poll_once("beta")
            self.assertEqual(len(rec.sent), 3)
            self.assertEqual(rec.sent[2]["title"], "Lumitron update could not start")
            self.assertEqual(rec.sent[2]["body"], "Update signature could not be verified")
            await ctl.stop()
        finally:
            await panel.close()

    async def test_pre_ota_panel_unknown_cmd_and_missing_update_field(self) -> None:
        panel = FakeUpdatePanel()
        panel.tcp_update_supported = False
        panel.udp_update_supported = False
        panel.include_update_in_state = False
        await panel.start()
        try:
            cfg_path = Path(self.tmp.name) / "lumitron.json"
            cfg_path.write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
            ctl = LumitronController(
                lambda: Inputs(away=False),
                config_path=cfg_path,
                state_path=Path(self.tmp.name) / "state.json",
                udp_port=panel.udp_port,
                tcp_port=panel.tcp_port,
            )
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            await ctl._poll("127.0.0.1", time.monotonic())
            self.assertNotIn("update", ctl.panel)
            self.assertEqual(panel_update_view(ctl.panel)["state"], "unknown")

            src = PanelUpdateSource(ctl)
            self.assertIsNone(src.check("beta"))
            self.assertIsNone(src.status())
            res = await src.apply()
            self.assertFalse(res.ok)
            self.assertEqual(res.state, "failed")
            self.assertEqual(res.reason, "unknown cmd")
            self.assertEqual(res.message, human_reason("unknown cmd"))
            self.assertEqual(panel.tcp_log[-1]["cmd"], "update")
            self.assertEqual(panel.cmds("update")[-1]["action"], "install")
            await ctl.stop()
        finally:
            await panel.close()

    async def test_panel_source_suspended_and_panel_cleared_in_flight(self) -> None:
        panel = FakeUpdatePanel()
        await panel.start()
        try:
            cfg_path = Path(self.tmp.name) / "lumitron.json"
            cfg_path.write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
            ctl = LumitronController(
                lambda: Inputs(away=False),
                config_path=cfg_path,
                state_path=Path(self.tmp.name) / "state.json",
                udp_port=panel.udp_port,
                tcp_port=panel.tcp_port,
            )
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            await ctl._poll("127.0.0.1", time.monotonic())
            src = PanelUpdateSource(ctl)

            # Suspended before TCP call
            ctl.suspended = True
            res_tcp = await src.apply()
            self.assertFalse(res_tcp.ok)
            self.assertEqual(res_tcp.state, "suspended")
            self.assertEqual(res_tcp.reason, "suspended")

            # Suspended right after TCP returns unknown cmd -> UDP fallback must not run
            ctl.suspended = False
            panel.tcp_update_supported = False
            orig_tcp_call = ctl._tcp_call

            async def tcp_then_suspend(fn):
                r = await orig_tcp_call(fn)
                ctl.suspended = True
                return r

            ctl._tcp_call = tcp_then_suspend
            udp_before = len(panel.cmds("update"))
            res_udp = await src.apply()
            self.assertFalse(res_udp.ok)
            self.assertEqual(res_udp.reason, "suspended")
            self.assertEqual(len(panel.cmds("update")), udp_before)

            # Panel lost (ctl.panel cleared to {}) while request in flight -> must not resurrect ctl.panel
            ctl.suspended = False
            panel.tcp_update_supported = True

            async def tcp_then_lost(fn):
                r = await orig_tcp_call(fn)
                ctl.panel = {}
                return r

            ctl._tcp_call = tcp_then_lost
            res_lost = await src.apply()
            self.assertTrue(res_lost.ok)
            self.assertEqual(ctl.panel, {})
            await ctl.stop()
        finally:
            await panel.close()

    async def test_failed_or_unsupported_notification_not_persisted(self) -> None:
        src = FakeHostSource(UpdateInfo(source="panel", current="0.4.0", version="0.4.1"))
        src.name = "panel"
        notifier = UpdateNotifier(NullNotifier(), state_path=self.state_path)
        notifier.register_source(src)

        found = await notifier.poll_once("beta")
        self.assertEqual(len(found), 1)
        self.assertFalse(notifier.has_notified("panel", "0.4.1"))
        self.assertFalse(self.state_path.exists())


class _FakeBus:
    def __init__(self, replies=None):
        self.calls = []
        self.handlers = []
        self.replies = replies or {}

    async def call(self, msg):
        self.calls.append(msg)
        r = self.replies.get(msg.member)
        val = r(msg) if callable(r) else r
        if asyncio.iscoroutine(val):
            return await val
        return val

    def add_message_handler(self, h):
        self.handlers.append(h)

    def remove_message_handler(self, h):
        self.handlers.remove(h)


class NotifierActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_null_and_windows_notifiers_ignore_actions(self) -> None:
        called = []
        self.assertFalse(await NullNotifier().notify("t", "b", actions=[("a", "A")], on_action=called.append))
        # Without a toast channel (windows-toasts missing / WinRT unavailable) and no tray fallback: declined.
        # A factory that fails keeps real Windows runs from showing a toast on the desktop.
        from lumitron_host.oslayer.windows.adapters import Win32Notifier

        def no_toaster():
            raise ImportError("windows-toasts not installed")

        win = Win32Notifier(toaster_factory=no_toaster)
        self.assertFalse(await win.notify("t", "b", actions=[("a", "A")], on_action=called.append))
        self.assertEqual(called, [])

    @linux_only
    async def test_freedesktop_notifier_action_invoked_and_closed(self) -> None:
        from dbus_fast import Message, MessageType

        from lumitron_host.oslayer.linux.desktop import FreedesktopNotifier
        from lumitron_host.oslayer.linux.session import LinuxBuses

        next_id = [41]

        def notify_reply(_msg):
            next_id[0] += 1
            return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[next_id[0]])

        bus = _FakeBus({"Notify": notify_reply})
        buses = LinuxBuses()
        buses.session_bus = bus
        notifier = FreedesktopNotifier(buses)

        seen: list[str] = []

        async def on_action(action_id: str) -> None:
            seen.append(action_id)

        ok = await notifier.notify(
            "Lumitron panel update v0.4.1 available",
            "Currently running v0.4.0.",
            actions=[(ACTION_UPDATE_NOW, "Update now")],
            on_action=on_action,
        )
        self.assertTrue(ok)
        self.assertEqual([m.member for m in bus.calls], ["AddMatch", "AddMatch", "Notify"])
        self.assertEqual(bus.calls[2].body[3], "Lumitron panel update v0.4.1 available")
        self.assertEqual(bus.calls[2].body[5], [ACTION_UPDATE_NOW, "Update now"])
        self.assertEqual(len(bus.handlers), 1)

        # Wrong notification ID is ignored
        bus.handlers[0](Message(
            message_type=MessageType.SIGNAL,
            interface="org.freedesktop.Notifications",
            member="ActionInvoked",
            path="/org/freedesktop/Notifications",
            signature="us",
            body=[999, ACTION_UPDATE_NOW],
        ))
        await asyncio.sleep(0)
        self.assertEqual(seen, [])

        # Matching notification ID invokes the async callback
        bus.handlers[0](Message(
            message_type=MessageType.SIGNAL,
            interface="org.freedesktop.Notifications",
            member="ActionInvoked",
            path="/org/freedesktop/Notifications",
            signature="us",
            body=[42, ACTION_UPDATE_NOW],
        ))
        await asyncio.sleep(0)
        self.assertEqual(seen, [ACTION_UPDATE_NOW])

        # NotificationClosed drops the callback before a late ActionInvoked
        seen2: list[str] = []
        await notifier.notify("t2", "b2", actions=[("go", "Go")], on_action=seen2.append)
        bus.handlers[0](Message(
            message_type=MessageType.SIGNAL,
            interface="org.freedesktop.Notifications",
            member="NotificationClosed",
            path="/org/freedesktop/Notifications",
            signature="uu",
            body=[43, 2],
        ))
        bus.handlers[0](Message(
            message_type=MessageType.SIGNAL,
            interface="org.freedesktop.Notifications",
            member="ActionInvoked",
            path="/org/freedesktop/Notifications",
            signature="us",
            body=[43, "go"],
        ))
        await asyncio.sleep(0)
        self.assertEqual(seen2, [])

        notifier.stop()
        self.assertEqual(bus.handlers, [])

    @linux_only
    async def test_freedesktop_notifier_errors_guards_and_app_name(self) -> None:
        from dbus_fast import Message, MessageType

        from lumitron_host.oslayer.linux.desktop import FreedesktopNotifier
        from lumitron_host.oslayer.linux.session import LinuxBuses

        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "updates_notified.json"
            src = FakeHostSource(UpdateInfo(source="panel", current="0.4.0", version="0.4.1"))
            src.name = "panel"

            # D-Bus ERROR reply -> notify() returns False and version is not persisted
            err_bus = _FakeBus({
                "Notify": lambda _m: SimpleNamespace(message_type=MessageType.ERROR, body=["ServiceUnknown"]),
            })
            buses = LinuxBuses()
            buses.session_bus = err_bus
            fn = FreedesktopNotifier(buses)
            un = UpdateNotifier(fn, state_path=state_path)
            un.register_source(src)
            await un.poll_once("beta")
            self.assertFalse(un.has_notified("panel", "0.4.1"))
            self.assertFalse(state_path.exists())

            # No session bus when actions passed -> returns False and does not persist
            buses.session_bus = None
            await un.poll_once("beta")
            self.assertFalse(un.has_notified("panel", "0.4.1"))

            # Working bus: concurrent notify() adds listener once, app_name distinguishes Lumitron vs LG C6
            next_id = [100]

            async def slow_add_match(_msg):
                await asyncio.sleep(0)
                return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[])

            def ok_notify(_msg):
                next_id[0] += 1
                return SimpleNamespace(message_type=MessageType.METHOD_RETURN, body=[next_id[0]])

            ok_bus = _FakeBus({"AddMatch": slow_add_match, "Notify": ok_notify})
            buses.session_bus = ok_bus
            r1, r2 = await asyncio.gather(
                fn.notify("Lumitron update 1", "b1", actions=[("a", "A")], on_action=lambda _: None),
                fn.notify("Lumitron update 2", "b2", actions=[("a", "A")], on_action=lambda _: None),
            )
            self.assertTrue(r1 and r2)
            self.assertEqual(len(ok_bus.handlers), 1)

            # Action-less Lumitron notification uses app_name "Lumitron"; LG C6 alert keeps "LG C6"
            await fn.notify("Lumitron update could not start", "The panel's main power (its Molex cable) isn't connected, so it can't update")
            await fn.notify("LG C6 Alert", "hello")
            notify_calls = [m for m in ok_bus.calls if m.member == "Notify"]
            self.assertEqual(notify_calls[-2].body[0], "Lumitron")
            self.assertEqual(notify_calls[-1].body[0], "LG C6")

            # Wrong path and bool/non-int nid are safely ignored
            ok_bus.handlers[0](Message(
                message_type=MessageType.SIGNAL,
                interface="org.freedesktop.Notifications",
                member="ActionInvoked",
                path="/wrong/path",
                signature="us",
                body=[101, "a"],
            ))
            ok_bus.handlers[0](SimpleNamespace(
                message_type=MessageType.SIGNAL,
                interface="org.freedesktop.Notifications",
                member="ActionInvoked",
                path="/org/freedesktop/Notifications",
                body=[["unhashable"], "a"],
            ))
            ok_bus.handlers[0](SimpleNamespace(
                message_type=MessageType.SIGNAL,
                interface="org.freedesktop.Notifications",
                member="ActionInvoked",
                path="/org/freedesktop/Notifications",
                body=[True, "a"],
            ))

            # Retry now succeeds and persists
            await un.poll_once("beta")
            self.assertTrue(un.has_notified("panel", "0.4.1"))
            self.assertTrue(state_path.exists())
            fn.stop()


class AwayAndHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.panel = FakeUpdatePanel()
        await self.panel.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    async def asyncTearDown(self) -> None:
        await self.panel.close()
        self.tmp.cleanup()

    async def test_controller_sends_away_flag_and_reacts_to_changes(self) -> None:
        away_flag = [False]
        (self.dir / "lumitron.json").write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
        ctl = LumitronController(
            lambda: Inputs(away=away_flag[0]),
            config_path=self.dir / "lumitron.json",
            state_path=self.dir / "state.json",
            udp_port=self.panel.udp_port,
            tcp_port=self.panel.tcp_port,
        )
        try:
            await ctl.client.open()
            ctl.started = True
            t = time.monotonic()
            await ctl._step(t)
            for _ in range(50):
                if ctl.host:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(ctl.host, "127.0.0.1")
            await ctl._step(t + 0.01)  # initial state + resume
            await ctl._step(t + 0.02)  # post-resume state poll sets _next_poll = now + HEARTBEAT_S
            self.assertGreater(ctl._next_poll, t + 1.0)
            state_cmds = self.panel.cmds("state")
            self.assertTrue(state_cmds)
            self.assertIs(state_cmds[-1].get("away"), False)

            # Flipping away=True sends state(away=True) immediately without waiting for HEARTBEAT_S
            n_before = len(self.panel.cmds("state"))
            away_flag[0] = True
            await ctl._step(t + 0.05)
            self.assertEqual(len(self.panel.cmds("state")), n_before + 1)
            self.assertIs(self.panel.cmds("state")[-1].get("away"), True)

            # Flipping back to away=False sends state(away=False) immediately
            n_before = len(self.panel.cmds("state"))
            away_flag[0] = False
            await ctl._step(t + 0.10)
            self.assertEqual(len(self.panel.cmds("state")), n_before + 1)
            self.assertIs(self.panel.cmds("state")[-1].get("away"), False)
        finally:
            await ctl.stop()

    def test_daemon_is_user_away_on_lock_and_idle(self) -> None:
        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = AppConfig(power=PowerConfig(idle_screen_off_s=300, away_idle_minutes=10))
        d.screen_locked = False
        d.idle_active = False
        d.away_idle = False
        d.away_since = None
        self.assertFalse(d.is_user_away())

        d.screen_locked = True
        self.assertTrue(d.is_user_away())

        d.screen_locked = False
        d.away_idle = True
        self.assertTrue(d.is_user_away())

        # Fallback via idle_active + away_since when away_idle monitor is not driving it
        d.away_idle = False
        d.idle_active = True
        d.away_since = time.monotonic() - 10  # 300 + 10 = 310s < 600s
        self.assertFalse(d.is_user_away())
        d.away_since = time.monotonic() - 310  # 300 + 310 = 610s >= 600s
        self.assertTrue(d.is_user_away())

        # Separate _idle_since avoids double-counting earlier corner_parked time
        d._idle_since = time.monotonic() - 10
        self.assertFalse(d.is_user_away())
        d._idle_since = time.monotonic() - 310
        self.assertTrue(d.is_user_away())

    async def test_away_flip_respects_backoff_on_timeout_and_refused(self) -> None:
        away_flag = [False]
        (self.dir / "lumitron.json").write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
        ctl = LumitronController(
            lambda: Inputs(away=away_flag[0]),
            config_path=self.dir / "lumitron.json",
            state_path=self.dir / "state.json",
            udp_port=self.panel.udp_port,
            tcp_port=self.panel.tcp_port,
        )
        try:
            await ctl.client.open()
            ctl.started = True
            ctl.host = "127.0.0.1"
            t = time.monotonic()
            await ctl._poll("127.0.0.1", t)
            self.assertIs(ctl._away_sent, False)

            # Timeout while away flips: _fails > 0 keeps HEARTBEAT_S backoff instead of retrying every step
            calls = []

            async def fail_request(_host, cmd, *_a, **_kw):
                if cmd == "state":  # other subsystems' requests in the same step don't count
                    calls.append("timeout")
                raise LumitronError("timeout")

            ctl.client.request = fail_request  # type: ignore[method-assign]
            away_flag[0] = True
            await ctl._step(t + 0.1)
            self.assertEqual(ctl._fails, 1)
            self.assertEqual(len(calls), 1)
            self.assertIs(ctl._away_sent, False)
            next_due = ctl._next_poll
            self.assertGreater(next_due, t + 1.0)
            await ctl._step(t + 0.35)
            self.assertEqual(ctl._fails, 1)  # did not reset _next_poll to 0.0
            self.assertEqual(len(calls), 1)
            self.assertEqual(ctl._next_poll, next_due)

            # Refused state (ok: False) does not update _away_sent or trigger a tight retry loop
            async def refused_request(_host, cmd, *_a, **_kw):
                if cmd == "state":
                    calls.append("refused")
                return {"ok": False, "error": "bad token"}

            ctl.client.request = refused_request  # type: ignore[method-assign]
            ctl._fails = 0
            ctl._next_poll = 0.0
            await ctl._step(t + 1.0)
            self.assertEqual(ctl.panel, {})
            self.assertIs(ctl._away_sent, False)
            refused_due = ctl._next_poll
            self.assertGreater(refused_due, t + 1.0)
            await ctl._step(t + 1.25)
            self.assertEqual(ctl._next_poll, refused_due)
            self.assertEqual(calls, ["timeout", "refused"])
        finally:
            await ctl.stop()

    def test_power_config_away_idle_minutes_toml_roundtrip(self) -> None:
        cfg_path = self.dir / "config.toml"
        cfg = AppConfig(config_path=cfg_path, power=PowerConfig(away_idle_minutes=25))
        cfg.save()
        loaded = AppConfig.load(cfg_path)
        self.assertEqual(loaded.power.away_idle_minutes, 25)

        cfg.power.away_idle_minutes = 0
        cfg.save()
        self.assertEqual(AppConfig.load(cfg_path).power.away_idle_minutes, 0)

        cfg_path.write_text("[power]\naway_idle_minutes = -5\n", encoding="utf-8")
        self.assertEqual(AppConfig.load(cfg_path).power.away_idle_minutes, 0)

    async def test_http_update_endpoint_and_state_view(self) -> None:
        self.panel.update_status["reason"] = "rail usb"
        (self.dir / "lumitron.json").write_text(json.dumps({"pc": {"host": "127.0.0.1"}}), encoding="utf-8")
        ctl = LumitronController(
            lambda: Inputs(away=False),
            config_path=self.dir / "lumitron.json",
            state_path=self.dir / "state.json",
            udp_port=self.panel.udp_port,
            tcp_port=self.panel.tcp_port,
        )
        await ctl.client.open()
        ctl.started = True
        ctl.host = "127.0.0.1"
        await ctl._poll("127.0.0.1", time.monotonic())

        d = LGC6Daemon.__new__(LGC6Daemon)
        d.lumitron = ctl
        d.panel_updates = PanelUpdateSource(ctl)
        d.update_notifier = UpdateNotifier(RecordingNotifier(), state_path=self.dir / "notified.json")
        d.update_notifier.register_source(d.panel_updates)
        server = await asyncio.start_server(d._handle_http_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]

        async def http(method: str, path: str, body=None) -> tuple[int, dict]:
            raw = b"" if body is None else json.dumps(body).encode()
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            hdr = "X-Lumitron: test\r\n" if method not in ("GET", "HEAD") else ""
            writer.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n{hdr}Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
            await writer.drain()
            resp = await reader.read()
            writer.close()
            head, _, payload = resp.partition(b"\r\n\r\n")
            return int(head.split()[1]), json.loads(payload or b"{}")

        try:
            code, upd = await http("GET", "/lumitron/update")
            self.assertEqual(code, 200)
            self.assertEqual(upd["state"], "available")
            self.assertEqual(upd["available"], "0.4.1")
            self.assertEqual(upd["reason_text"], "The panel's main power (its Molex cable) isn't connected, so it can't update")

            code, st = await http("GET", "/lumitron/state")
            self.assertEqual(code, 200)
            self.assertEqual(st["update"]["reason_text"], "The panel's main power (its Molex cable) isn't connected, so it can't update")
            self.assertEqual(st["reported"]["update"]["available"], "0.4.1")

            code, res = await http("POST", "/lumitron/update", {"action": "install"})
            self.assertEqual(code, 200)
            self.assertTrue(res["ok"])
            self.assertEqual(res["state"], "checking")
            self.assertIn("panel", d.update_notifier.last_apply)
            self.assertEqual(d.update_notifier.last_apply["panel"].state, "checking")

            code, _ = await http("POST", "/lumitron/update", {"action": "bogus"})
            self.assertEqual(code, 400)

            # The Manager's Stable / Beta switch: saved on the panel, shown at once
            self.assertEqual(upd["channel"], self.panel.channel)
            other = "beta" if self.panel.channel == "stable" else "stable"
            code, res = await http("POST", "/lumitron/update", {"action": "settings", "channel": other})
            self.assertEqual((code, res["ok"]), (200, True))
            self.assertEqual(self.panel.channel, other)
            code, upd = await http("GET", "/lumitron/update")
            self.assertEqual((upd["channel"], upd["available"]), (other, None))
            for bad in ({"action": "settings"}, {"action": "settings", "channel": "nightly"}):
                code, _ = await http("POST", "/lumitron/update", bad)
                self.assertEqual(code, 400)
            self.assertEqual(self.panel.channel, other)

            # Panel offline -> 503 Service Unavailable
            ctl.host = None
            code, off = await http("POST", "/lumitron/update", {"action": "install"})
            self.assertEqual(code, 503)
            self.assertEqual(off["reason"], "offline")
        finally:
            server.close()
            await server.wait_closed()
            await ctl.stop()


if __name__ == "__main__":
    unittest.main()
