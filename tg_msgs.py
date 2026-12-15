"""Compact, colourful Telegram messages. Only these are sent by the trading code:
  * entry with its current SL
  * SL updates (ladder moves)
  * 'already open' signals (skipped)
  * how a trade closed (by SL or updated SL)
"""


def _p(x):
    return format(x, ".10f").rstrip("0").rstrip(".")


def _side(side):
    return "SHORT" if side == "short" else "LONG"


def _badge(side):
    return "🔴📉 SHORT" if side == "short" else "🟢🚀 LONG"


def entry(label, sym, side, entry_px, sl_px, env=""):
    tail = f" 🧪[{env}]" if env else ""
    return (f"{_badge(side)} 🔔 {label} 💎 {sym}{tail}\n"
            f"🎯 Entry {_p(entry_px)}\n"
            f"🛑 SL {_p(sl_px)}")


def sl_updated(label, sym, side, sl_px, price_move_pct):
    return (f"🔄🟡 {label} 💎 {sym} {_side(side)} SL moved\n"
            f"🛡️ New SL {_p(sl_px)} | 📈 price {price_move_pct:+g}%")


def already_open(label, sym):
    return f"🔓🟠 {label} 💎 {sym} already open, signal skipped"


def closed(label, sym, side, reason, entry_px, exit_px, pct, pnl, env=""):
    tail = f" 🧪[{env}]" if env else ""
    icon = "✅💰" if pnl > 0 else "❌🔻" if pnl < 0 else "⚪"
    return (f"🔒 {icon} {label} 💎 {sym} {_side(side)} closed{tail}\n"
            f"📝 {reason}\n"
            f"🎯 {_p(entry_px)} ➡️ {_p(exit_px)} | {pct:+.2f}% | 💵 {pnl:+.2f} USD")
