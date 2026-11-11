"""Pure champion/challenger ranking for settled forward evaluations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from math import isfinite


@dataclass(frozen=True, slots=True)
class VersionScore:
    """Forward metrics for one registered model version."""

    model_version: str
    model_family: str
    n_ladders: int
    n_brackets: int
    brier: float
    logloss: float
    top1: float
    # Counterfactual economics from settled brackets under a common policy.
    # It deliberately does not participate in ``_ordering``; promotion applies
    # a separate minimum-evidence gate.
    n_decisions: int = 0
    n_orders: int = 0
    n_filled: int = 0
    n_settled: int = 0
    notional: float = 0.0
    fees: float = 0.0
    net_pnl: float = 0.0
    wins: int = 0
    roi: float = 0.0
    fill_rate: float = 0.0
    avg_slippage: float = 0.0


@dataclass(frozen=True, slots=True)
class ChampionRecommendation:
    current_champion: str | None
    best_version: str | None
    promote: bool
    reason: str


def _ordering(score: VersionScore) -> tuple[float, float, str]:
    return (score.brier, score.logloss, score.model_version)


def recommend_champion(
    scores: Iterable[VersionScore],
    *,
    current_champion: str | None = None,
    min_ladders: int = 30,
    min_improvement: float = 0.005,
) -> ChampionRecommendation:
    """Recommend a champion without mutating the registry.

    A challenger must have at least ``min_ladders`` complete settled ladders
    and beat the current champion's Brier score by ``min_improvement``. If the
    current champion is missing or underpowered, the best eligible version is
    recommended; a human still has to apply the promotion.
    """
    if min_ladders < 1:
        raise ValueError("min_ladders must be positive")
    if min_improvement < 0:
        raise ValueError("min_improvement must be non-negative")

    by_version: dict[str, VersionScore] = {}
    for score in scores:
        if score.model_version in by_version:
            raise ValueError(f"duplicate model version: {score.model_version}")
        if score.n_ladders < 0 or score.n_brackets < 0:
            raise ValueError("sample counts must be non-negative")
        if not all(isfinite(value) for value in (score.brier, score.logloss, score.top1)):
            continue
        by_version[score.model_version] = score

    eligible = sorted(
        (score for score in by_version.values() if score.n_ladders >= min_ladders),
        key=_ordering,
    )
    if not eligible:
        return ChampionRecommendation(
            current_champion=current_champion,
            best_version=None,
            promote=False,
            reason="no_eligible_version",
        )

    best = eligible[0]
    current = by_version.get(current_champion) if current_champion else None
    if current is None:
        return ChampionRecommendation(
            current_champion=current_champion,
            best_version=best.model_version,
            promote=True,
            reason="no_champion",
        )
    if current.n_ladders < min_ladders:
        return ChampionRecommendation(
            current_champion=current_champion,
            best_version=best.model_version,
            promote=best.model_version != current_champion,
            reason="champion_underpowered",
        )
    if best.model_version == current.model_version:
        return ChampionRecommendation(
            current_champion=current_champion,
            best_version=current_champion,
            promote=False,
            reason="champion_is_best",
        )
    if current.brier - best.brier >= min_improvement:
        return ChampionRecommendation(
            current_champion=current_champion,
            best_version=best.model_version,
            promote=True,
            reason="challenger_brier_gain",
        )
    return ChampionRecommendation(
        current_champion=current_champion,
        best_version=best.model_version,
        promote=False,
        reason="insufficient_improvement",
    )


def gate_recommendation(
    recommendation: ChampionRecommendation,
    scores: Iterable[VersionScore],
    *,
    min_settled: int,
    min_net_pnl: float,
) -> ChampionRecommendation:
    """Turn a probabilistic recommendation into an economically gated one.

    ``recommend_champion`` answers "which model forecasts best"; this gate
    answers "does the best model also survive execution costs with enough
    settled trades". Both the report and ``promote_model`` use it so a weekly
    snapshot can never record ``promote=true`` for a strategy that the promoter
    would reject.
    """
    if min_settled < 0:
        raise ValueError("min_settled must be non-negative")
    if recommendation.best_version is None or not recommendation.promote:
        return recommendation
    by_version = {score.model_version: score for score in scores}
    best = by_version.get(recommendation.best_version)
    if best is None:
        return replace(
            recommendation,
            promote=False,
            reason="missing_economic_score",
        )
    if best.n_settled < min_settled:
        return replace(
            recommendation,
            promote=False,
            reason="insufficient_settled_economics",
        )
    if best.net_pnl <= min_net_pnl:
        return replace(
            recommendation,
            promote=False,
            reason="non_positive_net_pnl",
        )
    return recommendation
