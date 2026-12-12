# Provider: Tiingo (optional, inactive by default)

Reviewed 2026-12-12 against https://www.tiingo.com/tos (updated 2026-12-03). Adapter:
`src/market_intelligence/providers/tiingo.py` (end-of-day prices for listed stocks and ETFs).

## Why it is off

Atlas stores bars in SQLite and uses them for backtesting and model evaluation. Tiingo's
terms allow that only on a paid **Power** plan:

- §1.6(a): Starter (free) users "may not write, save, archive, back up, or otherwise retain
  Tiingo Data in any persistent or durable storage", including derived products.
- §1.7(c): backtesting and predictive-model use are permitted on Power plans only.
- Free limits, for reference: 500 unique symbols per month, 50 requests per hour, 1000 per
  day, "Internal Use Only".

So the config refuses to enable it unless you state the plan:

```toml
[providers]
enabled = ["hyperliquid", "tiingo", "fixture"]
tiingo_plan = "power"   # "none" (default) keeps Tiingo disabled
```

## Enabling it (owner action)

1. Subscribe to a Power plan yourself and read the current terms.
2. Store the key in the macOS Keychain (never in the config or the repository):
   `security add-generic-password -U -s atlas.tiingo -a api -w`
3. Set `tiingo_plan = "power"` and add `"tiingo"` to `providers.enabled`.
4. Add listed stocks with ids such as `stock:XNAS:AAPL:USD`. These are separate
   instruments from trade.xyz perps (`crypto:HLXYZ:AAPL:USDC`), and Atlas never mixes the two.

The key is sent only as `Authorization: Token <key>` to api.tiingo.com, and logs redact it.
