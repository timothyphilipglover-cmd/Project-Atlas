import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import pytest

from market_intelligence.clock import FixedClock
from market_intelligence.config import Config
from market_intelligence.data.ingest import ingest
from market_intelligence.data.store import load_series
from market_intelligence.errors import FillUnavailable, SimulationError
from market_intelligence.forecasts.engine import AnalysisSettings, analyze
from market_intelligence.portfolio import ledger
from market_intelligence.providers import FixtureProvider
from market_intelligence.registry import AssetKey, AssetSpec
from market_intelligence.ui.server import make_server

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
CFG = Config.defaults()


def account(conn, cfg=CFG.sim, now=NOW):
    return ledger.ensure_account(conn, cfg, "test", now)


@pytest.fixture
def seeded(repo, conn):
    repo.add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW))
    account(conn)
    return conn


def bars(conn, n=5):
    return load_series(conn, AAPL.asset_id, "fixture")[-n:]


# --- ledger arithmetic ---------------------------------------------------------

def test_account_defaults_are_hypothetical(seeded):
    acct = seeded.execute("SELECT * FROM sim_account").fetchone()
    assert acct["starting_balance"] == acct["cash"] == 100000.0
    assert acct["fees_bps"] == 5 and acct["spread_bps"] == 4 and acct["slippage_bps"] == 3


def test_open_uses_next_eligible_bar_and_explicit_costs(seeded):
    b = bars(seeded)
    as_of = b[-2].observed_at  # decision at bar[-2] close; next stored bar is b[-1]
    res = ledger.open_position(seeded, AAPL.asset_id, 10, as_of, approve=True)
    raw = b[-1].close
    unit = (4 / 10000) / 2 + (3 / 10000)
    expected_fill = raw * (1 + unit)
    assert res["session"] == str(b[-1].session_date)
    assert res["fill_price"] == pytest.approx(expected_fill)
    notional = 10 * expected_fill
    assert res["fees"] == pytest.approx(notional * 5 / 10000)
    cash = seeded.execute("SELECT cash FROM sim_account").fetchone()[0]
    assert cash == pytest.approx(100000 - notional - res["fees"])
    trade = seeded.execute("SELECT * FROM sim_trades WHERE kind='entry'").fetchone()
    assert trade["raw_close"] == raw and trade["spread_cost"] > 0 and trade["slippage_cost"] > 0


def test_replay_chronology_never_uses_the_decision_bar(seeded):
    b = bars(seeded)
    res = ledger.open_position(seeded, AAPL.asset_id, 1, b[-3].observed_at, approve=True)
    assert res["raw_close"] == b[-2].close  # strictly after the decision time
    assert res["raw_close"] != b[-3].close


def test_fill_unavailable_instead_of_invented_price(seeded):
    last = bars(seeded)[-1]
    with pytest.raises(FillUnavailable, match="no eligible bar"):
        ledger.open_position(seeded, AAPL.asset_id, 1, last.observed_at, approve=True)
    assert seeded.execute("SELECT count(*) FROM sim_positions").fetchone()[0] == 0


def test_close_realises_pnl_net_of_costs(seeded):
    b = bars(seeded)
    opened = ledger.open_position(seeded, AAPL.asset_id, 5, b[-3].observed_at, approve=True)
    closed = ledger.close_position(seeded, opened["position_id"], b[-2].observed_at, approve=True)
    pos = seeded.execute("SELECT * FROM sim_positions WHERE id=?", (opened["position_id"],)).fetchone()
    assert pos["status"] == "closed" and pos["exit_session"] == str(b[-1].session_date)
    expected = (5 * closed["fill_price"] - closed["proceeds"] * 0 + 0)
    realised = closed["proceeds"] - opened["notional"] - opened["fees"]
    assert closed["realized_pnl"] == pytest.approx(realised)
    assert pos["realized_pnl"] == pytest.approx(realised)
    assert closed["fill_price"] < b[-1].close  # exit pays spread + slippage
    del expected


def test_approval_and_double_close(seeded):
    b = bars(seeded)
    with pytest.raises(SimulationError, match="explicit approval"):
        ledger.open_position(seeded, AAPL.asset_id, 1, b[-2].observed_at, approve=False)
    opened = ledger.open_position(seeded, AAPL.asset_id, 1, b[-3].observed_at, approve=True)
    ledger.close_position(seeded, opened["position_id"], b[-2].observed_at, approve=True)
    with pytest.raises(SimulationError, match="already closed"):
        ledger.close_position(seeded, opened["position_id"], b[-2].observed_at, approve=True)


