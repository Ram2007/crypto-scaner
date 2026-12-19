"""Checks for patterns.py (8 candlestick patterns; chart patterns tested in test_chart_patterns.py). Run: python3 test_patterns.py"""
import patterns as P

NAMES = {"Bullish Engulfing", "Bearish Engulfing", "Morning Star", "Evening Star",
         "Hammer", "Shooting Star", "Three White Soldiers", "Three Black Crows"}


def K(rows):
    """rows of (open, high, low, close[, volume]) -> Binance-style klines (default volume 100).
    Candles are far in the past so they count as finished."""
    return [[i * 900000, r[0], r[1], r[2], r[3], (r[4] if len(r) > 4 else 100.0)] for i, r in enumerate(rows)]


def path_rows(prices):
    rows, prev = [], prices[0]
    for c in prices:
        rows.append((prev, max(prev, c) + 0.1, min(prev, c) - 0.1, c))
        prev = c
    return rows


def zigzag(points, steps):
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        for s in range(1, steps + 1):
            out.append(a + (b - a) * s / steps)
    return out


def names(rows):
    return {r["pattern"] for r in P.candle_patterns(K(rows))}


def expect(rows, name):
    if "Engulfing" in name:          # engulfing needs 20 candles of history and 1.5x volume
        rows = [(10.0, 10.1, 9.9, 10.0)] * 20 + list(rows)
        rows[-1] = tuple(rows[-1][:4]) + (200.0,)
    got = names(rows)
    assert name in got, f"expected {name}, got {got}"
    assert got <= NAMES, f"unexpected pattern(s): {got - NAMES}"
    print(f"ok  {name:22s} {sorted(got)}")


# ---- the eight patterns ----
expect([(10, 10.5, 9, 9.2), (9, 11, 8.8, 10.8)], "Bullish Engulfing")
expect([(9.0, 10.0, 8.5, 9.8), (10.2, 10.5, 8.8, 8.9)], "Bearish Engulfing")
expect([(10, 10.5, 9, 9.2), (9.7, 10.2, 8.0, 10.1)], "Hammer")
expect([(9.0, 10.0, 8.5, 9.8), (9.6, 11.6, 9.55, 9.9)], "Shooting Star")
expect([(12, 12.2, 9.8, 10.0), (9.8, 10.1, 9.5, 9.9), (10, 11.6, 9.9, 11.4)], "Morning Star")
expect([(10, 12.2, 9.8, 12.0), (12.1, 12.3, 11.9, 12.1), (12.0, 12.1, 9.9, 10.0)], "Evening Star")
expect([(10, 11, 9.9, 10.9), (10.5, 11.8, 10.4, 11.7), (11.2, 12.8, 11.1, 12.6)], "Three White Soldiers")
expect([(12, 12.1, 10.9, 11.0), (11.5, 11.6, 10.6, 10.7), (10.8, 10.9, 9.5, 9.6)], "Three Black Crows")

# patterns that were removed must not be reported,
assert hasattr(P, "chart_patterns")   # chart patterns are kept as they were
for rows in ([(10, 10.5, 9, 9.2), (9.2, 11.0, 9.15, 9.6)],       # inverted hammer shape
             [(10, 10.5, 9, 9.2), (10.0, 10.1, 8.0, 10.0)],      # dragonfly doji shape
             [(10, 10.5, 9, 9.2), (10.0, 11.0, 9.0, 10.0)]):     # doji shape
    assert names(rows) <= NAMES, names(rows)
print("ok  removed candle patterns are not reported")

# ---- location rule: bullish patterns only at the lows ----
def with_history(closes, tail):
    return K(path_rows(closes) + tail)

rising = zigzag([100, 200], 48)
falling = zigzag([200, 100], 48)
hammer_top = [(200.5, 200.6, 199.4, 199.5), (199.0, 199.9, 193.0, 199.8)]
P.ZONE_GATE_ENABLED = False
shape = {r["pattern"] for r in P.candle_patterns(with_history(rising, hammer_top))}
P.ZONE_GATE_ENABLED = True
gated = {r["pattern"] for r in P.candle_patterns(with_history(rising, hammer_top))}
assert "Hammer" in shape and "Hammer" not in gated, (shape, gated)
low_tail = [(100.5, 100.6, 99.4, 99.5), (100.0, 100.9, 97.0, 100.8)]
assert "Hammer" in {r["pattern"] for r in P.candle_patterns(with_history(falling, low_tail))}
print("ok  hammer rejected at the top of the range, accepted at the bottom")

