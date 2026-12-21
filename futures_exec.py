"""Binance USDS-M Futures order execution and position management.

Testnet by default. Needs BINANCE_API_KEY and BINANCE_API_SECRET
(trade permission only, never withdrawal).
Real money needs BOTH BINANCE_ENV=live and CONFIRM_LIVE=YES.

This module is EXECUTION ONLY: orders, leverage, stops, targets and the account's own
positions. All market data used for scanning and for the trailing ladder comes from the
Spot API (market_data.py). The only market-data calls made here are the execution
venue's own mark price (to know whether a stop is legal, -2021) and the symbol rules.

Stops and targets are exchange-side conditional ("algo") orders, so a position stays
protected between scanner runs and while the stop manager is not running.
"""
import hashlib
import hmac
import logging
import os
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from urllib.parse import urlencode

import requests

import trail

try:                                    # advisory cross-process locks (Linux/macOS)
    import fcntl
except ImportError:                     # pragma: no cover
    fcntl = None

log = logging.getLogger("fx")

ENV = os.environ.get("BINANCE_ENV", "testnet").strip().lower()
if ENV not in ("testnet", "live"):
    ENV = "testnet"
BASE = {"testnet": "https://testnet.binancefuture.com",
        "live": "https://fapi.binance.com"}[ENV]
KEY = os.environ.get("BINANCE_API_KEY", "").strip()
SECRET = os.environ.get("BINANCE_API_SECRET", "").strip()


def _env_int(name, default, lo, hi):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        v = int(float(raw))
    except ValueError:
        log.warning("%s=%r is not a number, using %s", name, raw, default)
        return default
    return max(lo, min(hi, v))


def _env_float(name, default):
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


# Leverage starts at 20x (MAX_LEVERAGE, alias LEVERAGE, default 20). If Binance rejects it for
# a symbol, LEVERAGE_FALLBACK is tried in order (default 20 -> 10 -> 5 -> 3 -> 2 -> 1).
# MARGIN IS ALWAYS MARGIN_USD (10 USD): the position size is MARGIN_USD x leverage, capped at
# the requested size (200 USDT). At 20x that is exactly 200 USDT notional / 10 USD margin.
MAX_LEVERAGE = _env_int("MAX_LEVERAGE", _env_int("LEVERAGE", 20, 1, 125), 1, 125)   # LEVERAGE is an alias
LEVERAGE = MAX_LEVERAGE                       # backwards-compatible name
MARGIN_USD = _env_float("MARGIN_USD", 10.0)


def _fallback_ladder():
    raw = os.environ.get("LEVERAGE_FALLBACK", "").strip() or "20,10,5,3,2,1"
    out = []
    for part in raw.replace(";", ",").split(","):
        try:
            v = int(float(part))
        except ValueError:
            continue
        if 1 <= v <= 125 and v not in out:
            out.append(v)
    return tuple(out) or (20, 10, 5, 3, 2, 1)


LEVERAGE_FALLBACK = _fallback_ladder()
LEVERAGE_LADDER = LEVERAGE_FALLBACK           # backwards-compatible name
# Combined limit across ALL scanners: total open positions on the account.
MAX_TOTAL_OPEN = _env_int("MAX_TOTAL_OPEN", 10, 1, 500)

# What to do when a new trailing stop would trigger immediately (-2021):
#   clamp (default): rest the tightest legal stop just beyond the mark price and keep
#                    the position; the manager retries the exact ladder level later.
#   close:           old behaviour, market-close the position.
STOP_2021_POLICY = os.environ.get("STOP_2021_POLICY", "clamp").strip().lower()
if STOP_2021_POLICY not in ("clamp", "close"):
    STOP_2021_POLICY = "clamp"
STOP_CLAMP_BUFFER_PCT = _env_float("STOP_CLAMP_BUFFER_PCT", 0.2)

# No take-profit order is placed (stops only). USE_TARGET=1 brings the old target back.
USE_TARGET = os.environ.get("USE_TARGET", "0") == "1"

OUR_PREFIX = "cs_"                            # every client id we create starts with this

_sleep = time.sleep                           # tests replace this
_SESSION = requests.Session()
_TIME_OFFSET = 0                              # server clock - local clock, ms


class Skip(Exception):
    """Order not placed for a normal reason (no futures market, too small, ...)."""


class ApiError(Exception):
    def __init__(self, msg, code=None, status=None, unknown=False, geo=False):
        super().__init__(msg)
        self.code = code
        self.status = status
        self.unknown = unknown        # request may or may not have been executed
        self.geo = geo                # HTTP 451 style regional block


def configured():
    return bool(KEY and SECRET)


# ---------------------------------------------------------------- http

def _sync_time():
    global _TIME_OFFSET
    try:
        r = _SESSION.get(f"{BASE}/fapi/v1/time", timeout=(5, 10))
        _TIME_OFFSET = int(r.json()["serverTime"]) - int(time.time() * 1000)
        log.warning("clock re-synced with Binance, offset %+d ms", _TIME_OFFSET)
    except Exception as e:                    # noqa: BLE001
        log.warning("clock sync failed: %s", e)


