"""USB "Set up panel": the raw-REPL helper (panel_usb), the setup flow (panel_setup), the daemon routes and the
CLI parser, against a fake board that speaks MicroPython's raw REPL (fake_board.py)."""

import asyncio
import calendar
import errno
import io
import json
import logging
import os
import stat
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from fake_board import FakeBoard, slot_files  # noqa: E402

from lumitron_host import panel_setup as ps  # noqa: E402
from lumitron_host import panel_usb as pu  # noqa: E402
from lumitron_host.cli import build_parser  # noqa: E402
from lumitron_host.lumitron_client import Pong  # noqa: E402
from lumitron_host.lumitron_config import ConfigStore  # noqa: E402

PASSWORD = "correct horse"
DEVICE = {"name": "panel-02", "profile": "21x32", "status_led": {"pin": 21, "order": "rgb"}, "channel": "beta",
          "auto_update": "notify", "power": {"usb_ma": 400}}
DID = "a1b2c3d4e5f6"


def board(**kw):
    kw.setdefault("files", slot_files(device=dict(DEVICE)))
    return FakeBoard(**kw)


def device_json(b):
    return json.loads(b.fs["/device.json"])


class FakeClient:
    """LumitronClient stand-in: the panel answers BPONG after `appear_after` discover() calls."""

    def __init__(self, token, *, appear_after=1, ip="192.168.1.77", device_id=DID, reply=None):
        self.token, self.calls, self.appear_after = token, 0, appear_after
        self.ip, self.device_id = ip, device_id
        self.reply = reply if reply is not None else {"ok": True, "v": 1}
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        pass

    async def discover(self, cands, sweep=True, wait_s=1.5):
        self.calls += 1
        await asyncio.sleep(0)
        if self.appear_after is not None and self.calls >= self.appear_after:
            return {"10.0.0.5": Pong(11, 16, 1, "otherpanel", 1), self.ip: Pong(21, 31, 7, self.device_id, 1)}
        return {}

    async def request(self, host, cmd, timeout=0.4, tries=3, **args):
        self.requests.append((host, cmd, self.token))
        return self.reply


def factory(**kw):
    made = []

    def mk(token):
        c = FakeClient(token, **kw)
        made.append(c)
        return c

    mk.made = made
    return mk


def quiet(*a):
    pass


