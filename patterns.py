"""Candlestick and chart pattern detection, and the pattern entry rule used by the scanners.

Candlestick patterns detected (only these eight):
  bullish: Bullish Engulfing, Hammer, Morning Star, Three White Soldiers
  bearish: Bearish Engulfing, Shooting Star, Evening Star, Three Black Crows
  Hammer, Shooting Star and the engulfing patterns wait for the next 15m candle to close in their
  direction; the star / soldiers / crows patterns enter at the close of the completing candle.
Chart patterns are unchanged.

Input: Binance-style klines, oldest first: [open_time, open, high, low, close, ...].

Location rule (support and resistance zones, see sr_zones), for ALL eight candlestick patterns
and for chart patterns. The 50-candle high and low are NOT used:
  - support / resistance zones come from pivot clusters (pivot = swing high or low with 3 candles on
    each side, zone = pivots within 0.30% of each other, at least 2 touches);
  - longs: the pattern's lowest low must sit inside a support zone;
  - shorts: the pattern's highest high must sit inside a resistance zone;
  - chart patterns: longs need their key low at a support zone, shorts their key high at a resistance zone;
  - no zone, no trade.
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
BTC 15m check (btc_15m_ok), checked by the scanners at entry time.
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
# ---------- chart patterns (no support / resistance gate) ----------
CHART_BARS = 120            # window the chart patterns are read from
PIVOT_N = 3                 # bars each side to confirm a swing high / low (strict: no ties)
RECENT_PIVOT = 60           # peaks / troughs must be within this many bars of the latest candle
TRIANGLE_BARS = 60          # window for triangle and wedge trend lines
PEAK_EQUAL_PCT = 0.006      # tops / bottoms within 0.6% of each other count as equal
SHOULDER_PCT = 0.025        # the two shoulders (or the two outer troughs) within 2.5%
HEAD_PCT = 0.015            # head at least 1.5% beyond the shoulders
MIN_SWING = 0.02            # neckline at least 2% away from the peaks / troughs (filters noise)
BREAKOUT_BUF = 0.001        # a close must clear the line by 0.1% to count as a break
CHART_LINE_TOL = 0.005      # triangles / wedges / flags: a candle may sit this far (0.5%) past a line
CHART_WICK_CHECK = False    # False = judge the candle BODY against the lines (wicks may poke through);
                            # True = judge the full high / low instead
FLAT_SLOPE = 0.00015        # |slope per candle| / price below this counts as flat
FLAG_PARALLEL = 0.0005      # flag channel: |upper slope - lower slope| / price per candle
MIN_IMPULSE = 0.04          # flag pole: at least a 4% move before the flag
FLAG_BARS = 14              # flag length in candles (before the latest candle)
FLAG_PIVOT_N = 1           # swing bars each side inside the flag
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
# ---------- support & resistance zones (pivot clusters, same method as the S/R script) ----------
SR_PIVOT_LEFT = 3
SR_PIVOT_RIGHT = 3
SR_CLUSTER_PCT = 0.30      # pivots within 0.30% of a zone's average join it
SR_TOUCH_PCT = 0.30        # a price counts as 'at the zone' within 0.30% of its band
SR_MIN_TOUCHES = 2

# ---------- 5m market structure confirmation (two- and three-candle patterns) ----------
BTC_15M_MIN = 30              # closed BTC 15m candles needed for a stable EMA 21
STRUCT_PATTERNS = {        # patterns that must also pass btc_15m_ok at entry time
    "Hammer", "Shooting Star", "Bullish Engulfing", "Bearish Engulfing",
    "Morning Star", "Evening Star", "Three White Soldiers", "Three Black Crows",
}
ZONE_GATE_ENABLED = True   # tests switch this off to confirm a shape is detected before the gate


def _range(k):
    rows = k[-RANGE_BARS:]
    return max(float(r[2]) for r in rows), min(float(r[3]) for r in rows)


def _cluster(pivots):
    """Group pivots whose prices are within SR_CLUSTER_PCT of the group's average -> zones."""
    if not pivots:
        return []
    pivots = sorted(pivots, key=lambda x: x["price"])
    groups, cur = [], [pivots[0]]
    for p in pivots[1:]:
        avg = sum(x["price"] for x in cur) / len(cur)
        if abs(p["price"] - avg) / avg * 100 <= SR_CLUSTER_PCT:
            cur.append(p)
        else:
            groups.append(cur)
            cur = [p]
    groups.append(cur)
    zones = []
    for g in groups:
        prices = [x["price"] for x in g]
        zones.append({"low": min(prices), "high": max(prices), "touches": len(g)})
    return [z for z in zones if z["touches"] >= SR_MIN_TOUCHES]


