"""Measures the CPU time the pattern code adds per coin. Run: python3 bench_patterns.py
Network time is not measured here (it needs Binance access)."""
import random
import time

import patterns as P


def klines(n=120, seed=0):
    rnd = random.Random(seed)
    px, rows = 100.0, []
    for i in range(n):
        o = px
        c = o * (1 + rnd.gauss(0, 0.004))
        h = max(o, c) * (1 + abs(rnd.gauss(0, 0.002)))
        l = min(o, c) * (1 - abs(rnd.gauss(0, 0.002)))
        rows.append([i * 900000, o, h, l, c, 1000.0])
        px = c
    return rows


coins = [klines(120, seed) for seed in range(300)]          # 300 synthetic coins


def timed(fn, reps=3):
    best = float("inf")
    for _ in range(reps):
        t0 = time.perf_counter()
        for k in coins:
            fn(k)
        best = min(best, time.perf_counter() - t0)
    return best


t_candle = timed(lambda k: P.candle_patterns(k))
t_chart = timed(lambda k: P.chart_patterns(k))
t_entry_long = timed(lambda k: P.entry_signal(k, "long", True, True))
t_entry_short = timed(lambda k: P.entry_signal(k, "short", True, True))
per = lambda t: t / len(coins) * 1000
print(f"candlestick patterns : {per(t_candle):.3f} ms per coin")
print(f"chart patterns       : {per(t_chart):.3f} ms per coin")
print(f"entry rule (long)    : {per(t_entry_long):.3f} ms per coin")
print(f"entry rule (short)   : {per(t_entry_short):.3f} ms per coin")
print("flags off (default)  : 0 ms - the scanners skip the pattern check entirely")
for coins_n in (100, 300):
    print(f"per scan, {coins_n} coins screened, flags on: "
          f"{per(t_entry_long) * coins_n:.0f} ms (long scanner) / "
          f"{per(t_entry_short) * coins_n:.0f} ms (short scanner)")
