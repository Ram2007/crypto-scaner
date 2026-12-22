"""Checks for the support / resistance location rule in patterns.py.
Run: python3 test_sr_zones.py"""
import patterns as P


def K(rows):
    """rows of (open, high, low, close[, volume]); default volume 100."""
    return [[i * 900000, r[0], r[1], r[2], r[3], (r[4] if len(r) > 4 else 100.0)] for i, r in enumerate(rows)]


def flat(price, n):
    # tiny steady rise: no equal highs or lows, so no pivots come from this filler
    return [(price + j * 0.001, price + 0.2 + j * 0.001, price - 0.2 + j * 0.001, price + j * 0.001)
            for j in range(n)]


def swing_low_at(price):
    # a clear swing low: lower than 3 candles before and not higher than 3 after
    before = [(price + 3, price + 3.2, price + 2.8, price + 3) for _ in range(3)]
    after = [(price + 3, price + 3.2, price + 2.8, price + 3) for _ in range(3)]
    return before + [(price + 0.5, price + 0.7, price, price + 0.5)] + after


def swing_high_at(price):
    before = [(price - 3, price - 2.8, price - 3.2, price - 3) for _ in range(3)]
    after = [(price - 3, price - 2.8, price - 3.2, price - 3) for _ in range(3)]
    return before + [(price - 0.5, price, price - 0.7, price - 0.5)] + after


# 1) zones: two swing lows at ~100 make a support zone; a lone swing high makes none
rows = flat(110, 5) + swing_low_at(100) + flat(110, 5) + swing_low_at(100.1) + flat(110, 6)
sup, res = P.sr_zones(K(rows))
assert len(sup) == 1 and sup[0]["touches"] == 2, sup
# the plateau tops before each drop are real swing highs, so resistance can only sit near 110
assert all(109 < z["low"] < 111 for z in res), res
assert sup[0]["low"] <= 100.1 and sup[0]["high"] >= 100.0
print("ok  zones: two swing lows within 0.30% form one support zone (2 touches)")

# 2) a single pivot (1 touch) is not a zone
rows1 = flat(110, 5) + swing_low_at(100) + flat(110, 10)
sup1, _ = P.sr_zones(K(rows1))
assert not sup1, sup1
print("ok  zones: a single pivot is not a zone (needs 2 touches)")

# 3) the 50-candle range is not used: the label depends only on zones
assert P._sr_label(100.0, sup, []) == "low"
assert P._sr_label(100.0, [], []) == "mid"
assert P._sr_label(105.0, sup, []) == "mid"
print("ok  label: price inside a support zone -> 'low', no zone -> 'mid'")

# 4) candle gate: a bullish engulfing whose low sits at a support zone is accepted;
#    the same engulfing with no support zone, or far above support, is rejected
base = flat(110, 5) + swing_low_at(100) + flat(110, 5) + swing_low_at(100.1) + flat(110, 6)
engulf = [(100.6, 100.7, 99.9, 100.1, 100.0),      # red candle
          (99.9, 101.6, 99.8, 101.5, 400.0)]       # green engulfing with big volume, low at support
got = {r["pattern"] for r in P.candle_patterns(K(base + engulf))}
assert "Bullish Engulfing" in got, got
print("ok  gate: engulfing with its low at a support zone -> accepted")

no_zone = {r["pattern"] for r in P.candle_patterns(K(flat(110, 40) + engulf))}
assert "Bullish Engulfing" not in no_zone, no_zone
print("ok  gate: same engulfing with no support zone -> rejected")

far = base + [(101.6, 101.7, 101.0, 101.1, 100.0), (101.0, 102.6, 100.9, 102.5, 400.0)]
far_got = {r["pattern"] for r in P.candle_patterns(K(far))}
assert "Bullish Engulfing" not in far_got, far_got
print("ok  gate: engulfing well above support -> rejected")

print("\nall S/R zone checks passed")
