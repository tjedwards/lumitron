"""Unit tests for the system telemetry streamer, OS-layer samplers, config, and controller wiring."""

from __future__ import annotations

import asyncio
import ctypes
import importlib.util
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from lumitron_host import oslayer
from lumitron_host.config import AppConfig, TelemetryConfig
from lumitron_host.lumitron import TELEMETRY_SCENES, Inputs, LumitronController
from lumitron_host.oslayer.base import SystemTelemetry, TelemetrySample
from lumitron_host.oslayer.linux.telemetry import LinuxSystemTelemetry
from lumitron_host.oslayer.null import NullLayer, NullSystemTelemetry
from lumitron_host.oslayer.windows import win32
from lumitron_host.oslayer.windows.telemetry import WindowsSystemTelemetry
from lumitron_host.telemetry_udp import TELEMETRY_PORT, TelemetrySender, format_packet

HAS_WEBSOCKETS = importlib.util.find_spec("websockets") is not None


class FormatPacketTests(unittest.TestCase):
    def test_example_and_standard_values(self) -> None:
        s = TelemetrySample(
            cpu=0.342,
            temp_c=61.5,
            rx_bytes_per_s=1240 * 1024,
            tx_bytes_per_s=85 * 1024,
            mem=0.480,
        )
        self.assertEqual(format_packet(s), b"T 1 342 615 1240 85 480\n")

    def test_clamping_and_unavailable_sentinels(self) -> None:
        s = TelemetrySample(
            cpu=1.7,
            temp_c=200.4,
            rx_bytes_per_s=-500.0,
            tx_bytes_per_s=2048.0,
            mem=-0.2,
        )
        self.assertEqual(format_packet(s), b"T 1 1000 1500 0 2 0\n")

        s_none = TelemetrySample(cpu=-0.1, temp_c=None, rx_bytes_per_s=0.0, tx_bytes_per_s=0.0, mem=None)
        self.assertEqual(format_packet(s_none), b"T 1 0 -1 0 0 -1\n")

        s_nan = TelemetrySample(
            cpu=float("nan"),
            temp_c=float("inf"),
            rx_bytes_per_s=float("nan"),
            tx_bytes_per_s=float("inf"),
            mem=float("nan"),
        )
        self.assertEqual(format_packet(s_nan), b"T 1 0 -1 0 0 -1\n")


class LinuxTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.proc = root / "proc"
        self.sys = root / "sys"
        (self.proc / "net").mkdir(parents=True)
        (self.sys / "class" / "hwmon").mkdir(parents=True)
        (self.sys / "class" / "thermal").mkdir(parents=True)
        self.now = 100.0

    def _clock(self) -> float:
        return self.now

    def _write_proc(self, *, stat: str, net: str, meminfo: str) -> None:
        (self.proc / "stat").write_text(stat, encoding="utf-8")
        (self.proc / "net" / "dev").write_text(net, encoding="utf-8")
        (self.proc / "meminfo").write_text(meminfo, encoding="utf-8")

    def test_cpu_net_mem_deltas_and_exclusions(self) -> None:
        self._write_proc(
            stat="cpu  100 0 50 850 0 0 0 0 10 0\ncpu0 50 0 25 425 0 0 0 0 5 0\n",
            net=(
                "Inter-|   Receive                                                |  Transmit\n"
                " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets\n"
                "    lo: 9999999 0 0 0 0 0 0 0 9999999 0 0 0 0 0 0 0\n"
                " veth123: 500000 0 0 0 0 0 0 0 500000 0 0 0 0 0 0 0\n"
                " docker0: 500000 0 0 0 0 0 0 0 500000 0 0 0 0 0 0 0\n"
                " br-abc: 500000 0 0 0 0 0 0 0 500000 0 0 0 0 0 0 0\n"
                " virbr0: 500000 0 0 0 0 0 0 0 500000 0 0 0 0 0 0 0\n"
                "  eth0: 1000 0 0 0 0 0 0 0 2000 0 0 0 0 0 0 0\n"
                " wlan0: 500  0 0 0 0 0 0 0 100  0 0 0 0 0 0 0\n"
            ),
            meminfo="MemTotal:       1000000 kB\nMemFree:         100000 kB\nMemAvailable:    400000 kB\n",
        )
        t = LinuxSystemTelemetry(self.proc, self.sys, clock=self._clock)
        first = t.sample()
        self.assertEqual(first.cpu, 0.0)
        self.assertEqual(first.rx_bytes_per_s, 0.0)
        self.assertEqual(first.tx_bytes_per_s, 0.0)
        self.assertAlmostEqual(first.mem or 0.0, 0.6)
        self.assertIsNone(first.temp_c)

        # Advance 0.5 s: CPU busy +150, idle +350 => 0.30; eth0 rx +2048 tx +1024; wlan0 rx +1024 tx +512
        # Excluded interfaces jump hugely and must be ignored.
        self.now += 0.5
        self._write_proc(
            stat="cpu  200 0 100 1190 10 0 0 0 50 0\n",
            net=(
                "Inter-| Receive | Transmit\n"
                " face |bytes packets ... |bytes packets\n"
                "    lo: 88888888 0 0 0 0 0 0 0 88888888 0 0 0 0 0 0 0\n"
                " veth123: 9999999 0 0 0 0 0 0 0 9999999 0 0 0 0 0 0 0\n"
                " docker0: 9999999 0 0 0 0 0 0 0 9999999 0 0 0 0 0 0 0\n"
                " br-abc: 9999999 0 0 0 0 0 0 0 9999999 0 0 0 0 0 0 0\n"
                " virbr0: 9999999 0 0 0 0 0 0 0 9999999 0 0 0 0 0 0 0\n"
                "  eth0: 3048 0 0 0 0 0 0 0 3024 0 0 0 0 0 0 0\n"
                " wlan0: 1524 0 0 0 0 0 0 0 612  0 0 0 0 0 0 0\n"
            ),
            meminfo="MemTotal:       1000000 kB\nMemAvailable:    250000 kB\n",
        )
        second = t.sample()
        self.assertAlmostEqual(second.cpu, 0.30)
        self.assertAlmostEqual(second.rx_bytes_per_s, 6144.0)
        self.assertAlmostEqual(second.tx_bytes_per_s, 3072.0)
        self.assertAlmostEqual(second.mem or 0.0, 0.75)

    def test_temp_preference_and_caching(self) -> None:
        self._write_proc(stat="cpu 1 0 1 8 0 0 0 0\n", net="", meminfo="")

        # Non-preferred hwmon + coretemp + k10temp: k10temp wins, and Tctl label on temp2 wins over temp1_input.
        hw0 = self.sys / "class" / "hwmon" / "hwmon0"
        hw0.mkdir()
        (hw0 / "name").write_text("nvme\n", encoding="utf-8")
        (hw0 / "temp1_input").write_text("35000\n", encoding="utf-8")

        hw1 = self.sys / "class" / "hwmon" / "hwmon1"
        hw1.mkdir()
        (hw1 / "name").write_text("coretemp\n", encoding="utf-8")
        (hw1 / "temp1_label").write_text("Package id 0\n", encoding="utf-8")
        (hw1 / "temp1_input").write_text("50000\n", encoding="utf-8")

        hw2 = self.sys / "class" / "hwmon" / "hwmon2"
        hw2.mkdir()
        (hw2 / "name").write_text("k10temp\n", encoding="utf-8")
        (hw2 / "temp1_label").write_text("Tccd1\n", encoding="utf-8")
        (hw2 / "temp1_input").write_text("41000\n", encoding="utf-8")
        (hw2 / "temp2_label").write_text("Tctl\n", encoding="utf-8")
        (hw2 / "temp2_input").write_text("62500\n", encoding="utf-8")

        t = LinuxSystemTelemetry(self.proc, self.sys, clock=self._clock)
        self.assertAlmostEqual(t.sample().temp_c or 0.0, 62.5)

        # Cached path is reused without rescanning hwmon*/name:
        (hw2 / "name").unlink()
        (hw2 / "temp2_input").write_text("64000\n", encoding="utf-8")
        self.assertAlmostEqual(t.sample().temp_c or 0.0, 64.0)

    def test_temp_hwmon_fallback_to_temp1_and_thermal_zone(self) -> None:
        self._write_proc(stat="cpu 1 0 1 8 0 0 0 0\n", net="", meminfo="")

        hw0 = self.sys / "class" / "hwmon" / "hwmon0"
        hw0.mkdir()
        (hw0 / "name").write_text("zenpower\n", encoding="utf-8")
        (hw0 / "temp1_input").write_text("55100\n", encoding="utf-8")
        t1 = LinuxSystemTelemetry(self.proc, self.sys, clock=self._clock)
        self.assertAlmostEqual(t1.sample().temp_c or 0.0, 55.1)

        # Remove hwmon, test thermal_zone fallback for x86_pkg_temp
        (hw0 / "name").unlink()
        (hw0 / "temp1_input").unlink()
        tz0 = self.sys / "class" / "thermal" / "thermal_zone0"
        tz0.mkdir()
        (tz0 / "type").write_text("acpitz\n", encoding="utf-8")
        (tz0 / "temp").write_text("40000\n", encoding="utf-8")
        tz1 = self.sys / "class" / "thermal" / "thermal_zone1"
        tz1.mkdir()
        (tz1 / "type").write_text("x86_pkg_temp\n", encoding="utf-8")
        (tz1 / "temp").write_text("71200\n", encoding="utf-8")
        t2 = LinuxSystemTelemetry(self.proc, self.sys, clock=self._clock)
        self.assertAlmostEqual(t2.sample().temp_c or 0.0, 71.2)


class WindowsTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 50.0
        self.freed: list[int] = []
        self.cpu_times = (1000, 2000, 500)  # idle, kernel (incl. idle), user
        self.mem_load = 42
        self.if_rows: list[tuple[int, int, int, int]] = []  # (OperStatus, Type, InOctets, OutOctets)
        self._buf = None

        kernel32 = mock.Mock(name="kernel32")
        kernel32.GetSystemTimes.side_effect = self._fake_get_system_times
        kernel32.GlobalMemoryStatusEx.side_effect = self._fake_mem_status

        iphlpapi = mock.Mock(name="iphlpapi")
        iphlpapi.GetIfTable2.side_effect = self._fake_get_if_table2
        iphlpapi.FreeMibTable.side_effect = self._fake_free_mib_table

        self.api = SimpleNamespace(kernel32=kernel32, iphlpapi=iphlpapi)
        win32.set_api(self.api)
        self.addCleanup(win32.set_api, None)

    def _fake_get_system_times(self, idle_p, kernel_p, user_p) -> int:
        for ptr, val in ((idle_p, self.cpu_times[0]), (kernel_p, self.cpu_times[1]), (user_p, self.cpu_times[2])):
            ft = win32.FILETIME.from_address(ctypes.addressof(ptr._obj))
            ft.dwLowDateTime = val & 0xFFFFFFFF
            ft.dwHighDateTime = (val >> 32) & 0xFFFFFFFF
        return 1

    def _fake_mem_status(self, ms_p) -> int:
        ms = win32.MEMORYSTATUSEX.from_address(ctypes.addressof(ms_p._obj))
        ms.dwMemoryLoad = self.mem_load
        return 1

    def _fake_get_if_table2(self, out_p) -> int:
        n = max(1, len(self.if_rows))
        total_size = win32.MIB_IF_TABLE2.Table.offset + n * ctypes.sizeof(win32.MIB_IF_ROW2)
        buf = ctypes.create_string_buffer(total_size)
        self._buf = buf
        addr = ctypes.addressof(buf)
        tbl = win32.MIB_IF_TABLE2.from_address(addr)
        tbl.NumEntries = len(self.if_rows)
        base = addr + win32.MIB_IF_TABLE2.Table.offset
        row_size = ctypes.sizeof(win32.MIB_IF_ROW2)
        for i, (oper, iftype, rx, tx) in enumerate(self.if_rows):
            row = win32.MIB_IF_ROW2.from_address(base + i * row_size)
            row.OperStatus = oper
            row.Type = iftype
            row.InOctets = rx
            row.OutOctets = tx
        ptr_obj = ctypes.c_void_p.from_address(ctypes.addressof(out_p._obj))
        ptr_obj.value = addr
        return win32.NO_ERROR

    def _fake_free_mib_table(self, ptr) -> None:
        self.freed.append(ptr.value if hasattr(ptr, "value") else int(ptr))

    def test_windows_sampler_cpu_net_mem_and_free(self) -> None:
        self.if_rows = [
            (win32.IF_OPER_STATUS_UP, win32.IF_TYPE_SOFTWARE_LOOPBACK, 99999, 99999),  # loopback excluded
            (2, 6, 88888, 88888),  # OperStatus != 1 excluded
            (win32.IF_OPER_STATUS_UP, 6, 1000, 2000),  # Ethernet up
        ]
        wt = WindowsSystemTelemetry(clock=lambda: self.now)
        first = wt.sample()
        self.assertEqual(first.cpu, 0.0)
        self.assertIsNone(first.temp_c)
        self.assertAlmostEqual(first.mem or 0.0, 0.42)
        self.assertEqual(len(self.freed), 1)

        # Advance 1.0 s: idle +750, kernel +1000 (incl. 750 idle => 250 busy), user +500 => 750/1500 = 0.5
        self.now += 1.0
        self.cpu_times = (1750, 3000, 1000)
        self.mem_load = 65
        self.if_rows = [
            (win32.IF_OPER_STATUS_UP, win32.IF_TYPE_SOFTWARE_LOOPBACK, 999999, 999999),
            (2, 6, 999999, 999999),
            (win32.IF_OPER_STATUS_UP, 6, 5096, 3024),
        ]
        second = wt.sample()
        self.assertAlmostEqual(second.cpu, 0.5)
        self.assertIsNone(second.temp_c)
        self.assertAlmostEqual(second.rx_bytes_per_s, 4096.0)
        self.assertAlmostEqual(second.tx_bytes_per_s, 1024.0)
        self.assertAlmostEqual(second.mem or 0.0, 0.65)
        self.assertEqual(len(self.freed), 2)


