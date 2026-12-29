"""Backtest: ORB + Fibonacci retracement (continuation and reversal setups), as measured from the a set of
example charts. Uses the cached 5-minute bars from backtest_orb.py (2024-01 onwards).

Rules (fixed before looking at results):
  ORB          : high/low of the first OR_MIN minutes (main: 15). Midpoint = 50% of the range.
  Breakout     : first 5-min close outside the range.
  Continuation : leg = opposite ORB edge -> furthest price since the breakout (the "outburst").
                 Enter on a retracement through 0.382 of the leg, stop at 0.63, target = the leg's extreme.
                 The leg must be >= MIN_LEG x the ORB range.
  Reversal     : if price closes back beyond the ORB midpoint, the breakout failed. New leg = breakout
                 extreme -> furthest price since then; same 0.382 entry, 0.63 stop, extreme as target,
                 in the opposite direction. Cancelled if price goes past the breakout extreme.
  Trading      : entries 9:30 + OR_MIN until 13:00 ET; flat at the 15:55 bar; at most one continuation
                 and one reversal trade per stock per day.
  Fills        : entries need price to trade THROUGH the level; a bar that makes a new extreme can't also
                 fill (order inside the bar is unknown); stop is assumed hit before target in the same bar.
  Costs        : 0.02% slippage per side, expressed in R.

Usage:  uv run backtest_orb_fib.py
"""
import pandas as pd

from backtest_orb import SYMBOLS, bars_5m

ENTRY, STOP, SLIPPAGE = 0.382, 0.63, 0.0002
OPEN, LAST_ENTRY, FLAT = 570, 780, 955
MAIN = (15, 1.5)
VARIANTS = [(15, 1.5), (15, 0.0), (30, 1.5), (30, 0.0)]


def setup_levels(start, extreme, side):
    """Entry/stop/target for a leg from `start` to `extreme`; side +1 = long (leg up), -1 = short."""
    leg = abs(extreme - start)
    return extreme - side * ENTRY * leg, extreme - side * STOP * leg, extreme, leg


def trade_day(day, or_min, min_leg):
    t = day.index.hour * 60 + day.index.minute
    if len(day) < 70 or t[0] != OPEN:
        return []
    rng = day[t < OPEN + or_min]
    orh, orl = rng.high.max(), rng.low.min()
    orm, size = (orh + orl) / 2, orh - orl
    if size <= 0:
        return []
    trades, phase, pos = [], "wait", None
    side = ext = anchor = None
    for i in range(len(day)):
        if t[i] < OPEN + or_min:
            continue
        b = day.iloc[i]
        if pos:  # manage the open trade
            s = pos["side"]
            exit_px = None
            if (s == 1 and b.low <= pos["stop"]) or (s == -1 and b.high >= pos["stop"]):
                exit_px = min(b.open, pos["stop"]) if s == 1 else max(b.open, pos["stop"])
            elif (s == 1 and b.high > pos["target"]) or (s == -1 and b.low < pos["target"]):
                exit_px = pos["target"]
            elif t[i] >= FLAT:
                exit_px = b.close
            if exit_px is not None:
                risk = abs(pos["entry"] - pos["stop0"])
                cost = (pos["entry"] + exit_px) * SLIPPAGE / risk
                trades.append({**pos, "exit": exit_px, "r": s * (exit_px - pos["entry"]) / risk - cost,
                               "time": f"{t[i] // 60}:{t[i] % 60:02d}"})
                pos = None
                if trades[-1]["setup"] == "reversal" or trades[-1]["r"] > 0:
                    phase = "done"
            continue
        if t[i] >= LAST_ENTRY or phase == "done":
            continue

        if phase == "wait":
            if b.close > orh:
                phase, side, ext = "cont", 1, b.high
            elif b.close < orl:
                phase, side, ext = "cont", -1, b.low
            continue

        # Breakout failed: close back beyond the ORB midpoint -> look for the reversal instead.
        if phase in ("cont", "cont_stopped") and side * (b.close - orm) < 0:
            phase, anchor, side, ext = "rev", ext, -side, (b.low if side == 1 else b.high)
            continue
        if phase == "cont_stopped":
            continue

        if phase == "cont":
            start = orl if side == 1 else orh
        else:  # reversal
            start = anchor
            if (side == -1 and b.high > anchor) or (side == 1 and b.low < anchor):
                phase = "done"  # price went past the failed breakout's extreme: reversal invalid
                continue

        if (side == 1 and b.high > ext) or (side == -1 and b.low < ext):
            ext = b.high if side == 1 else b.low  # new extreme this bar: can't also fill
            continue
        entry, stop, target, leg = setup_levels(start, ext, side)
        if leg < min_leg * size:
            continue
        if (side == 1 and b.low < entry) or (side == -1 and b.high > entry):
            fill = min(b.open, entry) if side == 1 else max(b.open, entry)
            if side * (fill - stop) <= 0:
                continue
            pos = {"setup": "continuation" if phase == "cont" else "reversal", "side": side, "entry": fill,
                   "stop": stop, "stop0": stop, "target": target}
            if phase == "cont":
                phase = "cont_stopped"  # after this trade: only a reversal can follow
            # A bar that fills and also reaches the stop counts as stopped (conservative).
            if (side == 1 and b.low <= stop) or (side == -1 and b.high >= stop):
                risk = abs(fill - stop)
                cost = (fill + stop) * SLIPPAGE / risk
                trades.append({**pos, "exit": stop, "r": -1 - cost, "time": f"{t[i] // 60}:{t[i] % 60:02d}"})
                pos = None
                if trades[-1]["setup"] == "reversal":
                    phase = "done"
    return trades


