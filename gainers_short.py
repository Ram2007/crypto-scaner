import json
import math
import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

import botlog
import market_data as md
import tg_msgs
import patterns as pat
import trail
import chart

botlog.setup()

# ALL market data (prices, klines, 24h ticker, BTC filter, indicators) comes from the
# Binance SPOT API through market_data.py. Binance Futures is used only to execute and
# manage trades (futures_exec.py) - its price API answers HTTP 451 on GitHub runners.

# exchange trading (Binance Futures). Off unless TRADING=1 is set in the workflow.
try:
    import futures_exec as fx
except ImportError:
    fx = None
try:
    import stop_manager as sm      # continuous stop manager (owns the trailing ladder)
except ImportError:
    sm = None
LIVE = os.environ.get("TRADING") == "1" and fx is not None
REQUIRE_FUTURES = os.environ.get("REQUIRE_FUTURES_MARKET", "1") == "1"

# ---------- coin filters (losers) ----------
# MOMENTUM SHORT: no 24h price change filter (any 24h change is allowed)
MIN_DROP = float("-inf")
MAX_DROP = float("inf")
# 24h quote volume must be 0.2% - 5% of BTCUSDT's own 24h quote volume
VOL_MIN_PCT_BTC = 0.1
VOL_MAX_PCT_BTC = 5.0

# ---------- 15m entry ----------
LOOKBACK_15M = 50          # breakdown low = lowest low of the 50 candles BEFORE the breakdown candle (latest 3 included)
BODY_OUT_MIN = 0.5         # at least 50% of the breakdown candle body must be below the breakdown level
WICK_MAX = 0.25            # lower wick at most 25% of the breakdown candle's high-low range
VOL_LOOKBACK = 20          # average volume of the previous 20 candles
VOL_MULT = 1.5             # breakdown candle volume must be above 1.5x that average
HIGH_RECENT_CANDLES = int(os.environ.get("HIGH_RECENT_CANDLES", "3"))   # skip if the low that makes the level was set in the last N candles (0 = off)
ENGULF_LOOKBACK = int(os.environ.get("ENGULF_LOOKBACK", "20"))   # engulfing must make the highest high (bearish) / lowest low (bullish) of this many candles (0 = off)
ENGULF_VOLUME_MULT = 1.5   # engulfing candle volume must be at least this many times the average of the 20 candles before it
ENGULF_VOL_LOOKBACK = 20
ENGULF_BODY_MULT = 1.5   # engulfing candle body must be at least this many times the engulfed candle's body
ENGULF_SAME_LEVEL_PCT = 2.0   # a level within this % of a level already traded on the coin counts as the same level
CONFIRM_BREAKOUT = int(os.environ.get("CONFIRM_BREAKOUT", "1"))   # 1 = a 15m breakout trades only after the next 15m candle trades beyond the breakout candle (0 = off)
CONFIRM_WINDOW = 900000   # one 15m candle, in ms
ENGULF_SHORT = int(os.environ.get("ENGULF_SHORT", "1"))   # 1 = also short a bearish engulfing candle right under a fresh high (0 = off)
PATTERN_CANDLE = int(os.environ.get("PATTERN_CANDLE", "0"))   # 1 = enter on candlestick patterns, no 1h / 5m check (0 = off)
PATTERN_CHART = int(os.environ.get("PATTERN_CHART", "0"))       # 1 = enter on a fresh chart-pattern breakout (0 = off)
MAX_EXTENSION_PCT = float(os.environ.get("MAX_EXTENSION_PCT", "3.0"))   # entry close may be at most this % beyond the break level

# ---------- 1h trend ----------
SWING_COUNT = 2            # market structure: compare the last 2 confirmed 1h swing highs / lows
SWING_N = 2                # 1h swing low = lower than 2 bars on each side

# ---------- 5m confirmation (set any value to 0 to turn that indicator OFF) ----------
EMA_FAST, EMA_SLOW = 12, 26   # trend EMAs; 0 in either = EMA check off
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9   # MACD; 0 in any = MACD check off
OBV_EMA = 20                  # OBV vs its EMA; 0 = OBV check off
RSI_LO, RSI_HI = 30, 45    # RSI band; both 0 = RSI off, one 0 = that bound ignored
ADX_MIN = 20               # ADX(14) minimum with -DI above +DI; 0 = ADX off

# ---------- risk / exits ----------
TP_PCT = 0.95              # final take profit, 95% below entry (a short cannot gain 100%)
LADDER_STEP = 5            # profit lock starts at +5% gain (breakeven at +5%)
LOCK_CAP = 95             # lock = gain - 5, stops rising at +95% (reached at +100% gain)
MAX_LOSS_PCT = 0.05        # hard stop: never lose more than 5% from entry
ATR_TRAIL = int(os.environ.get("ATR_TRAIL", "1"))   # 1 = trailing stop 2 x ATR(14, 15m) from the best price; 0 = old profit ladder
MAX_STOP_PCT = float(os.environ.get("MAX_STOP_PCT", "5.0"))  # skip the trade if the initial stop is more than 5% from entry
# first stop (until +5%): the +5% hard stop, or a 15m candle CLOSING above the
# breakdown level, whichever comes first

# ---------- BTC filter (closed 1h candles only) ----------
BTC_RISE_4H = 2.5          # no new shorts if BTC is up more than this % over 4 hours
BTC_RISE_1H = 2.0          # no new shorts if BTC is up more than this % over 1 hour

