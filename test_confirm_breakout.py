"""15m breakout confirmation: the next 15m candle must trade beyond the breakout candle, and the
price must still be beyond it. Functions are extracted from the scanner files and run with stubs.
Run: python3 test_confirm_breakout.py"""
import ast
import types

W = 900000
BT = 10 * W                                  # breakout candle open time


def load(path, names):
    src = open(path).read()
    tree = ast.parse(src)
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {"CONFIRM_WINDOW": W, "MAX_EXTENSION_PCT": 3.0, "time": __import__("time"),
          "pending": {}, "funnel": {}}
    ns["bump"] = lambda key: ns["funnel"].__setitem__(key, ns["funnel"].get(key, 0) + 1)
    exec(compile(ast.Module(body=body, type_ignores=[]), path, "exec"), ns)
    return ns


def kline(t, o, h, l, c):
    return [t, o, h, l, c, 100.0]


def run(ns, sym, k15):
    ns["pending"][sym] = {"bt": BT, "lvl": 10.5, "close": 10.6, "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
    return ns["confirm_pending"](sym, k15)


# ----- long (gainers_gh.py) -----
g = load("gainers_gh.py", ["confirm_pending", "expire_pending"])
B = kline(BT, 10.0, 10.6, 9.9, 10.5)                 # breakout candle: high 10.6, low 9.9 (stop)

# confirmed: the next candle trades above 10.6 and closes above it
k = [B, kline(BT + W, 10.5, 10.9, 10.4, 10.8)]
res = run(g, "AAA", k)
assert res and res[1][0] == BT and res[1][3] == 9.6 and res[2]["label"].startswith("15m breakout")
assert "AAA" not in g["pending"] and g["funnel"].get("pending_ok") == 1
print("ok  long confirmed: next candle high above breakout high, close above -> trade")

# not confirmed: the next candle never trades above 10.6
k = [B, kline(BT + W, 10.5, 10.55, 10.4, 10.52)]
assert run(g, "BBB", k) is None and "BBB" not in g["pending"]
print("ok  long not confirmed: no trade above breakout high -> cancelled")

# traded above, but closed back below the breakout high -> cancelled
k = [B, kline(BT + W, 10.5, 10.9, 10.3, 10.4)]
assert run(g, "CCC", k) is None and "CCC" not in g["pending"]
print("ok  long traded above but closed back below -> cancelled")

# too extended: close 10.4 at level 10 is 4% past it (limit 3%) -> cancelled
g["pending"]["DDD"] = {"bt": BT, "lvl": 10.5, "close": 10.6, "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
assert g["confirm_pending"]("DDD", [B, kline(BT + W, 10.5, 10.95, 10.4, 10.9)]) is None   # 3.8% past 10.5 -> cancelled
print("ok  long too extended -> cancelled")

# window candle not closed yet -> keep waiting
g["pending"]["EEE"] = {"bt": BT, "lvl": 10.5, "close": 10.6, "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
assert g["confirm_pending"]("EEE", [B]) is None and "EEE" in g["pending"]
print("ok  window not closed yet -> still pending")

# window candle missing although the time has passed -> cancelled
g["pending"]["FFF"] = {"bt": BT, "lvl": 10.5, "close": 10.6, "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
assert g["confirm_pending"]("FFF", [B, kline(BT + 2 * W, 10.5, 10.6, 10.4, 10.5)]) is None
assert "FFF" not in g["pending"]
print("ok  window candle missing -> cancelled")

# expiry: an entry older than three windows is dropped at scan start
g["pending"]["OLD"] = {"bt": 1, "lvl": 10.5, "close": 10.6, "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
g["pending"]["NEW"] = {"bt": int(__import__("time").time() * 1000), "lvl": 10.5, "close": 10.6,
                       "stop": 9.6, "b_high": 10.6, "b_low": 9.4}
g["expire_pending"]()
assert "OLD" not in g["pending"] and "NEW" in g["pending"]
print("ok  expiry drops old pending breakouts only")

# ----- short (gainers_short.py) -----
s = load("gainers_short.py", ["confirm_pending", "expire_pending"])
B = kline(BT, 10.0, 10.1, 9.4, 9.5)                  # breakdown candle: low 9.4 (level for shorts)


def run_short(sym, k15):
    s["pending"][sym] = {"bt": BT, "lvl": 9.5, "close": 9.5, "stop": 10.1, "b_high": 10.1, "b_low": 9.4}
    return s["confirm_pending"](sym, k15)


k = [B, kline(BT + W, 9.5, 9.6, 9.1, 9.3)]           # trades below 9.4, closes below it
res = run_short("SSS", k)
assert res and res[1][3] == 10.1
print("ok  short confirmed: next candle trades below breakdown low, closes below -> trade")

k = [B, kline(BT + W, 9.5, 9.7, 9.45, 9.5)]          # never trades below 9.4
assert run_short("TTT", k) is None
print("ok  short not confirmed -> cancelled")

k = [B, kline(BT + W, 9.5, 9.6, 9.1, 9.7)]           # traded below but closed back above 9.4
assert run_short("UUU", k) is None
print("ok  short traded below but closed back above -> cancelled")

print("confirmation checks passed")
