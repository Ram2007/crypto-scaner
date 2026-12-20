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


THREE_LONG = {"Morning Star", "Three White Soldiers"}
THREE_SHORT = {"Evening Star", "Three Black Crows"}


def expect(rows, name):
    if name in THREE_LONG or name in THREE_SHORT:
        # three-candle patterns must sit inside the bottom / top third of the 50-candle range
        if name in THREE_LONG:
            hist, d = zigzag([200, 100], 47), 100 - min(r[2] for r in rows)
        else:
            hist, d = zigzag([100, 200], 47), 200 - max(r[1] for r in rows)
        rows = path_rows(hist) + [tuple(x + d for x in r) for r in rows]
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

# ---- location rule: three-candle patterns and chart patterns only ----
def with_history(closes, tail):
    return K(path_rows(closes) + tail)

rising = zigzag([100, 200], 48)      # ends at the top of the 50-candle range
falling = zigzag([200, 100], 48)     # ends at the bottom
midrange = zigzag([100, 200, 150], 24)

def found(hist, tail):
    return {r["pattern"] for r in P.candle_patterns(with_history(hist, tail))}

def shift(rows, d):
    return [tuple(x + d for x in r) for r in rows]

morning = [(103.0, 103.2, 100.8, 101.0), (100.8, 101.1, 100.5, 100.9), (101.0, 102.6, 100.9, 102.4)]
soldiers = [(100.0, 101.1, 99.9, 101.0), (100.6, 102.0, 100.5, 101.9), (101.4, 103.0, 101.3, 102.8)]
evening = [(197.0, 199.4, 196.8, 199.0), (199.1, 199.5, 198.9, 199.2), (199.0, 199.1, 196.9, 197.2)]
crows = [(201.5, 201.6, 199.9, 200.0), (200.6, 200.7, 198.9, 199.0), (199.6, 199.7, 197.9, 198.0)]
LONGS = {"Morning Star": morning, "Three White Soldiers": soldiers}
SHORTS = {"Evening Star": evening, "Three Black Crows": crows}

for name, tail in LONGS.items():
    assert name in found(falling, tail), name                       # at the bottom of the range
    assert name not in found(rising, shift(tail, 98)), name         # at the top: rejected
    assert name not in found(midrange, shift(tail, 49)), name       # in the middle: rejected
for name, tail in SHORTS.items():
    assert name in found(rising, tail), name                        # at the top of the range
    assert name not in found(falling, shift(tail, -98)), name       # at the bottom: rejected
    assert name not in found(midrange, shift(tail, -49)), name      # in the middle: rejected
print("ok  three-candle patterns: longs only in the bottom third, shorts only in the top third")
# all three candles must sit INSIDE the third: reaching into it is not enough for three-candle patterns
hi50, lo50 = P._range(with_history(falling, shift(morning, 28)))
edge = lo50 + (hi50 - lo50) / 3                                   # top edge of the bottom third
inside = shift(morning, 28)                                       # whole pattern below the edge
straddle = shift(morning, 31)                                     # low inside the third, high above it
assert max(r[1] for r in inside) < edge < max(r[1] for r in straddle) and min(r[2] for r in straddle) < edge
assert "Morning Star" in found(falling, inside) and "Morning Star" not in found(falling, straddle)
inside_s = shift(evening, -28)
straddle_s = shift(evening, -31)
assert "Evening Star" in found(rising, inside_s) and "Evening Star" not in found(rising, straddle_s)
print("ok  three-candle patterns: a pattern that only partly reaches into the third is rejected")


# Hammer, Shooting Star and the engulfing patterns: only near the lowest low / highest high (within 15% of the range)
hammer_top = [(200.5, 200.6, 199.4, 199.5), (199.0, 199.9, 193.0, 199.8)]
hammer_low = [(100.5, 100.6, 99.4, 99.5), (99.0, 99.9, 93.0, 99.8)]
hammer_third = shift(hammer_low, 30)      # inside the bottom third but not near the low
star_low = [(100.0, 100.4, 99.9, 100.3), (100.2, 104.0, 100.1, 100.7)]
star_top = [(199.5, 200.6, 199.3, 200.5), (199.5, 204.0, 199.5, 200.0)]
star_third = shift(star_top, -30)         # inside the top third but not near the high
star_mid = [(150.5, 151.0, 150.3, 150.9), (150.4, 154.0, 150.4, 150.8)]
assert "Hammer" in found(falling, hammer_low) and "Hammer" not in found(rising, hammer_top)
assert "Hammer" not in found(falling, hammer_third) and "Hammer" not in found(midrange, shift(hammer_low, 50))
assert "Shooting Star" in found(rising, star_top) and "Shooting Star" not in found(falling, star_low)
assert "Shooting Star" not in found(rising, star_third) and "Shooting Star" not in found(rising, star_mid)
print("ok  hammer / shooting star only at the lowest low / highest high (approximately)")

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

