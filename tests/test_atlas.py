"""Atlas groups: identities, owner-list allocation (40), Atlas selection (10), trader fills.

Catalogues here are hand-built Market records (test data); the identities they resolve
to come from the shipped trade.xyz specification snapshot.
"""

import random
from datetime import date, datetime, timedelta, timezone

import pytest

from market_intelligence.atlas import allocation, selection
from market_intelligence.atlas.identities import identity_for
from market_intelligence.atlas.owner_list import OWNER_LIST
from market_intelligence.errors import ApprovalRequired
from market_intelligence.providers.hyperliquid import Market
from market_intelligence.registry import AssetRepository, AssetSpec
from market_intelligence.registry.repository import ATLAS_ACTOR
from market_intelligence.research import hl_traders, traders

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
FETCHED = "2026-12-12T09:00:00+00:00"
NOSLEEP = lambda s: None  # noqa: E731

MAIN = ["BTC", "ETH", "SOL", "HYPE", "ZEC", "PUMP", "TRUMP", "WLFI", "JUP", "ZETA"]
XYZ = ["CRWD", "AVGO", "MU", "NVDA", "BE", "SOXL", "PANW", "TSLA", "SNDK", "NBIS", "AMZN", "GOLD", "GOOGL",
       "MSFT", "LITE", "AAPL", "NOW", "IBM", "INTC", "NFLX", "COST", "XYZ100", "SP500", "ANT", "META", "SILVER",
       "MUU", "MSTR", "SPCX"]


def mkt(dex, sym, vol=50e6, delisted=False, px=100.0, oi=1e6):
    coin = f"{dex}:{sym}" if dex else sym
    return Market(dex, coin, sym.upper(), delisted, 10, px, px, vol, oi, 0.0, FETCHED)


def catalogue():
    out = [mkt("", s) for s in MAIN] + [mkt("xyz", s) for s in XYZ]
    out.append(mkt("vntl", "SPACEX", vol=0, delisted=True))
    out.append(mkt("flx", "TSLA", vol=900e6))  # more liquid, but its underlying is not verified
    return out


def names(query):
    # Stand-in for the CoinGecko /search response shape.
    return [{"symbol": "SOL", "name": "Solana", "id": "solana", "source": "CoinGecko /search"}] \
        if query == "SOLANA" else []


# --- identities -------------------------------------------------------------------

def test_identities_come_from_the_tradexyz_snapshot():
    nvda = identity_for("xyz", "NVDA")
    assert nvda.status == "verified" and nvda.instrument_type == "equity_perp"
    assert "NVIDIA" in nvda.underlying and "docs.trade.xyz" in nvda.source
    assert identity_for("xyz", "SP500").instrument_type == "index_perp"
    assert identity_for("xyz", "GOLD").instrument_type == "commodity_perp"
    assert identity_for("xyz", "SOXL").instrument_type == "etf_perp"
    ant = identity_for("xyz", "ANT")
    assert ant.pre_ipo_status == "Converted" and any("pre-IPO" in c for c in ant.caveats)
    assert any("internal oracle" in c for c in nvda.caveats)
    assert identity_for("", "BTC").instrument_type == "crypto_perp"
    unknown = identity_for("flx", "TSLA")
    assert unknown.status == "inferred" and unknown.instrument_type == "other_perp"


# --- allocation ----------------------------------------------------------------------

def test_resolution_of_the_supplied_list_never_drops_an_entry():
    res = allocation.resolve_entries(OWNER_LIST, catalogue(), names)
    assert [r.entry for r in res] == list(OWNER_LIST)  # 41 entries, order kept
    by = {r.entry: r for r in res}
    assert sum(r.status == "resolved" for r in res) == 37
    assert by["SOLANA"].status == "alias" and by["SOLANA"].alias_of == "SOL"
    assert by["SOLANA"].asset_id == by["SOL"].asset_id
    assert by["SPACEX"].status == "unsupported" and "vntl:SPACEX" in by["SPACEX"].note
    assert by["MSRT"].status == "unresolved" and any(c["coin"] == "xyz:MSTR" for c in by["MSRT"].candidates)
    assert by["AMIS"].status == "unresolved"
    # A verified listing wins over a more liquid unverified one; the other is kept as an alternative.
    assert by["TSLA"].provider_symbol == "xyz:TSLA"
    assert any(c.get("coin") == "flx:TSLA" for c in by["TSLA"].candidates)
    assert by["NVDA"].instrument_type == "equity_perp" and "NVIDIA" in by["NVDA"].underlying


