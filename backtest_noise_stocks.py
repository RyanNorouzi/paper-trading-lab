"""Backtest the noise-area momentum strategy (same rules as backtest_intraday_suite.py) on large single stocks.

Pass rule (fixed before looking): equal-weight portfolio of the stocks has Sharpe > 0.3 and a positive
return in BOTH 2016-2021 and 2022-now, at the normal cost (0.01% per side) and at 4x that.

Usage:  uv run backtest_noise_stocks.py
"""
import pandas as pd

import backtest_intraday_suite as suite
from intraday_data import bars

STOCKS = ["AAPL", "MSFT", "NVDA", "TSLA", "AMD", "AMZN", "META", "GOOGL"]


def daily_returns(df):
    sigma = suite.noise_sigma(df)
    out, prev = {}, None
    for date, day in df.groupby(df.index.normalize()):
        if len(day) >= 40 and day.index[0].hour * 60 + day.index[0].minute == 570 and prev is not None:
            out[date] = suite.strat_noise(day, prev.close.iloc[-1], sigma.loc[date] if date in sigma.index else None)
        prev = day
    return out


COST_PCT = 0.0001  # per side; set in main(). A % of price, because split-adjusted prices make $/share costs
                   # absurd for stocks that later split (NVDA traded ~$30 in 2016 but shows ~$1 adjusted).


def ret_pct(side, entry, exit_px):
    return side * (exit_px / entry - 1) - 2 * COST_PCT


suite.ret = ret_pct  # strat_noise looks up ret() in the suite module at call time


def main():
    global COST_PCT
    data = {s: bars(s) for s in STOCKS}
    for cost in (0.0001, 0.0004):
        COST_PCT = cost
        print(f"\n=== noise on single stocks, cost {cost:.2%} per side ===")
        print(f"{'Scope':<18}{'Trades':>7}{'Win %':>7}{'Avg/trade':>10}{'CAGR':>7}{'MaxDD':>7}{'Sharpe':>7}")
        per_stock = {s: daily_returns(df) for s, df in data.items()}
        verdict = True
        for label, (a, b) in suite.PERIODS.items():
            series = {}
            for s, per_day in per_stock.items():
                days = {d: rs for d, rs in per_day.items() if a <= str(d.date()) <= b}
                trades = [r for rs in days.values() for r in rs]
                series[s] = pd.Series({d: sum(rs) for d, rs in days.items()}).sort_index()
                _, cagr, dd, sh = suite.stats(series[s])
                avg = sum(trades) / len(trades) if trades else 0
                print(f"{s + ' ' + label:<18}{len(trades):>7}{sum(t > 0 for t in trades) / max(len(trades), 1):>7.0%}"
                      f"{avg:>10.3%}{cagr:>7.1%}{dd:>7.0%}{sh:>7.2f}")
            combo = pd.DataFrame(series).fillna(0).mean(axis=1)
            _, cagr, dd, sh = suite.stats(combo)
            print(f"{'ALL 8 ' + label:<18}{'':>7}{'':>7}{'':>10}{cagr:>7.1%}{dd:>7.0%}{sh:>7.2f}")
            verdict &= sh > 0.3 and cagr > 0
        print(f"VERDICT at {cost:.2%}: {'PASS' if verdict else 'fail'}")


if __name__ == "__main__":
    main()