def sr_zones(k):
    """(support zones, resistance zones) from the pivots in k (oldest first, closed candles).
    A swing low is lower than the lows of SR_PIVOT_LEFT candles before it and not higher than the
    lows of SR_PIVOT_RIGHT candles after it; a swing high is the mirror image. The last
    SR_PIVOT_RIGHT candles cannot be pivots yet, so they never count."""
    highs = [float(r[2]) for r in k]
    lows = [float(r[3]) for r in k]
    L, R = SR_PIVOT_LEFT, SR_PIVOT_RIGHT
    sup, res = [], []
    for i in range(L, len(k) - R):
        if highs[i] > max(highs[i - L:i]) and highs[i] >= max(highs[i + 1:i + 1 + R]):
            res.append({"price": highs[i]})
        if lows[i] < min(lows[i - L:i]) and lows[i] <= min(lows[i + 1:i + 1 + R]):
            sup.append({"price": lows[i]})
    return _cluster(sup), _cluster(res)


def _in_zone(price, zones):
    tol = SR_TOUCH_PCT / 100
    return any(z["low"] * (1 - tol) <= price <= z["high"] * (1 + tol) for z in zones)


def _sr_label(price, sup, res):
    """'low' = price is at a support zone, 'high' = at a resistance zone, 'mid' = neither."""
    if _in_zone(price, sup):
        return "low"
    if _in_zone(price, res):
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
    sup, res = sr_zones(k)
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
        # location rule: longs only when the pattern's lowest low sits at a support zone,
        # shorts only when its highest high sits at a resistance zone (see sr_zones)
        if side == "bullish":
            if ZONE_GATE_ENABLED and _sr_label(pat_low, sup, res) != "low":
                return
            stop = pat_low
        else:
            if ZONE_GATE_ENABLED and _sr_label(pat_high, sup, res) != "high":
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
    """Swing highs (high=True) or lows: strictly above / below the n bars before, and not below /
    above the n bars after. A flat top counts once (its first bar), not once per bar."""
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
    """Least-squares line through (x, y) points -> (slope, intercept)."""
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


def _equal(vals):
    """True when all values are within PEAK_EQUAL_PCT of their average."""
    mean = sum(vals) / len(vals)
    return mean > 0 and (max(vals) - min(vals)) / mean <= PEAK_EQUAL_PCT


