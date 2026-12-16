"""DDC/CI backend (wave D2): EDID, DDC packets, i2c transport, enumeration, profiles, selection, worker, dimmer.

No real i2c / Dxva2: transports are fakes, sysfs is a temp tree, the Windows paths are exercised through their pure
helpers (struct sizes, device-path parsing, target pairing, identity fallback).
"""

from __future__ import annotations

import asyncio
import ctypes
import errno
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host.config import AppConfig, DisplayConfig
from lumitron_host.displays import Capability, available_backends, create_display
from lumitron_host.displays import profile as profile_mod
from lumitron_host.displays.ddc_dimmer import DisplayBrightnessDimmer, wrap_dimmer
from lumitron_host.displays.ddc_enum import (
    BusBusy,
    DDCMonitor,
    DDCProtocolError,
    I2CTransport,
    MonitorControlTransport,
    WinTarget,
    build_get_request,
    build_set_request,
    linux_monitors,
    open_windows_transport,
    pair_windows_targets,
    parse_get_reply,
    registry_key_from_device_path,
    win_structs,
    windows_identity,
    wstr,
)
from lumitron_host.displays.ddcci import (
    DDCCIDisplay,
    DDCError,
    DDCWorker,
    WorkerStopped,
    brightness_enabled,
    create_ddcci_display,
    desktop_owns_ddc,
    parse_selector,
    report_lines,
    select_monitor,
    selector_for,
)
from lumitron_host.displays.edid import EDIDError, mask_serial, parse_edid
from lumitron_host.displays.none import NoneDisplay
from lumitron_host.displays.profile import (
    DDCTiming,
    DisplayProfile,
    EDIDInfo,
    ProfileError,
    VCPRange,
    find_profile,
    parse_profile,
    resolve_profile,
    shipped_profiles,
    user_profiles,
)
from lumitron_host.oslayer.null import NullDimmer

FAST = DDCTiming(min_interval_ms=0, ack_delay_ms=0, retries=2, retry_delay_ms=0, debounce_ms=0)


def make_edid(mfg: str = "HPN", product: int = 0x3699, name: str = "OMEN 27q", serial: str = "",
              binary_serial: int = 0, junk: bytes = b" " * 12) -> bytes:
    data = bytearray(128)
    data[0:8] = bytes((0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00))
    word = sum((ord(c) - 64) << shift for c, shift in zip(mfg, (10, 5, 0), strict=True))
    data[8], data[9] = word >> 8, word & 0xFF
    data[10], data[11] = product & 0xFF, product >> 8
    data[12:16] = binary_serial.to_bytes(4, "little")
    data[54:57] = b"\x01\x1d\x00"  # a detailed timing descriptor, must be skipped

    def text(off: int, tag: int, s: str) -> None:
        data[off:off + 5] = bytes((0, 0, 0, tag, 0))
        body = (s.encode() + b"\x0a" + junk)[:13]
        data[off + 5:off + 5 + len(body)] = body

    if name:
        text(72, 0xFC, name)
    if serial:
        text(90, 0xFF, serial)
    return bytes(data)


def reply(code: int, cur: int, mx: int, *, result: int = 0, seed: int = 0x50) -> bytes:
    body = bytes((0x6E, 0x88, 0x02, result, code, 0x00, mx >> 8, mx & 0xFF, cur >> 8, cur & 0xFF))
    chk = seed
    for b in body:
        chk ^= b
    return body + bytes((chk,))


def cfg(backend: str = "ddcci", monitor: str = "", profile: str = "", ddc_brightness: str = "on") -> AppConfig:
    c = AppConfig(config_path=Path("/nonexistent/config.toml"))
    c.display = DisplayConfig(backend=backend, monitor=monitor, profile=profile, ddc_brightness=ddc_brightness)
    return c


class FakeTransport:
    """Records VCP traffic; holds a value per code; optional failure script."""

    def __init__(self, values: dict[int, int] | None = None, maximum: int = 100, fail: list[Exception] | None = None,
                 clamp_min: int = 0, replies: list[tuple[int, int]] | None = None) -> None:
        self.values = dict(values or {0x10: 60})
        self.maximum = maximum
        self.fail = list(fail or [])
        self.clamp_min = clamp_min
        self.replies = list(replies or [])
        self.ops: list[tuple] = []
        self.threads: set[int] = set()
        self.closed = 0
        self.gate: threading.Event | None = None
        self.entered = threading.Event()

    def _step(self) -> None:
        self.threads.add(threading.get_ident())
        self.entered.set()
        if self.gate is not None:
            self.gate.wait(2)
        if self.fail:
            raise self.fail.pop(0)

    def get_vcp(self, code: int) -> tuple[int, int]:
        self._step()
        self.ops.append(("get", code))
        if self.replies:
            return self.replies.pop(0)
        return self.values.get(code, 0), self.maximum

    def set_vcp(self, code: int, value: int) -> None:
        self._step()
        self.ops.append(("set", code, value))
        self.values[code] = max(value, self.clamp_min)

    def close(self) -> None:
        self.threads.add(threading.get_ident())
        self.closed += 1


def monitor(transport: FakeTransport | None = None, **edid: object) -> DDCMonitor:
    t = transport or FakeTransport()
    fields = {"manufacturer": "DEL", "model": "U2720Q", "connector": "card0-DP-1", "bus_id": "/dev/i2c-4"}
    fields.update(edid)
    return DDCMonitor(edid=EDIDInfo(**fields), opener=lambda: t)


