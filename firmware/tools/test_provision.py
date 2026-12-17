#!/usr/bin/env python3
"""
tools/test_provision.py -- Unit tests for tools/provision.py and ota_dev.py redaction/backup.

No hardware, no serial ports, no network: uses an in-memory FakeBoard and fake urllib/esptool.
"""

import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

TOOLS = os.path.dirname(os.path.abspath(__file__))
FIRMWARE = os.path.dirname(TOOLS)
for _p in (TOOLS, FIRMWARE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bundle  # noqa: E402
import ota_dev  # noqa: E402
import ota_manifest as om  # noqa: E402
import provision  # noqa: E402

TEST_DEV_SEED = bytes.fromhex("11" * 32)
TEST_REL_SEED = bytes.fromhex("22" * 32)
TEST_REL_PUB = om.public_key(TEST_REL_SEED).hex()


class FakeBoard:
    """In-memory Board double implementing every Board method without serial I/O."""

    def __init__(self, port="/dev/ttyFAKE0", files=None, dev_id="aabbccddeeff", repl_alive=True, mpy=None, free=1_500_000):
        self.port = port
        self.files = dict(files or {})
        self.dev_id = dev_id
        self.repl_alive = repl_alive
        self.ops = []
        self.board_info = {
            "mpy": bundle.MICROPYTHON["mpy"] if mpy is None else mpy,
            "version": bundle.MICROPYTHON["version"],
            "build": bundle.MICROPYTHON["build"],
            "free": free,
        }

    def _require_repl(self):
        if not self.repl_alive:
            raise SystemExit("mpremote exec failed: no REPL response (ROM download mode or blank board)")

    def listing(self):
        self._require_repl()
        return {p: (len(d), hashlib.sha256(d).hexdigest()) for p, d in self.files.items()}

    def read_json(self, path):
        self._require_repl()
        raw = self.files.get(path)
        if raw is None:
            return None
        return json.loads(raw.decode("utf-8"))

    def exec(self, code):
        self._require_repl()
        if "statvfs" in code and "_mpy" in code:
            return json.dumps(self.board_info) + "\n"
        if "unique_id" in code:
            return self.dev_id + "\n"
        m = re.search(r"open\((['\"])([^'\"]+)\1,\s*'rb'\)", code)
        if m and "b2a_base64" in code:
            raw = self.files.get(m.group(2))
            if raw is None:
                return "-\n"
            return base64.b64encode(raw).decode("ascii") + "\n"
        raise AssertionError("unexpected FakeBoard.exec code: %r" % (code,))

    def install_slot(self, target, feed_bytes, files, trials, version=None):
        self._require_repl()
        self.ops.append(("install_slot", target, trials, version))
        prefix = "/slot_%s/" % target
        for k in [p for p in self.files if p.startswith(prefix)]:
            del self.files[k]
        for p, data in files.items():
            self.files[prefix + p] = data
        self.files[prefix + "manifest.json"] = feed_bytes
        st = self.read_json("/slot.json")
        if not isinstance(st, dict) or st.get("active") not in ("a", "b"):
            st = {"active": None, "prev": None, "trials_left": None, "bad": [], "event": None, "hold": False}
        old = st["active"]
        st["prev"] = old if old != target else st.get("prev")
        st["active"] = target
        st["trials_left"] = trials
        st["event"] = None
        st["hold"] = False
        st["bad"] = [v for v in (st.get("bad") or []) if v != version]
        self.files["/slot.json"] = json.dumps(st).encode("utf-8")

    def put_bytes(self, path, data):
        self._require_repl()
        self.ops.append(("put_bytes", path))
        self.files[path] = data

    def read_device_json(self):
        self._require_repl()
        raw = self.files.get("/device.json")
        if raw is None:
            return None
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("device.json is not a JSON object")
        return obj

    def write_device_json(self, obj):
        self._require_repl()
        self.ops.append(("write_device_json", dict(obj)))
        self.files["/device.json"] = json.dumps(obj, separators=(",", ":")).encode("utf-8")

    def device_id(self):
        self._require_repl()
        return self.dev_id

    def backup_to(self, dest_dir):
        self._require_repl()
        self.ops.append(("backup_to", dest_dir))
        return provision.Board.backup_to(self, dest_dir)

    def reset(self):
        self._require_repl()
        self.ops.append(("reset",))


def make_fake_bundle(version="0.5.0", channel="stable", seed=TEST_DEV_SEED, created="2026-12-11T00:00:00Z",
                     extra=b"v1"):
    files = {
        "lumitron_coord.mpy": b"MPY_COORD_" + extra,
        "devices.mpy": b"MPY_DEV_" + extra,
        "demo_wordmark.mpy": b"MPY_WORDMARK_" + extra,
    }
    mp = dict(bundle.MICROPYTHON)
    m = om.build_manifest(
        files,
        version=version,
        channel=channel,
        proto=bundle.PROTO,
        mpy=mp["mpy"],
        micropython={"version": mp["version"], "build": mp["build"], "sha256": mp["sha256"]},
        entry=bundle.OTA_ENTRY,
        created=created,
        notes="test build",
    )
    feed = om.signed_feed(m, seed)
    return m, feed, files


class FakeResponse:
    def __init__(self, data, status=200):
        self._buf = io.BytesIO(data)
        self.status = status

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def make_fake_urlopen(routes):
    def _urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url not in routes:
            raise provision.urllib.error.URLError("404 %s" % url)
        val = routes[url]
        if isinstance(val, tuple):
            return FakeResponse(val[0], status=val[1])
        return FakeResponse(val)

    return _urlopen


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="lumitron_test_prov_")
        self.addCleanup(self.tmp.cleanup)
        self.backup_root = os.path.join(self.tmp.name, "backups")
        self.bin_path = os.path.join(self.tmp.name, "mp.bin")
        with open(self.bin_path, "wb") as fh:
            fh.write(b"FAKE_MICROPYTHON_ESP32_S3_IMAGE_BYTES")
        self.bin_sha = hashlib.sha256(b"FAKE_MICROPYTHON_ESP32_S3_IMAGE_BYTES").hexdigest()
        self._build_counter = 0

    def _build_fn(self, extra=b"v1"):
        def _build(version, channel, out_dir=None, seed=TEST_DEV_SEED):
            self._build_counter += 1
            created = "2026-12-11T00:00:%02dZ" % (self._build_counter % 60)
            return make_fake_bundle(version=version, channel=channel, seed=seed, created=created, extra=extra)

        return _build

    def _run(self, argv, board, **kw):
        out = io.StringIO()
        err = io.StringIO()
        defaults = dict(
            board=board,
            backup_root=self.backup_root,
            build_fn=self._build_fn(),
            seed_fn=lambda: TEST_DEV_SEED,
            networks_file=os.path.join(self.tmp.name, "no-networks.txt"),   # never the real one
        )
        defaults.update(kw)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = provision.main(argv, **defaults)
        return rc, out.getvalue(), err.getvalue()

    # --- Flash tests ---
    def test_unpinned_refused_and_allow_unpinned(self):
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x32", "name": "gift-1"}).encode()})
        esptool_calls = []

        def fake_run(cmd, check=False):
            esptool_calls.append(cmd)
            if "erase_flash" in cmd:
                board.files.clear()
            return types.SimpleNamespace(returncode=0)

        ports = [types.SimpleNamespace(device="/dev/ttyFAKE9", espressif=True, vid=0x303A, pid=0x4001)]
        with mock.patch.dict(bundle.MICROPYTHON, {"sha256": "unpinned"}):
            # 1. Refused without --allow-unpinned
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--yes", "--version", "0.5.0"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=fake_run,
                find_ports_fn=lambda: ports,
                sleep_fn=lambda s: None,
            )
            self.assertEqual(rc, 1)
            self.assertIn("unpinned", err)
            self.assertIn(self.bin_sha, err)
            self.assertEqual(esptool_calls, [])

            # 2. Allowed with --allow-unpinned: prints bin sha256, runs erase_flash then write_flash,
            #    follows re-enumerated port, restores device.json from backup!
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--allow-unpinned", "--yes",
                 "--version", "0.5.0"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=fake_run,
                find_ports_fn=lambda: ports,
                sleep_fn=lambda s: None,
            )
            self.assertEqual(rc, 0, msg=err)
            self.assertIn(self.bin_sha, out)
            self.assertEqual(len(esptool_calls), 2)
            self.assertEqual(esptool_calls[0], ["esptool", "--chip", "esp32s3", "--port", "/dev/ttyFAKE0",
                                                "--after", "no_reset", "erase_flash"])
            self.assertEqual(esptool_calls[1], ["esptool", "--chip", "esp32s3", "--port", "/dev/ttyFAKE0",
                                                "write_flash", "0x0", self.bin_path])
            self.assertEqual(board.port, "/dev/ttyFAKE9")
            dev = board.read_device_json()
            self.assertEqual(dev["profile"], "21x32")
            self.assertEqual(dev["name"], "gift-1")
            self.assertIn("control_token", dev)

    def test_flash_sha_mismatch_refused(self):
        board = FakeBoard()
        calls = []
        with mock.patch.dict(bundle.MICROPYTHON, {"sha256": "0" * 64}):
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--allow-unpinned", "--yes"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=lambda cmd, check=False: calls.append(cmd) or types.SimpleNamespace(returncode=0),
            )
        self.assertEqual(rc, 1)
        self.assertIn("mismatch", err)
        self.assertEqual(calls, [])

    def test_flash_refused_without_backup_unless_blank_board(self):
        board = FakeBoard(repl_alive=False)
        calls = []

        def fake_run(cmd, check=False):
            calls.append(cmd)
            if "write_flash" in cmd:
                board.repl_alive = True
            return types.SimpleNamespace(returncode=0)

        ports = [types.SimpleNamespace(device="/dev/ttyFAKE0", espressif=True, vid=0x303A, pid=0x4001)]
        with mock.patch.dict(bundle.MICROPYTHON, {"sha256": self.bin_sha}):
            # Refused without --blank-board
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--yes", "--version", "0.5.0"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=fake_run,
                find_ports_fn=lambda: ports,
                sleep_fn=lambda s: None,
            )
            self.assertEqual(rc, 1)
            self.assertIn("--blank-board", err)
            self.assertEqual(calls, [])

            # Refused when typed confirmation != "yes"
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--blank-board", "--version", "0.5.0"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=fake_run,
                input_fn=lambda p: "nope",
                find_ports_fn=lambda: ports,
                sleep_fn=lambda s: None,
            )
            self.assertEqual(rc, 1)
            self.assertIn("aborted", err)
            self.assertEqual(calls, [])

            # Succeeds with --blank-board and typed "yes"
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--blank-board", "--version", "0.5.0"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=fake_run,
                input_fn=lambda p: "yes",
                find_ports_fn=lambda: ports,
                sleep_fn=lambda s: None,
            )
            self.assertEqual(rc, 0, msg=err)
            self.assertEqual(len(calls), 2)
            self.assertEqual(board.read_json("/slot.json")["active"], "a")
            self.assertIsNone(board.read_json("/slot.json")["trials_left"])

    def test_flash_no_port_reappears_tells_user_to_reset(self):
        board = FakeBoard(repl_alive=False)
        t = [0.0]

        def fake_mono():
            return t[0]

        def fake_sleep(s):
            t[0] += 31.0

        with mock.patch.dict(bundle.MICROPYTHON, {"sha256": self.bin_sha}):
            rc, out, err = self._run(
                ["--port", board.port, "--flash", "--bin", self.bin_path, "--blank-board", "--yes"],
                board,
                esptool_cmd=["esptool"],
                run_cmd=lambda cmd, check=False: types.SimpleNamespace(returncode=0),
                find_ports_fn=lambda: [],
                sleep_fn=fake_sleep,
                monotonic_fn=fake_mono,
            )
        self.assertEqual(rc, 1)
        self.assertIn("RESET", err)

    def test_wait_for_espressif_port_requires_micropython_pid(self):
        rom_port = types.SimpleNamespace(device="/dev/ttyACM0", espressif=True, vid=0x303A, pid=0x1001)
        mpy_port = types.SimpleNamespace(device="/dev/ttyACM1", espressif=True, vid=0x303A, pid=0x4001)
        snapshots = [[rom_port], [rom_port], [rom_port, mpy_port]]
        idx = [0]
        sleeps = []
        t = [0.0]

        def find_ports():
            cur = snapshots[min(idx[0], len(snapshots) - 1)]
            idx[0] += 1
            return cur

        def fake_sleep(s):
            sleeps.append(s)
            t[0] += s

        got = provision._wait_for_espressif_port(
            timeout_s=10.0, find_ports_fn=find_ports, sleep_fn=fake_sleep, monotonic_fn=lambda: t[0]
        )
        self.assertEqual(got, "/dev/ttyACM1")
        self.assertGreaterEqual(sleeps[0], 1.5)  # ~2 s settle delay before polling

        # Only ROM loader 303a:1001 present -> times out and returns None
        t[0] = 0.0
        got_none = provision._wait_for_espressif_port(
            timeout_s=5.0, find_ports_fn=lambda: [rom_port], sleep_fn=fake_sleep, monotonic_fn=lambda: t[0]
        )
        self.assertIsNone(got_none)

    def test_default_board_wraps_system_exit_and_suppresses_secret_stdout(self):
        b = provision.Board("/dev/ttyFAKE0")
        with mock.patch.object(ota_dev, "board_listing", side_effect=SystemExit("mpremote failed: no device")):
            with self.assertRaises(provision.ProvisionError) as cm:
                b.listing()
            self.assertIn("no device", str(cm.exception))

        with mock.patch.object(ota_dev, "mpremote", side_effect=SystemExit("mpremote reset failed")):
            with self.assertRaises(provision.ProvisionError):
                b.reset()

        secret_b64 = base64.b64encode(b'{"wifi":{"password":"TopSecretPassword123"}}').decode()
        with mock.patch.object(ota_dev, "board_exec", side_effect=SystemExit("mpremote exec failed:\n" + secret_b64)):
            with self.assertRaises(provision.ProvisionError) as cm:
                b.exec(provision._READ_B64_CODE % "/device.json")
            self.assertNotIn(secret_b64, str(cm.exception))
            self.assertIn("/device.json", str(cm.exception))

        with mock.patch.object(ota_dev, "board_exec", side_effect=SystemExit("mpremote exec failed:\n" + secret_b64)):
            with self.assertRaises(provision.ProvisionError) as cm:
                b.exec(provision._READ_B64_CODE % "/local_secrets.py")
            self.assertNotIn(secret_b64, str(cm.exception))
            self.assertIn("/local_secrets.py", str(cm.exception))

        with mock.patch.object(ota_dev, "read_board_json", side_effect=SystemExit("mpremote failed:\n" + secret_b64)):
            with self.assertRaises(provision.ProvisionError) as cm:
                b.read_json("/device.json")
            self.assertNotIn(secret_b64, str(cm.exception))

    # --- Dry-run, fresh board, idempotency ---
    def test_dry_run_makes_no_writes(self):
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x31"}).encode()})
        rc, out, err = self._run(["--port", board.port, "--dry-run", "--version", "0.5.0"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(board.ops, [("reset",)])
        self.assertFalse(os.path.exists(self.backup_root))
        self.assertIn("write  slot_a", out)
        self.assertIn("write  /ota_key.json", out)
        self.assertIn("write  /main.py", out)
        self.assertIn("write  /device.json", out)

        # --flash --dry-run --blank-board when REPL is absent does not write or try to reset
        blank = FakeBoard(repl_alive=False)
        with mock.patch.dict(bundle.MICROPYTHON, {"sha256": self.bin_sha}):
            rc2, out2, err2 = self._run(
                ["--port", blank.port, "--flash", "--bin", self.bin_path, "--blank-board", "--dry-run",
                 "--version", "0.5.0"],
                blank,
            )
        self.assertEqual(rc2, 0, msg=err2)
        self.assertEqual(blank.ops, [])

    def test_fresh_board_slot_a_committed_main_last_and_backup_perms(self):
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x31"}).encode()})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--channel", "beta"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("WARNING", out)
        self.assertIn("release key", out)
        # slot_a installed committed (trials=None)
        slot_ops = [op for op in board.ops if op[0] == "install_slot"]
        self.assertEqual(slot_ops, [("install_slot", "a", None, "0.5.0")])
        st = board.read_json("/slot.json")
        self.assertEqual(st["active"], "a")
        self.assertIsNone(st["trials_left"])
        # main.py written LAST among put_bytes calls
        put_paths = [op[1] for op in board.ops if op[0] == "put_bytes"]
        self.assertEqual(put_paths[-1], "/main.py")
        self.assertEqual(put_paths, ["/ota_key.json", "/slotboot.py", "/boot.py", "/main.py"])
        # reset called
        self.assertIn(("reset",), board.ops)
        # backup dir is 0700 and backed-up files are 0600
        dirs = os.listdir(self.backup_root)
        self.assertEqual(len(dirs), 1)
        bdir = os.path.join(self.backup_root, dirs[0])
        self.assertEqual(stat.S_IMODE(os.stat(bdir).st_mode), 0o700)
        bfile = os.path.join(bdir, "device.json")
        self.assertTrue(os.path.isfile(bfile))
        self.assertEqual(stat.S_IMODE(os.stat(bfile).st_mode), 0o600)

    def test_same_manifest_skips_idempotent_second_run(self):
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x31"}).encode()})
        argv = ["--port", board.port, "--version", "0.5.0", "--channel", "beta", "--name", "desk-1"]
        rc1, out1, err1 = self._run(argv, board)
        self.assertEqual(rc1, 0, msg=err1)
        board.ops.clear()

        # Second identical run (note _build_fn bumps 'created' each time -> must still skip, and reset!)
        rc2, out2, err2 = self._run(argv, board)
        self.assertEqual(rc2, 0, msg=err2)
        write_ops = [op for op in board.ops if op[0] not in ("backup_to", "reset")]
        self.assertEqual(write_ops, [])
        self.assertIn(("reset",), board.ops)
        self.assertNotIn("  write ", out2)
        self.assertIn("  skip   slot_a", out2)
        self.assertIn("  skip   /ota_key.json", out2)
        self.assertIn("  skip   /slotboot.py", out2)
        self.assertIn("  skip   /boot.py", out2)
        self.assertIn("  skip   /main.py", out2)
        self.assertIn("  skip   /device.json", out2)

    # --- --scene ---
    def test_scene_written_to_a_fresh_board_then_skipped(self):
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x32"}).encode()})
        argv = ["--port", board.port, "--version", "0.5.0", "--scene", "wordmark"]
        rc, out, err = self._run(argv, board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(board.files["/lumitron.json"]), {"selection": {"scene": "wordmark"}})
        self.assertIn("  write  /lumitron.json (scene=wordmark)", out)
        board.ops.clear()
        rc, out, err = self._run(argv, board)
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("  skip   /lumitron.json (unchanged, scene=wordmark)", out)
        self.assertNotIn(("put_bytes", "/lumitron.json"), board.ops)

    def test_power_flags_and_usb_floor(self):
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x32"}).encode()})
        base = ["--port", board.port, "--version", "0.5.0"]
        rc, out, err = self._run(base + ["--usb-ma", "500"], board)
        self.assertEqual(rc, 1)
        self.assertIn("too low for a 21x32", err)   # 500 mA would blank every frame (2026-12-17)
        self.assertEqual(json.loads(board.files["/device.json"]), {"profile": "21x32"})
        rc, out, err = self._run(base + ["--sense-pin", "4", "--usb-ma", "650"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(board.files["/device.json"])["power"], {"sense_pin": 4, "usb_total_ma": 650})
        rc, out, err = self._run(base + ["--sense-pin", "none", "--rail-default", "main", "--main-ma", "4000"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(board.files["/device.json"])["power"],
                         {"usb_total_ma": 650, "rail_default": "main", "main_total_ma": 4000})
        self.assertEqual(self._run(base + ["--main-ma", "100"], board)[0], 1)

    SCENE_CFG = {"selection": {"scene": "torch", "overlays": {"clock": {"anchor": "tr"}}},
                 "brightness": {"standard": 0.5}, "scenes": {"torch": {"params": {"flame": "emerald"}}},
                 "status_led": {"level": 0.03}}

    def test_scene_keeps_other_settings_and_overlays(self):
        cfg = self.SCENE_CFG
        board = FakeBoard(files={"/device.json": b"{}", "/lumitron.json": json.dumps(cfg).encode()})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--scene", "wordmark"], board)
        self.assertEqual(rc, 0, msg=err)
        new = json.loads(board.files["/lumitron.json"])
        self.assertEqual(new, dict(cfg, selection={"scene": "wordmark", "overlays": {"clock": {"anchor": "tr"}}}))
        self.assertIn("keeps brightness, scenes, status_led", out)
        # Backed up before it was changed
        dirs = os.listdir(self.backup_root)
        with open(os.path.join(self.backup_root, dirs[0], "lumitron.json"), "rb") as fh:
            self.assertEqual(json.loads(fh.read()), cfg)

    def test_scene_with_reset_starts_a_fresh_config(self):
        board = FakeBoard(files={"/device.json": b"{}", "/lumitron.json": json.dumps(self.SCENE_CFG).encode()})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--reset", "--scene", "wordmark"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(board.files["/lumitron.json"]), {"selection": {"scene": "wordmark"}})

    def _flash(self, board, extra):
        def fake_run(cmd, check=False):
            if "erase_flash" in cmd:
                board.files.clear()
            return types.SimpleNamespace(returncode=0)

        ports = [types.SimpleNamespace(device=board.port, espressif=True, vid=0x303A, pid=0x4001)]
        with mock.patch.dict(bundle.MICROPYTHON, {"sha256": self.bin_sha}):
            return self._run(["--port", board.port, "--flash", "--bin", self.bin_path, "--yes", "--version", "0.5.0"]
                             + extra, board, esptool_cmd=["esptool"], run_cmd=fake_run,
                             find_ports_fn=lambda: ports, sleep_fn=lambda s: None)

    def test_scene_with_flash_restores_the_erased_config_or_legacy_one(self):
        for path in ("/lumitron.json", "/buddy_config.json"):
            board = FakeBoard(files={"/device.json": b"{}", path: json.dumps(self.SCENE_CFG).encode()})
            # The dry run shows what the real run will write (read from the board before the flash)
            rc, out, err = self._flash(board, ["--scene", "wordmark", "--dry-run"])
            self.assertEqual(rc, 0, msg=err)
            self.assertIn("keeps brightness, scenes, status_led", out)
            rc, out, err = self._flash(board, ["--scene", "wordmark"])
            self.assertEqual(rc, 0, msg=err)
            self.assertIn("restored after the flash", out)
            new = json.loads(board.files["/lumitron.json"])
            self.assertEqual(new["selection"]["scene"], "wordmark")
            self.assertEqual(new["brightness"], {"standard": 0.5})
            backup = os.path.join(self.backup_root, sorted(os.listdir(self.backup_root))[-1], path.lstrip("/"))
            self.assertTrue(os.path.isfile(backup), path)
            shutil.rmtree(self.backup_root)
        # --reset with --flash: nothing comes back
        board = FakeBoard(files={"/device.json": b"{}", "/lumitron.json": json.dumps(self.SCENE_CFG).encode()})
        rc, out, err = self._flash(board, ["--reset", "--scene", "wordmark"])
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(board.files["/lumitron.json"]), {"selection": {"scene": "wordmark"}})

    def test_scene_missing_from_the_bundle_refused_before_writing(self):
        board = FakeBoard(files={"/device.json": b"{}"})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--scene", "fire"], board)
        self.assertEqual(rc, 1)
        self.assertIn("--scene fire: the 0.5.0 bundle has no demo_fire module", err)
        self.assertFalse([op for op in board.ops if op[0] in ("install_slot", "put_bytes", "write_device_json")])
        # A built-in scene needs no module of its own
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--scene", "blank"], board)
        self.assertEqual(rc, 0, msg=err)

    def test_scene_starts_from_the_legacy_config_the_coordinator_would_read(self):
        legacy = {"selection": {"scene": "fire"}, "status_led_level": 0.1}
        board = FakeBoard(files={"/device.json": b"{}", "/buddy_config.json": json.dumps(legacy).encode()})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--scene", "wordmark"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(board.files["/lumitron.json"]),
                         {"selection": {"scene": "wordmark"}, "status_led_level": 0.1})
        self.assertIn("from /buddy_config.json", out)

    def test_scene_unknown_refused_before_touching_the_board_and_dry_run_writes_nothing(self):
        board = FakeBoard(files={"/device.json": b"{}"})
        rc, out, err = self._run(["--port", board.port, "--scene", "nosuch"], board)
        self.assertEqual(rc, 1)
        self.assertIn("unknown --scene 'nosuch'", err)
        self.assertIn("wordmark", err)
        self.assertEqual(board.ops, [])
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--scene", "wordmark", "--dry-run"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("  write  /lumitron.json (scene=wordmark)", out)
        self.assertNotIn("/lumitron.json", board.files)

    def test_different_manifest_spare_slot_trials_3_and_commit_and_abi_check(self):
        board = FakeBoard()
        rc, _, err = self._run(["--port", board.port, "--version", "0.5.0", "--channel", "beta"], board)
        self.assertEqual(rc, 0, msg=err)
        board.ops.clear()

        # Upgrade to 0.5.1 -> spare slot b with trials=3
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.1", "--channel", "beta"], board)
        self.assertEqual(rc, 0, msg=err)
        slot_ops = [op for op in board.ops if op[0] == "install_slot"]
        self.assertEqual(slot_ops, [("install_slot", "b", 3, "0.5.1")])
        self.assertEqual(board.read_json("/slot.json")["active"], "b")
        self.assertEqual(board.read_json("/slot.json")["trials_left"], 3)
        board.ops.clear()

        # Upgrade to 0.5.2 with --commit -> spare slot a committed (trials=None)
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.2", "--channel", "beta", "--commit"], board)
        self.assertEqual(rc, 0, msg=err)
        slot_ops = [op for op in board.ops if op[0] == "install_slot"]
        self.assertEqual(slot_ops, [("install_slot", "a", None, "0.5.2")])
        self.assertIsNone(board.read_json("/slot.json")["trials_left"])

        # ABI mismatch refused by ota_dev.check_board before installing
        board.board_info["mpy"] = 9999
        board.ops.clear()
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.3", "--channel", "beta"], board)
        self.assertEqual(rc, 1)
        self.assertIn("mpy", err)
        self.assertEqual([op for op in board.ops if op[0] == "install_slot"], [])

    def test_no_version_reuses_the_running_one_and_downgrade_is_refused(self):
        board = FakeBoard()
        rc, _, err = self._run(["--port", board.port, "--version", "0.5.2-beta.1", "--channel", "beta"], board)
        self.assertEqual(rc, 0, msg=err)
        board.ops.clear()
        rc, out, err = self._run(["--port", board.port, "--channel", "beta"], board)  # no --version
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("  skip   slot_a (manifest 0.5.2-beta.1 unchanged)", out)
        rc, out, err = self._run(["--port", board.port, "--version", "0.4.0", "--channel", "beta"], board)
        self.assertEqual(rc, 1)
        self.assertIn("refusing to install the older 0.4.0", err)
        self.assertEqual([op for op in board.ops if op[0] == "install_slot"], [])
        rc, _, err = self._run(["--port", board.port, "--version", "0.4.0", "--channel", "beta",
                                "--allow-downgrade"], board)
        self.assertEqual(rc, 0, msg=err)

    # --- Release feed ---
    def test_release_feed_verified_and_key_change_commits_and_clears_dev_feed(self):
        # Start with a dev-provisioned board with dev_feed=True and custom feed_url
        board = FakeBoard()
        rc, _, err = self._run(
            ["--port", board.port, "--version", "0.5.0", "--channel", "stable",
             "--feed", "http://192.0.2.10:8765"],
            board,
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(board.read_device_json()["dev_feed"])
        self.assertIn("feed_url", board.read_device_json())
        board.ops.clear()

        # Build a release-signed feed for 0.5.0 (same version, different key: dev -> release!)
        m, feed_bytes, files = make_fake_bundle(version="0.5.0", channel="stable", seed=TEST_REL_SEED)
        base = "https://example.invalid/lumitron/stable"
        routes = {base + "/firmware.json": feed_bytes}
        for p, data in files.items():
            routes["%s/%s%s" % (base, m["files_base"], p)] = data

        # Empty RELEASE_PUBLIC_KEY refused
        with mock.patch.object(bundle, "RELEASE_PUBLIC_KEY", ""):
            rc, out, err = self._run(
                ["--port", board.port, "--release-feed", "https://example.invalid/lumitron", "--channel", "stable"],
                board,
                urlopen=make_fake_urlopen(routes),
            )
            self.assertEqual(rc, 1)
            self.assertIn("RELEASE_PUBLIC_KEY", err)

        # Valid RELEASE_PUBLIC_KEY -> installs committed into spare slot b, sets key=release, drops feed_url
        with mock.patch.object(bundle, "RELEASE_PUBLIC_KEY", TEST_REL_PUB):
            rc, out, err = self._run(
                ["--port", board.port, "--release-feed", "https://example.invalid/lumitron", "--channel", "stable"],
                board,
                urlopen=make_fake_urlopen(routes),
            )
            self.assertEqual(rc, 0, msg=err)
            slot_ops = [op for op in board.ops if op[0] == "install_slot"]
            self.assertEqual(slot_ops, [("install_slot", "b", None, "0.5.0")])
            self.assertEqual(board.read_json("/ota_key.json"), {"ed25519": TEST_REL_PUB, "name": "release"})
            dev = board.read_device_json()
            self.assertNotIn("feed_url", dev)
            self.assertIs(dev["dev_feed"], False)

    def test_key_rotation_same_name_different_ed25519_and_missing_key(self):
        board = FakeBoard()
        rc, _, err = self._run(["--port", board.port, "--version", "0.5.0", "--channel", "stable"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(board.read_json("/ota_key.json")["ed25519"], om.public_key(TEST_DEV_SEED).hex())
        board.ops.clear()

        # Rotate dev key (same name "dev", different ed25519) with identical manifest -> must rewrite slot committed
        rotated_seed = bytes.fromhex("33" * 32)
        rc, out, err = self._run(
            ["--port", board.port, "--version", "0.5.0", "--channel", "stable"],
            board,
            seed_fn=lambda: rotated_seed,
        )
        self.assertEqual(rc, 0, msg=err)
        slot_ops = [op for op in board.ops if op[0] == "install_slot"]
        self.assertEqual(slot_ops, [("install_slot", "b", None, "0.5.0")])
        self.assertEqual(board.read_json("/ota_key.json")["ed25519"], om.public_key(rotated_seed).hex())

        # Missing /ota_key.json with active slot -> also treated as key change (committed install)
        del board.files["/ota_key.json"]
        board.ops.clear()
        rc, out, err = self._run(
            ["--port", board.port, "--version", "0.5.0", "--channel", "stable"],
            board,
            seed_fn=lambda: rotated_seed,
        )
        self.assertEqual(rc, 0, msg=err)
        slot_ops = [op for op in board.ops if op[0] == "install_slot"]
        self.assertEqual(slot_ops, [("install_slot", "a", None, "0.5.0")])
        self.assertEqual(board.read_json("/ota_key.json")["ed25519"], om.public_key(rotated_seed).hex())

    def test_release_feed_bad_signature_and_bad_hash_refused(self):
        board = FakeBoard()
        m, feed_bytes, files = make_fake_bundle(version="0.5.0", channel="stable", seed=TEST_REL_SEED)
        base = "https://example.invalid/lumitron/stable"

        # Tamper signature
        i = feed_bytes.rfind(b',"sig":"') + 9
        bad_feed = feed_bytes[:i] + (b"0" if feed_bytes[i:i + 1] != b"0" else b"1") + feed_bytes[i + 1:]
        routes_sig = {base + "/firmware.json": bad_feed}
        with mock.patch.object(bundle, "RELEASE_PUBLIC_KEY", TEST_REL_PUB):
            rc, out, err = self._run(
                ["--port", board.port, "--release-feed", "https://example.invalid/lumitron", "--channel", "stable"],
                board,
                urlopen=make_fake_urlopen(routes_sig),
            )
        self.assertEqual(rc, 1)
        self.assertIn("signature", err)
        self.assertEqual([op for op in board.ops if op[0] != "backup_to"], [])

        # Tamper file hash
        routes_hash = {base + "/firmware.json": feed_bytes}
        for p, data in files.items():
            routes_hash["%s/%s%s" % (base, m["files_base"], p)] = (
                data[:-1] + bytes([data[-1] ^ 0xFF]) if p == "devices.mpy" else data
            )
        board.ops.clear()
        with mock.patch.object(bundle, "RELEASE_PUBLIC_KEY", TEST_REL_PUB):
            rc, out, err = self._run(
                ["--port", board.port, "--release-feed", "https://example.invalid/lumitron", "--channel", "stable"],
                board,
                urlopen=make_fake_urlopen(routes_hash),
            )
        self.assertEqual(rc, 1)
        self.assertIn("sha256", err)
        self.assertEqual([op for op in board.ops if op[0] != "backup_to"], [])

        # Oversized feed (> 16 KB cap) refused
        routes_big = {base + "/firmware.json": b"x" * (om.MAX_FEED_BYTES + 1)}
        board.ops.clear()
        with mock.patch.object(bundle, "RELEASE_PUBLIC_KEY", TEST_REL_PUB):
            rc, out, err = self._run(
                ["--port", board.port, "--release-feed", "https://example.invalid/lumitron", "--channel", "stable"],
                board,
                urlopen=make_fake_urlopen(routes_big),
            )
        self.assertEqual(rc, 1)
        self.assertIn("cap", err)
        self.assertEqual([op for op in board.ops if op[0] != "backup_to"], [])

    # --- local_secrets.py migration via ast ---
    def test_local_secrets_migration_via_ast_never_execs(self):
        pwned = os.path.join(self.tmp.name, "pwned.flag")
        ls_src = (
            'WIFI_SSID = "MigratedNet"\n'
            'WIFI_PASS = "MigratedPass99"\n'
            'TIMEZONE_OFFSET_HOURS = -5\n'
            'USE_US_DST = False\n'
            'CONTROL_TOKEN = "MigratedToken1234567890"\n'
            'EVIL = open(%r, "w").write("boom")\n' % pwned
        )
        board = FakeBoard(files={
            "/device.json": json.dumps({"profile": "21x31"}).encode(),
            "/local_secrets.py": ls_src.encode("utf-8"),
        })
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertFalse(os.path.exists(pwned), "local_secrets.py must be parsed with ast, never executed")
        dev = board.read_device_json()
        self.assertEqual(dev["wifi"], {"ssid": "MigratedNet", "password": "MigratedPass99"})
        self.assertEqual(dev["tz"], {"offset_hours": -5, "us_dst": False})
        self.assertEqual(dev["control_token"], "MigratedToken1234567890")
        self.assertNotIn("MigratedPass99", out + err)
        self.assertNotIn("MigratedToken1234567890", out + err)
        self.assertIn("...7890", out)

    # --- --reset and corrupt device.json ---
    def test_reset_starts_fresh_and_handles_corrupt_device_json(self):
        board = FakeBoard(files={
            "/device.json": json.dumps({
                "name": "old-name",
                "profile": "21x32",
                "notes": "drop me",
                "feed_url": "http://192.0.2.9:8765",
                "wifi": {"ssid": "OldWifi", "password": "OldPassword123"},
                "control_token": "OldControlToken1234567",
            }).encode(),
            "/local_secrets.py": b'WIFI_SSID = "LegacyWifi"\nWIFI_PASS = "LegacyPass123"\n',
        })
        rc, out, err = self._run(
            ["--port", board.port, "--reset", "--name", "clean", "--profile", "11x16",
             "--tz-offset", "-8", "--no-us-dst", "--version", "0.5.0"],
            board,
        )
        self.assertEqual(rc, 0, msg=err)
        dev = board.read_device_json()
        self.assertEqual(dev["name"], "clean")
        self.assertEqual(dev["profile"], "11x16")
        self.assertEqual(dev["tz"], {"offset_hours": -8.0, "us_dst": False})
        self.assertNotIn("notes", dev)
        self.assertNotIn("feed_url", dev)
        self.assertNotIn("wifi", dev)
        self.assertNotEqual(dev["control_token"], "OldControlToken1234567")

        # Corrupt device.json refused without --reset, allowed with --reset
        board.files["/device.json"] = b"{broken json"
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0"], board)
        self.assertEqual(rc, 1)
        self.assertIn("--reset", err)

        rc, out, err = self._run(["--port", board.port, "--reset", "--version", "0.5.0"], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertIsInstance(board.read_device_json(), dict)

    # --- Secrets never in stdout/stderr + ota_dev redaction ---
    # --- Known networks file ---
    def _nets_file(self, text, mode=0o600):
        path = os.path.join(self.tmp.name, "networks.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, mode)
        return path

    def test_networks_file_parsed_written_and_never_printed(self):
        path = self._nets_file("Home Net\nHomePassword1\n\nCafe\n-\n\n\n Spacey \n pass word 9 \n")
        board = FakeBoard(files={"/device.json": json.dumps({"profile": "21x32"}).encode()})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0"], board, networks_file=path)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(board.read_device_json()["networks"], [
            {"ssid": "Home Net", "password": "HomePassword1"},
            {"ssid": "Cafe", "password": ""},
            {"ssid": " Spacey ", "password": " pass word 9 "},
        ])
        for secret in ("HomePassword1", "pass word 9"):
            self.assertNotIn(secret, out + err)
        self.assertIn("networks=['Home Net'(pw), 'Cafe'(open), ' Spacey '(pw)]", out)
        self.assertNotIn("WARNING", err)
        dumped = json.dumps(ota_dev.redact_device_json(board.read_device_json()))
        self.assertNotIn("HomePassword1", dumped)
        self.assertIn("Home Net", dumped)

        # --keep-wifi ignores the default file; an explicit --networks still applies
        board2 = FakeBoard(files={"/device.json": json.dumps({"profile": "21x32"}).encode()})
        rc, out, err = self._run(["--port", board2.port, "--version", "0.5.0", "--keep-wifi"], board2,
                                 networks_file=path)
        self.assertEqual(rc, 0, msg=err)
        self.assertNotIn("networks", board2.read_device_json())

    def test_networks_file_errors_name_the_entry_not_the_password(self):
        cases = [
            ("Home\nHomePassword1\nextra\n", "entry 1 has 3 line(s)"),
            ("Home\nshort\n", "entry 1 ('Home') is not valid"),
            ("A\nPassword123\n\nA\nPassword456\n", "'A' appears twice"),
            ("\n\n", "0 networks"),
            ("".join("N%d\nPassword%02d\n\n" % (i, i) for i in range(9)), "9 networks"),
        ]
        for text, why in cases:
            with self.subTest(why=why):
                path = self._nets_file(text)
                board = FakeBoard(files={"/device.json": b"{}"})
                rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--networks", path], board)
                self.assertEqual(rc, 1)
                self.assertIn(why, err)
                self.assertNotIn("short", err.replace("'Home') is not valid", ""))
                self.assertNotIn("device.json", [op[1] for op in board.ops if op[0] == "write"])

    def test_networks_file_readable_by_others_warns(self):
        path = self._nets_file("Home\nHomePassword1\n", mode=0o644)
        board = FakeBoard(files={"/device.json": b"{}"})
        rc, out, err = self._run(["--port", board.port, "--version", "0.5.0", "--networks", path], board)
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("chmod 600", err)

    def test_secrets_never_in_stdout_and_ota_dev_redaction(self):
        secret_pw = "UltraSecretWifiPass42!"
        secret_tok = "TokenSecretValue987654321WXYZ"
        board = FakeBoard(files={
            "/device.json": json.dumps({
                "profile": "21x31",
                "control_token": secret_tok,
            }).encode(),
        })
        rc, out, err = self._run(
            ["--port", board.port, "--ssid", "MyHomeWifi", "--version", "0.5.0"],
            board,
            getpass_fn=lambda prompt: secret_pw,
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertNotIn(secret_pw, out)
        self.assertNotIn(secret_pw, err)
        self.assertNotIn(secret_tok, out)
        self.assertNotIn(secret_tok, err)
        self.assertIn("...WXYZ", out)
        self.assertEqual(board.read_device_json()["wifi"], {"ssid": "MyHomeWifi", "password": secret_pw})

        # ota_dev.redact_device_json
        redacted = ota_dev.redact_device_json(board.read_device_json())
        dumped = json.dumps(redacted)
        self.assertNotIn(secret_pw, dumped)
        self.assertNotIn(secret_tok, dumped)
        self.assertEqual(redacted["wifi"]["ssid"], "MyHomeWifi")
        self.assertEqual(redacted["wifi"]["password"], "<redacted>")
        self.assertEqual(redacted["control_token"], "<redacted>")


if __name__ == "__main__":
    unittest.main()
