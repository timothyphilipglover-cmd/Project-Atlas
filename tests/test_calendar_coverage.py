"""Versioned exchange calendars (cal-2026.12.12): verified holidays, early closes, DST,
session boundaries, and abstention on dates no source confirms.

Sources and coverage are recorded in docs/calendars.md. Every date asserted below
comes from an official exchange publication cited there."""

from datetime import date, datetime, timedelta, timezone

import pytest

from market_intelligence import calendars
from market_intelligence.calendars import CalendarUnknown, calendar_for
from market_intelligence.clock import FixedClock
from market_intelligence.data.ingest import ingest
from market_intelligence.data.validation import validate_rows
from market_intelligence.evaluation.outcomes import resolve_due
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.forecasts.store import latest_forecasts
from market_intelligence.providers import FixtureProvider
from market_intelligence.providers.base import ProviderInfo
from market_intelligence.registry import AssetKey, AssetSpec

UTC = timezone.utc
XNYS = calendar_for("stock", "XNYS")
XNAS = calendar_for("stock", "XNAS")
XETR = calendar_for("stock", "XETR")
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
TOYOTA = AssetKey.parse("stock", "XTKS", "7203", "JPY")
INFO = ProviderInfo("test", "active", "historical", False, "test")


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def add(repo, *keys):
    for k in keys:
        repo.add(AssetSpec(k.asset_class, k.venue, k.symbol, k.quote_currency), approve=True)


# --- verified sessions -----------------------------------------------------------

@pytest.mark.parametrize("d, state", [
    (date(2025, 7, 5), "closed"),         # Saturday
    (date(2025, 1, 9), "closed"),         # National Day of Mourning (ICE release)
    (date(2027, 12, 24), "closed"),       # Christmas observed
    (date(2027, 12, 31), "open"),         # no New Year's observance for Sat 2028-01-01
    (date(2028, 1, 17), "closed"),        # MLK 2028 (nyse.com)
    (date(2025, 7, 3), "early_close"),
    (date(2025, 11, 28), "early_close"),
    (date(2026, 12, 24), "early_close"),
    (date(2026, 7, 2), "open"),           # July 3 2026 is the holiday; no early close listed
    (date(2028, 7, 3), "early_close"),
    (date(2023, 12, 29), "unknown"),      # before the verified range
    (date(2029, 1, 2), "unknown"),        # after it
])
def test_us_session_states_follow_the_published_schedule(d, state):
    assert XNYS.state(d) == state and XNAS.state(d) == state


def test_early_close_moves_the_close_to_1pm_eastern():
    assert XNYS.session_close_utc(date(2025, 7, 3)) == utc(2025, 7, 3, 17, 0)      # EDT
    assert XNYS.session_close_utc(date(2025, 11, 28)) == utc(2025, 11, 28, 18, 0)  # EST
    assert XNYS.session_close_utc(date(2025, 11, 26)) == utc(2025, 11, 26, 21, 0)
    assert XNYS.session_open_utc(date(2025, 11, 26)) == utc(2025, 11, 26, 14, 30)  # 09:30 EST


def test_dst_transitions_us_and_europe_differ():
    assert XNYS.session_close_utc(date(2025, 3, 7)) == utc(2025, 3, 7, 21, 0)
    assert XNYS.session_close_utc(date(2025, 3, 10)) == utc(2025, 3, 10, 20, 0)
    # 2026: US switches on Mar 8, Europe on Mar 29 -> three mismatch weeks
    assert XNYS.session_close_utc(date(2026, 3, 9)) == utc(2026, 3, 9, 20, 0)
    assert XETR.session_close_utc(date(2026, 3, 9)) == utc(2026, 3, 9, 16, 30)
    assert XETR.session_close_utc(date(2026, 3, 27)) == utc(2026, 3, 27, 16, 30)
    assert XETR.session_close_utc(date(2026, 3, 30)) == utc(2026, 3, 30, 15, 30)


def test_xetra_verified_only_where_deutsche_boerse_publishes():
    assert XETR.state(date(2026, 4, 6)) == "closed"      # Easter Monday 2026 (2026 PDF)
    assert XETR.state(date(2026, 12, 31)) == "closed"
    assert XETR.state(date(2026, 12, 30)) == "special"   # "trading hours may differ"
    assert XETR.state(date(2028, 5, 1)) == "closed"
    assert XETR.state(date(2025, 6, 2)) == "unknown"     # no 2025 calendar retrieved
    # special days keep the normal close: later than any early close, so no look-ahead
    assert XETR.session_close_utc(date(2026, 12, 30)) == utc(2026, 12, 30, 16, 30)