def test_failed_name_lookup_leaves_entry_unresolved_with_reason():
    def down(q):
        raise OSError("network down")

    res = allocation.resolve_entries(["SOLANA"], catalogue(), down)
    assert res[0].status == "unresolved" and "failed" in res[0].evidence["name_lookup"]


def test_owner_confirms_and_decides_and_report_asks_when_not_40(conn):
    allocation.store(conn, allocation.resolve_entries(OWNER_LIST, catalogue(), names), NOW)
    rep = allocation.report(conn)
    assert rep["entries"] == 41 and rep["distinct_instruments"] == 37 and rep["needs_decision"] == 3
    assert not rep["final"]
    assert any("41 entries, not 40" in q for q in rep["questions"])
    assert any(q.startswith("ZETA:") and "Zeta Global" in q for q in rep["questions"])
    assert any(q.startswith("SOLANA resolves to the same instrument as SOL") for q in rep["questions"])

    with pytest.raises(ApprovalRequired):
        allocation.confirm(conn, None, NOW, approve=False)
    out = allocation.confirm(conn, None, NOW, approve=True)
    assert len(out["added"]) == 37 and sorted(out["needs_decision"]) == ["AMIS", "MSRT", "SPACEX"]
    personal = AssetRepository(conn).list(group="personal")
    assert len(personal) == 37 and all(a.watch_group == "personal" for a in personal)
    nvda = next(a for a in personal if a.symbol == "NVDA")
    assert nvda.instrument_type == "equity_perp" and nvda.provider_symbols == {"hyperliquid": "xyz:NVDA"}

    allocation.choose(conn, "MSRT", catalogue(), "xyz:MSTR", NOW)
    allocation.choose(conn, "SPACEX", catalogue(), "xyz:SPCX", NOW)
    with pytest.raises(ValueError):
        allocation.choose(conn, "AMIS", catalogue(), "vntl:SPACEX", NOW)  # delisted: refused
    allocation.remove_entry(conn, "AMIS", NOW)
    allocation.confirm(conn, None, NOW, approve=True)
    rep = allocation.report(conn)
    assert rep["distinct_instruments"] == 39 and rep["on_watchlist"] == 39 and not rep["final"]
    assert any("exactly 40" in q for q in rep["questions"])
    assert not any(q.startswith("SOLANA") for q in rep["questions"])  # alias confirmed by the owner
    assert any("40 entries, not 40" not in q for q in rep["questions"])

    # Re-resolving later keeps the owner's confirmed decisions.
    kept = allocation.store(conn, allocation.resolve_entries(OWNER_LIST, catalogue(), names), NOW)
    assert kept["kept_confirmed"] == 41
    events = conn.execute("SELECT event FROM allocation_events WHERE entry='AMIS'").fetchall()
    assert [e[0] for e in events][-1] == "removed"


# --- Atlas selection ---------------------------------------------------------------------

def bars_for(symbol, n=300, end=date(2026, 12, 11), gap=False, drift=0.0):
    rnd = random.Random(symbol)
    px, out = 100.0, []
    for i in range(n):
        d = end - timedelta(days=n - 1 - i)
        if gap and n - 40 < i < n - 35:
            continue
        r = drift + rnd.gauss(0, 0.02)
        o, px = px, px * (1 + r)
        out.append({"session_date": d.isoformat(), "open": o, "high": max(o, px) * 1.01,
                    "low": min(o, px) * 0.99, "close": px, "volume": 1000 + rnd.random() * 100})
    return out


class FakeHL:
    def __init__(self, markets, gaps=(), short=()):
        self.markets, self.gaps, self.short = markets, set(gaps), set(short)

    def catalogue(self, refresh=False):
        return self.markets

    def history(self, key, start, end):
        if key.symbol in self.short:
            return bars_for(key.symbol, n=60)
        return bars_for(key.symbol, gap=key.symbol in self.gaps)


def universe(n=16):
    ms = [mkt("", f"C{i:02d}", vol=(100 - i) * 1e6, oi=1e5) for i in range(n)]
    ms.append(mkt("", "BTC", vol=5e9, oi=1e5))  # personal: excluded
    ms.append(mkt("", "THIN", vol=1e5, oi=1e5))  # below the liquidity gate
    ms.append(mkt("hyna", "XYZQ", vol=9e8, oi=1e5))  # unverified HIP-3 identity
    return ms


