#!/usr/bin/env bash
# Provision a gift panel (21x32 in-PC panel, see docs/deployment-plan.html W-06) from a blank or used board.
#
#   tools/provision_gift.sh NAME [--ssid SSID] [--port /dev/ttyACM0] [--channel beta|stable] [--dry-run] [...]
#
# Flashes the pinned MicroPython image, installs the signed release slot from the Pages feed, the release
# ota_key.json, and device.json: 21x32, Molex sense on GP4, 650 mA USB budget, auto updates, CST (the default);
# selects the wordmark scene (the USB power-bank demo). Extra arguments go straight to provision.py (e.g. --ssid
# prompts for the Wi-Fi password; --scene NAME picks another scene; --dry-run first).
# Get the image once (it is gitignored):
#   curl -L -o mpy-bin/ESP32_GENERIC_S3-20260824-v1.29.0.bin \
#     https://micropython.org/resources/firmware/ESP32_GENERIC_S3-20260824-v1.29.0.bin
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ $# -lt 1 || "$1" == -* ]]; then
    sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi
NAME="$1"; shift

PORT=/dev/ttyACM0
CHANNEL=beta          # burn-in on beta; switch to stable afterwards (W-07)
ARGS=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --port) PORT="$2"; shift 2 ;;
        --channel) CHANNEL="$2"; shift 2 ;;
        *) ARGS+=("$1"); shift ;;
    esac
done

BIN=mpy-bin/ESP32_GENERIC_S3-20260824-v1.29.0.bin
FEED=https://tjedwards.github.io/lumitron
[[ -f "$BIN" ]] || { echo "missing $BIN (see the header of this script to download it)" >&2; exit 1; }

exec python3 tools/provision.py --port "$PORT" \
    --flash --bin "$BIN" \
    --release-feed "$FEED" --channel "$CHANNEL" --auto auto \
    --profile 21x32 --sense-pin 4 --usb-ma 650 \
    --name "$NAME" --scene wordmark \
    "${ARGS[@]}"
