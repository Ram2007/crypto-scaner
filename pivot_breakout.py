"""Pivot / ATR breakout levels (ported from the user's Python indicator).

How it works (same rules as the indicator):
  - A pivot high (resistance) / pivot low (support) is confirmed LEN_R candles after it forms.
    It must be the highest high / lowest low of the LEN_L candles before and the LEN_R after.
  - Level thickness = ZONE_MULT x ATR(14). A new pivot within MERGE_MULT x ATR of an existing
    level is merged into it (not added twice). At most MAX_LEVELS per side (oldest dropped).
  - A level breaks when a candle CLOSE is beyond it by more than its thickness:
      resistance: close > level + thickness  -> breakout (long)
      support:    close < level - thickness  -> breakdown (short)
    A broken level is removed.

Used by gainers_gh.py (resistance breakout), gainers_short.py (support breakdown), and
patterns.py (candlestick location: bullish at support, bearish at resistance; see levels()).
Kline rows: [open_time, open, high, low, close, volume, ...] (strings are fine).
"""

LEN_L = 10
LEN_R = 10
MAX_LEVELS = 5
ATR_LEN = 14
ZONE_MULT = 0.25
MERGE_MULT = 0.5

CANDLES = 200                  # 15m candles to fetch: enough history to build levels
MIN_CANDLES = ATR_LEN + LEN_L + LEN_R + 1


def _atr_series(highs, lows, closes, period=ATR_LEN):
    """Same as pandas ewm(alpha=1/period, adjust=False) on the true range, NaN until `period` values."""
    out = [None] * len(closes)
    alpha = 1.0 / period
    e = None
    for i in range(len(closes)):
        if i == 0:
            tr = highs[0] - lows[0]
        else:
            pc = closes[i - 1]
            tr = max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc))
        e = tr if e is None else e + alpha * (tr - e)
        if i + 1 >= period:
            out[i] = e
    return out


def _is_pivot_high(highs, i):
    if i < LEN_L or i + LEN_R >= len(highs):
        return False
    cur = highs[i]
    return cur > max(highs[i - LEN_L:i]) and cur > max(highs[i + 1:i + LEN_R + 1])


def _is_pivot_low(lows, i):
    if i < LEN_L or i + LEN_R >= len(lows):
        return False
    cur = lows[i]
    return cur < min(lows[i - LEN_L:i]) and cur < min(lows[i + 1:i + LEN_R + 1])


def _add_level(levels, price, tolerance):
    if any(abs(L - price) <= tolerance for L in levels):
        return
    levels.append(price)
    if len(levels) > MAX_LEVELS:
        levels.pop(0)


def _walk(k, side):
    """Run the indicator over all candles. Returns the level broken by the LAST candle, or None.
    side 'long' = resistance breakout, 'short' = support breakdown. If several levels break on the
    same candle, the nearest one is returned."""
    highs = [float(r[2]) for r in k]
    lows = [float(r[3]) for r in k]
    closes = [float(r[4]) for r in k]
    atr = _atr_series(highs, lows, closes)
    res, sup = [], []
    hit = None
    for i in range(len(k)):
        hit = None                              # only the last candle's result is returned
        a = atr[i]
        if a is None:
            continue
        thick = a * ZONE_MULT
        tol = a * MERGE_MULT
        p = i - LEN_R                           # the pivot that becomes confirmed on this candle
        if p >= LEN_L:
            if _is_pivot_high(highs, p):
                _add_level(res, highs[p], tol)
            if _is_pivot_low(lows, p):
                _add_level(sup, lows[p], tol)
        px = closes[i]
        if side == "long":
            hits = [L for L in res if px > L + thick]
            res[:] = [L for L in res if px <= L + thick]
            hit = min(hits) if hits else None
        else:
            hits = [L for L in sup if px < L - thick]
            sup[:] = [L for L in sup if px >= L - thick]
            hit = max(hits) if hits else None
    return hit


def breakout(k, side):
    """Level broken by the latest closed candle, or None.
    side 'long': candle closed above a resistance level by more than its thickness.
    side 'short': candle closed below a support level by more than its thickness."""
    if len(k) < MIN_CANDLES:
        return None
    return _walk(k, side)


def levels(k):
    """Active levels after the latest candle: (support prices, resistance prices, thickness).
    Same pivot / ATR rules as breakout(). A level is dropped once a candle closes beyond it by more
    than its thickness. Thickness is the latest candle's ZONE_MULT x ATR. Too little history -> ([], [], 0.0)."""
    if len(k) < MIN_CANDLES:
        return [], [], 0.0
    highs = [float(r[2]) for r in k]
    lows = [float(r[3]) for r in k]
    closes = [float(r[4]) for r in k]
    atr = _atr_series(highs, lows, closes)
    res, sup = [], []
    for i in range(len(k)):
        a = atr[i]
        if a is None:
            continue
        thick, tol = a * ZONE_MULT, a * MERGE_MULT
        p = i - LEN_R
        if p >= LEN_L:
            if _is_pivot_high(highs, p):
                _add_level(res, highs[p], tol)
            if _is_pivot_low(lows, p):
                _add_level(sup, lows[p], tol)
        px = closes[i]
        res[:] = [L for L in res if px <= L + thick]
        sup[:] = [L for L in sup if px >= L - thick]
    last = atr[-1]
    return sup, res, (last * ZONE_MULT if last is not None else 0.0)
