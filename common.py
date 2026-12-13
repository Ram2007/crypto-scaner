"""Shared market data, indicators, atomic state and the cross-strategy trade registry.

ALL market data comes from the Binance SPOT API (data-api.binance.vision first).
fapi.binance.com is never touched here — only futures_exec.py does that, and only
for signed execution calls.

Every network read is cached on disk (in STATE_DIR) so the four parallel strategy
processes share one download per TTL window — this is what took the scan from
~3 minutes down to ~10 seconds.
"""
import fcntl
import json
import os
import tempfile
import threading
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ---------------------------------------------------------------- hosts
SPOT_HOSTS = [
    "https://data-api.binance.vision",   # market-data mirror, survives US IPs
    "https://api.binance.com",
    "https://api.binance.us",
]

SESSION = requests.Session()
SESSION.mount("https://", HTTPAdapter(
    pool_connections=16, pool_maxsize=128,
    max_retries=Retry(total=1, backoff_factor=0.2,
                      allowed_methods=["GET"],
                      status_forcelist=[429, 500, 502, 503, 504])))

STATE_DIR = os.environ.get("STATE_DIR", ".")
os.makedirs(STATE_DIR, exist_ok=True)


# ---------------------------------------------------------------- disk cache
def _cache_path(key):
    return os.path.join(STATE_DIR, f".cache_{key}.json")


def _cache_get(key, ttl):
    p = _cache_path(key)
    try:
        if time.time() - os.path.getmtime(p) > ttl:
            return None
        with open(p) as f:
            return json.load(f)
    except Exception:
        return None


def _cache_set(key, data):
    p = _cache_path(key)
    tmp = f"{p}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, p)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass


# ---------------------------------------------------------------- host pick
def _probe(host):
    try:
        r = SESSION.get(host + "/api/v3/ping", timeout=(4, 8))
        return r.status_code == 200
    except Exception:
        return False


def _pick_base():
    cached = _cache_get("base_host", 3600)
    if cached in SPOT_HOSTS and _probe(cached):
        return cached
    for h in SPOT_HOSTS:
        if _probe(h):
            _cache_set("base_host", h)
            return h
    return None


BASE = _pick_base()
if BASE is None:
    raise SystemExit("No reachable Binance spot market-data host")


# ---------------------------------------------------------------- symbols
_SYMS, _SYMS_TS = None, 0.0
_BAD = set()
_SYM_LOCK = threading.Lock()


def spot_symbols(force=False):
    global _SYMS, _SYMS_TS
    with _SYM_LOCK:
        if _SYMS is not None and not force and time.time() - _SYMS_TS < 3600:
            return _SYMS
        if not force:
            cached = _cache_get("spot_symbols", 3600)
            if cached:
                _SYMS = set(cached)
                _SYMS_TS = time.time()
                return _SYMS
        r = SESSION.get(BASE + "/api/v3/exchangeInfo", timeout=(5, 40))
        r.raise_for_status()
        _SYMS = {s["symbol"] for s in r.json()["symbols"]
                 if s.get("status") == "TRADING"}
        _SYMS_TS = time.time()
        _cache_set("spot_symbols", sorted(_SYMS))
        return _SYMS


def has_spot(sym):
    return sym in spot_symbols() and sym not in _BAD


def klines(sym, interval, limit, ttl=60):
    if not has_spot(sym):
        return None
    key = f"k_{sym}_{interval}_{limit}"
    cached = _cache_get(key, ttl)
    if cached is not None:
        return cached
    try:
        r = SESSION.get(BASE + "/api/v3/klines",
                        params={"symbol": sym, "interval": interval, "limit": limit},
                        timeout=(3, 8))
        if r.status_code == 400:
            _BAD.add(sym)
            return None
        r.raise_for_status()
        now = int(time.time() * 1000)
        result = [c for c in r.json() if c[6] < now]
        _cache_set(key, result)
        return result
    except Exception:
        return None


def price(sym):
    try:
        r = SESSION.get(BASE + "/api/v3/ticker/price",
                        params={"symbol": sym}, timeout=(3, 8))
        if r.status_code == 400:
            _BAD.add(sym)
            return None
        r.raise_for_status()
        return float(r.json()["price"])
    except Exception:
        return None


def tickers24(ttl=30):
    cached = _cache_get("tickers24", ttl)
    if cached is not None:
        return cached
    r = SESSION.get(BASE + "/api/v3/ticker/24hr", timeout=(8, 30))
    r.raise_for_status()
    data = r.json()
    _cache_set("tickers24", data)
    return data


# ---------------------------------------------------------------- indicators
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


def obv_series(k):
    out = [0.0]
    for i in range(1, len(k)):
        c, pc, v = float(k[i][4]), float(k[i - 1][4]), float(k[i][5])
        out.append(out[-1] + (v if c > pc else -v if c < pc else 0.0))
    return out


def p(x):
    return format(x, ".10f").rstrip("0").rstrip(".")


# ---------------------------------------------------------------- state helpers
STRATEGIES = ["gainers_gh", "gainers_short", "rev_long", "rev_short"]
ALL_STATES = [os.path.join(STATE_DIR, f"state_{s}.json") for s in STRATEGIES]
REG_PATH = os.path.join(STATE_DIR, "registry.json")
LOCK_PATH = os.path.join(STATE_DIR, ".registry.lock")
MAX_OPEN_TOTAL = int(os.environ.get("MAX_OPEN_TOTAL", "4"))
RESERVE_TTL = 180


def atomic_write_json(path, obj):
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


class _Lock:
    def __enter__(self):
        self.f = open(LOCK_PATH, "a+")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _reconcile(reg):
    live = {}
    for path in ALL_STATES:
        st = load_json(path, {})
        for sym in st.get("active", {}):
            live[sym] = os.path.basename(path)
    now = time.time()
    pending = {k: v for k, v in reg.get("pending", {}).items()
               if now - v < RESERVE_TTL and k not in live}
    reg["open"] = live
    reg["pending"] = pending
    return reg


def count_open():
    with _Lock():
        reg = _reconcile(load_json(REG_PATH, {}))
        atomic_write_json(REG_PATH, reg)
        return len(reg["open"]) + len(reg["pending"])


def reserve_slot(sym):
    with _Lock():
        reg = _reconcile(load_json(REG_PATH, {}))
        total = len(reg["open"]) + len(reg["pending"])
        ok = sym not in reg["open"] and sym not in reg["pending"] and total < MAX_OPEN_TOTAL
        if ok:
            reg["pending"][sym] = time.time()
        atomic_write_json(REG_PATH, reg)
        return ok


def commit_slot(sym):
    with _Lock():
        reg = _reconcile(load_json(REG_PATH, {}))
        reg["pending"].pop(sym, None)
        atomic_write_json(REG_PATH, reg)


def release_slot(sym):
    with _Lock():
        reg = load_json(REG_PATH, {})
        reg.get("pending", {}).pop(sym, None)
        reg.get("open", {}).pop(sym, None)
        atomic_write_json(REG_PATH, reg)


# ---------------------------------------------------------------- telegram
class Telegram:
    def __init__(self, tag=""):
        self.token = os.environ.get("TELEGRAM_TOKEN", "")
        self.chat = os.environ.get("TELEGRAM_CHAT_ID", "")
        self.tag = tag

    def send(self, text):
        if not (self.token and self.chat):
            return
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                data={"chat_id": self.chat, "text": (self.tag + text)[:4000]},
                timeout=10)
            print("Telegram:", r.status_code, flush=True)
        except Exception as e:
            print("Telegram error:", e, flush=True)