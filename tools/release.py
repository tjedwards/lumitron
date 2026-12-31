#!/usr/bin/env python3
"""
tools/release.py -- Build, sign and publish-assemble a Lumitron release (RELEASING.md).

.github/workflows/release.yml runs these steps; `dry-run` runs the same code locally with a throwaway key, so the
pipeline can be checked without GitHub.

  release.py check-tag vX.Y.Z[-beta.N]          tag format + host/pyproject.toml version; writes GITHUB_OUTPUT
  release.py build-fw --out DIR                 compile bundle.OTA_MODULES with the pinned mpy-cross
  release.py sign --version V --commit SHA --fw DIR --installer EXE --out DIR
                                                signed feeds -> DIR/lumitron-feed-V.tar.gz + SHA256SUMS.
                                                Seed: env OTA_SIGNING_KEY (64 hex), never argv/disk/logs.
  release.py select < releases.json             tags whose feed bundles the Pages site needs
  release.py assemble --releases DIR --out SITE the GitHub Pages tree from the release feed bundles
  release.py dry-run --version V [--out DIR]    all of the above with a throwaway in-memory key

Pages tree (protocol/OTA.md section 4, docs/roadmap.md section 4):
  <channel>/firmware.json   signed panel manifest       <channel>/fw/<version>/*.mpy  current + previous release
  <channel>/host.json       signed PC-app manifest      p/                            share-code preview
  index.html, style.css, lumitron.svg                   getting-started guide (web/index.html)
A stable tag vX.Y.Z publishes stable/ and beta/ (canaries move from X.Y.Z-beta.N to X.Y.Z); a beta tag only beta/.
"""

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _p in (os.path.join(ROOT, "firmware", "tools"), os.path.join(ROOT, "host", "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bundle  # noqa: E402  (pinned values: OTA_MODULES, OTA_ENTRY, MICROPYTHON, PROTO, RELEASE_PUBLIC_KEY)
import ota_manifest as om  # noqa: E402
from lumitron_host import host_update as hu  # noqa: E402  (host.json checks, shared with the PC app)

SEED_ENV = "OTA_SIGNING_KEY"
MPY_CROSS_VERSION = "v" + bundle.MICROPYTHON["version"]
WEB_P_FILES = ("index.html", "app.js", "sharecode.js", "style.css")   # web/p/ minus its tests
WEB_ROOT_FILES = ("index.html", "style.css")   # web/: the getting-started guide at the site root
ASSETS_DIR = os.path.join(ROOT, "host", "src", "lumitron_host", "lumitron_assets")
BRAND_SVG = os.path.join(ASSETS_DIR, "brand", "lumitron.svg")
MAX_MEMBER_BYTES = 1 << 20
MAX_MEMBERS = om.MAX_FILES + 4    # .mpy files + 2 firmware + 2 host feeds
KEEP_PER_CHANNEL = 2          # current + previous release's fw/ dir (OTA.md 4.5 retention)


class ReleaseError(Exception):
    pass


# --- versions / tags ------------------------------------------------------------------------------------------
def parse_tag(tag):
    """(version, channel, prerelease) of a release tag, or raise."""
    if not isinstance(tag, str) or not tag.startswith("v") or hu.version_key(tag[1:]) is None \
            or not om.VERSION_RE.fullmatch(tag[1:]):
        raise ReleaseError("tag must be vX.Y.Z or vX.Y.Z-beta.N, got %r" % (tag,))
    version = tag[1:]
    beta = "-beta." in version
    return version, ("beta" if beta else "stable"), beta


def channels_for(version):
    """Channels a release publishes: a stable release goes to stable/ and beta/."""
    return ["beta"] if "-beta." in version else ["stable", "beta"]


def pyproject_version(root=ROOT):
    with open(os.path.join(root, "host", "pyproject.toml"), "rb") as fh:
        return tomllib.load(fh)["project"]["version"]


def cmd_check_tag(args):
    version, channel, pre = parse_tag(args.tag)
    if not args.skip_pyproject:
        pv = pyproject_version()
        if hu.normalize_version(pv) != version:
            raise ReleaseError("host/pyproject.toml version %r does not match tag %s (bump it, then tag)"
                               % (pv, args.tag))
    k = om.version_key(version)
    # Windows VERSIONINFO needs 4 numbers: X.Y.Z.<beta N>, and X.Y.Z.10000 for the release (sorts after its betas).
    out = {"version": version, "channel": channel, "prerelease": "true" if pre else "false",
           "numversion": "%d.%d.%d.%d" % k}
    for k, v in out.items():
        print("%s=%s" % (k, v))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            for k, v in out.items():
                fh.write("%s=%s\n" % (k, v))


# --- firmware bundle ------------------------------------------------------------------------------------------
def mpy_cross():
    exe = shutil.which("mpy-cross")
    if exe:
        return [exe]
    try:
        import mpy_cross  # noqa: F401
    except ImportError:
        raise ReleaseError("mpy-cross not found (pip install -r tools/requirements-release.txt)") from None
    return [sys.executable, "-m", "mpy_cross"]


def check_mpy_header(name, data, mpy=bundle.MICROPYTHON["mpy"]):
    """The .mpy must be for the pinned ABI (sys.implementation._mpy: version | sub-version/arch << 8)."""
    if len(data) < 4 or data[0:1] != b"M" or data[1] != mpy & 0xFF:
        raise ReleaseError("%s: not an .mpy v%d file" % (name, mpy & 0xFF))
    feat = data[2]
    if feat and (feat & 3 != (mpy >> 8) & 3 or feat >> 2 != (mpy >> 10)):
        raise ReleaseError("%s: .mpy sub-version/arch 0x%02x does not match _mpy %d" % (name, feat, mpy))


def build_fw(out_dir):
    """Compile bundle.OTA_MODULES to out_dir/<name>.mpy. Returns {slot path: bytes}."""
    cross = mpy_cross()
    ver = subprocess.run(cross + ["--version"], check=True, capture_output=True, text=True).stdout
    if MPY_CROSS_VERSION not in ver.split():
        raise ReleaseError("mpy-cross is %r, need MicroPython %s" % (ver.strip(), MPY_CROSS_VERSION))
    os.makedirs(out_dir, exist_ok=True)
    files = {}
    for f in bundle.OTA_MODULES:
        name = f[:-3] + ".mpy"
        dst = os.path.join(out_dir, name)
        subprocess.run(cross + ["-march=xtensawin", "-s", f, "-o", dst, os.path.join(ROOT, "firmware", f)], check=True)
        with open(dst, "rb") as fh:
            files[name] = fh.read()
        check_mpy_header(name, files[name])
    return files


def cmd_build_fw(args):
    files = build_fw(args.out)
    print("built %d modules (%d B) into %s" % (len(files), sum(len(b) for b in files.values()), args.out))


def read_fw(fw_dir):
    """{slot path: bytes} from a build-fw output dir; must be exactly the OTA bundle."""
    want = sorted(f[:-3] + ".mpy" for f in bundle.OTA_MODULES)
    have = sorted(n for n in os.listdir(fw_dir))
    if have != want:
        raise ReleaseError("firmware dir does not hold exactly the OTA bundle: extra %s, missing %s"
                           % (sorted(set(have) - set(want)), sorted(set(want) - set(have))))
    files = {}
    for n in want:
        p = os.path.join(fw_dir, n)
        if os.path.islink(p) or not os.path.isfile(p):
            raise ReleaseError("not a regular file: %s" % n)
        with open(p, "rb") as fh:
            files[n] = fh.read()
        check_mpy_header(n, files[n])
    return files


# --- signing --------------------------------------------------------------------------------------------------
def seed_from_env():
    """The release seed from the environment; removed from os.environ at once. Errors never include it."""
    raw = os.environ.pop(SEED_ENV, None)
    if not raw:
        raise ReleaseError("%s is not set" % SEED_ENV)
    raw = raw.strip()
    if not re.fullmatch(r"[0-9a-f]{64}", raw):
        raise ReleaseError("%s must be 64 lowercase hex characters (value not shown)" % SEED_ENV)
    return bytes.fromhex(raw)


def pinned_public_key():
    fw, host = bundle.RELEASE_PUBLIC_KEY, hu.RELEASE_PUBLIC_KEY
    if not fw or fw != host or not re.fullmatch(r"[0-9a-f]{64}", fw):
        raise ReleaseError("RELEASE_PUBLIC_KEY must be set, and equal, in firmware/tools/bundle.py and "
                           "host/src/lumitron_host/host_update.py (tools/make_release_key.py)")
    return fw


def _deterministic_tar(members):
    """gzip'd tar of {name: bytes}, sorted, fixed metadata."""
    buf = io.BytesIO()
    # GzipFile with mtime=0: tarfile's "w:gz" stamps the gzip header with the current time, so two builds a
    # second apart differed (and test_deterministic_bundle failed now and then)
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in sorted(members):
            info = tarfile.TarInfo(name)
            info.size = len(members[name])
            info.mtime = 0
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(members[name]))
    return buf.getvalue()


def sign_release(version, fw_files, installer, seed, expected_pub, out_dir, created=None, notes="",
                 allow_unpinned=False, commit=None):
    """Signed feeds for one release. Writes out_dir/lumitron-feed-<V>.tar.gz and SHA256SUMS; returns members.
    `commit` (40 hex, the tagged commit) goes into host.json as linux.commit: what a Linux uv tool install pins."""
    if om.version_key(version) is None:
        raise ReleaseError("bad version %r" % version)
    if commit is not None and not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ReleaseError("commit must be 40 lowercase hex, got %r" % (commit,))
    pub = om.public_key(seed)
    if pub.hex() != expected_pub:
        raise ReleaseError("the signing key does not match the pinned RELEASE_PUBLIC_KEY")
    mp = dict(bundle.MICROPYTHON)
    if mp["sha256"] == "unpinned" and not allow_unpinned:
        raise ReleaseError("MICROPYTHON['sha256'] in firmware/tools/bundle.py is 'unpinned': pin the .bin first")
    created = created or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    members = {"fw/%s/%s" % (version, p): data for p, data in fw_files.items()}
    with open(installer, "rb") as fh:
        exe = fh.read()
    exe_sha = hashlib.sha256(exe).hexdigest()
    for ch in channels_for(version):
        m = om.build_manifest(fw_files, version=version, channel=ch, proto=bundle.PROTO, mpy=mp["mpy"],
                              micropython={"version": mp["version"], "build": mp["build"], "sha256": mp["sha256"]},
                              entry=bundle.OTA_ENTRY, created=created, notes=notes[:om.MAX_NOTES])
        fw_feed = om.signed_feed(m, seed)
        if len(fw_feed) > om.MAX_FEED_BYTES:
            raise ReleaseError("firmware.json too large")
        om.parse_feed(fw_feed, pub)
        h = {"schema": hu.SCHEMA, "product": hu.PRODUCT, "version": version, "channel": ch, "proto": bundle.PROTO,
             "created": created, "notes": hu.clean_notes(notes),
             "windows": {"url": hu.installer_url(version), "sha256": exe_sha, "size": len(exe)}}
        if commit is not None:
            h["linux"] = {"commit": commit}
        errs = hu.check_host_manifest(h, ch)
        if errs:
            raise ReleaseError("host manifest: " + ", ".join(errs))
        host_feed = om.signed_feed(h, seed)
        if len(host_feed) > hu.MAX_FEED_BYTES:
            raise ReleaseError("host.json too large")
        hu.verify_feed(host_feed, pub.hex(), ch)
        members["firmware-%s.json" % ch] = fw_feed
        members["host-%s.json" % ch] = host_feed
    os.makedirs(out_dir, exist_ok=True)
    tar_name = "lumitron-feed-%s.tar.gz" % version
    tar_bytes = _deterministic_tar(members)
    with open(os.path.join(out_dir, tar_name), "wb") as fh:
        fh.write(tar_bytes)
    sums = [(hashlib.sha256(tar_bytes).hexdigest(), tar_name),
            (exe_sha, "Lumitron-Setup-%s.exe" % version)]
    with open(os.path.join(out_dir, "SHA256SUMS"), "w", encoding="ascii") as fh:
        fh.writelines("%s  %s\n" % s for s in sorted(sums, key=lambda s: s[1]))
    return members


def cmd_sign(args):
    try:
        seed = seed_from_env()
    except ReleaseError:
        raise
    except Exception:  # noqa: BLE001 - never let a traceback near the seed reach the log
        raise ReleaseError("could not read %s" % SEED_ENV) from None
    expected = pinned_public_key()
    notes = ""
    if args.notes_file:
        with open(args.notes_file, encoding="utf-8") as fh:
            notes = fh.read().strip()
    members = sign_release(args.version, read_fw(args.fw), args.installer, seed, expected, args.out,
                           notes=notes, commit=args.commit)
    del seed
    print("signed %s: %s" % (args.version, ", ".join(sorted(n for n in members if n.endswith(".json")))))


# --- Pages site -----------------------------------------------------------------------------------------------
def select_tags(releases):
    """Release tags the site needs: the newest KEEP_PER_CHANNEL stable ones plus the newest overall (beta/
    gets stable releases too). releases: `gh release list --json tagName,isDraft` items."""
    tags = []
    for r in releases:
        tag = r.get("tagName", "")
        if r.get("isDraft") or not tag.startswith("v") or om.version_key(tag[1:]) is None:
            continue
        tags.append(tag)
    tags.sort(key=lambda t: om.version_key(t[1:]), reverse=True)
    stable = [t for t in tags if "-beta." not in t][:KEEP_PER_CHANNEL]
    return sorted(set(stable) | set(tags[:KEEP_PER_CHANNEL]), key=lambda t: om.version_key(t[1:]), reverse=True)


def cmd_select(args):
    data = json.load(sys.stdin if args.json == "-" else open(args.json, encoding="utf-8"))
    for t in select_tags(data):
        print(t)


def _member_re(version):
    v = re.escape(version)
    return re.compile(r"^(fw/%s/[a-z0-9_]{1,40}\.mpy|(firmware|host)-(stable|beta)\.json)$" % v)


def read_feed_bundle(path, version):
    """{name: bytes} of a lumitron-feed-<V>.tar.gz, with strict member checks (no links, no paths outside)."""
    ok = _member_re(version)
    out = {}
    with tarfile.open(path, "r:gz") as tar:
        for info in tar:
            if (not info.isfile() or not ok.fullmatch(info.name) or info.size > MAX_MEMBER_BYTES
                    or info.name in out or len(out) >= MAX_MEMBERS):
                raise ReleaseError("%s: unexpected member %r" % (os.path.basename(path), info.name))
            out[info.name] = tar.extractfile(info).read()
    return out


def load_release(rel_dir, tag, pub):
    """Verified {channel: (firmware feed, host feed)} + {version-relative fw files} for one release."""
    version, _, _ = parse_tag(tag)
    path = os.path.join(rel_dir, tag, "lumitron-feed-%s.tar.gz" % version)
    if not os.path.isfile(path):
        raise ReleaseError("missing %s" % path)
    members = read_feed_bundle(path, version)
    feeds = {}
    for ch in ("stable", "beta"):
        fw, host = members.get("firmware-%s.json" % ch), members.get("host-%s.json" % ch)
        if fw is None and host is None:
            continue
        if fw is None or host is None:
            raise ReleaseError("%s: %s channel has only one of firmware/host" % (tag, ch))
        try:
            m = om.parse_feed(fw, pub)
            hm = hu.verify_feed(host, pub.hex(), ch)
        except (ValueError, hu.UpdateError) as exc:
            raise ReleaseError("%s: %s feed does not verify: %s" % (tag, ch, exc)) from None
        if m["channel"] != ch or m["version"] != version or hm["version"] != version:
            raise ReleaseError("%s: %s feed is for %s/%s" % (tag, ch, m["channel"], m["version"]))
        if m["files_base"] != "fw/%s/" % version:
            raise ReleaseError("%s: unexpected files_base %r" % (tag, m["files_base"]))
        for f in m["files"]:
            data = members.get("fw/%s/%s" % (version, f["path"]))
            if data is None or len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
                raise ReleaseError("%s: %s does not match its manifest" % (tag, f["path"]))
        feeds[ch] = (fw, host, m)
    if sorted(feeds) != sorted(channels_for(version)):
        raise ReleaseError("%s publishes %s, expected %s" % (tag, sorted(feeds), channels_for(version)))
    return version, feeds, members


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def assemble(rel_dir, out_dir, pub, web_dir=os.path.join(ROOT, "web")):
    """Build the Pages tree in out_dir (must not exist) from the verified releases in rel_dir/<tag>/."""
    if os.path.exists(out_dir):
        raise ReleaseError("%s already exists" % out_dir)
    releases = {}
    for tag in sorted(os.listdir(rel_dir)):
        version, feeds, members = load_release(rel_dir, tag, pub)
        releases[version] = (feeds, members)
    os.makedirs(out_dir)
    published = {}
    for ch in ("stable", "beta"):
        versions = sorted((v for v, (feeds, _) in releases.items() if ch in feeds), key=om.version_key,
                          reverse=True)[:KEEP_PER_CHANNEL]
        if not versions:
            continue
        published[ch] = versions
        cur_feeds = releases[versions[0]][0][ch]
        for v in versions:
            m = releases[v][0][ch][2]
            for f in m["files"]:
                _write(os.path.join(out_dir, ch, m["files_base"], f["path"]),
                       releases[v][1]["fw/%s/%s" % (v, f["path"])])
        _write(os.path.join(out_dir, ch, "firmware.json"), cur_feeds[0])
        _write(os.path.join(out_dir, ch, "host.json"), cur_feeds[1])
    for name in WEB_P_FILES:
        with open(os.path.join(web_dir, "p", name), "rb") as fh:
            _write(os.path.join(out_dir, "p", name), fh.read())
    for name in WEB_ROOT_FILES:
        with open(os.path.join(web_dir, name), "rb") as fh:
            _write(os.path.join(out_dir, name), fh.read())
    with open(BRAND_SVG, "rb") as fh:
        _write(os.path.join(out_dir, "lumitron.svg"), fh.read())
    for name in sorted(os.listdir(ASSETS_DIR)):
        if name.endswith(".png"):
            p = os.path.join(ASSETS_DIR, name)
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    _write(os.path.join(out_dir, "thumbs", name), fh.read())
    _write(os.path.join(out_dir, ".nojekyll"), b"")
    verify_site(out_dir, pub)
    return published


def verify_site(site, pub):
    """Re-check a built site the way a panel / PC would read it."""
    for ch in ("stable", "beta"):
        p = os.path.join(site, ch, "firmware.json")
        if not os.path.exists(p):
            continue
        with open(p, "rb") as fh:
            m = om.parse_feed(fh.read(), pub)
        if m["channel"] != ch:
            raise ReleaseError("%s/firmware.json is for channel %s" % (ch, m["channel"]))
        for f in m["files"]:
            with open(os.path.join(site, ch, m["files_base"], f["path"]), "rb") as fh:
                data = fh.read()
            if len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
                raise ReleaseError("%s/%s%s does not match" % (ch, m["files_base"], f["path"]))
        with open(os.path.join(site, ch, "host.json"), "rb") as fh:
            hm = hu.verify_feed(fh.read(), pub.hex(), ch)
        if hm["version"] != m["version"]:
            raise ReleaseError("%s: host.json %s != firmware.json %s" % (ch, hm["version"], m["version"]))


def cmd_assemble(args):
    pub = bytes.fromhex(args.pubkey or pinned_public_key())
    published = assemble(args.releases, args.out, pub)
    for ch, vs in published.items():
        print("%s: %s (kept: %s)" % (ch, vs[0], ", ".join(vs[1:]) or "-"))


# --- dry run --------------------------------------------------------------------------------------------------
def previous_version(version):
    m = om.VERSION_RE.fullmatch(version)
    x, y, z, beta = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(5)
    if beta and int(beta) > 1:
        return "%d.%d.%d-beta.%d" % (x, y, z, int(beta) - 1)
    if z > 0:
        return "%d.%d.%d" % (x, y, z - 1)
    if y > 0:
        return "%d.%d.0" % (x, y - 1)
    return None


def _head_commit():
    """This checkout's HEAD (what a tag here would point at), or a placeholder outside git."""
    try:
        out = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], check=True, capture_output=True,
                             text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "0" * 40
    return out if re.fullmatch(r"[0-9a-f]{40}", out) else "0" * 40


