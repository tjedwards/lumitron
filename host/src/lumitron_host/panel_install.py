"""Install Lumitron on a blank board over USB: the first-time path of "Set up panel" (panel_setup.py).

A board that doesn't run MicroPython yet (a new ESP32-S3 shows up as 303a:1001, the chip's own USB serial/JTAG;
MicroPython is 303a:4001) gets, in order:

  release  <channel>/firmware.json from the release feed, Ed25519-checked with host_update.RELEASE_PUBLIC_KEY,
           and its files (size + sha256 from the signed manifest)
  image    the MicroPython .bin that manifest names (micropython.build + version), downloaded on demand from
           micropython.org into the cache and checked against the manifest's signed sha256 (never a hash from here)
  flash    esptool, as a library: erase the whole flash, write the image, hard reset; then wait for MicroPython
  install  over the raw REPL (panel_usb): the release into /slot_a (manifest.json last), a committed /slot.json,
           the release /ota_key.json, then the frozen boot layer (slotboot.py, boot.py, main.py last), shipped in
           lumitron_assets/panel_boot and kept identical to firmware/ by a test

device.json (profile, power, Wi-Fi, timezone, token) and pairing then run as for any panel (panel_setup.usb_phase).
The same steps as firmware/tools/provision.py --flash --release-feed, without mpremote or a repo checkout.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import os
import re
import sys
import tempfile
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from . import _ed25519, host_update, panel_usb
from .panel_usb import Panel

logger = logging.getLogger(__name__)

ESPRESSIF_VID = panel_usb.ESPRESSIF_VID
MICROPYTHON_PID = 0x4001
# Where to get each MicroPython image a release may name: (build, version) -> URL. Its sha256 comes from the signed
# release manifest. A test checks this covers firmware/tools/bundle.py MICROPYTHON (the build releases target).
MICROPYTHON_IMAGES = {
    ("ESP32_GENERIC_S3", "1.29.0"):
        "https://micropython.org/resources/firmware/ESP32_GENERIC_S3-20260824-v1.29.0.bin",
}
CHIP = "ESP32-S3"
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 262144
MAX_FILES = 64
DOWNLOAD_DEADLINE_S = 300.0
FLASH_WAIT_S = 60.0
FLASH_SETTLE_S = 2.0
BLOCK = 4096

PRODUCT = "lumitron-panel"
SCHEMA = 1
PATH_RE = re.compile(r"^[a-z0-9_]{1,40}\.(mpy|py|json)$")
FILES_BASE_RE = re.compile(r"^([a-z0-9._-]+/)*$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
# Names the frozen layer owns: never inside a slot (firmware/tools/ota_manifest.py RESERVED)
RESERVED = ("boot.py", "boot.mpy", "main.py", "main.mpy", "slotboot.py", "slotboot.mpy", "manifest.json",
            "slot.json", "ota_key.json", "device.json", "local_secrets.py", "local_secrets.mpy", "lumitron.json")

BOOT_DIR = "lumitron_assets/panel_boot"
BOOT_FILES = (("slotboot.py", "/slotboot.py"), ("boot.py", "/boot.py"), ("main.py", "/main.py"))  # main.py last
SLOT = "a"
SLOT_STATE = {"active": SLOT, "prev": None, "trials_left": None, "bad": [], "event": None, "hold": False}

Progress = Callable[[int, int], None]   # (done, total)


class InstallError(Exception):
    """Stops the install; the message is meant for the user."""


@dataclass
class Release:
    manifest: dict[str, Any]
    feed: bytes                  # the exact signed firmware.json bytes: the slot's manifest.json
    files: dict[str, bytes]

    @property
    def version(self) -> str:
        return str(self.manifest.get("version"))

    @property
    def channel(self) -> str:
        return str(self.manifest.get("channel"))


# --- the board on USB ---------------------------------------------------------------------------------
def is_blank(port: Any) -> bool:
    """An Espressif board that isn't running MicroPython (a Lumitron panel always shows 303a:4001)."""
    return getattr(port, "vid", None) == ESPRESSIF_VID and getattr(port, "pid", None) not in (None, MICROPYTHON_PID)


