#!/usr/bin/env python3
"""Tests for tools/release.py and tools/make_release_key.py (stdlib only; no mpy-cross, no network).

    python3 tools/test_release.py
"""

import functools
import http.server
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest import mock

TOOLS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS)

import release as rl  # noqa: E402
from release import hu, om  # noqa: E402

SEED = bytes(range(32))
PUB = om.public_key(SEED)


class Env:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.fw = rl._fake_fw()
        self.installer = os.path.join(self.root, "setup.exe")
        with open(self.installer, "wb") as fh:
            fh.write(b"MZ test installer")
        self.rel = os.path.join(self.root, "releases")

    def sign(self, version, seed=SEED):
        return rl.sign_release(version, self.fw, self.installer, seed, om.public_key(seed).hex(),
                               os.path.join(self.rel, "v" + version), allow_unpinned=True, created="2026-12-10T00:00:00Z")

    def sign_commit(self, version, commit):
        return rl.sign_release(version, self.fw, self.installer, SEED, om.public_key(SEED).hex(),
                               os.path.join(self.rel, "v" + version), allow_unpinned=True, commit=commit)

    def assemble(self, name="site"):
        out = os.path.join(self.root, name)
        return out, rl.assemble(self.rel, out, PUB)

    def bundle_path(self, version):
        return os.path.join(self.rel, "v" + version, "lumitron-feed-%s.tar.gz" % version)

    def rewrite_bundle(self, version, change):
        p = self.bundle_path(version)
        members = rl.read_feed_bundle(p, version)
        change(members)
        with open(p, "wb") as fh:
            fh.write(rl._deterministic_tar(members))

    def close(self):
        self.tmp.cleanup()


class TagTests(unittest.TestCase):
    def test_parse_tag(self):
        self.assertEqual(rl.parse_tag("v0.5.0"), ("0.5.0", "stable", False))
        self.assertEqual(rl.parse_tag("v0.5.0-beta.3"), ("0.5.0-beta.3", "beta", True))
        for bad in ("0.5.0", "v0.5", "v0.5.0-rc.1", "v0.5.0-beta.0", "v1.0.0b1", "vx"):
            with self.subTest(bad=bad), self.assertRaises(rl.ReleaseError):
                rl.parse_tag(bad)

    def test_channels(self):
        self.assertEqual(rl.channels_for("1.0.0"), ["stable", "beta"])
        self.assertEqual(rl.channels_for("1.0.0-beta.1"), ["beta"])

    def test_check_tag_matches_pyproject(self):
        out = io.StringIO()
        with mock.patch.object(rl, "pyproject_version", return_value="0.5.0b2"), \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": ""}), mock.patch("sys.stdout", out):
            rl.cmd_check_tag(mock.Mock(tag="v0.5.0-beta.2", skip_pyproject=False))
        self.assertIn("channel=beta", out.getvalue())
        with mock.patch.object(rl, "pyproject_version", return_value="0.5.0"), \
                self.assertRaisesRegex(rl.ReleaseError, "does not match"):
            rl.cmd_check_tag(mock.Mock(tag="v0.5.0-beta.2", skip_pyproject=False))

    def test_select_tags(self):
        rels = [{"tagName": t, "isDraft": False} for t in
                ("v0.3.0", "v0.4.0", "v0.5.0-beta.1", "v0.5.0-beta.2", "v0.5.0-beta.3", "v0.4.0-beta.1", "junk")]
        rels.append({"tagName": "v9.9.9", "isDraft": True})
        self.assertEqual(rl.select_tags(rels), ["v0.5.0-beta.3", "v0.5.0-beta.2", "v0.4.0", "v0.3.0"])
        self.assertEqual(rl.select_tags([]), [])
        rels = [{"tagName": t} for t in ("v0.3.0", "v0.4.0", "v0.5.0-beta.2", "v0.5.0")]
        self.assertEqual(rl.select_tags(rels), ["v0.5.0", "v0.5.0-beta.2", "v0.4.0"])

    def test_numversion_output(self):
        with tempfile.NamedTemporaryFile("r", suffix=".txt") as gh, mock.patch.dict(os.environ, {"GITHUB_OUTPUT": gh.name}), \
                mock.patch("sys.stdout", io.StringIO()):
            rl.cmd_check_tag(mock.Mock(tag="v0.5.0", skip_pyproject=True))
            rl.cmd_check_tag(mock.Mock(tag="v0.5.0-beta.2", skip_pyproject=True))
            lines = gh.read().splitlines()
        self.assertIn("numversion=0.5.0.10000", lines)
        self.assertIn("numversion=0.5.0.2", lines)