def _fake_fw():
    return {f[:-3] + ".mpy": b"M\x06\x00\x1f" + f.encode() for f in bundle.OTA_MODULES}


def dry_run(version, out_dir, installer=None, previous="auto", fake_mpy=False, quiet=False):
    """Everything release.yml does, locally, with a throwaway key. Returns (site dir, public key hex)."""
    parse_tag("v" + version)
    seed = os.urandom(32)        # throwaway, never written anywhere
    pub = om.public_key(seed)
    log = (lambda *a: None) if quiet else print
    os.makedirs(out_dir, exist_ok=False)
    fw_dir = os.path.join(out_dir, "build", "fw")
    if fake_mpy:
        files = _fake_fw()
        os.makedirs(fw_dir)
        for n, b in files.items():
            _write(os.path.join(fw_dir, n), b)
    else:
        build_fw(fw_dir)
    files = read_fw(fw_dir)
    if installer is None:
        installer = os.path.join(out_dir, "build", "Lumitron-Setup-%s.exe" % version)
        _write(installer, b"MZ dry-run placeholder installer for " + version.encode())
    rel = os.path.join(out_dir, "releases")
    prev = previous_version(version) if previous == "auto" else previous
    for v in ([prev] if prev else []) + [version]:
        sign_release(v, files, installer, seed, pub.hex(), os.path.join(rel, "v" + v), allow_unpinned=True,
                     notes="dry run", commit=_head_commit())
        log("signed v%s -> %s" % (v, ", ".join(channels_for(v))))
    site = os.path.join(out_dir, "site")
    published = assemble(rel, site, pub)
    for ch, vs in published.items():
        log("%s: %s (kept: %s)" % (ch, vs[0], ", ".join(vs[1:]) or "-"))
    log("throwaway public key: %s" % pub.hex())
    for dirpath, _, names in sorted(os.walk(site)):
        for n in sorted(names):
            p = os.path.join(dirpath, n)
            log("  %8d  %s" % (os.path.getsize(p), os.path.relpath(p, site)))
    return site, pub.hex()