def test_no_leverage_or_overspend(seeded):
    b = bars(seeded)
    price = b[-1].close
    with pytest.raises(SimulationError, match="exceeds 20% of equity"):
        ledger.open_position(seeded, AAPL.asset_id, 100000 / price * 0.5, b[-2].observed_at, approve=True)
    with pytest.raises(SimulationError):
        ledger.open_position(seeded, AAPL.asset_id, 1e6, b[-2].observed_at, approve=True)


def test_summary_exposure_drawdown_and_benchmark(seeded):
    b = bars(seeded)
    ledger.open_position(seeded, AAPL.asset_id, 10, b[-3].observed_at, approve=True)
    s = ledger.summary(seeded, NOW)
    assert s["initialised"] and s["positions"] and 0 < s["exposure_pct"] < 100
    assert s["equity"] == pytest.approx(s["cash"] + s["positions_value"])
    assert s["benchmark"] == {"available": False}
    seeded.execute("UPDATE sim_account SET benchmark_asset_id=?", (AAPL.asset_id,))
    s2 = ledger.summary(seeded, NOW)
    assert s2["benchmark"]["available"] and s2["benchmark"]["asset_id"] == AAPL.asset_id


def test_equity_history_is_recorded_and_upserted(seeded):
    b = bars(seeded)
    ledger.open_position(seeded, AAPL.asset_id, 10, b[-3].observed_at, approve=True)
    first = ledger.record_equity(seeded, NOW)
    again = ledger.record_equity(seeded, NOW)
    assert first["session"] == again["session"]
    assert seeded.execute("SELECT count(*) FROM sim_equity").fetchone()[0] == 1
    assert ledger.summary(seeded, NOW)["drawdown"] is not None


def test_stale_mark_is_labelled_not_faked(seeded):
    b = bars(seeded)
    ledger.open_position(seeded, AAPL.asset_id, 1, b[-3].observed_at, approve=True)
    s = ledger.summary(seeded, datetime(2030, 1, 1, tzinfo=timezone.utc))
    p = s["positions"][0]
    assert p["mark_stale"] is True and "behind the mark time" in p["note"]
    assert p["mark_price"] == b[-1].close  # a real stored close, labelled stale, never invented
    fresh = ledger.summary(seeded, NOW)["positions"][0]
    assert fresh["mark_stale"] is False and fresh["note"] == ""


# --- dashboard -----------------------------------------------------------------

