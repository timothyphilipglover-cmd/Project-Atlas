Recorded responses from the Hyperliquid public Info API (POST https://api.hyperliquid.xyz/info),
captured 2026-12-12 between 08:05 and 08:15 UTC and trimmed to a few markets to keep the
repository small. They are real market data at capture time, used only as deterministic
offline test inputs; nothing here is refreshed automatically.

- perpDexs.json — `{"type":"perpDexs"}` (only the xyz, io and vntl entries kept)
- meta_<dex>.json — `{"type":"metaAndAssetCtxs"[, "dex": <dex>]}` (selected markets only)
- candles_*.json — `{"type":"candleSnapshot","req":{"coin":...,"interval":"1d",...}}`, 13 days
  ending with the in-progress 2026-12-12 candle
