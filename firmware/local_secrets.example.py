"""
Lumitron -- Local Secrets Template (legacy fallback)

Legacy: `device.json` (written over USB by `lumitron setup` or `tools/provision.py`)
wins per key for Wi-Fi, timezone, and `control_token`. `local_secrets.py` is kept as
a one-time fallback for boards that have not migrated yet (and for `NTP_HOST`).

Copy this file to `local_secrets.py` (gitignored), fill in your real values,
and upload `local_secrets.py` once to ESP32 flash alongside `devices.py`.

Named `local_secrets.py` (rather than `secrets.py`) so it never collides with
Python 3's built-in `secrets` standard library module on desktop.
"""

# WiFi credentials: NTP time, PC control (lumitron_control.py) and the mouse / screen scenes
WIFI_SSID = ""
WIFI_PASS = ""
# NTP_HOST = "pool.ntp.org"  # optional NTP server
# CONTROL_TOKEN = ""         # optional: the PC must send this token with every command (see protocol/PROTOCOL.md)
TIMEZONE_OFFSET_HOURS = -6  # Standard time offset: -6 for US Central (CST), -5 for EST, -8 for PST
USE_US_DST = True           # Automatically add +1 hr during US Daylight Saving Time (2nd Sun Mar -> 1st Sun Nov)