# ---------- position sizing ----------
TRADE_USD = 200             # position size, USDT notional
MARGIN_USD = 10             # margin for every trade (200 / 20x)
MAX_OPEN = 10              # open trades at a time
import filters_cfg                              # filter values from filters.json (edit on GitHub)
globals().update(filters_cfg.load("short", globals()))
FILTERS_USED = filters_cfg.snapshot("short", globals())   # what this scan actually used

# ---------- speed ----------
WORKERS = 16               # parallel Binance data requests
SCAN_BUDGET = 0           # seconds; 0 = no limit, every coin is always screened
ORDER_BUDGET = 0          # seconds; 0 = no limit, every signal always gets its order

STATE_FILE = "state_short.json"
SIDE = "short"
RUN_START = int(time.time() * 1000)     # saved as "last_run" for the dashboard
RUN_DONE = None                          # set once the run has finished; dashboard counts from it
DEADLINE = RUN_START / 1000 + SCAN_BUDGET if SCAN_BUDGET else float("inf")

_MGR = {"done": False, "alive": None, "state": {"trades": {}, "closed": {}}}
_MGR_LOCK = threading.Lock()
DATA_FAIL = []                  # reasons the run could not do its job (exit code 2)
MIN_UNIVERSE = 50               # fewer Spot USDT pairs than this means the data feed is broken

STABLES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "PYUSD",
    "USDD", "BUSD", "USDP", "GUSD", "FRAX", "LUSD", "USD1", "RLUSD",
    "USDG", "BFUSD", "USDF", "USDY", "EURC", "EURT", "AEUR", "EUR",
    "USDC.E", "XUSD", "AUSD", "UST", "USTC",
}
WRAPPED = {
    "WBTC", "WETH", "WBNB", "WEETH", "WSTETH", "STETH", "CBBTC", "CBETH",
    "RETH", "BTCB", "TBTC", "WTRX", "WAVAX", "WBETH", "WEOS", "WSOL",
    "XAUT", "PAXG",          # gold-backed tokens
}

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
import tg_dedupe
import run_guard


def telegram(text):
    if tg_dedupe.duplicate(text):
        print("Telegram: identical message sent recently, skipped", flush=True)
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text[:4000]}, timeout=10)
        print("Telegram:", r.status_code, r.text[:120], flush=True)
    except Exception as e:
        print("Telegram error:", e, flush=True)


if os.environ.get("TEST") == "1":
    msg = "Test OK: strategy bot is connected."
    if fx and fx.configured():
        try:
            msg += "\nBinance Futures " + fx.account_summary()
        except Exception as e:
            msg += f"\nBinance Futures check FAILED: {e}"
    try:
        msg += "\nSpot market data OK: %d USDT-quoted symbols" % sum(
            1 for k in md.spot_set() if k.endswith("USDT"))
    except Exception as e:
        msg += "\nSpot market data FAILED: %s" % e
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
pending = state.get("pending", {})   # 15m breakouts waiting for their confirmation candle
alerted = state.get("alerted", [])
used = state.get("used", {})      # {sym: {"lvl", "t"}}: breakout level last traded per coin
for _k in alerted:                # coins alerted before this record existed: keep their last candle time
    _s, _, _t = _k.rpartition("|")
    if _t.isdigit() and int(_t) > used.get(_s, {}).get("t", 0):
        used[_s] = {"lvl": None, "t": int(_t)}
history = state.get("history", [])
funnel = {}                             # coins left after each filter, this run (dashboard)
updated = state.get("updated")          # ms timestamp of the last real change

# migrate trades saved by older versions
for _t in active.values():
    _t.setdefault("step", 0)
    _t["tp_px"] = _t["entry"] * (1 - TP_PCT)
    _t.setdefault("stop", _t["entry"] * (1 + MAX_LOSS_PCT))   # only for very old records


def touch():
    global updated
    updated = int(time.time() * 1000)


def save():
    with open(STATE_FILE, "w") as f:
        json.dump({"active": active, "pending": pending, "alerted": alerted[-500:], "used": dict(list(used.items())[-300:]),
                   "history": history[-300:], "updated": updated,
                   "last_run": RUN_START, "run_done": RUN_DONE, "funnel": funnel}, f)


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


def mark(key, sym):
    """Remember which coin passed a stage (names shown on the dashboard)."""
    with _FL:
        funnel.setdefault("names", {}).setdefault(key, []).append(sym)


def closed_klines(sym, interval, limit):
    """Finished candles from the Spot API (futures-priced for 1000x contracts).
    Raises md.NoSpotPair for Futures-only symbols, md.SpotUnavailable if Spot is down."""
    return md.closed_klines(sym, interval, limit)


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

