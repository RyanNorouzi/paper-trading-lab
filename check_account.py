"""Sanity check: connects to Alpaca, prints account status and a live SPY quote."""
import os

from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockLatestQuoteRequest
from alpaca.trading.client import TradingClient
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
paper = os.getenv("ALPACA_PAPER_TRADE", "true").lower() != "false"
if not key or not secret:
    raise SystemExit("Add your ALPACA_API_KEY and ALPACA_SECRET_KEY to .env first.")

account = TradingClient(key, secret, paper=paper).get_account()
print(f"Mode:          {'PAPER (fake money)' if paper else 'LIVE (real money)'}")
print(f"Status:        {account.status}")
print(f"Equity:        ${float(account.equity):,.2f}")
print(f"Buying power:  ${float(account.buying_power):,.2f}")
print(f"Day trades (last 5 days): {account.daytrade_count}")

quote = StockHistoricalDataClient(key, secret).get_stock_latest_quote(
    StockLatestQuoteRequest(symbol_or_symbols="SPY")
)["SPY"]
print(f"SPY quote:     bid ${quote.bid_price}  ask ${quote.ask_price}")
