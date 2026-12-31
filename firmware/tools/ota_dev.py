#!/usr/bin/env python3
"""
tools/ota_dev.py -- OTA dev tool: a throwaway signing key, signed test bundles, a local http feed, and USB
migration of a board to the slot layout (protocol/OTA.md section 12).

  python3 tools/ota_dev.py keygen                       # dev key in ~/.config/lumitron/ota_dev_key (never committed)
  python3 tools/ota_dev.py build --version 0.4.1 [--channel beta] [--crash|--hang] [--bad-sig] [--bad-hash] [--mpy N]
  python3 tools/ota_dev.py serve [--port 8765]          # serves build/ota_feed/ over plain http (dev_feed panels)
  python3 tools/ota_dev.py backup --port /dev/ttyACM0 --dest DIR
  python3 tools/ota_dev.py restore --port /dev/ttyACM0 --src DIR [--wipe]   # put a backup back (--wipe: delete the rest)
  python3 tools/ota_dev.py migrate --port /dev/ttyACM0 --feed http://<pc-ip>:8765 --version 0.4.0 [--channel beta]
  python3 tools/ota_dev.py usb-install --port /dev/ttyACM0 --version 0.4.0   # current build into the spare slot (trial)
  python3 tools/ota_dev.py status --port /dev/ttyACM0
  python3 tools/ota_dev.py clean-root --port /dev/ttyACM0 [--yes]           # delete pre-OTA app files at the root

The dev key is a DEV key: a panel carrying it trusts anything signed on this PC. The release pipeline uses
its own key (never this one). Nothing this tool writes goes into the repo (build/ is gitignored).
"""

import argparse
import hashlib
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

TOOLS = os.path.dirname(os.path.abspath(__file__))
FIRMWARE = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)

import bundle  # noqa: E402
import ota_manifest as om  # noqa: E402

KEY_PATH = os.path.expanduser("~/.config/lumitron/ota_dev_key")
FEED_DIR = os.path.join(FIRMWARE, "build", "ota_feed")
# Frozen layer: (repo file, board path). Installed over USB only, never part of a slot.
FROZEN = [("slotboot.py", "slotboot.py"), ("boot.py", "boot.py"), ("slot_main.py", "main.py")]
KEEP_AT_ROOT = {"boot.py", "main.py", "slotboot.py", "ota_key.json", "slot.json", "device.json",
                "local_secrets.py", "lumitron.json", "buddy_config.json", "slot_a", "slot_b"}


# --- key --------------------------------------------------------------------------------------
def load_seed(create=False):
    if os.path.exists(KEY_PATH):
        with open(KEY_PATH) as f:
            seed = bytes.fromhex(f.read().strip())
        if len(seed) != 32:
            sys.exit("bad dev key in %s" % KEY_PATH)
        return seed
    if not create:
        sys.exit("no dev key: run `ota_dev.py keygen` first")
    os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
    seed = os.urandom(32)
    fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(seed.hex() + "\n")
    return seed


def cmd_keygen(args):
    existed = os.path.exists(KEY_PATH)
    seed = load_seed(create=True)
    print("%s dev key %s" % ("existing" if existed else "new", KEY_PATH))
    print("public key:", om.public_key(seed).hex())


def key_json(seed):
    return json.dumps({"ed25519": om.public_key(seed).hex(), "name": "dev"}).encode()


# --- build --------------------------------------------------------------------------------------
def _tool(name, module, hint):
    exe = shutil.which(name)
    if exe:
        return [exe]
    try:
        __import__(module)
        return [sys.executable, "-m", module]
    except ImportError:
        sys.exit("%s not found (%s)" % (name, hint))


def _mpy_cross():
    return _tool("mpy-cross", "mpy_cross", "pip install 'mpy-cross==1.29.*'")


