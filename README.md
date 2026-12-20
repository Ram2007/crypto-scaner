# crypto-scaner

Two Binance scanners: **Long** (`gainers_gh.py`) and **Short** (`gainers_short.py`). Each run also
does one stop-manager pass. Data = Binance Spot (`market_data.py`); orders = Binance Futures
(`futures_exec.py`); stops = `stop_manager.py`, `trail.py`, `gitsync.py`.

## Entry rules (both sides mirrored)
* **24h change:** Long -15% to +20%. Short 0% down to -15%.
* **Volume:** 0.2% - 5% of BTCUSDT's 24h quote volume. BTC 1h/4h filter. **No funding-rate filters.**
* **Confirmation (CONFIRM_BREAKOUT, default 1):** a 15m breakout does not trade on its own candle. The next 15m candle must trade above the breakout candle's high (long) or below its low (short), and the latest close must still be beyond it and within MAX_EXTENSION_PCT of the level. If not, the breakout is cancelled. Entry is at that confirmation candle's close. Pending breakouts are kept in the state file and expire after three windows.
* **15m fresh breakout:** the latest closed candle closes beyond the high (long) / low (short) of
  the 50 candles before the latest 3. Rejected when:
  * **retest** - an earlier candle already closed beyond the level (look for another level);
  * **extended** - the closed candle is more than `MAX_EXTENSION_PCT` (3%) beyond the level.
* **No retest re-entry:** a coin traded before may enter again only on a NEW level (higher for
  long, lower for short).
* **1h market structure only, no EMA filter (needs 2 swing highs and 2 swing lows, swing = 2 bars each side):** long = higher swing high + higher swing low; short = lower swing
  high + lower swing low. Price does not have to break the swing levels.
* **No fresh-high entries:** `HIGH_RECENT_CANDLES` (default 3, 0 = off). A breakout is skipped when the highest high it breaks (lowest low for shorts) was made in the last 3 candles before the breakout candle.
* **Hammer, Shooting Star and engulfing patterns (confirmed entries):** every one- and two-candle pattern waits for the next 15m candle to close in its direction, and the entry is taken at that confirmation candle's close. Bullish (long): Hammer, Bullish Engulfing. Bearish (short): Shooting Star, Bearish Engulfing. Morning Star, Evening Star, Three White Soldiers and Three Black Crows enter at the close of the candle that completes them. A bullish pattern needs a green confirmation close, a bearish one a red close. The stop is the pattern's low (bullish) or high (bearish). A bullish pattern must form at a low (bottom third of the last 50 candles), and a hanging man at a high. A forming candle never triggers an entry.
* **Engulfing body and timing:** the engulfing candle's body must be at least 1.5x the engulfed candle's body (`ENGULF_BODY_MULT` in `patterns.py`). Engulfing trades are taken only after the engulfing candle has closed: a forming candle never triggers one.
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
* **Trailing stop (ATR_TRAIL=1, default):** from entry, the stop sits 2 x ATR(14) of 15m candles below the best high (long) or above the best low (short) while the best price is up to 5% past entry, and 3 x ATR once it is more than 5% past entry (`ATR_MULT`, `ATR_MULT_BIG`, `BIG_GAIN_PCT` in `trail.py`). The stop never moves down, so when the multiple switches to 3 it waits for a new high before moving. It is never looser than the initial stop and only ever moves in the trade's favour. Recalculated on each new 15m candle. Set `ATR_TRAIL=0` to return to the old profit ladder.
The stop is replaced safely. No take-profit is placed (`USE_TARGET=1` restores it).
No take-profit is placed (`USE_TARGET=1` restores it). `-2021` is handled by `STOP_2021_POLICY=clamp`.

