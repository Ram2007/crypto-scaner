"""Candlestick and chart pattern detection, and the pattern entry rule used by the scanners.

Candlestick patterns detected (only these eight):
  bullish: Bullish Engulfing, Hammer, Morning Star, Three White Soldiers
  bearish: Bearish Engulfing, Shooting Star, Evening Star, Three Black Crows
  Hammer, Shooting Star and the engulfing patterns wait for the next 15m candle to close in their
  direction; the star / soldiers / crows patterns enter at the close of the completing candle.
Chart patterns are unchanged.

Input: Binance-style klines, oldest first: [open_time, open, high, low, close, ...].

Location rule (last RANGE_BARS = 50 candles, split into thirds), for ALL eight candlestick patterns
and for chart patterns:
  - one- and two-candle patterns (Hammer, Shooting Star, Bullish / Bearish Engulfing): only at the
    extremes, approximately: longs when the pattern's low is within EXTREME_FRAC (15%) of the 50-candle
    range from the lowest low, shorts when its high is within 15% of the range from the highest high;
  - three-candle patterns (Morning Star, Three White Soldiers, Evening Star, Three Black Crows): ALL
    three candles must sit inside the third (longs: the pattern's highest high is still within the
    bottom third; shorts: its lowest low is still within the top third);
  - chart patterns: longs need their key low in the bottom third, shorts their key high in the top third;
  - nothing is taken in the middle third.
  - engulfing patterns (bullish and bearish): the engulfing candle's body must be at least 1.5 x the
    engulfed candle's body, and its volume at least 1.5 x the average of the 20 candles before it.
  - candlestick entries are taken only on a finished candle (close time has passed).
  - symmetrical triangle: judged by the direction it breaks (up = bullish rule, down = bearish rule).

Entry rule (entry_signal):
  - candlestick patterns: the pattern completes on the latest closed 15m candle. No 1h
    swing check and no 5m indicator check.
  - chart patterns: breakout, then retest, then confirmation. The breakout candle needs volume at
    least 1.5 x the average of the 20 candles before it; price must come back to touch the level;
    the latest candle must close bullish (long) or bearish (short) beyond the level. Entry is at
    that confirmation close. The previous 15m close must be on the
    other side of the level from the latest close (long: previous close <= level < latest
    close; short: previous close >= level > latest close). Forming patterns never trade.
Two- and three-candle patterns (engulfing, stars, soldiers, crows) are additionally confirmed by the
1m market structure (structure_1m_ok) + 5m EMA 9/20 trend (ema_5m_ok), checked by the scanners at entry time.
This module does not place orders. The scanners call entry_signal() and decide.
"""

import time

# ---------- candlestick thresholds (fractions of a candle's high-low range) ----------
TOL_PCT = 0.003        # "nearly equal" highs/lows: within 0.3% of price (tweezers)
SMALL_BODY = 0.30
DOJI_BODY = 0.10
LONG_SHADOW = 0.60
SHORT_SHADOW = 0.10
LARGE_BODY = 0.50
HARAMI_SMALL = 0.50

# ---------- chart thresholds ----------
PIVOT_N = 3            # bars each side to confirm a double / head & shoulders swing point
CHART_BARS = 120
RECENT_PIVOT = 60      # double / H&S swing points must be within this many bars of the last candle
TRIANGLE_BARS = 30     # window for triangle and wedge trend lines
PAT_PCT = 0.03
SHOULDER_PCT = 0.05
MIN_SWING = 0.02
FLAT_PCT = 0.01

# ---------- location rule ----------
RANGE_BARS = 50

# ---------- confirmed candlestick entries ----------
# One-candle and two-candle patterns wait for the next candle to close in their direction
# (green for bullish, red for bearish). The entry is at that confirmation candle's close.
CONFIRM_PATTERNS = {
    "Hammer": "bullish", "Bullish Engulfing": "bullish",
    "Shooting Star": "bearish", "Bearish Engulfing": "bearish",
}


# ---------- engulfing body rule ----------
ENGULF_BODY_MULT = 1.5     # engulfing body >= 1.5 x the engulfed candle's body

# ---------- engulfing volume rule ----------
ENGULF_VOLUME_MULT = 1.5   # engulfing candle volume >= 1.5 x the average of the 20 candles before it
ENGULF_VOL_LOOKBACK = 20

