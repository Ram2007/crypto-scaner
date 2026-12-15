"""Pure trailing-stop maths (no network, no state): the 5% ladder used by both
strategies, plus the stop-validity helpers behind the -2021 handling.

Ladder (unchanged from the scanners):
  gain >= +5%  -> stop at entry (breakeven)
  gain >= +10% -> stop at +5%, +15% -> +10% ... capped by the take-profit.
For shorts "gain" is the fall in price and the stop moves down.
"""
LADDER_STEP = 5


def is_long(side):
    return side == "long"


def gain_pct(side, ref, px):
    """Profit in % of `ref` when the price is `px`."""
    if side == "long":
        return (px / ref - 1) * 100
    return (ref - px) / ref * 100


def ladder_step(gain, tp_pct=None):
    """Highest completed ladder step for this gain (0 if below the first step).
    No target is used, so the ladder is uncapped (tp_pct=None)."""
    step = int((gain + 1e-9) // LADDER_STEP) * LADDER_STEP   # epsilon: 229.99999999 is 230
    return step if tp_pct is None else min(step, int(tp_pct * 100))


def hard_stop(side, entry, max_loss):
    return entry * (1 - max_loss) if side == "long" else entry * (1 + max_loss)


def ladder_stop(side, entry, step):
    """Stop price for a completed step (>= LADDER_STEP)."""
    d = (step - LADDER_STEP) / 100
    return entry * (1 + d) if side == "long" else entry * (1 - d)


def initial_stop(side, entry, max_loss, init_stop=None):
    """First stop: the breakout candle low (long) / high (short) when known and on the loss
    side of the entry, but never looser than the max-loss hard stop."""
    hard = hard_stop(side, entry, max_loss)
    if not init_stop:
        return hard
    if side == "long":
        return max(hard, init_stop) if init_stop < entry else hard
    return min(hard, init_stop) if init_stop > entry else hard


def desired_stop(side, entry, step, max_loss, init_stop=None):
    if step >= LADDER_STEP:
        return ladder_stop(side, entry, step)
    return initial_stop(side, entry, max_loss, init_stop)


def tighter(side, a, b):
    """True if stop `a` protects more than stop `b` (closer to / past the entry)."""
    return a > b if side == "long" else a < b


def valid_vs_mark(side, trigger, mark):
    """A stop only rests if it is on the loss side of the current price. A SELL stop
    (long) must be below the mark, a BUY stop (short) above it; otherwise Binance
    answers -2021 'Order would immediately trigger'."""
    return trigger < mark if side == "long" else trigger > mark


def clamp_to_mark(side, trigger, mark, buffer_pct, tick):
    """Tightest stop that can legally rest: `buffer_pct` beyond the mark, rounded
    away from the price to a whole tick. Never looser than the requested trigger."""
    import math
    if side == "long":
        c = min(trigger, mark * (1 - buffer_pct / 100))
        return math.floor(c / tick) * tick
    c = max(trigger, mark * (1 + buffer_pct / 100))
    return math.ceil(c / tick) * tick
