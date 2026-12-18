#!/usr/bin/env python
"""Move ENGINE_CONSENSUS_RESET_AT in .env to now, after reviewing a brake.

The consensus brake stays on until the reset time moves past the reviewed
losses. This script updates the setting atomically; restart the engine
afterwards (``make reset-consensus`` does both when Docker Compose runs the
app).

Example:
    .venv/bin/python scripts/reset_consensus.py
"""

from __future__ import annotations

import argparse
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

KEY = "ENGINE_CONSENSUS_RESET_AT="


def stamp(at: datetime) -> str:
    if at.tzinfo is None:
        raise ValueError("reset time needs a UTC offset")
    return at.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def update_text(text: str, at: datetime) -> str:
    """Replace the reset setting, adding it when the file does not have it."""
    line = f"{KEY}{stamp(at)}"
    lines = text.splitlines()
    replaced = False
    for index, current in enumerate(lines):
        if current.strip().startswith(KEY):
            lines[index] = line
            replaced = True
    if not replaced:
        lines.append(line)
    trailing = "\n" if not text or text.endswith("\n") else ""
    return "\n".join(lines) + trailing


def update_env(path: Path, at: datetime) -> str:
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    content = update_text(original, at)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
        if path.exists():
            os.chmod(temporary, path.stat().st_mode & 0o777)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return f"{KEY}{stamp(at)}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument(
        "--at",
        help="ISO time with offset; defaults to now UTC",
    )
    args = parser.parse_args()
    if args.at:
        try:
            at = datetime.fromisoformat(args.at)
        except ValueError as exc:
            parser.error(f"--at is not an ISO time: {exc}")
    else:
        at = datetime.now(UTC)
    try:
        line = update_env(args.env_file, at)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"{args.env_file}: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
