"""Windows per-user locations via platformdirs (stdlib fallback so it imports anywhere)."""

from __future__ import annotations

import os
from pathlib import Path

from ..base import Paths

APP = "Lumitron"


def _platformdirs():
    try:
        import platformdirs
    except ImportError:  # not installed off Windows (pyproject marker); tests use the fallback
        return None
    return platformdirs


class WindowsPaths(Paths):
    """Config roams (``%APPDATA%\\Lumitron``); cache, state and logs stay on this machine
    (``%LOCALAPPDATA%\\Lumitron\\...``): they hold device tokens and per-LAN state."""

    def __init__(self, environ: dict[str, str] | None = None):
        self._env = os.environ if environ is None else environ

    def _env_dir(self, var: str, *fallback: str) -> Path:
        base = self._env.get(var)
        return Path(base) if base else Path.home().joinpath(*fallback)

    @property
    def config_dir(self) -> Path:
        pd = _platformdirs()
        if pd is not None:
            return Path(pd.user_config_dir(APP, appauthor=False, roaming=True))
        return self._env_dir("APPDATA", "AppData", "Roaming") / APP

    @property
    def cache_dir(self) -> Path:
        pd = _platformdirs()
        if pd is not None:
            return Path(pd.user_cache_dir(APP, appauthor=False))
        return self._env_dir("LOCALAPPDATA", "AppData", "Local") / APP / "Cache"

    @property
    def state_dir(self) -> Path:
        pd = _platformdirs()
        if pd is not None:
            return Path(pd.user_state_dir(APP, appauthor=False, roaming=False))
        return self._env_dir("LOCALAPPDATA", "AppData", "Local") / APP

    @property
    def data_dir(self) -> Path:
        pd = _platformdirs()
        if pd is not None:
            return Path(pd.user_data_dir(APP, appauthor=False, roaming=False))
        return self._env_dir("LOCALAPPDATA", "AppData", "Local") / APP

    @property
    def log_dir(self) -> Path:
        pd = _platformdirs()
        if pd is not None:
            return Path(pd.user_log_dir(APP, appauthor=False))
        return self._env_dir("LOCALAPPDATA", "AppData", "Local") / APP / "Logs"