def port_info(port: str, find_ports: Callable[[], list[Any]] | None = None) -> Any:
    return next((p for p in (find_ports or panel_usb.find_ports)() if p.device == port), None)


def wait_for_bootloader(timeout_s: float = 15.0, find_ports: Callable[[], list[Any]] | None = None,
                        sleep: Callable[[float], None] = time.sleep,
                        monotonic: Callable[[], float] = time.monotonic) -> str | None:
    """The port of the first Espressif board in ROM bootloader mode (not MicroPython), or None on timeout."""
    find = find_ports or panel_usb.find_ports
    deadline = monotonic() + timeout_s
    sleep(FLASH_SETTLE_S)
    while True:
        found = [p for p in find() if is_blank(p)]
        if found:
            return found[0].device
        if monotonic() >= deadline:
            return None
        sleep(0.5)


def wait_for_micropython(timeout_s: float = FLASH_WAIT_S, find_ports: Callable[[], list[Any]] | None = None,
                         sleep: Callable[[float], None] = time.sleep,
                         monotonic: Callable[[], float] = time.monotonic) -> str | None:
    """The port of the first board running MicroPython, once one appears after the flash (None on timeout)."""
    find = find_ports or panel_usb.find_ports
    deadline = monotonic() + timeout_s
    sleep(FLASH_SETTLE_S)
    while True:
        found = [p for p in find() if p.vid == ESPRESSIF_VID and p.pid == MICROPYTHON_PID]
        if found:
            return found[0].device
        if monotonic() >= deadline:
            return None
        sleep(1.0)


# --- the signed release -------------------------------------------------------------------------------------
def check_manifest(m: Any, channel: str | None = None) -> list[str]:
    """Structural checks (firmware/tools/ota_manifest.py check_manifest). [] = ok."""
    if not isinstance(m, dict):
        return ["manifest is not an object"]
    errs = []
    if m.get("schema") != SCHEMA:
        errs.append("schema")
    if m.get("product") != PRODUCT:
        errs.append("product")
    if host_update.version_key(m.get("version")) is None:
        errs.append("version")
    for k in ("proto", "mpy", "min_boot"):
        if not isinstance(m.get(k), int) or isinstance(m.get(k), bool):
            errs.append(k)
    mp = m.get("micropython")
    if not isinstance(mp, dict) or not all(isinstance(mp.get(k), str) for k in ("version", "build", "sha256")):
        errs.append("micropython")
    if m.get("channel") not in host_update.CHANNELS or (channel is not None and m.get("channel") != channel):
        errs.append("channel")
    entry = m.get("entry")
    if not isinstance(entry, str) or not re.fullmatch(r"[a-z0-9_]{1,40}", entry):
        errs.append("entry")
    base = m.get("files_base")
    if (not isinstance(base, str) or len(base) > 80 or not FILES_BASE_RE.fullmatch(base)
            or any(seg in (".", "..") for seg in base.split("/")[:-1])):
        errs.append("files_base")
    files = m.get("files")
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        return errs + ["files"]
    seen: set[str] = set()
    for f in files:
        p = f.get("path") if isinstance(f, dict) else None
        if not isinstance(p, str) or not PATH_RE.fullmatch(p) or p in RESERVED or p in seen:
            errs.append(f"file path {p!r}")
            continue
        seen.add(p)
        size = f.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= MAX_FILE_BYTES:
            errs.append(f"size of {p}")
        if not isinstance(f.get("sha256"), str) or not HEX64_RE.fullmatch(f["sha256"]):
            errs.append(f"sha256 of {p}")
    if isinstance(entry, str) and entry + ".mpy" not in seen and entry + ".py" not in seen:
        errs.append("entry not in files")
    return errs


