"""Dataset manifest: what is stored, where it came from, and whether it may support a claim.

One entry per stored series (asset, provider). Nothing here is fetched or inferred: every
field is read from stored observations, ingest-run provenance, correction records and the
user's corporate-action records. The manifest `digest` identifies the CONTENT of the data
(prices and their raw hashes, adjustment basis, status, corrections, declared actions); it
deliberately ignores ingestion times, row and run ids, file names and `generated_at`, so the
same file imported into two separate databases at different times gives the same digest and
one changed price gives a different one.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta

from ..calendars import CalendarUnknown, calendar_for
from ..clock import parse_utc, utc_iso
from ..registry import AssetKey
from .corporate_actions import coverage as action_coverage
from .corporate_actions import covers, effective_actions
from .store import series_basis

MANIFEST_VERSION = "dm-1"
POINT_IN_TIME_WINDOW = timedelta(hours=36)
STATUSES = ("synthetic", "historical", "delayed", "live")


def _digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def series_pairs(conn: sqlite3.Connection, asset_ids: list[str] | None = None) -> list[tuple[str, str]]:
    """Every distinct (asset_id, provider) with stored observations, sorted."""
    pairs = [(r[0], r[1]) for r in conn.execute(
        "SELECT DISTINCT asset_id, provider FROM observations WHERE interval='1d'")]
    if asset_ids is not None:
        keep = set(asset_ids)
        pairs = [p for p in pairs if p[0] in keep]
    return sorted(pairs)


def _universe(conn: sqlite3.Connection, asset_ids: list[str] | None) -> set[str]:
    found = {r[0] for r in conn.execute("SELECT asset_id FROM assets WHERE status='active'")}
    found |= {r[0] for r in conn.execute("SELECT DISTINCT asset_id FROM observations")}
    return found if asset_ids is None else found & set(asset_ids)


def _calendar_counts(cal, first: date, last: date, have: set[date]) -> tuple[int, int, int]:
    """(expected confirmed sessions, missing, unverified days); never raises."""
    try:
        expected = cal.sessions(first, last)
        unknown = len(cal.unknown_days(first, last))
    except CalendarUnknown:
        return 0, 0, 0
    return len(expected), sum(1 for d in expected if d not in have), unknown


def _run_info(conn: sqlite3.Connection, run_ids: list[int]) -> list[dict]:
    out = []
    for rid in run_ids:
        row = conn.execute("SELECT id, provenance FROM ingest_runs WHERE id=?", (rid,)).fetchone()
        if row is None:
            continue
        try:
            prov = json.loads(row["provenance"] or "{}")
        except (TypeError, ValueError):
            prov = {}
        out.append({"id": rid, "prov": prov if isinstance(prov, dict) else {}})
    return out


def _series_entry(conn: sqlite3.Connection, asset_id: str, provider: str) -> dict:
    rows = conn.execute("SELECT * FROM observations WHERE asset_id=? AND provider=? AND interval='1d'"
                        " ORDER BY session_date", (asset_id, provider)).fetchall()
    key = AssetKey.from_id(asset_id)
    cal = calendar_for(key.asset_class, key.venue)
    stock = key.asset_class == "stock"
    basis = series_basis(conn, asset_id, provider)
    statuses = sorted({r["data_status"] for r in rows})
    synthetic = any(r["is_synthetic"] for r in rows)
    status = statuses[0] if len(statuses) == 1 else "mixed"
    first, last = date.fromisoformat(rows[0]["session_date"]), date.fromisoformat(rows[-1]["session_date"])
    have = {date.fromisoformat(r["session_date"]) for r in rows}
    expected, missing, unverified = _calendar_counts(cal, first, last, have)

    runs = _run_info(conn, sorted({r["ingest_run_id"] for r in rows if r["ingest_run_id"] is not None}))
    files: dict[str, dict] = {}
    for run in runs:
        p = run["prov"]
        if p.get("sha256") and p["sha256"] not in files:
            files[p["sha256"]] = {k: p.get(k) for k in ("file", "sha256", "bytes", "rows", "first", "last",
                                                         "exported_on", "adjustment")}
    source_files = [files[s] for s in sorted(files)]
    sources = sorted({str(run["prov"]["source"]) for run in runs if run["prov"].get("source")})
    source = "; ".join(sources) if provider == "manual" and sources else provider
    cal_versions = sorted({str(run["prov"]["calendar_version"]) for run in runs
                           if run["prov"].get("calendar_version")})

    flags = Counter(f for r in rows for f in (r["quality_flags"] or "").split(",") if f)
    corr = [(r["session_date"], r["raw_hash"]) for r in conn.execute(
        "SELECT session_date, raw_hash FROM observation_corrections WHERE asset_id=? AND provider=?",
        (asset_id, provider))]
    corr.sort()

    actions, windows, acts_info = [], [], None
    if stock:
        actions = effective_actions(conn, asset_id)
        windows = action_coverage(conn, asset_id)
        acts_info = {
            "recorded": len(actions),
            "unknown_factor": sum(1 for a in actions if a.affects_price and not a.factor_known),
            "coverage": [[a.isoformat(), b.isoformat()] for a, b in windows],
            "covers_series": covers(conn, asset_id, first, last),
        }

    # Point in time: was each bar stored soon after its close?
    late = 0
    for r in rows:
        if parse_utc(r["ingested_at"]) - parse_utc(r["observed_at"]) > POINT_IN_TIME_WINDOW:
            late += 1
    if synthetic:
        pit = {"suitable": False, "reason": "synthetic data"}
    elif late == 0:
        pit = {"suitable": True, "reason": "every bar was stored within 36h of its close; first-received "
                                           "values are kept and later revisions are recorded separately"}
    else:
        pit = {"suitable": False, "reason": f"{late} of {len(rows)} bars were loaded after the fact "
                                            "(backfilled); their publication and revision history is "
                                            "unknown, so this series cannot support point-in-time claims"}

    blockers: list[str] = []
    if synthetic:
        blockers.append("synthetic fixture data: not market prices")
    if len(statuses) > 1:
        blockers.append("mixed data status: " + ", ".join(statuses))
    if basis == "mixed":
        blockers.append("mixed adjustment basis")
    if stock and not synthetic and basis == "none" and not acts_info["covers_series"]:
        blockers.append(f"unadjusted stock prices without a declared corporate-action record covering "
                        f"{first}..{last} (mi data import-actions)")
    provider_adjusted = basis in ("split", "split_dividend")
    if stock and provider_adjusted and len(source_files) > 1:
        blockers.append(f"provider-adjusted prices assembled from {len(source_files)} exports; each may be "
                        "adjusted to a different date (re-export the full history in one file)")
    if provider_adjusted and corr:
        blockers.append(f"provider-adjusted history changed between deliveries ({len(corr)} corrections)")

    warnings: list[str] = []
    if unverified:
        warnings.append(f"{unverified} days fall outside the verified {cal.code} calendar; gaps there "
                        "are not assessed")
    if missing:
        warnings.append(f"{missing} confirmed sessions between the first and last bar have no stored bar")
    if corr and basis == "none":
        warnings.append(f"{len(corr)} later deliveries disagreed with stored bars; originals are kept and "
                        "the corrections are recorded separately")
    if acts_info and acts_info["unknown_factor"]:
        warnings.append(f"{acts_info['unknown_factor']} recorded actions have no known price factor; "
                        "derived series restart there and outcomes spanning them are void")

    content = _digest({
        "asset_id": asset_id, "provider": provider, "statuses": statuses, "adjustment": basis,
        "bars": [[r["session_date"], r["raw_hash"]] for r in rows],
        "corrections": [list(c) for c in corr],
        "source_sha256": sorted(files),
        "actions": sorted(a.raw_hash for a in actions),
        "coverage": [[a.isoformat(), b.isoformat()] for a, b in windows],
    })
    observed = [r["observed_at"] for r in rows]
    ingested = [r["ingested_at"] for r in rows]
    return {
        "asset_id": asset_id, "provider": provider,
        "identity": {"asset_class": key.asset_class, "venue": key.venue, "symbol": key.symbol,
                     "quote_currency": key.quote_currency,
                     "currency": ",".join(sorted({r["currency"] for r in rows})),
                     "units": ",".join(sorted({r["units"] for r in rows}))},
        "source": source, "data_status": status, "adjustment": basis,
        "coverage": {"first": first.isoformat(), "last": last.isoformat(), "bars": len(rows),
                     "expected_sessions": expected, "missing_sessions": missing,
                     "unverified_days": unverified},
        "observed_at": {"first": min(observed), "last": max(observed)},
        "ingested_at": {"first": min(ingested), "last": max(ingested)},
        "source_files": source_files, "runs": [r["id"] for r in runs],
        "calendar": cal.code, "calendar_versions": cal_versions,
        "quality_flags": dict(sorted(flags.items())), "corrections": len(corr),
        "corporate_actions": acts_info, "point_in_time": pit,
        "eligibility": {"validated_evaluation": not blockers, "blockers": blockers},
        "warnings": warnings, "content_digest": content,
    }


def build_manifest(conn: sqlite3.Connection, now: datetime, asset_ids: list[str] | None = None,
                   series: list[tuple[str, str]] | None = None) -> dict:
    from ..calendars import calendar_version

    universe = _universe(conn, asset_ids)
    pairs = [p for p in series_pairs(conn, asset_ids) if p[0] in universe]
    if series is not None:
        wanted = {(a, p) for a, p in series}
        pairs = [p for p in pairs if p in wanted]
    entries = [_series_entry(conn, a, p) for a, p in pairs]
    have = {r[0] for r in conn.execute("SELECT DISTINCT asset_id FROM observations")}
    unavailable = sorted(a for a in universe if a not in have)
    summary = {s: sum(1 for e in entries if e["data_status"] == s) for s in STATUSES}
    summary["unavailable"] = len(unavailable)
    mixed = sum(1 for e in entries if e["data_status"] == "mixed")
    if mixed:
        summary["mixed"] = mixed
    return {
        "manifest_version": MANIFEST_VERSION, "generated_at": utc_iso(now),
        "calendar_version": calendar_version(),
        "digest": _digest([MANIFEST_VERSION, sorted(e["content_digest"] for e in entries), unavailable]),
        "summary": summary, "series": entries,
        "unavailable": [{"asset_id": a, "reason": "no stored observations"} for a in unavailable],
    }
