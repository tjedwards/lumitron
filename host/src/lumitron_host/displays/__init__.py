"""Display backends (roadmap step 7): what the companion can do to the screen it drives.

- `base`: `Capability`, the `Display` protocol, `DisplayBase`.
- `lg_webos`: LG webOS TVs (the original `webos.py`, unchanged behaviour).
- `none`: panel-only installs.
- `registry`: `[display] backend` -> instance.
- `ddcci` (+ `ddc_enum`, `edid`, `ddc_dimmer`): DDC/CI monitors, brightness first; `profile`: monitor profile TOML.
"""

from .base import CAPABILITY_METHODS, Capability, Display, DisplayBase, DisplayUnsupported, VolumeState
from .registry import AUTO, available_backends, create_display, register_backend, resolve_backend_name

__all__ = [
    "AUTO",
    "CAPABILITY_METHODS",
    "Capability",
    "Display",
    "DisplayBase",
    "DisplayUnsupported",
    "VolumeState",
    "available_backends",
    "create_display",
    "register_backend",
    "resolve_backend_name",
]