# ---------- chart-pattern breakout volume rule ----------
BREAKOUT_VOLUME_MULT = 1.5   # breakout candle volume >= 1.5 x the average of the 20 candles before it
BREAKOUT_VOL_LOOKBACK = 20
ZONE_FRAC = 1 / 3

# ---------- 5m market structure confirmation (two- and three-candle patterns) ----------
EMA_5M_FAST = 9           # 5m EMA trend filter: EMA 9 above EMA 20 (long) / below (short)
EMA_5M_SLOW = 20
EMA_5M_MIN = 30           # closed 5m candles needed for a stable EMA 20
BTC_REQUIRE_EMA20_50 = True   # BTC 15m check also needs EMA 20 above (long) / below (short) EMA 50
BTC_RSI_PERIOD = 14
BTC_15M_MIN = 60              # closed BTC 15m candles needed (EMA 50 + RSI warm-up)
STRUCT_1M_BARS = 10        # last 10 closed 1m candles = an older half of 5 and a newer half of 5
STRUCT_PATTERNS = {        # patterns that must also pass structure_1m_ok, ema_5m_ok and btc_15m_ok at entry time
    "Hammer", "Shooting Star", "Bullish Engulfing", "Bearish Engulfing",
    "Morning Star", "Evening Star", "Three White Soldiers", "Three Black Crows",
}
SKIP_1M_STRUCTURE = {"Bullish Engulfing", "Bearish Engulfing"}   # two-candle patterns: no 1m structure check (5m EMA and BTC 15m still apply)
EXTREME_FRAC = 0.15        # Hammer / Shooting Star / engulfing: must be within 15% of the 50-candle range from its low / high
ZONE_GATE_ENABLED = True   # tests switch this off to confirm a shape is detected before the gate


def _range(k):
    rows = k[-RANGE_BARS:]
    return max(float(r[2]) for r in rows), min(float(r[3]) for r in rows)


def _zone(price, hi, lo):
    if hi <= lo:
        return "mid"
    pos = (price - lo) / (hi - lo)
    if pos <= ZONE_FRAC:
        return "low"
    if pos >= 1 - ZONE_FRAC:
        return "high"
    return "mid"


def _engulf_volume_ok(k, i):
    """Volume of candle i is at least ENGULF_VOLUME_MULT x the average of the ENGULF_VOL_LOOKBACK
    candles before it. Not enough history -> False."""
    if i < ENGULF_VOL_LOOKBACK:
        return False
    prev = [float(r[5]) for r in k[i - ENGULF_VOL_LOOKBACK:i]]
    avg = sum(prev) / len(prev)
    return avg > 0 and float(k[i][5]) >= ENGULF_VOLUME_MULT * avg


def _volume_ok_at(k, i, mult, lookback):
    """Volume of candle i is at least mult x the average of the lookback candles before it."""
    if i < lookback:
        return False
    prev = [float(r[5]) for r in k[i - lookback:i]]
    avg = sum(prev) / len(prev)
    return avg > 0 and float(k[i][5]) >= mult * avg


# ---------- retest rule for chart-pattern entries ----------
RETEST_TOL = 0.003        # a retest is a candle that reaches within 0.3% of the level
RETEST_LOOKBACK = 20      # the breakout candle must be within this many candles of the latest one


def _retest_entry(k, want, lvl):
    """Retest entry for a chart pattern. True when all of these hold:
      1. a breakout candle closed through the level, with volume >= BREAKOUT_VOLUME_MULT x average;
      2. after it, price came back to touch the level (within RETEST_TOL);
      3. no candle after the breakout closed through the level beyond RETEST_TOL;
      4. the latest candle is the confirmation: bullish body closing above the level (long),
         or bearish body closing below the level (short)."""
    last = len(k) - 1
    up = want == "bullish"
    o = lambda i: float(k[i][1])
    h = lambda i: float(k[i][2])
    l = lambda i: float(k[i][3])
    c = lambda i: float(k[i][4])
    if up:
        touch = lambda i: l(i) <= lvl * (1 + RETEST_TOL)
        invalid = lambda i: c(i) < lvl * (1 - RETEST_TOL)
    else:
        touch = lambda i: h(i) >= lvl * (1 - RETEST_TOL)
        invalid = lambda i: c(i) > lvl * (1 + RETEST_TOL)
    for j in range(last - 1, max(1, last - RETEST_LOOKBACK), -1):
        crossed = (c(j - 1) <= lvl < c(j)) if up else (c(j - 1) >= lvl > c(j))
        if not crossed or not _volume_ok_at(k, j, BREAKOUT_VOLUME_MULT, BREAKOUT_VOL_LOOKBACK):
            continue
        retested, failed = False, False
        for i in range(j + 1, last):
            if invalid(i):
                failed = True
                break
            if touch(i):
                retested = True
        if failed or not retested:
            continue
        if up:
            confirmed = c(last) > o(last) and c(last) > lvl
        else:
            confirmed = c(last) < o(last) and c(last) < lvl
        if confirmed and not invalid(last):
            return True
    return False


