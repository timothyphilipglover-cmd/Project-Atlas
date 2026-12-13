import json

import pytest

from market_intelligence.cli import EXIT, main
from market_intelligence.cli_forecast import _fmt


def test_legacy_forecast_cli_format_is_not_actionable():
    forecast = {
        "asset_id": "stock:XNAS:AAPL:USD", "horizon": 1, "horizon_unit": "session",
        "predicted_direction": "up", "probability_up": 0.9, "probability_status": "calibrated",
        "decision_state": "LEGACY", "research_state": "STRONG_BUY",
        "range_low": None, "range_high": None, "is_synthetic": 0,
    }
    output = _fmt(forecast)
    assert "LEGACY" in output
    assert "STRONG_BUY" not in output


@pytest.fixture
def run(capsys, tmp_path):
    data_dir = tmp_path / "cli-data"

    def _run(*args):
        code = main(["--data-dir", str(data_dir), *args])
        out = capsys.readouterr()
        return code, out.out, out.err

    return _run


def test_add_without_approve_exits_3_and_writes_nothing(run):
    code, out, err = run("asset", "add", "stock", "XNAS", "AAPL", "USD")
    assert code == EXIT["approval"] == 3
    assert "--approve" in err
    code, out, _ = run("--json", "asset", "list")
    assert json.loads(out) == []


def test_add_with_approve_then_list(run):
    code, out, _ = run("asset", "add", "stock", "XNAS", "aapl", "USD", "--name", "Apple", "--approve")
    assert code == 0
    assert "stock:XNAS:AAPL:USD" in out
    code, out, _ = run("--json", "asset", "list")
    rows = json.loads(out)
    assert [r["asset_id"] for r in rows] == ["stock:XNAS:AAPL:USD"]
    code, out, _ = run("asset", "show", "stock:XNAS:AAPL:USD")
    assert code == 0 and "Apple" in out


def test_duplicate_exits_6(run):
    run("asset", "add", "stock", "XNAS", "AAPL", "USD", "--approve")
    code, _, err = run("asset", "add", "stock", "XNAS", "AAPL", "USD", "--approve")
    assert code == EXIT["duplicate"] == 6


def test_invalid_symbol_exits_7(run):
    code, _, err = run("asset", "add", "stock", "XNAS", "AAPL;DROP", "USD", "--approve")
    assert code == EXIT["invalid"] == 7
    assert "symbol" in err


def test_remove_and_not_found(run):
    run("asset", "add", "crypto", "COINBASE", "BTC", "USD", "--approve")
    code, out, _ = run("asset", "remove", "crypto:COINBASE:BTC:USD")
    assert code == 0
    code, out, _ = run("--json", "asset", "list")
    assert json.loads(out) == []
    code, _, _ = run("asset", "remove", "crypto:COINBASE:BTC:USD")
    assert code == EXIT["not_found"]


def test_fixtures_load_requires_approve_and_is_idempotent(run):
    code, _, err = run("fixtures", "load")
    assert code == EXIT["approval"]
    code, out, _ = run("--json", "asset", "list")
    assert json.loads(out) == []

    code, out, _ = run("fixtures", "load", "--approve")
    assert code == 0
    code, out, _ = run("--json", "asset", "list")
    first = json.loads(out)
    assert 0 < len(first) <= 50
    assert {r["asset_class"] for r in first} == {"stock", "crypto"}
    assert all(r["source"] == "fixture" for r in first)

    code, _, _ = run("fixtures", "load", "--approve")
    assert code == 0
    code, out, _ = run("--json", "asset", "list")
    assert len(json.loads(out)) == len(first)


def test_limit_exits_5(run, tmp_path):
    cfg = tmp_path / "small.toml"
    cfg.write_text("[watchlist]\nmax_assets = 1\n")
    run("--config", str(cfg), "asset", "add", "crypto", "COINBASE", "BTC", "USD", "--approve")
    code, _, err = run("--config", str(cfg), "asset", "add", "crypto", "COINBASE", "ETH", "USD", "--approve")
    assert code == EXIT["limit"] == 5


def test_db_migrate_twice_is_safe(run):
    assert run("db", "migrate")[0] == 0
    code, out, _ = run("db", "migrate")
    assert code == 0 and "up to date" in out
    code, out, _ = run("--json", "db", "status")
    assert {s["state"] for s in json.loads(out)} == {"applied"}


def test_config_validate_fails_4_on_bad_file(run, tmp_path):
    bad = tmp_path / "bad.toml"
    bad.write_text("[app]\nresearch_only = false\n")
    code, _, err = run("--config", str(bad), "config", "validate")
    assert code == EXIT["config"] == 4
    assert "app.research_only" in err


def test_doctor_runs_offline(run):
    code, out, _ = run("doctor")
    assert code == 0
    assert "research" in out.lower()
    assert "active assets" in out.lower()


def test_unwritable_data_dir_is_clean_error(capsys, tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    locked.chmod(0o500)
    try:
        code = main(["--data-dir", str(locked / "sub"), "doctor"])
    finally:
        locked.chmod(0o700)
    assert code == EXIT["storage"] == 10
    assert "storage" in capsys.readouterr().err
