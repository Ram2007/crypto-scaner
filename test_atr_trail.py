"""2 x ATR trailing stop: the ATR function, the stop formula, and the paper-trade manage() in both
scanners (extracted from the files, run with stubs). Run: python3 test_atr_trail.py"""
import ast
import types

import trail

# ---------- ATR ----------
flat = [[i, 100, 101, 99, 100, 0] for i in range(30)]          # true range 2 every candle
assert abs(trail.atr(flat) - 2.0) < 1e-9
assert trail.atr(flat[:14]) is None                              # needs period + 1 candles
print("ok  ATR of constant 2-point range = 2.0; too little data -> None")

# Wilder smoothing: first 14 TRs = 2, then one TR = 4 -> (2*13 + 4)/14
seq = [[0, 100, 101, 99, 100, 0]] * 15
seq.append([0, 100, 102, 98, 100, 0])                            # TR 4 vs previous close 100
a = trail.atr(seq)
assert abs(a - (2 * 13 + 4) / 14) < 1e-9
print("ok  Wilder smoothing: (2*13 + 4)/14 =", round(a, 4))

# ---------- stop formula ----------
# multiple: 2 ATR up to +5%, 3 ATR above +5% (boundary exactly 5% still uses 2)
assert trail.atr_mult("long", 100, 104) == 2.0
assert trail.atr_mult("long", 100, 105) == 2.0            # exactly 5%: not "more than 5%"
assert trail.atr_mult("long", 100, 105.01) == 3.0
assert trail.atr_mult("short", 100, 96) == 2.0
assert trail.atr_mult("short", 100, 94) == 3.0
print("ok  2 ATR up to +5%, 3 ATR above +5% (exactly 5% stays 2)")

# long best high 104 (+4%): 104 - 2*2 = 100. Best high 110 (+10%): 110 - 3*2 = 104.
assert abs(trail.atr_stop("long", 100, 104, 2.0, init_stop=98.0) - 100.0) < 1e-9
assert abs(trail.atr_stop("long", 100, 110, 2.0, init_stop=98.0) - 104.0) < 1e-9
# short best low 96 (-4%): 96 + 4 = 100. Best low 90 (-10%): 90 + 6 = 96.
assert abs(trail.atr_stop("short", 100, 96, 2.0, init_stop=102.0) - 100.0) < 1e-9
assert abs(trail.atr_stop("short", 100, 90, 2.0, init_stop=102.0) - 96.0) < 1e-9
print("ok  long 104 - 2 ATR = 100; long 110 - 3 ATR = 104; short mirror")

# switching to 3 ATR does not loosen the stop: at +5% the stop is 101 (2 ATR below 105);
# at +6% the 3-ATR candidate is 100, which is lower, so the stop stays at 101 until a new high.
stop = trail.atr_stop("long", 100, 105, 2.0, init_stop=98.0)
assert abs(stop - 101.0) < 1e-9
cand = trail.atr_stop("long", 100, 106, 2.0, init_stop=98.0)
assert abs(cand - 100.0) < 1e-9 and not trail.tighter("long", cand, stop)
stop = trail.atr_stop("long", 100, 110, 2.0, init_stop=98.0)
assert abs(stop - 104.0) < 1e-9
print("ok  crossing +5% does not drop the stop; new highs move it again at 3 ATR")

# never looser than the initial stop: best = entry, ATR 10 -> 80, but the initial stop 98 holds
assert abs(trail.atr_stop("long", 100, 100, 10.0, init_stop=98.0) - 98.0) < 1e-9
assert abs(trail.atr_stop("short", 100, 100, 10.0, init_stop=102.0) - 102.0) < 1e-9
print("ok  never looser than the initial stop")

# applied the way the bot does (only ever tighter), the stop never falls on a pullback
stop, seen = 98.0, []
for b in [100, 103, 102, 107, 106, 111, 104]:
    new = trail.atr_stop("long", 100, b, 2.0, init_stop=98.0)
    stop = new if trail.tighter("long", new, stop) else stop
    seen.append(stop)
assert all(x <= y for x, y in zip(seen, seen[1:])) and seen == [98.0, 99.0, 99.0, 101.0, 101.0, 105.0, 105.0]
print("ok  with tighter(), the stop only rises: ", [round(x, 1) for x in seen])

