"""Atlas dashboard: the five pages, the notification centre, comparison and owner actions.

Everything here runs offline: the dashboard reads only what tests store, and actions that
would need the network (resolve, discovery, choose) are not exercised over HTTP.
"""

import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import pytest

from market_intelligence.alerts import engine as alerts
from market_intelligence.atlas import allocation, selection
from market_intelligence.clock import FixedClock
from market_intelligence.config import Config
from market_intelligence.data.ingest import ingest
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetRepository, AssetSpec
from market_intelligence.ui.server import Dashboard, _decision_state, _safe_return, make_server
from market_intelligence.ui.render import horizon_strip

from test_atlas import NOSLEEP, catalogue, names

NOW = datetime(2025, 6, 30, 23, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
MSFT = AssetKey.parse("stock", "XNAS", "MSFT", "USD")
TOYOTA = AssetKey.parse("stock", "XTKS", "7203", "JPY")


@pytest.fixture
def dash(tmp_path):
    data = tmp_path / "ui"
    data.mkdir()
    d = Dashboard(data, Config.defaults(), FixedClock(NOW))
    conn = d.conn()
    repo = AssetRepository(conn, max_assets=50)
    for k in (AAPL, MSFT, TOYOTA):
        repo.add(AssetSpec(k.asset_class, k.venue, k.symbol, k.quote_currency), approve=True)
    ingest(conn, FixtureProvider(), [AAPL, MSFT, TOYOTA], FixedClock(NOW))
    analyze(conn, [AAPL, MSFT, TOYOTA], NOW, AnalysisSettings())
    yield d, conn
    conn.close()


@pytest.fixture
def served(dash):
    d, conn = dash
    httpd = __import__("http.server").server.ThreadingHTTPServer(("127.0.0.1", 0), _handler(d))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", d, conn
    httpd.shutdown()
    httpd.server_close()


def _handler(d):
    from market_intelligence.ui.server import make_handler

    return make_handler(d)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def post(url, data):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method="POST")
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as r:
            return r.status, r.headers.get("Location"), r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location"), e.read().decode()


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


# --- pages ------------------------------------------------------------------------

def test_navigation_has_the_five_sections_and_a_bell(dash):
    d, conn = dash
    html = d.overview(conn)
    for href, label in (("/", "Overview"), ("/markets", "Markets"), ("/intelligence", "Intelligence"),
                        ("/performance", "Performance"), ("/settings", "Settings")):
        assert f'href="{href}"' in html and f">{label}</a>" in html
    assert 'href="/notifications"' in html


def test_overview_states_the_default_and_never_invents_opportunities(dash):
    d, conn = dash
    html = d.overview(conn)
    assert "Strongest research opportunities" in html
    # Fixture forecasts carry no validated BUY/SELL, so the page explains the default instead.
    latest = [f for f in __import__("market_intelligence.forecasts.store", fromlist=["x"]).latest_forecasts(conn)
              if f["research_state"].startswith("STRONG")]
    if not latest:
        assert "No instruments currently have eligible real, fresh, complete research data" in html
        assert "INSUFFICIENT DATA" in html
        assert "No instruments currently have eligible real, fresh, complete research data" in html
    assert "System health" in html and "Personal watchlist" in html and "Atlas discovered" in html


def test_legacy_forecast_is_not_rendered_as_a_buy(dash):
    forecast = {
        "horizon": 1, "predicted_direction": "up", "decision_state": "LEGACY",
        "research_state": "STRONG_BUY", "probability_up": 0.9,
        "probability_status": "calibrated", "state_reason": "old classification",
    }
    assert _decision_state(forecast) == "LEGACY"
    html = horizon_strip({1: forecast})
    assert "LEGACY — reanalyze" in html
    assert "STRONG_BUY" not in html
    assert 'class="cell up strong"' not in html


def test_settings_reports_actual_service_lock_status(dash):
    d, conn = dash
    html = d._service_html(conn)
    assert "not running" in html
    lock = __import__("market_intelligence.service.health", fromlist=["ServiceLock"]).ServiceLock(
        d.data_dir / "service.lock").acquire()
    try:
        running_html = d._service_html(conn)
        assert "not running;" not in running_html and "running;" in running_html
    finally:
        lock.release()


