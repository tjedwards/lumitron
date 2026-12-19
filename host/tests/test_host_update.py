"""host_update: signed host.json checks, installer download/verify, user-only installs (local fake feed)."""

import ast
import functools
import hashlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path, PurePosixPath

from lumitron_host import host_update as hu

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "firmware" / "tools"))
import ota_manifest as om  # noqa: E402  (signing side of the same envelope)

SEED = bytes(range(32))
PUB = om.public_key(SEED).hex()
OTHER_SEED = bytes(range(1, 33))
INSTALLER = b"MZ fake Lumitron installer " * 100


def manifest(version="0.5.0", channel="stable", **over):
    m = {"schema": 1, "product": "lumitron-host", "version": version, "channel": channel, "proto": 1,
         "created": "2026-12-10T12:00:00Z", "notes": "fixes",
         "windows": {"url": hu.installer_url(version), "sha256": hashlib.sha256(INSTALLER).hexdigest(),
                     "size": len(INSTALLER)}}
    m.update(over)
    return m


@functools.lru_cache(maxsize=None)
def _signed(body, seed):
    return om.signed_feed(json.loads(body), seed)


def feed(m, seed=SEED):
    """Signed host.json bytes (memoized: pure-Python Ed25519 signing is slow)."""
    return _signed(json.dumps(m, sort_keys=True), seed)


class FakeResp(io.BytesIO):
    def __init__(self, data, headers=None):
        super().__init__(data)
        self.headers = headers or {}


