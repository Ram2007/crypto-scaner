"""Compact Telegram messages. Only these are sent by the trading code:
  * entry with its current SL
  * SL updates (ladder moves)
  * 'already open' signals (skipped)
  * how a trade closed (by SL or updated SL)

Each detail is on its own line. The strategy label, the word SHORT and the
[testnet]/[live] tag are never shown (the label/env arguments are accepted but ignored).
"""


def _p(x):
    return format(x, ".10f").rstrip("0").rstrip(".")


def _badge(side):
    return "🔴📉" if side == "short" else "🟢🚀 LONG"


def _tag(side):
    return "" if side == "short" else "LONG "


def entry(label, sym, side, entry_px, sl_px, env="", pattern=None):
    """pattern: None, or {"name", "kind" ("chart"|"candle"), "how"} - says in what way the
    breakout happened (e.g. the neckline crossed on the latest 15m candle)."""
    text = (f"{_badge(side)} 🔔\n"
            f"💎 {sym}\n"
            f"🎯 Entry {_p(entry_px)}\n"
            f"🛑 SL {_p(sl_px)}")
    if pattern:
        word = "Breakout" if pattern.get("kind") == "chart" else "Trigger"
        text += f"\n📐 Pattern: {pattern['name']}"
        if pattern.get("how"):
            text += f"\n⚡ {word}: {pattern['how']}"
    return text


def sl_updated(label, sym, side, sl_px, price_move_pct):
    return (f"🔄🟡 {_tag(side)}SL moved\n"
            f"💎 {sym}\n"
            f"🔐 Locked SL {_p(sl_px)}\n"
            f"📈 {'Low' if side == 'short' else 'High'} {price_move_pct:+g}%")


def already_open(label, sym):
    return f"🔓🟠 already open, signal skipped\n💎 {sym}"


def closed(label, sym, side, reason, entry_px, exit_px, pct, pnl, env=""):
    icon = "✅💰" if pnl > 0 else "❌🔻" if pnl < 0 else "⚪"
    return (f"🔒 {icon} {_tag(side)}closed\n"
            f"💎 {sym}\n"
            f"📝 {reason}\n"
            f"🎯 Entry {_p(entry_px)}\n"
            f"🏁 Exit {_p(exit_px)}\n"
            f"📊 {pct:+.2f}%\n"
            f"💵 {pnl:+.2f} USD")
