"""Backtest: buy after insider cluster purchases become public. Compares with holding SPY.

Rules (fixed before looking at results):
  Signal  : >= 2 different officers/directors buy on the open market within 30 days,
            total >= $250k, excluding pre-scheduled 10b5-1 plan purchases.
            One signal per stock per 90 days.
  Filter  : previous close >= $5 and 20-day average dollar volume >= $2M.
  Entry   : open of the first trading day AFTER the filing date (the filing is public by then).
  Exit    : after HOLD trading days, or at the stop-loss (checked against each day's low).
  Sizing  : 5% of equity per position, max 20 positions; 0.1% slippage on every buy and sell.

Usage:  uv run backtest_insider.py          (run insider_data.py first)
"""
import os

import numpy as np
import pandas as pd

import prices

HERE = os.path.dirname(os.path.abspath(__file__))
START = "2020-01-01"
MIN_INSIDERS, MIN_VALUE, WINDOW_DAYS, COOLDOWN_DAYS = 2, 250_000, 30, 90
MIN_PRICE, MIN_DOLLAR_VOL = 5.0, 2_000_000
POSITION_PCT, MAX_POSITIONS, SLIPPAGE = 0.05, 20, 0.001
PRIMARY = (63, 0.15)  # (hold days, stop-loss); the pre-chosen main variant
VARIANTS = [(21, None), (21, 0.15), (63, None), (63, 0.15), (126, None), (126, 0.15), (126, 0.25)]


def find_signals():
    p = pd.read_csv(os.path.join(HERE, "data", "insider_purchases.csv"), parse_dates=["filing_date"])
    p = p[(p["filing_date"] >= START) & ~p["plan_10b5_1"]
          & p["relationship"].str.contains("Director|Officer", case=False, na=False)]
    signals = []
    for symbol, g in p.groupby("symbol"):
        g = g.sort_values("filing_date")
        last = None
        for d in g["filing_date"].unique():
            if last is not None and (d - last).days < COOLDOWN_DAYS:
                continue
            w = g[(g["filing_date"] > d - pd.Timedelta(days=WINDOW_DAYS)) & (g["filing_date"] <= d)]
            if w["owner_cik"].nunique() >= MIN_INSIDERS and w["value"].sum() >= MIN_VALUE:
                signals.append({"symbol": symbol, "date": d, "insiders": w["owner_cik"].nunique(),
                                "value": w["value"].sum()})
                last = d
    return pd.DataFrame(signals)


def make_trades(signals, bars, spy, hold, stop):
    trades = []
    for s in signals.itertuples():
        b = bars.get(s.symbol)
        if b is None:
            continue
        before, after = b.loc[:s.date], b.loc[s.date + pd.Timedelta(days=1):]
        if len(before) < 20 or len(after) < 2 or (after.index[0] - s.date).days > 5:
            continue
        prev = before.iloc[-1]
        if prev.close < MIN_PRICE or (before.close * before.volume).tail(20).mean() < MIN_DOLLAR_VOL:
            continue
        entry_day, entry = after.index[0], after.iloc[0].open
        path = after.iloc[:hold + 1]
        exit_day, exit_px, reason = path.index[-1], path.iloc[-1].close, "time"
        if stop:
            level = entry * (1 - stop)
            for day, bar in path.iterrows():
                if bar.low <= level:
                    exit_day, exit_px, reason = day, min(bar.open, level), "stop"
                    break
        ret = exit_px * (1 - SLIPPAGE) / (entry * (1 + SLIPPAGE)) - 1
        spy_ret = spy.close.asof(exit_day) / spy.open.asof(entry_day) - 1
        trades.append({"symbol": s.symbol, "entry_day": entry_day, "exit_day": exit_day, "entry": entry,
                       "exit": exit_px, "ret": ret, "spy_ret": spy_ret, "reason": reason})
    return pd.DataFrame(trades)