class FakeOpener:
    """Maps URLs to bytes; records requests."""

    def __init__(self, routes, send_length=True):
        self.routes = routes
        self.seen = []
        self.send_length = send_length

    def open(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else req
        self.seen.append(url)
        if url not in self.routes:
            raise urllib.error.URLError("no route " + url)
        data = self.routes[url]
        return FakeResp(data, {"Content-Length": str(len(data))} if self.send_length else {})


class FeedServer:
    """A local fake Pages site: <root>/<channel>/host.json over http://127.0.0.1."""

    def __init__(self, root):
        handler = functools.partial(_QuietHandler, directory=str(root))
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, raw, channel="stable"):
        d = self.root / channel
        d.mkdir(exist_ok=True)
        (d / "host.json").write_bytes(raw)

    def check(self, channel="stable", current="0.4.0", kind="command", **kw):
        with FeedServer(self.root) as srv:
            return hu.check(channel, feed_url=srv.url, current=current, public_key=PUB, kind=kind, **kw)

    def test_newer_version_is_offered(self):
        self.publish(feed(manifest("0.5.0")))
        info = self.check()
        self.assertEqual(info.version, "0.5.0")
        self.assertEqual(info.current, "0.4.0")
        self.assertEqual(info.kind, "command")
        self.assertEqual(info.command, ("uv", "tool", "install", "--force",
                                        "lumitron @ git+https://github.com/tjedwards/lumitron@v0.5.0#subdirectory=host"))
        self.assertEqual(info.sha256, hashlib.sha256(INSTALLER).hexdigest())

    def test_same_or_older_version_is_not_offered(self):
        self.publish(feed(manifest("0.5.0")))
        self.assertIsNone(self.check(current="0.5.0"))
        self.assertIsNone(self.check(current="0.6.0"))
        self.assertIsNone(self.check(current="0.6.0b1"))

    def test_release_sorts_after_its_betas_pep440_current(self):
        self.publish(feed(manifest("0.5.0", "beta")), "beta")
        info = self.check("beta", current="0.5.0b3")
        self.assertEqual((info.version, info.current), ("0.5.0", "0.5.0-beta.3"))

    def test_bad_signature_rejected(self):
        raw = bytearray(feed(manifest()))
        i = raw.rfind(b'"sig":"') + 7
        raw[i] = ord("0") if raw[i] != ord("0") else ord("1")
        self.publish(bytes(raw))
        with self.assertRaisesRegex(hu.UpdateError, "bad signature"):
            self.check()

    def test_other_key_rejected(self):
        self.publish(feed(manifest(), OTHER_SEED))
        with self.assertRaisesRegex(hu.UpdateError, "bad signature"):
            self.check()

    def test_tampered_manifest_rejected(self):
        raw = feed(manifest()).replace(b'"version":"0.5.0"', b'"version":"0.9.0"')
        self.publish(raw)
        with self.assertRaises(hu.UpdateError):
            self.check()

    def test_beta_manifest_on_stable_path_rejected(self):
        self.publish(feed(manifest("0.5.0-beta.1", "beta")))
        with self.assertRaisesRegex(hu.UpdateError, "channel mismatch"):
            self.check()

    def test_firmware_manifest_rejected(self):
        self.publish(feed(manifest(product="lumitron-panel")))
        with self.assertRaisesRegex(hu.UpdateError, "product"):
            self.check()

    def test_installer_url_allowlist(self):
        bad = [
            "https://github.com/someone/lumitron/releases/download/v0.5.0/Lumitron-Setup-0.5.0.exe",
            "https://github.com/tjedwards/lumitron/releases/download/v0.4.0/Lumitron-Setup-0.5.0.exe",
            hu.installer_url("0.5.0") + "?x=1",
            "http://github.com/tjedwards/lumitron/releases/download/v0.5.0/Lumitron-Setup-0.5.0.exe",
            "https://evil.example/Lumitron-Setup-0.5.0.exe",
        ]
        for url in bad:
            m = manifest()
            m["windows"]["url"] = url
            self.publish(feed(m))
            with self.subTest(url=url), self.assertRaisesRegex(hu.UpdateError, "windows.url"):
                self.check()

    def test_bad_sha_and_size_rejected(self):
        for field, value in (("sha256", "AB" * 32), ("sha256", "ab" * 31), ("size", 0), ("size", True),
                             ("size", hu.MAX_INSTALLER_BYTES + 1)):
            m = manifest()
            m["windows"][field] = value
            self.publish(feed(m))
            with self.subTest(field=field, value=value), self.assertRaises(hu.UpdateError):
                self.check()

    def test_notes_are_capped_and_plain(self):
        self.publish(feed(manifest(notes="a\x1b[31mb\nc")))
        self.assertEqual(self.check().notes, "a[31mb\nc")
        self.publish(feed(manifest(notes="x" * (hu.MAX_NOTES + 1))))
        with self.assertRaisesRegex(hu.UpdateError, "notes"):
            self.check()

    def test_oversized_feed_rejected(self):
        self.publish(b"{" + b" " * (hu.MAX_FEED_BYTES + 10))
        with self.assertRaisesRegex(hu.UpdateError, "too large"):
            self.check()

    def test_missing_feed_is_an_error(self):
        with self.assertRaisesRegex(hu.UpdateError, "could not fetch"):
            self.check()

    def test_disabled_without_key_or_version(self):
        with self.assertRaises(hu.UpdateDisabled):
            hu.check("stable", feed_url="http://127.0.0.1:9", current="0.4.0", public_key="")
        with self.assertRaises(hu.UpdateDisabled):
            hu.check("stable", feed_url="http://127.0.0.1:9", current="garbage", public_key=PUB)

    def test_feed_must_be_https(self):
        with self.assertRaisesRegex(hu.UpdateError, "https"):
            hu.check("stable", feed_url="http://example.com", current="0.4.0", public_key=PUB)

    def test_bad_channel(self):
        with self.assertRaises(ValueError):
            hu.check("nightly", current="0.4.0", public_key=PUB)