class IsolatedProfiles(unittest.TestCase):
    """Never read the real ~/.config/lumitron/displays."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.user_dir = Path(self._tmp.name)
        patcher = mock.patch.object(profile_mod, "USER_PROFILE_DIR", self.user_dir)
        patcher.start()
        self.addCleanup(patcher.stop)


# --------------------------------------------------------------------------- EDID


class EDIDTests(unittest.TestCase):
    def test_identity(self):
        e = parse_edid(make_edid(serial="CNK1234XYZ"))
        self.assertEqual((e.manufacturer, e.product_code, e.model, e.serial), ("HPN", 0x3699, "OMEN 27q", "CNK1234XYZ"))

    def test_junk_after_terminator_and_nul(self):
        e = parse_edid(make_edid(name="OMEN", junk=b"\x00GARBAGE!!"))
        self.assertEqual(e.model, "OMEN")
        e = parse_edid(make_edid(name="", serial="AB\x00CD"))
        self.assertEqual(e.serial, "AB")

    def test_binary_serial_fallback_and_dummies(self):
        self.assertEqual(parse_edid(make_edid(binary_serial=123456)).serial, "123456")
        for dummy in (0, 0x01010101):
            self.assertEqual(parse_edid(make_edid(binary_serial=dummy)).serial, "")
        self.assertEqual(parse_edid(make_edid(serial="S1", binary_serial=99)).serial, "S1")  # string wins

    def test_rejects_garbage(self):
        with self.assertRaises(EDIDError):
            parse_edid(b"\x00" * 128)
        with self.assertRaises(EDIDError):
            parse_edid(make_edid()[:100])

    def test_invalid_pnp_is_empty(self):
        data = bytearray(make_edid())
        data[8] = data[9] = 0
        self.assertEqual(parse_edid(bytes(data)).manufacturer, "")

    def test_mask_serial(self):
        self.assertEqual(mask_serial("CNK1234XYZ"), "*******XYZ")
        self.assertEqual(mask_serial("ABC"), "***")
        self.assertEqual(mask_serial(""), "")


# --------------------------------------------------------------------------- DDC/CI packets + i2c


class PacketTests(unittest.TestCase):
    def test_requests(self):
        self.assertEqual(build_get_request(0x10).hex(), "51820110ac")  # the canonical brightness query
        req = build_set_request(0x10, 0x0132)
        self.assertEqual(req[:6].hex(), "518403100132")
        chk = 0x6E
        for b in req[:6]:
            chk ^= b
        self.assertEqual(req[6], chk)

    def test_reply(self):
        self.assertEqual(parse_get_reply(reply(0x10, 42, 100), 0x10), (42, 100))
        self.assertEqual(parse_get_reply(reply(0x10, 300, 600, seed=0), 0x10), (300, 600))  # unseeded checksum

    def test_bad_replies(self):
        cases = {
            "null": bytes((0x6E, 0x80, 0xBE)),
            "checksum": reply(0x10, 1, 2)[:-1] + b"\x00",
            "unsupported": reply(0x10, 0, 0, result=1),
            "wrong code": reply(0x12, 1, 100),
            "short": b"\x6e",
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(DDCProtocolError):
                parse_get_reply(data, 0x10)


class FakeOS:
    def __init__(self, read_data: bytes = b"") -> None:
        self.log: list[str] = []
        self.read_data = read_data

    def open(self, path, flags):
        self.log.append(f"open {path}")
        return 7

    def write(self, fd, data):
        self.log.append(f"write {bytes(data).hex()}")
        return len(data)

    def read(self, fd, n):
        self.log.append(f"read {n}")
        return self.read_data

    def close(self, fd):
        self.log.append("close")


class FakeFcntl:
    LOCK_EX, LOCK_NB, LOCK_UN = 2, 4, 8

    def __init__(self, log: list[str], busy: int = 0) -> None:
        self.log = log
        self.busy = busy

    def flock(self, fd, op):
        if self.busy:
            self.busy -= 1
            raise OSError(errno.EWOULDBLOCK, "busy")
        self.log.append("flock")

    def ioctl(self, fd, req, arg):
        self.log.append(f"ioctl {req:#x} {arg:#x}")


class I2CTransportTests(unittest.TestCase):
    def make(self, busy: int = 0, data: bytes = b"", lock_wait_s: float = 1.0):
        fos = FakeOS(data)
        fcntl = FakeFcntl(fos.log, busy)
        clock = [0.0]

        def sleep(s):
            fos.log.append(f"sleep {s:.2f}")
            clock[0] += s

        t = I2CTransport(5, lock_wait_s, os_mod=fos, fcntl_mod=fcntl, sleep=sleep, clock=lambda: clock[0])
        return t, fos.log

    def test_get_locks_before_talking_and_closes(self):
        t, log = self.make(data=reply(0x10, 70, 100))
        self.assertEqual(t.get_vcp(0x10), (70, 100))
        self.assertEqual(log, ["open /dev/i2c-5", "flock", "ioctl 0x703 0x37", "write 51820110ac", "sleep 0.04",
                               "read 11", "close"])

    def test_set_settles_under_lock(self):
        t, log = self.make()
        t.set_vcp(0x10, 30)
        self.assertEqual(log[:3], ["open /dev/i2c-5", "flock", "ioctl 0x703 0x37"])
        self.assertEqual(log[-2:], ["sleep 0.05", "close"])

    def test_busy_lock_waits_then_gives_up(self):
        t, log = self.make(busy=2, data=reply(0x10, 1, 100))
        self.assertEqual(t.get_vcp(0x10), (1, 100))  # got the lock on the third try
        t, log = self.make(busy=1000, lock_wait_s=0.3)
        with self.assertRaises(BusBusy):
            t.get_vcp(0x10)
        self.assertEqual(log[-1], "close")
        self.assertNotIn("write 51820110ac", log)


# --------------------------------------------------------------------------- enumeration


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux sysfs layout (symlinks resolve differently on Windows)")
class LinuxEnumTests(unittest.TestCase):
    def test_sysfs_walk(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "drm"
            (Path(tmp) / "i2c-7").mkdir()

            def conn(name: str, status: str = "connected", edid: bytes = make_edid(serial="SER123"),
                     ddc: str | None = "i2c-7") -> None:
                d = root / name
                d.mkdir(parents=True)
                (d / "status").write_text(status + "\n")
                (d / "edid").write_bytes(edid)
                if ddc:
                    try:
                        os.symlink(Path(tmp) / ddc, d / "ddc")
                    except OSError as e:  # Windows without Developer Mode / elevation
                        self.skipTest(f"symlinks unavailable: {e}")

            conn("card1-DP-1")
            conn("card1-DP-2", status="disconnected")
            conn("card1-HDMI-A-1", edid=b"")
            conn("card1-eDP-1", ddc=None)
            (root / "card1").mkdir()  # the card itself, not a connector
            mons = linux_monitors(root)
        self.assertEqual(len(mons), 1)
        e = mons[0].edid
        self.assertEqual((e.manufacturer, e.model, e.serial, e.connector, e.bus_id),
                         ("HPN", "OMEN 27q", "SER123", "card1-DP-1", "/dev/i2c-7"))


class WindowsHelperTests(unittest.TestCase):
    def test_struct_sizes_match_msdn(self):
        sizes = {k: ctypes.sizeof(v) for k, v in win_structs().items()}
        self.assertEqual(sizes["PathInfo"], 72)  # DISPLAYCONFIG_PATH_INFO
        self.assertEqual(sizes["ModeInfo"], 64)  # DISPLAYCONFIG_MODE_INFO
        self.assertEqual(sizes["Header"], 20)  # DISPLAYCONFIG_DEVICE_INFO_HEADER
        self.assertEqual(sizes["SourceName"], 84)  # DISPLAYCONFIG_SOURCE_DEVICE_NAME
        self.assertEqual(sizes["TargetName"], 420)  # DISPLAYCONFIG_TARGET_DEVICE_NAME
        self.assertEqual(sizes["MonitorInfoEx"], 104)  # MONITORINFOEXW
        self.assertEqual(sizes["PhysicalMonitor"], 8 + 256)  # PHYSICAL_MONITOR (64-bit)

    def test_wstr(self):
        arr = (ctypes.c_uint16 * 8)(*[ord(c) for c in "\\\\.\\D1"], 0, 0)
        self.assertEqual(wstr(arr), "\\\\.\\D1")

    def test_registry_key(self):
        guid = "{e6f07b5f-ee97-4a90-b076-33f57bf4eaa7}"
        self.assertEqual(registry_key_from_device_path(rf"\\?\DISPLAY#HPN3699#5&1a2b&0&UID4352#{guid}"),
                         r"SYSTEM\CurrentControlSet\Enum\DISPLAY\HPN3699\5&1a2b&0&UID4352")
        self.assertEqual(registry_key_from_device_path(rf"\\?\SWD#MSIDD#1&2#{guid}"),
                         r"SYSTEM\CurrentControlSet\Enum\SWD\MSIDD\1&2")
        for bad in ("", r"\\?\DISPLAY#HPN3699", rf"\\?\DISPLAY##x#{guid}", "garbage"):
            self.assertIsNone(registry_key_from_device_path(bad), bad)

    def test_pairing(self):
        a = WinTarget(r"\\.\DISPLAY1", "pa", "A", 0, 0)
        b1 = WinTarget(r"\\.\DISPLAY2", "pb1", "B1", 0, 0)
        b2 = WinTarget(r"\\.\DISPLAY2", "pb2", "B2", 0, 0)
        phys = {r"\\.\DISPLAY1": [(1, "a"), (9, "extra")], r"\\.\DISPLAY2": [(2, "b1"), (3, "b2")]}
        pairs = pair_windows_targets([a, b1, b2], phys)
        self.assertEqual([(t.device_path, h, amb) for t, h, _d, amb in pairs],
                         [("pa", 1, True), ("pb1", 2, True), ("pb2", 3, True)])
        self.assertEqual(phys, {r"\\.\DISPLAY1": [(9, "extra")], r"\\.\DISPLAY2": []})  # leftovers to destroy
        single = pair_windows_targets([a], {r"\\.\DISPLAY1": [(1, "a")]})
        self.assertFalse(single[0][3])

    def test_identity_from_registry_edid_or_target_ids(self):
        t = WinTarget(r"\\.\DISPLAY3", "path", "HP OMEN", manufacturer_id=0x0E22, product_code=0x3699,
                      output_technology=10, connector_instance=1, flags=0x4)
        e = windows_identity(t, make_edid(serial="X1"))
        self.assertEqual((e.manufacturer, e.model, e.serial, e.connector), ("HPN", "OMEN 27q", "X1", "DP-1"))
        # registry EDID unreadable: ids from TARGET_NAME (EDID bytes 0x22 0x0E = "HPN", byte 8 in the low byte)
        e = windows_identity(t, b"")
        self.assertEqual((e.manufacturer, e.product_code, e.model), ("HPN", 0x3699, "HP OMEN"))
        e = windows_identity(WinTarget("g", "p", "X", 0x0E22, 0x3699, 5, 2, flags=0), b"")
        self.assertEqual((e.manufacturer, e.product_code, e.connector), ("", None, "HDMI-2"))  # ids not valid

    def test_monitor_control_transport_close_destroys_once(self):
        events: list[str] = []

        class FakeVCP:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                events.append("enter")
                return self

            def __exit__(self, *_a):
                events.append("exit")

            def get_vcp_feature(self, code):
                return 40, 100

            def set_vcp_feature(self, code, value):
                events.append(f"set {code:#x}={value}")

        destroyed: list[object] = []
        vcp = FakeVCP(handle=0)  # HANDLE(0) is a valid Windows physical monitor handle
        t = MonitorControlTransport(vcp, destroy=destroyed.append)
        self.assertEqual(t.get_vcp(0x10), (40, 100))
        t.set_vcp(0x10, 50)
        t.close()
        t.close()  # idempotent
        self.assertEqual(events, ["enter", "set 0x10=50", "exit"])
        self.assertEqual(destroyed, [0])
        self.assertIsNone(t._vcp)

    def test_open_windows_transport_cleanup_on_errors_and_success(self):
        phys = {r"\\.\DISPLAY1": [(0, "a"), (1, "extra")], r"\\.\DISPLAY2": [(2, "b")]}
        targets = [WinTarget(r"\\.\DISPLAY1", "pa", "A", 0, 0)]

        # 1. Pairing raises -> every physical handle is destroyed
        destroyed: list[object] = []

        def boom_pair(_ts, _p):
            raise RuntimeError("pair boom")

        with self.assertRaises(RuntimeError):
            open_windows_transport(
                "pa",
                get_physical=lambda: {k: list(v) for k, v in phys.items()},
                get_targets=lambda: list(targets),
                make_transport=lambda h, d, destroy_one: None,
                destroy=destroyed.extend,
                pair=boom_pair,
            )
        self.assertEqual(destroyed, [0, 1, 2])

        # 2. Transport construction raises -> kept handle AND leftovers are all destroyed
        destroyed.clear()

        def boom_vcp(_h, _d, _destroy_one):
            raise RuntimeError("vcp boom")

        with self.assertRaises(RuntimeError):
            open_windows_transport(
                "pa",
                get_physical=lambda: {k: list(v) for k, v in phys.items()},
                get_targets=lambda: list(targets),
                make_transport=boom_vcp,
                destroy=destroyed.extend,
            )
        self.assertEqual(destroyed, [0, 1, 2])

        # 3. Success -> leftovers destroyed immediately, kept handle destroyed on close()
        destroyed.clear()
        created: list[tuple[object, str]] = []

        class FakeVCP:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                pass

        def make_t(handle, desc, destroy_one):
            created.append((handle, desc))
            return MonitorControlTransport(FakeVCP(handle), handle=handle, destroy=destroy_one)

        transport = open_windows_transport(
            "pa",
            get_physical=lambda: {k: list(v) for k, v in phys.items()},
            get_targets=lambda: list(targets),
            make_transport=make_t,
            destroy=destroyed.extend,
        )
        self.assertEqual(created, [(0, "a")])
        self.assertEqual(destroyed, [1, 2])
        transport.close()
        self.assertEqual(destroyed, [1, 2, 0])


# --------------------------------------------------------------------------- profiles


class ProfileTests(IsolatedProfiles):
    def test_shipped(self):
        names = {p.name: p for p in shipped_profiles()}
        omen = names["HP HyperX OMEN OLED 27q"]
        self.assertTrue(omen.draft)
        self.assertIn("Unprobed", omen.notes)
        self.assertEqual(omen.capabilities, frozenset({Capability.BRIGHTNESS}))
        self.assertTrue(omen.source.startswith("shipped:"))
        self.assertFalse(names["Generic DDC/CI"].draft)

    def test_glob_match(self):
        p = parse_profile({"name": "x", "match": {"manufacturer": "HPN", "model": "*OMEN*27q*"}})
        self.assertTrue(p.match.matches(EDIDInfo(manufacturer="hpn", model="HP OMEN 27q")))
        self.assertFalse(p.match.matches(EDIDInfo(manufacturer="HPN", model="OMEN 32")))
        self.assertEqual(p.match.specificity, 2)
        self.assertEqual(parse_profile({"name": "y", "match": {"model": "*? "}}).match.specificity, 0)
        prefix = parse_profile({"name": "z", "match": {"model": "OMEN*"}})  # the old trailing-* meaning still holds
        self.assertTrue(prefix.match.matches(EDIDInfo(model="omen 27qs")))

    def test_draft_must_be_bool(self):
        with self.assertRaises(ProfileError):
            parse_profile({"name": "x", "draft": "yes"})

    def test_resolution_order(self):
        omen_edid = EDIDInfo(manufacturer="HPN", model="OMEN 27q")
        self.assertEqual(resolve_profile(omen_edid).name, "HP HyperX OMEN OLED 27q")
        self.assertEqual(resolve_profile(EDIDInfo(manufacturer="DEL", model="U2720Q")).name, "Generic DDC/CI")
        (self.user_dir / "mine.toml").write_text(
            'schema = 1\nname = "My OMEN"\n[match]\nmanufacturer = "HPN"\n[vcp.brightness]\ncode = 0x10\nmax = 80\n')
        (self.user_dir / "broken.toml").write_text("name = \n")
        with self.assertLogs("lumitron_host.displays", "WARNING"):
            self.assertEqual(resolve_profile(omen_edid).name, "My OMEN")  # user dir beats shipped
        with self.assertLogs("lumitron_host.displays", "WARNING"):
            self.assertEqual([p.name for p in user_profiles()], ["My OMEN"])  # broken one skipped

    def test_find_by_stem_name_or_path(self):
        self.assertEqual(find_profile("hp_omen_oled_27q").name, "HP HyperX OMEN OLED 27q")
        self.assertEqual(find_profile("generic DDC/CI").name, "Generic DDC/CI")
        path = self.user_dir / "x.toml"
        path.write_text('schema = 1\nname = "From path"\n')
        self.assertEqual(find_profile(str(path)).name, "From path")
        self.assertEqual(find_profile("x").name, "From path")  # stem in the user dir
        with self.assertRaises(ProfileError):
            find_profile("nope")

    def test_resolve_profile_reads_directories_once(self):
        edid = EDIDInfo(manufacturer="DEL", model="U2720Q")  # falls through to generic
        with mock.patch.object(profile_mod, "user_profiles", wraps=profile_mod.user_profiles) as m_user, \
                mock.patch.object(profile_mod, "shipped_profiles", wraps=profile_mod.shipped_profiles) as m_shipped:
            prof = resolve_profile(edid)
        self.assertEqual(prof.name, "Generic DDC/CI")
        self.assertEqual(m_user.call_count, 1)
        self.assertEqual(m_shipped.call_count, 1)


# --------------------------------------------------------------------------- selection


class SelectionTests(IsolatedProfiles):
    def test_parse_selector(self):
        self.assertEqual(parse_selector(""), {})
        self.assertEqual(parse_selector("OMEN*"), {"model": "OMEN*"})
        self.assertEqual(parse_selector("mfg=HPN, connector=DP-1"), {"mfg": "HPN", "connector": "DP-1"})
        with self.assertRaises(ValueError):
            parse_selector("manuf=HPN")

    def test_select(self):
        dell = monitor(connector="card0-DP-1")
        omen = monitor(manufacturer="HPN", model="OMEN 27q", serial="S9", connector="card0-DP-2", bus_id="/dev/i2c-5")
        self.assertIs(select_monitor([dell], ""), dell)  # the only one
        self.assertIs(select_monitor([dell, omen], ""), omen)  # the only one with a model-specific profile
        self.assertIsNone(select_monitor([dell, monitor(connector="card0-DP-3")], ""))  # ambiguous: refuse
        self.assertIs(select_monitor([dell, omen], "omen*"), omen)
        self.assertIs(select_monitor([dell, omen], "connector=DP-2"), omen)  # bare connector name
        self.assertIs(select_monitor([dell, omen], "serial=S9"), omen)
        self.assertIs(select_monitor([dell, omen], "bus=i2c-4"), dell)
        self.assertIsNone(select_monitor([dell, omen], "mfg=SAM"))
        # Windows connectors ("DP-1", "HDMI-1"): do not strip the output-tech prefix down to "1"
        win_dp = monitor(connector="DP-1")
        win_hdmi = monitor(connector="HDMI-1")
        self.assertIsNone(select_monitor([win_dp, win_hdmi], "connector=1"))
        self.assertIs(select_monitor([win_dp, win_hdmi], "connector=HDMI-1"), win_hdmi)

    def test_selector_for(self):
        a = EDIDInfo(manufacturer="DEL", model="U2720Q", serial="1", connector="card0-DP-1")
        b = EDIDInfo(manufacturer="DEL", model="U2720Q", serial="2", connector="card0-DP-2")
        c = EDIDInfo(manufacturer="HPN", model="OMEN 27q", serial="3", connector="card0-HDMI-A-1")
        self.assertEqual(selector_for(c, [a, b, c]), "mfg=HPN, model=OMEN 27q")
        self.assertEqual(selector_for(a, [a, b, c]), "mfg=DEL, model=U2720Q, connector=card0-DP-1")
        for e in (a, b, c):
            hits = [m for m in (a, b, c) if select_monitor(
                [DDCMonitor(x, lambda: None) for x in (m,)], selector_for(e, [a, b, c]))]
            self.assertEqual(hits, [e])
            self.assertNotIn("serial", selector_for(e, [a, b, c]))
        tricky = EDIDInfo(manufacturer="DEL", model="Foo, Bar=1", connector="DP-1")
        sel = selector_for(tricky, [a, b, c, tricky])
        self.assertEqual(parse_selector(sel), {"mfg": "DEL", "model": "Foo* Bar*1"})
        self.assertEqual(
            [m for m in (a, b, c, tricky) if select_monitor([DDCMonitor(m, lambda: None)], sel)],
            [tricky],
        )


class PolicyTests(unittest.TestCase):
    def test_kde_detection(self):
        self.assertTrue(desktop_owns_ddc({"XDG_CURRENT_DESKTOP": "KDE"}, "linux"))
        self.assertTrue(desktop_owns_ddc({"KDE_FULL_SESSION": "true"}, "linux"))
        self.assertTrue(desktop_owns_ddc({"DESKTOP_SESSION": "plasma"}, "linux"))
        self.assertFalse(desktop_owns_ddc({"XDG_CURRENT_DESKTOP": "GNOME"}, "linux"))
        self.assertFalse(desktop_owns_ddc({"XDG_CURRENT_DESKTOP": "KDE"}, "win32"))

    def test_modes(self):
        kde = {"XDG_CURRENT_DESKTOP": "KDE"}
        self.assertFalse(brightness_enabled("auto", env=kde, platform="linux"))
        self.assertTrue(brightness_enabled("on", env=kde, platform="linux"))
        self.assertTrue(brightness_enabled("auto", env={}, platform="win32"))
        self.assertFalse(brightness_enabled("off", env={}, platform="win32"))
        with self.assertLogs("lumitron_host.displays.ddcci", "WARNING"):
            self.assertTrue(brightness_enabled("maybe", env={}, platform="linux"))


# --------------------------------------------------------------------------- worker


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def worker(self, t: FakeTransport, timing: DDCTiming = FAST, **kw) -> DDCWorker:
        w = DDCWorker(lambda: t, timing, **kw)
        self.addCleanup(w.stop)
        return w

    async def test_lazy_open_on_worker_thread(self):
        t = FakeTransport()
        opened: list[int] = []

        def opener():
            opened.append(threading.get_ident())
            return t

        w = DDCWorker(opener, FAST)
        self.assertEqual(opened, [])  # nothing on the bus until the first job
        self.assertEqual(await w.submit_get(0x10), (60, 100))
        await asyncio.to_thread(w.stop)
        self.assertEqual(t.closed, 1)
        self.assertEqual(len(t.threads | set(opened)), 1)  # opened, used and closed on one thread
        self.assertNotIn(threading.get_ident(), t.threads)

    async def test_coalesces_last_write_wins(self):
        t = FakeTransport()
        w = self.worker(t, DDCTiming(min_interval_ms=0, debounce_ms=100, retries=0))
        results = await asyncio.gather(*(w.submit_set(0x10, v) for v in (10, 20, 30)))
        self.assertEqual(results, [None, None, None])
        self.assertEqual(t.ops, [("set", 0x10, 30)])

    async def test_drag_never_starves(self):
        t = FakeTransport()
        w = self.worker(t, DDCTiming(min_interval_ms=0, debounce_ms=60, retries=0))
        tasks = []
        for v in range(10):  # a 300 ms drag, a value every 30 ms
            tasks.append(asyncio.create_task(w.submit_set(0x10, v)))
            await asyncio.sleep(0.03)
        await asyncio.gather(*tasks)
        sets = [op for op in t.ops if op[0] == "set"]
        self.assertGreaterEqual(len(sets), 3)  # wrote during the drag, not just after it
        self.assertEqual(sets[-1], ("set", 0x10, 9))

    async def test_get_flushes_pending_set(self):
        t = FakeTransport()
        w = self.worker(t, DDCTiming(min_interval_ms=0, debounce_ms=5000, retries=0))
        start = time.monotonic()
        set_task = asyncio.create_task(w.submit_set(0x10, 25))
        await asyncio.sleep(0)
        self.assertEqual(await w.submit_get(0x10), (25, 100))
        await set_task
        self.assertLess(time.monotonic() - start, 2)  # did not wait out the 5 s window
        self.assertEqual(t.ops, [("set", 0x10, 25), ("get", 0x10)])

    async def test_retries_then_error(self):
        t = FakeTransport(fail=[OSError(errno.EIO, "nack"), DDCProtocolError(errno.EAGAIN, "null")])
        opens = []

        def opener():
            opens.append(1)
            return t

        w = DDCWorker(opener, FAST)
        self.addCleanup(w.stop)
        self.assertEqual(await w.submit_get(0x10), (60, 100))
        self.assertEqual(len(opens), 3)  # reopened after each failure (stale handle recovery)
        t.fail = [OSError(errno.EIO, "x")] * 3
        with self.assertRaises(DDCError):
            await w.submit_set(0x10, 1)
        self.assertEqual(await w.submit_get(0x10), (60, 100))  # still alive

    async def test_bus_busy_retries_without_reopening(self):
        t = FakeTransport(fail=[BusBusy(errno.EWOULDBLOCK, "busy"), BusBusy(errno.EWOULDBLOCK, "busy")])
        opens = 0

        def opener():
            nonlocal opens
            opens += 1
            return t

        w = DDCWorker(opener, FAST)
        self.addCleanup(w.stop)
        with self.assertLogs("lumitron_host.displays.ddcci", "INFO") as logs:
            self.assertEqual(await w.submit_get(0x10), (60, 100))
        self.assertEqual(opens, 1)  # BusBusy does not tear down the transport
        self.assertEqual(t.closed, 0)
        self.assertEqual(w.transactions, 3)
        self.assertEqual(sum("bus busy" in line for line in logs.output), 1)  # rate-limited

    async def test_pacing_sleeps(self):
        t = FakeTransport()
        now = [10.0]
        slept: list[float] = []

        def fake_sleep(s: float) -> None:
            slept.append(s)
            now[0] += s

        w = self.worker(t, DDCTiming(min_interval_ms=100, ack_delay_ms=40, retries=0, debounce_ms=0),
                        clock=lambda: now[0], sleep=fake_sleep)
        await w.submit_set(0x10, 5)
        await w.submit_get(0x10)
        self.assertEqual(len(slept), 2)
        self.assertAlmostEqual(slept[0], 0.04)  # ack delay after the set
        self.assertAlmostEqual(slept[1], 0.1)  # min interval before the get

    async def test_stop_fails_queued_and_rejects_new(self):
        t = FakeTransport()
        w = DDCWorker(lambda: t, DDCTiming(debounce_ms=10_000, retries=0))
        pending = asyncio.create_task(w.submit_set(0x10, 50))
        await asyncio.sleep(0.05)
        await asyncio.to_thread(w.stop)
        with self.assertRaises(WorkerStopped):
            await pending
        with self.assertRaises(WorkerStopped):
            await w.submit_get(0x10)
        self.assertEqual(t.ops, [])

    async def test_stop_interrupts_retry_ladder(self):
        t = FakeTransport(fail=[OSError(errno.EIO, "x")] * 10)
        w = DDCWorker(lambda: t, DDCTiming(retries=5, retry_delay_ms=5000, min_interval_ms=0))
        task = asyncio.create_task(w.submit_get(0x10))
        self.assertTrue(await asyncio.to_thread(t.entered.wait, 2))
        start = time.monotonic()
        await asyncio.to_thread(w.stop, 3.0)
        self.assertLess(time.monotonic() - start, 1.0)
        with self.assertRaises(WorkerStopped):
            await task

    async def test_stop_interrupts_i2c_flock_backoff(self):
        fos = FakeOS()
        entered = threading.Event()

        class BlockingFcntl(FakeFcntl):
            def flock(self, fd, op):
                entered.set()
                super().flock(fd, op)

        t = I2CTransport(5, lock_wait_s=10.0, os_mod=fos, fcntl_mod=BlockingFcntl(fos.log, busy=10_000))
        w = DDCWorker(lambda: t, DDCTiming(min_interval_ms=0, retries=0, debounce_ms=0))
        task = asyncio.create_task(w.submit_get(0x10))
        self.assertTrue(await asyncio.to_thread(entered.wait, 2))
        start = time.monotonic()
        await asyncio.to_thread(w.stop, 3.0)
        self.assertLess(time.monotonic() - start, 1.0)
        with self.assertRaises(WorkerStopped):
            await task
        self.assertEqual(fos.log[-1], "close")

    async def test_cancelled_caller_does_not_kill_worker(self):
        t = FakeTransport()
        t.gate = threading.Event()
        w = self.worker(t)
        task = asyncio.create_task(w.submit_get(0x10))
        self.assertTrue(await asyncio.to_thread(t.entered.wait, 2))
        task.cancel()
        t.gate.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(await w.submit_get(0x10), (60, 100))

    async def test_write_during_flight_starts_new_batch(self):
        t = FakeTransport()
        t.gate = threading.Event()
        w = self.worker(t)
        first = asyncio.create_task(w.submit_set(0x10, 1))
        self.assertTrue(await asyncio.to_thread(t.entered.wait, 2))  # first set is on the bus, blocked on the gate
        second = asyncio.create_task(w.submit_set(0x10, 2))
        await asyncio.sleep(0)
        t.gate.set()
        await asyncio.gather(first, second)
        self.assertEqual(t.ops, [("set", 0x10, 1), ("set", 0x10, 2)])


# --------------------------------------------------------------------------- display


def ddc_display(t: FakeTransport, prof: DisplayProfile | None = None, **kw) -> DDCCIDisplay:
    prof = prof or DisplayProfile(name="t", ddc=FAST, brightness=VCPRange(code=0x10))
    return DDCCIDisplay(monitor(t), prof, **kw)


class DisplayTests(IsolatedProfiles, unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        for d in getattr(self, "_displays", []):
            await d.close()

    def d(self, *a, **kw) -> DDCCIDisplay:
        disp = ddc_display(*a, **kw)
        self._displays = [*getattr(self, "_displays", []), disp]
        return disp

    async def test_scaling_to_reported_max(self):
        t = FakeTransport({0x10: 25}, maximum=50)
        d = self.d(t)
        await d.set_brightness(30)  # learns the maximum first
        self.assertEqual(t.ops[0], ("get", 0x10))
        self.assertEqual(t.ops[-1], ("set", 0x10, 15))
        self.assertEqual(await d.get_brightness(), 30)

    async def test_profile_range(self):
        t = FakeTransport({0x10: 20}, maximum=100)
        d = self.d(t, DisplayProfile(name="r", ddc=FAST, brightness=VCPRange(code=0x10, min=20, max=80)))
        self.assertEqual(await d.get_brightness(), 0)
        await d.set_brightness(100)
        self.assertEqual(t.ops, [("get", 0x10), ("set", 0x10, 80)])  # no max probe: the profile has one

    async def test_bogus_zero_reply(self):
        d = self.d(FakeTransport({0x10: 0}, maximum=0))
        with self.assertRaises(DDCError):
            await d.get_brightness()

    async def test_zero_reply_retries_then_succeeds(self):
        t = FakeTransport({0x10: 60}, replies=[(0, 0), (0, 0), (60, 100)])
        d = self.d(t)
        self.assertEqual(await d.get_brightness(), 60)
        self.assertEqual(len(t.ops), 3)

    async def test_bogus_zero_reply_rejected_even_with_profile_max(self):
        t = FakeTransport({0x10: 0}, maximum=0)
        d = self.d(t, DisplayProfile(name="r", ddc=FAST, brightness=VCPRange(code=0x10, min=0, max=100)))
        with self.assertRaises(DDCError):
            await d.get_brightness()
        self.assertEqual(len(t.ops), 3)  # 1 + retries=2
        # Legitimate 0% brightness (nonzero max) still works
        d_ok = self.d(FakeTransport({0x10: 0}, maximum=100),
                      DisplayProfile(name="r", ddc=FAST, brightness=VCPRange(code=0x10, min=0, max=100)))
        self.assertEqual(await d_ok.get_brightness(), 0)

    async def test_capability_gating(self):
        full = parse_profile({"name": "f", "vcp": {"brightness": {"code": 0x10}, "input": {"values": {"DP_1": 15}},
                                                   "power": {}}})
        with self.assertLogs("lumitron_host.displays.ddcci", "INFO"):
            d = self.d(FakeTransport(), full)
        self.assertEqual(d.capabilities, frozenset({Capability.BRIGHTNESS}))  # input waits for probing, 0xD6 deferred
        off = self.d(FakeTransport(), brightness_enabled=False)
        self.assertEqual(off.capabilities, frozenset())
        with self.assertRaises(NotImplementedError):
            await off.set_brightness(10)

    async def test_describe_masks_serial(self):
        d = DDCCIDisplay(monitor(serial="CNK1234XYZ"), shipped_profiles()[0])
        self._displays = [d]
        self.assertEqual(d.describe()["serial"], "*******XYZ")


class FactoryTests(IsolatedProfiles):
    def test_registry_and_factory(self):
        self.assertIn("ddcci", available_backends())
        with mock.patch("lumitron_host.displays.ddcci.enumerate_monitors", return_value=[]), \
                self.assertLogs("lumitron_host.displays.ddcci", "WARNING"):
            self.assertIsInstance(create_display(cfg()), NoneDisplay)

    def test_selects_and_matches_profile(self):
        mons = [monitor(), monitor(manufacturer="HPN", model="OMEN 27q", connector="card0-DP-2")]
        with self.assertLogs("lumitron_host.displays.ddcci", "INFO") as logs:
            d = create_ddcci_display(cfg(monitor="OMEN*"), monitors=mons)
        self.assertIsInstance(d, DDCCIDisplay)
        self.assertEqual(d.profile.name, "HP HyperX OMEN OLED 27q")
        self.assertTrue(any("draft" in line for line in logs.output))
        self.assertTrue(d.drives_desktop_brightness)
        self.assertTrue(d.has(Capability.BRIGHTNESS))

    def test_kde_auto_leaves_brightness_to_powerdevil(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE"}), \
                mock.patch("lumitron_host.displays.ddcci.sys.platform", "linux"), \
                self.assertLogs("lumitron_host.displays.ddcci", "INFO") as logs:
            d = create_ddcci_display(cfg(ddc_brightness="auto"), monitors=[monitor()])
        self.assertEqual(d.capabilities, frozenset())
        self.assertTrue(any("PowerDevil" in line for line in logs.output))

    def test_bad_selector_and_profile(self):
        with self.assertLogs("lumitron_host.displays.ddcci", "WARNING"):
            self.assertIsInstance(create_ddcci_display(cfg(monitor="nope=1"), monitors=[monitor()]), NoneDisplay)
        with self.assertLogs("lumitron_host.displays.ddcci", "WARNING") as logs:
            d = create_ddcci_display(cfg(profile="missing"), monitors=[monitor()])
        self.assertEqual(d.profile.name, "Generic DDC/CI")
        self.assertTrue(any("matching by EDID instead" in line for line in logs.output))

    def test_report(self):
        mons = [monitor(serial="CNK1234XYZ"), monitor(manufacturer="HPN", model="OMEN 27q", connector="card0-DP-2")]
        text = "\n".join(report_lines(cfg(ddc_brightness="auto"), monitors=mons, env={"XDG_CURRENT_DESKTOP": "KDE"},
                                      platform="linux"))
        self.assertIn("*******XYZ", text)
        self.assertNotIn("CNK1234XYZ", text)
        self.assertIn('monitor = "mfg=HPN, model=OMEN 27q"', text)
        self.assertIn("[DRAFT]", text)
        self.assertIn("PowerDevil", text)
        self.assertIn(" * HPN OMEN 27q", text)  # auto-selected: the only one with a model-specific profile
        two_dells = [monitor(), monitor(connector="card0-DP-2")]
        self.assertIn("No monitor selected", "\n".join(report_lines(cfg(), monitors=two_dells)))
        shown = "\n".join(report_lines(cfg(), monitors=mons, show_serial=True))
        self.assertIn("CNK1234XYZ", shown)


# --------------------------------------------------------------------------- dimmer


class FakeDisplay:
    name = "ddcci"
    drives_desktop_brightness = True
    capabilities = frozenset({Capability.BRIGHTNESS})

    def __init__(self, level: int = 70, floor: int = 0) -> None:
        self.level = level
        self.floor = floor
        self.fail_set = False
        self.fail_get = False
        self.calls: list[tuple] = []

    def has(self, cap):
        return cap in self.capabilities

    async def get_brightness(self):
        self.calls.append(("get",))
        if self.fail_get:
            raise DDCError("nack")
        return self.level

    async def set_brightness(self, pct):
        self.calls.append(("set", pct))
        if self.fail_set:
            raise DDCError("nack")
        self.level = max(pct, self.floor)


class RecordingDimmer(NullDimmer):
    def __init__(self, dim_percent: int = 30) -> None:
        super().__init__(dim_percent)
        self.calls: list[str] = []

    async def dim(self):
        self.calls.append("dim")
        self.is_dimmed = True

    async def blackout(self):
        self.calls.append("blackout")
        self.blacked_out = self.is_dimmed = True

    async def restore(self):
        self.calls.append("restore")
        self.blacked_out = self.is_dimmed = False

    async def set_dim_percent(self, percent):
        self.calls.append(f"dim_percent {percent}")
        self.dim_percent = percent


class DimmerTests(unittest.IsolatedAsyncioTestCase):
    def make(self, **kw) -> tuple[DisplayBrightnessDimmer, FakeDisplay, RecordingDimmer]:
        disp, fb = FakeDisplay(**kw), RecordingDimmer(30)
        return DisplayBrightnessDimmer(disp, fb), disp, fb

    async def test_learns_normal_like_kde(self):
        dm, disp, _ = self.make()
        await dm.get_enabled_outputs()
        self.assertEqual(dm.normal_pct, 70)
        disp.calls.clear()
        info = await dm.get_display_info()
        self.assertEqual(info["brightness_pct"], 70)
        self.assertEqual(disp.calls, [])  # /status polling never touches the bus

    async def test_park_and_restore(self):
        dm, disp, fb = self.make()
        await dm.dim()
        self.assertTrue(dm.is_dimmed)
        self.assertEqual((disp.level, dm.normal_pct), (30, 70))
        await dm.restore()
        self.assertEqual(disp.level, 70)
        self.assertFalse(dm.is_dimmed)
        self.assertEqual(fb.calls, [])  # software dimming untouched

    async def test_restore_at_writes_only_the_new_level(self):
        dm, disp, _ = self.make()
        await dm.dim()
        disp.calls.clear()
        await dm.restore_at(45)  # HUD slider while dimmed: no flash of the old 70%
        self.assertEqual(disp.calls, [("set", 45)])
        self.assertEqual((disp.level, dm.normal_pct, dm.is_dimmed), (45, 45, False))

    async def test_changed_while_parked_is_kept(self):
        dm, disp, _ = self.make()
        await dm.dim()
        disp.level = 55  # OSD buttons / another DDC tool
        await dm.restore()
        self.assertEqual((disp.level, dm.normal_pct), (55, 55))

    async def test_monitor_floor_is_not_mistaken_for_a_change(self):
        dm, disp, _ = self.make(floor=10)
        dm.dim_percent = 5
        await dm.dim()
        self.assertEqual(disp.level, 10)
        await dm.restore()
        self.assertEqual(disp.level, 70)

    async def test_ddc_failure_falls_back_to_software(self):
        dm, disp, fb = self.make()
        disp.fail_set = True
        with self.assertLogs("lumitron_host.displays.ddcci", "WARNING"):
            await dm.dim()
        self.assertEqual(fb.calls, ["dim"])
        self.assertTrue(dm.is_dimmed)
        await dm.restore()
        self.assertEqual(fb.calls, ["dim", "restore"])

    async def test_restore_writes_even_if_read_fails(self):
        dm, disp, _ = self.make()
        await dm.dim()
        disp.fail_get = True
        with self.assertLogs("lumitron_host.displays.ddcci", "WARNING"):
            await dm.restore()
        self.assertEqual(disp.level, 70)

    async def test_blackout_goes_to_fallback(self):
        dm, disp, fb = self.make()
        await dm.blackout()
        self.assertTrue(dm.blacked_out)
        await dm.restore()
        self.assertEqual(fb.calls, ["blackout", "restore"])
        self.assertFalse(dm.blacked_out)
        self.assertEqual(disp.level, 70)

    async def test_hud_preview_without_dim(self):
        dm, disp, _ = self.make()
        dm.is_dimmed = True  # what the daemon does for the live HUD preview
        await dm.set_dim_percent(20)
        self.assertEqual((disp.level, dm.normal_pct), (20, 70))
        await dm.set_dim_percent(40)
        self.assertEqual((disp.level, dm.normal_pct), (40, 70))  # normal not overwritten by the preview level
        await dm.restore()
        self.assertEqual(disp.level, 70)

    async def test_set_brightness_while_parked_waits_for_restore(self):
        dm, disp, _ = self.make()
        await dm.dim()
        await dm.set_brightness(90)
        self.assertEqual(disp.level, 30)
        await dm.restore()
        self.assertEqual(disp.level, 90)

    async def test_mid_park_ddc_failure_stays_in_ddc_mode(self):
        dm, disp, fb = self.make()
        await dm.dim()
        disp.fail_set = True
        with self.assertLogs("lumitron_host.displays.ddcci", "WARNING"):
            await dm.set_dim_percent(20)
        self.assertEqual(fb.calls, [])
        self.assertTrue(dm.is_dimmed)
        self.assertFalse(dm._via_fallback)
        disp.fail_set = False
        await dm.restore()
        self.assertEqual(disp.level, 70)
        self.assertFalse(dm.is_dimmed)

    async def test_set_brightness_failure_preserves_normal_pct(self):
        dm, disp, _ = self.make()
        await dm.get_enabled_outputs()
        self.assertEqual(dm.normal_pct, 70)
        disp.fail_set = True
        with self.assertRaises(DDCError):
            await dm.set_brightness(90)
        self.assertEqual(dm.normal_pct, 70)
        disp.fail_set = False
        await dm.set_brightness(90)
        self.assertEqual(dm.normal_pct, 90)

    async def test_concurrent_set_dim_percent_preserves_normal(self):
        t = FakeTransport({0x10: 80}, maximum=100)
        prof = DisplayProfile(
            name="debounced",
            ddc=DDCTiming(min_interval_ms=0, ack_delay_ms=0, retries=0, retry_delay_ms=0, debounce_ms=50),
            brightness=VCPRange(code=0x10, min=0, max=100),
        )
        disp = DDCCIDisplay(monitor(t), prof)
        self.addAsyncCleanup(disp.close)
        dm = DisplayBrightnessDimmer(disp, RecordingDimmer(30))
        dm.is_dimmed = True  # live HUD preview path

        await asyncio.gather(dm.set_dim_percent(25), dm.set_dim_percent(20))
        self.assertEqual(dm.normal_pct, 80)
        self.assertEqual(t.values[0x10], 20)
        # Only enter-park reads back (initial read + enter-park readback = 2 gets, not 3)
        self.assertEqual(sum(1 for op in t.ops if op[0] == "get"), 2)

        await dm.restore()
        self.assertEqual(t.values[0x10], 80)
        self.assertFalse(dm.is_dimmed)

    async def test_rapid_dim_and_restore_ends_restored(self):
        t = FakeTransport({0x10: 75}, maximum=100)
        prof = DisplayProfile(
            name="debounced",
            ddc=DDCTiming(min_interval_ms=0, ack_delay_ms=0, retries=0, retry_delay_ms=0, debounce_ms=50),
            brightness=VCPRange(code=0x10, min=0, max=100),
        )
        disp = DDCCIDisplay(monitor(t), prof)
        self.addAsyncCleanup(disp.close)
        dm = DisplayBrightnessDimmer(disp, RecordingDimmer(30))

        dim_task = asyncio.create_task(dm.dim())
        await asyncio.sleep(0)
        restore_task = asyncio.create_task(dm.restore())
        await asyncio.gather(dim_task, restore_task)

        self.assertFalse(dm.is_dimmed)
        self.assertEqual(t.values[0x10], 75)
        self.assertEqual(dm.normal_pct, 75)

    def test_wrap_only_for_ddc_brightness(self):
        fb = NullDimmer()
        self.assertIsInstance(wrap_dimmer(FakeDisplay(), fb), DisplayBrightnessDimmer)
        self.assertIs(wrap_dimmer(NoneDisplay(), fb), fb)
        no_caps = FakeDisplay()
        no_caps.capabilities = frozenset()
        self.assertIs(wrap_dimmer(no_caps, fb), fb)


class ConfigTests(unittest.TestCase):
    def test_ddc_brightness_round_trips(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            c = AppConfig(config_path=path)
            c.display = DisplayConfig(backend="ddcci", monitor="mfg=HPN, model=OMEN 27q", ddc_brightness="on")
            path.write_text(c.render_toml(), encoding="utf-8")
            back = AppConfig.load(path)
        self.assertEqual((back.display.backend, back.display.monitor, back.display.ddc_brightness),
                         ("ddcci", "mfg=HPN, model=OMEN 27q", "on"))


if __name__ == "__main__":
    unittest.main()
