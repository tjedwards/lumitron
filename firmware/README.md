# Lumitron firmware -- MicroPython for the LED panel

An interactive MicroPython visual display and desktop companion built on a WS2812 (NeoPixel) LED grid (21x31 by default; 11x16 and 21x32 profiles too), driven by a Waveshare ESP32-S3-Zero.

## Development rules
- No LaTEX formatting, use ASCII only.
- **Viper only with the proven pattern; never `@micropython.native`.** Measured 2026-12-03 (`tests/test_platform.py`, MicroPython v1.29.0): 9 demos run `@micropython.viper` kernels on the board fine. Hard panics (USB-CDC REPL drops with `Connection has been closed.`, no traceback) came from `@micropython.native` and from viper functions with wide signatures/complex locals. Safe pattern: at most ~4 args (pack ints in an `array("i")`, pass buffers in a tuple), `ptr8/ptr16/ptr32` access, build inside `try/except` with a self-test against the pure-Python version, and keep the Python fallback (see `lumitron_out._build_flush`). Runtime `micropython.native(fn)` calls are dead code (they fall back to bytecode).
- **Enforce power limits before `np.write()`:** When implementing an Automatic Current Limiter (ACL), check the frame's estimated current *before* transmitting and re-flush at the throttled scale on the same frame rather than waiting for the next frame. Keep `BRIGHTNESS = 0.02` for USB-safe defaults, or enforce `MAX_CURRENT_MA` (typically 2500-3000 mA) for Molex `+5V` builds.
- **Judge looks with an LED-accurate preview, not raw sRGB:** pass frames through the real output LUT, then re-encode linear PWM back to the screen (`255 * (pwm / peak) ** (1/2.2)`). A plain sRGB preview hid the washed-out contrast problem; see "Panel Rendering Notes" below.
- **Read "Panel Rendering Notes (Lessons Learned)" before changing tone curves, blending, motion or art for the 21-column panels.** Most numbers there were measured from photos/video of the real panel.

---

## Hardware Configuration

### Microcontroller
- **Board:** Waveshare ESP32-S3-Zero
- **Chip:** ESP32-S3 (Dual-core 240 MHz, 4MB Flash, USB-C)
- **Data Pin:** `GP1` (Pad 4 on the PCB)
- **Logic Level:** 3.3V GPIO driving WS2812 data input directly

### LED Matrix Layout
- **Dimensions:** 11 Columns x 16 Rows
- **Total LEDs:** 176 LEDs
- **Wiring Topology:** Serpentine / Zig-zag column routing
- **Origin (Pixel 0):** **Bottom-Left** corner

Coordinate index formula:
```python
def get_pixel_index(x, y):
    if x % 2 == 0:
        return x * 16 + y
    else:
        return x * 16 + (15 - y)
```

### New Panel Builds (21-Column On-Edge Interleaved Ribbon)
Extended higher-resolution builds using a single continuous RGB LED ribbon wound on-edge (indirect lighting) with interleaved half-pitch columns and a sacrificial U-turn row along the top:

| Profile | Visible Grid | Sacrificial Row | LEDs / Column | Total LEDs | Origin (LED 0) | Status |
|---|---|---|---|---|---|---|
| `11x16` | 11 cols x 16 rows (176 px) | None | 16 (standard serpentine) | 176 | Bottom-Left | Original build |
| `21x31` | 21 cols x 31 rows (651 px) | Top (32nd row) | 32 (16 up + 1 sac + 15 down) | 672 | Bottom-Right | Installed prototype |
| `21x32` | 21 cols x 32 rows (672 px) | Top (33rd row) | 33 (16 up + 1 sac + 16 down) | 693 | Bottom-Right | Production builds |

- **Origin (LED 0):** **Bottom-Right** (`x = NUM_COLS - 1, y = 0`, where `x = 0` is left and `y = 0` is bottom)
- **Sacrificial Row:** 1 unmapped LED at the **top** of each column (offset `16` within every column, kept off) for the ribbon U-turn
- **Wiring Path (identical for every column, right to left):**
  1. Starts at the bottom of the column (`y = 0`) and steps **up** every other pixel (`y = 0, 2, 4, ..., 30`, offsets `0..15`).
  2. Wraps around the **top** through the **1 sacrificial LED** (offset `16`, kept off).
  3. Travels **top-down** lighting the interleaved remaining pixels (`y = 29, 27, ..., 1` for `21x31`; `y = 31, 29, ..., 1` for `21x32`; ending at offset `LEDS_PER_COL - 1`).
  4. Bends back on itself at the bottom to start the next column to the left (`x - 1`) at `y = 0`.

Coordinate index formula (works for both `21x31` and `21x32`, with `x = 0` at left and `y = 0` at bottom):
```python
def get_pixel_index(x, y):
    col = (NUM_COLS - 1) - x
    base = col * LEDS_PER_COL
    if y % 2 == 0:
        return base + (y // 2)
    else:
        return base + (LEDS_PER_COL - 1) - (y // 2)
```

- **Power Bus Note:** Because `672-693` LEDs (~3.8x-3.9x longer than 176) have ~15x higher trace voltage drop, run a `5V` + `GND` bus (18-20 AWG) along the top sacrificial row with periodic taps (e.g., every 5-6 columns), fed directly from the fused Molex `+5V` rail (7.5A-8A fuse).
- **MicroPython Optimization Notes for Future Ports:** At `672-693` LEDs, `np.write()` alone takes ~20-21 ms (`30 us` per LED), so keep per-frame Python math lean to maintain 20-35+ FPS:
  1. **Precompute index lookups:** Build a flat `IDX_FLAT` tuple once at startup (`devices.build_index_table(cfg)`) instead of calling `get_pixel_index(x, y)` per pixel every frame.
  2. **Avoid per-pixel trig & tuple allocations:** Precompute static geometry/trig (`sin`, `cos`, `dist`) or hoist time-varying trig outside the pixel loop, and use flat lists instead of nested 2D tuple lookups.
  3. **Use precomputed color LUTs:** Replace per-pixel `lerp_color()` and `BRIGHTNESS` float scaling with small pre-scaled RGB lookup tables (e.g., 32 entries).
  4. **Skip unchanged dark pixels:** Track `prev_lit` (`bytearray`) so you only write `(0, 0, 0)` when a pixel turns off, rather than writing all 651-672 pixels every frame.
  5. **Pace to target frame time:** Sleep only `max(0, FRAME_DELAY_MS - elapsed_ms)` after rendering/writing rather than a fixed delay.
  6. **Viper with care, never `@micropython.native` on ESP32-S3:** `@micropython.native` panics on first invocation, and `@micropython.viper` with >4 args or complex locals panics at self-test (both drop the USB-CDC REPL with `Connection has been closed.` and zero traceback). Small viper kernels with packed params + a self-test + Python fallback work (9 demos use them; see the Agent Instructions above). Pure Python bytecode is plenty fast for 25-40 FPS when you precompute an `array("H")` of `idx * 3` byte offsets, iterate `for o in idxb:`, and write directly into `np.buf` with a `bytearray` LUT and GRB fast path (`nb[o] = g; nb[o + 1] = r; nb[o + 2] = b`). Also call `gc.collect()` on scene/mode transitions to avoid heap fragmentation during long runs.

### Device Identification (`device.json`)
Each panel has its own permanently attached Waveshare ESP32-S3-Zero. Which profile it drives is stored on the board itself in `device.json` (written at provisioning; gitignored and never part of an update bundle), so no per-board data lives in the repo:

```json
{"name": "panel-01", "profile": "21x31"}
```

