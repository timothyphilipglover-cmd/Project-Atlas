"""Atlas dashboard: local, loopback-only (stdlib http.server).

Pages: Overview, Markets (PERSONAL WATCHLIST — 40 / ATLAS DISCOVERED — 10, search,
filters, details, comparison), Intelligence (signals, state changes, Atlas selection
reasons, trader research), Performance (forecast accuracy, calibration, evaluation runs,
simulated portfolio), Settings (allocation decisions, Atlas proposals, alerts, service,
providers) and a notification centre.

Read paths render stored data only — no fabricated values. POST actions (owner
decisions, alert controls, service pause/resume, one analysis run, closing a simulated
position, view preferences) require a per-process action token embedded in every form.
The UI never starts or stops the service process, so closing the window cannot stop
monitoring. Pages never issue SQL: they call the module that owns each table.

Every request must carry a loopback Host header naming this server's port
(127.0.0.1, localhost or [::1]), which defeats DNS rebinding: a hostile page whose
name resolves to 127.0.0.1 still sends its own Host and gets 403, so it never sees
the action token. A request that carries an Origin header must come from one of
those same loopback origins, so cross-site form posts are refused even before the
token check.
"""

from __future__ import annotations

import html
import json
import math
import os
import secrets
import sqlite3
import threading
from datetime import timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from .. import calendars
from ..alerts import engine as alerts
from ..analysis.context import regimes
from ..analysis.features import feature_table, snapshot
from ..analysis.instruments import instrument_type_for, periods_per_year
from ..analysis.ranking import rank_opportunities
from ..atlas import allocation, selection
from ..atlas.identities import identity_for
from ..calendars import calendar_for
from ..clock import Clock
from ..config import Config
from ..data.quotes import latest_quotes
from ..data.store import assess_freshness, latest_bar, load_series, preferred_provider
from ..db import connect, migrate_database
from ..errors import AssetNotFound
from ..evaluation.harness import recent_runs
from ..evaluation.outcomes import accuracy_by_segment, summarise
from ..forecasts.store import forecast_history, latest_forecasts, state_changes
from ..paths import db_path
from ..portfolio import ledger
from ..providers.hyperliquid import dex_for_venue
from ..registry import AssetKey, AssetRepository
from ..research import traders as trader_research
from ..service import health
from ..service.preferences import save_view_preferences, view_preferences
from ..service.scheduler import Service
from . import render as R

CLASS_FILTERS = {
    "all": None, "crypto": {"crypto_perp", "crypto_spot"}, "stocks": {"equity_perp", "stock", "pre_ipo_perp"},
    "etfs": {"etf_perp", "etf"}, "indices": {"index_perp"}, "commodities": {"commodity_perp"}, "fx": {"fx_perp"},
    "other": {"other_perp", "unspecified"},
}
STATE_FILTERS = ("all", "STRONG_BUY", "STRONG_SELL", "HOLD", "NO_ACTION", "INSUFFICIENT_DATA", "LEGACY")
RANGES = {"3m": 92, "1y": 366, "all": None}
BTC_ID = "crypto:HYPERLIQUID:BTC:USDC"
INDEX_IDS = ("crypto:HLXYZ:SP500:USDC", "crypto:HLXYZ:XYZ100:USDC")


def _decision_state(f):
    return f["decision_state"] if "decision_state" in f.keys() else "LEGACY"


def _decision_reason(f):
    if _decision_state(f) == "LEGACY":
        return "pre-eligibility forecast; rerun analysis before treating it as actionable"
    return f["state_reason"]