# ---- engulfing body rule: engulfing body >= 1.5 x the engulfed candle's body ----
def engulf(rows):
    rows = [(10.0, 10.1, 9.9, 10.0)] * 20 + list(rows)
    rows[-1] = tuple(rows[-1][:4]) + (200.0,)
    return names(rows)

assert "Bullish Engulfing" in engulf([(10.0, 10.5, 9.0, 9.2), (9.0, 11.0, 8.8, 10.8)])
assert "Bullish Engulfing" not in engulf([(10.0, 10.5, 9.0, 9.2), (9.0, 10.2, 8.8, 10.0)])
print("ok  engulfing: body 2.25x accepted, 1.25x rejected")

# ---- entries (all candles are old, so they count as finished) ----
hist_down = falling
hist_up = rising

def sig_for(hist, tail, side):
    last = hist[-1]
    rows = K(path_rows(hist)[:-1] + [(last, last + 0.1, last - 0.1, last)] + tail)
    return P.entry_signal(rows, side, candle_on=True, chart_on=False)

# Morning Star: entry at the close of the third candle
tail = [(103.0, 103.2, 100.8, 101.0), (100.8, 101.1, 100.5, 100.9), (101.0, 102.6, 100.9, 102.4)]
s = sig_for(hist_down, tail, "long")
assert s and s["name"] == "Morning Star" and s["kind"] == "candle" and abs(s["close"] - 102.4) < 1e-9
assert abs(s["stop"] - 100.5) < 1e-9
assert sig_for(hist_down, tail, "short") is None
print("ok  Morning Star: entry at the completing close, stop = pattern low, not taken as a short")

# Hammer: waits for a green confirmation candle
ham = [(100.5, 100.6, 99.4, 99.5), (99.2, 99.7, 96.0, 99.6)]
s = sig_for(hist_down, ham + [(99.6, 100.1, 99.5, 100.0)], "long")
assert s and s["name"] == "Hammer" and abs(s["close"] - 100.0) < 1e-9 and abs(s["stop"] - 96.0) < 1e-9
assert sig_for(hist_down, ham + [(99.6, 99.7, 98.9, 99.0)], "long") is None
print("ok  Hammer: green confirmation -> entry at its close; red -> none")

# Shooting Star: waits for a red confirmation candle
ss = [(199.5, 200.6, 199.3, 200.5), (199.5, 204.0, 199.5, 200.0)]
s = sig_for(hist_up, ss + [(200.4, 200.5, 200.0, 200.1)], "short")
assert s and s["name"] == "Shooting Star" and abs(s["stop"] - 204.0) < 1e-9
assert sig_for(hist_up, ss + [(200.0, 200.9, 199.9, 200.8)], "short") is None
print("ok  Shooting Star: red confirmation -> entry; green -> none")

# a forming (unfinished) candle never triggers an entry
import time
rows = K(path_rows(hist_down)[:-1] + [(hist_down[-1],) * 4] + tail)
rows[-1][0] = int(time.time() * 1000)
assert P.entry_signal(rows, "long", candle_on=True, chart_on=False) is None
print("ok  forming candle: no entry")
print("pattern checks passed")

# ---- engulfing volume rule (patterns.py): needs >= 1.5x the average of the 20 candles before it ----
def engulf_vol(vol, bullish=True):
    base = [(10.0, 10.1, 9.9, 10.0, 100.0)] * 20
    pair = [(10.0, 10.5, 9.0, 9.2, 100.0), (9.0, 11.0, 8.8, 10.8, vol)] if bullish else \
           [(9.0, 10.0, 8.5, 9.8, 100.0), (10.2, 10.5, 8.8, 8.9, vol)]
    return names(base + pair)

assert "Bullish Engulfing" not in engulf_vol(149.0) and "Bullish Engulfing" in engulf_vol(150.0)
assert "Bearish Engulfing" not in engulf_vol(149.0, False) and "Bearish Engulfing" in engulf_vol(150.0, False)
print("ok  engulfing volume: 149 rejected, 150 accepted (long and short)")
