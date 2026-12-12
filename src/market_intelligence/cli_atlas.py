"""`allocation`, `atlas`, `traders fetch` and alert-control commands (Project Atlas)."""

from __future__ import annotations

import sys

from .alerts.engine import permission_status, set_alerts_enabled, set_muted
from .atlas import allocation, selection
from .atlas.owner_list import OWNER_LIST
from .errors import ApprovalRequired
from .providers.base import ProviderError, ProviderUnavailable, TransientProviderError
from .providers.hyperliquid import HyperliquidProvider
from .registry import AssetKey

NETWORK_ERRORS = (ProviderError, ProviderUnavailable, TransientProviderError, OSError)


def _hl() -> HyperliquidProvider:
    return HyperliquidProvider()


def _catalogue(ctx):
    try:
        return _hl().catalogue(refresh=True)
    except NETWORK_ERRORS as exc:
        print(f"error: Hyperliquid metadata unavailable: {exc}", file=sys.stderr)
        return None


def _report_text(rep: dict) -> str:
    lines = [f"personal allocation: {rep['entries']} entries -> {rep['distinct_instruments']} distinct instruments, "
             f"{rep['needs_decision']} need a decision, {rep['awaiting_confirmation']} awaiting confirmation, "
             f"{rep['on_watchlist']} on the watchlist (target {rep['target']}); final={rep['final']}"]
    for r in rep["rows"]:
        conf = "confirmed" if r["confirmed_at"] else "proposed"
        lines.append(f"  {r['position']:>2}. {r['entry']:<8} {r['status']:<11} {conf:<9} "
                     f"{r['provider_symbol'] or '-':<14} {r['instrument_type'] or '-':<14} {(r['underlying'] or '')[:60]}")
    if rep["questions"]:
        lines.append("questions for the owner:")
        lines += [f"  - {q}" for q in rep["questions"]]
    return "\n".join(lines)


def cmd_allocation_resolve(ctx) -> int:
    cat = _catalogue(ctx)
    if cat is None:
        return 1
    lookup = None
    if not ctx.args.no_name_lookup:
        from .providers.coingecko import search_names

        lookup = search_names
    entries = allocation.owner_entries(ctx.conn) if not ctx.args.from_directive else list(OWNER_LIST)
    res = allocation.resolve_entries(entries, cat, lookup)
    out = allocation.store(ctx.conn, res, ctx.clock.now())
    rep = allocation.report(ctx.conn)
    ctx.emit({**out, **rep}, f"stored {out['written']} proposals ({out['kept_confirmed']} confirmed kept)\n"
             + _report_text(rep) + ("\nName lookups: data provided by CoinGecko." if lookup else ""))
    return 0


def cmd_allocation_show(ctx) -> int:
    rep = allocation.report(ctx.conn)
    if not rep["entries"]:
        ctx.emit(rep, "no allocation yet; run `allocation resolve`")
        return 0
    ctx.emit(rep, _report_text(rep))
    return 0


def cmd_allocation_choose(ctx) -> int:
    cat = _catalogue(ctx)
    if cat is None:
        return 1
    try:
        out = allocation.choose(ctx.conn, ctx.args.entry, cat, ctx.args.market, ctx.clock.now())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 7
    ctx.emit(out, f"{out['entry']} -> {out['asset_id']} (confirmed; run `allocation confirm --approve` "
                  "to put it on the watchlist)")
    return 0


def cmd_allocation_confirm(ctx) -> int:
    try:
        out = allocation.confirm(ctx.conn, ctx.args.entries or None, ctx.clock.now(), approve=ctx.args.approve,
                                 max_assets=ctx.config.watchlist.max_assets)
    except ApprovalRequired as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    ctx.emit(out, f"confirmed {len(out['confirmed'])}; added {len(out['added'])}; already on the watchlist "
                  f"{len(out['already_on_watchlist'])}; still need a decision: {', '.join(out['needs_decision']) or '-'}")
    return 0


def cmd_allocation_remove(ctx) -> int:
    allocation.remove_entry(ctx.conn, ctx.args.entry, ctx.clock.now())
    ctx.emit({"removed": ctx.args.entry.upper()}, f"{ctx.args.entry.upper()} marked removed by the owner "
             "(the watchlist asset, if any, stays until you run `asset remove`)")
    return 0


