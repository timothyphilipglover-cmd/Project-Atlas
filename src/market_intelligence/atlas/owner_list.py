"""The owner's personal asset list exactly as supplied in the Project Atlas directive
(info/ATLAS_DIRECTIVE.md, section 5, Group A). 41 entries; the directive notes SOL and
SOLANA may be aliases. Order is preserved. Nothing is dropped, renamed or replaced here:
resolution happens in atlas/allocation.py and every outcome is recorded.
"""

OWNER_LIST_SOURCE = "Project Atlas Simplified Master Directive, section 5, Group A (2026-12-12)"

OWNER_LIST = (
    "CRWD", "AVGO", "MU", "NVDA", "BE", "SOXL", "PANW", "TSLA", "SNDK", "NBIS", "BTC", "AMZN", "GOLD",
    "GOOGL", "MSFT", "MSRT", "LITE", "AAPL", "NOW", "IBM", "INTC", "NFLX", "COST", "SPACEX", "ETH",
    "XYZ100", "SP500", "ANT", "HYPE", "ZEC", "SOL", "META", "SILVER", "AMIS", "PUMP", "TRUMP", "SOLANA",
    "WLFI", "MUU", "JUP", "ZETA",
)

PERSONAL_TARGET = 40
