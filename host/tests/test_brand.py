"""The Lumitron logo assets: rendered sizes exist, the tray icon holds them all, `install` puts them in hicolor."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from lumitron_host import tray_menu
from lumitron_host.cli import _install_icons


class _FakeIcon:
    def __init__(self, *files):
        self.files = list(files)

    def addFile(self, f):  # noqa: N802 - Qt name
        self.files.append(f)


class BrandAssets(unittest.TestCase):
    def test_every_size_is_rendered(self):
        for n in tray_menu.ICON_SIZES:
            self.assertTrue((tray_menu.BRAND_DIR / f"lumitron-{n}.png").exists(), n)
        for name in ("lumitron.svg", "lumitron-tray.svg", "lumitron.ico"):
            self.assertTrue((tray_menu.BRAND_DIR / name).exists(), name)

    def test_app_icon_holds_every_size(self):
        icon = tray_menu.app_icon(type("Qt", (), {"QIcon": _FakeIcon}))
        self.assertEqual([Path(f).name for f in icon.files], [f"lumitron-{n}.png" for n in tray_menu.ICON_SIZES])

    def test_install_icons_into_hicolor(self):
        with tempfile.TemporaryDirectory() as tmp:
            done = _install_icons(tray_menu.BRAND_DIR, Path(tmp))
            self.assertTrue((Path(tmp) / "22x22" / "apps" / "lumitron.png").exists())
            self.assertTrue((Path(tmp) / "scalable" / "apps" / "lumitron.svg").exists())
            self.assertEqual(len(done), len(list(tray_menu.BRAND_DIR.glob("lumitron-*.png"))) + 1)


if __name__ == "__main__":
    unittest.main()
