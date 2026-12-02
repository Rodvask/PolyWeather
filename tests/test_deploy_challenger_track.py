"""The epsilon-floored challenger track is enabled in both runtimes.

Enabling it is a deployment decision recorded in `docs/DEPLOYMENT.md`; these
checks pin the two scheduler commands and the documentation that describes
them, so a later edit cannot silently drop the flag (and with it the forward
evidence) or start claiming the track is off.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CRONTAB = ROOT / "docker" / "crontab"
NOWCAST_SERVICE = ROOT / "deploy" / "systemd" / "polyweather-nowcast.service"
FLAG = "--challenger-floor 0.001"


def _jobs(path: Path, script: str) -> list[str]:
    """Return the command part of every scheduler line that runs `script`."""
    jobs = []
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or script not in line:
            continue
        jobs.append(line)
    return jobs


def test_docker_cron_runs_the_nowcast_with_the_challenger_floor() -> None:
    jobs = _jobs(CRONTAB, "scripts/nowcast_intraday.py")
    assert len(jobs) == 1, jobs
    # The row keeps its 10-minute schedule and --once, and adds the floor.
    assert jobs[0].startswith("*/10 * * * * "), jobs[0]
    assert "scripts/nowcast_intraday.py --once " in jobs[0], jobs[0]
    assert jobs[0].rstrip().endswith(FLAG), jobs[0]


def test_systemd_nowcast_unit_keeps_the_forward_lock_and_adds_the_floor() -> None:
    exec_start = next(
        line.split("=", 1)[1]
        for line in NOWCAST_SERVICE.read_text().splitlines()
        if line.startswith("ExecStart=")
    )
    assert "scripts/nowcast_intraday.py --once" in exec_start, exec_start
    # The locked primary track is unchanged: the lock manifest still applies.
    assert "--forward-lock @PROJECT_DIR@/docs/forward-lock-2026-11-14.json" in exec_start
    assert exec_start.rstrip().endswith(FLAG), exec_start


def test_docs_no_longer_describe_the_track_as_disabled() -> None:
    deployment = (ROOT / "docs" / "DEPLOYMENT.md").read_text()
    assert "Epsilon-floored challenger track (enabled)" in deployment
    assert "(not enabled)" not in deployment
    for doc in ("DEPLOYMENT.md", "FORWARD_LOCK.md", "COMMANDS.md"):
        text = (ROOT / "docs" / doc).read_text()
        for stale in (
            "No unit, timer or compose job passes it",
            "no unit or compose service passes it",
            "the deployment does not enable it",
        ):
            assert stale not in text, (doc, stale)
