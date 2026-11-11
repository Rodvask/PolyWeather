#!/usr/bin/env bash
# Install PolyWeather user systemd units. Run without --enable first, review,
# then enable. No sudo is required for user units.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
ENABLE=0
if [[ "${1:-}" == "--enable" ]]; then
  ENABLE=1
elif [[ $# -gt 0 ]]; then
  echo "usage: $0 [--enable]" >&2
  exit 2
fi

if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
  echo "missing $ROOT/.venv/bin/python; create the venv first" >&2
  exit 1
fi
mkdir -p "$UNIT_DIR"
for unit in "$ROOT"/deploy/systemd/*.service "$ROOT"/deploy/systemd/*.timer; do
  name="$(basename "$unit")"
  sed "s|@PROJECT_DIR@|$ROOT|g" "$unit" > "$UNIT_DIR/$name"
  echo "installed $UNIT_DIR/$name"
done

echo "Run: systemctl --user daemon-reload"
echo "Then: systemctl --user enable --now polyweather-db.service polyweather-collector.service polyweather-wss.service polyweather-shadow-scheduler.service polyweather-nowcast.timer polyweather-challenger.timer polyweather-drift.timer polyweather-forward-audit.timer polyweather-labels.timer polyweather-forward-score.timer polyweather-prices.timer polyweather-health.timer"
if [[ "$ENABLE" -eq 1 ]]; then
  systemctl --user daemon-reload
  systemctl --user enable --now polyweather-db.service
  systemctl --user enable --now polyweather-collector.service
  systemctl --user enable --now polyweather-wss.service
  systemctl --user enable --now polyweather-shadow-scheduler.service
  systemctl --user enable --now polyweather-nowcast.timer
  systemctl --user enable --now polyweather-challenger.timer
  systemctl --user enable --now polyweather-drift.timer
  systemctl --user enable --now polyweather-forward-audit.timer
  systemctl --user enable --now polyweather-labels.timer
  systemctl --user enable --now polyweather-forward-score.timer
  systemctl --user enable --now polyweather-prices.timer
  systemctl --user enable --now polyweather-health.timer
  # User units do not start at boot unless lingering is enabled. This is
  # normally permitted for the current user; do not fail an otherwise valid
  # install if the policy forbids it.
  if command -v loginctl >/dev/null 2>&1; then
    if ! loginctl show-user "$USER" -p Linger --value 2>/dev/null | grep -qx yes; then
      loginctl enable-linger "$USER" 2>/dev/null || \
        echo "warning: could not enable lingering; run: loginctl enable-linger $USER" >&2
    fi
  fi
  echo "enabled; check: systemctl --user status polyweather-db.service polyweather-collector.service polyweather-wss.service"
fi
