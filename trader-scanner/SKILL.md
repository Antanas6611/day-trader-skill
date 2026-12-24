---
name: trader-scanner
description: >-
  Chart Scanner. Scans thousands of charts for setups: opening-range
  breakouts, flags, oversold bounces. Builds the list of US-listed common
  stocks, ordinary shares and ADRs from Nasdaq Trader's symbol directories,
  runs a scan of daily closes (20-day closing-high breakout, bull flag,
  reclaimed the 20-day average, oversold, oversold bounce), a live
  pre-market gap scan from 4:00 AM ET (price, gap %, activity) and an
  intraday opening-range breakout scan on 5-minute bars, then writes
  trader/watchlist.json for trader-news and trader-entry. A separate swing
  mode finds 2 to 5 day long setups on daily bars across the whole universe,
  then reads their pre-market, and writes trader/swing.json. A BOTTOM_REVERSAL
  mode finds deeply fallen stocks turning up (monthly, weekly and daily bars,
  support and resistance, SEC fundamentals shown) for holds of up to five
  months and writes trader/bottom.json; a daily report puts both top 10s
  together. Free Yahoo data,
  bar by bar. Use when the user says "scan the market", "find me setups",
  "what is breaking out", "opening range breakouts", "scan for bull flags",
  "oversold stocks", "pre-market scan", "pre-market gappers", "gap up",
  "pre-market movers", "swing scan", "swing trades", "2 to 5 day setups",
  "bottom reversal", "fallen stocks", "beaten-down stocks", "recovery
  candidates", "daily report",
  "build my watchlist", "what should I
  look at today", or at the start of a trading day before /trader-news.
argument-hint: "[universe | daily | premarket | orb | swing | swing-history | bottom | bottom-history | bottom-research | bottom-stage | bottom-av | report] [--at HH:MM]"
---

# trader-scanner

The Chart Scanner is the first step of a day trade. It reads thousands of
free charts and lists the ones that match a rule. That is all it does. A scan
is a list of charts that match a rule, not a list of stocks to buy, and a
setup on a chart is not a prediction. Most people who day trade lose money;
the scanner does not change that. It only saves you from flipping through
5,000 charts by hand.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe                       # -> trader/universe.txt
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily                          # before the open -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily --symbols TSLA,NVDA,AMD  # or --watchlist FILE, --limit 200
python3 "${CLAUDE_SKILL_DIR}/scan.py" premarket                      # 4:05 to 9:30 AM ET -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb                            # after 9:50 AM ET -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --at 10:15                 # cut the clock at 10:15 AM ET
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --watchlist trader/watchlist.json --json
python3 "${CLAUDE_SKILL_DIR}/scan.py" swing                          # 2 to 5 day swing, any time -> trader/swing.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" swing --profile my.json --earnings earnings.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" swing-history --limit 500      # walk-forward check -> trader/swing-history.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom                         # BOTTOM_REVERSAL, holds up to 5 months -> trader/bottom.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom --drawdown-pct 40 --stabilization-weeks 2
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom-history                 # every grid variant, train vs test -> trader/bottom-history.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom --valuation trader/valuation.csv   # + forward P/E, EPS 5y, target (optional)
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom-av                      # today's Alpha Vantage share for trader/bottom.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom-stage                   # stage quintiles and old vs new R:R -> trader/bottom-stage.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" bottom-research                # refinements: trades, costs, MAE/MFE, regimes -> trader/bottom-research.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" report                         # swing + bottom top 10 -> trader/report.md
python3 "${CLAUDE_SKILL_DIR}/scan.py" invest                         # VALUE / DIVIDEND / GROWTH / QUALITY, 2-5 months -> trader/invest.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" invest-research --end 2026-07-01 # the study behind their order -> trader/invest-research.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" invest-combo                   # FCF/P, S/P x BOTTOM stage x money flow -> trader/invest-combo.json
```

Flags: `--min-price 5` and `--min-volume` (daily 1,000,000, orb 0),
`--or-minutes 15`, `--max-confirm 200` (orb stage 2),
`--now "2026-10-19 10:15"` (New York time) to pin the clock, `--offline PATH`
to read saved Yahoo files, `--no-write`, `--show N`, `--json`, `--plain`. Exit code 0
when the scan found something, 1 when it found nothing or could not run (the
reason is one plain line).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/universe.txt` | written by `universe`: one `SYMBOL\|Name` a line, read by `daily` and `orb` |
| `trader/watchlist.json` | written by `daily` and `orb`: `mode`, `as_of`, `universe`, `scanned`, `failed`, `hits[]`. trader-news and trader-entry read `hits[].symbol` |
| `trader/config.json` | read by `orb`: `no_entries_after` (default 15:30) |
| `trader/swing.json` | written by `swing` only, never `trader/watchlist.json`: `hits[]` (with `level` = the trigger) and `invalidated[]` |
| `trader/swing-history.json` | written by `swing-history`: counts of which level came first |
| `trader/bottom.json` | written by `bottom` only (never swing.json or watchlist.json): `hits[]` and `invalidated[]` |
| `trader/bottom-history.json` | written by `bottom-history`: every grid variant, train and test, every horizon |
| `trader/bottom-research.json` | written by `bottom-research`: per rule, period (train/test), market (SPY above/below its 200-day average) and horizon: trades, win %, mean and median net return, MAE, MFE, profit factor, at 0, 0.2 and 0.5 % round-trip costs |
| `trader/cache/profile/`, `events/`, `yfund/` | `bottom`'s per-day Yahoo search + RSS (class, headlines), dividends and splits, fundamentals |
| `trader/report.md` | written by `report`: the swing and bottom top 10 tables, TOP 3 sections for Claude |
| `trader/config.json` | `sec_user_agent` ("Your Name you@example.com", your real name and email) for `bottom`'s fundamentals; the placeholder counts as none |
| `trader/cache/` | swing's daily data, one file per request, keyed by the last complete session |

