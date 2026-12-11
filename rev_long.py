import json
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

FUT_BASE = "https://fapi.binance.com/fapi/v1"          # USDT perpetuals (the ".P" pairs)
SPOT_BASE = "https://data-api.binance.vision/api/v3"   # fallback only


def _pick_base():
    """Use Binance USDT-perpetual prices. If the futures API is unreachable from this
    runner (for example HTTP 451 region block), fall back to spot and say so in the log."""
    try:
        r = requests.get(FUT_BASE + "/ping", timeout=4)
        if r.status_code == 200:
            return FUT_BASE
        print('WARNING: futures price API returned {}; using SPOT prices'.format(r.status_code), flush=True)
    except Exception as e:
        print('WARNING: futures price API unreachable ({}); using SPOT prices'.format(e), flush=True)
    return SPOT_BASE


BASE = _pick_base()

# exchange trading (Binance Futures). Off unless TRADING=1 is set in the workflow.
try:
    import futures_exec as fx
except ImportError:
    fx = None
LIVE = os.environ.get("TRADING") == "1" and fx is not None

# ---------- coin filters ----------
# LONG candidates: coins that are DOWN 14% or worse in 24h, then break resistance
MIN_DROP = 14.0            # 24h drop, % (down 14% or more)
MAX_DROP = 10_000.0        # no cap
MIN_VOLUME = 1_000_000     # 24h volume in USDT (above 1 million)

# ---------- 15m entry ----------
LOOKBACK_15M = 50          # 15m candles that define the breakout high

# ---------- 1h trend ----------
SWING_COUNT = 2            # price must beat the last 2 confirmed 1h swing highs
SWING_N = 2                # 1h swing high = higher than 2 bars on each side

# ---------- 5m confirmation ----------
EMA_FAST, EMA_SLOW = 12, 26   # trend EMAs (also the MACD 12/26 pair)
OBV_EMA = 20                  # OBV must be on the right side of its 20-period EMA
RSI_LO, RSI_HI = 52, 78    # RSI in bullish zone, but not overbought

# ---------- risk / exits ----------
TP_PCT = 1.00              # final take profit, +100% above entry
LADDER_STEP = 5            # every +5% gain moves the stop up 5% (breakeven at +5%)
MAX_LOSS_PCT = 0.05        # hard stop: never lose more than 5% from entry
# first stop (until +5%): the -5% hard stop, or a 15m candle CLOSING below the
# breakout level, whichever comes first

# ---------- BTC filter (closed 1h candles only) ----------
BTC_DROP_4H = 1.5          # no new entries if BTC is down more than this % over 4 hours
BTC_DROP_1H = 1.0          # no new entries if BTC is down more than this % over 1 hour

# ---------- position sizing ----------
TRADE_USD = 200
MAX_OPEN = 10              # open trades at a time

# ---------- funding guard ----------
NO_LONG_FUNDING = 0.1      # skip LONGS when funding is +0.1% or higher

# ---------- speed ----------
WORKERS = 16               # parallel Binance data requests
SCAN_BUDGET = 150          # seconds; safety limit only, so every coin gets screened
ORDER_BUDGET = 200         # seconds; safety limit only, so every signal gets its order

STATE_FILE = "state_rev_long.json"
TAG = "[REVERSAL LONG] "      # prefix on every Telegram message
RUN_START = int(time.time() * 1000)     # saved as "last_run" for the dashboard
DEADLINE = RUN_START / 1000 + SCAN_BUDGET

# pooled connections + retries for the (read-only) market data requests
SESSION = requests.Session()
SESSION.mount("https://", HTTPAdapter(
    pool_connections=4, pool_maxsize=WORKERS * 2,
    max_retries=Retry(total=2, backoff_factor=0.3, allowed_methods=["GET"],
                      status_forcelist=[429, 500, 502, 503, 504])))

STABLES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "PYUSD",
    "USDD", "BUSD", "USDP", "GUSD", "FRAX", "LUSD", "USD1", "RLUSD",
    "USDG", "BFUSD", "USDF", "USDY", "EURC", "EURT", "AEUR", "EUR",
    "USDC.E", "XUSD", "AUSD", "UST", "USTC",
}
WRAPPED = {
    "WBTC", "WETH", "WBNB", "WEETH", "WSTETH", "STETH", "CBBTC", "CBETH",
    "RETH", "BTCB", "TBTC", "WTRX", "WAVAX", "WBETH", "WEOS", "WSOL",
}

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def telegram(text):
    try:
        r = requests.post(
            'https://api.telegram.org/bot{}/sendMessage'.format(TOKEN),
            data={"chat_id": CHAT_ID, "text": (TAG + text)[:4000]}, timeout=10)
        print("Telegram:", r.status_code, r.text[:120], flush=True)
    except Exception as e:
        print("Telegram error:", e, flush=True)


