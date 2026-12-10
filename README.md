# Lumitron

An LED-matrix desk panel and the PC app that drives it.

- **Panel:** a Waveshare ESP32-S3-Zero running MicroPython, behind a WS2812 matrix (21x31 / 21x32, or the original
  11x16). It plays animated scenes (fire, matrix rain, parallax forest and desert, a clock, a live screen mirror,
  mouse trails), fades between them, draws a clock overlay, and stays inside the power budget of its supply.
- **PC companion:** a Linux (KDE Plasma / Wayland) daemon and CLI, `lumitron`, that finds the panel on the LAN, keeps
  its config, switches scenes, mirrors part of the screen, streams the mouse, and dims the panel when the PC locks or
  sleeps. It also integrates an LG C6 OLED TV over webOS (wake, input switching, panel-off on lock), which is optional.
  Windows 11 support is planned.

![Lumitron Manager: scene picker](docs/screenshots/manager_scenes.png)

## Repository

| Path | What |
|---|---|
| [`firmware/`](firmware/) | MicroPython for the panel. Flat, mirroring the board's filesystem. [README](firmware/README.md) |
| [`host/`](host/) | PC companion, Python package `lumitron_host`, CLI `lumitron`. [README](host/README.md) |
| [`protocol/`](protocol/) | The panel <-> PC wire contract: [PROTOCOL.md](protocol/PROTOCOL.md) and golden fixtures |
| [`docs/`](docs/) | [Roadmap](docs/roadmap.md) (OTA updates, Windows, more displays) and screenshots |

## Quick start (development)

```bash
# PC companion (Linux; the UI and screen mirror also need qml6, kscreen-doctor, python-gobject,
# python-numpy and gst-plugin-pipewire from the distro, see host/README.md)
cd host && uv sync && uv run python -m unittest discover -s tests -q
uv run lumitron --help

# Firmware, on the desktop simulator (no board needed)
cd firmware && python3 tools/check_runtime.py
LUMITRON_PROFILE=21x31 python3 demo_fire.py

# Firmware, on a board: build and upload the bundle (needs mpy-cross 1.29 and mpremote)
cd firmware && python3 tools/build_mpy.py --upload
```

Setting up a board (Wi-Fi in `local_secrets.py`, the panel profile in `device.json`) is described in
[firmware/README.md](firmware/README.md); the PC side (config, TV pairing, systemd service) in
[host/README.md](host/README.md).

## License

[MIT](LICENSE). Security reports: see [SECURITY.md](SECURITY.md).