## The universe

`universe` downloads `nasdaqlisted.txt` and `otherlisted.txt` from
nasdaqtrader.com/dynamic/SymDir and keeps a row when, in this order:

1. It is not a test issue, not an ETF, not NextShares.
2. It is a plain ticker: 1 to 5 letters, or 1 to 4 letters plus one class
   letter after a dot (BRK.B). A `$` preferred (ABR$D) is out, and so is a
   `.U`, `.W` or `.R` suffix (units, warrants, rights).
3. Out, whatever else the name says: warrants; SPAC units and rights ("Units,
   each consisting of", "Rights to receive"); notes, ETNs, debentures; a %
   coupon; "Depositary Shares" that are not American or Global (those carry a
   preferred).
4. In: the name calls it common stock, common shares or units, ordinary
   shares, shares of beneficial interest, ADS / ADR / American or Global
   depositary shares, or partnership or trust units.
5. Out: the name still says unit, right, bond, preferred or preference.
6. In: everything else (plain names like "AMETEK, Inc.").

On the Oct 19 2026 files this keeps 5,943. The reel said 5,259: that count
came from an ad hoc filter (names that say common or ordinary, no ADRs). All
5,259 of those are in this list; the 684 extra are mostly ADRs, closed-end
funds and partnership units. The Oct 20 files gave 5,942.

## The daily scan (before the open)

Yahoo's spark endpoint returns closes for 20 symbols a request, so 5,942
symbols take 298 requests. On Oct 20 2026 that took 145 seconds with the
polite pause (0.3 s). Liquidity comes from the spark meta: last price at
least `--min-price` and last session's volume at least `--min-volume`. Run it
before the open or after the close: during the session the volume is the
day's so far, and today's daily bar is left out until 4:00 PM.

The setups are computed from daily closes only (spark has no highs or lows),
so they are close cousins of the reel's `refs/scan.py`, which used highs and
lows:

| setup | the rule on closes |
| --- | --- |
| `breakout_20d` | the last close is above every close of the 20 sessions before it |
| `bull_flag` | up more than 10 % over the 10 sessions before the last 5, then the last 5 closes inside a 5 % range |
| `reclaim_ma20` | the close before was under its 20-day average, the last close is above it |
| `oversold` | RSI 14 (Wilder) under 30 |
| `oversold_bounce` | RSI 14 was under 30 yesterday and today closed up |

A closing-high breakout fires more often than an intraday-high one (KO on
Oct 16 broke its 20-day closing high, not its 20-day intraday high). Hits are
listed most traded first (price times volume).

## The pre-market scan (4:05 to 9:30 AM ET)

`daily` only knows yesterday's close. `premarket` reads today's pre-market
prints. It uses Yahoo's spark with `includePrePost=true`, 5-minute bars from
4:00 AM ET, 20 symbols a request, so the whole universe takes about 297
requests.

- **Price**: the last pre-market print known at the clock. A 5-minute bar
  counts once it is complete, and the live tick counts at its own time.
- **Gap %**: that price against yesterday's regular close. The close is
  Yahoo's `regularMarketPrice`, used only when it is stamped before today's
  4:00 AM and dated the previous trading day. Otherwise the chart is left out
  ("no close from ...").
- **Pre-market volume**: Yahoo reports 0 shares for every pre-market bar
  (checked live on Nov 5 2026, 1-minute and 5-minute bars). The scan never
  makes up a number: the column says n/a. `--pm-volume FILE` adds real
  volumes. The file is `{"TSLA": 812345}` or the FMP connector's
  `aftermarket-quote` answers saved as JSON. On the basic plan FMP answers
  one symbol per call, and only for some symbols: on Nov 5 2026 it gave
  AAPL, TSLA and BABA and refused 13 others as "requires a higher plan". So
  fill the file for the shortlist only, and expect gaps.
- **Activity**: the share of 5-minute slots since 4:00 AM that have a print.
- **Liquidity**: price at least `--min-price` (5) now, and yesterday's
  regular volume at least `--min-volume` (1,000,000).
- **Stocks only**: Yahoo's `instrumentType` must be EQUITY and the exchange
  Nasdaq, NYSE or NYSE American. ETFs are already out of the universe; this
  is a second check.
- **Gappers**: up at least `--min-gap` (2 %) from yesterday's close.
- **Daily setups**: for the `--setup-check` (40) strongest gappers, 3 months
  of daily closes (2 spark requests) give the daily tags above. The bullish
  ones count: breakout, flag, reclaim, oversold bounce.

The ranking rule, 0 to 105 points, is printed in the output and the
watchlist:

| part | points |
| --- | --- |
| gap, capped at +20 % | 40 |
| activity | 20 |
| yesterday's dollar volume, $1M to $1B on a log scale | 15 |
| pre-market volume, 10K to 1M shares on a log scale (0 when unknown) | 10 |
| holding the pre-market high (0 at 5 % off it) | 10 |
| bullish daily setups, 5 each | up to 10 |

The status of each gapper:

| status | when |
| --- | --- |
| `holding_high` | within 1 % of the pre-market high |
| `pulling_back` | 1 to 3 % off the high |
| `fading` | more than 3 % off the high |
| `thin` | prints in under half the slots |
| `stale` | no print for `--stale-minutes` (30) |

A stale chart scores 0 and is never in the top. The scan prints the time of
the newest print. When that print is more than 15 minutes old it prints
DELAYED. `--top` (10) charts are printed. All gappers are written,
best first, with `top[]` naming the printed ones. Before 4:05 AM, from 9:30
AM, on a weekend or holiday it prints one plain line and writes nothing.
Offline replay: `--offline` a saved spark answer with `--now` or `--at`,
plus `--daily-offline` for the setups.

The fixture `tests/fixtures/trader-scanner/premarket-spark-live-2026-11-05-045214.json`
holds 20 real charts fetched at 4:52 AM ET on Nov 5 2026. AAPL closed $349.51
on Nov 4 and printed $350.58 at 4:51 AM (+0.31 %). F's last print was at 4:15
(stale). SPY is out (an ETF).

## The swing scan (2 to 5 trading days, long only)

`swing` looks for setups on DAILY bars first, then reads the pre-market of
the charts that matched. It is separate from `premarket`: no gap is needed,
a small or negative gap never drops a chart, and there is no top-40 cut.

1. **Stage 1, every symbol of `trader/universe.txt`**: spark daily closes
   (1 year, 20 a request, about 295 requests). Liquidity as in `daily`
   (`--min-price 5`, `--min-volume 1,000,000` on the last session). The last
   bar must be the last COMPLETE session (yesterday before 4:00 PM, today
   after the close): today's bar is never read as a close, and a chart whose
   last bar is older is counted as "no close from ...".
2. **Stage 2, every candidate** (`--max-confirm 0`, the default): the v8
   daily chart, one request each, with real open, high, low, close and
   volume. The same setups run again on its closes, then ATR, the daily
   extension check, the trigger and invalidation levels and the volume ratio.
   A bar with a close but no high or low makes the chart fail: nothing is
   filled in. If Yahoo keeps answering 429, it waits once (60 s), then stops
   and prints PARTIAL with the count left.
3. **Stage 3, the confirmed charts only, 4:05 to 9:30 AM ET**: today's
   pre-market prints (spark with pre and post, 20 a request) and a state for
   each. Outside that window the state is `not_checked` and the scan still runs.

The daily data is cached in `trader/cache/` by the last complete session, so
a second run the same morning reads stage 1 and 2 from disk and only
stage 3 goes to the network. `--no-cache` turns it off.

### The profile (every value can be changed)

The built-in profile is called `trial`: the values proposed on Dec 24 2026, a
starting point to test, not strategy rules. `--profile FILE` replaces any key
(JSON, the same shape as `SWING_PROFILE` in scan.py). The profile used is
written into the output.

| key | trial | rule |
| --- | --- | --- |
| `trend.above_ma50` (A1) | true | the last close above its 50-day average |
| `trend.ma20_rising_days` (A2) | 5 | the 20-day average above its value 5 sessions ago |
| `breakout_20d` (B1) | | the existing rule: the close above every close of the 20 before it |
| `near_high_20d.max_below_pct` (B2) | 3.0, above MA20 | at most 3 % under the 20-day closing high, not above it |
| `bull_flag.run_pct / range_pct` (B3) | 10 / 5, above MA20 | the existing flag, plus a close above the 20-day average |
| `reclaim_ma20.require_trend` (B4) | true | the existing reclaim, only when A holds |
| `pullback_ma20` (B5) | 2.0 %, RSI 40 to 55, trend | within 2 % of the 20-day average, RSI 14 from 40 to 55, A holds |
| `oversold_bounce.above_ma50` (B6) | true | the existing bounce, only above the 50-day average |
| `oversold` | context only | RSI under 30 is shown as context, never a setup |
| `confirm.max_ext_atr` (C2) | 3.0 | out when (close - MA20) / ATR 14 is above 3 |
| `confirm.volume_avg_days` (C3) | 20 | volume ratio = last volume / the 20 before it. Shown, never a filter |
| `premarket.extended_pct` (D1) | 5.0 | |
| `premarket.weak_pct` (D2) | 2.0 | |
| `levels.trigger_lookback` | flag 5, near high 20, others 1 | trigger = the highest high of that many sessions |
| `levels.invalidation_lookback` | 5 | invalidation = the lowest low of 5 sessions |
| `levels.priority` | flag, breakout, near high, pullback, reclaim, bounce | the setup that sets the levels when several match |
| `hold_days` | 5 | the earnings window and the longest history horizon |

Each setup also takes `enabled` and `require_trend`.

### Pre-market states (all shown)

| state | when |
| --- | --- |
| `confirming` | above yesterday's close, under the extended line |
| `flat` | from minus `weak_pct` to 0 % |
| `weak` | below minus `weak_pct`, still above the invalidation level |
| `extended` | at or above `extended_pct` |
| `invalidated` | the pre-market price is under the invalidation level. Listed apart, in `invalidated[]` |
| `no_data` | no pre-market print yet |
| `not_checked` | outside 4:05 to 9:30 AM, or offline without `--pm-offline` |

Pre-market volume stays n/a (Yahoo reports 0).

### Order, earnings, output

Order, no score: most setups first, then the smallest distance from the last
close up to the trigger, then the most dollars traded, then the ticker. The
volume ratio is printed and never used.

`--earnings FILE` is optional: `{"TSLA": "2026-11-10"}` or FMP
earnings-calendar rows `[{"symbol": ..., "date": ...}]`. Each hit says
`in_window` (a date in the next `hold_days` sessions), `none_in_window`,
`unknown` (not in the file) or `not_checked` (no file). An unreadable date
is left out, never guessed.

`trader/swing.json` has `mode: "swing"`, `last_session`, the profile, counts,
`hits[]` and `invalidated[]`. Each hit carries `level` (= `trigger_level`), so
`entry.py watchlist --watchlist trader/swing.json --setup level` reads it.
trader-news takes the tickers: `/trader-news TICKER`.

### The history check

`swing-history` runs the stage 1 and 2 rule walk-forward on v8 daily bars
(1 year by default): for each session D, only the bars up to D decide the
setup and the levels, and the next bars are read only to see which level
they reach first, within 2, 3 and 5 sessions (`--horizons`). An open at or
past a level settles that day; both levels inside one bar otherwise is
`ambiguous`. It prints counts and shares of trigger first, invalidation
first, ambiguous and neither, for all setups and per setup. No returns, no
P&L. There is no free pre-market history, so stage 3 is not replayed.

### Limits

- The rest of the pack is built for the day trade: trader-exit,
  trader-timemachine and trader-risk keep their flat-by 15:55 rule and are
  not changed. A swing hit is a list entry, not a plan they can hold overnight.
- Yahoo is free, unofficial and can lag; daily bars are unadjusted closes as
  Yahoo sends them.
- Stage 2 is one request a chart: on a broad day it takes minutes, the cache
  makes the second run fast.

## BOTTOM_REVERSAL (deeply fallen, turning up; holds up to 5 months, long only)

Code in `bottom.py` (the swing mode is untouched). The whole selection is
code; every number is a key of `BOTTOM_PROFILE` ("trial", override with
`--profile FILE`, or `--drawdown-pct` / `--stabilization-weeks` for one run).

1. Stage 1: the whole universe, spark daily closes (the swing mode's cached
   request): the $5 floor on the last complete close and a close from the
   last complete session.
2. Stage 2: every chart at or above $5, its v8 daily chart over 10 years
   (cached). R4: the average volume of the last 20 COMPLETE sessions at
   least 1,000,000 shares (one half day or one busy day does not decide it).
   The history and research commands use the same R4.
   Weekly (Monday-Friday) and monthly bars are built from it; the current
   week and month are to date and end at the last complete session.
3. The rule, all on bars up to the last complete session:
   - R1 drawdown: last close at least `drawdown.min_pct` (30) below the
     highest high of the last 756 sessions (about 3 years; 252 at least).
   - R2 stabilization: the 252-session low (the base low) is at least
     `stabilization.weeks` (4) weeks old.
   - R3 reversal, at least `signals.min_count` (1) of: weekly close above the
     10-week average; a weekly higher low (latest confirmed weekly pivot low
     above the one before, not broken since); last month's RSI 14 (monthly
     closes) under 30 and this month's above it; daily MA20 above MA50.
   - R5 levels: weekly pivots (3 weeks each side, counted only once
     confirmed) over 5 years, merged within 3 %. Targets = the levels above
     the close, nearest first (up to 3). Thesis invalidation = the base low.
