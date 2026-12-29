"""Backtest five intraday strategies on SPY and QQQ, 5-minute bars 2016-today, split 2016-2021 / 2022-now.

All rules fixed before looking at results. Returns are per trade at 1x notional, net of costs
($0.005/share per side: commission-free broker + slippage), flat at the close every day.

  noise    : "Beat the Market" (Zarattini, Aziz & Barbon 2024). Noise area = open (gap-adjusted with
             yesterday's close) +/- the average absolute move from the open at that time of day over the
             previous 14 days. Checked at HH:00/HH:30 only: long above the upper band, short below the lower.
             Trailing stop: long exits below max(upper band, VWAP), short above min(lower band, VWAP).
  lasthalf : Gao, Han, Li & Zhou (2018). Return from yesterday's close to 10:00 -> same direction from 15:30
             to the close.
  orb5     : Zarattini & Aziz (2023) 5-minute ORB. Direction of the first 5-minute candle, entry at 9:35,
             stop at that candle's other end, target 10x risk.
  vwapfade : friend's mean reversion. Bar closes beyond VWAP +/- 3 standard deviations, volume >= 2x the
             last 20 bars, and >= 2 ATR away from the 20-bar average -> fade at the next open, stop at the
             signal bar's extreme, target VWAP. 9:45-15:00, one trade per day.
  failbrk  : friend's failed breakout at a key level. A bar trades through yesterday's high (low) on
             >= 1.5x volume but closes back inside -> fade at the next open, stop at the bar's extreme,
             target 2x risk. 9:45-15:00, one trade per side per day.
  Every strategy also has a 1% hard stop (the bot always keeps a resting stop order).

Usage:  uv run backtest_intraday_suite.py        (downloads data via intraday_data.py on first run)
"""
import numpy as np
import pandas as pd

from intraday_data import bars

SYMBOLS = ["SPY", "QQQ"]
COST_PER_SHARE, HARD_STOP = 0.005, 0.01
PERIODS = {"2016-2021": ("2016-01-01", "2021-12-31"), "2022-now": ("2022-01-01", "2100-01-01")}


def ret(side, entry, exit_px):
    return side * (exit_px / entry - 1) - 2 * COST_PER_SHARE / entry


def run_exit(day, start, side, entry, stop=None, target=None):
    """Walk bars from index `start`; return exit price (hard stop, stop, target, or close)."""
    hard = entry * (1 - side * HARD_STOP)
    stop = hard if stop is None else (max(stop, hard) if side == 1 else min(stop, hard))
    for k in range(start, len(day)):
        o, h, l = day.open.iloc[k], day.high.iloc[k], day.low.iloc[k]
        if (side == 1 and l <= stop) or (side == -1 and h >= stop):
            return min(o, stop) if side == 1 else max(o, stop)
        if target is not None and ((side == 1 and h > target) or (side == -1 and l < target)):
            return target
    return day.close.iloc[-1]


def vwap_bands(day):
    tp = (day.high + day.low + day.close) / 3
    cv = day.volume.cumsum()
    vwap = (tp * day.volume).cumsum() / cv
    var = ((tp - vwap) ** 2 * day.volume).cumsum() / cv
    return vwap, np.sqrt(var)


def noise_sigma(df):
    """sigma[date][time] = mean |close/open - 1| at that time of day over the previous 14 days."""
    dates = df.index.normalize()
    opens = df.groupby(dates).open.first()
    move = (df.close / opens.reindex(dates).values - 1).abs()
    table = pd.DataFrame({"date": dates, "time": df.index.time, "move": move.values}).pivot(index="date", columns="time", values="move")
    return table.rolling(14, min_periods=10).mean().shift(1)


