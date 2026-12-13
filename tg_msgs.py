"""Compact Telegram messages. Only these are sent by the trading code:
  * entry with its current SL
  * SL updates (ladder moves)
  * 'already open' signals (skipped)
  * how a trade closed (by SL or updated SL)
"""


def _p(x):
    return format(x, ".10f").rstrip("0").rstrip(".")


def _side(side):
    return "SHORT" if side == "short" else "LONG"


def entry(label, sym, side, entry_px, sl_px, env=""):
    tail = f" [{env}]" if env else ""
    return f"🟢 {label} {sym} {_side(side)} entry {_p(entry_px)}{tail}\n⛔ SL {_p(sl_px)}"


def sl_updated(label, sym, side, sl_px, price_move_pct):
    return f"🔄 {label} {sym} {_side(side)} SL updated to {_p(sl_px)} (price +{price_move_pct}%)"


def already_open(label, sym):
    return f"🔓 {label} {sym} already open, signal skipped"


def closed(label, sym, side, reason, entry_px, exit_px, pct, pnl, env=""):
    tail = f" [{env}]" if env else ""
    return (f"🔒 {label} {sym} {_side(side)} closed: {reason}{tail}\n"
            f"Entry {_p(entry_px)} → {_p(exit_px)} | {pct:+.2f}% | {pnl:+.2f} USD")
