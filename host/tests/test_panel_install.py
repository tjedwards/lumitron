"""Blank-board install (panel_install.py) and its place in "Set up panel" (panel_setup.py, setup_cmd.py): the signed
release feed, the MicroPython image, the esptool wrapper, the install over the raw REPL (fake_board.py) and the
whole flow with the network, esptool and USB enumeration stubbed out."""

import ast
import asyncio
import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from fake_board import FakeBoard  # noqa: E402
from test_panel_setup import factory as client_factory  # noqa: E402  (the panel answering on the LAN)

from lumitron_host import host_update as hu  # noqa: E402
from lumitron_host import panel_install as pi  # noqa: E402
from lumitron_host import panel_setup as ps  # noqa: E402
from lumitron_host import panel_usb as pu  # noqa: E402
from lumitron_host.cli import build_parser  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "firmware" / "tools"))
import ota_manifest as om  # noqa: E402  (the signing side of the feed)

SEED = bytes(range(32))
PUB = om.public_key(SEED).hex()
FEED = "https://feed.test/lumitron"
IMAGE = b"\xe9MicroPython image" * 100
MP = {"version": "1.29.0", "build": "ESP32_GENERIC_S3", "sha256": hashlib.sha256(IMAGE).hexdigest()}
FILES = {"lumitron_coord.mpy": b"coord" * 3000, "devices.mpy": b"devices" * 10, "demo_fire.mpy": b"\x00fire" * 2000}
PASSWORD = "correct horse"


def make_feed(channel="stable", files=None, seed=SEED, micropython=None, version="0.6.0", min_boot=1):
    files = FILES if files is None else files
    m = om.build_manifest(files, version, channel, 1, 11014, micropython or MP, min_boot=min_boot)
    return m, om.signed_feed(m, seed)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeOpener:
    def __init__(self, routes):
        self.routes = routes
        self.urls = []

    def open(self, req, timeout=None):
        url = req.full_url
        self.urls.append(url)
        if url not in self.routes:
            raise OSError(f"404 {url}")
        return FakeResp(self.routes[url])


def routes_for(channel="stable", files=None, **kw):
    files = FILES if files is None else files
    m, feed = make_feed(channel, files, **kw)
    base = f"{FEED}/{channel}/"
    r = {base + "firmware.json": feed}
    r.update({f"{base}{m['files_base']}{p}": d for p, d in files.items()})
    r[pi.MICROPYTHON_IMAGES[(MP["build"], MP["version"])]] = IMAGE
    return r


def release(channel="stable"):
    return pi.fetch_release(channel, feed_url=FEED, opener=FakeOpener(routes_for(channel)), public_key=PUB)


class SyncTests(unittest.TestCase):
    def test_boot_layer_matches_firmware(self):
        for name, src in (("slotboot.py", "slotboot.py"), ("boot.py", "boot.py"), ("main.py", "slot_main.py")):
            self.assertEqual(pi.boot_file(name), (REPO / "firmware" / src).read_bytes(),
                             f"lumitron_assets/panel_boot/{name} differs from firmware/{src}: copy it over")

    def test_boot_version_read_from_slotboot(self):
        self.assertGreaterEqual(pi.boot_version(), 1)

    def test_micropython_image_known_for_the_pinned_build(self):
        tree = ast.parse((REPO / "firmware" / "tools" / "bundle.py").read_text())
        mp = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                  and getattr(n.targets[0], "id", None) == "MICROPYTHON")
        self.assertIn((mp["build"], mp["version"]), pi.MICROPYTHON_IMAGES)
        url = pi.MICROPYTHON_IMAGES[(mp["build"], mp["version"])]
        self.assertTrue(url.startswith("https://micropython.org/") and url.endswith(f"-v{mp['version']}.bin"))

    def test_release_key_matches_host_update(self):
        self.assertEqual(json.loads(pi.ota_key_bytes()), {"ed25519": hu.RELEASE_PUBLIC_KEY, "name": "release"})


