"""Shared scan + manage loop. Every strategy is this engine with a different CFG."""
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import common as cm

try:
    import futures_exec as fx
except ImportError:
    fx = None

LIVE = os.environ.get("TRADING") == "1" and fx is not None

# ---------- risk (identical for all four strategies) ----------
TP_PCT = 0.0
LADDER_STEP = 5
MAX_LOSS_PCT = 0.03
TRADE_USD = 200

# ---------- speed (env-tunable) ----------
POLL_SECONDS    = int(os.environ.get("POLL_SECONDS", "2"))
MANAGE_INTERVAL = int(os.environ.get("MANAGE_INTERVAL", "10"))
WORKERS         = int(os.environ.get("WORKERS", "16"))
RUN_HOURS       = float(os.environ.get("RUN_HOURS", "5.5"))

LOOKBACK_15M = 50
SWING_COUNT = 2
SWING_N = 2
EMA_FAST, EMA_SLOW = 12, 26
OBV_EMA = 20

BTC_DROP_4H, BTC_DROP_1H = 1.5, 1.0
BTC_RISE_4H, BTC_RISE_1H = 1.5, 1.0

STABLES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "PYUSD", "USDD",
    "BUSD", "USDP", "GUSD", "FRAX", "LUSD", "USD1", "RLUSD", "USDG", "BFUSD",
    "USDF", "USDY", "EURC", "EURT", "AEUR", "EUR", "XUSD", "AUSD", "UST",
}
WRAPPED = {
    "WBTC", "WETH", "WBNB", "WEETH", "WSTETH", "STETH", "CBBTC", "CBETH",
    "RETH", "BTCB", "TBTC", "WTRX", "WAVAX", "WBETH", "WEOS", "WSOL",
}

_STOP = threading.Event()
# shared pool for parallel 1h + 5m fetch inside screen(); reused across calls
_SUB = ThreadPoolExecutor(max_workers=64)


def _term(*_):
    print("stop signal - saving state", flush=True)
    _STOP.set()
    try:
        _SUB.shutdown(wait=False)
    except Exception:
        pass


signal.signal(signal.SIGTERM, _term)
signal.signal(signal.SIGINT, _term)


# =====================================================================
# Entry filters
# =====================================================================
def entry_signal(k15, side):
    i = len(k15) - 1
    if i < LOOKBACK_15M:
        return None
    c = float(k15[i][4])
    if side == "long":
        lvl = max(float(x[2]) for x in k15[i - LOOKBACK_15M:i])
        return (k15[i][0], lvl, c) if c > lvl else None
    lvl = min(float(x[3]) for x in k15[i - LOOKBACK_15M:i])
    return (k15[i][0], lvl, c) if c < lvl else None


def swings_1h(k1h, side):
    col = 2 if side == "long" else 3
    vals = [float(c[col]) for c in k1h]
    found = []
    for i in range(SWING_N, len(vals) - SWING_N):
        nb = vals[i - SWING_N:i] + vals[i + 1:i + SWING_N + 1]
        if (all(vals[i] > x for x in nb) if side == "long"
                else all(vals[i] < x for x in nb)):
            found.append(vals[i])
    return found[-SWING_COUNT:] if len(found) >= SWING_COUNT else []


def momentum_ok(k5, side, rsi_lo, rsi_hi):
    closes = [float(c[4]) for c in k5]
    ef, es = cm.ema(closes, EMA_FAST), cm.ema(closes, EMA_SLOW)
    macd = [a - b for a, b in zip(ef, es) if a is not None and b is not None]
    sig = cm.ema(macd, 9)
    rs = cm.rsi_series(closes)
    obv = cm.obv_series(k5)
    obv_e = cm.ema(obv, OBV_EMA)
    if (len(rs) < 3 or None in (ef[-1], es[-1], rs[-1], rs[-2], obv_e[-1])
            or not sig or sig[-1] is None):
        return False
    if side == "long":
        return (closes[-1] > es[-1] and ef[-1] > es[-1]
                and rsi_lo < rs[-1] < rsi_hi and rs[-1] > rs[-2]
                and macd[-1] > sig[-1] and obv[-1] > obv_e[-1])
    return (closes[-1] < es[-1] and ef[-1] < es[-1]
            and rsi_lo < rs[-1] < rsi_hi and rs[-1] < rs[-2]
            and macd[-1] < sig[-1] and obv[-1] < obv_e[-1])


