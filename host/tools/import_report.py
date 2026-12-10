#!/usr/bin/env python3
"""Try to import every lumitron_host module (subpackages included) and print a Markdown table
for the CI job summary.

Linux-only code lives in ``lumitron_host.oslayer.linux`` (D-Bus, /proc, evdev) and ``screen_worker``
(GStreamer via gi), so on other platforms those are reported as "expected". Anything else failing
there is a new platform assumption in shared code. Always exits 0: it reports, it doesn't gate.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import lumitron_host  # noqa: E402

LINUX_ONLY = ("lumitron_host.oslayer.linux", "lumitron_host.screen_worker")


def _expected_failure(name: str) -> bool:
    return not sys.platform.startswith("linux") and any(
        name == p or name.startswith(p + ".") for p in LINUX_ONLY
    )


def main() -> int:
    names = sorted(m.name for m in pkgutil.walk_packages(lumitron_host.__path__, prefix="lumitron_host.",
                                                         onerror=lambda _n: None))
    rows = []
    for name in names:
        try:
            importlib.import_module(name)
            rows.append((name, "ok", ""))
        except BaseException as e:  # noqa: BLE001 - report everything, including SystemExit
            status = "expected" if _expected_failure(name) else "FAIL"
            rows.append((name, status, f"{type(e).__name__}: {e}".replace("|", "\\|")[:160]))
    print(f"### lumitron_host imports on {sys.platform} (Python {sys.version.split()[0]})\n")
    print("| module | import | error |\n|---|---|---|")
    for r in rows:
        print("| %s | %s | %s |" % r)
    ok = sum(1 for r in rows if r[1] == "ok")
    expected = sum(1 for r in rows if r[1] == "expected")
    failed = sum(1 for r in rows if r[1] == "FAIL")
    print(f"\n{ok}/{len(rows)} modules import; {expected} expected platform-only; {failed} unexpected failures.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
