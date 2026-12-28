"""Checks for the support / resistance rules in patterns.py: candlestick ENTRIES need a
breakout of a pivot level (same rule as gainers_gh / gainers_short); candlestick DETECTION does not.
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

# 4) no location gate for candlestick DETECTION: the engulfing is found with or without a support
#    zone, and wherever its low sits (the S/R gate is applied to entries, see section 5)
base = flat(110, 5) + swing_low_at(100) + flat(110, 5) + swing_low_at(100.1) + flat(110, 6)
engulf = [(100.6, 100.7, 99.9, 100.1, 100.0),      # red candle
          (99.9, 101.6, 99.8, 101.5, 400.0)]       # green engulfing with big volume
got = {r["pattern"] for r in P.candle_patterns(K(base + engulf))}
assert "Bullish Engulfing" in got, got
print("ok  no gate: engulfing at a support zone -> accepted")

no_zone = {r["pattern"] for r in P.candle_patterns(K(flat(110, 40) + engulf))}
assert "Bullish Engulfing" in no_zone, no_zone
print("ok  no gate: same engulfing with no support zone -> accepted")

far = base + [(101.6, 101.7, 101.0, 101.1, 100.0), (101.0, 102.6, 100.9, 102.5, 400.0)]
far_got = {r["pattern"] for r in P.candle_patterns(K(far))}
assert "Bullish Engulfing" in far_got, far_got
print("ok  no gate: engulfing well above support -> accepted")

# 5) candlestick ENTRIES have a location rule: bullish only at support, bearish only at resistance
def support_base():
    # swing low at 95 = support; flat trading at 100 after it
    rows = [(100.0, 100.2, 99.8, 100.0)] * 20
    rows.append((100.0, 100.1, 95.0, 99.9))
    rows += [(100.0, 100.2, 99.8, 100.0)] * 25
    return rows

def resistance_base():
    # swing high at 105 = resistance; flat trading at 100 after it
    rows = [(100.0, 100.2, 99.8, 100.0)] * 20
    rows.append((100.0, 105.0, 99.9, 100.1))
    rows += [(100.0, 100.2, 99.8, 100.0)] * 25
    return rows

def bull_engulf_entry(base, low_red, confirm_close=96.8):
    # red candle (its low = low_red), bullish engulfing with big volume, green confirmation
    rows = base + [(96.0, 96.2, low_red, 95.4, 100.0) if low_red < 99 else (100.4, 100.5, 99.9, 100.0, 100.0),
                   (95.2, 96.6, 95.1, 96.5, 400.0) if low_red < 99 else (99.9, 104.6, 99.8, 104.3, 400.0),
                   (96.5, 97.0, 96.3, confirm_close, 100.0) if low_red < 99 else (104.3, 106.8, 104.2, 106.5, 100.0)]
    return P.entry_signal(K(rows), "long", candle_on=True, chart_on=False)

def bear_engulf_entry(base, high_green, bear_close=103.0):
    # green candle, bearish engulfing with big volume (its high = the pattern high), red confirmation
    if high_green > 101:
        rows = base + [(104.0, 105.0, 103.8, 104.6, 100.0),
                       (104.8, 105.0, 103.5, 103.6, 400.0),
                       (103.5, 103.6, 102.8, bear_close, 100.0)]
    else:
        rows = base + [(99.6, 100.1, 99.5, 100.0, 100.0),
                       (100.1, 100.2, 95.7, 95.9, 400.0),
                       (95.9, 96.0, 94.4, 94.5, 100.0)]
    return P.entry_signal(K(rows), "short", candle_on=True, chart_on=False)

# bullish engulfing whose low sits on the support at 95 -> entry
s_at = bull_engulf_entry(support_base(), 95.0)
assert s_at and s_at["name"] == "Bullish Engulfing" and s_at["kind"] == "candle", s_at
# the same bullish engulfing down at 100 (no support there) -> no entry
assert bull_engulf_entry(support_base(), 99.8) is None
print("ok  bullish candle entry only when the pattern sits at support")

# bearish engulfing whose high sits on the resistance at 105 -> entry
b_at = bear_engulf_entry(resistance_base(), 105.0)
assert b_at and b_at["name"] == "Bearish Engulfing" and b_at["side"] == "bearish", b_at
# the same bearish engulfing with its high at 100.2 (no resistance there) -> no entry
assert bear_engulf_entry(resistance_base(), 100.2) is None
print("ok  bearish candle entry only when the pattern sits at resistance")

# a bullish pattern at resistance is not an entry (wrong side of the rule)
assert bull_engulf_entry(resistance_base(), 99.8) is None
print("ok  bullish pattern at resistance: no entry")

# levels come from the same pivot / ATR method the gainers scripts use
import pivot_breakout as pb
sup, res, thick = pb.levels(K(support_base()))
assert any(abs(L - 95.0) < 1e-9 for L in sup) and thick > 0, (sup, thick)
print("ok  levels: the swing low at 95 is a support level (pivot_breakout.levels)")

print("\nall S/R zone checks passed")