class BlankTests(unittest.TestCase):
    def test_is_blank(self):
        port = lambda vid, pid: SimpleNamespace(vid=vid, pid=pid)  # noqa: E731
        self.assertTrue(pi.is_blank(port(0x303A, 0x1001)))   # ESP32-S3 USB serial/JTAG (no MicroPython)
        self.assertFalse(pi.is_blank(port(0x303A, 0x4001)))  # MicroPython: a panel, never erased
        self.assertFalse(pi.is_blank(port(0x10C4, 0xEA60)))  # some other USB serial adapter
        self.assertFalse(pi.is_blank(port(0x303A, None)))

    def test_wait_for_micropython(self):
        seq = [[], [SimpleNamespace(device="/dev/ttyACM0", vid=0x303A, pid=0x1001)],
               [SimpleNamespace(device="/dev/ttyACM1", vid=0x303A, pid=0x4001)]]
        got = pi.wait_for_micropython(10, find_ports=lambda: seq.pop(0), sleep=lambda s: None)
        self.assertEqual(got, "/dev/ttyACM1")
        clock = iter(range(0, 1000, 5))
        self.assertIsNone(pi.wait_for_micropython(10, find_ports=lambda: [], sleep=lambda s: None,
                                                  monotonic=lambda: next(clock)))


class ReleaseTests(unittest.TestCase):
    def test_fetch_release_verifies_everything(self):
        rel = release()
        self.assertEqual(rel.version, "0.6.0")
        self.assertEqual(rel.channel, "stable")
        self.assertEqual(rel.files, FILES)
        self.assertTrue(rel.feed.startswith(b'{"manifest":'))

    def test_bad_signature(self):
        r = routes_for()
        r[f"{FEED}/stable/firmware.json"] = make_feed(seed=bytes(range(1, 33)))[1]
        with self.assertRaisesRegex(pi.InstallError, "bad signature"):
            pi.fetch_release("stable", feed_url=FEED, opener=FakeOpener(r), public_key=PUB)

    def test_wrong_channel(self):
        r = routes_for()
        r[f"{FEED}/stable/firmware.json"] = make_feed("beta")[1]
        with self.assertRaisesRegex(pi.InstallError, "channel"):
            pi.fetch_release("stable", feed_url=FEED, opener=FakeOpener(r), public_key=PUB)

    def test_tampered_file(self):
        r = routes_for()
        m, _ = make_feed()
        r[f"{FEED}/stable/{m['files_base']}devices.mpy"] = b"devices" * 9 + b"evil!!!"
        with self.assertRaisesRegex(pi.InstallError, "devices.mpy"):
            pi.fetch_release("stable", feed_url=FEED, opener=FakeOpener(r), public_key=PUB)

    def test_oversized_file(self):
        r = routes_for()
        m, _ = make_feed()
        r[f"{FEED}/stable/{m['files_base']}devices.mpy"] = b"devices" * 11
        with self.assertRaisesRegex(pi.InstallError, "larger than expected"):
            pi.fetch_release("stable", feed_url=FEED, opener=FakeOpener(r), public_key=PUB)

    def test_plain_http_feed_refused(self):
        with self.assertRaisesRegex(pi.InstallError, "https"):
            pi.fetch_release("stable", feed_url="http://feed.test/x", opener=FakeOpener({}), public_key=PUB)

    def test_reserved_path_in_manifest(self):
        m, _ = make_feed()
        m["files"].append({"path": "main.py", "size": 1, "sha256": "0" * 64})
        self.assertIn("file path 'main.py'", pi.check_manifest(m))


class ImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_download_then_reuse(self):
        rel = release()
        opener = FakeOpener(routes_for())
        p = pi.fetch_micropython(rel, dest_dir=self.dir, opener=opener)
        self.assertEqual(p.read_bytes(), IMAGE)
        self.assertEqual(len(opener.urls), 1)
        self.assertEqual(pi.fetch_micropython(rel, dest_dir=self.dir, opener=opener), p)
        self.assertEqual(len(opener.urls), 1)   # verified cached copy: no second download
        p.write_bytes(b"corrupted")
        self.assertEqual(pi.fetch_micropython(rel, dest_dir=self.dir, opener=opener).read_bytes(), IMAGE)
        self.assertEqual(len(opener.urls), 2)

    def test_hash_mismatch_keeps_nothing(self):
        r = routes_for()
        r[pi.MICROPYTHON_IMAGES[(MP["build"], MP["version"])]] = IMAGE + b"x"
        with self.assertRaisesRegex(pi.InstallError, "sha256"):
            pi.fetch_micropython(release(), dest_dir=self.dir, opener=FakeOpener(r))
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_unknown_micropython_version(self):
        rel = release()
        rel.manifest["micropython"] = dict(MP, version="9.9.9")
        with self.assertRaisesRegex(pi.InstallError, "update the app"):
            pi.fetch_micropython(rel, dest_dir=self.dir, opener=FakeOpener({}))

    def test_unpinned_image_refused(self):
        rel = release()
        rel.manifest["micropython"] = dict(MP, sha256="unpinned")
        with self.assertRaisesRegex(pi.InstallError, "pin"):
            pi.fetch_micropython(rel, dest_dir=self.dir, opener=FakeOpener({}))


class FlashTests(unittest.TestCase):
    def test_output_captured_and_errors_explained(self):
        def noisy(port, image):
            print("esptool chatter")
            raise RuntimeError("Failed to connect to ESP32-S3")

        out = io.StringIO()
        with redirect_stdout(out), self.assertLogs("lumitron_host.panel_install", "WARNING") as logs:
            with self.assertRaisesRegex(pi.InstallError, "BOOT button"):
                pi.flash("/dev/ttyACM0", Path("x.bin"), run=noisy)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("esptool chatter", "\n".join(logs.output))

    def test_system_exit_from_esptool(self):
        def bail(port, image):
            raise SystemExit(2)

        with self.assertRaises(pi.InstallError), self.assertLogs("lumitron_host.panel_install", "WARNING"):
            pi.flash("COM5", Path("x.bin"), run=bail)

    def test_works_without_stdout(self):
        calls = []
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            pi.flash("COM5", Path("x.bin"), run=lambda port, image: (print("progress"), calls.append(port)))
        self.assertEqual(calls, ["COM5"])


