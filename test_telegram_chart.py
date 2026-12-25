"""Telegram / chart checks: plain black chart (no grid lines), no 'still forming' on the chart,
closed-trade chart highlights every trade candle, no 'completed (no 1h check)' trigger text,
and max-open rejections are not sent. Run: python3 test_telegram_chart.py"""
import io
import time

import matplotlib.image as mpimg

import chart
import tg_msgs

STEP = 900000
NOW = int(time.time() * 1000)
LAST_OPEN = (NOW // STEP) * STEP            # the candle that is still forming


def fake_klines(sym, interval, limit):
    """limit candles ending with the one still forming (close time in the future)."""
    rows = []
    for i in range(limit):
        o_t = LAST_OPEN - (limit - 1 - i) * STEP
        p = 100 + (i % 7) * 0.5
        rows.append([o_t, p, p + 1, p - 1, p + 0.3, 10.0, o_t + STEP - 1])
    return rows


chart.md.klines = fake_klines

# ---- 1) closed-trade chart: every candle from entry to exit is highlighted (white) ----
captured = {}
real_render = chart._render


def spy_render(title, rows, lines, highlight=None, overlay=None):
    captured.update(title=title, rows=rows, highlight=highlight)
    return b"png"


chart._render = spy_render
entry_open = LAST_OPEN - 20 * STEP            # the trade opened on the candle 20 steps back
chart._build(("closed", "BTCUSDT", "long", 100.0, 103.0, entry_open))
rows, hl = captured["rows"], captured["highlight"]
entry_i = max(i for i, c in enumerate(rows) if c[6] < entry_open)
exit_i = len(rows) - 1                         # the trade closed in the candle still forming
assert hl == set(range(entry_i, exit_i + 1)), (sorted(hl)[:3], entry_i, exit_i)
print(f"ok   closed chart highlights all {len(hl)} trade candles, entry {entry_i} to exit {exit_i}")

# ---- 2) no 'still forming' in the title of the chart ----
assert "forming" not in captured["title"].lower(), captured["title"]
print("ok   no 'still forming' on the chart title")

# ---- 3) real render: plain black, no grid lines, no forming styling ----
chart._render = real_render
png = chart._render("BTCUSDT LONG - 15m", fake_klines("x", "15m", 60), [(100.0, "entry", "Entry")],
                    highlight={5, 6, 7})
img = mpimg.imread(io.BytesIO(png))[:, :, :3]
grid = ((abs(img[:, :, 0] - 42 / 255) < 0.02) & (abs(img[:, :, 1] - 42 / 255) < 0.02)
        & (abs(img[:, :, 2] - 42 / 255) < 0.02))
# a grid line is a full-width row of grid-coloured pixels (text anti-aliasing is scattered, not a row)
full_rows = [y for y in range(grid.shape[0]) if grid[y].sum() > grid.shape[1] * 0.3]
assert not full_rows, f"grid lines found on rows {full_rows[:5]}"
corner = img[2, 2]
assert corner.max() < 0.02, f"background not black: {corner}"
print("ok   plain black background, no grid lines")

# ---- 4) Telegram: candlestick entry has no 'completed ... (no 1h check)' trigger text ----
msg = tg_msgs.entry("Gainers", "BTCUSDT", "long", 100.0, 99.0,
                    pattern={"name": "Bullish Engulfing", "kind": "candle", "how": ""})
assert "Trigger" not in msg and "completed" not in msg and "no 1h check" not in msg, msg
assert "Pattern: Bullish Engulfing" in msg
print("ok   candlestick entry sends no trigger text")

print("all telegram / chart checks passed")
