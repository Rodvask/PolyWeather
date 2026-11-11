from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from polyweather.storage.postgres import PostgresStore
from scripts.promote_model import (
    PromotionError,
    PromotionPlan,
    _apply,
    _champion_scopes,
    _current_champions,
    plan_promotion,
    plan_rollback,
)

TEST_DSN = os.getenv("TEST_DATABASE_URL")


def _report(*versions: str, promote: bool = True, best: str | None = None) -> dict:
    scores = [
        {
            "model_version": version,
            "model_family": "ensemble",
            "n_ladders": 40,
            "n_brackets": 440,
            "brier": 0.10 + index * 0.01,
            "logloss": 0.30,
            "top1": 0.8,
            "n_settled": 40,
            "net_pnl": 1.0,
            "roi": 0.05,
            "fill_rate": 1.0,
        }
        for index, version in enumerate(versions)
    ]
    return {
        "scores": scores,
        "recommendation": {
            "current_champion": versions[0] if versions and not promote else None,
            "best_version": best if best is not None else (versions[0] if versions else None),
            "promote": promote,
            "reason": "challenger_brier_gain" if promote else "insufficient_improvement",
        },
    }


def test_plan_promotion_without_champion() -> None:
    plan = plan_promotion(
        target="v2",
        target_status="research",
        current_champions=[],
        report=_report("v2"),
    )
    assert plan.target == "v2"
    assert plan.previous is None
    assert plan.demote == ()
    assert plan.scores["model_version"] == "v2"


def test_plan_promotion_replaces_champion_once() -> None:
    plan = plan_promotion(
        target="v2",
        target_status="research",
        current_champions=["v1"],
        report=_report("v1", "v2", best="v2"),
    )
    assert plan.previous == "v1"
    assert plan.demote == ("v1",)


def test_plan_promotion_fails_closed() -> None:
    with pytest.raises(PromotionError, match="already champion"):
        plan_promotion(
            target="v1",
            target_status="champion",
            current_champions=["v1"],
            report=_report("v1"),
        )
    with pytest.raises(PromotionError, match="does not recommend"):
        plan_promotion(
            target="v2",
            target_status="research",
            current_champions=[],
            report=_report("v2", promote=False),
        )
    with pytest.raises(PromotionError, match="recommends"):
        plan_promotion(
            target="v2",
            target_status="research",
            current_champions=[],
            report=_report("v1", "v2", best="v1"),
        )
    with pytest.raises(PromotionError, match="no settled"):
        plan_promotion(
            target="v3",
            target_status="research",
            current_champions=[],
            report=_report("v1", "v2", best="v3"),
        )
    with pytest.raises(PromotionError, match="multiple champions"):
        plan_promotion(
            target="v3",
            target_status="research",
            current_champions=["v1", "v2"],
            report=_report("v1", "v2", "v3", best="v3"),
        )


def test_plan_promotion_requires_economic_evidence() -> None:
    report = _report("v2")
    report["scores"][0]["n_settled"] = 0
    report["scores"][0]["net_pnl"] = 0.0
    with pytest.raises(PromotionError, match="insufficient economic evidence"):
        plan_promotion(
            target="v2",
            target_status="research",
            current_champions=[],
            report=report,
        )
    report["scores"][0]["n_settled"] = 40
    report["scores"][0]["net_pnl"] = -0.01
    with pytest.raises(PromotionError, match="non-positive counterfactual"):
        plan_promotion(
            target="v2",
            target_status="research",
            current_champions=[],
            report=report,
        )


def test_plan_rollback_requires_audited_predecessor() -> None:
    plan = plan_rollback(
        target="v1",
        current_champions=["v2"],
        previous_from_audit="v1",
    )
    assert plan.target == "v1"
    assert plan.previous == "v2"
    assert plan.demote == ("v2",)

    with pytest.raises(PromotionError, match="not the version replaced"):
        plan_rollback(
            target="v0",
            current_champions=["v2"],
            previous_from_audit="v1",
        )
    with pytest.raises(PromotionError, match="exactly one"):
        plan_rollback(
            target="v1",
            current_champions=[],
            previous_from_audit="v1",
        )


@pytest.mark.skipif(not TEST_DSN, reason="TEST_DATABASE_URL not set")
def test_apply_commits_before_connection_close() -> None:
    suffix = uuid4().hex[:10]
    old = f"test-promote-old-{suffix}"
    new = f"test-promote-new-{suffix}"
    other_family = f"test-promote-other-{suffix}"
    other_lead = f"test-promote-lead2-{suffix}"
    artifact = Path("artifacts/models/ensemble-equal-weight-2026-11-09.json")
    plan = PromotionPlan(
        action="promote",
        target=new,
        previous=old,
        demote=(old,),
        reason="integration",
        scores={"model_version": new},
    )
    try:
        with PostgresStore(TEST_DSN) as store:
            for name, family, lead, status in (
                (old, "integration", 1, "champion"),
                (new, "integration", 1, "research"),
                (other_family, "integration-other", 1, "champion"),
                (other_lead, "integration", 2, "champion"),
            ):
                store.conn.execute(
                    """
                    INSERT INTO model_versions (
                        model_version, model_family, data_cutoff, config_hash,
                        config, artifact_path, artifact_sha256, status
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        name,
                        family,
                        "2026-11-09",
                        suffix,
                        Jsonb({"lead_days": lead}),
                        str(artifact),
                        "sha",
                        status,
                    ),
                )
            store.commit()
            assert _current_champions(store, family="integration", lead_days=1) == [old]
            assert len(_champion_scopes(store)) == 3
            _apply(store, plan, reason="integration")
            store.commit()

        with PostgresStore(TEST_DSN) as store:
            statuses = dict(
                store.conn.execute(
                    "SELECT model_version, status FROM model_versions "
                    "WHERE model_version IN (%s, %s)",
                    (old, new),
                ).fetchall(),
            )
            audit = store.conn.execute(
                """
                SELECT action, model_version, previous_version, reason
                FROM model_promotions
                WHERE model_version = %s AND previous_version = %s
                ORDER BY promotion_id DESC LIMIT 1
                """,
                (new, old),
            ).fetchone()
            assert statuses == {old: "retired", new: "champion"}
            assert audit == ("promote", new, old, "integration")
            assert _current_champions(store, family="integration", lead_days=1) == [new]
            assert _current_champions(store, family="integration-other", lead_days=1) == [
                other_family,
            ]
            assert _current_champions(store, family="integration", lead_days=2) == [other_lead]
    finally:
        with PostgresStore(TEST_DSN) as store:
            store.conn.execute(
                "DELETE FROM model_promotions WHERE model_version IN (%s, %s, %s, %s)",
                (old, new, other_family, other_lead),
            )
            store.conn.execute(
                "DELETE FROM model_versions WHERE model_version IN (%s, %s, %s, %s)",
                (old, new, other_family, other_lead),
            )
            store.commit()