4. Fundamentals for every match from SEC XBRL (needs `sec_user_agent`):
   revenue TTM vs a year earlier, net income TTM, free cash flow TTM
   (operating cash flow minus capex), debt vs a year earlier, cash. Red flags
   (revenue down, net loss, FCF negative, debt up) are shown and used in the
   order, never to drop a chart. Missing numbers say n/a.
   When SEC gives nothing (no User-Agent, no CIK, a foreign filer), Yahoo's
   fundamentals-timeseries fills in: TTM from 4 consecutive quarters, growth
   against the TTM a year earlier or else the last two fiscal years, the latest
   quarter against the same quarter a year earlier. Every row names its source
   and period end (`fundamentals.source`, `*_basis`, `*_date`).
5. Marks, never silent drops (`bottom_data.py`, Yahoo search + RSS headlines,
   cached per day): `security_class` (common, reit, etf, fund, spac, other,
   unknown, from Yahoo's quote type and industry); a pending acquisition or
   merger when a headline names this company as the one being bought
   (`deal`, with the per-share price when a headline gives one and the upside
   to it; a withdrawn or terminated deal stays in the list with its note).
   Charts with an announced deal are listed apart (`deals[]`), not ranked.
   Dividends and splits (Yahoo chart events): Yahoo's daily bars are split-
   adjusted but not dividend-adjusted, so the drawdown is price only;
   `dividend_check.drawdown_total_return_pct` adds the dividends paid since
   the high back (Yahoo's adjusted-close formula) and the table shows it next
   to the price drawdown.
   Stage, upside and risk (`stage`, shown in a second table, never a filter):
   the long-term low (the lowest low since the cycle high) and the local low
   (the latest confirmed weekly pivot low) with the rise from each; the share
   of the fall already recovered; upside to the next weekly resistance, the
   next monthly resistance (monthly pivots, `levels.monthly_pivot_months`,
   default = `pivot_weeks`), the 52-week high, the cycle high and the analyst
   target; risk to the nearest support and to the base low, and in ATR(14);
   R:R to the base low (shown) and R:R to the nearest support (used in the
   order). A close sitting on its support (risk under half an ATR) gives a
   very large R:R by construction and is labeled so; `ranking.rr_min_risk_atr`
   can floor the risk at k x ATR (default 0: `bottom-stage` found no floor
   better on the test period).
   Valuation (`valuation`): P/E TTM = close x Yahoo's share count / net income
   TTM, P/FCF; from an optional `--valuation FILE` (CSV or JSON: symbol,
   forward_pe, eps_next_5y_pct, target_price, pe, peg, source, as_of) the
   forward P/E, EPS growth next 5 years, analyst target and PEG = forward P/E /
   EPS growth next 5 years (Finviz's method; a PEG in the file is shown next
   to it). Without the file, Alpha Vantage's OVERVIEW fills forward P/E, P/E,
   analyst target and its own PEG (shown as "AV PEG": not the Finviz method),
   with the fetch date (`av_data.py`). The free key allows about 25 requests a
   day, so each run asks for the day's remaining share, best-ranked first:
   never fetched, then the oldest past `alpha_vantage_refresh_days` (30). The
   answers are kept across days in `trader/cache/av/`, so the coverage grows
   run after run. Key: `ALPHA_VANTAGE_KEY` or `alpha_vantage_key` in
   `trader/config.json` (never printed); `alpha_vantage_daily_limit` (25) for a
   paid key; `--no-av` skips; `bottom-av` collects for an existing
   `trader/bottom.json` without a new scan. Free sources do not give analyst numbers (Yahoo quoteSummary needs
   a crumb, FMP a higher plan), so without the file they are n/a.
6. Pre-market state (4:05-9:30 AM ET), as in swing; a pre-market price under
   the base low is listed apart as invalidated.
7. Order, no weighted score: most reversal signs, then fewest known red flags
   (then fewest missing), then largest reward:risk to target 1 with the risk
   to the nearest support, then dollars traded. A bigger drawdown alone never
   ranks a chart higher. The alternative order (`rank_alt`, the "Alt #"
   column and a second table) puts the smallest distance to the nearest
   support in ATR first, with the same other keys; `ranking.key` swaps which
   one is the main order. Both keep every chart.

While a session runs, Yahoo's price and volume are today's so far. The rule,
the levels and R4 use only COMPLETE daily bars (the volume floor is checked
on the v8 bars in stage 2, so a thin morning never empties the scan); the live price, its change from the last close and today's volume are
shown apart (`session_now`, `complete: false`). The swing mode does the same
for its stage-1 floors (nothing else in swing changed).

Speed: bottom sends its Yahoo requests `--workers` (6) at a time (spark,
v8 charts, profiles, dividends, Yahoo fundamentals); 400 charts at 6 gave 11
a second with no 429. Six 429s in a row stop new requests and the rest is
listed as unchecked, never made up. `--workers 1` is the old one-at-a-time.
daily, orb and swing take `--workers` (6) too: the same requests, the same
answers in the same order (checked by replaying one recorded set of Yahoo
answers to both: identical output in all three). On 2026-12-24 after the
close: daily 172 s -> 14 s, orb 294 s -> 30 s, swing 321 s -> 49 s.

Money flow (shown, never a filter or an order): every match gets CMF 60, the
20-session OBV flow and MFI 14 from its daily bars, and FINRA's Reg SHO short
volume share over 20 sessions (cached in `trader/cache/finra/regsho`; a day
FINRA has not published stays missing). Each is placed in the quintile of
the historical BOTTOM_REVERSAL matches (edges from 2017-2022) with that
quintile's share of failed bottoms in 2023-2026 (`FLOW_RESEARCH` in
bottom.py). It reads as bottom reliability, not as a return forecast: the
strongest-flow quintile did not have a higher median return. Short volume is
extra information only (weak). The table's legend is in Lithuanian.
`--no-finra` skips FINRA.

Research commands (nothing here feeds the scan): `bottom-stability` (the
two orders by year, top 5/10/20 and market regime; `--exclude FILE` for
charts not used to build them) and `flow-research` (OBV, Chaikin money flow,
MFI, relative volume, range in ATR, Wyckoff effort vs result, and FINRA's
Reg SHO short volume, off-exchange share and ATS dark-pool share, kept in
`trader/cache/finra`; quintiles from the train period, horizons 20/40/60/105).

`bottom-history` replays every variant of the grid (drawdown 15/20/30/40/50 %
x stabilization 1/2/4/8 weeks) walk-forward on 10 years: for horizons 2, 3, 5,
20, 40, 60 and 105 sessions it counts which level came first (target 1 or the
base low; both inside one bar = ambiguous) and how often the close h sessions
later is above the signal close, against a baseline (every liquid session,
same levels) and "drawdown only". Signals before `--split` (2023-01-01) are
the train period, the rest the test period: pick on train, check on test.
Counts, not returns. Today's listed stocks only (delisted fallen stocks are
missing, which flatters a bottom rule), signals overlap (episodes = first
day of a run), fundamentals and the pre-market are not replayed.

