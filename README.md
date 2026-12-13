# crypto-scaner

Two Binance scanners (momentum long and momentum short). Each scan also runs the stop-loss
manager, so stops are managed while scans run.

| Part | Files |
|---|---|
| Strategies (unchanged entry rules, indicators, sizing, risk) | `gainers_gh.py`, `gainers_short.py` |
| Market data: **Binance Spot only** | `market_data.py` |
| Execution: **Binance Futures only** (orders, leverage, stops, targets) | `futures_exec.py` |
| Stop manager (runs inside each scan) | `stop_manager.py`, `trail.py`, `gitsync.py` |
| Workflows | `scan.yml`, `tests.yml` |

## Data / execution split
* Prices, 5m/15m/1h/1m candles, 24h ticker, indicators and the BTC filter use
  `data-api.binance.vision` (with `api.binance.com`, `api-gcp`, `api1`, `api2` as automatic
  failover). Override with `SPOT_BASE_URLS=https://a,https://b`.
* Futures contracts quoted per 1000 units (`1000PEPEUSDT`, `1MBABYDOGEUSDT`...) are mapped to
  their Spot pair and scaled, so all prices stay in Futures price space.
* **Futures-only symbols** (e.g. `UBUSDT`, `TRADOORUSDT` have no Spot pair): never scanned;
  if a position already exists on one, the stop manager protects it using the *execution
  venue's* candles (`FUTURES_PRICE_FALLBACK=0` disables this). Nothing crashes.
* The scanner exits with code 2 (red workflow) and logs `RUN FAILED (market data)` if Spot
  is unreachable, the universe is implausibly small, or most requests fail.

## Stop manager
Every `POLL_SECONDS` (10) it reads real positions and conditional orders, then:
1. adopts / drops records so the exchange is always the truth (restart recovery),
2. reads Spot 1m candles since its last look (spikes between polls are not missed; after
   downtime it replays the gap, using 15m candles beyond 16 h),
3. advances the 5% ladder from the CURRENT Spot price change vs entry (+5% -> breakeven,
   +10% -> +5% ...; no candles, uncapped, steps never go back down),
4. replaces the stop: place new -> read back -> cancel old -> confirm exactly one remains,
5. applies the first-step breakout-level exit (`LEVEL_EXIT=candle|live|off`; `candle` is the
   original closed-15m rule). **No take-profit** is set; existing target orders are removed
   (`USE_TARGET=1` restores them),
6. cancels inert leftover orders of finished trades, prunes duplicate stops.

**-2021 handling** (`STOP_2021_POLICY`): default `clamp` - if the ladder level would trigger
immediately, the tightest legal stop (`STOP_CLAMP_BUFFER_PCT`=0.2% beyond the mark) is rested
instead, the position stays open, and the exact ladder level is applied as soon as price
allows. `close` restores the old market-close behaviour.

`manager_state.json` holds the manager's records and close events; scanners mirror step/stop
into their own state files (dashboard) and record closes from it. Positions that are in no
scanner state and carry none of the bot's orders are left alone (`ADOPT_ORPHANS=1` to manage).

## GitHub Actions architecture
* `scan.yml`: runs the two scanners in parallel, job timeout 5 minutes
  (`timeout-minutes: 5`). Manual by default (`workflow_dispatch`); the 15-minute schedule
  is commented out, so an external scheduler must trigger it.
* `tests.yml`: runs the test suite.
* The stop manager's separate workflows (`manager.yml`, `manager-watchdog.yml`) have been
  removed. Stops are moved by the scanner run itself: when a scanner runs it performs one
  stop-manager pass before scanning, so the trailing ladder advances only while scans run.
* Duplicate trades: per-symbol cross-process lock, "position already open" check, a
  deterministic `newClientOrderId` per signal, outcome check by client id after timeouts,
  stale-order cleanup before entry, and `scan.yml` concurrency group `scanner`.

## Configuration
`LEVERAGE`/`MAX_LEVERAGE` (default 20): 20x isolated, position size stays `TRADE_USD`=200 USD
notional (10 USD margin); a symbol that rejects 20x steps down 10/5/3/2/1. **Note:** at 20x
isolated margin the liquidation price is about 5% away, i.e. *before* the 3% stop; the
Telegram message warns `stop is beyond the liquidation price`. Use `MAX_LEVERAGE: "10"` or
lower if you want the stop to fire first.
`REQUIRE_FUTURES_MARKET=1`: in trading mode only coins with a futures market are screened.