Optional keys: `pin`, `notes`, `status_led` (`{"pin": 21, "order": "rgb"}`, `null` = no LED) and `power`. Without `device.json` the board falls back to `DEFAULT_PROFILE` (`21x31`) in `devices.py`. The factory chip ID (`machine.unique_id()`) is still reported as `device_id` in `BPONG` and `state`.

Profiles: `21x31` (21x32 total rows, 31 usable, bottom-right origin, sacrificial row along top), `21x32` (21x33 total, 32 usable), `11x16`.

#### Registering a New Panel
1. Write `device.json` with the panel's profile and upload it: `mpremote fs cp device.json :device.json`.
2. (Optional) print the factory ID from the REPL: `import binascii, machine; print(binascii.hexlify(machine.unique_id()).decode())`.
3. In scripts, resolve the active panel at startup via:
   ```python
   import devices
   cfg = devices.get_device_config()
   idx_flat = devices.build_index_table(cfg)
   ```
   On desktop Python, set `LUMITRON_PROFILE=21x32` (or pass `profile_override="21x32"`) to preview any panel size in the terminal simulator. Calling `get_device_config()` also runs `devices.seed_rng()`, seeding `random` from the ESP32-S3 hardware TRNG (`os.urandom(4)`) mixed with `ticks_us()` so cold boots don't repeat the same starting theme or sequence.

### Local Secrets (WiFi & API Keys)
Credentials and local-only settings (such as WiFi SSID/password and timezone offset for `demo_time.py` and `demo_mouse.py`) live in `local_secrets.py` (gitignored).
1. Copy `local_secrets.example.py` to `local_secrets.py` and fill in your values.
2. Upload `local_secrets.py` (and `lumitron_mouse.py` for interactive mouse scripts, `lumitron_parallax.py` for the forest/desert scenes) once to ESP32 flash alongside `devices.py`.
3. Never commit `local_secrets.py`; named `local_secrets.py` (not `secrets.py`) to avoid colliding with Python 3's built-in `secrets` stdlib module on desktop.

---

## Power & Electrical Architecture

### Power Source: Motherboard / ATX 5V Rail
The matrix 5V power (`+5V`) and Ground (`GND`) are connected directly to the computer motherboard/PSU 5V rail, with a shared common ground to the ESP32-S3-Zero.

### Amperage & Power Capacity
| Metric | Specification |
|---|---|
| **PSU 5V Rail Capacity** | Typically **15A to 30A** (75W - 150W) |
| **Matrix Quiescent Draw (All Dark)** | ~105 mA on `11x16` (176 x 0.6 mA); ~403-416 mA on `21x31`/`21x32` (672-693 x 0.6 mA) |
| **Matrix Full Load (100% White @ 255, 255, 255)** | ~10.5 Amps (176 x 3 x 20 mA) |
| **Typical Animation Draw (@ 8%-20% Brightness)** | ~300 mA - 1.2 A |
| **Paparazzi Full-Strobe Bursts** | ~1.5 A - 3.5 A instantaneous bursts |

### Why Dedicated 5V Rail Power Matters
1. **Unlocks Full Strobe Brightness:** Scripts like `demo_papparazzi.py` can fire blinding 100% white flashes (`255, 255, 255`) without browning out the microcontroller or tripping USB port current limits.
2. **Superior Sub-Pixel Smoothness:**
   - At USB-budgeted brightness (`BRIGHTNESS = 0.02`), an LED channel only had **~5 discrete levels** (255 * 0.02 ~ 5), making smooth fades difficult.
   - At `BRIGHTNESS = 0.08` to `0.20`, each channel has **20 to 51 discrete levels**, providing 4x-10x finer quantization for silky, continuous sub-pixel motion and fade trails.
3. **No Power Throttling:** Multi-beam crossing points in `demo_scan.py` can additively blend to peak saturation without needing aggressive current scaling.

> **Safety Note:** When drawing multiple amps during bright animations, ensure 5V and GND feeder wires are adequately gauged (20-22 AWG or heavier recommended) to prevent voltage drop across the matrix.

---

## Included Scripts & Demos

All scripts support a dual-runtime, ESP32/micropython and desktop terminal with 24-bit color ASCII.

**Where they live:** the registered coordinator scenes (`demo_fire`, `demo_matrix`, `demo_forests`, `demo_desert`,
`demo_screenshot`, `demo_clock`, `demo_mouse`) and the runtime modules stay in `firmware/`; they are the panel bundle
(`BUNDLE_FILES` in `tools/bundle.py`, the only files `tools/build_mpy.py` builds and uploads by default). The other
standalone demos are in `archive/`, and the hardware test scripts (`test_*.py`) in `tests/`. Run an
archived demo on the desktop from its folder with the firmware modules on the path, e.g.
`cd archive && PYTHONPATH=.. python3 demo_tetris.py`, or on a board with `mpremote run archive/demo_tetris.py`.

Below are brief (1- to 2-sentence) overviews of each.

### 1. `demo_scan.py` -- Multi-Angle Directional Scan with Paint Canvas
A sub-pixel scan line simulation supporting horizontal, vertical, and diagonal sweeps.

### 2. `demo_papparazzi.py` -- Press Camera Strobe Simulation
Simulates the media scrum of press photographers firing camera flashes at a celebrity.

### 3. `demo_time.py` -- Digital Desktop Clock
A feature-complete 24h / 12h digital clock designed for the 11x16 grid with several themes. Connects to configured WiFi and synchronizes hardware RTC via NTP with a scanning connection animation.

### 4. `demo_fire.py` -- 2D Cellular Fire Simulation
Dynamic hearth fire simulation featuring convective heat diffusion, cooling decay, flame turbulence, and drifting ember sparks. First scene ported to the shared async runtime (see below; fixed-point heat + noise table + viper kernels: 37 FPS on 21x31): requires `devices.py` + the `lumitron_*` runtime modules on the board; params `brightness` (default 0.06) and `gamma` (2.2, or 1.0 for the old linear look).

### 5. `demo_matrix.py` -- Matrix Digital Rain
Phosphor green falling digital rain streams with brilliant pale green/white leading heads and fading tails.

### 6. `demo_leds.py` -- Hardware & Mapping Diagnostic
Basic strip diagnostic for testing pixel orientation, snake column routing, and HSV color cycling.

### 7. `demo_tetris.py` -- Autonomous Tetris Spectator Mode
Self-playing Tetris engine with heuristic AI (Dellacherie / Yiyuan Lee model).

### 8. `demo_burning_paper.py` -- Holes Burning Through Paper Simulation
Simulates organic holes burning through sheets of paper with varied oxygenation and merging burns.

### 9. `demo_skycolor.py` -- Retro Sunset Beach & Ocean Wave Simulation
Simulates a serene, ambient sunset on the beach with a gentle wave simulation and dynamic sky reflection.

### 10. `demo_blackcat.py` -- Black Cat Watching Cityscape Simulation
Simulates a peaceful pixel art scene of a black cat perched on a balcony ledge overlooking a distant metropolis.

### 11. `demo_falling.py` -- Multi-Layer Falling Sand Cellular Automaton
Simulates a classic falling sand cellular automaton with three distinct artistic animation modes.

### 12. `demo_racing_stripes.py` -- Racing Stripes Canvas Painting Simulation
Simulates high-speed 3-color racing stripes painting across the matrix canvas from random directions and with random aesthetically-matched colors.

### 13. `demo_geometric.py` -- Ambient Geometric Flows & Morphing Patterns
Simulates continuous, randomized, elegant geometric patterns in slow, pleasant flows of motion.

### 14. `demo_aquarium.py` -- Relaxing Lo-Fi Desktop Aquarium Simulation
Simulates a serene, ambient porthole view into a tranquil aquarium featuring tiny iridescent schooling tetras, majestic slow background fish, swimming cruisers, drifting air bubbles, swaying deep kelp, and gentle caustic water light shafts.