# ---------- paper-trade manage() in both scanners, run with stubs ----------
def manage_fn(path, side, px_seq):
    src = open(path).read()
    tree = ast.parse(src)
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("manage", "stop_reason")]
    closes = []

    def finish(sym, t, reason, price):
        closes.append((reason, price))

    ns = {
        "SIDE": side, "LADDER_STEP": 5, "LOCK_CAP": 95, "MAX_LOSS_PCT": 0.05, "ATR_TRAIL": 1,
        "trail": trail, "math": __import__("math"), "touch": lambda: None,
        "telegram": lambda text: None, "finish": finish, "md": types.SimpleNamespace(
            NoSpotPair=Exception, last_price=lambda sym: px_seq[0]),
        "closed_klines": lambda sym, tf, n: KLINES,
        "manage_live": None,
    }
    exec(compile(ast.Module(body=fns, type_ignores=[]), path, "exec"), ns)
    return ns, closes


def bar(i, o, h, l, c):
    return [i * 900000, o, h, l, c, 100.0]


# long: entry 100, initial stop 98 (breakout low). Candles run up to a high of 110 and pull back.
KLINES = [bar(i, 100, 101, 99, 100) for i in range(20)]                    # ATR 2
KLINES += [bar(20 + i, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(1, 10)]   # rising to high 110
ns, closes = manage_fn("gainers_gh.py", "long", [108.0])
t = {"entry": 100.0, "stop": 98.0, "init_stop": 98.0, "last": 0, "step": 0, "level": None,
     "side": "long", "opened": 0}
assert ns["manage"]("TEST", t) is True and not closes
best_high = max(float(r[2]) for r in KLINES)
expected = best_high - trail.atr_mult("long", 100.0, best_high) * trail.atr(KLINES)
assert abs(t["best"] - best_high) < 1e-9, (t["best"], best_high)
assert abs(t["stop"] - expected) < 1e-6, (t["stop"], expected)
print(f"ok  long paper trade: best high {best_high:g} (+10%), stop {t['stop']:.2f} = best - 3 ATR")

# pull back: the stop does not come down
before = t["stop"]
KLINES.append(bar(40, 109, 109.5, 104, 105))
ns["manage"]("TEST", t)
assert t["stop"] >= before - 1e-9
print("ok  long paper trade: stop does not fall on a pullback")

# short: entry 100, initial stop 102. Candles fall to a low of 90.
KLINES = [bar(i, 100, 101, 99, 100) for i in range(20)]
KLINES += [bar(20 + i, 100 - i, 101 - i, 99 - i, 100 - i) for i in range(1, 10)]   # falling to low 90
ns, closes = manage_fn("gainers_short.py", "short", [92.0])
t = {"entry": 100.0, "stop": 102.0, "init_stop": 102.0, "last": 0, "step": 0, "level": None,
     "side": "short", "opened": 0}
ns["manage"]("TEST", t)
best_low = min(float(r[3]) for r in KLINES)
expected = best_low + trail.atr_mult("short", 100.0, best_low) * trail.atr(KLINES)
assert abs(t["best"] - best_low) < 1e-9
assert abs(t["stop"] - expected) < 1e-6 and t["stop"] < 102.0
print(f"ok  short paper trade: best low {best_low:g} (-10%), stop {t['stop']:.2f} = best + 3 ATR")

print("ATR trail checks passed")


# ---------- live stop manager: the ATR helper methods, extracted and run with a stub self ----------
def method(path, name):
    src = open(path).read()
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and any(
        isinstance(m, ast.FunctionDef) and m.name == name for m in n.body))
    fn = next(m for m in cls.body if isinstance(m, ast.FunctionDef) and m.name == name)
    return fn


def live_ns(path):
    ns = {"trail": trail, "MAX_LOSS_PCT": 0.05, "ATR_TRAIL": 1}
    for name in ["_atr_desired", "_track_best"]:
        exec(compile(ast.Module(body=[method(path, name)], type_ignores=[]), path, "exec"), ns)
    return ns


ns_live = live_ns("stop_manager.py")
stub = types.SimpleNamespace(mark_dirty=lambda: None)
tr = {"side": "long", "entry": 100.0, "init_stop": 98.0, "best": None}
assert ns_live["_atr_desired"](stub, tr) == 98.0          # no ATR yet: the initial stop
tr["atr"] = 2.0
ns_live["_track_best"](stub, "T", tr, 104.0)
ns_live["_track_best"](stub, "T", tr, 103.0)              # pullback: best stays 104
assert tr["best"] == 104.0
assert abs(ns_live["_atr_desired"](stub, tr) - 100.0) < 1e-9   # 104 - 2*2
ss = {"side": "short", "entry": 100.0, "init_stop": 102.0, "best": None, "atr": 2.0}
ns_live["_track_best"](stub, "T", ss, 96.0)
ns_live["_track_best"](stub, "T", ss, 97.0)
assert ss["best"] == 96.0 and abs(ns_live["_atr_desired"](stub, ss) - 100.0) < 1e-9
print("ok  live: no ATR -> initial stop; best tracked; stop = best -/+ 2 ATR (at +4%)")
print("live ATR helper checks passed")
