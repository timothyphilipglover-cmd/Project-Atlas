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

# Entries whose ticker means different instruments in different markets. The resolver's
# choice stands as a proposal, but the owner is asked to confirm the intended one.
AMBIGUOUS = {
    "ZETA": ("Hyperliquid's ZETA is a crypto perpetual; CoinGecko's ZETA ticker is ZetaChain (checked "
             "2026-12-12). ZETA is also the NYSE ticker of Zeta Global Holdings, which neither Hyperliquid "
             "nor trade.xyz lists. Confirm the crypto market is the one you mean."),
}
