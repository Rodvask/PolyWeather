#!/usr/bin/env bash
# Re-render the PNG exports in this directory from their SVG sources with
# headless Chromium. Usage: assets/brand/render.sh  (CHROME=/path/to/chrome to override)
set -euo pipefail

cd "$(dirname "$0")"

chrome="${CHROME:-}"
if [[ -z "$chrome" ]]; then
  for candidate in chromium chromium-browser google-chrome google-chrome-stable \
    ~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome; do
    if command -v "$candidate" >/dev/null 2>&1; then
      chrome="$candidate"
      break
    fi
  done
fi
[[ -n "$chrome" ]] || { echo "No Chromium found; set CHROME=/path/to/chrome" >&2; exit 1; }

# render <svg> <png> <width> <height> <background RRGGBBAA>
render() {
  "$chrome" --headless --no-sandbox --disable-gpu --hide-scrollbars \
    --force-device-scale-factor=1 --default-background-color="$5" \
    --window-size="$3,$4" --screenshot="$PWD/$2" "file://$PWD/$1" >/dev/null 2>&1
  echo "$2 ($3x$4)"
}

render favicon.svg favicon-32.png 32 32 00000000
# iOS masks its own corners, so the touch icon is a full-bleed square.
render favicon.svg apple-touch-icon.png 180 180 2E6BFFFF
render mark.svg mark-512.png 512 512 00000000
render social-preview.svg social-preview.png 1280 640 0B1220FF
