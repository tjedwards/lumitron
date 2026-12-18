"""PC companion self-update backend (RELEASING.md, docs/roadmap.md section 0 "Host updates" + section 6).

No UI here: the tray / Manager shows the notification and calls these functions on a user's click.

    info = check("stable")             # UpdateInfo, or None when up to date; raises UpdateError / UpdateDisabled
    apply(info, user_confirmed=True)   # "Install now": Windows runs the installer, a Linux `uv tool` install runs
                                       # `uv tool install` (caller then restarts at once); a git checkout or any
                                       # other install gets instructions to show instead
    schedule(info, user_confirmed=True)  # "Install at next start": download + verify now, install on next launch
    apply_pending_at_startup(is_primary=True)  # call once at app start, before the UI/daemon, single instance only

Trust chain (Windows): HTTPS to GitHub Pages -> `<channel>/host.json` signed with the release Ed25519 key pinned
below -> the installer URL must be exactly our repo's release download for that version -> size + sha256 of the
downloaded exe, checked again right before it runs. The installer is per-user (no UAC). Nothing here installs
anything unless a user asked for it: there is no background install path.

Linux (`install_kind()`):
- "uv-tool" (running from a `uv tool` environment: `uv-receipt.toml` next to the interpreter): `apply()` runs
  `uv tool install --force "lumitron @ git+<REPO_URL>@<commit>#subdirectory=host"`, pinned to the 40-hex commit the
  signed host.json names (`linux.commit`, the tagged commit), checks the new environment reports the offered
  version, and returns "restarting"; the daemon then restarts its systemd unit. No signed commit: manual command.
- "checkout" (a git work tree of this repo, e.g. `uv sync` + `lumitron install` in a clone): instructions only;
  nothing touches a working tree someone edits.
- "command" (anything else): the pinned `uv tool install ...@vX.Y.Z` command to show.
Commands are built locally from verified values (never a command string from the network).

Stdlib only (tools/release.py imports `check_host_manifest` from here).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import shutil
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from . import _ed25519

# The release signing key's public half (64 lowercase hex), from tools/make_release_key.py. Must equal
# RELEASE_PUBLIC_KEY in firmware/tools/bundle.py (a host test checks). Empty = no key yet = updates disabled.
RELEASE_PUBLIC_KEY = "abf3aa93c435c6a93e6c16c5bef8e3b8ec6277927c37d8ead1238100a6337b10"

FEED_URL = "https://tjedwards.github.io/lumitron"
REPO_URL = "https://github.com/tjedwards/lumitron"
RELEASES_PREFIX = REPO_URL + "/releases/download/"
PACKAGE = "lumitron"
PRODUCT = "lumitron-host"
SCHEMA = 1
CHANNELS = ("stable", "beta")
CHECK_INTERVAL_S = 24 * 3600     # how often the caller should check (roadmap section 6: daily)
MAX_FEED_BYTES = 16384
MAX_NOTES = 500
MAX_INSTALLER_BYTES = 400 * 1024 * 1024
FEED_TIMEOUT_S = 15
DOWNLOAD_DEADLINE_S = 600
MAX_REDIRECTS = 5
UV_INSTALL_TIMEOUT_S = 900      # `uv tool install` from git: clone + resolve + build (first run can be slow)
VERIFY_TIMEOUT_S = 60

KIND_INSTALLER = "installer"    # the frozen Windows app (Inno Setup install)
KIND_UV_TOOL = "uv-tool"        # Linux: a `uv tool install` environment; updates itself
KIND_CHECKOUT = "checkout"      # a git work tree of this repo; shows instructions
KIND_COMMAND = "command"        # anything else; shows the `uv tool install` command

# Silent Inno Setup run. The installer itself relaunches Lumitron after a silent install (its [Run] entry with
# `skipifnotsilent`) and waits for APP_MUTEX to be released before copying files.
INSTALLER_ARGS = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS")
APP_MUTEX = "LumitronAppMutex"   # held by the running Windows app; host/packaging/windows/lumitron.iss waits on it

VERSION_RE = re.compile(r"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})(-beta\.([1-9][0-9]{0,3}))?$")
_PEP440_RE = re.compile(r"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})(b([1-9][0-9]{0,3}))?$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_EXTRA_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,39}$")
_SIG_RE = re.compile(rb"^[0-9a-f]{128}$")
_CONTROL_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
FEED_PREFIX = b'{"manifest":'
FEED_MID = b',"sig":"'
FEED_SUFFIX = b'"}'

PENDING_FILE = "pending_host.json"     # the signed host.json of a scheduled update (re-verified at startup)
ATTEMPT_FILE = "last_attempt.json"     # {"version": V}: an installer was launched for V

_download_lock = threading.Lock()


class UpdateError(Exception):
    """A check / download / install step failed (network, bad feed, bad signature, hash mismatch)."""


class UpdateDisabled(UpdateError):
    """Updates can't run here: no release key pinned, or the running version is unknown."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str                 # "0.4.1" or "0.4.1-beta.2"
    channel: str                 # "stable" | "beta"
    current: str                 # the running version, same form
    kind: str                    # KIND_INSTALLER | KIND_UV_TOOL | KIND_CHECKOUT | KIND_COMMAND
    notes: str = ""              # plain text (render with Text.PlainText)
    created: str = ""
    url: str = ""                # installer URL (kind == "installer")
    sha256: str = ""
    size: int = 0
    command: tuple[str, ...] = ()   # uv-tool / command: argv of the pinned install command
    commit: str = ""             # the signed release commit (host.json linux.commit), "" in older feeds
    checkout: str = ""           # kind == checkout: the work tree's root
    feed: bytes = field(default=b"", repr=False)   # the signed host.json this came from

    @property
    def command_text(self) -> str:
        if self.kind == KIND_CHECKOUT:
            return checkout_steps(self.checkout)
        return shlex.join(self.command) if self.command else ""


