"""Autonomous PAPER trading bot. Three playbooks, tracked separately:

  rsi2 : RSI(2) dip-buy on IVV, QQQM, IWM, DIA (IVV/QQQM track the same indexes as SPY/QQQ, which the
         noise playbook trades). At 15:50 ET: buy if price > 200-day SMA and 2-day RSI < 30, then place a
         5% stop (GTC). Sell at 15:50 on the first day price > 5-day SMA, or after 10 trading days.
  noise: "Beat the Market" intraday momentum (Zarattini, Aziz & Barbon 2024) on SPY and QQQ - passed the
         2016-2021 / 2022-now backtest (backtest_intraday_suite.py), even at 4x costs. At each HH:00/HH:30
         from 10:00 to 15:30: long above the noise area's upper band, SHORT below the lower band; exit when
         price crosses back over max(upper band, VWAP) / min(lower band, VWAP). 1% hard stop order; flat by 15:55.
  orb  : opening-range breakout on large caps - LOST money in the 2024-2026 backtest; runs as a comparison.
         9:45-11:30 ET: buy when a 5-min bar closes above the first-15-minute high and above VWAP.
         Bracket order: stop = max(VWAP, range midpoint), target = 2x risk. Anything left is closed at 15:55.

Limits (CLAUDE.md exception approved 2026-10-21): paper account only; total positions <= 2x equity;
<= 25% of equity per position; <= 2% of equity at risk per trade; a 5% daily loss halts new entries
and closes ORB positions. Kill switch: create a file named STOP in this folder.

Usage:  uv run bot.py                 run today's session (start any time before the close)
        uv run bot.py --dry-run       log decisions without sending orders
        uv run bot.py --dry-run --once   evaluate both playbooks once, right now, and exit
        uv run bot.py --flatten       cancel the bot's orders and close the bot's positions now
"""
import argparse
import csv
import json
import math
import os
import time
import uuid

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest, StockLatestTradeRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import OrderClass, OrderSide, QueryOrderStatus, TimeInForce
from alpaca.trading.requests import (GetOrdersRequest, MarketOrderRequest, StopLossRequest, StopOrderRequest,
                                     TakeProfitRequest)
from dotenv import load_dotenv

import notify

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
STOP_FILE = os.path.join(HERE, "STOP")
LOG_FILE = os.path.join(DATA, "bot_log.csv")
STATE_FILE = os.path.join(DATA, "bot_state.json")
EQUITY_FILE = os.path.join(DATA, "bot_equity.csv")
NY = "America/New_York"

RSI2_SYMBOLS = ["IVV", "QQQM", "IWM", "DIA"]
ORB_SYMBOLS = ["AAPL", "MSFT", "NVDA", "TSLA", "AMD", "AMZN", "META", "GOOGL"]
NOISE_SYMBOLS, NOISE_HARD_STOP, NOISE_FIRST, NOISE_LAST = ["SPY", "QQQ"], 0.01, 600, 930  # decisions 10:00-15:30
MAX_GROSS, MAX_POSITION, MAX_RISK, DAILY_LOSS_LIMIT = 2.0, 0.25, 0.02, 0.05
PLAYBOOKS_ON = {"rsi2", "noise"}  # orb switched off 2026-10-22: lost in its backtest and on its first live day
POSITION_CAP = {"rsi2": 0.25, "noise": 0.25, "orb": 0.10}  # share of equity per position; experiments stay small
RSI2_ENTRY, RSI2_STOP, RSI2_MAX_DAYS, ORB_TARGET_R = 30, 0.05, 10, 2.0  # RSI<30 beat <10 in both backtest periods
OPEN, ORB_START, ORB_END, RSI2_TIME, ORB_CLOSE = 570, 585, 690, 950, 955  # minutes after midnight ET
ALERT_EVENTS = {"buy", "short", "close", "exited", "entry not filled", "error", "HALT", "kill switch"}  # sent to Discord

load_dotenv(os.path.join(HERE, ".env"))
if os.getenv("ALPACA_PAPER_TRADE", "true").lower() != "true":
    raise SystemExit("bot.py runs on the PAPER account only (ALPACA_PAPER_TRADE must be true).")