class FastSleep(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(pu.time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)
        nb = mock.patch("lumitron_host.discovery.neighbour_ips", lambda: [])
        nb.start()
        self.addCleanup(nb.stop)


class RawReplTests(FastSleep):
    def test_enter_interrupts_the_app_without_soft_reset(self):
        b = board()
        p = pu.Panel.open("/dev/ttyACM0", b)
        self.assertTrue(p.repl.in_raw)
        self.assertNotIn(b"\x04", bytes(b.written))  # Ctrl-D would soft-reset (re-run boot.py)
        p.close()
        self.assertTrue(b.closed)

    def test_raw_paste_flow_control_with_a_small_window(self):
        b = board(window=8)
        p = pu.Panel.open("x", b)
        out = p.repl.exec("print('%s')\n" % ("y" * 500), "long")
        self.assertEqual(out.strip(), "y" * 500)
        self.assertEqual(b.execs[-1], "print('%s')\n" % ("y" * 500))

    def test_plain_raw_fallback(self):
        b = board(raw_paste=False)
        p = pu.Panel.open("x", b)
        self.assertEqual(p.repl.exec("print(6*7)\n", "calc").strip(), "42")

    def test_remote_error_keeps_only_the_last_line(self):
        p = pu.Panel.open("x", board())
        with self.assertRaises(pu.RemoteError) as cm:
            p.repl.exec("raise ValueError('boom')\n", "thing")
        self.assertIn("ValueError: boom", str(cm.exception))
        self.assertNotIn("Traceback", str(cm.exception))

    def test_no_repl_on_the_port(self):
        class Dead:
            in_waiting = 0

            def write(self, d):
                return len(d)

            def read(self, n=1):
                return b""

            def close(self):
                pass

        with mock.patch.object(pu.RawRepl, "_read_until", side_effect=pu.PanelUsbError("timeout")):
            with mock.patch.object(pu.sys, "platform", "linux"):
                with self.assertRaises(pu.PanelUsbError) as cm:
                    pu.Panel.open("COM7", Dead())
                self.assertIn("no MicroPython REPL on COM7", str(cm.exception))
            with mock.patch.object(pu.sys, "platform", "win32"):
                with self.assertRaises(pu.PanelUsbError) as cm:
                    pu.Panel.open("COM7", Dead())
                self.assertIn("no MicroPython REPL on COM7", str(cm.exception))
                self.assertIn("another program", str(cm.exception))
                self.assertNotIn("Thonny", str(cm.exception))
                self.assertNotIn("mpremote", str(cm.exception))

    def test_reset_schedules_a_timer_and_closes(self):
        b = board()
        p = pu.Panel.open("x", b)
        p.reset()
        self.assertTrue(b.reset_scheduled)
        self.assertTrue(b.closed)

    def test_in_waiting_error_becomes_panel_usb_error(self):
        class FlakyBoard(FakeBoard):
            fail_waiting = False

            @property
            def in_waiting(self) -> int:
                if self.fail_waiting:
                    raise OSError("device disconnected")
                return super().in_waiting

        b = FlakyBoard(files=slot_files(device=dict(DEVICE)), window=8)
        p = pu.Panel.open("x", b)
        b.fail_waiting = True
        with self.assertRaises(pu.PanelUsbError):
            p.repl.exec("print('x' * 50)\n", "upload")

    def test_open_retry_by_errno_and_winerror(self):
        class FakeSerialExc(OSError):
            pass

        class WinErr(OSError):
            def __init__(self, winerror, msg="localized error"):
                super().__init__(msg)
                self.winerror = winerror

        # Retries on EBUSY, ENOENT, EAGAIN, winerror 2/5, then succeeds
        ok_transport = board()
        seq = [
            OSError(errno.EBUSY, "busy"),
            OSError(errno.ENOENT, "gone"),
            OSError(errno.EAGAIN, "again"),
            WinErr(2, "Das System kann die angegebene Datei nicht finden"),
            WinErr(5, "Zugriff verweigert"),
            ok_transport,
        ]
        calls = [0]

        def fake_serial(*a, **kw):
            item = seq[calls[0]]
            calls[0] += 1
            if isinstance(item, BaseException):
                raise item
            return item

        fake_mod = SimpleNamespace(Serial=fake_serial, SerialException=FakeSerialExc)
        with mock.patch.object(pu, "_serial", return_value=fake_mod):
            r = pu.RawRepl("/dev/ttyACM0")
        self.assertIs(r.ser, ok_transport)
        self.assertEqual(calls[0], len(seq))

        # Linux EACCES (PermissionError without winerror) does NOT retry
        perm_calls = [0]

        def fail_perm(*a, **kw):
            perm_calls[0] += 1
            raise PermissionError(errno.EACCES, "Permission denied")

        fake_mod_perm = SimpleNamespace(Serial=fail_perm, SerialException=FakeSerialExc)
        with mock.patch.object(pu, "_serial", return_value=fake_mod_perm), \
                mock.patch.object(pu.sys, "platform", "linux"):
            with self.assertRaises(pu.PanelUsbError) as cm:
                pu.RawRepl("/dev/ttyACM0")
        self.assertEqual(perm_calls[0], 1)
        self.assertIn("dialout", str(cm.exception))


class PanelTests(FastSleep):
    def test_info_on_a_slot_board(self):
        b = board(files=slot_files("0.6.0", {"name": "p", "wifi": {"ssid": "Home", "password": PASSWORD},
                                              "control_token": "t" * 22}))
        info = pu.Panel.open("x", b).info()
        self.assertEqual((info["version"], info["slot"], info["device_id"]), ("0.6.0", "a", DID))
        self.assertTrue(info["supports_setup"])
        self.assertEqual(info["wifi_ssid"], "Home")
        self.assertTrue(info["token_set"])
        self.assertIn("/slot_a", b.sys_path)  # put on sys.path when Ctrl-C landed before boot.py did it
        self.assertFalse(info["wifi_connected"])
        self.assertEqual(info["wifi_ip"], "")
        self.assertNotIn(PASSWORD, json.dumps(info))
        self.assertNotIn("t" * 22, json.dumps(info))

    def test_info_reports_wifi_connected_and_ip(self):
        b = board()
        b.net.connected = True
        info = pu.Panel.open("x", b).info()
        self.assertTrue(info["wifi_connected"])
        self.assertEqual(info["wifi_ip"], "192.168.1.77")

    def test_info_legacy_root_install_and_old_firmware(self):
        b = FakeBoard(files={}, supports_setup=False, legacy_secrets={"WIFI_SSID": "Old", "WIFI_PASS": "x"})
        info = pu.Panel.open("x", b).info()
        self.assertEqual(info["version"], "dev")
        self.assertFalse(info["supports_setup"])
        self.assertEqual(info["wifi_ssid"], "Old")
        self.assertTrue(info["legacy_secrets"])

    def test_scan_dedupes_and_sorts(self):
        b = board()
        b.net.visible = [("Home", -70, 3), ("Cafe", -40, 0), ("Home", -55, 3)]
        nets = pu.Panel.open("x", b).scan_wifi()
        self.assertEqual([(n["ssid"], n["rssi"], n["secure"]) for n in nets],
                         [("Cafe", -40, False), ("Home", -55, True)])  # hidden SSID dropped

    def test_wifi_test_outcomes(self):
        p = pu.Panel.open("x", board())
        ok = p.test_wifi("Home", PASSWORD)
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["ip"], "192.168.1.77")
        self.assertEqual(p.test_wifi("Home", "wrong password!")["problem"], "wrong password")
        self.assertEqual(p.test_wifi("Nope", PASSWORD)["problem"], "network not found")

    def test_atomic_write_verifies_and_keeps_bytes(self):
        b = board()
        p = pu.Panel.open("x", b)
        obj = {"a": "é" * 400, "wifi": {"ssid": "Home", "password": PASSWORD}}  # several base64 lines
        p.write_device_json(obj)
        self.assertEqual(device_json(b), obj)
        self.assertNotIn("/device.json.tmp", b.fs)
        self.assertNotIn(PASSWORD.encode(), bytes(b.written))  # only ever base64 on the wire

    def test_torn_write_leaves_the_old_file(self):
        b = board()
        old = b.fs["/device.json"]
        b.corrupt_writes = True
        p = pu.Panel.open("x", b)
        with self.assertRaises(pu.PanelUsbError):
            p.write_device_json({"x": 1})
        self.assertEqual(b.fs["/device.json"], old)
        self.assertNotIn("/device.json.tmp", b.fs)
        self.assertEqual(b.open_files, 0)

    def test_mid_write_error_closes_handle_and_removes_tmp(self):
        b = board(fail_writes=True)
        old = b.fs["/device.json"]
        p = pu.Panel.open("x", b)
        with self.assertRaises(pu.PanelUsbError):
            p.write_device_json({"wifi": {"ssid": "Home", "password": PASSWORD}})
        self.assertEqual(b.fs["/device.json"], old)
        self.assertNotIn("/device.json.tmp", b.fs)
        self.assertEqual(b.open_files, 0)

    def test_read_file_and_sha256_ignore_stray_stdout_lines(self):
        b = board()
        p = pu.Panel.open("x", b)
        real_exec = p.repl.exec

        def noisy_exec(code, label="command", timeout=None):
            return "I (1234) wifi:sta_disconnected\r\n" + real_exec(code, label, timeout)

        with mock.patch.object(p.repl, "exec", side_effect=noisy_exec):
            self.assertEqual(json.loads(p.read_file("/device.json")), DEVICE)
            self.assertIsNone(p.read_file("/missing.json"))
            self.assertEqual(len(p.file_sha256("/device.json")), 64)

    def test_corrupt_device_json_is_refused(self):
        b = board(files={**slot_files(), "/device.json": b"{oops"})
        with self.assertRaises(pu.PanelUsbError):
            pu.Panel.open("x", b).read_device_json()
        self.assertIsNone(pu.Panel.open("x", board(files=slot_files())).read_device_json())