def verify_feed(raw: bytes, channel: str | None = None, public_key: str | None = None) -> dict[str, Any]:
    """The manifest of a signed firmware.json, or raise InstallError."""
    try:
        pub = host_update._pubkey(public_key)
        body, sig = host_update.split_feed(raw)
    except host_update.UpdateError as e:
        raise InstallError(f"the release feed can't be trusted: {e}") from e
    try:
        ok = _ed25519.verify(pub, body, sig)
    except Exception:  # noqa: BLE001 - malformed points etc. are just a bad signature
        ok = False
    if not ok:
        raise InstallError("the release feed can't be trusted: bad signature")
    try:
        m = json.loads(body)
    except ValueError as e:
        raise InstallError("the release feed can't be trusted: manifest is not JSON") from e
    errs = check_manifest(m, channel)
    if errs:
        raise InstallError("the release feed can't be trusted: bad manifest (" + ", ".join(errs) + ")")
    return m


def _get(url: str, limit: int, opener: Any, *, sink: Any = None, progress: Progress | None = None,
         total: int = 0, deadline_s: float = DOWNLOAD_DEADLINE_S) -> bytes:
    """GET url (at most `limit` bytes) into memory, or into the file object `sink`."""
    buf = bytearray()
    done = 0
    t_end = time.monotonic() + deadline_s
    try:
        with (opener or host_update._opener()).open(host_update._request(url),
                                                    timeout=host_update.FEED_TIMEOUT_S) as resp:
            while True:
                if time.monotonic() > t_end:
                    raise InstallError(f"downloading {url} took too long")
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                done += len(chunk)
                if done > limit:
                    raise InstallError(f"{url} is larger than expected")
                if sink is not None:
                    sink.write(chunk)
                else:
                    buf += chunk
                if progress is not None:
                    progress(done, total or limit)
    except (OSError, urllib.error.URLError, ValueError) as e:
        raise InstallError(f"could not download {url}: {e}") from e
    return bytes(buf)


def fetch_release(channel: str = "stable", *, feed_url: str | None = None, opener: Any = None,
                  public_key: str | None = None, progress: Progress | None = None) -> Release:
    """The signed release of `channel` and every file in it, each checked against the manifest."""
    if channel not in host_update.CHANNELS:
        raise InstallError(f"unknown channel {channel!r}")
    base = (feed_url or host_update.FEED_URL).rstrip("/") + "/" + channel
    try:
        host_update._check_feed_url(base)
    except host_update.UpdateError as e:
        raise InstallError(str(e)) from e
    raw = _get(base + "/firmware.json", host_update.MAX_FEED_BYTES, opener)
    m = verify_feed(raw, channel, public_key)
    files: dict[str, bytes] = {}
    total = sum(f["size"] for f in m["files"])
    done = 0
    for f in m["files"]:
        data = _get(f"{base}/{m['files_base']}{f['path']}", f["size"], opener)
        if len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
            raise InstallError(f"{f['path']} from the release feed failed its size/sha256 check")
        files[f["path"]] = data
        done += len(data)
        if progress is not None:
            progress(done, total)
    return Release(m, raw, files)


# --- the MicroPython image ------------------------------------------------------------------------------------
def cache_dir() -> Path:
    if sys.platform == "win32":
        return host_update.updates_dir().parent / "firmware"
    base = os.environ.get("XDG_CACHE_HOME")
    return (Path(base) if base else Path.home() / ".cache") / "lumitron" / "firmware"


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_micropython(release: Release, *, dest_dir: Path | None = None, opener: Any = None,
                      progress: Progress | None = None) -> Path:
    """The MicroPython image the release was built for: a verified cached copy, else downloaded now."""
    mp = release.manifest["micropython"]
    build, version, want = mp["build"], mp["version"], mp["sha256"]
    if not HEX64_RE.fullmatch(want):
        raise InstallError(f"release {release.version} doesn't pin its MicroPython image")
    url = MICROPYTHON_IMAGES.get((build, version))
    if url is None:
        raise InstallError(f"release {release.version} needs MicroPython {version} ({build}), which this version "
                           "of the app doesn't know how to get: update the app first")
    d = Path(dest_dir) if dest_dir else cache_dir()
    final = d / f"{build}-v{version}-{want[:12]}.bin"
    try:
        if final.is_file() and not final.is_symlink() and _sha256_file(final) == want:
            return final
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=final.stem + "-", suffix=".part", dir=d)
    except OSError as e:
        raise InstallError(f"could not use {d}: {e}") from e
    ok = False
    try:
        with os.fdopen(fd, "wb") as out:
            _get(url, MAX_IMAGE_BYTES, opener, sink=out, progress=progress)
        if _sha256_file(Path(tmp)) != want:
            raise InstallError(f"the MicroPython image from {url} failed its sha256 check")
        os.replace(tmp, final)
        ok = True
    except OSError as e:
        raise InstallError(f"could not store the MicroPython image: {e}") from e
    finally:
        if not ok:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    return final