class FastSleep(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(time, "sleep", lambda s: None)
        p.start()
        self.addCleanup(p.stop)


class ReopenableBoard(FakeBoard):
    """A real serial port can be closed and opened again (the install, then the setup); the fake's close is final."""

    def close(self):
        pass


def fresh_board(**kw):
    """A board just flashed with MicroPython: a default boot.py, nothing else."""
    return ReopenableBoard(files={"/boot.py": b"# This file is executed on every boot\n"}, **kw)


class InstallTests(FastSleep):
    def test_install_release(self):
        b = fresh_board()
        rel = release()
        seen = []
        panel = pu.Panel.open("x", b)
        pi.install_release(panel, rel, progress=lambda d, t: seen.append((d, t)), public_key=PUB)
        panel.close()
        for p, data in FILES.items():
            self.assertEqual(b.fs[f"/slot_a/{p}"], data)
        self.assertEqual(b.fs["/slot_a/manifest.json"], rel.feed)
        self.assertEqual(json.loads(b.fs["/slot.json"])["active"], "a")
        self.assertIsNone(json.loads(b.fs["/slot.json"])["trials_left"])   # committed: nothing to roll back to
        self.assertEqual(json.loads(b.fs["/ota_key.json"]), {"ed25519": PUB, "name": "release"})
        self.assertEqual(b.fs["/boot.py"], (REPO / "firmware" / "boot.py").read_bytes())
        self.assertEqual(b.fs["/main.py"], (REPO / "firmware" / "slot_main.py").read_bytes())
        self.assertEqual(b.fs["/slotboot.py"], (REPO / "firmware" / "slotboot.py").read_bytes())
        self.assertFalse([p for p in b.fs if p.endswith(".tmp")])
        self.assertEqual(seen[-1][0], seen[-1][1])
        order = [p for p in self._written(b)]
        self.assertLess(order.index("/slot_a/manifest.json"), order.index("/slot.json"))
        self.assertEqual(order[-1], "/main.py")

    @staticmethod
    def _written(b):
        out = []
        for src in b.execs:
            if "os.rename(" in src:
                dst = src.split("os.rename(")[1].split(", ")[1].split(")")[0].strip("'")
                out.append(dst)
        return out

    def test_large_files_go_in_pieces(self):
        b = fresh_board()
        panel = pu.Panel.open("x", b)
        data = bytes(range(256)) * 100   # 25.6 KB -> 5 snippets
        panel.write_file_atomic("/slot_a/big.mpy", data)
        self.assertEqual(b.fs["/slot_a/big.mpy"], data)
        writes = [s for s in b.execs if "/slot_a/big.mpy.tmp', 'wb'" in s or "/slot_a/big.mpy.tmp', 'ab'" in s]
        self.assertEqual(len(writes), 5)
        self.assertTrue(all(len(s) < 12000 for s in writes))

    def test_wrong_micropython_refused_before_writing(self):
        b = fresh_board()
        rel = release()
        rel.manifest["mpy"] = 6
        panel = pu.Panel.open("x", b)
        with self.assertRaisesRegex(pi.InstallError, "needs"):
            pi.install_release(panel, rel)
        self.assertEqual(set(b.fs), {"/boot.py"})

    def test_newer_boot_layer_needed(self):
        rel = release()
        rel.manifest["min_boot"] = pi.boot_version() + 1
        with self.assertRaisesRegex(pi.InstallError, "update the app"):
            pi.install_release(pu.Panel.open("x", fresh_board()), rel)

    def test_wipe_filesystem_removes_everything_except_boot_py(self):
        b = fresh_board()
        b.fs["/slot_a/old.mpy"] = b"1"
        b.fs["/slot_b/old.mpy"] = b"2"
        b.fs["/lumitron.json"] = b"{}"
        b.fs["/device.json"] = b"{}"
        b.fs["/ota_key.json"] = b"{}"
        b.fs["/main.py"] = b"x"
        panel = pu.Panel.open("x", b)
        pi.wipe_filesystem(panel)
        self.assertEqual(set(b.fs), {"/boot.py"})
        self.assertEqual(b.dirs, {"/"})


BLANK = pu.PortInfo("/dev/ttyACM0", "USB JTAG/serial debug unit", 0x303A, 0x1001, None)
PANEL = pu.PortInfo("/dev/ttyACM0", "Board in FS mode", 0x303A, 0x4001, None)
HW = {"profile": "21x32", "power": {"sense_pin": 4, "usb_total_ma": 650}}


class FlowTests(FastSleep):
    def setUp(self):
        super().setUp()
        self.board = fresh_board()
        self.flashed = []
        self.ports = [BLANK]
        rel = release()
        img = Path(tempfile.mkdtemp()) / "mp.bin"
        img.write_bytes(IMAGE)
        self.addCleanup(img.unlink)
        for name, fn in (("port_info", lambda port, find_ports=None: next(
                                (p for p in self.ports if p.device == port), None)),
                         ("fetch_release", lambda channel, **kw: rel),
                         ("fetch_micropython", lambda r, **kw: img),
                         ("flash", lambda port, image, run=None: self.flashed.append((port, image))),
                         ("wait_for_micropython", lambda *a, **kw: "/dev/ttyACM1")):
            p = mock.patch.object(pi, name, fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(pi, "ota_key_bytes", lambda public_key=None: pi.json.dumps(
            {"ed25519": PUB, "name": "release"}).encode())
        p.start()
        self.addCleanup(p.stop)

    def run_setup(self, req):
        steps, saved = [], []

        async def save(device_id, token):
            saved.append((device_id, token))

        res = asyncio.run(ps.run_setup(req, lambda s, st, d: steps.append((s, st, d)), save, self.board, 5.0,
                                       client_factory()))
        return res, steps, saved

    def test_blank_board_full_setup(self):
        req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), hardware=HW, install=True,
                              channel="beta")
        res, steps, saved = self.run_setup(req)
        self.assertTrue(res.paired, res.message)
        self.assertEqual(self.flashed[0][0], "/dev/ttyACM0")
        self.assertEqual(req.port, "/dev/ttyACM1")   # the rest ran on the MicroPython port
        done = [s for s, st, _ in steps if st == "done"]
        self.assertEqual(done[:6], ["release", "image", "flash", "install", "connect", "check"])
        dev = json.loads(self.board.fs["/device.json"])
        self.assertEqual(dev["profile"], "21x32")
        self.assertEqual(dev["power"], {"sense_pin": 4, "usb_total_ma": 650})
        self.assertEqual(dev["channel"], "beta")
        self.assertEqual(dev["wifi"], {"ssid": "Home", "password": PASSWORD})
        self.assertEqual(saved[0][1], dev["control_token"])
        self.assertIn("/slot_a/lumitron_coord.mpy", self.board.fs)

    def test_a_panel_is_never_erased(self):
        self.ports = [PANEL]
        req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), hardware=HW, install=True)
        with self.assertRaisesRegex(ps.SetupError, "nothing was erased"):
            self.run_setup(req)
        self.assertEqual(self.flashed, [])

    def test_install_needs_hardware(self):
        req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), install=True)
        with self.assertRaisesRegex(ps.SetupError, "panel size"):
            self.run_setup(req)
        self.assertEqual(self.flashed, [])

    def test_failed_flash_marks_the_step(self):
        def boom(port, image, run=None):
            raise pi.InstallError("flashing the board failed (no answer)")

        with mock.patch.object(pi, "flash", boom):
            req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), hardware=HW, install=True)
            with self.assertRaises(ps.SetupError):
                self.run_setup(req)

    def test_probe_reports_a_blank_board_without_opening_it(self):
        got = ps.probe("/dev/ttyACM0", self.board)
        self.assertTrue(got["board"]["blank"])
        self.assertEqual(got["board"]["usb_id"], "303a:1001")
        self.assertEqual(got["networks"], [])
        self.assertIn("presets", got["hardware"])
        self.assertEqual(self.board.execs, [])

    def test_reinstall_matching_micropython_wipes_and_installs_without_esptool(self):
        self.ports = [PANEL]
        self.board.fs["/slot_b/stale.mpy"] = b"stale"
        self.board.fs["/lumitron.json"] = b'{"selection":{"scene":"fire"}}'
        self.board.fs["/device.json"] = b'{"control_token":"oldtoken123456789012","name":"old"}'
        req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), hardware=HW, reinstall=True,
                              channel="stable")
        res, steps, saved = self.run_setup(req)
        self.assertTrue(res.paired, res.message)
        self.assertEqual(self.flashed, [])
        self.assertIn(("image", "skipped", "MicroPython 1.29.0 already installed"), steps)
        self.assertIn(("flash", "done", "board storage wiped"), steps)
        self.assertNotIn("/slot_b/stale.mpy", self.board.fs)
        self.assertNotIn("/lumitron.json", self.board.fs)
        self.assertIn("/slot_a/lumitron_coord.mpy", self.board.fs)
        dev = json.loads(self.board.fs["/device.json"])
        self.assertNotEqual(dev["control_token"], "oldtoken123456789012")
        self.assertEqual(dev["channel"], "stable")
        self.assertEqual(dev["wifi"], {"ssid": "Home", "password": PASSWORD})
        self.assertEqual(saved[0][1], dev["control_token"])

    def test_reinstall_mismatched_micropython_enters_bootloader_and_flashes(self):
        self.ports = [PANEL]
        old_board = ReopenableBoard(files={"/boot.py": b""}, mpy=6, mp_version=(1, 24, 0, ""))
        self.board = old_board
        new_board = fresh_board()

        def fake_flash(port, image, run=None):
            self.flashed.append((port, image))
            self.board = new_board

        req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), hardware=HW, reinstall=True,
                              channel="stable")
        steps, saved = [], []

        async def save(device_id, token):
            saved.append((device_id, token))

        with mock.patch.object(pi, "wait_for_bootloader", lambda *a, **kw: "/dev/ttyACM0"), \
                mock.patch.object(pi, "flash", fake_flash):
            # Panel.open uses the transport we pass: swap via a small proxy
            class SwapTransport:
                def __getattr__(_, name):
                    return getattr(self.board, name)

            res = asyncio.run(ps.run_setup(req, lambda s, st, d: steps.append((s, st, d)), save, SwapTransport(), 5.0,
                                           client_factory()))
        self.assertTrue(res.paired, res.message)
        self.assertTrue(old_board.bootloader_scheduled)
        self.assertEqual(len(self.flashed), 1)
        self.assertIn("/slot_a/lumitron_coord.mpy", new_board.fs)

    def test_reinstall_bootloader_failure_explains_boot_button(self):
        self.ports = [PANEL]
        self.board = ReopenableBoard(files={"/boot.py": b""}, mpy=6, mp_version=(1, 24, 0, ""), has_bootloader=False)
        req = ps.SetupRequest("/dev/ttyACM0", "Home", PASSWORD, (-6, True), hardware=HW, reinstall=True)
        with self.assertRaisesRegex(ps.SetupError, "BOOT button"):
            self.run_setup(req)
        self.assertEqual(self.flashed, [])


