"""One Telegram message per trade event: the text is the caption of the chart photo.

announce(text, spec)
    spec None            -> plain text message
    ("entry", sym, side, entry, stop, level)   -> entry chart + text
    ("closed", sym, side, entry, exit_px)      -> close chart + text
If the chart cannot be drawn or sent, the text is sent on its own, so a message is never
lost. Duplicate text is skipped (tg_dedupe), so a repeated event is not sent twice.
Charts use finished 15m candles only (the same ones the signal used).
"""
import io
import os

import requests

import market_data as md
import tg_dedupe

CANDLES = 60                 # 15m candles shown (~15 hours)
INTERVAL = "15m"
TIMEOUT = 15
CAPTION_MAX = 1024           # Telegram photo caption limit
TEXT_MAX = 4000

COLORS = {"entry": "#2d7dd2", "stop": "#d62828", "level": "#f4a300", "exit": "#7b2cbf",
          "up": "#2a9d8f", "down": "#e76f51"}


def _api(method, **kw):
    token = os.environ.get("TELEGRAM_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        raise RuntimeError("Telegram not configured")
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}",
                      data={"chat_id": chat, **kw.pop("data", {})}, timeout=TIMEOUT, **kw)
    print(f"Telegram {method}:", r.status_code, r.text[:120], flush=True)
    return r.status_code == 200


def _send_text(text):
    try:
        _api("sendMessage", data={"text": text[:TEXT_MAX]})
    except Exception as e:                     # noqa: BLE001
        print("Telegram error:", e, flush=True)


def _render(title, rows, lines):
    import matplotlib
    matplotlib.use("Agg")                      # no display needed on the runner
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(figsize=(9, 5), dpi=110)
    for i, c in enumerate(rows):
        o, h, l, cl = float(c[1]), float(c[2]), float(c[3]), float(c[4])
        col = COLORS["up"] if cl >= o else COLORS["down"]
        ax.vlines(i, l, h, color=col, linewidth=1)
        ax.add_patch(plt.Rectangle((i - 0.35, min(o, cl)), 0.7, max(abs(cl - o), 1e-12), color=col))
    for val, key, name in lines:
        if val:
            ax.axhline(val, color=COLORS[key], linestyle="--", linewidth=1.2, label=f"{name} {val:g}")
    ax.set_title(title)
    ax.set_xlim(-1, len(rows))
    ax.set_xticks([])
    ax.grid(alpha=0.25)
    ax.legend(loc="best", fontsize=8)
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def _build(spec):
    """Return PNG bytes for a spec, or None (reason is logged)."""
    kind, sym, side, entry = spec[0], spec[1], spec[2], float(spec[3])
    word = "LONG" if side == "long" else "SHORT"
    if kind == "entry":
        stop, level = float(spec[4]), (float(spec[5]) if spec[5] else None)
        title = f"{sym} {word} - 15m, entry {entry:g}"
        lines = [(entry, "entry", "Entry"), (stop, "stop", "Stop"), (level, "level", "Breakout level")]
    else:
        exit_px = float(spec[4])
        title = f"{sym} {word} closed - entry {entry:g}, exit {exit_px:g}"
        lines = [(entry, "entry", "Entry"), (exit_px, "exit", "Exit")]
    try:
        rows = md.closed_klines(sym, INTERVAL, CANDLES)
    except Exception as e:                     # noqa: BLE001
        print(f"chart {sym}: no candles ({type(e).__name__}: {e})", flush=True)
        return None
    if not rows:
        print(f"chart {sym}: no candles", flush=True)
        return None
    try:
        return _render(title, rows, lines)
    except ImportError:
        print("chart: matplotlib is not installed (pip install matplotlib)", flush=True)
    except Exception as e:                     # noqa: BLE001
        print(f"chart {sym}: render failed ({type(e).__name__}: {e})", flush=True)
    return None


def announce(text, spec=None):
    """Send `text` once. With a spec, send it as the caption of the chart photo."""
    text = str(text)
    if tg_dedupe.duplicate(text):
        print("Telegram: identical message sent recently, skipped", flush=True)
        return
    png = None
    if spec:
        try:
            png = _build(spec)
        except Exception as e:                 # noqa: BLE001
            print(f"chart: build failed ({type(e).__name__}: {e})", flush=True)
    if png:
        try:
            if _api("sendPhoto", data={"caption": text[:CAPTION_MAX]},
                    files={"photo": ("chart.png", png, "image/png")}):
                if len(text) > CAPTION_MAX:
                    _send_text(text[CAPTION_MAX:])
                return
        except Exception as e:                 # noqa: BLE001
            print(f"chart: photo failed ({type(e).__name__}: {e}), sending text only", flush=True)
    _send_text(text)