# ---- engulfing volume rule (patterns.py): needs >= 1.5x the average of the 20 candles before it ----
def engulf_vol(vol, bullish=True):
    base = [(10.0, 10.1, 9.9, 10.0, 100.0)] * 20
    pair = [(10.0, 10.5, 9.0, 9.2, 100.0), (9.0, 11.0, 8.8, 10.8, vol)] if bullish else \
           [(9.0, 10.0, 8.5, 9.8, 100.0), (10.2, 10.5, 8.8, 8.9, vol)]
    return names(base + pair)

assert "Bullish Engulfing" not in engulf_vol(149.0) and "Bullish Engulfing" in engulf_vol(150.0)
assert "Bearish Engulfing" not in engulf_vol(149.0, False) and "Bearish Engulfing" in engulf_vol(150.0, False)
print("ok  engulfing volume: 149 rejected, 150 accepted (long and short)")

# ---- engulfing patterns follow the location rule too ----
def eng(hist, tail, vol=200.0):
    """history + a 2-candle tail; the engulfing candle gets volume vol, everything else 100."""
    rows = path_rows(hist) + list(tail)
    k = [[i * 900000, r[0], r[1], r[2], r[3], (vol if i == len(rows) - 1 else 100.0)] for i, r in enumerate(rows)]
    return {r["pattern"] for r in P.candle_patterns(k)}

bull_eng = [(101.0, 101.5, 100.0, 100.2), (100.0, 102.0, 99.8, 101.8)]
bear_eng = [(199.0, 200.0, 198.5, 199.8), (200.2, 200.5, 198.8, 198.9)]
assert "Bullish Engulfing" in eng(falling, bull_eng) and "Bullish Engulfing" not in eng(rising, shift(bull_eng, 98))
assert "Bearish Engulfing" in eng(rising, bear_eng) and "Bearish Engulfing" not in eng(falling, shift(bear_eng, -98))
assert "Bullish Engulfing" not in eng(falling, shift(bull_eng, 30))     # inside the bottom third, not near the low
assert "Bearish Engulfing" not in eng(rising, shift(bear_eng, -30))     # inside the top third, not near the high
print("ok  engulfing: long only at the low, short only at the high (approximately, within 15% of the range)")
print("pattern checks passed")

# ---- confirmation: 1m market structure (HH+HL / LH+LL) AND 5m EMA 9 vs EMA 20 ----
def kk(rows, step):
    return [[i * step, o, h, l, c, 100.0] for i, (o, h, l, c) in enumerate(rows)]

def ramp(a, b, n):
    out, prev = [], a
    for i in range(1, n + 1):
        c = a + (b - a) * i / n
        out.append((prev, max(prev, c) + 0.03, min(prev, c) - 0.03, c))
        prev = c
    return out

# --- 1m structure: 10 candles = older 5 + newer 5 ---
m1_up = kk([(10.0, 10.2, 9.9, 10.1), (10.1, 10.3, 10.0, 10.2), (10.2, 10.3, 10.0, 10.1), (10.1, 10.3, 10.0, 10.2), (10.2, 10.3, 10.0, 10.2),   # older half
            (10.2, 10.5, 10.1, 10.4), (10.4, 10.6, 10.3, 10.5), (10.5, 10.7, 10.3, 10.6), (10.6, 10.8, 10.4, 10.7), (10.7, 10.9, 10.5, 10.8)], 60000)  # newer: HH + HL, green
