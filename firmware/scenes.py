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
        "options": [
            {
                "key": "palette", "label": "Style", "type": "choice",
                "choices": [
                    {"value": "classic", "label": "Classic Fire"},
                    {"value": "campfire", "label": "Campfire"},
                    {"value": "candle", "label": "Candle"},
                    {"value": "blue", "label": "Blue Gas"},
                    {"value": "green", "label": "Wildfire"},
                ],
                "default": "classic",
            },
            {"key": "height", "label": "Flame height", "type": "number", "min": 0.4, "max": 1.4, "step": 0.05, "unit": "x", "default": 1.0},
            {"key": "turbulence", "label": "Turbulence", "type": "number", "min": 0.3, "max": 2.0, "step": 0.1, "unit": "x", "default": 1.0},
            {"key": "wind", "label": "Wind & sway", "type": "number", "min": 0.0, "max": 2.0, "step": 0.1, "unit": "x", "default": 1.0},
            {"key": "embers", "label": "Embers", "type": "number", "min": 0.0, "max": 2.0, "step": 0.1, "unit": "x", "default": 1.0},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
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
    "blackcat": {
        "module": "demo_blackcat", "params": {}, "title": "Black Cat", "kind": "ambient",
        "max_brightness": 0.15, "hdr": False, "needs_pc": False,
        "options": [
            {
                "key": "mood", "label": "Mood", "type": "choice",
                "choices": [
                    {"value": "twilight", "label": "Misty Twilight"},
                    {"value": "midnight", "label": "Midnight Blue"},
                    {"value": "sunset", "label": "Warm Dusk"},
                    {"value": "neon", "label": "Neon Rain"},
                ],
                "default": "twilight",
            },
            {
                "key": "eyes", "label": "Eye color", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Gold & Jade"},
                    {"value": "gold", "label": "Golden"},
                    {"value": "jade", "label": "Jade"},
                    {"value": "cyan", "label": "Cyan"},
                ],
                "default": "auto",
            },
            {"key": "fireflies", "label": "Fireflies", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.0, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "skycolor": {
        "module": "demo_skycolor", "params": {}, "title": "Sunset Beach", "kind": "ambient",
        "max_brightness": 0.16, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "phase", "label": "Time of day", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Day/Night Cycle"},
                    {"value": "sunset", "label": "Golden Sunset"},
                    {"value": "twilight", "label": "Purple Twilight"},
                    {"value": "midnight", "label": "Starlit Midnight"},
                    {"value": "sunrise", "label": "Golden Sunrise"},
                    {"value": "day", "label": "Coastal Day"},
                ],
                "default": "auto",
            },
            {"key": "clouds", "label": "Clouds", "type": "bool", "default": True},
            {"key": "meteors", "label": "Shooting stars", "type": "bool", "default": True},
            {"key": "speed", "label": "Water speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
            {"key": "sky_speed", "label": "Sun & moon speed", "type": "number", "min": 0.1, "max": 4.0, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "torch": {
        "module": "demo_torch", "params": {}, "title": "Wall Torch", "kind": "ambient",
        "max_brightness": 0.30, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "flame", "label": "Flame", "type": "choice",
                "choices": [
                    {"value": "fire", "label": "Classic Fire"},
                    {"value": "arcane", "label": "Arcane Violet"},
                    {"value": "emerald", "label": "Wildfire"},
                    {"value": "frost", "label": "Soul Frost"},
                ],
                "default": "fire",
            },
            {
                "key": "draft", "label": "Draft", "type": "choice",
                "choices": [
                    {"value": "calm", "label": "Calm"},
                    {"value": "breeze", "label": "Breeze"},
                    {"value": "gusty", "label": "Gusty"},
                ],
                "default": "breeze",
            },
            {"key": "smoke", "label": "Smoke", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.0, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "tapestry": {
        "module": "demo_tapestry", "params": {}, "title": "Tapestry", "kind": "ambient",
        "max_brightness": 0.22, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "motif", "label": "Motif", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "All Motifs"},
                    {"value": "persian_medallion", "label": "Persian Medallion"},
                    {"value": "seigaiha", "label": "Seigaiha Waves"},
                    {"value": "zellige", "label": "Moroccan Zellige"},
                    {"value": "celtic_cables", "label": "Celtic Braids"},
                    {"value": "bargello", "label": "Bargello Flame"},
                    {"value": "tree_of_life", "label": "Tree of Life"},
                    {"value": "paisley", "label": "Kashmir Paisley"},
                    {"value": "vine", "label": "Botanical Vine"},
                ],
                "default": "auto",
            },
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "curated", "label": "Curated (Auto)"},
                    {"value": "persian_silk", "label": "Persian Silk"},
                    {"value": "kyoto_gold", "label": "Kyoto Gold"},
                    {"value": "byzantine_velvet", "label": "Byzantine Velvet"},
                    {"value": "mughal_emerald", "label": "Mughal Emerald"},
                    {"value": "fez_zellige", "label": "Fez Zellige"},
                    {"value": "nordic_fjord", "label": "Nordic Fjord"},
                    {"value": "autumn_maple", "label": "Autumn Maple"},
                ],
                "default": "curated",
            },
            {"key": "sheen", "label": "Silk sheen", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "burning_paper": {
        "module": "demo_burning_paper", "params": {}, "title": "Burning Paper", "kind": "ambient",
        "max_brightness": 0.14, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "mode", "label": "Burn pattern", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "multi_merge", "label": "Multi-Hole Merge"},
                    {"value": "normal", "label": "Bright Fire"},
                    {"value": "low_oxygen", "label": "Red Smolder"},
                ],
                "default": "cycle",
            },
            {
                "key": "flame", "label": "Flame color", "type": "choice",
                "choices": [
                    {"value": "fire", "label": "Classic Fire"},
                    {"value": "blue", "label": "Blue Gas"},
                    {"value": "emerald", "label": "Wildfire"},
                    {"value": "arcane", "label": "Arcane Violet"},
                ],
                "default": "fire",
            },
            {"key": "sparks", "label": "Flying sparks", "type": "bool", "default": True},
            {"key": "speed", "label": "Burn speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "tetris": {
        "module": "demo_tetris", "params": {}, "title": "Tetris", "kind": "ambient",
        "max_brightness": 0.14, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "classic", "label": "Classic Arcade"},
                    {"value": "neon", "label": "Cyber Neon"},
                    {"value": "pastel", "label": "Soft Pastel"},
                    {"value": "gameboy", "label": "Game Boy"},
                ],
                "default": "classic",
            },
            {"key": "speed", "label": "Game speed", "type": "number", "min": 0.1, "max": 3.0, "step": 0.05, "unit": "x", "default": 1.0},
            {"key": "ghost", "label": "Ghost piece", "type": "bool", "default": True},
            {"key": "hud", "label": "Side HUD", "type": "bool", "default": True},
            {"key": "bevel", "label": "3D blocks", "type": "bool", "default": True},
            {"key": "hint", "label": "Hint column", "type": "bool", "default": True},
        ],
    },
    "breakout": {
        "module": "demo_breakout", "params": {}, "title": "Breakout", "kind": "ambient",
        "max_brightness": 0.14, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "level", "label": "Arena", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Cycle Arenas"},
                    {"value": "cyber_neon", "label": "Cyber Neon"},
                    {"value": "sunset_synthwave", "label": "Synthwave"},
                    {"value": "toxic_reactor", "label": "Toxic Reactor"},
                    {"value": "invader_convoy", "label": "Invader March"},
                    {"value": "magma_chamber", "label": "Magma Forge"},
                    {"value": "diamond_matrix", "label": "Diamond Citadel"},
                    {"value": "royal_fortress", "label": "Imperial Fortress"},
                    {"value": "quantum_chaos", "label": "Quantum Prism"},
                ],
                "default": "auto",
            },
            {"key": "speed", "label": "Game speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
            {"key": "powerups", "label": "Power-ups", "type": "bool", "default": True},
            {"key": "trails", "label": "Trails & sparks", "type": "bool", "default": True},
        ],
    },
    "newtons_cradle": {
        "module": "demo_newtons_cradle", "params": {}, "title": "Newton's Cradle", "kind": "ambient",
        "max_brightness": 0.14, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "mode", "label": "Physics mode", "type": "choice",
                "choices": [
                    {"value": "pendulum_wave", "label": "Pendulum Wave"},
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "coupled_beats", "label": "Coupled Beats"},
                    {"value": "impulse_cascade", "label": "Impulse Cascade"},
                ],
                "default": "pendulum_wave",
            },
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "synthwave", "label": "Synthwave"},
                    {"value": "aurora", "label": "Nordic Aurora"},
                    {"value": "solar", "label": "Solar Flare"},
                    {"value": "oceanic", "label": "Oceanic"},
                    {"value": "amethyst", "label": "Amethyst Gold"},
                    {"value": "rainbow", "label": "Prismatic Rainbow"},
                    {"value": "phosphor", "label": "P31 Phosphor"},
                ],
                "default": "cycle",
            },
            {"key": "trails", "label": "Comet trails", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "geometric": {
        "module": "demo_geometric", "params": {}, "title": "Geometric", "kind": "ambient",
        "max_brightness": 0.10, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "pattern", "label": "Pattern", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "random", "label": "Random Mix"},
                    {"value": "mandala", "label": "Morphing Mandala"},
                    {"value": "lissajous", "label": "Harmonic Lissajous"},
                    {"value": "moire", "label": "Moire Lattice"},
                    {"value": "spirograph", "label": "Spirograph Rose"},
                    {"value": "vortex", "label": "Spiral Vortex"},
                    {"value": "kaleido", "label": "Kaleidoscopic Star"},
                    {"value": "chladni", "label": "Chladni Resonance"},
                ],
                "default": "cycle",
            },
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Auto Cycle"},
                    {"value": "nebula", "label": "Celestial Nebula"},
                    {"value": "amethyst", "label": "Imperial Gold"},
                    {"value": "emerald", "label": "Emerald Zen"},
                    {"value": "sunset", "label": "Sunset Mirage"},
                    {"value": "aurora", "label": "Nordic Aurora"},
                    {"value": "rosegold", "label": "Rose Gold"},
                    {"value": "oceanic", "label": "Oceanic Abyss"},
                    {"value": "lotus", "label": "Cyber Lotus"},
                ],
                "default": "auto",
            },
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "racing_stripes": {
        "module": "demo_racing_stripes", "params": {}, "title": "Racing Stripes", "kind": "ambient",
        "max_brightness": 0.12, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "palette", "label": "Livery", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Heritage & Harmony"},
                    {"value": "heritage", "label": "Classic Liveries"},
                    {"value": "vivid", "label": "Neon Motorsport"},
                    {"value": "gulf", "label": "Gulf Heritage"},
                    {"value": "martini", "label": "Martini Racing"},
                    {"value": "british", "label": "British Racing"},
                    {"value": "monochrome", "label": "Titanium & Ruby"},
                ],
                "default": "auto",
            },
            {
                "key": "direction", "label": "Angles", "type": "choice",
                "choices": [
                    {"value": "all", "label": "All Angles"},
                    {"value": "diagonal", "label": "Diagonals"},
                    {"value": "cardinal", "label": "Horiz & Vert"},
                ],
                "default": "all",
            },
            {"key": "flare", "label": "Leading flare", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "stripes": {
        "module": "demo_stripes", "params": {}, "title": "Stripes", "kind": "ambient",
        "max_brightness": 0.10, "hdr": False, "needs_pc": False,
        "options": [
            {
                "key": "palette", "label": "Palettes", "type": "choice",
                "choices": [
                    {"value": "alternate", "label": "Alternate All"},
                    {"value": "shades", "label": "Monochrome Shades"},
                    {"value": "multi", "label": "Multi-Color Themes"},
                    {"value": "random", "label": "Random Mix"},
                ],
                "default": "alternate",
            },
            {
                "key": "style", "label": "Blend style", "type": "choice",
                "choices": [
                    {"value": "smooth", "label": "Smooth Flow"},
                    {"value": "bands", "label": "Soft Bands"},
                    {"value": "cycle", "label": "Cycle Styles"},
                ],
                "default": "smooth",
            },
            {
                "key": "width", "label": "Band width", "type": "choice",
                "choices": [
                    {"value": "narrow", "label": "Narrow"},
                    {"value": "medium", "label": "Medium"},
                    {"value": "wide", "label": "Wide"},
                ],
                "default": "medium",
            },
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 3.0, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "spinlines": {
        "module": "demo_spinlines", "params": {}, "title": "Spin Lines", "kind": "ambient",
        "max_brightness": 0.10, "hdr": False, "needs_pc": False,
        "options": [
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Auto Cycle"},
                    {"value": "ocean", "label": "Oceanic Twilight"},
                    {"value": "lavender", "label": "Lavender Mist"},
                    {"value": "bamboo", "label": "Zen Bamboo"},
                    {"value": "sunset", "label": "Sunset Mirage"},
                    {"value": "aurora", "label": "Boreal Aurora"},
                    {"value": "rosegold", "label": "Rose Gold"},
                    {"value": "sandstone", "label": "Earthy Sandstone"},
                    {"value": "desert", "label": "Desert Dusk"},
                ],
                "default": "auto",
            },
            {
                "key": "motion", "label": "Motion", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Full Cycle"},
                    {"value": "flow", "label": "Continuous Flow"},
                    {"value": "spin", "label": "Continuous Spin"},
                ],
                "default": "cycle",
            },
            {
                "key": "scale", "label": "Band scale", "type": "choice",
                "choices": [
                    {"value": "fine", "label": "Fine"},
                    {"value": "medium", "label": "Medium"},
                    {"value": "wide", "label": "Wide"},
                ],
                "default": "medium",
            },
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "spin": {
        "module": "demo_spin", "params": {}, "title": "Spin", "kind": "ambient",
        "max_brightness": 0.10, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "mode", "label": "Pattern", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "random", "label": "Random Mix"},
                    {"value": "vortex", "label": "Vortex Spiral"},
                    {"value": "carousel", "label": "Orbital Carousel"},
                    {"value": "pinwheel", "label": "Pinwheel Galaxy"},
                    {"value": "swarm", "label": "Comet Swarm"},
                    {"value": "radar", "label": "Radar Beacon"},
                    {"value": "yinyang", "label": "Yin-Yang Vortex"},
                    {"value": "prism", "label": "Chromatic Prism"},
                    {"value": "pulsar", "label": "Pulsar Jets"},
                ],
                "default": "cycle",
            },
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Auto Cycle"},
                    {"value": "nebula", "label": "Celestial Nebula"},
                    {"value": "sunset", "label": "Sunset Mirage"},
                    {"value": "oceanic", "label": "Oceanic Abyss"},
                    {"value": "lotus", "label": "Cyber Lotus"},
                    {"value": "emerald", "label": "Emerald Zen"},
                    {"value": "amethyst", "label": "Imperial Amethyst"},
                    {"value": "synthwave", "label": "Electric Synthwave"},
                    {"value": "aurora", "label": "Boreal Aurora"},
                ],
                "default": "auto",
            },
            {
                "key": "direction", "label": "Rotation", "type": "choice",
                "choices": [
                    {"value": "alternating", "label": "Alternating"},
                    {"value": "clockwise", "label": "Clockwise"},
                    {"value": "counterclockwise", "label": "Counter-Clockwise"},
                ],
                "default": "alternating",
            },
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "zigzag": {
        "module": "demo_zigzag", "params": {}, "title": "Zig-Zag", "kind": "ambient",
        "max_brightness": 0.09, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "path", "label": "Path style", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "All Paths"},
                    {"value": "sharp", "label": "Sharp Zig-Zags"},
                    {"value": "curves", "label": "Arcs & S-Curves"},
                    {"value": "dual_racing", "label": "Dual Racing"},
                    {"value": "closed_loop", "label": "Closed Loops"},
                    {"value": "forked_branch", "label": "Forked Y-Branch"},
                    {"value": "spiral_coil", "label": "Spiral Coil"},
                ],
                "default": "auto",
            },
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Auto Cycle"},
                    {"value": "cyberpunk", "label": "Cyberpunk Neon"},
                    {"value": "sunset", "label": "Sunset Horizon"},
                    {"value": "abyss", "label": "Bioluminescent Abyss"},
                    {"value": "synthwave", "label": "Solar Synthwave"},
                    {"value": "emerald", "label": "Emerald Matrix"},
                    {"value": "frost", "label": "Nordic Frost"},
                    {"value": "sakura", "label": "Sakura Bloom"},
                    {"value": "nebula", "label": "Cosmic Nebula"},
                ],
                "default": "auto",
            },
            {
                "key": "transition", "label": "Reveal", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "All Reveals"},
                    {"value": "fiery", "label": "Fiery Slashes"},
                    {"value": "burning_paper", "label": "Burning Paper"},
                    {"value": "shatter_drop", "label": "Shatter Drop"},
                    {"value": "melt_drip", "label": "Melt Drip"},
                    {"value": "ember_dissolve", "label": "Ember Dissolve"},
                    {"value": "retract_unzip", "label": "Un-Zip Retract"},
                    {"value": "crossfade", "label": "Smooth Crossfade"},
                    {"value": "direct_overdraw", "label": "Direct Overdraw"},
                ],
                "default": "auto",
            },
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "papparazzi": {
        "module": "demo_papparazzi", "params": {}, "title": "Paparazzi", "kind": "ambient",
        "max_brightness": 0.28, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "mode", "label": "Crowd", "type": "choice",
                "choices": [
                    {"value": "red_carpet", "label": "Red Carpet"},
                    {"value": "motor_bursts", "label": "Motor Drive"},
                    {"value": "steady", "label": "Steady Press"},
                    {"value": "frenzy", "label": "Arrival Frenzy"},
                ],
                "default": "red_carpet",
            },
            {
                "key": "bloom", "label": "Lens bloom", "type": "choice",
                "choices": [
                    {"value": "normal", "label": "Soft Halo"},
                    {"value": "pinpoint", "label": "Pinpoint"},
                    {"value": "studio", "label": "Studio Glass"},
                ],
                "default": "normal",
            },
            {
                "key": "palette", "label": "Flash tone", "type": "choice",
                "choices": [
                    {"value": "xenon", "label": "Classic Xenon"},
                    {"value": "warm", "label": "Vintage Bulb"},
                    {"value": "cool", "label": "Ice Diamond"},
                    {"value": "gala", "label": "Premiere Gels"},
                ],
                "default": "xenon",
            },
            {"key": "speed", "label": "Pace", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "aquarium": {
        "module": "demo_aquarium", "params": {}, "title": "Aquarium", "kind": "ambient",
        "max_brightness": 0.16, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "mood", "label": "Lighting", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Cycle All"},
                    {"value": "reef", "label": "Tropical Reef"},
                    {"value": "sunset", "label": "Coral Sunset"},
                    {"value": "kelp", "label": "Emerald Kelp"},
                    {"value": "twilight", "label": "Bioluminescent"},
                    {"value": "midnight", "label": "Moonlit Reef"},
                    {"value": "abyss", "label": "Midnight Abyss"},
                ],
                "default": "auto",
            },
            {
                "key": "life", "label": "Tank life", "type": "choice",
                "choices": [
                    {"value": "calm", "label": "Calm"},
                    {"value": "lively", "label": "Lively"},
                    {"value": "bustling", "label": "Bustling"},
                ],
                "default": "lively",
            },
            {
                "key": "decor", "label": "Reef style", "type": "choice",
                "choices": [
                    {"value": "coral", "label": "Coral"},
                    {"value": "kelp", "label": "Kelp"},
                    {"value": "sunken", "label": "Sunken"},
                ],
                "default": "coral",
            },
            {
                "key": "feeding", "label": "Feeding", "type": "choice",
                "choices": [
                    {"value": "off", "label": "Off"},
                    {"value": "auto", "label": "Auto"},
                    {"value": "frenzy", "label": "Frenzy"},
                ],
                "default": "auto",
            },
            {
                "key": "surprises", "label": "Surprises", "type": "choice",
                "choices": [
                    {"value": "off", "label": "Off"},
                    {"value": "rare", "label": "Rare"},
                    {"value": "often", "label": "Often"},
                ],
                "default": "rare",
            },
            {"key": "bubbles", "label": "Bubbles", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.0, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "falling": {
        "module": "demo_falling", "params": {}, "title": "Falling Sand", "kind": "ambient",
        "max_brightness": 0.09, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "mode", "label": "Pour style", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "depth_piles", "label": "Depth Piles"},
                    {"value": "horizontal_layers", "label": "Horizontal Strata"},
                    {"value": "simultaneous_piles", "label": "Simultaneous Piles"},
                ],
                "default": "cycle",
            },
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Auto Cycle"},
                    {"value": "sunset", "label": "Sunset Dunes"},
                    {"value": "quartz", "label": "Bioluminescent Quartz"},
                    {"value": "nordic", "label": "Nordic Prism"},
                    {"value": "zen", "label": "Zen Garden"},
                    {"value": "hearth", "label": "Autumn Hearth"},
                    {"value": "cyberpunk", "label": "Cyberpunk Neon"},
                    {"value": "meadow", "label": "Pastel Meadow"},
                    {"value": "oasis", "label": "Desert Oasis"},
                ],
                "default": "auto",
            },
            {
                "key": "drain", "label": "Drain style", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "Cycle All"},
                    {"value": "hourglass", "label": "Hourglass Funnel"},
                    {"value": "trapdoor", "label": "Gravity Trapdoor"},
                    {"value": "dissolve", "label": "Stardust Dissolve"},
                ],
                "default": "cycle",
            },
            {"key": "speed", "label": "Pour speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "lava": {
        "module": "demo_lava", "params": {}, "title": "Lava Lamp", "kind": "ambient",
        "max_brightness": 0.16, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "classic", "label": "Classic Magma"},
                    {"value": "thermal", "label": "Thermal Shift"},
                    {"value": "sunset", "label": "Coral Sunset"},
                    {"value": "ocean", "label": "Abyssal Teal"},
                    {"value": "toxic", "label": "Reactor Slime"},
                    {"value": "amethyst", "label": "Plasma Violet"},
                    {"value": "cycle", "label": "Auto Cycle"},
                ],
                "default": "classic",
            },
            {"key": "wax_color", "label": "Wax color", "type": "color", "nullable": True, "default": None},
            {"key": "liquid_color", "label": "Liquid color", "type": "color", "nullable": True, "default": None},
            {
                "key": "vessel", "label": "Vessel", "type": "choice",
                "choices": [
                    {"value": "bottle", "label": "Bottle"},
                    {"value": "full", "label": "Full Panel"},
                ],
                "default": "bottle",
            },
            {"key": "pc_link", "label": "React to PC", "type": "bool", "default": True},
            {"key": "heat", "label": "Base heat", "type": "number", "min": 0.4, "max": 2.0, "step": 0.1, "unit": "x", "default": 1.0},
            {
                "key": "viscosity", "label": "Wax flow", "type": "choice",
                "choices": [
                    {"value": "calm", "label": "Calm"},
                    {"value": "normal", "label": "Normal"},
                    {"value": "lively", "label": "Lively"},
                ],
                "default": "normal",
            },
            {"key": "bubbles", "label": "Fizz bubbles", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "aurora": {
        "module": "demo_aurora", "params": {}, "title": "Aurora", "kind": "ambient",
        "max_brightness": 0.30, "hdr": True, "needs_pc": False,
        "options": [
            {
                "key": "palette", "label": "Palette", "type": "choice",
                "choices": [
                    {"value": "nordic", "label": "Nordic Green"},
                    {"value": "solar_storm", "label": "Solar Storm"},
                    {"value": "arctic", "label": "Arctic Ice"},
                    {"value": "emerald_gold", "label": "Emerald & Gold"},
                    {"value": "cycle", "label": "Auto Cycle"},
                ],
                "default": "nordic",
            },
            {"key": "pc_link", "label": "React to music", "type": "bool", "default": True},
            {"key": "reactivity", "label": "Music reactivity", "type": "number", "min": 0.3, "max": 2.0, "step": 0.1, "unit": "x", "default": 1.0},
            {
                "key": "activity", "label": "Solar activity", "type": "choice",
                "choices": [
                    {"value": "calm", "label": "Calm"},
                    {"value": "normal", "label": "Normal"},
                    {"value": "storm", "label": "Storm"},
                ],
                "default": "normal",
            },
            {"key": "reflection", "label": "Water reflection", "type": "bool", "default": True},
            {"key": "stars", "label": "Stars", "type": "bool", "default": True},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "marquee": {
        "module": "demo_marquee", "params": {}, "title": "Marquee", "kind": "ambient",
        "max_brightness": 0.18, "hdr": False, "needs_pc": False,
        "options": [
            {"key": "message", "label": "Message", "type": "text", "max_len": 200, "default": "Hello from Lumitron {heart}",
             "placeholder": "Use | between messages, {sun} {heart} for icons", "group": "Content"},
            {"key": "show_time", "label": "Time & date", "type": "bool", "default": True, "group": "Content"},
            {"key": "clock_24h", "label": "24-hour time", "type": "bool", "default": False, "show_if": {"show_time": True},
             "group": "Content"},
            {"key": "weather", "label": "Weather", "type": "bool", "default": True, "group": "Live info"},
            {"key": "location", "label": "Location", "type": "text", "max_len": 40, "default": "",
             "placeholder": "ZIP, postcode or city (weather, local news)", "group": "Live info"},
            {
                "key": "units", "label": "Units", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Automatic"},
                    {"value": "f", "label": "Fahrenheit"},
                    {"value": "c", "label": "Celsius"},
                ],
                "default": "auto", "show_if": {"weather": True}, "group": "Live info",
            },
            {
                "key": "news", "label": "News", "type": "choice",
                "choices": [
                    {"value": "off", "label": "Off"},
                    {"value": "bbc", "label": "BBC World"},
                    {"value": "npr", "label": "NPR"},
                    {"value": "guardian", "label": "Guardian"},
                    {"value": "aljazeera", "label": "Al Jazeera"},
                    {"value": "nyt", "label": "NY Times"},
                    {"value": "cnbc", "label": "CNBC"},
                    {"value": "ars", "label": "Ars Technica"},
                    {"value": "verge", "label": "The Verge"},
                    {"value": "wired", "label": "Wired"},
                    {"value": "science", "label": "ScienceDaily"},
                    {"value": "espn", "label": "ESPN"},
                    {"value": "hn", "label": "Hacker News"},
                    {"value": "local", "label": "Local news"},
                    {"value": "custom", "label": "Custom"},
                ],
                "default": "off", "group": "Live info",
            },
            {"key": "feed_url", "label": "Feed URLs", "type": "text", "max_len": 400, "default": "",
             "placeholder": "One or more RSS/Atom URLs (space or | separated)", "show_if": {"news": "custom"},
             "group": "Live info"},
            {
                "key": "style", "label": "Motion", "type": "choice",
                "choices": [
                    {"value": "ticker", "label": "Ticker"},
                    {"value": "cards", "label": "Cards"},
                    {"value": "departure", "label": "Departure board"},
                    {"value": "stacked", "label": "Vertical sign"},
                    {"value": "drum", "label": "Rotating drum"},
                    {"value": "wave", "label": "Wave"},
                    {"value": "diagonal", "label": "Diagonal"},
                ],
                "default": "ticker", "group": "Look",
            },
            {"key": "dashboard", "label": "Dashboard", "type": "bool", "default": False, "group": "Look"},
            {
                "key": "orientation", "label": "Reading direction", "type": "choice",
                "choices": [
                    {"value": "upright", "label": "Upright"},
                    {"value": "left", "label": "Tilted left"},
                    {"value": "right", "label": "Tilted right"},
                ],
                "default": "upright", "group": "Look",
            },
            {
                "key": "font", "label": "Font", "type": "choice",
                "choices": [
                    {"value": "auto", "label": "Automatic"},
                    {"value": "tiny", "label": "Tiny 3x5"},
                    {"value": "classic", "label": "Classic 5x7"},
                    {"value": "bold", "label": "Bold 6x7"},
                    {"value": "tall", "label": "Tall 5x11"},
                    {"value": "big", "label": "Big 10x14"},
                ],
                "default": "auto", "group": "Look",
            },
            {
                "key": "theme", "label": "Theme", "type": "choice",
                "choices": [
                    {"value": "amber", "label": "Amber LED"},
                    {"value": "broadway", "label": "Broadway"},
                    {"value": "neon", "label": "Neon"},
                    {"value": "matrix", "label": "Matrix"},
                    {"value": "ice", "label": "Ice"},
                    {"value": "sunset", "label": "Sunset"},
                    {"value": "rainbow", "label": "Rainbow"},
                    {"value": "vaporwave", "label": "Vaporwave"},
                    {"value": "custom", "label": "Custom color"},
                ],
                "default": "amber", "group": "Look",
            },
            {"key": "color", "label": "Text color", "type": "color", "default": [255, 180, 60],
             "show_if": {"theme": "custom"}, "group": "Look"},
            {"key": "smooth", "label": "Smooth motion", "type": "bool", "default": True, "group": "Look"},
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.25, "max": 3.0, "step": 0.25, "unit": "x",
             "default": 1.0, "group": "Look"},
            {"key": "hold", "label": "Pause on fit", "type": "number", "min": 0, "max": 10, "step": 0.5, "unit": "s",
             "default": 3, "group": "Look"},
        ],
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
        "options": [
            {
                "key": "palette", "label": "Theme", "type": "choice",
                "choices": [
                    {"value": "starlight", "label": "Starlight"},
                    {"value": "aurora", "label": "Aurora"},
                    {"value": "ember", "label": "Ember"},
                    {"value": "prism", "label": "Prism"},
                    {"value": "pixie", "label": "Pixie Dust"},
                    {"value": "sakura", "label": "Sakura"},
                    {"value": "cyber", "label": "Cyber Neon"},
                    {"value": "ocean", "label": "Bioluminescent"},
                ],
                "default": "starlight",
            },
            {
                "key": "trail_style", "label": "Trail style", "type": "choice",
                "choices": [
                    {"value": "stardust", "label": "Stardust"},
                    {"value": "falling_dust", "label": "Falling Dust"},
                    {"value": "embers", "label": "Rising Embers"},
                    {"value": "ribbon", "label": "Silk Ribbon"},
                    {"value": "confetti", "label": "Confetti"},
                ],
                "default": "stardust",
            },
            {
                "key": "click_effect", "label": "Click sparkle", "type": "choice",
                "choices": [
                    {"value": "starburst", "label": "Starburst"},
                    {"value": "shockwave", "label": "Shockwave"},
                    {"value": "fountain", "label": "Fountain"},
                    {"value": "supernova", "label": "Supernova"},
                    {"value": "cross", "label": "Star Cross"},
                    {"value": "off", "label": "Off"},
                ],
                "default": "starburst",
            },
            {
                "key": "mirror", "label": "Symmetry", "type": "choice",
                "choices": [
                    {"value": "none", "label": "Off"},
                    {"value": "horiz", "label": "Mirror"},
                    {"value": "quad", "label": "Quad"},
                ],
                "default": "none",
            },
            {"key": "persistence", "label": "Trail persistence", "type": "number", "min": 0, "max": 100, "step": 5, "unit": "%", "default": 50},
            {"key": "sparkles", "label": "Sparkle amount", "type": "number", "min": 0.0, "max": 2.0, "step": 0.25, "unit": "x", "default": 1.0},
            {"key": "idle_bounce", "label": "Idle bounce", "type": "number", "min": 0, "max": 300, "step": 5, "unit": "s", "default": 60},
            {"key": "sens", "label": "Sensitivity", "type": "number", "min": 0.25, "max": 2.5, "step": 0.05, "unit": "x", "default": 1.0},
        ],
    },
    "wordmark": {
        "module": "demo_wordmark", "params": {}, "title": "Lumitron", "kind": "ambient",
        "max_brightness": 0.20, "hdr": False, "needs_pc": False,
        "options": [
            {
                "key": "pattern", "label": "Pattern", "type": "choice",
                "choices": [
                    {"value": "cycle", "label": "All, in turn"},
                    {"value": "power_on", "label": "Power on"},
                    {"value": "wave", "label": "Wave"},
                    {"value": "sweep", "label": "Colour sweep"},
                    {"value": "sparkle", "label": "Sparkle"},
                    {"value": "scan", "label": "Scanline"},
                    {"value": "breathe", "label": "Breathe"},
                ],
                "default": "cycle",
            },
            {"key": "speed", "label": "Speed", "type": "number", "min": 0.1, "max": 2.0, "step": 0.05, "unit": "x", "default": 1.0},
            {
                "key": "layout", "label": "Layout", "type": "choice",
                "choices": [
                    {"value": "alternate", "label": "Alternate"},
                    {"value": "horizontal", "label": "Horizontal"},
                    {"value": "vertical", "label": "Vertical"},
                ],
                "default": "alternate",
            },
        ],
    },
    "static_color": {
        "module": "demo_static_color", "params": {}, "title": "Static color", "kind": "ambient",
        "max_brightness": 0.10, "hdr": False, "needs_pc": False,
        "options": [
            {"key": "color", "label": "Color", "type": "color", "default": [255, 140, 60]},
            {"key": "h_color", "label": "Horizontal gradient", "type": "color", "nullable": True, "default": None},
            {"key": "v_color", "label": "Vertical gradient", "type": "color", "nullable": True, "default": None},
            {
                "key": "blend", "label": "Blend", "type": "choice",
                "choices": [
                    {"value": "average", "label": "Average"},
                    {"value": "multiply", "label": "Multiply"},
                    {"value": "screen", "label": "Screen"},
                    {"value": "add", "label": "Add"},
                ],
                "default": "average", "show_if": ["h_color", "v_color"],
            },
        ],
    },
    # Cycles through the other scenes, one per round (lumitron_coord picks them; random_pool() below). Never run as a
    # module itself: the coordinator always resolves it to a real scene, so module/max_brightness are placeholders.
    "random": {
        "module": "scenes", "params": {}, "title": "Random", "kind": "ambient",
        "max_brightness": 0.0, "hdr": False, "needs_pc": False,
        "options": [
            {"key": "duration", "label": "Time per scene", "type": "number", "min": 5, "max": 600, "step": 5, "unit": "s", "default": 30},
        ],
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
RANDOM_SCENE = "random"
RANDOM_DEFAULT_S = 30


def random_pool():
    """Scenes "random" cycles through: every ambient and clock scene but blank, marquee and itself.
    Live scenes (screen mirror, mouse) need the PC streaming to them, and notify scenes are never selectable."""
    return [n for n, e in SCENES.items()
            if e.get("kind") in ("ambient", "clock") and n not in ("blank", "marquee", RANDOM_SCENE)]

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
