"""Engine configuration from the environment.

Every value has a paper-safe default. Live trading needs ``ENGINE_MODE=live``
plus ``ENGINE_LIVE_CONFIRM=I-UNDERSTAND-REAL-MONEY`` and wallet credentials;
anything less refuses to start.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from polyweather.engine.consensus import ConsensusBrake, ConsensusRule
from polyweather.engine.decide import Policy

LIVE_CONFIRMATION = "I-UNDERSTAND-REAL-MONEY"
# ``edge`` bets the model against the market price; ``consensus`` backs the
# market's favourite only when the model agrees (polyweather.engine.consensus).
STRATEGIES = frozenset({"edge", "consensus"})
DEFAULT_HALT_FILE = ".runtime/HALT"


class ConfigError(ValueError):
    """Raised when the environment does not describe a safe configuration."""


@dataclass(frozen=True, slots=True)
class EngineConfig:
    mode: str = "paper"
    bankroll: float = 100.0
    policy: Policy = field(default_factory=Policy)
    strategy: str = "edge"
    consensus: ConsensusRule = field(default_factory=ConsensusRule)
    consensus_brake: ConsensusBrake = field(default_factory=ConsensusBrake)
    # Consensus positions closed before this do not count for the brake.
    consensus_reset_at: datetime | None = None
    interval_s: float = 60.0
    stations: frozenset[str] | None = None
    window_days: int = 30
    min_analogs: int = 60
    max_open_tail: float = 0.10
    max_obs_age_min: float = 90.0
    report_guard_min: float = 5.0
    min_drop: int = 1
    # Ensemble forecast blending for the current local day: weight of the
    # anchored ensemble rise distribution against historical analog days, how
    # often to fetch a fresh snapshot, how long one remains usable, and model.
    forecast_weight: float = 0.35
    forecast_refresh_min: float = 60.0
    forecast_max_age_min: float = 180.0
    forecast_model: str = "ecmwf_ifs025"
    # Entries need the model to beat the market's log loss over at least this
    # many resolved tradable predictions of the last ``skill_days``; 0 disables.
    skill_min_n: int = 200
    skill_days: int = 14
    daily_loss_limit: float = 0.15
    rebuy_cooldown_min: float = 30.0
    halt_file: Path = Path(DEFAULT_HALT_FILE)
    private_key: str | None = field(default=None, repr=False)
    wallet: str | None = None
    notify_webhook_url: str | None = field(default=None, repr=False)
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = None

    def __post_init__(self) -> None:
        if self.mode not in {"paper", "live"}:
            raise ConfigError("ENGINE_MODE must be 'paper' or 'live'")
        if self.strategy not in STRATEGIES:
            raise ConfigError("ENGINE_STRATEGY must be 'edge' or 'consensus'")
        if self.bankroll <= 0.0:
            raise ConfigError("ENGINE_BANKROLL must be positive")
        if self.interval_s < 10.0:
            raise ConfigError("ENGINE_INTERVAL_S must be at least 10")
        if not 0.0 < self.daily_loss_limit <= 1.0:
            raise ConfigError("ENGINE_DAILY_LOSS_LIMIT must be in (0, 1]")
        if self.min_drop < 0:
            raise ConfigError("ENGINE_MIN_DROP must be zero or positive")
        if not 0.0 <= self.forecast_weight <= 1.0:
            raise ConfigError("ENGINE_FORECAST_WEIGHT must be within [0, 1]")
        if self.forecast_refresh_min <= 0.0:
            raise ConfigError("ENGINE_FORECAST_REFRESH_MIN must be positive")
        if self.forecast_max_age_min <= 0.0:
            raise ConfigError("ENGINE_FORECAST_MAX_AGE_MIN must be positive")
        if self.forecast_refresh_min > self.forecast_max_age_min:
            raise ConfigError(
                "ENGINE_FORECAST_REFRESH_MIN must not exceed ENGINE_FORECAST_MAX_AGE_MIN"
            )
        if not self.forecast_model.strip():
            raise ConfigError("ENGINE_FORECAST_MODEL must not be empty")
        if self.skill_min_n < 0:
            raise ConfigError("ENGINE_SKILL_MIN_N must be zero or positive")
        if self.skill_days < 1:
            raise ConfigError("ENGINE_SKILL_DAYS must be at least 1")

    @property
    def halted(self) -> bool:
        return self.halt_file.exists()

    def public(self) -> dict[str, Any]:
        """Configuration safe to persist and display (no secrets)."""
        data = asdict(self)
        for secret in ("private_key", "notify_webhook_url", "telegram_bot_token"):
            data.pop(secret)
        data["notifications"] = bool(self.notify_webhook_url or self.telegram_bot_token)
        data["halt_file"] = str(self.halt_file)
        data["stations"] = sorted(self.stations) if self.stations else None
        reset = self.consensus_reset_at
        data["consensus_reset_at"] = reset.isoformat() if reset else None
        return data


def _float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from exc
    if not math.isfinite(value):
        raise ConfigError(f"{key} must be a finite number, got {raw!r}")
    return value


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from exc
    if not math.isfinite(value) or not value.is_integer():
        raise ConfigError(f"{key} must be an integer, got {raw!r}")
    return int(value)


def load_config(env: Mapping[str, str] | None = None) -> EngineConfig:
    env = os.environ if env is None else env
    mode = env.get("ENGINE_MODE", "paper").strip().lower()
    stations_raw = env.get("ENGINE_STATIONS", "").strip()
    stations = (
        frozenset(code.strip().upper() for code in stations_raw.split(",") if code.strip())
        if stations_raw
        else None
    )
    strategy = env.get("ENGINE_STRATEGY", "edge").strip().lower() or "edge"
    try:
        consensus = ConsensusRule(
            min_market=_float(env, "ENGINE_CONSENSUS_MIN_MARKET", 0.93),
            min_model=_float(env, "ENGINE_CONSENSUS_MIN_MODEL", 0.95),
            max_price=_float(env, "ENGINE_CONSENSUS_MAX_PRICE", 0.95),
            stake=_float(env, "ENGINE_CONSENSUS_STAKE", 0.03),
            max_exposure=_float(env, "ENGINE_CONSENSUS_MAX_EXPOSURE", 0.30),
        )
        brake = ConsensusBrake(
            max_losses=_int(env, "ENGINE_CONSENSUS_BRAKE_LOSSES", 3),
            recent=_int(env, "ENGINE_CONSENSUS_BRAKE_RECENT", 10),
            drawdown=_float(env, "ENGINE_CONSENSUS_BRAKE_DRAWDOWN", 0.15),
        )
    except ValueError as exc:
        raise ConfigError(f"ENGINE_CONSENSUS_*: {exc}") from exc
    reset_raw = env.get("ENGINE_CONSENSUS_RESET_AT", "").strip()
    try:
        reset_at = datetime.fromisoformat(reset_raw) if reset_raw else None
    except ValueError as exc:
        raise ConfigError(f"ENGINE_CONSENSUS_RESET_AT must be an ISO time: {exc}") from exc
    if reset_at is not None and reset_at.tzinfo is None:
        raise ConfigError("ENGINE_CONSENSUS_RESET_AT needs a UTC offset, e.g. ...Z or +00:00")
    policy = Policy(
        min_prob=_float(env, "ENGINE_MIN_PROB", 0.80),
        min_edge=_float(env, "ENGINE_MIN_EDGE", 0.05),
        fee_rate=_float(env, "ENGINE_FEE_RATE", 0.01),
        kelly_fraction=_float(env, "ENGINE_KELLY_FRACTION", 0.25),
        max_order_fraction=_float(env, "ENGINE_MAX_ORDER_FRACTION", 0.10),
        max_event_fraction=_float(env, "ENGINE_MAX_EVENT_FRACTION", 0.10),
        max_total_fraction=_float(env, "ENGINE_MAX_TOTAL_FRACTION", 0.90),
        take_profit=_float(env, "ENGINE_TAKE_PROFIT", 0.98),
        exit_margin=_float(env, "ENGINE_EXIT_MARGIN", 0.01),
        fair_value_exit=strategy != "consensus",
    )
    default_bankroll = 20.0 if mode == "live" else 100.0
    config = EngineConfig(
        mode=mode,
        bankroll=_float(env, f"ENGINE_{mode.upper()}_BANKROLL", default_bankroll),
        policy=policy,
        strategy=strategy,
        consensus=consensus,
        consensus_brake=brake,
        consensus_reset_at=reset_at,
        interval_s=_float(env, "ENGINE_INTERVAL_S", 60.0),
        stations=stations,
        window_days=_int(env, "ENGINE_WINDOW_DAYS", 30),
        min_analogs=_int(env, "ENGINE_MIN_ANALOGS", 60),
        max_open_tail=_float(env, "ENGINE_MAX_OPEN_TAIL", 0.10),
        max_obs_age_min=_float(env, "ENGINE_MAX_OBS_AGE_MIN", 90.0),
        report_guard_min=_float(env, "ENGINE_REPORT_GUARD_MIN", 5.0),
        min_drop=_int(env, "ENGINE_MIN_DROP", 1),
        forecast_weight=_float(env, "ENGINE_FORECAST_WEIGHT", 0.35),
        forecast_refresh_min=_float(env, "ENGINE_FORECAST_REFRESH_MIN", 60.0),
        forecast_max_age_min=_float(env, "ENGINE_FORECAST_MAX_AGE_MIN", 180.0),
        forecast_model=env.get("ENGINE_FORECAST_MODEL", "ecmwf_ifs025").strip(),
        skill_min_n=_int(env, "ENGINE_SKILL_MIN_N", 200),
        skill_days=_int(env, "ENGINE_SKILL_DAYS", 14),
        daily_loss_limit=_float(env, "ENGINE_DAILY_LOSS_LIMIT", 0.15),
        rebuy_cooldown_min=_float(env, "ENGINE_REBUY_COOLDOWN_MIN", 30.0),
        halt_file=Path(env.get("ENGINE_HALT_FILE", DEFAULT_HALT_FILE)),
        private_key=env.get("POLYMARKET_PRIVATE_KEY") or None,
        wallet=env.get("POLYMARKET_WALLET_ADDRESS") or None,
        notify_webhook_url=env.get("TRADE_WEBHOOK_URL") or None,
        telegram_bot_token=env.get("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=env.get("TELEGRAM_CHAT_ID") or None,
    )
    if config.mode == "live":
        if env.get("ENGINE_LIVE_CONFIRM") != LIVE_CONFIRMATION:
            raise ConfigError(
                f"live mode requires ENGINE_LIVE_CONFIRM={LIVE_CONFIRMATION}",
            )
        if not config.private_key:
            raise ConfigError("live mode requires POLYMARKET_PRIVATE_KEY")
        if not config.wallet:
            raise ConfigError("live mode requires POLYMARKET_WALLET_ADDRESS")
    return config
