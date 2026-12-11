import json
import os
import time
import requests

BASE = "https://data-api.binance.vision/api/v3"

# exchange trading (Binance Futures). Off unless TRADING=1 is set in the workflow.
try:
    import futures_exec as fx
except ImportError:
    fx = None
LIVE = os.environ.get("TRADING") == "1" and fx is not None

# ---------- coin filters (losers) ----------
MIN_DROP = 10.0            # 24h drop, % (down 10% or more)
MAX_DROP = 10_000.0        # no cap
MIN_VOLUME = 100_000       # 24h volume in USDT

# ---------- 15m entry ----------
LOOKBACK_15M = 50          # 15m candles that define the breakdown low

# ---------- 1h trend ----------
LL_COUNT = 3               # last 3 swing lows on 1h must keep falling

# ---------- 5m confirmation ----------
RSI_LO, RSI_HI = 25, 50    # RSI in bearish zone, but not oversold

# ---------- support & resistance with breaks (15m) ----------
SR_LEFT, SR_RIGHT = 15, 15   # pivot lookback, bars on each side
SR_BREAK_BARS = 3            # break may have happened within the last 3 candles
SR_VOL_OSC = 20              # volume oscillator must be above this (%) on the break

# ---------- risk / exits ----------
TP_PCT = 0.95              # final take profit, 95% below entry (a short cannot gain 100%)
LADDER_STEP = 5            # every +5% gain moves the stop down 5% (breakeven at +5%)
MAX_LOSS_PCT = 0.05        # hard stop: never lose more than 5% from entry
# first stop (until +5%): the +5% hard stop, or a 15m candle CLOSING above the
# breakdown level, whichever comes first
BTC_RISE = 1.5             # no new shorts if BTC rose this % in 4h

# ---------- position sizing ----------
PORTFOLIO_USD = 2000
TRADE_USD = 200
MAX_OPEN = PORTFOLIO_USD // TRADE_USD   # 10 trades at once

STATE_FILE = "state_short.json"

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
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text[:4000]}, timeout=20)
        print("Telegram:", r.status_code, r.text[:120], flush=True)
    except Exception as e:
        print("Telegram error:", e, flush=True)


if os.environ.get("TEST") == "1":
    msg = "Test OK: SHORT strategy bot is connected."
    if fx and fx.configured():
        try:
            msg += "\nBinance Futures " + fx.account_summary()
        except Exception as e:
            msg += f"\nBinance Futures check FAILED: {e}"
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
history = state.get("history", [])
updated = state.get("updated")

# migrate trades saved by older versions
for _t in active.values():
    _t.setdefault("step", 0)
    _t["tp_px"] = _t["entry"] * (1 - TP_PCT)
    if _t["step"] == 0:
        _t["stop"] = _t["entry"] * (1 + MAX_LOSS_PCT)


def touch():
    global updated
    updated = int(time.time() * 1000)


def save():
    with open(STATE_FILE, "w") as f:
        json.dump({"active": active, "alerted": alerted[-500:],
                   "history": history[-300:], "updated": updated}, f)


def closed_klines(sym, interval, limit):
    r = requests.get(f"{BASE}/klines", params={
        "symbol": sym, "interval": interval, "limit": limit}, timeout=20)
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
# Entry filters (short side)
# =====================================================================

def pivots(k, left=SR_LEFT, right=SR_RIGHT):
    """For each bar, the last confirmed pivot-high (resistance) and pivot-low (support)."""
    n = len(k)
    hi = [float(c[2]) for c in k]
    lo = [float(c[3]) for c in k]
    res, sup = [None] * n, [None] * n
    r = s = None
    for i in range(n):
        q = i - right                      # a pivot is confirmed `right` bars later
        if q >= left:
            if hi[q] == max(hi[q - left:q + right + 1]):
                r = hi[q]
            if lo[q] == min(lo[q - left:q + right + 1]):
                s = lo[q]
        res[i], sup[i] = r, s
    return res, sup


