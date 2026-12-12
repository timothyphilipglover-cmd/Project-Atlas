"""Small HTML renderer for the local dashboard. Everything is escaped; empty
and missing states are shown as such, never filled with invented values."""

from __future__ import annotations

import html
from datetime import datetime

DISCLAIMER = "Research / simulation only. Hypothetical outputs; not advice; no real-money execution."

CSS = """
:root{--bg:#f7f6f3;--fg:#1d1c1a;--muted:#6b6862;--line:#d9d5cd;--card:#fff;--accent:#2f5d50;
--warn:#b4532a;--ok:#2f5d50;--bad:#a33b2a}
@media (prefers-color-scheme:dark){:root{--bg:#171715;--fg:#eceae4;--muted:#a29e95;--line:#35322d;
--card:#201f1c;--accent:#8fc2b0;--warn:#e08a5f;--ok:#8fc2b0;--bad:#e0836f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);
font:15px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif}
header{padding:14px 24px;border-bottom:1px solid var(--line);display:flex;gap:18px;align-items:baseline;
flex-wrap:wrap}header b{font-size:16px}nav a{color:var(--muted);text-decoration:none;margin-right:14px}
nav a:hover{color:var(--fg)}main{max-width:1100px;margin:0 auto;padding:22px 24px 60px}
.banner{background:color-mix(in srgb,var(--warn) 12%,var(--card));border:1px solid var(--line);
border-left:4px solid var(--warn);padding:8px 12px;border-radius:6px;font-size:13px;margin-bottom:18px}
h1{font-size:22px;margin:6px 0 14px}h2{font-size:16px;margin:26px 0 10px;color:var(--muted);
text-transform:uppercase;letter-spacing:.04em}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.card h3{margin:0 0 6px;font-size:14px}.k{color:var(--muted);font-size:12px}
.big{font-size:22px;font-weight:600}.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:10px;
border:1px solid var(--line);color:var(--muted);margin-left:6px}
.synthetic{color:var(--warn);font-weight:600}.up{color:var(--ok)}.down{color:var(--bad)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
border-radius:8px;overflow:hidden;font-size:13px}th,td{padding:7px 10px;text-align:left;
border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:500;background:color-mix(in srgb,var(--bg) 60%,var(--card))}
tr:last-child td{border-bottom:none}td.num{text-align:right;font-variant-numeric:tabular-nums}
pre{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px;overflow:auto;font-size:12px}
form.inline{display:inline}button{background:var(--card);color:var(--fg);border:1px solid var(--line);
border-radius:6px;padding:5px 10px;font:inherit;cursor:pointer}button:hover{border-color:var(--accent)}
.empty{color:var(--muted);font-style:italic}.muted{color:var(--muted)}a{color:var(--accent)}
"""

NAV = [("/", "Overview"), ("/accuracy", "Accuracy"), ("/portfolio", "Paper portfolio"),
       ("/traders", "Traders"), ("/settings", "Settings"), ("/health", "Health (JSON)")]


def esc(value) -> str:
    if value is None:
        return '<span class="muted">unavailable</span>'
    return html.escape(str(value))


def page(title: str, body: str) -> str:
    nav = "".join(f'<a href="{href}">{html.escape(label)}</a>' for href, label in NAV)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(title)} — Market Intelligence</title><style>{CSS}</style></head><body>"
            f'<header><b>Market Intelligence</b><nav>{nav}</nav></header><main>'
            f'<div class="banner">{DISCLAIMER}</div>{body}</main></body></html>')


def card(title: str, big: str | None = None, lines=None, tag: str | None = None) -> str:
    extra = "".join(f'<div class="k">{esc(x)}</div>' for x in (lines or []))
    big_html = f'<div class="big">{esc(big)}</div>' if big is not None else ""
    tag_html = f'<span class="tag">{esc(tag)}</span>' if tag else ""
    return f'<div class="card"><h3>{esc(title)}{tag_html}</h3>{big_html}{extra}</div>'


def table(headers, rows, num_cols=()) -> str:
    if not rows:
        return '<p class="empty">No records yet.</p>'
    head = "".join(f"<th>{esc(h)}</th>" for h in headers)
    body = ""
    for row in rows:
        cells = ""
        for i, cell in enumerate(row):
            cls = ' class="num"' if i in num_cols else ""
            cells += f"<td{cls}>{cell if cell is not None else '—'}</td>"
        body += f"<tr>{cells}</tr>"
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def sparkline(values, width=520, height=90) -> str:
    if len(values) < 2:
        return '<p class="empty">Not enough observations to chart.</p>'
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    step = width / (len(values) - 1)
    pts = " ".join(f"{i * step:.1f},{height - (v - lo) / span * (height - 8) - 4:.1f}"
                   for i, v in enumerate(values))
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" role="img" '
            f'aria-label="price history" preserveAspectRatio="none"><polyline fill="none" '
            f'stroke="var(--accent)" stroke-width="1.6" points="{pts}"/></svg>'
            f'<div class="k">min {lo:.4g} · max {hi:.4g} · {len(values)} points</div>')


def fmt_pct(x) -> str:
    return "—" if x is None else f"{x * 100:+.2f}%"


def fmt_money(x) -> str:
    return "—" if x is None else f"{x:,.2f}"


def fmt_num(x, digits=2) -> str:
    return "—" if x is None else f"{x:,.{digits}f}"


def direction_tag(d: str | None) -> str:
    cls = "up" if d == "up" else "down" if d == "down" else "muted"
    return f'<span class="{cls}">{esc(d)}</span>'


def synthetic_badge(is_synth) -> str:
    return '<span class="synthetic">SYNTHETIC</span>' if is_synth else ""


def when(iso_text) -> str:
    if not iso_text:
        return "—"
    try:
        return datetime.fromisoformat(str(iso_text)).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return esc(iso_text)
