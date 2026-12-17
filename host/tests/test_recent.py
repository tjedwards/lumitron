"""Tests for lumitron_host.recent and Paths.data_dir (HomePaths XDG, WindowsPaths fallback)."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from lumitron_host import imagefile as img
from lumitron_host.oslayer.null import HomePaths
from lumitron_host.oslayer.windows.paths import WindowsPaths
from lumitron_host.recent import RecentStore


def _rgb(fill: int, w: int = 21, h: int = 32) -> bytes:
    return bytes((fill & 0xFF, (fill * 3) & 0xFF, (fill * 7) & 0xFF)) * (w * h)


class PathsDataDirTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "XDG paths are Linux-only")
    def test_home_paths_ignores_xdg_when_home_passed(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": "/tmp/custom-xdg-data"}):
            p = HomePaths(home=Path("/tmp/fake-home"))
            self.assertEqual(p.data_dir, Path("/tmp/fake-home/.local/share/lumitron"))
            p_default = HomePaths()
            self.assertEqual(p_default.data_dir, Path("/tmp/custom-xdg-data/lumitron"))
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": ""}):
            self.assertEqual(HomePaths().data_dir, Path.home() / ".local" / "share" / "lumitron")

    def test_windows_paths_data_dir_fallback(self) -> None:
        with mock.patch("lumitron_host.oslayer.windows.paths._platformdirs", return_value=None):
            wp = WindowsPaths(environ={"LOCALAPPDATA": "/fake/local", "APPDATA": "/fake/roam"})
            self.assertEqual(wp.data_dir, Path("/fake/local/Lumitron"))


class RecentStoreTests(unittest.TestCase):
    def test_add_cap_exact_keys_and_posix_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = RecentStore(base, keep=5)
            ids = []
            for i in range(7):
                item = store.add(21, 32, _rgb(i * 20), source="click")
                ids.append(item["id"])
            # Newest 5 kept, oldest 2 dropped from index AND disk
            items = store.list_items()
            self.assertEqual(len(items), 5)
            self.assertEqual([it["id"] for it in items], list(reversed(ids[-5:])))
            pngs = sorted(p.name for p in store.dir.glob("*.png"))
            self.assertEqual(len(pngs), 5)
            self.assertFalse(list(store.dir.glob("*.tmp")))

            if os.name == "posix":
                mode = stat.S_IMODE(store.dir.stat().st_mode)
                self.assertEqual(mode, 0o700)

            # Exact key set in recent.json (no per-device data!)
            doc = json.loads(store.index_path.read_text(encoding="utf-8"))
            self.assertEqual(set(doc.keys()), {"version", "keep", "items"})
            self.assertEqual(doc["version"], 1)
            self.assertEqual(doc["keep"], 5)
            for it in doc["items"]:
                self.assertEqual(set(it.keys()), {"id", "w", "h", "created", "source", "surprise", "revealed"})

    def test_cap_of_5_enforced_over_json_saying_50(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rdir = base / "recent"
            rdir.mkdir()
            entries = []
            for i in range(10):
                iid = f"r-20261226-1530{i:02d}-{i:04x}"
                (rdir / f"{iid}.png").write_bytes(img.write_png(4, 4, _rgb(i, 4, 4)))
                entries.append({
                    "id": iid, "w": 4, "h": 4, "created": "2026-12-26T15:30:00-06:00",
                    "source": "click", "surprise": False, "revealed": True,
                })
            (rdir / "recent.json").write_text(json.dumps({"version": 1, "keep": 50, "items": entries}), encoding="utf-8")

            store = RecentStore(base, keep=50)
            items = store.list_items()
            self.assertEqual(len(items), 5)
            self.assertEqual(len(list(rdir.glob("*.png"))), 5)

    def test_corrupt_json_rebuilds_from_files_and_saves_bad_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            rdir = base / "recent"
            rdir.mkdir()
            for i in range(7):
                iid = f"r-20261226-1530{i:02d}-{i:04x}"
                p = rdir / f"{iid}.png"
                p.write_bytes(img.write_png(4, 4, _rgb(i, 4, 4)))
                os.utime(p, (1700000000 + i * 10, 1700000000 + i * 10))
            (rdir / "recent.json").write_text("{corrupt json", encoding="utf-8")

            store = RecentStore(base, keep=5)
            items = store.list_items()
            self.assertEqual(len(items), 5)
            self.assertTrue((rdir / "recent.json.bad").exists())
            self.assertTrue(all(it["revealed"] is True for it in items))
            self.assertEqual(len(list(rdir.glob("*.png"))), 5)

    def test_unrevealed_item_has_no_url_until_revealed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RecentStore(Path(tmp), keep=5)
            it = store.add(4, 4, _rgb(5, 4, 4), source="loaded", surprise=True, revealed=False)
            self.assertNotIn("url", it)
            view = store.list_view(Path(tmp))
            self.assertNotIn("url", view["items"][0])
            self.assertTrue(view["default_save_url"].startswith("file://"))

            self.assertTrue(store.mark_revealed(it["id"]))
            view2 = store.list_view(Path(tmp))
            self.assertIn("url", view2["items"][0])
            self.assertTrue(view2["items"][0]["url"].startswith("file://"))

    def test_lowering_keep_including_zero_never_deletes_existing_captures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = RecentStore(base, keep=5)
            for i in range(4):
                store.add(4, 4, _rgb(i * 10, 4, 4), source="click")
            self.assertEqual(len(store.list_items()), 4)
            self.assertEqual(store.set_keep(2), 2)
            self.assertEqual(len(store.list_items()), 4)
            self.assertEqual(store.set_keep(0), 0)
            self.assertEqual(len(store.list_items()), 4)
            self.assertEqual(len(list(store.dir.glob("*.png"))), 4)
            # Reloading with keep=0 also preserves existing captures
            reloaded = RecentStore(base, keep=0)
            self.assertEqual(len(reloaded.list_items()), 4)

    def test_find_matching_detects_duplicate_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RecentStore(Path(tmp), keep=5)
            f1 = _rgb(11, 4, 4)
            f2 = _rgb(22, 4, 4)
            self.assertIsNone(store.find_matching(4, 4, f1))
            added = store.add(4, 4, f1, source="save-now")
            found = store.find_matching(4, 4, f1)
            self.assertIsNotNone(found)
            self.assertEqual(found["id"], added["id"])
            self.assertIsNone(store.find_matching(4, 4, f2))


if __name__ == "__main__":
    unittest.main()