def _breakout_volume_ok(k):
    """Volume of the latest candle (the breakout candle) is at least BREAKOUT_VOLUME_MULT x the
    average of the BREAKOUT_VOL_LOOKBACK candles before it. Not enough history -> False."""
    i = len(k) - 1
    if i < BREAKOUT_VOL_LOOKBACK:
        return False
    prev = [float(r[5]) for r in k[i - BREAKOUT_VOL_LOOKBACK:i]]
    avg = sum(prev) / len(prev)
    return avg > 0 and float(k[i][5]) >= BREAKOUT_VOLUME_MULT * avg


def _ohlc(k, i):
    r = k[i]
    return float(r[1]), float(r[2]), float(r[3]), float(r[4])


# =====================================================================
# Candlestick patterns
# =====================================================================

def candle_patterns(k):
    """Patterns that end on the LAST candle of k. Each result:
    {"pattern", "side", "status": "", "bars": 1-3, "stop": lowest low of the pattern
    (bullish) or highest high (bearish)}. Bullish results must sit at the lows."""
    if len(k) < 2:
        return []
    hi50, lo50 = _range(k)
    i = len(k) - 1
    o, h, l, c = _ohlc(k, i)
    rng = h - l
    if rng <= 0:
        return []
    body = abs(c - o)
    up = h - max(o, c)
    lo = min(o, c) - l
    po, ph, pl, pc = _ohlc(k, i - 1)
    pbody = abs(pc - po)
    out = []

    def add(name, side, bars, pat_low, pat_high, whole=False, extreme=False):
        # location rule (thirds of the last 50 candles): longs only in the bottom third, shorts only in
        # the top third. one- and two-candle patterns: the pattern only has to reach into the third;
        # three-candle patterns (whole=True): ALL three candles must sit inside the third.
        if side == "bullish":
            if ZONE_GATE_ENABLED and extreme:
                if hi50 <= lo50 or (pat_low - lo50) / (hi50 - lo50) > EXTREME_FRAC:
                    return
            elif ZONE_GATE_ENABLED and _zone(pat_high if whole else pat_low, hi50, lo50) != "low":
                return
            stop = pat_low
        else:
            if ZONE_GATE_ENABLED and extreme:
                if hi50 <= lo50 or (hi50 - pat_high) / (hi50 - lo50) > EXTREME_FRAC:
                    return
            elif ZONE_GATE_ENABLED and _zone(pat_low if whole else pat_high, hi50, lo50) != "high":
                return
            stop = pat_high
        out.append({"pattern": name, "side": side, "status": "", "bars": bars, "stop": stop})

    prev_bear = pc < po
    prev_bull = pc > po
    cur_bull = c > o
    cur_bear = c < o

    doji = body <= DOJI_BODY * rng
    small_real = body <= SMALL_BODY * rng and not doji
    long_lo = lo >= LONG_SHADOW * rng
    long_up = up >= LONG_SHADOW * rng
    short_lo = lo <= SHORT_SHADOW * rng
    short_up = up <= SHORT_SHADOW * rng

    # ---- one candle ----
    if small_real and long_lo and short_up and prev_bear:
        add("Hammer", "bullish", 1, l, h, extreme=True)
    if small_real and long_up and short_lo and prev_bull:
        add("Shooting Star", "bearish", 1, l, h, extreme=True)

    # ---- two candles ----
    pair_lo, pair_hi = min(l, pl), max(h, ph)
    if prev_bear and cur_bull:
        if o <= pc and c >= po and body >= ENGULF_BODY_MULT * pbody and _engulf_volume_ok(k, i):
            add("Bullish Engulfing", "bullish", 2, pair_lo, pair_hi, extreme=True)
    if prev_bull and cur_bear:
        if o >= pc and c <= po and body >= ENGULF_BODY_MULT * pbody and _engulf_volume_ok(k, i):
            add("Bearish Engulfing", "bearish", 2, pair_lo, pair_hi, extreme=True)

    # ---- three candles ----
    if i >= 2:
        o1, h1, l1, c1 = _ohlc(k, i - 2)
        o2, h2, l2, c2 = po, ph, pl, pc
        rng1, rng2 = h1 - l1, h2 - l2
        body1, body2 = abs(c1 - o1), abs(c2 - o2)
        first_large = rng1 > 0 and body1 >= LARGE_BODY * rng1
        mid_small = rng2 > 0 and body2 <= SMALL_BODY * rng2
        mid1 = (o1 + c1) / 2
        tri_lo, tri_hi = min(l1, l2, l), max(h1, h2, h)
        if c1 < o1 and first_large and mid_small and cur_bull and c > mid1:
            add("Morning Star", "bullish", 3, tri_lo, tri_hi, whole=True)
        if c1 > o1 and first_large and mid_small and cur_bear and c < mid1:
            add("Evening Star", "bearish", 3, tri_lo, tri_hi, whole=True)
        if c1 > o1 and c2 > o2 and c > o and c2 > c1 and c > c2 \
                and min(o1, c1) <= o2 <= max(o1, c1) and min(o2, c2) <= o <= max(o2, c2):
            add("Three White Soldiers", "bullish", 3, tri_lo, tri_hi, whole=True)
        if c1 < o1 and c2 < o2 and c < o and c2 < c1 and c < c2 \
                and min(o1, c1) <= o2 <= max(o1, c1) and min(o2, c2) <= o <= max(o2, c2):
            add("Three Black Crows", "bearish", 3, tri_lo, tri_hi, whole=True)
    return out


