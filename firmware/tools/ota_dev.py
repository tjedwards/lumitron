#!/usr/bin/env python3
"""
tools/ota_dev.py -- OTA dev tool: a throwaway signing key, signed test bundles, a local http feed, and USB
migration of a board to the slot layout (protocol/OTA.md section 12).

  python3 tools/ota_dev.py keygen                       # dev key in ~/.config/lumitron/ota_dev_key (never committed)
  python3 tools/ota_dev.py build --version 0.4.1 [--channel beta] [--crash|--hang] [--bad-sig] [--bad-hash] [--mpy N]
  python3 tools/ota_dev.py serve [--port 8765]          # serves build/ota_feed/ over plain http (dev_feed panels)
  python3 tools/ota_dev.py backup --port /dev/ttyACM0 --dest DIR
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
def _mpy_cross():
    exe = shutil.which("mpy-cross")
    if not exe:
        sys.exit("mpy-cross not found (pip install 'mpy-cross==1.29.*')")
    return exe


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
            subprocess.run([cross, "-march=xtensawin", "-o", dst, src], check=True)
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
    r = subprocess.run(["mpremote", "connect", port] + list(cmd), capture_output=capture, text=True, timeout=600)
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
    os.makedirs(dest, exist_ok=True)
    listing = board_listing(args.port)
    for path, info in sorted(listing.items()):
        local = os.path.join(dest, path.lstrip("/"))
        if info is None:
            os.makedirs(local, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(local), exist_ok=True)
        mpremote(args.port, "fs", "cp", ":" + path, local)
        with open(local, "rb") as fh:
            data = fh.read()
        if (len(data), hashlib.sha256(data).hexdigest()) != info:
            sys.exit("backup mismatch for %s" % path)
    with open(os.path.join(dest, "MANIFEST.json"), "w") as fh:
        json.dump({p: (list(v) if v else None) for p, v in listing.items()}, fh, indent=1, sort_keys=True)
    print("backed up %d files to %s (sizes + sha256 verified)" % (sum(1 for v in listing.values() if v), dest))


def _flip_code(target, trials):
    return (
        "import json, os\n"
        "try:\n"
        "    st = json.load(open('/slot.json'))\n"
        "except Exception:\n"
        "    st = None\n"
        "if not isinstance(st, dict) or st.get('active') not in ('a', 'b'):\n"
        "    st = {'active': None, 'prev': None, 'trials_left': None, 'bad': [], 'event': None, 'hold': False}\n"
        "old = st['active']\n"
        "st['prev'] = old if old != %r else st.get('prev')\n"
        "st['active'] = %r\n"
        "st['trials_left'] = %r\n"
        "st['event'] = None\n"
        "f = open('/slot.json.tmp', 'w'); f.write(json.dumps(st)); f.close()\n"
        "os.rename('/slot.json.tmp', '/slot.json')\n"
        "print('slot.json', json.dumps(st))\n" % (target, target, trials))


def install_slot(port, target, feed_bytes, files, trials):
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
        man = os.path.join(tmp, "manifest.json")
        with open(man, "wb") as fh:
            fh.write(feed_bytes)
        mpremote(port, *cmds[:-1])
        listing = board_listing(port)
        for p, data in files.items():
            if listing.get("%s/%s" % (d, p)) != (len(data), hashlib.sha256(data).hexdigest()):
                sys.exit("upload mismatch for %s/%s" % (d, p))
        mpremote(port, "fs", "cp", man, ":%s/manifest.json" % d)
    print(board_exec(port, _flip_code(target, trials)).strip())


def read_board_json(port, path):
    out = board_exec(port, "import json\ntry:\n    print(json.dumps(json.load(open(%r))))\nexcept OSError:\n"
                           "    print('null')\n" % path).strip()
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


def cmd_migrate(args):
    seed = load_seed()
    st = read_board_json(args.port, "/slot.json")
    if st and not args.force:
        sys.exit("board already has /slot.json (%s); use usb-install, or --force" % st)
    if not args.backup_done:
        sys.exit("back the board up first (ota_dev.py backup), then pass --backup-done")
    m, feed, files = build(args.version, args.channel, seed=seed)
    print("1/5 slot_a <- %s (%d files)" % (m["version"], len(files)))
    install_slot(args.port, "a", feed, files, trials=None)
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
    for src, dst in FROZEN:
        with open(os.path.join(FIRMWARE, src), "rb") as fh:
            data = fh.read()
        if listing.get("/" + dst) != (len(data), hashlib.sha256(data).hexdigest()):
            sys.exit("frozen file mismatch: /" + dst)
    print("migrated. Reset the board (mpremote reset) and watch the log; the old root files stay until clean-root.")


def cmd_usb_install(args):
    st = read_board_json(args.port, "/slot.json")
    if not st:
        sys.exit("board has no /slot.json: run migrate first")
    target = "b" if st.get("active") == "a" else "a"
    m, feed, files = build(args.version, args.channel, seed=load_seed())
    print("slot_%s <- %s (%d files), on trial" % (target, m["version"], len(files)))
    install_slot(args.port, target, feed, files, trials=3)


def cmd_status(args):
    print("slot.json:", read_board_json(args.port, "/slot.json"))
    print("device.json:", read_board_json(args.port, "/device.json"))
    print(board_exec(args.port, "import os\nfor s in ('a','b'):\n    try:\n        print(s, sorted(os.listdir('/slot_'+s)))\n"
                                "    except OSError:\n        print(s, None)\nprint('free', os.statvfs('/')[0]*os.statvfs('/')[3])\n"))


def cmd_clean_root(args):
    listing = board_listing(args.port)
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
    for name, fn in (("backup", cmd_backup), ("migrate", cmd_migrate), ("usb-install", cmd_usb_install),
                     ("status", cmd_status), ("clean-root", cmd_clean_root)):
        p = sub.add_parser(name)
        p.add_argument("--port", default="/dev/ttyACM0")
        p.set_defaults(fn=fn)
        if name == "backup":
            p.add_argument("--dest", required=True)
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
