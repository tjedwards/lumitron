#!/usr/bin/env python3
"""
tools/test_ota_sim.py -- Desktop simulation of the OTA updater and the frozen boot layer (protocol/OTA.md).

  python3 tools/test_ota_sim.py          (also run by tools/check_runtime.py)

A fake board: a temp dir as the flash root, a fake `machine` (reset / WDT / RTC memory), an in-memory feed served
through the updater's http hook, a fake app module. Covers slot switching, trial + commit, rollback, the bad-versions
cap, signature / hash / ABI failures, partial downloads, crash loops, BOOT recovery, and power loss at every
filesystem write of an install (the board must then boot the old or the new version, never nothing).
"""

import asyncio
import builtins
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

TOOLS = os.path.dirname(os.path.abspath(__file__))
FIRMWARE = os.path.dirname(TOOLS)
for p in (FIRMWARE, TOOLS):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LUMITRON_HEADLESS", "1")

import ota_ed25519  # noqa: E402
import ota_manifest as om  # noqa: E402
import slotboot  # noqa: E402
import updater  # noqa: E402

SEED = bytes(range(32))           # test-only key, never used anywhere else
PUB = om.public_key(SEED)
MPY = 11014
ABI = {"mpy": MPY, "mp_version": "1.29.0", "mp_build": "ESP32_GENERIC_S3"}
MP = {"version": "1.29.0", "build": "ESP32_GENERIC_S3", "sha256": "unpinned"}
ENTRY = "simapp"


class SimReset(BaseException):
    """machine.reset(): the simulated board restarts (nothing after it runs)."""


class PowerCut(BaseException):
    """Power lost: this write never happened and nothing else runs."""


class FakeWDT:
    instances = []

    def __init__(self, timeout):
        self.timeout = timeout
        self.feeds = 0
        FakeWDT.instances.append(self)

    def feed(self):
        self.feeds += 1


class FakeRTC:
    mem = b""

    def memory(self, data=None):
        if data is None:
            return FakeRTC.mem
        FakeRTC.mem = bytes(data)


class FakeMachine:
    WDT = FakeWDT
    RTC = FakeRTC

    def __init__(self):
        self.resets = 0

    def reset(self):
        self.resets += 1
        raise SimReset()


def files_for(version, crash=False):
    files = {
        ENTRY + ".py": ("VERSION = %r\n" % version).encode(),
        "common.mpy": b"shared bytes that never change" * 20,
        "per_version.mpy": ("data for %s " % version).encode() * 50,
    }
    if crash:
        files[ENTRY + ".py"] += b"CRASH = True\n"
    return files


def make_feed(version, channel="beta", mpy=MPY, files=None, min_boot=1, entry=ENTRY):
    files = files or files_for(version)
    m = om.build_manifest(files, version=version, channel=channel, proto=1, mpy=mpy, micropython=MP,
                          entry=entry, min_boot=min_boot)
    return m, om.signed_feed(m, SEED), files


class Board:
    """The simulated panel: a flash root plus the feed it polls."""

    def __init__(self, test):
        self.dir = tempfile.mkdtemp(prefix="lumitron_ota_sim_")
        self.root = self.dir + "/"
        self.feed = {}                      # url path -> bytes
        self.truncate = {}                  # url path -> bytes to serve before "dropping"
        self.machine = FakeMachine()
        self.app_behaviour = "ok"           # ok | crash | interrupt
        self.app_runs = []
        self.rail = "main"
        test.addCleanup(shutil.rmtree, self.dir, True)
        with open(self.root + "ota_key.json", "w") as f:
            json.dump({"ed25519": PUB.hex(), "name": "test"}, f)

    # --- feed ---------------------------------------------------------------------------------
    def publish(self, version, channel="beta", tamper=None, **kw):
        m, feed, files = make_feed(version, channel, **kw)
        if tamper == "sig":
            i = feed.rfind(b',"sig":"') + 9
            feed = feed[:i] + (b"0" if feed[i:i + 1] != b"0" else b"1") + feed[i + 1:]
        base = "%s/%s" % (channel, m["files_base"])
        for p, data in files.items():
            if tamper == "hash" and p == "per_version.mpy":
                data = data[:-1] + b"!"
            self.feed[base + p] = data
        self.feed["%s/firmware.json" % channel] = feed
        return m, feed, files

    def http(self, url):
        path = url.split("://feed/", 1)[1]
        if path not in self.feed:
            raise updater.Fail("http 404")
        data = self.feed[path]
        if path in self.truncate:
            data = data[:self.truncate[path]]
        s = io.BytesIO(data)
        return s, s.close

    # --- flash -------------------------------------------------------------------------------
    def install_slot(self, slot, version, **kw):
        """What `ota_dev.py migrate` / usb-install do: a complete slot from a signed feed."""
        m, feed, files = make_feed(version, **kw)
        d = self.root + "slot_" + slot
        os.makedirs(d, exist_ok=True)
        for p, data in files.items():
            with open(d + "/" + p, "wb") as f:
                f.write(data)
        with open(d + "/manifest.json", "wb") as f:
            f.write(feed)
        return m

    def state(self):
        with open(self.root + "slot.json") as f:
            return json.load(f)

    def write_state(self, **st):
        base = {"active": "a", "prev": None, "trials_left": None, "bad": [], "event": None, "hold": False}
        base.update(st)
        with open(self.root + "slot.json", "w") as f:
            json.dump(base, f)

    # --- frozen layer -----------------------------------------------------------------------------
    def _frozen(self):
        slotboot.ROOT = self.root
        slotboot.machine = self.machine
        slotboot.MPY = MPY
        slotboot.state = None
        slotboot._wdt = None
        slotboot.RESET_DELAY_MS = 0
        for d in list(sys.path):
            if d.startswith(self.root):
                sys.path.remove(d)

    def boot(self, button=False):
        """boot.py then main.py, once. Returns 'reset', 'repl' or 'ran'."""
        self._frozen()
        board = self
        app = types.ModuleType(ENTRY)

        def main():
            # the app sees the slot it was started from
            slot_path = next(d for d in sys.path if d.startswith(board.root + "slot_"))
            with open(slot_path + "/" + ENTRY + ".py") as fh:
                src = fh.read()
            board.app_runs.append((slot_path[-1], src))
            if "CRASH" in src or board.app_behaviour == "crash":
                raise RuntimeError("app crash")
            if board.app_behaviour == "interrupt":
                raise KeyboardInterrupt()
        app.main = main
        sys.modules[ENTRY] = app
        try:
            slotboot.boot(button)
            slotboot.run()
        except SimReset:
            return "reset"
        finally:
            sys.modules.pop(ENTRY, None)
        return "repl" if board.app_behaviour == "interrupt" else "ran"

    def running_version(self):
        slot, src = self.app_runs[-1]
        return slot, src.split("'")[1]

    # --- app side ---------------------------------------------------------------------------------
    def updater(self, settings=None, clock=None):
        self._frozen()
        slotboot.boot(False)
        coord = FakeCoord(self)
        s = {"channel": "beta", "auto": "auto", "feed": "http://feed", "dev_feed": True}
        s.update(settings or {})
        up = updater.Updater(coord, root=self.root, http=self.http, reset=self.machine.reset, settings=s,
                             abi=ABI, clock=clock or (lambda: ((2026, 12, 10, 3, 30, 0, 3, 344), 1765337400)))
        coord.ota = up
        return up


