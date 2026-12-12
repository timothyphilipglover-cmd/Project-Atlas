from pathlib import Path

import pytest

from market_intelligence.config import Config
from market_intelligence.errors import ConfigError

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.toml"


def write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text)
    return p


def test_defaults_are_research_only_with_cap_50():
    cfg = Config.defaults()
    assert cfg.app.research_only is True
    assert cfg.app.environment == "research"
    assert cfg.watchlist.max_assets == 50
    assert cfg.alerts.enabled is False
    # Real read-only providers first; the synthetic fixture serves demo assets only.
    assert cfg.providers.enabled == ("hyperliquid", "fixture")
    assert cfg.providers.tiingo_plan == "none"


def test_example_config_is_valid():
    cfg = Config.load(EXAMPLE)
    assert cfg.watchlist.max_assets == 50


def test_valid_file_round_trips_values(tmp_path):
    p = write(tmp_path, '[watchlist]\nmax_assets = 20\n[logging]\nlevel = "DEBUG"\njson = true\n')
    cfg = Config.load(p)
    assert cfg.watchlist.max_assets == 20
    assert cfg.logging.level == "DEBUG"
    assert cfg.logging.json is True
    assert cfg.source == p


@pytest.mark.parametrize(
    "text, field",
    [
        ("[watchlist]\nmax_assets = 51\n", "watchlist.max_assets"),
        ("[watchlist]\nmax_assets = 0\n", "watchlist.max_assets"),
        ('[watchlist]\nmax_assets = "50"\n', "watchlist.max_assets"),
        ("[watchlist]\nmax_assets = true\n", "watchlist.max_assets"),
        ("[app]\nresearch_only = false\n", "app.research_only"),
        ('[app]\nenvironment = "live"\n', "app.environment"),
        ("[analysis]\nhorizon_max_days = 0\n", "analysis.horizon_max_days"),
        ("[analysis]\nhorizon_min_days = 4\nhorizon_max_days = 2\n", "analysis.horizon_min_days"),
        ("[analysis]\nneutral_return_band = -0.1\n", "analysis.neutral_return_band"),
        ('[logging]\nlevel = "LOUD"\n', "logging.level"),
        ('[providers]\nenabled = ["bogus"]\n', "providers.enabled"),
        ('[data]\nfetch_attempts = 50\n', "data.fetch_attempts"),
        ('[data]\nhistory_start = "yesterday"\n', "data.history_start"),
        ('[providers]\nenabled = ["tiingo"]\n', "providers.tiingo_plan"),
        ('[providers]\ntiingo_plan = "starter"\n', "providers.tiingo_plan"),
        ("[watchlist]\nmax_asets = 10\n", "watchlist.max_asets"),
        ("[execution]\nbroker = 1\n", "execution"),
    ],
)
def test_invalid_values_rejected_with_field_name(tmp_path, text, field):
    with pytest.raises(ConfigError) as exc:
        Config.load(write(tmp_path, text))
    assert exc.value.field == field
    assert field in str(exc.value)


@pytest.mark.parametrize("key", ["api_key", "secret", "auth_token", "password", "private_key",
                                 "client_secret", "apikey", "credentials"])
def test_config_rejects_secret_keys(tmp_path, key):
    with pytest.raises(ConfigError) as exc:
        Config.load(write(tmp_path, f'[providers]\n{key} = "abc"\n'))
    assert "Keychain" in str(exc.value)


def test_malformed_toml_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        Config.load(write(tmp_path, "[watchlist\nmax_assets = 5"))


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        Config.load(tmp_path / "nope.toml")


def test_secret_filter_allows_budget_style_keys():
    from market_intelligence.config import SECRET_KEY

    for ok in ("max_tokens", "token_budget", "secretariat_name"):
        assert not SECRET_KEY.search(ok), ok


def test_candidate_history_capacity_is_configurable_and_validated(tmp_path):
    assert Config.defaults().analysis.candidate_history_max == 500
    assert Config.load(EXAMPLE).analysis.candidate_history_max == 500
    ok = Config.load(write(tmp_path, "[analysis]\ncandidate_history_max = 200\n"))
    assert ok.analysis.candidate_history_max == 200
    for bad in ("candidate_history_max = 5", "candidate_history_max = 200000",
                "candidate_queue_max = 50\ncandidate_history_max = 49"):
        with pytest.raises(ConfigError, match="candidate_history_max"):
            Config.load(write(tmp_path, f"[analysis]\n{bad}\n"))


def test_alerts_can_be_enabled_and_tiingo_needs_power_plan(tmp_path):
    # Alerts are opt-in; the engine still only notifies for validated BUY/SELL states.
    assert Config.load(write(tmp_path, "[alerts]\nenabled = true\n")).alerts.enabled is True
    cfg = Config.load(write(tmp_path, '[providers]\nenabled = ["hyperliquid", "tiingo"]\ntiingo_plan = "power"\n'))
    assert cfg.providers.enabled == ("hyperliquid", "tiingo")