def vol_osc(k):
    """Volume oscillator: 100 * (EMA5 - EMA10) / EMA10 of volume."""
    v = [float(c[5]) for c in k]
    e5, e10 = ema(v, 5), ema(v, 10)
    return [None if a is None or not b else 100 * (a - b) / b
            for a, b in zip(e5, e10)]


def sr_break_down(k15):
    """S/R with breaks (short): close crossed below the last pivot-low support
    within the last SR_BREAK_BARS candles, on rising volume, and is still below it.
    Returns (broken_support, latest_resistance) or None."""
    res, sup = pivots(k15)
    vo = vol_osc(k15)
    cl = [float(c[4]) for c in k15]
    for i in range(max(1, len(k15) - SR_BREAK_BARS), len(k15)):
        if sup[i] is None or vo[i] is None:
            continue
        if cl[i - 1] >= sup[i] > cl[i] and vo[i] > SR_VOL_OSC and cl[-1] < sup[i]:
            return sup[i], res[-1]
    return None


def entry_signal(k15):
    """15m: latest closed candle closes below the low of the previous 50.
    Returns (candle_time, breakdown_level, entry_close, stop)."""
    i = len(k15) - 1
    if i < LOOKBACK_15M:
        return None
    lvl = min(float(c[3]) for c in k15[i - LOOKBACK_15M:i])
    c = float(k15[i][4])
    if c < lvl:
        return k15[i][0], lvl, c, c * (1 + MAX_LOSS_PCT)   # hard stop at +5%
    return None


def downtrend_1h(k1h):
    """1h: the last LL_COUNT swing lows are falling (lower lows)."""
    lows = [float(c[3]) for c in k1h]
    pivots = []
    for i in range(2, len(lows) - 2):
        if (lows[i] < lows[i - 1] and lows[i] < lows[i - 2]
                and lows[i] < lows[i + 1] and lows[i] < lows[i + 2]):
            pivots.append(lows[i])
    if len(pivots) < LL_COUNT:
        return False
    last = pivots[-LL_COUNT:]
    return all(last[j] > last[j + 1] for j in range(len(last) - 1))


def sell_5m(k5):
    """5m state check: trend, momentum and volume all bearish right now."""
    closes = [float(c[4]) for c in k5]
    e9, e20 = ema(closes, 9), ema(closes, 20)
    e12, e26 = ema(closes, 12), ema(closes, 26)
    macd = [a - b for a, b in zip(e12, e26) if a is not None and b is not None]
    sig = ema(macd, 9)
    rs = rsi_series(closes)
    obv = obv_series(k5)
    obv_e = ema(obv, 9)
    if (len(rs) < 4 or None in (e9[-1], e20[-1], rs[-1], rs[-4], obv_e[-1])
            or not sig or sig[-1] is None):
        return False
    return (closes[-1] < e20[-1] and e9[-1] < e20[-1]
            and RSI_LO < rs[-1] < RSI_HI and rs[-1] < rs[-4]
            and macd[-1] < sig[-1]
            and obv[-1] < obv_e[-1])


# =====================================================================
# Trade management
# =====================================================================

def finish(sym, t, msg, px):
    pct = (t["entry"] - px) / t["entry"] * 100      # short: profit when price falls
    pnl = (t["entry"] - px) * t["qty"]
    telegram(f"{sym} SHORT {msg}\nEntry {p(t['entry'])} -> {p(px)} "
             f"({pct:+.2f}% | {pnl:+.2f} USD)")
    history.append({"sym": sym, "msg": "SHORT " + msg, "entry": t["entry"],
                    "exit": px, "pct": round(pct, 3), "pnl": round(pnl, 3),
                    "opened": t.get("opened"), "closed": int(time.time() * 1000)})
    touch()