class OsLayerRegistrationTests(unittest.TestCase):
    def test_capabilities_and_factories(self) -> None:
        self.assertTrue(oslayer.select("linux").caps.telemetry)
        self.assertTrue(oslayer.select("win32").caps.telemetry)
        self.assertFalse(oslayer.select("darwin").caps.telemetry)

        self.assertIsInstance(oslayer.select("linux").system_telemetry(), LinuxSystemTelemetry)
        self.assertIsInstance(oslayer.select("win32").system_telemetry(), WindowsSystemTelemetry)
        null_tel = NullLayer().system_telemetry()
        self.assertIsInstance(null_tel, NullSystemTelemetry)
        self.assertFalse(null_tel.supported)
        self.assertEqual(null_tel.sample(), TelemetrySample())


class ConfigTests(unittest.TestCase):
    def test_defaults_and_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.toml"
            cfg = AppConfig.load(p)
            self.assertTrue(cfg.telemetry.enabled)
            self.assertEqual(cfg.telemetry.hz, 2.0)

            p.write_text("[telemetry]\nenabled = false\nhz = 0.1\n", encoding="utf-8")
            low = AppConfig.load(p)
            self.assertFalse(low.telemetry.enabled)
            self.assertEqual(low.telemetry.hz, 0.5)

            p.write_text("[telemetry]\nenabled = true\nhz = 99\n", encoding="utf-8")
            high = AppConfig.load(p)
            self.assertTrue(high.telemetry.enabled)
            self.assertEqual(high.telemetry.hz, 5.0)

            p.write_text("[telemetry]\nhz = nan\n", encoding="utf-8")
            nan_cfg = AppConfig.load(p)
            self.assertEqual(nan_cfg.telemetry.hz, 2.0)

            # render_toml round-trip
            custom = AppConfig(config_path=p, telemetry=TelemetryConfig(enabled=False, hz=3.5))
            custom.save()
            reloaded = AppConfig.load(p)
            self.assertFalse(reloaded.telemetry.enabled)
            self.assertEqual(reloaded.telemetry.hz, 3.5)


