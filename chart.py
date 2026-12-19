"""One Telegram message per trade event: the text is the caption of the chart photo.

announce(text, spec)
    spec None            -> plain text message
    ("entry", sym, side, entry, stop, level)   -> entry chart + text
    ("closed", sym, side, entry, exit_px[, opened_ms])  -> close chart + text (entry and exit candle white)
If the chart cannot be drawn or sent, the text is sent on its own, so a message is never
lost. Duplicate text is skipped (tg_dedupe), so a repeated event is not sent twice.
Charts use finished 15m candles only (the same ones the signal used).
"""
import io
import os
import time

import requests

import market_data as md
import tg_dedupe

CANDLES = 60                 # 15m candles shown (~15 hours)
INTERVAL = "15m"
TIMEOUT = 15
CAPTION_MAX = 1024           # Telegram photo caption limit
TEXT_MAX = 4000

COLORS = {"entry": "#ff8c00", "stop": "#ff3b3b", "level": "#ffffff", "exit": "#c77dff",
          "up": "#2a9d8f", "down": "#e76f51", "breakout": "#ffffff", "text": "#e6e6e6", "grid": "#2a2a2a"}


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


def _render(title, rows, lines, highlight=None, forming=None, overlay=None):
    import matplotlib
    matplotlib.use("Agg")                      # no display needed on the runner
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    bg = "#000000"
    fig, ax = plt.subplots(figsize=(9, 5), dpi=110, facecolor=bg)
    ax.set_facecolor(bg)
    if highlight is None:
        hl = set()
    elif isinstance(highlight, (set, list, tuple)):
        hl = set(highlight)
    else:
        hl = {highlight}
    for i, c in enumerate(rows):
        o, h, l, cl = float(c[1]), float(c[2]), float(c[3]), float(c[4])
        if i in hl:
            # breakout / entry / exit candle: white body with a white outline
            col, edge, wick = COLORS["breakout"], "#ffffff", "#ffffff"
        elif i == forming:
            # still forming: hollow with a dashed outline
            fc = COLORS["up"] if cl >= o else COLORS["down"]
            ax.vlines(i, l, h, color=fc, linewidth=1)
            ax.add_patch(plt.Rectangle((i - 0.35, min(o, cl)), 0.7, max(abs(cl - o), 1e-12),
                                       facecolor=bg, edgecolor=fc, linewidth=1, linestyle="--"))
            continue
        else:
            col = COLORS["up"] if cl >= o else COLORS["down"]
            edge, wick = col, col
        ax.vlines(i, l, h, color=wick, linewidth=1)
        ax.add_patch(plt.Rectangle((i - 0.35, min(o, cl)), 0.7, max(abs(cl - o), 1e-12),
                                   facecolor=col, edgecolor=edge, linewidth=0.8))
    # pattern overlay: shaded span of the pattern and its lines (dashed)
    if overlay:
        i0, i1 = overlay["span"]
        ax.axvspan(i0 - 0.5, i1 + 0.5, color="#ffffff", alpha=0.07, zorder=0,
                   label=overlay["name"])
        for j, (x0, y0, x1, y1) in enumerate(overlay["lines"]):
            ax.plot([x0, x1], [y0, y1], color="#ffd166", linestyle="--", linewidth=1.4,
                    label="Pattern line" if j == 0 else None)
    # solid, full-width price lines
    for val, key, name in lines:
        if val:
            ax.axhline(val, color=COLORS[key], linestyle="-", linewidth=1.6, label=f"{name} {val:g}")

    # price scale on the right, with more values
    ax.yaxis.tick_right()
    ax.yaxis.set_label_position("right")
    ax.yaxis.set_major_locator(MaxNLocator(nbins=14))
    ax.tick_params(axis="y", colors=COLORS["text"], labelsize=8)
    ax.grid(True, axis="y", color=COLORS["grid"], linewidth=0.8)
    for spine in ax.spines.values():
        spine.set_color("#444444")

    ax.set_title(title, color=COLORS["text"], fontsize=11)
    ax.set_xlim(-1, len(rows))
    ax.set_xticks([])
    leg = ax.legend(loc="upper left", fontsize=8, facecolor=bg, edgecolor="#444444")
    for t in leg.get_texts():
        t.set_color(COLORS["text"])
    buf = io.BytesIO()
    fig.tight_layout()
    fig.savefig(buf, format="png", facecolor=bg)
    plt.close(fig)
    return buf.getvalue()