class Dashboard:
    def __init__(self, data_dir, config: Config, clock: Clock | None = None):
        self.data_dir = data_dir
        self.config = config
        self.clock = clock or Clock()
        self.token = secrets.token_urlsafe(16)
        self.jobs: dict[str, str] = {}  # background owner-requested jobs: name -> status text
        self._lock = threading.Lock()

    # -- database ------------------------------------------------------------
    def conn(self) -> sqlite3.Connection:
        c = connect(db_path(self.data_dir))
        migrate_database(c)
        return c

    # -- settings ------------------------------------------------------------
    def prefs(self, conn) -> dict:
        return view_preferences(conn)

    def save_prefs(self, conn, values: dict) -> None:
        save_view_preferences(conn, values, self.clock.now())

    def _page(self, title: str, body: str, current: str | None = None, conn=None, flash: str | None = None) -> str:
        unread = alerts.unread_count(conn) if conn is not None else 0
        return R.page(title, body, current=current, as_of=self.clock.now(), unread=unread, flash=flash)

    def _btn(self, action, label, return_to, fields=None, cls=""):
        return R.button_form(action, label, self.token, return_to, fields, cls)

    # -- shared data ---------------------------------------------------------
    def _latest(self, conn) -> dict:
        latest: dict = {}
        for f in latest_forecasts(conn, limit=1000):
            if f["model_role"] == "active":
                latest.setdefault((f["asset_id"], f["horizon"]), f)
        return latest

    def _series(self, conn, asset_id: str, now):
        provider = preferred_provider(conn, asset_id, self.config.providers.enabled)
        return provider, (load_series(conn, asset_id, provider, now) if provider else [])

    @staticmethod
    def _ret(bars, n: int):
        if len(bars) <= n or not bars[-1 - n].close:
            return None
        return bars[-1].close / bars[-1 - n].close - 1

    @staticmethod
    def _rv(bars, n=20, periods=365):
        if len(bars) < n + 1:
            return None
        rets = [math.log(bars[i].close / bars[i - 1].close) for i in range(len(bars) - n, len(bars))
                if bars[i - 1].close and bars[i].close]
        if len(rets) < 2:
            return None
        mu = sum(rets) / len(rets)
        return math.sqrt(sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(periods)

    def _rv_pctile(self, bars, periods):
        cur = self._rv(bars, 20, periods)
        if cur is None or len(bars) < 140:
            return cur, None
        hist = [self._rv(bars[:i], 20, periods) for i in range(len(bars) - 250 if len(bars) > 270 else 22,
                                                                len(bars), 5)]
        hist = [h for h in hist if h is not None]
        return cur, (sum(1 for h in hist if h < cur) / len(hist)) if hist else None

    # -- Overview --------------------------------------------------------------
    def overview(self, conn, flash: str | None = None) -> str:
        now = self.clock.now()
        repo = AssetRepository(conn)
        assets = repo.list()
        latest = self._latest(conn)
        quotes = latest_quotes(conn, now)
        h1 = [latest[(a.asset_id, 1)] for a in assets if (a.asset_id, 1) in latest]
        counts = {s: sum(1 for f in h1 if _decision_state(f) == s) for s in STATE_FILTERS[1:]}
        not_analysed = len(assets) - len(h1)
        grid = "".join(f"<span>{R.state_chip(st)}</span><b>{counts[st]}</b>"
                       for st in ("STRONG_BUY", "STRONG_SELL", "HOLD", "NO_ACTION", "INSUFFICIENT_DATA", "LEGACY"))
        direction = R.tile("Research direction (h1)", None, raw_value=f'<div class="counts">{grid}</div>',
                           raw_sub=[R.esc(f"{len(assets)} instruments; {not_analysed} not analysed")])
        tiles = [direction, self._market_tile(conn, "Bitcoin", (BTC_ID,), quotes, now, 365),
                 self._market_tile(conn, "US stock market", INDEX_IDS, quotes, now, 252),
                 self._vol_tile(conn, now), self._data_tile(conn, assets, quotes, now)]

        opp = self._opportunities(conn, assets, latest, quotes, now)
        changes = state_changes(conn, 8)
        change_rows = [[self._sym_link(c["asset_id"]), R.esc(f"h{c['horizon']}"),
                        R.state_chip(c["prev_state"]) + " → " + R.state_chip(c["research_state"]),
                        R.esc(R.fmt_price(c["reference_price"])), R.when(c["as_of"])] for c in changes]
        personal = repo.count_active("personal")
        atlas_n = repo.count_active("atlas")
        rep = allocation.report(conn)
        pend = selection.pending_run(conn)
        watch = R.tile("Personal watchlist", f"{personal} / 40", [
            f"{rep['needs_decision']} owner decision(s) pending" if rep["entries"] else "allocation not resolved yet"])
        watch_a = R.tile("Atlas discovered", f"{atlas_n} / 10", [
            "proposal waiting for approval" if pend else
            ("auto-managed" if selection.auto_manage_enabled(conn) else "owner-approved changes only")])
        summary = summarise(conn)
        resolved = summary.by_status.get("resolved", 0)
        acc_rows = [g for g in accuracy_by_segment(conn) if g["report"].evaluated]
        scored = sum(g["report"].evaluated for g in acc_rows)
        hits = sum((g["report"].accuracy or 0) * g["report"].evaluated for g in acc_rows)
        s = ledger.summary(conn, now, self.config.data.stale_after_periods)
        perf = [R.tile("Forecast accuracy", (f"{hits / scored:.1%}" if scored else None),
                       [f"{scored} scored of {resolved} resolved forecasts" if scored else
                        "no resolved forecasts yet", "see Performance for baselines and calibration"]),
                R.tile("Paper portfolio", R.fmt_money(s.get("equity")) if s.get("initialised") else None,
                       [f"return {R.fmt_pct(s.get('total_return'))}, drawdown {R.fmt_pct(-(s.get('drawdown') or 0))}"
                        if s.get("initialised") else "no paper account yet (create one with atlas sim init)"])]
        snap = health.snapshot(conn, self.data_dir, self.config)
        perm = alerts.permission_status(conn)
        prov = ", ".join(f"{p['provider']} {p['status']}" for p in snap["providers"]) or "no provider calls yet"
        res = snap["resources"]
        health_rows = R.facts([
            ("Providers", R.esc(prov)),
            ("Last analysis", R.esc(R.when(snap["last_analysis"]))),
            ("Background service", R.esc(
                ("running" if snap["running"] else "not running")
                + ("; paused" if snap["paused"] else "")
                + f", last tick {R.when(snap['last_tick'])}; LaunchAgent "
                + ("installed" if snap["launchagent"]["installed"] else "not installed"))),
            ("Notifications", R.esc(("on" if snap["alerts_enabled"] else "off") + f"; permission {perm['status']}")),
            ("This process", R.esc(f"{res['rss_mb']} MB resident; load "
                                   f"{', '.join(map(str, res['load_avg'])) or '—'}")),
            ("Optional AI", R.esc("off" if not self.config.ai.ollama_enabled else "local Ollama on")),
        ])
        body = (
            "<h1>Overview</h1>"
            '<p class="lede">Market conditions, validated research and system state. BUY/SELL appear only when the '
            "deterministic engine passes a validated gate; NO ACTION is the default when evidence is insufficient.</p>"
            '<div class="grid">' + "".join(tiles) + "</div>"
            + '<h2>Strongest research opportunities</h2>' + opp
            + "<h2>Recent state changes</h2>" + R.table(["Asset", "Horizon", "Change", "Ref. price", "As of"],
                                                       change_rows)
            + '<h2>Watchlists</h2><div class="grid">' + watch + watch_a + "</div>"
            + '<h2>Performance</h2><div class="grid">' + "".join(perf) + "</div>"
            + "<h2>System health</h2>" + health_rows)
        return self._page("Overview", body, "/", conn, flash)

    def _market_tile(self, conn, title, ids, quotes, now, periods):
        for aid in ids:
            provider, bars = self._series(conn, aid, now)
            q = quotes.get(aid)
            if not bars and not q:
                continue
            key = AssetKey.from_id(aid)
            price = q["price"] if q else bars[-1].close
            sub = [R.quote_badge(q["state"] if q else None, f"{key.symbol} perp, " + (
                   R.when(q["observed_at"]) if q else f"close {bars[-1].session_date}"))]
            if bars:
                sub.append("1 day " + R.change(self._ret(bars, 1)) + " · 30 days " + R.change(self._ret(bars, 30)))
            return R.tile(title, R.fmt_price(price), raw_sub=sub)
        return R.tile(title, None, ["not on the watchlist / no data"])

    def _vol_tile(self, conn, now):
        parts = []
        for aid in (BTC_ID, INDEX_IDS[0]):
            key = AssetKey.from_id(aid)
            periods = periods_per_year(key.asset_class, key.venue, instrument_type_for(conn, key))
            _, bars = self._series(conn, aid, now)
            cur, pct = self._rv_pctile(bars, periods) if bars else (None, None)
            if cur is None:
                continue
            level = ("" if pct is None else " — high for this asset" if pct >= 0.8
                     else " — low for this asset" if pct <= 0.2 else " — normal for this asset")
            parts.append(f"{key.symbol}: {cur:.0%} annualised (20 sessions){level}")
        return R.tile("Volatility", None if not parts else parts[0].split(":")[1].split(" annual")[0].strip(),
                      parts or ["needs 21 stored bars of BTC or SP500"])

    def _data_tile(self, conn, assets, quotes, now):
        states = {"live": 0, "delayed": 0, "stale": 0, "unavailable": 0}
        for a in assets:
            states[(quotes.get(a.asset_id) or {}).get("state", "unavailable")] += 1
        snap = health.snapshot(conn, self.data_dir, self.config)
        return R.tile("Data freshness", R.when(snap["last_ingest"]) if snap["last_ingest"] else None,
                      ["last successful ingest", ", ".join(f"{n} {k}" for k, n in states.items() if n) + " quotes"])

    def _opportunities(self, conn, assets, latest, quotes, now) -> str:
        by_id = {a.asset_id: a for a in assets}
        items = []
        for (aid, h), f in latest.items():
            if aid not in by_id or h != 1:
                continue
            fresh = assess_freshness(conn, AssetKey.from_id(aid), now, self.config.providers.enabled,
                                     self.config.data.stale_after_periods)
            items.append({"asset": by_id[aid], "forecast": f.to_dict(),
                          "freshness": fresh.state})
        ranked = rank_opportunities(items)
        if not ranked:
            return ('<p class="empty">No instruments currently have eligible real, fresh, complete research data. '
                    "Synthetic, stale, unavailable, legacy, and incomplete analyses are excluded.</p>")
        out = []
        for item in ranked:
            a, f = item["asset"], item["forecast"]
            quality = f.get("data_quality_json") or {}
            if isinstance(quality, str):
                quality = json.loads(quality)
            why = "; ".join(item["explanation"])
            out.append([
                R.esc(item["rank"]), self._sym_cell(a), R.esc(R.type_label(a.instrument_type)),
                R.state_chip(f["decision_state"]), R.esc(f["state_reason"]),
                R.esc(f"{item['score']:.1f} / 100 · relative rank, not confidence"),
                R.esc(why),
                R.esc(f"{f['reference_source']} · {quality['data_status']}"),
                R.esc(quality["freshness"]), R.when(f["as_of"]),
            ])
        return ('<p class="k">Ranks all eligible instruments using equally weighted trend strength, momentum, '
                'technical agreement, historical range width, local reward/risk and data reliability. The score '
                'is not a probability, confidence estimate or signal.</p>'
                + R.table(["Rank", "Asset", "Instrument", "Decision", "Reason", "Rank score", "Why ranked",
                           "Data source", "Freshness", "Analysis as of"], out))

    # -- Markets ---------------------------------------------------------------
    def markets(self, conn, params: dict | None = None, flash: str | None = None) -> str:
        params = params or {}
        now = self.clock.now()
        prefs = self.prefs(conn)
        q = (params.get("q") or "").strip().lower()[:40]
        cls = params.get("cls") or ("all" if prefs["class_filter"] == "all" else "all")
        state = params.get("state") or prefs["state_filter"]
        if cls not in CLASS_FILTERS:
            cls = "all"
        if state not in STATE_FILTERS:
            state = "all"
        latest = self._latest(conn)
        quotes = latest_quotes(conn, now)
        repo = AssetRepository(conn)
        sections = []
        for group, heading in (("personal", "PERSONAL WATCHLIST — 40"), ("atlas", "ATLAS DISCOVERED — 10")):
            assets = repo.list(group=group)
            rows, shown = [], 0
            for a in assets:
                if prefs["class_filter"] != "all" and a.asset_class != prefs["class_filter"]:
                    continue
                if CLASS_FILTERS[cls] and a.instrument_type not in CLASS_FILTERS[cls]:
                    continue
                by_h = {h: latest[(a.asset_id, h)] for h in range(1, 6) if (a.asset_id, h) in latest}
                if state != "all" and not any(_decision_state(f) == state for f in by_h.values()):
                    continue
                hay = " ".join([a.symbol, a.name or "", a.underlying or "", a.asset_id]).lower()
                if q and q not in hay:
                    continue
                rows.append(self._market_row(conn, a, by_h, quotes.get(a.asset_id), now))
                shown += 1
            extra = ""
            if group == "personal":
                pend = [r for r in allocation.rows(conn) if r["status"] in allocation.DECISION_STATUSES]
                if pend and not q:
                    extra = ('<p class="k">Not monitored until you decide (Settings › Personal allocation): '
                             + "; ".join(f"{R.esc(r['entry'])} — {R.esc(r['status'])}" for r in pend) + ".</p>")
            else:
                pend_run = selection.pending_run(conn)
                if pend_run:
                    extra = (f'<p class="k">A selection proposal from {R.when(pend_run["created_at"])} is waiting '
                             'for approval in <a href="/settings#atlas">Settings</a>.</p>')
            table_html = R.table(["", "Asset", "Type", "Price", "1 day", "Bars", "Horizons 1–5", "State (h1)"],
                                 rows, num_cols=(4,)) if rows else (
                '<p class="empty">No instruments match.</p>' if assets else
                '<p class="empty">Empty. ' + ("Resolve and confirm the owner list in Settings."
                                               if group == "personal" else
                                               "Run discovery and approve a proposal in Settings.") + "</p>")
            sections.append(f'<div class="sect" id="{group}">{R.esc(heading)}<span class="count">'
                            f'{len(assets)} on watch{f", {shown} shown" if shown != len(assets) else ""}</span></div>'
                            + extra + table_html)
        opt = lambda name, values, cur: "".join(  # noqa: E731
            f'<option value="{v}"{" selected" if v == cur else ""}>{R.esc(label)}</option>' for v, label in values)
        filters = ('<form class="filters" method="get" action="/markets" role="search">'
                   f'<input type="search" name="q" value="{html.escape(q)}" placeholder="Search symbol, name or '
                   'underlying" aria-label="Search">'
                   f'<select name="cls" aria-label="Asset class">{opt("cls", [(k, k.title()) for k in CLASS_FILTERS], cls)}'
                   f'</select><select name="state" aria-label="Research state">'
                   + opt("state", [(s, "All states" if s == "all" else R.STATE_DISPLAY[s][0]) for s in STATE_FILTERS],
                         state)
                   + '</select><button type="submit">Apply</button> <a class="btn" href="/markets">Reset</a></form>')
        body = ("<h1>Markets</h1>"
                '<p class="lede">Every instrument Atlas monitors, in two groups. Prices are the venue\'s latest mark '
                "(live / delayed / stale / unavailable); research uses completed daily bars only. Tick up to four "
                "rows and press Compare.</p>" + filters
                + '<form method="get" action="/compare">' + "".join(sections)
                + '<p class="row"><button type="submit">Compare selected</button>'
                  '<span class="k">2–4 instruments, rebased to 100.</span></p></form>'
                + R.strip_legend()
                + '<p class="k">Synthetic rows are demo data, not market prices. "not analysed" means no forecast '
                  "exists yet; it is not a signal.</p>")
        return self._page("Markets", body, "/markets", conn, flash)

    def _sym_cell(self, a) -> str:
        key = AssetKey.from_id(a.asset_id)
        sub = a.underlying or f"{a.asset_class} on {key.venue}, {key.quote_currency}"
        href = html.escape(f"/asset?asset_id={a.asset_id}")
        return (f'<a class="sym" href="{href}"><span class="t">{R.esc(key.symbol)}</span>'
                f'<small title="{html.escape(sub)}">{R.esc(sub)}</small></a>')

    def _sym_link(self, asset_id) -> str:
        key = AssetKey.from_id(asset_id)
        return f'<a class="sym" href="{html.escape(f"/asset?asset_id={asset_id}")}">{R.esc(key.symbol)}</a>'

    def _market_row(self, conn, a, by_h, q, now) -> list:
        key = AssetKey.from_id(a.asset_id)
        fresh = assess_freshness(conn, key, now, self.config.providers.enabled, self.config.data.stale_after_periods)
        provider, bars = (fresh.provider, load_series(conn, a.asset_id, fresh.provider, now)[-2:]) \
            if fresh.provider else (None, [])
        last = bars[-1] if bars else None
        if q:
            price = (f'{R.fmt_price(q["price"])}<div>' + R.quote_badge(q["state"]) + "</div>")
        elif last:
            price = f'{R.fmt_price(last.close)}<div class="k">close {R.esc(last.session_date)}</div>'
        else:
            price = '<span class="muted">no data</span><div>' + R.quote_badge(None) + "</div>"
        chg = R.change(bars[-1].close / bars[-2].close - 1) if len(bars) == 2 and bars[-2].close else R.change(None)
        data = ((R.data_badge(last.is_synthetic, last.data_status, quiet=True) if last
                 else R.data_badge(False, None, quiet=True))
                + f'<div class="k">{R.esc(fresh.state)}'
                + (", gaps not checked (calendar unverified)" if fresh.unverified_days else "") + "</div>")
        state = R.state_chip(_decision_state(by_h[1]), _decision_reason(by_h[1])) if 1 in by_h else "—"
        pick = (f'<input type="checkbox" name="ids" value="{html.escape(a.asset_id)}" '
                f'aria-label="Compare {html.escape(key.symbol)}">')
        return [pick, self._sym_cell(a), R.esc(R.type_label(a.instrument_type)), price, chg, data,
                R.horizon_strip(by_h) if by_h else '<span class="muted">not analysed</span>', state]

    # -- Compare ---------------------------------------------------------------
    def compare(self, conn, ids: list[str], rng: str = "1y") -> str:
        now = self.clock.now()
        days = RANGES.get(rng, 366)
        series, rows = [], []
        for aid in ids[:4]:
            try:
                key = AssetKey.from_id(aid)
            except Exception:
                continue
            _, bars = self._series(conn, key.asset_id, now)
            if days:
                cutoff = (now - timedelta(days=days)).date()
                bars = [b for b in bars if b.session_date >= cutoff]
            if len(bars) < 2:
                rows.append([self._sym_link(key.asset_id), "—", "—", "—", '<span class="muted">not enough data</span>'])
                continue
            base = bars[0].close
            series.append((key.symbol, [(b.session_date.isoformat(), b.close / base * 100) for b in bars]))
            peak, mdd = bars[0].close, 0.0
            for b in bars:
                peak = max(peak, b.close)
                mdd = min(mdd, b.close / peak - 1)
            periods = periods_per_year(key.asset_class, key.venue, instrument_type_for(conn, key))
            rows.append([self._sym_link(key.asset_id), R.change(bars[-1].close / base - 1),
                         R.esc(f"{self._rv(bars, 20, periods):.0%}" if self._rv(bars, 20, periods) else "—"),
                         R.change(mdd), R.esc(f"{bars[0].session_date} → {bars[-1].session_date}, {len(bars)} bars")])
        seg = "".join(f'<a href="/compare?{"&".join("ids=" + quote(i) for i in ids[:4])}&range={k}"'
                      + (' aria-current="true"' if k == rng else "") + f">{k.upper()}</a>" for k in RANGES)
        body = ("<h1>Compare</h1>"
                f'<p class="row"><span class="seg">{seg}</span><a href="/markets">← Markets</a></p>'
                + R.compare_chart(series)
                + "<h2>Over the window</h2>"
                + R.table(["Asset", "Return", "Volatility (20, ann.)", "Max drawdown", "Window"], rows))
        return self._page("Compare", body, "/markets", conn)

    # -- Asset detail ------------------------------------------------------------
    def asset(self, conn, asset_id: str, rng: str = "1y", flash: str | None = None) -> str:
        now = self.clock.now()
        try:
            key = AssetKey.from_id(asset_id)
            a = AssetRepository(conn).get(key.asset_id)
        except (AssetNotFound, Exception):
            return self._page("Unknown asset", '<h1>Unknown asset</h1><p class="empty">Not in the registry.</p>',
                              None, conn)
        provider, all_bars = self._series(conn, key.asset_id, now)
        days = RANGES.get(rng, 366)
        bars = [b for b in all_bars if b.session_date >= (now - timedelta(days=days)).date()] if days else all_bars
        if len(bars) < 2:
            bars = all_bars
        fresh = assess_freshness(conn, key, now, self.config.providers.enabled,
                                 self.config.data.stale_after_periods)
        cal = calendar_for(key.asset_class, key.venue)
        if bars:
            have = {b.session_date for b in bars}
            gaps = [d.isoformat() for d in cal.sessions(bars[0].session_date, bars[-1].session_date) if d not in have]
            chart = R.price_chart([(b.session_date.isoformat(), b.close) for b in bars], gaps, name=key.symbol)
            table = R.table(["Session", "Open", "High", "Low", "Close", "Volume"], [
                [R.esc(b.session_date), R.esc(R.fmt_price(b.open)), R.esc(R.fmt_price(b.high)),
                 R.esc(R.fmt_price(b.low)), R.esc(R.fmt_price(b.close)), R.esc(R.fmt_num(b.volume, 0))]
                for b in reversed(bars[-30:])], num_cols=(1, 2, 3, 4, 5))
            chart += f"<details><summary>Data table (last {min(30, len(bars))} bars)</summary>{table}</details>"
        else:
            chart = '<p class="empty">No observations stored for this asset yet.</p>'
        q = latest_quotes(conn, now).get(key.asset_id)
        dex = dex_for_venue(key.venue)
        ident = identity_for(dex, key.symbol) if dex is not None else None
        ident_html = ""
        if ident:
            ident_html = (R.esc(f"{ident.underlying} [{ident.status}]")
                          + f'<div class="k">{R.esc(ident.source)}</div>'
                          + "".join(f'<div class="k">{R.esc(c)}</div>' for c in ident.caveats))
        group_why = self._group_reason(conn, a)
        muted = a.asset_id in alerts.muted_assets(conn)
        facts = R.facts([
            ("Instrument", R.esc(f"{R.type_label(a.instrument_type)} · {a.asset_class} on {a.venue}, quoted in "
                                 f"{a.quote_currency}") + f'<div class="k">{R.esc(a.asset_id)}</div>'),
            *([("Tracks", ident_html)] if ident_html else []),
            ("Group", R.esc("Personal watchlist" if a.watch_group == "personal" else "Atlas discovered")
             + (f'<div class="k">{group_why}</div>' if group_why else "")),
            ("Quote", (f"{R.esc(R.fmt_price(q['price']))} " + R.quote_badge(q["state"], R.when(q["observed_at"]))
                       + f'<div class="k">{R.esc(q["provider"])} {R.esc((json.loads(q["detail_json"] or "{}")).get("pricing", ""))}</div>')
             if q else R.quote_badge(None)),
            ("Daily bars", (R.data_badge(all_bars[-1].is_synthetic, all_bars[-1].data_status) if all_bars else "")
             + " " + R.esc(f"from {provider or 'no provider'}, {fresh.state}, latest session "
                           f"{fresh.latest_session or '—'}, {fresh.sessions_behind} behind")),
            ("Calendar", R.esc(f"{cal.code}: {cal.note}")
             + (f'<div class="k">{fresh.unverified_days} recent weekdays are unconfirmed; gaps there are not '
                "assessed.</div>" if fresh.unverified_days else "")),
            ("Calendar version", R.esc(fresh.calendar_version or "—")),
            ("Alerts", R.esc("muted for this asset" if muted else "on for this asset (when alerts are on)") + " "
             + self._btn("unmute" if muted else "mute", "Unmute" if muted else "Mute", f"/asset?asset_id={a.asset_id}",
                         {"asset_id": a.asset_id})),
        ])
        forecasts = [f for f in latest_forecasts(conn, key.asset_id, limit=10)]
        forecasts.sort(key=lambda f: (f["horizon"], f["model_role"] != "active"))
        reasons = {f["state_reason"] for f in forecasts}
        shared = (next(iter(reasons)) if forecasts and len(reasons) == 1
                  and all(f["predicted_direction"] == "abstain" for f in forecasts) else None)
        blocks = ((f'<p class="lede">Every horizon abstains: {R.esc(shared)}.</p>' if shared else "")
                  + "".join(self._horizon_block(f, show_reason=shared is None) for f in forecasts)) or \
            '<p class="empty">No forecasts yet. Run analysis (Settings or atlas analyze).</p>'
        hist = forecast_history(conn, key.asset_id, 1, 15)
        hist_html = R.table(["As of", "State", "Direction", "Probability", "Ref. price"], [
            [R.when(h["as_of"]), R.state_chip(h["research_state"]),
             R.direction_tag(h["predicted_direction"], str(h["research_state"]).startswith("STRONG")),
             R.esc(f"{h['probability_up']:.2f} calibrated" if h["probability_up"] is not None else
                   "NOT CALIBRATED" if h["probability_status"] == "not_calibrated" else h["probability_status"]),
             R.esc(R.fmt_price(h["reference_price"]))] for h in hist])
        feats = ""
        if len(all_bars) >= 60:
            table_f = feature_table(all_bars, periods_per_year(
                key.asset_class, key.venue, instrument_type_for(conn, key)))
            snap = snapshot(all_bars, table_f, len(all_bars) - 1)
            reg = regimes(table_f, all_bars, len(all_bars) - 1)
            feats = (R.table(["Indicator", "Value"], [[R.esc(name), R.esc(R.fmt_num(val, 4)) if val is not None
                                                        else '<span class="muted">missing</span>']
                                                       for name, val in snap.values.items()], num_cols=(1,))
                     + R.facts([(str(k).replace("_", " "), R.esc(v)) for k, v in reg.items()]))
        seg = "".join(f'<a href="/asset?asset_id={quote(a.asset_id)}&range={k}"'
                      + (' aria-current="true"' if k == rng else "") + f">{k.upper()}</a>" for k in RANGES)
        h1 = next((f for f in forecasts if f["horizon"] == 1 and f["model_role"] == "active"), None)
        body = (f'<h1>{R.esc(key.symbol)} {R.state_chip(_decision_state(h1)) if h1 else ""}'
                f'{R.synthetic_badge(all_bars[-1].is_synthetic if all_bars else False)}</h1>'
                f'<p class="k">{R.esc(a.name or key.symbol)} · <a href="/markets">← Markets</a></p>' + facts
                + f'<h2>Price</h2><p class="row"><span class="seg">{seg}</span></p>' + chart
                + "<h2>Research (horizons 1–5)</h2>" + f'<div class="panel">{blocks}</div>'
                + "<h2>State history (h1)</h2>" + hist_html
                + "<h2>Indicators at the latest bar</h2>" + (feats or '<p class="empty">Needs 60 bars.</p>'))
        return self._page(key.asset_id, body, "/markets", conn, flash)

    def _group_reason(self, conn, a) -> str:
        if a.watch_group == "personal":
            rows = allocation.rows_for_asset(conn, a.asset_id)
            if rows:
                return R.esc("Owner list entr" + ("ies " if len(rows) > 1 else "y ")
                             + ", ".join(r["entry"] for r in rows) + ". " + _sentences(rows[0]["note"], 300))
            return R.esc("Added by the owner.")
        item = selection.latest_item(conn, a.asset_id)
        if item:
            return R.esc(f"Atlas selection {item['run_created_at'][:10]}: {item['decision']} — {item['reason']}")
        return ""

    @staticmethod
    def _horizon_block(f, show_reason: bool = True) -> str:
        n = f["horizon"]
        span = (f"{n} session{'s' if n > 1 else ''}" if f["horizon_unit"] == "session"
                else f"{n} day{'s' if n > 1 else ''} (UTC)")
        prob = (f"p(up) {f['probability_up']:.2f} calibrated" if f["probability_up"] is not None
                else "NOT CALIBRATED" if f["probability_status"] == "not_calibrated"
                else str(f["probability_status"]).replace("_", " "))
        if f["endpoint_session"]:
            when_line = f"Scored on the {f['endpoint_session']} close (after {R.when(f['evaluation_deadline'])})."
        else:
            when_line = "No endpoint."
        evidence = f.json("evidence_json") or []
        counter = f.json("counter_evidence_json") or []
        regime = f.json("regime_json") or {}
        directional = f["predicted_direction"] in ("up", "down")
        ends = R.invalidation_text(f.json("invalidation_json")) if directional else []
        detail = ""
        if evidence or counter:
            detail = (f"<details><summary>Evidence ({len(evidence)}) and counter-evidence ({len(counter)})</summary>"
                      + ("<p class=\"k\">For</p><ul>" + "".join(f"<li>{R.esc(e)}</li>" for e in evidence) + "</ul>"
                         if evidence else "")
                      + ("<p class=\"k\">Against</p><ul>" + "".join(f"<li>{R.esc(c)}</li>" for c in counter)
                      + "</ul>" if counter else "") + "</details>")
        assessments = regime.get("research_assessments", [])
        if assessments:
            detail += ('<details><summary>Integrated technical and quantitative research</summary><ul>'
                       + "".join(
                        f"<li><b>{R.esc(note['module'])} · {R.esc(note['status'])}</b>"
                        + (f" · {R.esc(note['direction'])}" if note.get("direction") != "unknown" else "")
                        + (f": {R.esc('; '.join(note['evidence'] + note['counter_evidence']))}"
                           if note.get("evidence") or note.get("counter_evidence") else "")
                        + (f" — {R.esc(note['note'])}" if note.get("note") else "")
                        + "</li>" for note in assessments)
                       + "</ul></details>")
        decision = _decision_state(f)
        internal = (f'<span class="k">classification {R.esc(f["research_state"])}</span>'
                    if str(decision).startswith("STRONG") else "")
        return ('<section class="horizon"><div class="head">'
                f'<b>h{n}</b><span class="k">{span}</span>'
                f'{R.state_chip(decision)}{internal}'
                f'{R.direction_tag(f["predicted_direction"], str(decision).startswith("STRONG"))}'
                f'<span class="k">{R.esc(prob)}</span>'
                f'<span class="k">model {R.esc(f["model_id"])} ({R.esc(f["model_role"])})</span></div>'
                f'<p class="k">{R.esc(when_line)}</p>'
                + (f"<p>{R.esc(_decision_reason(f))}</p>" if _decision_reason(f) and show_reason else "")
                + ("<ul>" + "".join(f"<li>{R.esc(e)}</li>" for e in ends) + "</ul>" if ends else "")
                + detail + "</section>")

    # -- Intelligence ----------------------------------------------------------
    def intelligence(self, conn, params: dict | None = None, flash: str | None = None) -> str:
        params = params or {}
        show = params.get("show", "signals")
        latest = self._latest(conn)
        assets = {a.asset_id: a for a in AssetRepository(conn).list()}
        rows = []
        for (aid, h), f in sorted(latest.items(), key=lambda kv: (_decision_state(kv[1]) == "NO_ACTION",
                                                                   kv[0][0], kv[0][1])):
            if aid not in assets or (show == "signals" and _decision_state(f) in
                                     ("NO_ACTION", "INSUFFICIENT_DATA", "LEGACY")):
                continue
            ev = f.json("evidence_json") or []
            ce = f.json("counter_evidence_json") or []
            rows.append([self._sym_cell(assets[aid]), R.esc(f"h{h}"), R.state_chip(_decision_state(f)),
                         R.direction_tag(f["predicted_direction"],
                                         str(_decision_state(f)).startswith("STRONG")),
                         R.esc(f"p(up) {f['probability_up']:.2f}" if f["probability_up"] is not None else
                               "NOT CALIBRATED" if f["probability_status"] == "not_calibrated"
                               else f["probability_status"]),
                         R.esc(_decision_reason(f)) + (f'<div class="k">+ {R.esc(ev[0])}</div>' if ev else "")
                         + (f'<div class="k">− {R.esc(ce[0])}</div>' if ce else ""),
                         R.when(f["as_of"])])
            if len(rows) >= 150:
                break
        seg = "".join(f'<a href="/intelligence?show={k}"' + (' aria-current="true"' if k == show else "")
                      + f">{label}</a>" for k, label in (("signals", "BUY / SELL / HOLD"), ("all", "All, incl. NO ACTION")))
        empty_note = ('<p class="empty">No BUY, SELL or HOLD research states. NO ACTION is the default when '
                      "evidence is insufficient, stale, conflicting or unvalidated.</p>")
        changes = state_changes(conn, 25, horizon=None)
        sel = selection.summary(conn)
        sel_html = self._selection_html(sel)
        imports = trader_research.recent_imports(conn, 20)
        studies = trader_research.recent_studies(conn, 20)
        traders_html = (
            '<p class="k">Traders are chosen by the owner. Legend has no public data API and its Terms forbid '
            "automated access, so Atlas reads the same on-chain activity from Hyperliquid's public data for an "
            "address you supply: <code>bin/atlas traders fetch 0x… --name label</code>. Research only. No "
            "ranking, no copying, no orders; derived features stay inactive until independently validated.</p>"
            + '<p class="k"><b>Imports</b></p>'
            + R.table(["Trader", "Source", "Imported", "Accepted", "Note"], [
                [R.esc(i["trader_id"]), R.esc(i["source"]), R.when(i["imported_at"]), R.esc(i["rows_accepted"]),
                 R.esc((i["note"] or "")[:120])] for i in imports])
            + '<p class="k"><b>Descriptive studies</b></p>'
            + R.table(["Trader", "Features", "Trades", "Closed", "Long share", "Median hold (days)", "Top assets"], [
                [R.esc(s["trader_id"]), R.esc(s["feature_status"])]
                + [R.esc(json.loads(s["payload_json"]).get(k)) for k in
                   ("trades", "closed_trades", "long_share", "median_holding_days")]
                + [R.esc(", ".join(a.split(":")[2] for a, _ in (json.loads(s["payload_json"]).get("asset_preferences")
                                                               or [])[:4]))] for s in studies[:10]]))
        body = ("<h1>Intelligence</h1>"
                '<p class="lede">Deterministic research states with their supporting and opposing evidence. HOLD '
                "applies to an existing simulated position only; a bearish view is not an exit instruction.</p>"
                f'<p class="row"><span class="seg">{seg}</span></p>'
                + (R.table(["Asset", "H", "State", "Direction", "Probability", "Why", "As of"], rows)
                   if rows else empty_note)
                + "<h2>State changes</h2>"
                + R.table(["Asset", "Horizon", "Change", "Ref. price", "As of"], [
                    [self._sym_link(c["asset_id"]), R.esc(f"h{c['horizon']}"),
                     R.state_chip(c["prev_state"]) + " → " + R.state_chip(c["research_state"]),
                     R.esc(R.fmt_price(c["reference_price"])), R.when(c["as_of"])] for c in changes])
                + '<h2 id="selection">Atlas selection</h2>' + sel_html
                + "<h2>Selected-trader research</h2>" + traders_html)
        return self._page("Intelligence", body, "/intelligence", conn, flash)

    def _selection_html(self, sel: dict, verbose: bool = True) -> str:
        run = sel["run"]
        if run is None:
            return ('<p class="empty">No discovery run yet. It runs daily in the background once the personal '
                    "allocation is confirmed, or on demand from Settings.</p>")
        params = json.loads(run["params_json"])
        weights = ", ".join(f"{k.replace('_', ' ')} {v:.0%}" for k, v in params.get("weights", {}).items())
        head = R.facts([
            ("Run", R.esc(f"{run['run_id']} · {run['status']} · {run['created_at'][:16]} UTC · rules "
                          f"{run['rules_version']}")),
            ("Funnel", R.esc(f"{run['universe']} live markets → {run['eligible']} eligible → {run['selected']} "
                             "selected")),
            ("Weights", R.esc(weights)),
            *([("Limitation", R.esc(run["limitation"]))] if run["limitation"] else []),
        ])
        rows = []
        for i in sel["items"]:
            if not verbose and i["decision"] not in ("add", "keep", "drop"):
                continue
            comps = (i["components"] or {}).get("components") or {}
            comp = ", ".join(f"{k.replace('_', ' ')} {v['pctile']:.2f}" for k, v in comps.items())
            tracks = (i["components"] or {}).get("underlying") or ""
            rows.append([R.esc(i["provider_symbol"]) + (f'<div class="k">{R.esc(_sentences(tracks, 90))}</div>'
                                                        if tracks else ""), R.esc(i["decision"]),
                         R.esc(f"{i['score']:.3f}" if i["score"] is not None else "—"),
                         R.esc(i["reason"]) + (f"<details><summary>components (percentile)</summary>"
                                               f'<p class="k">{R.esc(comp)}</p></details>' if comp else "")])
        return head + R.table(["Market", "Decision", "Score", "Reason"], rows)

    # -- Performance -----------------------------------------------------------
    def _accuracy_body(self, conn) -> str:
        out = []
        for g in accuracy_by_segment(conn):
            rep = g["report"]
            out.append([R.esc(g["asset_class"]), R.esc(g["horizon"]), R.esc(g["model"]),
                        R.esc(R.fmt_num(rep.accuracy, 3)),
                        R.esc(str(rep.accuracy_ci) if rep.accuracy_ci else None), R.esc(rep.evaluated),
                        R.esc(R.fmt_num(rep.coverage, 2)), R.esc(R.fmt_num(rep.brier, 4)),
                        R.esc(R.fmt_num(rep.calibration_error, 4)),
                        "SPARSE" if rep.sparse else "ok"])
        by_status = summarise(conn).by_status
        statuses = ("resolved", "missing", "expired", "void", "invalidated", "abstained")
        evals = recent_runs(conn, 20)
        return ('<h2>Forecast accuracy</h2><p class="k">Directional accuracy of resolved forecasts. Neutral outcomes '
                'are excluded and reported separately; sparse segments must not be interpreted. Probabilities are '
                "shown only where calibrated out of sample; otherwise NOT CALIBRATED.</p>"
                + R.table(["Class", "H", "Model", "Accuracy", "95% CI", "Scored", "Coverage", "Brier",
                           "Calib. error", "Samples"], out)
                + "<h2>Outcomes by status (active forecasts)</h2>"
                + R.table(["Status", "Count", "Scored"],
                          [[R.esc(st), R.esc(by_status.get(st, 0)), "yes" if st == "resolved" else "no"]
                           for st in statuses])
                + '<p class="k">missing = the endpoint bar is absent although later data exists; expired = no '
                  'data arrived at or after the endpoint within the grace period; void = a corporate action with no '
                  'known price factor falls inside the forecast window. Only resolved outcomes are scored.</p>'
                + "<h2>Evaluation runs (purged walk-forward; baselines on identical samples)</h2>"
                + R.table(["Run", "When", "Class", "H", "Samples", "Status"],
                          [[R.esc(e["run_id"]), R.when(e["created_at"]), R.esc(e["asset_class"]), R.esc(e["horizon"]),
                            R.esc(e["samples"]), R.esc(e["status"])] for e in evals]))

    def accuracy(self, conn) -> str:
        return self._page("Accuracy", "<h1>Accuracy</h1>" + self._accuracy_body(conn), "/performance", conn)

    def _portfolio_body(self, conn) -> str:
        s = ledger.summary(conn, self.clock.now(), self.config.data.stale_after_periods)
        if not s.get("initialised"):
            return ('<h2>Simulated portfolio <span class="tag">simulation</span></h2><p class="empty">No paper '
                    "account initialised. Run <code>bin/atlas sim init</code>.</p>")
        eq = ledger.equity_curve(conn)
        return ('<h2>Simulated portfolio <span class="tag">simulation</span></h2>'
                '<div class="grid">'
                + R.card("Equity", R.fmt_money(s["equity"]),
                         [f"start {R.fmt_money(s['starting_balance'])} · return {R.fmt_pct(s['total_return'])}",
                          f"drawdown {R.fmt_pct(-s['drawdown'])}"])
                + R.card("Cash", R.fmt_money(s["cash"]), [f"positions {R.fmt_money(s['positions_value'])}",
                                                          f"exposure {R.fmt_num(s['exposure_pct'])}%"])
                + R.card("P&L", R.fmt_money(s["realised"] + s["unrealised"]),
                         [f"realised {R.fmt_money(s['realised'])}", f"unrealised {R.fmt_money(s['unrealised'])}"])
                + R.card("Costs", None, [f"fees {s['costs']['fees_bps']} bps · spread {s['costs']['spread_bps']} bps",
                                         f"slippage {s['costs']['slippage_bps']} bps"])
                + "</div>"
                + "<h2>Equity</h2>" + (R.sparkline(eq) if len(eq) >= 2 else
                                       f'<p class="empty">{len(eq)} equity mark{"" if len(eq) == 1 else "s"} so far; '
                                       "the chart needs two. Record one with atlas sim mark.</p>")
                + "<h2>Open positions</h2>"
                + R.table(["Asset", "Qty", "Entry", "Mark", "Value", "Unrealised", "Note", ""], [
                    [R.esc(p["asset_id"]), R.esc(R.fmt_num(p["qty"])), R.esc(R.fmt_num(p["entry_price"], 4)),
                     R.esc(R.fmt_num(p["mark_price"], 4)), R.esc(R.fmt_money(p["market_value"])),
                     R.esc(R.fmt_money(p["unrealised_pnl"])), R.esc(p["note"]) if p["note"] else "",
                     self._btn("sim-close", "Close (simulated)", "/performance", {"position_id": p["id"]})
                     if p.get("id") is not None else ""]
                    for p in s["positions"]])
                + "<h2>Closed positions</h2>"
                + R.table(["Asset", "Entry", "Exit", "Realised", "Forecast"], [
                    [R.esc(p["asset_id"]), R.esc(p["entry_session"]), R.esc(p["exit_session"]),
                     R.esc(R.fmt_money(p["realized_pnl"])), R.esc(p["forecast_id"])]
                    for p in ledger.closed_positions(conn, 50)])
                + f'<p class="k">{R.esc(s["note"])}. Benchmark: '
                + (R.esc(f'{s["benchmark"]["return"]:+.2%} ({s["benchmark"]["asset_id"]})')
                   if s["benchmark"].get("available") else "unavailable (none configured)")
                + ". Forecast accuracy and simulated profitability are measured separately.</p>")

    def portfolio(self, conn) -> str:
        body = self._portfolio_body(conn).replace("<h2>Simulated portfolio", "<h1>Paper portfolio", 1)
        body = body.replace("</span></h2>", "</span></h1>", 1)
        return self._page("Paper portfolio", body, "/performance", conn)

    def performance(self, conn, flash: str | None = None) -> str:
        body = ("<h1>Performance</h1>"
                '<p class="lede">How the research has done on unseen data, and how a simulated portfolio following it '
                "would have done. The two are kept separate.</p>"
                + self._accuracy_body(conn) + self._portfolio_body(conn))
        return self._page("Performance", body, "/performance", conn, flash)

    def traders(self, conn) -> str:
        return self.intelligence(conn)

    # -- Notifications -----------------------------------------------------------
    def notifications(self, conn, flash: str | None = None) -> str:
        feed = alerts.notification_feed(conn, 100)
        rows, classes = [], []
        for n in feed:
            p = n["payload"]
            what = (R.state_chip(n["state"]) if n["kind"] == "state" else R.esc(n["display_state"]))
            detail = (p.get("state_reason") or p.get("condition") or p.get("body") or "")
            delivery = ("delivered" if n["delivered"] else f"not sent ({n['suppressed'] or n['error'] or '—'})")
            rows.append([R.when(n["created_at"]), R.esc(n["kind"]),
                         self._sym_link(n["asset_id"]) if n["asset_id"].count(":") == 3 else R.esc(n["asset_id"]),
                         what + (f' <span class="k">h{n["horizon"]}</span>' if n["horizon"] else ""),
                         R.esc(str(detail)[:200]), R.esc(delivery)])
            classes.append("unread" if n["unread"] else "")
        body = ("<h1>Notifications</h1>"
                '<p class="lede">Every research alert, invalidation and test, newest first. macOS notifications are '
                "sent only for validated BUY/SELL; the rest are kept here.</p>"
                + f'<p class="row">{self._btn("notifications-read", "Mark all as read", "/notifications")}'
                  '<a class="btn" href="/settings#alerts">Alert settings</a></p>'
                + R.table(["When", "Kind", "Asset", "State", "Detail", "Delivery"], rows, row_classes=classes))
        return self._page("Notifications", body, "/notifications", conn, flash)

    # -- Settings --------------------------------------------------------------
    def settings(self, conn, flash: str | None = None) -> str:
        prefs = self.prefs(conn)
        c = self.config
        rows = [
            ["watchlist.max_assets", str(c.watchlist.max_assets), "hard cap 50: 40 personal + 10 Atlas-selected"],
            ["providers.enabled", ", ".join(c.providers.enabled), "fixture = synthetic demo assets only"],
            ["providers.tiingo_plan", c.providers.tiingo_plan, "Tiingo needs a Power plan (storage/backtesting terms)"],
            ["service intervals (min)", f"ingest {c.service.ingest_interval_minutes}, analysis "
                                        f"{c.service.analysis_interval_minutes}, discovery "
                                        f"{c.service.discovery_interval_minutes}", "background service"],
            ["resource reduction", f"battery {c.service.reduce_on_battery}, memory {c.service.reduce_on_memory_pressure}", ""],
            ["alerts (config default)", "enabled" if c.alerts.enabled else "disabled",
             f"cooldown {c.alerts.cooldown_minutes} min, quiet {c.alerts.quiet_start}–{c.alerts.quiet_end}"],
            ["AI", f"ollama {'on' if c.ai.ollama_enabled else 'off'}, claude "
                   f"{'on' if c.ai.claude_enabled else 'off'}", "optional; no paid AI"],
            ["paper account", f"fees {c.sim.fees_bps} / spread {c.sim.spread_bps} / slip {c.sim.slippage_bps} bps",
             "hypothetical"],
        ]
        form = (f'<form method="post" action="/settings" class="filters">'
                f'<input type="hidden" name="token" value="{self.token}">'
                f'<label class="k">Class filter <select name="class_filter">'
                + "".join(f'<option value="{v}"{" selected" if prefs["class_filter"] == v else ""}>{v}</option>'
                          for v in ("all", "stock", "crypto"))
                + '</select></label> <label class="k">State filter <select name="state_filter">'
                + "".join(f'<option value="{v}"{" selected" if prefs["state_filter"] == v else ""}>{v}</option>'
                          for v in STATE_FILTERS)
                + '</select></label> <button type="submit">Save view settings</button></form>')
        jobs = ("".join(f'<p class="flash">{R.esc(k)}: {R.esc(v)}</p>' for k, v in self.jobs.items())
                if self.jobs else "")
        body = ("<h1>Settings</h1>" + jobs
                + '<h2 id="allocation">Personal allocation (40)</h2>' + self._allocation_html(conn)
                + '<h2 id="atlas">Atlas-selected group (10)</h2>' + self._atlas_settings_html(conn)
                + '<h2 id="alerts">Alerts and notifications</h2>' + self._alerts_html(conn)
                + '<h2 id="service">Background monitoring</h2>' + self._service_html(conn)
                + '<h2 id="providers">Data providers</h2>' + self._providers_html(conn)
                + "<h2>View settings (stored locally)</h2>" + form
                + "<h2>Configuration</h2><p class=\"k\">Validated on load from "
                f"<code>{R.esc(str(c.source or 'built-in defaults'))}</code>; edit the TOML file and restart.</p>"
                + R.table(["Setting", "Value", "Note"], [[R.esc(a), R.esc(b), R.esc(d)] for a, b, d in rows])
                + _calendar_section())
        return self._page("Settings", body, "/settings", conn, flash)

    def _allocation_html(self, conn) -> str:
        rep = allocation.report(conn)
        resolve_btn = self._btn("allocation-resolve", "Resolve the list against live metadata", "/settings#allocation")
        if not rep["entries"]:
            return ('<p class="k">The owner list from the directive has not been resolved yet. Resolving reads '
                    "Hyperliquid's public market list (and CoinGecko for coin names); nothing is added until you "
                    f"confirm.</p><p>{resolve_btn}</p>")
        head = R.facts([
            ("Status", R.esc(f"{rep['entries']} entries → {rep['distinct_instruments']} distinct instruments; "
                             f"{rep['needs_decision']} need a decision; {rep['awaiting_confirmation']} awaiting "
                             f"confirmation; {rep['on_watchlist']} on the watchlist; target {rep['target']}; "
                             f"final: {'yes' if rep['final'] else 'no'}")),
        ])
        qs = ("<ul>" + "".join(f"<li>{R.esc(q)}</li>" for q in rep["questions"]) + "</ul>") if rep["questions"] else ""
        rows = []
        for r in rep["rows"]:
            actions = ""
            if r["status"] in allocation.DECISION_STATUSES or (r["status"] in ("resolved", "alias")
                                                                and not r["confirmed_at"]):
                coins = [cand["coin"] for cand in r["candidates"] if cand.get("coin") and not cand.get("delisted")]
                if r["provider_symbol"] and r["provider_symbol"] not in coins:
                    coins.insert(0, r["provider_symbol"])
                if coins:
                    actions += (f'<form class="inline" method="post" action="/action/allocation-choose">'
                                f'<input type="hidden" name="token" value="{self.token}">'
                                f'<input type="hidden" name="return_to" value="/settings#allocation">'
                                f'<input type="hidden" name="entry" value="{html.escape(r["entry"])}">'
                                f'<select name="market" aria-label="Market for {html.escape(r["entry"])}">'
                                + "".join(f'<option>{html.escape(cn)}</option>' for cn in coins)
                                + "</select> <button type=\"submit\">Use</button></form> ")
            if r["status"] != "removed":
                actions += self._btn("allocation-remove", "Remove", "/settings#allocation", {"entry": r["entry"]},
                                     "danger")
            rows.append([R.esc(r["position"]), R.esc(r["entry"]), R.esc(r["status"]),
                         R.esc("confirmed" if r["confirmed_at"] else "proposed"),
                         R.esc(r["provider_symbol"]), R.esc(R.type_label(r["instrument_type"])),
                         R.esc(_sentences(r["note"], 240)), actions])
        confirm = self._btn("allocation-confirm", "Confirm all resolved proposals and add them to the watchlist",
                            "/settings#allocation", cls="primary")
        cg = ('<p class="k">Coin-name checks: data provided by CoinGecko (attribution required by its API terms).</p>'
              if any(isinstance((r["evidence"] or {}).get("name_lookup"), dict) for r in rep["rows"]) else "")
        cols = ["#", "Entry", "Status", "Decision", "Market", "Type", "Evidence", ""]
        open_rows = [row for row, r in zip(rows, rep["rows"]) if r["status"] in allocation.DECISION_STATUSES
                     or (r["status"] in ("resolved", "alias") and not r["confirmed_at"])]
        return (head + (f"<p><b>Questions for you</b></p>{qs}" if qs else "")
                + f'<p class="row">{confirm} {resolve_btn}</p>'
                + ("<p><b>Needs your decision</b></p>" + R.table(cols, open_rows) if open_rows else "")
                + f"<details><summary>All {len(rows)} entries with evidence</summary>" + R.table(cols, rows)
                + "</details>" + cg)

    def _atlas_settings_html(self, conn) -> str:
        auto = selection.auto_manage_enabled(conn)
        toggle = self._btn("auto-off" if auto else "auto-on", "Turn auto-management off" if auto
                           else "Turn auto-management on", "/settings#atlas")
        pend = selection.pending_run(conn)
        run_btn = self._btn("atlas-select", "Run discovery now", "/settings#atlas")
        out = (f'<p class="k">Auto-management is <b>{"on" if auto else "off"}</b>. When on, the background service '
               "applies each daily selection to the Atlas group (never to your personal group); when off, each "
               f"selection waits here for your approval.</p><p class=\"row\">{toggle} {run_btn}</p>")
        if pend:
            out += (f"<p><b>Proposal waiting</b> ({R.when(pend['created_at'])}): {pend['selected']} selected of "
                    f"{pend['eligible']} eligible.</p><p class=\"row\">"
                    + self._btn("atlas-apply", "Apply to the Atlas group", "/settings#atlas",
                                {"run_id": pend["run_id"]}, "primary") + " "
                    + self._btn("atlas-reject", "Reject", "/settings#atlas", {"run_id": pend["run_id"]}) + "</p>"
                    + self._selection_html(selection.summary(conn, pend["run_id"]), verbose=False))
        else:
            out += '<p class="k">No proposal waiting. Full history and reasons: <a href="/intelligence#selection">' \
                   "Intelligence › Atlas selection</a>.</p>"
        return out

    def _alerts_html(self, conn) -> str:
        cfg = alerts.AlertConfig(self.config.alerts.enabled)
        on = alerts.alerts_enabled(conn, cfg)
        perm = alerts.permission_status(conn)
        muted = sorted(alerts.muted_assets(conn))
        a = self.config.alerts
        return (R.facts([
            ("Alerts", R.esc("on — macOS notifications for validated BUY/SELL only" if on else "off") + " "
             + self._btn("alerts-off" if on else "alerts-on", "Turn off" if on else "Turn on", "/settings#alerts")),
            ("Permission", R.esc(f"{perm['status']}: {perm['detail']}") + " "
             + self._btn("test-notification", "Send a test notification", "/settings#alerts")),
            ("Quiet hours / cooldown", R.esc(f"{a.quiet_start}–{a.quiet_end} local; {a.cooldown_minutes} min between "
                                             "repeats of an unchanged state (config file)")),
            ("Never alerts", R.esc("NO ACTION; HOLD (unless notify_hold in config); stale data or expired forecasts; "
                                   "uncalibrated probabilities are shown as NOT CALIBRATED")),
            ("Muted assets", (" ".join(self._sym_link(m) + " " + self._btn("unmute", "Unmute", "/settings#alerts",
                                                                          {"asset_id": m}) for m in muted)
                              if muted else R.esc("none (mute from an asset's page)"))),
        ]))

    def _service_html(self, conn) -> str:
        snap = health.snapshot(conn, self.data_dir, self.config)
        btn = self._btn("resume", "Resume", "/settings#service") if snap["paused"] else \
            self._btn("pause", "Pause", "/settings#service")
        return R.facts([
            ("Status", R.esc(("running" if snap["running"] else "not running")
                             + ("; paused" if snap["paused"] else "")
                             + f"; last tick {R.when(snap['last_tick'])}; "
                             f"last ingest {R.when(snap['last_ingest'])}; last discovery "
                             f"{R.when(snap.get('last_discovery'))}") + " " + btn + " "
             + self._btn("analyze", "Run analysis now", "/settings#service")),
            ("Start at login", R.esc(("installed" if snap["launchagent"].get("installed") else "not installed")
                                     + " — install with: bin/atlas service install --approve; remove with: "
                                       "bin/atlas service uninstall. Closing this window does not stop monitoring.")),
            ("Failures", R.esc(", ".join(f"{k} {v}" for k, v in snap["failures"].items() if v) or "none")),
            ("Resources", R.esc(f"{snap['resources']['rss_mb']} MB resident (this process), load "
                                f"{', '.join(map(str, snap['resources']['load_avg'])) or '—'}, "
                                + _battery_text(snap["resources"]["battery"]))),
        ])

    def _providers_html(self, conn) -> str:
        from ..providers import REGISTERED

        snap = {p["provider"]: p for p in health.snapshot(conn, self.data_dir, self.config)["providers"]}
        rows = []
        for name, cls in REGISTERED.items():
            try:
                info = cls().info()
                state, note = info.state, info.note
            except Exception as exc:  # a broken optional provider must not break the page
                state, note = "error", f"{type(exc).__name__}"
            st = snap.get(name) or {}
            rows.append([R.esc(name), R.esc("yes" if name in self.config.providers.enabled else "no"), R.esc(state),
                         R.when(st.get("last_success_at")), R.esc(st.get("last_error") or "—"), R.esc(note)])
        return (R.table(["Provider", "Enabled", "State", "Last success", "Last error", "Note"], rows)
                + '<p class="k">Hyperliquid public Info API: read-only, no account or key; trade.xyz markets are priced '
                  "by an internal oracle outside the underlying's hours (weekend bars are excluded). Tiingo: your own key "
                  "in the macOS Keychain and a Power plan. Legend: inactive (docs/providers/legend.md).</p>")

    def health_json(self, conn) -> dict:
        snap = health.snapshot(conn, self.data_dir, self.config)
        snap["launchagent"] = __import__("market_intelligence.service.launchagent",
                                         fromlist=["status"]).status()
        return snap

    # -- actions -------------------------------------------------------------
    def _background(self, name: str, fn) -> str:
        with self._lock:
            if str(self.jobs.get(name, "")).startswith("running"):
                return f"{name} is already running"
            self.jobs[name] = f"running since {self.clock.now():%H:%M:%S} UTC"

        def run():
            c = self.conn()
            try:
                self.jobs[name] = "done: " + str(fn(c))[:300]
            except Exception as exc:  # report, never crash the server
                self.jobs[name] = f"failed: {type(exc).__name__}: {exc}"[:300]
            finally:
                c.close()

        threading.Thread(target=run, daemon=True).start()
        return f"{name} started in the background; this page shows the result when it finishes"

    def action(self, conn, name: str, values: dict) -> tuple[int, str]:
        if values.get("token") != self.token:
            return HTTPStatus.FORBIDDEN, "invalid action token"
        now = self.clock.now()
        svc = Service(conn, self.config, self.clock, notifier=None, sleep=lambda s: None,
                      reduce_check=lambda c: (False, ""))
        if name == "pause":
            svc.pause("dashboard")
            return HTTPStatus.OK, "service paused"
        if name == "resume":
            svc.resume()
            return HTTPStatus.OK, "service resumed"
        if name == "analyze":
            from ..forecasts.engine import AnalysisSettings, analyze
            keys = [AssetKey.from_id(a.asset_id) for a in AssetRepository(conn).list()[:50]]
            rep = analyze(conn, keys, now, AnalysisSettings.from_config(self.config))
            return HTTPStatus.OK, f"analysis run {rep.run_id}: {rep.created} forecasts"
        if name == "sim-close":
            pid = int(values.get("position_id", "0"))
            res = ledger.close_position(conn, pid, now, approve=True)
            return HTTPStatus.OK, f"closed simulated position {pid} at {res['fill_price']:.4f}"
        if name in ("alerts-on", "alerts-off"):
            alerts.set_alerts_enabled(conn, name == "alerts-on", now)
            return HTTPStatus.OK, "alerts " + ("on (validated BUY/SELL only)" if name == "alerts-on" else "off")
        if name == "test-notification":
            out = alerts.send_test(conn, alerts.MacNotifier(), now)
            return HTTPStatus.OK, ("test notification sent" if out["delivered"]
                                   else f"test notification failed: {out['error']}")
        if name in ("mute", "unmute"):
            aid = AssetKey.from_id(values.get("asset_id", "")).asset_id
            AssetRepository(conn).get(aid)
            alerts.set_muted(conn, aid, name == "mute", now)
            return HTTPStatus.OK, f"{aid} {'muted' if name == 'mute' else 'unmuted'}"
        if name == "notifications-read":
            alerts.mark_all_read(conn, now)
            return HTTPStatus.OK, "all notifications marked as read"
        if name == "allocation-confirm":
            out = allocation.confirm(conn, None, now, approve=True, actor="owner (dashboard)",
                                     max_assets=self.config.watchlist.max_assets)
            return HTTPStatus.OK, (f"confirmed {len(out['confirmed'])}, added {len(out['added'])}; still need a "
                                   f"decision: {', '.join(out['needs_decision']) or 'none'}")
        if name == "allocation-remove":
            allocation.remove_entry(conn, values.get("entry", ""), now, actor="owner (dashboard)")
            return HTTPStatus.OK, f"{values.get('entry', '').upper()} removed from the owner list"
        if name == "allocation-choose":
            from ..providers.hyperliquid import HyperliquidProvider

            cat = HyperliquidProvider().catalogue(refresh=True)
            out = allocation.choose(conn, values.get("entry", ""), cat, values.get("market", ""), now,
                                    actor="owner (dashboard)")
            return HTTPStatus.OK, f"{out['entry']} → {out['asset_id']} (confirm to add it to the watchlist)"
        if name == "allocation-resolve":
            def resolve(c):
                from ..providers.coingecko import search_names
                from ..providers.hyperliquid import HyperliquidProvider

                res = allocation.resolve_entries(allocation.owner_entries(c), HyperliquidProvider().catalogue(True),
                                                 search_names)
                o = allocation.store(c, res, self.clock.now())
                return f"{o['written']} proposals stored, {o['kept_confirmed']} confirmed kept"
            return HTTPStatus.OK, self._background("allocation-resolve", resolve)
        if name == "atlas-select":
            def discover(c):
                from ..providers.hyperliquid import HyperliquidProvider

                s = selection.run_selection(c, HyperliquidProvider(), self.clock.now())
                return f"run {s['run']['run_id']}: {s['run']['selected']} selected of {s['run']['eligible']} eligible"
            return HTTPStatus.OK, self._background("atlas-select", discover)
        if name == "atlas-apply":
            out = selection.apply_run(conn, values.get("run_id", ""), now, approve=True, applied_by="owner (dashboard)",
                                      max_assets=self.config.watchlist.max_assets)
            return HTTPStatus.OK, f"Atlas group: +{len(out['added'])} −{len(out['removed'])}, {len(out['skipped'])} skipped"
        if name == "atlas-reject":
            selection.reject_run(conn, values.get("run_id", ""), now)
            return HTTPStatus.OK, "proposal rejected; the Atlas group is unchanged"
        if name in ("auto-on", "auto-off"):
            selection.set_auto_manage(conn, name == "auto-on", now)
            return HTTPStatus.OK, f"Atlas auto-management {'on' if name == 'auto-on' else 'off'}"
        return HTTPStatus.NOT_FOUND, "unknown action"


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def _battery_text(b: dict) -> str:
    if not b or b.get("percent") is None:
        return "battery: not reported (no battery or not macOS)"
    return f"battery {b['percent']}%" + (", on battery power" if b.get("on_battery") else ", on mains power")


def _sentences(text: str | None, limit: int) -> str:
    """Whole sentences up to `limit` characters (never cut mid-word)."""
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text.rfind(". ", 0, limit)
    return text[:cut + 1] if cut > 0 else text[:limit].rsplit(" ", 1)[0] + "…"


def _calendar_section() -> str:
    rows = [[R.esc(c["calendar"]), R.esc(c["status"]),
             '<span class="nw">' + R.esc(f'{c["verified_from"]} to {c["verified_to"]}' if c["verified_from"] else
                                         ("continuous" if c["calendar"].startswith("CRYPTO") else "none")) + "</span>",
             str(len(c["early_closes"])), R.esc(f'{c["hours"]}. {c["note"]}')] for c in calendars.coverage()]
    return ("<h2>Trading calendars</h2><p class=\"k\">Version <code>"
            + R.esc(calendars.calendar_version()) + "</code>. Outside the verified range, and on unverified "
            "exchanges, weekdays are not treated as confirmed sessions: forecasts abstain and gaps are not "
            "assessed. Sources: docs/calendars.md.</p>"
            + R.table(["Calendar", "Status", "Verified range", "Early closes", "Hours and limitations"], rows,
                      num_cols=(3,)))


def allowed_hosts(port: int) -> set[str]:
    hosts = {f"{name}:{port}" for name in LOOPBACK_NAMES}
    return hosts | set(LOOPBACK_NAMES) if port == 80 else hosts


def request_refusal(headers, port: int) -> str | None:
    """Why a request must be refused (Host/Origin checks), or None if acceptable."""
    hosts = allowed_hosts(port)
    if (headers.get("Host") or "").strip().lower() not in hosts:
        return "request refused: unexpected Host header (the dashboard answers on loopback only)"
    origin = headers.get("Origin")
    if origin is not None and origin.strip().lower() not in {f"http://{h}" for h in hosts}:
        return "request refused: cross-origin request"
    return None


def _safe_return(path: str | None) -> str | None:
    """Only same-site absolute paths (never //host or a scheme) are followed after an action."""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path or "\r" in path or "\n" in path:
        return None
    return path[:300]


def make_handler(dash: Dashboard):
    class Handler(BaseHTTPRequestHandler):
        server_version = "AtlasUI/1"

        def _refused(self) -> bool:
            why = request_refusal(self.headers, self.server.server_address[1])
            if why:
                self._send(HTTPStatus.FORBIDDEN, why, "text/plain; charset=utf-8")
            return why is not None

        def log_message(self, fmt, *args):  # keep the console quiet; service logs are separate
            return

        def _send(self, code, body: str, ctype="text/html; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; "
                             "script-src 'unsafe-inline'; img-src 'self' data:; form-action 'self'; "
                             "frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, location: str):
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            if self._refused():
                return
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            params = {k: v[0] for k, v in qs.items()}
            flash = params.get("msg")
            conn = dash.conn()
            try:
                if url.path == "/":
                    return self._send(200, dash.overview(conn, flash))
                if url.path == "/markets":
                    return self._send(200, dash.markets(conn, params, flash))
                if url.path == "/compare":
                    return self._send(200, dash.compare(conn, qs.get("ids", []), params.get("range", "1y")))
                if url.path == "/asset":
                    return self._send(200, dash.asset(conn, params.get("asset_id", ""), params.get("range", "1y"),
                                                      flash))
                if url.path == "/intelligence":
                    return self._send(200, dash.intelligence(conn, params, flash))
                if url.path == "/performance":
                    return self._send(200, dash.performance(conn, flash))
                if url.path == "/accuracy":
                    return self._send(200, dash.accuracy(conn))
                if url.path == "/portfolio":
                    return self._send(200, dash.portfolio(conn))
                if url.path == "/traders":
                    return self._send(200, dash.traders(conn))
                if url.path == "/notifications":
                    return self._send(200, dash.notifications(conn, flash))
                if url.path == "/settings":
                    return self._send(200, dash.settings(conn, flash))
                if url.path == "/health":
                    return self._send(200, json.dumps(dash.health_json(conn), indent=2), "application/json")
                return self._send(404, R.page("Not found", "<h1>Not found</h1>"))
            except Exception as exc:  # show the error, never fake data
                return self._send(500, R.page("Error", f'<h1>Error</h1><p class="empty">{R.esc(type(exc).__name__)}: '
                                                        f"{R.esc(exc)}</p>"))
            finally:
                conn.close()

        def do_POST(self):
            if self._refused():
                return
            url = urlparse(self.path)
            length = min(int(self.headers.get("Content-Length") or 0), 10_000)
            values = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode("utf-8", "replace")).items()}
            conn = dash.conn()
            try:
                if url.path == "/settings":
                    if values.get("token") != dash.token:
                        return self._send(HTTPStatus.FORBIDDEN, "invalid action token", "text/plain")
                    dash.save_prefs(conn, values)
                    return self._redirect("/settings")
                name = url.path.rsplit("/", 1)[-1]
                try:
                    code, msg = dash.action(conn, name, values)
                except Exception as exc:  # an owner action that fails is reported, not hidden
                    code, msg = HTTPStatus.BAD_REQUEST, f"{type(exc).__name__}: {exc}"
                back = _safe_return(values.get("return_to"))
                if back and code != HTTPStatus.FORBIDDEN:
                    path, _, frag = back.partition("#")
                    sep = "&" if "?" in path else "?"
                    return self._redirect(f"{path}{sep}msg={quote(str(msg)[:300])}" + (f"#{frag}" if frag else ""))
                return self._send(code, msg, "text/plain")
            finally:
                conn.close()

    return Handler


