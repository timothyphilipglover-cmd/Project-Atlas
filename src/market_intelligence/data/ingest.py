"""Incremental, atomic ingestion from a provider into `observations`."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..calendars import calendar_for, calendar_version
from ..clock import Clock, utc_iso
from ..db.connection import write_transaction
from ..providers.base import ProviderError, ProviderUnavailable, TransientProviderError
from ..providers.reliability import RateLimiter, with_retries
from ..registry import AssetKey
from .store import series_basis
from .validation import Bar, validate_rows

log = logging.getLogger(__name__)
DEFAULT_HISTORY_START = date(2024, 1, 2)


@dataclass
class IngestReport:
    run_id: int
    provider: str
    status: str = "running"
    assets: int = 0
    received: int = 0
    inserted: int = 0
    duplicates: int = 0
    rejected: int = 0
    corrected: int = 0
    errors: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def ingest(
    conn: sqlite3.Connection,
    provider,
    keys: list[AssetKey],
    clock: Clock,
    start: date | None = None,
    end: date | None = None,
    attempts: int = 3,
    base_delay: float = 1.0,
    sleep=time.sleep,
    provenance: dict | None = None,
) -> IngestReport:
    info = provider.info()
    now = clock.now()
    run_id = conn.execute(
        "INSERT INTO ingest_runs (provider, started_at, status, assets_requested, provenance)"
        " VALUES (?,?,?,?,?)",
        (info.name, utc_iso(now), "running", len(keys),
         json.dumps({**(provenance or {}), "calendar_version": calendar_version()})),
    ).lastrowid
    report = IngestReport(run_id, info.name, assets=len(keys))
    try:
        return _ingest_all(conn, provider, info, keys, report, now, start, end, attempts, base_delay, sleep)
    except BaseException as exc:
        # Each asset's rows commit in one transaction, so an interruption leaves no partial
        # batch; the run row must not stay 'running' forever either. Counts cover only
        # batches that committed.
        report.status = "failed"
        report.errors["*"] = f"interrupted: {type(exc).__name__}: {exc}"[:500]
        try:
            _finish(conn, report, now)
        except Exception:  # pragma: no cover - the original error matters more
            log.exception("could not record interrupted ingest run %s", run_id)
        raise


def _ingest_all(conn, provider, info, keys, report, now, start, end, attempts, base_delay, sleep):
    run_id = report.run_id
    if info.state != "active":
        report.status = "failed"
        report.errors["*"] = info.note
        _provider_failed(conn, info, now, info.note)
        _finish(conn, report, now)
        return report

    limiter = RateLimiter(info.min_request_interval_s, sleep=sleep)
    any_success = False
    for key in keys:
        if not provider.supports(key):
            report.errors[key.asset_id] = "asset not supported by provider"
            continue
        cal = calendar_for(key.asset_class, key.venue)
        fetch_end = min(end or cal.last_completed_session(now), cal.last_completed_session(now))
        checkpoint = conn.execute(
            "SELECT last_session_date FROM fetch_checkpoints WHERE asset_id=? AND provider=? AND interval='1d'",
            (key.asset_id, info.name),
        ).fetchone()
        fetch_start = start or DEFAULT_HISTORY_START
        if checkpoint and start is None:
            fetch_start = date.fromisoformat(checkpoint[0]) + timedelta(days=1)
        if fetch_start > fetch_end:
            any_success = True
            continue

        def call():
            limiter.wait()
            conn.execute(
                "UPDATE provider_state SET requests_total = requests_total + 1 WHERE provider=?",
                (info.name,),
            )
            # history(), not latest(): see MarketDataProvider.latest (audit A7).
            return provider.history(key, fetch_start, fetch_end)

        _ensure_provider_row(conn, info)
        try:
            rows = with_retries(call, attempts=attempts, base_delay=base_delay, sleep=sleep,
                                on_retry=lambda n, e: log.warning("retry %s %s: %s", n, key.asset_id, e))
        except ProviderUnavailable as exc:
            report.errors[key.asset_id] = f"unavailable: {exc}"
            _provider_failed(conn, info, now, str(exc))
            break
        except (TransientProviderError, ProviderError) as exc:
            report.errors[key.asset_id] = f"{type(exc).__name__}: {exc}"
            _provider_failed(conn, info, now, str(exc))
            continue

        report.received += len(rows)
        prev = conn.execute(
            "SELECT close FROM observations WHERE asset_id=? AND provider=? AND session_date < ?"
            " ORDER BY session_date DESC LIMIT 1",
            (key.asset_id, info.name, fetch_start.isoformat()),
        ).fetchone()
        result = validate_rows(key, rows, info, cal, now, prev[0] if prev else None)
        # One adjustment basis per series: adjusted and unadjusted prices are never mixed.
        basis = series_basis(conn, key.asset_id, info.name)
        n = {"inserted": 0, "duplicate": result.batch_duplicates, "rejected": 0, "corrected": 0}
        with write_transaction(conn):
            for session, reason, raw in result.rejections:
                _reject(conn, run_id, key, info.name, session, reason, raw, now)
                n["rejected"] += 1
            for bar in result.bars:
                basis = basis or bar.adjustment
                if bar.adjustment != basis:
                    _reject(conn, run_id, key, info.name, bar.session_date.isoformat(),
                            f"adjustment {bar.adjustment!r} differs from the series basis {basis!r}: "
                            "adjusted and unadjusted prices are never mixed in one series",
                            {"close": bar.close, "adjustment": bar.adjustment}, now)
                    n["rejected"] += 1
                    continue
                n[_store(conn, bar, run_id, now)] += 1
            last = conn.execute(
                "SELECT max(session_date) FROM observations WHERE asset_id=? AND provider=?",
                (key.asset_id, info.name),
            ).fetchone()[0]
            if last:
                conn.execute(
                    "INSERT INTO fetch_checkpoints (asset_id, provider, interval, last_session_date, updated_at)"
                    " VALUES (?,?,'1d',?,?) ON CONFLICT (asset_id, provider, interval)"
                    " DO UPDATE SET last_session_date=excluded.last_session_date, updated_at=excluded.updated_at",
                    (key.asset_id, info.name, last, utc_iso(now)),
                )
        # Counted only after the commit, so an interrupted batch is never reported as stored.
        report.inserted += n["inserted"]
        report.duplicates += n["duplicate"]
        report.rejected += n["rejected"]
        report.corrected += n["corrected"]
        any_success = True

    if any_success:
        conn.execute(
            "UPDATE provider_state SET status='active', note=?, last_attempt_at=?, last_success_at=?,"
            " consecutive_failures=0 WHERE provider=?",
            (info.note, utc_iso(now), utc_iso(now), info.name),
        )
    report.status = "ok" if not report.errors and any_success else ("partial" if any_success else "failed")
    _finish(conn, report, now)
    return report


def route_assets(conn: sqlite3.Connection, keys: list[AssetKey], enabled, instances: dict | None = None):
    """Group assets by the provider that serves them (see providers.provider_for).

    Returns ([(provider, [keys])...], [asset_ids with no enabled provider]). Fixture (demo)
    assets only ever go to the fixture provider, and real assets never do.
    """
    from ..providers import provider_for

    instances = instances if instances is not None else {}
    sources = {r[0]: r[1] for r in conn.execute("SELECT asset_id, source FROM assets")}
    groups: dict[str, tuple] = {}
    unrouted = []
    for key in keys:
        prov = provider_for(key, sources.get(key.asset_id, "user"), enabled, instances)
        if prov is None:
            unrouted.append(key.asset_id)
            continue
        groups.setdefault(prov.name, (prov, []))[1].append(key)
    return [(p, ks) for p, ks in groups.values()], unrouted


def _store(conn, bar: Bar, run_id: int, now) -> str:
    """'inserted', 'duplicate' (identical re-delivery) or 'corrected': a re-delivery that
    disagrees with the stored bar is kept as an explicit correction record. The stored
    original is never overwritten, so earlier results stay reproducible."""
    existing = conn.execute(
        "SELECT id, raw_hash FROM observations WHERE asset_id=? AND provider=? AND interval='1d' AND session_date=?",
        (bar.asset_id, bar.provider, bar.session_date.isoformat()),
    ).fetchone()
    if existing:
        if existing[1] == bar.raw_hash:
            return "duplicate"
        cur = conn.execute(
            "INSERT OR IGNORE INTO observation_corrections (observation_id, asset_id, provider, session_date,"
            " open, high, low, close, volume, adjustment, raw_hash, ingest_run_id, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (existing[0], bar.asset_id, bar.provider, bar.session_date.isoformat(), bar.open, bar.high,
             bar.low, bar.close, bar.volume, bar.adjustment, bar.raw_hash, run_id, utc_iso(now)),
        )
        return "corrected" if cur.rowcount else "duplicate"
    conn.execute(
        "INSERT INTO observations (asset_id, provider, interval, session_date, period_start, observed_at,"
        " open, high, low, close, volume, currency, units, adjustment, data_status, is_synthetic,"
        " quality_flags, ingested_at, ingest_run_id, raw_hash)"
        " VALUES (?,?,'1d',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (bar.asset_id, bar.provider, bar.session_date.isoformat(), utc_iso(bar.period_start),
         utc_iso(bar.observed_at), bar.open, bar.high, bar.low, bar.close, bar.volume, bar.currency,
         bar.units, bar.adjustment, bar.data_status, int(bar.is_synthetic),
         ",".join(bar.quality_flags), utc_iso(now), run_id, bar.raw_hash),
    )
    return "inserted"


def _reject(conn, run_id, key, provider, session, reason, raw, now):
    conn.execute(
        "INSERT INTO ingest_rejections (ingest_run_id, asset_id, provider, session_date, reason, raw, created_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (run_id, key.asset_id, provider, session, reason, json.dumps(raw)[:2000], utc_iso(now)),
    )


def _ensure_provider_row(conn, info):
    conn.execute(
        "INSERT INTO provider_state (provider, status, note) VALUES (?,?,?) ON CONFLICT (provider) DO NOTHING",
        (info.name, info.state, info.note),
    )


def _provider_failed(conn, info, now, error):
    _ensure_provider_row(conn, info)
    conn.execute(
        "UPDATE provider_state SET status=?, note=?, last_attempt_at=?, last_error_at=?, last_error=?,"
        " consecutive_failures = consecutive_failures + 1 WHERE provider=?",
        (info.state if info.state != "active" else "error", info.note, utc_iso(now), utc_iso(now),
         error[:500], info.name),
    )


def _finish(conn, report: IngestReport, now):
    conn.execute(
        "UPDATE ingest_runs SET finished_at=?, status=?, rows_received=?, rows_inserted=?, rows_duplicate=?,"
        " rows_rejected=?, rows_corrected=?, error=? WHERE id=?",
        (utc_iso(now), report.status, report.received, report.inserted, report.duplicates,
         report.rejected, report.corrected, json.dumps(report.errors)[:2000] if report.errors else None,
         report.run_id),
    )