assert P.structure_1m_ok(m1_up, "long") and not P.structure_1m_ok(m1_up, "short")
m1_down = kk([(10.8, 10.9, 10.6, 10.7), (10.7, 10.8, 10.5, 10.6), (10.6, 10.7, 10.4, 10.5), (10.5, 10.7, 10.4, 10.6), (10.6, 10.7, 10.4, 10.5),
              (10.5, 10.5, 10.2, 10.3), (10.3, 10.4, 10.1, 10.2), (10.2, 10.3, 10.0, 10.1), (10.1, 10.2, 9.9, 10.0), (10.0, 10.1, 9.7, 9.8)], 60000)  # LH + LL, red
assert P.structure_1m_ok(m1_down, "short") and not P.structure_1m_ok(m1_down, "long")
hh_only = m1_up[:5] + kk([(10.2, 10.6, 9.8, 10.4), (10.4, 10.7, 9.7, 10.5), (10.5, 10.8, 9.9, 10.6), (10.6, 10.9, 10.0, 10.7), (10.7, 11.0, 10.1, 10.8)], 60000)  # HH but lower low
assert not P.structure_1m_ok(hh_only, "long")
last_red = m1_up[:9] + kk([(10.8, 10.9, 10.5, 10.6)], 60000)                # HH + HL but the latest 1m candle is red
assert not P.structure_1m_ok(last_red, "long")
assert not P.structure_1m_ok(m1_up[:8], "long")                             # fewer than 10 closed 1m candles
print("ok  1m structure: HH+HL (long) / LH+LL (short) with a matching last candle")

# --- 5m EMA: EMA 9 > EMA 20 for longs, < for shorts (needs 30 closed 5m candles) ---
k5_up, k5_down = kk(ramp(10.0, 12.0, 40), 300000), kk(ramp(12.0, 10.0, 40), 300000)
assert P.ema_5m_ok(k5_up, "long") and not P.ema_5m_ok(k5_up, "short")
assert P.ema_5m_ok(k5_down, "short") and not P.ema_5m_ok(k5_down, "long")
sag = kk(ramp(14.0, 10.0, 30) + ramp(10.0, 10.8, 6), 300000)               # long fall, only a small bounce: EMA 9 still < EMA 20
assert not P.ema_5m_ok(sag, "long")
assert not P.ema_5m_ok(k5_up[:20], "long")                                  # fewer than 30 closed 5m candles
print("ok  5m EMA: EMA 9 > EMA 20 (long) / EMA 9 < EMA 20 (short)")

assert P.STRUCT_PATTERNS == {"Hammer", "Shooting Star", "Bullish Engulfing", "Bearish Engulfing", "Morning Star",
                             "Evening Star", "Three White Soldiers", "Three Black Crows"}
assert P.SKIP_1M_STRUCTURE == {"Bullish Engulfing", "Bearish Engulfing"} and P.SKIP_1M_STRUCTURE <= P.STRUCT_PATTERNS
print("ok  confirmation applies to all eight patterns; the 1m structure check is skipped for the two-candle engulfing patterns")
print("confirmation checks passed")

# ---- BTC 15m check (all eight candlestick patterns): EMA 9/21, close vs EMA 20, RSI 50, EMA 20/50 ----
def btc(prices):
    return [[i * 900000, p, p + 5, p - 5, p, 100.0] for i, p in enumerate(prices)]

up_p = [60000 + i * 20 for i in range(80)]                  # steady rise
down_p = [62000 - i * 20 for i in range(80)]                # steady fall
assert P.btc_15m_ok(btc(up_p), "long") and not P.btc_15m_ok(btc(up_p), "short")
assert P.btc_15m_ok(btc(down_p), "short") and not P.btc_15m_ok(btc(down_p), "long")
# a dip below EMA 20 on the last candle: long rejected (close < EMA 20) even though EMA 9 / EMA 20 / RSI trend up
dip = up_p[:-1] + [up_p[-2] - 500]
assert not P.btc_15m_ok(btc(dip), "long")
# a bounce after a long fall: EMA 20 is still below EMA 50 (and RSI is not above 50), so a long is rejected
bounce = [62000 - i * 20 for i in range(70)] + [60600 + i * 25 for i in range(10)]
assert not P.btc_15m_ok(btc(bounce), "long")
print("ok  BTC 15m: long needs EMA9>EMA21, close>EMA20, RSI>50, EMA20>EMA50; short is the mirror")
assert not P.btc_15m_ok(btc(up_p[:40]), "long")             # fewer than 60 closed BTC 15m candles
print("btc checks passed")