### 15. `demo_zigzag.py` -- Smooth Gradient Zig-Zag & Arc Chasers with Dynamic Transitions
Simulates subtle, elegant lead lines  gliding across the 11x16 display. Parallel chaser lines hug its path with continuous, cosine-eased smooth color gradients.

### 16. `demo_tapestry.py` -- Illuminated Evolving Left-to-Right Scrolling Tapestry
Simulates a richly dyed silk and gold-brocade textile tapestry gliding left to right across the matrix through 16 historic weaving motifs (including Persian ogee medallions, Japanese Seigaiha ocean waves, Celtic 3D braids, Moroccan Zellige mosaics, Florentine Bargello flame-stitch, and William Morris botanical vines) and 12 jewel-toned palettes separated by ornamental woven dividers. Uses the panel-tuned gamma 2.2 LUT, hue guard, polarity-aware quarter-pixel sub-pixel scrolling (`SUBSTEPS = 4`), raking gallery silk sheen with HDR metallic-thread glints, and a pre-transmit Automatic Current Limiter.

### 17. `demo_breakout.py` -- Autonomous Breakout Spectator Mode & Matrix Arcade Engine
Simulates an exciting, self-playing arcade Breakout game designed for the 11x16 display.

### 18. `demo_newtons_cradle.py` -- 16-Ball Newton's Cradle & Harmonic Wave Engine with Chromatic Phosphor Trails
Simulates the horizontal x-axis motion of 16 swinging balls along the 16 rows of the 11x16 display.

### 19. `demo_downwell.py` -- Autonomous Downwell Spectator Mode & Gunboot Well Diver
Simulates an autonomous reduced-resolution homage to Downwell with balanced combat engagement and side-room exploration. Features downward gunboot recoil hovering to align stomps, side caves with treasure chests and relics, aerial kill combos, gem magnets, GEM HIGH overdrive, multi-biome palette transitions, and in-well wall HUDs.

### 20. `demo_stripes.py` -- Peaceful Harmonious Horizontal Stripes & Tonal Flow Engine
Features horizontal bars in harmonious color sequences slowly moving from the bottom to the top of the display in a peaceful progression. Gracefully alternates between monochromatic sequences of shades/tints of the same color family and harmonious multi-color themes using continuous gradual gradient flows and soft undulating palettes that eliminate sudden contrast changes and wrap-around jumps.

### 21. `tests/test_fill.py` -- Soothing Screen-Filling Choreography & Ambient Flow Engine
Repeatedly fills the screen using an imaginative catalog of 16 distinct fill methods (inward & outward spirals, directional horizon wipes, Voronoi droplet spots, granular falling sand dunes, sliding polyomino puzzle blocks, camera iris apertures, sloshing water tides, organic frost crystal percolation, cascading rain puddles, unfolding Venetian blinds, 360-degree radar sweeps, blue-noise stardust dither, boustrophedon zen snake, interlocking dual zippers, and concentric pond ripples). Each method draws directly on top of the previous pattern without fading out or blanking, using pure, calming palette colors (sage eucalyptus, ocean twilight, lavender mist, desert terracotta, nordic glacier, matcha, and cedar hearth) with zero sparkles, bubbles, or white leader pixels.

### 22. `demo_spin.py` -- Hypnotic Spinning Pixels & Chromatic Vortex Simulation
Features pixels spinning around the central pixel in pleasing, ever-shifting color combinations. Includes 8 distinct procedural spinning engines (multi-arm vortex spirals, harmonic orbital carousels with Keplerian speeds, curved pinwheel galaxies, celestial comet swarms, 360-degree radar beacons, hypnotic yin-yang dual-vortices, chromatic prism wheels, and cosmic relativistic pulsar jets). The central pixel at (5, 8) and (5, 7) acts as a radiant pulsing anchor around which pixels orbit, accompanied by 12 curated color palettes with continuous chromatic drift, kinetic alternating rotation, and silky cross-dissolves.

### 23. `demo_spinlines.py` -- Harmonious Converging & Rotating Gradients Simulation
Moves vertical lines at slightly different rates on the 11x16 display with harmonious, calming color gradients that periodically converge into level horizontal lines. As the movement slows to a complete, tranquil stop, the resulting horizontal lines smoothly spin around the matrix center into vertical lines, continuously alternating between vertical and horizontal spin cycles with C1-continuous motion and seamless, low-contrast palette evolution.

### 24. `demo_mouse.py` -- Interactive Sparkling Mouse Trails (UDP)
Connects to WiFi using the top-row cyan scanning startup animation (`lumitron_mouse.py`) and listens on UDP port `5005` for coalesced mouse motion and clicks streamed from the host app (`host/`). Moving the mouse paints luminous, color-drifting trails and twinkling stardust that fade slowly over time; left-click triggers a sparkle starburst, right-click cycles palettes, middle-click clears the canvas, and scroll shifts hue. **Offline fallback:** if no mouse packet arrives for 3 s (PC asleep or link lost; param `offline_ms`, `0` disables), the cursor detaches and bounces around the panel at a gentle speed, throwing a small spark burst at each edge hit; the trail keeps decaying and the cursor stays lit instead of fading to a dark panel. The first packet that arrives hands control straight back to the PC from the current bounce position (no jump). Note that the PC daemon must keep sending packets (at least a periodic keepalive) while it is awake, otherwise a motionless mouse also reads as silence.

### 25. `demo_forests.py` -- Side-Scrolling Parallax Forest Walk
An endless pixel-art forest walk with a sky backdrop plus four parallax layers (misty far trunks and light curtains, mid trunks/bushes/vines, big near trunks with roots/ferns/saplings, and fast dark foreground silhouettes), light shafts, and fireflies (with HDR-bright cores), motes, or falling leaves. Rare surprises: a small bird flitting between branches, a pair of eyes glowing and blinking in the undergrowth that duck away as you pass, and now and then an owl peering out of a tree hollow (blinking, winking, turning its head). All assets are generated procedurally and cached per column, and four themes (Teal Hollow, Blue Mist, Verdant Grove, Amber Autumn) rotate with crossfades; set `LUMITRON_FOREST="Blue Mist"` on desktop (or `FIXED_THEME`) to stay on one. Requires `lumitron_parallax.py`.

### 26. `demo_desert.py` -- Side-Scrolling Parallax Desert Journey
Same engine, desert content: drifting cumulus or dusk cloud streaks, hazy mountain ridges, Monument-Valley-style buttes, mesas, mittens, spires and hoodoos (fluted cap rock on scree cones, fading into haze with distance), volcanic peaks, canyon walls, glowing slickrock, slope-lit dunes with bright crests and rim-lit ripples, saguaro, prickly pear, barrel cactus, agave, dry brush, palms and boulders, plus birds (mostly gliding, flapping in occasional bursts), blowing sand and twinkling stars. A screen-fixed sun or moon is baked into the sky with a glow, and its core is driven HDR-bright wherever terrain or clouds aren't covering it. Themes: Canyon Noon, Mesa Day, Valley Glow, Dune Sunset, Butte Dusk, Desert Night (`LUMITRON_DESERT="Dune Sunset"` or `FIXED_THEME` to stay on one). Requires `lumitron_parallax.py`.

