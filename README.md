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
* **No fresh-high entries:** `HIGH_RECENT_CANDLES` (default 3, 0 = off). A breakout is skipped when the highest high it breaks (lowest low for shorts) was made in the last 3 candles before the breakout candle.
* **Engulfing entries:** `ENGULF_SHORT` (short scanner) and `ENGULF_LONG` (long scanner), 1 = on, 0 = off. A bearish 15m candle whose body engulfs the previous bullish candle opens a short; a bullish candle engulfing the previous bearish candle opens a long (mirror). **Bullish engulfing only at a low, bearish engulfing only at a high:** the pattern (the engulfed candle plus the engulfing candle) must make the lowest low (bullish) or highest high (bearish) of the previous `ENGULF_LOOKBACK` (20) candles (0 = off). The trade's level is the engulfing candle's open, and the **same level is never traded twice** (within 2%, per coin). No volume/wick condition and no 1h or 5m confirmation (coin volume band and BTC filter still apply). Stop = the engulfing candle's high (short) or low (long), max 5%, no target, same profit ladder.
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
* **Trailing is measured from the best price since entry:** the highest high (long) or lowest low (short) after the trade opened, not from the current price, so a spike that pulls back still locks profit.
* **+5% and above (profit lock):** lock = gain - 5%. +5% = breakeven, +6% = +1%, +7% = +2%, +10% = +5%,
  +50% = +45%. From +100% the lock stays at +95%. The stop only ever moves in the trade's favour.
The stop is replaced safely. No take-profit is placed (`USE_TARGET=1` restores it).
No take-profit is placed (`USE_TARGET=1` restores it). `-2021` is handled by `STOP_2021_POLICY=clamp`.

## Pattern entries (candlestick and chart patterns) - OFF by default
Set in `filters.json`, group `"pattern"` (also the dashboard's Settings panel and the "Patterns" stage):
* `PATTERN_CANDLE` - 1 = enter on candlestick patterns. `PATTERN_CHART` - 1 = enter on chart-pattern breakouts.
* Both are 0 in the repo, so the scanners behave exactly as before until you change them.
* They are checked only after the existing 15m breakout and engulfing checks find nothing. The same level is never traded twice (within 2%, per coin).

### Entry
* **Candlestick patterns: no 1h swing check and no 5m indicator check.** A pattern counts when it completes on the
  latest closed 15m candle. Long scanner: bullish patterns (Hammer, Inverted Hammer, Dragonfly Doji, Bullish Engulfing,
  Piercing Pattern, Bullish Harami, Tweezer Bottom, Morning Star, Three White Soldiers). Short scanner: bearish patterns
  (Hanging Man, Shooting Star, Gravestone Doji, Bearish Engulfing, Dark Cloud Cover, Bearish Harami, Tweezer Top, Evening Star, Three Black Crows).
  **Bullish candlestick patterns count only when their lowest low is in the bottom third of the last 50 candles.**
* **Engulfing candles (both the existing engulfing rule and the engulfing patterns): volume rule.** The engulfing candle's volume must be at least 1.5x the average volume of the 20 candles before it. Set by `ENGULF_VOLUME_MULT` (1.5) and `ENGULF_VOL_LOOKBACK` (20) in each scanner and in `patterns.py`.
* **Chart patterns: only a fresh breakout.** The previous 15m close must be on the other side of the level from the latest close
  (long: previous close <= level < latest close; short: previous close >= level > latest close). Forming patterns never trade.
  The breakout candle's volume must also be at least 1.5x the average of the 20 candles before it (`BREAKOUT_VOLUME_MULT`, `BREAKOUT_VOL_LOOKBACK` in `patterns.py`).
  Long: Double Bottom, Inverse Head & Shoulders, Ascending Triangle, Falling Wedge, Symmetrical Triangle (upward breakout). Symmetrical triangles trade in whichever direction they break: an upward break is a long (bullish rule, low range), a downward break a short (bearish rule, high range).
  Short: Double Top, Head & Shoulders, Descending Triangle, Rising Wedge, Symmetrical Triangle (downward breakdown); see above.
  Bullish chart patterns need their key low in the bottom third of the last 50 candles; bearish ones their key high in the top third.
* Entry price = latest closed 15m close (market order in live mode).

### Stop loss
* **Candlestick patterns:** long stop = lowest low of the pattern's candles (1 to 3 candles); short stop = highest high of those candles.
* **Chart patterns:** long stop = the key low (lowest trough for double bottom / inverse head & shoulders; lowest swing low used by the trend lines for triangles and wedges); short stop = the matching key high.
* **The 5% limit still applies** (`MAX_STOP_PCT`): if the stop is more than 5% from entry the signal is skipped. The stop is never placed wider.

### Exit
* **Before +5% gain:** the stop above, or a closed 15m candle that closes back through the breakout level:
  candlestick - the open of the pattern's last candle; chart - the neckline or trend line.
* **From +5%:** the existing profit lock ladder (breakeven at +5%, then the lock moves up 1% per 1% of gain). No take-profit order.
* When the stop is hit the trade closes and the Telegram close message is sent.

### Telegram and chart
* Entry message adds `📐 Pattern:` and `⚡ Breakout:` (or `⚡ Trigger:` for candlestick patterns), saying how the level was crossed,
  e.g. `latest 15m candle closed above the neckline 90.1 (previous close 89, latest 91)`.
* Entry chart shades the pattern's span and draws its neckline or trend lines dashed. Entry, stop and breakout level lines are unchanged.

### Run time
`bench_patterns.py` measures the added CPU time: about 0.15 ms per coin screened when the pattern switches are on, and zero when both are off. Network time is unchanged by these changes: the pattern check works on candles the scanner has already downloaded.

## Lost-record recovery (live trading)
* If the order call raises after the entry may have filled, the scanner asks the exchange for a position on that side.
  A position with a stop order is tracked with that stop. A position with no stop is closed again. No position means the order is not tracked, as before.
* At the start of every scan, each scanner adopts any position on the exchange for its side that is not in its state file, using the same rules. The adopted trade is announced in Telegram as ADOPTED.
  Adopted trades have no breakout level, so the level exit is skipped for them. Their stop and profit ladder still apply, and they are checked from the scan time onward, never against older candles.