class MpyTests(unittest.TestCase):
    def test_header(self):
        rl.check_mpy_header("a.mpy", b"M\x06\x00\x1f")                     # bytecode only
        rl.check_mpy_header("a.mpy", b"M\x06\x2b\x1f")                     # native, xtensawin, sub 3
        for bad in (b"M\x05\x00\x1f", b"C\x06\x00\x1f", b"M\x06\x1b\x1f", b"M\x06\x2a\x1f", b"M\x06"):
            with self.subTest(bad=bad), self.assertRaises(rl.ReleaseError):
                rl.check_mpy_header("a.mpy", bad)

    def test_read_fw_exact_bundle(self):
        e = Env()
        try:
            d = os.path.join(e.root, "fw")
            for n, b in e.fw.items():
                rl._write(os.path.join(d, n), b)
            self.assertEqual(rl.read_fw(d), e.fw)
            rl._write(os.path.join(d, "extra.mpy"), b"M\x06\x00\x1f")
            with self.assertRaisesRegex(rl.ReleaseError, "extra"):
                rl.read_fw(d)
        finally:
            e.close()


class SignTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()

    def test_stable_publishes_both_channels(self):
        members = self.e.sign("0.5.0")
        self.assertEqual(sorted(n for n in members if not n.startswith("fw/")),
                         ["firmware-beta.json", "firmware-stable.json", "host-beta.json", "host-stable.json"])
        m = om.parse_feed(members["firmware-beta.json"], PUB)
        self.assertEqual((m["channel"], m["version"], m["product"]), ("beta", "0.5.0", "lumitron-panel"))
        h = hu.verify_feed(members["host-stable.json"], PUB.hex(), "stable")
        self.assertEqual(h["windows"]["url"],
                         "https://github.com/tjedwards/lumitron/releases/download/v0.5.0/Lumitron-Setup-0.5.0.exe")
        with open(os.path.join(self.e.rel, "v0.5.0", "SHA256SUMS")) as fh:
            self.assertEqual(len(fh.read().splitlines()), 2)

    def test_beta_publishes_beta_only(self):
        members = self.e.sign("0.5.0-beta.1")
        self.assertNotIn("firmware-stable.json", members)
        self.assertIn("host-beta.json", members)

    def test_wrong_key_refused(self):
        with self.assertRaisesRegex(rl.ReleaseError, "does not match"):
            rl.sign_release("0.5.0", self.e.fw, self.e.installer, SEED, "00" * 32, self.e.rel, allow_unpinned=True)

    def test_unpinned_micropython_refused_for_real_release(self):
        with mock.patch.dict(rl.bundle.MICROPYTHON, {"sha256": "unpinned"}), \
                self.assertRaisesRegex(rl.ReleaseError, "unpinned"):
            rl.sign_release("0.5.0", self.e.fw, self.e.installer, SEED, PUB.hex(), self.e.rel)

    def test_deterministic_bundle(self):
        self.e.sign("0.5.0")
        with open(self.e.bundle_path("0.5.0"), "rb") as fh:
            a = fh.read()
        self.e.sign("0.5.0")
        with open(self.e.bundle_path("0.5.0"), "rb") as fh:
            self.assertEqual(fh.read(), a)

    def test_seed_from_env_pops_and_hides(self):
        with mock.patch.dict(os.environ, {rl.SEED_ENV: SEED.hex() + "\n"}):
            self.assertEqual(rl.seed_from_env(), SEED)
            self.assertNotIn(rl.SEED_ENV, os.environ)
        secret = "Z" + SEED.hex()[1:]
        with mock.patch.dict(os.environ, {rl.SEED_ENV: secret}):
            with self.assertRaises(rl.ReleaseError) as cm:
                rl.seed_from_env()
            self.assertNotIn(secret, str(cm.exception))
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaisesRegex(rl.ReleaseError, "not set"):
            rl.seed_from_env()

    def test_pinned_key_required(self):
        with mock.patch.object(rl.bundle, "RELEASE_PUBLIC_KEY", ""), \
                mock.patch.object(hu, "RELEASE_PUBLIC_KEY", ""), self.assertRaises(rl.ReleaseError):
            rl.pinned_public_key()
        with mock.patch.object(rl.bundle, "RELEASE_PUBLIC_KEY", "ab" * 32), \
                mock.patch.object(hu, "RELEASE_PUBLIC_KEY", "cd" * 32), self.assertRaises(rl.ReleaseError):
            rl.pinned_public_key()
        with mock.patch.object(rl.bundle, "RELEASE_PUBLIC_KEY", "ab" * 32), \
                mock.patch.object(hu, "RELEASE_PUBLIC_KEY", "ab" * 32):
            self.assertEqual(rl.pinned_public_key(), "ab" * 32)

    def test_cmd_sign_end_to_end(self):
        fw = os.path.join(self.e.root, "fw")
        for n, b in self.e.fw.items():
            rl._write(os.path.join(fw, n), b)
        out = os.path.join(self.e.root, "out")
        commit = "0123456789abcdef0123456789abcdef01234567"
        args = ["sign", "--version", "0.5.0-beta.1", "--commit", commit, "--fw", fw, "--installer", self.e.installer,
                "--out", out]
        with mock.patch.dict(os.environ, {rl.SEED_ENV: SEED.hex()}), \
                mock.patch.object(rl.bundle, "RELEASE_PUBLIC_KEY", PUB.hex()), \
                mock.patch.object(hu, "RELEASE_PUBLIC_KEY", PUB.hex()), \
                mock.patch.dict(rl.bundle.MICROPYTHON, {"sha256": "ab" * 32}), \
                mock.patch("sys.stdout", io.StringIO()) as so:
            self.assertEqual(rl.main(args), 0)
            self.assertNotIn(rl.SEED_ENV, os.environ)
        self.assertNotIn(SEED.hex(), so.getvalue())
        for name in os.listdir(out):
            with open(os.path.join(out, name), "rb") as fh:
                self.assertNotIn(SEED.hex().encode(), fh.read())
        members = rl.read_feed_bundle(os.path.join(out, "lumitron-feed-0.5.0-beta.1.tar.gz"), "0.5.0-beta.1")
        hm = hu.verify_feed(members["host-beta.json"], PUB.hex(), "beta")
        self.assertEqual(hm["linux"], {"commit": commit})   # what a Linux uv tool install pins

    def test_commit_must_be_full_hex(self):
        for bad in ("abc123", "0123456789ABCDEF0123456789ABCDEF01234567", "v0.5.0", "0" * 39 + "\n"):
            with self.subTest(bad=bad), self.assertRaises(rl.ReleaseError):
                self.e.sign_commit("0.5.0", bad)