def btc_guard(side):
    b = cm.klines("BTCUSDT", "1h", 8)
    if not b or len(b) < 5:
        return None
    c = [float(x[4]) for x in b]
    b4 = (c[-1] / c[-5] - 1) * 100
    b1 = (c[-1] / c[-2] - 1) * 100
    if side == "long":
        return None if (b4 < -BTC_DROP_4H or b1 < -BTC_DROP_1H) else (b4, b1)
    return None if (b4 > BTC_RISE_4H or b1 > BTC_RISE_1H) else (b4, b1)


# =====================================================================
# Manage
# =====================================================================
def _pct_gain(entry, px, side):
    return (px / entry - 1) * 100 if side == "long" else (entry / px - 1) * 100


def _finish_paper(cfg, sym, t, msg, px):
    pct = _pct_gain(t["entry"], px, cfg["side"])
    pnl = (px - t["entry"]) * t["qty"] * (1 if cfg["side"] == "long" else -1)
    cfg["tg"].send(f"{sym} {msg}\nEntry {cm.p(t['entry'])} -> {cm.p(px)} "
                   f"({pct:+.2f}% | {pnl:+.2f} USD)")
    cfg["history"].append({"sym": sym, "msg": msg, "entry": t["entry"], "exit": px,
                           "pct": round(pct, 3), "pnl": round(pnl, 3),
                           "opened": t.get("opened"),
                           "closed": int(time.time() * 1000)})


def _finish_live(cfg, sym, t, msg):
    px, pnl = fx.realized_exit(sym, cfg["side"],
                               t["live"].get("t0") or t.get("opened") or 0)
    if px is None:
        px, pnl = t["stop"], 0.0
    pct = _pct_gain(t["entry"], px, cfg["side"])
    cfg["tg"].send(f"{sym} {msg} [{fx.ENV}]\nEntry {cm.p(t['entry'])} -> "
                   f"{cm.p(px)} ({pct:+.2f}% | {pnl:+.2f} USD after fees)")
    cfg["history"].append({"sym": sym, "msg": msg, "entry": t["entry"], "exit": px,
                           "pct": round(pct, 3), "pnl": round(pnl, 3),
                           "opened": t.get("opened"),
                           "closed": int(time.time() * 1000)})