class PortTests(unittest.TestCase):
    def test_find_ports_ranks_espressif_first_and_skips_non_usb(self):
        P = SimpleNamespace
        fake = [P(device="COM10", description="x", vid=0x1A86, pid=1, serial_number=None),
                P(device="COM3", description="ESP", vid=0x303A, pid=0x4001, serial_number="s"),
                P(device="/dev/ttyS0", description="n/a", vid=None, pid=None, serial_number=None),
                P(device="COM2", description="y", vid=0x0403, pid=2, serial_number=None)]
        with mock.patch("serial.tools.list_ports.comports", return_value=fake):
            ports = pu.find_ports()
        self.assertEqual([p.device for p in ports], ["COM3", "COM2", "COM10"])
        self.assertEqual(pu.pick_port(ports).device, "COM3")
        self.assertIsNone(pu.pick_port(ports[1:]))
        self.assertIsNone(pu.pick_port(ports[:1] + ports[:1]))

    def test_open_error_hints(self):
        with mock.patch.object(pu.sys, "platform", "linux"):
            linux_perm = pu.open_error_hint("/dev/ttyACM0", PermissionError(13, "Permission denied"))
            self.assertIn("dialout", linux_perm)
            self.assertIn("uucp", linux_perm)
            linux_busy = pu.open_error_hint("/dev/ttyACM0", OSError(errno.EBUSY, "Device or resource busy"))
            self.assertIn("in use", linux_busy)
            self.assertIn("Thonny", linux_busy)
        with mock.patch.object(pu.sys, "platform", "win32"):
            for err in (OSError("could not open port 'COM3': Access is denied"),
                        PermissionError(13, "Permission denied")):
                hint = pu.open_error_hint("COM3", err)
                self.assertIn("in use", hint)
                self.assertIn("another program", hint)
                self.assertNotIn("Thonny", hint)
                self.assertNotIn("mpremote", hint)
                self.assertNotIn("serial monitor", hint)
                self.assertNotIn("usermod", hint)
                self.assertNotIn("dialout", hint)


class ValueTests(unittest.TestCase):
    def test_merge_keeps_keys_and_reuses_a_valid_token(self):
        new, tok = ps.merge_device_json(dict(DEVICE, control_token="K" * 20), "Home", PASSWORD, (-6, True))
        self.assertEqual(tok, "K" * 20)
        self.assertEqual(new["power"], DEVICE["power"])
        self.assertEqual(new["wifi"], {"ssid": "Home", "password": PASSWORD})
        self.assertEqual(new["tz"], {"offset_hours": -6, "us_dst": True})
        new2, tok2 = ps.merge_device_json({"control_token": "bad"}, None, None, None)
        self.assertTrue(ps.valid_token(tok2))
        self.assertNotIn("wifi", new2)

    def test_check_hardware(self):
        ok, why = ps.check_hardware({"profile": "21x32", "power": {"sense_pin": 4, "usb_total_ma": 650}})
        self.assertEqual((ok, why), ({"profile": "21x32", "power": {"sense_pin": 4, "usb_total_ma": 650}}, ""))
        self.assertIn("at least", ps.check_hardware({"profile": "21x32", "power": {"usb_total_ma": 500}})[1])
        self.assertEqual(ps.check_hardware({"profile": "11x16", "power": {"usb_total_ma": 500}})[1], "")
        self.assertTrue(ps.check_hardware({"profile": "9x9", "power": {"usb_total_ma": 900}})[1])
        self.assertTrue(ps.check_hardware({"profile": "21x32", "power": {"rail_default": "both"}})[1])
        self.assertTrue(ps.check_hardware({"profile": "21x32", "power": {"sense_pin": True}})[1])
        self.assertTrue(ps.check_hardware({"profile": "21x32", "power": {}})[1])
        new, _ = ps.merge_device_json(dict(DEVICE), None, None, None, hardware=ok)
        self.assertEqual(new["power"], {"sense_pin": 4, "usb_total_ma": 650})

    def test_checks(self):
        self.assertIsNone(ps.check_wifi("Home", ""))
        self.assertIsNotNone(ps.check_wifi("Home", "short"))
        self.assertIsNotNone(ps.check_wifi("", PASSWORD))
        self.assertIsNotNone(ps.check_wifi("é" * 17, PASSWORD))  # 34 bytes
        self.assertIsNone(ps.check_tz(5.75, False))
        self.assertIsNotNone(ps.check_tz(True, False))
        self.assertIsNotNone(ps.check_tz(1.1, False))

    def _lt(self, std_h, rule):
        def localtime(ts):
            t = time.gmtime(ts)
            dst = rule(t)
            return SimpleNamespace(tm_isdst=int(dst), tm_gmtoff=int((std_h + dst) * 3600))
        return localtime

    def test_default_tz_us_eu_india(self):
        def us(t):
            start, end = ps._us_switches(t.tm_year)
            ts = calendar.timegm(t)
            return start - 43200 <= ts < end - 43200
        self.assertEqual(ps.default_tz(self._lt(-6, us), now=1.8e9), (-6.0, True))

        def eu(t):  # last Sunday of March .. last Sunday of October (roughly: Mar 28 .. Oct 28)
            return (t.tm_mon, t.tm_mday) >= (3, 28) and (t.tm_mon, t.tm_mday) < (10, 28)
        self.assertEqual(ps.default_tz(self._lt(1, eu), now=1.8e9), (1.0, False))
        self.assertEqual(ps.default_tz(self._lt(5.5, lambda t: False), now=1.8e9), (5.5, False))

    def test_pairing_patch_unpins_a_stale_host(self):
        cfg = {"pc": {"host": "192.168.1.50", "lease_s": 40}, "selection": {"scene": "fire"}}
        new = ps.pairing_patch(cfg, DID, "T" * 22)
        self.assertEqual(new["pc"], {"host": "auto", "lease_s": 40, "device_id": DID, "token": "T" * 22})
        self.assertEqual(new["selection"], cfg["selection"])
        self.assertEqual(cfg["pc"]["host"], "192.168.1.50")  # not mutated

    def test_config_store_is_owner_only(self):
        if os.name != "posix":
            self.skipTest("POSIX modes")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lumitron.json"
            p.write_text("{}")
            os.chmod(p, 0o644)
            ps.save_pairing_file(p, DID, "T" * 22)
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
            self.assertEqual(json.loads(p.read_text())["pc"]["token"], "T" * 22)