key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
trading = TradingClient(key, secret, paper=True)  # paper=True always uses the paper endpoint
data = StockHistoricalDataClient(key, secret)
if not str(trading.get_account().account_number).startswith("PA"):
    raise SystemExit("This is not a paper account; refusing to trade.")


def val(x):
    return getattr(x, "value", x)


def now_ny():
    return pd.Timestamp.now(tz=NY)


def log(event, symbol="", playbook="", detail=""):
    os.makedirs(DATA, exist_ok=True)
    row = [now_ny().strftime("%Y-%m-%d %H:%M:%S"), event, symbol, playbook, detail]
    new = not os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(["time", "event", "symbol", "playbook", "detail"])
        writer.writerow(row)
    print(" | ".join(row), flush=True)
    if event in ALERT_EVENTS:
        notify.send(f"**[PAPER bot] {event.upper()}** {symbol} {f'({playbook})' if playbook else ''}\n{detail}".strip())


def load_state():
    state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {"positions": {}}
    today = now_ny().strftime("%Y-%m-%d")
    if state.get("day") != today:  # per-day flags reset each morning; positions carry over
        state.update(day=today, orb_seen=[], noise_done=[], rsi2_done=False, orb_closed=False, halted=False)
    state.setdefault("noise_done", [])
    return state


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1)


def rsi(close, n=2):
    delta = close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / down)


def latest_price(symbol):
    return float(data.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX))[symbol].price)


def daily_closes(symbols):
    """Adjusted daily closes up to yesterday, plus the latest price as today's (provisional) close."""
    now = now_ny()
    df = data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=TimeFrame.Day, start=(now - pd.Timedelta(days=420)).to_pydatetime(),
        end=(now - pd.Timedelta(minutes=20)).to_pydatetime(), adjustment=Adjustment.ALL, feed=DataFeed.SIP)).df
    out = {}
    for s in symbols:
        c = df.loc[s]["close"]
        c.index = c.index.tz_convert(NY).normalize()
        c = c[c.index < now.normalize()]
        c.loc[now.normalize()] = latest_price(s)
        out[s] = c
    return out


def intraday(symbols):
    now = now_ny()
    df = data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=now.normalize().replace(hour=9, minute=30).to_pydatetime(), feed=DataFeed.IEX)).df
    out = {}
    for s in symbols:
        if df.empty or s not in df.index.get_level_values(0):
            continue
        b = df.loc[s]
        b.index = b.index.tz_convert(NY)
        out[s] = b[b.index + pd.Timedelta(minutes=5) <= now]  # completed bars only
    return out


def size(price, risk_per_share, equity, gross, playbook):
    by_risk = MAX_RISK * equity / risk_per_share
    by_position = min(MAX_POSITION, POSITION_CAP.get(playbook, MAX_POSITION)) * equity / price
    by_room = (MAX_GROSS * equity - gross) / price
    return max(0, math.floor(min(by_risk, by_position, by_room)))


def order_id(playbook, symbol):
    return f"{playbook}-{symbol}-{now_ny():%Y%m%d}-{uuid.uuid4().hex[:6]}"


def wait_for(order_id_, seconds=30):
    for _ in range(seconds):
        o = trading.get_order_by_id(order_id_)
        if val(o.status) in ("filled", "canceled", "rejected", "expired"):
            return o
        time.sleep(1)
    return o


def cancel_orders(symbol):
    for o in trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, symbols=[symbol], nested=True)):
        trading.cancel_order_by_id(o.id)
    time.sleep(1)


def realised_pnl(symbol, pos):
    """Profit/loss of a finished trade, from the fills of the orders that closed it (None if unknown)."""
    entry_order = trading.get_order_by_id(pos["order_id"]) if pos.get("order_id") else None
    since = pd.Timestamp(entry_order.submitted_at) if entry_order and entry_order.submitted_at \
        else pd.Timestamp(pos["entry_date"], tz=NY)
    side = pos.get("side", 1)
    exit_side = "sell" if side == 1 else "buy"
    qty = value = 0.0
    for o in trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, symbols=[symbol], nested=True,
                                                 after=since.to_pydatetime(), limit=100)):
        for x in [o] + list(o.legs or []):
            if str(x.id) != pos.get("order_id") and val(x.side) == exit_side and x.filled_qty and float(x.filled_qty) > 0:
                qty += float(x.filled_qty)
                value += float(x.filled_qty) * float(x.filled_avg_price)
    entry = float(entry_order.filled_avg_price) if entry_order and entry_order.filled_avg_price else pos.get("entry")
    if not qty or not entry:
        return None
    return side * (value / qty - entry) * qty


