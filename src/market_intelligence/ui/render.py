"""HTML renderer for the Atlas dashboard. Everything is escaped; empty and missing
states are shown as such, never filled with invented values.

Visual system: restrained dark theme, system sans with tabular figures for data.
Bullish = green, bearish = red, HOLD / NO ACTION = neutral grey. Green and red are not
separable for every reader with colour-vision deficiency, so a research state is never
shown by colour alone: it always carries a glyph (▲ ▼ ◆ ○) and its word. Chart series
use a validated categorical order (blue, orange, aqua, yellow; checked against the dark
surface with the dataviz palette validator). Fonts are macOS system fonts: the dashboard
is loopback-only and never loads anything from the network.
"""

from __future__ import annotations

import html
import json
from datetime import date, datetime

DISCLAIMER = "Research / simulation only. Hypothetical outputs; not advice; no real-money execution."
APP = "Atlas"
SERIES = ("#338ced", "#e76624", "#00a888", "#d28e05")  # validated dark-surface order; max 4 series

CSS = """
:root{color-scheme:dark;--bg:#0e1013;--surface:#15181c;--surface-2:#1b1f24;--border:#262b31;
--text:#e8eaed;--muted:#9aa1ab;--faint:#6b727c;--bull:#53c556;--bear:#eb6263;--neutral:#9aa1ab;
--accent:#6aa9f0;--caution:#e0b341;--grid:#2a2f36;--axis:#474c53;
--sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",system-ui,sans-serif}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 var(--sans)}
td,th,.num,.tile .v,svg text{font-variant-numeric:tabular-nums}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
h1[id],h2[id],section[id]{scroll-margin-top:72px}
.toast{position:fixed;right:20px;bottom:20px;z-index:9;max-width:460px;margin:0;box-shadow:0 6px 24px #0008;
animation:toast 9s forwards}@keyframes toast{0%,85%{opacity:1}100%{opacity:0;visibility:hidden}}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:22px;padding:10px 28px;
background:rgba(14,16,19,.94);border-bottom:1px solid var(--border);backdrop-filter:blur(8px)}
.brand{font-weight:650;font-size:16px;letter-spacing:.2px;color:var(--text)}
nav{display:flex;gap:2px}
nav a{color:var(--muted);padding:6px 11px;border-radius:6px}
nav a:hover{color:var(--text);background:var(--surface-2);text-decoration:none}
nav a[aria-current=page]{color:var(--text);background:var(--surface-2)}
.right{margin-left:auto;display:flex;align-items:center;gap:16px}
.clock{color:var(--faint);font-size:12px}
.bell{color:var(--muted);padding:5px 9px;border-radius:6px;border:1px solid var(--border)}
.bell:hover{color:var(--text);text-decoration:none}.bell b{color:var(--text)}
.bell.has{border-color:var(--accent);color:var(--text)}
main{max-width:1240px;margin:0 auto;padding:22px 28px 64px}
.banner{font-size:12px;color:var(--faint);margin:0 0 18px}
.flash{background:var(--surface-2);border:1px solid var(--border);border-left:3px solid var(--accent);
padding:8px 12px;border-radius:6px;margin:0 0 16px}
h1{font-size:24px;font-weight:650;margin:4px 0 6px;letter-spacing:-.2px}
h2{font-size:15px;font-weight:600;margin:30px 0 10px;color:var(--text)}
h2 .count,.sect .count{color:var(--faint);font-weight:500;margin-left:8px}
.sect{font-size:12px;letter-spacing:.9px;text-transform:uppercase;color:var(--muted);font-weight:650;
margin:30px 0 8px;display:flex;align-items:baseline;gap:6px}
.lede{max-width:80ch;margin:0 0 16px;color:var(--muted)}
.k,.note{color:var(--muted);font-size:12px}.muted{color:var(--faint)}.empty{color:var(--faint);font-style:italic}
.bull{color:var(--bull)}.bear{color:var(--bear)}.hold,.none{color:var(--neutral)}
.chip{display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:650;padding:1px 8px;border-radius:999px;
border:1px solid currentColor;white-space:nowrap}
.chip.none{border-color:var(--border);font-weight:500}
.badge{display:inline-block;font-size:11px;font-weight:600;padding:0 6px;border-radius:4px;border:1px solid var(--border);
color:var(--muted);margin-left:6px;vertical-align:1px;white-space:nowrap}
.badge.synthetic{color:var(--caution);border-color:var(--caution)}
.badge.quiet{border-color:transparent;padding:0;margin-left:0}
.q{display:inline-flex;align-items:center;gap:5px;font-size:11px;color:var(--muted);white-space:nowrap}
.q i{width:7px;height:7px;border-radius:50%;display:inline-block;background:var(--faint)}
.q.live i{background:var(--bull)}.q.delayed i{background:var(--caution)}.q.stale i{background:var(--bear)}
.q.unavailable i{background:transparent;border:1px solid var(--faint)}
.synthetic{color:var(--caution);font-weight:600}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;background:var(--surface);border:1px solid var(--border);border-radius:8px;
font-size:13px;overflow:hidden}
th,td{padding:8px 12px;text-align:left;vertical-align:top;border-bottom:1px solid var(--border)}
th{color:var(--faint);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.5px;background:var(--surface)}
tr:last-child td{border-bottom:none}tbody tr:hover td{background:var(--surface-2)}
td.num,th.num{text-align:right}
.sym{font-weight:600;color:var(--text)}.sym .t{color:var(--text)}
.sym small{display:block;font-weight:400;color:var(--faint);font-size:11px;max-width:34ch;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis}
.strip{display:inline-flex;gap:3px;vertical-align:middle}
.cell{width:22px;height:22px;display:inline-flex;align-items:center;justify-content:center;border-radius:4px;
font-size:11px;border:1px solid var(--border);background:var(--surface-2);color:var(--faint)}
.cell.up,.cell.down{color:var(--neutral)}
.cell.up.strong{border-color:color-mix(in srgb,var(--bull) 55%,transparent);color:var(--bull)}
.cell.down.strong{border-color:color-mix(in srgb,var(--bear) 55%,transparent);color:var(--bear)}
.cell.neutral{color:var(--neutral)}
.cell.abstain{background:repeating-linear-gradient(135deg,var(--surface-2) 0 4px,var(--border) 4px 5px)}
.cell.strong{box-shadow:inset 0 0 0 2px currentColor}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center;margin:10px 0 0}
.legend .cell{width:18px;height:18px;font-size:10px;margin-right:5px}
.legend .key{display:inline-block;width:14px;height:2px;margin-right:6px;vertical-align:middle}
dl.facts{display:grid;grid-template-columns:max-content 1fr;gap:5px 18px;margin:8px 0 0;max-width:96ch}
dl.facts dt{color:var(--faint)}dl.facts dd{margin:0}
.panel{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
.horizon{border-top:1px solid var(--border);padding:12px 0}.horizon:first-of-type{border-top:none}
.horizon .head{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:center}
.horizon .head b{font-size:14px}
.horizon ul{margin:4px 0 0;padding-left:18px}
details summary{cursor:pointer;color:var(--muted);font-size:12px;margin-top:6px}
figure{margin:6px 0 0;position:relative}
figure svg{display:block;width:100%;height:auto;background:var(--surface);border:1px solid var(--border);border-radius:8px}
figcaption{color:var(--faint);font-size:12px;margin-top:6px}
svg .line{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
svg .axis{fill:var(--muted);font:11px var(--sans)}
svg .gridline{stroke:var(--grid);stroke-width:1}svg .base{stroke:var(--axis);stroke-width:1}
svg .gap{stroke:var(--bear);stroke-width:2}svg .dot{stroke:var(--surface);stroke-width:2}
svg .xh{stroke:var(--muted);stroke-width:1;stroke-dasharray:3 3;visibility:hidden}
svg .lab{font:600 11px var(--sans);fill:var(--text)}
.tip{position:absolute;pointer-events:none;background:var(--surface-2);border:1px solid var(--border);border-radius:6px;
padding:6px 9px;font-size:12px;display:none;white-space:nowrap;box-shadow:0 4px 14px rgba(0,0,0,.4)}
.tip .d{color:var(--faint)}.tip .r{display:flex;align-items:center;gap:6px}.tip .r b{font-weight:650}
.tip .r i{display:inline-block;width:12px;height:2px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}
.grid.two{grid-template-columns:repeat(auto-fill,minmax(420px,1fr))}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:10px;padding:12px 14px}
.tile h3{margin:0 0 6px;font-size:11px;text-transform:uppercase;letter-spacing:.6px;color:var(--faint);font-weight:650}
.tile .v{font-size:22px;font-weight:600;line-height:1.2}.tile .s{color:var(--muted);font-size:12px;margin-top:3px}
.counts{display:grid;grid-template-columns:auto auto;gap:4px 10px;align-items:center;justify-content:start;
font-size:15px;margin:2px 0 4px}.counts b{font-weight:600}
.tag{display:inline-block;font-size:11px;padding:0 6px;border-radius:4px;border:1px solid var(--border);
color:var(--muted);margin-left:6px;vertical-align:2px}.nw{white-space:nowrap}
pre{background:var(--surface);border:1px solid var(--border);padding:10px;overflow:auto;font-size:12px}
form.inline{display:inline}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:4px 0 12px}
input[type=search],input[type=text],select{background:var(--surface);color:var(--text);border:1px solid var(--border);
border-radius:6px;padding:6px 9px;font:inherit}
input[type=search]{min-width:240px}
button,.btn{background:var(--surface-2);color:var(--text);border:1px solid var(--border);border-radius:6px;
padding:5px 11px;font:inherit;cursor:pointer;display:inline-block}
button:hover,.btn:hover{border-color:var(--muted);text-decoration:none}
button.primary{background:#1f4f86;border-color:#2b65a6}button.primary:hover{border-color:var(--accent)}
button.danger{color:var(--bear)}
.seg{display:inline-flex;border:1px solid var(--border);border-radius:6px;overflow:hidden}
.seg a{padding:4px 10px;color:var(--muted)}.seg a[aria-current=true]{background:var(--surface-2);color:var(--text)}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.unread td:first-child{box-shadow:inset 3px 0 0 var(--accent)}
@media (max-width:760px){header{flex-wrap:wrap;padding:10px 16px}main{padding:16px}.right{margin-left:0}
.grid.two{grid-template-columns:1fr}dl.facts{grid-template-columns:1fr}}
"""

