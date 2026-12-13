"""Binance SPOT market data (public, read-only). Used for ALL market data:
current prices, 5m/15m/1h/1m klines, the 24h ticker (scanning) and the BTC filter.

Why Spot: the Futures price API (fapi.binance.com) answers HTTP 451 from GitHub-hosted
runners (US IPs). The Spot "market data only" host data-api.binance.vision does not.

Behaviour
  * Several Spot hosts with automatic failover. A host that answers 451/403/418 is
    put on a cool-down and the next one is tried.
  * 429 / 5xx / timeouts are retried with back-off.
  * HTTP 400 "Invalid symbol" is NOT retried and becomes NoSpotPair.
  * Futures symbols are mapped to their Spot pair. Futures contracts such as
    1000PEPEUSDT trade 1000 spot units, so Spot prices are multiplied by 1000 and the
    callers keep working in *futures price space*.
  * A Futures-only symbol (for example UBUSDT or TRADOORUSDT) has no Spot pair:
    NoSpotPair is raised and every caller handles it explicitly (never a crash).
"""
import hashlib
import json
import logging
import os
import threading
import time
from decimal import Decimal

import requests
from requests.adapters import HTTPAdapter

log = logging.getLogger("spot")

DEFAULT_BASES = [
    "https://data-api.binance.vision",   # market-data-only host, not geo-blocked
    "https://api.binance.com",
    "https://api-gcp.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
]

# Futures contracts that quote N units of the coin. Longest prefix first.
MULT_PREFIXES = (("1000000", 1_000_000), ("1M", 1_000_000),
                 ("10000", 10_000), ("1000", 1_000))

SET_TTL = 600          # seconds the Spot symbol list is cached


class SpotUnavailable(Exception):
    """No Spot host could answer (network, 451 on every host, repeated 5xx...)."""


class NoSpotPair(Exception):
    """The symbol has no Spot trading pair (Futures-only listing, or delisted)."""

    def __init__(self, symbol, reason="no Spot trading pair"):
        super().__init__(f"{symbol}: {reason}")
        self.symbol = symbol
        self.reason = reason


class SpotRequestError(Exception):
    """HTTP 4xx that is our fault (bad interval, bad limit...). Never retried."""


class Resolved:
    __slots__ = ("spot", "mult")

    def __init__(self, spot, mult):
        self.spot, self.mult = spot, mult

    def __repr__(self):
        return f"Resolved({self.spot!r}, x{self.mult})"


