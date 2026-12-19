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


# ---------- candlestick entries (no 1h or 5m check) ----------
falling = zigzag([200, 100], 48)                   # 49 closes falling from 200 to 100
tail = [(100.5, 100.6, 99.4, 99.5), (99.0, 101.5, 98.9, 101.2, 200.0), (101.2, 101.5, 101.0, 101.4)]   # bearish, bullish engulfing on 2x volume, green confirmation
kl = K(path_rows(falling)[:-1] + [(falling[-1], falling[-1] + 0.1, falling[-1] - 0.1, falling[-1])] + tail)
sig = P.entry_signal(kl, "long", candle_on=True, chart_on=False)
assert sig and sig["kind"] == "candle" and sig["name"] == "Bullish Engulfing"
assert abs(sig["stop"] - 98.9) < 1e-9                       # lowest low of the two pattern candles
assert abs(sig["close"] - 101.4) < 1e-9                     # entry at the confirmation candle close
assert "no 1h or 5m check" in sig["how"]
assert P.entry_signal(kl, "long", candle_on=False, chart_on=False) is None
# without the green confirmation candle there is no entry
assert P.entry_signal(kl[:-1] + [[kl[-1][0], 101.2, 101.5, 101.0, 100.8, 100.0]], "long", candle_on=True, chart_on=False) is None
print("ok  bullish engulfing waits for a green confirmation, entry at its close (no 1h/5m check)")

rising = zigzag([100, 200], 48)
top_tail = [(199.5, 200.6, 199.3, 200.5), (200.8, 201.0, 199.0, 199.2, 200.0), (199.2, 199.3, 198.5, 198.6)]   # bullish, bearish engulfing, red confirmation
sig = P.entry_signal(K(path_rows(rising) + top_tail), "short", candle_on=True, chart_on=False)
assert sig and sig["side"] == "bearish" and abs(sig["stop"] - 201.0) < 1e-9
assert abs(sig["close"] - 198.6) < 1e-9
print("ok  bearish engulfing waits for a red confirmation, stop at the high")

# ---------- chart entries: breakout -> retest -> confirmation close ----------
# Double bottom, neckline ~90.1. Breakout candle closes 91 (index 41), retest candle closes 90.2
# and touches the neckline (index 42), confirmation candle closes 92 bullish (index 43, latest).
w = zigzag([100, 80, 90, 80.5, 89], 10)            # 41 closes, ends at 89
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


# ---------- candlestick entries only on a finished candle ----------
import time as _time
forming_rows = list(kl)
forming_k = [list(r) for r in forming_rows]
forming_k[-1][0] = _time.time() * 1000 - 60_000        # the engulfing candle opened a minute ago: still forming
assert P.entry_signal(forming_k, "long", candle_on=True, chart_on=False) is None
print("ok  candle entry ignored while the engulfing candle is still forming")


# ---------- hammer at a low: wait for the next candle to close green ----------
hist_down = zigzag([200, 100], 48)                                          # 49 closes, falling to 100
hammer_bars = [(100.5, 100.6, 99.4, 99.5),                                  # bearish candle (hammer needs a down candle)
               (99.0, 99.9, 93.0, 99.8)]                                    # hammer: small body near top, long lower shadow
def hist_rows(tail):
    return K(path_rows(hist_down)[:-1] + [(hist_down[-1], hist_down[-1] + 0.1, hist_down[-1] - 0.1, hist_down[-1])] + tail)

green_confirm = hist_rows(hammer_bars + [(99.8, 100.0, 99.7, 99.95)])        # closes green at 99.95, below the first candle midpoint (100.0) so it is not a morning star
sig = P.entry_signal(green_confirm, "long", candle_on=True, chart_on=False)
print("ok  hammer at low + green close ->", sig and sig["how"])
assert sig and sig["name"] == "Hammer" and sig["side"] == "bullish"
assert abs(sig["close"] - 99.95) < 1e-9 and abs(sig["stop"] - 93.0) < 1e-9

red_confirm = hist_rows(hammer_bars + [(99.8, 99.9, 98.5, 98.6)])           # next candle closes red
assert P.entry_signal(red_confirm, "long", candle_on=True, chart_on=False) is None
print("ok  hammer at low + red close -> no entry")

# the hammer is not at a low if it is at the top of a rising market
hist_up = zigzag([100, 200], 48)
top_hammer = [(199.5, 200.6, 199.3, 200.5),                                 # bullish candle first
              (200.0, 200.3, 194.0, 200.3)]                                 # hammer shape, but at the top
top = K(path_rows(hist_up)[:-1] + [(hist_up[-1], hist_up[-1] + 0.1, hist_up[-1] - 0.1, hist_up[-1])] +
        [(199.5, 200.6, 199.3, 200.5), (200.0, 200.3, 194.0, 200.3), (200.3, 201.0, 200.2, 200.9)])
top_sig = P.entry_signal(top, "long", candle_on=True, chart_on=False)
assert top_sig is None or top_sig["name"] != "Hammer", top_sig
print("ok  hammer at the top of a rise is not a long entry")