def finish_real(sym, t, msg):
    """The position is flat on the exchange: report the real fills."""
    px, pnl = fx.realized_exit(sym, "short", t["live"].get("t0") or t.get("opened") or 0)
    if px is None:
        px, pnl = t["stop"], 0.0
    pct = (t["entry"] - px) / t["entry"] * 100
    msg = "SHORT " + msg
    telegram(f"{sym} {msg} [{fx.ENV}]\n"
             f"Entry {p(t['entry'])} -> {p(px)} ({pct:+.2f}% | {pnl:+.2f} USD after fees)")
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
        t["last"] = c[0]
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if t["step"] == 0 and cl > t["level"]:
            fx.close_position(sym, "short")
            finish_real(sym, t, "STOP: closed back above breakdown level")
            return False
        if l <= t["tp_px"]:                                # backup if the target order is missing
            fx.close_position(sym, "short")
            finish_real(sym, t, f"TARGET HIT (+{TP_PCT * 100:.0f}%)")
            return False
        gain = (t["entry"] - l) / t["entry"] * 100
        step = min(int(gain // LADDER_STEP) * LADDER_STEP, int(TP_PCT * 100))
        if step > t["step"] and step >= LADDER_STEP:
            t["step"] = step
            new_stop = t["entry"] * (1 - (step - LADDER_STEP) / 100)
            new_id = fx.move_stop(sym, "short", lv["qty_s"], new_stop, lv["sl_id"])
            if new_id is None:                      # price already through the new stop
                finish_real(sym, t, "STOP (price through the new stop level)")
                return False
            lv["sl_id"], t["stop"] = new_id, new_stop
            touch()
            where = ("breakeven (entry)" if step == LADDER_STEP
                     else f"+{step - LADDER_STEP}%")
            telegram(f"SHORT {sym} reached +{step}%\n"
                     f"STOP MOVED on exchange to {p(new_stop)} ({where})")
    return True


def manage(sym, t):
    """Return False when the trade is finished."""
    if t.get("live") and fx:
        return manage_live(sym, t)
    k = closed_klines(sym, "15m", 100)
    for c in [x for x in k if x[0] > t["last"]]:
        t["last"] = c[0]
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if h >= t["stop"]:                      # price stop: +5% first, then the ladder
            finish(sym, t, "STOP HIT (5% max loss)" if t["step"] == 0
                   else "TRAILING STOP HIT", t["stop"])
            return False
        if t["step"] == 0 and cl > t["level"]:  # or a candle CLOSE above the level
            finish(sym, t, "STOP: closed back above breakdown level", cl)
            return False
        if l <= t["tp_px"]:
            finish(sym, t, f"TARGET HIT (+{TP_PCT * 100:.0f}%)", t["tp_px"])
            return False
        # ladder: at +5% stop -> entry, at +10% stop -> +5%, ... up to the target
        gain = (t["entry"] - l) / t["entry"] * 100
        step = min(int(gain // LADDER_STEP) * LADDER_STEP, int(TP_PCT * 100))
        if step > t["step"] and step >= LADDER_STEP:
            t["step"] = step
            new_stop = t["entry"] * (1 - (step - LADDER_STEP) / 100)
            if new_stop < t["stop"]:
                t["stop"] = new_stop
                touch()
                where = ("breakeven (entry)" if step == LADDER_STEP
                         else f"+{step - LADDER_STEP}%")
                telegram(f"{sym} SHORT reached +{step}%\n"
                         f"MOVE STOP to {p(new_stop)} ({where})")
    return True


def scan():
    for sym in list(active):                  # manage open signals first
        try:
            if not manage(sym, active[sym]):
                del active[sym]
        except Exception as e:
            print(sym, "manage error:", e, flush=True)
    save()

    try:
        b = closed_klines("BTCUSDT", "1h", 6)
        btc = (float(b[-1][4]) / float(b[-5][4]) - 1) * 100   # last 4 hours
    except Exception:
        btc = 0.0

    r = requests.get(f"{BASE}/ticker/24hr", timeout=30)
    r.raise_for_status()
    cands = []
    for t in r.json():
        s = t["symbol"]
        if not s.endswith("USDT"):
            continue
        base = s[:-4].upper()
        chg, vol = float(t["priceChangePercent"]), float(t["quoteVolume"])
        if base in STABLES or base in WRAPPED:
            continue
        if vol >= MIN_VOLUME and -MAX_DROP <= chg <= -MIN_DROP:
            cands.append((s, chg, vol))
    cands.sort(key=lambda x: x[1])            # biggest losers first
    print(f"BTC4h {btc:+.1f}% | {len(cands)} losers:",
          [(s, round(c, 1)) for s, c, v in cands],
          "| open:", list(active), flush=True)

    if btc > BTC_RISE:
        print("BTC rising, no new shorts", flush=True)
        return

    for sym, chg, vol in cands:
        if len(active) >= MAX_OPEN:
            print("Max open trades reached", flush=True)
            break
        if sym in active:
            continue
        try:
            # Step 1: 15m breakdown of 50-candle low
            k15 = closed_klines(sym, "15m", 120)
            sig = entry_signal(k15)
            if not sig:
                continue
            srb = sr_break_down(k15)
            if not srb:
                continue
            sr_lvl, sr_other = srb
            # Step 2: 1h lower lows
            k1h = closed_klines(sym, "1h", 80)
            if not downtrend_1h(k1h):
                continue
            # Step 3: 5m indicator confirmation
            k5 = closed_klines(sym, "5m", 150)
            if not sell_5m(k5):
                continue

            bt, lvl, close, stop = sig
            key = f"{sym}|{bt}"
            if key in alerted:
                continue
            alerted.append(key)
            risk = stop - close
            if risk <= 0:
                continue
            rp = risk / close * 100
            qty = TRADE_USD / close
            tp = close * (1 - TP_PCT)
            live, note = None, ""
            if LIVE:
                try:
                    live = fx.open_trade(sym, "short", TRADE_USD, MAX_LOSS_PCT, TP_PCT)
                    close, stop, tp, qty = live["entry"], live["stop"], live["tp"], live["qty"]
                    note = (f"\nORDER PLACED [{fx.ENV}]: qty {live['qty_s']} at {p(close)}"
                            f" | stop and target orders set on the exchange")
                except Exception as e:
                    note = f"\nORDER NOT PLACED [{fx.ENV}]: {e}"
            active[sym] = {
                "entry": close, "stop": stop, "level": lvl,
                "tp_px": tp, "qty": qty, "last": k15[-1][0],
                "opened": int(time.time() * 1000), "side": "short", "step": 0, "live": live,
            }
            if LIVE and live is None:          # order failed: do not track a trade
                active.pop(sym, None)
            touch()
            save()
            msg = (
                f"{sym} SHORT BREAKDOWN\n"
                f"24h: {chg:.1f}% | Vol: {vol / 1e3:,.0f}K USDT\n"
                f"BTC 4h: {btc:+.1f}%\n"
                f"15m 50-candle low: {p(lvl)}\n"
                f"S/R break: support {p(sr_lvl)} broken | resistance {p(sr_other) if sr_other else 'n/a'}\n"
                f"Entry ref (15m close): {p(close)}\n"
                f"Stop: price +{MAX_LOSS_PCT * 100:.0f}% at {p(stop)}, or a 15m candle "
                f"CLOSE above {p(lvl)} (+{(lvl - close) / close * 100:.1f}%), whichever first\n"
                f"TP (-{TP_PCT * 100:.0f}%): {p(tp)}\n"
                f"Trail: +5% -> stop to entry, +10% -> +5%, +15% -> +10% ... "
                f"(I will alert each move)\n"
                f"Position: {TRADE_USD} USD short (qty {qty:.6g})\n"
                f"Max loss: {TRADE_USD * MAX_LOSS_PCT:.2f} USD | "
                f"Profit at TP: {TRADE_USD * TP_PCT:.2f} USD"
            )
            telegram(msg + note)
        except Exception as e:
            print(sym, "error:", e, flush=True)


try:
    scan()
except Exception as e:
    print("scan error:", e, flush=True)
    telegram(f"Short scanner error: {e}")
save()