def test_unverified_exchanges_never_confirm_weekdays():
    tokyo, unknown = calendar_for("stock", "XTKS"), calendar_for("stock", "ZZZZ")
    monday = date(2026, 6, 1)
    assert tokyo.state(monday) == "unknown" and unknown.state(monday) == "unknown"
    assert not tokyo.is_session(monday)
    assert tokyo.sessions(monday, monday + timedelta(days=6)) == []
    with pytest.raises(CalendarUnknown):
        tokyo.add_sessions(monday, 1)
    with pytest.raises(CalendarUnknown):
        XNYS.add_sessions(date(2028, 12, 28), 3)   # walks into 2029
    assert XNYS.add_sessions(date(2025, 7, 3), 1) == date(2025, 7, 7)


def test_crypto_keeps_utc_day_semantics():
    c = calendar_for("crypto", "COINBASE")
    assert c.state(date(2031, 1, 4)) == "open"
    assert c.add_sessions(date(2025, 7, 3), 5) == date(2025, 7, 8)
    assert c.session_close_utc(date(2025, 3, 1)) == utc(2025, 3, 2)


def test_calendar_version_names_the_tz_database():
    v = calendars.calendar_version()
    assert v.startswith(calendars.CALENDAR_SET_VERSION + "+tz")
    cov = {c["calendar"]: c for c in calendars.coverage()}
    assert cov["XNYS"]["verified_from"] == "2024-01-01" and cov["XNYS"]["verified_to"] == "2028-12-31"
    assert cov["XTKS"]["status"] == "unverified" and cov["XETR"]["verified_from"] == "2026-01-01"
    assert all(c["source"] for c in cov.values())


# --- data acceptance stays permissive but flagged ---------------------------------

def _row(d, c=100.0):
    return {"session_date": d, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 10}


def test_unconfirmed_weekday_bars_are_kept_but_flagged():
    r = validate_rows(TOYOTA, [_row("2026-06-01"), _row("2026-06-06")], INFO,
                      calendar_for("stock", "XTKS"), utc(2026, 7, 1), None)
    assert [b.session_date for b in r.bars] == [date(2026, 6, 1)]
    assert "calendar_unverified" in r.bars[0].quality_flags
    assert "not a XTKS trading session" in r.rejections[0][1]   # Saturday


def test_early_close_bar_is_complete_after_1pm_not_before():
    rows = [_row("2025-11-28")]
    early = validate_rows(AAPL, rows, INFO, XNAS, utc(2025, 11, 28, 17, 59), None)
    late = validate_rows(AAPL, rows, INFO, XNAS, utc(2025, 11, 28, 18, 30), None)
    assert not early.bars and "not complete" in early.rejections[0][1]
    assert late.bars[0].observed_at == utc(2025, 11, 28, 18, 0)


# --- forecasts follow the calendar ----------------------------------------------

def test_new_forecasts_record_convention_and_calendar_version(repo, conn):
    add(repo, AAPL)
    now = utc(2025, 6, 30, 23)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(now))
    analyze(conn, [AAPL], now, AnalysisSettings())
    rows = latest_forecasts(conn)
    assert {r["convention_version"] for r in rows} == {"conv-v2"}
    assert {r["calendar_version"] for r in rows} == {calendars.calendar_version()}


def test_endpoint_crosses_holiday_and_deadline_uses_early_close(repo, conn):
    add(repo, AAPL)
    now = utc(2025, 11, 25, 22)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(now))
    analyze(conn, [AAPL], now, AnalysisSettings())
    by_h = {r["horizon"]: r for r in latest_forecasts(conn)}
    assert by_h[1]["reference_session"] == "2025-11-25"
    assert by_h[2]["endpoint_session"] == "2025-11-28"               # skips Thanksgiving
    assert by_h[2]["evaluation_deadline"] == "2025-11-28T18:00:00+00:00"


def test_missing_latest_bar_abstains_instead_of_shortening_the_horizon(repo, conn, monkeypatch):
    from test_forecast_engine import _nonsynthetic_test_history

    _nonsynthetic_test_history(monkeypatch, "current")
    add(repo, AAPL)
    now = utc(2025, 6, 30, 23)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(now), end=date(2025, 6, 27))
    analyze(conn, [AAPL], now, AnalysisSettings())
    rows = latest_forecasts(conn)
    assert {r["predicted_direction"] for r in rows} == {"abstain"}
    h1 = next(r for r in rows if r["horizon"] == 1)
    assert h1["reference_session"] == "2025-06-27"
    assert h1["endpoint_session"] == "2025-07-01"   # anchored on 06-30, the calendar's session
    assert "latest completed session" in h1["state_reason"]