def _req(method, path, params=None, signed=True):
    """One Binance call. GET/DELETE are retried on network errors, 5xx and rate
    limits. POST is never blindly re-sent after an unknown outcome (that could place
    a second order); the caller gets ApiError(unknown=True) and checks by client id."""
    method = method.upper()
    idem = method in ("GET", "DELETE")
    attempts = 4 if idem else 2
    resynced = False
    for i in range(attempts):
        p = dict(params or {})
        if signed:
            p["timestamp"] = int(time.time() * 1000) + _TIME_OFFSET
            p["recvWindow"] = 10000
            qs = urlencode(p)
            qs += "&signature=" + hmac.new(
                SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
        else:
            qs = urlencode(p)
        t0 = time.time()
        try:
            r = _SESSION.request(method, f"{BASE}{path}?{qs}",
                                 headers={"X-MBX-APIKEY": KEY}, timeout=(5, 20))
        except (requests.ConnectionError, requests.Timeout) as e:
            log.warning("API network error %s %s: %s (try %d/%d)",
                        method, path, type(e).__name__, i + 1, attempts)
            if idem and i < attempts - 1:
                _sleep(0.5 * 2 ** i)
                continue
            raise ApiError(f"{path} network error: {type(e).__name__}",
                           unknown=not idem) from e
        try:
            data = r.json()
        except ValueError:
            data = {"msg": r.text[:200]}
        code = data.get("code") if isinstance(data, dict) else None
        sc = r.status_code
        if sc == 451:
            log.error("API %s %s -> HTTP 451 (regional block of %s). Run from a "
                      "permitted region or use the testnet.", method, path, BASE)
            raise ApiError(f"{path} -> HTTP 451 regional restriction on {BASE}",
                           status=451, geo=True)
        if code == -1021 and not resynced:      # timestamp outside recvWindow
            resynced = True
            _sync_time()
            continue
        if sc in (418, 429):
            wait = min(float(r.headers.get("Retry-After", 2) or 2), 20)
            log.warning("API rate limited (%d) on %s, waiting %.1fs", sc, path, wait)
            if i < attempts - 1:
                _sleep(wait)
                continue
        if sc >= 500:
            log.warning("API HTTP %d on %s %s (try %d/%d)", sc, method, path, i + 1, attempts)
            if idem and i < attempts - 1:
                _sleep(0.5 * 2 ** i)
                continue
            raise ApiError(f"{path} -> HTTP {sc} {data}", code=code, status=sc,
                           unknown=not idem)
        if sc >= 400 or (isinstance(code, int) and code < 0):
            log.debug("API reject %s %s %.0fms -> %s", method, path,
                      (time.time() - t0) * 1000, data)
            raise ApiError(f"{path} -> {data}", code, status=sc)
        return data
    raise ApiError(f"{path} failed after {attempts} tries")        # pragma: no cover


# ---------------------------------------------------------------- rounding

def _floor(x, step):
    d, s = Decimal(str(x)), Decimal(str(step))
    return (d / s).to_integral_value(rounding=ROUND_DOWN) * s


def _near(x, tick):
    d, s = Decimal(str(x)), Decimal(str(tick))
    return (d / s).to_integral_value(rounding=ROUND_HALF_UP) * s


def _fmt(d):
    return format(Decimal(d).normalize(), "f")


def _cid(kind, seed=None):
    """Client id <= 36 chars. With a seed it is deterministic (idempotent retries)."""
    raw = seed if seed is not None else uuid.uuid4().hex
    return f"{OUR_PREFIX}{kind}_{hashlib.sha1(str(raw).encode()).hexdigest()[:20]}"


# ---------------------------------------------------------------- symbol rules

_INFO = None
_INFO_LOCK = threading.Lock()


def _load_info(force=False):
    global _INFO
    with _INFO_LOCK:
        if _INFO is None or force:
            data = _req("GET", "/fapi/v1/exchangeInfo", signed=False)
            _INFO = {s["symbol"]: s for s in data["symbols"]}
        return _INFO


def _rules(sym):
    s = _load_info().get(sym)
    if (not s or s.get("status") != "TRADING"
            or s.get("contractType") != "PERPETUAL" or s.get("quoteAsset") != "USDT"):
        return None
    f = {x["filterType"]: x for x in s["filters"]}
    lot = f.get("MARKET_LOT_SIZE")                 # market orders use MARKET_LOT_SIZE when available
    if not lot or float(lot.get("stepSize") or 0) <= 0:
        lot = f["LOT_SIZE"]                        # otherwise fall back to LOT_SIZE
    return {"step": lot["stepSize"], "min_qty": lot["minQty"],
            "tick": f["PRICE_FILTER"]["tickSize"],
            "min_notional": f.get("MIN_NOTIONAL", {}).get("notional", "5")}


def futures_symbols():
    """Set of tradable USDT perpetuals on the execution venue, or None if unreachable."""
    try:
        return {k for k, s in _load_info().items()
                if s.get("status") == "TRADING" and s.get("contractType") == "PERPETUAL"
                and s.get("quoteAsset") == "USDT"}
    except ApiError as e:
        log.warning("futures symbol list unavailable: %s", e)
        return None


def has_market(sym):
    try:
        return _rules(sym) is not None
    except ApiError:
        return False


# ---------------------------------------------------------------- account / market helpers

def account_summary():
    rows = _req("GET", "/fapi/v3/balance")
    usdt = next((r for r in rows if r.get("asset") == "USDT"), {})
    return (f"{ENV}: USDT balance {usdt.get('balance', '?')}, "
            f"available {usdt.get('availableBalance', '?')}")


_HEDGE_CHECKED = 0.0


def _guard():
    global _HEDGE_CHECKED
    if not configured():
        raise Skip("BINANCE_API_KEY / BINANCE_API_SECRET not set")
    if ENV == "live" and os.environ.get("CONFIRM_LIVE") != "YES":
        raise Skip("live trading needs CONFIRM_LIVE=YES")
    if time.time() - _HEDGE_CHECKED > 60:
        if _req("GET", "/fapi/v1/positionSide/dual").get("dualSidePosition"):
            raise Skip("account is in Hedge Mode; switch it to One-way Mode")
        _HEDGE_CHECKED = time.time()


def positions(sym=None):
    """Open positions as dicts (zero-size rows dropped). One call for all symbols."""
    rows = _req("GET", "/fapi/v3/positionRisk", {"symbol": sym} if sym else None)
    if isinstance(rows, dict):
        rows = [rows]
    out = []
    for r in rows or []:
        amt = float(r.get("positionAmt", 0) or 0)
        if amt == 0:
            continue
        liq = float(r.get("liquidationPrice", 0) or 0)
        out.append({"symbol": r["symbol"], "amt": amt, "qty": abs(amt),
                    "side": "long" if amt > 0 else "short",
                    "entry": float(r.get("entryPrice", 0) or 0),
                    "lev": int(float(r.get("leverage", 0) or 0)),
                    "mark": float(r.get("markPrice", 0) or 0),
                    "liq": liq if liq > 0 else None})
    return out


def _position_amt(sym):
    return sum(p["amt"] for p in positions(sym))


def position_open(sym, confirm=False):
    """True if a position exists. confirm=True re-checks after 1s before saying no."""
    if abs(_position_amt(sym)) > 0:
        return True
    if confirm:
        _sleep(1)
        return abs(_position_amt(sym)) > 0
    return False


def mark_price(sym):
    """Execution-venue mark price (what conditional orders are compared against)."""
    d = _req("GET", "/fapi/v1/premiumIndex", {"symbol": sym}, signed=False)
    if isinstance(d, list):
        d = d[0]
    return float(d["markPrice"])


def futures_klines(sym, interval, start_ms=None, limit=500):
    """Execution-venue klines. ONLY used as a fallback for symbols that have no Spot
    pair (Futures-only listings), so their open positions can still be protected."""
    p = {"symbol": sym, "interval": interval, "limit": limit}
    if start_ms is not None:
        p["startTime"] = int(start_ms)
    return _req("GET", "/fapi/v1/klines", p, signed=False)


@contextmanager
def symbol_lock(sym, timeout=30.0):
    """Cross-process lock per symbol: two scanners (or a scanner and the manager) on
    the same machine can never open/modify the same symbol at the same moment."""
    if fcntl is None:                         # pragma: no cover
        yield
        return
    d = os.environ.get("CS_LOCK_DIR") or os.path.join(tempfile.gettempdir(), "cs_locks")
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, f"{sym}.lock"), "w")
    t0 = time.time()
    try:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() - t0 > timeout:
                    raise Skip(f"{sym} is being handled by another process")
                _sleep(0.2)
        yield
    finally:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        finally:
            f.close()