# =====================================================================
# Chart patterns
# =====================================================================

def _pivots(vals, n, high):
    out = []
    for j in range(n, len(vals) - n):
        seg = vals[j - n:j + n + 1]
        left = vals[j - n:j]
        if high and vals[j] == max(seg) and vals[j] > max(left):
            out.append((j, vals[j]))
        elif not high and vals[j] == min(seg) and vals[j] < min(left):
            out.append((j, vals[j]))
    return out


def _fit(pts):
    m = len(pts)
    sx = sum(x for x, _ in pts)
    sy = sum(y for _, y in pts)
    sxx = sum(x * x for x, _ in pts)
    sxy = sum(x * y for x, y in pts)
    den = m * sxx - sx * sx
    if den == 0:
        return 0.0, sy / m
    slope = (m * sxy - sx * sy) / den
    return slope, (sy - slope * sx) / m


def chart_patterns(k):
    """Chart patterns in the last CHART_BARS candles. Each result:
    pattern, side, status (forming / confirmed / breakout / breakdown), zone,
    line (name of the level that matters: 'neckline', 'resistance line', ...),
    level (that level's price on the latest candle), stop (key low for bullish,
    key high for bearish), span (open time of the first pattern candle, open time of
    the latest candle), lines (segments [t0, p0, t1, p1] to draw)."""
    if len(k) < 30:
        return []
    k = k[-CHART_BARS:]
    n = len(k)
    last = n - 1
    H = [float(r[2]) for r in k]
    L = [float(r[3]) for r in k]
    C = [float(r[4]) for r in k]
    close = C[-1]
    hi50, lo50 = _range(k)
    T = lambda idx: k[idx][0]
    out = []

    def add(name, side, status, key, line, level, stop, start_idx, lines):
        z = _zone(key, hi50, lo50)
        if ZONE_GATE_ENABLED:
            if side == "bullish" and z != "low":
                return
            if side == "bearish" and z != "high":
                return
        out.append({"pattern": name, "side": side, "status": status, "zone": z,
                    "line": line, "level": level, "stop": stop,
                    "span": (T(start_idx), T(last)), "lines": lines})

    ph = [p for p in _pivots(H, PIVOT_N, True) if last - p[0] <= RECENT_PIVOT]
    pl = [p for p in _pivots(L, PIVOT_N, False) if last - p[0] <= RECENT_PIVOT]

    # ---- double bottom / double top ----
    if len(pl) >= 2:
        (a, pa), (b, pb) = pl[-2], pl[-1]
        if b - a >= 5 and abs(pa - pb) / ((pa + pb) / 2) <= PAT_PCT:
            neck = max(H[a:b + 1])
            if (neck - max(pa, pb)) / max(pa, pb) >= MIN_SWING:
                add("Double Bottom", "bullish", "confirmed" if close > neck else "forming",
                    min(pa, pb), "neckline", neck, min(pa, pb), a,
                    [[T(a), neck, T(last), neck]])
    if len(ph) >= 2:
        (a, pa), (b, pb) = ph[-2], ph[-1]
        if b - a >= 5 and abs(pa - pb) / ((pa + pb) / 2) <= PAT_PCT:
            neck = min(L[a:b + 1])
            if (min(pa, pb) - neck) / min(pa, pb) >= MIN_SWING:
                add("Double Top", "bearish", "confirmed" if close < neck else "forming",
                    max(pa, pb), "neckline", neck, max(pa, pb), a,
                    [[T(a), neck, T(last), neck]])

    # ---- inverse head & shoulders / head & shoulders ----
    if len(pl) >= 3:
        (a, pa), (b, pb), (c_, pc) = pl[-3:]
        if pb < pa and pb < pc and abs(pa - pc) / ((pa + pc) / 2) <= SHOULDER_PCT \
                and b - a >= 3 and c_ - b >= 3 and (min(pa, pc) - pb) / min(pa, pc) >= MIN_SWING:
            neck = (max(H[a:b + 1]) + max(H[b:c_ + 1])) / 2
            add("Inverse Head & Shoulders", "bullish", "confirmed" if close > neck else "forming",
                pb, "neckline", neck, pb, a, [[T(a), neck, T(last), neck]])
    if len(ph) >= 3:
        (a, pa), (b, pb), (c_, pc) = ph[-3:]
        if pb > pa and pb > pc and abs(pa - pc) / ((pa + pc) / 2) <= SHOULDER_PCT \
                and b - a >= 3 and c_ - b >= 3 and (pb - max(pa, pc)) / max(pa, pc) >= MIN_SWING:
            neck = (min(L[a:b + 1]) + min(L[b:c_ + 1])) / 2
            add("Head & Shoulders", "bearish", "confirmed" if close < neck else "forming",
                pb, "neckline", neck, pb, a, [[T(a), neck, T(last), neck]])

    # ---- triangles and wedges ----
    s = max(0, n - TRIANGLE_BARS)
    hp = [p for p in _pivots(H, 2, True) if p[0] >= s]
    lp = [p for p in _pivots(L, 2, False) if p[0] >= s]
    if len(hp) >= 2 and len(lp) >= 2:
        sh, ih = _fit(hp)
        sl, il = _fit(lp)
        W = last - s
        mean = sum(C[s:]) / (n - s)
        th = sh * W / mean
        tl = sl * W / mean
        up_line = lambda x: sh * x + ih
        lo_line = lambda x: sl * x + il
        gap_start = up_line(s) - lo_line(s)
        gap_end = up_line(last) - lo_line(last)
        converging = gap_start > 0 and 0 < gap_end < 0.8 * gap_start
        low_key = min(p for _, p in lp)
        high_key = max(p for _, p in hp)
        centre = sum(p for _, p in hp + lp) / len(hp + lp)
        upper_seg = [T(s), up_line(s), T(last), up_line(last)]
        lower_seg = [T(s), lo_line(s), T(last), lo_line(last)]
        uy, ly = up_line(last), lo_line(last)
        if converging:
            flat_h = abs(th) < FLAT_PCT
            flat_l = abs(tl) < FLAT_PCT
            if flat_h and tl > FLAT_PCT:
                add("Ascending Triangle", "bullish", "breakout" if close > uy else "forming",
                    centre, "resistance line", uy, low_key, s, [upper_seg, lower_seg])
            elif flat_l and th < -FLAT_PCT:
                add("Descending Triangle", "bearish", "breakdown" if close < ly else "forming",
                    centre, "support line", ly, high_key, s, [upper_seg, lower_seg])
            elif th < -FLAT_PCT and tl > FLAT_PCT:
                # symmetrical: trades in whichever direction it breaks, with the same rule
                # as other patterns (upward break = bullish, needs the low range;
                # downward break = bearish, needs the high range)
                if close > uy:
                    add("Symmetrical Triangle", "bullish", "breakout", centre,
                        "upper trend line", uy, low_key, s, [upper_seg, lower_seg])
                elif close < ly:
                    add("Symmetrical Triangle", "bearish", "breakdown", centre,
                        "lower trend line", ly, high_key, s, [upper_seg, lower_seg])
                else:
                    out.append({"pattern": "Symmetrical Triangle", "side": "neutral", "status": "forming",
                                "zone": _zone(centre, hi50, lo50), "line": "upper trend line",
                                "level": uy, "stop": low_key, "span": (T(s), T(last)),
                                "lines": [upper_seg, lower_seg]})
            elif th > FLAT_PCT and tl > FLAT_PCT and sl > sh:
                add("Rising Wedge", "bearish", "breakdown" if close < ly else "forming",
                    centre, "lower trend line", ly, high_key, s, [upper_seg, lower_seg])
            elif th < -FLAT_PCT and tl < -FLAT_PCT and sl > sh:
                add("Falling Wedge", "bullish", "breakout" if close > uy else "forming",
                    centre, "upper trend line", uy, low_key, s, [upper_seg, lower_seg])
    return out