def _overlay(rows, pinfo):
    """Map the pattern's open times onto chart x positions (candle index).

    A line that starts before the visible candles is cut at the first visible candle and
    its price there is found on the same straight line, so the drawn line keeps its slope
    and position (it is not moved to the chart's left edge at the old price)."""
    first_t, last_t = rows[0][0], rows[-1][0]

    def idx(t):
        for i, cd in enumerate(rows):
            if cd[0] >= t:
                return i
        return len(rows) - 1

    def clip(t_a, p_a, t_b, p_b):
        if t_a < first_t and t_b > t_a:           # starts before the window: move the start to the window edge
            p_a = p_a + (p_b - p_a) * (first_t - t_a) / (t_b - t_a)
            t_a = first_t
        if t_b > last_t and t_b != t_a:           # ends after the window: move the end to the last candle
            p_b = p_a + (p_b - p_a) * (last_t - t_a) / (t_b - t_a)
            t_b = last_t
        return t_a, float(p_a), t_b, float(p_b)

    t0, t1 = pinfo["span"]
    i0, i1 = idx(max(t0, first_t)), len(rows) - 1
    segs = []
    for seg in pinfo.get("lines") or []:
        t_a, p_a, t_b, p_b = clip(float(seg[0]), float(seg[1]), float(seg[2]), float(seg[3]))
        segs.append((idx(t_a), p_a, idx(t_b), p_b))
    return {"name": pinfo["name"], "span": (i0, i1), "lines": segs}


def _build(spec):
    """Return PNG bytes for a spec, or None (reason is logged)."""
    kind, sym, side, entry = spec[0], spec[1], spec[2], float(spec[3])
    word = "LONG" if side == "long" else "SHORT"
    pinfo = None
    if kind == "entry":
        stop, level = float(spec[4]), (float(spec[5]) if spec[5] else None)
        pinfo = spec[6] if len(spec) > 6 else None
        title = f"{sym} {word} - 15m, entry {entry:g}"
        if pinfo:
            title = f"{sym} {word} - 15m, {pinfo['name']}, entry {entry:g}"
        lines = [(entry, "entry", "Entry"), (stop, "stop", "Stop"), (level, "level", "Breakout level")]
    else:
        exit_px = float(spec[4])
        opened = int(spec[5]) if len(spec) > 5 and spec[5] else None
        title = f"{sym} {word} closed - entry {entry:g}, exit {exit_px:g}"
        lines = [(entry, "entry", "Entry"), (exit_px, "exit", "Exit")]
    try:
        now = int(time.time() * 1000)
        n = CANDLES
        if kind != "entry" and opened:
            # long enough to include the entry candle (at most 300 candles)
            n = min(300, max(CANDLES, int((now - opened) / 900000) + 8))
        rows = md.klines(sym, INTERVAL, n + 1)[-n:]               # includes the candle still forming
    except Exception as e:                     # noqa: BLE001
        print(f"chart {sym}: no candles ({type(e).__name__}: {e})", flush=True)
        return None
    if not rows:
        print(f"chart {sym}: no candles", flush=True)
        return None
    closed = [i for i, c in enumerate(rows) if c[6] < now]        # close time already passed
    last_closed = closed[-1] if closed else None
    forming = next((i for i, c in enumerate(rows) if c[6] >= now), None)
    if forming is not None:
        title = title + "  (last candle still forming)"
    try:
        if kind == "entry":
            highlight = last_closed                 # the breakout / signal candle, white
        else:
            # closed chart: the entry candle (last finished candle before the trade opened)
            # and the exit candle (the candle the trade closed in), both white
            entry_i = None
            if opened:
                before = [i for i, cd in enumerate(rows) if cd[6] < opened]
                entry_i = before[-1] if before else None
            exit_i = next((i for i, cd in enumerate(rows) if cd[0] <= now <= cd[6]), len(rows) - 1)
            highlight = {x for x in (entry_i, exit_i) if x is not None}
        overlay = None
        if pinfo:
            overlay = _overlay(rows, pinfo)
        return _render(title, rows, lines, highlight=highlight, forming=forming, overlay=overlay)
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