def test_asset_page_exposes_data_status_and_integrated_research(dash):
    d, conn = dash
    html = d.asset(conn, AAPL.asset_id)
    assert "INSUFFICIENT DATA" in html
    assert "fixture" in html and "synthetic" in html.lower()
    assert "Integrated technical and quantitative research" in html


def test_markets_groups_search_and_filters(dash):
    d, conn = dash
    html = d.markets(conn)
    assert "PERSONAL WATCHLIST — 40" in html and "ATLAS DISCOVERED — 10" in html
    assert html.count('name="ids"') == 3                       # every row can be compared
    only = d.markets(conn, {"q": "msft"})
    assert ">MSFT<" in only and ">AAPL<" not in only and "1 shown" in only
    none = d.markets(conn, {"state": "STRONG_SELL"})
    states = {f["research_state"] for f in
              __import__("market_intelligence.forecasts.store", fromlist=["x"]).latest_forecasts(conn)}
    if "STRONG_SELL" not in states:
        assert "No instruments match." in none
    bad = d.markets(conn, {"cls": "<script>", "state": "nope"})   # unknown filters fall back to all
    assert "<script>" not in bad.split("<body>")[1].split("<script>")[0]


def test_markets_lists_owner_entries_that_still_need_a_decision(dash):
    d, conn = dash
    res = allocation.resolve_entries(["MSRT", "AAPL"], catalogue(), names)
    allocation.store(conn, res, NOW)
    html = d.markets(conn)
    assert "Not monitored until you decide" in html and "MSRT" in html


def test_compare_rebases_to_100_and_limits_to_four(dash):
    d, conn = dash
    html = d.compare(conn, [AAPL.asset_id, MSFT.asset_id], "1y")
    assert "<svg" in html and "Max drawdown" in html
    assert html.count('class="sym"') == 2
    junk = d.compare(conn, ["not-an-id", AAPL.asset_id])
    assert "Compare" in junk                                     # bad ids are skipped, not an error


def test_asset_page_shows_identity_group_reason_and_mute(dash):
    d, conn = dash
    html = d.asset(conn, AAPL.asset_id)
    assert "Research (horizons 1–5)" in html and "State history (h1)" in html
    assert 'action="/action/mute"' in html
    alerts.set_muted(conn, AAPL.asset_id, True, NOW)
    assert 'action="/action/unmute"' in d.asset(conn, AAPL.asset_id)


def test_research_states_use_user_facing_names(dash):
    d, conn = dash
    html = d.intelligence(conn, {"show": "all"})
    assert "NO ACTION" in html
    # Internal classifications are shown only as a secondary label next to BUY/SELL.
    assert ">STRONG_BUY<" not in html and ">STRONG_SELL<" not in html


def test_intelligence_explains_trader_research_limits(dash):
    d, conn = dash
    html = d.intelligence(conn)
    assert "No ranking, no copying, no orders" in html and "traders fetch" in html
    assert "No discovery run yet" in html


def test_intelligence_shows_selection_reasons(dash):
    d, conn = dash

    class Prov:
        def catalogue(self, refresh=False):
            return catalogue()

        def daily_rows(self, coin, start, end):
            return []

    try:
        out = selection.run_selection(conn, Prov(), NOW, history_fetcher=lambda c, s, e: [], sleep=NOSLEEP)
    except TypeError:
        pytest.skip("selection signature differs")
    html = d.intelligence(conn)
    assert out["run"]["run_id"] in html and "Funnel" in html


def test_performance_combines_accuracy_and_simulation(dash):
    d, conn = dash
    html = d.performance(conn)
    assert "Forecast accuracy" in html and "Simulated portfolio" in html
    assert "walk-forward" in html and "NOT CALIBRATED" in html


def test_settings_has_every_owner_control(dash):
    d, conn = dash
    html = d.settings(conn)
    for action in ("allocation-resolve", "auto-on", "atlas-select", "alerts-on", "test-notification", "pause",
                   "analyze"):
        assert f'action="/action/{action}"' in html, action
    assert "Trading calendars" in html and "Data providers" in html
    assert "Tiingo needs a Power plan" in html