### 27. `demo_screenshot.py` -- Live Screen Mirror (UDP)
Shows a rectangle of the desktop picked with the screen selector in the host app (screen icon in the corner HUD, or `lumitron screen toggle`). Wheel sizes the box smoothly, Alt+wheel in whole panel multiples (1× = 1:1 physical pixels), Shift+wheel cycles samplers (Smooth linear-light average; Detail, the DPID detail-preserving downscale for photos/text/thin lines; Sharp; Pixel art, which detects the art's pixel grid, snaps the box and wheel steps to whole art pixels per LED (lossless at 1 art px/LED) and takes each cell's majority colour when zoomed further out; Pixel outline, the same but clearly darker outlines win their cells, for outlined sprites), Ctrl+wheel sets contrast (−8..+8 about mid-grey, also `lumitron screen contrast +1` while streaming); left-click freezes a still (sent before KDE dimming returns), right-click keeps the box streaming live after it disappears, Esc cancels. The desktop does all capture and resampling and sends only changed rows (Screen Protocol v1 on UDP `5006`, bands ≤1.4 KB so nothing IP-fragments, one settle refresh 0.5 s after motion stops, zero traffic while static). The panel applies the `demo_tapestry.py` tone curve (gamma 2.2, black point, shadow lift + hue guard) under a current limiter that keeps scaling down until the estimated draw fits `MAX_CURRENT_MA` before every `np.write()` (and blanks rather than overshoots if it ever cannot; mostly-white screens therefore show at roughly a quarter of `BRIGHTNESS`), holds the last image indefinitely, and answers discovery with a random boot ID so the desktop re-sends the image after a reboot. Shows a dim breathing monitor outline until the first frame. Requires `lumitron_net.py` (WiFi startup). `tests/test_screen_sender.py [host] [bars|sweep|clock|still] [secs]` exercises the protocol without the daemon.

### 28. `demo_torch.py` -- Wall Torch on a Stone Dungeon Wall
A pixel-art torch (wooden handle, brass band, smouldering pitch head) on slate stone bricks. The flame is a teardrop heat profile carved by two octaves of upward-scrolling, vertically interpolated noise (sub-pixel smooth), leaning with slow drafts and shedding small tongues; its hottest core and occasional rising embers are HDR. Smoke leaves the tip as a soft ribbon (bilinear puffs accumulated in a density buffer, composited once per pixel) that curls through a travelling draft field. The torchlight is real lighting: every stone pixel has a bevel normal and is Lambert-lit by a point light in front of the wall (squared falloff), so highlights slide along brick edges as the flame sways while the far wall stays cool blue. All lighting is prebaked into an ambient frame plus 7 light-position frames; output is `lut_a[ambient] + lut_b[light_k] + lut_c[light_k+1]` in linear PWM, with flicker and the sub-position blend folded into cached LUTs (no per-frame `pow()`). Frames are stored lit-pixels-first so the three-slot pass walks only the ~450 torch-lit pixels; the unlit far wall is rewritten only where smoke/embers touched it (or when the ACL changes the ambient LUT). Shadow lift and hue guard are baked into the static ambient frame, so smoke blended over the wall never gets lifted into stray cyan specks. Pre-transmit ACL and a separate HDR budget as in the parallax scenes.

### 29. `demo_lava.py` -- Lava Lamp (optional PC telemetry on UDP 5009)
A brushed-metal base, a glass bottle and a heater coil on the glass floor (the HDR source: ~PWM 75 idle up to ~210 at full load). Two anchored, wobbling pool blobs and four large, deformable free blobs (three on 11x16; stretched by their vertical speed) warm near the coil, rise, stretch, pinch off from the molten pool, cool at the top and sink; they are metaballs summed on a half-resolution integer grid (64-entry kernel table, no sqrt/division in the loops), bilinearly upsampled and shaded through a per-palette LUT (translucent liquid, bright backlit meniscus rim, rich wax core, 8 height bands). The exterior stays black (the clock-overlay corner stays clean). Rare surprises: a super-blob pinch-off about every 2-3 min and a fizz train of bubbles about every 90 s. Options: palette (incl. `thermal` and `cycle`), `wax_color` and `liquid_color` (optional picked colours that override that part of any palette; the ramps are derived from the one colour, luminance-normalised so current stays in budget, liquid dimmed if needed to keep the wax readable), `vessel` (`bottle` or `full`), `pc_link`, `heat`, `viscosity`, `bubbles`, `speed`. **PC link (UDP `5009`, `lumitron_telemetry.py`, best effort, no token):** while the scene runs it owns the port and the PC sends `T 1 <cpu_x10> <temp_c_x10> <rx_kbs> <tx_kbs> <mem_x10>\n` at 2 Hz (`-1` = unavailable; other versions and malformed packets are ignored; `BPING\n` is answered with `BPONG T 1\n`). CPU load drives the heater power (more and faster blobs, bigger pinch-offs above ~85% sustained), CPU temperature drives the `thermal` palette (a slow virtual thermal model stands in when it is -1), network spikes release bubbles. Live values are blended in with an EMA; after 6 s without a packet the scene blends smoothly back to its standalone dual-sine heater, with no error indicators, and a failed bind simply runs standalone. Pure bytecode (no viper); about half the scene time of `demo_torch.py` in the desktop simulator (0.14 vs 0.29 ms per frame on 21x31, CPython).