## Tests
`pip install requests pytest && python -m pytest tests -q` - fake Binance Futures + fake Spot;
covers API failures (451/429/5xx/timeouts), unsupported Spot symbols, rapid reversals, stop
replacement, restart recovery, duplicate orders, and runs both scanners end to end.

## Filters
* Combined limit: at most `MAX_TOTAL_OPEN` (default 10) open positions across both
  scanners, enforced in `futures_exec.open_trade` under a global lock.
* Volume: a coin's 24h USDT volume must be 0.2% - 5% of BTCUSDT's 24h USDT volume
  (`VOL_MIN_PCT_BTC`, `VOL_MAX_PCT_BTC` in each scanner).
* No run-time limit: `SCAN_BUDGET = 0`, `ORDER_BUDGET = 0`; workflow timeout 5 min.
* 24h-change window (both scanners): 0% to 15% in the scanner's direction. Momentum
  long: up 0-15%; momentum short: down 0-15%. The 15% cap is `MAX_CHANGE` / `MAX_DROP`, the 0% floor is `MIN_CHANGE` / `MIN_DROP`.

## Telegram messages
Only these are sent (formatted in `tg_msgs.py`): entry with the current SL (`🟢` / `⛔`),
SL updates (`🔄`), already-open signals (`🔓`), and how a trade closed (`🔒`). Order-not-placed
warnings and scanner errors are also sent.

## Run-time settings (scan.yml)
* `SPOT_CACHE_TTL=60`: the scanners share the 24h ticker and 5m/15m/1h candles through a
  short-lived disk cache in `.cache/` (ignored by git). 1m candles are never cached, because the
  stop manager needs them fresh. Default `0` (off) in code.
* `STOP_PASS_MIN_GAP=60`: only one stop-management pass per 60 seconds across the scanners, so
  the parallel scanners don't repeat the same position checks. Default `0` (off) in code.
* `MANAGER_CHAIN` (unset): the GitHub check for a running manager is skipped unless set to `1`.
* Each scanner's timing is printed in the scan job log (`<scanner> took Ns`).
* pip dependencies are cached by `actions/setup-python` and installed from `requirements.txt`.

## Entry stop limit
* **Maximum loss: 3%.** `MAX_LOSS_PCT = 0.03` in each scanner and in `stop_manager.py`. The hard stop
  sits 3% from the fill price.
* `MAX_STOP_PCT` (default `3.0`): a signal is skipped if its breakout level (the candle-close
  invalidation) is more than this % from the entry price, or if the stop is more than this % away.
  Logged as `skipped: breakout level is X% from entry`.
* Funding-rate thresholds (`NO_LONG_FUNDING`, `NO_SHORT_FUNDING`) are defined but not applied in any
  scanner. The `funding_blocked` counter in the state files actually counts coins removed by the
  futures-market check.

## Breakout rules (15m)
* **Range:** the breakout level is the highest high (long) or lowest low (short) of the 50 closed
  15m candles before the latest 3 closed candles (`LOOKBACK_15M = 50`, `EXCLUDE_LAST_15M = 3`).
* **Signal:** the latest closed 15m candle must close beyond that level.
* **Candles fetched:** each scanner requests the last 120 closed 15m candles, so the check always
  has the 54 it needs (50 for the range, 3 excluded, 1 breakout candle) with room to spare.
  The check needs at least 53 closed candles.
* **No repeat entries:** each coin records the level it last traded on, and that candle's time, in
  the `used` section of its state file. A new entry on the coin is allowed only if:
  * a new level has been set beyond the traded one (higher for longs, lower for shorts), or
  * a later closed 15m candle has closed back inside the range (at or below the level for longs,
    at or above it for shorts).
  Otherwise the signal is skipped and counted as `dup` in the funnel.
* **Existing state:** coins alerted before this record existed are judged against their current
  level until they trade again, so they can't re-enter on the same breakout.
* Tests for these rules are in `tests/test_breakout_rules.py`.
