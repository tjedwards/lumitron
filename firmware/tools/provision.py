#!/usr/bin/env python3
"""
tools/provision.py -- Dev provisioning tool for Lumitron panels over USB.

Flashes MicroPython (optional), installs a signed app slot (dev build or --release-feed), updates the frozen boot
layer and ota_key.json, and writes device.json atomically (with one-time migration from local_secrets.py).

  python3 tools/provision.py --port /dev/ttyACM0 [--dry-run]
  python3 tools/provision.py --port /dev/ttyACM0 --flash --bin ESP32_GENERIC_S3.bin \\
      --release-feed https://tjedwards.github.io/lumitron --channel stable --auto notify \\
      --profile 21x32 --name panel-02

Exit codes: 0 = ok, 1 = refused or failed (one-line reason on stderr).
"""

import argparse
import ast
import base64
import getpass
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request

TOOLS = os.path.dirname(os.path.abspath(__file__))
FIRMWARE = os.path.dirname(TOOLS)
REPO = os.path.dirname(FIRMWARE)
HOST_SRC = os.path.join(REPO, "host", "src")

for _p in (TOOLS, FIRMWARE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import bundle  # noqa: E402
import devices  # noqa: E402
import ota_dev  # noqa: E402
import ota_manifest as om  # noqa: E402

BACKUP_DIR = os.path.expanduser("~/.config/lumitron/backup")
# Known Wi-Fi networks for every board (never in the repo): name line, password line, blank line between pairs;
# a password line of "-" means an open network. Read when it exists unless --keep-wifi.
NETWORKS_FILE = os.path.expanduser("~/.config/lumitron/networks.txt")


def parse_networks(text):
    """[{"ssid", "password"}] from the networks file text. Raises ProvisionError naming the entry, never a
    password. Lines are kept exactly (Wi-Fi names and passwords may start or end with spaces)."""
    nets, seen = [], set()
    blocks, cur = [], []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line.strip() == "":   # blank (or spaces only) separates entries
            if cur:
                blocks.append(cur)
                cur = []
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)
    for i, b in enumerate(blocks, 1):
        if len(b) != 2:
            raise ProvisionError("networks file: entry %d has %d line(s); expected a name line then a password "
                                 "line (\"-\" for an open network)" % (i, len(b)))
        w = {"ssid": b[0], "password": "" if b[1] == "-" else b[1]}
        if not devices.valid_wifi(w):
            raise ProvisionError("networks file: entry %d (%r) is not valid: name 1-32 bytes, password 8-64 "
                                 "characters or \"-\"" % (i, b[0]))
        if w["ssid"] in seen:
            raise ProvisionError("networks file: %r appears twice" % w["ssid"])
        seen.add(w["ssid"])
        nets.append(w)
    if not 1 <= len(nets) <= devices.MAX_NETWORKS:
        raise ProvisionError("networks file: %d networks; 1-%d fit on a board" % (len(nets), devices.MAX_NETWORKS))
    return nets


def load_networks(path):
    try:
        st = os.stat(path)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        raise ProvisionError("cannot read networks file %s: %s" % (path, e.strerror or e))
    except UnicodeDecodeError:
        raise ProvisionError("networks file %s is not UTF-8 text" % path)
    if st.st_mode & 0o077:
        print("WARNING: %s is readable by other users (chmod 600 it)" % path, file=sys.stderr)
    return parse_networks(text)
CONFIG_PATH = "/lumitron.json"              # the coordinator's config (scene selection, settings)
LEGACY_CONFIG_PATH = "/buddy_config.json"   # read by the coordinator when lumitron.json is missing
BACKUP_FILES = ("/device.json", "/local_secrets.py", "/slot.json", "/ota_key.json", CONFIG_PATH, LEGACY_CONFIG_PATH)
SECRET_BOARD_PATHS = ("/device.json", "/local_secrets.py")
ESPRESSIF_VID = 0x303A
MICROPYTHON_PID = 0x4001
FLASH_SETTLE_S = 2.0
HTTP_TIMEOUT_S = 15
FLASH_WAIT_S = 60.0
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_DEVICE_ID_CODE = "import binascii, machine\nprint(binascii.hexlify(machine.unique_id()).decode())\n"
_READ_B64_CODE = (
    "import binascii\n"
    "try:\n"
    "    with open(%r, 'rb') as f:\n"
    "        print(binascii.b2a_base64(f.read()).decode().strip())\n"
    "except OSError:\n"
    "    print('-')\n"
)


class ProvisionError(Exception):
    """Refused or failed provisioning step with a one-line user-facing reason."""


# --- lazy host imports (only where device.json or USB port enumeration is needed) ----------------
def _import_panel_usb():
    if HOST_SRC not in sys.path:
        sys.path.insert(0, HOST_SRC)
    from lumitron_host import panel_usb
    return panel_usb


def _import_panel_setup():
    if HOST_SRC not in sys.path:
        sys.path.insert(0, HOST_SRC)
    from lumitron_host import panel_setup
    return panel_setup


