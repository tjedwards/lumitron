"""Panel-only installs: no external display to control."""

from __future__ import annotations

from .base import Capability, DisplayBase


class NoneDisplay(DisplayBase):
    """Declares nothing; every operation raises `DisplayUnsupported`, `close()` is a no-op."""

    name = "none"
    capabilities: frozenset[Capability] = frozenset()
