"""Reversal SHORT: coins up >= 14% in 24h, then a 15m breakdown."""
import common as cm
import engine

CFG = dict(
    name="rev_short",
    state_path=cm.os.path.join(cm.STATE_DIR, "state_rev_short.json"),
    label="REVERSAL SHORT",
    tag="[REVERSAL SHORT] ",
    side="short",
    min_change=14.0,
    max_change=60.0,
    min_volume=1_000_000,
    rsi_lo=22, rsi_hi=48,
)

if __name__ == "__main__":
    engine.run(CFG)