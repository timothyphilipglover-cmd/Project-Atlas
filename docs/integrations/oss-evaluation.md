# OSS evaluation: OpenBB, GS Quant, TradingAgents

Retrieved: 2026-12-12 from GitHub (`gh api` metadata, LICENSE, pyproject/package.json, README, CHANGELOG) and PyPI JSON.
Nothing was installed. Target environment: stdlib-only Python 3.12 app on a 16 GB M4 Mac (CLAUDE.md says "Runtime is stdlib-only" and "no large dependencies without user approval").


## Atlas classification (directive categories, 2026-12-12)

| Project | Classification | What that means here |
|---|---|---|
| TradingAgents | **REJECT** (for integration) | Since v1.0.0 it is a Node 22 CLI that sends questions and data to cloud LLMs and needs a Tauric key for market data. Atlas is stdlib Python, local and deterministic. LLM narratives are not validated signals. The part worth having, explicit evidence for and against each view, is already done deterministically: every forecast stores evidence and counter-evidence. Revisit only as an external, opt-in research-text tool whose output is logged and evaluated like any other feature. |
| OpenBB | **DEFER** | Apache-2.0 and well designed, but it is a large dependency tree (FastAPI, pydantic and about 25 provider packages) and stores provider keys outside the Keychain. Atlas's provider-adapter shape follows the same idea (provider → standard record → router) without the dependency. Reconsider as a separate opt-in process if Atlas needs official macro sources (FRED, ECB, OECD). |
| GS Quant | **PARTIALLY REUSE** (conventions only, no code) | The package needs institutional Marquee credentials for data and pulls in numpy, pandas, scipy and statsmodels. Atlas reuses only standard formula conventions for returns, rolling realised volatility, annualisation and drawdown, written from scratch in the standard library (`analysis/indicators.py`, the compare view). No gs-quant code is copied or imported. |

None of the three is installed or imported. The runtime stays stdlib-only.

## Summary table

| | OpenBB (ODP / Platform) | GS Quant | TradingAgents |
|---|---|---|---|
| Repo | OpenBB-finance/OpenBB | goldmansachs/gs-quant | TauricResearch/TradingAgents |
| Licence (SPDX) | **Apache-2.0** (LICENSE file text; GitHub reports `NOASSERTION` because of a preamble) | **Apache-2.0** | **Apache-2.0** |
| Latest release | `openbb-v5.0.0` "OpenBB V5" and ODP Desktop v2.0.0, both 2026-09-30. PyPI `openbb` 5.0.0 | `release-2.5.1`, 2026-12-09 (PyPI 2.5.1) | `v1.0.2`, 2026-12-04 |
| Last commit | 2026-11-29 (branch `develop`) | 2026-12-09 | 2026-12-12 |
| Maintenance | Active | Active | Very active. Rewritten in Nov 2026 (see below) |
| Language / runtime | Python. Repo pyproject says `>=3.11.5,<4`; PyPI metadata says `>=3.10,<4` (they disagree). 3.12 is in range | Python `>=3.10` (README + PyPI). PyPI classifiers list 3.10–3.14, including 3.12 | **TypeScript/Node `>=22`** since v1.0.0. The last Python line is v0.7.1 (`>=3.11`, LangChain/LangGraph) |
| Key deps | Meta-package pulling about 25 `openbb-*` extensions. Core needs fastapi, uvicorn, pydantic 2, aiohttp, requests, pyjwt, websockets, ruff, plus pandas and flask extras | numpy, pandas, scipy, statsmodels, lmfit, httpx, requests, websockets, opentelemetry-sdk, msgpack, pydash, … | ai-sdk providers (OpenAI, Anthropic, Google, DeepSeek, OpenRouter), ink/react, pdfkit, yahoo-finance2, zod |
| Install footprint | Large: hundreds of MB once transitive deps are counted (estimate, UNVERIFIED). The `openbb` wheel is a 3.9 KB meta-package | gs_quant wheel 1.4 MB plus the scientific stack, likely 150–300 MB (estimate, UNVERIFIED) | Node 22 toolchain plus npm tree, or a curl-pipe-sh binary installer (size UNVERIFIED) |
| Relevant features | Unified data access (equity, crypto, economy, FRED, SEC, ECB, OECD, …), quantitative and technical routers, REST API and MCP server | `gs_quant.timeseries`: returns, volatility, Sharpe, statistics and technicals on pandas Series. Backtesting. Marquee data and risk | Multi-agent LLM research (Equity, Macro, Quant, Risk agents). Cited answers. PDF/Markdown export. Does **not** place trades |
| Keys / data | Many providers need their own API keys (e.g. FRED); per-provider requirements UNVERIFIED | Client id and secret "available to institutional clients of Goldman Sachs" (Marquee) for API and data functions | LLM provider key (Tauric, OpenAI, Anthropic, Google, DeepSeek, OpenRouter) or a self-hosted model. **Tauric API key** for market data, filings and news |
| Recommendation (Atlas) | **DEFER** | **PARTIALLY REUSE** (formula conventions only) | **REJECT** for integration |