@contextmanager
def _named_lock(name, timeout=60.0):
    """Cross-process lock by name (same mechanism as symbol_lock)."""
    if fcntl is None:                         # pragma: no cover
        yield
        return
    d = os.environ.get("CS_LOCK_DIR") or os.path.join(tempfile.gettempdir(), "cs_locks")
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, f"{name}.lock"), "w")
    t0 = time.time()
    try:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() - t0 > timeout:
                    raise Skip(f"{name} is busy in another process")
                _sleep(0.2)
        yield
    finally:
        try:
            fcntl.flock(f, fcntl.LOCK_UN)
        finally:
            f.close()


# ---------------------------------------------------------------- algo (conditional) orders

def _norm_algo(r):
    return {"algo_id": r.get("algoId"), "client_id": r.get("clientAlgoId") or "",
            "symbol": r.get("symbol"), "side": r.get("side"),
            "type": r.get("orderType") or r.get("type"),
            "trigger": float(r.get("triggerPrice") or 0),
            "qty": float(r.get("quantity") or 0),
            "reduce_only": str(r.get("reduceOnly")).lower() == "true",
            "close_position": str(r.get("closePosition")).lower() == "true",
            "status": r.get("algoStatus") or "NEW"}


def open_algo_orders(sym=None):
    rows = _req("GET", "/fapi/v1/openAlgoOrders", {"symbol": sym} if sym else None)
    return [_norm_algo(r) for r in (rows or [])]


