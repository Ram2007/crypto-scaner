"""Deep checks for the ATR trailing stop: ATR maths, the stop formula on random price paths,
the live stop manager's ATR helpers (stub feed), and both scanners' paper trades on random paths.
Run: python3 test_atr_deep.py"""
import ast
import math
import random
import types

import trail


def rows_from_closes(closes, spread=1.0, gap_seed=None):
    """Klines from closes: open = previous close, high/low around the bar."""
    rng = random.Random(gap_seed)
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        o = prev
        hi = max(o, c) + rng.uniform(0, spread) if gap_seed is not None else max(o, c) + spread / 2
        lo = min(o, c) - rng.uniform(0, spread) if gap_seed is not None else min(o, c) - spread / 2
        out.append([i * 900000, o, hi, lo, c, 100.0])
        prev = c
    return out


def reference_atr(klines, n):
    """Independent Wilder ATR: TR list, seed = mean of the first n TRs, then smooth."""
    trs = []
    for i in range(1, len(klines)):
        h, l = float(klines[i][2]), float(klines[i][3])
        pc = float(klines[i - 1][4])
        trs.append(max(h, pc) - min(l, pc))          # same TR, written as max(high,prevclose)-min(low,prevclose)
    if len(trs) < n:
        return None
    a = sum(trs[:n]) / n
    for x in trs[n:]:
        a = ((n - 1) * a + x) / n
    return a


# ================= 1. ATR maths =================
rnd = random.Random(1)
ok = 0
for trial in range(200):
    k = rows_from_closes([100 + rnd.gauss(0, 3) for _ in range(rnd.randint(16, 80))], gap_seed=trial)
    a, b = trail.atr(k), reference_atr(k, trail.ATR_PERIOD)
    assert abs(a - b) < 1e-9, (trial, a, b)
    ok += 1
print(f"ok  ATR matches an independent Wilder implementation on {ok} random series")

# hand-checked: period 3, TRs 2,2,2,5,1 -> seed (2+2+2)/3 = 2 ; then (2*2+5)/3 = 3 ; then (2*3+1)/3 = 7/3
k = [[0, 0, 10, 8, 9, 0],        # close 9
     [0, 9, 11, 9, 10, 0],       # TR max(11,9)-min(9,9)=2
     [0, 10, 12, 10, 11, 0],     # TR 2
     [0, 11, 13, 11, 12, 0],     # TR 2
     [0, 12, 17, 12, 13, 0],     # TR max(17,12)-min(12,12)=5
     [0, 13, 14, 13, 13.5, 0]]   # TR max(14,13)-min(13,13)=1
assert abs(trail.atr(k, period=3) - 7 / 3) < 1e-9
print("ok  hand-checked Wilder smoothing: 2, 3, 7/3 for TRs 2,2,2,5,1")

# gap up: TR uses the previous close, so a gap is counted
gap = [[0, 100, 101, 99, 100, 0], [0, 110, 111, 109, 110, 0]]   # prev close 100, bar range 2, but high-prevclose = 11
g = [[0, 100, 101, 99, 100, 0]] * 15 + [[0, 110, 111, 109, 110, 0]]
assert abs(trail.atr(g) - (2 * 13 + 11) / 14) < 1e-9
print("ok  a gap up counts: TR = high - previous close (11), not the bar range (2)")

# volume and open do not matter
k1 = rows_from_closes([100 + i * 0.1 for i in range(30)], gap_seed=5)
k2 = [[r[0], 999, r[2], r[3], r[4], 1e9] for r in k1]
k2 = [[r[0], r[1] * 0 + k1[i][1], r[2], r[3], r[4], 1e9] for i, r in enumerate(k2)]
assert abs(trail.atr(k1) - trail.atr(k2)) < 1e-12
print("ok  ATR ignores volume")

# exact minimum: period + 1 candles is enough, period candles is not
assert trail.atr(flat := [[0, 100, 101, 99, 100, 0]] * 15) is not None and trail.atr(flat[:14]) is None
print("ok  minimum data: period + 1 candles")