# =====================================================================
# Entry rule used by the scanners
# =====================================================================

def entry_signal(k, side, candle_on=True, chart_on=True):
    """Entry for the scanner. side = "long" (bullish patterns) or "short" (bearish).
    Returns None or a dict:
      kind ("candle" | "chart"), name, side, time (open time of the latest candle),
      close (latest close), level, stop, line, how (the breakout in words), span, lines.
    Chart patterns are checked first, then candlestick patterns."""
    if len(k) < 3:
        return None
    want = "bullish" if side == "long" else "bearish"
    close = float(k[-1][4])
    prev = float(k[-2][4])
    t = k[-1][0]

    if chart_on:
        for p in chart_patterns(k):
            if p["zone"] == "mid":
                continue                                  # location rule not met
            ok_status = (p["status"] in ("confirmed", "breakout")) if want == "bullish" \
                else (p["status"] in ("confirmed", "breakdown"))
            if p["side"] != want or not ok_status:
                continue
            lvl = p["level"]
            if not _retest_entry(k, want, lvl):           # breakout, retest, then confirmation close
                continue
            stop = p["stop"]
            if (want == "bullish" and not stop < close) or (want == "bearish" and not stop > close):
                continue
            side_word = "above" if want == "bullish" else "below"
            tone = "bullish" if want == "bullish" else "bearish"
            how = (f"breakout closed {side_word} the {p['line']} {lvl:g}, price retested it, "
                   f"then the latest 15m candle closed {tone} at {close:g}")
            return {"kind": "chart", "name": p["pattern"], "side": want, "time": t,
                    "close": close, "level": lvl, "stop": stop, "line": p["line"],
                    "how": how, "span": p["span"], "lines": p["lines"]}

    if candle_on and float(k[-1][0]) + 900000 <= time.time() * 1000:   # candle entries: finished candles only
        o_last = float(k[-1][1])
        c_last = float(k[-1][4])
        # direct candlestick entries (engulfing and the others): the pattern completes on the latest candle
        for p in candle_patterns(k):
            if p["side"] != want or p["pattern"] in CONFIRM_PATTERNS:
                continue
            stop = p["stop"]
            if (want == "bullish" and not stop < close) or (want == "bearish" and not stop > close):
                continue
            start = k[-p["bars"]][0]
            return {"kind": "candle", "name": p["pattern"], "side": want, "time": t,
                    "close": close, "level": o_last, "stop": stop, "line": "open of the pattern's last candle",
                    "how": f"{p['pattern']} completed on the latest 15m candle (no 1h check)",
                    "span": (start, t), "lines": []}
        # confirmed entries: the one-candle pattern is on the candle before the latest, and the latest
        # candle must close in the pattern's direction (green for bullish, red for bearish)
        for p in candle_patterns(k[:-1]):
            if p["pattern"] not in CONFIRM_PATTERNS or p["side"] != want:
                continue
            green = c_last > o_last
            if (want == "bullish" and not green) or (want == "bearish" and green) or c_last == o_last:
                continue
            stop = p["stop"]
            if (want == "bullish" and not stop < close) or (want == "bearish" and not stop > close):
                continue
            where = "low" if want == "bullish" else "high"
            colour = "green" if want == "bullish" else "red"
            return {"kind": "candle", "name": p["pattern"], "side": want, "time": t,
                    "close": close, "level": o_last, "stop": stop, "line": "open of the confirmation candle",
                    "how": (f"{p['pattern']} at the {where}, confirmed by the next 15m candle closing "
                            f"{colour} at {close:g} (no 1h check)"),
                    "span": (k[-2][0], t), "lines": []}
    return None


