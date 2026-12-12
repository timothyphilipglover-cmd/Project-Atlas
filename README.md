# Market Intelligence

Local, research-only market analysis and simulated evaluation for macOS.
**Research / simulation only. Not personalised advice. No real-money execution.**

## Quick start (no install needed)

```sh
uv venv --python 3.12 .venv && uv pip install --python .venv pytest   # once, if .venv is missing
bin/mi doctor                       # environment, storage, migrations, watchlist health
bin/mi fixtures load                # preview demo assets
bin/mi fixtures load --approve      # add them (explicit approval required)
bin/mi asset list
bin/mi asset add stock XNAS AAPL USD --approve
bin/mi asset remove stock:XNAS:AAPL:USD
.venv/bin/python -m pytest          # tests
```

Use `bin/mi --data-dir /tmp/mi-scratch ...` to try things without touching the
real data directory (`~/Library/Application Support/MarketIntelligence`).

See `PROJECT_STATE.md` for status and `CLAUDE.md` for constraints.