if os.environ.get("TEST") == "1":
    msg = "Test OK: reversal LONG bot is connected."
    if fx and fx.configured():
        try:
            msg += "\nBinance Futures " + fx.account_summary()
        except Exception as e:
            msg += '\nBinance Futures check FAILED: {}'.format(e)
    telegram(msg)
    raise SystemExit(0)


def p(x):
    return format(x, ".10f").rstrip("0").rstrip(".")


try:
    with open(STATE_FILE) as f:
        state = json.load(f)
except Exception:
    state = {}
active = state.get("active", {})
alerted = state.get("alerted", [])
history = state.get("history", [])      # closed trades, shown in the dashboard
funnel = {}                             # coins left after each filter, this run (dashboard)
updated = state.get("updated")          # ms timestamp of the last real change

# migrate trades saved by older versions
for _t in active.values():
    _t.setdefault("step", 0)
    _t["tp_px"] = _t["entry"] * (1 + TP_PCT)
    if _t["step"] == 0:
        _t["stop"] = _t["entry"] * (1 - MAX_LOSS_PCT)

# drop any old-format trades from earlier versions
active = {k: v for k, v in active.items() if "tp_px" in v and "qty" in v}


def touch():
    global updated
    updated = int(time.time() * 1000)


def save():
    with open(STATE_FILE, "w") as f:
        json.dump({"active": active, "alerted": alerted[-500:],
                   "history": history[-300:], "updated": updated,
                   "last_run": RUN_START, "funnel": funnel}, f)


def _on_term(*_):
    """The workflow stops the script at its time limit: keep the trades recorded."""
    print("time limit hit - saving state and stopping", flush=True)
    try:
        save()
    finally:
        os._exit(0)


signal.signal(signal.SIGTERM, _on_term)


_FL = threading.Lock()


def bump(key):
    with _FL:
        funnel[key] = funnel.get(key, 0) + 1


def closed_klines(sym, interval, limit):
    r = SESSION.get('{}/klines'.format(BASE), params={
        "symbol": sym, "interval": interval, "limit": limit}, timeout=(3, 7))
    r.raise_for_status()
    now_ms = int(time.time() * 1000)
    return [c for c in r.json() if c[6] < now_ms]     # finished candles only


# =====================================================================
# Indicators
# =====================================================================