def _close_side(side):
    return "SELL" if side == "long" else "BUY"


def sl_orders(sym, side, orders=None):
    """Our resting stops for this position, tightest first."""
    orders = open_algo_orders(sym) if orders is None else orders
    cs = _close_side(side)
    sl = [o for o in orders if o["symbol"] == sym and o["side"] == cs
          and o["type"] in ("STOP_MARKET", "STOP")]
    sl.sort(key=lambda o: o["trigger"], reverse=(side == "long"))
    return sl


def tp_orders(sym, side, orders=None):
    orders = open_algo_orders(sym) if orders is None else orders
    cs = _close_side(side)
    return [o for o in orders if o["symbol"] == sym and o["side"] == cs
            and o["type"] in ("TAKE_PROFIT_MARKET", "TAKE_PROFIT")]


def _algo_by_client_id(cid):
    try:
        return _norm_algo(_req("GET", "/fapi/v1/algoOrder", {"clientAlgoId": cid}))
    except ApiError:
        return None


def _algo(sym, close_side, typ, trigger, qty, rules, kind="sl"):
    """Reduce-only conditional market order (stop or target). Returns its algoId.
    An unknown outcome (timeout) is resolved by looking the order up by client id, so
    a retry can never leave two orders."""
    cid = _cid(kind, uuid.uuid4().hex)
    params = {"algoType": "CONDITIONAL", "symbol": sym, "side": close_side,
              "type": typ, "triggerPrice": _fmt(_near(trigger, rules["tick"])),
              "quantity": _fmt(qty), "reduceOnly": "true", "workingType": "MARK_PRICE",
              "clientAlgoId": cid}
    try:
        r = _req("POST", "/fapi/v1/algoOrder", params)
    except ApiError as e:
        if e.unknown:
            found = _algo_by_client_id(cid)
            if found:
                log.warning("algo order %s %s: reply lost but order exists (algoId=%s)",
                            sym, typ, found["algo_id"])
                return found["algo_id"]
        raise
    return r["algoId"]


def _verify_algo(sym, algo_id, trigger, rules):
    """Read the order back. Returns (ok, status). ok means it rests with the trigger
    we asked for; a stop that already triggered is reported with its status."""
    try:
        r = _norm_algo(_req("GET", "/fapi/v1/algoOrder", {"algoId": algo_id}))
        status, got = r["status"], r["trigger"]
    except ApiError:
        match = [o for o in open_algo_orders(sym) if o["algo_id"] == algo_id]
        if not match:
            return False, "MISSING"
        status, got = match[0]["status"], match[0]["trigger"]
    tick = float(rules["tick"])
    want = float(_near(trigger, rules["tick"]))
    ok = status == "NEW" and abs(got - want) <= tick / 2 + 1e-12
    return ok, status


def _cancel_algo(sym, algo_id):
    try:
        _req("DELETE", "/fapi/v1/algoOrder", {"algoId": algo_id})
        return True
    except ApiError as e:
        if e.code in (-2011, -4120):             # unknown / already gone
            return True
        log.warning("cancel of algo %s on %s failed: %s", algo_id, sym, e)
        return False


def cancel_all(sym, force=False):
    """Cancel leftover stop/target orders of a symbol. Refuses while a position is open
    (those orders protect it, possibly for a different strategy) unless force=True."""
    try:
        if not force and abs(_position_amt(sym)) > 0:
            log.warning("cancel_all(%s) skipped: a position is open", sym)
            return False
        _req("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": sym})
        return True
    except ApiError as e:
        log.warning("cancel_all(%s) failed: %s", sym, e)
        return False


def _place_checked(sym, side, trigger, qty, rules, typ="STOP_MARKET", kind="sl"):
    """Place one conditional order and read it back. Returns (algo_id, status)."""
    aid = _algo(sym, _close_side(side), typ, trigger, qty, rules, kind)
    ok, status = _verify_algo(sym, aid, trigger, rules)
    if ok:
        log.info("VERIFIED %s %s algoId=%s trigger=%s qty=%s status=%s",
                 typ, sym, aid, _fmt(_near(trigger, rules["tick"])), _fmt(qty), status)
    elif status in ("TRIGGERED", "FINISHED", "EXPIRED"):
        log.warning("%s %s algoId=%s already %s", typ, sym, aid, status)
    else:
        log.error("VERIFY FAILED %s %s algoId=%s status=%s", typ, sym, aid, status)
        raise ApiError(f"{typ} {sym} placed (algoId {aid}) but read-back says {status}")
    return aid, status


# ---------------------------------------------------------------- stop replacement