def entry_signal(k15):
    """15m breakdown on the latest closed candle (i). All must hold:
      - close below the lowest low of the 50 candles before it (the latest 3 are NOT skipped)
      - at least 50% of the candle body is below the breakdown level
      - lower wick at most 25% of the candle's high-low range
      - volume above 1.5x the average volume of the 20 candles before it
    Returns (candle_time, breakdown_level, entry_close, stop=breakdown candle HIGH), None when there is
    no breakdown, or a reason string when a breakdown is rejected:
      "candle"   - candle body, lower wick or volume is not good enough
      "extended" - the close is more than MAX_EXTENSION_PCT below the level
      "recent"   - the breakdown level (lowest low) was set in the last HIGH_RECENT_CANDLES candles
    """
    i = len(k15) - 1
    if i < LOOKBACK_15M:
        return None
    lvl = min(float(c[3]) for c in k15[i - LOOKBACK_15M:i])
    o, h, l, c, v = (float(x) for x in (k15[i][1], k15[i][2], k15[i][3], k15[i][4], k15[i][5]))
    if c >= lvl:
        return None
    if HIGH_RECENT_CANDLES and min(float(x[3]) for x in k15[i - HIGH_RECENT_CANDLES:i]) <= lvl:
        return "recent"                                       # the level low was made in the last N candles
    body = o - c
    rng = h - l
    if body <= 0 or rng <= 0:
        return "candle"
    if (min(o, lvl) - c) / body < BODY_OUT_MIN:          # part of the body below the level
        return "candle"
    if (c - l) / rng > WICK_MAX:                         # lower wick
        return "candle"
    vols = [float(x[5]) for x in k15[i - VOL_LOOKBACK:i]]
    if v <= VOL_MULT * sum(vols) / len(vols):            # volume
        return "candle"
    if (lvl / c - 1) * 100 > MAX_EXTENSION_PCT:          # too far below the level
        return "extended"
    return k15[i][0], lvl, c, h                          # initial stop = breakdown candle HIGH


def closed_candle(row, interval_ms=900000):
    """True once the candle's close time has passed (the candle is finished, not forming)."""
    return float(row[0]) + interval_ms <= time.time() * 1000


def engulf_signal(k15):
    """Second short entry: bearish engulfing. On the latest closed 15m candle (i):
      - the previous candle (i-1) was bullish and candle i is bearish
      - the bearish body engulfs the bullish body: open >= previous close and
        close <= previous open
      - it is AT A HIGH: the highest high of the two pattern candles (i-1 and i) is at or above
        the highest high of the ENGULF_LOOKBACK (20) candles before them (0 = off)
    Volume: the engulfing candle's volume must be at least ENGULF_VOLUME_MULT (1.5) x the
    average volume of the ENGULF_VOL_LOOKBACK (20) candles before it. No wick / 1h / 5m condition. Entry = market short at the candle close,
    initial stop = this candle's HIGH (never looser than MAX_STOP_PCT, checked by the caller),
    no target, same profit ladder. The trade's level is this candle's OPEN (a closed 15m
    candle back above it also exits before +5%); the same level is never traded twice
    (new_engulf).
    Returns (candle_time, level, entry_close, stop) or None."""
    i = len(k15) - 1
    if i < 1:
        return None
    o, h, l, c = (float(x) for x in (k15[i][1], k15[i][2], k15[i][3], k15[i][4]))
    po, pc = float(k15[i - 1][1]), float(k15[i - 1][4])
    if not (pc > po and c < o):                              # bullish candle, then bearish candle
        return None
    if not (o >= pc and c <= po):                            # bearish body engulfs the bullish body
        return None
    if abs(c - o) < ENGULF_BODY_MULT * abs(po - pc):         # engulfing body >= 1.5 x the engulfed body
        return None
    if not closed_candle(k15[i]):                            # trade only after the candle has closed
        return None
    if ENGULF_VOLUME_MULT:                                   # volume filter on the engulfing candle
        if i < ENGULF_VOL_LOOKBACK:
            return None
        prev_vol = [float(x[5]) for x in k15[i - ENGULF_VOL_LOOKBACK:i]]
        if float(k15[i][5]) < ENGULF_VOLUME_MULT * (sum(prev_vol) / len(prev_vol)):
            return None                              # volume below 1.5x the last 20 candles
    n = ENGULF_LOOKBACK
    if n:
        if i < n + 1:
            return None
        if max(h, float(k15[i - 1][2])) < max(float(x[2]) for x in k15[i - 1 - n:i - 1]):
            return None                                  # not at a high
    level = o
    return k15[i][0], level, c, h


def new_engulf(sym, sig):
    """Engulfing trades: skip this very candle if already traded, and never trade the same
    level again (a previous trade on this coin at the same level, within 2%)."""
    u = used.get(sym)
    if not u:
        return True
    if u.get("t") == sig[0]:
        return False
    ref = u.get("lvl")
    return ref is None or abs(sig[1] - ref) > ENGULF_SAME_LEVEL_PCT / 100 * ref


def new_breakout(sym, k15, sig):
    """No trade at a retest: a coin that was already traded may enter again only when a NEW,
    LOWER breakdown level has been set. The same level (or a higher one) is skipped."""
    u = used.get(sym)
    if not u:
        return True
    ref = u["lvl"] if u.get("lvl") is not None else sig[1]     # legacy record: judge against this level
    return sig[1] < ref


def _swing_points(vals, high=True, n=SWING_N):
    out = []
    for i in range(n, len(vals) - n):
        nb = vals[i - n:i] + vals[i + 1:i + n + 1]
        if all((vals[i] > x) if high else (vals[i] < x) for x in nb):
            out.append(vals[i])
    return out


def market_structure_ok(k1h):
    """1h market structure only (no need to break the swing levels): bearish = the last two
    confirmed swing highs are falling (lower high) AND the last two swing lows are falling
    (lower low)."""
    sh = _swing_points([float(c[2]) for c in k1h], True)
    sl = _swing_points([float(c[3]) for c in k1h], False)
    if len(sh) < SWING_COUNT or len(sl) < SWING_COUNT:
        return False
    return sh[-1] < sh[-2] and sl[-1] < sl[-2]


