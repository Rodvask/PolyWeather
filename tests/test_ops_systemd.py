"""Structural checks for the user-systemd automation units."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UNIT_DIR = ROOT / "deploy" / "systemd"
TARGET = "polyweather.target"
ALERT_TEMPLATE = "polyweather-alert@.service"
ON_FAILURE = "polyweather-alert@%N.service"
LONG_RUNNING_SERVICES = {
    "polyweather-db.service",
    "polyweather-collector.service",
    "polyweather-wss.service",
    "polyweather-shadow-scheduler.service",
}


def _fields(path: Path) -> dict[str, list[str]]:
    """Parse simple unit assignments, joining systemd continuation lines."""
    fields: dict[str, list[str]] = {}
    for raw_line in path.read_text().replace("\\\n", " ").splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, separator, value = line.partition("=")
        if separator:
            fields.setdefault(key, []).append(value.strip())
    return fields


def test_target_covers_long_running_services_and_every_timer() -> None:
    fields = _fields(UNIT_DIR / TARGET)
    wants = set(" ".join(fields.get("Wants", [])).split())
    timers = {path.name for path in UNIT_DIR.glob("*.timer")}
    assert wants >= LONG_RUNNING_SERVICES
    assert timers <= wants


def test_every_service_is_started_directly_or_by_a_timer() -> None:
    target_wants = set(
        " ".join(_fields(UNIT_DIR / TARGET).get("Wants", [])).split()
    )
    timer_units = {
        fields["Unit"][0]
        for path in UNIT_DIR.glob("*.timer")
        if (fields := _fields(path)).get("Unit")
    }
    # Template instances are started by OnFailure, not by the target or a timer.
    services = {path.name for path in UNIT_DIR.glob("*.service")} - {ALERT_TEMPLATE}
    assert services <= target_wants | timer_units


def test_every_service_and_timer_is_part_of_the_target() -> None:
    units = sorted(UNIT_DIR.glob("*.service")) + sorted(UNIT_DIR.glob("*.timer"))
    assert units
    for unit in units:
        assert "polyweather.target" in _fields(unit).get("PartOf", []), unit.name


def test_timers_do_not_pull_in_their_service_on_start() -> None:
    for path in sorted(UNIT_DIR.glob("*.timer")):
        assert "Requires" not in _fields(path), path.name


def test_every_service_alerts_on_failure() -> None:
    services = sorted(UNIT_DIR.glob("*.service"))
    assert len(services) > 1
    for path in services:
        if path.name == ALERT_TEMPLATE:
            continue
        assert _fields(path).get("OnFailure") == [ON_FAILURE], path.name


def test_alert_template_posts_the_failed_unit_through_the_webhook() -> None:
    fields = _fields(UNIT_DIR / ALERT_TEMPLATE)
    # An alert unit that alerts on itself would fail in a loop.
    assert "OnFailure" not in fields
    assert fields["Type"] == ["oneshot"]
    assert "polyweather.target" in fields["PartOf"]
    exec_start = " ".join(fields["ExecStart"])
    assert "scripts/alert_unit_failure.py" in exec_start
    # %i is the failed unit name without its type suffix.
    assert exec_start.rstrip().endswith("%i.service")


def test_installer_installs_and_restarts_the_target() -> None:
    installer = (ROOT / "deploy" / "install-systemd.sh").read_text()
    assert "*.target" in installer
    assert "systemctl --user restart polyweather.target" in installer
    assert "enable --now polyweather.target" not in installer