`bottom-research` tests refinements of the rule as trades: the signal at a
session's close, entry at the next session's OPEN, exit at the close H
sessions later (5, 20, 60, 105), one trade at a time per chart and rule.
Per trade: net return after a 0, 0.2 or 0.5 % round trip, MAE (worst low)
and MFE (best high) from the entry; per rule: trades, win %, mean and median,
profit factor, by period (train / test at `--split`), by market (SPY above or
below its 200-day average on the signal day) and by year. The refinements
(grid values, not live rules until approved): monthly no new 36-month low in
the last 2/3/6 months; monthly MACD(12,26,9) histogram below zero and rising;
a weekly higher low; the end of a consolidation (this week's close above the
high of the previous 13 or 26 weeks whose range is at most 25/35/50 %); a
close through a resistance level with volume at least 1, 1.5 or 2 x the
50-session average; the stock/SPY ratio above its 50- or 130-session
average. "Fundamentals improving before the turn" is not testable: Yahoo
keeps about 5 quarters and SEC point-in-time history needs the User-Agent.

`bottom-stage` replays every live-rule signal and splits it into quintiles
(edges from the train period only) of the recovered share of the fall, the
rise from the long-term and the local low, and both R:R; per quintile:
trades (one at a time per chart), mean and median net return, MAE, MFE,
profit factor and how often the low went under the base low (a failed
bottom). It also compares, week by week, the top 10 by the old R:R key with
the top 10 by the R:R to the nearest support, train against test.

