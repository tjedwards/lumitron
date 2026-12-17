# Lumitron PC companion

The PC half of Lumitron: a Python (`uv`) daemon, CLI and small Wayland HUD that drives the Lumitron LED panel from a
Linux desktop (**KDE Plasma 6 on Wayland**), mirrors part of the screen onto it, and (optionally) manages an
**LG webOS TV used as a monitor** (developed on an LG C6 OLED). Without a TV configured, every TV feature is skipped.

Linux system packages used by the UI and the screen mirror: `qt6-declarative` (`qml6`), `kscreen` (`kscreen-doctor`),
`python-gobject`, `python-numpy` and `gst-plugin-pipewire` (Arch names; other distros have equivalents).

The QML windows run under the system `qml6` on Linux (the corner HUD and screen selector use KDE layer-shell through
the Linux-only wrappers `corner_popup.qml` / `screen_overlay.qml`). A PySide6 host (`lumitron_host.ui.pyside_host`,
`uv sync --extra ui`) runs the same QML with plain windows; it is the Windows path and opt-in on Linux with
`LUMITRON_UI_HOST=pyside`.

It combines:

1. **Monitor-like LG webOS power management** (optional)
   - **Persistent webOS WebSocket connection:** Pre-authenticated connection with live foreground-input and volume subscriptions so suspend `power_off` fires in `<1ms` before NetworkManager tears down Wi-Fi.
   - **Boot / Resume:** Wakes the LG C6 via rapid parallel Wake-on-LAN (TV MAC from `config.toml`) and switches back to your PC HDMI input (`HDMI_2`).
   - **Suspend / Shutdown:** Uses a `systemd-logind` `delay` inhibitor to put the TV into full standby (letting LG's automatic OLED pixel-cleaning cycles run), while checking `PreparingForShutdown` so `systemctl --user restart` never turns off the TV.
   - **Input-Aware:** Only powers off or blanks the TV when it's actively showing your PC's HDMI input.
   - **KDE Lock & Native Wayland Idle Blanking:** Uses KWin's `ext_idle_notifier_v1` (respecting video/game/corner inhibitors) and `org.freedesktop.ScreenSaver` to blank the display without dropping HDMI.

2. **Integrated Lower-Left Corner Keep-Awake, Dimming & Dark-Mode HUD**
   - Native KWin declarative script (`lumitron-corner`) detects parking your cursor in the lower-left corner (`4×4 px` for 400ms).
   - Inhibits KDE PowerDevil, ScreenSaver/KScreenLocker, and `systemd-logind` while dimming via `kscreen-doctor`.
   - **Minimalist dark-mode QML layer-shell pill** (`Awake · 30%`, plus elapsed time once parked ≥ 1m) lingers for 1.2s when leaving the corner; click **`⚙`** to view live LG C6 & display status (`4K · Hz · HDR · Bri`), adjust dimming (with live preview while hovered), control TV volume/mute, set idle blanking, or trigger TV standby.
   - **Left-click while parked in the corner:** Puts the LG C6 into full standby while keeping the PC awake, then automatically wakes the TV via WoL when you leave the corner.

3. **Agent Presence API & Smart Alerts**
   - Local status endpoint at `http://127.0.0.1:49152/status` reports `presence` (`present` | `away_parked` | `away_idle` | `locked`), `present`, `away_seconds`, and `parked_seconds`.
   - `lumitron presence [--json]` exits `0` when present and `1` when away.
   - `lumitron alert [--wake] "Message"` sends a KDE desktop notification when present, and also sends a webOS TV toast when away.

4. **Lumitron Screen Mirror** (pairs with the panel scene `screen`, `../firmware/demo_screenshot.py`)
   - Click the **screen icon** in the corner HUD (or bind `lumitron screen toggle` to a KDE shortcut) to open a fullscreen selector; a marching-ants box sized to the panel follows the pointer while the panel previews it live. KWin excludes the selector from the capture, and Dim Inactive is suspended while selecting (`undim_while_selecting`); a still is frozen on the panel before dimming returns.
   - **Wheel** = smooth size · **Alt+wheel** = size in whole panel multiples (1× = 1:1 physical pixels) · **Shift+wheel** (about 2 notches, with a short pause between switches) = sampler: *Smooth* (linear-light area average), *Detail* (DPID detail-preserving downscale, Weber et al. 2016: photos, text, thin lines), *Sharp* (Smooth + light unsharp mask), *Pixel art* (finds the art's pixel grid around the box from where colours change, even at fractional scales; the box snaps to that grid and Alt+wheel steps through whole LEDs per art pixel or art pixels per LED, so 1 art px/LED is lossless; zoomed further out, each LED takes its cell's majority colour; with no grid it votes over screen pixels), *Pixel outline* (the same, but a clearly darker colour that crosses the cell, such as an outline, eye or seam, wins: keeps outlined sprites readable, though dense black-lined art can get dark) · **Ctrl+wheel** = contrast (−8..+8; `lumitron screen contrast +1|-1|N` also works while streaming). Sampler and contrast are saved on commit; Esc discards changes.
   - **Left-click** = still capture · **Right-click** = live stream (box disappears, mirror continues) · **Esc** = cancel. Click the icon again to stop (the panel keeps the last image); right-click the icon to re-select starting from the last box.
   - Capture uses the xdg-desktop-portal ScreenCast + PipeWire (cursor hidden). KDE asks once; tick *Allow restoring* and the token in `~/.config/lumitron/screen_restore_token` skips the dialog afterwards.
   - Only changed rows are sent (UDP `5006`, ≤1.4 KB datagrams), with one full settle refresh 0.5 s after motion stops; a static region costs zero traffic. Streaming pauses while the session is locked; panels that reboot get the last image back.
   - The capture worker (`screen_worker.py`) runs under the system `python3` because it needs PyGObject (GStreamer) and numpy (`python-gobject`, `python-numpy`, `gst-plugin-pipewire`); set `[screen] python` to use another interpreter.

5. **Lumitron Coordinator Control** (pairs with the panel coordinator `../firmware/coord_main.py`, UDP `5007` / TCP `5008`, see `../protocol/PROTOCOL.md`)
   - Finds the panel by unicast `BPING` (ARP neighbours, then a paced /24 sweep), remembers it in `~/.cache/lumitron/lumitron_state.json`, and polls its state every 5 s.
   - `~/.config/lumitron/lumitron.json` is the source of truth for the panel's config: the persisted scene `selection` (`{"selection": {"scene": "forest"}}`), overlays and the LED level. The daemon pushes it when the file changes or the panel's `config_hash` no longer matches the last push. Its optional `"pc"` section holds daemon-only settings and is never sent to the panel (see `src/lumitron_host/lumitron.py` for every key).
   - `pc.lock_idle` (`{"action": "nothing" | "dim" | "blank", "level": 0..1}`, default nothing) says what the panel does while the PC is locked or you are away and idle: a `dim` lease at `level`, or a `play blank` lease (a panel without the blank scene refuses it; the daemon logs once and dims to 0 instead).
   - The screen mirror plays the panel's `screen` scene while it selects or streams, and holds it for `still_hold_s` after a still. Mouse streaming is not a lease: it runs exactly while the selected scene is `mouse` (the daemon starts / stops the tracker when the selection changes; `lumitron mouse on|off` and `/mouse` still override it by hand until the next selection change; locking or suspending pauses it and the panel's own offline fallback animates meanwhile).
   - Every override is a lease (`lease_s`, renewed every third of it), so if the daemon dies the panel goes back to its persisted selection; ending a lease early sends UDP `release`.
   - The panel plays one scene, the selection, until you change it (`lumitron lumitron play X`, a click in the [Lumitron Manager](#lumitron-manager) or `POST /lumitron/select`). The daemon saves it in lumitron.json, plays it at once and pushes it (debounced 1 s).
   - The **Lumitron icon** in the corner HUD (a tiny 3×4 dot grid in the colour of the scene now playing) opens the Lumitron Manager window; right-click it to toggle the screen mirror.
   - On suspend the daemon sends `event sleep` at the very start of `PrepareForSleep`, at the same time as the TV power-off and before WiFi drops, and waits up to `sleep_ack_timeout_s` for the panel to confirm it is on the USB power budget. A shutdown delay lock does the same for `PrepareForShutdown`. `event resume` is retried after resume until the panel answers.

## Quick Start

```bash
# 1. Write the default config, then set the TV's [tv] ip and mac in ~/.config/lumitron/config.toml
#    (no TV? leave them empty: TV control is skipped and the panel features still work)
uv run lumitron install --no-start

# 2. Pair with the LG C6 (accept the prompt on the TV screen with the remote)
uv run lumitron pair

# 3. Install ~/.local/bin/lumitron, the Lumitron launcher and lumitron.service, and start it
uv run lumitron install

# 4. Check live status
lumitron status
```

## Configuration & Service Management

Active config lives at `~/.config/lumitron/config.toml` (client key at `~/.config/lumitron/client_key.json`).

`[display] backend` picks what the companion controls: `"auto"` (default: the LG webOS TV when `[tv] ip` is set,
otherwise nothing), `"lg_webos"`, or `"none"` for panel-only installs. Backends live in `lumitron_host/displays/`.
The daemon only uses what the backend declares (`/status` reports `display_backend` and `display_caps`; `/tv/*`
answers 409 for anything unsupported); without a connected TV the HUD's volume and standby controls stay disabled.

### DDC/CI monitors (`[display] backend = "ddcci"`)

The PC monitor's own brightness (MCCS VCP 0x10) over DDC/CI, on Linux and Windows. When the mouse parks in the hot
corner, lumitron lowers the monitor's real backlight / OLED light instead of overlaying software dimming. Software
dimming stays the fallback when DDC is missing or a transaction fails. Brightness only for now: input switching and
power (VCP 0xD6) are not wired up.

```toml
[display]
backend = "ddcci"
monitor = ""              # "" = the only DDC monitor (or the only one with a model profile); else e.g.
                          # "mfg=HPN, model=OMEN 27q" or "model=U2720Q, connector=DP-2" (also serial=, bus=)
profile = ""              # "" = match by EDID; or a profile name ("hp_omen_oled_27q") or a path to a .toml
ddc_brightness = "auto"   # "auto" | "on" | "off" (see KDE below)
```

- `lumitron displays` lists every connection with an i2c/DDC path. For each it shows:
  - EDID manufacturer, model and connector;
  - the matched profile;
  - a ready-to-paste `monitor = "..."` line.

  It is read-only: EDID only, no VCP traffic. Serials are masked unless `--show-serial`.
- **Profiles** are TOML files: VCP ranges, timing for slow monitors, OLED-care codes. Shipped ones are in
  `lumitron_host/displays/profiles/`; your own go in `~/.config/lumitron/displays/*.toml`, which wins over shipped
  ones. The format is documented in `displays/profile.py`. The HP OMEN OLED 27q profile is an **unprobed draft**;
  `docs/roadmap.md` section 7 has the read-only probing procedure.
- **Linux setup:**
  - load the `i2c-dev` module (`echo i2c-dev | sudo tee /etc/modules-load.d/i2c-dev.conf`);
  - give your user access to `/dev/i2c-*`: the `i2c` group, or ddcutil's udev rule.

  NVIDIA's proprietary driver often exposes no DDC bus for its connectors (`/sys/class/drm/*/ddc` missing). Then
  `lumitron displays` lists nothing for them.
- **KDE Plasma:** PowerDevil already drives external-monitor brightness over DDC, through libddcutil, so with
  `ddc_brightness = "auto"` lumitron leaves brightness to it. The HUD brightness slider goes through PowerDevil (which
  writes DDC), and parking uses KWin's dimming: one DDC writer, no tug-of-war. Set `"on"` to have lumitron drive DDC
  itself.

  Either way, every lumitron i2c transaction takes the same `flock()` on `/dev/i2c-N` as libddcutil and the ddcutil
  CLI, so packets never interleave. If you change brightness yourself while parked (monitor OSD buttons, another
  tool), lumitron keeps your value on restore instead of overwriting it.
- **Windows:** EDID comes from `QueryDisplayConfig` and the registry; VCP goes through Dxva2. Not yet tested on
  hardware.

```bash
systemctl --user restart lumitron.service
journalctl --user -u lumitron.service -f
```

Tests (stdlib `unittest`, no hardware needed):

```bash
uv run python -m unittest discover -s tests -v
```

## CLI Commands

```bash
lumitron status             # TV + daemon live state
lumitron displays           # Display backends + DDC/CI monitors (EDID, profile, selector); read-only
lumitron presence [--json]  # User presence for agents/scripts (exit 0=present, 1=away)
lumitron alert "Done!"      # KDE notification if present; + LG C6 toast if away
lumitron toast "Hello!"     # Send a webOS toast notification to the TV
lumitron wake               # Wake TV via WoL and switch to PC input
lumitron off                # Input-aware standby (--force to override)
lumitron inputs             # List TV external inputs
lumitron input HDMI_2       # Switch input
lumitron volume +5          # Adjust TV volume (+5, -5, 25, mute, unmute)
lumitron screen-off | screen-on | screen-toggle  # TV OLED panel off/on (keeps HDMI and the PC awake)
lumitron test-corner        # 3-second self-test of corner dim + inhibit
lumitron mouse [on|off|toggle]          # Lumitron UDP mouse tracking
lumitron screen [toggle|select|reselect|stop|status]  # Lumitron screen mirror
lumitron screen contrast [+1|-1|N]                    # Adjust mirror contrast (-8..+8), live while streaming
lumitron lumitron [status]                               # Lumitron coordinator state + the daemon's leases
lumitron lumitron discover                               # Find coordinators on the LAN
lumitron lumitron play fire                              # Select a scene (saved in lumitron.json, pushed to the panel)
lumitron lumitron dim 30 [--for 10m] [--fade MS] | dim auto  # Manual dim in %, held until `dim auto` (or --for)
lumitron lumitron event sleep|shutdown|resume           # Send a power event by hand (sleep/shutdown = USB budget)
lumitron lumitron ui                                     # Open (or raise) the Lumitron Manager window
lumitron lumitron overlay clock show|hide [--for 30]     # Overlays
lumitron lumitron config push                            # Push lumitron.json now (via the daemon when it runs)
lumitron share encode pic.png [--size 21x32] [--app|--bare]  # Make a share link (PNG/GIF; any format with Pillow)
lumitron share send '<code or link>'                     # Show a friend's share code on your panel
lumitron share dismiss | replay                          # Panel's new-picture badge off / play it again
lumitron share register                                  # Handle lumitron:// links (`install` does this too)
```

Share codes (`protocol/SHARECODE.md`) carry a small picture or animation (up to 16 colours) in a text link that
friends send through any messenger. The link opens a preview page with a "Send to Lumitron" button; the Manager's
Scenes tab also has a "Share code" box to paste one into. The panel plays it a few times, then shows a small
pulsing dot in its top-right corner until `lumitron share dismiss`.

While the daemon runs (and `pc.enabled` is on), `play` and `dim` go through it: `play` saves the selection
and the manual dim replaces the lock / idle dim until `dim auto` (it survives a daemon restart). Without the
daemon, `play` and `dim` talk to the panel directly (`play --for 15m` is then a plain lease).

## Lumitron Manager

A window (`src/lumitron_host/lumitron_manager.qml`, qml6 + the system Breeze style) to pick the panel's scene and
change the few PC-side settings.

**Opening it** (all three end in the same window; a second open raises it instead of opening a copy):

- **Corner HUD**: click the **Lumitron icon** (3×4 dots tinted with the current scene's colour, grey while the
  colour or the panel is unknown; hidden when the coordinator control is off, `pc.enabled: false`).
  The HUD closes as the window opens. Its tooltip says what plays and why; **right-click** = toggle the screen mirror.
- **CLI**: `lumitron lumitron ui`.
- **App menu / shortcut**: `lumitron install` puts `lumitron.desktop` ("Lumitron") in
  `~/.local/share/applications/`. To install only the launcher:
  `sed "s|^Exec=lumitron |Exec=$HOME/.local/bin/lumitron |" lumitron.desktop > ~/.local/share/applications/lumitron.desktop`.
  For a **global shortcut**: System Settings → Keyboard → Shortcuts → *Add New* → *Application…* →
  "Lumitron", then assign the keys (e.g. Meta+B).

Upgrading an install that predates the `lumitron` name (CLI `lg-c6`): run `uv sync && uv run lumitron install` once.
It moves `~/.config/lg-c6` and `~/.cache/lg-c6` to the `lumitron` names (leaving symlinks) and replaces the old unit,
launcher and KWin scripts; KDE global shortcuts bound to the old names need rebinding by hand.

The daemon starts the window as the transient user unit `lumitron-ui` (`systemd-run`), so it
survives `systemctl --user restart lumitron` and `systemctl --user stop lumitron-ui` closes it.

**Window**: the top card shows the scene now playing and why a lease holds it (screen mirror, lock / idle).

- **Scenes**: every panel scene as a thumbnail ("live" badge on the live ones). Click one to make it the
  panel's selection; the tile with the frame is the persisted selection, "playing" marks what shows now.
- **Clock** (the overlay tile): show / hide (for every scene) and the clock's options. "Options for
  *All scenes* | *<the scene playing>*" picks which options the edits change: a scene's own options replace the
  global ones while it plays (its first edit starts from a copy of the global ones; **Use global** drops them).
  Scenes with their own clock options carry a small clock mark. Colors: 16 presets plus hue / saturation /
  brightness sliders. Background box or shadow with an **Opacity** slider. REST:
  `PUT /lumitron/overlay/clock` takes a partial patch, with `"scene": name` for a scene's own options;
  `PUT /lumitron/settings {"scenes": {name: {"clock": null}}}` resets one. Every state-changing request on the
  daemon's local HTTP port requires an `X-Lumitron` header (and must not carry an `Origin` header); read-only `GET`
  endpoints such as `/status` stay open.
- **Settings**: what the panel does when the PC is locked or idle (nothing / dim to X % / blank) and the
  status LED brightness. Every change is written to lumitron.json at once (no Apply button); hand edits
  keep working and are picked up by the window.

**What can hold the panel** (leases, highest first; each ends with `release` and the panel returns to its selection):

1. sleep / shutdown: `event sleep` puts the panel on the USB power budget (unchanged power rule)
2. screen mirror selecting / streaming / holding a still: the `screen` scene
3. PC locked / idle: `pc.lock_idle`
4. a manual dim (`lumitron lumitron dim N`) replaces the lock / idle dim

**lumitron.json keys**: the panel keys are `selection`, `brightness`, `scenes`, `orientation`, `status_led`,
`fade_ms` (full list in `../protocol/PROTOCOL.md`); `version` and `pc` are never sent. Keys from older versions
(`playlist`, `shuffle`, `schedule`, `brightness_curve`, `usb_scene`, `dim`, `dim_cap`, `pc.rules`, `pc.presence`)
are ignored and not pushed.

```jsonc
{
  "selection": {"scene": "forest"},
  "pc": {"lock_idle": {"action": "dim", "level": 0.2}}
}
```
