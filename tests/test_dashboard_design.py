"""Dashboard readability: every state is explained, nothing raw leaks into the page."""

from datetime import datetime, timezone

import pytest

from market_intelligence.clock import FixedClock
from market_intelligence.config import Config
from market_intelligence.data.ingest import ingest
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetRepository, AssetSpec
from market_intelligence.ui import render as R
from market_intelligence.ui.server import Dashboard

NOW = datetime(2025, 6, 30, 23, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
TOYOTA = AssetKey.parse("stock", "XTKS", "7203", "JPY")


@pytest.fixture
def dash(tmp_path):
    data = tmp_path / "ui"
    data.mkdir()
    d = Dashboard(data, Config.defaults(), FixedClock(NOW))
    conn = d.conn()
    repo = AssetRepository(conn, max_assets=50)
    for k in (AAPL, TOYOTA):
        repo.add(AssetSpec(k.asset_class, k.venue, k.symbol, k.quote_currency), approve=True)
    ingest(conn, FixtureProvider(), [AAPL, TOYOTA], FixedClock(NOW))
    analyze(conn, [AAPL, TOYOTA], NOW, AnalysisSettings())
    return d, conn


def test_markets_shows_all_five_horizons_with_reasons(dash):
    d, conn = dash
    html = d.markets(conn)
    assert html.count('class="strip"') == 2                      # one strip per asset
    assert html.count('role="img" aria-label="h') == 10            # h1..h5 each (legend cells are hidden)
    assert "calendar cannot establish the endpoint" in html       # XTKS abstention explained
    assert 'aria-label="h1: ' in html


def test_pages_never_show_escaped_markup_or_raw_floats(dash):
    d, conn = dash
    import re

    for html in (d.overview(conn), d.markets(conn), d.intelligence(conn), d.performance(conn),
                 d.settings(conn), d.notifications(conn)):
        assert "&lt;span" not in html and "&lt;a " not in html      # no double-escaped markup
        assert not re.search(r">\d+\.\d{5,}<", html)              # prices are formatted
    assert "no paper account" in d.overview(conn)


def test_header_marks_current_page_and_replay_clock(dash):
    d, conn = dash
    html = d.overview(conn)
    assert '<a href="/" aria-current="page">Overview</a>' in html
    assert "as of 2025-06-30 23:00 UTC" in html
    assert "Research / simulation only" in html


def test_asset_page_explains_forecasts_in_words(dash):
    d, conn = dash
    html = d.asset(conn, AAPL.asset_id)
    assert "&quot;detail&quot;" not in html and '{"' not in html  # no raw JSON
    assert "Ends if" in html                                       # invalidation as sentences
    assert "2025-06-30" in html and "2024-01-02" not in html       # default window is one year
    full = d.asset(conn, AAPL.asset_id, "all")
    assert "2024-01-02" in full and "2025-06-30" in full           # chart date labels, full range
    toyota = d.asset(conn, TOYOTA.asset_id)
    assert "calendar cannot establish the endpoint" in toyota
    assert "unverified" in toyota


def test_price_formatting_is_readable():
    assert R.fmt_price(180.77406) == "180.77"
    assert R.fmt_price(1125.864246) == "1,125.86"
    assert R.fmt_price(0.0123456) == "0.01235"
    assert R.fmt_price(None) == "—"


def test_chart_marks_missing_sessions():
    svg = R.price_chart([("2025-03-03", 10.0), ("2025-03-04", 11.0), ("2025-03-06", 10.5)],
                        missing=["2025-03-05"])
    assert "2025-03-03" in svg and "2025-03-06" in svg
    assert svg.count('class="gap"') == 1 and "1 missing session" in svg


def test_board_does_not_overstate_freshness_on_unverified_calendars(dash):
    d, conn = dash
    html = d.markets(conn)
    toyota_row = html[html.index(">7203<"):html.index("</tr>", html.index(">7203<"))]
    aapl_row = html[html.index(">AAPL<"):html.index("</tr>", html.index(">AAPL<"))]
    assert "gaps not checked (calendar unverified)" in toyota_row
    assert "gaps not checked" not in aapl_row


def test_portfolio_shows_recorded_equity_and_explains_fresh_marks(tmp_path):
    from market_intelligence.portfolio import ledger

    data = tmp_path / "ui2"
    data.mkdir()
    d = Dashboard(data, Config.defaults(), FixedClock(NOW))
    conn = d.conn()
    AssetRepository(conn, max_assets=50).add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW))
    opened = datetime(2025, 6, 20, 23, tzinfo=timezone.utc)   # fills at the next eligible close
    ledger.ensure_account(conn, Config.defaults().sim, "test", opened)
    ledger.open_position(conn, AAPL.asset_id, 10, opened, approve=True)
    ledger.record_equity(conn, NOW)
    html = d.portfolio(conn)
    assert "No equity history yet" not in html             # one point is still history
    assert "1 equity mark so far" in html
    open_table = html.split("Open positions")[1].split("Closed positions")[0]
    assert "unavailable" not in open_table                  # a fresh mark has no note to show