def make_server(data_dir, config: Config, host: str = "127.0.0.1", port: int = 0,
                clock: Clock | None = None) -> tuple[ThreadingHTTPServer, Dashboard]:
    dash = Dashboard(data_dir, config, clock)
    httpd = ThreadingHTTPServer((host, port), make_handler(dash))
    httpd.daemon_threads = True
    return httpd, dash


def _exit_with_parent(httpd) -> None:  # pragma: no cover - exercised by the macOS app
    """Started by Atlas.app: stop when the app is gone (even after a crash or a forced quit)."""
    parent = os.getppid()

    def watch():
        import time

        while True:
            time.sleep(2)
            if os.getppid() != parent:
                httpd.shutdown()
                return

    threading.Thread(target=watch, daemon=True).start()


def serve(data_dir, config: Config, open_browser: bool = False, port: int | None = None) -> int:  # pragma: no cover
    httpd, _ = make_server(data_dir, config, config.ui.host, config.ui.port if port is None else port)
    if os.environ.get("ATLAS_APP_PARENT") == "1":
        _exit_with_parent(httpd)
    url = f"http://{config.ui.host}:{httpd.server_address[1]}/"
    print(f"Atlas dashboard: {url}  (loopback only; research/simulation)", flush=True)
    if open_browser:
        import subprocess

        subprocess.Popen(["open", url])
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("dashboard stopped (the background service is unaffected)")
    finally:
        httpd.server_close()
    return 0
