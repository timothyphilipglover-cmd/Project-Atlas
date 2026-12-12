"""`mi service` and `mi alerts` commands."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .alerts.engine import AlertConfig, MacNotifier, evaluate, send_test
from .errors import ApprovalRequired
from .service import health, launchagent
from .service.health import AlreadyRunning, ServiceLock
from .service.scheduler import Service


def _service(ctx, notifier=None) -> Service:
    return Service(ctx.conn, ctx.config, ctx.clock, notifier=notifier or MacNotifier())


def cmd_service_run(ctx) -> int:
    lock = ServiceLock(ctx.data_dir / "service.lock")
    try:
        lock.acquire()
    except AlreadyRunning as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 12
    svc = _service(ctx)
    try:
        if ctx.args.once:
            svc.run_once()
            ticks = 1
        else:
            ticks = svc.run_forever(max_ticks=ctx.args.max_ticks)
    except KeyboardInterrupt:
        print("stopped by user")
        ticks = 0
    finally:
        lock.release()
    print(f"service finished after {ticks} tick(s)")
    return 0


def cmd_service_once(ctx) -> int:
    lock = ServiceLock(ctx.data_dir / "service.lock")
    try:
        lock.acquire()
    except AlreadyRunning as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 12
    try:
        out = _service(ctx).run_once()
    finally:
        lock.release()
    ctx.emit(out, json.dumps(out, indent=2, default=str))
    return 0 if out.get("status") in ("ok", "paused") else 1


def cmd_service_status(ctx) -> int:
    snap = health.snapshot(ctx.conn, ctx.data_dir, ctx.config)
    la = launchagent.status()
    snap["launchagent"] = la
    lock = ServiceLock(ctx.data_dir / "service.lock")
    running = False
    try:
        lock.acquire()
        lock.release()
    except AlreadyRunning:
        running = True
    snap["running"] = running
    text = (f"paused={snap['paused']} running={running} last_tick={snap['last_tick']}\n"
            f"last ingest={snap['last_ingest']} analysis={snap['last_analysis']} "
            f"outcomes={snap['last_outcomes']} alerts={snap['last_alerts']}\n"
            f"queues={snap['queues']} counts={snap['counts']}\n"
            f"resources={snap['resources']}\n"
            f"alerts_enabled={snap['alerts_enabled']} launchagent_installed={la['installed']}\n"
            f"failures={snap['failures']}")
    ctx.emit(snap, text)
    return 0


def cmd_service_pause(ctx) -> int:
    svc = _service(ctx)
    svc.pause("user")
    ctx.emit({"paused": True}, "service paused (running jobs finish; no new jobs start)")
    return 0


def cmd_service_resume(ctx) -> int:
    _service(ctx).resume()
    ctx.emit({"paused": False}, "service resumed; missed intervals collapse into one run")
    return 0


def cmd_service_install(ctx) -> int:
    project = Path(__file__).resolve().parents[2]
    try:
        out = launchagent.install(sys.executable, ctx.data_dir, project, ctx.config.source,
                                  approve=ctx.args.approve, run_launchctl=not ctx.args.dry_run)
    except ApprovalRequired as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    ctx.emit(out, f"installed: {out['plist']}" + (f" (error: {out['error']})" if out["error"] else ""))
    return 0 if out.get("installed") else 1


def cmd_service_uninstall(ctx) -> int:
    out = launchagent.uninstall(run_launchctl=not ctx.args.dry_run)
    ctx.emit(out, f"removed: {out['plist']}")
    return 0


def cmd_alerts_evaluate(ctx) -> int:
    c = ctx.config.alerts
    out = evaluate(ctx.conn, AlertConfig(c.enabled, c.cooldown_minutes, c.quiet_start, c.quiet_end,
                                         c.notify_hold), MacNotifier(), ctx.clock.now())
    ctx.emit(out, ", ".join(f"{k}={v}" for k, v in out.items())
             + ("\n(alerts are off: `alerts on` or Settings to enable)" if out.get("disabled") else ""))
    return 0


def cmd_alerts_test(ctx) -> int:
    out = send_test(ctx.conn, MacNotifier(), ctx.clock.now())
    ctx.emit(out, ("TEST notification sent — labelled research/simulation only"
                   if out["delivered"] else f"notification failed: {out['error']}"))
    return 0 if out["delivered"] else 1


def cmd_alerts_list(ctx) -> int:
    rows = ctx.conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (ctx.args.limit,)).fetchall()
    out = [dict(r) for r in rows]
    ctx.emit(out, "\n".join(
        f"{r['created_at']} {r['kind']:<12} {r['asset_id']:<28} h{r['horizon'] or '-':<2} {r['state']:<10}"
        f" delivered={r['delivered']} suppressed={r['suppressed'] or '-'}" for r in rows) or "no alerts")
    return 0


def register(sub) -> None:
    sv = sub.add_parser("service", help="background research service").add_subparsers(dest="sub", required=True)
    run = sv.add_parser("run", help="foreground loop (used by the LaunchAgent)")
    run.add_argument("--max-ticks", type=int, default=None)
    run.add_argument("--once", action="store_true")
    run.set_defaults(fn=cmd_service_run)
    sv.add_parser("once", help="run one scheduler tick").set_defaults(fn=cmd_service_once)
    sv.add_parser("status", help="health, resources, queue and provider state").set_defaults(fn=cmd_service_status)
    sv.add_parser("pause").set_defaults(fn=cmd_service_pause)
    sv.add_parser("resume").set_defaults(fn=cmd_service_resume)
    inst = sv.add_parser("install", help="opt-in launch-at-login LaunchAgent")
    inst.add_argument("--approve", action="store_true")
    inst.add_argument("--dry-run", action="store_true", help="write the plist without launchctl")
    inst.set_defaults(fn=cmd_service_install)
    uni = sv.add_parser("uninstall")
    uni.add_argument("--dry-run", action="store_true")
    uni.set_defaults(fn=cmd_service_uninstall)

    al = sub.add_parser("alerts", help="research alerts (hypothetical)").add_subparsers(dest="sub", required=True)
    al.add_parser("evaluate").set_defaults(fn=cmd_alerts_evaluate)
    al.add_parser("test", help="send a visibly labelled TEST notification").set_defaults(fn=cmd_alerts_test)
    ls = al.add_parser("list")
    ls.add_argument("--limit", type=int, default=30)
    ls.set_defaults(fn=cmd_alerts_list)
    from .cli_atlas import register_alert_extras

    register_alert_extras(al)
