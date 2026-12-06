#!/bin/sh
# Render the Wax icons from SVG to PNG with macOS Quick Look (qlmanage) and sips.
# Usage: sh scripts/make-icons.sh   (from web/)
set -eu
cd "$(dirname "$0")/.."
tmp="$(mktemp -d)"
qlmanage -t -s 1024 -o "$tmp" scripts/icon-source.svg >/dev/null
qlmanage -t -s 1024 -o "$tmp" scripts/icon-maskable.svg >/dev/null
src="$tmp/icon-source.svg.png"
mask="$tmp/icon-maskable.svg.png"
sips -z 180 180 "$src" --out public/apple-touch-icon.png >/dev/null
sips -z 192 192 "$src" --out public/icon-192.png >/dev/null
sips -z 512 512 "$src" --out public/icon-512.png >/dev/null
sips -z 32 32 "$src" --out public/icon-32.png >/dev/null
sips -z 512 512 "$mask" --out public/icon-maskable-512.png >/dev/null
mv "$tmp" "${HOME}/.Trash/wax-icons-tmp-$$" 2>/dev/null || true
for f in public/apple-touch-icon.png public/icon-192.png public/icon-512.png public/icon-32.png public/icon-maskable-512.png; do
  sips -g pixelWidth -g pixelHeight -g format -g hasAlpha "$f" | tr '\n' ' '; echo
done
