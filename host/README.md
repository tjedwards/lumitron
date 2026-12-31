# Lumitron PC companion

The PC half of Lumitron: a Python daemon, CLI, system tray app and corner HUD that drives the Lumitron LED panel from
**Windows 11** (installed tray app with a PySide6 host, daemon in-process, and a per-user Inno Setup installer that
updates itself; build files in `host/packaging/windows/`) or **Linux** (**KDE Plasma 6 on Wayland**, `systemd` user
service), mirrors part of the screen onto the panel, and (optionally) manages an **LG webOS TV used as a monitor**
(developed on Linux with an LG C6 OLED) or a **DDC/CI monitor**. Without a TV configured, every TV feature is skipped.

Linux system packages used by the UI, tray icon and screen mirror: `qt6-declarative` (`qml6`), `kscreen`
(`kscreen-doctor`), `python-gobject`, `python-numpy`, `gst-plugin-pipewire`, and `pyside6` (for the system tray
icon; optional, Arch/CachyOS names — other distros have equivalents).

The QML windows run under the system `qml6` on Linux (the corner HUD and screen selector use KDE layer-shell through
the Linux-only wrappers `corner_popup.qml` / `screen_overlay.qml`). A PySide6 host (`lumitron_host.ui.pyside_host`,
`uv sync --extra ui`) runs the same QML with plain windows (`qml/plain/`); it is the Windows path and opt-in on Linux
with `LUMITRON_UI_HOST=pyside`.

It combines:

1. **Monitor-like LG webOS power management** (optional; developed on Linux)
   - **Persistent webOS WebSocket connection:** Pre-authenticated connection with live foreground-input and volume subscriptions so suspend `power_off` fires in `<1ms` before Wi-Fi drops.
   - **Boot / Resume:** Wakes the LG C6 via rapid parallel Wake-on-LAN (TV MAC from `config.toml`) and switches back to your PC HDMI input (`HDMI_2`).
   - **Suspend / Shutdown:** On Linux, uses a `systemd-logind` `delay` inhibitor to put the TV into full standby (letting LG's automatic OLED pixel-cleaning cycles run), while checking `PreparingForShutdown` so `systemctl --user restart` never turns off the TV.
   - **Input-Aware:** Only powers off or blanks the TV when it's actively showing your PC's HDMI input.
   - **KDE Lock & Native Wayland Idle Blanking:** Uses KWin's `ext_idle_notifier_v1` (respecting video/game/corner inhibitors) and `org.freedesktop.ScreenSaver` to blank the display without dropping HDMI.

2. **Integrated Hot-Corner Keep-Awake, Dimming & Dark-Mode HUD**
   - Detects parking your cursor in the configured corner (`4×4 px` for 400ms by default: KWin script on Linux, pointer polling thread `oslayer/windows/hotcorner.py` on Windows).
   - Inhibits sleep / screen blanking while dimming (`kscreen-doctor` on Linux, `oslayer/windows/dimmer.py` on Windows, or DDC/CI when enabled).
   - **Minimalist dark-mode QML pill** (`30%` live brightness readout, plus elapsed time once parked ≥ 1m, the Lumitron 3×4 dot button, Bluetooth toggle on Linux, `⚙`, and pinned audio output quick-switch pills when configured) lingers for 1.2s when leaving the corner. Click **`⚙`** to view live LG C6 & display status (`resolution · Hz · HDR`), click the display/TV **`⚙`** icon to configure the display backend (`Auto`, `LG webOS`, `DDC/CI`, `None`), pair with an LG webOS TV or adjust TV power options, adjust dimming (`Dimmed X% · Normal Y%` slider, with live preview while hovered), control TV volume/mute, set idle blanking (`Off`, `3m`, `5m`, `10m`, `15m`), toggle `Keep awake while parked` / `Screen select hides HUD`, move or turn off the `Hot corner`, pin or rename audio outputs, or trigger TV standby.
   - **Left-click the corner edge while parked:** Puts the LG C6 into full standby while keeping the PC awake, then automatically wakes the TV via WoL when you leave the corner.

3. **Agent Presence API & Smart Alerts**
   - Local status endpoint at `http://127.0.0.1:49152/status` reports `presence` (`present` | `away_parked` | `away_idle` | `locked`), `present`, `away_seconds`, and `parked_seconds`.
   - `lumitron presence [--json]` exits `0` when present and `1` when away.
   - `lumitron alert [--wake] "Message"` sends a desktop notification when present, and also sends a webOS TV toast when away (when a TV is configured).

4. **Lumitron Screen Mirror** (pairs with the panel scene `screen`, `../firmware/demo_screenshot.py`)
   - **Right-click the Lumitron button** (the 3×4 dot grid) in the corner HUD, click **Screen → Start** in the [Lumitron Manager](#lumitron-manager), or bind `lumitron screen toggle` to a shortcut to open a fullscreen selector; a marching-ants box sized to the panel follows the pointer while the panel previews it live. KWin excludes the selector from the capture on Linux (`SetWindowDisplayAffinity` on Windows), and Dim Inactive is suspended while selecting (`undim_while_selecting`); a still is frozen on the panel before dimming returns.
   - **Wheel** = smooth size · **Alt+wheel** = size in whole panel multiples (1× = 1:1 physical pixels) · **Shift+wheel** (about 2 notches, with a short pause between switches) = sampler: *Smooth* (linear-light area average), *Detail* (DPID detail-preserving downscale, Weber et al. 2016: photos, text, thin lines), *Sharp* (Smooth + light unsharp mask), *Pixel art* (finds the art's pixel grid around the box from where colours change, even at fractional scales; the box snaps to that grid and Alt+wheel steps through whole LEDs per art pixel or art pixels per LED, so 1 art px/LED is lossless; zoomed further out, each LED takes its cell's majority colour; with no grid it votes over screen pixels), *Pixel outline* (the same, but a clearly darker colour that crosses the cell, such as an outline, eye or seam, wins: keeps outlined sprites readable, though dense black-lined art can get dark) · **Ctrl+wheel** = contrast (−8..+8; `lumitron screen contrast +1|-1|N` also works while streaming). Sampler and contrast are saved on commit; Esc discards changes.
   - **Left-click** = still capture · **Right-click** = live stream (box disappears, mirror continues) · **Esc** = cancel. Right-click the Lumitron button in the HUD again (or click **Stop** in the Manager) to stop (the panel keeps the last image); run `lumitron screen reselect` to re-select starting from the last box.
   - On Linux, capture uses xdg-desktop-portal ScreenCast + PipeWire (cursor hidden); KDE asks once, and ticking *Allow restoring* saves the token in `~/.config/lumitron/screen_restore_token`. Its worker (`screen_worker.py`) runs under the system `python3` because it needs PyGObject (GStreamer) and numpy (`python-gobject`, `python-numpy`, `gst-plugin-pipewire`); set `[screen] python` to use another interpreter.
   - On Windows, capture uses GDI grabs (`oslayer/windows/screen_worker.py` via `mss`, primary monitor only; `Lumitron.exe --screen-worker` when frozen).
   - Only changed rows are sent (UDP `5006`, ≤1.4 KB datagrams), with one full settle refresh 0.5 s after motion stops; a static region costs zero traffic. Streaming pauses while the session is locked; panels that reboot get the last image back.

5. **Lumitron Coordinator Control** (pairs with the panel coordinator `../firmware/coord_main.py`, UDP `5007` / TCP `5008`, see `../protocol/PROTOCOL.md`)
   - Finds the panel by unicast `BPING` (ARP neighbours on Linux / `GetIpNetTable` on Windows, then a paced /24 sweep), remembers it in `lumitron_state.json`, and polls its state every 5 s.
   - `lumitron.json` (in `~/.config/lumitron/` on Linux or `%APPDATA%\Lumitron\` on Windows) is the source of truth for the panel's config: the persisted scene `selection` (`{"selection": {"scene": "forest"}}`), overlays and settings. The daemon pushes it when the file changes or the panel's `config_hash` no longer matches the last push. Its optional `"pc"` section holds daemon-only settings and is never sent to the panel (see `src/lumitron_host/lumitron_config.py` for every key).
   - `pc.lock_idle` (`{"action": "nothing" | "dim" | "blank", "level": 0..1}`, default nothing) says what the panel does while the PC is locked or you are away and idle: a `dim` lease at `level`, or a `play blank` lease (a panel without the blank scene refuses it; the daemon logs once and dims to 0 instead).
   - The screen mirror plays the panel's `screen` scene while it selects or streams, and holds it for `still_hold_s` after a still. Mouse streaming is not a lease: it runs exactly while the selected scene is `mouse` (the daemon starts / stops the tracker when the selection changes; `lumitron mouse on|off` and `/mouse` still override it by hand until the next selection change; locking or suspending pauses it and the panel's own offline fallback animates meanwhile).
   - Every override is a lease (`lease_s`, renewed every third of it), so if the daemon dies the panel goes back to its persisted selection; ending a lease early sends UDP `release`.
   - The panel plays one scene, the selection, until you change it (`lumitron lumitron play X`, a click in the [Lumitron Manager](#lumitron-manager) or `POST /lumitron/select`). The daemon saves it in `lumitron.json`, plays it at once and pushes it (debounced 1 s).
   - The **Lumitron button** in the corner HUD (a 3×4 blue-and-white dot grid, dimmed when no panel is found) opens the Lumitron Manager window; right-click it to toggle the screen mirror.
   - On suspend the daemon sends `event sleep` at the very start of sleep (`PrepareForSleep` on Linux / `PBT_APMSUSPEND` on Windows), at the same time as the TV power-off and before Wi-Fi drops, and waits up to `sleep_ack_timeout_s` for the panel to confirm it is on the USB power budget. Shutdown does the same (`PrepareForShutdown` / `WM_QUERYENDSESSION`). `event resume` is retried after resume until the panel answers.

## Windows

Packaged with PyInstaller (`host/packaging/windows/lumitron.spec`, `lumitron_app.py`) and a per-user Inno Setup 6
installer (`host/packaging/windows/lumitron.iss`, no admin rights / UAC). The installed `Lumitron.exe` runs the
PySide6 tray icon, in-process corner HUD (`ui/inproc_hud.py`) and daemon (`desktop_app.py`) in one process; a second
launch raises the running Manager window (or forwards a dropped/opened `.png`). On first start without a saved panel
pairing, the Manager opens "Set up panel over USB" automatically.

Installed layout (`oslayer/windows/paths.py`, using `platformdirs` with stdlib fallbacks):

- **Install directory:** `%LOCALAPPDATA%\Programs\Lumitron\` (`Lumitron.exe`, `_internal\`); registers Start menu / optional desktop shortcuts, `HKCU\...\Run` ("Start at login" in the tray menu), `lumitron://` share links, and `.png` "Open with → Lumitron".
- **Config (`config_dir`):** `%APPDATA%\Lumitron\` (`config.toml`, `lumitron.json`, `client_key.json`).
- **State & data (`state_dir` / `data_dir`):** `%LOCALAPPDATA%\Lumitron\` (`lumitron_state.json`, `updates_notified.json`, `brightness.json`, `recent\`).
- **Cache (`cache_dir`):** `%LOCALAPPDATA%\Lumitron\Cache\`.
- **Logs (`log_dir`):** `%LOCALAPPDATA%\Lumitron\Logs\lumitron.log` (rotating, 1 MB × 3 backups).
- **Self-updater (`host_update.py`):** `%LOCALAPPDATA%\Lumitron\updates\` stores downloaded `Lumitron-Setup-<version>.exe` installers, `pending_host.json` ("At next start"), and Inno Setup's `install.log`.

CLI commands also work as `Lumitron.exe <cli args>` (or `uv run lumitron ...` in a source checkout).

## Quick Start (Linux)

### Recommended (`uv tool`, supports in-app updates)

```bash
# 1. Install system packages (Arch / CachyOS; other distros have equivalents)
sudo pacman -S qt6-declarative kscreen python-gobject python-numpy gst-plugin-pipewire pyside6 uv

# 2. Install Lumitron (the only Linux install method that supports Settings -> Update now)
uv tool install "lumitron @ git+https://github.com/tjedwards/lumitron#subdirectory=host"

# 3. Create ~/.config/lumitron/config.toml, install the launcher/icons/lumitron.service, and start it
#    (fresh installs automatically pick the next free http_port if 127.0.0.1:49152 is already in use)
lumitron install

# 4. Optional (LG webOS TV): set [tv] ip and mac in ~/.config/lumitron/config.toml, then pair
lumitron pair

# 5. Check live status
lumitron status
```

To upgrade or replace an earlier install (preserving `config.toml` and pairing, and restarting `lumitron.service`):

```bash
uv tool install --force "lumitron @ git+https://github.com/tjedwards/lumitron#subdirectory=host" && lumitron install
```

### From a git checkout (development)

```bash
# 1. Write the default config, then optionally set [tv] ip and mac in ~/.config/lumitron/config.toml
cd host && uv sync
uv run lumitron install --no-start

# 2. Optional: pair with the LG C6 (accept the prompt on the TV screen with the remote)
uv run lumitron pair

# 3. Install ~/.local/bin/lumitron, the Lumitron launcher and lumitron.service, and start/restart it
uv run lumitron install

# 4. Check live status
lumitron status
```

## Configuration & Service Management

Active config lives at `~/.config/lumitron/config.toml` on Linux or `%APPDATA%\Lumitron\config.toml` on Windows
(client key at `client_key.json` in the same directory).

`[display] backend` picks what the companion controls: `"auto"` (default: the LG webOS TV when `[tv] ip` is set,
otherwise nothing), `"lg_webos"`, `"ddcci"`, or `"none"` for panel-only installs. Backends live in `lumitron_host/displays/`.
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
  `lumitron_host/displays/profiles/`; your own go in `~/.config/lumitron/displays/*.toml` (or `%APPDATA%\Lumitron\displays\*.toml`),
  which wins over shipped ones. The format is documented in `displays/profile.py`. The HP OMEN OLED 27q profile is an
  **unprobed draft**; `docs/roadmap.md` section 7 has the read-only probing procedure.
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
- **Windows:** EDID comes from `QueryDisplayConfig` and the registry; VCP goes through `monitorcontrol` (Dxva2). Not yet tested on hardware.

Linux service commands:

```bash
systemctl --user restart lumitron.service
journalctl --user -u lumitron.service -f
```

Tests (stdlib `unittest`, no hardware needed):

```bash
uv run python -m unittest discover -s tests -v
```

## CLI Commands

Global flags (`lumitron [-c PATH] [-d] ...`): `-c/--config` sets `config.toml`, `-d/--debug` enables debug logging.

```bash
lumitron status                         # Daemon + mouse + (if configured) LG C6 TV state
lumitron displays [--show-serial]       # Display backends + DDC/CI monitors (EDID, profile, selector); read-only
lumitron setup [OPTIONS]                # Set up/pair a panel over USB (Wi-Fi, timezone, power, blank-board install, --pair-only, --list-ports)
lumitron daemon                         # Run the background daemon in the foreground
lumitron presence [--json]              # User presence for agents/scripts (exit 0=present, 1=away)
lumitron alert [--wake] "Done!"         # Desktop notification if present; + LG C6 toast if away (TV part optional/Linux)
lumitron mouse [on|off|toggle|status]   # Query or toggle Lumitron UDP mouse tracking
lumitron screen [toggle|select|reselect|stop|status]  # Lumitron screen mirror selector / stream / status
lumitron screen contrast [+1|-1|N]      # Adjust mirror contrast (-8..+8), live while streaming
lumitron test-corner                    # 3-second self-test of corner dim + keep-awake inhibit
lumitron install [--no-start]           # Linux: install binary, launcher, icons, lumitron:// handler & systemd unit; Windows source: config + HKCU Run

# Lumitron panel coordinator (`lumitron lumitron ...`)
lumitron lumitron [status]              # Panel state + the daemon's leases (default if subcommand omitted)
lumitron lumitron discover              # Find coordinators on the LAN (unicast /24 sweep)
lumitron lumitron play SCENE [--for T]  # Select a scene (via daemon: saved/pushed; --for T: direct one-off lease on panel)
lumitron lumitron ui [FILE.png]         # Open (or raise) the Lumitron Manager window, or open a PNG on the panel
lumitron lumitron dim LEVEL [--for T] [--fade MS]  # Manual dim in % (0..100), or `auto` to release
lumitron lumitron overlay NAME show|hide [--for S] # Show or hide an overlay (e.g. `clock`)
lumitron lumitron event sleep|shutdown|resume      # Send a power event by hand (sleep/shutdown = USB budget)
lumitron lumitron config push           # Push lumitron.json to the panel now (via daemon if running)

# Share codes (`lumitron share ...`)
lumitron share encode IMAGE [--size WxH] [--loops N] [--delay MS] [--bare|--app]  # Make a share link/code (PNG/GIF)
lumitron share send CODE_OR_LINK        # Show a share code or link on your panel
lumitron share open URI                 # Handle a lumitron:// link (shows picture + notifies)
lumitron share register                 # Register the lumitron:// link handler (Linux; `install` does this too)
lumitron share dismiss | replay         # Turn off the panel's new-picture badge / play the last picture again

# Mirror & PNG images (`lumitron image ...`)
lumitron image open FILE [--notify]     # Show a Lumitron PNG (or exact panel-sized PNG) on the panel via daemon
lumitron image grab                     # Save the panel's current screen-mirror frame to the recent list
lumitron image list                     # List recent captures
lumitron image save ID FILE [--sendable] [--surprise] [--scale 1|10]  # Export a recent capture as plain or sendable PNG

# LG webOS TV commands (optional / Linux; skipped when no TV is configured)
lumitron pair                           # Pair with the LG C6 and auto-detect PC HDMI input
lumitron wake [--no-switch] [--timeout S]  # Wake TV via WoL and switch to pc_input
lumitron off [--force]                  # Input-aware standby (--force to ignore input_aware check)
lumitron screen-off | screen-on | screen-toggle  # TV OLED panel off/on/toggle (keeps HDMI and PC awake)
lumitron inputs                         # List TV external inputs
lumitron input [HDMI_ID]                # Switch TV input (defaults to configured pc_input)
lumitron volume [LEVEL]                 # Get/set TV volume (20, +5, -5, mute, unmute)
lumitron toast "Hello!"                 # Display a webOS toast notification on the TV
```

Share codes (`../protocol/SHARECODE.md`) carry a small picture or animation (up to 16 colours) in a text link that
friends send through any messenger. The link opens a preview page with a "Send to Lumitron" button; the Manager's
Scenes tab also has a "Share code" box to paste one into. The panel plays it a few times, then shows a small
pulsing dot in its top-right corner until `lumitron share dismiss`.

While the daemon runs (and `pc.enabled` is on), `play` and `dim` go through it: `play` saves the selection
and the manual dim replaces the lock / idle dim until `dim auto` (it survives a daemon restart). Without the
daemon, `play` and `dim` talk to the panel directly (`play --for 15m` is then a plain lease).

## Lumitron Manager

A window (`src/lumitron_host/lumitron_manager.qml`) to pick the panel's scene, tune options, manage updates, and set up
panels.

**Opening it** (all paths end in the same window; a second open raises it instead of opening a copy):

- **Corner HUD**: left-click the **Lumitron button** (3×4 blue-and-white dot grid, dimmed when no panel is found;
  shows a blue ring/dot while screen mirroring and a red dot when updates are waiting; hidden when `pc.enabled` is
  `false`). The HUD closes as the window opens. Its tooltip shows what plays; **right-click** toggles the screen mirror.
- **System tray**: click the tray icon or pick **Open Lumitron**.
- **CLI**: `lumitron lumitron ui [file.png]`.
- **App menu / shortcut**: on Linux, `lumitron install` puts `lumitron.desktop` ("Lumitron") in
  `~/.local/share/applications/` (System Settings → Keyboard → Shortcuts → *Add New* → *Application…* → "Lumitron" for a
  global shortcut); on Windows, the installer creates Start menu and optional desktop shortcuts.

Upgrading a Linux install that predates the `lumitron` name (CLI `lg-c6`): run `uv sync && uv run lumitron install`
once. It moves `~/.config/lg-c6` and `~/.cache/lg-c6` to the `lumitron` names (leaving symlinks) and replaces the old
unit, launcher and KWin scripts; KDE global shortcuts bound to the old names need rebinding by hand.

On Linux, the daemon starts the window as the transient user unit `lumitron-ui` (`systemd-run`), so it survives
`systemctl --user restart lumitron` and `systemctl --user stop lumitron-ui` closes it. On Windows, it runs as a
separate `Lumitron.exe --ui-host manager` process.

**Window**:

- **Top bar**: **Scenes | Settings** segmented tabs on the left (with a red dot on **Settings** when a PC app or panel update is waiting) and a connection status pill on the right (panel ID/host, `Switching…`, `Searching for panel…`, or `Push failed: ...` which opens a popup with **Retry now**, **Restart panel**, and **Set up Wi-Fi again…**). Conditional banners below alert you to an unreadable `lumitron.json`, an unpaired PC (**Pair over USB…**), a panel seen on USB but offline on Wi-Fi (**Restart panel** / **Set up Wi-Fi again…**), or a panel firmware update.
- **Scenes tab**: every panel scene as a thumbnail (`live` badge on `screen` and `mouse`; a small clock mark on scenes with their own clock options; a `"Switching…"` progress bar while switching). Click a tile to select it on the panel (clicking `screen` opens it in the right-hand inspector first); the active tile has a bright blue frame and a blue dot next to its title, and the right-hand inspector shows an **Active** badge, per-scene Brightness / HDR overrides (relative to the global level), and any scene-specific options. Selecting `screen` shows the **Mirror off / streaming** card (**Start** / **Stop**) and the recent captures / PNG export section (`1×`, `×10`, `Sendable`, `Gift wrap (surprise)`, `Save now`, `Load…`, `Paste`). Dropping a `.png` file or `https://` image link onto the window displays it on the panel.
- **Clock** (the overlay tile under **Overlays**): show / hide (`on` badge when active) and the clock's options. "Options for *All scenes* | *<the scene playing>*" picks which options edits change: a scene's own options replace the global ones while it plays (its first edit starts from a copy of the global ones; **Use global** drops them). Colors: 16 presets plus hue / saturation / brightness sliders. Background box or shadow with an **Opacity** slider. REST: `PUT /lumitron/overlay/clock` takes a partial patch, with `"scene": name` for a scene's own options; `PUT /lumitron/settings {"scenes": {name: {"clock": null}}}` resets one. Every state-changing request on the daemon's local HTTP port requires an `X-Lumitron` header (and must not carry an `Origin` header); read-only `GET` endpoints such as `/status` stay open.
- **Settings tab**:
  - **Global Brightness**: master `Brightness` and `HDR` sliders.
  - **Orientation**: `Invert X` and `Invert Y` toggles, with live `T / B / L / R` marker preview on the panel (hover or pin **Preview**).
  - **Status LED**: `LED level` slider, colors for solid base states (`Error`, `PC connected`, `Standalone OK`), and colors + flash counts (`1×..9×`) for intermittent alerts (`No Wi-Fi`, `No valid time`, `USB power`, `Booting`).
  - **When the PC is locked or idle**: `Do nothing` / `dim` (with `Dim to` slider) / `blank`.
  - **Updates**: `PC app` (check, `Update now` / `At next start` on Windows or `uv tool install` / instructions on Linux, `Check for PC app updates` toggle) and `Panel` (check, `Update now`, `Stable` / `Beta` channel).
  - **Panel health**: live chip temperature (`°C`, Normal / Warm / Hot, hottest since start), unexpected restarts (`1h`, `8h`, `24h`), and 24 h charts for chip temperature, free memory, and largest free code-memory block.
  - **Panel setup**: **Set up panel over USB…** opens the USB setup wizard (Wi-Fi, timezone, hardware/power preset, blank-board install, pairing, and firmware rollback).

  Every change is written to `lumitron.json` (or `config.toml` for the hot corner) at once (no Apply button); hand edits keep working and are picked up by the window.

**What can hold the panel** (leases, highest first; each ends with `release` and the panel returns to its selection):

1. sleep / shutdown: `event sleep` puts the panel on the USB power budget (unchanged power rule)
2. screen mirror selecting / streaming / holding a still: the `screen` scene
3. PC locked / idle: `pc.lock_idle`
4. a manual dim (`lumitron lumitron dim N`) replaces the lock / idle dim

**lumitron.json keys**: the panel keys are `selection`, `brightness`, `scenes`, `orientation`, `status_led`,
`fade_ms`, `low_heap_kb`, `overlays` (full list in `../protocol/PROTOCOL.md`); `version` and `pc` are never sent.
Keys from older versions (`playlist`, `shuffle`, `schedule`, `brightness_curve`, `usb_scene`, `dim`, `dim_cap`,
`pc.rules`, `pc.presence`) are ignored and not pushed.

```jsonc
{
  "selection": {"scene": "forest"},
  "pc": {"lock_idle": {"action": "dim", "level": 0.2}}
}
```