# --- Board I/O abstraction -----------------------------------------------------------------------
def _write_private(path, data):
    """Write bytes to path with mode 0600."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        fh = os.fdopen(fd, "wb")
    except BaseException:
        os.close(fd)
        raise
    with fh:
        fh.write(data)
    os.chmod(path, 0o600)


def _read_board_file(board, path):
    """Read raw bytes of a file on the board via board.exec, or None if absent."""
    out = board.exec(_READ_B64_CODE % path).strip()
    if not out or out == "-":
        return None
    line = "".join(out.splitlines()).strip()
    if line == "-":
        return None
    try:
        return base64.b64decode(line)
    except ValueError as e:
        raise ProvisionError("garbled base64 reading %s from board: %s" % (path, e)) from e


class Board:
    """All board I/O: ota_dev (mpremote) for bulk ops + panel_usb for device.json (never open at once)."""

    def __init__(self, port):
        self.port = port

    def _ota(self, fn, *args, secret_path=None, **kwargs):
        try:
            return fn(*args, **kwargs)
        except SystemExit as e:
            if secret_path is not None:
                raise ProvisionError("mpremote failed accessing %s on board" % secret_path) from None
            raise ProvisionError(str(e)) from e

    def listing(self):
        return self._ota(ota_dev.board_listing, self.port)

    def read_json(self, path):
        secret = path if path in SECRET_BOARD_PATHS else None
        return self._ota(ota_dev.read_board_json, self.port, path, secret_path=secret)

    def exec(self, code):
        secret = next((p for p in SECRET_BOARD_PATHS if p in code), None)
        return self._ota(ota_dev.board_exec, self.port, code, secret_path=secret)

    def install_slot(self, target, feed_bytes, files, trials, version=None):
        self._ota(ota_dev.install_slot, self.port, target, feed_bytes, files, trials, version=version)

    def put_bytes(self, path, data):
        secret = path if path in SECRET_BOARD_PATHS else None
        self._ota(ota_dev.put_board_bytes, self.port, path, data, secret_path=secret)

    def read_device_json(self):
        panel_usb = _import_panel_usb()
        panel = panel_usb.Panel.open(self.port)
        try:
            return panel.read_device_json()
        finally:
            panel.close()

    def write_device_json(self, obj):
        panel_usb = _import_panel_usb()
        panel = panel_usb.Panel.open(self.port)
        try:
            panel.write_device_json(obj)
        finally:
            panel.close()

    def device_id(self):
        out = self.exec(_DEVICE_ID_CODE).strip().splitlines()
        return out[-1].strip() if out else None

    def backup_to(self, dest_dir):
        listing = self.listing()
        os.makedirs(dest_dir, mode=0o700, exist_ok=True)
        os.chmod(dest_dir, 0o700)
        saved = []
        for path in BACKUP_FILES:
            info = listing.get(path)
            if info is None:
                continue
            data = _read_board_file(self, path)
            if data is None or (len(data), hashlib.sha256(data).hexdigest()) != info:
                raise ProvisionError("backup verification mismatch for %s" % path)
            _write_private(os.path.join(dest_dir, path.lstrip("/")), data)
            saved.append(path)
        return saved

    def reset(self):
        self._ota(ota_dev.mpremote, self.port, "reset")


# --- helpers -------------------------------------------------------------------------------------
def _default_version():
    """Read version from host/pyproject.toml normalized to X.Y.Z[-beta.N], fallback 0.1.0."""
    try:
        with open(os.path.join(REPO, "host", "pyproject.toml"), "rb") as fh:
            raw = tomllib.load(fh)["project"]["version"]
        m = re.fullmatch(r"(\d+\.\d+\.\d+)b(\d+)", raw)
        ver = ("%s-beta.%s" % (m.group(1), m.group(2))) if m else raw
        if om.version_key(ver) is not None:
            return ver
    except Exception:
        pass
    return "0.1.0"


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _manifest_comparable(m):
    if not isinstance(m, dict):
        return None
    return {k: v for k, v in m.items() if k not in ("created", "notes")}


def _mask_token(tok):
    if not isinstance(tok, str) or not tok:
        return "<none>"
    return "...%s" % tok[-4:] if len(tok) >= 4 else "<redacted>"


def _format_device_summary(dev):
    """Human-readable summary of device.json with all secrets masked (password never printed)."""
    parts = []
    for k in ("name", "profile", "channel", "auto_update"):
        if k in dev:
            parts.append("%s=%s" % (k, dev[k]))
    if isinstance(dev.get("power"), dict) and dev["power"]:
        parts.append("power={%s}" % ", ".join("%s: %s" % kv for kv in sorted(dev["power"].items())))
    if "feed_url" in dev:
        parts.append("feed=%s" % dev["feed_url"])
    if dev.get("dev_feed"):
        parts.append("dev_feed=true")
    elif "dev_feed" in dev:
        parts.append("dev_feed=false")
    if isinstance(dev.get("wifi"), dict):
        w = dev["wifi"]
        parts.append("wifi=%r(%s)" % (w.get("ssid", ""), "pw" if w.get("password") else "open"))
    if isinstance(dev.get("networks"), list):
        parts.append("networks=[%s]" % ", ".join(
            "%r(%s)" % (w.get("ssid", ""), "pw" if w.get("password") else "open")
            for w in dev["networks"] if isinstance(w, dict)))
    if isinstance(dev.get("tz"), dict):
        tz = dev["tz"]
        parts.append("tz=%s%s" % (tz.get("offset_hours"), "+dst" if tz.get("us_dst") else ""))
    if "control_token" in dev:
        parts.append("token=%s" % _mask_token(dev["control_token"]))
    return ", ".join(parts) if parts else "empty"


def parse_local_secrets(text):
    """Parse top-level literal assignments from local_secrets.py via ast (never exec)."""
    out = {}
    if not isinstance(text, str) or not text.strip():
        return out
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return out
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                val = ast.literal_eval(node.value)
            except (ValueError, TypeError):
                continue
            if isinstance(val, (str, int, float, bool)):
                out[node.targets[0].id] = val
    return out


def _migrate_local_secrets(base, text):
    """Populate missing wifi/tz/control_token in base from parsed local_secrets.py text."""
    ls = parse_local_secrets(text)
    if not ls:
        return []
    migrated = []
    if "wifi" not in base and isinstance(ls.get("WIFI_SSID"), str) and ls["WIFI_SSID"]:
        pw = ls.get("WIFI_PASS", "")
        cand = {"ssid": ls["WIFI_SSID"], "password": pw if isinstance(pw, str) else ""}
        if devices.valid_wifi(cand):
            base["wifi"] = cand
            migrated.append("wifi")
    if "tz" not in base and ("TIMEZONE_OFFSET_HOURS" in ls or "USE_US_DST" in ls):
        off = ls.get("TIMEZONE_OFFSET_HOURS")
        dst = ls.get("USE_US_DST", True)
        if off is not None:
            cand = {"offset_hours": off, "us_dst": dst}
            if devices.valid_tz(cand):
                base["tz"] = cand
                migrated.append("tz")
    if "control_token" not in base:
        tok = ls.get("CONTROL_TOKEN")
        if devices.valid_token(tok):
            base["control_token"] = tok
            migrated.append("control_token")
    return migrated


def _make_backup_dir(backup_root, device_id):
    os.makedirs(backup_root, mode=0o700, exist_ok=True)
    os.chmod(backup_root, 0o700)
    ts = time.strftime("%Y%m%d-%H%M%SZ", time.gmtime())
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", str(device_id or "unknown")) or "unknown"
    dest = os.path.join(backup_root, "%s-%s" % (ts, safe_id))
    os.makedirs(dest, mode=0o700, exist_ok=True)
    os.chmod(dest, 0o700)
    return dest


# --- esptool flash -------------------------------------------------------------------------------
def _find_esptool():
    for exe in ("esptool", "esptool.py"):
        found = shutil.which(exe)
        if found:
            return [found]
    if importlib.util.find_spec("esptool") is not None:
        return [sys.executable, "-m", "esptool"]
    raise ProvisionError("esptool not found in PATH or Python (pip install esptool)")


def _check_flash_bin(bin_path, allow_unpinned):
    if not bin_path:
        raise ProvisionError("--flash requires --bin PATH")
    if not os.path.isfile(bin_path):
        raise ProvisionError("firmware image not found: %s" % bin_path)
    actual = _file_sha256(bin_path)
    pinned = bundle.MICROPYTHON.get("sha256", "")
    if pinned == "unpinned":
        if not allow_unpinned:
            raise ProvisionError(
                'bundle.MICROPYTHON["sha256"] is "unpinned" (bin sha256: %s); '
                "pin it in firmware/tools/bundle.py or pass --allow-unpinned" % actual
            )
        print("note: bundle.MICROPYTHON['sha256'] is unpinned; pin this sha256: %s" % actual)
    elif actual != pinned:
        raise ProvisionError("bin sha256 mismatch: expected %s, got %s" % (pinned, actual))
    return actual


def _wait_for_espressif_port(timeout_s=FLASH_WAIT_S, find_ports_fn=None, sleep_fn=time.sleep,
                             monotonic_fn=time.monotonic, settle_s=FLASH_SETTLE_S):
    if find_ports_fn is None:
        panel_usb = _import_panel_usb()
        find_ports_fn = panel_usb.find_ports
    deadline = monotonic_fn() + timeout_s
    if settle_s > 0:
        sleep_fn(settle_s)
    while True:
        ports = [
            p for p in find_ports_fn()
            if getattr(p, "vid", None) == ESPRESSIF_VID and getattr(p, "pid", None) == MICROPYTHON_PID
        ]
        if ports:
            return ports[0].device
        if monotonic_fn() >= deadline:
            return None
        sleep_fn(1.0)


def _run_flash(port, bin_path, esptool_cmd=None, run_cmd=subprocess.run,
               find_ports_fn=None, sleep_fn=time.sleep, monotonic_fn=time.monotonic):
    tool = esptool_cmd if esptool_cmd is not None else _find_esptool()
    for step_name, step_args in (
        ("erase_flash", ["--chip", "esp32s3", "--port", port, "--after", "no_reset", "erase_flash"]),
        ("write_flash", ["--chip", "esp32s3", "--port", port, "write_flash", "0x0", bin_path]),
    ):
        r = run_cmd(tool + step_args, check=False)
        if getattr(r, "returncode", 1) != 0:
            raise ProvisionError(
                "esptool %s failed (hold BOOT and tap RESET to enter ROM download mode)" % step_name
            )
    new_port = _wait_for_espressif_port(
        timeout_s=FLASH_WAIT_S, find_ports_fn=find_ports_fn, sleep_fn=sleep_fn, monotonic_fn=monotonic_fn
    )
    if new_port is None:
        raise ProvisionError(
            "no MicroPython USB port (303a:4001) appeared within %d s after flash; "
            "tap RESET on the board and re-run without --flash"
            % int(FLASH_WAIT_S)
        )
    return new_port


# --- release feed download -----------------------------------------------------------------------
def _http_get(url, max_bytes, urlopen=urllib.request.urlopen):
    req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
    try:
        with urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise ProvisionError("HTTP %s fetching %s" % (status, url))
            data = resp.read(max_bytes + 1)
    except ProvisionError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise ProvisionError("failed to fetch %s: %s" % (url, e)) from e
    if len(data) > max_bytes:
        raise ProvisionError("%s exceeds %d byte cap" % (url, max_bytes))
    return data


def fetch_release_feed(url, channel, urlopen=urllib.request.urlopen):
    """Fetch and verify <url>/<channel>/firmware.json + files with bundle.RELEASE_PUBLIC_KEY."""
    pub_hex = bundle.RELEASE_PUBLIC_KEY
    if not pub_hex or not HEX64_RE.fullmatch(pub_hex):
        raise ProvisionError("bundle.RELEASE_PUBLIC_KEY is empty or invalid: set the release public key first")
    pub = bytes.fromhex(pub_hex)
    base = url.rstrip("/") + "/" + channel
    feed_url = base + "/firmware.json"
    feed_bytes = _http_get(feed_url, om.MAX_FEED_BYTES, urlopen=urlopen)
    try:
        manifest = om.parse_feed(feed_bytes, pub)
    except ValueError as e:
        raise ProvisionError("release feed verification failed: %s" % e) from e
    if manifest.get("channel") != channel:
        raise ProvisionError("release feed channel %r does not match requested %r" % (manifest.get("channel"), channel))
    files = {}
    files_base = manifest["files_base"]
    for entry in manifest["files"]:
        path = entry["path"]
        size = entry["size"]
        want_sha = entry["sha256"]
        data = _http_get("%s/%s%s" % (base, files_base, path), size, urlopen=urlopen)
        if len(data) != size:
            raise ProvisionError("size mismatch for %s: expected %d, got %d" % (path, size, len(data)))
        got_sha = hashlib.sha256(data).hexdigest()
        if got_sha != want_sha:
            raise ProvisionError("sha256 mismatch for %s" % path)
        files[path] = data
    key_bytes = json.dumps({"ed25519": pub_hex, "name": "release"}).encode("utf-8")
    return manifest, feed_bytes, files, key_bytes


# --- core provisioning flow ----------------------------------------------------------------------
def _ordered_frozen_files():
    """Return bundle.FROZEN_FILES with main.py guaranteed last."""
    other = [(s, d) for s, d in bundle.FROZEN_FILES if d != "main.py"]
    last = [(s, d) for s, d in bundle.FROZEN_FILES if d == "main.py"]
    return other + last


def _load_backup_file(backup_dir, name):
    p = os.path.join(backup_dir, name)
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as fh:
        return fh.read()


def _parse_device_json_bytes(raw, source, allow_reset):
    if raw is None:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        if allow_reset:
            return None
        raise ProvisionError("%s is not valid JSON (fix it or pass --reset): %s" % (source, e)) from e
    if not isinstance(obj, dict):
        if allow_reset:
            return None
        raise ProvisionError("%s is not a JSON object (fix it or pass --reset)" % source)
    return obj


def _call_check_board(board, m, feed_bytes, files, wiped_bytes):
    try:
        ota_dev.check_board(board.port, m, feed_bytes, files, wiped_bytes, exec_fn=board.exec)
    except SystemExit as e:
        raise ProvisionError(str(e)) from e


def provision(
    args,
    *,
    board=None,
    backup_root=BACKUP_DIR,
    urlopen=urllib.request.urlopen,
    build_fn=None,
    seed_fn=None,
    getpass_fn=getpass.getpass,
    networks_file=NETWORKS_FILE,
    input_fn=input,
    run_cmd=subprocess.run,
    esptool_cmd=None,
    find_ports_fn=None,
    sleep_fn=time.sleep,
    monotonic_fn=time.monotonic,
):
    """Run provisioning. Raises ProvisionError on any refusal or failure."""
    # 1. Validate flags before touching hardware or network.
    if args.bin and not args.flash:
        raise ProvisionError("--bin requires --flash")
    if args.name is not None and not devices._valid_device_value("name", args.name):
        raise ProvisionError("--name must be a non-empty string")
    if args.sense_pin is not None and _sense_pin(args.sense_pin) is False:
        raise ProvisionError("--sense-pin must be a GPIO number (0..48) or 'none'")
    if args.usb_ma is not None and not 100 <= args.usb_ma <= 3000:
        raise ProvisionError("--usb-ma must be 100..3000 (total mA the USB port may supply)")
    if args.main_ma is not None and not 500 <= args.main_ma <= 20000:
        raise ProvisionError("--main-ma must be 500..20000 (total mA the main 5V supply may deliver)")
    if args.profile is not None and args.profile not in devices.PANEL_PROFILES:
        raise ProvisionError("unknown --profile %r (valid: %s)" % (args.profile, ", ".join(sorted(devices.PANEL_PROFILES))))
    if args.feed is not None and not devices._valid_device_value("feed_url", args.feed):
        raise ProvisionError("--feed must start with http:// or https:// (<= 200 chars)")
    if args.release_feed is not None and not args.release_feed.startswith(("https://", "http://")):
        raise ProvisionError("--release-feed must start with https:// or http://")
    if args.version is not None and om.version_key(args.version) is None:
        raise ProvisionError("bad --version %r (expected X.Y.Z or X.Y.Z-beta.N)" % args.version)
    scene = getattr(args, "scene", None)
    if scene is not None and scene not in _selectable_scenes():
        raise ProvisionError("unknown --scene %r (valid: %s)" % (scene, ", ".join(_selectable_scenes())))

    bin_sha = _check_flash_bin(args.bin, args.allow_unpinned) if args.flash else None

    if board is None:
        board = Board(args.port)

    # 2. Backup first (skipped only in --dry-run) + optional --flash.
    backup_dev = None
    backup_ls = None
    backup_cfg, backup_cfg_src = None, None   # the coordinator config the flash will erase (for --scene)
    flashed = False
    entered_repl = False

    if args.dry_run:
        print("[dry-run] no backup, flash, or writes will be performed")

    if args.flash:
        if args.dry_run:
            # Verify REPL answers (for pre-flash backup check) unless --blank-board.
            pre_listing = None
            try:
                pre_listing = board.listing()
                entered_repl = True
            except (Exception, SystemExit) as e:
                if not args.blank_board:
                    raise ProvisionError(
                        "REPL backup check failed before --flash (%s); pass --blank-board for an unformatted board" % e
                    ) from e
            if pre_listing is not None:
                try:
                    backup_dev = board.read_device_json()
                except Exception as e:
                    if not args.reset:
                        raise ProvisionError("existing device.json is unreadable (%s); pass --reset" % e) from e
                    backup_dev = None
                if "/local_secrets.py" in pre_listing and pre_listing["/local_secrets.py"] is not None:
                    raw_ls = _read_board_file(board, "/local_secrets.py")
                    backup_ls = raw_ls.decode("utf-8", "replace") if raw_ls is not None else None
                if scene is not None and not args.reset:
                    backup_cfg, backup_cfg_src = _read_board_config(board, pre_listing)
            print("  skip   backup (--dry-run)")
            print("  flash  %s <- %s (sha256 %s...)" % (board.port, args.bin, bin_sha[:12]))
        else:
            backup_ok = False
            dest = None
            try:
                dev_id = board.device_id() or "unknown"
                dest = _make_backup_dir(backup_root, dev_id)
                saved = board.backup_to(dest)
                entered_repl = True
                backup_ok = True
                print("backup -> %s (%d file(s))" % (dest, len(saved)))
            except (Exception, SystemExit) as e:
                if not args.blank_board:
                    raise ProvisionError(
                        "REPL backup failed before --flash (%s); pass --blank-board for an unformatted board" % e
                    ) from e
                print("  skip   backup (--blank-board)")

            if backup_ok:
                backup_dev = _parse_device_json_bytes(
                    _load_backup_file(dest, "device.json"), "backed-up device.json", args.reset
                )
                raw_ls = _load_backup_file(dest, "local_secrets.py")
                backup_ls = raw_ls.decode("utf-8", "replace") if raw_ls is not None else None
                if scene is not None and not args.reset:
                    for path in (CONFIG_PATH, LEGACY_CONFIG_PATH):
                        raw_cfg = _load_backup_file(dest, path.lstrip("/"))
                        if raw_cfg is not None:
                            backup_cfg, backup_cfg_src = _parse_config_bytes(raw_cfg), path
                            break

            if not backup_ok and not args.blank_board:
                raise ProvisionError("REPL backup failed before --flash; pass --blank-board for an unformatted board")

            if not args.yes:
                try:
                    reply = input_fn("erase and flash %s with %s? type yes: " % (board.port, args.bin))
                except EOFError:
                    reply = ""
                if reply.strip() != "yes":
                    raise ProvisionError("flash aborted (confirmation was not 'yes')")

            print("  flash  %s <- %s (sha256 %s...)" % (board.port, args.bin, bin_sha[:12]))
            new_port = _run_flash(
                board.port,
                args.bin,
                esptool_cmd=esptool_cmd,
                run_cmd=run_cmd,
                find_ports_fn=find_ports_fn,
                sleep_fn=sleep_fn,
                monotonic_fn=monotonic_fn,
            )
            if new_port != board.port:
                print("  port   re-enumerated on %s" % new_port)
                board.port = new_port
            flashed = True
    else:
        if args.dry_run:
            print("  skip   backup (--dry-run)")
        else:
            try:
                dev_id = board.device_id() or "unknown"
                dest = _make_backup_dir(backup_root, dev_id)
                saved = board.backup_to(dest)
                entered_repl = True
            except ProvisionError:
                raise
            except (Exception, SystemExit) as e:
                raise ProvisionError("backup failed: %s" % e) from e
            print("backup -> %s (%d file(s))" % (dest, len(saved)))

    # 3. Read current board state (after flash if flashed; simulated empty if --flash --dry-run).
    if args.flash and args.dry_run:
        listing = {}
        slot_state = None
        old_key = None
        existing_on_board = None
    else:
        try:
            listing = board.listing()
            entered_repl = True
            slot_state = board.read_json("/slot.json")
            old_key = board.read_json("/ota_key.json")
        except ProvisionError:
            raise
        except (Exception, SystemExit) as e:
            raise ProvisionError("failed reading board state: %s" % e) from e
        if flashed:
            existing_on_board = None
        else:
            try:
                existing_on_board = board.read_device_json()
            except Exception as e:
                if args.reset:
                    existing_on_board = None
                else:
                    raise ProvisionError("device.json on board is unreadable (%s); pass --reset to overwrite" % e) from e

    # Determine bundle channel (CLI flag > existing device.json > stable).
    ref_dev = backup_dev if args.flash else existing_on_board
    ref_channel = ref_dev.get("channel") if isinstance(ref_dev, dict) else None
    bundle_channel = args.channel or (ref_channel if ref_channel in ("stable", "beta") else "stable")

    # The running slot's manifest: the dev build reuses its version (identical files then skip), and nothing
    # installs a lower version than it unless asked (the updater never downgrades; neither should USB by accident).
    active = slot_state.get("active") if isinstance(slot_state, dict) and slot_state.get("active") in ("a", "b") else None
    cur_env = board.read_json("/slot_%s/manifest.json" % active) if active else None
    cur_m = cur_env.get("manifest") if isinstance(cur_env, dict) else None
    cur_version = cur_m.get("version") if isinstance(cur_m, dict) else None

    # 4. Prepare bundle (dev build or verified --release-feed).
    if args.release_feed:
        m, feed_bytes, files, ota_key_bytes = fetch_release_feed(args.release_feed, bundle_channel, urlopen=urlopen)
        if args.version is not None and m["version"] != args.version:
            raise ProvisionError("release feed version %s does not match --version %s" % (m["version"], args.version))
        key_name = "release"
    else:
        print("WARNING: using dev signing key -- a gifted panel needs --release-feed (release key)")
        version = args.version or (cur_version if om.version_key(cur_version) is not None else _default_version())
        _seed_fn = seed_fn or ota_dev.load_seed
        _build_fn = build_fn or ota_dev.build
        try:
            seed = _seed_fn()
            with tempfile.TemporaryDirectory(prefix="lumitron_prov_") as tmp:
                m, feed_bytes, files = _build_fn(version, bundle_channel, out_dir=tmp, seed=seed)
        except SystemExit as e:
            raise ProvisionError(str(e)) from e
        ota_key_bytes = ota_dev.key_json(seed)
        key_name = "dev"
    if scene is not None:
        # The bundle being installed must have the scene (a release may predate one in this checkout)
        import scenes
        mod = scenes.SCENES[scene].get("module")
        if mod and mod != "scenes" and not any(p.rsplit("/", 1)[-1].split(".")[0] == mod for p in files):
            raise ProvisionError("--scene %s: the %s bundle has no %s module (scene added after that release?)"
                                 % (scene, m["version"], mod))

    wrote_any = flashed
    written_files = {}

    # 5. Slots.
    new_key = json.loads(ota_key_bytes.decode("utf-8"))
    old_key_name = old_key.get("name") if isinstance(old_key, dict) else None
    if (cur_version and om.version_key(cur_version) is not None and not getattr(args, "allow_downgrade", False)
            and om.version_key(m["version"]) < om.version_key(cur_version)):
        raise ProvisionError("the panel runs %s; refusing to install the older %s (pass --allow-downgrade)"
                             % (cur_version, m["version"]))
    if active is None:
        slot_action = "write"
        target = "a"
        trials = None
        slot_reason = "%s (%d files, committed)" % (m["version"], len(files))
    else:
        key_changed = old_key != new_key
        if _manifest_comparable(cur_m) == _manifest_comparable(m) and not key_changed:
            slot_action = "skip"
            target = active
            trials = None
            slot_reason = "manifest %s unchanged" % m["version"]
        else:
            slot_action = "write"
            target = "b" if active == "a" else "a"
            trials = None if (args.commit or key_changed) else 3
            mode = "committed" if trials is None else "trials=%d" % trials
            if key_changed:
                mode += ", key %s->%s" % (old_key_name or "none", key_name)
            slot_reason = "%s (%d files, %s)" % (m["version"], len(files), mode)

    if slot_action == "write":
        if not (args.flash and args.dry_run):
            _call_check_board(board, m, feed_bytes, files, ota_dev._slot_bytes(listing, target))
        print("  write  slot_%s (%s)" % (target, slot_reason))
        if not args.dry_run:
            board.install_slot(target, feed_bytes, files, trials=trials, version=m["version"])
            wrote_any = True
    else:
        print("  skip   slot_%s (%s)" % (target, slot_reason))

    # 6. Frozen layer + ota_key.json (only when sha256 differs; main.py last).
    root_items = [("/ota_key.json", ota_key_bytes, "key=%s" % key_name)]
    for src, dst in _ordered_frozen_files():
        with open(os.path.join(FIRMWARE, src), "rb") as fh:
            root_items.append(("/" + dst, fh.read(), src))

    for board_path, data, label in root_items:
        want = (len(data), hashlib.sha256(data).hexdigest())
        if listing.get(board_path) == want:
            print("  skip   %s (unchanged)" % board_path)
        else:
            why = "changed" if listing.get(board_path) is not None else "new"
            print("  write  %s (%s, %s)" % (board_path, why, label))
            if not args.dry_run:
                board.put_bytes(board_path, data)
                wrote_any = True
                written_files[board_path] = want

    # 7. device.json (base, local_secrets migration via ast, flag merges, panel_setup.merge_device_json).
    ps = _import_panel_setup()
    if args.reset:
        base = {}
    elif args.flash:
        base = dict(backup_dev or {})
    else:
        base = dict(existing_on_board or {})

    if not args.reset and any(k not in base for k in ("wifi", "tz", "control_token")):
        ls_text = None
        if args.flash:
            ls_text = backup_ls
        elif listing.get("/local_secrets.py") is not None:
            raw_ls = _read_board_file(board, "/local_secrets.py")
            ls_text = raw_ls.decode("utf-8", "replace") if raw_ls is not None else None
        if ls_text:
            migrated = _migrate_local_secrets(base, ls_text)
            if migrated:
                print("  note   migrating %s from local_secrets.py into device.json" % ", ".join(migrated))

    dev = dict(base)
    if args.name is not None:
        dev["name"] = args.name
    if args.profile is not None:
        dev["profile"] = args.profile
    if (args.sense_pin is not None or args.usb_ma is not None or args.main_ma is not None
            or args.rail_default is not None):
        power = dict(dev.get("power") or {})
        if args.sense_pin is not None:
            pin = _sense_pin(args.sense_pin)
            if pin is None:
                power.pop("sense_pin", None)
            else:
                power["sense_pin"] = pin
        if args.usb_ma is not None:
            floor = _min_usb_ma(dev.get("profile"))
            if args.usb_ma < floor:
                raise ProvisionError("--usb-ma %d is too low for a %s panel: its LEDs idle and the ESP32 need ~%d mA, "
                                     "so every frame would blank (use >= %d, e.g. 650)"
                                     % (args.usb_ma, dev.get("profile") or "21x32", floor - 50, floor))
            power["usb_total_ma"] = args.usb_ma
        if args.main_ma is not None:
            power["main_total_ma"] = args.main_ma
        if args.rail_default is not None:
            power["rail_default"] = args.rail_default
        if power:
            dev["power"] = power
        else:
            dev.pop("power", None)
    if args.channel is not None:
        dev["channel"] = args.channel
    if args.auto is not None:
        dev["auto_update"] = args.auto
    if args.feed is not None:
        dev["feed_url"] = args.feed.rstrip("/")
        dev["dev_feed"] = args.feed.startswith("http://")
    elif args.release_feed is not None:
        dev.pop("feed_url", None)
        dev["dev_feed"] = False

    nets_path = args.networks or (networks_file if not args.keep_wifi and os.path.exists(networks_file) else None)
    if nets_path:
        dev["networks"] = load_networks(nets_path)

    ssid = None
    password = None
    force_write_dev = False
    if args.ssid is not None:
        if args.dry_run:
            why = ps.check_wifi(args.ssid, "")
            if why:
                raise ProvisionError(why)
            ssid = args.ssid
            password = ""
            force_write_dev = True
        else:
            password = getpass_fn("Password for %r (Enter for open network): " % args.ssid)
            why = ps.check_wifi(args.ssid, password)
            if why:
                raise ProvisionError(why)
            ssid = args.ssid

    ex_tz = dev.get("tz") if devices.valid_tz(dev.get("tz")) else None
    if args.tz_offset is not None or args.us_dst is not None:
        def_off, def_dst = (ex_tz["offset_hours"], ex_tz["us_dst"]) if ex_tz else ps.default_tz()
        off = args.tz_offset if args.tz_offset is not None else def_off
        dst = args.us_dst if args.us_dst is not None else def_dst
        why = ps.check_tz(off, dst)
        if why:
            raise ProvisionError(why)
        tz = (off, dst)
    elif ex_tz is not None:
        tz = None
    else:
        tz = ps.default_tz()

    new_dev, _token = ps.merge_device_json(dev, ssid, password, tz)
    board_dev = None if args.flash else existing_on_board
    dev_changed = force_write_dev or (board_dev != new_dev)

    summary = _format_device_summary(new_dev)
    if dev_changed:
        print("  write  /device.json (%s)" % summary)
        if not args.dry_run:
            board.write_device_json(new_dev)
            wrote_any = True
    else:
        print("  skip   /device.json (unchanged, %s)" % summary)

    # 7b. --scene: the selected scene in the coordinator's config, every other key kept.
    if scene is not None:
        if args.reset:
            base_cfg, cfg_src = None, None    # --reset: a fresh config too
        elif args.flash:
            base_cfg, cfg_src = backup_cfg, backup_cfg_src   # read before the flash erased it
        else:
            base_cfg, cfg_src = _read_board_config(board, listing)
        new_cfg = _with_scene(base_cfg, scene)
        on_board = None
        if not args.flash and listing.get(CONFIG_PATH) is not None:
            on_board = base_cfg if cfg_src == CONFIG_PATH else _parse_config_bytes(_read_board_file(board, CONFIG_PATH))
        if on_board == new_cfg:
            print("  skip   %s (unchanged, scene=%s)" % (CONFIG_PATH, scene))
        else:
            data = json.dumps(new_cfg, separators=(",", ":")).encode("utf-8")
            kept = sorted(k for k in new_cfg if k != "selection")
            note = "scene=%s" % scene + (", keeps %s" % ", ".join(kept) if kept else "")
            if cfg_src == LEGACY_CONFIG_PATH:
                note += ", from %s" % LEGACY_CONFIG_PATH
            if args.flash and cfg_src:
                note += ", restored after the flash"
            print("  write  %s (%s)" % (CONFIG_PATH, note))
            if not args.dry_run:
                board.put_bytes(CONFIG_PATH, data)
                wrote_any = True
                written_files[CONFIG_PATH] = (len(data), hashlib.sha256(data).hexdigest())

    # 8. Verify & reset.
    if not args.dry_run and wrote_any:
        after = board.listing()
        for path, want in written_files.items():
            if after.get(path) != want:
                raise ProvisionError("post-write verification mismatch for %s" % path)
        if slot_action == "write":
            mf_path = "/slot_%s/manifest.json" % target
            want_mf = (len(feed_bytes), hashlib.sha256(feed_bytes).hexdigest())
            if after.get(mf_path) != want_mf:
                raise ProvisionError("post-write verification mismatch for %s" % mf_path)
            st = board.read_json("/slot.json")
            if not isinstance(st, dict) or st.get("active") != target:
                raise ProvisionError("slot.json does not point at slot_%s: %s" % (target, st))
        board.reset()
        print("done (panel reset)")
    elif args.dry_run:
        if entered_repl:
            board.reset()
        print("dry-run complete (no changes made)")
    else:
        if entered_repl:
            board.reset()
        print("done (all steps skipped)")
    return 0


def _selectable_scenes():
    """Scenes a selection may name (as lumitron_coord._selectable: registered, not a hidden notify scene)."""
    import scenes
    return sorted(n for n, reg in scenes.SCENES.items() if reg.get("kind") != "notify")


def _parse_config_bytes(raw):
    """A config file's bytes -> dict, or None when missing or not a JSON object (the coordinator ignores those too)."""
    if raw is None:
        return None
    try:
        obj = json.loads(raw.decode("utf-8"))
    except ValueError:
        print("  note   existing config is not valid JSON; starting a new one")
        return None
    return obj if isinstance(obj, dict) else None