def test_unverified_exchange_forecasts_abstain_without_endpoint(repo, conn, monkeypatch):
    from test_forecast_engine import _nonsynthetic_test_history

    _nonsynthetic_test_history(monkeypatch, "current")
    add(repo, TOYOTA)
    now = utc(2025, 6, 30, 23)
    ingest(conn, FixtureProvider(), [TOYOTA], FixedClock(now))
    analyze(conn, [TOYOTA], now, AnalysisSettings())
    rows = latest_forecasts(conn)
    assert len(rows) == 5 and {r["predicted_direction"] for r in rows} == {"abstain"}
    assert {r["endpoint_session"] for r in rows} == {None}
    assert all(r["decision_state"] == "INSUFFICIENT_DATA" for r in rows)
    assert all("calendar" in r["state_reason"] for r in rows)


# --- historic records keep their semantics ----------------------------------------

def test_legacy_calendar_is_frozen_v1():
    old = calendar_for("stock", "XNAS", version=None)
    assert old.session_close_utc(date(2025, 11, 28)) == utc(2025, 11, 28, 21, 0)  # no early close
    assert calendar_for("stock", "XETR", version=None).is_session(date(2026, 12, 24))
    assert calendar_for("stock", "XETR", version=None).add_sessions(date(2026, 12, 23), 1) == date(2026, 12, 24)
    assert XETR.add_sessions(date(2026, 12, 23), 1) == date(2026, 12, 28)


def _legacy_forecast(conn, reference, endpoint, calendar_version):
    from market_intelligence.forecasts.store import insert_forecast

    ref = conn.execute("SELECT id, close FROM observations WHERE asset_id=? AND session_date=?",
                       (AAPL.asset_id, reference)).fetchone()
    rec = {
        "asset_id": AAPL.asset_id, "asset_class": "stock", "horizon": 1, "horizon_unit": "session",
        "created_at": "2025-11-21T22:00:00+00:00", "as_of": "2025-11-21T22:00:00+00:00",
        "reference_obs_id": ref[0], "reference_session": reference, "reference_price": ref[1],
        "reference_source": "fixture", "endpoint_session": endpoint,
        "evaluation_deadline": "2025-11-24T21:00:00+00:00", "convention_version": "conv-v1",
        "neutral_band": 0.0, "model_id": "t", "model_version": "1", "model_role": "active",
        "feature_version": "f", "predicted_direction": "up", "probability_status": "not_calibrated",
        "research_state": "NO_ACTION", "state_reason": "t", "features_json": {}, "evidence_json": [],
        "counter_evidence_json": [], "regime_json": {}, "data_quality_json": {}, "invalidation_json": [],
        "provenance_json": {}, "is_synthetic": 1,
    }
    if calendar_version:
        rec["calendar_version"] = calendar_version
    insert_forecast(conn, rec)


def test_pre_versioned_forecast_resolves_with_the_v1_grace_window(repo, conn):
    """Endpoint 2025-11-24 has no bar; grace ends at the 3rd session after it, 2025-11-28.
    v1 closed that day at 16:00 ET (21:00Z); the current calendar knows the 13:00 early
    close (18:00Z). At 19:00Z a legacy record must still be pending."""
    add(repo, AAPL)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(utc(2025, 11, 21, 22)))
    _legacy_forecast(conn, "2025-11-21", "2025-11-24", None)
    assert resolve_due(conn, utc(2025, 11, 28, 19)).resolved == 0
    assert conn.execute("SELECT count(*) FROM forecast_outcomes").fetchone()[0] == 0
    rep = resolve_due(conn, utc(2025, 11, 28, 21, 1))
    assert rep.expired == 1   # no later data from the source either: closed unscored


# --- coverage is visible in the CLI and dashboard ---------------------------------

def test_cli_lists_calendar_coverage_and_limitations(tmp_path, capsys):
    from market_intelligence.cli import main

    assert main(["--data-dir", str(tmp_path / "d"), "calendars"]) == 0
    out = capsys.readouterr().out
    assert "XNYS" in out and "2024-01-01" in out and "2028-12-31" in out
    assert "XTKS" in out and "unverified" in out
    assert calendars.calendar_version() in out
    assert main(["--data-dir", str(tmp_path / "d"), "--json", "calendars"]) == 0
    import json

    rows = json.loads(capsys.readouterr().out)
    assert {r["calendar"] for r in rows} >= {"XNYS", "XNAS", "XETR", "XTKS", "CRYPTO24x7"}


def test_dashboard_settings_show_calendar_coverage(tmp_path):
    import urllib.request

    from market_intelligence.config import Config
    from market_intelligence.ui.server import make_server

    (tmp_path / "d").mkdir()
    httpd, _ = make_server(tmp_path / "d", Config.defaults(), port=0, clock=FixedClock(utc(2025, 6, 30, 23)))
    import threading

    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        host, port = httpd.server_address[:2]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/settings", timeout=10) as r:
            html = r.read().decode()
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert "Trading calendars" in html and "XTKS" in html and "unverified" in html
    assert calendars.CALENDAR_SET_VERSION in html
