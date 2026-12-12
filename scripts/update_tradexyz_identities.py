"""Rebuild atlas/data/tradexyz_markets.json from trade.xyz's published specification pages.

Usage (download the two pages yourself, then run offline):
    curl -s https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index.md -o spec.md
    curl -s https://docs.trade.xyz/perpetuals/specifications-and-schedules/pre-ipo-specification-index.md -o pre.md
    .venv/bin/python -I scripts/update_tradexyz_identities.py spec.md pre.md 2026-12-12

The pages are parsed as untrusted data: only table cells are read, nothing is executed.
"""

import html
import json
import re
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src/market_intelligence/atlas/data/tradexyz_markets.json"
SPEC_URL = "https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index"
PRE_URL = "https://docs.trade.xyz/perpetuals/specifications-and-schedules/pre-ipo-specification-index"


def rows(text):
    for m in re.finditer(r'<tr data-market-coin="(xyz:[A-Za-z0-9]+)">(.*?)</tr>', text, re.S):
        cells = [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", c)).split())
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", m.group(2), re.S)]
        yield m.group(1), cells


def classify(desc: str) -> str:
    d = desc.lower()
    if "exchange rate" in d:
        return "fx_perp"
    if " index" in d and ("references the" in d or "tracks" in d) and "share" not in d.split(" index")[0]:
        return "index_perp"
    if any(w in d for w in ("troy ounce", "barrel", "gallon", "bushel", "metric ton", "pound of", "mmbtu", "tonne")):
        return "commodity_perp"
    if re.search(r"\b(etf|fund|shares\))|daily .* bull|daily .* bear|trust\b", d) or "1 share of the " in d:
        return "etf_perp"
    if re.search(r"(share|ads|a-share|ordinary share|common stock|equity share)", d):
        return "equity_perp"
    return "other_perp"


def first_sentence(desc: str) -> str:
    s = re.split(r"(?<=[a-z0-9\)])\. ", desc, maxsplit=1)[0]
    return s[:280]


def main(spec_path, pre_path, fetched):
    markets = {}
    for coin, c in rows(Path(spec_path).read_text(encoding="utf-8")):
        if len(c) < 10:
            continue
        markets[coin] = {"name": c[1], "type": classify(c[2]), "underlying": first_sentence(c[2]),
                         "external_hours": c[8][:200], "internal_hours": c[9][:200], "pre_ipo": None}
    for coin, c in rows(Path(pre_path).read_text(encoding="utf-8")):
        entry = markets.setdefault(coin, {"name": c[1], "type": classify(c[3]) if len(c) > 3 else "other_perp",
                                          "underlying": first_sentence(c[3]) if len(c) > 3 else coin,
                                          "external_hours": "", "internal_hours": "", "pre_ipo": None})
        entry["pre_ipo"] = {"status": c[2] if len(c) > 2 else "", "row": [x[:120] for x in c[4:12]]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"source": [SPEC_URL, PRE_URL], "fetched": fetched, "markets": markets},
                              indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(markets)} markets -> {OUT}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