class AssembleTests(unittest.TestCase):
    def setUp(self):
        self.e = Env()

    def tearDown(self):
        self.e.close()

    def test_channels_and_retention(self):
        for v in ("0.3.0", "0.4.0", "0.5.0-beta.1", "0.5.0-beta.2"):
            self.e.sign(v)
        site, published = self.e.assemble()
        self.assertEqual(published, {"stable": ["0.4.0", "0.3.0"], "beta": ["0.5.0-beta.2", "0.5.0-beta.1"]})
        self.assertTrue(os.path.isdir(os.path.join(site, "stable", "fw", "0.3.0")))
        self.assertFalse(os.path.exists(os.path.join(site, "beta", "fw", "0.4.0")))
        for ch, v in (("stable", "0.4.0"), ("beta", "0.5.0-beta.2")):
            with open(os.path.join(site, ch, "firmware.json"), "rb") as fh:
                self.assertEqual(om.parse_feed(fh.read(), PUB)["version"], v)
        self.assertEqual(sorted(os.listdir(os.path.join(site, "p"))), sorted(rl.WEB_P_FILES))
        want_thumbs = sorted(n for n in os.listdir(rl.ASSETS_DIR) if n.endswith(".png"))
        self.assertEqual(sorted(os.listdir(os.path.join(site, "thumbs"))), want_thumbs)
        self.assertIn("fire.png", want_thumbs)
        self.assertTrue(os.path.exists(os.path.join(site, ".nojekyll")))

    def test_stable_release_moves_canaries(self):
        for v in ("0.5.0-beta.2", "0.5.0"):
            self.e.sign(v)
        _, published = self.e.assemble()
        self.assertEqual(published, {"stable": ["0.5.0"], "beta": ["0.5.0", "0.5.0-beta.2"]})

    def test_feed_signed_by_other_key_refused(self):
        self.e.sign("0.5.0", seed=bytes(range(1, 33)))
        with self.assertRaisesRegex(rl.ReleaseError, "does not verify"):
            self.e.assemble()

    def test_file_not_matching_manifest_refused(self):
        self.e.sign("0.5.0")

        def corrupt(m):
            m["fw/0.5.0/devices.mpy"] += b"x"
        self.e.rewrite_bundle("0.5.0", corrupt)
        with self.assertRaisesRegex(rl.ReleaseError, "devices.mpy"):
            self.e.assemble()

    def test_feed_moved_to_other_channel_refused(self):
        self.e.sign("0.5.0")

        def swap(m):
            m["firmware-stable.json"] = m["firmware-beta.json"]
        self.e.rewrite_bundle("0.5.0", swap)
        with self.assertRaisesRegex(rl.ReleaseError, "feed is for beta"):
            self.e.assemble()

    def test_unexpected_tar_members_refused(self):
        self.e.sign("0.5.0")
        for name in ("../evil.json", "fw/0.4.0/devices.mpy", "fw/0.5.0/x.py", "p/index.html"):
            def add(m, name=name):
                m[name] = b"x"
            self.e.rewrite_bundle("0.5.0", add)
            with self.subTest(name=name), self.assertRaisesRegex(rl.ReleaseError, "unexpected member"):
                self.e.assemble("site-" + str(abs(hash(name))))
            self.e.sign("0.5.0")

    def test_symlink_member_refused(self):
        self.e.sign("0.5.0")
        p = self.e.bundle_path("0.5.0")
        with tarfile.open(p, "w:gz") as tar:
            info = tarfile.TarInfo("firmware-stable.json")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
        with self.assertRaisesRegex(rl.ReleaseError, "unexpected member"):
            self.e.assemble()

    def test_hardlink_duplicate_oversized_and_newline_members_refused(self):
        self.e.sign("0.5.0")
        p = self.e.bundle_path("0.5.0")
        members = rl.read_feed_bundle(p, "0.5.0")

        def write(extra):
            with tarfile.open(p, "w:gz") as tar:
                for name, data in members.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                extra(tar)

        def hardlink(tar):
            info = tarfile.TarInfo("host-beta.json")
            info.type = tarfile.LNKTYPE
            info.linkname = "firmware-beta.json"
            tar.addfile(info)

        def duplicate(tar):
            info = tarfile.TarInfo("host-beta.json")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))

        def oversized(tar):
            info = tarfile.TarInfo("fw/0.5.0/zzz.mpy")
            info.size = rl.MAX_MEMBER_BYTES + 1
            tar.addfile(info, io.BytesIO(b"\0" * info.size))

        def newline(tar):
            info = tarfile.TarInfo("host-beta.json\n")
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
        for extra in (hardlink, duplicate, oversized, newline):
            write(extra)
            with self.subTest(extra=extra.__name__), self.assertRaisesRegex(rl.ReleaseError, "unexpected member"):
                rl.read_feed_bundle(p, "0.5.0")

    def test_no_releases_gives_preview_only_site(self):
        os.makedirs(self.e.rel)
        site, published = self.e.assemble()
        self.assertEqual(published, {})
        self.assertEqual(sorted(os.listdir(site)), [".nojekyll", "index.html", "lumitron.svg", "p", "style.css", "thumbs"])
        with open(os.path.join(site, "index.html"), encoding="utf-8") as fh:
            self.assertIn("releases/latest", fh.read())   # the guide, not a placeholder

    def test_existing_out_dir_refused(self):
        self.e.sign("0.5.0")
        os.makedirs(os.path.join(self.e.root, "site"))
        with self.assertRaisesRegex(rl.ReleaseError, "exists"):
            self.e.assemble()

    def test_missing_channel_refused(self):
        self.e.sign("0.5.0")

        def drop(m):
            del m["firmware-beta.json"], m["host-beta.json"]
        self.e.rewrite_bundle("0.5.0", drop)
        with self.assertRaisesRegex(rl.ReleaseError, "publishes"):
            self.e.assemble()


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


