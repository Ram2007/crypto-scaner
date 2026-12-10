import json
import os
import time
import requests

BASE = "https://data-api.binance.vision/api/v3"

# ---------- coin filters ----------
MIN_CHANGE = 10.0          # 24h gain, % (above 10%)
MAX_CHANGE = 10_000.0      # no upper cap
MIN_VOLUME = 1000000       # 24h volume in USDT

# ---------- 15m entry ----------
LOOKBACK_15M = 50          # 15m candles that define the breakout high

# ---------- 1h trend ----------
HH_COUNT = 3               # last 3 swing highs on 1h must keep rising

# ---------- 5m confirmation ----------
RSI_LO, RSI_HI = 50, 75    # RSI in bullish zone, but not overbought

# ---------- risk / exits ----------
STOP_PCT = 0.05            # stop exactly 5% below entry
TP_PCT = 0.10              # single take profit, 10% above entry

# ---------- BTC safety check ----------
BTC_DROP_4H = 1.5          # no new entries if last closed BTC 4h candle is down more than this %
BTC_DROP_1H = 1.0          # no new entries if last closed BTC 1h candle is down more than this %

# ---------- position sizing ----------
PORTFOLIO_USD = 2000
TRADE_USD = 200
MAX_OPEN = PORTFOLIO_USD // TRADE_USD   # 10 trades at once

STATE_FILE = "state.json"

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
    telegram("Test OK: gainers strategy bot is connected.")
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
updated = state.get("updated")          # ms timestamp of the last real change

# drop any old-format trades from earlier versions
active = {k: v for k, v in active.items() if "tp_px" in v and "qty" in v}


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
        return k15[i][0], lvl, c, c * (1 - STOP_PCT)   # strict 5% stop
    return None


def uptrend_1h(k1h):
    """1h: the last HH_COUNT swing highs are rising (higher highs)."""
    highs = [float(c[2]) for c in k1h]
    pivots = []
    for i in range(2, len(highs) - 2):
        if (highs[i] > highs[i - 1] and highs[i] > highs[i - 2]
                and highs[i] > highs[i + 1] and highs[i] > highs[i + 2]):
            pivots.append(highs[i])
    if len(pivots) < HH_COUNT:
        return False
    last = pivots[-HH_COUNT:]
    return all(last[j] < last[j + 1] for j in range(len(last) - 1))


def buy_5m(k5):
    """5m state check: trend, momentum and volume all bullish right now."""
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
    return (closes[-1] > e20[-1] and e9[-1] > e20[-1]
            and RSI_LO < rs[-1] < RSI_HI and rs[-1] > rs[-4]
            and macd[-1] > sig[-1]
            and obv[-1] > obv_e[-1])


# =====================================================================
# Trade management
# =====================================================================

def finish(sym, t, msg, px):
    pct = (px / t["entry"] - 1) * 100
    pnl = (px - t["entry"]) * t["qty"]
    telegram(f"{sym} {msg}\nEntry {p(t['entry'])} -> {p(px)} "
             f"({pct:+.2f}% | {pnl:+.2f} USD)")
    history.append({"sym": sym, "msg": msg, "entry": t["entry"], "exit": px,
                    "pct": round(pct, 3), "pnl": round(pnl, 3),
                    "opened": t.get("opened"), "closed": int(time.time() * 1000)})
    touch()


def manage(sym, t):
    """Return False when the trade is finished."""
    k = closed_klines(sym, "15m", 100)
    for c in [x for x in k if x[0] > t["last"]]:
        t["last"] = c[0]
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if l <= t["stop"]:          # stop is checked first (cautious)
            finish(sym, t, "STOP HIT", t["stop"])
            return False
        if cl < t["level"]:
            finish(sym, t, "EXIT: closed back below breakout level", cl)
            return False
        if h >= t["tp_px"]:
            finish(sym, t, f"TARGET HIT (+{TP_PCT * 100:.0f}%)", t["tp_px"])
            return False
    return True


def scan():
    for sym in list(active):                  # manage open signals first
        try:
            if not manage(sym, active[sym]):
                del active[sym]
        except Exception as e:
            print(sym, "manage error:", e, flush=True)
    save()

    # BTC safety check: last closed 4h and 1h candles (close vs open)
    try:
        b4 = closed_klines("BTCUSDT", "4h", 3)
        b1 = closed_klines("BTCUSDT", "1h", 3)
        btc4 = (float(b4[-1][4]) / float(b4[-1][1]) - 1) * 100
        btc1 = (float(b1[-1][4]) / float(b1[-1][1]) - 1) * 100
    except Exception:
        btc4 = btc1 = 0.0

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
        if vol >= MIN_VOLUME and MIN_CHANGE <= chg <= MAX_CHANGE:
            cands.append((s, chg, vol))
    cands.sort(key=lambda x: x[1], reverse=True)
    print(f"BTC 4h {btc4:+.1f}% | 1h {btc1:+.1f}% | {len(cands)} gainers:",
          [(s, round(c, 1)) for s, c, v in cands],
          "| open:", list(active), flush=True)

    if btc4 < -BTC_DROP_4H or btc1 < -BTC_DROP_1H:
        print("BTC falling, no new entries", flush=True)
        return

    for sym, chg, vol in cands:
        if len(active) >= MAX_OPEN:
            print("Max open trades reached", flush=True)
            break
        if sym in active:
            continue
        try:
            # Step 1: 15m breakout of 50-candle high
            k15 = closed_klines(sym, "15m", 60)
            sig = entry_signal(k15)
            if not sig:
                continue
            # Step 2: 1h higher highs
            k1h = closed_klines(sym, "1h", 80)
            if not uptrend_1h(k1h):
                continue
            # Step 3: 5m indicator confirmation
            k5 = closed_klines(sym, "5m", 150)
            if not buy_5m(k5):
                continue

            bt, lvl, close, stop = sig
            key = f"{sym}|{bt}"
            if key in alerted:
                continue
            alerted.append(key)
            risk = close - stop
            if risk <= 0:
                continue
            qty = TRADE_USD / close
            tp = close * (1 + TP_PCT)
            active[sym] = {
                "entry": close, "stop": stop, "level": lvl, "risk": risk,
                "tp_px": tp, "qty": qty, "last": k15[-1][0],
                "opened": int(time.time() * 1000),
            }
            touch()
            save()
            telegram(
                f"{sym} BREAKOUT\n"
                f"24h: +{chg:.1f}% | Vol: {vol / 1e6:.1f}M USDT\n"
                f"BTC 4h: {btc4:+.1f}% | 1h: {btc1:+.1f}%\n"
                f"15m 50-candle high: {p(lvl)}\n"
                f"Entry ref (15m close): {p(close)}\n"
                f"Stop: {p(stop)} (-{STOP_PCT * 100:.0f}%)\n"
                f"TP (+{TP_PCT * 100:.0f}%): {p(tp)}\n"
                f"Exit if a 15m candle closes below {p(lvl)}\n"
                f"Position: {TRADE_USD} USD (qty {qty:.6g})\n"
                f"Max loss at stop: {TRADE_USD * STOP_PCT:.2f} USD | "
                f"Profit at TP: {TRADE_USD * TP_PCT:.2f} USD"
            )
        except Exception as e:
            print(sym, "error:", e, flush=True)


try:
    scan()
except Exception as e:
    print("scan error:", e, flush=True)
    telegram(f"Gainers scanner error: {e}")
save()
