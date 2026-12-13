"""Momentum SHORT: coins down >= 7% in 24h, then a 15m breakdown."""
import common as cm
import engine

CFG = dict(
    name="gainers_short",
    state_path=cm.os.path.join(cm.STATE_DIR, "state_gainers_short.json"),
    label="BREAKDOWN SHORT",
    tag="",
    side="short",
    min_change=7.0,
    max_change=60.0,
    min_volume=1_000_000,
    rsi_lo=22, rsi_hi=48,
)

if __name__ == "__main__":
    engine.run(CFG)