def info_for(version="0.5.0", kind="installer"):
    raw = feed(manifest(version))
    return hu._info_from_feed(raw, "0.4.0", kind, PUB, "stable")


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "updates"
        self.launched = []
        self.opener = FakeOpener({hu.installer_url("0.5.0"): INSTALLER})

    def tearDown(self):
        self.tmp.cleanup()

    def test_apply_requires_user_confirmation(self):
        for value in (False, None, 1, "yes"):
            with self.subTest(value=value), self.assertRaises(hu.UpdateError):
                hu.apply(info_for(), user_confirmed=value, dest_dir=self.dir, opener=self.opener,
                         launch=self.launched.append)
        self.assertEqual(self.launched, [])
        self.assertEqual(self.opener.seen, [])

    def test_linux_apply_returns_pinned_command_only(self):
        res = hu.apply(info_for(kind="command"), user_confirmed=True, launch=self.launched.append)
        self.assertEqual(res.kind, "manual")
        self.assertIn("lumitron @ git+https://github.com/tjedwards/lumitron@v0.5.0#subdirectory=host", res.command)
        self.assertEqual(self.launched, [])

    def test_windows_apply_downloads_verifies_and_runs_silently(self):
        res = hu.apply(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener,
                       launch=self.launched.append)
        self.assertEqual(res.kind, "restarting")
        exe = self.dir / "Lumitron-Setup-0.5.0.exe"
        self.assertEqual(exe.read_bytes(), INSTALLER)
        (argv,) = self.launched
        self.assertEqual(argv[0], str(exe))
        self.assertEqual(argv[1:5], list(hu.INSTALLER_ARGS))
        self.assertTrue(argv[5].startswith("/LOG="))
        self.assertEqual(json.loads((self.dir / hu.ATTEMPT_FILE).read_text()), {"version": "0.5.0"})
        self.assertEqual([p.name for p in self.dir.iterdir() if p.suffix == ".part"], [])

    def test_launch_installer_flags_exclude_detached_process(self):
        with mock.patch.object(hu.subprocess, "DETACHED_PROCESS", 0x00000008, create=True), \
                mock.patch.object(hu.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, create=True), \
                mock.patch.object(hu.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
                mock.patch.object(hu.subprocess, "Popen") as popen:
            hu._launch_installer(Path("setup.exe"), Path("install.log"))
        popen.assert_called_once()
        argv = popen.call_args.args[0]
        self.assertEqual(argv, ["setup.exe", *hu.INSTALLER_ARGS, "/LOG=install.log"])
        flags = popen.call_args.kwargs["creationflags"]
        self.assertTrue(flags & 0x00000200)
        self.assertTrue(flags & 0x08000000)
        self.assertFalse(flags & 0x00000008, "DETACHED_PROCESS and CREATE_NO_WINDOW are exclusive")

    def test_hash_mismatch_never_runs(self):
        self.opener.routes[hu.installer_url("0.5.0")] = INSTALLER[:-1] + b"X"
        with self.assertRaisesRegex(hu.UpdateError, "sha256"):
            hu.apply(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener,
                     launch=self.launched.append)
        self.assertEqual(self.launched, [])
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_oversized_download_aborts(self):
        self.opener.routes[hu.installer_url("0.5.0")] = INSTALLER + b"more"
        with self.assertRaisesRegex(hu.UpdateError, "size"):
            hu.download(info_for(), dest_dir=self.dir, opener=self.opener)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_installer_swapped_after_download_never_runs(self):
        info = info_for()
        path = hu.download(info, dest_dir=self.dir, opener=self.opener)
        path.write_bytes(b"MZ evil" + INSTALLER[7:])
        with self.assertRaisesRegex(hu.UpdateError, "sha256"):
            hu._run_verified(info, self.dir, self.launched.append)
        self.assertEqual(self.launched, [])

    def test_verified_copy_is_reused(self):
        info = info_for()
        hu.download(info, dest_dir=self.dir, opener=self.opener)
        hu.download(info, dest_dir=self.dir, opener=self.opener)
        self.assertEqual(len(self.opener.seen), 1)

    def test_cancel(self):
        with self.assertRaisesRegex(hu.UpdateError, "cancelled"):
            hu.download(info_for(), dest_dir=self.dir, opener=self.opener, cancel=lambda: True)

    def test_chunked_oversized_and_truncated_downloads_abort(self):
        for body, msg in ((INSTALLER + b"more", "larger"), (INSTALLER[:-5], "sha256")):
            opener = FakeOpener({hu.installer_url("0.5.0"): body}, send_length=False)
            with self.subTest(msg=msg), self.assertRaisesRegex(hu.UpdateError, msg):
                hu.download(info_for(), dest_dir=self.dir, opener=opener)
            self.assertEqual(list(self.dir.iterdir()), [])

    def test_deadline(self):
        with self.assertRaisesRegex(hu.UpdateError, "too long"):
            hu.download(info_for(), dest_dir=self.dir, opener=self.opener, deadline_s=-1)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
    def test_symlinked_installer_never_runs(self):
        info = info_for()
        self.dir.mkdir(parents=True)
        real = Path(self.tmp.name) / "real.exe"
        real.write_bytes(INSTALLER)
        try:
            os.symlink(real, self.dir / "Lumitron-Setup-0.5.0.exe")
        except OSError as e:  # Windows without Developer Mode / elevation
            self.skipTest(f"symlinks unavailable: {e}")
        with self.assertRaises(hu.UpdateError):
            hu.apply(info, user_confirmed=True, dest_dir=self.dir, opener=self.opener, launch=self.launched.append)
        self.assertEqual(self.launched, [])

    def test_schedule_on_command_install_is_manual(self):
        res = hu.schedule(info_for(kind="command"), user_confirmed=True, dest_dir=self.dir)
        self.assertEqual(res.kind, "manual")
        self.assertFalse(self.dir.exists())

    def test_installer_url_must_match_version(self):
        info = info_for()
        forged = hu.UpdateInfo(**{**info.__dict__, "url": "https://evil.example/x.exe"})
        with self.assertRaisesRegex(hu.UpdateError, "no installer"):
            hu.download(forged, dest_dir=self.dir, opener=self.opener)


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "updates"
        self.launched = []
        self.opener = FakeOpener({hu.installer_url("0.5.0"): INSTALLER})

    def tearDown(self):
        self.tmp.cleanup()

    def startup(self, **kw):
        kw.setdefault("is_primary", True)
        return hu.apply_pending_at_startup(dest_dir=self.dir, current=kw.pop("current", "0.4.0"), public_key=PUB,
                                           launch=self.launched.append, **kw)

    def test_schedule_requires_user_confirmation(self):
        with self.assertRaises(hu.UpdateError):
            hu.schedule(info_for(), user_confirmed=False, dest_dir=self.dir, opener=self.opener)
        self.assertFalse(self.dir.exists())

    def test_scheduled_update_runs_once_at_startup(self):
        res = hu.schedule(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener)
        self.assertEqual(res.kind, "scheduled")
        self.assertEqual(self.launched, [])                      # nothing runs mid-session
        self.assertEqual(hu.pending(dest_dir=self.dir, current="0.4.0", public_key=PUB).version, "0.5.0")
        self.assertIsNone(self.startup(is_primary=False))       # CLI / lumitron:// launches never install
        self.assertEqual(self.launched, [])
        self.assertEqual(self.startup().kind, "restarting")
        self.assertEqual(len(self.launched), 1)
        self.assertFalse((self.dir / hu.PENDING_FILE).exists())  # consumed before launch: no retry loop
        self.assertIsNone(self.startup())
        self.assertEqual(len(self.launched), 1)

    def test_update_now_cancels_a_scheduled_install(self):
        # "At next start", then "Update now": if that installer fails, the next launch must not run it again
        hu.schedule(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener)
        res = hu.apply(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener,
                       launch=self.launched.append)
        self.assertEqual(res.kind, "restarting")
        self.assertEqual(len(self.launched), 1)
        self.assertFalse((self.dir / hu.PENDING_FILE).exists())
        self.assertIsNone(self.startup())
        self.assertEqual(len(self.launched), 1)

    def test_failed_install_is_reported_not_retried(self):
        hu.schedule(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener)
        self.startup()
        self.assertEqual(hu.last_attempt_failed(dest_dir=self.dir, current="0.4.0"), "0.5.0")
        self.assertIsNone(hu.last_attempt_failed(dest_dir=self.dir, current="0.5.0"))
        self.assertFalse((self.dir / hu.ATTEMPT_FILE).exists())

    def test_tampered_pending_does_not_run(self):
        hu.schedule(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener)
        p = self.dir / hu.PENDING_FILE
        p.write_bytes(p.read_bytes().replace(b"0.5.0", b"0.6.0"))
        self.assertIsNone(self.startup())
        self.assertEqual(self.launched, [])

    def test_pending_not_newer_does_not_run(self):
        hu.schedule(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener)
        self.assertIsNone(self.startup(current="0.5.0"))
        self.assertEqual(self.launched, [])

    def test_pending_with_swapped_installer_does_not_run(self):
        hu.schedule(info_for(), user_confirmed=True, dest_dir=self.dir, opener=self.opener)
        (self.dir / "Lumitron-Setup-0.5.0.exe").write_bytes(b"other")
        self.assertIsNone(self.startup())
        self.assertEqual(self.launched, [])

    def test_prune(self):
        self.dir.mkdir(parents=True)
        for name in ("Lumitron-Setup-0.3.0.exe", "Lumitron-Setup-0.4.0.exe", "Lumitron-Setup-0.6.0.exe", "x.part"):
            (self.dir / name).write_bytes(b"x")
        old = self.dir / "old.part"
        old.write_bytes(b"x")
        os.utime(old, (0, 0))
        hu.prune(dest_dir=self.dir, current="0.4.0")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["Lumitron-Setup-0.6.0.exe", "x.part"])


