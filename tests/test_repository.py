import pytest

from market_intelligence.db import connect, migrate_database
from market_intelligence.errors import (
    ApprovalRequired,
    AssetNotFound,
    DuplicateAssetError,
    InvalidAssetError,
    WatchlistLimitError,
)
from market_intelligence.registry import AssetKey, AssetRepository, AssetSpec


def spec(cls="stock", venue="XNAS", symbol="AAPL", quote="USD", **kw):
    return AssetSpec(asset_class=cls, venue=venue, symbol=symbol, quote_currency=quote, **kw)


def crypto(i):
    return spec("crypto", "COINBASE", f"T{i:03d}", "USD")


# --- identifiers -------------------------------------------------------------

def test_asset_key_normalises_case_and_whitespace():
    key = AssetKey.parse(" Stock ", "xnas", " aapl", "usd")
    assert key.asset_id == "stock:XNAS:AAPL:USD"
    assert AssetKey.from_id("stock:xnas:aapl:usd") == key


@pytest.mark.parametrize(
    "args, field",
    [
        (("bond", "XNAS", "AAPL", "USD"), "asset_class"),
        (("stock", "XNAS", "", "USD"), "symbol"),
        (("stock", "XNAS", "   ", "USD"), "symbol"),
        (("stock", "XNAS", "AAPL;DROP", "USD"), "symbol"),
        (("stock", "XNAS", "AA PL", "USD"), "symbol"),
        (("stock", "XNAS", "TOOLONGSYMBOL", "USD"), "symbol"),
        (("stock", "XNAS", ".AAPL", "USD"), "symbol"),
        (("crypto", "COINBASE", "BTC-USD", "USD"), "symbol"),
        (("crypto", "COINBASE", "B", "USD"), "symbol"),
        (("stock", "X", "AAPL", "USD"), "venue"),
        (("stock", "XN:AS", "AAPL", "USD"), "venue"),
        (("stock", "XNAS", "AAPL", "US"), "quote_currency"),
        (("stock", "XNAS", "AAPL", "USDT"), "quote_currency"),  # stocks: ISO-4217 only
        (("crypto", "COINBASE", "BTC", "USDTXX"), "quote_currency"),
        (("stock", "XNAS", "AAPL", "U5D"), "quote_currency"),
    ],
)
def test_invalid_symbols_rejected_with_field(args, field):
    with pytest.raises(InvalidAssetError) as exc:
        AssetKey.parse(*args)
    assert exc.value.field == field


@pytest.mark.parametrize(
    "args",
    [
        ("stock", "XNYS", "BRK.B", "USD"),
        ("stock", "XTKS", "7203", "JPY"),
        ("stock", "XNYS", "BF-B", "USD"),
        ("crypto", "BINANCE", "BTC", "USDT"),
        ("crypto", "COINBASE", "ETH", "USDC"),
    ],
)
def test_valid_real_world_shapes_accepted(args):
    AssetKey.parse(*args)


def test_malformed_asset_id_rejected():
    with pytest.raises(InvalidAssetError):
        AssetKey.from_id("stock:XNAS:AAPL")


def test_invalid_name_rejected(repo):
    with pytest.raises(InvalidAssetError) as exc:
        repo.add(spec(name="bad\x00name"), approve=True)
    assert exc.value.field == "name"


# --- approval ----------------------------------------------------------------

@pytest.mark.parametrize("approve", [False, None, "yes", 1])
def test_add_requires_explicit_approval(repo, approve):
    with pytest.raises(ApprovalRequired):
        repo.add(spec(), approve=approve)
    assert repo.count_active() == 0
    assert repo.list(include_removed=True) == []


# --- persistence -------------------------------------------------------------

def test_persistence_across_reconnect(db_path):
    c1 = connect(db_path)
    migrate_database(c1)
    AssetRepository(c1).add(spec(name="Apple Inc."), approve=True)
    c1.close()

    c2 = connect(db_path)
    migrate_database(c2)
    assets = AssetRepository(c2).list()
    assert [a.asset_id for a in assets] == ["stock:XNAS:AAPL:USD"]
    assert assets[0].name == "Apple Inc."
    assert assets[0].status == "active"


def test_add_records_audit_event(repo, conn):
    repo.add(spec(), approve=True)
    events = conn.execute("SELECT event FROM asset_events").fetchall()
    assert [e["event"] for e in events] == ["added"]


# --- duplicates --------------------------------------------------------------

def test_duplicate_active_add_rejected(repo):
    repo.add(spec(), approve=True)
    with pytest.raises(DuplicateAssetError):
        repo.add(spec(symbol="aapl"), approve=True)
    assert repo.count_active() == 1


