"""Pure trailing-stop maths (no network, no state): the stop-loss ladder used by both
strategies, plus the stop-validity helpers behind the -2021 handling.

Stop-loss ladder:
  gain < +5%          -> initial stop: breakout candle low/high, never looser than 5%
  gain >= +5%         -> profit lock, updated about every 10 s:
                         lock = gain - 5, so +5% = breakeven (entry), +6% = +1%,
                         +10% = +5%, +50% = +45%
  gain >= +100%       -> lock stays at +95%
For shorts "gain" is the fall in price and the stop moves down.

The gain is measured from the BEST price since entry: the highest high for a long, the lowest low
for a short (1m candle extremes plus the live price), not from the current price.

The gain is tracked in whole percent (a step is the gain level: 5, 6, 7, ... 100), so
the stop moves on every full percent of gain.
"""
import math

LADDER_STEP = 5            # gain % where the profit lock starts (breakeven)
LOCK_OFFSET = 5            # lock = gain - LOCK_OFFSET
LOCK_CAP = 95              # the lock stops rising here (reached at +100% gain)


def body_high(row):
    """High of a candle's BODY (max of open and close). Wicks are never used."""
    return max(float(row[1]), float(row[4]))


def body_low(row):
    """Low of a candle's BODY (min of open and close). Wicks are never used."""
    return min(float(row[1]), float(row[4]))


def is_long(side):
    return side == "long"


def gain_pct(side, ref, px):
    """Profit in % of `ref` when the price is `px`."""
    if side == "long":
        return (px / ref - 1) * 100
    return (ref - px) / ref * 100


def ladder_step(gain, tp_pct=None):
    """Highest whole-percent gain reached (0 below +5%). The epsilon keeps 4.9999999 from
    rounding down past a true 5.0. Stop moves on every full percent."""
    step = max(0, math.floor(gain + 1e-9))
    return step if tp_pct is None else min(step, int(tp_pct * 100))


def lock_pct(step):
    """Profit locked in % of entry for a completed step (0 at breakeven, 95 from +100%)."""
    return min(step, LADDER_STEP + LOCK_CAP) - LOCK_OFFSET


# Trailing-stop settings, editable in filters.json (top-level "trail" block):
#   TRAIL_PCT    = trail distance in % from the best price (the stop sits this far below the best high
#                  for a long, above the best low for a short);
#   ACTIVATE_PCT = the trail starts once the best price is at least this % past entry.
import filters_cfg

_TRAIL = filters_cfg.load_trail({"TRAIL_PCT": 3.0, "ACTIVATE_PCT": 1.0})
TRAIL_PCT = _TRAIL["TRAIL_PCT"]
ACTIVATE_PCT = _TRAIL["ACTIVATE_PCT"]


def trail_active(side, entry, best):
    """True once the best price since entry is at least ACTIVATE_PCT (1%) in profit.
    Before that the stop stays at the initial stop. Rounded so 101/100 counts as exactly 1%."""
    return round(gain_pct(side, entry, best), 9) >= ACTIVATE_PCT


def trail_stop(side, entry, best, init_stop=None, max_loss=0.05):
    """Trailing stop = best price minus (plus) TRAIL_PCT %. Until the trail is active the stop is
    the initial stop. Never looser than the initial stop. The caller keeps it monotone (tighter() only)."""
    first = initial_stop(side, entry, max_loss, init_stop)
    if not trail_active(side, entry, best):
        return first
    if is_long(side):
        return max(best * (1 - TRAIL_PCT / 100), first)
    return min(best * (1 + TRAIL_PCT / 100), first)


def hard_stop(side, entry, max_loss):
    return entry * (1 - max_loss) if side == "long" else entry * (1 + max_loss)


def ladder_stop(side, entry, step):
    """Stop price for a completed step (>= LADDER_STEP)."""
    d = lock_pct(step) / 100
    return entry * (1 + d) if side == "long" else entry * (1 - d)


def initial_stop(side, entry, max_loss, init_stop=None):
    """First stop: the breakout candle low (long) / high (short) when known and on the loss
    side of the entry, but never looser than the max-loss hard stop (5% from entry)."""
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
    if side == "long":
        c = min(trigger, mark * (1 - buffer_pct / 100))
        return math.floor(c / tick) * tick
    c = max(trigger, mark * (1 + buffer_pct / 100))
    return math.ceil(c / tick) * tick