# Crosshair + tooltip for every chart that carries data-chart (values inserted with textContent).
JS = """
document.querySelectorAll('figure[data-chart]').forEach(function(fig){
 var d=JSON.parse(fig.getAttribute('data-chart')),svg=fig.querySelector('svg'),xh=svg.querySelector('.xh'),
 tip=document.createElement('div');tip.className='tip';fig.appendChild(tip);
 function show(ev){var r=svg.getBoundingClientRect(),vx=(ev.clientX-r.left)/r.width*d.w,best=0,bd=1e9;
  for(var i=0;i<d.x.length;i++){var dd=Math.abs(d.x[i]-vx);if(dd<bd){bd=dd;best=i}}
  xh.setAttribute('x1',d.x[best]);xh.setAttribute('x2',d.x[best]);xh.style.visibility='visible';
  tip.textContent='';var t=document.createElement('div');t.className='d';t.textContent=d.d[best];tip.appendChild(t);
  d.s.forEach(function(s){var v=s.v[best];if(v===null)return;var row=document.createElement('div');row.className='r';
   var k=document.createElement('i');k.style.background=s.c;var b=document.createElement('b');b.textContent=s.f[best];
   var n=document.createElement('span');n.textContent=s.n;row.appendChild(k);row.appendChild(b);row.appendChild(n);tip.appendChild(row)});
  tip.style.display='block';var px=d.x[best]/d.w*r.width;tip.style.left=Math.min(px+12,r.width-tip.offsetWidth-4)+'px';
  tip.style.top='8px'}
 svg.addEventListener('pointermove',show);svg.addEventListener('pointerleave',function(){tip.style.display='none';
  xh.style.visibility='hidden'});
});
"""

