"""Read-only trade planner: shows recent price action and suggests a stop and position size.

Never places orders. Usage:
    uv run plan_trade.py SPY                 # risk 1% of equity, stop = 0.5 x ATR below price
    uv run plan_trade.py AAPL --risk 0.5     # risk 0.5% of equity
    uv run plan_trade.py AAPL --stop 180.25  # use your own stop price
"""
import argparse
import math
import os
from datetime import datetime, timedelta, timezone

from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.trading.client import TradingClient
from dotenv import load_dotenv

MAX_POSITION_PCT = 10.0  # CLAUDE.md rule: max 10% of equity per position
ATR_DAYS = 14

parser = argparse.ArgumentParser(description="Suggest a stop and position size (long trades). Places no orders.")
parser.add_argument("symbol")
parser.add_argument("--risk", type=float, default=1.0, help="percent of equity you accept losing if the stop hits (default 1)")
parser.add_argument("--stop", type=float, help="your own stop price (default: 0.5 x ATR below current price)")
parser.add_argument("--atr-mult", type=float, default=0.5, help="stop distance as a multiple of daily ATR (default 0.5)")
args = parser.parse_args()
symbol = args.symbol.upper()

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))
key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
paper = os.getenv("ALPACA_PAPER_TRADE", "true").lower() != "false"
if not key or not secret:
    raise SystemExit("Add your ALPACA_API_KEY and ALPACA_SECRET_KEY to .env first.")

trading = TradingClient(key, secret, paper=paper)
data = StockHistoricalDataClient(key, secret)
equity = float(trading.get_account().equity)
clock = trading.get_clock()

bars = data.get_stock_bars(StockBarsRequest(
    symbol_or_symbols=symbol,
    timeframe=TimeFrame.Day,
    start=datetime.now(timezone.utc) - timedelta(days=40),
    feed=DataFeed.IEX,
)).df.loc[symbol]
if len(bars) < ATR_DAYS + 1:
    raise SystemExit(f"Not enough daily bars for {symbol} ({len(bars)} found).")

# ATR (Average True Range): how far the price typically moves in a day, gaps included.
prev_close = bars["close"].shift(1)
true_range = (bars[["high", "close"]].max(axis=1).combine(prev_close, max)
              - bars[["low", "close"]].min(axis=1).combine(prev_close, min))
atr = true_range.tail(ATR_DAYS).mean()

price = float(data.get_stock_latest_trade(
    StockLatestTradeRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX))[symbol].price)

stop = args.stop if args.stop is not None else round(price - args.atr_mult * atr, 2)
if stop >= price:
    raise SystemExit(f"Stop ${stop:.2f} must be below the current price ${price:.2f} for a long trade.")
risk_per_share = price - stop
risk_dollars = equity * args.risk / 100
shares_by_risk = math.floor(risk_dollars / risk_per_share)
shares_by_cap = math.floor(equity * MAX_POSITION_PCT / 100 / price)
shares = min(shares_by_risk, shares_by_cap)
target = round(price + 2 * risk_per_share, 2)

print(f"=== {symbol}  ({'PAPER' if paper else 'LIVE'} account, equity ${equity:,.2f}) ===")
print(f"Market is {'OPEN' if clock.is_open else 'CLOSED'}; next open {clock.next_open:%a %b %d %H:%M %Z}\n")
print("Last 5 daily bars:")
print(bars[["open", "high", "low", "close", "volume"]].tail(5).round(2).to_string(), "\n")
print(f"Last price:        ${price:,.2f}")
print(f"ATR ({ATR_DAYS}-day):      ${atr:,.2f}  (typical daily range, {atr / price:.1%} of price)")
print(f"Stop:              ${stop:,.2f}  ({'your choice' if args.stop is not None else f'{args.atr_mult} x ATR below price'})")
print(f"Risk per share:    ${risk_per_share:,.2f}\n")
print(f"Shares by risk:    {shares_by_risk}  (risking {args.risk}% = ${risk_dollars:,.2f})")
print(f"Shares by 10% cap: {shares_by_cap}  (max ${equity * MAX_POSITION_PCT / 100:,.2f} position)")
print(f"=> Suggested size: {shares} shares  (~${shares * price:,.2f}, "
      f"loses ~${shares * risk_per_share:,.2f} if stopped out)")
print(f"2:1 target:        ${target:,.2f}  (gain ~${shares * (target - price):,.2f} if hit)\n")
print("This is a plan only. No order has been placed.")
