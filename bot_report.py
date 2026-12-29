"""Summary of the paper bot: equity history, open positions by playbook, and today's decisions.

Usage:  uv run bot_report.py            (today)
        uv run bot_report.py 2026-10-21
"""
import json
import os
import sys

import pandas as pd
from alpaca.trading.client import TradingClient
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
load_dotenv(os.path.join(HERE, ".env"))
trading = TradingClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"), paper=True)

day = sys.argv[1] if len(sys.argv) > 1 else pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
account = trading.get_account()
equity, last = float(account.equity), float(account.last_equity)
print(f"=== Paper bot report {day} ===")
print(f"Equity ${equity:,.2f}  (today {equity - last:+,.2f}, {equity / last - 1:+.2%})")

equity_file = os.path.join(DATA, "bot_equity.csv")
if os.path.exists(equity_file):
    hist = pd.read_csv(equity_file)
    start = 100_000.0
    print(f"Since the bot started ({hist['date'].iloc[0]}): {hist['equity'].iloc[-1] / start - 1:+.2%} "
          f"over {len(hist)} trading days")

state = json.load(open(os.path.join(DATA, "bot_state.json"))) if os.path.exists(os.path.join(DATA, "bot_state.json")) else {"positions": {}}
positions = trading.get_all_positions()
print("\nOpen positions:" if positions else "\nNo open positions.")
for p in positions:
    book = state["positions"].get(p.symbol, {}).get("playbook", "manual")
    print(f"  [{book}] {p.symbol}: {p.qty} @ {float(p.avg_entry_price):.2f}, now {float(p.current_price):.2f}, "
          f"P&L {float(p.unrealized_pl):+,.2f} ({float(p.unrealized_plpc):+.2%})")

log_file = os.path.join(DATA, "bot_log.csv")
if os.path.exists(log_file):
    log = pd.read_csv(log_file)
    every = log[log["event"].isin(["buy", "short", "close", "exited", "score"])].copy()  # score = back-filled P&L
    every["pnl"] = every["detail"].astype(str).str.extract(r"pnl=([+-]?\d+(?:\.\d+)?)", expand=False).astype(float)
    print("\nScorecard by playbook (all time; P&L of finished trades):")
    for book, g in every.groupby("playbook"):
        done = g["pnl"].dropna()
        wins = f"{(done > 0).mean():.0%} won" if len(done) else "no scored trades yet"
        print(f"  {book:<10} {g['event'].isin(['buy', 'short']).sum():>3} entries | {len(done):>3} scored trades, "
              f"{wins} | total {done.sum():+,.2f}")
    today = log[log["time"].str.startswith(day)]
    print(f"\nDecisions on {day}:" if len(today) else f"\nNo bot activity on {day}.")
    for r in today.itertuples():
        print(f"  {r.time[11:]}  {r.event:<16} {str(r.symbol):<6} {str(r.playbook):<5} {r.detail if isinstance(r.detail, str) else ''}")