def ema(vals, n):
    if len(vals) < n:
        return [None] * len(vals)
    k = 2 / (n + 1)
    e = sum(vals[:n]) / n
    out = [None] * (n - 1) + [e]
    for v in vals[n:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def rsi_series(vals, n=14):
    out = [None] * len(vals)
    if len(vals) <= n:
        return out
    g = ls = 0.0
    for i in range(1, n + 1):
        d = vals[i] - vals[i - 1]
        g += max(d, 0)
        ls += max(-d, 0)
    ag, al = g / n, ls / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(vals)):
        d = vals[i] - vals[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def obv_series(k5):
    out = [0.0]
    for i in range(1, len(k5)):
        c, pc, v = float(k5[i][4]), float(k5[i - 1][4]), float(k5[i][5])
        out.append(out[-1] + (v if c > pc else -v if c < pc else 0.0))
    return out


# =====================================================================
# Entry filters
# =====================================================================

def entry_signal(k15):
    """15m: latest closed candle closes above the high of the previous 50.
    Returns (candle_time, breakout_level, entry_close, stop)."""
    i = len(k15) - 1
    if i < LOOKBACK_15M:
        return None
    lvl = max(float(c[2]) for c in k15[i - LOOKBACK_15M:i])
    c = float(k15[i][4])
    if c > lvl:
        return k15[i][0], lvl, c, c * (1 - MAX_LOSS_PCT)   # hard stop at -5%
    return None


def last_swings_high_1h(k1h, count=SWING_COUNT):
    """The last `count` confirmed 1h swing highs, oldest first (a swing high is
    higher than SWING_N bars on each side). Returns [] if fewer exist."""
    highs = [float(c[2]) for c in k1h]
    n, found = SWING_N, []
    for i in range(n, len(highs) - n):
        nb = highs[i - n:i] + highs[i + 1:i + n + 1]
        if all(highs[i] > x for x in nb):
            found.append(highs[i])
    return found[-count:] if len(found) >= count else []


def buy_5m(k5):
    """5m state check: trend, momentum and volume all bullish right now."""
    closes = [float(c[4]) for c in k5]
    ef, es = ema(closes, EMA_FAST), ema(closes, EMA_SLOW)
    macd = [a - b for a, b in zip(ef, es) if a is not None and b is not None]
    sig = ema(macd, 9)
    rs = rsi_series(closes)
    obv = obv_series(k5)
    obv_e = ema(obv, OBV_EMA)
    if (len(rs) < 3 or None in (ef[-1], es[-1], rs[-1], rs[-2], obv_e[-1])
            or not sig or sig[-1] is None):
        return False
    return (closes[-1] > es[-1] and ef[-1] > es[-1]
            and RSI_LO < rs[-1] < RSI_HI and rs[-1] > rs[-2]
            and macd[-1] > sig[-1]
            and obv[-1] > obv_e[-1])


def funding_rates():
    """Latest funding rate in % for every USDT perpetual, or None if unavailable."""
    try:
        r = SESSION.get('{}/premiumIndex'.format(FUT_BASE), timeout=(3, 10))
        r.raise_for_status()
        out = {}
        for x in r.json():
            v = x.get("lastFundingRate")
            if v not in (None, ""):
                out[x["symbol"]] = float(v) * 100
        return out
    except Exception as e:
        print("funding rate data unavailable:", e, flush=True)
        return None


def btc_check():
    """BTC change on CLOSED 1h candles only. Returns (change_4h, change_1h) or None."""
    try:
        b = closed_klines("BTCUSDT", "1h", 8)
        if len(b) < 5:
            return None
        c = [float(x[4]) for x in b]
        return (c[-1] / c[-5] - 1) * 100, (c[-1] / c[-2] - 1) * 100
    except Exception:
        return None


# =====================================================================
# Trade management
# =====================================================================

def finish(sym, t, msg, px):
    pct = (px / t["entry"] - 1) * 100
    pnl = (px - t["entry"]) * t["qty"]
    telegram('{} {}\nEntry {} -> {} ({:+.2f}% | {:+.2f} USD)'.format(sym, msg, p(t['entry']), p(px), pct, pnl))
    history.append({"sym": sym, "msg": msg, "entry": t["entry"], "exit": px,
                    "pct": round(pct, 3), "pnl": round(pnl, 3),
                    "opened": t.get("opened"), "closed": int(time.time() * 1000)})
    touch()


def finish_real(sym, t, msg):
    """The position is flat on the exchange: report the real fills."""
    px, pnl = fx.realized_exit(sym, "long", t["live"].get("t0") or t.get("opened") or 0)
    if px is None:
        px, pnl = t["stop"], 0.0
    pct = (px / t["entry"] - 1) * 100
    telegram('{} {} [{}]\nEntry {} -> {} ({:+.2f}% | {:+.2f} USD after fees)'.format(sym, msg, fx.ENV, p(t['entry']), p(px), pct, pnl))
    history.append({"sym": sym, "msg": msg, "entry": t["entry"], "exit": px,
                    "pct": round(pct, 3), "pnl": round(pnl, 3),
                    "opened": t.get("opened"), "closed": int(time.time() * 1000)})
    touch()


def manage_live(sym, t):
    """Live trade: the exchange holds the stop and target. Here we move the stop up
    the ladder and handle the close-beyond-level exit."""
    lv = t["live"]
    if not fx.position_open(sym, confirm=True):     # stop or target filled
        fx.cancel_all(sym)
        finish_real(sym, t, "CLOSED ON EXCHANGE (stop or target)")
        return False
    k = closed_klines(sym, "15m", 100)
    for c in [x for x in k if x[0] > t["last"]]:
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if t["step"] == 0 and cl < t["level"]:
            fx.close_position(sym, "long")
            finish_real(sym, t, "STOP: closed back below breakout level")
            return False
        if h >= t["tp_px"]:                                # backup if the target order is missing
            fx.close_position(sym, "long")
            finish_real(sym, t, 'TARGET HIT (+{:.0f}%)'.format(TP_PCT * 100))
            return False
        gain = (h / t["entry"] - 1) * 100
        step = min(int(gain // LADDER_STEP) * LADDER_STEP, int(TP_PCT * 100))
        if step > t["step"] and step >= LADDER_STEP:
            new_stop = t["entry"] * (1 + (step - LADDER_STEP) / 100)
            new_id = fx.move_stop(sym, "long", lv["qty_s"], new_stop, lv["sl_id"])
            if new_id is None:                      # price already through the new stop
                finish_real(sym, t, "STOP (price through the new stop level)")
                return False
            lv["sl_id"], t["stop"], t["step"] = new_id, new_stop, step
            touch()
            where = ("breakeven (entry)" if step == LADDER_STEP
                     else '+{}%'.format(step - LADDER_STEP))
            telegram('{} reached +{}%\nSTOP MOVED on exchange to {} ({})'.format(sym, step, p(new_stop), where))
        t["last"] = c[0]          # candle fully handled (a failed order is retried next run)
    return True


def manage(sym, t):
    """Return False when the trade is finished."""
    if t.get("live") and fx:
        return manage_live(sym, t)
    k = closed_klines(sym, "15m", 100)
    for c in [x for x in k if x[0] > t["last"]]:
        t["last"] = c[0]
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if l <= t["stop"]:                      # price stop: -5% first, then the ladder
            finish(sym, t, "STOP HIT (-5% max loss)" if t["step"] == 0
                   else "TRAILING STOP HIT", t["stop"])
            return False
        if t["step"] == 0 and cl < t["level"]:  # or a candle CLOSE below the level
            finish(sym, t, "STOP: closed back below breakout level", cl)
            return False
        if h >= t["tp_px"]:
            finish(sym, t, 'TARGET HIT (+{:.0f}%)'.format(TP_PCT * 100), t["tp_px"])
            return False
        # ladder: at +5% stop -> entry, at +10% stop -> +5%, ... up to the target
        gain = (h / t["entry"] - 1) * 100
        step = min(int(gain // LADDER_STEP) * LADDER_STEP, int(TP_PCT * 100))
        if step > t["step"] and step >= LADDER_STEP:
            t["step"] = step
            new_stop = t["entry"] * (1 + (step - LADDER_STEP) / 100)
            if new_stop > t["stop"]:
                t["stop"] = new_stop
                touch()
                where = ("breakeven (entry)" if step == LADDER_STEP
                         else '+{}%'.format(step - LADDER_STEP))
                telegram('{} reached +{}%\nMOVE STOP to {} ({})'.format(sym, step, p(new_stop), where))
    return True


def scan():
    def _manage(sym):
        try:
            return sym, manage(sym, active[sym])
        except Exception as e:
            print(sym, "manage error:", e, flush=True)
            return sym, True

    # BTC and the 24h ticker download while the open trades are being managed
    bg = ThreadPoolExecutor(3)
    f_btc = bg.submit(btc_check)
    f_tick = bg.submit(lambda: SESSION.get('{}/ticker/24hr'.format(BASE), timeout=(3, 12)))

    if active:                                # manage open trades first, in parallel
        with ThreadPoolExecutor(min(WORKERS, len(active))) as ex:
            done = list(ex.map(_manage, list(active)))
        for sym, keep in done:
            if not keep:
                del active[sym]
    save()
    print('trades managed at {:.1f}s'.format(time.time() - RUN_START / 1000), flush=True)

    btc, r = f_btc.result(), f_tick.result()
    bg.shutdown()
    r.raise_for_status()
    cands, total = [], 0
    for t in r.json():
        s = t["symbol"]
        if not s.endswith("USDT"):
            continue
        base = s[:-4].upper()
        chg, vol = float(t["priceChangePercent"]), float(t["quoteVolume"])
        if base in STABLES or base in WRAPPED:
            continue
        total += 1
        if vol >= MIN_VOLUME and -MAX_DROP <= chg <= -MIN_DROP:
            cands.append((s, chg, vol))
    cands.sort(key=lambda x: x[1])            # biggest losers first
    n_before = len(cands)
    # funding-rate filter removed
    n_fund = n_before - len(cands)
    print('BTC closed 4h/1h: {} | {} losers:'.format(btc, len(cands)),
          [(s, round(c, 1)) for s, c, v in cands],
          "| open:", list(active), flush=True)

    funnel.update(run=RUN_START, total=total, movers=len(cands), btc="ok", breakout=0,
                  dup=0, swing=0, m5=0, entered=0, failed=0, late=0)
    funnel["funding_blocked"] = n_fund
    if btc is None:
        funnel["btc"] = "nodata"
        print("BTC data unavailable, no new entries", flush=True)
        return
    b4, b1 = btc
    if b4 < -BTC_DROP_4H or b1 < -BTC_DROP_1H:
        funnel["btc"] = "blocked"
        print('BTC falling (4h {:+.2f}%, 1h {:+.2f}%), no new entries'.format(b4, b1), flush=True)
        return

    def screen(item):
        """Steps 1-3 for one coin. Runs in a worker thread, read-only."""
        sym = item[0]
        if time.time() > DEADLINE:
            return "late"
        try:
            k15 = closed_klines(sym, "15m", 120)           # Step 1: 15m breakout
            sig = entry_signal(k15)
            if not sig:
                return None
            bump("breakout")
            if '{}|{}'.format(sym, sig[0]) in alerted:
                bump("dup")
                return None
            swings = last_swings_high_1h(closed_klines(sym, "1h", 100))   # Step 2: 1h, 2 swing highs
            if not swings or sig[2] <= max(swings):   # must beat BOTH
                return None
            bump("swing")
            if not buy_5m(closed_klines(sym, "5m", 150)):   # Step 3: 5m confirmation
                return None
            bump("m5")
            return k15, sig, swings
        except Exception as e:
            print(sym, "error:", e, flush=True)
            return None

    todo = [c for c in cands if c[0] not in active]
    with ThreadPoolExecutor(WORKERS) as ex:
        screened = list(ex.map(screen, todo))
    print('screened {} coins at {:.1f}s'.format(len(todo), time.time() - RUN_START / 1000), flush=True)
    late = sum(1 for r in screened if r == "late")
    funnel["late"] = late
    if late:
        print('time budget reached: {} coins left for the next run'.format(late), flush=True)

    for (sym, chg, vol), res in zip(todo, screened):
        if not res or res == "late":
            continue
        if len(active) >= MAX_OPEN:
            print("Max open trades reached", flush=True)
            break
        if time.time() > RUN_START / 1000 + ORDER_BUDGET:
            print("order time budget reached, rest waits for the next run", flush=True)
            break
        try:
            k15, sig, swings = res
            bt, lvl, close, stop = sig
            key = '{}|{}'.format(sym, bt)
            alerted.append(key)
            risk = close - stop
            if risk <= 0:
                continue
            qty = TRADE_USD / close
            tp = close * (1 + TP_PCT)
            live, note = None, ""
            if LIVE:
                try:
                    live = fx.open_trade(sym, "long", TRADE_USD, MAX_LOSS_PCT, TP_PCT)
                    close, stop, tp, qty = live["entry"], live["stop"], live["tp"], live["qty"]
                    note = ('\nORDER PLACED [{}]: qty {} at {} | stop and target orders set on the exchange\nLeverage {}x isolated | size {} USD | margin ~{:.2f} USD | liquidation {}'.format(fx.ENV, live['qty_s'], p(close), live['lev'], TRADE_USD, TRADE_USD / live['lev'], (p(live['liq']) if live['liq'] else 'n/a')))
                    if live["stop_beyond_liq"]:
                        note += ('\nWARNING: the stop is beyond the liquidation price at {}x - the position may be liquidated first'.format(live['lev']))
                except Exception as e:
                    note = '\nORDER NOT PLACED [{}]: {}'.format(fx.ENV, e)
            active[sym] = {
                "entry": close, "stop": stop, "level": lvl, "risk": risk,
                "tp_px": tp, "qty": qty, "last": k15[-1][0],
                "opened": int(time.time() * 1000), "step": 0, "live": live,
            }
            if LIVE and live is None:          # order failed: do not track a trade
                active.pop(sym, None)
                funnel["failed"] += 1
            else:
                funnel["entered"] += 1
            touch()
            save()
            msg = (
                '{} REVERSAL LONG (breakout after a drop)\n24h: {:+.1f}% | Vol: {:,.1f}M USDT\nBTC closed 4h: {:+.2f}% | 1h: {:+.2f}%\n15m 50-candle high: {}\n1h last {} swing highs: {} (price is above both)\nEntry ref (15m close): {}\nStop: price -{:.0f}% at {}, or a 15m candle CLOSE below {} (-{:.1f}%), whichever first\nTP (+{:.0f}%): {}\nTrail: +5% -> stop to entry, +10% -> +5%, +15% -> +10% ... (I will alert each move)\nPosition: {} USD (qty {:.6g})\nMax loss: {:.2f} USD | Profit at TP: {:.2f} USD'.format(sym, chg, vol / 1e6, b4, b1, p(lvl), SWING_COUNT, ' , '.join(p(x) for x in swings), p(close), MAX_LOSS_PCT * 100, p(stop), p(lvl), (close - lvl) / close * 100, TP_PCT * 100, p(tp), TRADE_USD, qty, TRADE_USD * MAX_LOSS_PCT, TRADE_USD * TP_PCT)
            )
            telegram(msg + note)
        except Exception as e:
            print(sym, "error:", e, flush=True)


try:
    scan()
except Exception as e:
    print("scan error:", e, flush=True)
    telegram('Reversal long scanner error: {}'.format(e))
save()
print('done in {:.1f}s'.format(time.time() - RUN_START / 1000), flush=True)