class FlowTests(FastSleep):
    def run_setup(self, b, req=None, client=None, timeout=5.0):
        saved = []
        steps = []

        async def save(device_id, token):
            saved.append((device_id, token))

        req = req or ps.SetupRequest("x", "Home", PASSWORD, (-6, True))
        res = asyncio.run(ps.run_setup(req, lambda s, st, d: steps.append((s, st, d)), save, b, timeout,
                                       client or factory()))
        return res, saved, steps

    def test_full_setup(self):
        b = board()
        mk = factory(appear_after=2)
        logs = io.StringIO()
        handler = logging.StreamHandler(logs)
        root = logging.getLogger()
        root.addHandler(handler)
        old = root.level
        root.setLevel(logging.DEBUG)
        try:
            res, saved, steps = self.run_setup(b, client=mk)
        finally:
            root.removeHandler(handler)
            root.setLevel(old)
        self.assertTrue(res.paired)
        self.assertEqual((res.device_id, res.host, res.version), (DID, "192.168.1.77", "0.6.0"))
        dev = device_json(b)
        self.assertEqual(dev["wifi"], {"ssid": "Home", "password": PASSWORD})
        self.assertEqual(dev["profile"], "21x32")
        self.assertEqual(saved, [(DID, dev["control_token"])])
        self.assertEqual(mk.made[0].requests, [("192.168.1.77", "state", dev["control_token"])])
        self.assertTrue(b.reset_scheduled)
        self.assertEqual([s for s, st, _ in steps if st == "done"],
                         ["connect", "check", "wifi", "write", "save", "reboot", "find", "pair"])
        self.assertNotIn(PASSWORD, logs.getvalue() + json.dumps(steps) + repr(res.to_dict()))
        self.assertNotIn(dev["control_token"], logs.getvalue())

    def test_network_not_found_mentions_24ghz(self):
        b = board()
        with self.assertRaises(ps.SetupError) as cm:
            self.run_setup(b, ps.SetupRequest("x", "Nope", PASSWORD, None))
        msg = str(cm.exception)
        self.assertIn("network not found", msg)
        self.assertIn("2.4 GHz", msg)
        self.assertIn("check the name", msg)
        self.assertTrue(b.reset_scheduled)

    def test_wrong_password_writes_nothing_and_resets(self):
        b = board()
        before = b.fs["/device.json"]
        with self.assertRaises(ps.SetupError) as cm:
            self.run_setup(b, ps.SetupRequest("x", "Home", "not the password", None))
        self.assertIn("wrong password", str(cm.exception))
        self.assertEqual(b.fs["/device.json"], before)
        self.assertTrue(b.reset_scheduled)

    def test_the_failing_step_is_marked_failed(self):
        steps = []

        async def save(device_id, token):
            pass

        with self.assertRaises(ps.SetupError):
            asyncio.run(ps.run_setup(ps.SetupRequest("x", "Home", "not the password", None),
                                     lambda *a: steps.append(a), save, board(), 1, factory()))
        self.assertEqual(steps[-1][:2], ("wifi", "failed"))
        self.assertIn("wrong password", steps[-1][2])

    def test_old_firmware_is_refused(self):
        b = board(supports_setup=False)
        with self.assertRaises(ps.SetupError) as cm:
            self.run_setup(b)
        self.assertIn("predates USB setup", str(cm.exception))
        self.assertTrue(b.reset_scheduled)

    def test_timeout_keeps_the_saved_pairing(self):
        b = board()
        res, saved, steps = self.run_setup(b, client=factory(appear_after=None), timeout=0.05)
        self.assertFalse(res.paired)
        self.assertEqual(len(saved), 1)  # saved before the reboot: --pair-only can finish later
        self.assertIn("--pair-only", res.message)
        self.assertIn(("find", "failed", "the panel did not show up on the network"), steps)

    def test_refused_token(self):
        res, _, steps = self.run_setup(board(), client=factory(reply={"ok": False, "error": "bad token"}))
        self.assertFalse(res.paired)
        self.assertIn(("pair", "failed", "bad token"), steps)

    def test_keep_wifi(self):
        b = board()
        res, _, steps = self.run_setup(b, ps.SetupRequest("x", None, None, (5.5, False)))
        self.assertTrue(res.paired)
        self.assertNotIn("wifi", device_json(b))
        self.assertIn(("wifi", "skipped", ""), steps)
        self.assertEqual(b.net.attempts, [])

    def test_save_failure_still_reboots(self):
        b = board()

        async def save(device_id, token):
            raise OSError("disk full")

        with self.assertRaises(ps.SetupError):
            asyncio.run(ps.run_setup(ps.SetupRequest("x", "Home", PASSWORD, None), quiet, save, b, 1, factory()))
        self.assertTrue(b.reset_scheduled)

    def test_probe_resets(self):
        b = board()
        got = ps.probe("x", b)
        self.assertEqual(got["board"]["device_id"], DID)
        self.assertEqual(got["networks"][0]["ssid"], "Home")
        self.assertTrue(b.reset_scheduled)

    def test_probe_reports_paired_status_without_leaking_token(self):
        tok = "T" * 22
        files = slot_files("0.6.0", dict(DEVICE, wifi={"ssid": "Home", "password": PASSWORD}, control_token=tok))
        got_yes = ps.probe("x", board(files=dict(files)), scan=False, current_pairing=(DID, tok))
        self.assertTrue(got_yes["board"]["paired"])
        self.assertNotIn(tok, json.dumps(got_yes))
        got_wrong_tok = ps.probe("x", board(files=dict(files)), scan=False, current_pairing=(DID, "X" * 22))
        self.assertFalse(got_wrong_tok["board"]["paired"])
        got_other_did = ps.probe("x", board(files=dict(files)), scan=False, current_pairing=("other", tok))
        self.assertFalse(got_other_did["board"]["paired"])

    def test_pair_only_skips_unchanged_device_json_write(self):
        tok = "K" * 22
        files = slot_files("0.6.0", dict(DEVICE, wifi={"ssid": "Home", "password": PASSWORD},
                                         tz={"offset_hours": -6, "us_dst": True}, control_token=tok))
        b = board(files=files)
        before = b.fs["/device.json"]
        res, saved, steps = self.run_setup(b, ps.SetupRequest("x"))
        self.assertTrue(res.paired)
        self.assertEqual(saved, [(DID, tok)])
        self.assertEqual(b.fs["/device.json"], before)
        self.assertIn(("wifi", "skipped", ""), steps)
        self.assertIn(("write", "skipped", "settings unchanged"), steps)

    def test_restart_reads_info_then_resets(self):
        b = board()
        got = ps.restart("x", b)
        self.assertEqual(got["board"]["device_id"], DID)
        self.assertIn("reset_cause", got["board"])
        self.assertNotIn("token_set", got["board"])   # only the restart summary, nothing secret-adjacent
        self.assertTrue(b.reset_scheduled)


