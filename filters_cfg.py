"""Filter values read from filters.json, so they can be changed on GitHub without touching code.

filters.json (repo root):
  {"long": {"VOL_MULT": 1.25, ...}, "short": {"VOL_MULT": 1.5, ...}}

Rules:
- PATTERN_CANDLE / PATTERN_CHART (group "pattern"): 1 = enter on candlestick patterns (no 1h or 5m check) /
  on fresh chart-pattern breakouts; 0 = off (default).
- HIGH_RECENT_CANDLES: 0 = off. ENGULF_SHORT (short) / ENGULF_LONG (long): 1 = on, 0 = off. ENGULF_LOOKBACK: 0 = off.
- 5m indicators: a value of 0 turns that indicator off (EMA_FAST/EMA_SLOW, MACD_*, OBV_EMA, ADX_MIN;
  RSI is off when RSI_LO and RSI_HI are both 0, a single 0 just drops that bound).
- A key missing from the file keeps the value written in the scanner.
- A value that is not a number, not finite, out of RANGES, or not a whole number for an
  integer setting is ignored (a warning is logged) and the default is kept.
- If the file is missing or not valid JSON, every default is used.
- Trailing-stop (ATR) values live in the top-level \"trail\" block: {\"trail\": {\"ATR_PERIOD\": 14,
  \"ATR_MULT\": 3.0, \"ATR_ACTIVATE_PCT\": 1.0}}. Same validation rules; see load_trail().
The values each scan actually used are saved in the state file ("settings"), so the
dashboard can show what is in effect.
"""
import json
import math
import os

PATH = os.environ.get("FILTERS_FILE", "filters.json")

RANGES = {
    "BODY_OUT_MIN": (0, 1), "WICK_MAX": (0, 1), "VOL_LOOKBACK": (2, 200), "VOL_MULT": (0.5, 5),
    "MAX_EXTENSION_PCT": (0, 20), "HIGH_RECENT_CANDLES": (0, 20), "ENGULF_SHORT": (0, 1), "ENGULF_LOOKBACK": (0, 100), "ENGULF_LONG": (0, 1), "SWING_COUNT": (0, 10), "SWING_N": (0, 10), "OBV_EMA": (0, 200),
    "EMA_FAST": (0, 200), "EMA_SLOW": (0, 200),
    "MACD_FAST": (0, 200), "MACD_SLOW": (0, 200), "MACD_SIGNAL": (0, 200),
    "RSI_LO": (0, 100), "RSI_HI": (0, 100), "ADX_MIN": (0, 60),
    "BTC_DROP_4H": (0, 30), "BTC_DROP_1H": (0, 30), "BTC_RISE_4H": (0, 30), "BTC_RISE_1H": (0, 30),
    "MAX_STOP_PCT": (0.5, 20), "MAX_OPEN": (1, 50), "TRADE_USD": (10, 5000), "MARGIN_USD": (1, 1000),
    "PATTERN_CANDLE": (0, 1), "PATTERN_CHART": (0, 1),
    "MOVE_MIN_PCT": (0.1, 100),
}

_COMMON = ["MOVE_MIN_PCT", "BODY_OUT_MIN", "WICK_MAX", "VOL_LOOKBACK",
           "VOL_MULT", "MAX_EXTENSION_PCT", "HIGH_RECENT_CANDLES", "ENGULF_LOOKBACK", "SWING_COUNT", "SWING_N", "EMA_FAST", "EMA_SLOW",
           "MACD_FAST", "MACD_SLOW", "MACD_SIGNAL", "OBV_EMA", "RSI_LO", "RSI_HI",
           "ADX_MIN", "MAX_STOP_PCT", "MAX_OPEN", "TRADE_USD", "MARGIN_USD", "PATTERN_CANDLE", "PATTERN_CHART"]
KEYS = {
    "long": _COMMON + ["BTC_DROP_4H", "BTC_DROP_1H", "ENGULF_LONG"],
    "short": _COMMON + ["BTC_RISE_4H", "BTC_RISE_1H", "ENGULF_SHORT"],
}


# Timeframe groups used by the dashboard and the Worker. The file may be grouped
# ({"long": {"24h": {...}, "1h": {...}}}) or flat ({"long": {"VOL_MULT": 1.25}}).
GROUP_OF = {
    "BTC_DROP_4H": "24h", "BTC_DROP_1H": "24h", "BTC_RISE_4H": "24h", "BTC_RISE_1H": "24h",
    "MOVE_MIN_PCT": "24h",
    "SWING_COUNT": "1h", "SWING_N": "1h",
    "BODY_OUT_MIN": "15m", "WICK_MAX": "15m", "VOL_LOOKBACK": "15m", "VOL_MULT": "15m",
    "MAX_EXTENSION_PCT": "15m", "HIGH_RECENT_CANDLES": "15m", "ENGULF_SHORT": "15m", "ENGULF_LOOKBACK": "15m", "ENGULF_LONG": "15m",
    "EMA_FAST": "5m", "EMA_SLOW": "5m", "MACD_FAST": "5m", "MACD_SLOW": "5m", "MACD_SIGNAL": "5m",
    "OBV_EMA": "5m", "RSI_LO": "5m", "RSI_HI": "5m", "ADX_MIN": "5m",
    "MAX_STOP_PCT": "trade", "MAX_OPEN": "trade", "TRADE_USD": "trade", "MARGIN_USD": "trade",
    "PATTERN_CANDLE": "pattern", "PATTERN_CHART": "pattern",
}


def flatten(block):
    """{"24h": {"VOL_MULT": 1}, "X": 2} -> {"VOL_MULT": 1, "X": 2} (also accepts flat blocks)."""
    out = {}
    for k, v in (block or {}).items():
        if isinstance(v, dict):
            out.update(v)
        else:
            out[k] = v
    return out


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
    block = flatten(block)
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


# Trailing-stop (ATR) settings, read from the top-level "trail" block of filters.json.
TRAIL_RANGES = {"ATR_PERIOD": (2, 100), "ATR_MULT": (0.5, 10), "ATR_ACTIVATE_PCT": (0, 20)}
TRAIL_INT = {"ATR_PERIOD"}


def load_trail(defaults):
    """Return {name: value} for the trailing-stop settings: defaults, overridden by filters.json."""
    out = dict(defaults)
    try:
        with open(PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return out
    except Exception as e:                      # noqa: BLE001
        print(f"filters.json not used for trail ({type(e).__name__}: {e}); defaults kept", flush=True)
        return out
    block = data.get("trail") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return out
    for k in defaults:
        if k not in block or k not in TRAIL_RANGES:
            continue
        raw = block[k]
        try:
            x = float(raw)
        except (TypeError, ValueError):
            print(f"filters.json trail.{k}={raw!r} is not a number; default kept", flush=True)
            continue
        lo, hi = TRAIL_RANGES[k]
        if isinstance(raw, bool) or not math.isfinite(x) or not (lo <= x <= hi):
            print(f"filters.json trail.{k}={raw!r} out of range {lo}-{hi}; default kept", flush=True)
            continue
        if k in TRAIL_INT:
            if x != int(x):
                print(f"filters.json trail.{k}={raw!r} must be a whole number; default kept", flush=True)
                continue
            out[k] = int(x)
        else:
            out[k] = x
    overrides = {k: out[k] for k in defaults if out[k] != defaults[k]}
    if overrides:
        print(f"filters.json trail overrides: {overrides}", flush=True)
    return out