NAV = [("/", "Overview"), ("/markets", "Markets"), ("/intelligence", "Intelligence"),
       ("/performance", "Performance"), ("/settings", "Settings")]

STATE_DISPLAY = {"STRONG_BUY": ("BUY", "bull", "▲"), "STRONG_SELL": ("SELL", "bear", "▼"),
                 "HOLD": ("HOLD", "hold", "◆"), "NO_ACTION": ("NO ACTION", "none", "○"),
                 "INSUFFICIENT_DATA": ("INSUFFICIENT DATA", "none", "○")}

TYPE_LABEL = {"crypto_perp": "Crypto perp", "equity_perp": "Stock perp", "etf_perp": "ETF perp",
              "index_perp": "Index perp", "commodity_perp": "Commodity perp", "fx_perp": "FX perp",
              "pre_ipo_perp": "Pre-IPO perp", "other_perp": "Perp (unverified)", "stock": "Stock", "etf": "ETF",
              "crypto_spot": "Crypto", "unspecified": "—"}


def esc(value) -> str:
    if value is None:
        return '<span class="muted">unavailable</span>'
    return html.escape(str(value))


def page(title: str, body: str, current: str | None = None, as_of: datetime | None = None,
         unread: int = 0, flash: str | None = None) -> str:
    nav = "".join(f'<a href="{href}"' + (' aria-current="page"' if href == current else "")
                  + f">{html.escape(label)}</a>" for href, label in NAV)
    clock = f'<span class="clock">as of {as_of:%Y-%m-%d %H:%M} UTC</span>' if as_of else ""
    bell_label = f"Notifications, {unread} unread" if unread else "Notifications"
    bell = (f'<a class="bell{" has" if unread else ""}" href="/notifications" aria-label="{bell_label}"'
            + (' aria-current="page"' if current == "/notifications" else "")
            + f'>&#128276; <b>{unread}</b></a>' if unread else
            f'<a class="bell" href="/notifications" aria-label="{bell_label}"'
            + (' aria-current="page"' if current == "/notifications" else "") + ">&#128276;</a>")
    flash_html = f'<p class="flash toast" role="status">{html.escape(flash)}</p>' if flash else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="dark">'
            f"<title>{html.escape(title)} — {APP}</title><style>{CSS}</style></head><body>"
            f'<header><span class="brand">{APP}</span><nav aria-label="Main">{nav}</nav>'
            f'<span class="right">{clock}{bell}</span></header>'
            f'<main><p class="banner">{DISCLAIMER}</p>{flash_html}{body}</main><script>{JS}</script></body></html>')