def adx_dmi(k, n=14):
    """Wilder ADX(14) with +DI / -DI on the given candles. Returns (adx, +di, -di) or None."""
    h = [float(c[2]) for c in k]
    lo = [float(c[3]) for c in k]
    cl = [float(c[4]) for c in k]
    if len(k) < 3 * n:
        return None
    tr, pdm, mdm = [], [], []
    for i in range(1, len(k)):
        up, dn = h[i] - h[i - 1], lo[i - 1] - lo[i]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        tr.append(max(h[i] - lo[i], abs(h[i] - cl[i - 1]), abs(lo[i] - cl[i - 1])))

    def dirs(a, p_, m_):
        pdi = 100 * p_ / a if a else 0.0
        mdi = 100 * m_ / a if a else 0.0
        s = pdi + mdi
        return (100 * abs(pdi - mdi) / s if s else 0.0), pdi, mdi

    atr, p_, m_ = sum(tr[:n]), sum(pdm[:n]), sum(mdm[:n])
    dx, pdi, mdi = dirs(atr, p_, m_)
    dxs = [dx]
    for j in range(n, len(tr)):                          # Wilder smoothing
        atr = atr - atr / n + tr[j]
        p_ = p_ - p_ / n + pdm[j]
        m_ = m_ - m_ / n + mdm[j]
        dx, pdi, mdi = dirs(atr, p_, m_)
        dxs.append(dx)
    if len(dxs) < n:
        return None
    adx = sum(dxs[:n]) / n
    for d in dxs[n:]:
        adx = (adx * (n - 1) + d) / n
    return adx, pdi, mdi


def sell_5m(k5):
    """5m confirmation (short). Each indicator is checked only when its setting is not 0.
    A setting of 0 turns that indicator off: EMA_FAST/EMA_SLOW (EMA trend), MACD_*, OBV_EMA,
    ADX_MIN, and RSI (RSI_LO and RSI_HI both 0; a single 0 just drops that bound)."""
    closes = [float(c[4]) for c in k5]
    if EMA_FAST and EMA_SLOW:
        ef, es = ema(closes, EMA_FAST), ema(closes, EMA_SLOW)
        if None in (ef[-1], es[-1]) or not (ef[-1] < es[-1] and closes[-1] < es[-1]):
            return False
    if MACD_FAST and MACD_SLOW and MACD_SIGNAL:
        mf, ms = ema(closes, MACD_FAST), ema(closes, MACD_SLOW)
        macd = [a - b for a, b in zip(mf, ms) if a is not None and b is not None]
        sig = ema(macd, MACD_SIGNAL)
        if not macd or not sig or sig[-1] is None or not (macd[-1] < sig[-1]):
            return False
    if RSI_LO or RSI_HI:
        rs = rsi_series(closes)
        if len(rs) < 3 or rs[-1] is None or rs[-2] is None:
            return False
        if (RSI_LO and rs[-1] < RSI_LO) or (RSI_HI and rs[-1] > RSI_HI) or not (rs[-1] < rs[-2]):
            return False
    if ADX_MIN:
        dmi = adx_dmi(k5)
        if dmi is None:
            return False
        adx, pdi, mdi = dmi
        if not (adx > ADX_MIN and mdi > pdi):
            return False
    if OBV_EMA:
        obv = obv_series(k5)
        obv_e = ema(obv, OBV_EMA)
        if obv_e[-1] is None or not (obv[-1] < obv_e[-1]):
            return False
    return True


def btc_check():
    """BTC change on CLOSED 1h candles only. Returns (change_4h, change_1h) or None."""
    try:
        b = closed_klines("BTCUSDT", "1h", 8)
        if len(b) < 5:
            return None
        c = [float(x[4]) for x in b]
        return (c[-1] / c[-5] - 1) * 100, (c[-1] / c[-2] - 1) * 100
    except Exception as e:
        print("BTC check failed:", type(e).__name__, e, flush=True)
        return None


# =====================================================================
# Trade management
# =====================================================================

def finish(sym, t, msg, px):
    pct = (t["entry"] - px) / t["entry"] * 100      # short: profit when price falls
    pnl = (t["entry"] - px) * t["qty"]
    text = tg_msgs.closed("Gainers", sym, "short", msg, t["entry"], px, pct, pnl)
    chart.announce(text, ("closed", sym, "short", t["entry"], px))
    history.append({"sym": sym, "msg": "SHORT " + msg, "entry": t["entry"],
                    "exit": px, "pct": round(pct, 3), "pnl": round(pnl, 3),
                    "opened": t.get("opened"), "closed": int(time.time() * 1000)})
    touch()


def finish_real(sym, t, msg, notify=True):
    """The position is flat on the exchange: report the real fills."""
    _tg = telegram if notify else (lambda *_a, **_k: None)
    try:
        px, pnl = fx.realized_exit(sym, "short", t["live"].get("t0") or t.get("opened") or 0)
    except Exception as e:
        print(sym, "could not read fills:", e, flush=True)
        px, pnl = None, 0.0
    if px is None:
        px, pnl = t["stop"], 0.0
    pct = (t["entry"] - px) / t["entry"] * 100
    msg = "SHORT " + msg
    text = tg_msgs.closed("Gainers", sym, "short", msg, t["entry"], px, pct, pnl, env=fx.ENV)
    if notify:
        chart.announce(text, ("closed", sym, "short", t["entry"], px))
    history.append({"sym": sym, "msg": msg, "entry": t["entry"], "exit": px,
                    "pct": round(pct, 3), "pnl": round(pnl, 3),
                    "opened": t.get("opened"), "closed": int(time.time() * 1000)})
    touch()


