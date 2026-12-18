from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.reset_consensus import stamp, update_env, update_text

AT = datetime(2026, 12, 18, 5, 30, 15, 123456, tzinfo=UTC)


def test_stamp_requires_an_offset_and_uses_utc_seconds() -> None:
    assert stamp(AT) == "2026-12-18T05:30:15Z"
    with pytest.raises(ValueError):
        stamp(datetime(2026, 12, 18, 5, 30, 15))


def test_update_text_replaces_an_existing_setting_and_keeps_comments() -> None:
    text = "# comment\nENGINE_STRATEGY=consensus\nENGINE_CONSENSUS_RESET_AT=old\n"
    updated = update_text(text, AT)
    assert updated == (
        "# comment\nENGINE_STRATEGY=consensus\nENGINE_CONSENSUS_RESET_AT=2026-12-18T05:30:15Z\n"
    )


def test_update_text_appends_when_missing_and_preserves_trailing_newline() -> None:
    assert update_text("ENGINE_MODE=paper", AT) == (
        "ENGINE_MODE=paper\nENGINE_CONSENSUS_RESET_AT=2026-12-18T05:30:15Z"
    )


def test_update_env_replaces_atomically_and_preserves_permissions(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("ENGINE_MODE=paper\nENGINE_CONSENSUS_RESET_AT=\n", encoding="utf-8")
    env.chmod(0o640)
    update_env(env, AT)
    assert env.read_text(encoding="utf-8") == (
        "ENGINE_MODE=paper\nENGINE_CONSENSUS_RESET_AT=2026-12-18T05:30:15Z\n"
    )
    assert env.stat().st_mode & 0o777 == 0o640
