#!/usr/bin/env python3
"""Try to import every lumitron_host module and print a Markdown table (CI job summary).

On Windows some modules are expected to fail (Linux-only APIs: D-Bus, /proc, GStreamer,
signal handlers). Those are known until the Windows port (docs/roadmap.md);
the report keeps the list visible so new Linux-only assumptions don't creep in unnoticed.
Always exits 0: it reports, it doesn't gate.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import lumitron_host  # noqa: E402


def main() -> int:
    rows = []
    for mod in sorted(m.name for m in pkgutil.iter_modules(lumitron_host.__path__)):
        name = f"lumitron_host.{mod}"
        try:
            importlib.import_module(name)
            rows.append((name, "ok", ""))
        except BaseException as e:  # noqa: BLE001 - report everything, including SystemExit
            rows.append((name, "FAIL", f"{type(e).__name__}: {e}".replace("|", "\\|")[:160]))
    print(f"### lumitron_host imports on {sys.platform} (Python {sys.version.split()[0]})\n")
    print("| module | import | error |\n|---|---|---|")
    for r in rows:
        print("| %s | %s | %s |" % r)
    failed = sum(1 for r in rows if r[1] != "ok")
    print(f"\n{len(rows) - failed}/{len(rows)} modules import.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