def manage_one(cfg, sym, t):
    side = cfg["side"]

    if t.get("live") and fx:
        if not fx.position_open(sym):
            fx.cancel_all(sym)
            _finish_live(cfg, sym, t, "CLOSED ON EXCHANGE (stop)")
            cm.release_slot(sym)
            return False

    px = cm.price(sym)
    if px is None:
        return True

    gain = _pct_gain(t["entry"], px, side)

    if gain <= -MAX_LOSS_PCT * 100:
        if t.get("live") and fx:
            fx.close_position(sym, side)
            _finish_live(cfg, sym, t, f"STOP HIT (-{MAX_LOSS_PCT*100:.0f}%)")
        else:
            _finish_paper(cfg, sym, t, f"STOP HIT (-{MAX_LOSS_PCT*100:.0f}%)",
                          t["stop"])
        cm.release_slot(sym)
        return False

    step = int(gain // LADDER_STEP) * LADDER_STEP
    if step >= LADDER_STEP and step > t["step"]:
        new_stop = t["entry"] * (1 + (step - LADDER_STEP) / 100) if side == "long" \
            else t["entry"] * (1 - (step - LADDER_STEP) / 100)
        improved = new_stop > t["stop"] if side == "long" else new_stop < t["stop"]
        if improved:
            if t.get("live") and fx:
                rules = fx._rules(sym)
                trigger = fx.safe_trigger(new_stop, px, side)
                new_id, applied = fx.set_stop(sym, side, trigger,
                                              t["live"]["sl_id"], rules,
                                              t["live"]["qty_s"])
                if applied is None:
                    return True
                t["live"]["sl_id"] = new_id
                t["stop"] = applied
            else:
                t["stop"] = new_stop
            t["step"] = step
            where = "breakeven (entry)" if step == LADDER_STEP \
                else f"+{step - LADDER_STEP}%"
            cfg["tg"].send(f"{sym} reached +{step}%\nSTOP MOVED to "
                           f"{cm.p(t['stop'])} ({where})")
            cfg["touch"]()
            cfg["save"]()
    return True


# =====================================================================
# Scan
# =====================================================================
def screen(cfg, sym):
    side = cfg["side"]
    k15 = cm.klines(sym, "15m", 80)
    if not k15:
        return None
    sig = entry_signal(k15, side)
    if not sig:
        return None
    bt, lvl, close = sig
    if f"{sym}|{bt}" in cfg["alerted"]:
        return None

    # fetch 1h and 5m concurrently — saves ~0.5s per surviving candidate
    try:
        f_k1h = _SUB.submit(cm.klines, sym, "1h", 60)
        f_k5 = _SUB.submit(cm.klines, sym, "5m", 100)
        k1h = f_k1h.result(timeout=10) or []
        k5 = f_k5.result(timeout=10) or []
    except Exception:
        return None

    swings = swings_1h(k1h, side)
    if not swings:
        return None
    if (close <= max(swings)) if side == "long" else (close >= min(swings)):
        return None
    if not k5 or not momentum_ok(k5, side, cfg["rsi_lo"], cfg["rsi_hi"]):
        return None
    if abs(close - lvl) / close > MAX_LOSS_PCT:
        return None
    return bt, lvl, close, swings


def scan_once(cfg):
    side = cfg["side"]
    tick = cm.tickers24()

    cands, total = [], 0
    for t in tick:
        s = t["symbol"]
        if not s.endswith("USDT"):
            continue
        base = s[:-4].upper()
        if (base in STABLES or base in WRAPPED
                or base.endswith(("UP", "DOWN", "BULL", "BEAR"))):
            continue
        if not cm.has_spot(s):
            continue
        try:
            chg = float(t["priceChangePercent"])
            vol = float(t["quoteVolume"])
        except (KeyError, ValueError):
            continue
        total += 1
        if vol < cfg["min_volume"]:
            continue
        if side == "long":
            if not (cfg["min_change"] <= chg <= cfg["max_change"]):
                continue
        else:
            if not (-cfg["max_change"] <= chg <= -cfg["min_change"]):
                continue
        cands.append((s, chg, vol))

    cands.sort(key=lambda x: x[1], reverse=(side == "long"))

    btc = btc_guard(side)
    cfg["funnel"].update(run=cfg["run_start"], total=total, movers=len(cands),
                         btc="ok" if btc else "blocked")
    if btc is None:
        print("BTC guard blocked or no data - no new entries", flush=True)
        return
    b4, b1 = btc

    todo = [c for c in cands if c[0] not in cfg["active"]]
    with ThreadPoolExecutor(WORKERS) as ex:
        results = list(ex.map(lambda c: screen(cfg, c[0]), todo))

    for (sym, chg, vol), res in zip(todo, results):
        if not res:
            continue
        if cm.count_open() >= cm.MAX_OPEN_TOTAL:
            print("global 4-trade cap reached", flush=True)
            break
        if not cm.reserve_slot(sym):
            continue
        try:
            bt, lvl, close, swings = res
            cfg["alerted"].append(f"{sym}|{bt}")
            live = None
            if LIVE:
                live = fx.open_trade(sym, side, TRADE_USD, MAX_LOSS_PCT, close)
                close, stop = live["entry"], live["stop"]
                qty = live["qty"]
            else:
                stop = close * (1 - MAX_LOSS_PCT) if side == "long" \
                    else close * (1 + MAX_LOSS_PCT)
                qty = TRADE_USD / close
            cfg["active"][sym] = {
                "entry": close, "stop": stop, "level": lvl,
                "qty": qty, "last": bt, "opened": int(time.time() * 1000),
                "step": 0, "side": side, "live": live,
            }
            cm.commit_slot(sym)
            cfg["touch"]()
            cfg["save"]()
            note = ""
            if live:
                note = (f"\nORDER [{fx.ENV}] {live['lev']}x isolated | qty "
                        f"{live['qty_s']} | margin ~{TRADE_USD/live['lev']:.2f} USDT"
                        f" | liq {cm.p(live['liq'])}")
            cfg["tg"].send(
                f"{sym} {cfg['label']}\n24h {chg:+.1f}% | Vol {vol/1e6:,.1f}M\n"
                f"BTC 4h {b4:+.2f}% | 1h {b1:+.2f}%\n"
                f"Entry {cm.p(close)} | Stop {cm.p(stop)} "
                f"(-{MAX_LOSS_PCT*100:.0f}%)\n"
                f"Trail: +5% -> entry, +10% -> +5%, ... (live, every "
                f"{MANAGE_INTERVAL}s)" + note)
        except Exception as e:
            cm.release_slot(sym)
            cfg["funnel"]["failed"] = cfg["funnel"].get("failed", 0) + 1
            cfg["tg"].send(f"{sym} ORDER NOT PLACED: {e}")


# =====================================================================
# Run
# =====================================================================
def run(cfg):
    cfg["tg"] = cm.Telegram(cfg["tag"])
    cfg["run_start"] = int(time.time() * 1000)
    cfg["funnel"] = {}
    state = cm.load_json(cfg["state_path"], {})
    cfg["active"] = state.get("active", {})
    cfg["alerted"] = state.get("alerted", [])
    cfg["history"] = state.get("history", [])
    cfg["updated"] = state.get("updated")

    for t in cfg["active"].values():
        t.setdefault("step", 0)
        t.setdefault("side", cfg["side"])

    def touch():
        cfg["updated"] = int(time.time() * 1000)

    def save():
        cm.atomic_write_json(cfg["state_path"], {
            "active": cfg["active"], "alerted": cfg["alerted"][-500:],
            "history": cfg["history"][-300:], "updated": cfg["updated"],
            "last_run": cfg["run_start"], "funnel": cfg["funnel"]})

    cfg["touch"], cfg["save"] = touch, save

    if os.environ.get("TEST") == "1":
        msg = f"Test OK: {cfg['label']} connected ({cm.BASE})."
        if fx and fx.configured():
            try:
                msg += "\n" + fx.account_summary()
            except Exception as e:
                msg += f"\nFutures check FAILED: {e}"
        cfg["tg"].send(msg)
        return

    end = time.time() + RUN_HOURS * 3600 if RUN_HOURS > 0 else float("inf")
    next_manage = 0.0

    while not _STOP.is_set() and time.time() < end:
        now = time.time()
        if now >= next_manage:
            for sym in list(cfg["active"]):
                try:
                    if not manage_one(cfg, sym, cfg["active"][sym]):
                        cfg["active"].pop(sym, None)
                except Exception as e:
                    print(sym, "manage error:", e, flush=True)
            save()
            next_manage = now + MANAGE_INTERVAL

        t0 = time.time()
        try:
            scan_once(cfg)
        except Exception as e:
            print("scan error:", e, flush=True)
            cfg["tg"].send(f"{cfg['label']} scan error: {e}")
        save()
        scan_dur = time.time() - t0
        if scan_dur > 20:
            print(f"scan took {scan_dur:.1f}s", flush=True)
        time.sleep(POLL_SECONDS)

    save()
    print(f"{cfg['label']} stopped cleanly", flush=True)