def tile(title: str, value: str | None, sub=None, raw_value: str | None = None, raw_sub=None) -> str:
    """Stat tile. `value`/`sub` are escaped text; `raw_*` are pre-rendered HTML."""
    v = raw_value if raw_value is not None else (esc(value) if value is not None
                                                  else '<span class="muted">—</span>')
    subs = "".join(f'<div class="s">{esc(x)}</div>' for x in (sub or []))
    subs += "".join(f'<div class="s">{x}</div>' for x in (raw_sub or []))
    return f'<div class="tile"><h3>{esc(title)}</h3><div class="v">{v}</div>{subs}</div>'


def card(title: str, big: str | None = None, lines=None, tag: str | None = None, raw_lines=None) -> str:
    """Compatibility wrapper: a stat tile with an optional tag."""
    head = title + (f" · {tag}" if tag else "")
    return tile(head, big, lines, raw_sub=raw_lines)


def table(headers, rows, num_cols=(), row_classes=None) -> str:
    if not rows:
        return '<p class="empty">No records yet.</p>'
    num = ' class="num"'
    head = "".join(f'<th scope="col"{num if i in num_cols else ""}>{esc(h)}</th>' for i, h in enumerate(headers))
    body = ""
    for n, row in enumerate(rows):
        cells = ""
        for i, cell in enumerate(row):
            cls = ' class="num"' if i in num_cols else ""
            cells += f"<td{cls}>{cell if cell is not None else '—'}</td>"
        rc = f' class="{row_classes[n]}"' if row_classes and row_classes[n] else ""
        body += f"<tr{rc}>{cells}</tr>"
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def facts(pairs) -> str:
    """Definition list of (label, pre-rendered HTML) pairs."""
    return '<dl class="facts">' + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in pairs) + "</dl>"


