#!/usr/bin/env python3
"""
tools/build_mpy.py -- Precompile shared modules to .mpy and (optionally) upload them.

Importing a large .py on the ESP32 compiles it in RAM first (31-187 KB per demo,
measured); a .mpy skips that and loads faster. Viper kernels need the Xtensa
target, so this always passes -march=xtensawin.

Usage:
  python3 tools/build_mpy.py                 # compile into build/mpy/
  python3 tools/build_mpy.py --upload        # compile, upload .mpy + main.py, remove legacy buddy_* files
  python3 tools/build_mpy.py --upload --replace-py --port /dev/ttyACM0 lumitron_out.py

Requirements (host): `mpy-cross` matching the board's MicroPython (v1.29 -> pip
package mpy-cross==1.29.*), and `mpremote` for --upload. Either on PATH or as
Python modules (python3 -m mpy_cross / python3 -m mpremote).

Notes:
  - Pre-OTA (root) boards only. A board on the OTA slot layout (protocol/OTA.md) is refused:
    use tools/ota_dev.py usb-install there.
  - main.py / boot.py must stay .py, and a script started with `mpremote run x.py`
    is compiled on the board anyway; .mpy matters for everything it imports.
  - --upload also installs coord_main.py as :main.py (importing lumitron_coord) and
    deletes legacy buddy_*.py / buddy_*.mpy (including buddy_schedule.py) on the board,
    while leaving buddy_config.json untouched for the one-time config fallback.
  - MicroPython's import tries `name.py` before `name.mpy`, so an old .py on the
    board shadows a freshly uploaded .mpy. Pass --replace-py to delete the board's
    same-named .py files when uploading (the .py stays in this repo).
  - The default set is BUNDLE_MODULES from tools/bundle.py (runtime + registered
    scenes). Archived demos (archive/) are only built when named; one you want to
    launch directly on the board as a script should stay a .py there.
"""

import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "build", "mpy")

# The bundle allowlist (tools/bundle.py): runtime modules + registered scenes. main.py stays .py.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bundle import BUNDLE_MODULES  # noqa: E402

DEFAULT_MODULES = list(BUNDLE_MODULES)

# Legacy board modules deleted by --upload (never touches buddy_config.json).
LEGACY_BOARD_PREFIX = "buddy_"
LEGACY_BOARD_EXTS = (".py", ".mpy")


def tool(name, module):
    exe = shutil.which(name)
    if exe:
        return [exe]
    try:
        __import__(module)
        return [sys.executable, "-m", module]
    except ImportError:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="*", help="modules to build (default: the shared runtime modules)")
    ap.add_argument("--upload", action="store_true", help="copy the .mpy files to the board with mpremote")
    ap.add_argument("--port", default=None, help="serial port for mpremote (default: auto)")
    ap.add_argument("--replace-py", action="store_true",
                    help="delete the board's same-named .py so it cannot shadow the uploaded .mpy")
    args = ap.parse_args()

    files = args.files or DEFAULT_MODULES
    cross = tool("mpy-cross", "mpy_cross")
    if not cross:
        sys.exit("mpy-cross not found: pip install 'mpy-cross==1.29.*' (must match the board firmware)")

    os.makedirs(OUT, exist_ok=True)
    built = []
    for f in files:
        src = os.path.join(ROOT, f)
        if not f.endswith(".py") or not os.path.exists(src):
            sys.exit("not a .py module: %s" % f)
        base = os.path.basename(f)
        dst = os.path.join(OUT, base[:-3] + ".mpy")  # archive/demo_x.py -> demo_x.mpy
        cmd = cross + ["-march=xtensawin", "-s", base, "-o", dst, src]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            sys.exit("mpy-cross failed for %s:\n%s%s" % (f, r.stdout, r.stderr))
        built.append(dst)
        print("built %-20s %6d bytes" % (os.path.basename(dst), os.path.getsize(dst)))

    if not args.upload:
        return
    remote = tool("mpremote", "mpremote")
    if not remote:
        sys.exit("mpremote not found: pip install mpremote")
    base = remote + (["connect", args.port] if args.port else [])
    # A board on the OTA slot layout (protocol/OTA.md) runs from /slot_a or /slot_b: writing the root
    # (and coord_main.py over the frozen main.py) would break it. Use tools/ota_dev.py usb-install there.
    r = subprocess.run(base + ["exec", "import os\nprint('SLOTS' if 'slot.json' in os.listdir('/') else 'ROOT')"],
                       capture_output=True, text=True)
    if "SLOTS" in r.stdout:
        sys.exit("this board uses the OTA slot layout: use `python3 tools/ota_dev.py usb-install` instead")
    for dst in built:
        name = os.path.basename(dst)
        if args.replace_py:
            # A same-named .py on the board would shadow the .mpy (import tries .py first)
            subprocess.run(base + ["fs", "rm", ":" + name[:-4] + ".py"], capture_output=True)
        r = subprocess.run(base + ["fs", "cp", dst, ":" + name], capture_output=True, text=True)
        if r.returncode:
            sys.exit("upload failed for %s:\n%s%s" % (name, r.stdout, r.stderr))
        print("uploaded", name)

    # Install coord_main.py as main.py (imports lumitron_coord)
    main_src = os.path.join(ROOT, "coord_main.py")
    r = subprocess.run(base + ["fs", "cp", main_src, ":main.py"], capture_output=True, text=True)
    if r.returncode:
        sys.exit("upload failed for main.py:\n%s%s" % (r.stdout, r.stderr))
    print("uploaded main.py (from coord_main.py)")

    # Remove legacy buddy_*.py / buddy_*.mpy (incl. buddy_schedule.py) on the board.
    # Never removes buddy_config.json (kept for the one-time config fallback).
    cleanup_code = (
        "import os\n"
        "for f in sorted(os.listdir()):\n"
        "    if f.startswith(%r) and f.endswith(%r):\n"
        "        os.remove(f)\n"
        "        print('removed', f)\n"
        % (LEGACY_BOARD_PREFIX, LEGACY_BOARD_EXTS)
    )
    r = subprocess.run(base + ["exec", cleanup_code], capture_output=True, text=True)
    if r.returncode:
        sys.exit("legacy cleanup failed:\n%s%s" % (r.stdout, r.stderr))
    for line in r.stdout.splitlines():
        line = line.strip()
        if line:
            print(line)


if __name__ == "__main__":
    main()
