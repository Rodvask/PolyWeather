from __future__ import annotations

import pytest

from polyweather.engine.config import LIVE_CONFIRMATION, ConfigError, load_config


def test_defaults_are_paper_with_user_parameters() -> None:
    config = load_config({})
    assert config.mode == "paper"
    assert config.bankroll == 100.0
    assert config.policy.min_prob == 0.80
    assert config.policy.min_edge == 0.05
    assert config.min_drop == 1
    assert "private_key" not in config.public()


@pytest.mark.parametrize(
    "env",
    [
        {"ENGINE_MODE": "live", "POLYMARKET_PRIVATE_KEY": "0xabc"},
        {"ENGINE_MODE": "live", "ENGINE_LIVE_CONFIRM": "yes", "POLYMARKET_PRIVATE_KEY": "0xabc"},
        {
            "ENGINE_MODE": "live",
            "ENGINE_LIVE_CONFIRM": LIVE_CONFIRMATION,
            "POLYMARKET_PRIVATE_KEY": "0xabc",
        },
        {"ENGINE_MODE": "live", "ENGINE_LIVE_CONFIRM": LIVE_CONFIRMATION},
        {"ENGINE_MODE": "real"},
        {"ENGINE_MIN_DROP": "-1"},
    ],
)
def test_live_requires_explicit_confirmation_key_and_wallet(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        load_config(env)


@pytest.mark.parametrize(
    "env",
    [
        {"ENGINE_MIN_EDGE": "nan"},
        {"ENGINE_PAPER_BANKROLL": "inf"},
        {"ENGINE_MAX_OPEN_TAIL": "-inf"},
        {"ENGINE_CONSENSUS_BRAKE_DRAWDOWN": "NaN"},
    ],
)
def test_float_settings_must_be_finite(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError, match="finite"):
        load_config(env)


@pytest.mark.parametrize(
    "key",
    [
        "ENGINE_WINDOW_DAYS",
        "ENGINE_MIN_ANALOGS",
        "ENGINE_MIN_DROP",
        "ENGINE_SKILL_MIN_N",
        "ENGINE_SKILL_DAYS",
        "ENGINE_CONSENSUS_BRAKE_LOSSES",
        "ENGINE_CONSENSUS_BRAKE_RECENT",
    ],
)
@pytest.mark.parametrize("value", ["1.5", "nan", "inf"])
def test_integer_settings_reject_fractions_and_non_finite(key: str, value: str) -> None:
    with pytest.raises(ConfigError):
        load_config({key: value})


def test_live_uses_its_own_small_bankroll() -> None:
    config = load_config(
        {
            "ENGINE_MODE": "live",
            "ENGINE_LIVE_CONFIRM": LIVE_CONFIRMATION,
            "POLYMARKET_PRIVATE_KEY": "0xabc",
            "POLYMARKET_WALLET_ADDRESS": "0xwallet",
            "ENGINE_PAPER_BANKROLL": "500",
        }
    )
    assert config.mode == "live"
    assert config.bankroll == 20.0
    assert config.wallet == "0xwallet"
    assert "0xabc" not in repr(config) and "0xabc" not in str(config.public())


def test_forecast_settings_default_and_parse() -> None:
    config = load_config({})
    assert config.forecast_weight == 0.35
    assert config.forecast_refresh_min == 60.0
    assert config.forecast_max_age_min == 180.0
    assert config.forecast_model == "ecmwf_ifs025"
    configured = load_config(
        {
            "ENGINE_FORECAST_WEIGHT": "0.5",
            "ENGINE_FORECAST_REFRESH_MIN": "30",
            "ENGINE_FORECAST_MAX_AGE_MIN": "240",
            "ENGINE_FORECAST_MODEL": "gfs025",
        }
    )
    assert configured.forecast_weight == 0.5
    assert configured.forecast_refresh_min == 30.0
    assert configured.forecast_max_age_min == 240.0
    assert configured.forecast_model == "gfs025"


@pytest.mark.parametrize(
    "env",
    [
        {"ENGINE_FORECAST_WEIGHT": "-0.1"},
        {"ENGINE_FORECAST_WEIGHT": "1.1"},
        {"ENGINE_FORECAST_REFRESH_MIN": "0"},
        {"ENGINE_FORECAST_REFRESH_MIN": "300"},
        {"ENGINE_FORECAST_MAX_AGE_MIN": "-1"},
        {"ENGINE_FORECAST_MODEL": "   "},
    ],
)
def test_forecast_settings_are_validated(env: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        load_config(env)
