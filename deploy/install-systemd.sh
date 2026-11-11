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
for unit in "$ROOT"/deploy/systemd/*.service "$ROOT"/deploy/systemd/*.timer "$ROOT"/deploy/systemd/*.target; do
  name="$(basename "$unit")"
  sed "s|@PROJECT_DIR@|$ROOT|g" "$unit" > "$UNIT_DIR/$name"
  echo "installed $UNIT_DIR/$name"
done

echo "Run: systemctl --user daemon-reload"
echo "Then: systemctl --user enable polyweather.target"
echo "      systemctl --user restart polyweather.target"
if [[ "$ENABLE" -eq 1 ]]; then
  systemctl --user daemon-reload
  # Stop the target first when an earlier install already has it active; the
  # PartOf links propagate the stop to the group. Legacy installs that enabled
  # individual units are still active, so stop those explicitly before the
  # target starts them from the freshly loaded unit files.
  systemctl --user stop polyweather.target >/dev/null 2>&1 || true
  for unit in "$ROOT"/deploy/systemd/*.service "$ROOT"/deploy/systemd/*.timer; do
    name="$(basename "$unit")"
    systemctl --user disable "$name" >/dev/null 2>&1 || true
    systemctl --user stop "$name" >/dev/null 2>&1 || true
  done
  systemctl --user enable polyweather.target
  # Restart also starts an inactive target after the legacy stop above.
  systemctl --user restart polyweather.target
  # User units do not start at boot unless lingering is enabled. This is
  # normally permitted for the current user; do not fail an otherwise valid
  # install if the policy forbids it.
  if command -v loginctl >/dev/null 2>&1; then
    if ! loginctl show-user "$USER" -p Linger --value 2>/dev/null | grep -qx yes; then
      loginctl enable-linger "$USER" 2>/dev/null || \
        echo "warning: could not enable lingering; run: loginctl enable-linger $USER" >&2
    fi
  fi
  echo "enabled; check: systemctl --user list-timers 'polyweather-*' --all"
  echo "               systemctl --user status polyweather.target"
fi
