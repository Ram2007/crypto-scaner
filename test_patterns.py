"""Checks for patterns.py. Run: python3 test_patterns.py"""
import patterns as P


def K(rows):
    """rows of (open, high, low, close[, volume]) -> Binance-style kline lists (default volume 100)."""
    return [[i, r[0], r[1], r[2], r[3], (r[4] if len(r) > 4 else 100.0)] for i, r in enumerate(rows)]


def candle_names(rows):
    return {r["pattern"] for r in P.candle_patterns(K(rows))}


def expect_candle(rows, name):
    if "Engulfing" in name:          # engulfing needs 20 candles of history and 1.5x volume
        rows = [(10.0, 10.1, 9.9, 10.0)] * 20 + list(rows)
        rows[-1] = tuple(rows[-1][:4]) + (200.0,)
    got = candle_names(rows)
    assert name in got, f"expected {name}, got {got}"
    print(f"ok  {name:22s} {sorted(got)}")


def path_rows(prices):
    """Turn a list of closes into candles (open = previous close)."""
    rows = []
    prev = prices[0]
    for c in prices:
        o = prev
        rows.append((o, max(o, c) + 0.1, min(o, c) - 0.1, c))
        prev = c
    return rows


def legs(points, steps):
    """Piecewise-linear close path through points, `steps` bars per leg."""
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        for s in range(1, steps + 1):
            out.append(a + (b - a) * s / steps)
    return out


# ---- candlestick: two candles ----
expect_candle([(10, 10.5, 9, 9.2), (9, 11, 8.8, 10.8)], "Bullish Engulfing")
expect_candle([(10, 10.5, 9, 9.2), (9.7, 10.2, 8.0, 10.1)], "Hammer")
expect_candle([(10, 10.5, 9, 9.2), (8.8, 10.2, 8.7, 9.9)], "Piercing Pattern")
expect_candle([(10, 10.5, 9.0, 9.2), (9.0, 10.2, 8.99, 10.0)], "Tweezer Bottom")
expect_candle([(12, 12.5, 9.0, 9.2), (10, 11.0, 9.8, 10.8)], "Bullish Harami")
expect_candle([(9.0, 10.0, 8.5, 9.8), (10.2, 10.5, 8.8, 8.9)], "Bearish Engulfing")
expect_candle([(9.0, 10.0, 8.5, 9.8), (10.2, 10.3, 9.3, 9.3)], "Dark Cloud Cover")
expect_candle([(9.0, 11.0, 8.5, 10.9), (10.8, 11.0, 10.0, 10.0)], "Tweezer Top")
expect_candle([(10.0, 12.0, 9.5, 11.8), (11.5, 11.6, 10.6, 10.7)], "Bearish Harami")
expect_candle([(9.0, 10.0, 8.5, 9.8), (9.6, 9.95, 8.0, 9.9)], "Hanging Man")
expect_candle([(9.0, 10.0, 8.5, 9.8), (9.6, 11.6, 9.55, 9.9)], "Shooting Star")
expect_candle([(10, 10.5, 9, 9.2), (9.2, 11.0, 9.15, 9.6)], "Inverted Hammer")

# ---- candlestick: doji family and spinning top ----
expect_candle([(10, 10.5, 9, 9.2), (10.0, 10.1, 8.0, 10.0)], "Dragonfly Doji")
expect_candle([(10, 10.5, 9, 9.2), (10.0, 11.0, 9.9, 10.0)], "Gravestone Doji")
expect_candle([(10, 10.5, 9, 9.2), (10.0, 11.0, 9.0, 10.0)], "Doji")
expect_candle([(10, 10.5, 9, 9.2), (10.0, 10.9, 9.1, 10.3)], "Spinning Top")

# ---- candlestick: three candles ----
expect_candle([(12, 12.2, 9.8, 10.0), (9.8, 10.1, 9.5, 9.9), (10, 11.6, 9.9, 11.4)], "Morning Star")
expect_candle([(10, 12.2, 9.8, 12.0), (12.1, 12.3, 11.9, 12.1), (12.0, 12.1, 9.9, 10.0)], "Evening Star")
expect_candle([(10, 11, 9.9, 10.9), (10.5, 11.8, 10.4, 11.7), (11.2, 12.8, 11.1, 12.6)], "Three White Soldiers")
expect_candle([(12, 12.1, 10.9, 11.0), (11.5, 11.6, 10.6, 10.7), (10.8, 10.9, 9.5, 9.6)], "Three Black Crows")