`report` writes `trader/report.md`: the swing top 10 and the BOTTOM_REVERSAL
top 10, every ticker a Finviz link, and a TOP 3 section per category. Claude
fills the TOP 3 only from the listed charts, after /trader-news, the filings
(/trader-analyst) and the fundamentals: why it fell, valuation, catalysts,
the risk that the business keeps getting worse, a holding period of its own
(up to 5 months), price targets from the listed resistance levels and the
conditions that end the thesis (at least: a weekly close under the base low).
trader-exit, trader-timemachine and trader-risk stay day-trade tools.

## INVEST lists: VALUE, DIVIDEND, GROWTH, QUALITY (holds of about 2-5 months, long only)

`python3 scan.py invest` lists every liquid stock (price >= $5, 20-session average >= 1,000,000 shares) in four
categories, each with ONE order chosen by research. Nothing is a filter and there is no combined score: every
stock with prices stays in `trader/invest.json`, a missing number is `n/a` and sorts last. Each category also has
an "after a fall" view (>= 30 % below the 3-year high) with the stage columns (how far it fell, how much of the
fall it has recovered, rise from the 52-week low, BOTTOM_REVERSAL match). Piotroski F-score is its own column.

| Category | Members | Order (all) | Order (after a fall) |
|---|---|---|---|
| VALUE | all | FCF yield (FCF TTM / market value) | sales / market value (1 / P/S) |
| DIVIDEND | paid a dividend in the last 365 days (Yahoo events) | FCF / dividends paid | the same |
| GROWTH | revenue TTM above a year earlier | FCF margin | the same |
| QUALITY | all | FCF margin | gross profit / assets |

