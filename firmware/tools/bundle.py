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
    "ov_marquee.py",        # Marquee overlay (scrolling messages, weather, alerts, news)
    "ov_orient.py",
    "ov_pin.py",            # 4-digit pairing PIN overlay (small clock font) for phone HTTP remote
    "lumitron_out.py",
    "lumitron_power.py",
    "lumitron_run.py",
    "lumitron_time.py",
    "lumitron_font.py",
    "lumitron_net.py",
    "lumitron_led.py",
    "lumitron_diag.py",     # reset cause + chip temperature (state `boot`, `temp_c`)
    "lumitron_control.py",
    "lumitron_mdns.py",     # minimal mDNS A-record responder (<hostname>.local)
    "lumitron_http.py",     # minimal HTTP/1.1 phone remote server (port 80)
    "lumitron_web_ui.py",   # gzipped spartan phone web UI (loaded on demand & unloaded)
    "lumitron_coord.py",
    "lumitron_mouse.py",
    "lumitron_telemetry.py",
    "lumitron_audiolink.py",
    "lumitron_marquee_link.py",   # Marquee scene: UDP 5011 weather / alerts / news stream
    "lumitron_glyphs.py",          # Marquee scene: pixel fonts and icons
    "lumitron_parallax.py",
    "updater.py",           # OTA updater (protocol/OTA.md section 6): inside the slot, rolls back with the app
    "ota_ed25519.py",       # its signature check
]

# Modules of the scenes registered in scenes.SCENES (compiled to .mpy).
SCENE_MODULES = [
    "demo_fire.py",
    "demo_matrix.py",
    "demo_forests.py",
    "demo_desert.py",
    "demo_blackcat.py",
    "demo_skycolor.py",
    "demo_torch.py",
    "demo_tapestry.py",
    "demo_burning_paper.py",
    "demo_tetris.py",
    "demo_breakout.py",
    "demo_newtons_cradle.py",
    "demo_geometric.py",
    "demo_racing_stripes.py",
    "demo_stripes.py",
    "demo_spinlines.py",
    "demo_spin.py",
    "demo_zigzag.py",
    "demo_papparazzi.py",
    "demo_aquarium.py",
    "demo_falling.py",
    "demo_wordmark.py",
    "demo_lava.py",
    "demo_aurora.py",
    "demo_marquee.py",
    "demo_static_color.py",
    "demo_screenshot.py",
    "demo_clock.py",
    "demo_mouse.py",
    "lumitron_picture.py",   # the hidden `picture` scene (share codes); also imported by lumitron_control
]

BUNDLE_MODULES = RUNTIME_MODULES + SCENE_MODULES
BUNDLE_FILES = BUNDLE_MODULES + [MAIN[0]]

# OTA bundle = one app slot (protocol/OTA.md): the compiled modules only. The slot needs no main.py: the
# frozen layer's main.py runs OTA_ENTRY.main(). coord_main.py stays the entry of pre-OTA (root) installs.
OTA_MODULES = list(BUNDLE_MODULES)
OTA_ENTRY = "lumitron_coord"

# Frozen OTA boot layer: (repo file, board path). Installed at the root over USB, NEVER in a bundle or an update.
FROZEN_FILES = [("slotboot.py", "slotboot.py"), ("boot.py", "boot.py"), ("slot_main.py", "main.py")]

# The pinned MicroPython build every bundle is compiled for (manifest `mpy` + `micropython`, protocol/OTA.md 4.3).
# sha256 = the pinned ESP32_GENERIC_S3 .bin; filled in by the release pipeline (wave C2) when it pins the image.
MICROPYTHON = {"version": "1.29.0", "build": "ESP32_GENERIC_S3", "mpy": 11014, "sha256": "1dd9dcd27ba2d6a1cb7f7b49a063f46d3d807d68b0151161233920228285e300"}

# The release signing key's public half (64 lowercase hex): tools/make_release_key.py prints it. It goes into
# every panel's /ota_key.json at provisioning and must equal host_update.RELEASE_PUBLIC_KEY in the host (a host
# test checks). Empty = no release key yet: tools/release.py refuses to sign a real release.
RELEASE_PUBLIC_KEY = "abf3aa93c435c6a93e6c16c5bef8e3b8ec6277927c37d8ead1238100a6337b10"


def _proto(root=ROOT):
    """lumitron_control.PROTO, read without importing the module."""
    with open(os.path.join(root, "lumitron_control.py"), encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "PROTO":
            return node.value.value
    raise RuntimeError("PROTO not found in lumitron_control.py")


PROTO = _proto()

# Imported only when not on MicroPython (desktop simulator).
DESKTOP_ONLY = ["lumitron_mock.py"]

# Per-device files written on the board itself, never part of a bundle or an update.
PER_DEVICE = ["device.json", "local_secrets.py", "lumitron.json"]

# ESP32_GENERIC_S3 v1.29.0 with 4 MiB flash (Waveshare ESP32-S3-Zero): the `vfs` partition is 0x200000
# (measured 2026-12-10: esp32.Partition + os.statvfs("/") = 512 x 4096 B, protocol/OTA.md section 9).
# OTA keeps two slots, so one bundle must stay well under half of it.
LITTLEFS_BYTES = 0x200000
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
    for f in BUNDLE_FILES + DESKTOP_ONLY + [src for src, _ in FROZEN_FILES]:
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
    # slotboot.py is the frozen OTA layer at the board's root: always present on a slot-layout board.
    allowed = set(BUNDLE_FILES) | set(DESKTOP_ONLY) | set(PER_DEVICE) | {"slotboot.py"}
    for f in BUNDLE_FILES:
        for dep in sorted(_local_imports(os.path.join(root, f), local) - allowed):
            errs.append("%s imports %s, which is not bundled" % (f, dep))
    for f in PER_DEVICE:
        if f in BUNDLE_FILES:
            errs.append("per-device file in the bundle: %s" % f)
    for src, dst in FROZEN_FILES:
        if src in OTA_MODULES or dst in OTA_MODULES or src[:-3] + ".mpy" in [m[:-3] + ".mpy" for m in OTA_MODULES]:
            errs.append("frozen boot-layer file in the OTA bundle: %s" % src)
    if OTA_ENTRY + ".py" not in OTA_MODULES:
        errs.append("OTA entry module not bundled: %s" % OTA_ENTRY)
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
            subprocess.run(cross + ["-march=xtensawin", "-s", f, "-o", out, os.path.join(root, f)], check=True)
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