class SpotClient:
    def __init__(self, bases=None, session=None, sleep=time.sleep, clock=time.time,
                 attempts_per_base=3):
        env = os.environ.get("SPOT_BASE_URLS", "").strip()
        if bases is None and env:
            bases = [b.strip().rstrip("/") for b in env.split(",") if b.strip()]
        self.bases = [b.rstrip("/") for b in (bases or DEFAULT_BASES)]
        # One requests.Session per thread (connection pooling without sharing a session
        # across threads). An injected session (tests) is used as-is.
        self._injected = session
        self._tl = threading.local()
        self.sleep, self.clock = sleep, clock
        self.attempts = attempts_per_base
        self._dead = {}                     # base -> cool-down end (epoch s)
        self._lock = threading.Lock()
        self.stats = {"ok": 0, "retry": 0, "failover": 0, "fail": 0, "bad_symbol": 0}

    def _bump(self, k):
        with self._lock:
            self.stats[k] = self.stats.get(k, 0) + 1

    def _live_bases(self):
        now = self.clock()
        with self._lock:
            live = [b for b in self.bases if self._dead.get(b, 0) <= now]
        return live or list(self.bases)      # all cooling down: try them anyway

    @property
    def session(self):
        if self._injected is not None:
            return self._injected
        s = getattr(self._tl, "s", None)
        if s is None:
            s = requests.Session()
            s.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=16))
            self._tl.s = s
        return s

    @session.setter
    def session(self, value):
        self._injected = value

    def _quarantine(self, base, secs, why):
        with self._lock:
            self._dead[base] = self.clock() + secs
        log.warning("spot host %s on cool-down for %ds (%s)", base, secs, why)

    def get(self, path, params=None, timeout=(3.05, 10)):
        errors = []
        sym = (params or {}).get("symbol")
        for base in self._live_bases():
            for attempt in range(self.attempts):
                try:
                    r = self.session.get(base + path, params=params, timeout=timeout)
                except (requests.ConnectionError, requests.Timeout) as e:
                    errors.append(f"{base}: {type(e).__name__}")
                    self._bump("retry")
                    self.sleep(0.3 * 2 ** attempt)
                    continue
                sc = r.status_code
                if sc == 200:
                    try:
                        data = r.json()
                    except ValueError:
                        errors.append(f"{base}: non-JSON 200")
                        self._bump("retry")
                        self.sleep(0.3 * 2 ** attempt)
                        continue
                    self._bump("ok")
                    return data
                if sc in (451, 403):
                    errors.append(f"{base}: HTTP {sc}")
                    self._quarantine(base, 600, f"HTTP {sc} geo/WAF block")
                    self._bump("failover")
                    break
                if sc == 400:
                    code, msg = _err(r)
                    if code == -1121 or "nvalid symbol" in msg:
                        self._bump("bad_symbol")
                        raise NoSpotPair(sym or "?", f"HTTP 400 {msg}")
                    raise SpotRequestError(f"{path} {params} -> HTTP 400 {code} {msg}")
                if sc in (418, 429):
                    wait = min(_retry_after(r, 2.0), 15.0)
                    errors.append(f"{base}: HTTP {sc}")
                    self._bump("retry")
                    if sc == 418:
                        self._quarantine(base, max(wait, 120), "HTTP 418 IP banned")
                        self._bump("failover")
                        break
                    log.warning("spot rate limit (429) on %s, sleeping %.1fs", base, wait)
                    self.sleep(wait)
                    continue
                if sc >= 500:
                    errors.append(f"{base}: HTTP {sc}")
                    self._bump("retry")
                    self.sleep(0.3 * 2 ** attempt)
                    continue
                errors.append(f"{base}: HTTP {sc}")
                break
        self._bump("fail")
        raise SpotUnavailable(f"{path} {params or ''}: " + "; ".join(errors[-6:]))


def _err(r):
    try:
        d = r.json()
        return d.get("code"), str(d.get("msg", ""))
    except Exception:
        return None, (getattr(r, "text", "") or "")[:120]


def _retry_after(r, default):
    try:
        return float(r.headers.get("Retry-After", default))
    except (TypeError, ValueError, AttributeError):
        return default


_client = SpotClient()


def client():
    return _client


def set_client(c):
    """Tests inject a fake client here."""
    global _client
    _client = c
    _cache.clear()
    return c


def stats():
    return dict(_client.stats)


# ---------------------------------------------------------------- symbol set / mapping

_cache = {}
_clock = threading.Lock()


def _spot_prices(max_age=SET_TTL):
    """{symbol: price} for every Spot symbol that has a price (one cheap call)."""
    with _clock:
        hit = _cache.get("prices")
        if hit and time.time() - hit[0] <= max_age:
            return hit[1]
    rows = _client.get("/api/v3/ticker/price")
    out = {}
    for x in rows:
        try:
            out[x["symbol"]] = float(x["price"])
        except (KeyError, TypeError, ValueError):
            continue
    if not out:
        raise SpotUnavailable("/api/v3/ticker/price returned no symbols")
    with _clock:
        _cache["prices"] = (time.time(), out)
        _cache.pop("resolve", None)
    return out


def spot_set():
    return _spot_prices()


def resolve(symbol):
    """Futures or Spot symbol -> Resolved(spot_symbol, multiplier). Raises NoSpotPair."""
    sym = symbol.upper()
    s = _spot_prices()
    if sym in s:
        return Resolved(sym, 1)
    for prefix, m in MULT_PREFIXES:
        if sym.startswith(prefix):
            base = sym[len(prefix):]
            if base in s:
                return Resolved(base, m)
    raise NoSpotPair(sym, "no matching Spot trading pair (Futures-only symbol?)")


def has_spot(symbol):
    try:
        resolve(symbol)
        return True
    except NoSpotPair:
        return False