# --- flash (esptool) ----------------------------------------------------------------------------------------------
def _esptool_flash(port: str, image: Path) -> None:
    from esptool import cmds  # heavy: only when flashing

    with cmds.detect_chip(port) as esp:
        name = str(getattr(esp, "CHIP_NAME", "") or "")
        if name != CHIP:
            raise InstallError(f"the board on {port} is an {name or 'unknown chip'}, not an {CHIP}")
        esp = cmds.run_stub(esp)
        cmds.attach_flash(esp)
        cmds.write_flash(esp, [(0, str(image))], erase_all=True)
        cmds.reset_chip(esp, "hard-reset")


def _esptool_hard_reset(port: str) -> None:
    from esptool import cmds  # heavy: only when resetting via ROM bootloader

    with cmds.detect_chip(port) as esp:
        cmds.reset_chip(esp, "hard-reset")


def hard_reset(port: str, run: Callable[[str], None] | None = None) -> None:
    """Hardware-reset an ESP32-S3 via esptool's RTS pulse (recovers boards stuck in ROM download mode)."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            (run or _esptool_hard_reset)(port)
    except InstallError:
        raise
    except ImportError as e:
        raise InstallError("this install of the app can't hard-reset boards (esptool is missing)") from e
    except (Exception, SystemExit) as e:  # noqa: BLE001 - esptool's FatalError, serial errors, its sys.exit
        logger.warning("esptool hard-reset failed on %s: %s\n%s", port, e, out.getvalue()[-2000:])
        raise InstallError(f"hard reset failed ({e})") from e


def flash(port: str, image: Path, run: Callable[[str, Path], None] | None = None) -> None:
    """Erase the board and write the image. esptool's console output is captured (a windowed app has no stdout)
    and logged only on failure."""
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            (run or _esptool_flash)(port, image)
    except InstallError:
        raise
    except ImportError as e:
        raise InstallError("this install of the app can't flash boards (esptool is missing)") from e
    except (Exception, SystemExit) as e:  # noqa: BLE001 - esptool's FatalError, serial errors, its sys.exit
        logger.warning("esptool failed on %s: %s\n%s", port, e, out.getvalue()[-2000:])
        raise InstallError(f"flashing the board failed ({e}). Unplug it, hold its BOOT button while plugging it "
                           "back in, then try again") from e


# --- install over the raw REPL -------------------------------------------------------------------------------------
BOARD_CODE = r"""
import os, sys, json
s = os.statvfs('/')
print(json.dumps({'mpy': getattr(sys.implementation, '_mpy', None),
                  'version': '.'.join(str(x) for x in sys.implementation.version[:3]),
                  'build': getattr(sys.implementation, '_build', None), 'free': s[0] * s[3]}))
"""

EMPTY_DIR_CODE = r"""
import os
d = %r
try:
    names = os.listdir(d)
except OSError:
    os.mkdir(d)
    names = []
if 'manifest.json' in names:
    os.remove(d + '/manifest.json')
for n in names:
    if n != 'manifest.json':
        os.remove(d + '/' + n)
