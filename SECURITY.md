# Security

Lumitron is a hobby project: an LED panel and a PC companion that talk to each other on a home LAN.

## Reporting a vulnerability

Please report it privately through GitHub's **Report a vulnerability** button (Security tab -> Advisories) on
`tjedwards/lumitron`, not in a public issue. Include what you found, how to reproduce it, and the affected
version or commit. Expect a reply within about a week; fixes ship in the next release (for now: update the PC app from the repo and
reflash the panel over USB, see below).

## What the design assumes

- **The LAN is trusted.** The panel's control protocol (`protocol/PROTOCOL.md`, UDP 5007 / TCP 5008) is unencrypted.
  The optional `CONTROL_TOKEN` stops accidental control from another PC on the network; it is sent in clear text and
  is not a defence against someone who can sniff the LAN. Don't expose the panel's ports to the internet.
- **Per-device secrets never live in the repo.** Wi-Fi credentials, the control token and the panel's identity stay on
  the board (`local_secrets.py`, `device.json`); the webOS client key and tokens stay in `~/.config/lumitron/` on the
  PC. Please don't paste them into issues or logs you share.
- Over-the-air updates (planned, `docs/roadmap.md`) will be signed (Ed25519) and served over HTTPS; until
  they ship, firmware is installed over USB only.
