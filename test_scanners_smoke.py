"""Runs the two real scanner scripts end to end against fake Spot + fake Futures."""
import json
import math
import runpy
import shutil
import time
import os

import pytest
import requests

import futures_exec as fx
import market_data as md
from fakes import candle

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = {"gainers_gh.py": ("long", "state.json", 12.0), "gainers_short.py": ("short", "state_short.json", -12.0),
}


def series(side, n, step_ms, base, f_close, vol=100.0):
    now = int(time.time() * 1000)
    last_open = now // step_ms * step_ms - step_ms        # last fully closed candle
    rows = []
    for i in range(n):
        o = last_open - (n - 1 - i) * step_ms
        c = f_close(i)
        pc = f_close(i - 1) if i else c
        rows.append(candle(o, pc, max(pc, c) * 1.0005, min(pc, c) * 0.9995, c, step_ms, vol))
    return rows


def build_signal(w, side, sym="AAAUSDT", price=100.0):
    sgn = 1 if side == "long" else -1
    w.spot.add(sym, price)
    # 15m: 120 flat-ish candles, last closes beyond the 50-candle extreme
    def c15(i):
        return price - sgn * (0.5 if i < 119 else -6.0) + 0.3 * math.sin(i)
    # (long: ~99.5 range then 106; short: ~100.5 range then 94)
    w.spot.set_candles(sym, "15m", series(side, 120, 900_000, price, lambda i: c15(i)))
    # 1h: oscillation (two swing highs/lows well inside the breakout)
    pat = [0, 1, 3, 1, 0, 0]                      # a spike every 6 bars = confirmed swing points
    h1 = series(side, 100, 3_600_000, price, lambda i: price)
    for i, r in enumerate(h1):
        r[2] = str(price + pat[i % 6]) if sgn > 0 else str(price)
        r[3] = str(price - pat[i % 6]) if sgn < 0 else str(price)
    w.spot.set_candles(sym, "1h", h1)
    # 5m: steady trend with small pullbacks in the signal direction
    def c5(i):
        return price + sgn * (0.05 * i + 0.4 * math.sin(i / 1.3))
    w.spot.set_candles(sym, "5m", series(side, 150, 300_000, price, c5))
    btc = [candle(int(time.time() * 1000) // 3600000 * 3600000 - (8 - i) * 3600000, 100000, 100100, 99900, 100000, 3_600_000)
           for i in range(8)]
    w.spot.symbols["BTCUSDT"] = 100000.0
    w.spot.set_candles("BTCUSDT", "1h", btc)


def universe(w, sym, chg):
    t = [{"symbol": "BTCUSDT", "priceChangePercent": "0.1", "quoteVolume": "3000000000"},
         {"symbol": sym, "priceChangePercent": str(chg), "quoteVolume": "9000000"}]
    t += [{"symbol": f"C{i}USDT", "priceChangePercent": "0.5", "quoteVolume": "2000000"} for i in range(80)]
    w.spot.tickers = t


@pytest.fixture
def run(world, monkeypatch, tmp_path):
    monkeypatch.setenv("MAX_STOP_PCT", "10")   # these tests exercise trade mechanics; the 3% rule has its own test
    monkeypatch.setenv("TRADING", "1")
    monkeypatch.setenv("BINANCE_API_KEY", "k")
    monkeypatch.setenv("BINANCE_API_SECRET", "s")
    monkeypatch.setattr(requests, "post", lambda *a, **k: type("R", (), {"status_code": 200, "text": "ok"})())
    # nothing may ever touch the Futures *price* API from a scanner: make that loud
    real_get = requests.Session.get
    def guard(self, url, *a, **k):
        assert "fapi.binance.com" not in url, url
        return real_get(self, url, *a, **k)
    monkeypatch.setattr(requests.Session, "get", guard)
    import stop_manager as sm
    monkeypatch.setattr(sm, "manager_alive", lambda: True)       # manager running: no fallback pass
    for f in ("state.json", "state_short.json"):
        (tmp_path / f).write_text(json.dumps({"active": {}, "alerted": [], "history": []}))

    def go(script):
        shutil.copy(os.path.join(ROOT, script), tmp_path / script)
        with pytest.raises(SystemExit) as e:
            runpy.run_path(str(tmp_path / script), run_name="__main__")
        return e.value.code
    def go_ok(script):
        shutil.copy(os.path.join(ROOT, script), tmp_path / script)
        try:
            runpy.run_path(str(tmp_path / script), run_name="__main__")
            return 0
        except SystemExit as e:
            return e.code
    world.go = go_ok
    world.tmp = tmp_path
    return world


@pytest.mark.parametrize("script", list(SCRIPTS))
def test_scanner_uses_spot_only_and_opens_trade_on_signal(run, script):
    side, state, chg = SCRIPTS[script]
    w = run
    w.fut.add_symbol("AAAUSDT", 100.0)
    build_signal(w, side)
    universe(w, "AAAUSDT", chg)
    rc = w.go(script)
    st = json.load(open(w.tmp / state))
    assert rc == 0
    assert "AAAUSDT" in st["active"], st.get("funnel")
    t = st["active"]["AAAUSDT"]
    assert t["live"]["lev"] >= 1 and t["ref_entry"] > 0
    assert abs(w.fut.amt("AAAUSDT")) == pytest.approx(2.0)
    assert len(w.fut.open_sl("AAAUSDT")) == 1 and not w.fut.open_tp("AAAUSDT")
    # entry orders are idempotent: same signal again does not trade twice
    assert w.go(script) == 0
    assert w.fut.count("POST", "/fapi/v1/order") == 1


def test_spot_down_fails_loudly_with_exit_code_2(run):
    w = run
    universe(w, "AAAUSDT", 12.0)
    w.spot.down = True
    assert w.go("gainers_gh.py") == 2


def test_futures_only_active_trade_does_not_crash_scanner(run):
    w = run
    w.fut.add_symbol("UBUSDT", 0.08, tick="0.000001", step="1")
    w.fut.open_position("UBUSDT", "short", 2560, 0.08, sl=0.084, tp=0.004)
    build_signal(w, "short")
    universe(w, "ZZZUSDT", 20.0)   # outside every 0-15% window, so ZZZ is never screened
    opened = int(time.time() * 1000) - 600000
    (w.tmp / "state_short.json").write_text(json.dumps({"active": {"UBUSDT": {
        "entry": 0.08, "stop": 0.084, "level": 0.084, "tp_px": 0.004, "qty": 2560, "last": 0,
        "opened": opened, "side": "short", "step": 0,
        "live": {"entry": 0.08, "qty": 2560, "qty_s": "2560", "sl_id": 1, "t0": opened}}},
        "alerted": [], "history": []}))
    assert w.go("gainers_short.py") == 0
    assert "UBUSDT" in json.load(open(w.tmp / "state_short.json"))["active"]
    # no 400s were requested from Spot for a symbol that has no Spot pair
    assert not [c for c in w.spot.calls if c[0] == "/api/v3/klines" and c[1].get("symbol") == "UBUSDT"]


def test_closed_position_is_recorded_from_manager_event(run):
    w = run
    w.fut.add_symbol("AAAUSDT", 100.0)
    build_signal(w, "long")
    universe(w, "ZZZUSDT", 20.0)   # outside every 0-15% window, so ZZZ is never screened
    opened = 1234567
    (w.tmp / "state.json").write_text(json.dumps({"active": {"AAAUSDT": {
        "entry": 100.0, "stop": 95.0, "level": 99.0, "tp_px": 200.0, "qty": 2.0, "last": 0,
        "opened": opened, "step": 0, "live": {"entry": 100.0, "qty": 2.0, "qty_s": "2", "t0": opened}}},
        "alerted": [], "history": []}))
    (w.tmp / "manager_state.json").write_text(json.dumps({"trades": {}, "closed": {
        f"AAAUSDT|{opened}": {"sym": "AAAUSDT", "msg": "TRAILING STOP HIT", "entry": 100.0, "exit": 105.0,
                               "pct": 5.0, "pnl": 9.5, "closed": 99, "notified": True}}}))
    assert w.go("gainers_gh.py") == 0
    st = json.load(open(w.tmp / "state.json"))
    assert st["active"] == {} and st["history"][-1]["msg"] == "TRAILING STOP HIT"


@pytest.mark.parametrize("vol,expected", [(5_900_000, False), (6_000_000, True), (150_000_000, True), (151_000_000, False)])
def test_volume_filter_is_0_2_to_5_percent_of_btc(run, vol, expected):
    w = run
    w.fut.add_symbol("AAAUSDT", 100.0)
    build_signal(w, "long")
    universe(w, "AAAUSDT", 12.0)
    w.spot.tickers[1]["quoteVolume"] = str(vol)            # BTC 24h volume is 3,000,000,000
    assert w.go("gainers_gh.py") == 0
    assert ("AAAUSDT" in json.load(open(w.tmp / "state.json"))["active"]) is expected


def test_scanner_has_no_time_limit(run):
    src = open(os.path.join(ROOT, "gainers_gh.py")).read()
    assert "SCAN_BUDGET = 0" in src and "ORDER_BUDGET = 0" in src


@pytest.mark.parametrize("script,chg,expected", [
    ("gainers_gh.py", 14.9, True), ("gainers_gh.py", 15.0, False), ("gainers_gh.py", 40.0, False),
    ("gainers_short.py", -14.9, True), ("gainers_short.py", -15.0, False), ("gainers_short.py", -40.0, False),
    ])
def test_no_long_at_15pct_up_and_no_short_at_15pct_down(run, script, chg, expected):
    side, state, _ = SCRIPTS[script]
    w = run
    w.fut.add_symbol("AAAUSDT", 100.0)
    build_signal(w, side)
    universe(w, "AAAUSDT", chg)
    assert w.go(script) == 0
    assert ("AAAUSDT" in json.load(open(w.tmp / state))["active"]) is expected


def test_trade_skipped_when_breakout_level_is_more_than_3pct(run, monkeypatch):
    w = run
    monkeypatch.setenv("MAX_STOP_PCT", "3.0")          # the real limit: the breakout level must sit within 3% of entry
    w.fut.add_symbol("AAAUSDT", 100.0)
    build_signal(w, "long")
    universe(w, "AAAUSDT", 12.0)
    assert w.go("gainers_gh.py") == 0
    assert "AAAUSDT" not in json.load(open(w.tmp / "state.json"))["active"]
    assert w.fut.count("POST", "/fapi/v1/order") == 0