def simulate(trades, bars, days):
    """Day-by-day portfolio: exits, then entries at today's open, then mark to market at the close."""
    cash, equity, positions, curve = 100_000.0, 100_000.0, {}, []
    by_entry = trades.groupby("entry_day")
    for day in days:
        for key in [k for k, pos in positions.items() if pos["exit_day"] <= day]:
            pos = positions.pop(key)
            cash += pos["shares"] * pos["exit"] * (1 - SLIPPAGE)
        if day in by_entry.groups:
            for t in by_entry.get_group(day).itertuples():
                if len(positions) >= MAX_POSITIONS:
                    break
                size = min(equity * POSITION_PCT, cash)
                if size < 100:
                    break
                shares = size / (t.entry * (1 + SLIPPAGE))
                cash -= size
                positions[(t.symbol, day)] = {"symbol": t.symbol, "shares": shares, "exit": t.exit, "exit_day": t.exit_day}
        equity = cash + sum(p["shares"] * bars[p["symbol"]].close.asof(day) for p in positions.values())
        curve.append((day, equity, len(positions)))
    return pd.DataFrame(curve, columns=["day", "equity", "positions"]).set_index("day")


def stats(equity):
    rets = equity.pct_change().dropna()
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    return {
        "total": equity.iloc[-1] / equity.iloc[0] - 1,
        "cagr": (equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1,
        "max_dd": (equity / equity.cummax() - 1).min(),
        "sharpe": rets.mean() / rets.std() * np.sqrt(252) if rets.std() else 0,
    }


def main():
    signals = find_signals()
    print(f"Signals: {len(signals)} cluster buys in {signals['symbol'].nunique()} stocks since {START}")
    bars = prices.daily(sorted(set(signals["symbol"]) | {"SPY"}), START)
    spy = bars.pop("SPY")
    coverage = signals["symbol"].isin(bars.keys()).mean()
    print(f"Price data found for {coverage:.0%} of signals (the rest are mostly delisted or renamed stocks)\n")
    days = spy.index

    spy_stats = stats(spy.close / spy.close.iloc[0] * 100_000)
    print(f"{'Variant':<22}{'Trades':>7}{'Win %':>7}{'Avg trade':>10}{'vs SPY':>9}{'Total':>9}{'CAGR':>8}{'Max DD':>8}{'Sharpe':>7}{'Avg pos':>8}")
    print(f"{'Hold SPY':<22}{'':>7}{'':>7}{'':>10}{'':>9}{spy_stats['total']:>9.0%}{spy_stats['cagr']:>8.1%}{spy_stats['max_dd']:>8.0%}{spy_stats['sharpe']:>7.2f}")
    for hold, stop in VARIANTS:
        trades = make_trades(signals, bars, spy, hold, stop)
        curve = simulate(trades, bars, days)
        st = stats(curve["equity"])
        name = f"{hold}d, {'no stop' if stop is None else f'{stop:.0%} stop'}" + (" *" if (hold, stop) == PRIMARY else "")
        print(f"{name:<22}{len(trades):>7}{(trades.ret > 0).mean():>7.0%}{trades.ret.mean():>10.2%}"
              f"{(trades.ret - trades.spy_ret).mean():>9.2%}{st['total']:>9.0%}{st['cagr']:>8.1%}{st['max_dd']:>8.0%}"
              f"{st['sharpe']:>7.2f}{curve['positions'].mean():>8.1f}")
        if (hold, stop) == PRIMARY:
            primary = (trades, curve)
    trades, curve = primary
    print("\n* = main variant, chosen before seeing results.")
    print("'vs SPY' = average trade return minus SPY's return over the same days (the stock-picking edge).")
    print("'Avg pos' = average number of positions held; the rest of the money sits in cash.\n")
    trades["year"] = trades["entry_day"].dt.year
    by_year = trades.groupby("year").agg(trades=("ret", "size"), avg=("ret", "mean"),
                                         edge=("ret", lambda r: (r - trades.loc[r.index, "spy_ret"]).mean()))
    print("Main variant by year of entry:")
    print(by_year.to_string(formatters={"avg": "{:.2%}".format, "edge": "{:.2%}".format}))
    os.makedirs(os.path.join(HERE, "data"), exist_ok=True)
    trades.to_csv(os.path.join(HERE, "data", "insider_trades.csv"), index=False)
    curve.to_csv(os.path.join(HERE, "data", "insider_equity.csv"))


if __name__ == "__main__":
    main()