@dataclass(frozen=True)
class ApplyResult:
    kind: str                    # "restarting" (installer launched: quit now) | "manual" (show command) | "scheduled"
    version: str
    command: tuple[str, ...] = ()
    message: str = ""


# --- versions ---------------------------------------------------------------------------------------------
def version_key(v) -> tuple[int, int, int, int] | None:
    """Sort key: 1.2.3-beta.4 < 1.2.3. Accepts the tag form and PEP 440 (`1.2.3b4`). None if malformed."""
    if not isinstance(v, str):
        return None
    m = VERSION_RE.fullmatch(v) or _PEP440_RE.fullmatch(v)
    if not m:
        return None
    beta = int(m.group(5)) if m.group(5) else 10000
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), beta


def normalize_version(v: str) -> str | None:
    """Tag form (`0.4.1-beta.2`) of a version in tag or PEP 440 form, or None."""
    k = version_key(v)
    if k is None:
        return None
    base = "%d.%d.%d" % k[:3]
    return base if k[3] == 10000 else "%s-beta.%d" % (base, k[3])


def current_version() -> str | None:
    """The running app's version in tag form, from the installed package metadata (None if unknown)."""
    try:
        from importlib.metadata import PackageNotFoundError, version
        return normalize_version(version(PACKAGE))
    except (ImportError, PackageNotFoundError, ValueError):
        return None


def uv_tool_env(prefix: str | Path | None = None) -> Path | None:
    """The `uv tool` environment this interpreter runs in (`<uv tool dir>/lumitron`, holding uv-receipt.toml)."""
    p = Path(sys.prefix if prefix is None else prefix)
    if p.name == PACKAGE and (p / "uv-receipt.toml").is_file():
        return p
    return None


def checkout_root(start: str | Path | None = None) -> Path | None:
    """The root of the git work tree of this repo that this package runs from (editable or a .venv inside it)."""
    here = Path(__file__ if start is None else start).resolve()
    for d in here.parents:
        if (d / ".git").exists() and (d / "host" / "pyproject.toml").is_file():
            return d
    return None


def install_kind() -> str:
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        return KIND_INSTALLER
    if uv_tool_env() is not None:
        return KIND_UV_TOOL
    if checkout_root() is not None:
        return KIND_CHECKOUT
    return KIND_COMMAND


def receipt_extras(env: Path | None) -> tuple[str, ...]:
    """Extras the `uv tool` install was made with (e.g. ``ui``), so an update keeps them."""
    if env is None:
        return ()
    try:
        with open(env / "uv-receipt.toml", "rb") as fh:
            reqs = tomllib.load(fh).get("tool", {}).get("requirements", [])
    except (OSError, tomllib.TOMLDecodeError):
        return ()
    for r in reqs if isinstance(reqs, list) else []:
        if isinstance(r, dict) and r.get("name") == PACKAGE:
            extras = r.get("extras") or []
            if isinstance(extras, list) and all(isinstance(e, str) and _EXTRA_RE.fullmatch(e) for e in extras):
                return tuple(sorted(extras))
    return ()


