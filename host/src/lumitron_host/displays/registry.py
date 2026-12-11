"""Backend registry: `[display] backend` in config.toml -> a `Display` instance."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .base import Display

if TYPE_CHECKING:
    from ..config import AppConfig

logger = logging.getLogger("lumitron_host.displays")

AUTO = "auto"

# factory(cfg, **kwargs) -> Display. Factories take the kwargs they understand and ignore the rest, so callers can
# pass backend-specific hooks (e.g. the daemon's webOS `transport`) without knowing which backend is selected.
DisplayFactory = Callable[..., Display]

_BACKENDS: dict[str, DisplayFactory] = {}


def register_backend(name: str, factory: DisplayFactory) -> None:
    key = name.strip().lower()
    if not key or key == AUTO:
        raise ValueError(f"invalid display backend name: {name!r}")
    _BACKENDS[key] = factory


def available_backends() -> tuple[str, ...]:
    return tuple(sorted(_BACKENDS))


def resolve_backend_name(cfg: AppConfig) -> str:
    """`auto` -> `lg_webos` when `[tv] ip` is set, else `none`. Unknown names warn and resolve like `auto`.

    `ddcci` is never auto-selected: probing i2c buses at every startup is too intrusive for installs that don't use it.
    """
    requested = (cfg.display.backend or AUTO).strip().lower() or AUTO
    if requested != AUTO and requested not in _BACKENDS:
        logger.warning(
            "Unknown [display] backend %r (known: %s); using auto", requested, ", ".join(available_backends())
        )
        requested = AUTO
    if requested == AUTO:
        return "lg_webos" if cfg.tv.configured else "none"
    return requested


def create_display(cfg: AppConfig, **kwargs: Any) -> Display:
    name = resolve_backend_name(cfg)
    display = _BACKENDS[name](cfg, **kwargs)
    if name == "lg_webos" and not cfg.tv.configured:
        logger.warning("[display] backend = \"lg_webos\" but [tv] ip is empty: TV control disabled")
    return display


def _lg_webos(cfg: AppConfig, *, transport: Any = None, **_ignored: Any) -> Display:
    from .lg_webos import LGWebOSDisplay

    return LGWebOSDisplay(cfg.tv, cfg.client_key_path, transport=transport)


def _none(cfg: AppConfig, **_ignored: Any) -> Display:
    from .none import NoneDisplay

    return NoneDisplay()


def _ddcci(cfg: AppConfig, **_ignored: Any) -> Display:
    from .ddcci import create_ddcci_display

    return create_ddcci_display(cfg)


register_backend("ddcci", _ddcci)
register_backend("lg_webos", _lg_webos)
register_backend("none", _none)
