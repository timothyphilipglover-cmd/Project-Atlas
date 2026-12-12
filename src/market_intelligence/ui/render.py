"""Small HTML renderer for the local dashboard. Everything is escaped; empty
and missing states are shown as such, never filled with invented values.

Visual system ("research notebook"): cool paper, ink text, blue/orange for up/down
(colour-blind safe, always paired with a glyph), ochre for caution. Headings use a
book serif, data a geometric sans with tabular figures. Fonts are macOS system fonts:
the dashboard is loopback-only and never loads anything from the network."""

from __future__ import annotations

import html
from datetime import date, datetime

DISCLAIMER = "Research / simulation only. Hypothetical outputs; not advice; no real-money execution."

CSS = """
:root{--paper:#eef1ef;--sheet:#fbfcfb;--ink:#1b2422;--quiet:#5b6762;--rule:#cdd5d1;
--up:#2259a6;--down:#b4561f;--caution:#8a6d1f;--focus:#2259a6;
--serif:"Iowan Old Style","Charter","Georgia",serif;
--sans:"Avenir Next","Avenir","Segoe UI",system-ui,sans-serif}
@media (prefers-color-scheme:dark){:root{--paper:#161b1a;--sheet:#1d2422;--ink:#e3e9e6;--quiet:#9aa8a2;
--rule:#34403c;--up:#8db4ec;--down:#eb9a64;--caution:#d6b45a;--focus:#8db4ec}}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.55 var(--sans);
font-variant-numeric:tabular-nums}
a{color:var(--up);text-underline-offset:2px}
a:focus-visible,button:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
header{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 28px;padding:16px 28px 12px;
border-bottom:1px solid var(--rule)}
.brand{font:600 19px/1.2 var(--serif)}
nav{display:flex;flex-wrap:wrap;gap:4px 18px}
nav a{color:var(--quiet);text-decoration:none;padding-bottom:3px;border-bottom:2px solid transparent}
nav a:hover{color:var(--ink)}nav a[aria-current=page]{color:var(--ink);border-bottom-color:var(--ink)}
.clock{margin-left:auto;color:var(--quiet);font-size:13px}
main{max-width:1120px;margin:0 auto;padding:18px 28px 64px}
.banner{font-size:13px;color:var(--quiet);border-left:3px solid var(--caution);padding:2px 0 2px 10px;margin:0 0 22px}
h1{font:600 30px/1.15 var(--serif);margin:8px 0 6px}
h2{font:600 19px/1.3 var(--serif);margin:34px 0 10px}
.lede{max-width:72ch;margin:0 0 18px}
.k,.note{color:var(--quiet);font-size:13px}.muted,.empty{color:var(--quiet)}.empty{font-style:italic}
.up{color:var(--up)}.down{color:var(--down)}
.badge{display:inline-block;font:500 12px/1.4 var(--sans);padding:0 7px;border-radius:3px;
border:1px solid currentColor;margin-left:6px;vertical-align:2px}
.badge.quiet{border-color:transparent;padding:0;margin-left:0;font-size:11px;font-weight:600}
.badge.synthetic{color:var(--caution)}.badge.historical{color:var(--quiet)}
.synthetic{color:var(--caution);font-weight:600}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;background:var(--sheet);font-size:14px;
border-top:2px solid var(--ink);border-bottom:1px solid var(--rule)}
th,td{padding:8px 12px;text-align:left;vertical-align:top;border-bottom:1px solid var(--rule)}
th{color:var(--quiet);font-weight:500;font-size:13px}
tr:last-child td{border-bottom:none}td.num,th.num{text-align:right}
.sym{font-weight:600;text-decoration:none}.sym .t{text-decoration:underline;text-underline-offset:2px}
.sym small{display:block;font-weight:400;color:var(--quiet);font-size:12px}
.strip{display:inline-flex;gap:3px;vertical-align:middle}
.cell{width:26px;height:26px;display:inline-flex;align-items:center;justify-content:center;
border-radius:3px;font-size:12px;border:1px solid var(--rule);background:var(--sheet);color:var(--quiet)}
.cell.up{background:color-mix(in srgb,var(--up) 16%,var(--sheet));border-color:var(--up);color:var(--up)}
.cell.down{background:color-mix(in srgb,var(--down) 16%,var(--sheet));border-color:var(--down);color:var(--down)}
.cell.abstain{background:repeating-linear-gradient(135deg,var(--sheet) 0 4px,var(--rule) 4px 5px)}
.cell.strong{box-shadow:inset 0 0 0 2px currentColor}
.legend{display:flex;flex-wrap:wrap;gap:6px 18px;align-items:center;margin:10px 0 0}
.legend .cell{width:20px;height:20px;font-size:10px;margin-right:6px}
dl.facts{display:grid;grid-template-columns:max-content 1fr;gap:4px 18px;margin:8px 0 0;max-width:80ch}
dl.facts dt{color:var(--quiet)}dl.facts dd{margin:0}
.horizon{border-top:1px solid var(--rule);padding:12px 0}
.horizon:first-of-type{border-top:2px solid var(--ink)}
.horizon .head{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:baseline}
.horizon .head b{font:600 16px var(--serif)}
.horizon ul{margin:4px 0 0;padding-left:18px}
details summary{cursor:pointer;color:var(--quiet);font-size:13px;margin-top:6px}
figure{margin:6px 0 0}figure svg{display:block;width:100%;height:auto;background:var(--sheet);border-top:2px solid var(--ink)}
figcaption{color:var(--quiet);font-size:13px;margin-top:6px}
svg .line{fill:none;stroke:var(--ink);stroke-width:1.5}svg .axis{fill:var(--quiet);font:12px var(--sans)}
svg .gridline{stroke:var(--rule);stroke-width:1}svg .gap{stroke:var(--down);stroke-width:2}svg .dot{fill:var(--ink)}
.card{background:var(--sheet);border-top:2px solid var(--ink);padding:10px 14px 12px}
.card h3{margin:0 0 4px;font:600 15px var(--serif)}.big{font-size:22px;font-weight:600}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}
.tag{display:inline-block;font:500 11px/1.5 var(--sans);padding:0 6px;border-radius:3px;border:1px solid var(--rule);
color:var(--quiet);margin-left:6px;vertical-align:4px}.nw{white-space:nowrap}
pre{background:var(--sheet);border:1px solid var(--rule);padding:10px;overflow:auto;font-size:12px}
form.inline{display:inline}
button,select{background:var(--sheet);color:var(--ink);border:1px solid var(--rule);border-radius:3px;
padding:5px 10px;font:inherit;cursor:pointer}button:hover{border-color:var(--ink)}
@media (max-width:640px){header,main{padding-left:16px;padding-right:16px}.clock{margin-left:0;width:100%}
h1{font-size:25px}dl.facts{grid-template-columns:1fr}dl.facts dt{margin-top:6px}}
"""