def strat_noise(day, prev_close, sigma_row):
    if sigma_row is None or sigma_row.isna().all():
        return []
    vwap, _ = vwap_bands(day)
    o = day.open.iloc[0]
    trades, pos, entry = [], 0, None
    times = day.index.hour * 60 + day.index.minute
    for k in range(len(day)):
        if times[k] % 30 != 25 or times[k] < 595:  # bars closing at HH:00 / HH:30, from 10:00
            continue
        s = sigma_row.get(day.index[k].time())
        if s is None or np.isnan(s):
            continue
        c = day.close.iloc[k]
        ub, lb = max(o, prev_close) * (1 + s), min(o, prev_close) * (1 - s)
        if pos:  # hard stop between checks
            seg = day.iloc[last_k + 1:k + 1]
            hard = entry * (1 - pos * HARD_STOP)
            hit = (seg.low <= hard) if pos == 1 else (seg.high >= hard)
            if hit.any():
                bar = seg[hit].iloc[0]
                trades.append(ret(pos, entry, min(bar.open, hard) if pos == 1 else max(bar.open, hard)))
                pos = 0
        if pos == 1 and c < max(ub, vwap.iloc[k]):
            trades.append(ret(1, entry, c)); pos = 0
        elif pos == -1 and c > min(lb, vwap.iloc[k]):
            trades.append(ret(-1, entry, c)); pos = 0
        if pos == 0 and times[k] < 955:
            if c > ub:
                pos, entry = 1, c
            elif c < lb:
                pos, entry = -1, c
        last_k = k
    if pos:
        trades.append(ret(pos, entry, run_exit(day, last_k + 1, pos, entry)))
    return trades


def strat_lasthalf(day, prev_close, _):
    times = day.index.hour * 60 + day.index.minute
    first = np.flatnonzero(times == 595)  # bar closing at 10:00
    last = np.flatnonzero(times == 930)   # bar opening at 15:30
    if not len(first) or not len(last) or times[-1] != 955:
        return []
    side = 1 if day.close.iloc[first[0]] > prev_close else -1
    entry = day.open.iloc[last[0]]
    return [ret(side, entry, run_exit(day, last[0], side, entry))]


def strat_orb5(day, prev_close, _):
    b0 = day.iloc[0]
    if len(day) < 2 or abs(b0.close - b0.open) < 1e-4 * b0.open:
        return []
    side = 1 if b0.close > b0.open else -1
    entry = day.open.iloc[1]
    stop = b0.low if side == 1 else b0.high
    if side * (entry - stop) <= 0:
        return []
    target = entry + side * 10 * abs(entry - stop)
    return [ret(side, entry, run_exit(day, 1, side, entry, stop, target))]


def strat_vwapfade(day, prev_close, ctx):
    vwap, sd = vwap_bands(day)
    avg_vol, sma20, atr20 = ctx
    times = day.index.hour * 60 + day.index.minute
    for k in range(3, len(day) - 1):
        if not 585 <= times[k] <= 900:
            continue
        c = day.close.iloc[k]
        far = abs(c - sma20.iloc[k]) >= 2 * atr20.iloc[k]
        spike = day.volume.iloc[k] >= 2 * avg_vol.iloc[k]
        if far and spike and abs(c - vwap.iloc[k]) > 3 * sd.iloc[k]:
            side = -1 if c > vwap.iloc[k] else 1
            entry = day.open.iloc[k + 1]
            stop = day.high.iloc[k] if side == -1 else day.low.iloc[k]
            if side * (entry - stop) <= 0 or side * (vwap.iloc[k] - entry) <= 0:
                return []
            return [ret(side, entry, run_exit(day, k + 1, side, entry, stop, vwap.iloc[k]))]
    return []


def strat_failbrk(day, prev_day, ctx):
    if prev_day is None:
        return []
    avg_vol = ctx[0]
    pdh, pdl = prev_day.high.max(), prev_day.low.min()
    times = day.index.hour * 60 + day.index.minute
    trades, done = [], set()
    for k in range(3, len(day) - 1):
        if not 585 <= times[k] <= 900:
            continue
        b = day.iloc[k]
        heavy = b.volume >= 1.5 * avg_vol.iloc[k]
        for side, level, poke, back in ((-1, pdh, b.high > pdh, b.close < pdh), (1, pdl, b.low < pdl, b.close > pdl)):
            if side in done or not (heavy and poke and back):
                continue
            done.add(side)
            entry = day.open.iloc[k + 1]
            stop = b.high if side == -1 else b.low
            if side * (entry - stop) <= 0:
                continue
            trades.append(ret(side, entry, run_exit(day, k + 1, side, entry, stop, entry + side * 2 * abs(entry - stop))))
    return trades