def main():
    data = {s: bars_5m(s) for s in SYMBOLS}
    print(f"ORB + Fibonacci backtest, 5-min bars {data['SPY'].index[0]:%Y-%m-%d} to {data['SPY'].index[-1]:%Y-%m-%d}\n")
    print(f"{'Variant':<26}{'Trades':>7}{'Win %':>7}{'Avg win':>9}{'Avg R':>8}{'Total R':>9}{'Cont R':>8}{'Rev R':>8}")
    for or_min, min_leg in VARIANTS:
        rows = []
        for s, df in data.items():
            for date, day in df.groupby(df.index.date):
                for tr in trade_day(day, or_min, min_leg):
                    rows.append({"symbol": s, "date": pd.Timestamp(date), **tr})
        tr = pd.DataFrame(rows)
        for scope, sub in (("QQQ (~NAS100)", tr[tr.symbol == "QQQ"]), ("all 10", tr)):
            cont, rev = sub[sub.setup == "continuation"], sub[sub.setup == "reversal"]
            name = f"{or_min}m ORB, leg>={min_leg}x, {scope}" + (" *" if (or_min, min_leg) == MAIN and scope == "all 10" else "")
            print(f"{name:<26}{len(sub):>7}{(sub.r > 0).mean():>7.0%}{sub[sub.r > 0].r.mean():>9.2f}{sub.r.mean():>+8.3f}"
                  f"{sub.r.sum():>+9.1f}{cont.r.mean():>+8.3f}{rev.r.mean():>+8.3f}")
        if (or_min, min_leg) == MAIN:
            main_trades = tr
    print("\n* = main variant (15-minute ORB, impulse >= 1.5x range), chosen from his charts before testing.")
    print("Avg R = average result per trade in units of risk (+0.44 is what his own test claims).")
    t = main_trades
    t["year"] = t.date.dt.year
    print("\nMain variant by year:")
    print(t.groupby("year").agg(trades=("r", "size"), win=("r", lambda r: f"{(r > 0).mean():.0%}"),
                                avg_R=("r", lambda r: f"{r.mean():+.3f}")).to_string())
    print("\nMain variant by stock:")
    print(t.groupby("symbol").agg(trades=("r", "size"), win=("r", lambda r: f"{(r > 0).mean():.0%}"),
                                  avg_R=("r", lambda r: f"{r.mean():+.3f}")).to_string())
    t.to_csv("data/orb_fib_trades.csv", index=False)


if __name__ == "__main__":
    main()
