"""Atlas-selected group: discover, rank and maintain 10 instruments beside the owner's 40.

Documented rules (RULES_VERSION). Every run stores its parameters, the eligible
candidates' score components and a reason for each decision, so the history explains
every selection, retention, replacement and rejection.

1. Universe: live (not delisted) Hyperliquid markets whose identity is usable for research
   (main-dex crypto perpetuals, and HIP-3 markets with a verified identity), excluding the
   owner's personal instruments and any other listing of the same ticker. Markets suggested
   for an owner entry that still needs a decision are reserved (ineligible) until decided.
2. Liquidity gate (from live metadata): 24h notional volume and open interest above
   configured minimums. The most liquid `max_candidates` go on to stage 3.
3. Data gate (from completed daily bars): at least `min_history` bars, no missing session
   in the last 120 bars on the instrument's own calendar (UTC days for crypto; weekday
   sessions without NYSE holidays for trade.xyz markets), under 5% zero-volume days.
   Volatility is annualised with that calendar (365 or 252 periods); data quality is the
   share of expected sessions present in the fetched window.
4. Score = weighted sum of percentile ranks within the eligible set (weights below). No
   single component can decide on its own: momentum and relative strength together weigh
   30%, so a popular or recently rising asset is not selected for that reason alone.
   Historical forecast performance is a small component and only counts with >= 60
   resolved forecasts; it is never the sole basis.
5. Turnover control: an incumbent stays unless it became ineligible, or it has been held
   at least `min_hold_days` and a challenger beats it by `replace_margin`. At most
   `max_replacements` changes per run. Fewer than 10 eligible candidates: the run reports
   the limitation; nothing is invented to fill the group.

Applying a run changes only the Atlas group (actor 'atlas-selector'); personal assets are
never touched. A run is applied automatically only if the owner has switched on
auto-management (app setting 'atlas_auto_manage'); otherwise it waits as a proposal.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from ..analysis.indicators import adx, realised_vol, roc
from ..calendars import calendar_for
from ..clock import parse_utc, utc_iso
from ..db.connection import write_transaction
from ..registry import AssetKey, AssetRepository, AssetSpec
from ..registry.repository import ATLAS_ACTOR
from .identities import identity_for

RULES_VERSION = "sel-2"  # sel-2: gaps, volatility and coverage on each instrument's own calendar
GROUP_SIZE = 10
WEIGHTS = {
    "liquidity": 0.15, "data_quality": 0.10, "relative_strength": 0.15, "momentum": 0.15,
    "trend_quality": 0.15, "volatility_fit": 0.10, "statistical_opportunity": 0.10,
    "forecast_history": 0.10,
}
RESEARCH_TYPES = ("crypto_perp", "equity_perp", "etf_perp", "index_perp", "commodity_perp")


@dataclass(frozen=True)
class SelectionParams:
    min_day_notional: float = 5_000_000.0
    min_open_interest_notional: float = 2_000_000.0
    max_candidates: int = 40
    min_history: int = 120
    min_hold_days: int = 7
    replace_margin: float = 0.15
    max_replacements: int = 2


@dataclass
class Candidate:
    asset_id: str
    coin: str
    instrument_type: str
    underlying: str
    eligible: bool = True
    reason: str = ""
    raw: dict = field(default_factory=dict)
    components: dict = field(default_factory=dict)
    score: float | None = None


def _pct_ranks(values: dict[str, float | None]) -> dict[str, float]:
    """Percentile rank in [0, 1] among non-missing values; missing -> neutral 0.5."""
    present = sorted(v for v in values.values() if v is not None)
    out = {}
    for k, v in values.items():
        if v is None or len(present) < 2:
            out[k] = 0.5
            continue
        below = sum(1 for x in present if x < v)
        equal = sum(1 for x in present if x == v)
        out[k] = (below + 0.5 * (equal - 1)) / (len(present) - 1)
    return out


def _bar_metrics(rows: list[dict], cal=None, window: tuple[date, date] | None = None) -> dict:
    """Bar statistics on the instrument's own calendar: gaps are missing *sessions* (a holiday
    weekend on a trade.xyz stock perp is not a gap), volatility is annualised with that calendar's
    sessions per year, and coverage is bars / expected sessions in the fetched window."""
    closes = [float(r["close"]) for r in rows]
    highs = [float(r["high"]) for r in rows]
    lows = [float(r["low"]) for r in rows]
    vols = [float(r["volume"]) for r in rows]
    days = [date.fromisoformat(r["session_date"]) for r in rows]
    last120 = days[-120:]
    if cal is None or cal.continuous:
        missing = [(b - a).days - 1 for a, b in zip(last120, last120[1:])]
        periods = 365
    else:
        missing = [cal.sessions_between(a, b, include_unknown=True) - 1 for a, b in zip(last120, last120[1:])]
        periods = 252
    max_missing = max(missing, default=0)
    expected = None
    if window is not None:
        expected = (len(cal.sessions(window[0], window[1], include_unknown=True)) if cal is not None
                    else (window[1] - window[0]).days + 1)
    coverage = min(1.0, len(rows) / expected) if expected else min(len(rows), 365) / 365
    zero_share = sum(1 for v in vols[-120:] if v == 0) / max(1, len(vols[-120:]))
    r60, r20 = roc(closes, 60)[-1], roc(closes, 20)[-1]
    a = adx(highs, lows, closes, 14)[-1]
    rv = realised_vol(closes, 20, periods)[-1]
    rv_hist = [x for x in realised_vol(closes, 20, periods)[-250:] if x is not None]
    # How unusual the latest 20-day return is against this asset's own trailing year.
    r20s = [x for x in roc(closes, 20)[-250:-20] if x is not None]
    z = None
    if len(r20s) >= 60 and r20 is not None:
        mu = sum(r20s) / len(r20s)
        sd = math.sqrt(sum((x - mu) ** 2 for x in r20s) / (len(r20s) - 1))
        z = (r20 - mu) / sd if sd > 0 else None
    dollar = [c * v for c, v in zip(closes[-30:], vols[-30:])]
    return {"bars": len(rows), "max_missing_sessions": max_missing, "coverage": round(coverage, 4),
            "zero_volume_share": round(zero_share, 4),
            "ret60": r60, "ret20": r20, "adx14": a, "rv20": rv,
            "rv_pctile": (sum(1 for x in rv_hist if x < rv) / len(rv_hist)) if rv_hist and rv else None,
            "z20": z, "avg_dollar_volume_30": sum(dollar) / len(dollar) if dollar else None,
            "last_session": days[-1].isoformat() if days else None}


MIN_RESOLVED_FORECASTS = 60


def _forecast_history(conn, asset_id: str) -> tuple[float | None, int]:
    """Directional hit rate of the active model's resolved forecasts for this asset; only
    counted with at least MIN_RESOLVED_FORECASTS, otherwise neutral (None)."""
    row = conn.execute(
        "SELECT count(*), avg(o.is_correct) FROM forecast_outcomes o JOIN forecasts f USING (forecast_id)"
        " WHERE f.asset_id=? AND f.model_role='active' AND o.status='resolved' AND o.is_correct IS NOT NULL",
        (asset_id,)).fetchone()
    n = row[0] or 0
    return (row[1] if n >= MIN_RESOLVED_FORECASTS else None), n


# Hyperliquid allows 1200 request weight per minute per IP; a 400-day candle request
# weighs about 27. Spacing history requests 2 s apart keeps a full run near 800/min.
HISTORY_SPACING_S = 2.0


def run_selection(conn: sqlite3.Connection, provider, now: datetime, params: SelectionParams | None = None,
                  history_fetcher=None, sleep=None) -> dict:
    """Discover and rank candidates, decide the group with turnover control, store the run
    as a proposal. Returns the run summary (decisions with reasons)."""
    params = params or SelectionParams()
    run_id = "sel_" + hashlib.sha256(f"{utc_iso(now)}|{RULES_VERSION}".encode()).hexdigest()[:14]
    catalogue = provider.catalogue(refresh=True)
    personal = {r[0] for r in conn.execute(
        "SELECT asset_id FROM assets WHERE status='active' AND watch_group='personal'")}
    personal_symbols = {AssetKey.from_id(a).symbol for a in personal}
    incumbents = {r[0]: r[1] for r in conn.execute(
        "SELECT asset_id, approved_at FROM assets WHERE status='active' AND watch_group='atlas'")}
    # Markets suggested for an owner entry that still needs a decision are reserved, so a
    # discovery run never pre-empts the owner's choice (e.g. xyz:SPCX for SPACEX).
    from .allocation import DECISION_STATUSES, rows as allocation_rows

    reserved = {}
    for r in allocation_rows(conn):
        if r["status"] in DECISION_STATUSES:
            for cand in r["candidates"]:
                if cand.get("coin"):
                    reserved.setdefault(cand["coin"], r["entry"])

    cands: dict[str, Candidate] = {}
    for m in catalogue:
        if m.delisted:
            continue
        ident = identity_for(m.dex, m.symbol)
        c = Candidate(m.asset_id, m.coin, ident.instrument_type, ident.underlying,
                      raw={"day_notional_volume": m.day_notional_volume, "open_interest": m.open_interest,
                           "mark_px": m.mark_px, "identity_status": ident.status})
        if m.asset_id in personal or m.symbol in personal_symbols:
            continue  # already covered by the owner's group (same instrument or same ticker)
        if m.coin in reserved:
            c.eligible, c.reason = False, (f"reserved: suggested for the owner's undecided entry "
                                           f"{reserved[m.coin]}")
        elif ident.instrument_type not in RESEARCH_TYPES or (m.dex and ident.status != "verified"):
            c.eligible, c.reason = False, f"identity not verified for research ({ident.underlying})"
        else:
            oi_notional = (m.open_interest or 0) * (m.mark_px or 0)
            c.raw["open_interest_notional"] = oi_notional
            if (m.day_notional_volume or 0) < params.min_day_notional:
                c.eligible, c.reason = False, (f"24h volume ${m.day_notional_volume or 0:,.0f} below "
                                               f"${params.min_day_notional:,.0f}")
            elif oi_notional < params.min_open_interest_notional:
                c.eligible, c.reason = False, (f"open interest ${oi_notional:,.0f} below "
                                               f"${params.min_open_interest_notional:,.0f}")
        prev = cands.get(c.asset_id)
        if prev is None:
            cands[c.asset_id] = c
    # Incumbents that disappeared from the live catalogue are ineligible (delisted/removed).
    for aid in incumbents:
        if aid not in cands:
            cands[aid] = Candidate(aid, aid, "other_perp", "not listed live", False,
                                   "no longer a live market")

    liquid = sorted((c for c in cands.values() if c.eligible),
                    key=lambda c: -(c.raw.get("day_notional_volume") or 0))
    stage3 = liquid[:params.max_candidates]
    stage3_ids = {c.asset_id for c in stage3} | {a for a in incumbents if cands[a].eligible}
    for c in liquid[params.max_candidates:]:
        if c.asset_id not in stage3_ids:
            c.eligible, c.reason = False, f"outside the {params.max_candidates} most liquid eligible markets"

    if history_fetcher is None:
        import time as _time

        pause = sleep or _time.sleep
        calls = [0]

        def fetch(key, start, end):
            if calls[0]:
                pause(HISTORY_SPACING_S)
            calls[0] += 1
            return provider.history(key, start, end)
    else:
        fetch = history_fetcher
    end = (now - timedelta(days=1)).date()
    start = end - timedelta(days=400)
    for aid in sorted(stage3_ids):
        c = cands[aid]
        try:
            rows = fetch(AssetKey.from_id(aid), start, end)
            rows = [r for r in rows if r.get("session_date")]
        except Exception as exc:
            c.eligible, c.reason = False, f"history unavailable: {type(exc).__name__}"
            continue
        if len(rows) < params.min_history:
            c.eligible, c.reason = False, f"only {len(rows)} daily bars (< {params.min_history})"
            continue
        key = AssetKey.from_id(aid)
        m = _bar_metrics(rows, calendar_for(key.asset_class, key.venue), (start, end))
        c.raw.update(m)
        if m["max_missing_sessions"] > 0:
            c.eligible, c.reason = False, (f"data gap: {m['max_missing_sessions']} missing session(s) in the "
                                           "last 120 bars")
        elif m["zero_volume_share"] > 0.05:
            c.eligible, c.reason = False, f"{m['zero_volume_share']:.0%} zero-volume days"
    eligible = [c for c in cands.values() if c.eligible and "bars" in c.raw]

    # Components (raw values), then percentile ranks within the eligible set.
    raw = {
        "liquidity": {c.asset_id: math.log10(c.raw["avg_dollar_volume_30"]) if c.raw.get("avg_dollar_volume_30")
                      else None for c in eligible},
        "data_quality": {c.asset_id: c.raw["coverage"] - c.raw["zero_volume_share"] for c in eligible},
        "relative_strength": {c.asset_id: c.raw.get("ret60") for c in eligible},
        "momentum": {c.asset_id: c.raw.get("ret20") for c in eligible},
        "trend_quality": {c.asset_id: c.raw.get("adx14") for c in eligible},
        # Moderate volatility for the asset itself scores best; extremes score worst.
        "volatility_fit": {c.asset_id: (None if c.raw.get("rv_pctile") is None
                                        else -abs(c.raw["rv_pctile"] - 0.5)) for c in eligible},
        "statistical_opportunity": {c.asset_id: (abs(c.raw["z20"]) if c.raw.get("z20") is not None else None)
                                    for c in eligible},
        "forecast_history": {},
    }
    if raw["relative_strength"]:
        med = sorted(v for v in raw["relative_strength"].values() if v is not None)
        mid = med[len(med) // 2] if med else 0.0
        raw["relative_strength"] = {k: (None if v is None else v - mid) for k, v in raw["relative_strength"].items()}
    for c in eligible:
        acc, n = _forecast_history(conn, c.asset_id)
        raw["forecast_history"][c.asset_id] = acc
        c.raw["resolved_forecasts"] = n
    ranks = {name: _pct_ranks(vals) for name, vals in raw.items()}
    for c in eligible:
        c.components = {name: {"raw": (round(raw[name][c.asset_id], 6) if isinstance(raw[name][c.asset_id], float)
                                       else raw[name][c.asset_id]),
                               "pctile": round(ranks[name][c.asset_id], 4), "weight": WEIGHTS[name]}
                        for name in WEIGHTS}
        c.score = round(sum(WEIGHTS[n] * ranks[n][c.asset_id] for n in WEIGHTS), 4)

    ranked = sorted(eligible, key=lambda c: (-c.score, c.asset_id))
    decisions = _decide(ranked, cands, incumbents, now, params)
    selected = [aid for aid, (d, _) in decisions.items() if d in ("add", "keep")]
    limitation = None
    if len(selected) < GROUP_SIZE:
        limitation = (f"only {len(selected)} eligible instruments met the documented rules; the Atlas group is "
                      f"not filled to {GROUP_SIZE} rather than inventing coverage")

    with write_transaction(conn):
        conn.execute("UPDATE atlas_selection_runs SET status='superseded' WHERE status='proposed'")
        conn.execute("INSERT INTO atlas_selection_runs (run_id, created_at, as_of, rules_version, params_json,"
                     " universe, eligible, selected, status, limitation) VALUES (?,?,?,?,?,?,?,?,'proposed',?)",
                     (run_id, utc_iso(now), utc_iso(now), RULES_VERSION,
                      json.dumps({**asdict(params), "weights": WEIGHTS}), len(cands), len(eligible), len(selected),
                      limitation))
        rank_of = {c.asset_id: i + 1 for i, c in enumerate(ranked)}
        stored = set()
        for aid, (decision, reason) in decisions.items():
            _item(conn, run_id, cands[aid], rank_of.get(aid), decision, reason)
            stored.add(aid)
        for c in ranked[:30]:
            if c.asset_id not in stored:
                _item(conn, run_id, c, rank_of[c.asset_id], "candidate",
                      f"eligible, score {c.score:.3f}, not selected (rank {rank_of[c.asset_id]})")
                stored.add(c.asset_id)
        ineligible = [c for c in cands.values() if not c.eligible and c.asset_id not in stored
                      and c.reason and "identity not verified" not in c.reason]
        # Reserved markets are always recorded (the owner should see them); then the most liquid.
        for c in sorted(ineligible, key=lambda c: (not c.reason.startswith("reserved"),
                                                   -(c.raw.get("day_notional_volume") or 0)))[:30]:
            _item(conn, run_id, c, None, "ineligible", c.reason)
    return summary(conn, run_id)


def _why(c: "Candidate") -> str:
    """The two strongest and the weakest score components, as within-run percentiles."""
    comps = sorted(((v["pctile"], k) for k, v in (c.components or {}).items()), reverse=True)
    if not comps:
        return ""
    name = lambda k: k.replace("_", " ")  # noqa: E731
    top = ", ".join(f"{name(k)} {v:.2f}" for v, k in comps[:2])
    return f"; strongest: {top}; weakest: {name(comps[-1][1])} {comps[-1][0]:.2f}"


def _decide(ranked, cands, incumbents, now, p: SelectionParams) -> dict:
    decisions: dict[str, tuple[str, str]] = {}
    score = {c.asset_id: c.score for c in ranked}
    keep = []
    for aid, approved_at in incumbents.items():
        c = cands[aid]
        if not c.eligible or aid not in score:
            decisions[aid] = ("drop", f"no longer eligible: {c.reason or 'missing data'}")
        else:
            keep.append(aid)
    challengers = [c for c in ranked if c.asset_id not in incumbents]
    replacements = 0
    # Fill open slots first (initial selection or after drops), best score first.
    slots = GROUP_SIZE - len(keep)
    while slots > 0 and challengers:
        c = challengers.pop(0)
        decisions[c.asset_id] = ("add", f"fills an open slot: score {c.score:.3f} (rank by documented weights)"
                                        + _why(c))
        slots -= 1
    # Replace the weakest incumbent only with a clear margin, after the minimum holding period.
    keep.sort(key=lambda a: score[a])
    for aid in list(keep):
        if replacements >= p.max_replacements or not challengers:
            break
        held_days = (now - parse_utc(incumbents[aid])).days
        best = challengers[0]
        if held_days >= p.min_hold_days and best.score - score[aid] >= p.replace_margin:
            decisions[aid] = ("drop", f"replaced by {best.coin}: score {score[aid]:.3f} vs {best.score:.3f} "
                                      f"(margin >= {p.replace_margin}, held {held_days} days)")
            decisions[best.asset_id] = ("add", f"replaces {cands[aid].coin}: score {best.score:.3f} vs "
                                               f"{score[aid]:.3f}" + _why(best))
            challengers.pop(0)
            keep.remove(aid)
            replacements += 1
    for aid in keep:
        held = (now - parse_utc(incumbents[aid])).days
        decisions[aid] = ("keep", f"retained: score {score[aid]:.3f}; turnover control (held {held} days, "
                                  f"no challenger ahead by {p.replace_margin})" + _why(cands[aid]))
    return decisions


def _item(conn, run_id, c: Candidate, rank, decision, reason):
    key = AssetKey.from_id(c.asset_id)
    conn.execute("INSERT INTO atlas_selection_items (run_id, asset_id, provider, provider_symbol, instrument_type,"
                 " rank, eligible, score, components_json, decision, reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (run_id, c.asset_id, "hyperliquid", c.coin, c.instrument_type, rank, int(c.eligible), c.score,
                  json.dumps({"components": c.components, "inputs": c.raw, "underlying": c.underlying,
                              "symbol": key.symbol}, default=str), decision, reason[:500]))


def summary(conn: sqlite3.Connection, run_id: str | None = None) -> dict:
    run = conn.execute("SELECT * FROM atlas_selection_runs WHERE run_id=?", (run_id,)).fetchone() if run_id else \
        conn.execute("SELECT * FROM atlas_selection_runs ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
    if run is None:
        return {"run": None, "items": []}
    items = [dict(r) | {"components": json.loads(r["components_json"])} for r in conn.execute(
        "SELECT * FROM atlas_selection_items WHERE run_id=? ORDER BY CASE decision WHEN 'add' THEN 0 WHEN 'keep'"
        " THEN 1 WHEN 'drop' THEN 2 WHEN 'candidate' THEN 3 ELSE 4 END, rank", (run["run_id"],))]
    for i in items:
        i.pop("components_json", None)
    return {"run": dict(run), "items": items}


def auto_manage_enabled(conn) -> bool:
    row = conn.execute("SELECT value FROM app_settings WHERE key='atlas_auto_manage'").fetchone()
    return bool(row) and row[0] == "on"


def set_auto_manage(conn, on: bool, now: datetime) -> None:
    conn.execute("INSERT INTO app_settings (key, value, updated_at) VALUES ('atlas_auto_manage', ?, ?)"
                 " ON CONFLICT (key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                 ("on" if on else "off", utc_iso(now)))


def apply_run(conn: sqlite3.Connection, run_id: str, now: datetime, *, approve: bool, applied_by: str,
              max_assets: int = 50) -> dict:
    """Apply a proposed run to the Atlas group only. `approve` is the owner's approval of this
    run, or the owner's standing auto-manage setting when called by the service."""
    if approve is not True:
        from ..errors import ApprovalRequired
        raise ApprovalRequired("applying an Atlas selection requires approval")
    run = conn.execute("SELECT status FROM atlas_selection_runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None or run["status"] != "proposed":
        raise ValueError(f"run {run_id} is not a pending proposal")
    repo = AssetRepository(conn, max_assets=max_assets, actor=ATLAS_ACTOR)
    items = conn.execute("SELECT * FROM atlas_selection_items WHERE run_id=? AND decision IN ('drop','add')"
                         " ORDER BY decision='add'", (run_id,)).fetchall()
    done = {"added": [], "removed": [], "skipped": []}
    for it in items:  # drops first, so the group never exceeds 10
        if it["decision"] == "drop":
            try:
                repo.remove(it["asset_id"], detail=f"atlas run {run_id}: {it['reason']}"[:300])
                done["removed"].append(it["asset_id"])
            except Exception as exc:
                done["skipped"].append(f"{it['asset_id']}: {exc}")
        else:
            key = AssetKey.from_id(it["asset_id"])
            meta = json.loads(it["components_json"])
            try:
                repo.add(AssetSpec(key.asset_class, key.venue, key.symbol, key.quote_currency, name=key.symbol,
                                   provider_symbols={"hyperliquid": it["provider_symbol"]}, watch_group="atlas",
                                   instrument_type=it["instrument_type"], underlying=meta.get("underlying")),
                         approve=True)
                done["added"].append(it["asset_id"])
            except Exception as exc:
                done["skipped"].append(f"{it['asset_id']}: {exc}")
    conn.execute("UPDATE atlas_selection_runs SET status='applied', applied_at=?, applied_by=? WHERE run_id=?",
                 (utc_iso(now), applied_by, run_id))
    return done


def reject_run(conn, run_id: str, now: datetime, by: str = "owner") -> None:
    conn.execute("UPDATE atlas_selection_runs SET status='rejected', applied_at=?, applied_by=? WHERE run_id=?"
                 " AND status='proposed'", (utc_iso(now), by, run_id))


def history(conn, limit: int = 50) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT r.run_id, r.created_at, r.status, r.applied_by, i.asset_id, i.provider_symbol, i.decision, i.reason"
        " FROM atlas_selection_items i JOIN atlas_selection_runs r USING (run_id)"
        " WHERE i.decision IN ('add','drop') ORDER BY r.created_at DESC LIMIT ?", (limit,))]


def latest_item(conn, asset_id: str) -> dict | None:
    """The most recent selection decision recorded for an instrument, with its run."""
    r = conn.execute(
        "SELECT i.*, r.created_at AS run_created_at, r.status AS run_status FROM atlas_selection_items i"
        " JOIN atlas_selection_runs r USING (run_id) WHERE i.asset_id=? ORDER BY r.created_at DESC, i.rowid DESC"
        " LIMIT 1", (asset_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["components"] = json.loads(d.pop("components_json") or "{}")
    return d


def pending_run(conn) -> dict | None:
    r = conn.execute("SELECT * FROM atlas_selection_runs WHERE status='proposed' ORDER BY created_at DESC"
                     " LIMIT 1").fetchone()
    return dict(r) if r else None