def compile_bundle(crash=None):
    """{slot path: .mpy bytes} for bundle.OTA_MODULES. crash='crash'|'hang' replaces the entry module."""
    cross = _mpy_cross()
    out = {}
    with tempfile.TemporaryDirectory(prefix="lumitron_ota_") as tmp:
        for f in bundle.OTA_MODULES:
            src = os.path.join(FIRMWARE, f)
            if crash and f == bundle.OTA_ENTRY + ".py":
                src = os.path.join(tmp, f)
                body = ("def main():\n    raise RuntimeError('ota_dev --crash: deliberate bad update')\n"
                        if crash == "crash" else
                        "def main():\n    print('ota_dev --hang: spinning without feeding the watchdog')\n"
                        "    while True:\n        pass\n")
                with open(src, "w") as fh:
                    fh.write(body)
            dst = os.path.join(tmp, f[:-3] + ".mpy")
            subprocess.run(cross + ["-march=xtensawin", "-s", f, "-o", dst, src], check=True)
            with open(dst, "rb") as fh:
                out[f[:-3] + ".mpy"] = fh.read()
    return out


def build(version, channel, crash=None, bad_sig=False, bad_hash=False, mpy=None, out_dir=FEED_DIR, seed=None):
    seed = seed or load_seed()
    files = compile_bundle(crash)
    mp = dict(bundle.MICROPYTHON)
    m = om.build_manifest(files, version=version, channel=channel, proto=bundle.PROTO,
                          mpy=mp["mpy"] if mpy is None else mpy,
                          micropython={"version": mp["version"], "build": mp["build"], "sha256": mp["sha256"]},
                          entry=bundle.OTA_ENTRY, created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          notes="dev build" + (" (%s)" % crash if crash else ""))
    feed = om.signed_feed(m, seed)
    if bad_sig:
        i = feed.rfind(b',"sig":"') + 9
        feed = feed[:i] + (b"0" if feed[i:i + 1] != b"0" else b"1") + feed[i + 1:]
    chan = os.path.join(out_dir, channel)
    fw = os.path.join(chan, m["files_base"])
    os.makedirs(fw, exist_ok=True)
    for p, data in files.items():
        if bad_hash and p == bundle.OTA_ENTRY + ".mpy":
            data = data[:-1] + bytes([data[-1] ^ 0xFF])
        with open(os.path.join(fw, p), "wb") as fh:
            fh.write(data)
    with open(os.path.join(chan, "firmware.json"), "wb") as fh:
        fh.write(feed)
    return m, feed, files


def cmd_build(args):
    crash = "crash" if args.crash else ("hang" if args.hang else None)
    m, feed, files = build(args.version, args.channel, crash, args.bad_sig, args.bad_hash, args.mpy)
    print("built %s (%s): %d files, %d B, manifest %d B -> %s" % (
        m["version"], m["channel"], len(files), sum(len(v) for v in files.values()), len(feed),
        os.path.join(FEED_DIR, m["channel"], "firmware.json")))
    for tag, on in (("crash", args.crash), ("hang", args.hang), ("bad signature", args.bad_sig),
                    ("bad file hash", args.bad_hash), ("mpy %s" % args.mpy, args.mpy is not None)):
        if on:
            print("  fault injected:", tag)


# --- serve --------------------------------------------------------------------------------------
def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # no packet sent: picks the outgoing interface
        return s.getsockname()[0]
    finally:
        s.close()


def cmd_serve(args):
    os.makedirs(FEED_DIR, exist_ok=True)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=FEED_DIR, **kw)

        def log_message(self, fmt, *a):
            sys.stderr.write("[feed] %s %s\n" % (self.address_string(), fmt % a))

    srv = http.server.ThreadingHTTPServer((args.bind, args.port), Handler)
    print("dev feed: http://%s:%d  (serving %s)" % (lan_ip(), args.port, FEED_DIR), flush=True)
    srv.serve_forever()


# --- board (mpremote) ---------------------------------------------------------------------------
def mpremote(port, *cmd, check=True, capture=True):
    remote = _tool("mpremote", "mpremote", "pip install mpremote")
    r = subprocess.run(remote + ["connect", port] + list(cmd), capture_output=capture, text=True, timeout=600)
    if check and r.returncode:
        sys.exit("mpremote %s failed:\n%s%s" % (" ".join(cmd[:3]), r.stdout, r.stderr))
    return r.stdout if capture else ""