def checkout_steps(root: str) -> str:
    """What to run to update a git checkout install (shown, never run)."""
    q = shlex.quote(root or ".")
    return ("This PC app runs from the git checkout at %s. To update it: git -C %s pull --ff-only && "
            "uv sync --project %s/host && systemctl --user restart lumitron" % (root or ".", q, q))


def installer_url(version: str) -> str:
    return "%sv%s/Lumitron-Setup-%s.exe" % (RELEASES_PREFIX, version, version)


def install_command(version: str, commit: str = "", extras: tuple[str, ...] = ()) -> tuple[str, ...]:
    """The pinned install command for a source (uv tool) install: at `commit` (40 hex, from the signed feed) when
    given, else at the tag. Arguments must already be validated."""
    if not VERSION_RE.fullmatch(version):
        raise ValueError("bad version %r" % version)
    if commit and not _COMMIT_RE.fullmatch(commit):
        raise ValueError("bad commit %r" % commit)
    if any(not _EXTRA_RE.fullmatch(e) for e in extras):
        raise ValueError("bad extras %r" % (extras,))
    name = PACKAGE + ("[%s]" % ",".join(extras) if extras else "")
    ref = commit or "v" + version
    return ("uv", "tool", "install", "--force", "%s @ git+%s@%s#subdirectory=host" % (name, REPO_URL, ref))


def clean_notes(s: str) -> str:
    return _CONTROL_RE.sub("", s)[:MAX_NOTES]


# --- the signed feed ----------------------------------------------------------------------------------------
def check_host_manifest(m, channel: str | None = None) -> list[str]:
    """Problems with a host.json manifest ([] = ok). Shared with tools/release.py."""
    if not isinstance(m, dict):
        return ["manifest is not an object"]
    errs = []
    if m.get("schema") != SCHEMA or isinstance(m.get("schema"), bool):
        errs.append("schema")
    if m.get("product") != PRODUCT:
        errs.append("product")
    version = m.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        errs.append("version")
        version = None
    if m.get("channel") not in CHANNELS:
        errs.append("channel")
    elif channel is not None and m.get("channel") != channel:
        errs.append("channel mismatch")
    proto = m.get("proto")
    if not isinstance(proto, int) or isinstance(proto, bool):
        errs.append("proto")
    notes = m.get("notes", "")
    if not isinstance(notes, str) or len(notes) > MAX_NOTES:
        errs.append("notes")
    if not isinstance(m.get("created", ""), str):
        errs.append("created")
    win = m.get("windows")
    if not isinstance(win, dict):
        errs.append("windows")
    else:
        if version is None or win.get("url") != installer_url(version):
            errs.append("windows.url")
        if not isinstance(win.get("sha256"), str) or not _HEX64_RE.fullmatch(win["sha256"]):
            errs.append("windows.sha256")
        size = win.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_INSTALLER_BYTES:
            errs.append("windows.size")
    if "linux" in m:   # optional (added in 0.5.1; older apps ignore it): the tagged commit a uv tool install pins
        lin = m["linux"]
        if not isinstance(lin, dict) or not isinstance(lin.get("commit"), str) or not _COMMIT_RE.fullmatch(lin["commit"]):
            errs.append("linux.commit")
    return errs


def split_feed(raw: bytes) -> tuple[bytes, bytes]:
    """(manifest bytes, signature) of a `{"manifest":<M>,"sig":"<hex>"}` feed (protocol/OTA.md 4.2)."""
    raw = raw.rstrip(b"\r\n")
    if len(raw) > MAX_FEED_BYTES or not raw.startswith(FEED_PREFIX) or not raw.endswith(FEED_SUFFIX):
        raise UpdateError("not a signed feed")
    i = raw.rfind(FEED_MID)
    if i < 0:
        raise UpdateError("no signature")
    sig_hex = raw[i + len(FEED_MID):-len(FEED_SUFFIX)]
    if not _SIG_RE.fullmatch(sig_hex):
        raise UpdateError("bad signature encoding")
    return raw[len(FEED_PREFIX):i], bytes.fromhex(sig_hex.decode("ascii"))