Data, point in time: SEC XBRL company facts (10-K/10-Q/20-F; a number counts only from its filing day), TTM
from 12-month spans or FY + YTD - prior YTD, older than 15 months is `n/a`; Yahoo daily bars for prices,
dividends and splits; SEC SIC codes for the industry. Never guessed, shown as `n/a` instead: market value of a
20-F filer (its share count is often one class or ordinary shares, not the listed ADSs), a share count more
than 120 days older than the newest balance sheet, weighted diluted shares not confirmed within 3x by an older
reported count, a gross profit from a cost line under 5 % of revenue, and for SEC SIC 6000-6799 (banks,
brokers, insurers, REITs) the FCF, sales, gross-profit, debt and current-ratio measures. Values that are
usually a tagging problem (FCF margin over 100 %, FCF yield over 50 % ...) carry a warning sign, never a drop.

Each row also carries `data_flags` (stale report, FCF above revenue, FCF over 3x net income, positive FCF in a
net loss, revenue more than doubled, market value from diluted shares) and, for QUALITY, `stability_risks`
(negative equity, debt / equity > 2, interest cover < 1.5, current ratio < 1, negative FCF, net loss, net debt
> 3x FCF): conventional reading points used only to write the warning text. VALUE shows S/P (sales / market
value) and P/S beside it; DIVIDEND keeps the yield and the FCF cover apart and adds a by-yield view for
comparison only.