COMMIT = "0123456789abcdef0123456789abcdef01234567"


def uv_info(version="0.5.0", commit=COMMIT, extras=()):
    m = manifest(version, **({"linux": {"commit": commit}} if commit else {}))
    with mock.patch.object(hu, "uv_tool_env", return_value=None), \
            mock.patch.object(hu, "receipt_extras", return_value=extras):
        return hu._info_from_feed(feed(m), "0.4.0", hu.KIND_UV_TOOL, PUB, "stable")


class FakeRun:
    """subprocess.run stand-in: the uv call, then the installed-version check."""

    def __init__(self, rc=0, version="0.5.0"):
        self.rc, self.version, self.calls = rc, version, []

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if argv[0].endswith("python"):
            return mock.Mock(returncode=0, stdout=self.version + "\n")
        kw["stdout"].write("uv output\n")
        return mock.Mock(returncode=self.rc)


class LinuxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / "lumitron"
        self.log = Path(self.tmp.name) / "host-update.log"

    def tearDown(self):
        self.tmp.cleanup()

    def apply_uv(self, info, run, uv="/usr/bin/uv"):
        with mock.patch.object(hu, "receipt_extras", return_value=()):
            return hu._apply_uv_tool(info, env=self.env, uv=uv, run=run, log=self.log)

    def test_manifest_linux_commit_optional_but_checked(self):
        self.assertEqual(hu.check_host_manifest(manifest()), [])               # older feeds: no linux key
        self.assertEqual(hu.check_host_manifest(manifest(linux={"commit": COMMIT})), [])
        for bad in ({"commit": "abc"}, {"commit": COMMIT.upper()}, {}, "x", {"commit": 1}):
            with self.subTest(bad=bad):
                self.assertEqual(hu.check_host_manifest(manifest(linux=bad)), ["linux.commit"])

    def test_uv_tool_info_pins_the_signed_commit(self):
        info = uv_info(extras=("ui",))
        self.assertEqual(info.commit, COMMIT)
        self.assertEqual(info.command[-1],
                         "lumitron[ui] @ git+https://github.com/tjedwards/lumitron@%s#subdirectory=host" % COMMIT)

    def test_uv_tool_update_installs_verifies_and_restarts(self):
        run = FakeRun()
        res = self.apply_uv(uv_info(), run)
        self.assertEqual(res.kind, "restarting")
        (uv_argv, uv_kw), (py_argv, _) = run.calls
        self.assertEqual(uv_argv, ["/usr/bin/uv", "tool", "install", "--force",
                                   "lumitron @ git+https://github.com/tjedwards/lumitron@%s#subdirectory=host" % COMMIT])
        self.assertEqual(uv_kw["timeout"], hu.UV_INSTALL_TIMEOUT_S)
        self.assertEqual(py_argv[0], str(self.env / "bin" / "python"))
        self.assertIn("uv output", self.log.read_text())

    def test_uv_failure_or_wrong_version_never_restarts(self):
        for run, why in ((FakeRun(rc=2), "exit 2"), (FakeRun(version="0.4.0"), "installed version is 0.4.0")):
            with self.subTest(why=why), self.assertRaisesRegex(hu.UpdateError, why):
                self.apply_uv(uv_info(), run)

    def test_no_signed_commit_or_no_uv_falls_back_to_the_command(self):
        for info, uv, why in ((uv_info(commit=""), "/usr/bin/uv", "no signed commit"), (uv_info(), None, "uv was not found")):
            run = FakeRun()
            with self.subTest(why=why), mock.patch.object(hu, "find_uv", return_value=None):
                res = self.apply_uv(info, run, uv=uv)
                self.assertEqual(res.kind, "manual")
                self.assertIn(why, res.message)
                self.assertTrue(res.command[-1].endswith("@v0.5.0#subdirectory=host"))
                self.assertEqual(run.calls, [])

    def test_tampered_command_never_runs(self):
        info = uv_info()
        bad = hu.UpdateInfo(**{**info.__dict__, "command": ("uv", "tool", "install", "--force", "evil")})
        run = FakeRun()
        with self.assertRaises(hu.UpdateError):
            self.apply_uv(bad, run)
        self.assertEqual(run.calls, [])

    def test_uv_tool_apply_requires_user_confirmation(self):
        with self.assertRaises(hu.UpdateError):
            hu.apply(uv_info(), user_confirmed=False, run=FakeRun())

    def test_checkout_shows_steps_and_runs_nothing(self):
        with mock.patch.object(hu, "checkout_root", return_value=PurePosixPath("/home/u/my repo")):
            info = hu._info_from_feed(feed(manifest()), "0.4.0", hu.KIND_CHECKOUT, PUB, "stable")
        run = FakeRun()
        res = hu.apply(info, user_confirmed=True, run=run)
        self.assertEqual((res.kind, res.command), ("manual", ()))
        self.assertIn("git -C '/home/u/my repo' pull --ff-only", res.message)
        self.assertIn("systemctl --user restart lumitron", info.command_text)
        self.assertEqual(run.calls, [])