def close_symbol(state, symbol, reason, dry):
    pos = state["positions"].get(symbol, {})
    if dry:
        log("would close", symbol, pos.get("playbook", ""), reason)
        return
    cancel_orders(symbol)
    try:
        wait_for(trading.close_position(symbol).id, 15)
        pnl = realised_pnl(symbol, pos) if pos else None
        log("close", symbol, pos.get("playbook", ""), reason + (f" | pnl={pnl:+.2f}" if pnl is not None else ""))
    except Exception as e:
        log("error", symbol, pos.get("playbook", ""), f"close failed: {e}")
    state["positions"].pop(symbol, None)


def sync(state, positions):
    """Forget bot positions that are gone (stop or target hit, or entry never filled)."""
    for symbol, pos in list(state["positions"].items()):
        if symbol in positions:
            continue
        status = val(trading.get_order_by_id(pos["order_id"]).status)
        if status in ("new", "accepted", "pending_new", "partially_filled"):
            continue
        pnl = realised_pnl(symbol, pos) if status == "filled" else None
        log("exited" if status == "filled" else "entry not filled", symbol, pos["playbook"],
            ("stop or target hit" + (f" | pnl={pnl:+.2f}" if pnl is not None else "")) if status == "filled" else status)
        state["positions"].pop(symbol)


def gross_exposure(positions):
    return sum(abs(float(p.market_value)) for p in positions.values())


def run_rsi2(state, positions, equity, dry):
    closes = daily_closes(RSI2_SYMBOLS)
    today = now_ny().normalize()
    gross = gross_exposure(positions)
    for s in RSI2_SYMBOLS:
        c = closes[s]
        price, sma5, sma200, r = c.iloc[-1], c.tail(5).mean(), c.tail(200).mean(), rsi(c).iloc[-1]
        pos = state["positions"].get(s)
        if pos and pos["playbook"] == "rsi2" and s in positions:
            held = int((c.index > pd.Timestamp(pos["entry_date"], tz=NY)).sum())
            if price > sma5 or held >= RSI2_MAX_DAYS:
                why = f"price {price:.2f} > 5-day SMA {sma5:.2f}" if price > sma5 else f"held {held} days"
                close_symbol(state, s, f"rsi2 exit: {why}", dry)
            else:
                log("hold", s, "rsi2", f"price {price:.2f} <= 5-day SMA {sma5:.2f}, day {held}")
            continue
        if s in positions or state["halted"]:
            continue
        signal = price > sma200 and r < RSI2_ENTRY
        log("check", s, "rsi2", f"price {price:.2f}, 200-day SMA {sma200:.2f}, RSI2 {r:.1f} -> {'BUY' if signal else 'no trade'}")
        if not signal:
            continue
        qty = size(price, price * RSI2_STOP, equity, gross, "rsi2")
        if qty < 1:
            log("skip", s, "rsi2", "no room under the exposure limits")
            continue
        gross += qty * price  # count this entry before sizing the next one
        if dry:
            log("would buy", s, "rsi2", f"{qty} shares at market, then 5% stop")
            continue
        o = wait_for(trading.submit_order(MarketOrderRequest(
            symbol=s, qty=qty, side=OrderSide.BUY, time_in_force=TimeInForce.DAY,
            client_order_id=order_id("rsi2", s))).id)
        if val(o.status) != "filled":
            log("error", s, "rsi2", f"entry {val(o.status)}")
            continue
        fill, filled = float(o.filled_avg_price), int(float(o.filled_qty))
        stop = round(fill * (1 - RSI2_STOP), 2)
        try:
            trading.submit_order(StopOrderRequest(symbol=s, qty=filled, side=OrderSide.SELL, stop_price=stop,
                                                  time_in_force=TimeInForce.GTC, client_order_id=order_id("rsi2stop", s)))
        except Exception as e:  # never hold a position without a stop
            log("error", s, "rsi2", f"stop order failed ({e}); closing")
            trading.close_position(s)
            continue
        state["positions"][s] = {"playbook": "rsi2", "order_id": str(o.id), "entry": fill, "stop": stop,
                                 "qty": filled, "entry_date": today.strftime("%Y-%m-%d")}
        log("buy", s, "rsi2", f"{filled} @ {fill:.2f}, stop {stop:.2f} (GTC)")


