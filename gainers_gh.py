"""Momentum LONG: coins up >= 7% in 24h, then a 15m breakout."""
import common as cm
import engine

CFG = dict(
    name="gainers_gh",
    state_path=cm.os.path.join(cm.STATE_DIR, "state_gainers_gh.json"),
    label="BREAKOUT LONG",
    tag="",
    side="long",
    min_change=7.0,
    max_change=60.0,
    min_volume=1_000_000,
    rsi_lo=52, rsi_hi=78,
)

if __name__ == "__main__":
    engine.run(CFG)