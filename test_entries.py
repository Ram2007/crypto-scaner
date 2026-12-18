"""Entry rule checks: candlestick entries skip 1h/5m; chart entries need a fresh breakout.
Run: python3 test_entries.py"""
import patterns as P


def K(rows):
    return [[i * 900000, r[0], r[1], r[2], r[3], (r[4] if len(r) > 4 else 100.0)] for i, r in enumerate(rows)]


def K_break(rows, vol=200.0):
    """Klines where the latest candle (the breakout candle) has volume `vol`."""
    k = K(rows)
    k[-1][5] = vol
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


# ---- chart: fresh double-bottom breakout (previous close under the neckline, latest above) ----
w = zigzag([100, 80, 90, 80.5, 89], 10)           # ends at 89, just under the ~90.1 neckline
fresh = w + [91.0]                                 # latest close 91 crosses the neckline
sig = P.entry_signal(K_break(path_rows(fresh)), "long")
print("fresh breakout:", sig and (sig["kind"], sig["name"], sig["how"], round(sig["stop"], 2)))
assert sig and sig["kind"] == "chart" and sig["name"] == "Double Bottom" and sig["side"] == "bullish"
assert "closed above the neckline" in sig["how"]

# already above the neckline on the previous candle -> not a fresh breakout -> no entry
late = w + [95.0, 96.0]
assert P.entry_signal(K(path_rows(late)), "long", candle_on=False, chart_on=True) is None
print("stale breakout (already above neckline): no chart entry")

# ---- candlestick: bullish engulfing at the lows, no 1h or 5m check ----
falling = zigzag([200, 100], 48)                   # 49 closes falling from 200 to 100
tail = [(100.5, 100.6, 99.4, 99.5), (99.0, 101.5, 98.9, 101.2, 200.0)]   # bearish, then bullish engulfing on 2x volume
rows = path_rows(falling)[:-1] + [(falling[-1] + 0.0, falling[-1] + 0.1, falling[-1] - 0.1, falling[-1])]
kl = K(rows + tail)
sig = P.entry_signal(kl, "long", candle_on=True, chart_on=False)
print("candle entry:", sig and (sig["name"], sig["how"], "stop", round(sig["stop"], 2), "level", sig["level"]))
assert sig and sig["kind"] == "candle" and sig["name"] == "Bullish Engulfing"
assert abs(sig["stop"] - 98.9) < 1e-9          # lowest low of the two pattern candles
assert "no 1h or 5m check" in sig["how"]

# candle entries can be switched off
assert P.entry_signal(kl, "long", candle_on=False, chart_on=False) is None

# bearish candle entry is not location-gated: bearish engulfing at the top of a rise
rising = zigzag([100, 200], 48)
top_rows = path_rows(rising)
top_tail = [(199.5, 200.6, 199.3, 200.5), (200.8, 201.0, 199.0, 199.2, 200.0)]   # bullish, then bearish engulfing on 2x volume
sig = P.entry_signal(K(top_rows + top_tail), "short", candle_on=True, chart_on=False)
print("short candle entry:", sig and (sig["name"], "stop", round(sig["stop"], 2)))
assert sig and sig["side"] == "bearish" and abs(sig["stop"] - 201.0) < 1e-9   # highest high of the pattern

# ---------- breakout candle volume: 1.5x the last 20 candles ----------
for vol, want in [(149.0, False), (150.0, True), (300.0, True)]:
    got = P.entry_signal(K_break(path_rows(fresh), vol), "long", candle_on=False, chart_on=True) is not None
    print(("ok   " if got == want else "FAIL ") + f"breakout volume {vol:g}: {'entry' if got else 'no entry'}")
    assert got == want, vol
print("breakout volume checks passed")

print("entry checks passed")


# ---------- Telegram text: says how the breakout happened ----------
import tg_msgs
chart_sig = P.entry_signal(K_break(path_rows(w + [91.0])), "long")
pinfo = {"name": chart_sig["name"], "kind": chart_sig["kind"], "how": chart_sig["how"]}
text = tg_msgs.entry("Gainers", "XYZUSDT", "long", 91.0, 79.9, pattern=pinfo)
print(text)
assert "📐 Pattern: Double Bottom" in text and "⚡ Breakout: latest 15m candle closed above the neckline" in text
plain = tg_msgs.entry("Gainers", "XYZUSDT", "long", 91.0, 79.9)
assert "Pattern" not in plain and "Breakout" not in plain