def replace_stop(sym, side, desired, qty=None, mark=None, policy=None, orders=None):
    """Bring the resting stop to `desired` (never loosening an existing one).

    Order of operations: place the new stop, read it back, only then cancel the old
    one(s), then confirm exactly one stop is left. The position is never unprotected.
    A -2021 ("would immediately trigger") never closes the position by default: the
    stop is clamped just beyond the mark price instead (policy=clamp).

    Returns dict(status=..., stop=, sl_id=, ...) with status one of
      unchanged | moved | clamped | deferred | closed | failed
    """
    policy = policy or STOP_2021_POLICY
    rules = _rules(sym)
    if rules is None:
        raise Skip(f"{sym} has no USDT perpetual futures market")
    tick = float(rules["tick"])
    if qty is None:
        pos = positions(sym)
        qty = sum(p["qty"] for p in pos if p["side"] == side)
    if not qty:
        raise Skip(f"{sym}: no {side} position to protect")
    qty_d = _floor(qty, rules["step"])
    existing = sl_orders(sym, side, orders)
    cur = existing[0] if existing else None
    desired_r = float(_near(desired, rules["tick"]))
    qty_ok = bool(cur) and abs(cur["qty"] - float(qty_d)) <= float(rules["step"]) / 2

    out = {"status": "unchanged", "requested": desired_r, "clamped": False,
           "stop": cur["trigger"] if cur else None,
           "sl_id": cur["algo_id"] if cur else None, "cancelled": []}

    if cur and not trail.tighter(side, desired_r, cur["trigger"]) and qty_ok:
        _prune(sym, side, existing, keep=cur, out=out)
        return out
    # target: the ladder level, or the existing level if only the size is wrong
    target = desired_r
    if cur and not trail.tighter(side, desired_r, cur["trigger"]):
        target = cur["trigger"]

    trigger, buf, clamped = target, STOP_CLAMP_BUFFER_PCT, False
    for attempt in range(4):
        if mark and not trail.valid_vs_mark(side, trigger, mark):
            if policy == "close":
                return _close_for_2021(sym, side, trigger, mark, out)
            new_t = trail.clamp_to_mark(side, trigger, mark, buf, tick)
            if cur and not trail.tighter(side, new_t, cur["trigger"]):
                out.update(status="deferred", mark=mark)
                log.warning("STOP DEFERRED %s %s: wanted %s but mark %s is through it; "
                            "best legal stop %s is not tighter than resting %s",
                            sym, side, _fmt(_near(target, rules["tick"])), mark,
                            new_t, cur["trigger"])
                return out
            log.warning("STOP CLAMPED %s %s: wanted %s, mark %s -> resting %s",
                        sym, side, _fmt(_near(target, rules["tick"])), mark, new_t)
            trigger, clamped = new_t, True
        try:
            aid, status = _place_checked(sym, side, trigger, qty_d, rules)
            break
        except ApiError as e:
            if e.code == -2021:
                log.warning("-2021 on %s %s stop %s (mark was %s, try %d)",
                            sym, side, trigger, mark, attempt + 1)
                try:
                    mark = mark_price(sym)
                except ApiError:
                    mark = mark or trigger
                buf *= 2
                if policy == "close":
                    return _close_for_2021(sym, side, trigger, mark, out)
                if mark and trail.valid_vs_mark(side, trigger, mark):
                    mark = trigger        # venue disagrees with our mark: assume price is AT the stop
                continue
            raise
    else:
        if cur:
            out.update(status="failed", error="-2021 after 4 attempts")
            log.error("STOP UPDATE FAILED %s %s after 4 attempts; old stop %s stays",
                      sym, side, cur["trigger"])
            return out
        log.error("NO STOP COULD BE PLACED on %s and none rests: closing at market", sym)
        close_position(sym, side)
        out.update(status="closed", error="could not protect position")
        return out

    new = {"algo_id": aid, "trigger": float(_near(trigger, rules["tick"]))}
    out.update(stop=new["trigger"], sl_id=aid, clamped=clamped,
               status="clamped" if clamped else "moved")
    if status in ("TRIGGERED", "FINISHED"):
        out["status"] = "triggered"
        return out
    # cancel the superseded stops, then confirm exactly one is left
    for o in existing:
        if o["algo_id"] != aid and _cancel_algo(sym, o["algo_id"]):
            out["cancelled"].append(o["algo_id"])
    left = [o for o in sl_orders(sym, side) if o["algo_id"] != aid]
    for o in left:                                # a cancel failed or raced: retry once
        if _cancel_algo(sym, o["algo_id"]):
            out["cancelled"].append(o["algo_id"])
    log.info("STOP %s %s %s -> %s (algoId %s, cancelled %s)", out["status"].upper(),
             sym, cur["trigger"] if cur else None, new["trigger"], aid, out["cancelled"])
    return out


def _prune(sym, side, existing, keep, out):
    """Duplicate stops (e.g. two instances raced): keep the tightest, cancel the rest."""
    for o in existing:
        if o["algo_id"] != keep["algo_id"]:
            if _cancel_algo(sym, o["algo_id"]):
                out["cancelled"].append(o["algo_id"])
                log.warning("DUPLICATE STOP removed on %s: algoId=%s trigger=%s",
                            sym, o["algo_id"], o["trigger"])


def _close_for_2021(sym, side, trigger, mark, out):
    log.warning("-2021 policy=close: closing %s %s at market (stop %s, mark %s)",
                sym, side, trigger, mark)
    close_position(sym, side)
    out.update(status="closed")
    return out


