"""Autostart on Linux: the lumitron.service systemd user unit (moved from cli.py's install step)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..base import Autostart

SERVICE_NAME = "lumitron.service"


class SystemdUserAutostart(Autostart):
    supported = True

    def __init__(self, unit_source: Path | None, unit_dir: Path | None = None, run=subprocess.run):
        self.unit_source = unit_source
        self.unit_dir = unit_dir if unit_dir is not None else Path.home() / ".config" / "systemd" / "user"
        self._run = run

    @property
    def unit_path(self) -> Path:
        return self.unit_dir / SERVICE_NAME

    def install_unit(self) -> Path:
        """Copy the packaged unit into ~/.config/systemd/user (no reload / enable)."""
        if self.unit_source is None:
            raise ValueError("no lumitron.service source given")
        self.unit_dir.mkdir(parents=True, exist_ok=True)
        self.unit_path.write_text(self.unit_source.read_text(encoding="utf-8"), encoding="utf-8")
        return self.unit_path

    def enable(self, start_now: bool = True) -> str:
        """Install the unit if it isn't yet, daemon-reload, then enable (and start) it."""
        if self.unit_source is not None and not self.unit_path.exists():
            self.install_unit()
        self._run(["systemctl", "--user", "daemon-reload"], check=True)
        if start_now:
            self._run(["systemctl", "--user", "enable", "--now", SERVICE_NAME], check=True)
            return f"Enabled and started {SERVICE_NAME}."
        self._run(["systemctl", "--user", "enable", SERVICE_NAME], check=True)
        return f"Enabled {SERVICE_NAME} (not started yet)."

    def disable(self) -> None:
        self._run(["systemctl", "--user", "disable", "--now", SERVICE_NAME], check=False)

    def is_enabled(self) -> bool:
        res = self._run(["systemctl", "--user", "is-enabled", SERVICE_NAME], capture_output=True, text=True)
        return res.returncode == 0
