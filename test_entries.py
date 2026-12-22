"""Entry rules: candlestick entries (no 1h/5m) and chart-pattern entries that need
breakout -> retest -> confirmation candle. Run: python3 test_entries.py"""
import chart
import patterns as P


def K(rows):
    return [[i * 900000, r[0], r[1], r[2], r[3], (r[4] if len(r) > 4 else 100.0)] for i, r in enumerate(rows)]


def K_vol(rows, vols):
    """Klines with volumes set by index: {index: volume}; other candles get 100."""
    k = K(rows)
    for i, v in vols.items():
        k[i][5] = v
    return k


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


# ---------- chart entries: breakout -> retest -> confirmation close ----------
# Double bottom, neckline ~90.1. Breakout candle closes 91 (index 41), retest candle closes 90.2
# and touches the neckline (index 42), confirmation candle closes 92 bullish (index 43, latest).
w = zigzag([100, 80, 90, 80.4, 89], 10)            # 41 closes, ends at 89 (troughs within 0.6%)
base = w + [91.0, 90.2, 92.0]
VOL_OK = {41: 200.0}                                 # breakout candle at 2x volume

sig = P.entry_signal(K_vol(path_rows(base), VOL_OK), "long", candle_on=False, chart_on=True)
print("ok  retest then confirmation:", sig and sig["how"])
assert sig and sig["kind"] == "chart" and sig["name"] == "Double Bottom" and sig["side"] == "bullish"
assert "retested it" in sig["how"] and "closed bullish at 92" in sig["how"]
assert abs(sig["stop"] - 79.9) < 1e-9

# no retest: price breaks out and keeps going, never comes back to the neckline -> no entry
no_retest = w + [91.0, 93.0, 94.0]
assert P.entry_signal(K_vol(path_rows(no_retest), VOL_OK), "long", candle_on=False, chart_on=True) is None
print("ok  no retest -> no entry")

# retest closes back through the level -> invalid -> no entry
through = w + [91.0, 89.0, 92.0]
assert P.entry_signal(K_vol(path_rows(through), VOL_OK), "long", candle_on=False, chart_on=True) is None
print("ok  retest closes through the level -> no entry")

# the confirmation candle is bearish -> no entry
bearish_confirm = w + [91.0, 90.2, 89.5]
assert P.entry_signal(K_vol(path_rows(bearish_confirm), VOL_OK), "long", candle_on=False, chart_on=True) is None
print("ok  bearish confirmation candle -> no entry")

# breakout candle volume is checked on the breakout candle: 149 rejected, 150 and 300 accepted
for vol, want in [(149.0, False), (150.0, True), (300.0, True)]:
    got = P.entry_signal(K_vol(path_rows(base), {41: vol}), "long", candle_on=False, chart_on=True) is not None
    print(("ok  " if got == want else "FAIL") + f" breakout volume {vol:g}: {'entry' if got else 'no entry'}")
    assert got == want, vol

# ---------- short side: mirror image ----------
# Double top: peaks 110 and 109.5, neckline ~99.9. After the second peak price drops to 100.5
# (above the neckline) and does not make another high. Breakdown candle closes 99.0 (index 41,
# 2x volume), retest closes 99.95 and touches the neckline from below, confirmation closes 97.0 bearish.
sh = zigzag([90, 110, 100, 109.5, 100.5], 10)          # 41 closes
sh_closes = sh + [99.0, 99.95, 97.0]
vols_short = {len(sh): 200.0}                           # breakdown candle volume
sig_short = P.entry_signal(K_vol(path_rows(sh_closes), vols_short), "short", candle_on=False, chart_on=True)
print("ok  short retest then confirmation:", sig_short and sig_short["how"])
assert sig_short and sig_short["side"] == "bearish" and sig_short["name"] == "Double Top"
assert "closed bearish at 97" in sig_short["how"]
assert P.entry_signal(K_vol(path_rows(sh_closes), vols_short), "long", candle_on=False, chart_on=True) is None
print("ok  short setup is not taken by the long side")

# ---------- Telegram text and chart drawing ----------
import tg_msgs
chart_sig = P.entry_signal(K_vol(path_rows(base), VOL_OK), "long", candle_on=False, chart_on=True)
pinfo = {"name": chart_sig["name"], "kind": chart_sig["kind"], "how": chart_sig["how"]}
text = tg_msgs.entry("Gainers", "XYZUSDT", "long", 92.0, 79.9, pattern=pinfo)
assert "📐 Pattern: Double Bottom" in text and "⚡ Breakout: breakout closed above the neckline" in text
assert "Pattern" not in tg_msgs.entry("Gainers", "XYZUSDT", "long", 92.0, 79.9)
print("ok  telegram text says the breakout and the retest")

rows_t = K_vol(path_rows(base), VOL_OK)
ov = chart._overlay(rows_t, {"name": chart_sig["name"], "span": chart_sig["span"], "lines": chart_sig["lines"]})
png = chart._render("XYZUSDT LONG - Double Bottom", rows_t,
                    [(92.0, "entry", "Entry"), (79.9, "stop", "Stop")],
                    highlight=len(rows_t) - 1, overlay=ov)
assert png[:8] == b"\x89PNG\r\n\x1a\n"
open("/home/claude/pattern_chart_test.png", "wb").write(png)
print("ok  chart rendered with the pattern drawn")

# ---------- regression: a pattern line that starts before the chart window keeps its position ----------
rows_w = [[i * 900000, 1, 1, 1, 1, 0, (i + 1) * 900000 - 1] for i in range(40, 100)]
line_f = lambda t: 100 + 0.5 * (t / 900000)
pin_w = {"name": "Ascending Triangle", "span": (10 * 900000, 99 * 900000),
         "lines": [[10 * 900000, line_f(10 * 900000), 99 * 900000, line_f(99 * 900000)]]}
x0, y0, x1, y1 = chart._overlay(rows_w, pin_w)["lines"][0]
assert x0 == 0 and abs(y0 - line_f(rows_w[0][0])) < 1e-9
assert abs(y1 - line_f(rows_w[-1][0])) < 1e-9
print("ok  line placement regression")
print("entry checks passed")


print("chart entry checks passed")