def test_selection_proposes_ten_with_reasons_and_never_touches_personal(conn, repo):
    repo.add(AssetSpec("crypto", "HYPERLIQUID", "BTC", "USDC", watch_group="personal"), approve=True)
    prov = FakeHL(universe(), gaps={"C03"}, short={"C04"})
    out = selection.run_selection(conn, prov, NOW, sleep=NOSLEEP)
    run, items = out["run"], out["items"]
    assert run["status"] == "proposed" and run["selected"] == 10 and run["limitation"] is None
    adds = [i for i in items if i["decision"] == "add"]
    assert len(adds) == 10 and all("score" in i["reason"] for i in adds)
    assert not any(i["provider_symbol"] in ("BTC", "hyna:XYZQ") for i in adds)
    why = {i["provider_symbol"]: i["reason"] for i in items if i["decision"] == "ineligible"}
    assert "gap" in why["C03"] and "daily bars" in why["C04"] and "24h volume" in why["THIN"]
    comps = adds[0]["components"]["components"]
    assert set(comps) == set(selection.WEIGHTS) and abs(sum(selection.WEIGHTS.values()) - 1) < 1e-9

    with pytest.raises(ApprovalRequired):
        selection.apply_run(conn, run["run_id"], NOW, approve=False, applied_by="owner")
    done = selection.apply_run(conn, run["run_id"], NOW, approve=True, applied_by="owner")
    assert len(done["added"]) == 10 and not done["skipped"]
    assert repo.count_active("atlas") == 10 and repo.count_active("personal") == 1

    # The Atlas actor can never change the personal group.
    atlas_repo = AssetRepository(conn, actor=ATLAS_ACTOR)
    with pytest.raises(ApprovalRequired):
        atlas_repo.remove("crypto:HYPERLIQUID:BTC:USDC")
    with pytest.raises(ApprovalRequired):
        atlas_repo.add(AssetSpec("crypto", "HYPERLIQUID", "ETH", "USDC", watch_group="personal"), approve=True)


def test_turnover_control_keeps_recent_incumbents(conn, repo):
    prov = FakeHL(universe(20))
    first = selection.run_selection(conn, prov, NOW, sleep=NOSLEEP)
    selection.apply_run(conn, first["run"]["run_id"], NOW, approve=True, applied_by="owner")
    later = NOW + timedelta(days=2)
    second = selection.run_selection(conn, prov, later, sleep=NOSLEEP)
    decisions = [i["decision"] for i in second["items"] if i["decision"] in ("add", "keep", "drop")]
    assert decisions.count("keep") == 10 and "add" not in decisions and "drop" not in decisions
    hist = selection.history(conn)
    assert len(hist) == 10 and all(h["decision"] == "add" for h in hist)


def test_selection_reports_limitation_instead_of_inventing_coverage(conn):
    prov = FakeHL([mkt("", f"C{i:02d}", vol=50e6, oi=1e5) for i in range(4)])
    out = selection.run_selection(conn, prov, NOW, sleep=NOSLEEP)
    assert out["run"]["selected"] == 4 and "not filled to 10" in out["run"]["limitation"]


def test_forecast_history_needs_enough_resolved_forecasts(conn):
    assert selection._forecast_history(conn, "crypto:HYPERLIQUID:C00:USDC") == (None, 0)


def test_auto_manage_is_off_until_the_owner_turns_it_on(conn):
    assert not selection.auto_manage_enabled(conn)
    selection.set_auto_manage(conn, True, NOW)
    assert selection.auto_manage_enabled(conn)


# --- trader research from public fills ------------------------------------------------------

def fill(t, coin, side, px, sz, start):
    return {"time": t, "coin": coin, "side": side, "px": str(px), "sz": str(sz), "startPosition": str(start),
            "tid": t}