class FakePower:
    def __init__(self, board):
        self.board = board

    @property
    def rail(self):
        return self.board.rail

    def poll(self):
        pass


class FakeNet:
    def is_connected(self):
        return True


class FakeCoord:
    def __init__(self, board):
        self.power = FakePower(board)
        self.net = FakeNet()
        self.scene_seq = 1
        self.scene_error = None
        self._idle = False
        self.config = {"wifi": False}
        self.cfg = {"cols": 21, "rows": 31, "device_id": "desktop"}
        self.control = types.SimpleNamespace(away=None, away_ms=None)
        self.jobs = []

    def request_maintenance(self, job):
        self.jobs.append(job)


def run_jobs(up):
    while up.coord.jobs:
        job = up.coord.jobs.pop(0)
        asyncio.run(job())


class PowerCutFS:
    """Counts filesystem writes (open for write, rename, remove, mkdir) and cuts power at write number `at`:
    before it happens, or (after=True) right after it completed."""

    def __init__(self, at, after=False):
        self.at = at
        self.after = after
        self.n = 0
        self.dead = False
        self._open = builtins.open
        self._rename, self._remove, self._mkdir = os.rename, os.remove, os.mkdir

    def _do(self, what, fn, *args):
        if self.dead:
            raise PowerCut(what)
        self.n += 1
        if self.n == self.at:
            self.dead = True
            if self.after:
                r = fn(*args)
                if hasattr(r, "close"):
                    r.close()  # a write that completed: the file is closed (empty if just opened)
            raise PowerCut(what)
        return fn(*args)

    def open(self, path, mode="r", *a, **kw):
        if any(c in mode for c in "wa+"):
            return self._do("open " + str(path), lambda: self._open(path, mode, *a, **kw))
        if self.dead:
            raise PowerCut("read")
        return self._open(path, mode, *a, **kw)

    def rename(self, a, b):
        return self._do("rename", self._rename, a, b)

    def remove(self, p):
        return self._do("remove", self._remove, p)

    def mkdir(self, p):
        return self._do("mkdir", self._mkdir, p)

    def __enter__(self):
        builtins.open = self.open
        os.rename, os.remove, os.mkdir = self.rename, self.remove, self.mkdir
        return self

    def __exit__(self, *exc):
        builtins.open = self._open
        os.rename, os.remove, os.mkdir = self._rename, self._remove, self._mkdir
        return False


class Base(unittest.TestCase):
    def setUp(self):
        FakeRTC.mem = b""
        FakeWDT.instances = []
        self.saved = (slotboot.ROOT, slotboot.machine, slotboot.MPY, slotboot.RESET_DELAY_MS)
        self.addCleanup(self._restore)

    def _restore(self):
        slotboot.ROOT, slotboot.machine, slotboot.MPY, slotboot.RESET_DELAY_MS = self.saved
        slotboot.state = None
        slotboot._wdt = None

    def migrated(self, version="0.4.0"):
        b = Board(self)
        b.install_slot("a", version)
        b.write_state(active="a")
        return b

    def update_to(self, b, version, **kw):
        b.publish(version, **kw)
        up = b.updater()
        up.request("install")
        try:
            run_jobs(up)
        except SimReset:
            return up, "reset"
        return up, "no reset"