### 30. `demo_aurora.py` -- Aurora Borealis (optional PC audio on UDP 5010)
Two overlapping northern-light curtains over a pitch-black jagged fjord ridge (1-3 rows, never lit) and a dim water reflection (2 rows, ~30% of the curtains' bright base, darker under tall peaks, rippling), under a few slow-twinkling stars that fade out wherever a curtain covers them. Each curtain is one shared 1-D picture: per column a fractional lower edge (two slow travelling sines, so the edge folds left and right; a fold seen edge-on glows brighter), a height, and a gain (gap envelope, drifting rays, 1-2-1 smoothed so rays read as 2-3 px shafts, not bars). All wave maths is per column from a 256-entry integer sine table, and the spatial phases come from static per-column sin / cos tables (angle addition), so a frame needs ~30 table sines instead of ~400. The pixels of a column are shaded through a prebuilt colour table indexed by the height above the lower edge (bright saturated base, a long fade through the palette's mid and tip colours into black); the pixel loops are plain lookups into `bytearray` tables with a saturating-add table for the second curtain (no per-pixel trig, no tuple allocation). The clock-overlay corner (top right) stays dark: curtains, stars and the shooting star never light it. Options: `palette` (`nordic` Nordic Green, `solar_storm`, `arctic`, `emerald_gold`, `cycle`; the colour tables are rebuilt only when a 1/16 crossfade or substorm tip-shift step changes), `pc_link`, `reactivity` (0.3..2.0), `activity` (`calm`, `normal`, `storm`: amplitude, event interval and substorm strength), `reflection`, `stars`, `speed`. Rare surprises, measured in simulation: a corona substorm about every 3-5 min (curtains surge and rise, folds speed up, the tips shift crimson / violet, HDR glints on the upper curtain), a shooting star every ~60-120 s (a four-pixel diagonal HDR streak in the upper sky) and a horizon ripple about every 90 s (a fast wave across the base). **PC link (UDP `5010`, `lumitron_audiolink.py`, best effort, no token):** while the scene runs it owns the port and the PC sends `A 1 <level> <flux> <b0> ... <b7>\n` (all integers 0..255; level = loudness after the host's slow AGC, flux = onset strength, b0..b7 = 8 log-spaced bands from 60 Hz to 7 kHz, b0 = bass) at ~30 Hz while sound is present and 2 Hz keepalives of zeros after 2 s of silence. Fewer than 12 fields, another version or a non-integer field are ignored, out-of-range values are clamped, extra trailing fields are ignored, `BPING\n` is answered with `BPONG A 1\n`. Each frame drains up to 16 queued packets, keeps the newest level / bands and the MAX flux (30 Hz onsets are not lost). Bass (b0-b1) surges curtain brightness and height, mids (b2-b5) speed up and deepen the folds, highs (b6-b7) throw glints (HDR) along the bright lower edge, a flux onset launches a bright HDR crest (up to 3 at once) that climbs the ribbons along the folded base, and each column's intensity is modulated by the band at its x position (a "living spectrum": 8 bands interpolated across the width, attack / decay EMAs, mapping drifting and mirrored between the two curtains, so it never reads as equalizer bars). A sustained loud passage (level EMA over 6 s above 0.7) can trigger a substorm. All audio values are boosts on top of the standalone picture and are blended in with an EMA: a silent stream looks exactly like standalone, 3 s without a packet (`LIVE_TIMEOUT_MS`) blends smoothly back over ~2 s with no error indicators, and a failed bind or `pc_link` off simply runs standalone. Pure bytecode (no viper); about 0.18 ms of Python per frame on 21x31 in the desktop simulator (CPython; `demo_lava.py` 0.15), ~230-280 mA average on the main rail standalone (~360 mA peak), ~650 mA average with a kick-drum stream (~1 A peaks, mostly the HDR crests; the limiter handles the USB rail).

### `lumitron_parallax.py` -- Shared Parallax Scene Engine
Upload once alongside `devices.py`. Holds the hardware/mock setup, layers and column caches, sky/sun/particles, the gamma LUT flush, HDR pass, current limiter and main loop (`run(themes, title, fixed_theme, env_var)`); demos only add object builders and themes. Tunables:
- `SUBSTEPS = 4`: sub-pixel scrolling. Each layer also caches 3 in-between columns per column, so layers glide in quarter-pixel steps instead of jumping a whole pixel. Interior texture blends are baked into the cache; partially covered silhouette edges are stored as small packed lists and composited live over whatever is actually behind them (no bright fringes from guessing the background). Only the farthest layer of a theme without a sun/moon glow bakes its edges against the sky gradient. Costs roughly 80 KB extra heap per live scene; on MicroPython `run()` drops to 2 or 1 automatically on small heaps and prints the choice.
- `BLEND_GAMMA_DARK = 1.0`, `BLEND_GAMMA_LIGHT = 1.6`, `BLEND_GAMMA = 1.25`: the space sub-pixel blends mix in (`s = (v/255)^gamma`; 1.0 = sRGB values, 2.2 = linear light). Silhouette edges pick their gamma by polarity against what is actually behind them: measured on the panel with `tests/test_subpixel.py`, dark features over lighter backgrounds keep the most contrast and pulse least at 1.0 (2.2 drops half-step dark lines to ~45% and pulses 33%), while light features over darker backgrounds pulse 19% at 1.0, 15% at 1.6 (the measurement noise floor, from an identical control stimulus) and 12% at 2.2, but 2.2 blooms ~32% wider versus +6% at 1.6. Interior texture blends use the in-between `BLEND_GAMMA`.
- `REPORT_S = 30`: on MicroPython the main loop prints FPS, Python ms per frame (steady vs crossfade, avg/max, excluding `np.write`), live edge pixels per frame, estimated mA and free heap every 30 s.
- `WALK_SPEED` (or env `LUMITRON_WALK=0.5`): global scroll speed; with sub-pixel steps slow speeds stay smooth.
- `BRIGHTNESS`, `LED_GAMMA`, `HDR_PEAK`/`HDR_BUDGET_MA`, `MAX_CURRENT_MA` as before.


### Coordinator (`coord_main.py`, `lumitron_coord.py`, `scenes.py`) -- Selection, Fades, Overlays
Runs one selected migrated scene forever with fades (playlists, schedules, `brightness_curve`, `next`, `dim` cap mode, and `usb_ok` gating were removed in Phase 1 of the Lumitron refactor; later phases added confirmed switching, `blank`, relative brightness/HDR, orientation + preview, and the layered status LED): `mpremote run coord_main.py` (or copy `coord_main.py` to the board as `main.py` to start on boot); desktop: `python3 coord_main.py`. WiFi + NTP once at boot, then a background task keeps WiFi up and resyncs NTP. Each scene's `run(ctx)` runs as an asyncio task; fades ramp the output level inside the LUT (free), switching cancels the task (its `finally:` runs) and unloads the scene's modules. A selected scene that fails to load or crashes sets `scene_error` and falls back to `blank` (no reboot loop); a failed scene is skipped for 10 minutes unless re-requested. If the GC heap or the executable (viper) heap gets low, the board soft-resets. Scenes: `forest`, `desert`, `fire`, `matrix`, `clock`, `screen`, `mouse`, `blank` (built-in in `scenes.py`, presents black frames so overlays still draw on top). Optional `lumitron.json` on the board (falls back once to legacy `buddy_config.json` if `lumitron.json` is missing, hashing whichever file was loaded; the next `put_config` writes `lumitron.json`):
```json
{
  "selection": {"scene": "forest", "overlays": {"clock": {"layout": "stack", "anchor": "tr", "legibility": "box", "behavior": "always"}}},
  "brightness": {"standard": 1.0, "hdr": 1.0},
  "scenes": {"forest": {"brightness": 0.6, "hdr": null, "clock": {"layout": "large", "anchor": "center"}}},
  "orientation": {"invert_x": false, "invert_y": false},
  "status_led": {"level": 0.1, "states": {"wifi": {"color": [255, 96, 0], "n": 2}}},
  "fade_ms": 800,
  "wifi": true
}
```
- **Brightness model (`lumitron_out.py`, `scenes.py`, `tools/calibrate_brightness.py`):** Each scene in `scenes.py` declares its internally tuned `max_brightness` (100 % on the slider, matching the scene module's `BRIGHTNESS` constant: e.g. `forest` 0.30, `fire` 0.06), `hdr` (`true` for `forest`, `desert` and `mouse`), and `needs_pc` (`true` for `screen` and `mouse`). Effective scale is `clamp(max_brightness * rel * exposure * level * dim, 0, 0.98) * acl`, where `rel = scenes.<name>.brightness x brightness.standard`: the global value is a master dimmer and a per-scene value is relative to it (null/absent = `1.0`; both default `1.0`, reproducing each scene's tuned look). Parallax HDR peaks, and the `out.hdr` highlights any `run(ctx)` scene can hand to `Output.present()` (mouse: the click burst's core sparks; capped at `HDR_BUDGET_MA` and the rail budget left after the LUT pass), scale by `hdr_rel = scenes.<name>.hdr x brightness.hdr` (same master-dimmer rule, defaults `1.0`). Overlay peaks (the clock's `brightness`, the orientation preview, the share-code picture badge) are multiplied by `brightness.standard` in `Output.ov_rgb`; a channel lit at full global keeps at least PWM 1 (while the undimmed overlay peak is above `LIFT_MIN_PEAK`, so fades and the ACL still reach black; global `0` blanks overlays), so a low global dims the clock instead of dropping colors. The ACL enforces the active power rail budget at runtime. Pushing a brightness-only config updates `out.rel` / `out.hdr_rel` / `out.ov_master` live without restarting the running scene. Check per-scene power headroom with `python3 tools/calibrate_brightness.py` (report-only; never modifies `scenes.py`).
- **Orientation (`devices.py`, `ov_orient.py`):** Config `orientation: {"invert_x": bool, "invert_y": bool}` (default both `false`) mirrors the logical grid inside the index map (`devices.build_index_table` -> `Output.idxb`), so every migrated scene (including `lumitron_parallax`), overlays, screen mirror, and mouse follow automatically. Runtime changes rebuild the index map and restart the current scene. UDP `preview {invert_x?, invert_y?, show_orientation?, for_s?}` applies the flags plus `ov_orient.py` (T/B/L/R edge letters + logical `(0,0)` corner marker on 21-column panels; corner marker only on `11x16`) as a lease, reverting to the config's orientation on expiry or `show_orientation: false`.
- **BOOT button (random mode):** with the `random` selection, a short press of the board's BOOT button (GPIO0) fades to the next random pick and restarts the round timer, handy on a battery demo with no PC. Presses are debounced, act on release, and are ignored during a switch, a PC lease, an update, or with any other selection; holds over 1.5 s are ignored (slotboot's boot-window hold still works).
- **Auto-start:** `tools/build_mpy.py --upload` installs `coord_main.py` on the board as `main.py`, so the coordinator starts on every boot and reset (the soft-reset heap valve restarts it too). The board's own RGB LED is a status light while the coordinator runs (legend below): steady dim white when it is stopped at the REPL, dark if it crashes. The host daemon finds the panel again within about 10 s of a reboot.
  - These `mpremote` steps are for pre-OTA (root layout) dev boards. A board on the OTA slot layout (gifted panels,
    `protocol/OTA.md`) runs from `/slot_a` or `/slot_b`, so files copied to `/` are shadowed; update it with a release
    or `tools/provision.py`, and `tools/build_mpy.py --upload` refuses it.
  - Stop it for now: any `mpremote` command interrupts it (Ctrl-C), e.g. `mpremote connect /dev/ttyACM0 exec "pass"`; the panel blanks and the board idles at the REPL. `mpremote run demo_x.py` works as before (it interrupts the coordinator first).
  - Start it again: `mpremote connect /dev/ttyACM0 reset`.
  - Turn auto-start off: `mpremote connect /dev/ttyACM0 rm :main.py` (back on: `mpremote connect /dev/ttyACM0 cp coord_main.py :main.py`).
  - Updating the board: `mpremote connect /dev/ttyACM0 cp lumitron_coord.py :lumitron_coord.py` (one `cp` per changed file), plus `mpremote connect /dev/ttyACM0 cp coord_main.py :main.py` (imports `lumitron_coord`), then `reset`. When upgrading from pre-rename firmware, also remove old `buddy_*.py` / `buddy_*.mpy` / `buddy_schedule.py` files (leaving `buddy_config.json` for the one-time config fallback): `mpremote connect /dev/ttyACM0 exec "import os; [os.remove(f) for f in os.listdir() if f.startswith('buddy_') and f.endswith(('.py', '.mpy'))]"`. The board holds `.py` files, which shadow any `.mpy` of the same name.
  - The hardware watchdog is armed only during an OTA trial boot (`protocol/OTA.md`). If an always-on watchdog is added later, an interrupted board would reset itself back into the coordinator, so it will need an off switch.
