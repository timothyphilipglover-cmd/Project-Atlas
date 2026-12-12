import json
import sqlite3
from datetime import date, datetime, timezone

import pytest

from market_intelligence.calendars import calendar_for
from market_intelligence.clock import FixedClock
from market_intelligence.data.ingest import ingest
from market_intelligence.data.store import assess_freshness, load_series
from market_intelligence.data.validation import validate_rows
from market_intelligence.errors import WatchlistLimitError
from market_intelligence.providers import FixtureProvider, LegendProvider, ProviderUnavailable
from market_intelligence.providers.base import ProviderInfo, TransientProviderError
from market_intelligence.providers.manual_csv import ManualCsvProvider
from market_intelligence.providers.reliability import RateLimiter, with_retries
from market_intelligence.registry import AssetKey, AssetSpec

NOW = datetime(2025, 6, 30, 23, 0, tzinfo=timezone.utc)  # after US close on Mon 2025-06-30
AAPL = AssetKey.parse("stock", "XNAS", "AAPL", "USD")
BTC = AssetKey.parse("crypto", "COINBASE", "BTC", "USD")
INFO = ProviderInfo("test", "active", "historical", False, "test")


def add(repo, key, group="personal"):
    repo.add(AssetSpec(key.asset_class, key.venue, key.symbol, key.quote_currency, watch_group=group),
             approve=True)


def row(d, o=10, h=11, lo=9, c=10.5, v=100, **kw):
    return {"session_date": d, "open": o, "high": h, "low": lo, "close": c, "volume": v, **kw}


# --- validation ---------------------------------------------------------------

def validate(rows, key=AAPL, prev=None):
    return validate_rows(key, rows, INFO, calendar_for(key.asset_class, key.venue), NOW, prev)


@pytest.mark.parametrize(
    "bad, reason",
    [
        (row("2025-06-27", c=None), "missing"),
        (row("2025-06-27", c="abc"), "not numeric"),
        (row("2025-06-27", c=float("nan")), "not finite"),
        (row("2025-06-27", o=-1), "non-positive"),
        (row("2025-06-27", v=-1), "negative volume"),
        (row("2025-06-27", h=8), "inconsistent OHLC"),
        (row("2025-06-27", currency="EUR"), "currency"),
        (row("2025-06-27", adjustment="magic"), "adjustment"),
        (row("2025-06-28"), "not a XNAS trading session"),  # Saturday
        (row("2025-07-04"), "not a XNAS trading session"),  # holiday
        (row("2025-07-01"), "not complete"),  # session after NOW
        (row("27/06/2025"), "invalid session_date"),
        ("not a dict", "not a record"),
    ],
)
def test_malformed_rows_rejected_with_reason(bad, reason):
    res = validate([bad])
    assert res.bars == []
    assert reason in res.rejections[0][1]


def test_exact_duplicates_collapse_conflicts_rejected():
    res = validate([row("2025-06-26"), row("2025-06-26"), row("2025-06-27"), row("2025-06-27", c=10.9)])
    assert [b.session_date for b in res.bars] == [date(2025, 6, 26)]
    assert res.batch_duplicates == 1
    assert sum("conflicting" in r[1] for r in res.rejections) == 2


def test_outlier_flagged_not_removed():
    res = validate([row("2025-06-27", o=10, h=30, lo=10, c=25)], prev=10)
    assert res.bars[0].quality_flags == ("outlier_return",)


def test_timestamps_normalised_to_utc_close():
    bar = validate([row("2025-06-27")]).bars[0]
    assert bar.observed_at == datetime(2025, 6, 27, 20, 0, tzinfo=timezone.utc)
    assert bar.observed_at.tzinfo == timezone.utc


# --- ingestion ----------------------------------------------------------------

def test_fixture_ingest_to_storage_smoke(repo, conn):
    add(repo, AAPL)
    add(repo, BTC)
    report = ingest(conn, FixtureProvider(), [AAPL, BTC], FixedClock(NOW))
    assert report.status == "ok" and report.inserted > 600 and report.rejected == 0
    bars = load_series(conn, AAPL.asset_id, "fixture")
    assert bars[0].session_date >= date(2024, 1, 2)
    assert all(b.is_synthetic and b.data_status == "synthetic" for b in bars)
    assert bars[-1].session_date == date(2025, 6, 30)
    assert all(calendar_for("stock", "XNAS").is_session(b.session_date) for b in bars)
    crypto = load_series(conn, BTC.asset_id, "fixture")
    assert crypto[-1].session_date == date(2025, 6, 29)  # 2025-06-30 UTC day not complete at 23:00
    runs = conn.execute("SELECT status FROM ingest_runs").fetchall()
    assert [r[0] for r in runs] == ["ok"]