def test_trades_are_rebuilt_from_fills_including_flips():
    h = 3_600_000
    t0 = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
    fills = [
        fill(t0, "BTC", "B", 100, 1, 0),          # open long 1 @100
        fill(t0 + h, "BTC", "B", 110, 1, 1),      # add: avg 105
        fill(t0 + 2 * h, "BTC", "A", 120, 3, 2),  # close 2 @120, flip short 1 @120
        fill(t0 + 3 * h, "BTC", "B", 108, 1, -1),  # close short @108
        fill(t0, "xyz:NVDA", "A", 50, 2, 5),      # was long 5 before the window, reduced to 3
    ]
    trades = hl_traders.trades_from_fills(fills)
    btc = [t for t in trades if t["asset_id"] == "crypto:HYPERLIQUID:BTC:USDC"]
    assert [t["side"] for t in btc] == ["long", "short"]
    assert btc[0]["entry_price"] == 105 and btc[0]["exit_price"] == 120
    assert abs(btc[0]["realized_return"] - (120 / 105 - 1)) < 1e-12
    assert btc[1]["entry_price"] == 120 and abs(btc[1]["realized_return"] - (1 - 108 / 120)) < 1e-12
    nvda = [t for t in trades if t["asset_id"] == "crypto:HLXYZ:NVDA:USDC"][0]
    assert nvda["entry_price"] is None and "opened_before_window" in nvda["flags"] and nvda["closed_at"] is None


class FillsProvider:
    def __init__(self, fills):
        self.fills = fills

    def user_fills(self, address, start, end):
        lo, hi = start.timestamp() * 1000, end.timestamp() * 1000
        return [f for f in self.fills if lo <= f["time"] <= hi]


def test_address_import_is_idempotent_and_study_is_descriptive(conn):
    t0 = int(datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp() * 1000)
    prov = FillsProvider([fill(t0, "ETH", "B", 10, 1, 0)])
    addr = "0x" + "ab" * 20
    first = hl_traders.import_address(conn, prov, addr, "trader-a", NOW)
    assert first["new"] == 1
    prov.fills.append(fill(t0 + 86_400_000, "ETH", "A", 11, 1, 1))
    second = hl_traders.import_address(conn, prov, addr, "trader-a", NOW)
    assert second["new"] == 0 and second["closed_since"] == 1
    assert conn.execute("SELECT count(*) FROM trader_trades").fetchone()[0] == 1
    s = traders.study(conn, "trader-a", NOW)
    assert s["closed_trades"] == 1 and abs(s["mean_return_closed"] - 0.1) < 1e-9
    assert s["sources"][0]["source"] == hl_traders.SOURCE


def test_holiday_weekends_are_not_gaps_for_tradexyz_markets():
    from market_intelligence.atlas.selection import _bar_metrics
    from market_intelligence.calendars import calendar_for

    cal = calendar_for("crypto", "HLXYZ")
    days = cal.sessions(date(2026, 1, 2), date(2026, 7, 31))          # includes MLK, Presidents', Good Friday
    rows = [{"session_date": d.isoformat(), "open": 10 + i * 0.01, "high": 10.2 + i * 0.01, "low": 9.8 + i * 0.01,
             "close": 10 + i * 0.01, "volume": 1000} for i, d in enumerate(days)]
    m = _bar_metrics(rows, cal, (days[0], days[-1]))
    assert m["max_missing_sessions"] == 0 and m["coverage"] == 1.0
    holes = rows[:50] + rows[51:]                                     # one real missing session
    assert _bar_metrics(holes, cal, (days[0], days[-1]))["max_missing_sessions"] == 1
    crypto = [{"session_date": (date(2026, 1, 1) + timedelta(days=i)).isoformat(), "open": 1, "high": 1.1,
               "low": 0.9, "close": 1 + (i % 3) * 0.01, "volume": 5} for i in range(200)]
    assert _bar_metrics(crypto, calendar_for("crypto", "HYPERLIQUID"))["max_missing_sessions"] == 0
    del crypto[100]
    assert _bar_metrics(crypto, calendar_for("crypto", "HYPERLIQUID"))["max_missing_sessions"] == 1


def test_discovery_never_preempts_an_owner_decision(conn):
    res = allocation.resolve_entries(["SPACEX"], catalogue(), names)
    allocation.store(conn, res, NOW)
    assert any(c.get("coin") == "xyz:SPCX" for c in allocation.rows(conn)[0]["candidates"])

    class Prov:
        def catalogue(self, refresh=False):
            return catalogue()

    out = selection.run_selection(conn, Prov(), NOW, history_fetcher=lambda k, s, e: [], sleep=NOSLEEP)
    spcx = [i for i in out["items"] if i["provider_symbol"] == "xyz:SPCX"]
    assert spcx and spcx[0]["decision"] == "ineligible" and "SPACEX" in spcx[0]["reason"]