- Status light (`lumitron_led.py`): the board's onboard RGB LED (GPIO21 on the ESP32-S3-Zero, inside the PC) uses a solid base layer plus intermittent `pulse xN` overlays (N short flashes then solid base, 3 s period, cycling one active state per period in priority order):

  | State | Layer | Default | Meaning |
  |---|---|---|---|
  | `updating` | base (solid) | blue `[0, 64, 255]` | OTA check / install in progress, panel LEDs blank (highest base priority) |
  | `error` | base (solid) | red `[255, 0, 0]` | scene crash / import error / nothing playable |
  | `ok_pc` | base (solid) | aqua `[0, 255, 220]` | healthy, PC daemon contacted within ~20 s |
  | `ok` | base (solid) | green `[0, 255, 0]` | healthy, standalone (no recent PC contact) |
  | `rolled_back` | pulse | magenta `[255, 0, 160]` x2 | an update failed its trial and the previous slot runs |
  | `abi` | pulse | violet `[150, 0, 255]` x3 | an update needs another MicroPython build (re-provision over USB) |
  | `wifi` | pulse | orange `[255, 96, 0]` x2 | no WiFi connection |
  | `time` | pulse | yellow `[255, 220, 0]` x1 | no valid time yet (NTP) |
  | `usb` | pulse | amber `[255, 150, 0]` x3 | USB power rail budget (`event sleep` or sense pin) |
  | `boot` | pulse | white `[255, 255, 255]` x1 | coordinator starting |
  | `cmd` / `config` | one-shot | white `[255, 255, 255]` | single short flash on accepted PC command or config reload |
  | `repl` | steady | dim white `[255, 255, 255]` | stopped at the REPL (Ctrl-C, `mpremote`, USB setup) |
  | dark | - | off | coordinator not running (crashed, or stopped before the LED was told) |

  Config key `status_led: {"level": 0.1, "states": {"<state>": {"color": [r,g,b], "n": int}}}` scales brightness (`0` = off) and overrides per-state colors and pulse counts (`n: 0` disables a pulse); `status_led_level` is kept as a legacy alias for `status_led.level`. PC debug override (`led` command with a lease, e.g. `python3 tools/lumitron_ctl.py --host ... led 0,40,0 --pattern blink --for 30`, `led off` to clear) stays available on top. Hardware per board in its `device.json`: `"status_led": {"pin": 21, "order": "rgb"}` (`null` = no LED). A new board's byte order: stop the coordinator, run `mpremote connect /dev/ttyACM0 exec "import devices, lumitron_led; lumitron_led.test_order(devices.get_device_config())"` and expect red, green, blue (red showing green = flip `order`). When no intermittent pulses are active, the LED task wakes 4x a second and writes nothing.
- `ov_clock.py`: clock overlay on top of any scene, including `blank` (21-column panels only; hidden until the first NTP sync). Configured under `selection.overlays.clock` in `lumitron.json` (legacy top-level `overlays.clock` still read); every key is optional and bad values fall back to the default (`validate_settings()` checks strictly for config pushes):
  - `layout`: `row` (HH:MM, 3x5 font), `stack` (HH over MM, 4x5, default), `large` (HH over MM, 7x10 font)
  - `anchor`: `tl` `tr` (default) `bl` `br` `top` `bottom` `center`; `offset`: `[dx, dy]` pixels nudge, -64..64
  - `colors`: `{hours, minutes, seconds, sep}` each `[r,g,b]` (default `[255,196,140]`); legacy `color` fills the parts not set
  - `sep` (separator): `solid`, `blink` (default), `throb` (row and large; legacy alias `colon`)
  - `seconds` (default `off`): `below` (small 3x5 digits under the time, falls back to `bar` if they do not fit), `dot` (a dot travelling around the time once a minute), `bar` (progress bar under the time); the dot, the bar and the box span the lit digits, and a one-digit hour gets no blank place ("9:41" is centred by `center` / `top` / `bottom` and starts at the edge for `tl` / `bl`; the digits move when the hour gains its second digit)
  - `blocking`: `none`, `box` (default, dark rectangle behind the clock), `shadow` (dark 1-px outline beside and above / below lit pixels, no diagonal corners); legacy alias `legibility`
  - `opacity` (0..100 %, default 70): how much the box or shadow darkens the scene; legacy `box_pct` (how much shows through) is read as `100 - opacity` when `opacity` is absent
  - `format`: `12h` (default) or `24h`; `behavior`: `always` (default) or `periodic` with `period_s` (default 300), `show_s` (default 20) and `fade_ms` (default 600); `brightness` peak 0..0.98 (default 0.10)
  - Per scene: `scenes.<name>.clock` holds that scene's own options; they **replace** the global ones while the scene plays (no key merge: a key missing there is the panel default). `null` / absent = the global options. Show / hide stays global (`selection.overlays.clock: false` hides the clock everywhere). The coordinator resolves it (config apply, every scene start, lease expiry), so it works without the PC; the state reply's `clock` field reports the options in use (`layout`, `anchor`, `blocking`, `opacity`).
  Desktop preview over any scene: `LUMITRON_CLOCK='{"layout":"row","anchor":"top"}' python3 demo_fire.py`.