def button_form(action: str, label: str, token: str, return_to: str, fields: dict | None = None,
                cls: str = "") -> str:
    """A POST button for one dashboard action (token-protected, returns to `return_to`)."""
    hidden = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(str(v))}">'
                     for k, v in (fields or {}).items())
    return (f'<form class="inline" method="post" action="/action/{html.escape(action)}">'
            f'<input type="hidden" name="token" value="{html.escape(token)}">'
            f'<input type="hidden" name="return_to" value="{html.escape(return_to)}">{hidden}'
            f'<button type="submit"{f" class={chr(34)}{cls}{chr(34)}" if cls else ""}>{html.escape(label)}</button>'
            f"</form>")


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


def change(x) -> str:
    """Signed percentage with a glyph; colour is never the only cue."""
    if x is None:
        return '<span class="muted">—</span>'
    cls, g = ("bull", "▲") if x > 0 else ("bear", "▼") if x < 0 else ("hold", "◆")
    return f'<span class="{cls}">{g} {abs(x) * 100:.2f}%</span>'


# --- labels ------------------------------------------------------------------------

def state_chip(state: str | None, title: str | None = None) -> str:
    label, cls, glyph = STATE_DISPLAY.get(state or "", (state or "—", "none", "·"))
    t = f' title="{html.escape(title)}"' if title else ""
    return f'<span class="chip {cls}"{t}>{glyph} {html.escape(label)}</span>'


def quote_badge(state: str | None, extra: str | None = None) -> str:
    s = state or "unavailable"
    txt = s + (f" · {extra}" if extra else "")
    return f'<span class="q {html.escape(s)}"><i aria-hidden="true"></i>{html.escape(txt)}</span>'


def type_label(t: str | None) -> str:
    return TYPE_LABEL.get(t or "unspecified", t or "—")


def direction_tag(d: str | None, validated: bool = False) -> str:
    """The model's direction. Green/red only for a validated BUY/SELL; an unvalidated lean stays grey."""
    cls = ("bull" if d == "up" else "bear" if d == "down" else "muted") if validated else "muted"
    glyph = {"up": "▲ ", "down": "▼ "}.get(d or "", "")
    return f'<span class="{cls}">{glyph}{esc(d)}</span>'


def synthetic_badge(is_synth, quiet: bool = False) -> str:
    cls = "badge synthetic quiet" if quiet else "badge synthetic"
    return (f'<span class="{cls}" title="demo data, not market prices">SYNTHETIC</span>' if is_synth else "")


