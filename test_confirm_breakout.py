"""15m breakout confirmation: as soon as the NEXT 15m candle trades beyond the breakout candle's high (long) /
low (short) the trade is taken (no waiting for that candle to close). Functions are extracted from the scanner
files and run with stubs. Run: python3 test_confirm_breakout.py"""
import ast
import types

W = 900000
BT = 10 * W                                  # breakout candle open time
W0 = BT + W                                  # open of the confirmation candle
M = 60000


def load(path, names, state):
    src = open(path).read()
    tree = ast.parse(src)
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    clock = types.SimpleNamespace(now=0)
    ns = {"CONFIRM_WINDOW": W, "MAX_EXTENSION_PCT": 3.0, "pending": {}, "funnel": {}}
    ns["time"] = types.SimpleNamespace(time=lambda: clock.now / 1000)
    ns["bump"] = lambda key: ns["funnel"].__setitem__(key, ns["funnel"].get(key, 0) + 1)
    ns["md"] = types.SimpleNamespace(klines=lambda sym, interval, limit, start_ms=None: state["rows"])
    ns["clock"] = clock
    exec(compile(ast.Module(body=body, type_ignores=[]), path, "exec"), ns)
    return ns


def m1(i, o, h, l, c):
    return [W0 + i * M, o, h, l, c, 10.0]


state = {"rows": []}
PEND_L = {"bt": BT, "lvl": 10.5, "close": 10.6, "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
g = load("gainers_gh.py", ["confirm_pending", "expire_pending"], state)


def run_long(sym, rows, minutes_in):
    state["rows"] = rows
    g["clock"].now = W0 + minutes_in * M + 5000
    g["pending"][sym] = dict(PEND_L)
    return g["confirm_pending"](sym, [])


# ----- long (gainers_gh.py) -----
# 3 minutes into the confirmation candle (still forming): high 10.7 > 10.6 and price 10.65 -> trade NOW at 10.65
res = run_long("AAA", [m1(0, 10.5, 10.55, 10.45, 10.5), m1(1, 10.5, 10.7, 10.5, 10.65)], 2)
assert res and res[1][0] == BT and res[1][2] == 10.65 and res[1][3] == 9.6
assert "AAA" not in g["pending"] and g["funnel"].get("pending_ok") == 1
print("ok  long: the candle trades above the breakout high while still forming -> trade at the current price")

# still forming and not above the breakout high yet -> keep waiting (still pending)
assert run_long("BBB", [m1(0, 10.5, 10.55, 10.45, 10.5)], 2) is None and "BBB" in g["pending"]
print("ok  long: not above the breakout high yet, candle still forming -> keep waiting")

# the candle ended and never traded above the high -> cancelled
rows = [m1(i, 10.5, 10.55, 10.45, 10.5) for i in range(15)]
assert run_long("CCC", rows, 16) is None and "CCC" not in g["pending"]
print("ok  long: candle ended without trading above the breakout high -> cancelled")

# traded above but the price is back below the breakout high -> cancelled
assert run_long("DDD", [m1(0, 10.5, 10.8, 10.4, 10.45)], 2) is None and "DDD" not in g["pending"]
print("ok  long: traded above but price is back below the breakout high -> cancelled")

# too extended: price 10.9 is 3.8% past the level 10.5 (limit 3%) -> cancelled
assert run_long("EEE", [m1(0, 10.5, 10.95, 10.5, 10.9)], 2) is None and "EEE" not in g["pending"]
print("ok  long: too extended -> cancelled")

# the confirmation candle has not started yet -> keep waiting
g["clock"].now = BT + 5 * M
g["pending"]["FFF"] = dict(PEND_L)
state["rows"] = []
assert g["confirm_pending"]("FFF", []) is None and "FFF" in g["pending"]
print("ok  long: confirmation candle not started -> still pending")

# a scan after the candle ended still confirms if the candle had traded above the high and the price is still above
rows = [m1(0, 10.5, 10.75, 10.5, 10.7)] + [m1(i, 10.7, 10.72, 10.65, 10.7) for i in range(1, 15)] + \
       [[W0 + 15 * M, 10.7, 10.72, 10.68, 10.7, 10.0]]       # the 1m candle after the window is ignored for the high
res = run_long("GGG", rows, 17)
assert res and res[1][2] == 10.7
print("ok  long: late scan, candle traded above the high and price is still above -> trade")

# expiry: an entry older than three windows is dropped at scan start
now_real = __import__("time").time()
real = load("gainers_gh.py", ["expire_pending"], state)
real["time"] = __import__("time")
real["pending"]["OLD"] = {"bt": 1}
real["pending"]["NEW"] = {"bt": int(now_real * 1000)}
real["expire_pending"]()
assert "OLD" not in real["pending"] and "NEW" in real["pending"]
print("ok  expiry drops old pending breakouts only")

# ----- short (gainers_short.py) -----
s = load("gainers_short.py", ["confirm_pending"], state)
PEND_S = {"bt": BT, "lvl": 9.5, "close": 9.5, "stop": 10.1, "b_high": 10.1, "b_low": 9.4}


def run_short(sym, rows, minutes_in):
    state["rows"] = rows
    s["clock"].now = W0 + minutes_in * M + 5000
    s["pending"][sym] = dict(PEND_S)
    return s["confirm_pending"](sym, [])


res = run_short("SSS", [m1(0, 9.5, 9.55, 9.1, 9.3)], 2)          # trades below 9.4, price 9.3 -> trade now
assert res and res[1][2] == 9.3 and res[1][3] == 10.1
print("ok  short: the candle trades below the breakdown low while still forming -> trade at the current price")
assert run_short("TTT", [m1(0, 9.5, 9.7, 9.45, 9.5)], 2) is None and "TTT" in s["pending"]
print("ok  short: not below the breakdown low yet -> keep waiting")
assert run_short("UUU", [m1(0, 9.5, 9.6, 9.1, 9.7)], 2) is None and "UUU" not in s["pending"]
print("ok  short: traded below but price is back above the breakdown low -> cancelled")
rows = [m1(i, 9.5, 9.55, 9.45, 9.5) for i in range(15)]
assert run_short("VVV", rows, 16) is None and "VVV" not in s["pending"]
print("ok  short: candle ended without breaking the low -> cancelled")

print("confirmation checks passed")