class RollbackSnippetTests(unittest.TestCase):
    """ROLLBACK_CODE against the real frozen boot layer (firmware/slotboot.py) on a temp filesystem."""

    def run_snippet(self, slots, state):
        import importlib
        import tempfile

        fw = os.path.join(os.path.dirname(__file__), "..", "..", "firmware")
        sys.path.insert(0, fw)
        try:
            slotboot = importlib.import_module("slotboot")
            importlib.reload(slotboot)
        finally:
            sys.path.remove(fw)
        tmp = tempfile.mkdtemp()
        old = slotboot.ROOT
        slotboot.ROOT = tmp + "/"
        try:
            for s, v in slots.items():
                os.makedirs(os.path.join(tmp, "slot_" + s))
                with open(os.path.join(tmp, "slot_" + s, "manifest.json"), "w") as f:   # signed-feed envelope
                    f.write('{"manifest":' + json.dumps({"version": v, "entry": "lumitron_coord"}) + ',"sig":"x"}')
            with open(os.path.join(tmp, "slot.json"), "w") as f:
                json.dump(state, f)
            out = io.StringIO()
            # MicroPython's os.rename replaces an existing file (the atomic slot.json write); Windows' doesn't
            with redirect_stdout(out), mock.patch.object(slotboot.os, "rename", os.replace):
                exec(pu.ROLLBACK_CODE.replace("import json, slotboot", "import json"), {"slotboot": slotboot})
            with open(os.path.join(tmp, "slot.json")) as f:
                return json.loads(out.getvalue().strip().splitlines()[-1]), json.load(f)
        finally:
            slotboot.ROOT = old

    def test_rolls_back_and_holds(self):
        res, st = self.run_snippet({"a": "0.5.0", "b": "0.5.1"},
                                   {"active": "b", "prev": "a", "trials_left": None, "bad": [], "event": None,
                                    "hold": False})
        self.assertEqual(res, {"ok": True, "rolled_back": True, "from": "0.5.1", "to": "0.5.0", "hold": True})
        self.assertEqual((st["active"], st["prev"], st["trials_left"], st["hold"]), ("a", None, None, True))
        self.assertEqual(st["bad"], [])   # a manual recovery doesn't blacklist the version

    def test_no_previous_slot_only_holds(self):
        res, st = self.run_snippet({"a": "0.5.0"}, {"active": "a", "prev": None, "trials_left": 2, "bad": [],
                                                    "event": None, "hold": False})
        self.assertEqual((res["rolled_back"], res["to"]), (False, "0.5.0"))
        self.assertEqual((st["active"], st["trials_left"], st["hold"]), ("a", None, True))