NAV = [("/", "Overview"), ("/accuracy", "Accuracy"), ("/portfolio", "Paper portfolio"),
       ("/traders", "Traders"), ("/settings", "Settings"), ("/health", "Health (JSON)")]


def esc(value) -> str:
    if value is None:
        return '<span class="muted">unavailable</span>'
    return html.escape(str(value))


def page(title: str, body: str, current: str | None = None, as_of: datetime | None = None) -> str:
    nav = "".join(f'<a href="{href}"' + (' aria-current="page"' if href == current else "")
                  + f">{html.escape(label)}</a>" for href, label in NAV)
    clock = f'<span class="clock">as of {as_of:%Y-%m-%d %H:%M} UTC</span>' if as_of else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="light dark">'
            f"<title>{html.escape(title)} — Market Intelligence</title><style>{CSS}</style></head><body>"
            f'<header><span class="brand">Market Intelligence</span><nav aria-label="Main">{nav}</nav>{clock}'
            f'</header><main><p class="banner">{DISCLAIMER}</p>{body}</main></body></html>')


def card(title: str, big: str | None = None, lines=None, tag: str | None = None, raw_lines=None) -> str:
    """`lines` are escaped text; `raw_lines` are pre-rendered (already escaped) HTML."""
    extra = "".join(f'<div class="k">{esc(x)}</div>' for x in (lines or []))
    extra += "".join(f'<div class="k">{x}</div>' for x in (raw_lines or []))
    big_html = f'<div class="big">{esc(big)}</div>' if big is not None else ""
    tag_html = f'<span class="tag">{esc(tag)}</span>' if tag else ""
    return f'<div class="card"><h3>{esc(title)}{tag_html}</h3>{big_html}{extra}</div>'


