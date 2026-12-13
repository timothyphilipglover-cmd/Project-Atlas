"""Analysis pipeline: stored observations → as-of features → model → decision →
immutable forecast records (one per asset and horizon, including abstentions).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from statistics import median
from typing import Callable

from .. import __version__
from ..analysis.context import group_signals, regimes, split_evidence
from ..analysis.features import FEATURE_VERSION, feature_table, snapshot
from ..analysis.instruments import instrument_type_for, peer_group, periods_per_year
from ..calendars import CalendarUnknown, calendar_for, calendar_version
from ..clock import utc_iso
from ..data.corporate_actions import adjusted_series
from ..data.store import assess_freshness, preferred_provider
from ..db.connection import write_transaction
from ..registry import AssetKey
from ..research.base import Evidence
from ..research.modules import run_modules, store_notes
from .candidates import record_candidates
from .conventions import CONVENTION_VERSION, endpoint_session, horizon_unit, label
from .decision import Gate, decide
from .models import BASELINES, DEFAULT_MODEL_ID, Prediction, SeriesContext
from .store import insert_forecast

RANGE_MIN_SAMPLES = 60


@dataclass
class AnalysisSettings:
    horizons: tuple = (1, 2, 3, 4, 5)
    band: float = 0.0
    provider_order: tuple = ("fixture",)
    stale_after: int = 1
    screen_abs_roc20: float = 0.10
    screen_volume_z: float = 2.0
    candidate_queue_max: int = 10
    candidate_history_max: int = 500

    @classmethod
    def from_config(cls, cfg) -> "AnalysisSettings":
        a = cfg.analysis
        return cls(tuple(range(a.horizon_min_days, a.horizon_max_days + 1)), a.neutral_return_band,
                   tuple(cfg.providers.enabled), cfg.data.stale_after_periods,
                   a.screen_abs_roc20, a.screen_volume_z, a.candidate_queue_max, a.candidate_history_max)

    def hash(self) -> str:
        return hashlib.sha256(json.dumps(self.__dict__, sort_keys=True, default=str).encode()).hexdigest()[:12]


@dataclass
class AnalysisReport:
    run_id: str
    as_of: str
    created: int = 0
    existing: int = 0
    states: dict = field(default_factory=dict)
    candidates: list = field(default_factory=list)
    abstained: list = field(default_factory=list)

    def to_dict(self):
        return dict(self.__dict__)


Resolver = Callable[[sqlite3.Connection, str], list]  # -> [(model, gate, role)]


def _in_scope(model, asset_class: str, horizon: int) -> bool:
    spec = getattr(model, "spec", None) or {}
    return spec.get("asset_class") in (None, asset_class) and spec.get("horizon") in (None, horizon)


def models_for(resolved: list, asset_class: str, horizon: int) -> list:
    """Models that apply to one (asset class, horizon).

    Exactly one *active* forecast is written per asset, horizon and as-of: the first
    in-scope active model, or the transparent baseline when no learned model covers this
    scope. Out-of-scope models are skipped rather than writing abstentions that would
    compete with, and could hide, the real active record.
    """
    scoped = [m for m in resolved if _in_scope(m[0], asset_class, horizon)]
    active = [m for m in scoped if m[2] == "active"][:1]
    if not active:
        active = [(BASELINES[DEFAULT_MODEL_ID], Gate.closed(), "active")]
    return active + [m for m in scoped if m[2] != "active" and m[0].model_id != active[0][0].model_id]


def default_resolver(conn, asset_class):
    return [(BASELINES[DEFAULT_MODEL_ID], Gate.closed(), "active")]


def analyze(
    conn: sqlite3.Connection,
    keys: list[AssetKey],
    as_of: datetime,
    settings: AnalysisSettings,
    resolver: Resolver | None = None,
    positions: set | None = None,
    kind: str = "manual",
) -> AnalysisReport:
    resolver = resolver or _registry_resolver()
    positions = positions or set()
    run_id = "run_" + hashlib.sha256(f"{utc_iso(as_of)}|{kind}|{settings.hash()}|{datetime.now()}".encode()).hexdigest()[:16]
    report = AnalysisReport(run_id, utc_iso(as_of))

    # Load as-of series once; compute class context (relative strength). Stocks on an
    # unadjusted series are back-adjusted from their recorded corporate actions; the
    # derived-series info is kept beside the tuple, which callers do not change.
    series, series_info, peer_groups = {}, {}, {}
    for key in keys:
        itype = instrument_type_for(conn, key)
        peer_groups[key.asset_id] = peer_group(key.asset_class, itype)
        provider = preferred_provider(conn, key.asset_id, settings.provider_order)
        if provider:
            bars, info = adjusted_series(conn, key, provider, as_of)
            series_info[key.asset_id] = info
        else:
            bars = []
        ppy = periods_per_year(key.asset_class, key.venue, itype)
        series[key.asset_id] = (key, provider, bars, feature_table(bars, ppy))
    roc_by_class: dict[str, list] = {}
    for key, _, bars, table in series.values():
        if table and table[-1]["roc20"] is not None:
            roc_by_class.setdefault(peer_groups[key.asset_id], []).append((key.asset_id, table[-1]["roc20"]))

    models_used = set()
    with write_transaction(conn):
        conn.execute(
            "INSERT INTO analysis_runs (run_id, created_at, as_of, kind, config_hash, code_version,"
            " model_id, model_version, assets) VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, utc_iso(datetime.now(as_of.tzinfo)), utc_iso(as_of), kind, settings.hash(),
             __version__, "multiple", "-", len(keys)))
        screened = []
        for key, provider, bars, table in series.values():
            peers = [r for a, r in roc_by_class.get(peer_groups[key.asset_id], []) if a != key.asset_id]
            rs20 = None
            if peers and table and table[-1]["roc20"] is not None:
                rs20 = table[-1]["roc20"] - median(peers)
            fresh = assess_freshness(conn, key, as_of, settings.provider_order, settings.stale_after)
            resolved = resolver(conn, key.asset_class)
            candidate_eligible = False
            for h in settings.horizons:
                for model, gate, role in models_for(resolved, key.asset_class, h):
                    models_used.add(f"{model.model_id}@{model.version}")
                    rec = _forecast_record(conn, run_id, key, provider, bars, table, fresh, rs20, model, gate,
                                           role, h, as_of, settings, key.asset_id in positions,
                                           series_info.get(key.asset_id))
                    if role == "active":
                        quality = rec.get("data_quality_json", {})
                        candidate_eligible |= (
                            quality.get("analysis_eligible") is True and not rec.get("is_synthetic", 0)
                        )
                    notes = rec.pop("_research_notes", [])
                    if role == "active":
                        if notes:
                            store_notes(conn, run_id, notes, as_of)
                    if insert_forecast(conn, rec):
                        report.created += 1
                    else:
                        report.existing += 1
                    if role == "active":
                        decision = rec["decision_state"]
                        report.states[decision] = report.states.get(decision, 0) + 1
                        if rec["predicted_direction"] == "abstain" and key.asset_id not in report.abstained:
                            report.abstained.append(key.asset_id)
            reasons = _screen(table, settings) if candidate_eligible else []
            if reasons and bars:
                screened.append((abs(table[-1]["roc20"] or 0), key.asset_id, reasons, bars[-1]))
        screened.sort(reverse=True)
        report.candidates = record_candidates(
            conn, run_id, [(asset_id, reasons, utc_iso(bar.observed_at)) for _, asset_id, reasons, bar in screened],
            as_of, settings.candidate_queue_max, settings.candidate_history_max)
        conn.execute("UPDATE analysis_runs SET forecasts=?, model_id=?, notes=? WHERE run_id=?",
                     (report.created, ",".join(sorted(models_used)) or "none",
                      json.dumps({"states": report.states}), run_id))
    return report


def _screen(table, s: AnalysisSettings) -> list[str]:
    if not table:
        return []
    row = table[-1]
    reasons = []
    if row["roc20"] is not None and abs(row["roc20"]) >= s.screen_abs_roc20:
        reasons.append(f"|20-period return| {row['roc20']:+.1%} ≥ {s.screen_abs_roc20:.0%}")
    if row["volume_z20"] is not None and abs(row["volume_z20"]) >= s.screen_volume_z:
        reasons.append(f"volume z {row['volume_z20']:+.1f}")
    if row["bb_pct_b"] is not None and not 0 <= row["bb_pct_b"] <= 1:
        reasons.append("close outside Bollinger bands")
    return reasons


def _empirical_range(bars, cal, n, band):
    by_date = {b.session_date: b for b in bars}
    last = bars[-1].session_date
    rets = []
    for b in bars[-260:]:
        lab = label(by_date, cal, b.session_date, n, band)
        if lab and lab[2].session_date <= last:
            rets.append(lab[1])
    if len(rets) < RANGE_MIN_SAMPLES:
        return None, None, None
    rets.sort()
    q = lambda p: rets[min(len(rets) - 1, int(p * len(rets)))]  # noqa: E731
    ref = bars[-1].close
    return ref * (1 + q(0.10)), ref * (1 + q(0.90)), f"empirical 10–90% of trailing {len(rets)} {n}-period returns"


def _forecast_record(conn, run_id, key, provider, bars, table, fresh, rs20, model, gate, role, h, as_of,
                     settings, has_position, series_info=None) -> dict:
    cal = calendar_for(key.asset_class, key.venue)
    base = {
        "run_id": run_id, "asset_id": key.asset_id, "asset_class": key.asset_class, "horizon": h,
        "horizon_unit": horizon_unit(key.asset_class, key.venue), "created_at": utc_iso(datetime.now(as_of.tzinfo)),
        "as_of": utc_iso(as_of), "convention_version": CONVENTION_VERSION, "neutral_band": settings.band,
        "calendar_version": calendar_version(),
        "model_id": model.model_id, "model_version": model.version, "model_role": role,
        "feature_version": FEATURE_VERSION, "trader_inputs_json": None,
    }
    quality = {"freshness": fresh.state, "data_status": fresh.data_status, "sessions_behind": fresh.sessions_behind,
               "missing_recent": [str(d) for d in fresh.missing_recent[-10:]], "calendar": fresh.calendar,
               "calendar_note": fresh.calendar_note, "unverified_days": fresh.unverified_days,
               "provider": provider, "analysis_eligible": False}
    series_rec = series_provenance(series_info, provider)
    if not bars:
        reason = (f"no observations available from {provider} as of {utc_iso(as_of)}"
                  if provider else f"no data provider has observations for this instrument as of {utc_iso(as_of)}")
        quality["eligibility_reason"] = reason
        return {**base, "predicted_direction": "abstain", "probability_status": "not_supported",
                "research_state": "NO_ACTION", "state_reason": reason,
                "decision_state": "INSUFFICIENT_DATA",
                "features_json": {}, "evidence_json": [], "counter_evidence_json": [], "regime_json": {},
                "data_quality_json": quality, "invalidation_json": [],
                "provenance_json": {"provider": provider, "synthetic": False,
                                    "data_status": fresh.data_status, "freshness": fresh.state,
                                    "reference_observed_at": None, **series_rec}, "is_synthetic": 0}

    snap = snapshot(bars, table, len(bars) - 1)
    ref = bars[-1]
    statuses = sorted({b.data_status for b in bars})
    series_data_status = statuses[0] if len(statuses) == 1 else "mixed"
    synthetic_series = any(b.is_synthetic or b.data_status == "synthetic" for b in bars)
    quality["data_status"] = fresh.data_status
    quality["series_data_status"] = series_data_status
    quality["synthetic"] = synthetic_series
    ctx = SeriesContext(bars, table, cal, settings.band, key.asset_class, {"rs20": rs20, "snapshot": snap})
    pred = model.predict(ctx, h)
    signals = group_signals(snap, rs20)
    evidence, counter = split_evidence(signals, pred.direction)
    # The endpoint is counted from the calendar's latest completed session, never from rows.
    expected = cal.last_completed_session(as_of)
    try:
        endpoint, calendar_problem = endpoint_session(cal, expected, h), ""
    except CalendarUnknown as exc:
        endpoint, calendar_problem = None, f"calendar cannot establish the endpoint ({exc})"
    quality_ok, why = _data_eligibility(fresh, bars, ref, expected, snap, calendar_problem)
    quality["analysis_eligible"] = quality_ok
    quality["eligibility_reason"] = why or "eligible real data"
    effective = pred if quality_ok else Prediction("abstain", note=why)
    pred_dir = effective.direction
    research_notes = run_modules(
        conn, [key], as_of, h, modules=("technical", "quantitative"),
        provider_order=settings.provider_order, series_by_asset={key.asset_id: bars},
    )
    if not quality_ok:
        research_notes = [
            Evidence(note.module, note.asset_id, as_of, h, "insufficient", direction="unknown",
                    provenance=note.provenance, note=why)
            for note in research_notes
        ]
    quantitative = next((note for note in research_notes if note.module == "quantitative"), None)
    technical_supporting, technical_opposing = len(evidence), len(counter)
    quantitative_conflict = False
    if quality_ok and quantitative and quantitative.status == "ok" and quantitative.direction in ("bullish", "bearish"):
        direction = {"bullish": "up", "bearish": "down"}[quantitative.direction]
        detail = "; ".join(quantitative.evidence) or quantitative.direction
        if direction == pred_dir:
            evidence.append(f"[quantitative context] {detail}")
        elif pred_dir in ("up", "down"):
            counter.append(f"[quantitative context] {detail} (opposes model direction)")
            quantitative_conflict = True
    # Quantitative history can veto a conflicting model direction, but is not
    # counted as independent supporting evidence because it overlaps momentum.
    dec = decide(effective, technical_supporting, technical_opposing + int(quantitative_conflict),
                 quality_ok, why, gate, has_position)
    lo, hi, method = _empirical_range(bars, cal, h, settings.band)
    invalidation = [{"type": "data_stale", "detail": "latest data becomes stale before the deadline"}]
    if pred_dir == "up" and snap.support20:
        invalidation.append({"type": "close_below", "level": round(snap.support20, 6),
                             "detail": "close below 20-period support"})
    if pred_dir == "down" and snap.resistance20:
        invalidation.append({"type": "close_above", "level": round(snap.resistance20, 6),
                             "detail": "close above 20-period resistance"})
    quality["critical_missing"] = list(snap.critical_missing)
    quality["missing_features"] = list(snap.missing)
    quality["reference_flags"] = ref.quality_flags
    return {
        **base,
        "_research_notes": research_notes if role == "active" else [],
        "decision_state": dec.state if quality_ok else "INSUFFICIENT_DATA",
        "reference_obs_id": ref.id, "reference_session": str(ref.session_date), "reference_price": ref.close,
        "reference_source": provider,
        "endpoint_session": str(endpoint) if endpoint else None,
        "evaluation_deadline": utc_iso(cal.session_close_utc(endpoint)) if endpoint else None,
        "predicted_direction": pred_dir,
        "probability_up": effective.probability_up if effective.probability_status == "calibrated" else None,
        "probability_status": effective.probability_status if pred_dir != "abstain" else "not_supported",
        "raw_score": effective.raw_score,
        "range_low": lo, "range_high": hi, "range_method": method,
        "research_state": dec.state, "state_reason": dec.reason, "strong_sell_kind": dec.strong_sell_kind,
        "features_json": {k: (round(v, 6) if isinstance(v, float) else v) for k, v in snap.values.items()},
        "evidence_json": evidence, "counter_evidence_json": counter,
        "regime_json": {
            **regimes(table, bars, len(bars) - 1),
            "research_assessments": [note.to_payload() for note in research_notes],
        },
        "data_quality_json": quality, "invalidation_json": invalidation,
        "provenance_json": {"provider": provider, "synthetic": synthetic_series,
                            "data_status": fresh.data_status, "series_data_status": series_data_status,
                            "freshness": fresh.state,
                            "reference_observed_at": utc_iso(ref.observed_at), "model_note": effective.note,
                            "gate": gate.source, "bars_used": len(bars), **series_rec},
        "is_synthetic": int(synthetic_series),
    }


def _data_eligibility(fresh, bars, ref, expected, snap, calendar_problem: str) -> tuple[bool, str]:
    """Return whether these observations can support genuine investment analysis."""
    if any(b.is_synthetic or b.data_status == "synthetic" for b in bars):
        return False, "synthetic data is for demonstration only"
    if fresh.state == "unavailable":
        return False, "data unavailable"
    if fresh.state == "stale":
        return False, f"data stale ({fresh.sessions_behind} sessions behind)"
    if fresh.state == "incomplete":
        return False, f"data critically incomplete ({len(fresh.missing_recent)} missing recent sessions)"
    if fresh.unverified_days:
        return False, (f"calendar unverified for {fresh.unverified_days} recent day(s); "
                       "session completeness cannot be established")
    if calendar_problem:
        return False, calendar_problem
    if ref.session_date != expected:
        return False, (f"reference bar {ref.session_date} is not the latest completed session "
                       f"{expected}; forecasting from it would shorten the horizon")
    if snap.critical_missing:
        return False, f"critical features missing: {', '.join(snap.critical_missing)}"
    if "outlier_return" in ref.quality_flags:
        return False, "reference bar flagged as outlier"
    return True, ""


def series_provenance(info: dict | None, provider: str | None) -> dict:
    """The derived-series record kept on every forecast: which adjustment basis and version
    its features were computed from, and which corporate actions were applied."""
    return {"series": {"adjustment": (info or {}).get("basis"), "version": (info or {}).get("version"),
                       "applied_actions": list((info or {}).get("applied") or []),
                       "restarted_at": (info or {}).get("restarted_at")} if info and provider
            else {"adjustment": None, "version": None, "applied_actions": [], "restarted_at": None}}


def _registry_resolver():
    try:
        from ..evaluation.registry import resolve_models
        return resolve_models
    except ImportError:  # pragma: no cover - before milestone 4
        return default_resolver