def futures_symbol_for_spot(spot_symbol, futures_set):
    """Spot symbol -> the Futures symbol that trades the same coin, or None."""
    if spot_symbol in futures_set:
        return spot_symbol
    for prefix, _ in MULT_PREFIXES:
        cand = prefix + spot_symbol
        if cand in futures_set:
            return cand
    return None


# ---------------------------------------------------------------- klines / prices

def _scale(rows, mult):
    if mult == 1:
        return rows
    m = Decimal(mult)
    out = []
    for c in rows:
        c = list(c)
        for i in (1, 2, 3, 4):
            c[i] = format(Decimal(str(c[i])) * m, "f")
        out.append(c)
    return out


# Short-lived disk cache so the four scanners in one workflow run share downloads
# (the 24h ticker and the same candles). Off unless SPOT_CACHE_TTL > 0.
CACHE_DIR = os.environ.get("SPOT_CACHE_DIR", ".cache")
CACHE_TTL = float(os.environ.get("SPOT_CACHE_TTL", "0") or 0)
CACHEABLE_INTERVALS = {"5m", "15m", "1h"}     # never 1m: the stop manager needs fresh 1m


def _cache_path(key):
    return os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".json")


def _cache_get(key):
    if CACHE_TTL <= 0:
        return None
    try:
        with open(_cache_path(key)) as f:
            d = json.load(f)
        if time.time() - d["t"] <= CACHE_TTL:
            return d["v"]
    except Exception:
        pass
    return None


def _cache_put(key, value):
    if CACHE_TTL <= 0:
        return
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _cache_path(key)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w") as f:
            json.dump({"t": time.time(), "v": value}, f)
        os.replace(tmp, path)            # atomic: other processes never read half a file
    except Exception:
        pass


def klines(symbol, interval, limit=500, start_ms=None, end_ms=None):
    """Spot klines in Futures price space. Includes the still-running candle.
    Raises NoSpotPair (no Spot pair) or SpotUnavailable (cannot reach Spot)."""
    r = resolve(symbol)
    params = {"symbol": r.spot, "interval": interval, "limit": limit}
    if start_ms is not None:
        params["startTime"] = int(start_ms)
    if end_ms is not None:
        params["endTime"] = int(end_ms)
    cacheable = interval in CACHEABLE_INTERVALS and start_ms is None and end_ms is None
    key = f"klines|{r.spot}|{interval}|{limit}"
    rows = _cache_get(key) if cacheable else None
    if rows is None:
        try:
            rows = _client.get("/api/v3/klines", params)
        except NoSpotPair:
            raise NoSpotPair(symbol, f"Spot rejected {r.spot} (HTTP 400)")
        if not isinstance(rows, list):
            raise SpotUnavailable(f"klines {r.spot}: unexpected reply {str(rows)[:80]}")
        if cacheable:
            _cache_put(key, rows)        # cache the raw JSON; scaling is done below
    return _scale(rows, r.mult)


def closed_klines(symbol, interval, limit, now_ms=None):
    """Finished candles only (same contract the scanners always used)."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    return [c for c in klines(symbol, interval, limit) if c[6] < now_ms]


def last_price(symbol):
    r = resolve(symbol)
    d = _client.get("/api/v3/ticker/price", {"symbol": r.spot})
    return float(d["price"]) * r.mult


def prices(symbols, max_age=0):
    """{futures_or_spot_symbol: price} for the symbols that have a Spot pair.
    One request for all of them. Symbols without a Spot pair are simply absent."""
    table = _spot_prices(max_age)
    out = {}
    for s in symbols:
        try:
            r = resolve(s)
        except NoSpotPair:
            continue
        if r.spot in table:
            out[s] = table[r.spot] * r.mult
    return out


def ticker_24h():
    rows = _cache_get("ticker24h")
    if rows is None:
        rows = _client.get("/api/v3/ticker/24hr", timeout=(3.05, 20))
        if not isinstance(rows, list):
            raise SpotUnavailable("24h ticker: unexpected reply")
        _cache_put("ticker24h", rows)
    return rows