def mgr_view():
    """Once per run: is a stop-manager run alive? If not, do one idempotent manager pass
    here so the ladder still advances. Returns the manager state (trades / closed)."""
    with _MGR_LOCK:
        if _MGR["done"]:
            return _MGR["state"]
        _MGR["done"] = True
        st = None
        if sm is not None:
            try:
                _MGR["alive"] = sm.manager_alive()
                if not _MGR["alive"]:
                    print("no stop-manager run is alive: running one stop-management "
                          "pass inside this scanner", flush=True)
                    m = sm.fallback_cycle()
                    st = m.state if m else None
            except Exception as e:
                print("stop manager link error:", e, flush=True)
            if st is None:
                st = sm.load_state()
        if st:
            _MGR["state"] = st
        return _MGR["state"]


def finish_event(sym, t, ev):
    """The stop manager already reported this close (Telegram sent): record it."""
    msg = ev["msg"]
    history.append({"sym": sym, "msg": ("SHORT " + msg) if SIDE == "short" else msg,
                    "entry": ev["entry"], "exit": ev["exit"], "pct": ev["pct"],
                    "pnl": ev["pnl"], "opened": t.get("opened"), "closed": ev["closed"]})
    touch()


def manage_live(sym, t):
    """Live trade. The exchange holds the stop and the target and the continuous stop
    manager (stop_manager.py) owns the trailing ladder, the first-step level exit and
    the take-profit backup. Here we only mirror its progress into this state file
    (dashboard) and record the close."""
    st = mgr_view()
    ev = st["closed"].get(f"{sym}|{t.get('opened')}")
    if ev:
        finish_event(sym, t, ev)
        return False
    m = st["trades"].get(sym)
    if m and m.get("opened") == t.get("opened"):
        if m.get("step", 0) > t["step"]:
            t["step"] = m["step"]
            touch()
        if m.get("stop") and m["stop"] != t["stop"]:
            t["stop"] = m["stop"]
            touch()
    if not fx.position_open(sym, confirm=True):       # exchange says flat: stop or target filled
        fx.cancel_all(sym)
        finish_real(sym, t, "CLOSED ON EXCHANGE (stop or target)",
                    notify=not _MGR["alive"])         # a live manager reports it itself
        return False
    return True


def stop_reason(t, first):
    """Exit label: the first stop (breakout candle) until the trailing stop has moved it."""
    moved = t["step"] != 0 or (ATR_TRAIL and t.get("init_stop") is not None and t["stop"] != t["init_stop"])
    return "TRAILING STOP HIT" if moved else first


def manage(sym, t):
    """Return False when the trade is finished."""
    if t.get("live") and fx:
        return manage_live(sym, t)
    try:
        k = closed_klines(sym, "15m", 100)
    except md.NoSpotPair as e:
        print(sym, "no Spot data, paper trade kept unchanged:", e, flush=True)
        return True
    for c in [x for x in k if x[0] > t["last"]]:
        t["last"] = c[0]
        h, l, cl = float(c[2]), float(c[3]), float(c[4])
        if h >= t["stop"]:                      # price stop: breakdown candle high first, then the ladder
            finish(sym, t, stop_reason(t, "STOP HIT (breakdown candle high)"), t["stop"])
            return False
        if t["step"] == 0 and t.get("level") is not None and cl > t["level"]:  # or a candle CLOSE above the level
            finish(sym, t, "STOP: closed back above breakdown level", cl)
            return False
        if ATR_TRAIL:                           # best price from candle extremes; the stop is set below
            best = t.get("best", t["entry"])
            t["best"] = max(best, h) if SIDE == "long" else min(best, l)

    # trailing ladder from the CURRENT price change vs entry (not from candle highs)
    try:
        px = md.last_price(sym)
    except Exception as e:
        print(sym, "current price unavailable:", type(e).__name__, e, flush=True)
        return True
    long_ = SIDE == "long"
    if (px <= t["stop"]) if long_ else (px >= t["stop"]):
        finish(sym, t, stop_reason(t, "STOP HIT (breakdown candle high)"), t["stop"])
        return False
    if ATR_TRAIL:                               # trailing stop: 2 x ATR(14) of 15m candles from the best price
        a = trail.atr(k)
        if a is not None:
            new_stop = trail.atr_stop(SIDE, t["entry"], t.get("best", t["entry"]), a,
                                      t.get("init_stop"), MAX_LOSS_PCT)
            if trail.tighter(SIDE, new_stop, t["stop"]):
                t["stop"] = new_stop
                touch()
                if abs(new_stop - t.get("notified_stop", t["entry"])) / t["entry"] >= 0.005:
                    t["notified_stop"] = new_stop
                    telegram(f"{sym} {SIDE}: trailing stop moved to {new_stop:g} "
                             f"({trail.atr_mult(SIDE, t['entry'], t.get('best', t['entry'])):g} ATR of {a:g} from best {t.get('best', t['entry']):g})")
        return True
    gain = (px / t["entry"] - 1) * 100 if long_ else (t["entry"] - px) / t["entry"] * 100
    step = max(0, math.floor(gain + 1e-9))             # whole-percent gain: moves every 1%
    if step > t["step"] and step >= LADDER_STEP:
        t["step"] = step
        lock = min(step, LADDER_STEP + LOCK_CAP) - LADDER_STEP   # +5% -> 0, +6% -> 1, ... +100% -> 95
        d = lock / 100
        new_stop = t["entry"] * (1 + d) if long_ else t["entry"] * (1 - d)
        if (new_stop > t["stop"]) if long_ else (new_stop < t["stop"]):
            t["stop"] = new_stop
            touch()
            where = "breakeven (entry)" if lock == 0 else f"+{lock}%"
            telegram(tg_msgs.sl_updated("Gainers", sym, "long" if long_ else "short", new_stop, step))
    return True