def test_fixture_is_deterministic(tmp_path):
    a = FixtureProvider().history(AAPL, date(2024, 1, 2), date(2024, 3, 1))
    b = FixtureProvider().history(AAPL, date(2024, 2, 1), date(2025, 1, 1))
    overlap = {r["session_date"]: r for r in a}
    assert all(overlap[r["session_date"]] == r for r in b if r["session_date"] in overlap)


def test_incremental_ingest_and_idempotence(repo, conn):
    add(repo, AAPL)
    first = ingest(conn, FixtureProvider(), [AAPL], FixedClock(datetime(2025, 3, 3, 23, tzinfo=timezone.utc)))
    again = ingest(conn, FixtureProvider(), [AAPL], FixedClock(datetime(2025, 3, 3, 23, tzinfo=timezone.utc)))
    assert again.received == 0 and again.inserted == 0  # checkpoint: nothing new
    later = ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW))
    assert 0 < later.inserted < first.inserted
    forced = ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW), start=date(2024, 1, 2))
    assert forced.inserted == 0 and forced.duplicates > 0
    count = conn.execute("SELECT count(*), count(DISTINCT session_date) FROM observations").fetchone()
    assert count[0] == count[1]  # no duplicate records


def test_faulty_provider_rows_rejected_and_logged(repo, conn):
    add(repo, AAPL)
    report = ingest(conn, FixtureProvider(faults=True), [AAPL], FixedClock(NOW))
    assert report.rejected >= 6
    reasons = {r[0] for r in conn.execute("SELECT reason FROM ingest_rejections")}
    assert any("conflicting" in r for r in reasons)
    assert any("inconsistent OHLC" in r for r in reasons)
    assert any("negative volume" in r for r in reasons)
    assert any("not complete" in r for r in reasons)


def test_conflict_with_stored_observation_preserves_original(repo, conn, tmp_path):
    add(repo, AAPL)
    f1 = tmp_path / "a.csv"
    f1.write_text("date,open,high,low,close,volume\n2025-06-27,10,11,9,10.5,100\n")
    ingest(conn, ManualCsvProvider(f1, AAPL, "test"), [AAPL], FixedClock(NOW), start=date(2025, 1, 1))
    f2 = tmp_path / "b.csv"
    f2.write_text("date,open,high,low,close,volume\n2025-06-27,10,11,9,10.9,100\n")
    report = ingest(conn, ManualCsvProvider(f2, AAPL, "test"), [AAPL], FixedClock(NOW), start=date(2025, 1, 1))
    # A late correction is kept as an explicit record; the stored original still wins.
    assert (report.rejected, report.corrected) == (0, 1)
    assert conn.execute("SELECT close FROM observations").fetchone()[0] == 10.5
    assert conn.execute("SELECT close FROM observation_corrections").fetchone()[0] == 10.9


def test_observations_append_only(repo, conn):
    add(repo, AAPL)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW), start=date(2025, 6, 1))
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE observations SET close = 1")


def test_gaps_reported_never_filled(repo, conn, tmp_path):
    add(repo, AAPL)
    f = tmp_path / "gap.csv"
    f.write_text("date,open,high,low,close,volume\n"
                 "2025-06-25,10,11,9,10,1\n2025-06-27,10,11,9,10,1\n2025-06-30,10,11,9,10,1\n")
    ingest(conn, ManualCsvProvider(f, AAPL, "test"), [AAPL], FixedClock(NOW), start=date(2025, 1, 1))
    fr = assess_freshness(conn, AAPL, NOW, ("manual",))
    assert fr.state == "incomplete"
    assert date(2025, 6, 26) in fr.missing_recent
    assert conn.execute("SELECT count(*) FROM observations").fetchone()[0] == 3


def test_stale_and_unavailable_states(repo, conn):
    add(repo, AAPL)
    assert assess_freshness(conn, AAPL, NOW).state == "unavailable"
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(datetime(2025, 6, 2, 23, tzinfo=timezone.utc)),
           start=date(2025, 5, 1))
    stale = assess_freshness(conn, AAPL, NOW)
    assert stale.state == "stale" and stale.sessions_behind > 1
    assert stale.data_status == "synthetic"


def test_as_of_guard_excludes_later_bars(repo, conn):
    add(repo, AAPL)
    ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW), start=date(2025, 6, 1))
    cutoff = datetime(2025, 6, 20, 20, 0, tzinfo=timezone.utc)
    assert load_series(conn, AAPL.asset_id, "fixture", cutoff)[-1].session_date == date(2025, 6, 20)
    early = datetime(2025, 6, 20, 19, 59, tzinfo=timezone.utc)
    assert load_series(conn, AAPL.asset_id, "fixture", early)[-1].session_date == date(2025, 6, 18)


# --- provider failures --------------------------------------------------------