def cmd_allocation_add(ctx) -> int:
    allocation.add_entry(ctx.conn, ctx.args.entry, ctx.clock.now())
    ctx.emit({"added": ctx.args.entry.upper()}, f"{ctx.args.entry.upper()} added; run `allocation resolve`")
    return 0


# -- Atlas-selected group --------------------------------------------------------------

def _summary_text(s: dict, verbose: bool = False) -> str:
    run = s["run"]
    if run is None:
        return "no Atlas selection run yet; run `atlas select`"
    lines = [f"run {run['run_id']} ({run['status']}) {run['created_at']} rules {run['rules_version']}: "
             f"universe {run['universe']}, eligible {run['eligible']}, selected {run['selected']}"]
    if run["limitation"]:
        lines.append(f"  limitation: {run['limitation']}")
    for i in s["items"]:
        if i["decision"] in ("add", "keep", "drop") or verbose:
            score = f"{i['score']:.3f}" if i["score"] is not None else "  -  "
            lines.append(f"  {i['decision']:<10} {i['provider_symbol']:<14} {score} {i['reason'][:110]}")
    return "\n".join(lines)


def cmd_atlas_select(ctx) -> int:
    try:
        s = selection.run_selection(ctx.conn, _hl(), ctx.clock.now())
    except NETWORK_ERRORS as exc:
        print(f"error: Hyperliquid unavailable: {exc}", file=sys.stderr)
        return 1
    note = "\nproposal waits for your approval: `atlas apply <run_id> --approve` (or turn on `atlas auto on`)"
    ctx.emit(s, _summary_text(s) + note)
    return 0


def cmd_atlas_show(ctx) -> int:
    s = selection.summary(ctx.conn, ctx.args.run_id)
    ctx.emit(s, _summary_text(s, ctx.args.all))
    return 0


def cmd_atlas_apply(ctx) -> int:
    try:
        out = selection.apply_run(ctx.conn, ctx.args.run_id, ctx.clock.now(), approve=ctx.args.approve,
                                  applied_by="owner", max_assets=ctx.config.watchlist.max_assets)
    except ApprovalRequired as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 7
    ctx.emit(out, f"added {len(out['added'])}, removed {len(out['removed'])}, skipped {len(out['skipped'])}"
             + "".join(f"\n  skipped {s}" for s in out["skipped"]))
    return 0


def cmd_atlas_reject(ctx) -> int:
    selection.reject_run(ctx.conn, ctx.args.run_id, ctx.clock.now())
    ctx.emit({"rejected": ctx.args.run_id}, f"run {ctx.args.run_id} rejected; the Atlas group is unchanged")
    return 0


def cmd_atlas_auto(ctx) -> int:
    on = ctx.args.state == "on"
    selection.set_auto_manage(ctx.conn, on, ctx.clock.now())
    ctx.emit({"auto_manage": on}, "Atlas auto-management " + (
        "ON: the background service applies each daily selection to the Atlas group (never the personal group)"
        if on else "OFF: selections wait for your approval"))
    return 0


def cmd_atlas_history(ctx) -> int:
    rows = selection.history(ctx.conn, ctx.args.limit)
    ctx.emit(rows, "\n".join(f"{r['created_at']} {r['status']:<9} {r['decision']:<5} {r['provider_symbol']:<14} "
                             f"{r['reason'][:100]}" for r in rows) or "no selection history yet")
    return 0


# -- traders from public Hyperliquid fills -------------------------------------------------

def cmd_traders_fetch(ctx) -> int:
    from .research import hl_traders

    try:
        out = hl_traders.import_address(ctx.conn, _hl(), ctx.args.address, ctx.args.name or ctx.args.address.lower(),
                                        ctx.clock.now(), days=ctx.args.days)
    except NETWORK_ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    ctx.emit(out, f"{out['fills']} public fills -> {out['trades']} trades ({out['new']} new, "
                  f"{out['closed_since']} closed since last fetch)"
                  + (" — truncated to the 10000 most recent fills" if out["truncated"] else "")
                  + f"\nWARNING: {out['warning']}")
    return 0


# -- alert controls ---------------------------------------------------------------------------

def cmd_alerts_switch(ctx) -> int:
    on = ctx.args.state == "on"
    set_alerts_enabled(ctx.conn, on, ctx.clock.now())
    ctx.emit({"alerts_enabled": on}, "alerts " + ("ON (validated BUY/SELL only)" if on else "OFF"))
    return 0