def expire_pending():
    """Drop pending breakouts that never got their confirmation candle (coin left the universe,
    data gap). Runs once per scan."""
    now = time.time() * 1000
    for sym in list(pending):
        if now > pending[sym]["bt"] + 3 * CONFIRM_WINDOW:
            pending.pop(sym, None)
            bump("pending_cancel")


def confirm_pending(sym, k15):
    """Second step of a 15m breakout. The candle right after the breakout candle must trade
    below the breakout candle's low, the latest close must still be beyond it, and the price must not be too far past
    the level. Otherwise the breakout is cancelled. Returns the same shape as a breakout, or None."""
    p = pending[sym]
    bt = p["bt"]
    win = next((r for r in k15 if r[0] == bt + CONFIRM_WINDOW), None)
    if win is None:
        if k15 and k15[-1][0] >= bt + 2 * CONFIRM_WINDOW:   # the window candle never appeared
            pending.pop(sym, None)
            bump("pending_cancel")
        return None                                         # not closed yet: keep waiting
    pending.pop(sym, None)
    close = float(k15[-1][4])
    lvl = p["lvl"]
    if not (float(win[3]) < p["b_low"] and close < p["b_low"]) or (lvl / close - 1) * 100 > MAX_EXTENSION_PCT:
        bump("pending_cancel")
        return None
    bump("pending_ok")
    return k15, (bt, lvl, close, p["stop"]), {"label": "15m breakout (confirmed)"}


def adopt_untracked():
    """Positions on the exchange for this side that no state entry tracks (the record of a
    filled entry was lost). Each is adopted with its exchange stop so the stop and the profit
    ladder manage it, or closed if it has no stop. Runs once per scan."""
    if not (LIVE and fx):
        return
    try:
        orphans = fx.untracked_positions("short", set(active))
    except Exception as e:  # noqa: BLE001
        print("reconcile skipped:", e, flush=True)
        return
    for pos in orphans:
        sym = pos["symbol"]
        try:
            live = fx.recover_position(sym, "short", TP_PCT, MAX_LOSS_PCT)
        except Exception as e:  # noqa: BLE001
            print(sym, "adopt failed:", e, flush=True)
            continue
        if live is None:
            continue
        active[sym] = {
            "entry": live["entry"], "stop": live["stop"], "level": None,
            "risk": live["stop"] - live["entry"], "tp_px": live["tp"], "qty": live["qty"],
            "ref_entry": live["entry"], "last": int(time.time() * 1000), "opened": int(time.time() * 1000),
            "side": "short", "step": 0, "live": live, "init_stop": live["stop"],
        }
        telegram(f"{sym} ADOPTED: a short position on the exchange had no record. "
                 f"Now tracked, stop {p(live['stop'])}")
    if orphans:
        save()