# forming confirmation candle: no entry until it has closed
forming = [list(r) for r in green_confirm]
forming[-1][0] = _time.time() * 1000 - 60_000
assert P.entry_signal(forming, "long", candle_on=True, chart_on=False) is None
print("ok  hammer waits: a forming confirmation candle gives no entry")

# ---------- hanging man at a high: wait for the next candle to close red ----------
hm_bars = [(199.5, 200.6, 199.3, 200.5),                                    # bullish candle first
           (199.6, 200.4, 194.0, 200.3)]                                    # hanging man: small body near top, long lower shadow
def hm_rows(tail):
    return K(path_rows(hist_up)[:-1] + [(hist_up[-1], hist_up[-1] + 0.1, hist_up[-1] - 0.1, hist_up[-1])] + tail)

red_after = hm_rows(hm_bars + [(200.2, 201.5, 199.9, 200.1)])                # closes red at 200.1 above the first midpoint (no evening star); high 201.5 is clear of the hanging man high so it is not a tweezer top
sig = P.entry_signal(red_after, "short", candle_on=True, chart_on=False)
print("ok  hanging man at high + red close ->", sig and sig["how"])
assert sig and sig["name"] == "Hanging Man" and sig["side"] == "bearish"
assert abs(sig["close"] - 200.1) < 1e-9 and abs(sig["stop"] - 200.4) < 1e-9

green_after = hm_rows(hm_bars + [(200.2, 200.9, 200.1, 200.8)])             # next candle closes green
assert P.entry_signal(green_after, "short", candle_on=True, chart_on=False) is None
print("ok  hanging man + green close -> no entry")

# a hanging-man shape at the bottom of a fall is not a short entry
hist_fall = K(path_rows(zigzag([200, 100], 48))[:-1] + [(100.0, 100.1, 99.9, 100.0)] +
              [(99.5, 99.6, 99.4, 99.9), (99.6, 99.7, 93.0, 99.7), (99.7, 99.8, 99.2, 99.3)])
fall_sig = P.entry_signal(hist_fall, "short", candle_on=True, chart_on=False)
assert fall_sig is None or fall_sig["name"] != "Hanging Man", fall_sig
print("ok  hanging man at the bottom of a fall is not a short entry")

hm_forming = [list(r) for r in red_after]
hm_forming[-1][0] = _time.time() * 1000 - 60_000
assert P.entry_signal(hm_forming, "short", candle_on=True, chart_on=False) is None
print("ok  hanging man waits: a forming confirmation candle gives no entry")
print("confirmed candlestick checks passed")


# ---------- every one-candle pattern waits for the next candle in its direction ----------
def single_case(hist_closes, pre, pattern_bar, confirm_bar, side):
    rows = K(path_rows(hist_closes)[:-1] + [(hist_closes[-1], hist_closes[-1] + 0.1, hist_closes[-1] - 0.1, hist_closes[-1])] + pre + [pattern_bar, confirm_bar])
    return P.entry_signal(rows, side, candle_on=True, chart_on=False)


# Inverted hammer at a low: bearish candle first, then body 99.2-99.7 with upper shadow to 103, next candle green
ih = single_case(hist_down, [(100.5, 100.6, 99.4, 99.5)], (99.2, 103.0, 99.0, 99.7), (99.7, 100.0, 99.6, 99.95), "long")
assert ih and ih["name"] == "Inverted Hammer" and abs(ih["close"] - 99.95) < 1e-9 and abs(ih["stop"] - 99.0) < 1e-9
assert single_case(hist_down, [(100.5, 100.6, 99.4, 99.5)], (99.2, 103.0, 99.0, 99.7), (99.7, 99.8, 98.9, 99.0), "long") is None
print("ok  inverted hammer: waits for a green close; red close -> no entry")

# Dragonfly doji at a low: long lower shadow to 93, next candle green
dfd = single_case(hist_down, [(100.5, 100.6, 99.4, 99.5)], (100.0, 100.1, 93.0, 100.05), (99.8, 100.0, 99.7, 99.95), "long")
assert dfd and dfd["name"] == "Dragonfly Doji" and abs(dfd["stop"] - 93.0) < 1e-9
assert single_case(hist_down, [(100.5, 100.6, 99.4, 99.5)], (100.0, 100.1, 93.0, 100.05), (99.8, 99.9, 99.5, 99.6), "long") is None
print("ok  dragonfly doji: waits for a green close; red close -> no entry")

# Shooting star at a high: bullish candle first, body 199.5-200.0 with upper shadow to 204, next candle red
ss = single_case(hist_up, [(199.5, 200.6, 199.3, 200.5)], (199.5, 204.0, 199.5, 200.0), (200.4, 200.5, 200.0, 200.1), "short")
assert ss and ss["name"] == "Shooting Star" and abs(ss["close"] - 200.1) < 1e-9 and abs(ss["stop"] - 204.0) < 1e-9
assert single_case(hist_up, [(199.5, 200.6, 199.3, 200.5)], (199.5, 204.0, 199.5, 200.0), (200.0, 200.9, 199.9, 200.8), "short") is None
print("ok  shooting star: waits for a red close; green close -> no entry")

