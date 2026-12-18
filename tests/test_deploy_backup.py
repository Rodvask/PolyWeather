"""Behavioural checks for docker/backup.sh with the Postgres tools stubbed."""

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "docker" / "backup.sh"

# pg_dump must create the file it is asked to write, as the real tool does.
PG_DUMP_STUB = """#!/bin/sh
echo "pg_dump $*" >> "$STUB_LOG"
while [ $# -gt 0 ]; do
    if [ "$1" = -f ]; then : > "$2"; fi
    shift
done
"""
FAILING_STUB = '#!/bin/sh\necho "$(basename "$0") $*" >> "$STUB_LOG"\nexit 1\n'
RECORD_STUB = '#!/bin/sh\necho "$(basename "$0") $*" >> "$STUB_LOG"\n'


def _run_backup(
    tmp_path: Path,
    keep: int = 7,
    pg_dump: str = PG_DUMP_STUB,
    *,
    args: tuple[str, ...] = ("--once",),
    extra_env: dict[str, str] | None = None,
):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in {
        "pg_dump": pg_dump,
        "pg_restore": RECORD_STUB,
        "psql": RECORD_STUB,
    }.items():
        (tools / name).write_text(body)
        (tools / name).chmod(0o755)
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "BACKUP_DIR": str(tmp_path / "backups"),
        "BACKUP_KEEP": str(keep),
        **(extra_env or {}),
    }
    result = subprocess.run(
        ["sh", str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


def test_failed_dump_records_error_and_leaves_no_partial(tmp_path):
    result, calls = _run_backup(tmp_path, pg_dump=FAILING_STUB)
    assert result.returncode != 0
    assert "pg_dump failed" in result.stderr
    assert not list((tmp_path / "backups").glob("*.partial"))
    assert any("'error'" in call for call in calls)
    assert not any("'ok'" in call for call in calls)


def test_backup_dumps_database_and_keeps_newest_dumps(tmp_path):
    backups = tmp_path / "backups"
    backups.mkdir()
    for stamp in ("20260101T000000Z", "20260102T000000Z", "20260103T000000Z"):
        (backups / f"polyweather-{stamp}.dump").write_text("old")

    result, calls = _run_backup(tmp_path, keep=2)

    assert result.returncode == 0, result.stderr
    dumps = sorted(p.name for p in backups.glob("polyweather-*.dump"))
    assert len(dumps) == 2
    assert "polyweather-20260103T000000Z.dump" in dumps
    assert not list(backups.glob("artifacts-*"))
    assert any("'ok'" in call for call in calls)


def test_loop_waits_for_migrations_before_catching_up(tmp_path: Path) -> None:
    result, _ = _run_backup(
        tmp_path,
        args=(),
        extra_env={"BACKUP_SCHEMA_WAIT_ATTEMPTS": "1"},
    )
    assert result.returncode != 0
    assert "waiting for migrations" in result.stderr
    assert not list((tmp_path / "backups").glob("*.dump"))


def test_default_compose_stack_runs_the_backup_loop() -> None:
    compose = (ROOT / "docker" / "compose.yaml").read_text(encoding="utf-8")
    backup = compose.split("\n  backup:\n", 1)[1].split("\n  web:\n", 1)[0]
    assert "profiles:" not in backup
    assert "restart: unless-stopped" in backup
