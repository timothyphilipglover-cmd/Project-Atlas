"""`mi sim`, `mi ui` commands."""

from __future__ import annotations

import json
import sys

from . import __version__
from .portfolio import ledger
from .ui.server import serve


def _account(ctx):
    return ledger.ensure_account(ctx.conn, ctx.config.sim, __version__, ctx.clock.now())


def cmd_sim_init(ctx) -> int:
    acct = _account(ctx)
    ctx.emit(dict(acct), f"paper account ready: balance {acct['starting_balance']:.2f}; "
                         "hypothetical only, no real money")
    return 0


def cmd_sim_open(ctx) -> int:
    _account(ctx)
    if not ctx.args.approve:
        print(f"Would open {ctx.args.qty:g} of {ctx.args.asset_id} at the next eligible close. "
              "Re-run with --approve (simulated order).", file=sys.stderr)
        return 3
    res = ledger.open_position(ctx.conn, ctx.args.asset_id, ctx.args.qty, ctx.clock.now(), approve=True,
                               forecast_id=ctx.args.forecast_id,
                               max_position_pct=ctx.config.sim.max_position_pct)
    ctx.emit(res, f"opened position {res['position_id']} at {res['fill_price']:.4f} on {res['session']} "
                  f"(fees {res['fees']:.2f})" + (" [SYNTHETIC]" if res["synthetic"] else ""))
    return 0


def cmd_sim_close(ctx) -> int:
    if not ctx.args.approve:
        print("Re-run with --approve to close this simulated position.", file=sys.stderr)
        return 3
    res = ledger.close_position(ctx.conn, ctx.args.position_id, ctx.clock.now(), approve=True)
    ctx.emit(res, f"closed {res['position_id']} at {res['fill_price']:.4f} on {res['session']}; "
                  f"realised {res['realized_pnl']:.2f}")
    return 0


def cmd_sim_mark(ctx) -> int:
    res = ledger.record_equity(ctx.conn, ctx.clock.now(), ctx.config.data.stale_after_periods)
    ctx.emit(res, f"equity {res['equity']:.2f} recorded for {res['session']}")
    return 0


def cmd_sim_summary(ctx) -> int:
    s = ledger.summary(ctx.conn, ctx.clock.now(), ctx.config.data.stale_after_periods)
    if not s.get("initialised"):
        ctx.emit(s, "no paper account — run `mi sim init`")
        return 0
    text = (f"equity {s['equity']:.2f} (return {s['total_return']:+.2%}, drawdown {s['drawdown']:.2%})\n"
            f"cash {s['cash']:.2f}, positions {s['positions_value']:.2f}, exposure {s['exposure_pct']:.1f}%\n"
            f"realised {s['realised']:.2f}, unrealised {s['unrealised']:.2f}\n"
            f"costs: fees {s['costs']['fees_bps']} bps, spread {s['costs']['spread_bps']} bps, "
            f"slippage {s['costs']['slippage_bps']} bps\n"
            f"benchmark: " + (f"{s['benchmark']['return']:+.2%} ({s['benchmark']['asset_id']})"
                              if s["benchmark"].get("available") else "unavailable") + "\n"
            + (f"{len(s['positions'])} open position(s)" if s["positions"] else "no open positions"))
    ctx.emit(s, text + "\nHypothetical simulation only — no real money, no leverage.")
    return 0


def cmd_ui_serve(ctx) -> int:
    return serve(ctx.data_dir, ctx.config, open_browser=ctx.args.open, port=ctx.args.port)


def cmd_ui_export(ctx) -> int:
    from .ui.server import Dashboard

    dash = Dashboard(ctx.data_dir, ctx.config, ctx.clock)
    conn = dash.conn()
    try:
        pages = {"index": dash.overview(conn), "markets": dash.markets(conn),
                 "intelligence": dash.intelligence(conn), "performance": dash.performance(conn),
                 "notifications": dash.notifications(conn), "accuracy": dash.accuracy(conn),
                 "portfolio": dash.portfolio(conn), "traders": dash.traders(conn),
                 "settings": dash.settings(conn)}
    finally:
        conn.close()
    out = ctx.args.out
    for name, html in pages.items():
        path = f"{out}/{name}.html" if out else f"{name}.html"
        import pathlib

        pathlib.Path(out) .mkdir(parents=True, exist_ok=True) if out else None
        pathlib.Path(path).write_text(html)
    ctx.emit({"written": list(pages)}, f"exported {len(pages)} read-only pages"
                                      + (f" to {out}" if out else " to the current directory"))
    return 0


def register(sub) -> None:
    sim = sub.add_parser("sim", help="paper portfolio (hypothetical)").add_subparsers(dest="sub", required=True)
    sim.add_parser("init", help="create the fictional paper account").set_defaults(fn=cmd_sim_init)
    op = sim.add_parser("open", help="open a long simulated position at the next eligible close")
    op.add_argument("asset_id")
    op.add_argument("--qty", type=float, required=True)
    op.add_argument("--approve", action="store_true")
    op.add_argument("--forecast-id")
    op.set_defaults(fn=cmd_sim_open)
    cl = sim.add_parser("close")
    cl.add_argument("position_id", type=int)
    cl.add_argument("--approve", action="store_true")
    cl.set_defaults(fn=cmd_sim_close)
    sim.add_parser("mark", help="record an equity point at the latest stored session").set_defaults(fn=cmd_sim_mark)
    sim.add_parser("summary").set_defaults(fn=cmd_sim_summary)
    hi = sim.add_parser("history")
    hi.set_defaults(fn=lambda ctx: (ctx.emit(ledger.history(ctx.conn),
                                             json.dumps(ledger.history(ctx.conn)["equity"][-10:], indent=2)), 0)[1])

    ui = sub.add_parser("ui", help="local dashboard (loopback only)").add_subparsers(dest="sub", required=True)
    srv = ui.add_parser("serve")
    srv.add_argument("--open", action="store_true", help="open the dashboard in the default browser")
    srv.add_argument("--port", type=int, help="loopback port (default from config; 0 = any free port)")
    srv.set_defaults(fn=cmd_ui_serve)
    ex = ui.add_parser("export", help="write read-only HTML snapshots")
    ex.add_argument("--out")
    ex.set_defaults(fn=cmd_ui_export)
