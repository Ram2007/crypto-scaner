"""Binance USDS-M Futures execution only (testnet by default).

Market data lives in common.py (spot). This module touches fapi only for signed
calls: margin type, leverage, market orders, algo stops, position and fill queries.
"""
import hashlib
import hmac
import os
import time
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from urllib.parse import urlencode

import requests

ENV = os.environ.get("BINANCE_ENV", "testnet").strip().lower()
if ENV not in ("testnet", "live"):
    ENV = "testnet"
BASE = {"testnet": "https://testnet.binancefuture.com",
        "live": "https://fapi.binance.com"}[ENV]
KEY = os.environ.get("BINANCE_API_KEY", "").strip()
SECRET = os.environ.get("BINANCE_API_SECRET", "").strip()
LEVERAGE = int(os.environ.get("LEVERAGE", "20"))
MMR = 0.004                     # maintenance margin rate at 20x (approx)


class Skip(Exception):
    pass


class ApiError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


def configured():
    return bool(KEY and SECRET)


# ---------------------------------------------------------------- http
def _req(method, path, params=None, signed=True, retries=0):
    attempt = 0
    while True:
        p = dict(params or {})
        if signed:
            p["timestamp"] = int(time.time() * 1000)
            p["recvWindow"] = 10000
            qs = urlencode(p)
            qs += "&signature=" + hmac.new(
                SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
        else:
            qs = urlencode(p)
        r = requests.request(method, f"{BASE}{path}?{qs}",
                             headers={"X-MBX-APIKEY": KEY}, timeout=25)
        try:
            data = r.json()
        except ValueError:
            data = {"msg": r.text[:200]}
        code = data.get("code") if isinstance(data, dict) else None
        transient = r.status_code in (429, 500, 502, 503, 504)
        if (r.status_code >= 400 or (isinstance(code, int) and code < 0)):
            if transient and attempt < retries:
                attempt += 1
                time.sleep(0.5 * attempt)
                continue
            raise ApiError(f"{path} -> {data}", code)
        return data


def _floor(x, step):
    d, s = Decimal(str(x)), Decimal(str(step))
    return (d / s).to_integral_value(rounding=ROUND_DOWN) * s


def _near(x, tick):
    d, s = Decimal(str(x)), Decimal(str(tick))
    return (d / s).to_integral_value(rounding=ROUND_HALF_UP) * s


def _fmt(d):
    return format(Decimal(d).normalize(), "f")


# ---------------------------------------------------------------- rules
_INFO = None


def _rules(sym):
    global _INFO
    if _INFO is None:
        data = _req("GET", "/fapi/v1/exchangeInfo", signed=False)
        _INFO = {s["symbol"]: s for s in data["symbols"]}
    s = _INFO.get(sym)
    if (not s or s.get("status") != "TRADING"
            or s.get("contractType") != "PERPETUAL"
            or s.get("quoteAsset") != "USDT"):
        return None
    f = {x["filterType"]: x for x in s["filters"]}
    lot = f.get("MARKET_LOT_SIZE") or f["LOT_SIZE"]
    step = lot["stepSize"]
    if Decimal(step) <= 0:
        return None
    return {"step": step, "min_qty": lot["minQty"],
            "tick": f["PRICE_FILTER"]["tickSize"],
            "min_notional": f.get("MIN_NOTIONAL", {}).get("notional", "5")}


# ---------------------------------------------------------------- account
def account_summary():
    try:
        rows = _req("GET", "/fapi/v3/balance")
    except ApiError:
        rows = _req("GET", "/fapi/v2/balance")
    usdt = next((r for r in rows if r.get("asset") == "USDT"), {})
    return (f"{ENV}: USDT balance {usdt.get('balance', '?')}, "
            f"available {usdt.get('availableBalance', '?')}")


def available_usdt():
    try:
        rows = _req("GET", "/fapi/v3/balance")
    except ApiError:
        rows = _req("GET", "/fapi/v2/balance")
    usdt = next((r for r in rows if r.get("asset") == "USDT"), {})
    try:
        return float(usdt.get("availableBalance", 0))
    except (TypeError, ValueError):
        return 0.0


def _guard():
    if not configured():
        raise Skip("BINANCE_API_KEY / BINANCE_API_SECRET not set")
    if ENV == "live" and os.environ.get("CONFIRM_LIVE") != "YES":
        raise Skip("live trading needs CONFIRM_LIVE=YES")
    if _req("GET", "/fapi/v1/positionSide/dual").get("dualSidePosition"):
        raise Skip("account is in Hedge Mode; switch it to One-way Mode")


def position_amt(sym):
    try:
        rows = _req("GET", "/fapi/v3/positionRisk", {"symbol": sym})
    except ApiError:
        rows = _req("GET", "/fapi/v2/positionRisk", {"symbol": sym})
    if isinstance(rows, dict):
        rows = [rows]
    return sum(float(r.get("positionAmt", 0)) for r in rows or [])


def position_open(sym, confirm=False):
    if abs(position_amt(sym)) > 0:
        return True
    if confirm:
        time.sleep(1)
        return abs(position_amt(sym)) > 0
    return False


def cancel_all(sym):
    try:
        _req("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": sym})
    except ApiError:
        pass


# ---------------------------------------------------------------- stops
def _algo(sym, close_side, typ, trigger, qty, rules):
    r = _req("POST", "/fapi/v1/algoOrder", {
        "algoType": "CONDITIONAL", "symbol": sym, "side": close_side,
        "type": typ, "triggerPrice": _fmt(_near(trigger, rules["tick"])),
        "quantity": _fmt(qty), "reduceOnly": "true",
        "workingType": "MARK_PRICE", "priceProtect": "true"})
    return r["algoId"]