def run_orb(state, positions, equity, dry, force=False):
    now = now_ny()
    gross = gross_exposure(positions)
    for s, b in intraday(ORB_SYMBOLS).items():
        if s in state["orb_seen"] or s in positions or s in state["positions"]:
            continue
        t = b.index.hour * 60 + b.index.minute
        opening = b[t < ORB_START]
        if len(opening) < 3 or t[0] != OPEN:
            continue
        or_high, or_low = opening["high"].max(), opening["low"].min()
        typical = (b["high"] + b["low"] + b["close"]) / 3
        vwap = (typical * b["volume"]).cumsum() / b["volume"].cumsum()
        window = (t >= ORB_START) & (t < ORB_END)
        hits = [i for i in range(len(b)) if window[i] and b["close"].iloc[i] > or_high and b["close"].iloc[i] > vwap.iloc[i]]
        if not hits:
            continue
        state["orb_seen"].append(s)  # one breakout per stock per day
        if hits[0] != len(b) - 1 and not force:
            log("skip", s, "orb", f"breakout at {b.index[hits[0]]:%H:%M} already passed")
            continue
        price = latest_price(s)
        stop = round(max(vwap.iloc[hits[0]], (or_high + or_low) / 2), 2)
        if stop >= price - 0.02:
            log("skip", s, "orb", f"price {price:.2f} already back near the stop {stop:.2f}")
            continue
        target = round(price + ORB_TARGET_R * (price - stop), 2)
        qty = size(price, price - stop, equity, gross, "orb")
        detail = f"OR {or_low:.2f}-{or_high:.2f}, VWAP {vwap.iloc[hits[0]]:.2f}: {qty} @ ~{price:.2f}, stop {stop:.2f}, target {target:.2f}"
        if qty < 1 or state["halted"]:
            log("skip", s, "orb", "halted" if state["halted"] else "no room under the exposure limits")
            continue
        gross += qty * price  # count this entry before sizing the next one
        if dry:
            log("would buy", s, "orb", detail)
            continue
        try:
            o = trading.submit_order(MarketOrderRequest(
                symbol=s, qty=qty, side=OrderSide.BUY, time_in_force=TimeInForce.DAY, order_class=OrderClass.BRACKET,
                take_profit=TakeProfitRequest(limit_price=target), stop_loss=StopLossRequest(stop_price=stop),
                client_order_id=order_id("orb", s)))
        except Exception as e:
            log("error", s, "orb", f"bracket order failed: {e}")
            continue
        state["positions"][s] = {"playbook": "orb", "order_id": str(o.id), "entry": price, "stop": stop,
                                 "target": target, "qty": qty, "entry_date": now.strftime("%Y-%m-%d")}
        log("buy", s, "orb", detail)


_noise_ref = {}


def noise_reference():
    """Per symbol: yesterday's close and the noise sigma by bar-start time from the previous 14 full sessions."""
    today = now_ny().strftime("%Y-%m-%d")
    if _noise_ref.get("day") == today:
        return _noise_ref["data"]
    now = now_ny()
    df = data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=NOISE_SYMBOLS, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=(now - pd.Timedelta(days=35)).to_pydatetime(), end=now.normalize().to_pydatetime(),
        adjustment=Adjustment.RAW, feed=DataFeed.SIP)).df
    ref = {}
    for s in NOISE_SYMBOLS:
        b = df.loc[s]
        b.index = b.index.tz_convert(NY)
        m = b.index.hour * 60 + b.index.minute
        b = b[(m >= OPEN) & (m < 960)]
        days = b.index.normalize()
        move = (b["close"] / b.groupby(days)["open"].transform("first") - 1).abs()
        table = pd.DataFrame({"day": days, "time": b.index.strftime("%H:%M"), "move": move.values}) \
            .pivot(index="day", columns="time", values="move")
        full_days = [d for d in table.index if table.loc[d].notna().sum() >= 70][-14:]  # skip half days
        ref[s] = {"prev_close": float(b["close"].iloc[-1]), "sigma": table.loc[full_days].mean().to_dict()}
    _noise_ref.update(day=today, data=ref)
    return ref


