## Agent Notes

- Monorepo: `firmware/` (MicroPython for the ESP32-S3-Zero panel; see `firmware/README.md`), `host/` (PC companion,
  package `lumitron_host`, CLI `lumitron`), `protocol/` (the panel <-> PC wire contract), `docs/` (roadmap,
  screenshots).
- Tests: `cd host && uv run python -m unittest discover -s tests -q`; `cd firmware && python3 tools/check_runtime.py`
  and `python3 tools/bundle.py --size`.
- Wire changes: follow `protocol/PROTOCOL.md` (proto skew rule) and update `protocol/fixtures/`.
- Firmware files the panel runs are listed in `firmware/tools/bundle.py` (`BUNDLE_FILES`); keep it in sync.
- Phone web remote (`firmware/web_remote/index.html`, compiled to `firmware/lumitron_web_ui.py` via
  `cd firmware && python3 tools/build_web_ui.py`): keep Clock & Marquee overlay options in sync with
  `host/src/lumitron_host/qml/lumitron/` and `lumitron_config.py` whenever overlay or scene options change.
- Never commit per-device data (chip IDs, IPs, MACs, tokens, Wi-Fi credentials): those live in the board's
  `device.json` / `local_secrets.py` and the host's `~/.config/lumitron/`.