## OpenBB (Open Data Platform)
- Sources: https://github.com/OpenBB-finance/OpenBB/blob/develop/LICENSE · https://github.com/OpenBB-finance/OpenBB/blob/develop/openbb_platform/pyproject.toml · https://github.com/OpenBB-finance/OpenBB/blob/develop/openbb_platform/core/pyproject.toml · https://pypi.org/project/openbb/ · https://docs.openbb.co
- Relevance: the strongest candidate as a *reference* for provider-adapter design (provider → standard model → router), and as a list of free official data sources (FRED, ECB, OECD, SEC, Fed). Optional `openbb-crypto`, `openbb-equity`, `openbb-quantitative` and `openbb-technical` routers exist.
- Security: installing it pulls in a FastAPI/uvicorn server and an MCP server stack (they run only when started), plus many third-party provider packages. That is a large supply-chain surface. Provider credentials are stored in OpenBB's own settings files (location and format UNVERIFIED), which conflicts with the project's Keychain-only rule. Each provider's ToS still applies to stored data.
- Recommendation: **defer.** It breaks the stdlib-only runtime and its footprint is heavy. Reuse ideas only (data-model normalisation, list of official free sources). If needed later, run it as a separate opt-in process behind a provider adapter, never in-process.

## GS Quant
- Sources: https://github.com/goldmansachs/gs-quant · https://pypi.org/project/gs-quant/ · https://developer.gs.com/docs/gsquant/
- README: "In order to access the APIs you will need a client id and secret. These are available to institutional clients of Goldman Sachs." So Marquee data, risk and pricing are effectively unavailable to this project.
- The `gs_quant/timeseries/` modules (econometrics: `returns`, `prices`, `sharpe_ratio`, `excess_returns`; `statistics.py`; `technicals.py`; `backtesting.py`) operate on pandas Series. But `econometrics.py` imports `GsDataApi` and `Asset` at module level, so even the "pure" functions pull in the whole package and its scientific stack. Which functions need no credentials was not tested (UNVERIFIED).
- Security: a credentialed client to GS endpoints with OpenTelemetry deps. No credentials will exist here, so the risk is mainly supply chain and footprint.
- Recommendation: **defer.** Credentials are institutional-only and numpy/pandas/scipy/statsmodels break stdlib-only. Allowed alternative: re-implement the few formulas needed (simple/log returns, rolling vol, Sharpe, drawdown) in stdlib. Cite gs-quant as a reference and keep Apache-2.0 NOTICE attribution if any code is adapted.

## TradingAgents
- Sources: https://github.com/TauricResearch/TradingAgents/blob/main/package.json · https://github.com/TauricResearch/TradingAgents/blob/main/CHANGELOG.md · https://github.com/TauricResearch/TradingAgents/blob/main/docs/usage.md · https://github.com/TauricResearch/TradingAgents/tree/v0.7.1 · paper https://arxiv.org/abs/2412.20138
- **Major change:** v1.0.0 (2026-11-24) is a Node/TypeScript CLI ("Towards Agentic Finance Research"), installed with `curl -fsSL https://tauric.ai/tradingagents/install.sh | sh` or `npm i -g @tauric/tradingagents`. The Python LangGraph framework from the paper survives only in tags ≤ v0.7.1 (2026-10-27).
- Data comes "with a Tauric API key" (market data, fundamentals, filings, news, economic series, prediction-market odds). `yahoo-finance2` is listed as a dependency in package.json. How it is used is UNVERIFIED, and so are Yahoo's terms for storage.
- Security and privacy:
  - Questions and tool results go to the chosen LLM provider.
  - Optional **session sync to the Tauric account** (off until enabled; "turning it off deletes nothing already copied").
  - Updates are offered at start.
  - curl-pipe-sh install.
  - LLM outputs are untrusted text and must never become instructions or signals without evaluation (spec: consensus is not skill).
- Recommendation: **defer.** It is a different runtime (Node 22), needs a paid or third-party key and sends data to cloud LLMs. Its multi-agent design is no evidence of predictive skill. The legacy Python v0.7.1 brings LangChain/LangGraph plus provider SDKs, which is equally non-stdlib. Revisit at spec stage 4 ("evaluate optional repositories") only as an external, opt-in, research-text tool whose outputs are logged and evaluated like any other feature.

## Bottom line
No project should be integrated into the stdlib runtime now. All three are Apache-2.0, so ideas and small re-implemented formulas (with attribution) are permitted. The smallest worthwhile piece is a stdlib re-implementation of returns, volatility and Sharpe calculations modelled on `gs_quant.timeseries`. It needs no dependency, credentials or network.