def test_inactive_legend_does_not_block_others(repo, conn):
    add(repo, AAPL)
    report = ingest(conn, LegendProvider(), [AAPL], FixedClock(NOW))
    assert report.status == "failed"
    state = conn.execute("SELECT status FROM provider_state WHERE provider='legend'").fetchone()
    assert state[0] == "unverified"
    with pytest.raises(ProviderUnavailable):
        LegendProvider().history(AAPL, date(2025, 1, 1), date(2025, 1, 2))
    assert ingest(conn, FixtureProvider(), [AAPL], FixedClock(NOW)).status == "ok"


class Flaky(FixtureProvider):
    def __init__(self, failures):
        super().__init__()
        self.failures = failures

    def history(self, key, start, end):
        if self.failures > 0:
            self.failures -= 1
            raise TransientProviderError("timeout")
        return super().history(key, start, end)


def test_transient_failure_retried_with_backoff(repo, conn):
    add(repo, AAPL)
    sleeps = []
    report = ingest(conn, Flaky(2), [AAPL], FixedClock(NOW), attempts=3, base_delay=1, sleep=sleeps.append)
    assert report.status == "ok"
    assert sleeps == [1, 2]


def test_retries_are_bounded_and_failure_recorded(repo, conn):
    add(repo, AAPL)
    add(repo, BTC)
    report = ingest(conn, Flaky(99), [AAPL, BTC], FixedClock(NOW), attempts=3, base_delay=0, sleep=lambda s: None)
    assert report.status == "failed"
    assert set(report.errors) == {AAPL.asset_id, BTC.asset_id}
    st = conn.execute("SELECT consecutive_failures, requests_total FROM provider_state").fetchone()
    assert st[0] == 2 and st[1] == 6


def test_with_retries_does_not_retry_permanent_errors():
    calls = []

    def boom():
        calls.append(1)
        raise ValueError("permanent")

    with pytest.raises(ValueError):
        with_retries(boom, attempts=3, sleep=lambda s: None)
    assert len(calls) == 1


def test_rate_limiter_spaces_calls():
    t = [0.0]
    slept = []
    limiter = RateLimiter(2.0, monotonic=lambda: t[0], sleep=lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    limiter.wait()
    t[0] += 0.5
    limiter.wait()
    assert slept == [1.5]


# --- cap with data -------------------------------------------------------------

def test_fifty_asset_cap_with_ingest(repo, conn):
    keys = [AssetKey.parse("crypto", "COINBASE", f"T{i:03d}", "USD") for i in range(50)]
    for i, k in enumerate(keys):
        add(repo, k, "atlas" if i >= 40 else "personal")
    report = ingest(conn, FixtureProvider(), keys, FixedClock(NOW), start=date(2025, 6, 1))
    assert report.status == "ok"
    assert conn.execute("SELECT count(DISTINCT asset_id) FROM observations").fetchone()[0] == 50
    with pytest.raises(WatchlistLimitError):
        add(repo, AAPL)


def test_manual_import_records_provenance(repo, conn, tmp_path):
    add(repo, AAPL)
    f = tmp_path / "export.csv"
    f.write_text("date,open,high,low,close,volume\n2025-06-27,10,11,9,10.5,100\n")
    report = ingest(conn, ManualCsvProvider(f, AAPL, "my broker export"), [AAPL], FixedClock(NOW),
                    start=date(2025, 1, 1), provenance={"source": "my broker export", "permitted_by_user": True})
    prov = json.loads(conn.execute("SELECT provenance FROM ingest_runs WHERE id=?", (report.run_id,)).fetchone()[0])
    assert prov["permitted_by_user"] is True
    obs = conn.execute("SELECT data_status, is_synthetic FROM observations").fetchone()
    assert tuple(obs) == ("historical", 0)


def test_provider_latest_contract_matches_history(tmp_path):
    """latest() is intentionally unused (audit A7: same cost as history(), no extra
    information); this pins its contract so a future adopter can rely on it."""
    from datetime import date as _date

    from market_intelligence.providers import FixtureProvider, LegendProvider, ProviderUnavailable
    from market_intelligence.providers.manual_csv import ManualCsvProvider
    from market_intelligence.registry import AssetKey as _Key

    key = _Key.parse("stock", "XNAS", "AAPL", "USD")
    fx = FixtureProvider()
    d = _date(2025, 3, 31)
    hist = fx.history(key, _date(2025, 1, 1), d)
    assert fx.latest(key, d) == hist[-1] and hist[-1]["session_date"] <= d.isoformat()
    csv = tmp_path / "aapl.csv"
    csv.write_text("date,open,high,low,close,volume\n2025-01-02,1,2,0.5,1.5,10\n2025-01-03,1.5,2,1,1.8,12\n")
    manual = ManualCsvProvider(csv, key, "my file")
    assert manual.latest(key, _date(2025, 1, 2))["close"] == manual.history(key, _date(2025, 1, 1),
                                                                             _date(2025, 1, 2))[-1]["close"]
    assert manual.latest(key, _date(2024, 12, 31)) is None
    with pytest.raises(ProviderUnavailable):
        LegendProvider().latest(key, d)