class ServiceTests(unittest.TestCase):
    def test_request_validation(self):
        base = {"port": "/dev/ttyACM0", "ssid": "Home", "password": PASSWORD, "tz_offset": -6}
        req, why = ps.SetupService._request(dict(base, install=True))
        self.assertIsNone(req)
        self.assertIn("hardware", why)
        req, why = ps.SetupService._request(dict(base, install=True, hardware=HW, channel="nightly"))
        self.assertIsNone(req)
        self.assertIn("channel", why)
        req, why = ps.SetupService._request(dict(base, install="yes", hardware=HW))
        self.assertIsNone(req)
        req, why = ps.SetupService._request(dict(base, install=True, hardware=HW, channel="beta"))
        self.assertEqual((req.install, req.channel, why), (True, "beta", ""))
        req, _ = ps.SetupService._request(base)
        self.assertEqual((req.install, req.channel, req.reinstall), (False, "stable", False))
        # reinstall validation
        req, why = ps.SetupService._request(dict(base, reinstall=True))
        self.assertIsNone(req)
        self.assertIn("hardware", why)
        req, why = ps.SetupService._request({"port": "/dev/ttyACM0", "reinstall": True, "hardware": HW})
        self.assertIsNone(req)
        self.assertIn("Wi-Fi", why)
        req, why = ps.SetupService._request(dict(base, reinstall="yes", hardware=HW))
        self.assertIsNone(req)
        req, why = ps.SetupService._request(dict(base, reinstall=True, hardware=HW, channel="beta"))
        self.assertEqual((req.reinstall, req.channel, why), (True, "beta", ""))


