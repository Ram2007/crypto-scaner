"""The 15m breakout rules, tested on the real functions in each scanner file:
  * the 50-candle range skips the latest 3 candles
  * no repeat entry on the same level; a new level or a reset inside the range allows one
"""
import ast
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCANNERS = ["gainers_gh.py", "gainers_short.py", "rev_long.py", "rev_short.py"]


def load(fname, name, env):
    path = os.path.join(ROOT, fname)
    tree = ast.parse(open(path).read())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = dict(env)
    exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), ns)
    return ns[name]


def candle(t, high, low, close):
    return [t, close, high, low, close, 0, t + 900000 - 1]    # open time, OHLC, volume, close time


ENV = {"EXCLUDE_LAST_15M": 3, "LOOKBACK_15M": 50, "MAX_LOSS_PCT": 0.05}


def test_long_range_skips_latest_three_candles():
    k15 = [candle(i * 900000, 100, 99, 99.5) for i in range(60)]
    for i in (57, 58, 59):                       # the latest 3 candles spike high
        k15[i] = candle(i * 900000, 200, 1, 99.5)
    k15[59] = candle(59 * 900000, 200, 1, 150)    # latest candle closes above the old range
    sig = load("gainers_gh.py", "entry_signal", ENV)(k15)
    assert sig is not None and sig[1] == 100      # level = 100, not 200
    assert sig[2] == 150


def test_short_range_skips_latest_three_candles():
    k15 = [candle(i * 900000, 101, 100, 100.5) for i in range(60)]
    for i in (57, 58, 59):
        k15[i] = candle(i * 900000, 101, 0.5, 100.5)
    k15[59] = candle(59 * 900000, 101, 0.5, 50)   # latest candle closes below the old range
    sig = load("gainers_short.py", "entry_signal", ENV)(k15)
    assert sig is not None and sig[1] == 100      # level = 100, not 0.5
    assert sig[2] == 50


def _closes(*pairs):
    return [candle(t, c + 1, c - 1, c) for t, c in pairs]


def test_long_no_repeat_same_level_until_new_level_or_reset():
    fn = load("gainers_gh.py", "new_breakout", ENV)
    T = 1000
    fn.__globals__["used"] = {"AAAUSDT": {"lvl": 100.0, "t": T}}
    assert fn("AAAUSDT", _closes((T + 1, 101), (T + 2, 102)), (0, 100.0, 0, 0)) is False  # same level, no reset
    assert fn("AAAUSDT", _closes((T + 1, 101)), (0, 101.0, 0, 0)) is True            # higher level set
    assert fn("AAAUSDT", _closes((T + 1, 101), (T + 2, 99)), (0, 100.0, 0, 0)) is True  # reset inside range
    assert fn("AAAUSDT", _closes((T + 1, 101)), (0, 100.0, 0, 0)) is False


def test_long_no_record_allows_entry():
    fn = load("gainers_gh.py", "new_breakout", ENV)
    fn.__globals__["used"] = {}
    assert fn("AAAUSDT", _closes((1001, 101)), (0, 100.0, 0, 0)) is True


def test_long_legacy_record_judged_against_current_level():
    fn = load("gainers_gh.py", "new_breakout", ENV)
    fn.__globals__["used"] = {"AAAUSDT": {"lvl": None, "t": 1000}}
    assert fn("AAAUSDT", _closes((1001, 101)), (0, 100.0, 0, 0)) is False
    assert fn("AAAUSDT", _closes((1001, 99)), (0, 100.0, 0, 0)) is True


def test_short_no_repeat_mirror():
    fn = load("gainers_short.py", "new_breakout", ENV)
    T = 1000
    fn.__globals__["used"] = {"AAAUSDT": {"lvl": 100.0, "t": T}}
    assert fn("AAAUSDT", _closes((T + 1, 99)), (0, 100.0, 0, 0)) is False
    assert fn("AAAUSDT", _closes((T + 1, 99)), (0, 99.0, 0, 0)) is True               # lower level set
    assert fn("AAAUSDT", _closes((T + 1, 99), (T + 2, 101)), (0, 100.0, 0, 0)) is True  # reset inside range


def test_all_four_scanners_use_the_rule():
    for f in SCANNERS:
        src = open(os.path.join(ROOT, f)).read()
        assert "if not new_breakout(sym, k15, sig):" in src, f
        assert 'used[sym] = {"lvl": lvl, "t": bt}' in src, f