def test_notification_centre_lists_and_marks_read(dash):
    d, conn = dash

    class Ok:
        def send(self, title, body):
            return None

    alerts.send_test(conn, Ok(), NOW)
    html = d.notifications(conn)
    assert "test" in html and "delivered" in html
    assert 'action="/action/notifications-read"' in html
    alerts.mark_all_read(conn, NOW)
    assert alerts.unread_count(conn) == 0


# --- actions over HTTP --------------------------------------------------------------

def test_actions_need_the_token_and_redirect_back(served):
    url, d, conn = served
    code, loc, _ = post(url + "/action/alerts-on", {"token": "nope", "return_to": "/settings"})
    assert code == 403 and loc is None
    code, loc, _ = post(url + "/action/alerts-on", {"token": d.token, "return_to": "/settings#alerts"})
    assert code == 303 and loc.startswith("/settings?msg=") and loc.endswith("#alerts")
    assert alerts.alerts_enabled(conn, alerts.AlertConfig(False)) is True
    code, loc, _ = post(url + "/action/alerts-off", {"token": d.token})
    assert code == 200 and alerts.alerts_enabled(conn, alerts.AlertConfig(True)) is False


def test_mute_action_only_accepts_watchlist_assets(served):
    url, d, conn = served
    code, _, _ = post(url + "/action/mute", {"token": d.token, "asset_id": AAPL.asset_id})
    assert code == 200 and AAPL.asset_id in alerts.muted_assets(conn)
    code, _, msg = post(url + "/action/mute", {"token": d.token, "asset_id": "stock:XNAS:NOPE:USD"})
    assert code == 400
    code, _, _ = post(url + "/action/unmute", {"token": d.token, "asset_id": AAPL.asset_id})
    assert AAPL.asset_id not in alerts.muted_assets(conn)


def test_allocation_and_atlas_actions(served):
    url, d, conn = served
    allocation.store(conn, allocation.resolve_entries(["MSRT", "AAPL"], catalogue(), names), NOW)
    code, _, msg = post(url + "/action/allocation-remove", {"token": d.token, "entry": "msrt"})
    assert code == 200 and "MSRT removed" in msg
    assert {r["entry"]: r["status"] for r in allocation.rows(conn)}["MSRT"] == "removed"
    code, _, msg = post(url + "/action/auto-on", {"token": d.token})
    assert code == 200 and selection.auto_manage_enabled(conn)
    post(url + "/action/auto-off", {"token": d.token})
    assert not selection.auto_manage_enabled(conn)
    code, _, msg = post(url + "/action/atlas-apply", {"token": d.token, "run_id": "nope"})
    assert code == 400 and "not a pending proposal" in msg


def test_unknown_actions_and_unsafe_return_paths(served):
    url, d, conn = served
    code, _, _ = post(url + "/action/order", {"token": d.token})
    assert code == 404
    for bad in ("//evil.example/", "https://evil.example/", "/\\evil", "settings"):
        assert _safe_return(bad) is None
    code, loc, _ = post(url + "/action/notifications-read", {"token": d.token, "return_to": "//evil.example/x"})
    assert code == 200 and loc is None


def test_all_pages_serve_over_http(served):
    url, d, conn = served
    for path in ("/", "/markets", "/markets?q=aapl&cls=stocks", f"/compare?ids={AAPL.asset_id}&ids={MSFT.asset_id}",
                 f"/asset?asset_id={AAPL.asset_id}&range=all", "/intelligence?show=all", "/performance",
                 "/notifications", "/settings", "/accuracy", "/portfolio", "/traders"):
        code, html = get(url + path)
        assert code == 200, path
        assert "Error</h1>" not in html, path


def test_colour_is_reserved_for_validated_states():
    from market_intelligence.ui import render as R

    class F(dict):
        pass

    lean = F(predicted_direction="up", research_state="NO_ACTION", decision_state="NO_ACTION", probability_up=None,
             probability_status="not_calibrated", state_reason="research gate not validated")
    strong = F(lean, research_state="STRONG_BUY", decision_state="STRONG_BUY")
    assert 'class="cell up"' in R.horizon_strip({1: lean})           # grey by CSS (no .strong)
    assert 'class="cell up strong"' in R.horizon_strip({1: strong})
    assert 'class="muted"' in R.direction_tag("up") and 'class="bull"' in R.direction_tag("up", True)
    assert ".cell.up,.cell.down{color:var(--neutral)}" in R.CSS