def board_exec(port, code):
    return mpremote(port, "exec", code)


LIST_CODE = r"""
import os, hashlib, binascii
def walk(d):
    for n in sorted(os.listdir(d)):
        p = (d.rstrip('/') + '/' + n)
        if os.stat(p)[0] & 0x4000:
            print('D', p)
            walk(p)
        else:
            h = hashlib.sha256()
            with open(p, 'rb') as f:
                while True:
                    b = f.read(1024)
                    if not b: break
                    h.update(b)
            print('F', p, os.stat(p)[6], binascii.hexlify(h.digest()).decode())
walk('/')
"""


def board_listing(port):
    out = {}
    for line in board_exec(port, LIST_CODE).splitlines():
        parts = line.split()
        if parts and parts[0] == "F":
            out[parts[1]] = (int(parts[2]), parts[3])
        elif parts and parts[0] == "D":
            out[parts[1]] = None
    return out


def cmd_backup(args):
    dest = os.path.abspath(args.dest)
    if os.path.exists(dest) and os.listdir(dest):
        sys.exit("%s exists and is not empty" % dest)
    os.makedirs(dest, mode=0o700, exist_ok=True)
    os.chmod(dest, 0o700)
    listing = board_listing(args.port)
    for path, info in sorted(listing.items()):
        local = os.path.join(dest, path.lstrip("/"))
        if info is None:
            os.makedirs(local, mode=0o700, exist_ok=True)
            os.chmod(local, 0o700)
            continue
        parent = os.path.dirname(local)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        os.chmod(parent, 0o700)
        mpremote(args.port, "fs", "cp", ":" + path, local)
        os.chmod(local, 0o600)
        with open(local, "rb") as fh:
            data = fh.read()
        if (len(data), hashlib.sha256(data).hexdigest()) != info:
            sys.exit("backup mismatch for %s" % path)
    manifest_path = os.path.join(dest, "MANIFEST.json")
    fd = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({p: (list(v) if v else None) for p, v in listing.items()}, fh, indent=1, sort_keys=True)
    os.chmod(manifest_path, 0o600)
    print("backed up %d files to %s (sizes + sha256 verified)" % (sum(1 for v in listing.values() if v), dest))


def cmd_restore(args):
    """Write every file of a backup back to the board (verified by sha256); --wipe deletes files not in it."""
    src = os.path.abspath(args.src)
    with open(os.path.join(src, "MANIFEST.json")) as fh:
        want = {p: (tuple(v) if v else None) for p, v in json.load(fh).items()}
    have = board_listing(args.port)
    for d in sorted(p for p, v in want.items() if v is None and have.get(p, 0) is not None):
        board_exec(args.port, "import os\ntry:\n    os.mkdir(%r)\nexcept OSError:\n    pass\n" % d)
    todo = [p for p, v in sorted(want.items()) if v is not None and have.get(p) != v]
    for p in todo:
        local = os.path.join(src, p.lstrip("/"))
        mpremote(args.port, "fs", "cp", local, ":" + p)
    extra = sorted(p for p, v in have.items() if v is not None and p not in want)
    if args.wipe and extra:
        board_exec(args.port, "import os\nfor p in %r:\n    os.remove(p)\n" % extra)
        for d in sorted((p for p, v in have.items() if v is None and p not in want), key=len, reverse=True):
            board_exec(args.port, "import os\ntry:\n    os.rmdir(%r)\nexcept OSError:\n    pass\n" % d)
    after = board_listing(args.port)
    bad = [p for p, v in want.items() if v is not None and after.get(p) != v]
    if bad:
        sys.exit("restore mismatch: %s" % bad)
    print("restored %d file(s) (%d already identical)%s; every backed-up file verified" % (
        len(todo), sum(1 for v in want.values() if v) - len(todo),
        ", deleted %d extra" % len(extra) if args.wipe and extra else
        (", %d extra file(s) left (use --wipe)" % len(extra) if extra else "")))


