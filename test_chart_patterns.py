"""Chart pattern checks. Chart patterns need no support / resistance range; only candlestick
patterns do. Run: python3 test_chart_patterns.py"""
import patterns as P


def K(rows):
    return [[i, o, h, l, c, 0] for i, (o, h, l, c) in enumerate(rows)]


def path_rows(closes):
    rows, prev = [], closes[0]
    for c in closes:
        o = prev
        rows.append((o, max(o, c) + 0.1, min(o, c) - 0.1, c))
        prev = c
    return rows


def zigzag(points, steps):
    out = [points[0]]
    for a, b in zip(points, points[1:]):
        for s in range(1, steps + 1):
            out.append(a + (b - a) * s / steps)
    return out


def build(prefix_pts, body):
    """Prefix sets the 50-candle range; body is the formation. body[0] == prefix end."""
    pre = zigzag(prefix_pts, 20)
    return pre[:-1] + body


def wedge(upper, lower, n_bars, step=4):
    """Closes that touch the two lines alternately (lower first)."""
    pts = []
    for x in range(0, n_bars + 1, step):
        pts.append(lower(x) if (x // step) % 2 == 0 else upper(x))
    return zigzag(pts, step)


def detected(closes, name):
    return [r for r in P.chart_patterns(K(path_rows(closes))) if r["pattern"] == name]


def check_accept(closes, name, status, _range_label, label):
    """Shape check: the pattern is detected with the expected status. Chart patterns need no
    support / resistance range, so the position in the range is not checked."""
    hits = detected(closes, name)
    ok = any(h["status"] == status for h in hits)
    print(("ok   " if ok else "FAIL ") + f"{name:24s} detected {label:20s} {[h['status'] for h in hits]}")
    assert ok, f"{name} should be detected with status {status} ({label})"


def check_reject(closes, name, label):
    """The same shape in the other part of the price range is still detected (no range rule)."""
    hits = detected(closes, name)
    ok = bool(hits)
    print(("ok   " if ok else "FAIL ") + f"{name:24s} detected {label:20s} {[h['status'] for h in hits]}")
    assert ok, f"{name} should be detected regardless of range ({label})"


# ---------- double bottom / double top ----------
check_accept(zigzag([100, 80, 90, 80.4, 95], 10), "Double Bottom", "confirmed", "low", "(low range)")
check_reject(zigzag([80, 110, 96, 104, 96.5, 110], 10), "Double Bottom", "(troughs mid-range)")
check_accept(zigzag([90, 110, 100, 109.5, 100.5, 90], 10), "Double Top", "confirmed", "high", "(high range)")
check_reject(zigzag([130, 60, 70, 60.5, 69.6, 60, 65], 6), "Double Top", "(peaks low-range)")

# ---------- head and shoulders ----------
check_accept(zigzag([100, 90, 100, 80, 100, 90.5, 100, 104], 8),
             "Inverse Head & Shoulders", "confirmed", "low", "(low range)")
check_accept(zigzag([90, 110, 100, 120, 100, 110.5, 100, 96], 8),
             "Head & Shoulders", "confirmed", "high", "(high range)")

# ---------- ascending triangle (bullish: centre must be low) ----------
asc_body = zigzag([100, 110, 102, 110, 104, 110, 106, 110, 108, 111], 3)
asc_high = zigzag([130, 140, 132, 140, 134, 140, 136, 140, 138, 141], 3)
check_accept(build([130, 100], asc_body), "Ascending Triangle", "breakout", "low", "(after a drop)")
check_reject(build([60, 130], asc_high), "Ascending Triangle", "(same shape, high range)")

# ---------- descending triangle (bearish: centre must be high) ----------
# flat floor at ~120, falling highs 150 -> 128, breakdown below the floor
desc_body = zigzag([150, 120, 140, 120.5, 134, 120, 128, 117], 3)
# same shape shifted down 80 (so it starts at the prefix end, 70), after a drop from 200
desc_low = [v - 80 for v in desc_body]
check_accept(build([60, 150], desc_body), "Descending Triangle", "breakdown", "high", "(after a rally)")
check_reject(build([200, 70], desc_low), "Descending Triangle", "(same shape, low range)")

# ---------- symmetrical triangle: direction of the break decides the rule ----------
sym_up = zigzag([100, 110, 101, 109, 102, 108, 103, 107, 104, 108, 106, 112], 3)   # breaks up
sym_down = [210 - v for v in sym_up]                                       # exact mirror, breaks down
check_accept(build([130, 100], sym_up), "Symmetrical Triangle", "breakout", "low", "(up, after a drop)")
check_reject(build([60, 100], sym_up), "Symmetrical Triangle", "(up, but high range)")
check_accept(build([60, 110], sym_down), "Symmetrical Triangle", "breakdown", "high", "(down, after a rally)")
check_reject(build([200, 110], sym_down), "Symmetrical Triangle", "(down, but low range)")

# ---------- rising wedge (bearish: centre must be high) ----------
rise_body = wedge(lambda x: 120 + 0.5 * x, lambda x: 100 + 1.0 * x, 24)
rise_body[-1] = rise_body[-1] - 5          # final close breaks below the lower line
rise_low = wedge(lambda x: 120 + 0.5 * x, lambda x: 100 + 1.0 * x, 24)
rise_low[-1] = rise_low[-1] - 5
check_accept(build([60, 100], rise_body), "Rising Wedge", "breakdown", "high", "(after a rally)")
check_reject(build([200, 100], rise_low), "Rising Wedge", "(same shape, low range)")

# ---------- falling wedge (bullish: centre must be low) ----------
fall_body = wedge(lambda x: 140 - 1.0 * x, lambda x: 120 - 0.5 * x, 24)
fall_body[-1] = 140 - 24 + 5               # final close breaks above the upper line
fall_high = wedge(lambda x: 140 - 1.0 * x, lambda x: 120 - 0.5 * x, 24)
fall_high[-1] = 140 - 24 + 5
check_accept(build([200, 120], fall_body), "Falling Wedge", "breakout", "low", "(after a drop)")
check_reject(build([60, 120], fall_high), "Falling Wedge", "(same shape, high range)")


# ---------- triple top / triple bottom ----------
check_accept(zigzag([90, 110, 100, 110.2, 100.3, 110.1, 99.5, 109], 6), "Triple Top", "forming", "", "(three peaks)")
check_accept(zigzag([110, 90, 100, 89.8, 100.2, 90.1, 101, 91], 6), "Triple Bottom", "forming", "", "(three troughs)")

# ---------- flags: parallel channel against a strong pole, then a breakout / breakdown ----------
def channel_rows(top0, bot0, slope, swings, sign):
    pts = []
    for j in range(swings):
        pts += [top0 + slope * j, bot0 + slope * j]
    return zigzag(pts, 3)[1:]
pole_up = zigzag([80, 100], 20)[:-1] + [100]
flag_up = channel_rows(100.8, 99.2, -0.3, 5, 1)
check_accept(pole_up + flag_up + [102.0], "Bullish Flag", "breakout", "", "(channel breaks up)")
check_accept(pole_up + flag_up + [99.0], "Bullish Flag", "forming", "", "(no break yet)")
pole_dn = zigzag([100, 80], 20)[:-1] + [80]
flag_dn = channel_rows(80.8, 79.2, 0.3, 5, -1)
check_accept(pole_dn + flag_dn + [78.0], "Bearish Flag", "breakdown", "", "(channel breaks down)")

# ---------- chart results carry no range field: the shape is judged on its own ----------
res = P.chart_patterns(K(path_rows(zigzag([100, 80, 90, 80.4, 95], 10))))
assert res and all("zone" not in r for r in res), res
print("ok   chart results have no support / resistance field")

print("all chart pattern checks passed")
