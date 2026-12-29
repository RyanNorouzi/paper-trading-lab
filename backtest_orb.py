"""Backtest: opening-range breakout (long) on 5-minute bars. Compares with holding SPY.

Rules (fixed before looking at results; same setup the scanner flags):
  Opening range : high/low of 9:30-9:45 ET.
  Entry         : first 5-min bar between 9:45 and 11:30 that CLOSES above the OR high and above VWAP;
                  buy at the next bar's open. One trade per stock per day.
  Stop          : max(VWAP at signal, OR midpoint). Target: entry + 2 x risk.
                  Stop is checked before target within a bar (conservative). Flat at the 15:55 bar close.
  Sizing        : risk 1% of equity per trade, capped at 10% of equity per position.
  Costs         : 0.02% slippage per side.

Usage:  uv run backtest_orb.py
"""
import os
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "intraday_5m")
SYMBOLS = ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "TSLA", "AMD", "AMZN", "META", "GOOGL"]
START = "2024-01-01"
RISK_PCT, CAP_PCT, SLIPPAGE, TARGET_R = 0.01, 0.10, 0.0002, 2.0

load_dotenv(os.path.join(HERE, ".env"))
client = StockHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))


def bars_5m(symbol):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f"{symbol}.pkl")
    if os.path.exists(path):
        return pd.read_pickle(path)
    end = pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=1)
    df = client.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbol, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=datetime.fromisoformat(START).replace(tzinfo=timezone.utc), end=end.to_pydatetime(),
        adjustment=Adjustment.ALL, feed=DataFeed.SIP,
    )).df.loc[symbol]
    df.index = df.index.tz_convert("America/New_York").tz_localize(None)
    minutes = df.index.hour * 60 + df.index.minute
    df = df[(minutes >= 570) & (minutes < 960)][["open", "high", "low", "close", "volume"]]
    df.to_pickle(path)
    print(f"  downloaded {symbol}: {len(df)} bars", flush=True)
    return df


def day_trade(day):
    """Return (entry, exit, risk_per_share, reason) for one session, or None if no setup."""
    t = day.index.hour * 60 + day.index.minute
    if len(day) < 70 or t[0] != 570:
        return None
    opening = day[t < 585]
    or_high, or_low = opening.high.max(), opening.low.min()
    typical = (day.high + day.low + day.close) / 3
    vwap = (typical * day.volume).cumsum() / day.volume.cumsum()
    for i in range(len(day) - 1):
        if not 585 <= t[i] < 690:
            continue
        if day.close.iloc[i] > or_high and day.close.iloc[i] > vwap.iloc[i]:
            entry = day.open.iloc[i + 1]
            stop = max(vwap.iloc[i], (or_high + or_low) / 2)
            if stop >= entry:
                return None
            target = entry + TARGET_R * (entry - stop)
            for j in range(i + 1, len(day)):
                bar = day.iloc[j]
                if bar.low <= stop:
                    return entry, min(bar.open, stop), entry - stop, "stop"
                if bar.high >= target:
                    return entry, max(bar.open, target), entry - stop, "target"
                if t[j] >= 955:
                    return entry, bar.close, entry - stop, "close"
            return entry, day.close.iloc[-1], entry - stop, "close"
    return None


def main():
    trades = []
    for symbol in SYMBOLS:
        df = bars_5m(symbol)
        for date, day in df.groupby(df.index.date):
            result = day_trade(day)
            if result:
                entry, exit_px, risk, reason = result
                trades.append({"date": pd.Timestamp(date), "symbol": symbol, "entry": entry, "exit": exit_px,
                               "risk": risk, "reason": reason})
    trades = pd.DataFrame(trades).sort_values("date")
    trades["entry_cost"] = trades.entry * (1 + SLIPPAGE)
    trades["exit_net"] = trades.exit * (1 - SLIPPAGE)
    trades["r"] = (trades.exit_net - trades.entry_cost) / trades.risk
    trades["ret"] = trades.exit_net / trades.entry_cost - 1

    # Portfolio: each day's trades are sized off that morning's equity.
    equity, curve = 100_000.0, []
    for date, g in trades.groupby("date"):
        pnl = 0.0
        for t in g.itertuples():
            shares = min(equity * RISK_PCT / t.risk, equity * CAP_PCT / t.entry_cost)
            pnl += shares * (t.exit_net - t.entry_cost)
        equity += pnl
        curve.append((date, equity))
    curve = pd.DataFrame(curve, columns=["date", "equity"]).set_index("date")["equity"]

    spy = bars_5m("SPY")
    spy_daily = spy.groupby(spy.index.date).close.last()
    spy_total = spy_daily.iloc[-1] / spy_daily.iloc[0] - 1
    years = (spy_daily.index[-1] - spy_daily.index[0]).days / 365.25
    total = curve.iloc[-1] / 100_000 - 1
    dd = (curve / curve.cummax() - 1).min()

    print(f"\nOpening-range breakout, {SYMBOLS[0]}..{SYMBOLS[-1]} ({len(SYMBOLS)} stocks), {START} to {spy_daily.index[-1]}")
    print(f"Trades: {len(trades)}  |  win rate {(trades.r > 0).mean():.0%}  |  avg {trades.r.mean():+.3f}R per trade  |  "
          f"avg {trades.ret.mean():+.3%} per trade")
    print(f"Exits: {trades.reason.value_counts().to_dict()}")
    print(f"Strategy: {total:+.1%} total ({(1 + total) ** (1 / years) - 1:+.1%}/yr), max drawdown {dd:.1%}")
    print(f"Hold SPY: {spy_total:+.1%} total ({(1 + spy_total) ** (1 / years) - 1:+.1%}/yr)")
    print("\nBy year:")
    trades["year"] = trades.date.dt.year
    print(trades.groupby("year").agg(trades=("r", "size"), win=("r", lambda r: f"{(r > 0).mean():.0%}"),
                                     avg_R=("r", lambda r: f"{r.mean():+.3f}")).to_string())
    print("\nBy stock:")
    print(trades.groupby("symbol").agg(trades=("r", "size"), avg_R=("r", lambda r: f"{r.mean():+.3f}")).to_string())
    trades.to_csv(os.path.join(HERE, "data", "orb_trades.csv"), index=False)


if __name__ == "__main__":
    main()
