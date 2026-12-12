# Trading calendars (cal-2026.12.12.2)

Code: `src/market_intelligence/calendars.py`. CLI: `mi calendars`. Dashboard: Settings →
Trading calendars. New forecasts store `calendar_version` (migration 0011). Ingest runs
store it in `ingest_runs.provenance`. The version string is
`cal-2026.12.12+tz<IANA version>`, for example `cal-2026.12.12+tz2026f`. The tz part is the
system tz database that `zoneinfo` reads (`/usr/share/zoneinfo/+VERSION`). The runtime
stays stdlib-only.

## Day states and rules
Each date has one of five states:
- `open`
- `early_close`
- `special`: trading takes place, but the published hours "may differ"
- `closed`
- `unknown`

A date is `unknown` outside the verified range, and on every date of an unverified
exchange. **Unknown weekdays are never confirmed sessions.**

| Use | Rule on `unknown` dates |
|-----|-------------------------|
| Data acceptance (validation, fixture generation, ingest range) | A weekday bar is kept and flagged `calendar_unverified`. A weekend bar is rejected. |
| Horizon arithmetic (`add_sessions`, strict `sessions_between`) | Raises `CalendarUnknown`. A forecast without a confirmed endpoint abstains, with no endpoint stored. |
| Gap detection (`data status`, `inspect-csv`) | Gaps are reported on confirmed sessions only. Unknown weekdays are counted separately, as "not assessed". |
| Outcome grace period | If the 3-session grace window crosses into unknown dates, the deadline becomes the endpoint close plus 7 days. That is conservative. |
| Paper-ledger staleness label | Unknown weekdays count as sessions (an approximation), so a mark is never called fresh by mistake. |

- **Times:**
  - Session open and close are local exchange times, converted with `zoneinfo`, so DST is
    applied per exchange.
  - Early closes use the published 13:00 ET close.
  - `special` days keep the normal close. That close is never earlier than the real one,
    so a bar never counts as available too early.
- **Crypto:** continuous. One bar per UTC calendar day, observed at the next 00:00 UTC.

## Sources and coverage

