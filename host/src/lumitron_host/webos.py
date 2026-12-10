"""Compatibility shim: the LG webOS code now lives in `lumitron_host.displays.lg_webos`.

`lumitron_host.webos` is an alias of that module (same object in `sys.modules`), not a star re-export, so
`mock.patch("lumitron_host.webos.send_wol")` and friends still patch the globals `wake_and_wait` uses.
`importlib.reload()` of this name is not supported. Nothing inside `displays/` may import this module.
"""

import sys
from typing import TYPE_CHECKING

from .displays import lg_webos as _lg_webos

if TYPE_CHECKING:  # static tools don't follow the sys.modules swap
    from .displays.lg_webos import *  # noqa: F403
    from .displays.lg_webos import (  # noqa: F401
        WebOSClient,
        WebOSError,
        normalize_app_id_to_input,
        normalize_input_to_app_id,
        send_wol,
        tv_power_going_down,
        wake_and_wait,
    )

sys.modules[__name__] = _lg_webos