class ServiceTests(FastSleep):
    def test_rollback_endpoint_validation(self):
        s = self.svc(board())

        async def go():
            return (await s.http("POST", "/lumitron/setup/rollback", b"{}", self.H))[0]
        self.assertEqual(asyncio.run(go()), 400)

    def test_restart_endpoint(self):
        b = board()
        s = self.svc(b)

        async def go():
            return (await s.http("POST", "/lumitron/setup/restart", b'{"port": "x"}', self.H),
                    await s.http("POST", "/lumitron/setup/restart", b"{}", self.H),
                    await s.http("GET", "/lumitron/setup/restart", b"", self.H))

        ok, missing, wrong = asyncio.run(go())
        self.assertEqual(ok[0], 200)
        self.assertEqual(ok[1]["board"]["device_id"], DID)
        self.assertTrue(b.reset_scheduled)
        self.assertEqual(missing[0], 400)
        self.assertEqual(wrong[0], 405)

    def test_hard_restart_from_rom_bootloader(self):
        blank = [pu.PortInfo("/dev/ttyACM0", "USB JTAG", 0x303A, 0x1001, None)]
        calls = []
        res = ps.hard_restart(
            "/dev/ttyACM0",
            find_ports=lambda: blank,
            run_hard_reset=lambda p: calls.append(p),
            wait_mp=lambda **_: "/dev/ttyACM0",
        )
        self.assertEqual(calls, ["/dev/ttyACM0"])
        self.assertEqual(res["method"], "esptool")

        with self.assertRaises(pu.PanelUsbError) as ctx:
            ps.hard_restart(
                "/dev/ttyACM0",
                find_ports=lambda: blank,
                run_hard_reset=lambda p: None,
                wait_mp=lambda **_: None,
            )
        self.assertIn("bootloader mode", str(ctx.exception))

    def test_hard_restart_endpoint_and_tray(self):
        b = board()
        s = self.svc(b)
        blank = [pu.PortInfo("COM5", "USB JTAG", 0x303A, 0x1001, None)]

        async def go():
            with mock.patch.object(ps, "hard_restart", return_value={"method": "esptool", "port": "COM5", "board": {}}):
                tray = await s.hard_restart_usb_panel(ports=lambda: blank)
                http = await s.http("POST", "/lumitron/setup/restart", b'{"port": "COM5", "hard": true}', self.H)
            return tray, http

        (ok, msg), (code, body) = asyncio.run(go())
        self.assertTrue(ok)
        self.assertIn("hard-restarted", msg)
        self.assertEqual(code, 200)
        self.assertEqual(body["method"], "esptool")

    H = {"host": "127.0.0.1:49152", "content-type": "application/json", "x-lumitron": "manager"}

    def svc(self, b, **kw):
        saved = []

        async def save(device_id, token):
            saved.append((device_id, token))

        s = ps.SetupService(save, lambda: (DID, "T" * 22), transport_factory=lambda port: b,
                            client_factory=kw.get("client", factory()), find_timeout=kw.get("timeout", 5))
        s.saved = saved
        return s

    def test_refuses_cross_site_requests(self):
        from lumitron_host.daemon import HTTP_STATUS

        self.assertIn(202, HTTP_STATUS)
        self.assertIn(403, HTTP_STATUS)
        s = self.svc(board())
        body = json.dumps({"port": "x"}).encode()

        async def go():
            no_hdr = {k: v for k, v in self.H.items() if k != "x-lumitron"}
            return [
                (await s.http("POST", "/lumitron/setup/probe", body, no_hdr))[0],
                (await s.http("POST", "/lumitron/setup/probe", body, {**self.H, "origin": "http://evil.example"}))[0],
                (await s.http("POST", "/lumitron/setup/probe", body, {**self.H, "content-type": "text/plain"}))[0],
                (await s.http("POST", "/lumitron/setup/probe", body, {**self.H, "host": "evil.example:49152"}))[0],
                (await s.http("GET", "/lumitron/setup/status", b"", {"host": "localhost:49152"}))[0],
                (await s.http("GET", "/lumitron/setup/status", b"", {"host": "LOCALHOST:49152"}))[0],
                (await s.http("GET", "/lumitron/setup/status", b"",
                              {"host": "127.0.0.1:49152", "sec-fetch-site": "cross-site"}))[0],
                (await s.http("GET", "/lumitron/setup/status", b"",
                              {"host": "127.0.0.1:49152", "sec-fetch-site": "same-site"}))[0],
                (await s.http("GET", "/lumitron/setup/status", b"",
                              {"host": "127.0.0.1:49152", "sec-fetch-site": "none"}))[0],
                (await s.http("GET", "/lumitron/setup/status", b"",
                              {"host": "127.0.0.1:49152", "sec-fetch-site": "same-origin"}))[0],
                (await s.http("GET", "/lumitron/setup/nope", b"", self.H))[0],
                (await s.http("GET", "/lumitron/setup/apply", b"", self.H))[0],
            ]
        self.assertEqual(asyncio.run(go()), [403, 403, 403, 403, 200, 200, 403, 403, 200, 200, 404, 405])

    def test_save_pairing_resets_discovery_backoff(self):
        from lumitron_host.lumitron import SWEEP_FIRST_S, LumitronController
        from lumitron_host.lumitron_rules import Inputs

        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "lumitron.json"
            state_path = Path(d) / "lumitron_state.json"
            ctl = LumitronController(lambda: Inputs(), config_path=cfg_path, state_path=state_path)

            async def go():
                ctl._next_poll = 9999.0
                ctl._next_probe = 9999.0
                ctl._next_sweep = 9999.0
                ctl._sweep_every = 300.0
                ctl._kick.clear()
                await ctl.save_pairing(DID, "T" * 22)
                first = (ctl._next_poll, ctl._next_probe, ctl._next_sweep, ctl._sweep_every, ctl._kick.is_set())
                # Second identical call (no file diff) still resets backoff and kicks
                ctl._next_poll = 9999.0
                ctl._next_probe = 9999.0
                ctl._next_sweep = 9999.0
                ctl._sweep_every = 300.0
                ctl._kick.clear()
                await ctl.save_pairing(DID, "T" * 22)
                second = (ctl._next_poll, ctl._next_probe, ctl._next_sweep, ctl._sweep_every, ctl._kick.is_set())
                return first, second

            first, second = asyncio.run(go())
            self.assertEqual(first, (0.0, 0.0, 0.0, SWEEP_FIRST_S, True))
            self.assertEqual(second, (0.0, 0.0, 0.0, SWEEP_FIRST_S, True))
            self.assertEqual((ctl.pc.device_id, ctl.pc.token), (DID, "T" * 22))

    def test_daemon_shutdown_cancels_setup_task(self):
        from lumitron_host.daemon import LGC6Daemon

        async def go():
            cancelled = []

            async def long_job():
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    cancelled.append(True)
                    raise

            task = asyncio.create_task(long_job())
            await asyncio.sleep(0)

            d = object.__new__(LGC6Daemon)
            d.lumitron = SimpleNamespace(started=False, suspended=False, stop=mock.AsyncMock())
            d.mouse_tracker = SimpleNamespace(stop=mock.AsyncMock())
            d.screen_mirror = SimpleNamespace(shutdown=mock.AsyncMock())
            d._idle_monitor = None
            d._idle_task = None
            d._lock_timer_task = None
            d._cancel_standby_wake_watch = lambda: None
            d._cancel_manual_off_wake_watch = lambda: None
            d._http_server = None
            d._setup_svc = SimpleNamespace(_task=task)
            d._hide_corner_popup = mock.AsyncMock()
            d.display_mgr = SimpleNamespace(restore=mock.AsyncMock())
            d.inhibitor = None
            d.cfg = SimpleNamespace(power=SimpleNamespace(power_off_on_shutdown=False))
            d._tv_conn_task = None
            d._tv = None
            d.display = SimpleNamespace(close=mock.AsyncMock())
            d._release_sleep_delay_lock = lambda: None
            d._release_shutdown_delay_lock = lambda: None
            d.power = None
            d.lock_monitor = None
            d.notifier = SimpleNamespace()
            d.os = SimpleNamespace(close=mock.AsyncMock())

            await d.shutdown()
            return task.cancelled(), cancelled

        was_cancelled, flags = asyncio.run(go())
        self.assertTrue(was_cancelled)
        self.assertEqual(flags, [True])

    def test_apply_job_and_status_without_secrets(self):
        b = board()
        s = self.svc(b)
        body = json.dumps({"port": "x", "ssid": "Home", "password": PASSWORD, "tz_offset": -5, "us_dst": True})

        async def go():
            code, st = await s.http("POST", "/lumitron/setup/apply", body.encode(), self.H)
            busy = (await s.http("POST", "/lumitron/setup/probe", b'{"port": "x"}', self.H))[0]
            await s._task
            return code, busy, (await s.http("GET", "/lumitron/setup/status", b"", self.H))[1]

        code, busy, st = asyncio.run(go())
        self.assertEqual((code, busy), (202, 409))
        self.assertEqual(st["state"], "done", st)
        self.assertTrue(st["result"]["paired"])
        self.assertNotIn(PASSWORD, json.dumps(st))
        self.assertEqual(device_json(b)["tz"], {"offset_hours": -5, "us_dst": True})
        self.assertEqual(s.saved[0][0], DID)

    def test_apply_writes_hardware(self):
        b = board()
        s = self.svc(b)
        hw = {"profile": "21x32", "power": {"sense_pin": 4, "usb_total_ma": 650}}
        body = json.dumps({"port": "x", "tz_offset": -6, "us_dst": True, "hardware": hw})

        async def go():
            code, _ = await s.http("POST", "/lumitron/setup/apply", body.encode(), self.H)
            await s._task
            return code, s.status()

        code, st = asyncio.run(go())
        self.assertEqual((code, st["state"]), (202, "done"), st)
        d = device_json(b)
        self.assertEqual(d["power"], {"sense_pin": 4, "usb_total_ma": 650})   # replaces the old power section
        self.assertEqual(d["profile"], "21x32")
        self.assertEqual(d["name"], "panel-02")                                # other keys kept

    def test_probe_offers_hardware_presets(self):
        got = ps.probe("x", board(), scan=False)
        ids = [p["id"] for p in got["hardware"]["presets"]]
        self.assertIn("box-a", ids)
        for p in got["hardware"]["presets"]:
            self.assertEqual(ps.check_hardware({"profile": "21x32", "power": p["power"]})[1], "", p["id"])

    def test_apply_validation(self):
        s = self.svc(board())
        hw = lambda p: {"port": "x", "hardware": {"profile": "21x32", "power": p}}  # noqa: E731

        async def go(d):
            return await s.http("POST", "/lumitron/setup/apply", json.dumps(d).encode(), self.H)
        self.assertEqual(asyncio.run(go({"ssid": "Home"}))[0], 400)
        self.assertEqual(asyncio.run(go({"port": "x", "ssid": "Home", "password": "short"}))[0], 400)
        self.assertEqual(asyncio.run(go({"port": "x", "tz_offset": 99}))[0], 400)
        self.assertEqual(asyncio.run(go(hw({"usb_total_ma": 500})))[0], 400)   # 21x32 blanks at 500 mA
        self.assertEqual(asyncio.run(go(hw({"sense_pin": 1})))[0], 400)        # GP1 drives the LEDs
        self.assertEqual(asyncio.run(go(hw({"bogus": 1})))[0], 400)

    def test_failed_job_reports_error(self):
        s = self.svc(board(supports_setup=False))

        async def go():
            await s.http("POST", "/lumitron/setup/apply", b'{"port": "x"}', self.H)
            await s._task
            return s.status()
        st = asyncio.run(go())
        self.assertEqual(st["state"], "failed")
        self.assertIn("predates", st["error"])

    def test_pair_only_route(self):
        s = self.svc(board())

        async def go():
            code, _ = await s.http("POST", "/lumitron/setup/pair", b"{}", self.H)
            await s._task
            return code, s.status()
        code, st = asyncio.run(go())
        self.assertEqual(code, 202)
        self.assertEqual(st["state"], "done")

    def test_apply_timeout_uses_gui_hint(self):
        s = self.svc(board(), client=factory(appear_after=None), timeout=0.05)

        async def go():
            await s.http("POST", "/lumitron/setup/apply", b'{"port": "x"}', self.H)
            await s._task
            return s.status()

        with mock.patch.object(ps.sys, "platform", "win32"):
            st = asyncio.run(go())
        self.assertEqual(st["state"], "failed")
        self.assertNotIn("--pair-only", st["error"])
        self.assertIn("Windows Firewall", st["error"])
        self.assertIn("Private networks", st["error"])
        self.assertIn("guest network", st["error"])
        self.assertIn("Look for the panel again", st["error"])

    def test_restart_usb_error_suggests_power_cycle(self):
        s = self.svc(board())
        esp = [pu.PortInfo("COM5", "ESP", 0x303A, 0x4001, None)]

        async def go():
            with mock.patch.object(ps, "restart", side_effect=pu.PanelUsbError("timed out")):
                tray = await s.restart_usb_panel(ports=lambda: esp)
                http = await s.http("POST", "/lumitron/setup/restart", b'{"port": "COM5"}', self.H)
            return tray, http

        (ok, tray_msg), (code, http_body) = asyncio.run(go())
        self.assertFalse(ok)
        self.assertEqual(code, 502)
        for msg in (tray_msg, http_body["error"]):
            self.assertIn("shut the pc down", msg.lower())
            self.assertIn("10 seconds", msg)
            self.assertNotIn("restart the PC", msg)


