"""3 x ATR trailing stop (active from +1%): the ATR function, the stop formula, and the paper-trade manage() in both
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
# multiple is always 3 ATR; the ATR trail only starts once the best price is 1% past entry
assert trail.atr_mult("long", 100, 104) == 3.0 and trail.atr_mult("short", 100, 90) == 3.0
assert trail.atr_active("long", 100, 101) and not trail.atr_active("long", 100, 100.99)
assert trail.atr_active("short", 100, 99) and not trail.atr_active("short", 100, 99.01)
assert trail.atr_active("long", 100, 101.0000001)            # rounding: exactly 1% counts
print("ok  3 ATR always; ATR trail active from exactly +1%")

# below +1% the stop is the initial stop, whatever the ATR is
assert abs(trail.atr_stop("long", 100, 100.99, 0.5, init_stop=98.0) - 98.0) < 1e-9
assert abs(trail.atr_stop("short", 100, 99.01, 0.5, init_stop=102.0) - 102.0) < 1e-9
# at +1% the trail starts: long 101 - 3 x 0.5 = 99.5; short 99 + 3 x 0.5 = 100.5
assert abs(trail.atr_stop("long", 100, 101, 0.5, init_stop=98.0) - 99.5) < 1e-9
assert abs(trail.atr_stop("short", 100, 99, 0.5, init_stop=102.0) - 100.5) < 1e-9
print("ok  below +1% the initial stop holds; from +1% the stop is best -/+ 3 ATR")

# ATR 2: long best 104 -> 3 ATR gives 98 (initial stop 98 wins); best 110 -> 104
assert abs(trail.atr_stop("long", 100, 104, 2.0, init_stop=98.0) - 98.0) < 1e-9
assert abs(trail.atr_stop("long", 100, 110, 2.0, init_stop=98.0) - 104.0) < 1e-9
# short: best 96 -> 102 (initial stop 102 wins); best 90 -> 96
assert abs(trail.atr_stop("short", 100, 96, 2.0, init_stop=102.0) - 102.0) < 1e-9
assert abs(trail.atr_stop("short", 100, 90, 2.0, init_stop=102.0) - 96.0) < 1e-9
print("ok  long 110 - 3 ATR = 104; short 90 + 3 ATR = 96")

# applied the way the bot does (only ever tighter), the stop never falls on a pullback
stop, seen = 98.0, []
for b in [100, 103, 102, 107, 106, 111, 104]:
    new = trail.atr_stop("long", 100, b, 2.0, init_stop=98.0)
    stop = new if trail.tighter("long", new, stop) else stop
    seen.append(stop)
assert all(x <= y for x, y in zip(seen, seen[1:])) and seen == [98.0, 98.0, 98.0, 101.0, 101.0, 105.0, 105.0]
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
ns_live["_track_best"](stub, "T", tr, 110.0)
ns_live["_track_best"](stub, "T", tr, 109.0)              # pullback: best stays 110
assert tr["best"] == 110.0
assert abs(ns_live["_atr_desired"](stub, tr) - 104.0) < 1e-9   # 110 - 3*2
ss = {"side": "short", "entry": 100.0, "init_stop": 102.0, "best": None, "atr": 2.0}
ns_live["_track_best"](stub, "T", ss, 90.0)
ns_live["_track_best"](stub, "T", ss, 91.0)
assert ss["best"] == 90.0 and abs(ns_live["_atr_desired"](stub, ss) - 96.0) < 1e-9   # 90 + 3*2
print("ok  live: no ATR -> initial stop; best tracked; stop = best -/+ 3 ATR (at +10%)")
print("live ATR helper checks passed")