def _pubkey(public_key: str | None) -> bytes:
    key = RELEASE_PUBLIC_KEY if public_key is None else public_key
    if not isinstance(key, str) or not _HEX64_RE.fullmatch(key):
        raise UpdateDisabled("no release key pinned in this build")
    return bytes.fromhex(key)


def verify_feed(raw: bytes, public_key: str | None = None, channel: str | None = None) -> dict:
    """The manifest of a signed host.json, or raise UpdateError (bad signature / malformed / wrong channel)."""
    pub = _pubkey(public_key)
    body, sig = split_feed(raw)
    try:
        ok = _ed25519.verify(pub, body, sig)
    except Exception:  # noqa: BLE001 - malformed points etc. are just a bad signature
        ok = False
    if not ok:
        raise UpdateError("bad signature")
    try:
        m = json.loads(body)
    except ValueError as exc:
        raise UpdateError("manifest is not JSON") from exc
    errs = check_host_manifest(m, channel)
    if errs:
        raise UpdateError("bad host manifest: " + ", ".join(errs))
    return m


def _info_from_feed(raw: bytes, current: str, kind: str, public_key: str | None, channel: str | None):
    m = verify_feed(raw, public_key, channel)
    if version_key(m["version"]) <= version_key(current):
        return None
    win = m["windows"]
    commit = m.get("linux", {}).get("commit", "")
    if kind == KIND_UV_TOOL:
        # pinned to the signed commit; without one (an older feed) the user runs the tag-pinned command by hand
        command = install_command(m["version"], commit, receipt_extras(uv_tool_env()))
    elif kind == KIND_COMMAND:
        command = install_command(m["version"])
    else:
        command = ()
    root = checkout_root() if kind == KIND_CHECKOUT else None
    return UpdateInfo(
        version=m["version"], channel=m["channel"], current=current, kind=kind,
        notes=clean_notes(m.get("notes", "")), created=m.get("created", ""),
        url=win["url"], sha256=win["sha256"], size=win["size"], command=command, commit=commit,
        checkout=str(root) if root else "", feed=bytes(raw))