def cmd_alerts_mute(ctx) -> int:
    key = AssetKey.from_id(ctx.args.asset_id)
    muted = ctx.args.sub == "mute"
    if ctx.conn.execute("SELECT 1 FROM assets WHERE asset_id=?", (key.asset_id,)).fetchone() is None:
        print(f"error: {key.asset_id} is not on the watchlist", file=sys.stderr)
        return 9
    set_muted(ctx.conn, key.asset_id, muted, ctx.clock.now())
    ctx.emit({"asset_id": key.asset_id, "muted": muted}, f"{key.asset_id} {'muted' if muted else 'unmuted'}")
    return 0


def cmd_alerts_permission(ctx) -> int:
    out = permission_status(ctx.conn)
    ctx.emit(out, f"notification permission: {out['status']} — {out['detail']}")
    return 0


def register(sub) -> None:
    al = sub.add_parser("allocation", help="the owner's 40 personal instruments").add_subparsers(
        dest="sub", required=True)
    rs = al.add_parser("resolve", help="resolve the owner's list against Hyperliquid metadata (stores proposals)")
    rs.add_argument("--from-directive", action="store_true", help="start again from the directive's list")
    rs.add_argument("--no-name-lookup", action="store_true", help="skip the CoinGecko name check (aliases)")
    rs.set_defaults(fn=cmd_allocation_resolve)
    al.add_parser("show").set_defaults(fn=cmd_allocation_show)
    ch = al.add_parser("choose", help="pick the market for an entry, e.g. MSRT xyz:MSTR")
    ch.add_argument("entry")
    ch.add_argument("market")
    ch.set_defaults(fn=cmd_allocation_choose)
    cf = al.add_parser("confirm", help="confirm proposals and put them on the watchlist (requires --approve)")
    cf.add_argument("entries", nargs="*")
    cf.add_argument("--approve", action="store_true")
    cf.set_defaults(fn=cmd_allocation_confirm)
    rm = al.add_parser("remove", help="owner removes an entry from the list")
    rm.add_argument("entry")
    rm.set_defaults(fn=cmd_allocation_remove)
    ad = al.add_parser("add", help="owner adds an entry to the list")
    ad.add_argument("entry")
    ad.set_defaults(fn=cmd_allocation_add)

    at = sub.add_parser("atlas", help="the 10 Atlas-selected instruments").add_subparsers(dest="sub", required=True)
    at.add_parser("select", help="discover and rank candidates; store a proposal").set_defaults(fn=cmd_atlas_select)
    sh = at.add_parser("show")
    sh.add_argument("run_id", nargs="?")
    sh.add_argument("--all", action="store_true", help="include candidates and ineligible markets")
    sh.set_defaults(fn=cmd_atlas_show)
    ap = at.add_parser("apply", help="apply a proposal to the Atlas group (requires --approve)")
    ap.add_argument("run_id")
    ap.add_argument("--approve", action="store_true")
    ap.set_defaults(fn=cmd_atlas_apply)
    rj = at.add_parser("reject")
    rj.add_argument("run_id")
    rj.set_defaults(fn=cmd_atlas_reject)
    au = at.add_parser("auto", help="let the service apply daily selections to the Atlas group")
    au.add_argument("state", choices=("on", "off"))
    au.set_defaults(fn=cmd_atlas_auto)
    hi = at.add_parser("history")
    hi.add_argument("--limit", type=int, default=50)
    hi.set_defaults(fn=cmd_atlas_history)


def register_trader_extras(traders_sub) -> None:
    """Adds `traders fetch` to the existing `traders` command group."""
    fe = traders_sub.add_parser("fetch", help="public Hyperliquid fills for an owner-selected 0x address")
    fe.add_argument("address")
    fe.add_argument("--name", help="your label for this trader")
    fe.add_argument("--days", type=int, default=180)
    fe.set_defaults(fn=cmd_traders_fetch)


def register_alert_extras(alerts_sub) -> None:
    """Adds on/off, mute/unmute and permission to the existing `alerts` command group."""
    for state in ("on", "off"):
        alerts_sub.add_parser(state, help=f"turn alerts {state}").set_defaults(fn=cmd_alerts_switch, state=state)
    for name in ("mute", "unmute"):
        p = alerts_sub.add_parser(name, help=f"{name} alerts for one asset")
        p.add_argument("asset_id")
        p.set_defaults(fn=cmd_alerts_mute)
    alerts_sub.add_parser("permission", help="notification permission status").set_defaults(fn=cmd_alerts_permission)