def ensure_tp(sym, side, tp_px, qty=None, orders=None):
    """Make sure one take-profit order rests. Returns status string:
    ok | placed | closed (price already through the target) | failed."""
    rules = _rules(sym)
    if rules is None:
        raise Skip(f"{sym} has no USDT perpetual futures market")
    if qty is None:
        qty = sum(p["qty"] for p in positions(sym) if p["side"] == side)
    if not qty:
        return "failed"
    qty_d = _floor(qty, rules["step"])
    have = tp_orders(sym, side, orders)
    if have and abs(have[0]["qty"] - float(qty_d)) <= float(rules["step"]) / 2:
        for extra in have[1:]:
            _cancel_algo(sym, extra["algo_id"])
        return "ok"
    try:
        aid, _ = _place_checked(sym, side, tp_px, qty_d, rules,
                                typ="TAKE_PROFIT_MARKET", kind="tp")
    except ApiError as e:
        if e.code == -2021:
            log.warning("take-profit %s for %s is already through the mark: closing",
                        tp_px, sym)
            close_position(sym, side)
            return "closed"
        log.error("take-profit placement failed on %s: %s", sym, e)
        return "failed"
    for o in have:
        _cancel_algo(sym, o["algo_id"])
    return "placed"


def cancel_targets(sym, side, orders=None):
    """Remove resting take-profit orders (this bot sets no target). Returns count."""
    n = 0
    for o in tp_orders(sym, side, orders):
        if _cancel_algo(sym, o["algo_id"]):
            n += 1
            log.info("TARGET order %s on %s removed (no-target mode)", o["algo_id"], sym)
    return n


def move_stop(sym, side, qty_s, new_stop, old_id=None):
    """Compatibility wrapper. Returns the id of the stop now resting, or None if the
    position was closed (only with STOP_2021_POLICY=close)."""
    res = replace_stop(sym, side, new_stop, qty=float(qty_s))
    if res["status"] == "closed":
        return None
    return res["sl_id"]


# ---------------------------------------------------------------- entry

def _set_leverage(sym):
    """Apply MAX_LEVERAGE (20x first), then LEVERAGE_FALLBACK, until Binance accepts."""
    cands = [MAX_LEVERAGE] + [x for x in LEVERAGE_FALLBACK if x < MAX_LEVERAGE]
    last = None
    for lev in dict.fromkeys(cands):
        try:
            r = _req("POST", "/fapi/v1/leverage", {"symbol": sym, "leverage": lev})
            got = int(r.get("leverage", lev)) if isinstance(r, dict) else lev
            if got != MAX_LEVERAGE:
                log.warning("%s: leverage %dx not available, using %dx", sym, MAX_LEVERAGE, got)
            return got
        except ApiError as e:
            if e.code in (-4028, -2027, -4161):
                log.warning("%s: leverage %dx rejected (%s)", sym, lev, e.code)
                last = e
                continue
            raise
    raise last or ApiError(f"no leverage accepted for {sym}")


def open_trade(sym, side, usd, loss_pct, tp_pct, key=None, price_hint=None, stop_px=None):
    """Combined limit: at most MAX_TOTAL_OPEN open positions across all scanners.
    The count and the order placement run under one global lock, so two scanners
    running at the same time cannot both take the last free slot."""
    with _named_lock("open_slots"):
        n = len({p["symbol"] for p in positions()})
        if n >= MAX_TOTAL_OPEN:
            raise Skip(f"combined max open positions reached ({n}/{MAX_TOTAL_OPEN})")
        return _open_trade_unlocked(sym, side, usd, loss_pct, tp_pct, key=key,
                                    price_hint=price_hint, stop_px=stop_px)


def _find_entry_by_cid(sym, cid):
    """Find an entry order by client id after an unknown outcome. Binance can answer
    -2013 for a moment after a successful order, so retry briefly. If the order is
    still missing, Binance never received it: no trade is opened."""
    for attempt in range(4):
        try:
            return _req("GET", "/fapi/v1/order", {"symbol": sym, "origClientOrderId": cid})
        except ApiError as e:
            if e.code != -2013:
                raise
            if attempt < 3:
                _sleep(1.0 * (attempt + 1))        # waits 1 s, 2 s, 3 s
    raise Skip(f"{sym}: entry order was not received by Binance after a timeout; no trade opened")


