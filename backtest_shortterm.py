"""Backtest three short-term strategies (hours to days) on index ETFs. Compares with buy-and-hold.

Rules (fixed before looking at results):
  RSI2      : close > 200-day SMA and 2-day RSI < 10 -> buy at the close. Sell at the first close above
              the 5-day SMA, after 10 days at most, or at a 5% stop (checked against the day's low).
  Overnight : buy at every close, sell at the next open.
  Month-end : buy at the close of the month's last trading day, sell at the close of the 3rd trading
              day of the next month.
  Portfolio : SPY, QQQ, IWM, DIA, 25% of equity each when that ETF's strategy is in a trade.
  Costs     : 0.02% per side. Periods: 2016-2021 (first half) and 2022-today (second half).

Usage:  uv run backtest_shortterm.py
"""
import numpy as np
import pandas as pd

import prices

ETFS = ["SPY", "QQQ", "IWM", "DIA"]
START, SPLIT = "2015-01-01", "2022-01-01"  # 2015 only warms up the 200-day average
COST, STOP = 0.0002, 0.05


def rsi(close, n=2):
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / down)


def rsi2(b):
    """Daily returns of the RSI2 strategy plus a list of trade returns."""
    sma200, sma5, r = b.close.rolling(200).mean(), b.close.rolling(5).mean(), rsi(b.close)
    daily, trades = pd.Series(0.0, index=b.index), []
    i, closes, lows, opens = 200, b.close.values, b.low.values, b.open.values
    while i < len(b) - 1:
        if closes[i] > sma200.iloc[i] and r.iloc[i] < 10:
            entry, stop = closes[i], closes[i] * (1 - STOP)
            daily.iloc[i] -= COST
            j = i + 1
            while True:
                if lows[j] <= stop:
                    exit_px = min(opens[j], stop)
                    daily.iloc[j] += exit_px / closes[j - 1] - 1 - COST
                    break
                daily.iloc[j] += closes[j] / closes[j - 1] - 1
                if closes[j] > sma5.iloc[j] or j - i >= 10 or j == len(b) - 1:
                    exit_px = closes[j]
                    daily.iloc[j] -= COST
                    break
                j += 1
            trades.append((b.index[i], exit_px / entry - 1 - 2 * COST))
            i = j + 1
        else:
            i += 1
    return daily, trades


def overnight(b):
    ret = b.open / b.close.shift(1) - 1 - 2 * COST
    ret.iloc[0] = 0.0
    return ret, list(zip(b.index[1:], ret.iloc[1:]))


def month_end(b):
    daily, trades = pd.Series(0.0, index=b.index), []
    month = b.index.to_period("M")
    last_days = np.flatnonzero(month[:-1] != month[1:])  # last trading day of each month
    for i in last_days:
        j = min(i + 3, len(b) - 1)  # 3rd trading day of next month
        if j <= i:
            continue
        daily.iloc[i] -= COST
        daily.iloc[i + 1:j + 1] += (b.close.iloc[i + 1:j + 1].values / b.close.iloc[i:j].values) - 1
        daily.iloc[j] -= COST
        trades.append((b.index[i], b.close.iloc[j] / b.close.iloc[i] - 1 - 2 * COST))
    return daily, trades


def summarize(daily, exposure=None):
    equity = (1 + daily).cumprod()
    years = (daily.index[-1] - daily.index[0]).days / 365.25
    return {
        "total": equity.iloc[-1] - 1,
        "cagr": equity.iloc[-1] ** (1 / years) - 1,
        "max_dd": (equity / equity.cummax() - 1).min(),
        "sharpe": daily.mean() / daily.std() * np.sqrt(252) if daily.std() else 0,
        "in_mkt": exposure.mean() if exposure is not None else 1.0,
    }


def main():
    bars = prices.daily(ETFS, START)
    bars = {s: b.loc[b.index >= bars["SPY"].index[0]] for s, b in bars.items()}
    strategies = {"RSI2 dip-buy": rsi2, "Overnight": overnight, "Month-end": month_end}
    periods = {"2016-2021": ("2016-01-01", "2021-12-31"), "2022-now": (SPLIT, "2100-01-01")}

    results = {}
    for name, fn in strategies.items():
        daily_by_etf, trades = {}, []
        for s in ETFS:
            d, t = fn(bars[s])
            daily_by_etf[s] = d
            trades += [(day, ret) for day, ret in t]
        port = pd.DataFrame(daily_by_etf).fillna(0).mean(axis=1)  # 25% per ETF
        in_mkt = (pd.DataFrame(daily_by_etf).fillna(0) != 0).mean(axis=1)
        results[name] = (port, in_mkt, pd.DataFrame(trades, columns=["day", "ret"]))
    hold = pd.DataFrame({s: bars[s].close.pct_change() for s in ETFS}).fillna(0)
    results["Hold all 4 ETFs"] = (hold.mean(axis=1), None, None)
    results["Hold SPY"] = (hold["SPY"], None, None)

    for label, (a, b) in periods.items():
        print(f"\n=== {label} ===")
        print(f"{'Strategy':<18}{'Trades':>7}{'Win %':>7}{'Avg trade':>10}{'In mkt':>8}{'Total':>9}{'CAGR':>8}{'Max DD':>8}{'Sharpe':>7}")
        for name, (port, in_mkt, trades) in results.items():
            p = port.loc[a:b]
            st = summarize(p, in_mkt.loc[a:b] if in_mkt is not None else None)
            if trades is not None:
                t = trades[(trades.day >= a) & (trades.day <= b)]
                tcols = f"{len(t):>7}{(t.ret > 0).mean():>7.0%}{t.ret.mean():>10.3%}"
            else:
                tcols = f"{'':>7}{'':>7}{'':>10}"
            print(f"{name:<18}{tcols}{st['in_mkt']:>8.0%}{st['total']:>9.0%}{st['cagr']:>8.1%}{st['max_dd']:>8.0%}{st['sharpe']:>7.2f}")
    print("\n'In mkt' = share of each ETF's days spent in a trade. Strategies use 25% per ETF;")
    print("under the 10%-per-position rule, returns and drawdowns would be about 2.5x smaller.")


if __name__ == "__main__":
    main()
