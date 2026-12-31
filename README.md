<p align="center"><img src="host/src/lumitron_host/lumitron_assets/brand/lumitron.svg" alt="Lumitron logo" width="140"></p>

# Lumitron

An LED-matrix desk panel and the PC app that drives it.

- **Panel:** a Waveshare ESP32-S3-Zero running MicroPython, behind a WS2812 matrix (21x31 / 21x32, or the original
  11x16). It plays animated scenes (fire, matrix rain, parallax forest and desert, a clock, a live screen mirror,
  mouse trails), fades between them, draws a clock overlay, and stays inside the power budget of its supply.
- **PC companion:** a tray app, Lumitron Manager, and CLI, `lumitron`, for Windows 11 (per-user installer that
  updates itself) and Linux (KDE Plasma / Wayland). It finds the panel on the LAN, keeps its config, switches scenes,
  mirrors part of the screen, streams the mouse, and dims the panel when the PC locks or sleeps. On Linux it also
  integrates an LG C6 OLED TV over webOS (wake, input switching, panel-off on lock), which is optional.
- **Updates:** signed over-the-air firmware updates with rollback, and PC-app updates, both from this repository's
  GitHub releases ([RELEASING.md](RELEASING.md), [protocol/OTA.md](protocol/OTA.md)).

Got a panel as a gift? The getting-started guide is at **https://tjedwards.github.io/lumitron/**
([docs/gift-README.md](docs/gift-README.md) is the same guide as a file).

![Lumitron Manager: scene picker](docs/screenshots/manager_scenes.png)

## Repository

| Path | What |
|---|---|
| [`firmware/`](firmware/) | MicroPython for the panel. Flat, mirroring the board's filesystem. [README](firmware/README.md) |
| [`host/`](host/) | PC companion, Python package `lumitron_host`, CLI `lumitron`. [README](host/README.md) |
| [`protocol/`](protocol/) | The panel <-> PC wire contract: [PROTOCOL.md](protocol/PROTOCOL.md) and golden fixtures |
| [`docs/`](docs/) | [Roadmap](docs/roadmap.md) (OTA updates, Windows, more displays) and screenshots |

## Setting up a gifted panel

A gifted panel already has its firmware and release signing key installed; you only need to give it your Wi-Fi,
timezone, and pair it with your PC once over USB:

1. Plug the panel into your PC with a USB **data** cable (some cables carry power only).
2. Open **Lumitron Manager** -> **Settings** -> **Set up panel over USB...**, pick the panel's serial port, choose
   your 2.4 GHz Wi-Fi network and timezone, and click **Save and restart panel**.
   - From a terminal, run `lumitron setup` instead (use `lumitron setup --list-ports` to list ports, or
     `lumitron setup --pair-only` later without USB if LAN discovery timed out).
3. The panel saves your Wi-Fi, timezone, and a fresh LAN token to its `device.json`, restarts, joins Wi-Fi, and pairs
   automatically with your PC.

- **Linux:** if opening `/dev/ttyACM0` fails with permission denied, add your user to the serial group
  (`sudo usermod -aG dialout $USER`, or `uucp` on Arch), then log out and back in.
- **Windows:** the panel appears as a `COM` port (e.g. `COM5`). When a single panel is plugged in it is selected
  automatically; otherwise choose it in the setup dialog or pass `--port COM5`.

## Install on Linux (Arch / CachyOS, KDE Plasma 6)

`uv tool` is the recommended Linux install method: it installs `lumitron` cleanly per-user and supports the
built-in **Update now** button in Lumitron Manager.

```bash
# 1. System packages (UI, tray icon, screen mirror, uv)
sudo pacman -S qt6-declarative kscreen python-gobject python-numpy gst-plugin-pipewire pyside6 uv

# 2. Optional: USB serial access for `lumitron setup` (log out and back in after)
sudo usermod -aG uucp "$USER"

# 3. Install Lumitron and set up the user service, launcher, icons and lumitron:// handler
uv tool install "lumitron @ git+https://github.com/tjedwards/lumitron#subdirectory=host"
lumitron install
```

- **Upgrading / replacing an older install:** run `uv tool install --force "lumitron @ git+https://github.com/tjedwards/lumitron#subdirectory=host" && lumitron install` (or click **Update now** in Settings). Existing `~/.config/lumitron/config.toml` and panel pairing are preserved, and `lumitron.service` is restarted automatically.
- **Multiple users on one machine:** on a fresh install (when `config.toml` does not exist yet), `lumitron install` automatically checks whether `127.0.0.1:49152` is already in use and picks the next free `http_port` (e.g. `49153`).

## Quick start (development)

```bash
# PC companion (Linux; the UI and screen mirror also need qml6, kscreen-doctor, python-gobject,
# python-numpy and gst-plugin-pipewire from the distro, see host/README.md)
cd host && uv sync && uv run python -m unittest discover -s tests -q
uv run lumitron --help

# Firmware, on the desktop simulator (no board needed)
cd firmware && python3 tools/check_runtime.py
LUMITRON_PROFILE=21x31 python3 demo_fire.py

# Firmware, on a pre-OTA dev board: build and upload the bundle (needs mpy-cross 1.29 and mpremote).
# Boards on the OTA slot layout (gifted panels) take releases or tools/provision.py instead.
cd firmware && python3 tools/build_mpy.py --upload
```

Setting up a board (its profile, power settings, Wi-Fi and token in `device.json`, written by `lumitron setup` or
`firmware/tools/provision.py`) is described in [firmware/README.md](firmware/README.md); the PC side (config, TV
pairing, systemd service) in [host/README.md](host/README.md); the Windows build in `host/packaging/windows/`; cutting
a release in [RELEASING.md](RELEASING.md).

## License

[MIT](LICENSE). Security reports: see [SECURITY.md](SECURITY.md).
