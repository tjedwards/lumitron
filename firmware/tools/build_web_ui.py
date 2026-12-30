#!/usr/bin/env python3
"""
tools/build_web_ui.py -- Pack firmware/web_remote/index.html (gzip level 9) into firmware/lumitron_web_ui.py.

  python3 tools/build_web_ui.py          # regenerate firmware/lumitron_web_ui.py
  python3 tools/build_web_ui.py --check  # exit 1 if lumitron_web_ui.py is out of date

Why a .py/.mpy module? Existing boards on OTA only accept .mpy / .py / .json files
(updater.py `path_ok`), so packing HTML_GZ inside lumitron_web_ui.mpy keeps OTA updates
100% compatible. lumitron_http.py imports it only on cache-miss GET / and immediately
unloads it from sys.modules + gc.collect() (0 B resident RAM).
"""

import gzip
import hashlib
import os
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
SRC = os.path.join(ROOT, "web_remote", "index.html")
DST = os.path.join(ROOT, "lumitron_web_ui.py")


def render():
    with open(SRC, "rb") as f:
        raw = f.read()
    # mtime=0 for reproducible builds across machines and CI
    gz = gzip.compress(raw, compresslevel=9, mtime=0)
    tag = hashlib.sha256(gz).hexdigest()[:8]
    lines = [
        '"""Auto-generated from firmware/web_remote/index.html by tools/build_web_ui.py; do not edit by hand."""',
        "",
        "HTML_TAG = %r" % tag,
        "",
        "HTML_GZ = (",
    ]
    step = 48
    for i in range(0, len(gz), step):
        lines.append("    %r" % gz[i:i + step])
    lines.append(")")
    lines.append("")
    return "\n".join(lines), len(raw), len(gz)


def check():
    """Verify lumitron_web_ui.py decompresses to web_remote/index.html and its HTML_TAG matches.
    Compares decompressed HTML (not raw gzip bytes) so zlib vs zlib-ng across OSes/Python versions matches."""
    with open(SRC, "rb") as f:
        raw = f.read()
    ns = {}
    try:
        with open(DST, encoding="utf-8") as f:
            exec(compile(f.read(), DST, "exec"), ns)
    except OSError:
        return False, 0, 0
    gz = ns.get("HTML_GZ")
    tag = ns.get("HTML_TAG")
    if not isinstance(gz, bytes) or not isinstance(tag, str):
        return False, len(raw), 0
    try:
        dec = gzip.decompress(gz)
    except Exception:
        return False, len(raw), len(gz)
    ok = (dec == raw) and (tag == hashlib.sha256(gz).hexdigest()[:8])
    return ok, len(raw), len(gz)


def main(argv):
    if "--check" in argv:
        ok, raw_len, gz_len = check()
        if not ok:
            print("FAIL lumitron_web_ui.py is out of date (run: python3 tools/build_web_ui.py)")
            return 1
        print("ok   lumitron_web_ui.py matches web_remote/index.html (%d B raw -> %d B gz)" % (raw_len, gz_len))
        return 0
    text, raw_len, gz_len = render()
    with open(DST, "w", encoding="utf-8") as f:
        f.write(text)
    print("wrote %s (%d B raw -> %d B gz)" % (DST, raw_len, gz_len))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