# ATR is never negative and scales linearly with the price range
base = rows_from_closes([100 + rnd.gauss(0, 2) for _ in range(40)], gap_seed=9)
scaled = [[r[0], r[1] * 3, r[2] * 3, r[3] * 3, r[4] * 3, r[5]] for r in base]
assert trail.atr(base) >= 0 and abs(trail.atr(scaled) - 3 * trail.atr(base)) < 1e-9
print("ok  ATR >= 0 and scales linearly with price")

# ================= 2. multiple =================
for side, best, want in [("long", 100, 2), ("long", 104.999999, 2), ("long", 105, 2), ("long", 105.0001, 3),
                         ("long", 90, 2), ("short", 100, 2), ("short", 95, 2), ("short", 94.9999, 3),
                         ("short", 105, 2)]:
    got = trail.atr_mult(side, 100.0, best)
    assert got == want, (side, best, got, want)
print("ok  multiple: 2 up to and including 5%, 3 strictly above, short mirror, losing trades use 2")

# no float artefact at the boundary, for many entry prices
for entry in [0.0001, 0.37, 1.0, 2.5, 137.0, 9999.9]:
    assert trail.atr_mult("long", entry, entry * 1.05) == 2.0, entry
    assert trail.atr_mult("short", entry, entry * 0.95) == 2.0, entry
print("ok  the 5% boundary holds for entries from 0.0001 to 9999.9")

# ================= 3. stop formula on random paths =================
def path(seed, n=200, start=100.0, vol=1.5):
    r = random.Random(seed)
    p = [start]
    for _ in range(n - 1):
        p.append(max(0.01, p[-1] * (1 + r.gauss(0, vol / 100))))
    return p


worst = 0
for seed in range(300):
    entry = 100.0
    init = entry * 0.98                                   # breakout low 2% below entry
    prices = path(seed)
    stop = init
    best = entry
    atr_v = 1.0 + (seed % 5) * 0.4
    prev_stop = stop
    for px in prices:
        best = max(best, px)
        cand = trail.atr_stop("long", entry, best, atr_v, init_stop=init, max_loss=0.05)
        if trail.tighter("long", cand, stop):
            stop = cand
        assert stop >= prev_stop - 1e-12, "stop went down"
        assert stop >= init - 1e-12, "stop looser than the initial stop"
        assert stop <= best + 1e-12, "stop above the best price"
        prev_stop = stop
        worst = max(worst, best - stop)
print(f"ok  random long paths (300): the stop never falls, never sits below the initial stop, never above the best price")

# short mirror: the short result equals the long result on negated prices
for seed in range(50):
    entry = 100.0
    init = entry * 1.02
    best_long, atr_v = 100.0, 2.5
    r = random.Random(seed)
    worst_px = 100.0
    prices = path(seed + 1000)
    for px in prices:
        worst_px = min(worst_px, px)
    s_short = trail.atr_stop("short", entry, worst_px, atr_v, init_stop=init)
    mirror_entry, mirror_best = 2 * 100 - entry, 2 * 100 - worst_px
    s_long = trail.atr_stop("long", mirror_entry, mirror_best, atr_v, init_stop=2 * 100 - init)
    assert abs((2 * 100 - s_long) - s_short) < 1e-9, (seed, s_short, 2 * 100 - s_long)
print("ok  short is the exact mirror of long (50 random paths)")

# init_stop missing or on the wrong side -> the 5% hard stop
# with a huge ATR the ATR candidate is far below the hard stop, so the floor shows through
assert abs(trail.atr_stop("long", 100, 100, 10.0, init_stop=None) - 95.0) < 1e-9
assert abs(trail.atr_stop("long", 100, 100, 10.0, init_stop=101.0) - 95.0) < 1e-9   # above entry: invalid
assert abs(trail.atr_stop("short", 100, 100, 10.0, init_stop=None) - 105.0) < 1e-9
assert abs(trail.atr_stop("short", 100, 100, 10.0, init_stop=99.0) - 105.0) < 1e-9
# small ATR: the ATR candidate (98) is tighter than the hard stop (95), so it wins
assert abs(trail.atr_stop("long", 100, 100, 1.0, init_stop=None) - 98.0) < 1e-9
print("ok  missing or wrong-side initial stop falls back to the 5% hard stop; a tighter ATR stop wins")

# a tighter max_loss moves the floor
assert abs(trail.atr_stop("long", 100, 100, 10.0, init_stop=None, max_loss=0.02) - 98.0) < 1e-9
print("ok  max_loss is honoured")