"""


WIPE_FS_CODE = r"""
import os, sys
def _rm(p):
    try:
        names = os.listdir(p)
    except OSError:
        try:
            os.remove(p)
        except OSError:
            pass
        return
    for n in names:
        _rm((p.rstrip('/') + '/' + n) if p != '/' else '/' + n)
    if p != '/':
        try:
            os.rmdir(p)
        except OSError:
            pass
for n in os.listdir('/'):
    if n == 'boot.py':
        continue
    _rm('/' + n)
mods = getattr(sys, 'modules', None)
if isinstance(mods, dict):
    for m in list(mods):
        if m not in ('os', 'sys', 'json', 'binascii', 'hashlib', 'machine', 'network', 'time'):
            try:
                del mods[m]
            except Exception:
                pass
"""


def board_runtime(panel: Panel) -> dict[str, Any]:
    """Read MicroPython mpy/version/build/free flash from an open board."""
    return panel.repl.exec_json(BOARD_CODE, "board check")


def wipe_filesystem(panel: Panel) -> None:
    """Remove every file and directory on the board's flash except /boot.py (replaced by install_release)."""
    panel.repl.exec(WIPE_FS_CODE, "wipe flash", timeout=30)


def boot_file(name: str) -> bytes:
    return resources.files("lumitron_host").joinpath(f"{BOOT_DIR}/{name}").read_bytes()


def boot_version() -> int:
    m = re.search(rb"^BOOT_VERSION = (\d+)", boot_file("slotboot.py"), re.M)
    return int(m.group(1)) if m else 0


def ota_key_bytes(public_key: str | None = None) -> bytes:
    """/ota_key.json: the key updates must be signed with (as tools/provision.py writes it)."""
    return json.dumps({"ed25519": public_key or host_update.RELEASE_PUBLIC_KEY, "name": "release"}).encode("utf-8")


def _blocks(n: int) -> int:
    return -(-n // BLOCK) * BLOCK


def install_release(panel: Panel, release: Release, progress: Progress | None = None,
                    public_key: str | None = None) -> None:
    """Write the release, slot.json, ota_key.json and the boot layer onto a freshly flashed board."""
    m = release.manifest
    if m["min_boot"] > boot_version():
        raise InstallError(f"release {release.version} needs a newer boot layer than this app carries: update the app")
    info = panel.repl.exec_json(BOARD_CODE, "board check")
    mp = m["micropython"]
    have = (info.get("mpy"), info.get("version"), info.get("build"))
    if have != (m["mpy"], mp["version"], mp["build"]):
        raise InstallError(f"the board runs MicroPython {have[1]} {have[2]} (mpy {have[0]}); release {release.version} "
                           f"needs {mp['version']} {mp['build']} (mpy {m['mpy']})")
    boot = [(dst, boot_file(name)) for name, dst in BOOT_FILES]
    need = (sum(_blocks(len(d)) for d in release.files.values()) + _blocks(len(release.feed))
            + sum(_blocks(len(d)) for _, d in boot) + 65536)
    if isinstance(info.get("free"), int) and info["free"] < need:
        raise InstallError(f"not enough flash on the board: {info['free']} bytes free, {need} needed")
    slot_dir = "/slot_" + SLOT
    panel.repl.exec(EMPTY_DIR_CODE % slot_dir, "empty slot")
    items = sorted(release.files.items())
    total = sum(len(d) for _, d in items) + len(release.feed) + sum(len(d) for _, d in boot)
    done = 0

    def put(path: str, data: bytes) -> None:
        nonlocal done
        panel.write_file_atomic(path, data)
        done += len(data)
        if progress is not None:
            progress(done, total)

    for p, data in items:
        put(f"{slot_dir}/{p}", data)
    put(f"{slot_dir}/manifest.json", release.feed)   # last: the slot is now complete
    panel.write_file_atomic("/slot.json", json.dumps(SLOT_STATE).encode("utf-8"))
    panel.write_file_atomic("/ota_key.json", ota_key_bytes(public_key))
    for dst, data in boot:                            # main.py last
        put(dst, data)