def enter_with_stop(state, s, side, playbook, qty, stop_pct, tif, dry, detail=""):
    """Market entry (long or short), then a resting stop order; never left without a stop."""
    if dry:
        log("would " + ("buy" if side == 1 else "short"), s, playbook, f"{qty} shares, {stop_pct:.0%} stop. {detail}")
        return
    o = wait_for(trading.submit_order(MarketOrderRequest(
        symbol=s, qty=qty, side=OrderSide.BUY if side == 1 else OrderSide.SELL, time_in_force=TimeInForce.DAY,
        client_order_id=order_id(playbook, s))).id)
    if val(o.status) != "filled":
        log("error", s, playbook, f"entry {val(o.status)}")
        return
    fill, filled = float(o.filled_avg_price), int(float(o.filled_qty))
    stop = round(fill * (1 - side * stop_pct), 2)
    try:
        trading.submit_order(StopOrderRequest(symbol=s, qty=filled, side=OrderSide.SELL if side == 1 else OrderSide.BUY,
                                              stop_price=stop, time_in_force=tif,
                                              client_order_id=order_id(playbook + "stop", s)))
    except Exception as e:
        log("error", s, playbook, f"stop order failed ({e}); closing")
        trading.close_position(s)
        return
    state["positions"][s] = {"playbook": playbook, "side": side, "order_id": str(o.id), "entry": fill, "stop": stop,
                             "qty": filled, "entry_date": now_ny().strftime("%Y-%m-%d")}
    log("buy" if side == 1 else "short", s, playbook, f"{filled} @ {fill:.2f}, stop {stop:.2f}. {detail}")


