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


def _run_backup(tmp_path: Path, keep: int = 7, pg_dump: str = PG_DUMP_STUB):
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
    }
    result = subprocess.run(
        ["sh", str(SCRIPT), "--once"],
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