# explicit multiple overrides the automatic one
assert abs(trail.atr_stop("long", 100, 110, 2.0, init_stop=90, mult=1.0) - 108.0) < 1e-9
print("ok  an explicit multiple overrides the automatic one")

# ================= 4. live stop manager helpers (extracted, stub self) =================
def method(path_, name):
    tree = ast.parse(open(path_).read())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and
               any(isinstance(m, ast.FunctionDef) and m.name == name for m in n.body))
    return next(m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == name)


class Feed:
    def __init__(self, rows, fail=None):
        self.rows, self.fail, self.calls = rows, fail, []

    def candles(self, sym, interval, start_ms, limit=1000):
        self.calls.append((sym, interval, start_ms, limit))
        if self.fail:
            raise self.fail
        return [r for r in self.rows if r[0] >= start_ms][-limit:], "spot"


def live(name_list):
    ns = {"trail": trail, "MAX_LOSS_PCT": 0.05, "ATR_TRAIL": 1, "md": types.SimpleNamespace(
        SpotUnavailable=RuntimeError), "fx": types.SimpleNamespace(ApiError=RuntimeError),
        "log": types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None)}
    for nm in name_list:
        exec(compile(ast.Module(body=[method("stop_manager.py", nm)], type_ignores=[]),
                     "stop_manager.py", "exec"), ns)
    return ns


ns = live(["_atr_update", "_track_best", "_atr_desired"])
bar = 900000
now = 1_000 * bar + 500_000                       # mid-candle: candle 999 is the last closed one
closed = [[i * bar, 100, 101, 99, 100, 0] for i in range(1000 - 80, 1000)]          # closes up to candle 999
forming = [[1000 * bar, 100, 150, 50, 120, 0]]    # the forming candle, huge range: must be ignored
feed = Feed(closed + forming)
tr = {"side": "long", "entry": 100.0, "init_stop": 98.0}
stub = types.SimpleNamespace(feed=feed, mark_dirty=lambda: None, _once=lambda *a, **k: True)
ns["_atr_update"](stub, "AAA", tr, now)
assert abs(tr["atr"] - 2.0) < 1e-9, tr["atr"]     # forming candle ignored
assert tr["atr_bar"] == 999 * bar
print("ok  live ATR uses closed 15m candles only (the forming candle is ignored)")

n_calls = len(feed.calls)
ns["_atr_update"](stub, "AAA", tr, now + 60_000)   # same closed candle: no new fetch
assert len(feed.calls) == n_calls
ns["_atr_update"](stub, "AAA", tr, now + bar)      # a new candle closed: fetch again
assert len(feed.calls) == n_calls + 1
print("ok  live ATR is refetched only when a new 15m candle closes")

failing = types.SimpleNamespace(feed=Feed([], fail=RuntimeError("no spot")), mark_dirty=lambda: None,
                                _once=lambda *a, **k: True)
tr2 = {"side": "long", "entry": 100.0, "init_stop": 98.0, "atr": 1.7, "atr_bar": 5}
ns["_atr_update"](failing, "BBB", tr2, now)
assert tr2["atr"] == 1.7 and tr2["atr_bar"] == 5          # keeps the last good value
print("ok  live feed failure keeps the last ATR and does not crash")

tr3 = {"side": "long", "entry": 100.0, "init_stop": 98.0}
short_feed = types.SimpleNamespace(feed=Feed(closed[:10]), mark_dirty=lambda: None, _once=lambda *a, **k: True)
ns["_atr_update"](short_feed, "CCC", tr3, now)
assert "atr" not in tr3                                    # not enough candles: no ATR, initial stop used
assert ns["_atr_desired"](short_feed, tr3) == 98.0
print("ok  not enough candles -> no ATR, the initial stop is used")

# live desired stop agrees with the shared formula for random paths
st = types.SimpleNamespace(mark_dirty=lambda: None)
rr = random.Random(7)
for trial in range(100):
    side = rr.choice(["long", "short"])
    entry = 100.0
    t_ = {"side": side, "entry": entry, "init_stop": entry * (0.98 if side == "long" else 1.02), "atr": rr.uniform(0.5, 4)}
    t_["best"] = entry
    for _ in range(30):
        px = entry * (1 + rr.gauss(0, 0.02))
        ns["_track_best"](st, "X", t_, px)
    want = trail.atr_stop(side, entry, t_["best"], t_["atr"], t_["init_stop"], 0.05)
    assert abs(ns["_atr_desired"](st, t_) - want) < 1e-12
