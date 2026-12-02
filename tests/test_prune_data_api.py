"""Tests for the retired Data API pruner.

``data_api_trades``/``data_api_activity`` are a permanent research corpus
(docs/RESEARCH.md: daily events since January 2025), so they have no retention
spec and the old entry point refuses to delete anything.
"""

from __future__ import annotations

import pytest

from polyweather.storage.retention import RETENTION_SPECS, get_spec
from scripts import prune_data_api

DATA_API_TABLES = ("data_api_trades", "data_api_activity")


@pytest.mark.parametrize("table", DATA_API_TABLES)
def test_data_api_tables_have_no_retention_spec(table: str) -> None:
    assert table not in {spec.name for spec in RETENTION_SPECS}
    with pytest.raises(KeyError):
        get_spec(table)


def test_pruner_refuses_without_opening_a_connection(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A stale systemd/cron entry must fail visibly and delete nothing; the DSN
    # points nowhere, so a connection attempt would also fail the exit code.
    code = prune_data_api.main(
        ["--dsn", "postgresql://nobody@127.0.0.1:1/none", "--apply", "--keep-days", "730"],
    )

    assert code == 2
    error = capsys.readouterr().err
    assert "permanent research corpus" in error
    for table in DATA_API_TABLES:
        assert table in error