# Gravestone doji at a high: long upper shadow to 204, next candle red
gs = single_case(hist_up, [(199.5, 200.6, 199.3, 200.5)], (200.0, 204.0, 199.95, 200.05), (200.4, 200.5, 200.0, 200.1), "short")
assert gs and gs["name"] == "Gravestone Doji" and abs(gs["stop"] - 204.0) < 1e-9
assert single_case(hist_up, [(199.5, 200.6, 199.3, 200.5)], (200.0, 204.0, 199.95, 200.05), (200.0, 200.9, 199.9, 200.8), "short") is None
print("ok  gravestone doji: waits for a red close; green close -> no entry")

# the direction must match the side: a bullish pattern never shorts, a bearish one never longs
assert single_case(hist_up, [(199.5, 200.6, 199.3, 200.5)], (199.5, 204.0, 199.5, 200.0), (200.4, 200.5, 200.0, 200.1), "long") is None
print("ok  a bearish one-candle pattern is not taken on the long side")
print("one-candle confirmation checks passed")


# ---------- two-candle patterns: wait for the next candle in their direction ----------
def two_case(hist_closes, pre, patt, confirm, side):
    last = hist_closes[-1]
    rows = K(path_rows(hist_closes)[:-1] + [(last, last + 0.1, last - 0.1, last)] + pre + patt + [confirm])
    return P.entry_signal(rows, side, candle_on=True, chart_on=False)


BULL_PRE = [(100.5, 100.6, 99.4, 99.5)]                 # bearish, large body (100.5 -> 99.5)
BEAR_PRE = [(99.5, 100.6, 99.4, 100.5)]                 # bullish, large body (99.5 -> 100.5)

sig = two_case(hist_down, BULL_PRE, [(99.2, 100.3, 99.0, 100.2)], (100.2, 100.8, 100.1, 100.6), "long")
assert sig and sig["name"] == "Piercing Pattern" and abs(sig["close"] - 100.6) < 1e-9 and abs(sig["stop"] - 99.0) < 1e-9
assert two_case(hist_down, BULL_PRE, [(99.2, 100.3, 99.0, 100.2)], (100.2, 100.3, 99.9, 99.95), "long") is None
print("ok  piercing pattern: green confirmation -> entry at its close; red -> none")

sig = two_case(hist_down, BULL_PRE, [(99.8, 100.1, 99.6, 100.0)], (100.0, 100.6, 99.9, 100.5), "long")
assert sig and sig["name"] in ("Bullish Harami", "Tweezer Bottom") and abs(sig["stop"] - 99.4) < 1e-9
assert two_case(hist_down, BULL_PRE, [(99.8, 100.1, 99.6, 100.0)], (100.0, 100.1, 99.5, 99.6), "long") is None
print("ok  bullish harami / tweezer bottom: green confirmation -> entry; red -> none")

sig = two_case(hist_down, BULL_PRE, [(99.6, 100.2, 99.4, 100.1)], (100.1, 100.4, 100.0, 100.3), "long")
assert sig and sig["name"] in ("Tweezer Bottom", "Bullish Harami") and abs(sig["stop"] - 99.4) < 1e-9
print("ok  tweezer bottom: low equal to the first low, green confirmation -> entry")

sig = two_case(hist_up, BEAR_PRE, [(100.7, 100.8, 99.6, 99.7)], (99.7, 99.8, 98.9, 99.0), "short")
assert sig and sig["name"] in ("Dark Cloud Cover", "Tweezer Top") and abs(sig["stop"] - 100.8) < 1e-9
assert two_case(hist_up, BEAR_PRE, [(100.7, 100.8, 99.6, 99.7)], (99.7, 99.9, 99.5, 99.8), "short") is None
print("ok  dark cloud cover: red confirmation -> entry at its close; green -> none")

sig = two_case(hist_up, BEAR_PRE, [(100.2, 100.4, 99.9, 100.0)], (100.0, 100.0, 99.2, 99.3), "short")
assert sig and sig["name"] in ("Bearish Harami", "Tweezer Top") and abs(sig["stop"] - 100.6) < 1e-9
assert two_case(hist_up, BEAR_PRE, [(100.2, 100.4, 99.9, 100.0)], (100.0, 100.6, 99.9, 100.5), "short") is None
print("ok  bearish harami / tweezer top: red confirmation -> entry; green -> none")

sig = two_case(hist_up, BEAR_PRE, [(100.4, 100.6, 99.6, 99.7)], (99.7, 99.8, 98.9, 99.0), "short")
assert sig and sig["name"] == "Tweezer Top" and abs(sig["stop"] - 100.6) < 1e-9
print("ok  tweezer top: equal highs, red confirmation -> entry at its close")
print("two-candle confirmation checks passed")
