"""Binance USDS-M Futures order execution for the scanners.

Testnet by default. Needs BINANCE_API_KEY and BINANCE_API_SECRET
(trade permission only, never withdrawal).
Real money needs BOTH BINANCE_ENV=live and CONFIRM_LIVE=YES.

Stops and targets are exchange-side conditional ("algo") orders, so the position
stays protected between scanner runs.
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
LEVERAGE = 1               # 1x, isolated margin


class Skip(Exception):
    """Order not placed for a normal reason (no futures market, too small, ...)."""


class ApiError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


def configured():
    return bool(KEY and SECRET)


# ---------------------------------------------------------------- http

def _req(method, path, params=None, signed=True):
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
                         headers={"X-MBX-APIKEY": KEY}, timeout=20)
    try:
        data = r.json()
    except ValueError:
        data = {"msg": r.text[:200]}
    code = data.get("code") if isinstance(data, dict) else None
    if r.status_code >= 400 or (isinstance(code, int) and code < 0):
        raise ApiError(f"{path} -> {data}", code)
    return data


# ---------------------------------------------------------------- rounding

def _floor(x, step):
    d, s = Decimal(str(x)), Decimal(str(step))
    return (d / s).to_integral_value(rounding=ROUND_DOWN) * s


def _near(x, tick):
    d, s = Decimal(str(x)), Decimal(str(tick))
    return (d / s).to_integral_value(rounding=ROUND_HALF_UP) * s


def _fmt(d):
    return format(Decimal(d).normalize(), "f")


# ---------------------------------------------------------------- symbol rules

_INFO = None


def _rules(sym):
    global _INFO
    if _INFO is None:
        data = _req("GET", "/fapi/v1/exchangeInfo", signed=False)
        _INFO = {s["symbol"]: s for s in data["symbols"]}
    s = _INFO.get(sym)
    if (not s or s.get("status") != "TRADING"
            or s.get("contractType") != "PERPETUAL" or s.get("quoteAsset") != "USDT"):
        return None
    f = {x["filterType"]: x for x in s["filters"]}
    lot = f.get("MARKET_LOT_SIZE") or f["LOT_SIZE"]
    return {"step": lot["stepSize"], "min_qty": lot["minQty"],
            "tick": f["PRICE_FILTER"]["tickSize"],
            "min_notional": f.get("MIN_NOTIONAL", {}).get("notional", "5")}


# ---------------------------------------------------------------- account helpers

def account_summary():
    rows = _req("GET", "/fapi/v3/balance")
    usdt = next((r for r in rows if r.get("asset") == "USDT"), {})
    return (f"{ENV}: USDT balance {usdt.get('balance', '?')}, "
            f"available {usdt.get('availableBalance', '?')}")


def _guard():
    if not configured():
        raise Skip("BINANCE_API_KEY / BINANCE_API_SECRET not set")
    if ENV == "live" and os.environ.get("CONFIRM_LIVE") != "YES":
        raise Skip("live trading needs CONFIRM_LIVE=YES")
    if _req("GET", "/fapi/v1/positionSide/dual").get("dualSidePosition"):
        raise Skip("account is in Hedge Mode; switch it to One-way Mode")


def _position_amt(sym):
    rows = _req("GET", "/fapi/v3/positionRisk", {"symbol": sym})
    if isinstance(rows, dict):
        rows = [rows]
    return sum(float(r.get("positionAmt", 0)) for r in rows or [])


def position_open(sym, confirm=False):
    """True if a position exists. confirm=True re-checks after 1s before saying no."""
    if abs(_position_amt(sym)) > 0:
        return True
    if confirm:
        time.sleep(1)
        return abs(_position_amt(sym)) > 0
    return False


def cancel_all(sym):
    """Cancel leftover stop/target orders on this symbol."""
    try:
        _req("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": sym})
    except ApiError:
        pass


# ---------------------------------------------------------------- orders

def _algo(sym, close_side, typ, trigger, qty, rules):
    """Reduce-only conditional market order (stop or target)."""
    r = _req("POST", "/fapi/v1/algoOrder", {
        "algoType": "CONDITIONAL", "symbol": sym, "side": close_side,
        "type": typ, "triggerPrice": _fmt(_near(trigger, rules["tick"])),
        "quantity": _fmt(qty), "reduceOnly": "true", "workingType": "MARK_PRICE"})
    return r["algoId"]


def _close_side(side):
    return "SELL" if side == "long" else "BUY"


def open_trade(sym, side, usd, loss_pct, tp_pct):
    """Market entry, then an exchange-side stop and target. Never leaves a naked position:
    if the stop cannot be placed the position is closed again.
    side is 'long' or 'short'."""
    _guard()
    rules = _rules(sym)
    if rules is None:
        raise Skip(f"{sym} has no USDT perpetual futures market")
    if abs(_position_amt(sym)) > 0:
        raise Skip("a position is already open on this symbol")
    try:
        _req("POST", "/fapi/v1/marginType", {"symbol": sym, "marginType": "ISOLATED"})
    except ApiError as e:
        if e.code != -4046:                     # -4046 = already isolated
            raise
    _req("POST", "/fapi/v1/leverage", {"symbol": sym, "leverage": LEVERAGE})

    px = float(_req("GET", "/fapi/v1/ticker/price", {"symbol": sym},
                    signed=False)["price"])
    qty = _floor(usd / px, rules["step"])
    if qty < Decimal(rules["min_qty"]) or qty * Decimal(str(px)) < Decimal(rules["min_notional"]):
        raise Skip(f"{usd} USD is below the minimum order size for {sym}")

    t0 = int(time.time() * 1000) - 2000
    entry_side = "BUY" if side == "long" else "SELL"
    o = _req("POST", "/fapi/v1/order", {
        "symbol": sym, "side": entry_side, "type": "MARKET",
        "quantity": _fmt(qty), "newOrderRespType": "RESULT"})
    q = {}
    for _ in range(5):
        q = _req("GET", "/fapi/v1/order", {"symbol": sym, "orderId": o["orderId"]})
        if q.get("status") == "FILLED":
            break
        time.sleep(0.5)
    filled = Decimal(str(q.get("executedQty", "0")))
    entry = float(q.get("avgPrice", 0))
    if filled <= 0 or entry <= 0:
        raise ApiError(f"entry order {o['orderId']} not filled: {q}")

    if side == "long":
        stop, tp = entry * (1 - loss_pct), entry * (1 + tp_pct)
    else:
        stop, tp = entry * (1 + loss_pct), entry * (1 - tp_pct)
    cs = _close_side(side)
    try:
        sl_id = _algo(sym, cs, "STOP_MARKET", stop, filled, rules)
    except Exception as e:                      # never leave an unprotected position
        _market_close(sym, cs)
        raise Skip(f"stop order failed, position closed again: {e}")
    try:
        tp_id = _algo(sym, cs, "TAKE_PROFIT_MARKET", tp, filled, rules)
    except Exception:
        tp_id = None                            # the scanner still watches the target
    return {"entry": entry, "qty": float(filled), "qty_s": _fmt(filled),
            "stop": stop, "tp": tp, "sl_id": sl_id, "tp_id": tp_id, "t0": t0}


def _market_close(sym, close_side):
    amt = abs(_position_amt(sym))
    if amt > 0:
        _req("POST", "/fapi/v1/order", {
            "symbol": sym, "side": close_side, "type": "MARKET",
            "quantity": _fmt(Decimal(str(amt))), "reduceOnly": "true"})


def close_position(sym, side):
    """Market-close what is left of the position, then remove the leftover orders."""
    _market_close(sym, _close_side(side))
    cancel_all(sym)


def move_stop(sym, side, qty_s, new_stop, old_id):
    """Place the new stop first, then cancel the old one (never unprotected).
    Returns the new algo id, or None if price is already through the new stop
    (in that case the position is closed at market)."""
    rules = _rules(sym)
    cs = _close_side(side)
    try:
        new_id = _algo(sym, cs, "STOP_MARKET", new_stop, Decimal(qty_s), rules)
    except ApiError as e:
        if e.code == -2021:                     # order would immediately trigger
            close_position(sym, side)
            return None
        raise
    if old_id:
        try:
            _req("DELETE", "/fapi/v1/algoOrder", {"algoId": old_id})
        except ApiError:
            pass
    return new_id


def realized_exit(sym, side, since_ms):
    """(average exit price, net PnL after fees) of the trade, from the fills."""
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