| Calendar | Status | Verified range | Hours (local) | Source (retrieved 2026-12-12) |
|----------|--------|----------------|---------------|--------------------------------|
| XNYS | verified | 2024-01-01 – 2028-12-31 | 09:30–16:00 America/New_York; early closes 13:00 | NYSE Group releases: [2024–2026](https://ir.theice.com/press/news-details/2023/NYSE-Group-Announces-2024-2025-and-2026-Holiday-and-Early-Closings-Calendar/default.aspx) (2023-11-10), [2025–2027](https://ir.theice.com/press/news-details/2024/NYSE-Group-Announces-2025-2026-and-2027-Holiday-and-Early-Closings-Calendar/default.aspx) (2024-11-08); [2025-01-09 closure](https://ir.theice.com/press/news-details/2024/The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx); [nyse.com hours page](https://www.nyse.com/markets/hours-calendars) (2026–2028) |
| XNAS | verified (see note) | 2024-01-01 – 2028-12-31 | as XNYS | The NYSE Group schedule above. Nasdaq's [alert ETA2026-69](https://www.nasdaqtrader.com/TraderNews.aspx?id=ETA2026-69) (2026-11-13) confirms the Thanksgiving 2026 closure and the 1:00 p.m. early close. **Nasdaq's own calendar pages were not retrievable** (404 redirect or timeout), so this is a judgment call. |
| XETR | verified | 2026-01-01 – 2028-12-31 | 09:00–17:30 Europe/Berlin | Deutsche Börse [trading calendar 2026 PDF](https://www.cashmarket.deutsche-boerse.com/resource/blob/4481276/1b643791fcb4d60bdd7f25efad3f4626/data/deutsche-boerse-trading-calendar-2026.pdf) and the [2027–2033 page](https://www.cashmarket.deutsche-boerse.com/cash-en/trading/trading-calendar-and-trading-hours). That page says "changes for future years are not excluded". 2026-12-30 and 2027-12-30 are `special`. |
| XTKS | **unverified** | none | 09:00–15:30 Asia/Tokyo (not used for sessions) | [JPX calendar](https://www.jpx.co.jp/english/corporate/about-jpx/calendar/index.html) returned HTTP 403 |
| other venues | **unverified** | none | none | No calendar |
| CRYPTO24x7 | definition | unbounded | UTC days | Spec convention |
| HLXYZ | verified (venue convention) | 2024-01-01 – 2028-12-31 | UTC days, weekdays only, NYSE holidays excluded | trade.xyz specification index (2026-12-12): stock and ETF perps track US hours, and outside them the oracle is an internal EMA. Weekend and holiday candles are dropped as non-sessions. Non-US index perps (JP225, KR200, NIFTY) keep their own local holidays, which are not encoded. |

Verified cases are pinned in `tests/test_calendar_coverage.py`:
- 2025-01-09 closed
- 2027-12-24 closed (Christmas observed)
- 2027-12-31 open (no observance for Saturday 2028-01-01)
- 2028-01-17 closed
- early closes: 2025-07-03, 2025-11-28, 2026-12-24, 2028-07-03
- 2026-07-02 is a normal session
- XETR: 2026-04-06 and 2026-12-31 closed; 2026-12-30 special; 2025 dates unknown
- DST:
  - XNYS closes at 21:00Z on 2025-03-07 and 20:00Z on 2025-03-10
  - XETR closes at 16:30Z on 2026-03-27 and 15:30Z on 2026-03-30
  - XNYS and XETR use different UTC offsets from 2026-03-09 to 2026-03-27

## Exchanges still unsupported
- **XTKS (Tokyo):** no retrievable official calendar. In this period the cash-equity
  close moved from 15:00 to 15:30 (2024-11-05, REPORTED), which a date-versioned calendar
  would also need.
- **XETR before 2026:** the 2025 calendar is not in Deutsche Börse's archive. A 2024 PDF
  is linked there but was not read.
- **XNYS/XNAS before 2024 or after 2028.**
- **Every other venue code.**

## Historic records
- Forecasts written before migration 0011 have `calendar_version` NULL and resolve with
  the frozen `cal-v1` calendars:
  - NYSE holidays 2024–2027
  - no early closes
  - weekday approximation elsewhere
  - opens at 09:00
- Their stored `endpoint_session` and `evaluation_deadline` are never rewritten.
- Stored observations are immutable. Bars ingested before this version on early-close
  days keep `observed_at` 16:00 ET, later than the real 13:00 close. That is conservative:
  no look-ahead.
- Evaluation run ids now include the calendar version, so a re-run under this calendar
  cannot collide with a stored write-once run.

## Limitations
- `observed_at` for XETR is the end of continuous trading (17:30). The closing-auction
  price prints a few minutes later; auction times were not retrieved.
- Unscheduled closures announced after 2026-12-12 are not known until the table is
  updated, which bumps `CALENDAR_SET_VERSION`.


## HLXYZ: trade.xyz perpetuals (added 2026-12-12, calendar set cal-2026.12.12.2)

Instruments with venue `HLXYZ` (for example `crypto:HLXYZ:NVDA:USDC`) are perpetual contracts
that reference US stocks, ETFs, indices and commodities. They trade around the clock, but
outside the underlying's hours their price comes from the venue's internal oracle, not the
listed market. Treating those prices as sessions would mix two price sources. So:

- One session per UTC day on weekdays that are not NYSE holidays, verified for the same
  range as XNYS (2024–2028). Session open and close are 00:00 UTC (`utc_days=True`).
- Weekend and holiday daily candles are dropped by the Hyperliquid adapter and never stored.
- Forecast horizons count these sessions (`horizon_unit = session`). An h1 forecast made
  on Saturday is scored on Monday's bar.
- Gaps, coverage and annualisation in Atlas discovery use this calendar too (rules sel-2),
  so a holiday weekend is not a data gap.
- Limitation: commodity, index and non-US-stock markets on trade.xyz have their own
  external hours. The NYSE calendar is a uniform approximation for them, and the dashboard
  states this.