`python3 scan.py invest-combo` (research only) tests, after a fall, FCF/P or S/P in the top 40 % with the early
stage (< 25 % of the fall recovered), the BOTTOM_REVERSAL match and CMF 60 / OBV 20 / MFI 14 in the top 40 %
(accumulation) or bottom 40 % (distribution), groups fixed in advance, at 20/40/60/105 sessions: excess return
over all fallen stocks of the same months (Newey-West t with lag ceil(h/21) and twice that, and a t from
non-overlapping months), MAE, failed bottoms (a low under the base low), market up / down (SPY vs its 200-day
average), train 2011-2018 / test 2019-2026, and again without the flagged rows. Nothing in it changes a list.

`python3 scan.py invest-research` is the study behind the orders: monthly samples 2011-2026 of every listed
stock with SEC facts (144,662), total return from the next open after 0.2 % costs at 20/40/60/105 sessions,
Spearman IC per month with a Newey-West t, quintiles (mean, median, profit factor, MAE, MFE), years where the
top quintile beat the bottom, contexts all / fallen / fallen and recovered < 25 % / BOTTOM_REVERSAL, train
2011-2018 and test 2019-2026. Metric directions were set before the test. The order of each category is the
metric with the largest TRAIN t-statistic whose top-minus-bottom quintile was positive in train; the test
period only checked it. Results in `trader/invest-research.json`. Only stocks listed today are studied
(survivorship bias: delisted and bankrupt companies are missing, so real losses were larger). Analyst
forecasts and Forward P/E have no free point-in-time history and are not tested.

## The opening-range breakout scan (during the session)

The opening range is the first `--or-minutes` (15) of the session: the 9:30,
9:35 and 9:40 five-minute bars. A hit is the first completed 5-minute bar
to CLOSE above the range high, at that bar's close time.

1. Stage 1, every symbol: spark closes of today's 5-minute bars, 20 a
   request. A chart goes on only if a completed bar after the range closed at
   or above the highest close of the range. That is a necessary condition
   (the range high is at least every range close), so no breakout is lost.
2. Stage 2, each candidate: the v8 chart with real highs and lows, one
   request each. Range high = the highest high of the range bars, range low =
   the lowest low. On a strong morning most charts are candidates, so stage 2
   checks at most `--max-confirm` (200) of them, the most traded first (price
   times volume so far), and prints PARTIAL with the count it skipped.
   `--max-confirm 0` checks them all.

Timing, live on Tue Oct 20 2026 (a strong morning): 100 liquid names at
10:01 AM took 35 seconds (5 spark requests, 70 v8 charts, 51 of 91 usable
charts broke out). The whole universe at 10:03 AM took about 4 minutes (298
spark requests, then 200 v8 charts): 2,448 usable charts, 1,782 candidates,
the 200 most traded checked, 119 of those broke out. For a fast answer, scan
the daily watchlist or a list of names you trade (`--watchlist`, `--symbols`).

