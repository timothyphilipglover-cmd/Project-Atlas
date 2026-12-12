"""Hyperliquid adapter against recorded real responses (tests/data/hyperliquid, 2026-12-12)."""

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from market_intelligence.calendars import calendar_for
from market_intelligence.data.ingest import ingest, route_assets
from market_intelligence.data.quotes import latest_quotes, quote_state, refresh_quotes
from market_intelligence.providers import provider_for
from market_intelligence.providers.base import ProviderError, TransientProviderError
from market_intelligence.providers.hyperliquid import HyperliquidProvider, dex_for_venue, venue_for_dex
from market_intelligence.registry import AssetKey, AssetSpec

DATA = Path(__file__).parent / "data" / "hyperliquid"
# Recorded at about 08:10 UTC on 2026-12-12: the 2026-12-12 candle was still in progress.
CAPTURED = datetime(2026, 12, 12, 8, 10, tzinfo=timezone.utc)
BTC = AssetKey.parse("crypto", "HYPERLIQUID", "BTC", "USDC")
NVDA = AssetKey.parse("crypto", "HLXYZ", "NVDA", "USDC")


def load(name):
    return json.loads((DATA / name).read_text())


class Recorded:
    """Replays recorded responses; any unexpected request fails the test."""

    def __init__(self):
        self.calls = []

    def __call__(self, body):
        self.calls.append(body)
        t = body["type"]
        if t == "perpDexs":
            return load("perpDexs.json")
        if t == "metaAndAssetCtxs":
            return load(f"meta_{body.get('dex') or 'main'}.json")
        if t == "candleSnapshot":
            coin = body["req"]["coin"].replace(":", "_")
            return load(f"candles_{coin}.json")
        raise AssertionError(f"unexpected request {body}")


@pytest.fixture
def hl():
    return HyperliquidProvider(transport=Recorded(), now=lambda: CAPTURED)


class FixedClock:
    def __init__(self, at):
        self.at = at

    def now(self):
        return self.at


def test_venue_mapping():
    assert venue_for_dex("") == "HYPERLIQUID" and venue_for_dex("xyz") == "HLXYZ"
    assert dex_for_venue("HYPERLIQUID") == "" and dex_for_venue("HLXYZ") == "xyz"
    assert dex_for_venue("COINBASE") is None and dex_for_venue("HLSPOT") is None


def test_catalogue_covers_main_and_hip3_dexes(hl):
    cat = {m.coin: m for m in hl.catalogue()}
    assert {"BTC", "kPEPE", "xyz:NVDA", "xyz:ANT", "io:MU", "vntl:SPACEX"} <= set(cat)
    assert cat["vntl:SPACEX"].delisted is True and cat["xyz:ANT"].delisted is False
    assert cat["xyz:NVDA"].asset_id == "crypto:HLXYZ:NVDA:USDC"
    assert cat["kPEPE"].symbol == "KPEPE" and cat["BTC"].mark_px > 0
    assert hl.coin_for(AssetKey.parse("crypto", "HYPERLIQUID", "KPEPE", "USDC")) == "kPEPE"  # case restored


def test_history_drops_in_progress_day_and_validates(hl):
    rows = hl.history(BTC, date(2026, 11, 30), date(2026, 12, 12))
    days = [r["session_date"] for r in rows]
    assert days[0] == "2026-11-30" and days[-1] == "2026-12-11"  # 12th still in progress
    assert all(r["currency"] == "USDC" and r["adjustment"] == "none" for r in rows)
    assert rows[0]["close"] == "59587.0"  # recorded value, passed through untouched


def test_supports_only_hyperliquid_usdc_ids(hl):
    assert hl.supports(BTC) and hl.supports(NVDA)
    assert not hl.supports(AssetKey.parse("crypto", "COINBASE", "BTC", "USD"))
    assert not hl.supports(AssetKey.parse("stock", "XNAS", "NVDA", "USD"))
    with pytest.raises(ProviderError):
        hl.coin_for(AssetKey.parse("crypto", "HLXYZ", "NOPE", "USDC"))


