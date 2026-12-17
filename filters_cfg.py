"""Filter values read from filters.json, so they can be changed on GitHub without touching code.

filters.json (repo root):
  {"long": {"VOL_MULT": 1.25, ...}, "short": {"VOL_MULT": 1.5, ...}}

Rules:
- A key missing from the file keeps the value written in the scanner.
- A value that is not a number, not finite, out of RANGES, or not a whole number for an
  integer setting is ignored (a warning is logged) and the default is kept.
- If the file is missing or not valid JSON, every default is used.
The values each scan actually used are saved in the state file ("settings"), so the
dashboard can show what is in effect.
"""
import json
import math
import os

PATH = os.environ.get("FILTERS_FILE", "filters.json")

RANGES = {
    "VOL_MIN_PCT_BTC": (0.01, 50), "VOL_MAX_PCT_BTC": (0.1, 100),
    "BODY_OUT_MIN": (0, 1), "WICK_MAX": (0, 1), "VOL_LOOKBACK": (2, 200), "VOL_MULT": (0.5, 5),
    "MAX_EXTENSION_PCT": (0, 20), "SWING_COUNT": (1, 10), "SWING_N": (1, 10), "OBV_EMA": (2, 200),
    "RSI_LO": (0, 100), "RSI_HI": (0, 100), "ADX_MIN": (0, 60),
    "BTC_DROP_4H": (0, 30), "BTC_DROP_1H": (0, 30), "BTC_RISE_4H": (0, 30), "BTC_RISE_1H": (0, 30),
    "MAX_STOP_PCT": (0.5, 20), "MAX_OPEN": (1, 50), "TRADE_USD": (10, 5000), "MARGIN_USD": (1, 1000),
}

_COMMON = ["VOL_MIN_PCT_BTC", "VOL_MAX_PCT_BTC", "BODY_OUT_MIN", "WICK_MAX", "VOL_LOOKBACK",
           "VOL_MULT", "MAX_EXTENSION_PCT", "SWING_COUNT", "SWING_N", "OBV_EMA", "RSI_LO", "RSI_HI",
           "ADX_MIN", "MAX_STOP_PCT", "MAX_OPEN", "TRADE_USD", "MARGIN_USD"]
KEYS = {
    "long": _COMMON + ["BTC_DROP_4H", "BTC_DROP_1H"],
    "short": _COMMON + ["BTC_RISE_4H", "BTC_RISE_1H"],
}


def load(side, current):
    """Return {name: value} to apply on top of the scanner's defaults (current)."""
    try:
        with open(PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:                      # noqa: BLE001
        print(f"filters.json not used ({type(e).__name__}: {e}); defaults kept", flush=True)
        return {}
    block = data.get(side) if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return {}
    out = {}
    for k in KEYS[side]:
        if k not in block or k not in current or k not in RANGES:
            continue
        raw = block[k]
        try:
            x = float(raw)
        except (TypeError, ValueError):
            print(f"filters.json {side}.{k}={raw!r} is not a number; default kept", flush=True)
            continue
        lo, hi = RANGES[k]
        if isinstance(raw, bool) or not math.isfinite(x) or not (lo <= x <= hi):
            print(f"filters.json {side}.{k}={raw!r} out of range {lo}-{hi}; default kept", flush=True)
            continue
        if isinstance(current[k], int):
            if x != int(x):
                print(f"filters.json {side}.{k}={raw!r} must be a whole number; default kept", flush=True)
                continue
            out[k] = int(x)
        else:
            out[k] = x
    if out:
        print(f"filters.json {side} overrides: {out}", flush=True)
    return out


def snapshot(side, g):
    """The values in effect for this side (after load), for the dashboard."""
    return {k: g[k] for k in KEYS[side] if k in g}