class CliTests(unittest.TestCase):
    def test_parser(self):
        a = build_parser().parse_args(["setup", "--port", "COM5", "--ssid", "Home", "--tz-offset", "-5",
                                       "--us-dst"])
        self.assertEqual((a.command, a.port, a.ssid, a.tz_offset, a.us_dst), ("setup", "COM5", "Home", -5.0, True))
        self.assertIsNone(build_parser().parse_args(["setup"]).us_dst)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_parser().parse_args(["setup", "--tz-offset", "1.1"])
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_parser().parse_args(["setup", "--password", "x"])  # never an argument

    def test_list_ports(self):
        from lumitron_host import setup_cmd

        args = build_parser().parse_args(["setup", "--list-ports"])
        out = io.StringIO()
        with mock.patch.object(pu, "find_ports", return_value=[pu.PortInfo("COM3", "ESP", 0x303A, 1, None)]), \
                redirect_stdout(out):
            self.assertEqual(setup_cmd.run(None, args), 0)
        self.assertIn("COM3", out.getvalue())

    def test_corrupt_board_tz_falls_back_to_default(self):
        from lumitron_host import setup_cmd

        args = build_parser().parse_args(["setup", "--port", "COM5", "--keep-wifi"])
        seen_tz = []

        async def fake_run_setup(req, progress, save, find_timeout=None):
            seen_tz.append(req.tz)
            return ps.SetupResult(DID, "0.6.0", "192.168.1.77", True, "ok")

        bad_info = {"device_id": DID, "version": "0.6.0", "micropython": "1.29.0", "supports_setup": True,
                    "wifi_ssid": "Home", "tz": {"offset_hours": "bad", "us_dst": True}}
        with mock.patch.object(ps, "probe", return_value={"board": bad_info, "networks": []}), \
                mock.patch.object(ps, "default_tz", return_value=(-6.0, True)), \
                mock.patch.object(ps, "run_setup", side_effect=fake_run_setup), \
                mock.patch.object(sys.stdin, "isatty", return_value=False), \
                redirect_stdout(io.StringIO()):
            rc = setup_cmd.run(None, args)
        self.assertEqual(rc, 0)
        self.assertEqual(seen_tz, [(-6.0, True)])

    def test_cli_offers_to_keep_existing_wifi_and_pair(self):
        from lumitron_host import setup_cmd

        args = build_parser().parse_args(["setup", "--port", "COM5", "--tz-offset", "-6", "--us-dst"])
        seen = []

        async def fake_run_setup(req, progress, save, find_timeout=None):
            seen.append((req.ssid, req.password))
            return ps.SetupResult(DID, "0.6.0", "192.168.1.77", True, "ok")

        info = {"device_id": DID, "version": "0.6.0", "micropython": "1.29.0", "supports_setup": True,
                "wifi_ssid": "Home", "wifi_connected": True, "wifi_ip": "192.168.1.77"}
        with mock.patch.object(ps, "probe", return_value={"board": info, "networks": []}), \
                mock.patch.object(setup_cmd, "_ask", return_value="yes"), \
                mock.patch("getpass.getpass", side_effect=AssertionError("should not ask for password")), \
                mock.patch.object(ps, "run_setup", side_effect=fake_run_setup), \
                mock.patch.object(sys.stdin, "isatty", return_value=True), \
                redirect_stdout(io.StringIO()):
            rc = setup_cmd.run(None, args)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [(None, None)])


if __name__ == "__main__":
    unittest.main()