def test_ingest_from_recorded_candles(repo, conn, hl):
    repo.add(AssetSpec("crypto", "HYPERLIQUID", "BTC", "USDC", instrument_type="crypto_perp"), approve=True)
    repo.add(AssetSpec("crypto", "HLXYZ", "NVDA", "USDC", instrument_type="equity_perp"), approve=True)
    rep = ingest(conn, hl, [BTC, NVDA], FixedClock(CAPTURED), start=date(2026, 11, 30), sleep=lambda s: None)
    assert rep.status == "ok", rep.errors
    # BTC: 12 UTC days (Nov 30 - Dec 11). NVDA: the weekend of Dec 5-6 is priced by trade.xyz's
    # internal oracle, so only the 10 weekdays are stored.
    assert rep.inserted == 22 and rep.rejected == 0
    row = conn.execute("SELECT data_status, is_synthetic, observed_at FROM observations WHERE asset_id=?"
                       " ORDER BY session_date DESC LIMIT 1", (BTC.asset_id,)).fetchone()
    assert tuple(row) == ("live", 0, "2026-12-12T00:00:00+00:00")  # complete at the UTC midnight close
    nvda_days = [date.fromisoformat(d) for (d,) in conn.execute(
        "SELECT session_date FROM observations WHERE asset_id=? ORDER BY session_date", (NVDA.asset_id,))]
    assert len(nvda_days) == 10 and all(d.weekday() < 5 for d in nvda_days)
    assert calendar_for("crypto", "HYPERLIQUID").code == "CRYPTO24x7"
    xyz = calendar_for("crypto", "HLXYZ")
    assert xyz.code == "HLXYZ" and xyz.add_sessions(date(2026, 12, 11), 1) == date(2026, 12, 14)
    assert not xyz.is_session(date(2026, 12, 25))  # NYSE holiday: internal pricing
    assert xyz.session_close_utc(date(2026, 12, 11)).isoformat() == "2026-12-12T00:00:00+00:00"


def test_routing_never_serves_synthetic_data_to_real_assets(repo, conn):
    repo.add(AssetSpec("crypto", "HYPERLIQUID", "BTC", "USDC"), approve=True)
    repo.add(AssetSpec("crypto", "COINBASE", "ETH", "USD", source="fixture"), approve=True)
    repo.add(AssetSpec("stock", "XNAS", "AAPL", "USD"), approve=True)
    keys = [BTC, AssetKey.parse("crypto", "COINBASE", "ETH", "USD"), AssetKey.parse("stock", "XNAS", "AAPL", "USD")]
    groups, unrouted = route_assets(conn, keys, ("hyperliquid", "fixture"))
    assert {p.name: [k.symbol for k in ks] for p, ks in groups} == {"hyperliquid": ["BTC"], "fixture": ["ETH"]}
    assert unrouted == ["stock:XNAS:AAPL:USD"]  # real stock with no real provider: unavailable, not synthetic
    assert provider_for(keys[2], "user", ("fixture",)) is None


def test_transient_errors_propagate_for_retry():
    def down(body):
        raise TransientProviderError("HTTP 503")

    hl = HyperliquidProvider(transport=down, now=lambda: CAPTURED)
    with pytest.raises(TransientProviderError):
        hl.catalogue()


def test_quotes_are_stored_with_their_own_freshness(repo, conn, hl):
    repo.add(AssetSpec("crypto", "HLXYZ", "NVDA", "USDC"), approve=True)
    n = refresh_quotes(conn, ("hyperliquid",), {"hyperliquid": hl}, CAPTURED)
    assert n == 1
    q = latest_quotes(conn, CAPTURED)[NVDA.asset_id]
    assert q["provider"] == "hyperliquid" and q["kind"] == "mark" and q["price"] > 0 and q["state"] == "live"
    from datetime import timedelta
    assert quote_state(q["observed_at"], CAPTURED + timedelta(hours=1)) == "delayed"
    assert quote_state(q["observed_at"], CAPTURED + timedelta(days=1)) == "stale"
    assert quote_state(None, CAPTURED) == "unavailable"


def test_user_fills_validates_address(hl):
    with pytest.raises(ProviderError):
        hl.user_fills("not-an-address", CAPTURED, CAPTURED)


def test_tradexyz_horizons_count_sessions_not_24h_periods():
    from market_intelligence.forecasts.conventions import horizon_unit

    assert horizon_unit("crypto", "HLXYZ") == "session"       # weekday sessions, like the underlying stock
    assert horizon_unit("crypto", "HYPERLIQUID") == "24h"
    assert horizon_unit("stock", "XNAS") == "session"
    assert horizon_unit("crypto") == "24h"