# =============================================================================================
class TestCrypto(Base):
    def test_rfc8032_vectors(self):
        sk = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        self.assertEqual(om.public_key(sk).hex(), "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        sig = om.sign(sk, b"")
        self.assertEqual(sig.hex(), "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bac"
                                    "c61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b")
        self.assertTrue(ota_ed25519.verify(om.public_key(sk), b"", sig))
        sk2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        self.assertEqual(om.sign(sk2, b"\x72").hex(), "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
                                                      "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00")

    def test_sha512_matches_hashlib(self):
        import hashlib
        for n in (0, 1, 111, 112, 127, 128, 129, 255, 256, 3000):
            data = bytes((i * 7) & 255 for i in range(n))
            self.assertEqual(ota_ed25519.sha512(data), hashlib.sha512(data).digest())

    def test_verify_rejects(self):
        msg = b"manifest bytes"
        sig = om.sign(SEED, msg)
        self.assertTrue(ota_ed25519.verify(PUB, msg, sig))
        self.assertFalse(ota_ed25519.verify(PUB, msg + b"x", sig))
        self.assertFalse(ota_ed25519.verify(PUB, msg, sig[:32] + bytes(32)))
        bad_s = sig[:32] + (ota_ed25519._L + 1).to_bytes(32, "little")
        self.assertFalse(ota_ed25519.verify(PUB, msg, bad_s))
        self.assertFalse(ota_ed25519.verify(om.public_key(bytes(32)), msg, sig))

    def test_async_verify(self):
        msg = b"x" * 700
        sig = om.sign(SEED, msg)
        pauses = []

        async def pause():
            pauses.append(1)
        self.assertTrue(asyncio.run(ota_ed25519.verify_async(PUB, msg, sig, pause)))
        self.assertGreater(len(pauses), 16)  # it yields (SHA blocks + ladder slices)


class TestManifest(Base):
    def test_feed_round_trip_and_panel_split(self):
        m, feed, _ = make_feed("0.4.1")
        self.assertEqual(om.parse_feed(feed, PUB)["version"], "0.4.1")
        body, sig = updater.split_feed(feed)
        self.assertEqual(body, om.canonical(m))
        self.assertTrue(ota_ed25519.verify(PUB, body, sig))
        self.assertEqual(json.loads(feed)["manifest"], m)  # still plain JSON for other tools

    def test_split_rejects_odd_envelopes(self):
        _, feed, _ = make_feed("0.4.1")
        for bad in (b" " + feed, feed.replace(b'"sig":"', b'"sig": "'), feed.upper(), feed[:-5] + b'"}'):
            with self.assertRaises(updater.Fail):
                updater.split_feed(bad)

    def test_versions(self):
        k = updater.version_key
        self.assertLess(k("0.4.1-beta.2"), k("0.4.1"))
        self.assertLess(k("0.4.1-beta.2"), k("0.4.1-beta.10"))
        self.assertLess(k("0.4.1"), k("0.10.0"))
        for bad in ("0.4", "v0.4.1", "0.4.01", "0.4.1-rc.1", "0.4.1-beta.0", "1.2.3.4", None, ""):
            self.assertIsNone(k(bad), bad)
            self.assertIsNone(om.version_key(bad), bad)

    def test_manifest_checks(self):
        m, _, _ = make_feed("0.4.1")
        updater.check_manifest(m, "beta")
        self.assertEqual(om.check_manifest(m), [])
        cases = [
            ("schema", 2), ("product", "lumitron-host"), ("channel", "stable"), ("files_base", "../x/"),
            ("files_base", "fw/0.4.1"), ("min_boot", 2), ("entry", "nope"),
        ]
        for key, val in cases:
            mm = dict(m)
            mm[key] = val
            with self.assertRaises(updater.Fail, msg=key):
                updater.check_manifest(mm, "beta")
        for path in ("boot.py", "main.mpy", "local_secrets.mpy", "../x.mpy", "sub/x.mpy", "X.mpy", "x.txt"):
            mm = dict(m, files=m["files"] + [{"path": path, "sha256": "0" * 64, "size": 1}])
            with self.assertRaises(updater.Fail, msg=path):
                updater.check_manifest(mm, "beta")
            self.assertTrue(om.check_manifest(mm), path)
        mm = dict(m, files=[dict(m["files"][0], size=True)] + m["files"][1:])
        with self.assertRaises(updater.Fail):
            updater.check_manifest(mm, "beta")


class TestBootLayer(Base):
    def test_committed_slot_boots_without_writes(self):
        b = self.migrated()
        before = os.stat(b.root + "slot.json").st_mtime_ns
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("a", "0.4.0"))
        self.assertEqual(os.stat(b.root + "slot.json").st_mtime_ns, before)
        self.assertEqual(FakeWDT.instances, [])

    def test_missing_or_corrupt_slot_json_picks_newest_complete_slot(self):
        b = Board(self)
        b.install_slot("a", "0.4.0")
        b.install_slot("b", "0.4.1")
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("b", "0.4.1"))
        with open(b.root + "slot.json", "w") as f:
            f.write("{not json")
        b.boot()
        self.assertEqual(b.running_version(), ("b", "0.4.1"))
        with open(b.root + "slot_b/manifest.json", "wb") as f:
            f.write(b'{"manifest":{"ver')  # torn manifest = incomplete slot
        b.boot()
        self.assertEqual(b.running_version(), ("a", "0.4.0"))

    def test_trial_arms_watchdog_and_commit_ends_it(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a", trials_left=3)
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.state()["trials_left"], 2)
        self.assertEqual(FakeWDT.instances[0].timeout, slotboot.WDT_MS)
        slotboot.feed()
        self.assertTrue(slotboot.commit())
        self.assertIsNone(b.state()["trials_left"])
        self.assertEqual(FakeWDT.instances[-1].timeout, slotboot.WDT_OFF_MS)
        slotboot.feed()
        self.assertEqual(FakeWDT.instances[-1].feeds, 2)  # still fed after the stretch

    def test_failed_trial_rolls_back_and_marks_bad(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1", files=files_for("0.4.1", crash=True))
        b.write_state(active="b", prev="a", trials_left=3)
        results = [b.boot() for _ in range(3)]
        self.assertEqual(results, ["reset"] * 3)
        self.assertEqual(b.state()["trials_left"], 0)
        self.assertEqual(b.boot(), "ran")  # 4th boot: boot.py rolls back
        self.assertEqual(b.running_version(), ("a", "0.4.0"))
        st = b.state()
        self.assertEqual((st["active"], st["prev"], st["trials_left"]), ("a", None, None))
        self.assertEqual(st["bad"], ["0.4.1"])
        self.assertEqual(st["event"], {"kind": "rolled_back", "version": "0.4.1"})

    def test_bad_versions_capped(self):
        b = self.migrated()
        b.write_state(active="a", bad=["0.0.%d" % i for i in range(1, 9)])
        b.install_slot("b", "0.5.0", files=files_for("0.5.0", crash=True))
        b.write_state(**dict(b.state(), active="b", prev="a", trials_left=0))
        b.boot()
        bad = b.state()["bad"]
        self.assertEqual(len(bad), slotboot.BAD_CAP)
        self.assertEqual(bad[-1], "0.5.0")
        self.assertNotIn("0.0.1", bad)

    def test_committed_crash_loop_goes_on_probation_then_rolls_back(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1", files=files_for("0.4.1", crash=True))
        b.write_state(active="b", prev="a", trials_left=None)
        self.assertEqual(b.boot(), "reset")
        self.assertEqual(b.state()["trials_left"], slotboot.PROBATION)
        b.boot()
        b.boot()
        b.boot()
        self.assertEqual(b.running_version(), ("a", "0.4.0"))
        self.assertIn("0.4.1", b.state()["bad"])

    def test_crash_loop_without_rollback_target_stops_at_repl(self):
        b = Board(self)
        b.install_slot("a", "0.4.0", files=files_for("0.4.0", crash=True))
        b.write_state(active="a")
        self.assertEqual([b.boot(), b.boot()], ["reset", "reset"])
        resets = b.machine.resets
        self.assertEqual(b.boot(), "ran")  # 3rd boot crash: returns to the REPL instead of resetting
        self.assertEqual(b.machine.resets, resets)
        self.assertEqual(slotboot._crashes(), 0)

    def test_healthy_clears_crash_counter(self):
        b = self.migrated()
        slotboot.machine = b.machine
        slotboot._crashes(2)
        slotboot.healthy()
        self.assertEqual(slotboot._crashes(), 0)

    def test_trial_without_prev_is_cleared(self):
        b = self.migrated()
        b.write_state(active="a", trials_left=2)
        b.boot()
        self.assertIsNone(b.state()["trials_left"])
        self.assertEqual(FakeWDT.instances, [])

    def test_ctrl_c_returns_to_repl(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a", trials_left=3)
        b.app_behaviour = "interrupt"
        self.assertEqual(b.boot(), "repl")
        self.assertEqual(b.machine.resets, 0)
        self.assertEqual(FakeWDT.instances[-1].timeout, slotboot.WDT_OFF_MS)

    def test_abi_mismatch_at_boot(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1", mpy=MPY + 1)
        b.write_state(active="b", prev="a", trials_left=None)
        self.assertEqual(b.boot(), "reset")  # back to a, then restart
        st = b.state()
        self.assertEqual((st["active"], st["event"]["kind"]), ("a", "abi"))
        self.assertEqual(st["bad"], [])
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("a", "0.4.0"))
        c = Board(self)
        c.install_slot("a", "0.4.0", mpy=MPY + 1)
        c.write_state(active="a")
        runs = len(c.app_runs)
        self.assertEqual(c.boot(), "ran")  # nothing runnable: REPL, no reset loop
        self.assertEqual((len(c.app_runs), c.machine.resets), (runs, 0))

    def test_boot_button_recovery(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a", trials_left=0)
        b.boot(button=True)
        st = b.state()
        self.assertEqual((st["active"], st["prev"], st["trials_left"], st["hold"]), ("a", None, None, True))
        self.assertEqual(st["event"]["kind"], "recovery")
        self.assertEqual(st["bad"], [])  # a manual recovery doesn't blacklist
        b.boot(button=True)  # no prev now: stays, keeps hold
        self.assertEqual(b.state()["active"], "a")

    def test_legacy_root_install(self):
        b = Board(self)
        b._frozen()
        self.assertIsNone(slotboot.boot(False))


class TestUpdater(Base):
    def test_update_installs_into_spare_slot_and_trial_commits(self):
        b = self.migrated()
        up, res = self.update_to(b, "0.4.1")
        self.assertEqual(res, "reset")
        st = b.state()
        self.assertEqual((st["active"], st["prev"], st["trials_left"]), ("b", "a", 3))
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("b", "0.4.1"))
        up = b.updater()
        self.assertTrue(up.trial)
        up._uptime_ms = lambda: 61000
        up.tick()
        self.assertFalse(up.trial)
        self.assertIsNone(b.state()["trials_left"])
        self.assertEqual(up.status()["state"], "idle")

    def test_unchanged_files_are_copied_not_downloaded(self):
        b = self.migrated()
        fetched = []
        orig = b.http
        b.http = lambda url: (fetched.append(url.rsplit("/", 1)[1]), orig(url))[1]
        self.update_to(b, "0.4.1")
        self.assertIn("per_version.mpy", fetched)
        self.assertNotIn("common.mpy", fetched)

    def test_same_files_newer_version_installs_nothing(self):
        b = self.migrated("0.4.0")
        b.publish("0.4.1", files=files_for("0.4.0"))  # a release that changed only the PC app
        def slot_files():
            out = {}
            for p in os.listdir(b.root + "slot_a"):
                if p != "manifest.json":
                    with open(b.root + "slot_a/" + p, "rb") as f:
                        out[p] = f.read()
            return out

        before = slot_files()
        st0 = b.state()
        fetched = []
        orig = b.http
        b.http = lambda url: (fetched.append(url.rsplit("/", 1)[1]), orig(url))[1]
        up = b.updater()
        up.request("install")
        run_jobs(up)  # no SimReset: no slot flip, no restart
        self.assertEqual((up.state, up.available, up.reason), ("idle", None, None))
        self.assertEqual(b.state(), st0)  # slot.json untouched
        self.assertFalse(os.path.exists(b.root + "slot_b/manifest.json"))
        # ...but it takes the new version tag: reported now, and after a restart, with the same files
        self.assertEqual(up.version, "0.4.1")  # what `state` reports as `version`
        self.assertEqual(fetched, ["firmware.json"])  # the feed only: no file downloaded
        self.assertEqual(slot_files(), before)
        self.assertFalse(os.path.exists(b.root + "slot_a/manifest.json.tmp"))
        self.assertEqual(slotboot.slot_manifest("a")["version"], "0.4.1")
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.updater().version, "0.4.1")
        b.http = orig
        b.publish("0.4.2")  # real changes still install
        up2, res = self.update_to(b, "0.4.2")
        self.assertEqual(res, "reset")

    def test_same_files_on_usb_keeps_the_old_tag(self):
        b = self.migrated("0.4.0")
        b.publish("0.4.1", files=files_for("0.4.0"))
        b.rail = "usb"  # no flash writes on USB power
        up = b.updater()
        up.request("check")
        run_jobs(up)
        self.assertEqual((up.state, up.available, up.version), ("idle", None, "0.4.0"))
        self.assertEqual(slotboot.slot_manifest("a")["version"], "0.4.0")
        b.rail = "main"  # the next check on main power takes it
        up.request("check")
        run_jobs(up)
        self.assertEqual(up.version, "0.4.1")

    def test_not_newer_does_nothing(self):
        b = self.migrated("0.4.1")
        up, res = self.update_to(b, "0.4.1")
        self.assertEqual((res, up.status()["state"], up.available), ("no reset", "idle", None))
        up, res = self.update_to(b, "0.4.1-beta.3")
        self.assertEqual(res, "no reset")

    def test_signature_failure(self):
        b = self.migrated()
        up, res = self.update_to(b, "0.4.1", tamper="sig")
        self.assertEqual(res, "no reset")
        self.assertEqual((up.state, up.reason), ("failed", "bad signature"))
        self.assertFalse(os.path.exists(b.root + "slot_b"))
        self.assertEqual(b.state()["active"], "a")

    def test_signed_by_other_key(self):
        b = self.migrated()
        with open(b.root + "ota_key.json", "w") as f:
            json.dump({"ed25519": om.public_key(bytes(32)).hex(), "name": "other"}, f)
        up, _ = self.update_to(b, "0.4.1")
        self.assertEqual(up.reason, "bad signature")

    def test_hash_mismatch_wipes_target(self):
        b = self.migrated()
        up, res = self.update_to(b, "0.4.1", tamper="hash")
        self.assertEqual(res, "no reset")
        self.assertEqual(up.state, "failed")
        self.assertTrue(up.reason.startswith("hash "))
        self.assertEqual(os.listdir(b.root + "slot_b"), [])
        self.assertEqual(b.state()["active"], "a")

    def test_partial_download(self):
        b = self.migrated()
        m, _, files = b.publish("0.4.1")
        b.truncate["beta/%sper_version.mpy" % m["files_base"]] = 100
        up = b.updater()
        up.request("install")
        run_jobs(up)
        self.assertEqual((up.state, up.reason), ("failed", "short read per_version.mpy"))
        self.assertNotIn("manifest.json", os.listdir(b.root + "slot_b"))
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("a", "0.4.0"))

    def test_abi_mismatch_in_manifest(self):
        b = self.migrated()
        up, res = self.update_to(b, "0.4.1", mpy=MPY + 1)
        self.assertEqual((res, up.state, up.reason, up.abi_blocked), ("no reset", "failed", "abi", "0.4.1"))
        self.assertIn("abi", up.led_states())

    def test_min_boot(self):
        b = self.migrated()
        up, _ = self.update_to(b, "0.4.1", min_boot=slotboot.BOOT_VERSION + 1)
        self.assertEqual(up.reason, "boot layer too old")

    def test_channel_mismatch(self):
        b = self.migrated()
        m, feed, files = make_feed("0.4.1", channel="stable")
        b.feed["beta/firmware.json"] = feed  # a stable manifest served on the beta path
        up = b.updater()
        up.request("check")
        run_jobs(up)
        self.assertEqual(up.reason, "channel")

    def test_gates(self):
        b = self.migrated()
        b.publish("0.4.1")
        b.rail = "usb"
        up = b.updater()
        up.request("install")
        run_jobs(up)
        self.assertEqual((up.state, up.reason, up.available), ("available", "rail usb", "0.4.1"))
        self.assertEqual(b.state()["active"], "a")
        b.rail = "main"
        up = b.updater(clock=lambda: ((2026, 12, 10, 14, 0, 0, 3, 344), 0))
        asyncio.run(up.check_and_install(True, manual=False))
        self.assertEqual(up.reason, "outside window")

    def test_rail_drop_mid_download(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        n = [0]
        orig = up._download

        async def dl(url, dst, f):
            n[0] += 1
            b.rail = "usb"  # the PC went to sleep during the first download
            await orig(url, dst, f)
        up._download = dl
        up.request("install")
        run_jobs(up)
        self.assertEqual((up.state, up.reason), ("failed", "rail usb"))
        self.assertEqual(b.state()["active"], "a")

    def test_bad_version_skipped_automatically_but_manual_retries(self):
        b = self.migrated()
        b.write_state(active="a", bad=["0.4.1"])
        b.publish("0.4.1")
        up = b.updater()
        asyncio.run(up.check_and_install(True, manual=False))
        self.assertEqual(up.reason, "bad version")
        self.assertEqual(b.state()["active"], "a")
        up, res = self.update_to(b, "0.4.1")
        self.assertEqual(res, "reset")
        self.assertEqual(b.state()["bad"], [])

    def test_hold_blocks_auto_install_until_manual(self):
        b = self.migrated()
        b.write_state(active="a", hold=True)
        b.publish("0.4.1")
        up = b.updater()
        up._uptime_ms = lambda: 10 ** 7
        up._auto_min = 3 * 60
        up.tick()  # 03:30: the daily job is a check only, because of hold
        run_jobs(up)
        self.assertEqual((up.state, b.state()["active"]), ("available", "a"))
        self.assertTrue(up.status()["hold"])
        up2, res = self.update_to(b, "0.4.1")
        self.assertEqual(res, "reset")
        self.assertFalse(b.state()["hold"])

    def test_daily_auto_install_in_window(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        up._uptime_ms = lambda: 10 ** 7
        up._auto_min = 3 * 60
        up.tick()
        self.assertTrue(up.busy)
        with self.assertRaises(SimReset):
            run_jobs(up)
        up.tick()  # same day: no second run
        self.assertEqual(up.coord.jobs, [])

    def test_request_is_idempotent_and_validated(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        up.request("check")
        st = up.request("check")  # resent while busy: status, nothing new queued
        self.assertEqual((st["state"], len(up.coord.jobs)), ("checking", 1))
        with self.assertRaises(ValueError):
            up.request("explode")
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))

    def test_settings_action_writes_device_json(self):
        b = self.migrated()
        with open(b.root + "device.json", "w") as f:
            json.dump({"profile": "21x31", "channel": "stable"}, f)
        up = b.updater()
        st = up.request("settings", {"action": "settings", "auto": "notify", "channel": "beta"})
        self.assertEqual(st["auto"], "notify")
        with open(b.root + "device.json") as f:
            self.assertEqual(json.load(f), {"profile": "21x31", "channel": "beta", "auto_update": "notify"})
        with self.assertRaises(ValueError):
            up.request("settings", {"auto": "always"})

    def test_disabled_without_key_or_with_http_feed(self):
        b = self.migrated()
        os.remove(b.root + "ota_key.json")
        up = b.updater()
        self.assertEqual((up.status()["state"], up.status()["reason"]), ("disabled", "no key"))
        with self.assertRaises(ValueError):
            up.request("check")
        b2 = self.migrated()
        up = b2.updater(settings={"dev_feed": False})
        self.assertEqual(up.status()["reason"], "insecure feed")

    def test_trial_unhealthy_restarts(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a", trials_left=2)
        up = b.updater()
        up.coord.scene_error = {"scene": "fire", "error": "boom"}
        up._uptime_ms = lambda: 61000
        up.tick()
        self.assertTrue(up.trial)  # a failing scene keeps the trial open
        up._uptime_ms = lambda: updater.UNHEALTHY_MS + 1
        with self.assertRaises(SimReset):
            up.tick()
        with self.assertRaises(ValueError):
            up.request("check")  # no checks while on trial

    def test_dismiss(self):
        b = self.migrated()
        b.write_state(active="a", event={"kind": "rolled_back", "version": "0.4.1"})
        up = b.updater()
        self.assertIn("rolled_back", up.led_states())
        up.request("dismiss")
        self.assertIsNone(b.state()["event"])
        self.assertNotIn("rolled_back", up.led_states())

    def test_status_fits_state_reply(self):
        b = self.migrated()
        up = b.updater()
        up.reason = "x" * 60
        up.available = "1000.1000.1000-beta.1000"
        up.progress = [64, 64]
        up.last_check = 2 ** 31
        self.assertLess(len(json.dumps(up.status())), 330)


class TestReviewFixes(Base):
    """Cases from the G4b review."""

    def _patch(self, mod, name, value):
        old = getattr(mod, name)
        setattr(mod, name, value)
        self.addCleanup(setattr, mod, name, old)

    def test_ctrl_c_in_crash_delay_leaves_no_armed_watchdog(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1", files=files_for("0.4.1", crash=True))
        b.write_state(active="b", prev="a", trials_left=3)

        def sleep(_s):
            raise KeyboardInterrupt()
        self._patch(slotboot, "time", types.SimpleNamespace(sleep=sleep, time=slotboot.time.time))
        with self.assertRaises(KeyboardInterrupt):
            b.boot()
        self.assertEqual(FakeWDT.instances[-1].timeout, slotboot.WDT_OFF_MS)

    def test_late_crash_after_ticks_wrap_is_not_a_boot_crash(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a")
        b.app_behaviour = "crash"
        self._patch(slotboot, "ticks_diff", lambda a, c: -5)  # what ticks_diff gives 6-12 days after start
        self.assertEqual(b.boot(), "reset")
        self.assertIsNone(b.state()["trials_left"])  # not put on probation
        self.assertEqual(slotboot._crashes(), 0)

    def test_rollback_resets_crash_counter(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1", files=files_for("0.4.1", crash=True))
        b.write_state(active="b", prev="a", trials_left=3)
        for _ in range(3):
            b.boot()
        self.assertEqual(slotboot._crashes(), 3)
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("a", "0.4.0"))
        self.assertEqual(slotboot._crashes(), 0)  # slot a gets its own CRASH_LOOP tries

    def test_incomplete_active_without_prev_boots_other_complete_slot(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev=None)
        os.remove(b.root + "slot_b/manifest.json")
        self.assertEqual(b.boot(), "ran")
        self.assertEqual(b.running_version(), ("a", "0.4.0"))
        b2 = self.migrated()
        b2.install_slot("b", "0.4.1")
        b2.write_state(active="a", prev=None, bad=["0.4.1"])
        os.remove(b2.root + "slot_a/manifest.json")
        self.assertEqual(b2.state()["active"], "a")
        b2.boot()
        self.assertEqual(b2.state()["active"], "a")  # never falls back onto a known-bad version

    def test_missing_slot_json_remembers_other_slot_as_prev(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        os.remove(b.root + "slot.json")
        slotboot.ROOT = b.root
        self.assertEqual((slotboot.load_state()["active"], slotboot.load_state()["prev"]), ("b", "a"))

    def test_updater_uptime_survives_ticks_wrap(self):
        b = self.migrated()
        up = b.updater()
        self._patch(updater, "ticks_diff", lambda a, c: -1)
        self.assertEqual(up._uptime_ms(), 1 << 28)
        self._patch(updater, "ticks_diff", lambda a, c: 5)
        self.assertEqual(up._uptime_ms(), 1 << 28)  # latched

    def test_broken_tick_on_trial_still_restarts(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a", trials_left=2)
        up = b.updater()

        def bad_tick():
            raise AttributeError("broken release")
        up.tick = bad_tick
        up._uptime_ms = lambda: updater.UNHEALTHY_MS + 1

        async def no_sleep(_ms):
            return None
        self._patch(updater, "sleep_ms", no_sleep)
        with self.assertRaises(SimReset):
            asyncio.run(up.run())

    def test_status_and_led_do_not_read_flash(self):
        b = self.migrated()
        b.write_state(active="a", event={"kind": "rolled_back", "version": "0.4.1"})
        up = b.updater()

        def boom():
            raise AssertionError("slot.json read")
        self._patch(slotboot, "load_state", boom)
        self.assertEqual(up.led_states(), ["rolled_back"])
        self.assertEqual(up.status()["event"]["version"], "0.4.1")

    def test_rail_drop_during_check_writes_nothing(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        orig = up.check

        async def check():
            r = await orig()
            b.rail = "usb"
            return r
        up.check = check
        up.request("install")
        run_jobs(up)
        self.assertEqual(up.reason, "rail usb")
        self.assertFalse(os.path.exists(b.root + "slot_b"))

    def test_channel_change_clears_available(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        up.request("check")
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up.request("settings", {"channel": "stable"})
        self.assertEqual((up.state, up.available), ("idle", None))

    def test_slow_server_times_out(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        self._patch(updater, "ticks_diff", lambda a, c: updater.FILE_DEADLINE_MS + 1)
        up.request("check")
        run_jobs(up)
        self.assertEqual((up.state, up.reason), ("failed", "timeout feed"))

    def test_bool_schema_rejected(self):
        m, _, _ = make_feed("0.4.1")
        m["schema"] = True
        with self.assertRaises(updater.Fail):
            updater.check_manifest(m, "beta")


class TestPowerLoss(Base):
    def _install_with_cut(self, at, after=False):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater()
        up.request("install")
        cut = PowerCutFS(at, after)
        outcome = "completed"
        with cut:
            try:
                run_jobs(up)
            except PowerCut:
                outcome = "cut"
            except SimReset:
                outcome = "reset"
        return b, cut, outcome

    def test_power_loss_at_every_write(self):
        b, cut, outcome = self._install_with_cut(10 ** 6)
        self.assertEqual(outcome, "reset")
        total = cut.n
        self.assertGreater(total, 6)
        seen = set()
        for at, after in [(i, a) for i in range(1, total + 1) for a in (False, True)]:
            b, cut, outcome = self._install_with_cut(at, after)
            self.assertEqual(outcome, "cut", at)
            # power back: the board must boot a complete slot, old or new (new only on trial)
            self.assertEqual(b.boot(), "ran", at)
            slot, version = b.running_version()
            seen.add(version)
            st = b.state()
            if version == "0.4.1":
                self.assertEqual((slot, st["prev"]), ("b", "a"), at)
                self.assertIsNotNone(st["trials_left"], at)
            else:
                self.assertEqual(slot, "a", at)
                # and a fresh install still works afterwards
                up = b.updater()
                up.request("install")
                with self.assertRaises(SimReset):
                    run_jobs(up)
                self.assertEqual(b.state()["active"], "b", at)
        self.assertEqual(seen, {"0.4.0", "0.4.1"})

    def test_power_loss_during_trial_writes(self):
        b = self.migrated()
        b.install_slot("b", "0.4.1")
        b.write_state(active="b", prev="a", trials_left=3)
        with PowerCutFS(1):
            with self.assertRaises(PowerCut):
                b.boot()  # cut while main.py writes the decrement
        b.boot()
        self.assertEqual(b.running_version(), ("b", "0.4.1"))
        self.assertEqual(b.state()["trials_left"], 2)
        with PowerCutFS(1):
            with self.assertRaises(PowerCut):
                slotboot.commit()  # cut while committing: still on trial, next boot decrements again
        self.assertEqual(b.state()["trials_left"], 2)
        self.assertTrue(os.path.exists(b.root + "slot.json"))


class TestAwayWindowAndTcp(Base):
    """Away+main auto-install window, fallback window, manual gates, and TCP 5008 update command."""

    DAYTIME = staticmethod(lambda: ((2026, 12, 10, 14, 0, 0, 3, 344), 1765375200))
    NEXT_DAY = staticmethod(lambda: ((2026, 12, 11, 14, 0, 0, 4, 345), 1765461600))
    NIGHT = staticmethod(lambda: ((2026, 12, 10, 3, 30, 0, 3, 344), 1765337400))

    def _set_away(self, up, away, age_ms=0):
        up.coord.control.away = away
        up.coord.control.away_ms = updater.ticks_ms() - age_ms

    def _patch(self, mod, name, value):
        old = getattr(mod, name)
        setattr(mod, name, value)
        self.addCleanup(setattr, mod, name, old)

    def test_away_and_main_installs_in_auto(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up.request("check")
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        self.assertTrue(up.busy)
        self.assertEqual(len(up.coord.jobs), 1)
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")

    def test_away_auto_install_at_most_once_per_version_per_day(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up.request("check")
        run_jobs(up)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        # First attempt blocked mid-flight (rail drops during check) -> stays available, counts as today's attempt
        orig_check = up.check

        async def check_then_usb():
            r = await orig_check()
            b.rail = "usb"
            return r

        up.check = check_then_usb
        up.tick()
        run_jobs(up)
        self.assertEqual((up.state, up.reason), ("available", "rail usb"))
        b.rail = "main"
        up.check = orig_check
        up.tick()  # same day + same version: no second install attempt
        self.assertEqual(up.coord.jobs, [])
        # Next day: allowed again
        up._clock = self.NEXT_DAY
        up.tick()
        self.assertEqual(len(up.coord.jobs), 1)
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")

    def test_away_on_usb_rail_does_not_install(self):
        b = self.migrated()
        b.publish("0.4.1")
        b.rail = "usb"
        up = b.updater(clock=self.DAYTIME)
        up.request("check")
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        self.assertEqual(up.gates(manual=False), "rail usb")
        self.assertEqual(b.state()["active"], "a")

    def test_notify_never_installs(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(settings={"auto": "notify"}, clock=self.NIGHT)
        up._uptime_ms = lambda: 10 ** 7
        up._auto_min = 3 * 60
        self._set_away(up, True)
        up.tick()  # daily check in notify mode: check only
        run_jobs(up)
        self.assertEqual((up.state, up.available, b.state()["active"]), ("available", "0.4.1", "a"))
        up.tick()  # away + main, still notify: never installs
        self.assertEqual(up.coord.jobs, [])
        self.assertEqual(b.state()["active"], "a")

    def test_stale_away_falls_back_to_window(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up.request("check")
        run_jobs(up)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True, age_ms=updater.AWAY_STALE_MS + 1000)
        self.assertIsNone(up.host_away())
        self.assertEqual(up.gates(manual=False), "outside window")
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        # Same stale away report inside the 03:00-05:00 fallback window -> allowed
        up._clock = self.NIGHT
        self.assertIsNone(up.gates(manual=False))
        with self.assertRaises(SimReset):
            asyncio.run(up.check_and_install(True, manual=False))
        self.assertEqual(b.state()["active"], "b")

    def test_daytime_away_runs_daily_check_then_auto_installs(self):
        # W-02: a PC that is off at night still updates: the daily check also runs while the user is away
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up._uptime_ms = lambda: 10 ** 7
        up.tick()  # daytime, away unknown: no check
        self.assertEqual(up.coord.jobs, [])
        self._set_away(up, False)
        up.tick()  # user present: no check
        self.assertEqual(up.coord.jobs, [])
        self._set_away(up, True)
        up.tick()
        self.assertEqual(len(up.coord.jobs), 1)
        run_jobs(up)
        self.assertEqual((up.state, up.available, b.state()["active"]), ("available", "0.4.1", "a"))
        up.tick()  # next tick: the away + main install picks it up
        self.assertEqual(len(up.coord.jobs), 1)
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")

    def test_daytime_away_check_at_most_once_per_day(self):
        b = self.migrated()
        b.publish("0.4.0")  # nothing newer
        up = b.updater(clock=self.DAYTIME)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("idle", None))
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        up._clock = self.NEXT_DAY
        up.tick()
        self.assertEqual(len(up.coord.jobs), 1)

    def test_daytime_away_check_skipped_after_todays_check_or_without_wifi(self):
        b = self.migrated()
        b.publish("0.4.0")
        up = b.updater(clock=self.DAYTIME)
        up._uptime_ms = lambda: 10 ** 7
        up.request("check")  # a manual check today counts as the daily one
        run_jobs(up)
        self._set_away(up, True)
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        up._clock = self.NEXT_DAY
        up.coord.net.is_connected = lambda: False  # no Wi-Fi: wait, don't burn the day on "no wifi"
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        up.coord.net.is_connected = lambda: True
        up.tick()
        self.assertEqual(len(up.coord.jobs), 1)

    def test_daytime_away_check_finds_hotfix_past_a_bad_version(self):
        # A stale `available` (here a version that rolled back before) must not block the next day's check
        b = self.migrated()
        b.write_state(active="a", bad=["0.4.1"])
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up.tick()  # bad version: no install, no second check today
        self.assertEqual((up.coord.jobs, up.reason), ([], "bad version"))
        b.publish("0.4.2")
        up._clock = self.NEXT_DAY
        up.tick()  # stale 0.4.1 is still bad: the away check runs and finds 0.4.2
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.2"))
        up.tick()
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")

    def test_failed_night_check_does_not_use_up_the_away_check(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(settings={"auto": "notify"}, clock=self.NIGHT)
        up._uptime_ms = lambda: 10 ** 7
        up._auto_min = 3 * 60
        up.coord.net.is_connected = lambda: False
        up.tick()  # night check: no Wi-Fi -> failed
        run_jobs(up)
        self.assertEqual((up.state, up.reason), ("failed", "no wifi"))
        up.coord.net.is_connected = lambda: True
        up._clock = self.DAYTIME
        self._set_away(up, True)
        up.tick()
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))

    def test_daytime_away_check_on_usb_rail_checks_but_does_not_install(self):
        b = self.migrated()
        b.publish("0.4.1")
        b.rail = "usb"
        up = b.updater(clock=self.DAYTIME)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        b.rail = "main"  # PC wakes, user still away: installs
        up.tick()
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")

    def test_daytime_away_check_respects_off_and_notify(self):
        b = self.migrated()
        b.publish("0.4.1")
        off = b.updater(settings={"auto": "off"}, clock=self.DAYTIME)
        off._uptime_ms = lambda: 10 ** 7
        self._set_away(off, True)
        off.tick()
        self.assertEqual(off.coord.jobs, [])
        up = b.updater(settings={"auto": "notify"}, clock=self.DAYTIME)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up.tick()  # notify: check only, never installs
        self.assertEqual(up.coord.jobs, [])
        self.assertEqual(b.state()["active"], "a")

    def test_user_present_blocks_auto_install(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.NIGHT)
        self._set_away(up, False)
        self.assertEqual(up.gates(manual=False), "user present")

    def test_manual_install_blocked_by_rail_and_time(self):
        b = self.migrated()
        b.publish("0.4.1")
        b.rail = "usb"
        up = b.updater(clock=self.DAYTIME)
        up.request("install")
        run_jobs(up)
        self.assertEqual((up.state, up.available, up.reason), ("available", "0.4.1", "rail usb"))
        self.assertEqual(b.state()["active"], "a")
        b.rail = "main"
        self._patch(updater.lumitron_time, "time_valid", lambda: False)
        up.request("install")
        run_jobs(up)
        self.assertEqual((up.state, up.available, up.reason), ("available", "0.4.1", "no time"))
        self.assertEqual(b.state()["active"], "a")

    def test_manual_install_on_usb_rail_with_usb_ok(self):
        b = self.migrated()
        b.publish("0.4.1")
        b.rail = "usb"
        up = b.updater(clock=self.DAYTIME)
        up.request("check", {"usb_ok": True})  # only an install takes usb_ok
        run_jobs(up)
        self.assertFalse(up._usb_ok)
        up.request("install", {"action": "install", "usb_ok": True})
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")
        self.assertFalse(up._usb_ok)  # one install only: automatic ones still need main power
        self.assertEqual(up.gates(manual=False), "rail usb")

    def test_away_respects_hold_and_bad_list(self):
        b = self.migrated()
        b.write_state(active="a", hold=True)
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up.request("check")
        run_jobs(up)
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        up.tick()
        self.assertEqual(up.coord.jobs, [])

        b2 = self.migrated()
        b2.write_state(active="a", bad=["0.4.1"])
        b2.publish("0.4.1")
        up2 = b2.updater(clock=self.DAYTIME)
        up2.request("check")
        run_jobs(up2)
        up2._uptime_ms = lambda: 10 ** 7
        self._set_away(up2, True)
        up2.tick()
        self.assertEqual(up2.coord.jobs, [])
        self.assertEqual(up2.reason, "bad version")
        # Subsequent ticks same day must not re-read /slot.json every second
        def boom():
            raise AssertionError("slot.json read")
        self._patch(slotboot, "load_state", boom)
        up2.tick()
        self.assertEqual(up2.coord.jobs, [])

    def test_tcp_update_command_mirrors_udp(self):
        import lumitron_control

        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        ctl = lumitron_control.Control(up.coord, udp_port=0, tcp_port=0)
        up.coord.control = ctl

        async def tcp_exchange(hdr):
            srv = await asyncio.start_server(ctl._tcp_client, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write((json.dumps(hdr) + "\n").encode())
                await writer.drain()
                line = await reader.readline()
                writer.close()
                await writer.wait_closed()
                return json.loads(line)
            finally:
                srv.close()
                await srv.wait_closed()

        r1 = asyncio.run(tcp_exchange({"cmd": "update", "action": "check"}))
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["v"], lumitron_control.PROTO)
        self.assertEqual(r1["update"]["state"], "checking")
        self.assertEqual(len(up.coord.jobs), 1)
        # Idempotent while busy
        r2 = asyncio.run(tcp_exchange({"cmd": "update", "action": "install"}))
        self.assertTrue(r2["ok"])
        self.assertEqual(len(up.coord.jobs), 1)
        # Invalid action rejected identically to UDP
        r3 = asyncio.run(tcp_exchange({"cmd": "update", "action": "explode"}))
        self.assertFalse(r3["ok"])
        self.assertIn("action must be", r3["error"])
        # Running queued check reports available
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        # TCP install starts install and resets
        r4 = asyncio.run(tcp_exchange({"cmd": "update", "action": "install"}))
        self.assertTrue(r4["ok"])
        with self.assertRaises(SimReset):
            run_jobs(up)
        self.assertEqual(b.state()["active"], "b")

    def test_control_handle_udp_state_and_hello_away_values(self):
        import lumitron_control

        b = self.migrated()
        up = b.updater(clock=self.DAYTIME)
        ctl = lumitron_control.Control(up.coord, udp_port=0, tcp_port=0)
        up.coord.control = ctl
        sent = []
        ctl._send = lambda obj, addr: sent.append(obj)
        ctl.state = lambda: {"scene": "fire"}
        self._patch(lumitron_control, "TOKEN", "")

        ctl._handle(json.dumps({"id": 1, "cmd": "state", "away": True}).encode(), ("127.0.0.1", 9999))
        self.assertTrue(sent[-1]["ok"])
        self.assertIs(ctl.away, True)
        self.assertIsNotNone(ctl.away_ms)
        self.assertIs(up.host_away(), True)

        ctl._handle(json.dumps({"id": 2, "cmd": "hello", "away": False}).encode(), ("127.0.0.1", 9999))
        self.assertTrue(sent[-1]["ok"])
        self.assertIs(ctl.away, False)
        self.assertIs(up.host_away(), False)

        # Non-bool away payloads are ignored without mutating ctl.away / ctl.away_ms
        prev_away, prev_ms = ctl.away, ctl.away_ms
        for i, bad_val in enumerate(("yes", 1, 0, None, [True]), start=3):
            cmd = "state" if i % 2 else "hello"
            ctl._handle(json.dumps({"id": i, "cmd": cmd, "away": bad_val}).encode(), ("127.0.0.1", 9999))
            self.assertTrue(sent[-1]["ok"])
            self.assertIs(ctl.away, prev_away)
            self.assertEqual(ctl.away_ms, prev_ms)

    def test_host_away_expires_in_idle_tick_and_survives_ticks_wrap(self):
        b = self.migrated()
        up = b.updater(clock=self.DAYTIME)
        self.assertEqual(up.state, "idle")
        up.coord.control.away = True
        up.coord.control.away_ms = 100

        # While idle, tick() still expires stale away_ms so 30-bit wraparound cannot resurrect it
        self._patch(updater, "ticks_diff", lambda a, c: updater.AWAY_STALE_MS + 1)
        up.tick()
        self.assertIsNone(up.coord.control.away_ms)

        # After wraparound brings ticks_diff back into [0, AWAY_STALE_MS], away stays expired
        self._patch(updater, "ticks_diff", lambda a, c: 50)
        self.assertIsNone(up.host_away())

        # Negative ticks_diff (past half-period wrap) also latches away_ms to None
        up.coord.control.away = True
        up.coord.control.away_ms = 200
        self._patch(updater, "ticks_diff", lambda a, c: -5)
        self.assertIsNone(up.host_away())
        self.assertIsNone(up.coord.control.away_ms)

    def test_away_main_skips_auto_install_when_time_invalid(self):
        b = self.migrated()
        b.publish("0.4.1")
        up = b.updater(clock=self.DAYTIME)
        up.request("check")
        run_jobs(up)
        self.assertEqual((up.state, up.available), ("available", "0.4.1"))
        up._uptime_ms = lambda: 10 ** 7
        self._set_away(up, True)
        self._patch(updater.lumitron_time, "time_valid", lambda: False)
        up.tick()
        self.assertEqual(up.coord.jobs, [])
        self.assertEqual(b.state()["active"], "a")

    def test_tcp_update_token_and_settings(self):
        import lumitron_control

        b = self.migrated()
        b.publish("0.4.1")
        with open(b.root + "device.json", "w") as f:
            json.dump({"profile": "21x31"}, f)
        up = b.updater(clock=self.DAYTIME)
        ctl = lumitron_control.Control(up.coord, udp_port=0, tcp_port=0)
        up.coord.control = ctl
        self._patch(lumitron_control, "TOKEN", "secret-tok")

        async def tcp_exchange(hdr):
            srv = await asyncio.start_server(ctl._tcp_client, "127.0.0.1", 0)
            port = srv.sockets[0].getsockname()[1]
            try:
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write((json.dumps(hdr) + "\n").encode())
                await writer.drain()
                line = await reader.readline()
                writer.close()
                await writer.wait_closed()
                return json.loads(line)
            finally:
                srv.close()
                await srv.wait_closed()

        r_missing = asyncio.run(tcp_exchange({"cmd": "update", "action": "check"}))
        self.assertFalse(r_missing["ok"])
        self.assertEqual(r_missing["error"], "bad token")
        self.assertEqual(r_missing["v"], lumitron_control.PROTO)

        r_wrong = asyncio.run(tcp_exchange({"cmd": "update", "action": "check", "token": "nope"}))
        self.assertFalse(r_wrong["ok"])
        self.assertEqual(r_wrong["error"], "bad token")

        r_set = asyncio.run(tcp_exchange({
            "cmd": "update",
            "action": "settings",
            "auto": "notify",
            "channel": "stable",
            "token": "secret-tok",
        }))
        self.assertTrue(r_set["ok"])
        self.assertEqual(r_set["v"], lumitron_control.PROTO)
        self.assertEqual(r_set["update"]["auto"], "notify")
        self.assertEqual(up.settings["auto"], "notify")
        self.assertEqual(up.settings["channel"], "stable")
        with open(b.root + "device.json") as f:
            self.assertEqual(json.load(f), {"profile": "21x31", "auto_update": "notify", "channel": "stable"})


if __name__ == "__main__":
    unittest.main(verbosity=1)