# ---- chart: double bottom, confirmed (close above the neckline) ----
prices = legs([100, 90, 98, 90.5, 99], steps=10)
res = P.chart_patterns(K(path_rows(prices)))
print("chart double bottom:", res)
assert any(r["pattern"] == "Double Bottom" and r["status"] == "confirmed" for r in res)

# ---- chart: ascending triangle, flat top with rising lows ----
prices = legs([100, 110, 102, 110, 104, 110, 106, 110, 108, 111], steps=8)
res = P.chart_patterns(K(path_rows(prices)))
print("chart ascending triangle:", res)

print("all checks passed")


# ---------- location rule for candlesticks: bullish only near lows ----------
def candles_with_history(history_closes, tail_rows):
    rows, prev = [], history_closes[0]
    for c in history_closes:
        o = prev
        rows.append((o, max(o, c) + 0.1, min(o, c) - 0.1, c))
        prev = c
    return K(rows + tail_rows)


def zigzag(points, steps):
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        for s in range(1, steps + 1):
            out.append(a + (b - a) * s / steps)
    return out


hammer_tail = [(200.5, 200.6, 199.4, 199.5),   # bearish candle first (hammer needs a down candle)
               (199.0, 199.9, 193.0, 199.8)]   # hammer, low 193
rising = zigzag([100, 200], 48)                # 50 closes rising from 100 to 200
rejected = candles_with_history(rising, hammer_tail)
P.ZONE_GATE_ENABLED = False
shape = {r["pattern"] for r in P.candle_patterns(rejected)}
P.ZONE_GATE_ENABLED = True
gated = {r["pattern"] for r in P.candle_patterns(rejected)}
assert "Hammer" in shape and "Hammer" not in gated, (shape, gated)
print(f"ok  Hammer at top of range rejected  (gate off {sorted(shape)}, gate on {sorted(gated)})")

falling = zigzag([200, 100], 48)               # 50 closes falling from 200 to 100
near_low_tail = [(100.5, 100.6, 99.4, 99.5),
                 (100.0, 100.9, 97.0, 100.8)]   # hammer, low 97 = bottom of the range
accepted = {r["pattern"] for r in P.candle_patterns(candles_with_history(falling, near_low_tail))}
assert "Hammer" in accepted, accepted
print(f"ok  Hammer at bottom of range accepted  {sorted(accepted)}")

# bearish patterns are not location-gated: a hanging man at the top still fires
hang_tail = [(199.4, 200.6, 199.3, 200.5),     # bullish candle first
             (199.9, 200.7, 194.5, 200.6)]     # hanging man: small body, long lower shadow
hang = {r["pattern"] for r in P.candle_patterns(candles_with_history(rising, hang_tail))}
assert "Hanging Man" in hang, hang
print(f"ok  Hanging Man at top of range still fires  {sorted(hang)}")

print("candlestick location checks passed")


# ---------- engulfing body rule: engulfing body >= 1.5 x the engulfed candle's body ----------
def engulf_case(rows):
    rows = [(10.0, 10.1, 9.9, 10.0)] * 20 + list(rows)
    rows[-1] = tuple(rows[-1][:4]) + (200.0,)
    return {r["pattern"] for r in P.candle_patterns(K(rows))}


# previous bearish body 9.2 -> 10.0 = 0.8 ; engulfing bullish body 1.8 (2.25x): accepted
assert "Bullish Engulfing" in engulf_case([(10.0, 10.5, 9.0, 9.2), (9.0, 11.0, 8.8, 10.8)])
# engulfing body 1.0 (1.25x the 0.8 body): rejected
assert "Bullish Engulfing" not in engulf_case([(10.0, 10.5, 9.0, 9.2), (9.0, 10.2, 8.8, 10.0)])
print("ok  bullish engulfing pattern: body 2.25x accepted, 1.25x rejected")
