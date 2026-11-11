#!/usr/bin/env bash
# Render the user units in a temporary XDG root and validate them with
# systemd-analyze. This catches syntax/dependency errors without enabling or
# starting anything on the current machine.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if ! command -v systemd-analyze >/dev/null 2>&1; then
  echo "systemd-analyze is required to verify the units" >&2
  exit 2
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

XDG_CONFIG_HOME="$TMP" "$ROOT/deploy/install-systemd.sh" >/dev/null
UNIT_DIR="$TMP/systemd/user"

XDG_CONFIG_HOME="$TMP" systemd-analyze --user verify \
  "$UNIT_DIR"/*.service "$UNIT_DIR"/*.timer "$UNIT_DIR"/*.target

count="$(find "$UNIT_DIR" -maxdepth 1 -type f | wc -l)"
echo "systemd units: ok ($count files)"