class MiscTests(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(hu.normalize_version("0.4.1b2"), "0.4.1-beta.2")
        self.assertEqual(hu.normalize_version("0.4.1-beta.2"), "0.4.1-beta.2")
        self.assertEqual(hu.normalize_version("1.0.0"), "1.0.0")
        for bad in ("1.0", "1.0.0rc1", "01.0.0", "1.0.0-beta.0", "", None, "1.0.0.dev1"):
            self.assertIsNone(hu.normalize_version(bad), bad)
        self.assertLess(hu.version_key("1.0.0-beta.9"), hu.version_key("1.0.0"))
        self.assertLess(hu.version_key("1.0.0"), hu.version_key("1.0.1-beta.1"))

    def test_install_command_validates(self):
        for bad in ("1.0.0; rm -rf ~", "1.0.0\n"):
            with self.assertRaises(ValueError):
                hu.install_command(bad)

    def test_trailing_newlines_rejected(self):
        self.assertIsNone(hu.normalize_version("1.0.0\n"))
        with self.assertRaises(hu.UpdateDisabled):
            hu._pubkey(PUB + "\n")
        raw = feed(manifest()).rstrip(b"\n")
        with self.assertRaises(hu.UpdateError):
            hu.split_feed(raw[:-2] + b'\n"}')
        m = manifest()
        m["version"] = "0.5.0\n"
        self.assertIn("version", hu.check_host_manifest(m))

    def test_empty_current_is_not_the_installed_version(self):
        with self.assertRaises(hu.UpdateDisabled):
            hu.check("stable", feed_url="http://127.0.0.1:9", current="", public_key=PUB)

    def test_redirect_to_http_refused(self):
        h = hu._HTTPSOnlyRedirect()
        req = urllib.request.Request("https://github.com/x")
        with self.assertRaises(urllib.error.HTTPError):
            h.redirect_request(req, None, 302, "Found", {}, "http://objects.example/x")
        self.assertIsNotNone(h.redirect_request(req, None, 302, "Found", {}, "https://objects.example/x"))
        self.assertEqual(h.max_redirections, hu.MAX_REDIRECTS)

    def test_vendored_verifier_matches_firmware(self):
        self.assertEqual((REPO / "host/src/lumitron_host/_ed25519.py").read_bytes(),
                         (REPO / "firmware/ota_ed25519.py").read_bytes())

    def test_release_key_pinned_identically(self):
        tree = ast.parse((REPO / "firmware/tools/bundle.py").read_text(encoding="utf-8"))
        values = [n.value.value for n in tree.body if isinstance(n, ast.Assign)
                  and getattr(n.targets[0], "id", None) == "RELEASE_PUBLIC_KEY"]
        self.assertEqual(values, [hu.RELEASE_PUBLIC_KEY])
        self.assertTrue(hu.RELEASE_PUBLIC_KEY == "" or len(hu.RELEASE_PUBLIC_KEY) == 64)

    def test_install_kind_detection(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d).resolve()                                  # Windows temp can be an 8.3 short name
            env = d / "tools" / "lumitron"
            (env / "bin").mkdir(parents=True)
            self.assertIsNone(hu.uv_tool_env(env))                 # no receipt
            (env / "uv-receipt.toml").write_text('[tool]\nrequirements = [{ name = "lumitron" }]\n')
            self.assertEqual(hu.uv_tool_env(env), env)
            other = d / "tools" / "mpremote"
            other.mkdir()
            (other / "uv-receipt.toml").write_text("")
            self.assertIsNone(hu.uv_tool_env(other))               # another tool's environment
            repo = d / "clone"
            (repo / ".git").mkdir(parents=True)
            (repo / "host" / "src" / "lumitron_host").mkdir(parents=True)
            (repo / "host" / "pyproject.toml").write_text("")
            self.assertEqual(hu.checkout_root(repo / "host" / "src" / "lumitron_host" / "host_update.py"), repo)
            self.assertIsNone(hu.checkout_root(env / "lib" / "host_update.py"))
            with mock.patch.object(hu.sys, "prefix", str(env)):
                self.assertEqual(hu.install_kind(), hu.KIND_UV_TOOL)
            with mock.patch.object(hu, "uv_tool_env", return_value=None), \
                    mock.patch.object(hu, "checkout_root", return_value=None):
                self.assertEqual(hu.install_kind(), hu.KIND_COMMAND)

    def test_receipt_extras(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / "lumitron"
            env.mkdir()
            r = env / "uv-receipt.toml"
            r.write_text('[tool]\nrequirements = [{ name = "lumitron", git = "https://x", extras = ["ui"] }]\n')
            self.assertEqual(hu.receipt_extras(env), ("ui",))
            r.write_text('[tool]\nrequirements = [{ name = "lumitron", extras = ["ui; rm -rf ~"] }]\n')
            self.assertEqual(hu.receipt_extras(env), ())
            r.write_text("not toml [")
            self.assertEqual(hu.receipt_extras(env), ())
            self.assertEqual(hu.receipt_extras(None), ())

    def test_install_command_pins_commit_and_extras(self):
        c = "0123456789abcdef0123456789abcdef01234567"
        self.assertEqual(hu.install_command("0.5.1", c, ("ui",))[-1],
                         "lumitron[ui] @ git+https://github.com/tjedwards/lumitron@%s#subdirectory=host" % c)
        for commit, extras in (("abc", ()), (c.upper(), ()), (c, ("ui x",))):
            with self.subTest(commit=commit, extras=extras), self.assertRaises(ValueError):
                hu.install_command("0.5.1", commit, extras)


if __name__ == "__main__":
    unittest.main()