def scan():
    expire_pending()
    def _manage(sym):
        try:
            return sym, manage(sym, active[sym])
        except Exception as e:
            print(sym, "manage error:", e, flush=True)
            return sym, True

    # BTC and the 24h ticker download while the open trades are being managed
    bg = ThreadPoolExecutor(3)
    f_btc = bg.submit(btc_check)
    f_tick = bg.submit(md.ticker_24h)

    adopt_untracked()
    if active:                                # manage open trades first, in parallel
        with ThreadPoolExecutor(min(WORKERS, len(active))) as ex:
            done = list(ex.map(_manage, list(active)))
        for sym, keep in done:
            if not keep:
                del active[sym]
    save()
    print(f"trades managed at {time.time() - RUN_START / 1000:.1f}s", flush=True)

    btc = f_btc.result()
    try:
        rows = f_tick.result()
    except Exception as e:
        rows = None
        DATA_FAIL.append(f"Spot 24h ticker unavailable: {e}")
        print("ERROR: Spot 24h ticker unavailable:", e, flush=True)
    bg.shutdown()
    if rows is None:
        funnel.update(run=RUN_START, btc="nodata", total=0, movers=0)
        return
    cands, total = [], 0
    btc_vol = next((float(t["quoteVolume"]) for t in rows if t["symbol"] == "BTCUSDT"), 0.0)
    if btc_vol <= 0:
        DATA_FAIL.append("BTCUSDT 24h volume missing from the Spot ticker")
        print("ERROR: BTCUSDT 24h volume missing, cannot apply the volume filter", flush=True)
        return
    vol_lo, vol_hi = btc_vol * VOL_MIN_PCT_BTC / 100, btc_vol * VOL_MAX_PCT_BTC / 100
    funnel["btc_vol"] = round(btc_vol)
    print(f"BTCUSDT 24h volume {btc_vol / 1e6:,.0f}M USDT -> coin volume must be "
          f"{vol_lo / 1e6:,.1f}M - {vol_hi / 1e6:,.1f}M USDT", flush=True)
    for t in rows:
        s = t["symbol"]
        if not s.endswith("USDT"):
            continue
        base = s[:-4].upper()
        chg, vol = float(t["priceChangePercent"]), float(t["quoteVolume"])
        if base in STABLES or base in WRAPPED:
            continue
        total += 1
        if vol_lo <= vol <= vol_hi and -MAX_DROP <= chg <= -MIN_DROP:
            cands.append((s, chg, vol))
    cands.sort(key=lambda x: x[1])            # biggest losers first
    if total < MIN_UNIVERSE:
        DATA_FAIL.append(f"only {total} Spot USDT pairs returned (expected hundreds)")
        print(f"ERROR: only {total} Spot USDT pairs returned: data feed looks broken", flush=True)
    no_fut = 0
    dropped = []                 # coins with no Futures market
    if LIVE and REQUIRE_FUTURES and cands:
        fset = fx.futures_symbols()
        if fset is None:
            print("futures symbol list unavailable: not filtering by futures market", flush=True)
        else:
            mapped = []
            for s_, chg_, vol_ in cands:
                fs_ = md.futures_symbol_for_spot(s_, fset)
                if fs_:
                    mapped.append((fs_, chg_, vol_))
                else:
                    no_fut += 1
                    dropped.append(s_)
            cands = mapped
    print(f"BTC closed 4h/1h: {btc} | {len(cands)} losers:",
          [(s, round(c, 1)) for s, c, v in cands],
          "| open:", list(active), flush=True)

    funnel.setdefault("names", {})
    funnel["names"]["movers"] = [s for s, _, _ in cands]
    funnel["names"]["no_futures"] = dropped
    funnel["settings"] = FILTERS_USED
    funnel.update(run=RUN_START, total=total, movers=len(cands), btc="ok", breakout=0,
                  dup=0, retest=0, extended=0, recent=0, engulf=0, pattern=0, structure=0, m5=0, entered=0, failed=0, late=0)
    funnel["no_futures"] = no_fut
    if btc is None:
        funnel["btc"] = "nodata"
        DATA_FAIL.append("BTC 1h candles unavailable from Spot")
        print("BTC data unavailable, no new shorts", flush=True)
        return
    b4, b1 = btc
    if b4 > BTC_RISE_4H or b1 > BTC_RISE_1H:
        funnel["btc"] = "blocked"
        print(f"BTC rising (4h {b4:+.2f}%, 1h {b1:+.2f}%), no new shorts", flush=True)
        return

    def screen(item):
        """Steps 1-3 for one coin. Runs in a worker thread, read-only."""
        sym = item[0]
        if time.time() > DEADLINE:
            return "late"
        try:
            k15 = closed_klines(sym, "15m", 120)           # Step 1: 15m breakout
            if CONFIRM_BREAKOUT and sym in pending:        # waiting for the confirmation candle
                res = confirm_pending(sym, k15)
                return res
            sig = entry_signal(k15)
            engulf = False
            if ENGULF_SHORT and (not sig or isinstance(sig, str)):
                e = engulf_signal(k15)                       # bearish engulfing candle
                if e:
                    sig, engulf = e, True
            pinfo = None
            if (PATTERN_CANDLE or PATTERN_CHART) and (not sig or isinstance(sig, str)):
                pinfo = pat.entry_signal(k15, "short", PATTERN_CANDLE, PATTERN_CHART)
                if pinfo:
                    sig, engulf = (pinfo["time"], pinfo["level"], pinfo["close"], pinfo["stop"]), "pattern"
            if isinstance(sig, str):                       # breakdown rejected: candle quality or extended
                bump(sig)
                return None
            if not sig:
                return None
            bump("breakout")
            mark("breakout", sym)
            if engulf == "pattern":                        # pattern entry: no 1h / 5m check
                if not new_engulf(sym, sig):
                    bump("dup")
                    return None
                bump("pattern")
                mark("pattern", sym)
                pinfo["label"] = f"Pattern: {pinfo['name']} ({pinfo['kind']})"
                return k15, sig, pinfo
            if engulf:                                     # engulfing: no 1h / 5m confirmation
                if not new_engulf(sym, sig):
                    bump("dup")
                    return None
                bump("engulf")
                mark("engulf", sym)
                return k15, sig, {"label": "Engulfing candle"}
            if not new_breakout(sym, k15, sig):
                bump("dup")
                return None
            if not market_structure_ok(closed_klines(sym, "1h", 100)):   # Step 2: 1h market structure (lower high + lower low)
                return None
            bump("structure")
            mark("structure", sym)
            if not sell_5m(closed_klines(sym, "5m", 150)):   # Step 3: 5m confirmation
                return None
            bump("m5")
            mark("m5", sym)
            if CONFIRM_BREAKOUT:                          # wait for the confirmation candle
                bar = next(r for r in k15 if r[0] == sig[0])
                pending[sym] = {"bt": sig[0], "lvl": sig[1], "close": sig[2], "stop": sig[3],
                                "b_low": float(bar[3])}
                bump("pending")
                return None
            return k15, sig, {"label": "15m breakout"}
        except md.NoSpotPair as e:
            bump("no_spot")
            print(sym, "skipped:", e, flush=True)
            return None
        except Exception as e:
            bump("data_err")
            print(sym, "error:", type(e).__name__, e, flush=True)
            return None

    todo = [c for c in cands if c[0] not in active]
    with ThreadPoolExecutor(WORKERS) as ex:
        screened = list(ex.map(screen, todo))
    print(f"screened {len(todo)} coins at {time.time() - RUN_START / 1000:.1f}s", flush=True)
    st = md.stats()
    calls = st["ok"] + st["fail"]
    print("spot API:", st, flush=True)
    if calls >= 10 and st["fail"] / calls > 0.5:
        DATA_FAIL.append(f"{st['fail']} of {calls} Spot requests failed")
    late = sum(1 for r in screened if r == "late")
    funnel["late"] = late
    if late:
        print(f"time budget reached: {late} coins left for the next run", flush=True)

    for (sym, chg, vol), res in zip(todo, screened):
        if not res or res == "late":
            continue
        if len(active) >= MAX_OPEN:
            print("Max open trades reached", flush=True)
            break
        if ORDER_BUDGET and time.time() > RUN_START / 1000 + ORDER_BUDGET:
            print("order time budget reached, rest waits for the next run", flush=True)
            break
        try:
            k15, sig, swings = res
            bt, lvl, close, stop = sig
            key = f"{sym}|{bt}"
            alerted.append(key)
            used[sym] = {"lvl": lvl, "t": bt}
            risk = stop - close
            if risk <= 0:
                continue
            stop_pct = risk / close * 100
            if stop_pct > MAX_STOP_PCT + 1e-9:
                print(f"{sym} skipped: stop is {stop_pct:.2f}% from entry, "
                      f"limit is {MAX_STOP_PCT:.2f}%", flush=True)
                continue
            qty = TRADE_USD / close
            tp = close * (1 - TP_PCT)
            ref_entry = close          # Spot signal price (futures price space)
            live, note = None, ""
            if LIVE:
                try:
                    live = fx.open_trade(sym, "short", TRADE_USD, MAX_LOSS_PCT, TP_PCT,
                                       key=f"gainers_short|{key}", price_hint=close, stop_px=stop)
                    close, stop, tp, qty = live["entry"], live["stop"], live["tp"], live["qty"]
                    note = (f"\nORDER PLACED: qty {live['qty_s']} at {p(close)}"
                            f" | stop order set on the exchange (no target)"
                            f"\nLeverage {live['lev']}x isolated | size {live['usd']:.0f} USD"
                            f" | margin {live['margin']:.2f} USD"
                            f" | liquidation {p(live['liq']) if live['liq'] else 'n/a'}")
                    if live["stop_beyond_liq"]:
                        note += ("\nWARNING: the stop is beyond the liquidation price at "
                                 f"{live['lev']}x - the position may be liquidated first")
                except Exception as e:
                    note = f"\nORDER NOT PLACED\n{e}"
            if LIVE and live is None:          # the call raised: the entry may still have filled
                try:
                    live = fx.recover_position(sym, "short", TP_PCT, MAX_LOSS_PCT)
                except Exception as e:         # noqa: BLE001
                    print(sym, "recover failed:", e, flush=True)
                    live = None
                if live is not None:
                    close, stop, tp, qty = live["entry"], live["stop"], live["tp"], live["qty"]
                    risk = stop - close
                    note = "\nRECOVERED: the entry had filled on the exchange, now tracked"
            active[sym] = {
                "entry": close, "stop": stop, "level": lvl,
                "tp_px": tp, "qty": qty, "ref_entry": ref_entry, "last": k15[-1][0],
                "opened": int(time.time() * 1000), "side": "short", "step": 0, "live": live, "init_stop": stop,
            }
            if LIVE and live is None:          # order failed: do not track a trade
                active.pop(sym, None)
                funnel["failed"] += 1
            else:
                funnel["entered"] += 1
                mark("entered", sym)
            touch()
            save()
            src = swings if isinstance(swings, dict) else {}
            src_label = src.get("label", "unknown signal")
            if note.startswith("\nORDER NOT PLACED"):
                reason = note.strip().split("\n", 1)[1] if "\n" in note.strip() else ""
                reason = reason.replace("combined max open positions reached", "max open")
                telegram(f"⚠️🟠 {sym}\nSHORT · {src_label}\nORDER NOT PLACED\n{reason}")
            else:
                pin = swings if isinstance(swings, dict) and swings.get("kind") else None   # pattern entries only
                chart.announce(tg_msgs.entry("Gainers", sym, "short", close, stop, env=fx.ENV if LIVE else "", pattern=pin),
                               ("entry", sym, "short", close, stop, lvl, pin))
        except Exception as e:
            print(sym, "error:", e, flush=True)
            if "already open" in str(e):
                telegram(tg_msgs.already_open("Gainers", sym))


if run_guard.too_soon(["state.json", "state_short.json"]):
    print("another scan finished less than %d s ago: duplicate trigger, skipped" % run_guard.MIN_RUN_GAP, flush=True)
    raise SystemExit(0)

try:
    scan()
except Exception as e:
    if isinstance(e, md.SpotUnavailable):
        DATA_FAIL.append(f"Spot unavailable: {e}")
    print("scan error:", type(e).__name__, e, flush=True)
    telegram(f"🚨🔴 Scanner error: {e}")
RUN_DONE = int(time.time() * 1000)
save()
print(f"done in {time.time() - RUN_START / 1000:.1f}s", flush=True)
if DATA_FAIL:
    print("RUN FAILED (market data):", "; ".join(DATA_FAIL), flush=True)
    sys.exit(2)