class DryRunTests(unittest.TestCase):
    def test_dry_run_site_serves_the_pc_updater(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "dr")
            site, pub = rl.dry_run("0.5.0", out, fake_mpy=True, quiet=True)
            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=site))
            t = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
            t.start()
            try:
                url = "http://127.0.0.1:%d" % httpd.server_address[1]
                info = hu.check("stable", feed_url=url, current="0.4.0", public_key=pub, kind="installer")
                self.assertEqual(info.version, "0.5.0")
                with open(os.path.join(out, "build", "Lumitron-Setup-0.5.0.exe"), "rb") as fh:
                    exe = fh.read()
                self.assertEqual(info.size, len(exe))
                self.assertIsNone(hu.check("beta", feed_url=url, current="0.5.0", public_key=pub))
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_previous_version(self):
        self.assertEqual(rl.previous_version("0.5.0-beta.2"), "0.5.0-beta.1")
        self.assertEqual(rl.previous_version("0.5.1"), "0.5.0")
        self.assertEqual(rl.previous_version("0.5.0"), "0.4.0")
        self.assertIsNone(rl.previous_version("0.0.0"))


class KeyToolTests(unittest.TestCase):
    def test_refuses_pipe(self):
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "make_release_key.py")], capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")

    def test_public_only(self):
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "make_release_key.py"), "--public-only"],
                           input=SEED.hex() + "\n", capture_output=True, text=True, check=True)
        self.assertIn(PUB.hex(), r.stdout)
        self.assertIn(json.dumps({"ed25519": PUB.hex(), "name": "release"}), r.stdout)
        self.assertNotIn(SEED.hex(), r.stdout)

    def test_forced_key_is_consistent(self):
        r = subprocess.run([sys.executable, os.path.join(TOOLS, "make_release_key.py"), "--force"],
                           capture_output=True, text=True, check=True)
        lines = r.stdout.splitlines()
        seed = lines[lines.index("PRIVATE SEED (shown once, never saved by this tool):") + 2].strip()
        self.assertEqual(len(seed), 64)
        self.assertIn("Public key: " + om.public_key(bytes.fromhex(seed)).hex(), r.stdout)


if __name__ == "__main__":
    unittest.main()