def _close_side(side):
    return "SELL" if side == "long" else "BUY"


def liquidation(entry, side, lev=None):
    lv = lev or LEVERAGE
    if side == "long":
        return entry * (1 - 1 / lv + MMR)
    return entry * (1 + 1 / lv - MMR)


def set_stop(sym, side, stop_px, old_id, rules, qty=None, min_gap=0.004):
    """Place the new stop first, then cancel the old one.

    The trigger is clamped to `min_gap` away from the reference price so a stale
    bot state can never produce -2021 ("order would immediately trigger").
    Returns (new_id, applied_price) or (old_id, None) if it must be retried.
    """
    cs = _close_side(side)
    try:
        new_id = _algo(sym, cs, "STOP_MARKET", stop_px, qty, rules)
    except ApiError as e:
        if e.code == -2021:
            return old_id, None          # keep protection, do not close the position
        raise
    if old_id:
        try:
            _req("DELETE", "/fapi/v1/algoOrder", {"algoId": old_id})
        except ApiError:
            pass
    return new_id, stop_px


def safe_trigger(stop_px, ref_px, side, min_gap=0.004):
    if ref_px is None:
        return stop_px
    if side == "long":
        return min(stop_px, ref_px * (1 - min_gap))
    return max(stop_px, ref_px * (1 + min_gap))


# ---------------------------------------------------------------- orders
def open_trade(sym, side, notional_usd, stop_pct, ref_price):
    """Market entry + one exchange-side stop. No target."""
    _guard()
    rules = _rules(sym)
    if rules is None:
        raise Skip(f"{sym} has no USDT perpetual futures market")
    if abs(position_amt(sym)) > 0:
        raise Skip("a position is already open on this symbol")

    margin = notional_usd / LEVERAGE
    if available_usdt() < margin + 1:
        raise Skip(f"insufficient margin: need ~{margin:.2f} USDT")

    try:
        _req("POST", "/fapi/v1/marginType", {"symbol": sym, "marginType": "ISOLATED"})
    except ApiError as e:
        if e.code != -4046:
            raise
    _req("POST", "/fapi/v1/leverage", {"symbol": sym, "leverage": LEVERAGE})

    px = float(ref_price)
    qty = _floor(notional_usd / px, rules["step"])
    if qty < Decimal(rules["min_qty"]) or qty * Decimal(str(px)) < Decimal(rules["min_notional"]):
        raise Skip(f"{notional_usd} USD below minimum order size for {sym}")

    t0 = int(time.time() * 1000) - 2000
    entry_side = "BUY" if side == "long" else "SELL"
    o = _req("POST", "/fapi/v1/order", {
        "symbol": sym, "side": entry_side, "type": "MARKET",
        "quantity": _fmt(qty), "newOrderRespType": "RESULT"})

    q = {}
    for _ in range(8):
        q = _req("GET", "/fapi/v1/order", {"symbol": sym, "orderId": o["orderId"]})
        if q.get("status") == "FILLED":
            break
        time.sleep(0.4)
    filled = Decimal(str(q.get("executedQty", "0")))
    entry = float(q.get("avgPrice", 0) or 0)
    if filled <= 0 or entry <= 0:
        if filled > 0:
            market_close(sym, side, filled)
        raise ApiError(f"entry {o['orderId']} not filled: {q}")

    stop = entry * (1 - stop_pct) if side == "long" else entry * (1 + stop_pct)
    cs = _close_side(side)
    try:
        sl_id = _algo(sym, cs, "STOP_MARKET", stop, filled, rules)
    except Exception as e:
        market_close(sym, cs, filled)
        raise Skip(f"stop order failed, position closed again: {e}")

    liq = liquidation(entry, side)
    beyond = (stop <= liq) if side == "long" else (stop >= liq)
    return {"entry": entry, "qty": float(filled), "qty_s": _fmt(filled),
            "stop": stop, "sl_id": sl_id, "t0": t0,
            "lev": LEVERAGE, "liq": liq, "stop_beyond_liq": beyond}


def market_close(sym, side, qty=None):
    """Close `qty` (or the whole position if qty is None)."""
    amt = float(qty) if qty is not None else abs(position_amt(sym))
    if amt > 0:
        _req("POST", "/fapi/v1/order", {
            "symbol": sym, "side": side, "type": "MARKET",
            "quantity": _fmt(Decimal(str(amt))), "reduceOnly": "true"})


def close_position(sym, side):
    market_close(sym, _close_side(side))
    cancel_all(sym)


def realized_exit(sym, side, since_ms):
    since = max(int(since_ms), int(time.time() * 1000) - int(6.9 * 86400 * 1000))
    trades = _req("GET", "/fapi/v1/userTrades",
                  {"symbol": sym, "startTime": since, "limit": 1000})
    closing = _close_side(side)
    xs = [t for t in trades if t["side"] == closing]
    qty = sum(float(t["qty"]) for t in xs)
    if not qty:
        return None, 0.0
    px = sum(float(t["price"]) * float(t["qty"]) for t in xs) / qty
    fees = sum(float(t["commission"]) for t in trades
               if t.get("commissionAsset") == "USDT")
    pnl = sum(float(t["realizedPnl"]) for t in xs) - fees
    return px, pnl