def data_badge(is_synth: bool, data_status: str | None, quiet: bool = False) -> str:
    if is_synth:
        return synthetic_badge(True, quiet)
    return f'<span class="badge{" quiet" if quiet else ""}">{esc(data_status or "no data")}</span>'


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
            if str(f.get("decision_state", f["research_state"])).startswith("STRONG"):
                cls += " strong"
            prob = (f", p(up) {f['probability_up']:.2f} calibrated" if f["probability_up"] is not None
                    else ", NOT CALIBRATED" if f["probability_status"] == "not_calibrated"
                    else f", {str(f['probability_status']).replace('_', ' ')}")
            reason = f["state_reason"] or ""
            state = f.get("decision_state", f["research_state"])
            if state == "LEGACY":
                state = f["research_state"]
            shown = STATE_DISPLAY.get(state, (state,))[0]
            label = f"h{h}: {d}{prob}; {shown}" + (f"; {reason}" if reason else "")
        cells.append(f'<span class="cell {cls}" role="img" aria-label="{html.escape(label)}" '
                     f'title="{html.escape(label)}">{glyph}</span>')
    return '<span class="strip">' + "".join(cells) + "</span>"


def strip_legend() -> str:
    items = [("up strong", "▲", "BUY (validated)"), ("down strong", "▼", "SELL (validated)"),
             ("up", "▲", "leans up, not validated"), ("down", "▼", "leans down, not validated"),
             ("neutral", "◆", "neutral"), ("abstain", "○", "abstains (hover for the reason)"),
             ("none", "·", "not analysed")]
    return ('<p class="legend k">' + "".join(
        f'<span><span class="cell {c}" aria-hidden="true">{g}</span>{html.escape(t)}</span>' for c, g, t in items)
        + "<span>Cells are horizons 1–5. Green and red appear only on a validated BUY/SELL; an unvalidated "
          "leaning stays grey and is not a signal.</span></p>")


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

def _chart_data(width, xs, dates, series) -> str:
    """JSON for the hover layer: x positions, date labels, per-series values and formatted values."""
    payload = {"w": width, "x": [round(x, 1) for x in xs], "d": dates,
               "s": [{"n": name, "c": color, "v": vals, "f": [fmt_price(v) if v is not None else "" for v in vals]}
                     for name, color, vals in series]}
    return html.escape(json.dumps(payload, separators=(",", ":")), quote=True)


def price_chart(points, missing=(), width=960, height=240, name: str = "close") -> str:
    """Closes over time. `points` = [(iso_date, close)]; `missing` = confirmed sessions with no bar."""
    if len(points) < 2:
        return '<p class="empty">Not enough observations to chart.</p>'
    pad_l, pad_r, pad_t, pad_b = 64, 16, 14, 28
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
    base = f'<line class="base" x1="{pad_l}" x2="{width - pad_r}" y1="{height - pad_b}" y2="{height - pad_b}"/>'
    axis = (f'<text class="axis" x="{pad_l}" y="{height - 8}">{html.escape(dates[0])}</text>'
            f'<text class="axis" x="{width - pad_r}" y="{height - 8}" text-anchor="end">{html.escape(dates[-1])}</text>')
    color = SERIES[0]
    last = f'<circle class="dot" cx="{x(dates[-1]):.1f}" cy="{y(values[-1]):.1f}" r="4" fill="{color}"/>'
    xh = f'<line class="xh" x1="0" x2="0" y1="{pad_t}" y2="{height - pad_b}"/>'
    label = (f"Daily closes {dates[0]} to {dates[-1]}: {len(points)} bars, low {fmt_price(lo)}, "
             f"high {fmt_price(hi)}, last {fmt_price(values[-1])}")
    n = len(inside)
    caption = (f"{len(points)} stored bars; last close {fmt_price(values[-1])} on {dates[-1]}. "
               + (f"{n} missing session{'s' if n != 1 else ''} marked on the baseline." if n
                  else "No missing confirmed sessions in this window."))
    data = _chart_data(width, [x(d) for d in dates], dates, [(name, color, values)])
    return (f'<figure data-chart="{data}"><svg viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{html.escape(label)}">{grid}{base}{axis}'
            f'<polyline class="line" stroke="{color}" points="{pts}"/>{last}{gaps}{xh}</svg>'
            f"<figcaption>{html.escape(caption)}</figcaption></figure>")


