"""One-time migration from the pre-rename `lg-c6` names (package `lg_c6`, CLI `lg-c6`).

Two parts:
- `migrate_user_dirs()` runs on every CLI start (cheap, idempotent): moves
  ~/.config/lg-c6 -> ~/.config/lumitron and ~/.cache/lg-c6 -> ~/.cache/lumitron, leaving
  a symlink at the old path so an old install (or a rollback) still finds its files.
  If the move fails, `config_stranded()` reports it so the CLI can stop before it writes a
  fresh, empty ~/.config/lumitron that would hide the old settings for good.
- `migrate_install()` runs from `lumitron install`: stops and removes the old
  `lg-c6.service` unit and its transient UI units, the old ~/.local/bin/lg-c6 link, the
  old launcher and the old KWin scripts. `stop_old_service()` is also called before the
  directory move during `lumitron install`, so the old daemon can't write into the old
  directory mid-move.
Nothing is deleted except files the old `lg-c6 install` itself created. KDE global
shortcuts bound to the old launcher or command are not rewritten; rebind them by hand.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

logger = logging.getLogger("lumitron_host.migrate")

OLD_NAME = "lg-c6"
NEW_NAME = "lumitron"
OLD_SERVICE = "lg-c6.service"
OLD_UI_UNITS = ("lg-c6-lumitron-ui", "lg-c6-buddy-ui")  # transient `systemd-run` units
OLD_DESKTOP = "lg-c6-lumitron.desktop"
OLD_KWIN_CORNER_ID = "lg-c6-corner"
OLD_KWIN_SCRIPT_IDS = (OLD_KWIN_CORNER_ID, "lg-c6-raise", "lg-c6-capture-exclude",
                       "lg-c6-capture-exclude-v2")


def _home() -> Path:
    return Path.home()


def migrate_dir(old: Path, new: Path) -> bool:
    """Move `old` to `new` and symlink old -> new. No-op unless only `old` exists."""
    if new.exists() or new.is_symlink():
        return False
    if old.is_symlink() or not old.is_dir():
        return False
    new.parent.mkdir(parents=True, exist_ok=True)
    old.rename(new)
    try:
        old.symlink_to(new, target_is_directory=True)
    except OSError as e:  # e.g. filesystems without symlinks; the move itself succeeded
        logger.warning("Moved %s -> %s but could not leave a symlink: %s", old, new, e)
    logger.info("Migrated %s -> %s", old, new)
    return True


def migrate_user_dirs(home: Path | None = None) -> list[Path]:
    """Move the old config and cache directories. Returns the new paths that were created."""
    home = home or _home()
    moved = []
    for base in (home / ".config", home / ".cache"):
        if migrate_dir(base / OLD_NAME, base / NEW_NAME):
            moved.append(base / NEW_NAME)
    return moved


def config_stranded(home: Path | None = None) -> Path | None:
    """The old config dir, if it is still a real directory and the new one doesn't exist."""
    home = home or _home()
    old, new = home / ".config" / OLD_NAME, home / ".config" / NEW_NAME
    if old.is_dir() and not old.is_symlink() and not (new.exists() or new.is_symlink()):
        return old
    return None


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _has(tool: str, run) -> bool:
    # A test-injected runner stands in for every tool; the real one needs it on PATH.
    return run is not _run or shutil.which(tool) is not None


def stop_old_service(run=_run) -> bool:
    """Stop (and disable) the old daemon unit. Returns True if it was enabled or running."""
    if not _has("systemctl", run):
        return False
    enabled = run(["systemctl", "--user", "is-enabled", OLD_SERVICE]).returncode == 0
    active = run(["systemctl", "--user", "is-active", OLD_SERVICE]).returncode == 0
    if enabled or active:
        run(["systemctl", "--user", "disable", "--now", OLD_SERVICE])
        return True
    return False


def migrate_install(home: Path | None = None, run=_run) -> list[str]:
    """Remove what the old `lg-c6 install` set up. Returns a list of human-readable actions."""
    home = home or _home()
    done: list[str] = []

    if stop_old_service(run):
        done.append(f"stopped and disabled {OLD_SERVICE}")
    if _has("systemctl", run):
        for unit_name in OLD_UI_UNITS:
            if run(["systemctl", "--user", "is-active", unit_name]).returncode == 0:
                run(["systemctl", "--user", "stop", unit_name])
                done.append(f"stopped {unit_name}")
    unit = home / ".config" / "systemd" / "user" / OLD_SERVICE
    if unit.exists() or unit.is_symlink():
        unit.unlink()
        done.append(f"removed {unit}")

    old_bin = home / ".local" / "bin" / OLD_NAME
    if old_bin.is_symlink():  # `lg-c6 install` made it a symlink into the old venv
        old_bin.unlink()
        done.append(f"removed {old_bin}")

    old_desktop = home / ".local" / "share" / "applications" / OLD_DESKTOP
    if old_desktop.exists() or old_desktop.is_symlink():
        old_desktop.unlink()
        done.append(f"removed {old_desktop}")

    old_kwin = home / ".local" / "share" / "kwin" / "scripts" / OLD_KWIN_CORNER_ID
    if old_kwin.is_dir() and not old_kwin.is_symlink():
        shutil.rmtree(old_kwin)
        done.append(f"removed KWin script {OLD_KWIN_CORNER_ID}")
        if _has("kwriteconfig6", run):
            run(["kwriteconfig6", "--file", "kwinrc", "--group", "Plugins",
                 "--key", f"{OLD_KWIN_CORNER_ID}Enabled", "--delete"])
    if done and _has("qdbus6", run):
        # Unload any old script still running in this session (exclude/raise scripts are
        # loaded at runtime, not installed) and let KWin re-read kwinrc.
        for script_id in OLD_KWIN_SCRIPT_IDS:
            run(["qdbus6", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting.unloadScript",
                 script_id])
        run(["qdbus6", "org.kde.KWin", "/KWin", "org.kde.KWin.reconfigure"])

    for line in done:
        logger.info("Migration: %s", line)
    return done