- `demo_clock.py`: big calm clock scene (7x10 hours over minutes, breathing colon, ~0.2 A): the night / USB-power scene (hides the small clock overlay while it plays).
- PC control (`lumitron_control.py`, protocol in its docstring, `PROTO = 1`): UDP `5007` JSON commands `state` (includes `scene_seq`, `pending`, `scene_error`, `selection`, `orientation`, `overlays`, `clock`, `led`, `manual_dim`, `config_hash`), `play <scene> [for_s]` (without `for_s` sets the in-RAM selection; with `for_s` it is a lease and returns to the selection on expiry; repeating extends it), `release` (ends the current play lease immediately), `dim <level> [fade_ms] [for_s]` (replace mode only), `overlay <name> show/hide/cfg [for_s]`, `preview {invert_x, invert_y, show_orientation, for_s}`, `event sleep|shutdown|resume|presence`, `reload`, `led <[r,g,b]|null> [pattern] [period_ms] [for_s]` (status LED debug override); discovery by unicast `BPING` -> `BPONG C <cols> <rows> <boot_id> <device_id> <proto>`; TCP `5008` supports `put_config` (validated, applied live for brightness/dim/overlays/LED, restarts scene on selection/orientation change), `check_config`, and `scenes` (returns `name`, `title`, `kind`, `max_brightness`, `hdr`, `needs_pc`). Leases expire on their own, so a dead PC daemon never leaves the panel stuck. Optional `CONTROL_TOKEN` in `local_secrets.py`. Reference client: `python3 tools/lumitron_ctl.py discover`, `--host <ip> state|play|release|dim|overlay|event|reload|led|push-config`.
- Config pushes are dry-run validated on the panel (bad ones are rejected with a reason; legacy playlist/schedule/curve/`usb_scene`/`dim_cap` keys are accepted and ignored); a config that still fails to load falls back to the defaults, so a bad file can never boot-loop the board.
- Power rail: `event sleep` (or the optional rail sense pin) switches to the USB budget immediately; every scene runs on either rail and the ACL dims frames to fit the active rail budget.
- Measured on the 21x31 panel (240 MHz, viper kernels): fire 37 FPS (LED write bound), matrix 33 FPS, desert 24-25 FPS, forest 21-23 FPS (the last three at or near their frame caps), scene loads 0.1-1.9 s, heap steady across switches.

### Shared async runtime (`lumitron_run.py`, `lumitron_out.py`, `lumitron_power.py`, ...)
Scenes are `async def run(ctx)` functions that draw sRGB bytes into `ctx.fb` (row-major, `(y * cols + x) * 3`, `y = 0` at the bottom) and call `await ctx.present()` once per frame (`await ctx.hold(ms)` for pauses). Each module ends with `lumitron_run.standalone(run, TITLE, brightness=..., frame_ms=...)`, so demos still launch directly.
- `lumitron_out.py`: the one output stage -- gamma 2.2 + black point + shadow lift LUT with brightness/exposure/dim/ACL folded in, index remap into GRB `np.buf` (viper kernel with self-test, Python fallback), overlays, and a pre-transmit current limiter that re-flushes the same frame at a lower scale (blanks rather than overshoots). Heavy scenes can write `np.buf` with `ctx.lut` and call `present(raw=True)`.
- `lumitron_diag.py`: why the board last restarted (reset cause, deliberate restarts, crashes, likely brownouts via RTC memory) and the chip temperature; the `diag` command (`protocol/PROTOCOL.md` 4.2).
- `lumitron_power.py`: LED current budget by power rail (`main` +5V vs `usb` fallback), optional rail sense pin, PC events. Per-board settings via a `"power"` dict in the board's `device.json` (`rail_default`, `sense_pin`, `main_total_ma`, `usb_total_ma`, `usb_esp_ma`). Without `rail_default` a board fails safe on the `usb` rail and its USB budget (default 900 mA), so a board missing its power settings never overdraws a USB port; boards on their own supply set `"rail_default": "main"` (2500 mA default).
- `lumitron_run.py`: asyncio ctx, frame pacing, stats (`REPORT_S`), sets the CPU to 240 MHz (firmware boots at 160 MHz).
- `lumitron_net.py` (async WiFi + non-blocking SNTP + reconnect), `lumitron_time.py` (tz + US DST, fixed midnight rollover), `lumitron_font.py` (3x5 / 4x5 / 7x10 digits), `lumitron_mock.py` (one desktop simulator for all scenes).
- Desktop testing: `LUMITRON_HEADLESS=1 LUMITRON_SEED=7 LUMITRON_FRAMES=400 python3 demo_fire.py` prints a deterministic output hash plus estimated mA; `LUMITRON_RAIL=usb` previews the USB budget. `python3 tools/check_runtime.py` runs the regression checks (determinism, budgets, fades to black, power-rail hold, coordinator containment/unload, DST, OTA sim, provisioning).
- Migrated so far: `demo_fire`, `demo_matrix`, `demo_screenshot`, `demo_forests` / `demo_desert` (via `lumitron_parallax.run_scene`, raw `np.buf` path), `demo_mouse` (scene `mouse`, played by the host daemon while PC mouse tracking streams), plus the new `demo_clock`. Other demos still run standalone the old way.
- Provisioning (slot-layout / gifted panels): `python3 tools/provision.py --port /dev/ttyACM0 [--dry-run] [--flash --bin PATH] [--release-feed URL]` backs up per-device files (`~/.config/lumitron/backup/`, `0700`/`0600`), optionally flashes the pinned MicroPython `.bin` via `esptool`, installs a verified slot (dev build or `--release-feed`), updates the frozen boot layer (`main.py` last), and writes `device.json` atomically (migrating legacy `local_secrets.py` via `ast`). See `RELEASING.md` for gifting a panel.
- Board upload (legacy root install): `python3 tools/build_mpy.py --upload` precompiles the runtime and coordinator modules to `.mpy`, uploads them (pass `--replace-py` to drop same-named `.py` files on the board), installs `coord_main.py` as `:main.py`, and deletes legacy `buddy_*.py` / `buddy_*.mpy` / `buddy_schedule.py` files (leaving `buddy_config.json` for the one-time config fallback; needs `mpy-cross==1.29.*` and `mpremote` on the host).
- Scene thumbnails for the host's Lumitron Manager: `python3 tools/export_scene_thumbs.py` renders every scene in `scenes.py` headless (seeded, clock pinned to 10:10, scripted mouse, test-pattern screen) and writes `<name>.png` (21x31 sRGB) + `scenes_meta.json` (title, kind, mean lit colour) into `../host/src/lumitron_host/lumitron_assets/` (`--out DIR`, `--scale 10` for previews). Rerun it when a scene is added or changes look, and commit the assets with the scene change.

### `tests/test_platform.py` -- Board Facts Report
Read-only: firmware, CPU clock, GC heap / PSRAM regions, and which kernel backend (viper/native/python) each kernel-building demo selects. Results 2026-12-03: MicroPython v1.29.0, 160 MHz, PSRAM in use (2014 KB GC heap), viper in 9 of 10 demos.

### `tests/test_subpixel.py` -- Sub-pixel Blending Test Pattern
A photograph-friendly calibration pattern for the blend gammas. Four 7-row bands (one per (dark, light) gamma pair in `VARIANTS`, numbered by green dots in column 0) show the same stimulus side by side: 1-px dark lines on light and light lines on dark at sub-pixel phases 0/.25/.5/.75, 4-px bars, a sunlit bar over sky vs over dark terrain (the old halo case), and slow/normal scrolling. Pages advance every 12 s (page number = dots in the first divider row; blue = exposure 0.45, red = 1.0) and are printed on the REPL. Pick the band that looks equally strong in every cell and scrolls without pulsing. Requires `lumitron_parallax.py`.