def analyze(k):
    return {"candles": candle_patterns(k), "chart": chart_patterns(k)}


def _ema(vals, n):
    """Exponential moving average of vals (oldest first), seeded with the first n-value average."""
    if len(vals) < n:
        return None
    e = sum(vals[:n]) / n
    k = 2 / (n + 1)
    for v in vals[n:]:
        e = v * k + e * (1 - k)
    return e


def _rsi(closes, n=14):
    """Wilder RSI of the last close (oldest first); None if there are not enough candles."""
    if len(closes) < n + 1:
        return None
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def btc_15m_ok(btc15, side):
    """BTC 15m check on CLOSED BTCUSDT 15m candles (oldest first); used for all eight candlestick patterns.
    long : EMA 9 > EMA 21, close > EMA 20 (direction), RSI(14) > 50 (momentum) and, if BTC_REQUIRE_EMA20_50, EMA 20 > EMA 50.
    short: the mirror image (EMA 9 < EMA 21, close < EMA 20, RSI < 50, EMA 20 < EMA 50)."""
    if len(btc15) < BTC_15M_MIN:
        return False
    closes = [float(r[4]) for r in btc15]
    e9, e21, e20, e50 = _ema(closes, 9), _ema(closes, 21), _ema(closes, 20), _ema(closes, 50)
    rsi = _rsi(closes, BTC_RSI_PERIOD)
    if None in (e9, e21, e20, e50, rsi):
        return False
    close = closes[-1]
    if side == "long":
        return e9 > e21 and close > e20 and rsi > 50 and (e20 > e50 or not BTC_REQUIRE_EMA20_50)
    return e9 < e21 and close < e20 and rsi < 50 and (e20 < e50 or not BTC_REQUIRE_EMA20_50)