print("ok  live desired stop equals trail.atr_stop on 100 random trades (long and short)")

# ================= 5. paper trades in both scanners, random paths =================
def manage_ns(file_, side, last_px_fn):
    tree = ast.parse(open(file_).read())
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("manage", "stop_reason")]
    rec = {"finish": [], "msgs": [], "touch": 0}
    box = {"k": []}

    def finish(sym, t, reason, price):
        rec["finish"].append((reason, price))

    ns_ = {
        "SIDE": side, "LADDER_STEP": 5, "LOCK_CAP": 95, "MAX_LOSS_PCT": 0.05, "ATR_TRAIL": 1,
        "trail": trail, "math": math, "finish": finish,
        "touch": lambda: rec.__setitem__("touch", rec["touch"] + 1),
        "telegram": lambda text: rec["msgs"].append(text),
        "md": types.SimpleNamespace(NoSpotPair=Exception, last_price=lambda sym: last_px_fn()),
        "closed_klines": lambda sym, tf, n: box["k"],
    }
    exec(compile(ast.Module(body=fns, type_ignores=[]), file_, "exec"), ns_)
    return ns_, rec, box


def candles_from(prices, start_i=0):
    out, prev = [], prices[0]
    for i, c in enumerate(prices):
        o = prev
        out.append([(start_i + i) * bar, o, max(o, c) + 0.3, min(o, c) - 0.3, c, 100.0])
        prev = c
    return out


for file_, side in [("gainers_gh.py", "long"), ("gainers_short.py", "short")]:
    stopped = trailing = 0
    for seed in range(60):
        prices = path(seed + 50, n=120, vol=1.2)
        if side == "short":
            prices = [200 - p for p in prices]                 # mirror so the bot's short logic is exercised
        entry = prices[0]
        all_k = candles_from(prices)
        ptr = {"i": 30}
        ns_, rec, box = manage_ns(file_, side, lambda: prices[min(ptr["i"], len(prices) - 1)])
        init = entry * (0.98 if side == "long" else 1.02)
        t = {"entry": entry, "stop": init, "init_stop": init, "last": 0, "step": 0, "level": None,
             "side": side, "opened": 0}
        last_stop = init
        for i in range(30, len(prices)):
            ptr["i"] = i
            box["k"] = all_k[:i + 1]                            # closed candles up to i
            alive = ns_["manage"]("T", t)
            if not alive:
                break
            if side == "long":
                assert t["stop"] >= last_stop - 1e-9, (file_, seed, i)
            else:
                assert t["stop"] <= last_stop + 1e-9, (file_, seed, i)
            last_stop = t["stop"]
            if t.get("best") is not None:
                if side == "long":
                    assert t["stop"] <= t["best"] + 1e-9
                else:
                    assert t["stop"] >= t["best"] - 1e-9
        if rec["finish"]:
            reason, price = rec["finish"][0]
            assert reason in ("STOP HIT (breakout candle low)", "STOP HIT (breakdown candle high)",
                              "TRAILING STOP HIT", "STOP: closed back below breakout level",
                              "STOP: closed back above breakdown level"), reason
            if side == "short":
                assert "breakout" not in reason, f"short trade labelled as a breakout stop: {reason}"
            stopped += 1
            if reason.startswith("TRAILING"):
                trailing += 1
    print(f"ok  {file_}: paper trail on 60 random {side} paths: stop only tightens, never crosses the best price; "
          f"stopped out {stopped} of 60, trailing exits {trailing}")

# trending paths: a climb with pullbacks, so the trail actually gets to work
def trend_path(seed, n=160, vol=1.0):
    """A climb (length varies by seed) then a sustained fall, so the trail is tested on a reversal."""
    r = random.Random(seed)
    up_len = 30 + (seed % 40)
    p = [100.0]
    for i in range(n - 1):
        drift = 0.35 if i < up_len else -0.6
        p.append(max(0.01, p[-1] * (1 + r.gauss(drift / 100, vol / 100))))
    return p


