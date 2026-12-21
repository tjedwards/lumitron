# Security

Lumitron is a hobby project: an LED panel and a PC companion that talk to each other on a home LAN.

## Reporting a vulnerability

Please report it privately through GitHub's **Report a vulnerability** button (Security tab -> Advisories) on
`tjedwards/lumitron`, not in a public issue. Include what you found, how to reproduce it, and the affected
version or commit. Expect a reply within about a week; fixes ship in the next release, which panels and the
Windows app pick up through their signed automatic updates.

## What the design assumes

- **The LAN is trusted.** The panel's control protocol (`protocol/PROTOCOL.md`, UDP 5007 / TCP 5008) is unencrypted.
  The control token (`control_token` in the board's `device.json`, a fresh one written by "Set up panel over USB" when
  it pairs a PC; legacy: `CONTROL_TOKEN` in `local_secrets.py`) stops accidental control from another PC on the
  network; it is sent in clear text and is not a defence against someone who can sniff the LAN. Don't expose the
  panel's ports to the internet.
- **Per-device secrets never live in the repo.** Wi-Fi credentials, the control token and the panel's identity stay on
  the board (`device.json`, legacy `local_secrets.py`); the pairing token and the webOS client key stay in the PC
  app's config folder (`~/.config/lumitron/` on Linux, `%APPDATA%\Lumitron` on Windows). Please don't paste them into
  issues or logs you share.
- **Updates are signed.** Panel firmware (`protocol/OTA.md`) and the PC app's update feed are signed with Ed25519
  and served over HTTPS from GitHub Pages; the panel and the app check the signature against a public key they ship
  with before installing anything. The signing key lives only in a GitHub environment secret and an offline backup
  (`RELEASING.md`).