def _read_board_config(board, listing):
    """(config dict or None, path it came from): lumitron.json, else the legacy file the coordinator would read."""
    for path in (CONFIG_PATH, LEGACY_CONFIG_PATH):
        if listing.get(path) is not None:
            return _parse_config_bytes(_read_board_file(board, path)), path
    return None, None


def _with_scene(cfg, scene):
    """cfg with selection.scene = scene; the rest of the selection (overlays) and config is kept."""
    new_cfg = dict(cfg or {})
    sel = new_cfg.get("selection")
    sel = dict(sel) if isinstance(sel, dict) else {}
    sel["scene"] = scene
    new_cfg["selection"] = sel
    return new_cfg


def _min_usb_ma(profile):
    """USB budget floor: LED idle draw (0.6 mA x every LED incl. the sacrificial row) + ESP32 (120) + 50 margin."""
    p = devices.PANEL_PROFILES.get(profile or "21x32") or devices.PANEL_PROFILES["21x32"]
    return int(p["cols"] * p["leds_per_col"] * 0.6 + 120) + 50


def _sense_pin(text):
    """--sense-pin value: GPIO int, None for 'none', or False when invalid."""
    if str(text).strip().lower() == "none":
        return None
    try:
        pin = int(text)
    except (TypeError, ValueError):
        return False
    return pin if 0 <= pin <= 48 else False


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", required=True, help="Serial port (e.g. /dev/ttyACM0, COM5)")
    ap.add_argument("--flash", action="store_true", help="Erase flash and write MicroPython --bin before provisioning")
    ap.add_argument("--bin", help="MicroPython ESP32_GENERIC_S3 .bin image (with --flash)")
    ap.add_argument("--allow-unpinned", action="store_true",
                    help="Allow --flash while bundle.MICROPYTHON['sha256'] is 'unpinned'")
    ap.add_argument("--blank-board", action="store_true",
                    help="Allow --flash without a pre-flash REPL backup (unformatted board)")
    ap.add_argument("--yes", action="store_true", help="Skip interactive confirmation for --flash")
    ap.add_argument("--dry-run", action="store_true", help="Read-only: print the plan without writing or flashing")
    ap.add_argument("--reset", action="store_true", help="Start device.json from {} instead of keeping existing keys")
    ap.add_argument("--channel", choices=("stable", "beta"), default=None, help="Update channel")
    ap.add_argument("--auto", choices=("auto", "notify", "off"), default=None, help="Automatic update mode")
    feed_grp = ap.add_mutually_exclusive_group()
    feed_grp.add_argument("--feed", help="Custom/dev update feed URL (sets feed_url + dev_feed)")
    feed_grp.add_argument("--release-feed", help="Signed release feed base URL (verifies with RELEASE_PUBLIC_KEY)")
    ap.add_argument("--name", help="Panel name in device.json")
    ap.add_argument("--sense-pin", metavar="GPIO|none",
                    help="Main +5V (Molex) sense pin for USB fallback boards, e.g. 4; 'none' removes it")
    ap.add_argument("--usb-ma", type=int, metavar="MA",
                    help="Total current the USB port may supply on fallback (default 900; USB 2 = 500)")
    ap.add_argument("--main-ma", type=int, metavar="MA",
                    help="Total current the main 5V supply may deliver (default 2500)")
    ap.add_argument("--rail-default", choices=("main", "usb"),
                    help="Rail assumed at boot without a sense pin (firmware default: usb; 'main' for a board on "
                         "its own supply)")
    ap.add_argument("--profile", help="Panel profile (%s)" % ", ".join(sorted(devices.PANEL_PROFILES)))
    ap.add_argument("--scene", help="Scene the panel plays (selection in /lumitron.json; other settings kept), "
                                   "e.g. wordmark")
    wifi_grp = ap.add_mutually_exclusive_group()
    wifi_grp.add_argument("--ssid", help="Wi-Fi SSID (password prompted via getpass)")
    wifi_grp.add_argument("--keep-wifi", action="store_true",
                          help="Keep existing Wi-Fi credentials (and don't read %s)" % NETWORKS_FILE)
    ap.add_argument("--networks", metavar="FILE",
                   help="Known Wi-Fi networks for the board to join whichever is in range: name line, password "
                        "line ('-' = open), blank line between (default: %s when it exists)" % NETWORKS_FILE)
    ap.add_argument("--tz-offset", type=float, default=None, help="Standard-time UTC offset in hours (e.g. -6)")
    dst_grp = ap.add_mutually_exclusive_group()
    dst_grp.add_argument("--us-dst", dest="us_dst", action="store_true", default=None, help="Enable US DST")
    dst_grp.add_argument("--no-us-dst", dest="us_dst", action="store_false", help="Disable US DST")
    ap.add_argument("--version", default=None, help="Bundle version X.Y.Z[-beta.N] (dev build default: pyproject)")
    ap.add_argument("--allow-downgrade", action="store_true", help="Install a version older than the running one")
    ap.add_argument("--commit", action="store_true", help="Commit the installed slot immediately (trials_left=None)")
    return ap


def main(argv=None, **kwargs):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return provision(args, **kwargs)
    except ProvisionError as e:
        sys.stdout.flush()  # keep the plan lines before the reason
        print("Error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
