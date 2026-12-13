"""Reversal LONG: coins down >= 14% in 24h, then a 15m breakout."""
import common as cm
import engine

CFG = dict(
    name="rev_long",
    state_path=cm.os.path.join(cm.STATE_DIR, "state_rev_long.json"),
    label="REVERSAL LONG",
    tag="[REVERSAL LONG] ",
    side="long",
    min_change=14.0,
    max_change=60.0,
    min_volume=1_000_000,
    rsi_lo=52, rsi_hi=78,
)

if __name__ == "__main__":
    engine.run(CFG)