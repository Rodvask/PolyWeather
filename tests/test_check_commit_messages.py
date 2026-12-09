from __future__ import annotations

import pytest

from scripts.check_commit_messages import problems


@pytest.mark.parametrize(
    "subject",
    [
        "feat(engine): add a re-entry cooldown after sells",
        "fix: keep the position column visible",
        "feat(engine)!: replace research pipeline with observation-driven engine",
        "build(deps): bump httpx from 0.28.1 to 0.29.0",
        "docs(release): document protected main and linear hotfix flow",
        "fix(admin): show `ENGINE_MODE` in the header",
        "feat(brand): PolyWeather identity for README and dashboard",
        "fixup! feat(engine): add a re-entry cooldown",
        "build(deps): bump the python group across 1 directory with 5 updates (#11)",
    ],
)
def test_valid_subjects(subject: str) -> None:
    assert problems(subject) == []


@pytest.mark.parametrize(
    ("subject", "fragment"),
    [
        ("Merge pull request #5 from Rodvask/feat/x", "expected"),
        ("ops: refresh labels after each local day close", "expected"),
        ("feat(Engine): add cooldown", "expected"),
        ("feat(engine): add cooldown.", "period"),
        ("feat:add cooldown", "expected"),
        ("feat(engine): " + "x" * 80, "characters"),
    ],
)
def test_invalid_subjects(subject: str, fragment: str) -> None:
    found = problems(subject)
    assert found and any(fragment in problem for problem in found)