# --- HTTP -------------------------------------------------------------------------------------------------
class _HTTPSOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to https URLs, at most MAX_REDIRECTS hops (GitHub release downloads redirect to
    its asset CDN; integrity rests on the signed sha256, not on the redirect target)."""

    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "refusing non-https redirect", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener():
    return urllib.request.build_opener(_HTTPSOnlyRedirect)


def _is_loopback(url: str) -> bool:
    return urllib.parse.urlsplit(url).hostname in ("127.0.0.1", "localhost", "::1")


def _check_feed_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https" or (parts.scheme == "http" and _is_loopback(url)):
        return
    raise UpdateError("feed URL must be https")


def _request(url: str):
    return urllib.request.Request(url, headers={"User-Agent": "lumitron-updater", "Accept-Encoding": "identity"})


def _fetch_small(url: str, opener, limit: int) -> bytes:
    try:
        with opener.open(_request(url), timeout=FEED_TIMEOUT_S) as resp:
            data = resp.read(limit + 1)
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise UpdateError("could not fetch %s: %s" % (url, exc)) from exc
    if len(data) > limit:
        raise UpdateError("feed too large")
    return data


# --- check --------------------------------------------------------------------------------------------------
def check(channel: str = "stable", *, feed_url: str | None = None, current: str | None = None, opener=None,
          public_key: str | None = None, kind: str | None = None) -> UpdateInfo | None:
    """Read `<feed>/<channel>/host.json`. UpdateInfo if it offers a newer version, None if up to date.

    Raises UpdateDisabled (no key pinned, running version unknown) or UpdateError (network, bad signature,
    malformed manifest, wrong channel). Never installs anything.
    """
    if channel not in CHANNELS:
        raise ValueError("channel must be one of %s" % (CHANNELS,))
    _pubkey(public_key)
    cur = normalize_version(current) if current is not None else current_version()
    if cur is None:
        raise UpdateDisabled("running version unknown")
    url = "%s/%s/host.json" % ((feed_url or FEED_URL).rstrip("/"), channel)
    _check_feed_url(url)
    raw = _fetch_small(url, opener or _opener(), MAX_FEED_BYTES)
    return _info_from_feed(raw, cur, kind or install_kind(), public_key, channel)


# --- Windows: download, run ---------------------------------------------------------------------------------
def updates_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / "Lumitron" / "updates"


def _installer_path(d: Path, version: str) -> Path:
    if not VERSION_RE.fullmatch(version):
        raise UpdateError("bad version")
    return d / ("Lumitron-Setup-%s.exe" % version)


def _is_link(p: Path) -> bool:
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    reparse = getattr(st, "st_file_attributes", 0) & 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
    return p.is_symlink() or bool(reparse)


def _hash_file(p: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    n = 0
    with open(p, "rb") as fh:
        while chunk := fh.read(1 << 16):
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def _verified(p: Path, info: UpdateInfo) -> bool:
    if _is_link(p) or not p.is_file():
        return False
    digest, size = _hash_file(p)
    return size == info.size and digest == info.sha256


def download(info: UpdateInfo, *, dest_dir: Path | None = None, opener=None, progress=None, cancel=None,
             deadline_s: float = DOWNLOAD_DEADLINE_S) -> Path:
    """Download + verify the installer of `info`; returns its path. Reuses an already verified copy.

    progress(done, total) is called per chunk; cancel() returning True aborts (UpdateError).
    """
    if not info.url or info.url != installer_url(info.version):
        raise UpdateError("no installer for this update")
    d = Path(dest_dir) if dest_dir else updates_dir()
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateError("could not create %s: %s" % (d, exc)) from exc
    final = _installer_path(d, info.version)
    with _download_lock:
        if _verified(final, info):
            return final
        try:
            fd, tmp = tempfile.mkstemp(prefix="Lumitron-Setup-", suffix=".part", dir=d)
        except OSError as exc:
            raise UpdateError("could not write to %s: %s" % (d, exc)) from exc
        ok = False
        try:
            h = hashlib.sha256()
            done = 0
            t_end = time.monotonic() + deadline_s
            try:
                with os.fdopen(fd, "wb") as out, (opener or _opener()).open(
                        _request(info.url), timeout=FEED_TIMEOUT_S) as resp:
                    length = resp.headers.get("Content-Length") if getattr(resp, "headers", None) else None
                    if length is not None and length.isdigit() and int(length) != info.size:
                        raise UpdateError("installer size mismatch")
                    while True:
                        if cancel is not None and cancel():
                            raise UpdateError("download cancelled")
                        if time.monotonic() > t_end:
                            raise UpdateError("download took too long")
                        chunk = resp.read(1 << 16)
                        if not chunk:
                            break
                        done += len(chunk)
                        if done > info.size:
                            raise UpdateError("installer larger than announced")
                        h.update(chunk)
                        out.write(chunk)
                        if progress is not None:
                            progress(done, info.size)
            except (OSError, urllib.error.URLError, ValueError) as exc:
                raise UpdateError("download failed: %s" % exc) from exc
            if done != info.size or h.hexdigest() != info.sha256:
                raise UpdateError("installer failed its sha256/size check")
            if _is_link(final):
                raise UpdateError("refusing to replace a link")
            try:
                os.replace(tmp, final)
            except OSError as exc:
                raise UpdateError("could not store the installer: %s" % exc) from exc
            ok = True
        finally:
            if not ok:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    return final


def _launch_installer(path: Path, log: Path, launch=None) -> None:
    argv = [str(path), *INSTALLER_ARGS, "/LOG=%s" % log]
    if launch is not None:
        launch(argv)
        return
    flags = 0
    for name in ("CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
        flags |= getattr(subprocess, name, 0)
    subprocess.Popen(argv, creationflags=flags, close_fds=True,  # noqa: S603 - fixed argv, verified file
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _run_verified(info: UpdateInfo, d: Path, launch=None) -> ApplyResult:
    path = _installer_path(d, info.version)
    try:
        if not _verified(path, info):  # re-hash right before running it
            raise UpdateError("installer failed its sha256/size check")
        _write_atomic(d / ATTEMPT_FILE, json.dumps({"version": info.version}).encode())
        _launch_installer(path, d / "install.log", launch)
    except OSError as exc:
        raise UpdateError("could not start the installer: %s" % exc) from exc
    return ApplyResult("restarting", info.version, message="installer started; quit the app now")


# --- Linux: uv tool --------------------------------------------------------------------------------------------
def find_uv() -> str | None:
    """The uv executable; systemd user units often run with a PATH that lacks ~/.local/bin."""
    found = shutil.which("uv")
    if found:
        return found
    home = Path.home()
    for p in (home / ".local" / "bin" / "uv", home / ".cargo" / "bin" / "uv", Path("/usr/local/bin/uv"),
              Path("/usr/bin/uv")):
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def update_log_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "lumitron" / "host-update.log"


def _installed_version(env: Path, run) -> str | None:
    """The lumitron version the (re)installed environment reports, in tag form."""
    py = env / "bin" / "python"
    proc = run([str(py), "-I", "-c", "import importlib.metadata as m; print(m.version(%r))" % PACKAGE],
               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=VERIFY_TIMEOUT_S)
    if proc.returncode != 0:
        return None
    return normalize_version(proc.stdout.strip())


def _apply_uv_tool(info: UpdateInfo, *, env: Path | None = None, uv: str | None = None, run=None,
                   log: Path | None = None) -> ApplyResult:
    env = env or uv_tool_env()
    uv = uv or find_uv()
    if not info.commit or not info.command or env is None or uv is None:
        why = ("this release has no signed commit" if not info.commit else
               "uv was not found" if uv is None else "not running from a uv tool install")
        return ApplyResult("manual", info.version, command=install_command(info.version, extras=receipt_extras(env)),
                           message="can't update by itself (%s): run this command" % why)
    if info.command != install_command(info.version, info.commit, receipt_extras(env)):
        raise UpdateError("install command does not match the signed release")
    run = run or subprocess.run
    log = log or update_log_path()
    argv = [uv, *info.command[1:]]
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "w", encoding="utf-8") as fh:
            fh.write("$ %s\n" % shlex.join(argv))
            fh.flush()
            proc = run(argv, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                       timeout=UV_INSTALL_TIMEOUT_S, env={**os.environ, "UV_NO_PROGRESS": "1"})
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("uv tool install took too long; see %s" % log) from exc
    except OSError as exc:
        raise UpdateError("could not run uv: %s" % exc) from exc
    if proc.returncode != 0:
        raise UpdateError("uv tool install failed (exit %d); see %s" % (proc.returncode, log))
    try:
        got = _installed_version(env, run)
    except (OSError, subprocess.TimeoutExpired):
        got = None
    if got != info.version:
        raise UpdateError("installed version is %s, expected %s; see %s" % (got or "unknown", info.version, log))
    return ApplyResult("restarting", info.version, message="installed; restart the app now")


def apply(info: UpdateInfo, *, user_confirmed: bool, dest_dir: Path | None = None, opener=None, progress=None,
          cancel=None, launch=None, run=None) -> ApplyResult:
    """Install `info` now. Only from an explicit user action ("Install now"): `user_confirmed` must be True.

    kind "uv-tool": runs `uv tool install` pinned to the signed commit, checks the new version and returns
    ApplyResult("restarting"); the caller restarts the app (systemd unit). Falls back to "manual" (a command to
    show) when the release has no signed commit or uv can't be found.
    kind "checkout" / "command": returns ApplyResult("manual", ...) for the UI to show; nothing runs.
    kind "installer": downloads + verifies (if needed), launches the silent per-user installer and returns
    ApplyResult("restarting"); the caller must quit the app at once (the installer waits for it, then relaunches).
    """
    if user_confirmed is not True:
        raise UpdateError("updates install only when the user asks")
    if info.kind == KIND_UV_TOOL:
        return _apply_uv_tool(info, run=run)
    if info.kind == KIND_CHECKOUT:
        return ApplyResult("manual", info.version, message=checkout_steps(info.checkout))
    if info.kind != KIND_INSTALLER:
        return ApplyResult("manual", info.version, command=info.command or install_command(info.version),
                           message="run this command to update")
    d = Path(dest_dir) if dest_dir else updates_dir()
    download(info, dest_dir=d, opener=opener, progress=progress, cancel=cancel)
    try:
        # "Update now" replaces any "Install at next start": if this installer fails, the next launch must not
        # run the scheduled one (a second try, or an older version than the one just chosen)
        cancel_pending(dest_dir=d)
    except OSError as exc:
        raise UpdateError("could not clear the scheduled update: %s" % exc) from exc
    return _run_verified(info, d, launch)


# --- install at next start ------------------------------------------------------------------------------------
def _write_atomic(p: Path, data: bytes) -> None:
    """Write via a unique temp file + os.replace; never through a link."""
    p.parent.mkdir(parents=True, exist_ok=True)
    if _is_link(p):
        raise UpdateError("refusing to write through a link: %s" % p.name)
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=p.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _unlink(p: Path) -> None:
    try:
        p.unlink()
    except FileNotFoundError:
        pass


def schedule(info: UpdateInfo, *, user_confirmed: bool, dest_dir: Path | None = None, opener=None, progress=None,
             cancel=None) -> ApplyResult:
    """"Install at next start" (the roadmap default): download + verify now, run it at the next app launch."""
    if user_confirmed is not True:
        raise UpdateError("updates install only when the user asks")
    if info.kind != KIND_INSTALLER:
        return apply(info, user_confirmed=True)
    if not info.feed:
        raise UpdateError("no signed feed to schedule")
    d = Path(dest_dir) if dest_dir else updates_dir()
    download(info, dest_dir=d, opener=opener, progress=progress, cancel=cancel)
    try:
        _write_atomic(d / PENDING_FILE, info.feed)
    except OSError as exc:
        raise UpdateError("could not schedule the update: %s" % exc) from exc
    return ApplyResult("scheduled", info.version, message="the update installs the next time Lumitron starts")


def pending(*, dest_dir: Path | None = None, current: str | None = None,
            public_key: str | None = None) -> UpdateInfo | None:
    """The scheduled update, re-verified (signature, newer than running, installer hash); None if none/invalid."""
    d = Path(dest_dir) if dest_dir else updates_dir()
    p = d / PENDING_FILE
    if _is_link(p) or not p.is_file():
        return None
    cur = normalize_version(current) if current is not None else current_version()
    if cur is None:
        return None
    try:
        info = _info_from_feed(p.read_bytes()[:MAX_FEED_BYTES + 1], cur, "installer", public_key, None)
    except (UpdateError, OSError):
        return None
    if info is None or not _verified(_installer_path(d, info.version), info):
        return None
    return info


def cancel_pending(*, dest_dir: Path | None = None) -> None:
    _unlink((Path(dest_dir) if dest_dir else updates_dir()) / PENDING_FILE)


def apply_pending_at_startup(*, is_primary: bool, dest_dir: Path | None = None, current: str | None = None,
                             public_key: str | None = None, launch=None) -> ApplyResult | None:
    """Run a scheduled update. Call once at app start, before the UI/daemon starts, and only in the primary
    instance (`is_primary`: this process holds the single-instance mutex), never from the CLI or a
    `lumitron://` handler. Returns ApplyResult("restarting") when the caller must exit now, else None.

    The pending marker is consumed before the installer starts, so a failing installer never loops; the
    attempt is remembered for `last_attempt_failed()`.
    """
    if is_primary is not True or (install_kind() != "installer" and launch is None):
        return None
    d = Path(dest_dir) if dest_dir else updates_dir()
    info = pending(dest_dir=d, current=current, public_key=public_key)
    try:
        cancel_pending(dest_dir=d)
    except OSError:
        return None  # can't consume the marker: don't risk an install loop
    if info is None:
        return None
    try:
        return _run_verified(info, d, launch)
    except UpdateError:
        return None


def last_attempt_failed(*, dest_dir: Path | None = None, current: str | None = None) -> str | None:
    """The version whose installer was launched but isn't running now (for a "the update didn't install,
    see install.log" notice), or None. A successful attempt is forgotten."""
    d = Path(dest_dir) if dest_dir else updates_dir()
    p = d / ATTEMPT_FILE
    try:
        v = json.loads(p.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError, AttributeError):
        return None
    cur = normalize_version(current) if current is not None else current_version()
    if version_key(v) is None or cur is None:
        return None
    if version_key(cur) >= version_key(v):
        _unlink(p)
        return None
    return v


def prune(*, dest_dir: Path | None = None, current: str | None = None) -> None:
    """Delete installers for versions <= the running one (a scheduled one is always newer) and stale partial
    downloads. Best effort: errors are ignored."""
    d = Path(dest_dir) if dest_dir else updates_dir()
    cur = normalize_version(current) if current is not None else current_version()
    if not d.is_dir() or cur is None:
        return
    for p in d.iterdir():
        if _is_link(p) or not p.is_file():
            continue
        name = p.name
        if name.endswith(".part"):
            if time.time() - p.stat().st_mtime > 3600:
                _unlink(p)
            continue
        m = re.match(r"^Lumitron-Setup-(.+)\.exe$", name)
        if m and (version_key(m.group(1)) is None or version_key(m.group(1)) <= version_key(cur)):
            _unlink(p)