A chart is usable only when every 5-minute bar from 9:30 to the cutoff is
there; a missing bar means a halt or a thin stock. Null closes are dropped,
a bar off the 5-minute grid (the live tick, like 10:58:07) is dropped, and a
bar counts only once it is complete (start + 5 minutes). Before 9:50 AM, on a
weekend or holiday, after the close, or after `no_entries_after` (an expired
setup) it prints one plain line and writes nothing. The 1:00 PM early closes
are in the calendar.

## Data and limits

- Yahoo's chart and spark endpoints are free, unofficial and can lag. Bars are
  5-minute bars, bar by bar, never tick by tick. query2 first, query1 on a 429
  or 5xx, one retry after a 5-second wait on a 429.
- Partial results are said as partial: "Fetched 4,980 of 5,259 charts (279
  failed or had no data)". Never round a partial scan up to "the whole market".
- NYSE holidays and early closes for 2026 and 2027 (nyse.com, read 2026-10-13).

## Steps

1. Once a week or so: `scan.py universe`.
2. Before the open: `scan.py daily`. Tell the user the counts (fetched,
   liquid, scanned, hits) and the top few by setup.
   From 4:05 AM ET: `scan.py premarket` for today's gappers. Say the time of
   the newest print, say that pre-market volume is n/a unless a
   `--pm-volume` file gave it, and say that a gap can fill at the open.
3. After 9:50 AM ET (10:15 is the classic): `scan.py orb`. Tell the user how
   many usable charts broke their range and when, and that a later hit is
   closer to the price now.
4. The user picks one chart. Hand it on: `/trader-news TICKER` (what is moving
   it), then `/trader-entry TICKER` (the entry bar by bar). Never pick for them.

## Example: the reel

Monday Oct 19 2026, scan at 10:15 AM over the reel's 234-ticker wall
(`tests/fixtures/trader-scanner/wall5m-2026-10-19.json.gz`, real Yahoo charts):

```
python3 scan.py orb --offline wall5m-2026-10-19.json.gz --now "2026-10-19 10:15" --min-price 0
Fetched 233 of 234 charts (1 failed or had no data); 231 usable; 95 candidates, 95 confirmed with real highs and lows.
42 of 231 charts closed above their opening-range high by 10:15 AM:

| Time | Ticker | Close | Range low | Range high | Over |
| --- | --- | --- | --- | --- | --- |
| 9:50 AM | [AMC](https://finviz.com/quote.ashx?t=AMC) | $2.97 | 2.90 | 2.96 | +0.50% |
...
| 10:15 AM | [TSLA](https://finviz.com/quote.ashx?t=TSLA) | $364.18 | 354.47 | 362.18 | +0.55% |
```

The reel's wall had no price floor (AMC at $2.97 is one of the 42), hence
`--min-price 0`; with the default $5 floor it is 41. TSLA's range is the 9:30
to 9:40 bars, high 362.18, low 354.47; the 10:10 bar closed at 364.18, 0.55 %
over the high, at 10:15 AM. The user picks TSLA and Claude hands it to
`/trader-news TSLA`, then `/trader-entry TSLA`. In the reel the universe was
5,259 US stocks; this tool's rule gives 5,943 on the same files.

The pre-market scan that morning (closes through Fri Oct 16, the reel's daily
charts) tags BLK, CI, XOM and HD a 20-day breakout, CCL a bull flag, F, JPM
and GE a reclaim of the 20-day average, and BAC, MS, RIVN and PLUG oversold,
as the reel did. On closes it also tags KO (breakout), RCL (flag) and PNC (an
oversold bounce).

## Result tables: every ticker is a Finviz link

Every mode (daily, premarket, orb, swing, and swing's invalidated list)
prints its hits as a Markdown table in which the ticker itself is the link
to its Finviz chart: `[TSLA](https://finviz.com/quote.ashx?t=TSLA)`. Finviz
spells a class share with a hyphen, so BRK.B links to `?t=BRK-B` (`BRK.B`
answers 404 there). `--plain` prints the old fixed-width lines; the JSON files
are unchanged.

When Claude shows scanner results in a table of its own (a shortlist, levels
it worked out, a re-sorted list), the Ticker column follows the same rule:
`[SYM](https://finviz.com/quote.ashx?t=SYM)`, a dot turned into a hyphen. No
extra buttons, no map links: the ticker is the link.

## Rules

- Say what was scanned: how many symbols, how many charts came back, how many
  were usable, and the time of the data.
- Say "matched a rule", never "a buy", "a winner" or "a good trade".
- Never print a P&L, a return or a profit figure.
- A hit is stale once the price has moved on. Re-run before acting on it.

## What it never does

It never places, sizes or checks an order, never says which stock to buy,
never calls data real time, and never promises that a setup works.

## Safety

- Education and tooling, not financial advice. A PASS is a rules check, not a recommendation.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
