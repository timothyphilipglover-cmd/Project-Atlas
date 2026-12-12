"""Local, loopback-only dashboard (stdlib http.server).

Read paths render stored data only — no fabricated values. A few POST actions
(pause/resume the background service, run one analysis, close a simulated
position, save view preferences) require a per-process action token embedded in
every form. The UI never starts or stops the service process, so closing the
browser cannot stop monitoring.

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
import secrets
import sqlite3
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from ..alerts.engine import alert_counts
from .. import calendars
from ..calendars import calendar_for
from ..clock import Clock
from ..config import Config
from ..data.store import assess_freshness, latest_bar, load_series, preferred_provider
from ..analysis.features import feature_table, snapshot
from ..analysis.context import regimes
from ..db import connect, migrate_database
from ..errors import AssetNotFound
from ..evaluation.harness import recent_runs
from ..evaluation.outcomes import accuracy_by_segment, summarise
from ..forecasts.store import latest_forecasts
from ..paths import db_path
from ..portfolio import ledger
from ..registry import AssetKey, AssetRepository
from ..research import traders as trader_research
from ..service import health
from ..service.preferences import save_view_preferences, view_preferences
from ..service.scheduler import Service
from . import render as R


class Dashboard:
    def __init__(self, data_dir, config: Config, clock: Clock | None = None):
        self.data_dir = data_dir
        self.config = config
        self.clock = clock or Clock()
        self.token = secrets.token_urlsafe(16)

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

    def _page(self, title: str, body: str, current: str | None = None) -> str:
        return R.page(title, body, current=current, as_of=self.clock.now())

    # -- pages ---------------------------------------------------------------
    def overview(self, conn) -> str:
        now = self.clock.now()
        prefs = self.prefs(conn)
        assets = AssetRepository(conn).list()
        latest: dict = {}
        for f in latest_forecasts(conn, limit=500):
            if f["model_role"] == "active":
                latest.setdefault((f["asset_id"], f["horizon"]), f)
        rows, kinds, all_abstain = [], {"synthetic": 0, "historical": 0, "none": 0}, []
        for a in assets:
            if prefs["class_filter"] != "all" and a.asset_class != prefs["class_filter"]:
                continue
            by_h = {h: latest[(a.asset_id, h)] for h in range(1, 6) if (a.asset_id, h) in latest}
            if prefs["state_filter"] != "all" and not any(f["research_state"] == prefs["state_filter"]
                                                          for f in by_h.values()):
                continue
            key = AssetKey.from_id(a.asset_id)
            fresh = assess_freshness(conn, key, now, self.config.providers.enabled,
                                     self.config.data.stale_after_periods)
            # the same single provider freshness used, observable now (never stitched)
            last = latest_bar(conn, a.asset_id, fresh.provider, now) if fresh.provider else None
            kinds["none" if last is None else "synthetic" if last.is_synthetic else "historical"] += 1
            if by_h and all(f["predicted_direction"] == "abstain" for f in by_h.values()):
                all_abstain.append(key.symbol)
            href = html.escape(f"/asset?asset_id={a.asset_id}")
            rows.append([
                f'<a class="sym" href="{href}"><span class="t">{R.esc(key.symbol)}</span><small>{R.esc(a.asset_class)} on '
                f'{R.esc(key.venue)}, {R.esc(key.quote_currency)}</small></a>',
                (R.data_badge(last.is_synthetic, last.data_status, quiet=True) if last
                 else R.data_badge(False, None, quiet=True))
                + f'<div class="k">{R.esc(fresh.state)}'
                + (", gaps not checked (calendar unverified)" if fresh.unverified_days else "") + "</div>",
                (f'{R.fmt_price(last.close)}<div class="k">{R.esc(last.session_date)}</div>' if last
                 else '<span class="muted">no data</span>'),
                R.horizon_strip(by_h) if by_h else '<span class="muted">not analysed</span>',
                (R.esc(by_h[1]["research_state"]) if by_h[1]["research_state"] != "NO_ACTION"
                 else '<span class="muted">no action</span>') if 1 in by_h else "—",
            ])
        n_strong = sum(1 for f in latest.values() if str(f["research_state"]).startswith("STRONG"))
        lede = [f"{len(assets)} of {self.config.watchlist.max_assets} watchlist places used (stocks and "
                f"crypto combined)."]
        parts = [f"{n} {label}" for label, n in (("synthetic demo series", kinds["synthetic"]),
                                                  ("historical series", kinds["historical"]),
                                                  ("assets without data", kinds["none"])) if n]
        if parts:
            lede.append("Showing " + ", ".join(parts) + ".")
        if all_abstain:
            lede.append(f"{', '.join(all_abstain)} abstain on every horizon; hover a cell for the reason.")
        lede.append(f"{n_strong} strong label{'s' if n_strong != 1 else ''}; strong labels need a validated gate.")
        s = ledger.summary(conn, now, self.config.data.stale_after_periods)
        portfolio = (f'equity {R.fmt_money(s.get("equity"))}, return {R.fmt_pct(s.get("total_return"))}, '
                     f'exposure {R.fmt_num(s.get("exposure_pct"))}%' if s.get("initialised")
                     else "no paper account yet (create one with mi sim init)")
        health_snap = health.snapshot(conn, self.data_dir, self.config)
        alerts = alert_counts(conn)
        side = R.facts([
            ("Paper portfolio", R.esc(portfolio)),
            ("Alerts", R.esc(f"{alerts['total']} recorded, {alerts['delivered']} delivered; alerts are "
                             + ("enabled" if self.config.alerts.enabled else "disabled"))),
            ("Background service", R.esc(("paused" if health_snap["paused"] else "active")
                                         + f", last tick {R.when(health_snap['last_tick'])}")),
        ])
        body = (
            '<h1>Research board</h1><p class="lede">' + R.esc(" ".join(lede)) + "</p>"
            + R.table(["Asset", "Data", "Last close", "Horizons 1–5", "State (h1)"], rows, num_cols=(2,))
            + R.strip_legend()
            + '<p class="k">Synthetic rows are demo data, not market prices. "not analysed" means no forecast '
              "exists yet; it is not a signal.</p>"
            + "<h2>Around the board</h2>" + side)
        return self._page("Overview", body, "/")

    def asset(self, conn, asset_id: str) -> str:
        now = self.clock.now()
        key = AssetKey.from_id(asset_id)
        try:
            a = AssetRepository(conn).get(key.asset_id)
        except AssetNotFound:
            return self._page("Unknown asset", '<h1>Unknown asset</h1><p class="empty">Not in the registry.</p>')
        provider = preferred_provider(conn, key.asset_id, self.config.providers.enabled)
        bars = load_series(conn, key.asset_id, provider, now) if provider else []
        fresh = assess_freshness(conn, key, now, self.config.providers.enabled,
                                 self.config.data.stale_after_periods)
        cal = calendar_for(key.asset_class, key.venue)
        if bars:
            have = {b.session_date for b in bars}
            gaps = [d.isoformat() for d in cal.sessions(bars[0].session_date, bars[-1].session_date) if d not in have]
            chart = R.price_chart([(b.session_date.isoformat(), b.close) for b in bars], gaps)
        else:
            chart = '<p class="empty">No observations stored for this asset yet.</p>'
        facts = R.facts([
            ("Asset", R.esc(f"{a.name or key.symbol}, {a.asset_class} on {a.venue}, quoted in {a.quote_currency}")),
            ("Data", (R.data_badge(bars[-1].is_synthetic, bars[-1].data_status) if bars else "")
             + " " + R.esc(f"from {provider or 'no provider'}, {fresh.state}, latest session "
                           f"{fresh.latest_session or '—'}, {fresh.sessions_behind} behind")),
            ("Calendar", R.esc(f"{cal.code}: {cal.note}")
             + (f'<div class="k">{fresh.unverified_days} recent weekdays are unconfirmed; gaps there are not '
                "assessed.</div>" if fresh.unverified_days else "")),
            ("Calendar version", R.esc(fresh.calendar_version or "—")),
        ])
        forecasts = [f for f in latest_forecasts(conn, key.asset_id, limit=10)]
        forecasts.sort(key=lambda f: (f["horizon"], f["model_role"] != "active"))
        reasons = {f["state_reason"] for f in forecasts}
        shared = (next(iter(reasons)) if forecasts and len(reasons) == 1
                  and all(f["predicted_direction"] == "abstain" for f in forecasts) else None)
        blocks = ((f'<p class="lede">Every horizon abstains: {R.esc(shared)}.</p>' if shared else "")
                  + "".join(self._horizon_block(f, show_reason=shared is None) for f in forecasts)) or \
            '<p class="empty">No forecasts yet. Run mi analyze to create them.</p>'
        feats = ""
        if len(bars) >= 60:
            table = feature_table(bars, 252 if key.asset_class == "stock" else 365)
            snap = snapshot(bars, table, len(bars) - 1)
            reg = regimes(table, bars, len(bars) - 1)
            feats = (R.table(["Indicator", "Value"], [[R.esc(name), R.esc(R.fmt_num(val, 4)) if val is not None
                                                        else '<span class="muted">missing</span>']
                                                       for name, val in snap.values.items()], num_cols=(1,))
                     + R.facts([(str(k).replace("_", " "), R.esc(v)) for k, v in reg.items()]))
        body = (f'<h1>{R.esc(key.symbol)}{R.synthetic_badge(bars[-1].is_synthetic if bars else False)}</h1>'
                f'<p class="k">{R.esc(key.asset_id)}</p>' + facts
                + "<h2>Closes</h2>" + chart
                + "<h2>Forecasts (1–5 horizons)</h2>" + blocks
                + "<h2>Indicators at the latest bar</h2>" + (feats or '<p class="empty">Needs 60 bars.</p>'))
        return self._page(key.asset_id, body)

    @staticmethod
    def _horizon_block(f, show_reason: bool = True) -> str:
        unit = "session" if f["horizon_unit"] == "session" else "day (UTC)"
        n = f["horizon"]
        prob = (f"p(up) {f['probability_up']:.2f}" if f["probability_up"] is not None
                else str(f["probability_status"]).replace("_", " "))
        if f["endpoint_session"]:
            when_line = f"Scored on the {f['endpoint_session']} close (after {R.when(f['evaluation_deadline'])})."
        else:
            when_line = "No endpoint."
        evidence = f.json("evidence_json") or []
        counter = f.json("counter_evidence_json") or []
        directional = f["predicted_direction"] in ("up", "down")
        ends = R.invalidation_text(f.json("invalidation_json")) if directional else []
        detail = ""
        if evidence or counter:
            detail = (f"<details><summary>Evidence ({len(evidence)}) and counter-evidence ({len(counter)})</summary>"
                      + ("<p class=\"k\">For</p><ul>" + "".join(f"<li>{R.esc(e)}</li>" for e in evidence) + "</ul>"
                         if evidence else "")
                      + ("<p class=\"k\">Against</p><ul>" + "".join(f"<li>{R.esc(c)}</li>" for c in counter)
                         + "</ul>" if counter else "") + "</details>")
        return ('<section class="horizon"><div class="head">'
                f'<b>h{n}</b><span class="k">{n} {unit}{"s" if n > 1 and unit == "session" else ""}</span>'
                f'{R.direction_tag(f["predicted_direction"])}<span>{R.esc(f["research_state"])}</span>'
                f'<span class="k">{R.esc(prob)}</span>'
                f'<span class="k">model {R.esc(f["model_id"])} ({R.esc(f["model_role"])})</span></div>'
                f'<p class="k">{R.esc(when_line)}</p>'
                + (f"<p>{R.esc(f['state_reason'])}</p>" if f["state_reason"] and show_reason else "")
                + ("<ul>" + "".join(f"<li>{R.esc(e)}</li>" for e in ends) + "</ul>" if ends else "")
                + detail + "</section>")

    def accuracy(self, conn) -> str:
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
        body = ('<h1>Accuracy</h1><p class="k">Directional accuracy of resolved forecasts. Neutral outcomes are '
                'excluded and reported separately; sparse segments must not be interpreted.</p>'
                + R.table(["Class", "H", "Model", "Accuracy", "95% CI", "Scored", "Coverage", "Brier",
                           "Calib. error", "Samples"], out)
                + "<h2>Outcomes by status (active forecasts)</h2>"
                + R.table(["Status", "Count", "Scored"],
                          [[R.esc(st), R.esc(by_status.get(st, 0)), "yes" if st == "resolved" else "no"]
                           for st in statuses])
                + '<p class="k">missing = the endpoint bar is absent although later data exists; expired = no '
                  'data arrived at or after the endpoint within the grace period; void = a corporate action with no '
                  'known price factor falls inside the forecast window. Only resolved outcomes are scored.</p>'
                + "<h2>Evaluation runs (walk-forward, purged)</h2>"
                + R.table(["Run", "When", "Class", "H", "Samples", "Status"],
                          [[R.esc(e["run_id"]), R.when(e["created_at"]), R.esc(e["asset_class"]), R.esc(e["horizon"]),
                            R.esc(e["samples"]), R.esc(e["status"])] for e in evals]))
        return self._page("Accuracy", body, "/accuracy")

    def portfolio(self, conn) -> str:
        s = ledger.summary(conn, self.clock.now(), self.config.data.stale_after_periods)
        if not s.get("initialised"):
            return self._page("Paper portfolio", '<h1>Paper portfolio</h1><p class="empty">No paper account '
                                             'initialised. Run <code>mi sim init</code>.</p>')
        eq = ledger.equity_curve(conn)
        body = ('<h1>Paper portfolio <span class="tag">simulation</span></h1>'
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
                                       "the chart needs two. Record one with mi sim mark.</p>")
                + "<h2>Open positions</h2>"
                + R.table(["Asset", "Qty", "Entry", "Mark", "Value", "Unrealised", "Note"], [
                    [R.esc(p["asset_id"]), R.esc(R.fmt_num(p["qty"])), R.esc(R.fmt_num(p["entry_price"], 4)),
                     R.esc(R.fmt_num(p["mark_price"], 4)), R.esc(R.fmt_money(p["market_value"])),
                     R.esc(R.fmt_money(p["unrealised_pnl"])), R.esc(p["note"]) if p["note"] else ""]
                    for p in s["positions"]])
                + "<h2>Closed positions</h2>"
                + R.table(["Asset", "Entry", "Exit", "Realised", "Forecast"], [
                    [R.esc(p["asset_id"]), R.esc(p["entry_session"]), R.esc(p["exit_session"]),
                     R.esc(R.fmt_money(p["realized_pnl"])), R.esc(p["forecast_id"])]
                    for p in ledger.closed_positions(conn, 50)])
                + f'<p class="k">{R.esc(s["note"])}. Benchmark: '
                + (R.esc(f'{s["benchmark"]["return"]:+.2%} ({s["benchmark"]["asset_id"]})')
                   if s["benchmark"].get("available") else "unavailable (none configured)") + "</p>")
        return self._page("Paper portfolio", body, "/portfolio")

    def traders(self, conn) -> str:
        imports = trader_research.recent_imports(conn, 20)
        studies = trader_research.recent_studies(conn, 20)
        body = ('<h1>Traders <span class="tag">research only</span></h1>'
                '<p class="k">Manually selected traders only. No ranking, no copying, no orders. Derived '
                'features stay inactive until independently validated.</p>'
                + R.table(["Trader", "Source", "Imported", "Accepted", "Rejected"], [
                    [R.esc(i["trader_id"]), R.esc(i["source"]), R.when(i["imported_at"]),
                     R.esc(i["rows_accepted"]), R.esc(i["rows_rejected"])] for i in imports])
                + "<h2>Studies</h2>"
                + R.table(["Trader", "Status", "Summary"], [
                    [R.esc(s["trader_id"]), R.esc(s["feature_status"]),
                     R.esc(json.dumps({k: json.loads(s["payload_json"]).get(k) for k in
                                       ("trades", "closed_trades", "win_rate_closed")}))] for s in studies[:10]])
                + '<p class="k">Selection bias applies: chosen traders, incomplete histories, survivorship.</p>')
        return self._page("Traders", body, "/traders")

    def settings(self, conn) -> str:
        prefs = self.prefs(conn)
        c = self.config
        rows = [
            ["watchlist.max_assets", str(c.watchlist.max_assets), "hard cap 50 (combined)"],
            ["providers.enabled", ", ".join(c.providers.enabled), "fixture = synthetic; legend inactive"],
            ["service intervals (min)", f"ingest {c.service.ingest_interval_minutes}, analysis "
                                        f"{c.service.analysis_interval_minutes}", "background service"],
            ["resource reduction", f"battery {c.service.reduce_on_battery}, memory {c.service.reduce_on_memory_pressure}", ""],
            ["alerts", "enabled" if c.alerts.enabled else "disabled", f"cooldown {c.alerts.cooldown_minutes} min"],
            ["AI", f"ollama {'on' if c.ai.ollama_enabled else 'off'}, claude "
                   f"{'on' if c.ai.claude_enabled else 'off'}", "optional"],
            ["paper account", f"fees {c.sim.fees_bps} / spread {c.sim.spread_bps} / slip {c.sim.slippage_bps} bps",
             "hypothetical"],
        ]
        form = (f'<form method="post" action="/settings">'
                f'<input type="hidden" name="token" value="{self.token}">'
                f'<label class="k">Class filter <select name="class_filter">'
                + "".join(f'<option value="{v}"{" selected" if prefs["class_filter"] == v else ""}>{v}</option>'
                          for v in ("all", "stock", "crypto"))
                + '</select></label> <label class="k">State filter <select name="state_filter">'
                + "".join(f'<option value="{v}"{" selected" if prefs["state_filter"] == v else ""}>{v}</option>'
                          for v in ("all", "STRONG_BUY", "STRONG_SELL", "HOLD", "NO_ACTION"))
                + '</select></label> <button type="submit">Save view settings</button></form>')
        body = ("<h1>Settings</h1><p class=\"k\">Configuration is validated on load from "
                f"<code>{R.esc(str(c.source or 'built-in defaults'))}</code>; edit the TOML file and restart. "
                "Startup persistence is opt-in only (mi service install --approve).</p>"
                + R.table(["Setting", "Value", "Note"], [[R.esc(a), R.esc(b), R.esc(d)] for a, b, d in rows])
                + "<h2>View settings (stored locally)</h2>" + form
                + _calendar_section())
        return self._page("Settings", body, "/settings")

    def health_json(self, conn) -> dict:
        snap = health.snapshot(conn, self.data_dir, self.config)
        snap["launchagent"] = __import__("market_intelligence.service.launchagent",
                                         fromlist=["status"]).status()
        return snap

    # -- actions -------------------------------------------------------------
    def action(self, conn, name: str, values: dict) -> tuple[int, str]:
        if values.get("token") != self.token:
            return HTTPStatus.FORBIDDEN, "invalid action token"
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
            rep = analyze(conn, keys, self.clock.now(), AnalysisSettings.from_config(self.config))
            return HTTPStatus.OK, f"analysis run {rep.run_id}: {rep.created} forecasts"
        if name == "sim-close":
            pid = int(values.get("position_id", "0"))
            res = ledger.close_position(conn, pid, self.clock.now(), approve=True)
            return HTTPStatus.OK, f"closed position {pid} at {res['fill_price']:.4f}"
        return HTTPStatus.NOT_FOUND, "unknown action"


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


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


def make_handler(dash: Dashboard):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MarketIntelligenceUI/1"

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
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self._refused():
                return
            url = urlparse(self.path)
            conn = dash.conn()
            try:
                if url.path == "/":
                    return self._send(200, dash.overview(conn))
                if url.path == "/asset":
                    aid = parse_qs(url.query).get("asset_id", [""])[0]
                    return self._send(200, dash.asset(conn, aid))
                if url.path == "/accuracy":
                    return self._send(200, dash.accuracy(conn))
                if url.path == "/portfolio":
                    return self._send(200, dash.portfolio(conn))
                if url.path == "/traders":
                    return self._send(200, dash.traders(conn))
                if url.path == "/settings":
                    return self._send(200, dash.settings(conn))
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
                    self.send_response(HTTPStatus.SEE_OTHER)
                    self.send_header("Location", "/settings")
                    self.end_headers()
                    return
                name = url.path.rsplit("/", 1)[-1]
                code, msg = dash.action(conn, name, values)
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


def serve(data_dir, config: Config, open_browser: bool = False) -> int:  # pragma: no cover
    httpd, _ = make_server(data_dir, config, config.ui.host, config.ui.port)
    url = f"http://{config.ui.host}:{httpd.server_address[1]}/"
    print(f"Market Intelligence dashboard: {url}  (loopback only; research/simulation)", flush=True)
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