def chart_patterns(k):
    """Chart patterns in the last CHART_BARS candles. NO support / resistance gate: chart
    patterns are judged on their own shape. Each result:
      pattern, side (bullish / bearish / neutral), status (confirmed / forming / breakout /
      breakdown), line (name of the level that matters), level (that level's price on the
      latest candle), stop (key low for bullish, key high for bearish), span, lines (segments
      [t0, p0, t1, p1] to draw).
    A breakout / breakdown or confirmed status only means the close cleared the level; the entry
    rule (entry_signal) still needs the retest and the confirmation candle."""
    if len(k) < 30:
        return []
    k = k[-CHART_BARS:]
    n = len(k)
    last = n - 1
    H = [float(r[2]) for r in k]
    L = [float(r[3]) for r in k]
    C = [float(r[4]) for r in k]
    close = C[-1]
    T = lambda idx: k[idx][0]
    out = []
    up_buf, dn_buf = 1 + BREAKOUT_BUF, 1 - BREAKOUT_BUF
    O = [float(r[1]) for r in k]
    if CHART_WICK_CHECK:
        HI, LO = H, L
    else:
        HI = [max(o, c) for o, c in zip(O, C)]      # candle body top
        LO = [min(o, c) for o, c in zip(O, C)]      # candle body bottom

    def inside_lines(up, lo, a, b):
        """True when no candle in window [a, b) sits above the upper line or below the lower line
        (by more than CHART_LINE_TOL of the line's price)."""
        for x in range(a, b):
            if HI[x] > up(x) * (1 + CHART_LINE_TOL) or LO[x] < lo(x) * (1 - CHART_LINE_TOL):
                return False
        return True

    def add(name, side, status, line, level, stop, start_idx, lines, bounds=None):
        # bounds = (upper_fn, lower_fn, window_start): every candle of the window must stay between
        # the two lines, except the breakout candle (the latest one) once the line has been broken
        if bounds is not None:
            up, lo, s0 = bounds
            end = last if status in ("breakout", "breakdown") else n
            if not inside_lines(up, lo, s0, end):
                return
        out.append({"pattern": name, "side": side, "status": status, "line": line,
                    "level": level, "stop": stop, "span": (T(start_idx), T(last)), "lines": lines})

    ph = [p for p in _pivots(H, PIVOT_N, True) if last - p[0] <= RECENT_PIVOT]
    pl = [p for p in _pivots(L, PIVOT_N, False) if last - p[0] <= RECENT_PIVOT]

    # ---- double / triple top and bottom: equal peaks + neckline ----
    if len(pl) >= 2:
        (a, pa), (b, pb) = pl[-2], pl[-1]
        peaks = [p for i, p in ph if a < i < b]
        if b - a >= 5 and _equal([pa, pb]) and peaks:
            neck = max(peaks)
            if (neck - max(pa, pb)) / max(pa, pb) >= MIN_SWING:
                add("Double Bottom", "bullish", "confirmed" if close > neck * up_buf else "forming",
                    "neckline", neck, min(pa, pb), a, [[T(a), neck, T(last), neck]])
    if len(pl) >= 3:
        (a, pa), (b, pb), (c_, pc) = pl[-3:]
        peaks = [p for i, p in ph if a < i < c_]
        if c_ - a >= 8 and _equal([pa, pb, pc]) and peaks:
            neck = max(peaks)
            if (neck - max(pa, pb, pc)) / max(pa, pb, pc) >= MIN_SWING:
                add("Triple Bottom", "bullish", "confirmed" if close > neck * up_buf else "forming",
                    "neckline", neck, min(pa, pb, pc), a, [[T(a), neck, T(last), neck]])
    if len(ph) >= 2:
        (a, pa), (b, pb) = ph[-2], ph[-1]
        troughs = [p for i, p in pl if a < i < b]
        if b - a >= 5 and _equal([pa, pb]) and troughs:
            neck = min(troughs)
            if (min(pa, pb) - neck) / min(pa, pb) >= MIN_SWING:
                add("Double Top", "bearish", "confirmed" if close < neck * dn_buf else "forming",
                    "neckline", neck, max(pa, pb), a, [[T(a), neck, T(last), neck]])
    if len(ph) >= 3:
        (a, pa), (b, pb), (c_, pc) = ph[-3:]
        troughs = [p for i, p in pl if a < i < c_]
        if c_ - a >= 8 and _equal([pa, pb, pc]) and troughs:
            neck = min(troughs)
            if (min(pa, pb, pc) - neck) / min(pa, pb, pc) >= MIN_SWING:
                add("Triple Top", "bearish", "confirmed" if close < neck * dn_buf else "forming",
                    "neckline", neck, max(pa, pb, pc), a, [[T(a), neck, T(last), neck]])

    # ---- head & shoulders / inverse: sloped neckline through the two troughs (peaks) between ----
    if len(ph) >= 3:
        (a, pa), (b, pb), (c_, pc) = ph[-3:]
        if pb > max(pa, pc) * (1 + HEAD_PCT) and abs(pa - pc) / ((pa + pc) / 2) <= SHOULDER_PCT:
            pts = [p for p in pl if a < p[0] < c_][-2:]
            if len(pts) == 2:
                sl_, il_ = _fit(pts)
                neck_now = sl_ * last + il_
                seg = [T(pts[0][0]), sl_ * pts[0][0] + il_, T(last), neck_now]
                add("Head & Shoulders", "bearish",
                    "confirmed" if close < neck_now * dn_buf else "forming",
                    "neckline", neck_now, pb, a, [seg])
    if len(pl) >= 3:
        (a, pa), (b, pb), (c_, pc) = pl[-3:]
        if pb < min(pa, pc) * (1 - HEAD_PCT) and abs(pa - pc) / ((pa + pc) / 2) <= SHOULDER_PCT:
            pts = [p for p in ph if a < p[0] < c_][-2:]
            if len(pts) == 2:
                sl_, il_ = _fit(pts)
                neck_now = sl_ * last + il_
                seg = [T(pts[0][0]), sl_ * pts[0][0] + il_, T(last), neck_now]
                add("Inverse Head & Shoulders", "bullish",
                    "confirmed" if close > neck_now * up_buf else "forming",
                    "neckline", neck_now, pb, a, [seg])

    # ---- triangles and wedges: trend lines through the last pivots in the window ----
    s0 = max(0, n - TRIANGLE_BARS)
    hp = [p for p in ph if p[0] >= s0][-5:]      # last five pivots: a steadier trend line than three
    lp = [p for p in pl if p[0] >= s0][-5:]
    if len(hp) >= 2 and len(lp) >= 2:
        sh, ih = _fit(hp)
        sl, il = _fit(lp)
        # a spike that is itself a pivot must not bend its own trend line: drop the pivots that sit
        # more than CHART_LINE_TOL off the first fit, then refit the lines through the rest
        hp_c = [p for p in hp if abs(p[1] - (sh * p[0] + ih)) / p[1] <= CHART_LINE_TOL]
        lp_c = [p for p in lp if abs(p[1] - (sl * p[0] + il)) / p[1] <= CHART_LINE_TOL]
        if len(hp_c) >= 2 and len(lp_c) >= 2 and (len(hp_c) < len(hp) or len(lp_c) < len(lp)):
            sh, ih = _fit(hp_c)
            sl, il = _fit(lp_c)
        start = min(hp[0][0], lp[0][0])
        mean = sum(C[start:]) / (n - start)
        rh, rl = sh / mean, sl / mean                    # slopes per candle, relative to price
        up_line = lambda x: sh * x + ih
        lo_line = lambda x: sl * x + il
        uy, ly = up_line(last), lo_line(last)
        gap_start = up_line(start) - lo_line(start)
        gap_now = uy - ly
        converging = gap_start > 0 and 0 < gap_now < 0.8 * gap_start
        upper_seg = [T(start), up_line(start), T(last), uy]
        lower_seg = [T(start), lo_line(start), T(last), ly]
        low_key = min(p for _, p in lp)
        high_key = max(p for _, p in hp)
        flat_h = abs(rh) <= FLAT_SLOPE
        flat_l = abs(rl) <= FLAT_SLOPE
        if converging:
            if flat_h and rl > FLAT_SLOPE:
                add("Ascending Triangle", "bullish",
                    "breakout" if close > uy * up_buf else "forming",
                    "resistance line", uy, low_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))
            elif flat_l and rh < -FLAT_SLOPE:
                add("Descending Triangle", "bearish",
                    "breakdown" if close < ly * dn_buf else "forming",
                    "support line", ly, high_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))
            elif rh < -FLAT_SLOPE and rl > FLAT_SLOPE:
                if close > uy * up_buf:
                    add("Symmetrical Triangle", "bullish", "breakout", "upper trend line",
                        uy, low_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))
                elif close < ly * dn_buf:
                    add("Symmetrical Triangle", "bearish", "breakdown", "lower trend line",
                        ly, high_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))
                else:
                    add("Symmetrical Triangle", "neutral", "forming", "upper trend line",
                        uy, low_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))
            elif rh < -FLAT_SLOPE and rl < -FLAT_SLOPE and rh < rl:
                add("Falling Wedge", "bullish",
                    "breakout" if close > uy * up_buf else "forming",
                    "upper trend line", uy, low_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))
            elif rh > FLAT_SLOPE and rl > FLAT_SLOPE and rl > rh:
                add("Rising Wedge", "bearish",
                    "breakdown" if close < ly * dn_buf else "forming",
                    "lower trend line", ly, high_key, start, [upper_seg, lower_seg], bounds=(up_line, lo_line, start))

    # ---- bull / bear flag: strong pole, then a short channel against it ----
    if n >= 35:
        pole_s, pole_e = n - 35, n - 15
        move = C[pole_e - 1] / C[pole_s] - 1
        f_s, f_e = n - 1 - FLAG_BARS, n - 1          # flag candles, the latest candle excluded
        # flag swings use 1 bar each side: a 14-candle channel is too short for 2-bar swings
        fh_idx = [(i + f_s, p) for i, p in _pivots(H[f_s:f_e], FLAG_PIVOT_N, True)]
        fl_idx = [(i + f_s, p) for i, p in _pivots(L[f_s:f_e], FLAG_PIVOT_N, False)]
        if len(fh_idx) >= 2 and len(fl_idx) >= 2:
            fh_s, fh_i = _fit(fh_idx[-3:])
            fl_s, fl_i = _fit(fl_idx[-3:])
            f_mean = sum(C[f_s:f_e]) / (f_e - f_s)
            rfh, rfl = fh_s / f_mean, fl_s / f_mean
            parallel = abs(rfh - rfl) <= FLAG_PARALLEL
            top_line = lambda x: fh_s * x + fh_i
            bot_line = lambda x: fl_s * x + fl_i
            flag_seg_top = [T(f_s), top_line(f_s), T(last), top_line(last)]
            flag_seg_bot = [T(f_s), bot_line(f_s), T(last), bot_line(last)]
            if move >= MIN_IMPULSE and rfh < -FLAT_SLOPE and rfl < -FLAT_SLOPE and parallel:
                boundary = top_line(last)
                add("Bullish Flag", "bullish",
                    "breakout" if close > boundary * up_buf else "forming",
                    "flag resistance", boundary, min(L[f_s:f_e]), f_s,
                    [flag_seg_top, flag_seg_bot], bounds=(top_line, bot_line, f_s))
            if move <= -MIN_IMPULSE and rfh > FLAT_SLOPE and rfl > FLAT_SLOPE and parallel:
                boundary = bot_line(last)
                add("Bearish Flag", "bearish",
                    "breakdown" if close < boundary * dn_buf else "forming",
                    "flag support", boundary, max(H[f_s:f_e]), f_s,
                    [flag_seg_top, flag_seg_bot], bounds=(top_line, bot_line, f_s))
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
                    "how": "",   # no trigger text on Telegram for direct candlestick entries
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


def btc_15m_ok(btc15, side):
    """BTC 15m check on CLOSED BTCUSDT 15m candles (oldest first); used for all eight candlestick patterns.
    long : EMA 9 > EMA 21.   short: EMA 9 < EMA 21."""
    if len(btc15) < BTC_15M_MIN:
        return False
    closes = [float(r[4]) for r in btc15]
    e9, e21 = _ema(closes, 9), _ema(closes, 21)
    if e9 is None or e21 is None:
        return False
    return e9 > e21 if side == "long" else e9 < e21
