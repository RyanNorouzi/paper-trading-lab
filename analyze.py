"""Print the scanner read-out and recent news for one or more symbols. Read-only.

Usage:  uv run analyze.py NVDA
        uv run analyze.py SPY QQQ AAPL --news 5
"""
import argparse
import os

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.historical.news import NewsClient
from dotenv import load_dotenv

from market_scan import news, scan

parser = argparse.ArgumentParser(description="Scanner read-out and news. Places no orders.")
parser.add_argument("symbols", nargs="+")
parser.add_argument("--news", type=int, default=5, help="headlines per symbol (default 5, 0 = none)")
args = parser.parse_args()
symbols = [s.upper() for s in args.symbols]

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
if not key or not secret:
    raise SystemExit("Add your ALPACA_API_KEY and ALPACA_SECRET_KEY to .env first.")
data, news_client = StockHistoricalDataClient(key, secret), NewsClient(key, secret)

results = {r["symbol"]: r for r in scan(data, symbols)}
icons = {"bull": "▲", "bear": "▼", "neutral": "•"}
for s in symbols:
    r = results.get(s)
    print(f"\n=== {s} ===")
    if not r:
        print("No usable price data.")
        continue
    print(f"As of {r['as_of']}: ${r['price']:,.2f}  ({r['change_pct']:+.2%} today, gap {r['gap_pct']:+.2%})  ->  {r['lean']}")
    print(f"VWAP ${r['vwap']:,.2f} | opening range ${r['or_low']:,.2f}-${r['or_high']:,.2f} | day ${r['day_low']:,.2f}-${r['day_high']:,.2f}")
    sma50 = f"${r['sma50']:,.2f}" if r["sma50"] else "n/a"
    rvol = f"{r['rvol']:.1f}x" if r["rvol"] is not None else "n/a"
    print(f"SMA20 ${r['sma20']:,.2f} | SMA50 {sma50} | ATR ${r['atr']:,.2f} | 20d range ${r['low20']:,.2f}-${r['high20']:,.2f} | rel. volume {rvol}")
    for sig in r["signals"]:
        print(f"  {icons[sig['tone']]} {sig['title']}: {sig['detail']}")
    for setup in r["setups"]:
        print(f"  SETUP {setup['name']} (stop ${setup['stop']:,.2f}): {setup['why']}")
    if args.news:
        for n in news(news_client, s, args.news):
            print(f"  NEWS {n['created_at'][:16].replace('T', ' ')} UTC  [{n['source']}] {n['headline']}")
print("\nRead-only analysis. No orders placed.")