def _open_trade_unlocked(sym, side, usd, loss_pct, tp_pct, key=None, price_hint=None, stop_px=None):
    """Market entry, then an exchange-side stop and target. Never leaves a naked position:
    if the stop cannot be placed the position is closed again.
    side is 'long' or 'short'. `key` makes the entry idempotent (same key -> same
    client order id -> the exchange refuses a duplicate). `price_hint` (Spot price in
    futures space) is only used if the venue's own price cannot be read."""
    _guard()
    rules = _rules(sym)
    if rules is None:
        raise Skip(f"{sym} has no USDT perpetual futures market")
    with symbol_lock(sym):
        if abs(_position_amt(sym)) > 0:
            raise Skip("a position is already open on this symbol")
        stale = open_algo_orders(sym)
        if stale:                                  # orders of an earlier, finished trade
            log.warning("%s: %d stale conditional orders found while flat, cancelling",
                        sym, len(stale))
            cancel_all(sym)
        try:
            _req("POST", "/fapi/v1/marginType", {"symbol": sym, "marginType": "ISOLATED"})
        except ApiError as e:
            if e.code != -4046:                    # -4046 = already isolated
                if e.code in (-4047, -4048):
                    log.warning("%s: margin type unchanged (%s)", sym, e)
                else:
                    raise
        lev = _set_leverage(sym)

        try:
            px = float(_req("GET", "/fapi/v1/ticker/price", {"symbol": sym},
                            signed=False)["price"])
        except ApiError as e:
            if not price_hint:
                raise
            log.warning("%s: venue price unavailable (%s), sizing from Spot price", sym, e)
            px = float(price_hint)
        usd = min(float(usd), MARGIN_USD * lev)          # margin is always MARGIN_USD: 200 USDT at 20x
        qty = _floor(usd / px, rules["step"])
        if qty < Decimal(rules["min_qty"]) or qty * Decimal(str(px)) < Decimal(rules["min_notional"]):
            raise Skip(f"{usd} USD is below the minimum order size for {sym}")

        t0 = int(time.time() * 1000) - 2000
        entry_side = "BUY" if side == "long" else "SELL"
        cid = _cid("e", key if key is not None else uuid.uuid4().hex)
        order = {"symbol": sym, "side": entry_side, "type": "MARKET",
                 "quantity": _fmt(qty), "newOrderRespType": "RESULT",
                 "newClientOrderId": cid}
        try:
            o = _req("POST", "/fapi/v1/order", order)
        except ApiError as e:
            if not e.unknown and e.code != -4116:        # -4116 duplicate client id
                raise
            log.warning("%s entry outcome unknown/duplicate (%s): checking by client id", sym, e)
            o = _find_entry_by_cid(sym, cid)
        # The POST answer (newOrderRespType=RESULT) already carries status, executedQty and
        # avgPrice, so use it first. Binance can answer -2013 ("Order does not exist") for a
        # moment after a successful order, so that lookup is tolerated, never fatal: once the
        # entry is accepted, a stop MUST be placed, or the position is left unprotected.
        q = o if o.get("status") == "FILLED" else {}
        for _ in range(5):
            if q.get("status") == "FILLED":
                break
            try:
                q = _req("GET", "/fapi/v1/order", {"symbol": sym, "orderId": o["orderId"]})
            except ApiError as e:
                if e.code != -2013:
                    raise
                log.warning("%s: order %s not indexed yet (-2013), retrying", sym, o["orderId"])
                q = {}
            if q.get("status") == "FILLED":
                break
            _sleep(0.5)
        filled = Decimal(str(q.get("executedQty", "0") or "0"))
        entry = float(q.get("avgPrice", 0) or 0)
        if filled <= 0 or entry <= 0:                   # fall back to the position itself
            pos = []
            for attempt in range(5):                    # the position can also lag behind
                pos = [p for p in positions(sym) if p["side"] == side]
                if pos:
                    break
                _sleep(1.0 * (attempt + 1))
            if not pos:
                raise ApiError(f"entry order {o['orderId']} not filled: {q}")
            filled, entry = Decimal(str(pos[0]["qty"])), pos[0]["entry"]
            log.warning("%s entry read from position: qty=%s entry=%s", sym, filled, entry)

        if side == "long":
            stop, tp = entry * (1 - loss_pct), entry * (1 + tp_pct)
            if stop_px and stop_px < entry:            # initial stop = breakout candle low,
                stop = max(float(stop_px), stop)       # never looser than the max-loss stop
        else:
            stop, tp = entry * (1 + loss_pct), entry * (1 - tp_pct)
            if stop_px and stop_px > entry:            # initial stop = breakdown candle high
                stop = min(float(stop_px), stop)
        sl_id = None
        for attempt in range(3):
            try:
                sl_id, _ = _place_checked(sym, side, stop, filled, rules)
                break
            except Exception as e:                      # noqa: BLE001
                log.error("%s initial stop attempt %d failed: %s", sym, attempt + 1, e)
                if isinstance(e, ApiError) and e.code == -2021:
                    break                               # price is already through it
                _sleep(0.5 * (attempt + 1))
        if sl_id is None:                               # never leave an unprotected position
            close_position(sym, side)
            raise Skip(f"stop order failed, position closed again ({sym})")
        tp_id = None
        if USE_TARGET:
            try:
                tp_id, _ = _place_checked(sym, side, tp, filled, rules,
                                          typ="TAKE_PROFIT_MARKET", kind="tp")
            except Exception as e:                      # noqa: BLE001
                log.warning("%s take-profit not placed (%s)", sym, e)
        liq = None
        try:
            pos = [p for p in positions(sym) if p["side"] == side]
            liq = pos[0]["liq"] if pos else None
        except ApiError:
            pass
        beyond = bool(liq) and ((side == "long" and stop < liq) or (side == "short" and stop > liq))
        log.info("OPENED %s %s qty=%s entry=%s stop=%s tp=%s lev=%dx liq=%s",
                 sym, side, _fmt(filled), entry, stop, tp, lev, liq)
        return {"entry": entry, "qty": float(filled), "qty_s": _fmt(filled),
                "stop": stop, "tp": tp, "sl_id": sl_id, "tp_id": tp_id, "t0": t0,
                "lev": lev, "liq": liq, "stop_beyond_liq": beyond,
                "usd": float(filled) * entry, "margin": float(filled) * entry / lev}