## Pattern entries (candlestick and chart patterns) - OFF by default
Set in `filters.json`, group `"pattern"` (also the dashboard's Settings panel and the "Patterns" stage):
* `PATTERN_CANDLE` - 1 = enter on candlestick patterns. `PATTERN_CHART` - 1 = enter on chart-pattern breakouts.
* Both are 0 in the repo, so the scanners behave exactly as before until you change them.
* They are checked only after the existing 15m breakout check finds nothing.

### Entry
* **Candlestick patterns: no 1h swing check and no 5m indicator check, but the two- and three-candle patterns need 5m market structure.** A pattern counts when it completes on the
  latest closed 15m candle. Long scanner: bullish patterns (Bullish Engulfing, Hammer, Morning Star, Three White Soldiers). Short scanner: bearish patterns
  (Bearish Engulfing, Shooting Star, Evening Star, Three Black Crows).
  **Confirmation (all eight candlestick patterns: Hammer, Shooting Star, Bullish / Bearish Engulfing, Morning / Evening Star, Three White Soldiers, Three Black Crows; `CONFIRM_5M_PATTERN`, default 1, 0 = off):** at entry time the checks below must agree (the 1m structure check is skipped for the two-candle patterns, Bullish and Bearish Engulfing; they still need the 5m EMA and BTC checks). (1) 1m market structure: the last 10 closed 1m candles are split into an older half of 5 and a newer half of 5. Long: the newer half makes a higher high AND a higher low, and the latest 1m candle closes green. Short: a lower high AND a lower low, and the latest 1m candle closes red. (2) 5m EMA trend: long needs EMA 9 above EMA 20, short needs EMA 9 below EMA 20 (60 closed 5m candles are read, at least 30 needed). If either fails the pattern is skipped for now.
  **BTC 15m check (same eight candlestick patterns; chart patterns and breakouts are not affected):** on the last closed BTCUSDT 15m candles a long needs EMA 9 > EMA 21, close > EMA 20, RSI(14) > 50 and EMA 20 > EMA 50; a short needs the opposite (EMA 9 < EMA 21, close < EMA 20, RSI < 50, EMA 20 < EMA 50). At least 60 closed BTC 15m candles are read. The EMA 20 vs EMA 50 part can be switched off with `BTC_REQUIRE_EMA20_50 = False` in `patterns.py`. It is part of the same `CONFIRM_5M_PATTERN` switch.
  **Location rule (last 50 candles split into thirds). Hammer and Bullish Engulfing only near the lowest low (pattern low within 15% of the range from it); Shooting Star and Bearish Engulfing only near the highest high. Three-candle patterns are stricter: for Morning Star and Three White Soldiers all three candles must sit inside the bottom third, and for Evening Star and Three Black Crows all three inside the top third.**
* **Engulfing patterns: volume rule.** The engulfing candle's volume must be at least 1.5x the average volume of the 20 candles before it. Set by `ENGULF_VOLUME_MULT` (1.5) and `ENGULF_VOL_LOOKBACK` (20) in `patterns.py`.
* **Chart patterns: breakout, then retest, then confirmation.** Entry is not taken on the breakout candle itself.
  1. The breakout candle closes through the pattern level (long: previous close <= level < close; short: the reverse),
     and its volume is at least 1.5x the average of the 20 candles before it (`BREAKOUT_VOLUME_MULT`, `BREAKOUT_VOL_LOOKBACK`).
  2. Price comes back to the level: a later candle reaches within 0.3% of it (`RETEST_TOL`). The breakout must be within the last 20 candles (`RETEST_LOOKBACK`).
  3. No candle after the breakout closes through the level by more than 0.3%. If one does, the setup is cancelled.
  4. The latest candle is the confirmation: a bullish body closing above the level (long), or a bearish body closing below it (short).
  Entry is at that confirmation close. Forming patterns never trade.
  Long: Double Bottom, Inverse Head & Shoulders, Ascending Triangle, Falling Wedge, Symmetrical Triangle (upward break).
  Short: Double Top, Head & Shoulders, Descending Triangle, Rising Wedge, Symmetrical Triangle (downward break).
  Bullish chart patterns need their key low in the bottom third of the last 50 candles; bearish ones their key high in the top third.
* Entry price = latest closed 15m close (market order in live mode).

### Stop loss
* **Candlestick patterns:** long stop = lowest low of the pattern's candles (1 to 3 candles); short stop = highest high of those candles.
* **Chart patterns:** long stop = the key low (lowest trough for double bottom / inverse head & shoulders; lowest swing low used by the trend lines for triangles and wedges); short stop = the matching key high.
* **The 5% limit still applies** (`MAX_STOP_PCT`): if the stop is more than 5% from entry the signal is skipped. The stop is never placed wider.

### Exit
* **Before +5% gain:** the stop above, or a closed 15m candle that closes back through the breakout level:
  candlestick - the open of the pattern's last candle; chart - the neckline or trend line.
* **Trailing:** the trailing stop (2 x ATR(14) of 15m candles from the best price up to +5%, 3 x ATR above +5%; never looser than the initial stop). No take-profit order.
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
  Adopted trades have no breakout level, so the level exit is skipped for them. Their stop and trailing stop still apply, and they are checked from the scan time onward, never against older candles.
