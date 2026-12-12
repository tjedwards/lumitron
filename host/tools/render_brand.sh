#!/usr/bin/env bash
# Render the Lumitron icons from the SVG masters in lumitron_assets/brand/.
# Needs rsvg-convert and ImageMagick (magick). Small sizes (<= 32 px) use the simplified tray drawing.
set -euo pipefail
cd "$(dirname "$0")/../src/lumitron_host/lumitron_assets/brand"
for n in 16 22 24 32 48 64 128 256 512; do
  if [ "$n" -le 32 ]; then src=lumitron-tray.svg; else src=lumitron.svg; fi
  inner=$(( n <= 32 ? n : n * 15 / 16 ))
  rsvg-convert -w "$inner" -h "$inner" --keep-aspect-ratio "$src" \
    | magick - -background none -gravity center -extent "${n}x${n}" -strip "lumitron-$n.png"
done
magick lumitron-16.png lumitron-24.png lumitron-32.png lumitron-48.png lumitron-64.png lumitron-128.png \
  lumitron-256.png lumitron.ico
echo "rendered: $(ls lumitron-*.png lumitron.ico | tr '\n' ' ')"
