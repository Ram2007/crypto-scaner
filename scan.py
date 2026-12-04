import os
import time
import requests

STABLES = {
    "USDT", "USDC", "DAI", "FDUSD", "TUSD", "USDE", "USDS", "PYUSD",
    "USDD", "BUSD", "USDP", "GUSD", "FRAX", "LUSD", "USD1", "RLUSD",
    "USDG", "BFUSD", "USDF", "USDY", "EURC", "EURT", "AEUR", "EUR",
    "USDC.E", "XUSD", "AUSD", "UST", "USTC",
}

WRAPPED = {
    "WBTC", "WETH", "WBNB", "WEETH", "WSTETH", "STETH", "CBBTC", "CBETH",
    "RETH", "BTCB", "TBTC", "WTRX", "WAVAX", "WBETH", "WEOS", "WSOL",
}

BASE = "https://data-api.binance.vision/api/v3"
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


if os.environ.get("TEST") == "1":
    telegram("Test OK: your scanner bot is connected.")
    raise SystemExit(0)

try:
    info = requests.get(f"{BASE}/exchangeInfo", timeout=30)
    info.raise_for_status()
    info = info.json()
except Exception as e:
    telegram(f"Scanner error: cannot reach Binance from GitHub.\n{e}")
    raise SystemExit(1)

symbols = [
    s["symbol"] for s in info["symbols"]
    if s["status"] == "TRADING"
    and s.get("isSpotTradingAllowed")
    and s["quoteAsset"] == "USDT"
    and s["baseAsset"].upper() not in STABLES
    and s["baseAsset"].upper() not in WRAPPED
    and not s["baseAsset"].upper().endswith(("UP", "DOWN", "BULL", "BEAR"))
]

print(f"binance: scanning {len(symbols)} USDT pairs...")

hits = []
for sym in symbols:
    try:
        r = requests.get(
            f"{BASE}/klines",
            params={"symbol": sym, "interval": "15m", "limit": 52},
            timeout=20,
        )
        if r.status_code == 429:
            time.sleep(10)
            r = requests.get(
                f"{BASE}/klines",
                params={"symbol": sym, "interval": "15m", "limit": 52},
                timeout=20,
            )
        r.raise_for_status()
        k = r.json()
    except Exception:
        continue

    now_ms = int(time.time() * 1000)
    closed = [c for c in k if c[6] < now_ms]   # only finished candles
    if len(closed) < 51:
        continue
    last = closed[-1]
    prev_high = max(float(c[2]) for c in closed[-51:-1])  # 50 before it
    if float(last[4]) > prev_high:                        # close > 50-high
        hits.append(sym)
    time.sleep(0.05)

print(hits)

if hits:
    telegram(f"Binance 15m breakouts ({len(hits)}):\n" + "\n".join(hits))