def _flip_code(target, trials, version=None):
    return (
        "import json, os\n"
        "try:\n"
        "    with open('/slot.json') as f:\n"
        "        st = json.load(f)\n"
        "except Exception:\n"
        "    st = None\n"
        "if not isinstance(st, dict) or st.get('active') not in ('a', 'b'):\n"
        "    st = {'active': None, 'prev': None, 'trials_left': None, 'bad': [], 'event': None, 'hold': False}\n"
        "old = st['active']\n"
        "st['prev'] = old if old != %r else st.get('prev')\n"
        "st['active'] = %r\n"
        "st['trials_left'] = %r\n"
        "st['event'] = None\n"
        "st['hold'] = False\n"
        "st['bad'] = [v for v in st.get('bad') or [] if v != %r]\n"
        "with open('/slot.json.tmp', 'w') as f:\n"
        "    f.write(json.dumps(st))\n"
        "os.rename('/slot.json.tmp', '/slot.json')\n"
        "print('slot.json', json.dumps(st))\n" % (target, target, trials, version))


def install_slot(port, target, feed_bytes, files, trials, version=None):
    """Upload a bundle into /slot_<target> (emptied first, manifest.json last) and point slot.json at it."""
    d = "/slot_" + target
    board_exec(port, (
        "import os\n"
        "d = %r\n"
        "try:\n"
        "    names = os.listdir(d)\n"
        "except OSError:\n"
        "    os.mkdir(d); names = []\n"
        "if 'manifest.json' in names: os.remove(d + '/manifest.json')\n"
        "for n in names:\n"
        "    if n != 'manifest.json': os.remove(d + '/' + n)\n" % d))
    with tempfile.TemporaryDirectory(prefix="lumitron_slot_") as tmp:
        cmds = []
        for p, data in sorted(files.items()):
            local = os.path.join(tmp, p)
            with open(local, "wb") as fh:
                fh.write(data)
            cmds += ["fs", "cp", local, ":%s/%s" % (d, p), "+"]
        mpremote(port, *cmds[:-1])
    listing = board_listing(port)
    for p, data in files.items():
        if listing.get("%s/%s" % (d, p)) != (len(data), hashlib.sha256(data).hexdigest()):
            sys.exit("upload mismatch for %s/%s" % (d, p))
    put_board_bytes(port, d + "/manifest.json", feed_bytes)  # last, atomically: the slot is now complete
    if board_listing(port).get(d + "/manifest.json") != (len(feed_bytes), hashlib.sha256(feed_bytes).hexdigest()):
        sys.exit("upload mismatch for %s/manifest.json" % d)
    print(board_exec(port, _flip_code(target, trials, version)).strip())


def read_board_json(port, path):
    out = board_exec(port, "import json\ntry:\n    with open(%r) as f:\n        print(json.dumps(json.load(f)))\n"
                           "except OSError:\n    print('null')\n" % path).strip()
    return json.loads(out.splitlines()[-1]) if out else None


def put_board_bytes(port, path, data):
    with tempfile.NamedTemporaryFile(delete=False) as fh:
        fh.write(data)
        local = fh.name
    try:
        mpremote(port, "fs", "cp", local, ":" + path + ".tmp")
        board_exec(port, "import os\nos.rename(%r, %r)\n" % (path + ".tmp", path))
    finally:
        os.unlink(local)


BOARD_CODE = r"""
import os, sys, json
s = os.statvfs('/')
print(json.dumps({'mpy': getattr(sys.implementation, '_mpy', None),
                  'version': '.'.join(str(x) for x in sys.implementation.version[:3]),
                  'build': getattr(sys.implementation, '_build', None), 'free': s[0] * s[4]}))
"""