def test_same_symbol_different_quote_or_venue_is_distinct(repo):
    repo.add(spec("crypto", "COINBASE", "BTC", "USD"), approve=True)
    repo.add(spec("crypto", "COINBASE", "BTC", "USDC"), approve=True)
    repo.add(spec("crypto", "BINANCE", "BTC", "USDT"), approve=True)
    assert repo.count_active() == 3


def test_provider_symbol_cannot_map_two_assets(repo):
    repo.add(spec(provider_symbols={"fixture": "AAPL.US"}), approve=True)
    with pytest.raises(DuplicateAssetError, match="fixture"):
        repo.add(spec(symbol="MSFT", provider_symbols={"fixture": "AAPL.US"}), approve=True)
    assert repo.count_active() == 1  # rolled back


# --- remove / reactivate ------------------------------------------------------

def test_remove_then_readd_reactivates_same_id(repo, conn):
    first = repo.add(spec(), approve=True).asset
    removed = repo.remove("stock:xnas:aapl:usd")
    assert removed.status == "removed" and removed.removed_at
    assert repo.count_active() == 0
    result = repo.add(spec(), approve=True)
    assert result.action == "reactivated"
    assert result.asset.asset_id == first.asset_id
    assert result.asset.removed_at is None
    events = [e["event"] for e in conn.execute("SELECT event FROM asset_events ORDER BY id")]
    assert events == ["added", "removed", "reactivated"]


def test_remove_unknown_or_removed_raises(repo):
    with pytest.raises(AssetNotFound):
        repo.remove("stock:XNAS:NOPE:USD")
    repo.add(spec(), approve=True)
    repo.remove("stock:XNAS:AAPL:USD")
    with pytest.raises(AssetNotFound):
        repo.remove("stock:XNAS:AAPL:USD")


def test_list_filters(repo):
    repo.add(spec(), approve=True)
    repo.add(spec("crypto", "COINBASE", "BTC", "USD"), approve=True)
    repo.add(spec(symbol="MSFT"), approve=True)
    repo.remove("stock:XNAS:MSFT:USD")
    assert [a.symbol for a in repo.list(asset_class="crypto")] == ["BTC"]
    assert [a.symbol for a in repo.list(asset_class="stock")] == ["AAPL"]
    assert len(repo.list(include_removed=True)) == 3


# --- watchlist limit ----------------------------------------------------------

def test_watchlist_limit(repo):
    for i in range(50):
        repo.add(crypto(i), approve=True)
    assert repo.count_active() == 50
    with pytest.raises(WatchlistLimitError):
        repo.add(spec(), approve=True)
    assert repo.count_active() == 50


def test_limit_counts_stocks_and_crypto_combined(repo):
    for i in range(25):
        repo.add(crypto(i), approve=True)
        repo.add(spec(symbol=f"S{i:03d}"), approve=True)
    with pytest.raises(WatchlistLimitError):
        repo.add(spec(symbol="EXTRA"), approve=True)


def test_removed_assets_do_not_count_toward_limit(repo):
    for i in range(50):
        repo.add(crypto(i), approve=True)
    repo.remove(crypto(0).key.asset_id)
    repo.add(spec(), approve=True)  # slot freed
    assert repo.count_active() == 50


def test_reactivation_blocked_at_limit(repo):
    for i in range(50):
        repo.add(crypto(i), approve=True)
    repo.remove(crypto(0).key.asset_id)
    repo.add(spec(), approve=True)  # back to 50
    with pytest.raises(WatchlistLimitError):
        repo.add(crypto(0), approve=True)
    assert repo.get(crypto(0).key.asset_id).status == "removed"


def test_configured_lower_limit(conn):
    repo = AssetRepository(conn, max_assets=2)
    repo.add(crypto(0), approve=True)
    repo.add(crypto(1), approve=True)
    with pytest.raises(WatchlistLimitError):
        repo.add(crypto(2), approve=True)


def test_limit_cannot_be_configured_above_50(conn):
    with pytest.raises(ValueError):
        AssetRepository(conn, max_assets=51)


def test_add_many_is_all_or_nothing(repo):
    for i in range(45):
        repo.add(crypto(i), approve=True)
    batch = [spec(symbol=f"B{i}") for i in range(6)]
    with pytest.raises(WatchlistLimitError):
        repo.add_many(batch, approve=True)
    assert repo.count_active() == 45


def test_add_many_skips_existing_active(repo):
    repo.add(spec(), approve=True)
    results = repo.add_many([spec(), spec(symbol="MSFT")], approve=True)
    assert [r.action for r in results] == ["unchanged", "added"]


def test_add_many_requires_approval(repo):
    with pytest.raises(ApprovalRequired):
        repo.add_many([spec()], approve=False)
    assert repo.count_active() == 0