def table(headers, rows, num_cols=()) -> str:
    if not rows:
        return '<p class="empty">No records yet.</p>'
    num = ' class="num"'
    head = "".join(f'<th scope="col"{num if i in num_cols else ""}>{esc(h)}</th>' for i, h in enumerate(headers))
    body = ""
    for row in rows:
        cells = ""
        for i, cell in enumerate(row):
            cls = ' class="num"' if i in num_cols else ""
            cells += f"<td{cls}>{cell if cell is not None else '—'}</td>"
        body += f"<tr>{cells}</tr>"
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def facts(pairs) -> str:
    """Definition list of (label, pre-rendered HTML) pairs."""
    return '<dl class="facts">' + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in pairs) + "</dl>"


# --- numbers -----------------------------------------------------------------------

def fmt_pct(x) -> str:
    return "—" if x is None else f"{x * 100:+.2f}%"


def fmt_money(x) -> str:
    return "—" if x is None else f"{x:,.2f}"


def fmt_num(x, digits=2) -> str:
    return "—" if x is None else f"{x:,.{digits}f}"


def fmt_price(x) -> str:
    if x is None:
        return "—"
    return f"{x:,.2f}" if abs(x) >= 1 else f"{x:.4g}"


def when(iso_text) -> str:
    if not iso_text:
        return "—"
    try:
        return datetime.fromisoformat(str(iso_text)).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return esc(iso_text)


# --- labels ------------------------------------------------------------------------

def direction_tag(d: str | None) -> str:
    cls = "up" if d == "up" else "down" if d == "down" else "muted"
    glyph = {"up": "▲ ", "down": "▼ "}.get(d or "", "")
    return f'<span class="{cls}">{glyph}{esc(d)}</span>'


def synthetic_badge(is_synth, quiet: bool = False) -> str:
    cls = "badge synthetic quiet" if quiet else "badge synthetic"
    return (f'<span class="{cls}" title="demo data, not market prices">SYNTHETIC</span>' if is_synth else "")


def data_badge(is_synth: bool, data_status: str | None, quiet: bool = False) -> str:
    if is_synth:
        return synthetic_badge(True, quiet)
    return f'<span class="badge historical{" quiet" if quiet else ""}">{esc(data_status or "no data")}</span>'


_GLYPH = {"up": "▲", "down": "▼", "neutral": "◆", "abstain": "○"}


def horizon_strip(forecasts: dict) -> str:
    """Five cells (h1..h5). `forecasts` maps horizon -> stored forecast row (absent = not analysed)."""
    cells = []
    for h in range(1, 6):
        f = forecasts.get(h)
        if f is None:
            label, cls, glyph = f"h{h}: not analysed", "none", "·"
        else:
            d = f["predicted_direction"]
            cls, glyph = (d, _GLYPH[d]) if d in _GLYPH else ("none", "·")
            if str(f["research_state"]).startswith("STRONG"):
                cls += " strong"
            prob = (f", p(up) {f['probability_up']:.2f}" if f["probability_up"] is not None
                    else f", {str(f['probability_status']).replace('_', ' ')}")
            reason = f["state_reason"] or ""
            label = f"h{h}: {d}{prob}; {f['research_state']}" + (f"; {reason}" if reason else "")
        cells.append(f'<span class="cell {cls}" role="img" aria-label="{html.escape(label)}" '
                     f'title="{html.escape(label)}">{glyph}</span>')
    return '<span class="strip">' + "".join(cells) + "</span>"


def strip_legend() -> str:
    items = [("up", "▲", "up"), ("down", "▼", "down"), ("neutral", "◆", "neutral"),
             ("abstain", "○", "abstains (hover for the reason)"), ("none", "·", "not analysed")]
    return ('<p class="legend k">' + "".join(
        f'<span><span class="cell {c}" aria-hidden="true">{g}</span>{html.escape(t)}</span>' for c, g, t in items)
        + "<span>Cells are horizons 1–5. A ringed cell is a STRONG label, which needs a validated gate."
          "</span></p>")


