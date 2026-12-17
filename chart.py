"""Entry chart sent to Telegram right after a trade is taken.

notify_with_chart(sym, side, entry, stop, level, caption) draws the last 15m candles
with the entry, the stop and the breakout level, and sends it as a Telegram photo.

It never raises: the text entry message has already been sent by the scanner, so if the
chart cannot be drawn or sent (no matplotlib, Spot unreachable, Telegram error) it only
logs the reason and returns.
"""
import io
import os

import requests

import market_data as md

CANDLES = 60                 # 15m candles shown (~15 hours)
INTERVAL = "15m"
TIMEOUT = 15

COLORS = {"entry": "#2d7dd2", "stop": "#d62828", "level": "#f4a300", "up": "#2a9d8f", "down": "#e76f51"}


def _telegram_photo(png, caption):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("chart: Telegram not configured, chart not sent", flush=True)
        return
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data={"chat_id": chat, "caption": caption[:1024]},
        files={"photo": ("entry.png", png, "image/png")},
        timeout=TIMEOUT,
    )
    print("Telegram photo:", r.status_code, r.text[:120], flush=True)


def _render(sym, side, entry, stop, level, rows):
    import matplotlib
    matplotlib.use("Agg")                      # no display needed on the runner
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(9, 5), dpi=110)
    for i, c in enumerate(rows):
        o, h, l, cl = float(c[1]), float(c[2]), float(c[3]), float(c[4])
        col = COLORS["up"] if cl >= o else COLORS["down"]
        ax.vlines(i, l, h, color=col, linewidth=1)
        ax.add_patch(plt.Rectangle((i - 0.35, min(o, cl)), 0.7, max(abs(cl - o), 1e-12), color=col))

    for val, key, name in ((entry, "entry", "Entry"), (stop, "stop", "Stop"), (level, "level", "Breakout level")):
        if val:
            ax.axhline(val, color=COLORS[key], linestyle="--", linewidth=1.2, label=f"{name} {val:g}")

    word = "LONG" if side == "long" else "SHORT"
    ax.set_title(f"{sym} {word} - 15m, entry {entry:g}")
    ax.set_xlim(-1, len(rows))
    ax.set_xticks([])
    ax.grid(alpha=0.25)
    ax.legend(loc="best", fontsize=8)
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def notify_with_chart(sym, side, entry, stop, level, caption):
    try:
        rows = md.klines(sym, INTERVAL, limit=CANDLES)
    except Exception as e:                     # noqa: BLE001
        print(f"chart {sym}: no candles ({type(e).__name__}: {e}), chart skipped", flush=True)
        return
    if not rows:
        print(f"chart {sym}: no candles, chart skipped", flush=True)
        return
    try:
        png = _render(sym, side, float(entry), float(stop), float(level) if level else None, rows)
    except ImportError:
        print("chart: matplotlib is not installed (pip install matplotlib), chart skipped", flush=True)
        return
    except Exception as e:                     # noqa: BLE001
        print(f"chart {sym}: render failed ({type(e).__name__}: {e}), chart skipped", flush=True)
        return
    try:
        _telegram_photo(png, caption)
    except Exception as e:                     # noqa: BLE001
        print(f"chart {sym}: Telegram photo failed: {e}", flush=True)
