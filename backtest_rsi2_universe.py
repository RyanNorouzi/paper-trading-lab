"""Backtest RSI(2) dip-buying on more funds and looser thresholds, under the paper bot's real limits.

Rules (fixed before looking at results):
  Entry  : close > 200-day SMA and 2-day RSI < THRESHOLD -> buy at the close.
  Exit   : first close above the 5-day SMA, 10 days max, or a 5% stop (checked against the day's low).
  Funds  : "4 core" = SPY QQQ IWM DIA; "17 funds" = core + 11 sector SPDRs + EFA + EEM.
  Limits : 25% of equity per position, at most 8 positions (2x margin); when more signals fire than
           there is room for, the lowest RSI goes first. Margin interest 7%/yr on borrowed money.
  Costs  : 0.02% per side. Periods: 2016-2021 and 2022-today.

Usage:  uv run backtest_rsi2_universe.py
"""
import numpy as np
import pandas as pd

import prices
from backtest_shortterm import rsi

CORE = ["SPY", "QQQ", "IWM", "DIA"]
WIDE = CORE + ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLU", "XLB", "XLRE", "XLC", "EFA", "EEM"]
THRESHOLDS = [10, 20, 30]
WEIGHT, MAX_POSITIONS, COST, STOP, MAX_DAYS, MARGIN_RATE = 0.25, 8, 0.0002, 0.05, 10, 0.07
PERIODS = {"2016-2021": ("2016-01-01", "2021-12-31"), "2022-now": ("2022-01-01", "2100-01-01")}


def trades_for(b, threshold):
    """List of trades: entry day, exit day, RSI at entry, and daily returns while held."""
    sma200, sma5, r = b.close.rolling(200).mean(), b.close.rolling(5).mean(), rsi(b.close)
    c, lo, op, idx = b.close.values, b.low.values, b.open.values, b.index
    out, i = [], 200
    while i < len(b) - 1:
        if c[i] > sma200.iloc[i] and r.iloc[i] < threshold:
            stop, rets, j = c[i] * (1 - STOP), {}, i + 1
            while True:
                if lo[j] <= stop:
                    rets[idx[j]] = min(op[j], stop) / c[j - 1] - 1
                    break
                rets[idx[j]] = c[j] / c[j - 1] - 1
                if c[j] > sma5.iloc[j] or j - i >= MAX_DAYS or j == len(b) - 1:
                    break
                j += 1
            total = np.prod([1 + x for x in rets.values()]) - 1 - 2 * COST
            out.append({"entry": idx[i], "exit": idx[j], "rsi": r.iloc[i], "rets": rets, "ret": total})
            i = j + 1
        else:
            i += 1
    return out


def simulate(all_trades, days):
    """Daily portfolio returns with position limits, costs and margin interest; plus trades actually taken."""
    by_entry = {}
    for t in all_trades:
        by_entry.setdefault(t["entry"], []).append(t)
    active, taken, daily, gross = [], [], [], []
    for d in days:
        ret = 0.0
        for t in sorted(by_entry.get(d, []), key=lambda t: t["rsi"]):
            if len(active) < MAX_POSITIONS:
                active.append(t)
                taken.append(t)
                ret -= WEIGHT * COST
        held = [t for t in active if d in t["rets"]]
        ret += sum(WEIGHT * t["rets"][d] for t in held)
        exposure = WEIGHT * len(active)
        ret -= max(0.0, exposure - 1) * MARGIN_RATE / 252
        ret -= WEIGHT * COST * sum(1 for t in active if t["exit"] == d)
        active = [t for t in active if t["exit"] != d]
        daily.append(ret)
        gross.append(exposure)
    return pd.Series(daily, index=days), pd.Series(gross, index=days), pd.DataFrame(taken)


def stats(daily):
    equity = (1 + daily).cumprod()
    years = (daily.index[-1] - daily.index[0]).days / 365.25
    return (equity.iloc[-1] - 1, equity.iloc[-1] ** (1 / years) - 1, (equity / equity.cummax() - 1).min(),
            daily.mean() / daily.std() * np.sqrt(252) if daily.std() else 0.0, years)


def main():
    bars = prices.daily(WIDE, "2015-01-01")
    days = bars["SPY"].index
    spy = bars["SPY"].close.pct_change().fillna(0)
    rows = []
    for universe, symbols in (("4 core", CORE), ("17 funds", WIDE)):
        for th in THRESHOLDS:
            trades = [t for s in symbols if s in bars for t in trades_for(bars[s], th)]
            daily, gross, taken = simulate(trades, days)
            for label, (a, b) in PERIODS.items():
                d = daily.loc[a:b]
                t = taken[(taken.entry >= a) & (taken.entry <= b)]
                total, cagr, dd, sharpe, years = stats(d)
                rows.append((label, f"{universe}, RSI<{th}", len(t) / years / 12, (t.ret > 0).mean(), t.ret.mean(),
                             total, cagr, dd, sharpe, gross.loc[a:b].mean()))
    for label, (a, b) in PERIODS.items():
        total, cagr, dd, sharpe, years = stats(spy.loc[a:b])
        rows.append((label, "Hold SPY (no margin)", np.nan, np.nan, np.nan, total, cagr, dd, sharpe, 1.0))

    for label in PERIODS:
        print(f"\n=== {label} ===")
        print(f"{'Variant':<22}{'Trades/mo':>10}{'Win %':>7}{'Avg trade':>10}{'Total':>8}{'CAGR':>8}{'Max DD':>8}{'Sharpe':>7}{'Avg exposure':>13}")
        for r in rows:
            if r[0] != label:
                continue
            tr = "" if np.isnan(r[2]) else f"{r[2]:.1f}"
            win = "" if np.isnan(r[3]) else f"{r[3]:.0%}"
            avg = "" if np.isnan(r[4]) else f"{r[4]:.2%}"
            print(f"{r[1]:<22}{tr:>10}{win:>7}{avg:>10}{r[5]:>8.0%}{r[6]:>8.1%}{r[7]:>8.0%}{r[8]:>7.2f}{r[9]:>12.0%}")
    print("\nPositions: 25% each, max 8 (2x margin). Margin interest 7%/yr and 0.02% per side included.")


if __name__ == "__main__":
    main()