# ---------- chart: the pattern is drawn (shaded span and dashed lines) ----------
import chart
rows_t = K_break(path_rows(w + [91.0]))
rows_t = [[r[0], r[1], r[2], r[3], r[4], r[5], r[0] + 899999, 0, 0, 0, 0, 0] for r in rows_t]
ov = chart._overlay(rows_t, {"name": chart_sig["name"], "span": chart_sig["span"],
                             "lines": [[chart_sig["span"][0], chart_sig["level"],
                                        chart_sig["span"][1], chart_sig["level"]]]})
print("overlay:", ov["name"], "span", ov["span"], "lines", ov["lines"])
assert ov["span"][0] < ov["span"][1] and ov["lines"][0][1] == ov["lines"][0][3]
png = chart._render("XYZUSDT LONG - Double Bottom", rows_t,
                    [(91.0, "entry", "Entry"), (79.9, "stop", "Stop")],
                    highlight=len(rows_t) - 1, overlay=ov)
assert png[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
open("/home/claude/pattern_chart_test.png", "wb").write(png)
print("pattern chart rendered:", len(png), "bytes -> /home/claude/pattern_chart_test.png")

# ---------- symmetrical triangle: trades in whichever direction it breaks ----------
# converge, then a FRESH break on the last candle (previous close still inside the triangle)
sym_up = zigzag([100, 110, 101, 109, 102, 108, 103, 107, 104, 108, 106], 3) + [108.0]
sym_down = [210 - v for v in sym_up]
up_closes = zigzag([130, 100], 20)[:-1] + sym_up          # upward break, after a drop
down_closes = zigzag([60, 110], 20)[:-1] + sym_down       # downward break, after a rally
up_sig = P.entry_signal(K_break(path_rows(up_closes)), "long", candle_on=False, chart_on=True)
down_short = P.entry_signal(K_break(path_rows(down_closes)), "short", candle_on=False, chart_on=True)
down_long = P.entry_signal(K_break(path_rows(down_closes)), "long", candle_on=False, chart_on=True)
up_short = P.entry_signal(K_break(path_rows(up_closes)), "short", candle_on=False, chart_on=True)
print("sym up -> long:", up_sig and up_sig["name"], "| sym down -> short:", down_short and down_short["name"])
print("sym down -> long:", down_long, "| sym up -> short:", up_short)
# Both shapes can produce other chart signals on the same candles (a double bottom forms
# inside the upward triangle); the direction rule is what is checked here.
assert up_sig and up_sig["side"] == "bullish"            # upward break -> long
assert down_short and down_short["side"] == "bearish"    # downward break -> short
assert down_long is None                                 # downward break never goes long
assert up_short is None                                  # upward break never goes short
sym_names = {r["pattern"] for r in P.chart_patterns(K_break(path_rows(up_closes)))
             if r["pattern"] == "Symmetrical Triangle" and r["side"] == "bullish"}
assert sym_names == {"Symmetrical Triangle"}, sym_names   # and it is detected as bullish
print("symmetrical triangle direction checks passed")

print("telegram and chart checks passed")


# ---------- regression: a pattern line that starts before the chart window keeps its position ----------
rows_w = [[i * 900000, 1, 1, 1, 1, 0, (i + 1) * 900000 - 1] for i in range(40, 100)]
line_f = lambda t: 100 + 0.5 * (t / 900000)
pin_w = {"name": "Ascending Triangle", "span": (10 * 900000, 99 * 900000),
         "lines": [[10 * 900000, line_f(10 * 900000), 99 * 900000, line_f(99 * 900000)]]}
x0, y0, x1, y1 = chart._overlay(rows_w, pin_w)["lines"][0]
assert x0 == 0 and abs(y0 - line_f(rows_w[0][0])) < 1e-9, "line start misplaced"
assert abs(y1 - line_f(rows_w[-1][0])) < 1e-9, "line end misplaced"
print("line placement regression passed")