class _FakeTelemetry(SystemTelemetry):
    supported = True

    def __init__(self) -> None:
        self.resets = 0
        self.samples = 0

    def reset(self) -> None:
        self.resets += 1

    def sample(self) -> TelemetrySample:
        self.samples += 1
        return TelemetrySample(cpu=0.25, temp_c=55.0, rx_bytes_per_s=2048.0, tx_bytes_per_s=1024.0, mem=0.5)


class TelemetrySenderTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_stop_pause_idempotency_and_local_udp(self) -> None:
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        rx.bind(("127.0.0.1", 0))
        rx.settimeout(1.0)
        port = rx.getsockname()[1]
        self.addCleanup(rx.close)

        tel = _FakeTelemetry()
        sender = TelemetrySender(tel, hz=5.0, port=port)

        # Idempotent start and stop
        await sender.stop()
        await sender.start("127.0.0.1")
        await sender.start("127.0.0.1")  # idempotent
        self.assertTrue(sender.enabled)
        self.assertEqual(tel.resets, 1)

        data, _ = await asyncio.to_thread(rx.recvfrom, 128)
        self.assertEqual(data, b"T 1 250 550 2 1 500\n")
        self.assertGreaterEqual(sender.packets_sent, 1)

        # Pause suppresses sending; resume resets baseline and sends again
        sender.set_paused(True)
        sender.set_paused(True)
        sent_before = sender.packets_sent
        await asyncio.sleep(0.28)
        self.assertEqual(sender.packets_sent, sent_before)

        sender.set_paused(False)
        sender.set_paused(False)
        self.assertEqual(tel.resets, 2)
        data2, _ = await asyncio.to_thread(rx.recvfrom, 128)
        self.assertEqual(data2, b"T 1 250 550 2 1 500\n")

        await sender.stop()
        await sender.stop()  # idempotent
        self.assertFalse(sender.enabled)
        self.assertIsNone(sender.host)

    async def test_config_disabled_never_starts(self) -> None:
        sent: list[tuple[bytes, tuple[str, int]]] = []

        class FakeSock:
            def sendto(self, data: bytes, addr: tuple[str, int]) -> int:
                sent.append((data, addr))
                return len(data)

            def close(self) -> None:
                pass

        sender = TelemetrySender(_FakeTelemetry(), TelemetryConfig(enabled=False, hz=5.0), socket_factory=FakeSock)
        await sender.start("127.0.0.1")
        self.assertFalse(sender.enabled)
        self.assertEqual(sent, [])
        await sender.stop()


class ControllerTelemetryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name)
        self.cfg_path = d / "lumitron.json"
        self.state_path = d / "state.json"
        self.cfg_path.write_text('{"selection": {"scene": "forest"}}', encoding="utf-8")
        self.ctl = LumitronController(
            lambda: Inputs(),
            config_path=self.cfg_path,
            state_path=self.state_path,
            udp_port=0,
            tcp_port=0,
        )
        self.wants: list[bool] = []

        async def on_want(want: bool) -> None:
            self.wants.append(want)

        self.ctl.on_telemetry_want = on_want

    async def test_wants_telemetry_states_and_callbacks(self) -> None:
        self.assertEqual(TELEMETRY_SCENES, frozenset({"lava"}))
        # No host yet -> False even if selection is lava
        self.ctl.file.selection = "lava"
        self.assertEqual(self.ctl.active_scene(), "lava")
        self.assertFalse(self.ctl.wants_telemetry())

        # Host present before first poll -> falls back to configured selection
        self.ctl.host = "192.168.1.50"
        self.assertTrue(self.ctl.wants_telemetry())
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants, [True])

        # Panel reports another scene -> False
        self.ctl.panel = {"scene": "fire"}
        self.assertEqual(self.ctl.active_scene(), "fire")
        self.assertFalse(self.ctl.wants_telemetry())
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants, [True, False])

        # Random scene rotating into lava -> True
        self.ctl.file.selection = "random"
        self.ctl.panel = {"scene": "random", "playing": "lava"}
        self.assertEqual(self.ctl.active_scene(), "lava")
        self.assertTrue(self.ctl.wants_telemetry())
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants, [True, False, True])

        # Random scene rotating into another scene -> False
        self.ctl.panel = {"scene": "random", "playing": "matrix"}
        self.assertFalse(self.ctl.wants_telemetry())
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants, [True, False, True, False])

        # Temporary play lease into lava while selection is forest -> True
        self.ctl.file.selection = "forest"
        self.ctl.panel = {"scene": "lava"}
        self.assertTrue(self.ctl.wants_telemetry())
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants, [True, False, True, False, True])

        # Lost panel clears want
        self.ctl._lost("timeout")
        self.assertFalse(self.ctl.wants_telemetry())
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants[-1], False)

        # Sleep clears want
        self.ctl.host = "192.168.1.50"
        self.ctl.panel = {"scene": "lava"}
        await self.ctl._sync_telemetry()
        self.assertEqual(self.wants[-1], True)
        await self.ctl.on_sleep("sleep")
        self.assertFalse(self.ctl.wants_telemetry())
        self.assertEqual(self.wants[-1], False)

        # PC link disabled -> False
        self.ctl.on_resume()
        self.ctl.file.pc.enabled = False
        self.assertFalse(self.ctl.wants_telemetry())

    @unittest.skipUnless(HAS_WEBSOCKETS, "daemon requires websockets dependency")
    async def test_daemon_wiring_and_status(self) -> None:
        from lumitron_host.daemon import LGC6Daemon

        d = LGC6Daemon.__new__(LGC6Daemon)
        d.cfg = AppConfig(telemetry=TelemetryConfig(enabled=True, hz=5.0))
        d.os = SimpleNamespace(name="linux", caps=SimpleNamespace(telemetry=True))
        d.screen_locked = False
        d.suspending = False
        d.mouse_tracker = mock.Mock()
        d.screen_mirror = mock.Mock()
        d.lumitron = SimpleNamespace(host="127.0.0.1")
        d.telemetry_sender = TelemetrySender(_FakeTelemetry(), d.cfg.telemetry, port=TELEMETRY_PORT,
                                             socket_factory=lambda: mock.Mock())

        await d._set_telemetry_streaming(True)
        self.assertTrue(d.telemetry_sender.enabled)
        self.assertEqual(d.telemetry_sender.host, "127.0.0.1")

        d.screen_locked = True
        d._sync_mouse_pause()
        self.assertTrue(d.telemetry_sender.paused)

        d.screen_locked = False
        d._sync_mouse_pause()
        self.assertFalse(d.telemetry_sender.paused)

        state = d.telemetry_sender.get_state()
        self.assertEqual(state["udp_port"], TELEMETRY_PORT)
        self.assertTrue(state["active"])

        await d._set_telemetry_streaming(False)
        self.assertFalse(d.telemetry_sender.enabled)


if __name__ == "__main__":
    unittest.main()
