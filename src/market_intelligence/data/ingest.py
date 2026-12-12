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
        report.duplicates += result.batch_duplicates
        with write_transaction(conn):
            for session, reason, raw in result.rejections:
                _reject(conn, run_id, key, info.name, session, reason, raw, now)
                report.rejected += 1
            for bar in result.bars:
                outcome = _store(conn, bar, run_id, now)
                if outcome == "inserted":
                    report.inserted += 1
                elif outcome == "duplicate":
                    report.duplicates += 1
                else:
                    _reject(conn, run_id, key, info.name, bar.session_date.isoformat(),
                            "conflicts with stored observation (original preserved)",
                            {"close": bar.close, "raw_hash": bar.raw_hash}, now)
                    report.rejected += 1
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


def _store(conn, bar: Bar, run_id: int, now) -> str:
    existing = conn.execute(
        "SELECT raw_hash FROM observations WHERE asset_id=? AND provider=? AND interval='1d' AND session_date=?",
        (bar.asset_id, bar.provider, bar.session_date.isoformat()),
    ).fetchone()
    if existing:
        return "duplicate" if existing[0] == bar.raw_hash else "conflict"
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
        " rows_rejected=?, error=? WHERE id=?",
        (utc_iso(now), report.status, report.received, report.inserted, report.duplicates,
         report.rejected, json.dumps(report.errors)[:2000] if report.errors else None, report.run_id),
    )
