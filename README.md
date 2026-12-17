# crypto-scaner

Two Binance scanners: **Long** (`gainers_gh.py`) and **Short** (`gainers_short.py`). Each run also
does one stop-manager pass. Data = Binance Spot (`market_data.py`); orders = Binance Futures
(`futures_exec.py`); stops = `stop_manager.py`, `trail.py`, `gitsync.py`.

## Entry rules (both sides mirrored)
* **24h change:** Long -15% to +20%. Short 0% down to -15%.
* **Volume:** 0.2% - 5% of BTCUSDT's 24h quote volume. BTC 1h/4h filter. **No funding-rate filters.**
* **15m fresh breakout:** the latest closed candle closes beyond the high (long) / low (short) of
  the 50 candles before the latest 3. Rejected when:
  * **retest** - an earlier candle already closed beyond the level (look for another level);
  * **extended** - the closed candle is more than `MAX_EXTENSION_PCT` (3%) beyond the level.
* **No retest re-entry:** a coin traded before may enter again only on a NEW level (higher for
  long, lower for short).
* **1h market structure only, no EMA filter (needs 2 swing highs and 2 swing lows, swing = 2 bars each side):** long = higher swing high + higher swing low; short = lower swing
  high + lower swing low. Price does not have to break the swing levels.
* **5m confirmation:** EMA 12/26, MACD 12/26/9, RSI, ADX, OBV. Each is editable in `filters.json` (5m group). **A value of 0 turns that indicator off:** `EMA_FAST`/`EMA_SLOW` (either 0 = EMA check off), `MACD_FAST`/`MACD_SLOW`/`MACD_SIGNAL` (any 0 = MACD off), `OBV_EMA`, `ADX_MIN`, and RSI (`RSI_LO` and `RSI_HI` both 0 = RSI off; a single 0 only drops that bound).
* **Initial stop = breakout candle low (long) / high (short).** The trade is skipped if that stop is more than 5% from entry (`MAX_STOP_PCT`); the stop is never placed looser than 5%.
* **Order size filter:** `MARKET_LOT_SIZE` is used when available, otherwise `LOT_SIZE`.

## Position size, margin, leverage
* Size 200 USDT, **margin 10 USD** (`MARGIN_USD`), leverage starts at **20x**.
* If Binance rejects 20x for a symbol, `LEVERAGE_FALLBACK` (default `20,10,5,3,2,1`) is tried in
  order; margin stays 10 USD, so the size becomes 10 x leverage used (e.g. 100 USDT at 10x).

## Deployment (`.github/workflows/scan.yml`)
One job: run the bot session -> save state files -> build `site/` (index.html + state files) ->
upload the Pages artifact -> deploy directly with `actions/deploy-pages` (60 s timeout).
Repo Settings -> Pages -> Source must be **GitHub Actions**. Trigger the workflow every 15 minutes
from your scheduler (or uncomment the cron).

## Telegram
Entry `🟢🚀 LONG` / `🔴📉 SHORT`, SL moves `🔄🟡`, closes `✅💰` (profit) / `❌🔻` (loss),
already-open `🔓🟠`, errors `🚨🔴`. Formatted in `tg_msgs.py`.

## Stop manager
Every pass reads real positions and stops and checks the price about every 10 seconds.
* **Entry to +5%:** the initial stop is the breakout candle low/high, capped at 5% from entry. Until +5%,
  a 15m candle closing back through the breakout level closes the trade.
* **+5% and above (profit lock):** lock = gain - 5%. +5% = breakeven, +6% = +1%, +7% = +2%, +10% = +5%,
  +50% = +45%. From +100% the lock stays at +95%. The stop only ever moves in the trade's favour.
The stop is replaced safely. No take-profit is placed (`USE_TARGET=1` restores it).
No take-profit is placed (`USE_TARGET=1` restores it). `-2021` is handled by `STOP_2021_POLICY=clamp`.