def compare_chart(series, width=960, height=300) -> str:
    """2–4 series, each [(iso_date, value)] already rebased to 100 on a common start date.
    One axis (indexed), legend plus direct end labels, colours in the validated fixed order."""
    series = [(n, pts) for n, pts in series if len(pts) >= 2][:len(SERIES)]
    if len(series) < 2:
        return '<p class="empty">Pick at least two instruments with overlapping stored history.</p>'
    pad_l, pad_r, pad_t, pad_b = 56, 90, 14, 28
    all_dates = sorted({d for _, pts in series for d, _ in pts})
    vals = [v for _, pts in series for _, v in pts]
    lo, hi = min(vals + [100.0]), max(vals + [100.0])
    span = (hi - lo) or 1.0
    d0 = date.fromisoformat(all_dates[0])
    days = max((date.fromisoformat(all_dates[-1]) - d0).days, 1)

    def x(iso):
        return pad_l + (date.fromisoformat(iso) - d0).days / days * (width - pad_l - pad_r)

    def y(v):
        return pad_t + (hi - v) / span * (height - pad_t - pad_b)

    grid = "".join(f'<line class="gridline" x1="{pad_l}" x2="{width - pad_r}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                   f'<text class="axis" x="{pad_l - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:.0f}</text>'
                   for v in sorted({lo, 100.0, hi}))
    axis = (f'<text class="axis" x="{pad_l}" y="{height - 8}">{html.escape(all_dates[0])}</text>'
            f'<text class="axis" x="{width - pad_r}" y="{height - 8}" text-anchor="end">'
            f'{html.escape(all_dates[-1])}</text>')
    lines, labels, legend, hover = "", "", "", []
    used_y: list[float] = []
    for i, (name, pts) in enumerate(series):
        c = SERIES[i]
        lines += (f'<polyline class="line" stroke="{c}" points="'
                  + " ".join(f"{x(d):.1f},{y(v):.1f}" for d, v in pts) + '"/>')
        ly = y(pts[-1][1])
        while any(abs(ly - u) < 13 for u in used_y):  # keep end labels apart
            ly += 13
        used_y.append(ly)
        labels += (f'<circle class="dot" cx="{x(pts[-1][0]):.1f}" cy="{y(pts[-1][1]):.1f}" r="4" fill="{c}"/>'
                   f'<text class="lab" x="{x(pts[-1][0]) + 8:.1f}" y="{ly + 4:.1f}">{html.escape(name)}</text>')
        legend += f'<span><span class="key" style="background:{c}"></span>{html.escape(name)}</span>'
        m = dict(pts)
        hover.append((name, c, [m.get(d) for d in all_dates]))
    xh = f'<line class="xh" x1="0" x2="0" y1="{pad_t}" y2="{height - pad_b}"/>'
    base = f'<line class="base" x1="{pad_l}" x2="{width - pad_r}" y1="{y(100):.1f}" y2="{y(100):.1f}"/>'
    data = _chart_data(width, [x(d) for d in all_dates], all_dates, hover)
    late = [f"{n} from {pts[0][0]}" for n, pts in series if pts[0][0] != all_dates[0]]
    label = "Indexed closes (start = 100): " + ", ".join(f"{n} {pts[-1][1]:.1f}" for n, pts in series)
    return (f'<figure data-chart="{data}"><svg viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="{html.escape(label)}">{grid}{base}{axis}{lines}{labels}{xh}</svg>'
            f'<figcaption><span class="legend">{legend}</span>Each line is rebased to 100 at its first bar in '
            f'the window ({html.escape(all_dates[0])}' + (f"; {html.escape(', '.join(late))}" if late else "")
            + "). Different instruments trade on different calendars; each line uses its own stored sessions."
            "</figcaption></figure>")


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
            f'points, low {fmt_price(lo)}, high {fmt_price(hi)}"><polyline class="line" stroke="{SERIES[0]}" '
            f'points="{pts}"/></svg>'
            f"<figcaption>low {fmt_price(lo)}, high {fmt_price(hi)}, {len(values)} points</figcaption></figure>")