def invalidation_text(conditions) -> list[str]:
    out = []
    for c in conditions or []:
        kind, level, detail = c.get("type"), c.get("level"), c.get("detail") or ""
        if kind == "close_below" and level is not None:
            out.append(f"Ends if a close falls below {fmt_price(level)} ({detail}).")
        elif kind == "close_above" and level is not None:
            out.append(f"Ends if a close rises above {fmt_price(level)} ({detail}).")
        elif kind == "data_stale":
            out.append("Ends if the data goes stale before the deadline (recorded; not yet evaluated).")
        else:
            out.append(f"Ends if: {detail or kind}.")
    return out


# --- charts ------------------------------------------------------------------------

def price_chart(points, missing=(), width=960, height=220) -> str:
    """Closes over time. `points` = [(iso_date, close)]; `missing` = confirmed sessions with no bar."""
    if len(points) < 2:
        return '<p class="empty">Not enough observations to chart.</p>'
    pad_l, pad_r, pad_t, pad_b = 64, 14, 14, 28
    dates = [p[0] for p in points]
    values = [p[1] for p in points]
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    d0 = date.fromisoformat(dates[0])
    days = max((date.fromisoformat(dates[-1]) - d0).days, 1)

    def x(iso):
        return pad_l + (date.fromisoformat(iso) - d0).days / days * (width - pad_l - pad_r)

    def y(v):
        return pad_t + (hi - v) / span * (height - pad_t - pad_b)

    inside = [m for m in missing if dates[0] <= m <= dates[-1]]
    pts = " ".join(f"{x(d):.1f},{y(v):.1f}" for d, v in points)
    gaps = "".join(f'<line class="gap" x1="{x(m):.1f}" x2="{x(m):.1f}" y1="{height - pad_b:.1f}" '
                   f'y2="{height - pad_b - 8:.1f}"><title>no bar on {html.escape(m)}</title></line>' for m in inside)
    grid = "".join(f'<line class="gridline" x1="{pad_l}" x2="{width - pad_r}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                   f'<text class="axis" x="{pad_l - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{fmt_price(v)}</text>'
                   for v in (lo, (lo + hi) / 2, hi))
    axis = (f'<text class="axis" x="{pad_l}" y="{height - 8}">{html.escape(dates[0])}</text>'
            f'<text class="axis" x="{width - pad_r}" y="{height - 8}" text-anchor="end">{html.escape(dates[-1])}</text>')
    last = f'<circle class="dot" cx="{x(dates[-1]):.1f}" cy="{y(values[-1]):.1f}" r="3"/>'
    label = (f"Daily closes {dates[0]} to {dates[-1]}: {len(points)} bars, low {fmt_price(lo)}, "
             f"high {fmt_price(hi)}, last {fmt_price(values[-1])}")
    n = len(inside)
    caption = (f"{len(points)} stored bars; last close {fmt_price(values[-1])} on {dates[-1]}. "
               + (f"{n} missing session{'s' if n != 1 else ''} marked on the baseline." if n
                  else "No missing confirmed sessions in this window."))
    return (f'<figure><svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(label)}">'
            f'{grid}{axis}<polyline class="line" points="{pts}"/>{last}{gaps}</svg>'
            f"<figcaption>{html.escape(caption)}</figcaption></figure>")


def sparkline(values, width=520, height=90) -> str:
    """Values only (no dates), e.g. the paper-equity history."""
    if len(values) < 2:
        return '<p class="empty">Not enough observations to chart.</p>'
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    step = width / (len(values) - 1)
    pts = " ".join(f"{i * step:.1f},{height - (v - lo) / span * (height - 8) - 4:.1f}"
                   for i, v in enumerate(values))
    return (f'<figure><svg viewBox="0 0 {width} {height}" role="img" aria-label="history of {len(values)} '
            f'points, low {fmt_price(lo)}, high {fmt_price(hi)}"><polyline class="line" points="{pts}"/></svg>'
            f"<figcaption>low {fmt_price(lo)}, high {fmt_price(hi)}, {len(values)} points</figcaption></figure>")