def get(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.read().decode()


def post(url, data):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


@pytest.fixture
def dashboard(tmp_path):
    data_dir = tmp_path / "uidata"
    data_dir.mkdir()
    httpd, dash = make_server(data_dir, CFG, port=0, clock=FixedClock(NOW))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield url, dash
    httpd.shutdown()
    httpd.server_close()


def test_overview_empty_state_is_honest(dashboard):
    url, _ = dashboard
    code, html = get(url + "/")
    assert code == 200
    assert "Research / simulation only" in html
    assert "No records yet" in html or "watchlist" in html.lower()
    assert "not analysed" in html or "No records" in html


def test_pages_render_seeded_data(seeded, tmp_path):
    analyze(seeded, [AAPL], NOW, AnalysisSettings())
    data_dir = tmp_path / "uidata2"
    data_dir.mkdir()
    # Share the seeded database by pointing the dashboard at the same file.
    from market_intelligence.paths import db_path

    seeded.execute(f"VACUUM INTO '{db_path(data_dir)}'")
    httpd, _ = make_server(data_dir, CFG, port=0, clock=FixedClock(NOW))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        code, html = get(url + "/")
        assert code == 200 and "Overview" in html and "System health" in html
        code, html = get(url + "/markets")
        assert code == 200 and "SYNTHETIC" in html and AAPL.asset_id in html
        assert "PERSONAL WATCHLIST — 40" in html and "ATLAS DISCOVERED — 10" in html
        code, asset = get(url + f"/asset?asset_id={AAPL.asset_id}")
        assert code == 200 and "Research (horizons 1–5)" in asset and "INSUFFICIENT DATA" in asset
        code, acc = get(url + "/accuracy")
        assert code == 200 and "walk-forward" in acc
        code, port = get(url + "/portfolio")
        assert code == 200 and "simulation" in port and "equity" in port.lower()
        code, traders = get(url + "/traders")
        assert code == 200 and "No ranking" in traders
        code, body = get(url + "/health")
        assert code == 200 and json.loads(body)["counts"]["assets_active"] == 1
        code, missing = get(url + "/asset?asset_id=stock:XNAS:NOPE:USD")
        assert code == 200 and "Unknown asset" in missing
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_settings_persist_and_bad_token_rejected(dashboard, tmp_path):
    url, dash = dashboard
    code, _ = post(url + "/settings", {"token": "wrong", "class_filter": "crypto"})
    assert code == 403
    code, _ = post(url + "/settings", {"token": dash.token, "class_filter": "crypto",
                                       "state_filter": "NO_ACTION"})
    assert code == 200
    code, html = get(url + "/settings")
    assert 'value="crypto" selected' in html


def test_dashboard_controls_do_not_touch_the_service_process(dashboard, tmp_path):
    url, dash = dashboard
    code, msg = post(url + "/actions/pause", {"token": dash.token})
    assert code == 200 and "paused" in msg
    conn = dash.conn()
    assert conn.execute("SELECT value FROM service_state WHERE key='paused'").fetchone()[0] == "1"
    code, msg = post(url + "/actions/resume", {"token": dash.token})
    assert code == 200
    assert conn.execute("SELECT value FROM service_state WHERE key='paused'").fetchone()[0] == "0"
    conn.close()
    code, msg = post(url + "/actions/analyze", {"token": "nope"})
    assert code == 403


def test_export_writes_static_pages(seeded, tmp_path, capsys):
    from market_intelligence.cli import main

    from market_intelligence.paths import db_path

    data_dir = tmp_path / "exp"
    data_dir.mkdir()
    seeded.execute(f"VACUUM INTO '{db_path(data_dir)}'")
    out = tmp_path / "site"
    assert main(["--data-dir", str(data_dir), "ui", "export", "--out", str(out)]) == 0
    for name in ("index", "markets", "intelligence", "performance", "notifications", "accuracy", "portfolio",
                 "traders", "settings"):
        html = (out / f"{name}.html").read_text()
        assert "Research / simulation only" in html
    assert "exported 9" in capsys.readouterr().out


# --- Host / Origin validation (audit A9) ----------------------------------------

def raw(url, method, path, headers, data=None):
    """HTTP request with caller-controlled Host/Origin headers."""
    import http.client

    u = urllib.parse.urlparse(url)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for k, v in headers.items():
        c.putheader(k, v)
    if body is not None:
        c.putheader("Content-Type", "application/x-www-form-urlencoded")
        c.putheader("Content-Length", str(len(body)))
    c.endheaders(body)
    r = c.getresponse()
    out = r.status, r.read().decode()
    c.close()
    return out


def test_dashboard_refuses_foreign_host_headers(dashboard):
    """DNS rebinding: a page on evil.example resolved to 127.0.0.1 sends its own
    Host. It must not get pages, and so must not get the action token in them."""
    url, dash = dashboard
    port = urllib.parse.urlparse(url).port
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}", f"[::1]:{port}"):
        assert raw(url, "GET", "/settings", {"Host": host})[0] == 200, host
    for host in ("evil.example", f"evil.example:{port}", f"127.0.0.1:{port + 1}", f"127.0.0.1.evil.example:{port}"):
        for path in ("/settings", "/health", "/"):
            code, body = raw(url, "GET", path, {"Host": host})
            assert code == 403 and dash.token not in body, (host, path)
    assert raw(url, "GET", "/", {})[0] == 403  # no Host at all
    code, _ = raw(url, "POST", "/actions/pause", {"Host": f"evil.example:{port}"}, {"token": dash.token})
    assert code == 403


def test_dashboard_refuses_cross_origin_posts(dashboard):
    url, dash = dashboard
    port = urllib.parse.urlparse(url).port
    host = {"Host": f"127.0.0.1:{port}"}
    for origin in ("http://evil.example", "null", f"http://127.0.0.1:{port + 1}", f"https://127.0.0.1:{port}"):
        code, _ = raw(url, "POST", "/actions/pause", dict(host, Origin=origin), {"token": dash.token})
        assert code == 403, origin
    conn = dash.conn()
    assert conn.execute("SELECT count(*) FROM service_state WHERE key='paused' AND value='1'").fetchone()[0] == 0
    conn.close()
    code, msg = raw(url, "POST", "/actions/pause", dict(host, Origin=f"http://localhost:{port}"), {"token": dash.token})
    assert code == 200 and "paused" in msg
    code, msg = raw(url, "POST", "/actions/resume", dict(host, Origin=f"http://127.0.0.1:{port}"), {"token": dash.token})
    assert code == 200 and "resumed" in msg  # what a browser sends for a same-origin form
    assert raw(url, "GET", "/", dict(host, Origin="http://evil.example"))[0] == 403
