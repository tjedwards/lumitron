#!/usr/bin/env python3
"""
tools/bundle.py -- BUNDLE_FILES: the allowlist of firmware files that go on a panel.

Only these files are built, uploaded (tools/build_mpy.py) and, later, shipped in an OTA
bundle (docs/roadmap.md). Everything else in firmware/ (archive/,
tests/, tools/, docs) stays on the PC.

  python3 tools/bundle.py            # check the allowlist (CI)
  python3 tools/bundle.py --size     # also compile with mpy-cross and check the size budget
  python3 tools/bundle.py --list     # print the files, one per line

Checks:
  - every file exists;
  - every scene registered in scenes.SCENES is bundled, and every bundled demo_* is registered;
  - every local module imported (transitively) by the bundle is bundled, except
    DESKTOP_ONLY modules, which are only imported off-board;
  - --size: the compiled bundle (.mpy + main.py, each rounded up to a LittleFS block)
    stays under MAX_FRACTION of the board's LittleFS partition.
"""

import ast
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # firmware/

# Board entry point: coord_main.py is installed as :main.py and stays .py.
MAIN = ("coord_main.py", "main.py")

# Shared runtime and coordinator modules (compiled to .mpy).
RUNTIME_MODULES = [
    "devices.py",
    "scenes.py",
    "ov_clock.py",
    "ov_orient.py",
    "lumitron_out.py",
    "lumitron_power.py",
    "lumitron_run.py",
    "lumitron_time.py",
    "lumitron_font.py",
    "lumitron_net.py",
    "lumitron_led.py",
    "lumitron_control.py",
    "lumitron_coord.py",
    "lumitron_mouse.py",
    "lumitron_parallax.py",
]

# Modules of the scenes registered in scenes.SCENES (compiled to .mpy).
SCENE_MODULES = [
    "demo_fire.py",
    "demo_matrix.py",
    "demo_forests.py",
    "demo_desert.py",
    "demo_screenshot.py",
    "demo_clock.py",
    "demo_mouse.py",
    "lumitron_picture.py",   # the hidden `picture` scene (share codes); also imported by lumitron_control
]

BUNDLE_MODULES = RUNTIME_MODULES + SCENE_MODULES
BUNDLE_FILES = BUNDLE_MODULES + [MAIN[0]]

# Imported only when not on MicroPython (desktop simulator).
DESKTOP_ONLY = ["lumitron_mock.py"]

# Per-device files written on the board itself, never part of a bundle or an update.
PER_DEVICE = ["device.json", "local_secrets.py", "lumitron.json"]

# ESP32_GENERIC_S3 with 4 MiB flash (Waveshare ESP32-S3-Zero). The vfs partition size depends on
# the MicroPython build's partition table (0x1F0000-0x200000 on stock 4 MiB tables, less on builds
# with a bigger app partition), so budget against a conservative 1.5 MiB until it is measured.
# Measure on the board with tests/test_platform.py (prints os.statvfs("/")).
LITTLEFS_BYTES = 0x180000
LITTLEFS_BLOCK = 4096
MAX_FRACTION = 0.30


def _local_imports(path, local):
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), path)
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module.split(".")[0])
    return {m + ".py" for m in out if m in local}


def check_allowlist(root=ROOT):
    """Return a list of problems with BUNDLE_FILES (empty = ok)."""
    errs = []
    for f in BUNDLE_FILES + DESKTOP_ONLY:
        if not os.path.exists(os.path.join(root, f)):
            errs.append("missing file: %s" % f)
    if errs:
        return errs
    sys.path.insert(0, root)
    try:
        import scenes
    finally:
        sys.path.pop(0)
    registered = {e["module"] + ".py" for e in scenes.SCENES.values() if e["module"] != "scenes"}
    for f in sorted(registered - set(SCENE_MODULES)):
        errs.append("registered scene module not in SCENE_MODULES: %s" % f)
    for f in sorted(set(SCENE_MODULES) - registered):
        errs.append("SCENE_MODULES entry is not a registered scene: %s" % f)
    local = {f[:-3] for f in os.listdir(root) if f.endswith(".py")}
    # local_secrets.py is imported (guarded) by the runtime but is per-device, never bundled.
    allowed = set(BUNDLE_FILES) | set(DESKTOP_ONLY) | set(PER_DEVICE)
    for f in BUNDLE_FILES:
        for dep in sorted(_local_imports(os.path.join(root, f), local) - allowed):
            errs.append("%s imports %s, which is not bundled" % (f, dep))
    for f in PER_DEVICE:
        if f in BUNDLE_FILES:
            errs.append("per-device file in the bundle: %s" % f)
    return errs


def _mpy_cross():
    exe = shutil.which("mpy-cross")
    if exe:
        return [exe]
    try:
        import mpy_cross  # noqa: F401
        return [sys.executable, "-m", "mpy_cross"]
    except ImportError:
        return None


def bundle_size(root=ROOT):
    """(bytes on flash, rounded per file to LittleFS blocks; raw bytes). Needs mpy-cross."""
    cross = _mpy_cross()
    if cross is None:
        raise RuntimeError("mpy-cross not found (pip install 'mpy-cross==1.29.*')")
    tmp = tempfile.mkdtemp(prefix="lumitron_bundle_")
    sizes = []
    try:
        for f in BUNDLE_MODULES:
            out = os.path.join(tmp, f[:-3] + ".mpy")
            subprocess.run(cross + ["-march=xtensawin", "-o", out, os.path.join(root, f)], check=True)
            sizes.append(os.path.getsize(out))
        sizes.append(os.path.getsize(os.path.join(root, MAIN[0])))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    blocks = sum(-(-s // LITTLEFS_BLOCK) * LITTLEFS_BLOCK for s in sizes)
    return blocks, sum(sizes)


def main(argv):
    if "--list" in argv:
        for f in BUNDLE_FILES:
            print(f)
        return 0
    errs = check_allowlist()
    for e in errs:
        print("FAIL " + e)
    print("bundle allowlist: %d files, %d problem(s)" % (len(BUNDLE_FILES), len(errs)))
    if "--size" in argv:
        on_flash, raw = bundle_size()
        limit = int(LITTLEFS_BYTES * MAX_FRACTION)
        ok = on_flash < limit
        print("%s bundle size: %d B on flash (%d B raw) = %.1f%% of %d B LittleFS (limit %d%%)" % (
            "ok  " if ok else "FAIL", on_flash, raw, 100.0 * on_flash / LITTLEFS_BYTES, LITTLEFS_BYTES,
            int(MAX_FRACTION * 100)))
        if not ok:
            errs.append("bundle too large")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