def backtest(df):
    sigma = noise_sigma(df)
    avg_vol = df.volume.rolling(20).mean().shift(1)
    sma20 = df.close.rolling(20).mean()
    tr = pd.concat([df.high - df.low, (df.high - df.close.shift()).abs(), (df.low - df.close.shift()).abs()], axis=1).max(axis=1)
    atr20 = tr.rolling(20).mean()
    out = {name: {} for name in ("noise", "lasthalf", "orb5", "vwapfade", "failbrk")}
    prev = None
    for date, day in df.groupby(df.index.normalize()):
        if len(day) < 40 or day.index[0].hour * 60 + day.index[0].minute != 570:
            prev = day
            continue
        if prev is not None:
            pc = prev.close.iloc[-1]
            idx = day.index
            out["noise"][date] = strat_noise(day, pc, sigma.loc[date] if date in sigma.index else None)
            out["lasthalf"][date] = strat_lasthalf(day, pc, None)
            out["orb5"][date] = strat_orb5(day, pc, None)
            out["vwapfade"][date] = strat_vwapfade(day, pc, (avg_vol.loc[idx], sma20.loc[idx], atr20.loc[idx]))
            out["failbrk"][date] = strat_failbrk(day, prev, (avg_vol.loc[idx],))
        prev = day
    return out


def stats(daily):
    eq = (1 + daily).cumprod()
    years = max((daily.index[-1] - daily.index[0]).days / 365.25, 0.1)
    return eq.iloc[-1] - 1, eq.iloc[-1] ** (1 / years) - 1, (eq / eq.cummax() - 1).min(), \
        daily.mean() / daily.std() * np.sqrt(252) if daily.std() else 0.0


def main():
    import sys
    global COST_PER_SHARE
    if len(sys.argv) > 1:  # optional: cost per share per side, e.g. 0.02 for a stress test
        COST_PER_SHARE = float(sys.argv[1])
        print(f"Cost: ${COST_PER_SHARE}/share per side")
    results = {s: backtest(bars(s)) for s in SYMBOLS}
    verdicts = {}
    for name in results["SPY"]:
        print(f"\n=== {name} ===")
        print(f"{'Scope':<16}{'Trades':>7}{'Win %':>7}{'Avg/trade':>10}{'Total':>8}{'CAGR':>7}{'MaxDD':>7}{'Sharpe':>7}")
        sharpe_by_period = {}
        for label, (a, b) in PERIODS.items():
            daily_by_sym = {}
            for s in SYMBOLS:
                per_day = results[s][name]
                trades = [r for d, rs in per_day.items() if a <= str(d.date()) <= b for r in rs]
                daily = pd.Series({d: sum(rs) for d, rs in per_day.items() if a <= str(d.date()) <= b}).sort_index()
                daily_by_sym[s] = daily
                t = np.array(trades)
                total, cagr, dd, sh = stats(daily)
                print(f"{s + ' ' + label:<16}{len(t):>7}{(t > 0).mean() if len(t) else 0:>7.0%}{t.mean() if len(t) else 0:>10.3%}"
                      f"{total:>8.0%}{cagr:>7.1%}{dd:>7.0%}{sh:>7.2f}")
            combo = pd.DataFrame(daily_by_sym).fillna(0).mean(axis=1)
            total, cagr, dd, sh = stats(combo)
            sharpe_by_period[label] = (sh, cagr)
            print(f"{'both ' + label:<16}{'':>7}{'':>7}{'':>10}{total:>8.0%}{cagr:>7.1%}{dd:>7.0%}{sh:>7.2f}")
        ok = all(sh > 0.3 and cagr > 0 for sh, cagr in sharpe_by_period.values())
        verdicts[name] = ok
        print(f"VERDICT: {'PASS' if ok else 'fail'} (needs Sharpe > 0.3 and positive return in BOTH periods, SPY+QQQ combined)")
    print("\nSummary:", ", ".join(f"{k}: {'PASS' if v else 'fail'}" for k, v in verdicts.items()))


if __name__ == "__main__":
    main()
