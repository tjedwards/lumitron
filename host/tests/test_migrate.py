import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from lumitron_host import migrate


LINUX_ONLY = unittest.skipUnless(sys.platform.startswith("linux"), "the lg-c6 migration is Linux-only (symlinks, systemd)")


@LINUX_ONLY
class MigrateDirsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_moves_old_dirs_and_leaves_symlinks(self):
        old_cfg = self.home / ".config" / "lg-c6"
        old_cfg.mkdir(parents=True)
        (old_cfg / "config.toml").write_text("[tv]\n")
        old_cache = self.home / ".cache" / "lg-c6"
        old_cache.mkdir(parents=True)
        (old_cache / "lumitron_state.json").write_text("{}")

        moved = migrate.migrate_user_dirs(self.home)

        new_cfg = self.home / ".config" / "lumitron"
        self.assertEqual(moved, [new_cfg, self.home / ".cache" / "lumitron"])
        self.assertEqual((new_cfg / "config.toml").read_text(), "[tv]\n")
        self.assertTrue(old_cfg.is_symlink())
        self.assertEqual((old_cfg / "config.toml").read_text(), "[tv]\n")  # old path still works
        self.assertTrue((self.home / ".cache" / "lumitron" / "lumitron_state.json").exists())

    def test_idempotent_and_never_overwrites_new_dir(self):
        old_cfg = self.home / ".config" / "lg-c6"
        old_cfg.mkdir(parents=True)
        (old_cfg / "config.toml").write_text("old")
        new_cfg = self.home / ".config" / "lumitron"
        new_cfg.mkdir(parents=True)
        (new_cfg / "config.toml").write_text("new")

        self.assertEqual(migrate.migrate_user_dirs(self.home), [])
        self.assertEqual((new_cfg / "config.toml").read_text(), "new")
        self.assertFalse(old_cfg.is_symlink())

        old_cfg_2 = self.home / ".cache" / "lg-c6"
        old_cfg_2.mkdir(parents=True)
        self.assertEqual(len(migrate.migrate_user_dirs(self.home)), 1)
        self.assertEqual(migrate.migrate_user_dirs(self.home), [])  # second run: nothing to do

    def test_no_old_dirs_is_a_noop(self):
        self.assertEqual(migrate.migrate_user_dirs(self.home), [])
        self.assertFalse((self.home / ".config" / "lumitron").exists())


@LINUX_ONLY
class ConfigStrandedTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_failed_move_is_reported_and_cli_stops(self):
        from unittest import mock
        from lumitron_host import cli

        old_cfg = self.home / ".config" / "lg-c6"
        old_cfg.mkdir(parents=True)
        (old_cfg / "config.toml").write_text("[tv]\nip = \"192.0.2.10\"\n")
        self.assertEqual(migrate.config_stranded(self.home), old_cfg)

        with mock.patch.object(migrate, "_home", return_value=self.home), \
                mock.patch.object(Path, "rename", side_effect=OSError("EXDEV")), \
                mock.patch.object(cli.AppConfig, "load") as load:
            rc = cli.main(["status"])
        self.assertNotEqual(rc, 0)
        load.assert_not_called()  # never writes a fresh, empty ~/.config/lumitron
        self.assertFalse((self.home / ".config" / "lumitron").exists())
        self.assertTrue((old_cfg / "config.toml").exists())

    def test_not_stranded_after_move_or_on_clean_home(self):
        self.assertIsNone(migrate.config_stranded(self.home))
        (self.home / ".config" / "lg-c6").mkdir(parents=True)
        migrate.migrate_user_dirs(self.home)
        self.assertIsNone(migrate.config_stranded(self.home))


@LINUX_ONLY
class MigrateInstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.calls = []

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, enabled: bool):
        def run(cmd):
            self.calls.append(cmd)
            rc = 0 if (enabled and cmd[2] in ("is-enabled", "is-active")) else (1 if cmd[2:3] in (["is-enabled"], ["is-active"]) else 0)
            return subprocess.CompletedProcess(cmd, rc, "", "")
        return run

    def test_removes_old_install_artifacts(self):
        unit = self.home / ".config" / "systemd" / "user" / "lg-c6.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Unit]\n")
        target = self.home / "venv-lg-c6"
        target.write_text("")
        old_bin = self.home / ".local" / "bin" / "lg-c6"
        old_bin.parent.mkdir(parents=True)
        old_bin.symlink_to(target)
        desktop = self.home / ".local" / "share" / "applications" / "lg-c6-lumitron.desktop"
        desktop.parent.mkdir(parents=True)
        desktop.write_text("[Desktop Entry]\n")
        kwin = self.home / ".local" / "share" / "kwin" / "scripts" / "lg-c6-corner"
        (kwin / "contents").mkdir(parents=True)

        done = migrate.migrate_install(self.home, run=self._run(enabled=True))

        self.assertIn(["systemctl", "--user", "disable", "--now", "lg-c6.service"], self.calls)
        for p in (unit, old_bin, desktop, kwin):
            self.assertFalse(p.exists() or p.is_symlink(), p)
        self.assertTrue(target.exists())  # never follows the link
        self.assertIn(["systemctl", "--user", "stop", "lg-c6-lumitron-ui"], self.calls)
        self.assertIn(["qdbus6", "org.kde.KWin", "/KWin", "org.kde.KWin.reconfigure"], self.calls)
        self.assertTrue(any(c[0] == "kwriteconfig6" for c in self.calls))
        self.assertEqual(len(done), 7)  # service, 2 UI units, unit file, link, launcher, KWin

    def test_clean_system_does_nothing(self):
        done = migrate.migrate_install(self.home, run=self._run(enabled=False))
        self.assertEqual(done, [])
        self.assertNotIn(["systemctl", "--user", "disable", "--now", "lg-c6.service"], self.calls)
        self.assertFalse(any(c[0] in ("kwriteconfig6", "qdbus6") for c in self.calls))

    def test_removes_symlinked_launcher(self):
        desktop = self.home / ".local" / "share" / "applications" / "lg-c6-lumitron.desktop"
        desktop.parent.mkdir(parents=True)
        desktop.symlink_to(self.home / "gone.desktop")  # dangling
        done = migrate.migrate_install(self.home, run=self._run(enabled=False))
        self.assertFalse(desktop.is_symlink())
        self.assertEqual(len(done), 1)

    def test_keeps_a_real_file_named_lg_c6(self):
        old_bin = self.home / ".local" / "bin" / "lg-c6"
        old_bin.parent.mkdir(parents=True)
        old_bin.write_text("#!/bin/sh\n")  # not created by the old installer
        migrate.migrate_install(self.home, run=self._run(enabled=False))
        self.assertTrue(old_bin.exists())


if __name__ == "__main__":
    unittest.main()