class CliTests(unittest.TestCase):
    def test_parser(self):
        a = build_parser().parse_args(["setup", "--install", "--profile", "21x31", "--power", "usb-only",
                                       "--channel", "beta"])
        self.assertEqual((a.install, a.profile, a.power, a.channel), (True, "21x31", "usb-only", "beta"))
        a = build_parser().parse_args(["setup"])
        self.assertEqual((a.install, a.profile, a.power, a.channel), (False, None, None, "stable"))

    def test_blank_board_declined_changes_nothing(self):
        from lumitron_host import setup_cmd

        args = build_parser().parse_args(["setup", "--port", "/dev/ttyACM0", "--ssid", "Home"])
        blank = {"board": {"blank": True, "usb_id": "303a:1001"}, "networks": [], "hardware": ps.hardware_info()}
        with mock.patch.object(ps, "probe", return_value=blank), \
                mock.patch.object(setup_cmd, "_ask", return_value="no"), \
                mock.patch.object(ps, "run_setup") as run, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup_cmd.run(None, args), 1)
        run.assert_not_called()
        self.assertIn("ERASE", out.getvalue())

    def test_blank_board_install_request(self):
        from lumitron_host import setup_cmd

        args = build_parser().parse_args(["setup", "--port", "/dev/ttyACM0", "--ssid", "Home", "--install",
                                          "--tz-offset", "-6", "--no-us-dst"])
        blank = {"board": {"blank": True, "usb_id": "303a:1001"}, "networks": [], "hardware": ps.hardware_info()}
        got = {}

        async def fake_run(req, progress, save, find_timeout=None):
            got["req"] = SimpleNamespace(**vars(req))
            return ps.SetupResult("a1b2", "0.6.0", "192.168.1.77", True, "ok")

        with mock.patch.object(ps, "probe", return_value=blank), \
                mock.patch("getpass.getpass", return_value=PASSWORD), \
                mock.patch.object(ps, "run_setup", fake_run), redirect_stdout(io.StringIO()):
            self.assertEqual(setup_cmd.run(None, args), 0)
        req = got["req"]
        self.assertTrue(req.install)
        self.assertEqual(req.hardware, {"profile": "21x32", "power": {"sense_pin": 4, "usb_total_ma": 650}})
        self.assertEqual(req.channel, "stable")

    def test_cli_reset_flag_and_confirmation(self):
        from lumitron_host import setup_cmd

        a = build_parser().parse_args(["setup", "--reset", "--yes", "--channel", "beta"])
        self.assertEqual((a.reset, a.yes, a.channel), (True, True, "beta"))
        board_info = {"board": {"blank": False, "device_id": "a1b2", "version": "0.5.0", "micropython": "1.29.0",
                                "supports_setup": False, "profile": "21x32", "power": HW["power"]},
                      "networks": [], "hardware": ps.hardware_info()}
        # Declined confirmation changes nothing
        args_no = build_parser().parse_args(["setup", "--port", "/dev/ttyACM0", "--ssid", "Home", "--reset"])
        with mock.patch.object(ps, "probe", return_value=board_info), \
                mock.patch.object(setup_cmd, "_ask", return_value="no"), \
                mock.patch.object(ps, "run_setup") as run, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup_cmd.run(None, args_no), 1)
        run.assert_not_called()
        self.assertIn("WIPE", out.getvalue())

        # --reset --keep-wifi refused
        args_bad = build_parser().parse_args(["setup", "--port", "/dev/ttyACM0", "--reset", "--keep-wifi", "--yes"])
        with mock.patch.object(ps, "probe", return_value=board_info), \
                mock.patch.object(ps, "run_setup") as run, redirect_stdout(io.StringIO()):
            self.assertEqual(setup_cmd.run(None, args_bad), 1)
        run.assert_not_called()

        # --reset --yes builds reinstall=True request
        args_yes = build_parser().parse_args(["setup", "--port", "/dev/ttyACM0", "--ssid", "Home", "--reset",
                                              "--yes", "--tz-offset", "-6", "--no-us-dst"])
        got = {}

        async def fake_run(req, progress, save, find_timeout=None):
            got["req"] = SimpleNamespace(**vars(req))
            return ps.SetupResult("a1b2", "0.6.0", "192.168.1.77", True, "ok")

        with mock.patch.object(ps, "probe", return_value=board_info), \
                mock.patch("getpass.getpass", return_value=PASSWORD), \
                mock.patch.object(ps, "run_setup", fake_run), redirect_stdout(io.StringIO()):
            self.assertEqual(setup_cmd.run(None, args_yes), 0)
        self.assertTrue(got["req"].reinstall)
        self.assertFalse(got["req"].install)
        self.assertEqual(got["req"].hardware, HW)


if __name__ == "__main__":
    unittest.main()
