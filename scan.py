import os
import ccxt
import requests

STABLES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "PYUSD",
    "USDD", "BUSD", "USDP", "GUSD", "FRAX", "LUSD", "USD1", "RLUSD",
    "USDG", "BFUSD", "USDF", "USDY", "EURC", "EURT", "AEUR", "EUR",
    "USDC.E", "XUSD", "AUSD",
}

WRAPPED = {
    "WBTC", "WETH", "WBNB", "WEETH", "WSTETH", "STETH", "CBBTC", "CBETH",
    "RETH", "BTCB", "TBTC", "WTRX", "WAVAX", "WBETH", "WEOS", "WSOL",
}

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]


def telegram(text):
    for i in range(0, len(text), 4000):
        r = requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text[i:i + 4000]},
            timeout=20,
        )
        print("Telegram:", r.status_code, r.text[:200])


# Test mode: sends one message and stops (use to check the bot works)
if os.environ.get("TEST") == "1":
    telegram("Test OK: your scanner bot is connected.")
    raise SystemExit(0)

ex = None
for name in ["binance", "okx", "bybit", "kucoin"]:
    try:
        candidate = getattr(ccxt, name)({"enableRateLimit": True})
        candidate.load_markets()
        ex = candidate
        break
    except Exception as e:
        print(f"{name} failed: {e}")

if ex is None:
    telegram("Scanner error: no exchange reachable from GitHub.")
    raise SystemExit(1)

symbols = [
    s for s, m in ex.markets.items()
    if m.get("spot") and m.get("active") and m["quote"] == "USDT"
    and m["base"].upper() not in STABLES
    and m["base"].upper() not in WRAPPED
    and not m["base"].upper().endswith(("UP", "DOWN", "BULL", "BEAR"))
]

print(f"{ex.id}: scanning {len(symbols)} pairs...")

hits = []
for sym in symbols:
    try:
        k = ex.fetch_ohlcv(sym, "15m", limit=52)
    except Exception:
        continue
    if len(k) < 52:
        continue
    last_closed = k[-2]
    prev_high = max(x[2] for x in k[-52:-2])
    if last_closed[4] > prev_high:
        hits.append(sym)

print(hits)

if hits:
    telegram(f"15m breakouts ({ex.id}, {len(hits)}):\n" + "\n".join(hits))
