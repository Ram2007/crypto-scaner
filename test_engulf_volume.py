"""Volume rule for the scanners' engulf_signal (long and short).
The functions are extracted from the scanner files, so the real code is tested
without starting the scanner. Run: python3 test_engulf_volume.py"""
import ast


def load_engulf(path, constants):
    src = open(path).read()
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "engulf_signal")
    mod = ast.Module(body=[fn], type_ignores=[])
    ns = dict(constants)
    exec(compile(mod, path, "exec"), ns)
    return ns["engulf_signal"]


CONST = {"ENGULF_LOOKBACK": 20, "ENGULF_VOLUME_MULT": 1.5, "ENGULF_VOL_LOOKBACK": 20}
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
print("engulf volume checks passed")