def run_noise(state, positions, equity, dry, force=False):
    m = now_ny().hour * 60 + now_ny().minute
    slot = (m // 30) * 30
    if force:
        slot = min(max(slot, NOISE_FIRST), NOISE_LAST)
    elif slot < NOISE_FIRST or slot > NOISE_LAST or m - slot < 1 or str(slot) in state["noise_done"]:
        return  # act once per HH:00/HH:30, a minute after it so the bar is complete
    ref, bars_today = noise_reference(), intraday(NOISE_SYMBOLS)
    bar_start = now_ny().normalize() + pd.Timedelta(minutes=slot - 5)
    gross = gross_exposure(positions)
    for s in NOISE_SYMBOLS:
        b = bars_today.get(s)
        if b is None or b.empty or b.index[0].hour * 60 + b.index[0].minute != OPEN or bar_start not in b.index:
            log("skip", s, "noise", f"no bar for {bar_start:%H:%M}")
            continue
        sub = b[b.index <= bar_start]
        typical = (sub["high"] + sub["low"] + sub["close"]) / 3
        vwap = float((typical * sub["volume"]).sum() / sub["volume"].sum())
        sigma = ref[s]["sigma"].get(bar_start.strftime("%H:%M"))
        if sigma is None:
            continue
        c, o, pc = float(sub["close"].iloc[-1]), float(b["open"].iloc[0]), ref[s]["prev_close"]
        ub, lb = max(o, pc) * (1 + sigma), min(o, pc) * (1 - sigma)
        info = f"{slot // 60}:{slot % 60:02d} close {c:.2f}, band {lb:.2f}-{ub:.2f}, VWAP {vwap:.2f}"
        pos = state["positions"].get(s)
        side = pos.get("side", 1) if pos and pos["playbook"] == "noise" and s in positions else 0
        if side == 1 and c < max(ub, vwap):
            close_symbol(state, s, f"noise exit: {info}", dry)
            side = 0
        elif side == -1 and c > min(lb, vwap):
            close_symbol(state, s, f"noise exit: {info}", dry)
            side = 0
        new = 1 if c > ub else -1 if c < lb else 0
        if side == 0 and new and not state["halted"] and s not in state["positions"]:
            qty = size(c, c * NOISE_HARD_STOP, equity, gross, "noise")
            if qty < 1:
                log("skip", s, "noise", "no room under the exposure limits")
                continue
            gross += qty * c
            # GTC, not DAY: if the bot dies mid-day the position keeps its stop overnight (the bot cancels it on exit).
            enter_with_stop(state, s, new, "noise", qty, NOISE_HARD_STOP, TimeInForce.GTC, dry, info)
        elif side == 0:
            log("check", s, "noise", f"{info} -> inside the noise area, no trade")
        else:
            log("hold", s, "noise", f"{info} -> {'long' if side == 1 else 'short'} still beyond its trailing stop")
    if not force:
        state["noise_done"].append(str(slot))


def close_playbook(state, playbook, reason, dry):
    for s, pos in list(state["positions"].items()):
        if pos["playbook"] == playbook:
            close_symbol(state, s, reason, dry)


def step(state, dry, force=False):
    account = trading.get_account()
    equity, last_equity = float(account.equity), float(account.last_equity)
    positions = {p.symbol: p for p in trading.get_all_positions()}
    sync(state, positions)
    m = now_ny().hour * 60 + now_ny().minute
    today = now_ny().strftime("%Y-%m-%d")
    for s, pos in list(state["positions"].items()):  # intraday trades must never be carried overnight
        if pos["playbook"] in ("noise", "orb") and pos["entry_date"] < today and s in positions:
            close_symbol(state, s, "intraday position left over from a previous day (bot stopped before 15:55)", dry)

    if not state["halted"] and equity / last_equity - 1 <= -DAILY_LOSS_LIMIT:
        state["halted"] = True
        log("HALT", detail=f"down {equity / last_equity - 1:.1%} today; no new entries, closing intraday positions")
        close_playbook(state, "orb", "daily loss limit", dry)
        close_playbook(state, "noise", "daily loss limit", dry)
    if "orb" in PLAYBOOKS_ON and (force or ORB_START <= m < ORB_END):
        run_orb(state, positions, equity, dry, force)
    if "noise" in PLAYBOOKS_ON and (force or NOISE_FIRST <= m <= NOISE_LAST + 5):
        run_noise(state, positions, equity, dry, force)
    if "rsi2" in PLAYBOOKS_ON and (force or (m >= RSI2_TIME and not state["rsi2_done"])):
        run_rsi2(state, positions, equity, dry)
        state["rsi2_done"] = not force
    if m >= ORB_CLOSE and not state["orb_closed"]:
        close_playbook(state, "orb", "end of day", dry)
        close_playbook(state, "noise", "end of day", dry)
        state["orb_closed"] = True


def end_of_day():
    account = trading.get_account()
    equity, last = float(account.equity), float(account.last_equity)
    new = not os.path.exists(EQUITY_FILE)
    with open(EQUITY_FILE, "a", newline="") as f:
        writer = csv.writer(f)
        if new:
            writer.writerow(["date", "equity", "day_pnl"])
        writer.writerow([now_ny().strftime("%Y-%m-%d"), f"{equity:.2f}", f"{equity - last:.2f}"])
    log("end of day", detail=f"equity {equity:,.2f}, today {equity - last:+,.2f}")


def main():
    parser = argparse.ArgumentParser(description="Autonomous PAPER trading bot.")
    parser.add_argument("--dry-run", action="store_true", help="log decisions, send no orders")
    parser.add_argument("--once", action="store_true", help="evaluate both playbooks once now and exit")
    parser.add_argument("--flatten", action="store_true", help="close all bot positions and cancel their orders")
    args = parser.parse_args()
    state = load_state()

    if args.flatten:
        for s in list(state["positions"]):
            close_symbol(state, s, "manual flatten", dry=False)
        save_state(state)
        return
    if args.once:
        step(state, args.dry_run, force=True)
        if not args.dry_run:
            save_state(state)
        return

    log("start", detail=f"dry_run={args.dry_run}")
    was_open = False
    while True:
        if os.path.exists(STOP_FILE):
            log("kill switch", detail="STOP file found; exiting (positions and stops left in place)")
            break
        clock = trading.get_clock()
        if not clock.is_open:
            if was_open or clock.next_open.date() != now_ny().date():
                break  # after the close, or no session today
            time.sleep(30)
            continue
        was_open = True
        try:
            step(state, args.dry_run)
        except Exception as e:
            log("error", detail=f"{type(e).__name__}: {e}")
        if not args.dry_run:
            save_state(state)
        time.sleep(30)
    if was_open and not args.dry_run:
        end_of_day()


if __name__ == "__main__":
    main()