def structure_ok(k, side, bars):
    """Market structure on CLOSED candles (oldest first): the last `bars` candles are split into an
    older and a newer half.
      long : the newer half makes a higher high AND a higher low, and the latest candle closes green;
      short: the newer half makes a lower high AND a lower low, and the latest candle closes red."""
    if len(k) < bars:
        return False
    rows = k[-bars:]
    half = bars // 2
    old, new = rows[:half], rows[half:]
    hi = lambda b: max(float(r[2]) for r in b)
    lo = lambda b: min(float(r[3]) for r in b)
    last_o, last_c = float(rows[-1][1]), float(rows[-1][4])
    if side == "long":
        return hi(new) > hi(old) and lo(new) > lo(old) and last_c > last_o
    return hi(new) < hi(old) and lo(new) < lo(old) and last_c < last_o


def structure_1m_ok(k1, side):
    """1m market structure confirmation: HH + HL (long) / LH + LL (short) on the last STRUCT_1M_BARS closed 1m candles."""
    return structure_ok(k1, side, STRUCT_1M_BARS)


def ema_5m_ok(k5, side):
    """5m EMA trend confirmation on CLOSED 5m candles: long needs EMA 9 > EMA 20, short EMA 9 < EMA 20."""
    if len(k5) < EMA_5M_MIN:
        return False
    closes = [float(r[4]) for r in k5]
    fast, slow = _ema(closes, EMA_5M_FAST), _ema(closes, EMA_5M_SLOW)
    if fast is None or slow is None:
        return False
    return fast > slow if side == "long" else fast < slow