# ---------------------------------------------------------------- recovery
# A position can exist on the exchange without a record in the bot's state: the entry order
# filled, but the call then raised before the trade was saved. These helpers find such
# positions so the scanner can adopt them (with their stop) or close them.

def exchange_position(sym, side):
    """The open position on sym for this side, or None."""
    for p in positions(sym):
        if p["side"] == side:
            return p
    return None


def untracked_positions(side, tracked):
    """Open positions for this side whose symbol is not in `tracked` (a set of symbols)."""
    return [p for p in positions() if p["side"] == side and p["symbol"] not in tracked]


def recover_position(sym, side, tp_pct, loss_pct):
    """Find a position the bot has no record of and return it in the same shape as open_trade().
      - no position on this side            -> None (nothing to recover)
      - position with a stop order on exchange -> returned, to be tracked
      - position without a stop order        -> closed again (never keep a naked position) -> None
    loss_pct is kept for symmetry with open_trade(); the exchange stop decides the risk."""
    pos = exchange_position(sym, side)
    if pos is None:
        return None
    sls = sl_orders(sym, side)
    if not sls:
        log.error("%s: %s position with no stop order found, closing it", sym, side)
        close_position(sym, side)
        return None
    entry, qty = pos["entry"], pos["qty"]
    stop = sls[0]["trigger"]
    tp = entry * (1 + tp_pct) if side == "long" else entry * (1 - tp_pct)
    lev = pos.get("lev") or 0
    usd = qty * entry
    liq = pos.get("liq")
    beyond = bool(liq) and ((side == "long" and stop < liq) or (side == "short" and stop > liq))
    log.warning("RECOVERED %s %s qty=%s entry=%s stop=%s (no state record)", sym, side, qty, entry, stop)
    return {"entry": entry, "qty": qty, "qty_s": _fmt(Decimal(str(qty))), "stop": stop, "tp": tp,
            "sl_id": sls[0]["algo_id"], "tp_id": None, "t0": None, "lev": lev, "liq": liq,
            "stop_beyond_liq": beyond, "usd": usd, "margin": (usd / lev) if lev else None,
            "recovered": True}


# ---------------------------------------------------------------- closing

def _market_close(sym, side):
    """Reduce-only market close of what is really open. Only touches a position that
    is on the expected `side`. Returns the quantity closed (0 if flat)."""
    pos = [p for p in positions(sym)]
    if not pos:
        return 0.0
    if pos[0]["side"] != side:
        log.warning("close %s %s skipped: the open position is %s", sym, side, pos[0]["side"])
        return 0.0
    amt = Decimal(str(pos[0]["qty"]))
    try:
        _req("POST", "/fapi/v1/order", {
            "symbol": sym, "side": _close_side(side), "type": "MARKET",
            "quantity": _fmt(amt), "reduceOnly": "true",
            "newClientOrderId": _cid("c")})
    except ApiError as e:
        if e.code == -2022:                       # ReduceOnly rejected: already flat
            return 0.0
        raise
    log.info("CLOSED %s %s at market, qty=%s", sym, side, _fmt(amt))
    return float(amt)


def close_position(sym, side):
    """Market-close what is left of the position, then remove the leftover orders."""
    last = None
    for attempt in range(3):
        try:
            _market_close(sym, side)
            break
        except ApiError as e:
            last = e
            log.error("close %s attempt %d failed: %s", sym, attempt + 1, e)
            _sleep(0.5 * (attempt + 1))
    else:
        raise last
    cancel_all(sym)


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


def realized_exit_retry(sym, side, since_ms, entry, qty, fallback_px=None, tries=4):
    """Exit price and net PnL of a closed trade, as (px, pnl, estimated).

    Fills can appear on the exchange a moment after the position closes, so the fill
    lookup is retried. If no fills are found, the exit is estimated from fallback_px
    (the last stop) and estimated=True is returned, so the caller can mark it as such."""
    for attempt in range(tries):
        try:
            px, pnl = realized_exit(sym, side, since_ms)
        except Exception as e:                       # noqa: BLE001
            log.warning("%s realized_exit try %d failed: %s", sym, attempt + 1, e)
            px, pnl = None, 0.0
        if px:
            return px, pnl, False
        _sleep(1.5 * (attempt + 1))
    est_px = float(fallback_px or entry)
    direction = 1 if side == "long" else -1
    est_pnl = direction * (est_px - float(entry)) * float(qty)
    log.warning("%s no fills found after %d tries: exit estimated at %s", sym, tries, est_px)
    return est_px, est_pnl, True