def check_board(port, m, feed, files, wiped_bytes=0, exec_fn=None):
    """Refuse a bundle this board's MicroPython can't run, or one that doesn't fit."""
    raw = exec_fn(BOARD_CODE) if exec_fn is not None else board_exec(port, BOARD_CODE)
    info = json.loads(raw.strip().splitlines()[-1])
    mp = m.get("micropython") or {}
    if (info["mpy"], info["version"], info["build"]) != (m.get("mpy"), mp.get("version"), mp.get("build")):
        sys.exit("board runs MicroPython %s %s (mpy %s); the bundle needs %s %s (mpy %s)" % (
            info["version"], info["build"], info["mpy"], mp.get("version"), mp.get("build"), m.get("mpy")))
    block = 4096
    need = sum(-(-len(d) // block) * block for d in files.values()) + -(-len(feed) // block) * block + 65536
    if info["free"] + wiped_bytes < need:
        sys.exit("not enough flash: %d bytes free, %d needed" % (info["free"] + wiped_bytes, need))


def _slot_bytes(listing, slot):
    pre = "/slot_%s/" % slot
    return sum(-(-v[0] // 4096) * 4096 for p, v in listing.items() if p.startswith(pre) and v)


def cmd_migrate(args):
    seed = load_seed()
    if not args.feed.startswith(("http://", "https://")):
        sys.exit("--feed must start with http:// or https://")
    st = read_board_json(args.port, "/slot.json")
    if st and not args.force:
        sys.exit("board already has /slot.json (%s); use usb-install, or --force" % st)
    if not args.backup_done:
        sys.exit("back the board up first (ota_dev.py backup), then pass --backup-done")
    m, feed, files = build(args.version, args.channel, seed=seed)
    target = "b" if st and st.get("active") == "a" else "a"  # --force never rewrites the running slot
    check_board(args.port, m, feed, files, _slot_bytes(board_listing(args.port), target))
    print("1/5 slot_%s <- %s (%d files)" % (target, m["version"], len(files)))
    install_slot(args.port, target, feed, files, trials=None, version=m["version"])
    print("2/5 ota_key.json (dev key)")
    put_board_bytes(args.port, "/ota_key.json", key_json(seed))
    print("3/5 device.json OTA keys (existing keys kept)")
    dev = read_board_json(args.port, "/device.json") or {}
    dev.update({"channel": args.channel, "auto_update": args.auto, "feed_url": args.feed.rstrip("/"),
                "dev_feed": args.feed.startswith("http://")})
    put_board_bytes(args.port, "/device.json", json.dumps(dev).encode())
    print("4/5 frozen layer: slotboot.py, boot.py, main.py (last)")
    for src, dst in FROZEN:
        with open(os.path.join(FIRMWARE, src), "rb") as fh:
            put_board_bytes(args.port, "/" + dst, fh.read())
    print("5/5 check")
    listing = board_listing(args.port)
    expect = {"/ota_key.json": key_json(seed), "/device.json": json.dumps(dev).encode(),
              "/slot_%s/manifest.json" % target: feed}
    for src, dst in FROZEN:
        with open(os.path.join(FIRMWARE, src), "rb") as fh:
            expect["/" + dst] = fh.read()
    for path, data in expect.items():
        if listing.get(path) != (len(data), hashlib.sha256(data).hexdigest()):
            sys.exit("mismatch: " + path)
    st = read_board_json(args.port, "/slot.json")
    if not st or st.get("active") != target:
        sys.exit("slot.json does not point at slot_%s: %s" % (target, st))
    print("migrated. Reset the board (mpremote reset) and watch the log; the old root files stay until clean-root.")


def cmd_usb_install(args):
    st = read_board_json(args.port, "/slot.json")
    if not st:
        sys.exit("board has no /slot.json: run migrate first")
    target = "b" if st.get("active") == "a" else "a"
    m, feed, files = build(args.version, args.channel, seed=load_seed())
    check_board(args.port, m, feed, files, _slot_bytes(board_listing(args.port), target))
    print("slot_%s <- %s (%d files), on trial" % (target, m["version"], len(files)))
    install_slot(args.port, target, feed, files, trials=3, version=m["version"])


def redact_device_json(dev):
    """Return a copy of device.json with wifi.password and control_token redacted."""
    if not isinstance(dev, dict):
        return dev
    out = dict(dev)
    if "wifi" in out:
        if isinstance(out["wifi"], dict):
            w = dict(out["wifi"])
            if "password" in w:
                w["password"] = "<redacted>" if w["password"] else ""
            out["wifi"] = w
        else:
            out["wifi"] = "<redacted>"
    if "control_token" in out:
        out["control_token"] = "<redacted>" if out["control_token"] else ""
    if "networks" in out:
        nets = out["networks"] if isinstance(out["networks"], list) else []
        out["networks"] = [{"ssid": w.get("ssid", ""), "password": "<redacted>" if w.get("password") else ""}
                           if isinstance(w, dict) else "<redacted>" for w in nets]
    return out


def cmd_status(args):
    print("slot.json:", read_board_json(args.port, "/slot.json"))
    print("device.json:", redact_device_json(read_board_json(args.port, "/device.json")))
    print(board_exec(args.port, "import os\nfor s in ('a','b'):\n    try:\n        print(s, sorted(os.listdir('/slot_'+s)))\n"
                                "    except OSError:\n        print(s, None)\nprint('free', os.statvfs('/')[0]*os.statvfs('/')[3])\n"))


def cmd_clean_root(args):
    listing = board_listing(args.port)
    st = read_board_json(args.port, "/slot.json")
    with open(os.path.join(FIRMWARE, "slot_main.py"), "rb") as fh:
        main_py = fh.read()
    if (not st or st.get("active") not in ("a", "b") or not listing.get("/slotboot.py") or not listing.get("/boot.py")
            or listing.get("/main.py") != (len(main_py), hashlib.sha256(main_py).hexdigest())
            or not listing.get("/slot_%s/manifest.json" % st["active"])):
        sys.exit("not a migrated board (frozen layer, slot.json, active slot manifest): nothing deleted")
    victims = sorted(p for p in listing if p.count("/") == 1 and p[1:] not in KEEP_AT_ROOT
                     and listing[p] is not None and p.endswith((".py", ".mpy")))
    if not victims:
        print("nothing to delete")
        return
    print("would delete %d root files:\n  %s" % (len(victims), "\n  ".join(victims)))
    if not args.yes:
        print("(dry run; pass --yes)")
        return
    board_exec(args.port, "import os\nfor p in %r:\n    os.remove(p)\n" % victims)
    print("deleted")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("keygen").set_defaults(fn=cmd_keygen)
    b = sub.add_parser("build")
    b.add_argument("--version", required=True)
    b.add_argument("--channel", default="beta", choices=("stable", "beta"))
    b.add_argument("--crash", action="store_true", help="entry module raises at start (rollback test)")
    b.add_argument("--hang", action="store_true", help="entry module spins without feeding the watchdog")
    b.add_argument("--bad-sig", action="store_true")
    b.add_argument("--bad-hash", action="store_true", help="serve a file whose bytes don't match the manifest")
    b.add_argument("--mpy", type=int, default=None, help="claim this .mpy ABI in the manifest")
    b.set_defaults(fn=cmd_build)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--bind", default="0.0.0.0")
    s.set_defaults(fn=cmd_serve)
    for name, fn in (("backup", cmd_backup), ("restore", cmd_restore), ("migrate", cmd_migrate),
                     ("usb-install", cmd_usb_install),
                     ("status", cmd_status), ("clean-root", cmd_clean_root)):
        p = sub.add_parser(name)
        p.add_argument("--port", default="/dev/ttyACM0")
        p.set_defaults(fn=fn)
        if name == "backup":
            p.add_argument("--dest", required=True)
        if name == "restore":
            p.add_argument("--src", required=True)
            p.add_argument("--wipe", action="store_true")
        if name in ("migrate", "usb-install"):
            p.add_argument("--version", required=True)
            p.add_argument("--channel", default="beta", choices=("stable", "beta"))
        if name == "migrate":
            p.add_argument("--feed", required=True)
            p.add_argument("--auto", default="notify", choices=("auto", "notify", "off"))
            p.add_argument("--backup-done", action="store_true")
            p.add_argument("--force", action="store_true")
        if name == "clean-root":
            p.add_argument("--yes", action="store_true")
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