for file_, side in [("gainers_gh.py", "long"), ("gainers_short.py", "short")]:
    stopped = trailing = 0
    for seed in range(60):
        prices = trend_path(seed + 300)
        if side == "short":
            prices = [200 - p for p in prices]
        entry = prices[0]
        all_k = candles_from(prices)
        ptr = {"i": 30}
        ns_, rec, box = manage_ns(file_, side, lambda: prices[min(ptr["i"], len(prices) - 1)])
        init = entry * (0.98 if side == "long" else 1.02)
        t = {"entry": entry, "stop": init, "init_stop": init, "last": 0, "step": 0, "level": None,
             "side": side, "opened": 0}
        last_stop = init
        for i in range(30, len(prices)):
            ptr["i"] = i
            box["k"] = all_k[:i + 1]
            if not ns_["manage"]("T", t):
                # the exit must be a real breach of the stop by a candle (or the price)
                assert rec["finish"], "trade ended without a recorded exit"
                reason, price = rec["finish"][0]
                if side == "long":
                    assert min(c[3] for c in all_k[:i + 1]) <= t["stop"] + 1e-9 or prices[i] <= t["stop"] + 1e-9
                else:
                    assert max(c[2] for c in all_k[:i + 1]) >= t["stop"] - 1e-9 or prices[i] >= t["stop"] - 1e-9
                stopped += 1
                if reason.startswith("TRAILING"):
                    trailing += 1
                break
            if side == "long":
                assert t["stop"] >= last_stop - 1e-9
            else:
                assert t["stop"] <= last_stop + 1e-9
            last_stop = t["stop"]
    assert trailing >= 5, f"{file_}: only {trailing} trailing exits, the trail was barely tested"
    print(f"ok  {file_}: trend paths: {stopped}/60 stopped out, {trailing} by the trailing stop; every exit was a real breach")

# no ATR yet (fewer than 15 candles): the stop is left alone
ns_, rec, box = manage_ns("gainers_gh.py", "long", lambda: 100.0)
box["k"] = candles_from([100.0] * 10)
t = {"entry": 100.0, "stop": 95.0, "init_stop": 95.0, "last": 0, "step": 0, "level": None, "side": "long", "opened": 0}
assert ns_["manage"]("T", t) is True and t["stop"] == 95.0
print("ok  paper: too few candles for ATR -> stop unchanged, trade kept")

# the notification fires once per 0.5% move, not every candle
prices = [100.0] * 20 + [100.0 + i * 0.05 for i in range(1, 80)]
ns_, rec, box = manage_ns("gainers_gh.py", "long", lambda: prices[-1])
box["k"] = candles_from(prices)
t = {"entry": 100.0, "stop": 95.0, "init_stop": 95.0, "last": 0, "step": 0, "level": None, "side": "long", "opened": 0}
ns_["manage"]("T", t)
assert 0 < len(rec["msgs"]) < 10, len(rec["msgs"])
print(f"ok  paper: a slow climb sends {len(rec['msgs'])} stop message(s), not one per candle")

# exit labels: the first stop until the trail has moved it, then TRAILING STOP HIT
for file_, first in [("gainers_gh.py", "STOP HIT (breakout candle low)"), ("gainers_short.py", "STOP HIT (breakdown candle high)")]:
    tree = ast.parse(open(file_).read())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "stop_reason")
    g = {"ATR_TRAIL": 1}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), file_, "exec"), g)
    untouched = {"step": 0, "stop": 98.0, "init_stop": 98.0}
    moved = {"step": 0, "stop": 101.0, "init_stop": 98.0}
    stepped = {"step": 5, "stop": 101.0, "init_stop": 98.0}
    assert g["stop_reason"](untouched, first) == first
    assert g["stop_reason"](moved, first) == "TRAILING STOP HIT"
    assert g["stop_reason"](stepped, first) == "TRAILING STOP HIT"
    g["ATR_TRAIL"] = 0
    assert g["stop_reason"](moved, first) == first             # old ladder mode: step decides only
print("ok  exit label: breakout/breakdown stop until the trail moves, then TRAILING STOP HIT")

print("ATR deep checks passed")
