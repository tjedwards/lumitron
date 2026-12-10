"""
scenes.py -- Registry of scenes the coordinator can play (migrated to `run(ctx)` only).

Each entry:
  module          Python module with `async def run(ctx)` (and TITLE / FRAME_MS / BRIGHTNESS)
  params          default ctx.params
  title           short display name for the PC manager (names stay the keys)
  kind            "ambient" (plays on its own), "clock" (shows the time), "live" (only
                  meaningful while the PC streams to it: screen mirror, mouse), or "notify"
                  (hidden: started by a command, never selectable; left out of the catalogue)
  max_brightness  scene's internally tuned maximum brightness (100 % on the slider;
                  matches the scene module's BRIGHTNESS constant)
  hdr             True if the scene drives HDR highlights above the normal LUT peak
  needs_pc        True if the scene expects a live UDP stream from the PC (screen, mouse)

Names are what config (`selection.scene`) and the PC app use. The PC reads this table
over TCP 5008 (`{"cmd": "scenes"}`, see lumitron_control.py); its thumbnails are rendered
from the same code by tools/export_scene_thumbs.py.
"""

SCENES = {
    "fire": {
        "module": "demo_fire", "params": {}, "title": "Fire", "kind": "ambient",
        "max_brightness": 0.06, "hdr": False, "needs_pc": False,
    },
    "matrix": {
        "module": "demo_matrix", "params": {}, "title": "Matrix", "kind": "ambient",
        "max_brightness": 0.12, "hdr": False, "needs_pc": False,
    },
    "forest": {
        "module": "demo_forests", "params": {}, "title": "Forest", "kind": "ambient",
        "max_brightness": 0.30, "hdr": True, "needs_pc": False,
    },
    "desert": {
        "module": "demo_desert", "params": {}, "title": "Desert", "kind": "ambient",
        "max_brightness": 0.30, "hdr": True, "needs_pc": False,
    },
    "screen": {
        "module": "demo_screenshot", "params": {}, "title": "Screen mirror", "kind": "live",
        "max_brightness": 0.22, "hdr": False, "needs_pc": True,
    },
    "clock": {
        "module": "demo_clock", "params": {}, "title": "Clock", "kind": "clock",
        "max_brightness": 0.05, "hdr": False, "needs_pc": False,
    },
    "mouse": {
        "module": "demo_mouse", "params": {}, "title": "Mouse", "kind": "live",
        "max_brightness": 0.12, "hdr": True, "needs_pc": True,
    },
    "blank": {
        "module": "scenes", "params": {}, "title": "Blank", "kind": "ambient",
        "max_brightness": 0.0, "hdr": False, "needs_pc": False,
    },
    # Hidden: played only by TCP `show_picture` (share codes); not in the `scenes` catalogue
    "picture": {
        "module": "lumitron_picture", "params": {}, "title": "Picture", "kind": "notify",
        "max_brightness": 0.15, "hdr": False, "needs_pc": False,
    },
}

DEFAULT_SCENE = "forest"

# Built-in "blank" scene (module == "scenes"): black frames through Output so overlays still draw.
TITLE = "BLANK"
BRIGHTNESS = 0.0
FRAME_MS = 100


async def run(ctx):
    """Built-in blank scene: presents black frames through Output so overlays still draw."""
    from lumitron_run import sleep_ms

    ctx.set_brightness(0.0)
    ctx.out.clear()
    await ctx.present()
    while True:
        if ctx.virtual_clock or ctx.max_frames or ctx.needs_refresh():
            await ctx.present()
        else:
            await sleep_ms(FRAME_MS)
