"""Volume rule for the scanners' engulf_signal (long and short).
The functions are extracted from the scanner files, so the real code is tested
without starting the scanner. Run: python3 test_engulf_volume.py"""
import ast


def load_engulf(path, constants):
    src = open(path).read()
    tree = ast.parse(src)
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("engulf_signal", "closed_candle")]
    ns = {"time": __import__("time")}
    ns.update(constants)
    exec(compile(ast.Module(body=fns, type_ignores=[]), path, "exec"), ns)
    return ns["engulf_signal"]


CONST = {"ENGULF_LOOKBACK": 20, "ENGULF_VOLUME_MULT": 1.5, "ENGULF_VOL_LOOKBACK": 20, "ENGULF_BODY_MULT": 1.5}
long_sig = load_engulf("gainers_gh.py", CONST)
short_sig = load_engulf("gainers_short.py", CONST)


def row(i, o, h, l, c, v):
    return [i * 900000, o, h, l, c, v]


def long_series(last_vol, prev_vol=100.0):
    # 20 candles of history at 10, then a bearish candle and a bullish engulfing at the lows
    k = [row(i, 10.0, 10.1, 9.9, 10.0, 100.0) for i in range(21)]
    k.append(row(21, 10.0, 10.05, 9.5, 9.6, prev_vol))            # bearish
    k.append(row(22, 9.5, 10.4, 9.3, 10.3, last_vol))              # bullish, engulfs the bearish body
    return k


def short_series(last_vol, prev_vol=100.0):
    k = [row(i, 10.0, 10.1, 9.9, 10.0, 100.0) for i in range(21)]
    k.append(row(21, 10.0, 10.5, 9.95, 10.4, prev_vol))            # bullish, at the top
    k.append(row(22, 10.6, 10.7, 9.6, 9.7, last_vol))              # bearish, engulfs the bullish body
    return k


cases = [
    ("long  volume 149 (below 1.5x)", long_sig, long_series(149.0), False),
    ("long  volume 150 (exactly 1.5x)", long_sig, long_series(150.0), True),
    ("long  volume 300 (3x)", long_sig, long_series(300.0), True),
    ("short volume 149 (below 1.5x)", short_sig, short_series(149.0), False),
    ("short volume 150 (exactly 1.5x)", short_sig, short_series(150.0), True),
]
for label, fn, series, want in cases:
    got = fn(series) is not None
    print(("ok   " if got == want else "FAIL ") + label + f" -> {'entry' if got else 'no entry'}")
    assert got == want, label

# average uses the 20 candles BEFORE the engulfing candle, not including it:
hi_hist = [row(i, 10.0, 10.1, 9.9, 10.0, 200.0) for i in range(21)]
hi_hist.append(row(21, 10.0, 10.05, 9.5, 9.6, 200.0))
hi_hist.append(row(22, 9.5, 10.4, 9.3, 10.3, 299.0))            # below 1.5 x 200 = 300 -> no entry
assert long_sig(hi_hist) is None
hi_hist[-1] = row(22, 9.5, 10.4, 9.3, 10.3, 305.0)              # above 300 but below 1.5 x (avg incl. itself) = 307.4
assert long_sig(hi_hist) is not None                              # passes only if the average excludes the candle
print("average is taken over the 20 candles before the engulfing candle: ok")

# not enough history -> no entry
short_hist = long_series(300.0)[-5:]
assert long_sig(short_hist) is None
print("not enough history: no entry")
# ---------- body rule: engulfing body >= 1.5 x the engulfed body ----------
def long_body(close_, last_vol=200.0):
    # previous (engulfed) bearish body 10.0 -> 9.6 = 0.4 ; engulfing bullish 9.5 -> close_
    k = [row(i, 10.0, 10.1, 9.9, 10.0, 100.0) for i in range(21)]
    k.append(row(21, 10.0, 10.05, 9.5, 9.6, 100.0))
    k.append(row(22, 9.5, close_ + 0.2, 9.3, close_, last_vol))
    return k


assert long_sig(long_body(10.09)) is None                    # body 0.59 = 1.475 x 0.4 -> rejected
assert long_sig(long_body(10.2)) is not None                 # body 0.70 = 1.75 x 0.4 -> accepted
print("ok  long engulfing: body 1.475x rejected, 1.75x accepted")

def short_body(close_, last_vol=200.0):
    # previous (engulfed) bullish body 10.0 -> 10.4 = 0.4 ; engulfing bearish 10.5 -> close_
    k = [row(i, 10.0, 10.1, 9.9, 10.0, 100.0) for i in range(21)]
    k.append(row(21, 10.0, 10.5, 9.95, 10.4, 100.0))
    k.append(row(22, 10.5, 10.6, close_ - 0.2, close_, last_vol))
    return k


assert short_sig(short_body(9.91)) is None                   # body 0.59 -> rejected
assert short_sig(short_body(9.8)) is not None                # body 0.70 -> accepted
print("ok  short engulfing: body 1.475x rejected, 1.75x accepted")

# ---------- trade after close: a forming candle never triggers an engulfing entry ----------
import time as _t
now_ms = _t.time() * 1000
forming = long_body(10.2)
forming[-1] = row(22, 9.5, 10.4, 9.3, 10.2, 200.0)
forming[-1][0] = now_ms - 60_000                              # opened 1 minute ago: still forming
assert long_sig(forming) is None
closed = long_body(10.2)
closed[-1][0] = now_ms - 2 * 900_000                          # opened 30 minutes ago: finished
assert long_sig(closed) is not None
print("ok  trade after close: a forming engulfing candle is ignored, a finished one is taken")

print("engulf volume checks passed")