def cmd_dry_run(args):
    out = args.out or tempfile.mkdtemp(prefix="lumitron-release-dryrun-")
    if args.out is None:
        os.rmdir(out)
    if not args.skip_pyproject and hu.normalize_version(pyproject_version()) != args.version:
        print("note: host/pyproject.toml is %s; a real tag v%s would fail check-tag"
              % (pyproject_version(), args.version))
    dry_run(args.version, out, installer=args.installer,
            previous=args.previous if args.previous is not None else "auto", fake_mpy=args.fake_mpy)
    print("dry run OK: %s" % out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check-tag")
    p.add_argument("tag")
    p.add_argument("--skip-pyproject", action="store_true")
    p.set_defaults(func=cmd_check_tag)
    p = sub.add_parser("build-fw")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_build_fw)
    p = sub.add_parser("sign")
    p.add_argument("--version", required=True)
    p.add_argument("--fw", required=True)
    p.add_argument("--installer", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--commit", required=True, help="the tagged commit (40 hex); host.json linux.commit")
    p.add_argument("--notes-file")
    p.set_defaults(func=cmd_sign)
    p = sub.add_parser("select")
    p.add_argument("json", nargs="?", default="-")
    p.set_defaults(func=cmd_select)
    p = sub.add_parser("assemble")
    p.add_argument("--releases", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--pubkey", help="hex; default: the pinned RELEASE_PUBLIC_KEY")
    p.set_defaults(func=cmd_assemble)
    p = sub.add_parser("dry-run")
    p.add_argument("--version", required=True)
    p.add_argument("--out")
    p.add_argument("--installer")
    p.add_argument("--previous", help="also publish this earlier version first ('' for none; default: auto)")
    p.add_argument("--fake-mpy", action="store_true", help="placeholder .mpy files (no mpy-cross needed)")
    p.add_argument("--skip-pyproject", action="store_true")
    p.set_defaults(func=cmd_dry_run)
    args = ap.parse_args(argv)
    try:
        args.func(args)
    except (ReleaseError, hu.UpdateError, ValueError, OSError) as exc:
        print("release: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
