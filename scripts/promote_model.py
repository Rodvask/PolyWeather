#!/usr/bin/env python
"""Plan or apply a human-approved champion promotion or rollback.

The challenger report remains the gate: a promotion is only planned when its
recommendation names the requested version and says ``promote``. Applying is
opt-in with ``--apply --confirm-version`` and is recorded in
``model_promotions``. Rollback returns to the version that the current
champion replaced, as recorded in that audit table.

Neither path changes inference; it changes the registry status and audit trail.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from polyweather.models.artifacts import resolve_artifact_path
from polyweather.storage.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://polyweather:polyweather@127.0.0.1:5433/polyweather",
)


class PromotionError(ValueError):
    """A requested transition failed a safety gate."""


@dataclass(frozen=True, slots=True)
class RegisteredVersion:
    model_version: str
    status: str
    family: str
    lead_days: int
    path: Path
    sha256: str


@dataclass(frozen=True, slots=True)
class PromotionPlan:
    action: str
    target: str
    previous: str | None
    demote: tuple[str, ...]
    reason: str
    scores: dict[str, Any]


def _artifact_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _registered_version(
    store: PostgresStore,
    version: str,
) -> RegisteredVersion:
    row = store.conn.execute(
        """
        SELECT model_version, status, model_family,
               NULLIF(config->>'lead_days', '')::int,
               artifact_path, artifact_sha256
        FROM model_versions
        WHERE model_version = %s
        """,
        (version,),
    ).fetchone()
    if not row:
        raise PromotionError(f"unregistered model version: {version}")
    model_version, status, family, lead_days, artifact_path, artifact_sha256 = row
    if lead_days is None:
        raise PromotionError(f"{model_version} has no config lead_days")
    path = resolve_artifact_path(artifact_path)
    if not path.is_file():
        raise PromotionError(f"artifact is missing for {model_version}: {path}")
    actual = _artifact_sha256(path)
    if actual != str(artifact_sha256):
        raise PromotionError(
            f"artifact sha256 mismatch for {model_version}: {actual} != {artifact_sha256}",
        )
    return RegisteredVersion(
        model_version=str(model_version),
        status=str(status),
        family=str(family),
        lead_days=int(lead_days),
        path=path,
        sha256=actual,
    )


def _current_champions(
    store: PostgresStore,
    *,
    family: str,
    lead_days: int,
) -> list[str]:
    rows = store.conn.execute(
        """
        SELECT model_version
        FROM model_versions
        WHERE status = 'champion'
          AND model_family = %s
          AND NULLIF(config->>'lead_days', '')::int = %s
        ORDER BY model_version
        """,
        (family, lead_days),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _champion_scopes(store: PostgresStore) -> list[tuple[str, str, int]]:
    rows = store.conn.execute(
        """
        SELECT model_version, model_family,
               NULLIF(config->>'lead_days', '')::int
        FROM model_versions
        WHERE status = 'champion'
        ORDER BY model_family, 3, model_version
        """
    ).fetchall()
    scopes: list[tuple[str, str, int]] = []
    for row in rows:
        if row[2] is None:
            raise PromotionError(
                f"champion {row[0]} has no config lead_days; refusing ambiguous scope",
            )
        scopes.append((str(row[0]), str(row[1]), int(row[2])))
    return scopes


def _challenger_report(
    *,
    dsn: str,
    start: date | None,
    end: date | None,
    min_ladders: int,
    min_improvement: float,
    min_settled: int,
    min_net_pnl: float,
    family: str,
    lead_days: int,
) -> dict[str, Any]:
    command = [
        sys.executable,
        str(ROOT / "scripts" / "challenger_report.py"),
        "--dsn",
        dsn,
        "--json",
        "--min-ladders",
        str(min_ladders),
        "--min-improvement",
        str(min_improvement),
        "--min-settled",
        str(min_settled),
        "--min-net-pnl",
        str(min_net_pnl),
        "--family",
        family,
        "--lead",
        str(lead_days),
    ]
    if start is not None:
        command.extend(["--start", start.isoformat()])
    if end is not None:
        command.extend(["--end", end.isoformat()])
    result = subprocess.run(
        command,
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        raise PromotionError(
            f"challenger report failed ({result.returncode}): {result.stderr.strip()}",
        )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise PromotionError("challenger report did not return valid JSON") from exc
    if not isinstance(report, dict):
        raise PromotionError("challenger report returned a non-object")
    return report


def plan_promotion(
    *,
    target: str,
    target_status: str,
    current_champions: list[str],
    report: dict[str, Any],
    min_settled: int = 30,
    min_net_pnl: float = 0.0,
) -> PromotionPlan:
    """Validate promotion gates and return the exact status transition.

    The probabilistic challenger gate is necessary but not sufficient: the
    target must also have settled counterfactual trades and positive net paper
    P&L after fees. This prevents promoting a Brier improvement that does not
    survive execution costs.
    """
    if target_status == "champion":
        raise PromotionError(f"{target} is already champion")
    if len(current_champions) > 1:
        raise PromotionError(
            f"multiple champions in registry: {', '.join(current_champions)}",
        )
    recommendation = report.get("recommendation")
    if not isinstance(recommendation, dict):
        raise PromotionError("challenger report has no recommendation")
    if recommendation.get("promote") is not True:
        raise PromotionError(
            f"challenger does not recommend promotion: {recommendation.get('reason')}",
        )
    if recommendation.get("best_version") != target:
        raise PromotionError(
            f"challenger recommends {recommendation.get('best_version')!r}, not {target!r}",
        )
    scores = {
        str(score.get("model_version")): score
        for score in report.get("scores", [])
        if isinstance(score, dict) and score.get("model_version")
    }
    if target not in scores:
        raise PromotionError(f"{target} has no settled challenger score")
    if current_champions and current_champions[0] not in scores:
        raise PromotionError(
            f"current champion {current_champions[0]} has no settled challenger score",
        )
    target_score = scores[target]
    try:
        n_settled = int(target_score.get("n_settled", 0) or 0)
        net_pnl = float(target_score.get("net_pnl", 0.0) or 0.0)
    except (TypeError, ValueError) as exc:
        raise PromotionError(f"{target} has invalid economic metrics") from exc
    if n_settled < min_settled:
        raise PromotionError(
            f"{target} has insufficient economic evidence: "
            f"settled={n_settled} < min_settled={min_settled}",
        )
    if net_pnl <= min_net_pnl:
        raise PromotionError(
            f"{target} has non-positive counterfactual P&L: net_pnl={net_pnl:.4f} "
            f"<= min_net_pnl={min_net_pnl:.4f}",
        )
    previous = current_champions[0] if current_champions else None
    return PromotionPlan(
        action="promote",
        target=target,
        previous=previous,
        demote=(previous,) if previous else (),
        reason=str(recommendation.get("reason") or ""),
        scores=scores[target],
    )


def plan_rollback(
    *,
    target: str,
    current_champions: list[str],
    previous_from_audit: str | None,
) -> PromotionPlan:
    """Validate rollback to the version replaced by the latest transition."""
    if len(current_champions) != 1:
        raise PromotionError(
            f"rollback requires exactly one current champion, found {len(current_champions)}",
        )
    current = current_champions[0]
    if previous_from_audit != target:
        raise PromotionError(
            f"{target} is not the version replaced by {current}",
        )
    if target == current:
        raise PromotionError("rollback target is already champion")
    return PromotionPlan(
        action="rollback",
        target=target,
        previous=current,
        demote=(current,),
        reason="rollback",
        scores={},
    )


def _previous_champion(store: PostgresStore, current: str) -> str | None:
    row = store.conn.execute(
        """
        SELECT previous_version
        FROM model_promotions
        WHERE model_version = %s
        ORDER BY promotion_id DESC
        LIMIT 1
        """,
        (current,),
    ).fetchone()
    return None if not row else (None if row[0] is None else str(row[0]))


def _apply(store: PostgresStore, plan: PromotionPlan, *, reason: str) -> None:
    """Execute the transition; the caller owns the transaction and commit."""
    if plan.demote:
        store.conn.execute(
            """
            UPDATE model_versions
            SET status = 'retired'
            WHERE model_version = ANY(%s) AND status = 'champion'
            """,
            (list(plan.demote),),
        )
    store.conn.execute(
        "UPDATE model_versions SET status = 'champion' WHERE model_version = %s",
        (plan.target,),
    )
    store.conn.execute(
        """
        INSERT INTO model_promotions (
            action, model_version, previous_version, reason, scores
        ) VALUES (%s, %s, %s, %s, %s)
        """,
        (
            plan.action,
            plan.target,
            plan.previous,
            reason,
            Jsonb(plan.scores),
        ),
    )


def _print_plan(plan: PromotionPlan, *, applied: bool, as_json: bool) -> None:
    payload = {
        **asdict(plan),
        "applied": applied,
        "demote": list(plan.demote),
    }
    if as_json:
        print(json.dumps(payload, indent=2))
        return
    print(f"action={plan.action} target={plan.target} previous={plan.previous}")
    if plan.demote:
        print(f"demote={','.join(plan.demote)}")
    print(f"reason={plan.reason} applied={applied}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=DEFAULT_DSN)
    parser.add_argument("--version", default=None, help="version to promote/rollback")
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument(
        "--family",
        default=None,
        help="champion scope for rollback; must match the target version",
    )
    parser.add_argument(
        "--lead",
        type=int,
        default=None,
        help="champion scope lead_days for rollback; must match the target version",
    )
    parser.add_argument("--reason", default="")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--confirm-version",
        default=None,
        help="required with --apply; must equal the target version",
    )
    parser.add_argument("--start", type=date.fromisoformat, default=None)
    parser.add_argument("--end", type=date.fromisoformat, default=None)
    parser.add_argument("--min-ladders", type=int, default=30)
    parser.add_argument("--min-improvement", type=float, default=0.005)
    parser.add_argument(
        "--min-settled",
        type=int,
        default=30,
        help="minimum settled counterfactual trades required for promotion",
    )
    parser.add_argument(
        "--min-net-pnl",
        type=float,
        default=0.0,
        help="target counterfactual net P&L must strictly exceed this value",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if args.apply and not args.reason.strip():
        parser.error("--reason is required with --apply")
    if args.min_ladders < 1:
        parser.error("--min-ladders must be positive")
    if args.min_improvement < 0:
        parser.error("--min-improvement must be non-negative")
    if args.min_settled < 1:
        parser.error("--min-settled must be positive")
    if args.lead is not None and not 1 <= args.lead <= 7:
        parser.error("--lead must be in 1..7")
    if (args.family is None) != (args.lead is None):
        parser.error("--family and --lead must be supplied together")

    try:
        with PostgresStore(args.dsn) as store:
            if args.rollback:
                if args.family is not None and args.lead is not None:
                    champions = _current_champions(
                        store,
                        family=args.family,
                        lead_days=args.lead,
                    )
                    scope = (args.family, args.lead)
                else:
                    scopes = _champion_scopes(store)
                    if not scopes:
                        raise PromotionError("no champion to roll back")
                    if len(scopes) > 1:
                        raise PromotionError(
                            "multiple champion scopes; pass --family and --lead",
                        )
                    current_version, family, lead_days = scopes[0]
                    scope = (family, lead_days)
                    champions = [current_version]
                if not champions:
                    raise PromotionError(
                        f"no champion for family={scope[0]} lead={scope[1]}",
                    )
                current = champions[0]
                previous = _previous_champion(store, current)
                target = args.version or previous
                if not target:
                    raise PromotionError(f"{current} has no recorded previous champion")
                target_reg = _registered_version(store, target)
                if (target_reg.family, target_reg.lead_days) != scope:
                    raise PromotionError(
                        f"target {target} is {target_reg.family}/lead{target_reg.lead_days}, "
                        f"not family={scope[0]} lead={scope[1]}",
                    )
                plan = plan_rollback(
                    target=target,
                    current_champions=champions,
                    previous_from_audit=previous,
                )
            else:
                if not args.version:
                    parser.error("--version is required unless --rollback is set")
                target = args.version
                target_reg = _registered_version(store, target)
                if args.family is not None and target_reg.family != args.family:
                    raise PromotionError(
                        f"target family={target_reg.family} does not match --family={args.family}",
                    )
                if args.lead is not None and target_reg.lead_days != args.lead:
                    raise PromotionError(
                        f"target lead={target_reg.lead_days} does not match --lead={args.lead}",
                    )
                champions = _current_champions(
                    store,
                    family=target_reg.family,
                    lead_days=target_reg.lead_days,
                )
                report = _challenger_report(
                    dsn=args.dsn,
                    start=args.start,
                    end=args.end,
                    min_ladders=args.min_ladders,
                    min_improvement=args.min_improvement,
                    min_settled=args.min_settled,
                    min_net_pnl=args.min_net_pnl,
                    family=target_reg.family,
                    lead_days=target_reg.lead_days,
                )
                plan = plan_promotion(
                    target=target,
                    target_status=target_reg.status,
                    current_champions=champions,
                    report=report,
                    min_settled=args.min_settled,
                    min_net_pnl=args.min_net_pnl,
                )
            if args.apply:
                if args.confirm_version != plan.target:
                    raise PromotionError(
                        "--apply requires --confirm-version matching the target",
                    )
                _apply(store, plan, reason=args.reason)
                store.commit()
                applied = True
            else:
                applied = False
            _print_plan(plan, applied=applied, as_json=args.json)
            return 0
    except PromotionError as exc:
        print(f"promotion error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