---

## Panel Rendering Notes (Lessons Learned)

Hard-won findings from building the parallax scenes (`lumitron_parallax.py`, `demo_forests.py`, `demo_desert.py`) on the 21-column panels. The installed prototype is `21x31` and sits behind the PC case's black mesh grating, which hides part of each LED.

### Tone & Color
- **Palettes are sRGB, LEDs are linear PWM.** Mapping sRGB bytes straight to PWM washes everything out (a dark teal at 30% came out ~58% perceived). Use a gamma 2.2 LUT with a black point (`make_lut`: `out = peak * ((v - 8) / 247) ** 2.2`). Treat `BRIGHTNESS` as the peak for source white.
- **Per-theme `exposure`:** bright day themes need ~0.45-0.55 to stay inside the current budget; very dark themes (night, dusk) look better at 1.3-1.8 because their shadows otherwise sit on 0-1 PWM steps and lose all hue.
- **The low end is coarse.** At `BRIGHTNESS = 0.30` anything below sRGB ~65 has only 0-3 PWM steps per channel. Each weak channel's 0 <-> 1 step is a big hue jump, and blue at PWM 1 reads much brighter/more saturated than red at PWM 1.
- **Per-channel shadow lift distorts hue.** Lifting every channel >= 24 to at least 1 PWM turned dark browns (46,26,26) into grey-purple (1,1,1) next to pure red (36,20,22) -> (1,0,0), and sub-pixel blends between them flashed magenta. Fix: a hue guard at cache time -- a dark pixel's weak channels (< 0.6 x its strongest) are not lifted (`hue_guard`, `HUE_GUARD_RATIO`).
- **Panel white balance differs from sRGB** (photos): dark purples render bluer and brighter than intended, peach (220,180,150) reads near white-pink. A per-channel correction may be worth adding later.

### HDR Highlights
- Small sources (sun core, moon, firefly cores, glowing eyes, a few stars) can be written straight into `np.buf` *after* the LUT, above the normal white peak (`apply_hdr`). Keep them tiny, give them their own mA budget (`HDR_BUDGET_MA`), and count them in the ACL estimate before `np.write()`.
- Decide HDR visibility by **color distance**, not exact equality: an object edge sliding over the sun should fade the boost, not snap it off.
- A larger disc needs a lower HDR peak to stay in budget (Dune Sunset: radius 3.0 at `hdr` 125).

### Smooth Motion at 21 Columns
- Whole-pixel scrolling judders, worst at slow speeds. `SUBSTEPS = 4` caches three in-between columns per layer column (quarter-pixel motion) at almost no per-frame cost.
- **Never blend edges toward a guessed background.** Baking silhouette edges toward the sky gave bright halos (49% of edge pixels were over terrain in Valley Glow). Edges are stored as packed partial pixels and composited live over what is really behind them; only the farthest layer of a theme without a sun/moon glow can bake against the sky.
- **Blend space depends on polarity** (measured with `tests/test_subpixel.py`, two rounds of photos + video):

  | Case | Gamma 1.0 (sRGB mix) | 1.6 | 2.2 (linear light) |
  |---|---|---|---|
  | 1-px dark line on light, half-step strength | 0.78 | ~0.68 | 0.45 (drops out) |
  | dark on light, pulsing while scrolling | 20% | -- | 33% |
  | light on dark, pulsing while scrolling | 19% | 15% (noise floor) | 12% |
  | light on dark, glow width vs 1.0 | 1.00 | +6% | +32% (halo) |

  Hence `BLEND_GAMMA_DARK = 1.0`, `BLEND_GAMMA_LIGHT = 1.6`, interior textures `BLEND_GAMMA = 1.25`.
- Do not artificially thicken 1-px features to fight dropout: it pulses in width, brightens bright slivers, and fights itself on alternating patterns.

### Art Direction at This Resolution
- Distant structures that run off the top of the panel look cartoonish; cap them (canyon towers stop 11-16 rows up with a lit cap row).
- Monument-Valley buttes read correctly as a sheer, fluted cap rock on a broad concave scree cone, lit face warm / shadow face violet, with farther layers fading into haze.
- Tiny round things: a 3x3 disc with darkened corners reads as a circle; keep stars at least one dark pixel away from a sun/moon.
- Birds look natural gliding with wings in a shallow V and flapping in bursts (~25-40% of airtime); a flat 3-px line looks wrong.
- Palms need fronds radiating from one point: some reaching up (straighter arcs, leaflets fanning outward so gaps stay open), some sweeping out and drooping, and one or two hanging in front of the trunk. Dense leaflets under every frond merge the crown into an umbrella.
- Clouds soften nicely with a base skirt that spreads sideways and fades toward the sky color.
- Surprises (owls, eyes, flitting birds) must stay rare: measure their frequency in simulation (minutes between appearances), not by eye.

### Performance (Pure Bytecode, ESP32-S3)
- Keep per-frame work to memoryview slice copies plus one LUT pass; generate and blend columns once, cache them, and prewarm the next scene before a crossfade.
- Layer-outer render loops with hoisted per-layer state, and packed `bytes` instead of tuple lists for per-pixel data (less heap churn).
- On the device, `REPORT_S` prints FPS, Python ms per frame (steady vs crossfade), live edge pixels and free heap every 30 s; `run()` drops `SUBSTEPS` on small heaps.
- Parallax hot spots now run as viper kernels (edge compositing, in-between column blends, light shafts, the two-LUT flush), and the frame after each layer is cached so only layers that moved are redrawn: desert went from ~25 to ~11 ms of Python per frame, forest from ~37 to ~18 ms (output byte-identical, checked with seeded hashes over 2500 frames incl. a crossfade).
- Measured gotchas (2026-12-03): `asyncio.sleep_ms(n)` on the ESP32 wakes on 10 ms ticks (`sleep_ms(5)` takes 10 ms), so frame pacing sleeps the coarse part through asyncio and the last few ms with `time.sleep_ms` (`lumitron_run.pace_until`); builtin `sum()` over a 2 KB bytearray takes ~3.2 ms (iterator protocol) vs ~0.3 ms in viper (`lumitron_out.SUMBUF`); `np.write()` of 672 LEDs is 20.8 ms, so ~40 FPS is the ceiling at this LED count.

### Development Workflow Notes (for Agents)
- **Refactors:** prove they are lossless with seeded render hashes across all profiles (`11x16`, `21x31`, `21x32`) before changing behavior. Note that generation order changes the random stream.
- **Every visual change:** check simulated current per theme against the ACL budget, run a soak test (caches and object lists stay bounded), and run the main loop through crossfades.
- **Hardware feedback:** photograph `tests/test_subpixel.py` pages and analyze them with scripts. Calibrate the grid from the green band markers and page dots, re-calibrate every video frame (handheld), and include an identical control stimulus in every band to measure the noise floor.
- **Write a metric for a reported artifact before fixing it** (e.g. dark-pixel hue flips per frame) and compare against whole-pixel scrolling as a baseline.
- **Second opinions help:** a Gemini review of the anti-aliasing proposal caught an inverted gamma formula and a crash path before any code was written.

---

## Quick Start & Usage

### Running Standalone on Boot
To make a script run automatically on power-up:
1. Save or rename the desired script as `main.py` on the ESP32 root filesystem.
2. On power-on, MicroPython executes `boot.py` followed immediately by `main.py`.
