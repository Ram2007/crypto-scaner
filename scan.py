import json
import os
import time
import requests

BASE = "https://data-api.binance.vision/api/v3"

MIN_CHANGE = 15.0          # 24h gain range, %
MAX_CHANGE = 30.0
MIN_VOLUME = 2_000_000     # minimum 24h volume, USDT
LOOKBACK_1H = 50           # 1h candles that define resistance
VOL_MULT = 1.5             # breakout candle volume vs 20-candle average
MAX_WICK = 0.5             # max upper wick as share of candle range
TP1_R, TP2_R = 1.0, 2.0
BTC_DROP = 1.5             # no new entries if BTC fell this % in 4h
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


def save():
    with open(STATE_FILE, "w") as f:
        json.dump({"active": active, "alerted": alerted[-500:]}, f)


def closed_klines(sym, interval, limit):
    r = requests.get(f"{BASE}/klines", params={
        "symbol": sym, "interval": interval, "limit": limit}, timeout=20)
    r.raise_for_status()
    now_ms = int(time.time() * 1000)
    return [c for c in r.json() if c[6] < now_ms]     # finished candles only


def resistance_at(k1h, t):
    hist = [c for c in k1h if c[6] < t][-LOOKBACK_1H:]
    if len(hist) < LOOKBACK_1H:
        return None
    return max(float(c[2]) for c in hist)


def quality_ok(k15, i):
    c = k15[i]
    o, h, l, cl = float(c[1]), float(c[2]), float(c[3]), float(c[4])
    rng = h - l
    prev = [float(x[7]) for x in k15[i - 20:i]]
    if rng <= 0 or len(prev) < 20:
        return False
    wick = (h - max(o, cl)) / rng
    return wick <= MAX_WICK and float(c[7]) >= VOL_MULT * sum(prev) / 20


def entry_signal(k15, k1h):
    i = len(k15) - 1
    if i < 20:
        return None
    lvl = resistance_at(k1h, k15[i][0])
    if lvl is None:
        return None
    c, l = float(k15[i][4]), float(k15[i][3])
    if c > lvl and float(k15[i - 1][4]) <= lvl and quality_ok(k15, i):
        return k15[i][0], lvl, c, max(lvl, l) * 0.997
    return None


def finish(sym, t, msg, px):
    r = (px - t["entry"]) / t["risk"]
    telegram(f"{sym} {msg}\nEntry {p(t['entry'])} -> {p(px)} ({r:+.2f}R)")


def manage(sym, t):
    """Return False when the trade is finished."""
    k = closed_klines(sym, "15m", 100)
    for c in [x for x in k if x[0] > t["last"]]:
        t["last"] = c[0]
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if l <= t["stop"]:          # stop is checked before targets (cautious)
            finish(sym, t, "TRAILING/BREAKEVEN STOP HIT (rest of position)"
                   if t["tp1"] else "STOP HIT", t["stop"])
            return False
        if cl < t["level"]:
            finish(sym, t, "EXIT: closed back below resistance", cl)
            return False
        if not t["tp1"] and h >= t["tp1_px"]:
            t["tp1"] = True
            t["stop"] = max(t["stop"], t["entry"])
            telegram(f"{sym} TP1 HIT ({p(t['tp1_px'])})\n"
                     f"Take half off, move stop to breakeven {p(t['entry'])}.\n"
                     f"TP2 reference: {p(t['tp2_px'])}. Trail the rest under "
                     f"the previous 15m low.")
        if t["tp1"]:
            t["stop"] = max(t["stop"], l)     # trail under last 15m low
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
        if vol >= MIN_VOLUME and MIN_CHANGE <= chg <= MAX_CHANGE:
            cands.append((s, chg, vol))
    cands.sort(key=lambda x: x[1], reverse=True)
    print(f"BTC4h {btc:+.1f}% | {len(cands)} gainers:",
          [(s, round(c, 1)) for s, c, v in cands],
          "| open:", list(active), flush=True)

    if btc < -BTC_DROP:
        print("BTC falling, no new entries", flush=True)
        return

    for sym, chg, vol in cands:
        if sym in active:
            continue
        try:
            k15 = closed_klines(sym, "15m", 60)
            k1h = closed_klines(sym, "1h", 80)
            sig = entry_signal(k15, k1h)
            if not sig:
                continue
            bt, lvl, close, stop = sig
            key = f"{sym}|{bt}"
            if key in alerted:
                continue
            alerted.append(key)
            risk = close - stop
            if risk <= 0:
                continue
            rp = risk / close * 100
            active[sym] = {
                "entry": close, "stop": stop, "level": lvl, "risk": risk,
                "tp1_px": close + TP1_R * risk,
                "tp2_px": close + TP2_R * risk,
                "tp1": False, "last": k15[-1][0],
            }
            save()
            telegram(
                f"{sym} BREAKOUT\n"
                f"24h: +{chg:.1f}% | Vol: {vol / 1e6:.1f}M USDT\n"
                f"BTC 4h: {btc:+.1f}%\n"
                f"1h resistance: {p(lvl)}\n"
                f"Entry ref (15m close): {p(close)}\n"
                f"Stop: {p(stop)} ({rp:.1f}% risk)\n"
                f"TP1 ({TP1_R}R): {p(close + TP1_R * risk)} - take half, "
                f"stop to breakeven\n"
                f"TP2 ref ({TP2_R}R): {p(close + TP2_R * risk)}\n"
                f"Trail the rest under the previous 15m low."
            )
        except Exception as e:
            print(sym, "error:", e, flush=True)


try:
    scan()
except Exception as e:
    print("scan error:", e, flush=True)
    telegram(f"Gainers scanner error: {e}")
save()

