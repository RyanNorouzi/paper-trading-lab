"""Rule-based setup scanner shared by dashboard.py and analyze.py.

Describes each stock in plain language: daily trend, VWAP, gap, opening range, volume and
nearby 20-day highs/lows, plus a few classic long setups with a suggested stop.
It describes what price is doing; it does not predict what it will do next.
"""
import html
from datetime import datetime, timedelta, timezone

import pandas as pd
from alpaca.data.enums import DataFeed
from alpaca.data.requests import NewsRequest, StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

NY = "America/New_York"
ATR_DAYS = 14
OPEN_MIN, CLOSE_MIN = 9 * 60 + 30, 16 * 60  # regular session, minutes after midnight ET
OPENING_RANGE_MIN = 15


def _bars(data, symbols, timeframe, days):
    return data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbols, timeframe=timeframe,
        start=datetime.now(timezone.utc) - timedelta(days=days), feed=DataFeed.IEX,
    )).df


def _for(df, symbol):
    if df.empty or symbol not in df.index.get_level_values(0):
        return None
    return df.loc[symbol]


def scan(data, symbols):
    """Scan symbols; returns one result dict per symbol that has data."""
    daily_all = _bars(data, symbols, TimeFrame.Day, 90)
    intraday_all = _bars(data, symbols, TimeFrame(5, TimeFrameUnit.Minute), 7)
    out = []
    for s in symbols:
        daily, intraday = _for(daily_all, s), _for(intraday_all, s)
        if daily is not None and intraday is not None:
            result = scan_one(s, daily, intraday)
            if result:
                out.append(result)
    return out


def scan_one(symbol, daily, intraday):
    et = intraday.index.tz_convert(NY)
    minutes = et.hour * 60 + et.minute
    regular = (minutes >= OPEN_MIN) & (minutes < CLOSE_MIN)
    intraday, et, minutes = intraday[regular], et[regular], minutes[regular]
    if intraday.empty:
        return None
    session = et[-1].date()
    in_session = et.date == session
    today, t_min = intraday[in_session], minutes[in_session]
    hist = daily[daily.index.tz_convert(NY).date < session]  # completed days before this session
    if len(hist) < 21:
        return None

    price = float(today["close"].iloc[-1])
    prev_close = float(hist["close"].iloc[-1])
    day_open = float(today["open"].iloc[0])
    day_high, day_low = float(today["high"].max()), float(today["low"].min())
    typical = (today["high"] + today["low"] + today["close"]) / 3
    vwap = float((typical * today["volume"]).sum() / today["volume"].sum()) if today["volume"].sum() else price

    prev = hist["close"].shift(1)
    true_range = pd.concat([hist["high"] - hist["low"], (hist["high"] - prev).abs(),
                            (hist["low"] - prev).abs()], axis=1).max(axis=1)
    atr = float(true_range.tail(ATR_DAYS).mean())
    sma20 = float(hist["close"].tail(20).mean())
    sma50 = float(hist["close"].tail(50).mean()) if len(hist) >= 50 else None
    high20, low20 = float(hist["high"].tail(20).max()), float(hist["low"].tail(20).min())

    or_bars = today[t_min < OPEN_MIN + OPENING_RANGE_MIN]
    or_high, or_low = float(or_bars["high"].max()), float(or_bars["low"].min())
    last_min = int(t_min[-1]) + 5
    or_complete = last_min >= OPEN_MIN + OPENING_RANGE_MIN
    # Relative volume: today's volume so far vs. a normal day's volume by this time (rough: assumes even pacing).
    elapsed = min(1.0, (last_min - OPEN_MIN) / (CLOSE_MIN - OPEN_MIN))
    avg_vol = float(hist["volume"].tail(20).mean())
    rvol = float(today["volume"].sum() / (avg_vol * elapsed)) if avg_vol else None

    gap = day_open / prev_close - 1
    change = price / prev_close - 1
    vwap_diff = price / vwap - 1
    m = lambda v: f"${v:,.2f}"
    signals = []

    def signal(key, tone, title, detail):
        signals.append({"key": key, "tone": tone, "title": title, "detail": detail})

    if sma50 and price > sma20 > sma50:
        trend = "up"
        signal("trend", "bull", "Daily uptrend",
               f"Price is above its 20-day average ({m(sma20)}), which is above its 50-day ({m(sma50)}). Buyers have had control for weeks.")
    elif sma50 and price < sma20 < sma50:
        trend = "down"
        signal("trend", "bear", "Daily downtrend",
               f"Price is below its 20-day average ({m(sma20)}), which is below its 50-day ({m(sma50)}). Sellers have had control for weeks.")
    else:
        trend = "mixed"
        signal("trend", "neutral", "Mixed daily trend",
               f"Price is {'above' if price > sma20 else 'below'} its 20-day average ({m(sma20)}), but the averages don't line up into a clear trend.")

    if vwap_diff > 0.001:
        signal("vwap", "bull", f"Above VWAP by {vwap_diff:.2%}",
               f"Today's average traded price is {m(vwap)}. Above it, today's buyers are on average in profit; dips toward it are often bought.")
    elif vwap_diff < -0.001:
        signal("vwap", "bear", f"Below VWAP by {-vwap_diff:.2%}",
               f"Today's average traded price is {m(vwap)}. Below it, today's buyers are on average losing; rallies toward it are often sold.")
    else:
        signal("vwap", "neutral", "Sitting on VWAP", f"Price is right at today's average traded price ({m(vwap)}). Buyers and sellers are balanced.")

    if abs(gap) >= 0.01:
        filled = (gap > 0 and day_low <= prev_close) or (gap < 0 and day_high >= prev_close)
        signal("gap", "bull" if gap > 0 else "bear", f"Gapped {'up' if gap > 0 else 'down'} {abs(gap):.1%}",
               f"Opened at {m(day_open)} vs. yesterday's close {m(prev_close)}. "
               + ("The gap has since filled (price traded back to yesterday's close)." if filled
                  else "The gap hasn't filled yet. Some gaps keep running; many partly fill back."))

    if not or_complete:
        signal("orb", "neutral", "Opening range still forming",
               f"The first {OPENING_RANGE_MIN} minutes set the opening range. Wait for it to finish before acting on breakouts.")
    elif price > or_high:
        signal("orb", "bull", "Above the opening range",
               f"Trading above the first {OPENING_RANGE_MIN} minutes' high ({m(or_high)}). That's an 'opening range breakout', a classic day-trade pattern.")
    elif price < or_low:
        signal("orb", "bear", "Below the opening range",
               f"Trading below the first {OPENING_RANGE_MIN} minutes' low ({m(or_low)}). That's a breakdown, the mirror image of a breakout.")
    else:
        signal("orb", "neutral", "Inside the opening range",
               f"Still between the first {OPENING_RANGE_MIN} minutes' low and high ({m(or_low)}–{m(or_high)}). No breakout either way yet.")

    if rvol is not None and rvol >= 1.5:
        signal("volume", "neutral", f"Unusual volume: {rvol:.1f}× normal",
               "More shares are trading than usual by this time of day. Something may be going on (check the news), and moves on heavy volume carry more weight.")
    elif rvol is not None and rvol < 0.6:
        signal("volume", "neutral", f"Quiet: {rvol:.1f}× normal volume",
               "Fewer shares than usual are trading. Moves on light volume are less reliable.")

    if price >= high20:
        signal("range", "bull", "At a new 20-day high", f"Above the highest price of the past 20 days ({m(high20)}). Breakouts to new highs can attract more buyers.")
    elif high20 - price <= 0.5 * atr:
        signal("range", "neutral", f"Near the 20-day high ({m(high20)})", "Old highs often act as a ceiling (resistance). A clean break above would be a breakout.")
    if price <= low20:
        signal("range", "bear", "At a new 20-day low", f"Below the lowest price of the past 20 days ({m(low20)}).")
    elif price - low20 <= 0.5 * atr:
        signal("range", "neutral", f"Near the 20-day low ({m(low20)})", "Old lows often act as a floor (support). A break below would be a breakdown.")

    day_range = day_high - day_low
    if day_range >= atr:
        signal("extended", "neutral", f"Already moved {day_range / atr:.1f}× a normal day",
               f"Today's range ({m(day_range)}) is at least its typical daily move ({m(atr)}). Chasing an extended move carries extra risk.")

    score = sum({"bull": 1, "bear": -1}.get(s["tone"], 0) for s in signals if s["key"] in ("trend", "vwap", "orb", "range"))
    lean = "Bullish lean" if score >= 2 else "Bearish lean" if score <= -2 else "Mixed"

    # Classic long setups (the planner is long-only). Each comes with the stop its rules imply.
    setups = []
    if or_complete and price > or_high and price > vwap and (rvol or 0) >= 1.0:
        stop = round(max(vwap, (or_high + or_low) / 2), 2)
        if stop < price:
            setups.append({"name": "Opening-range breakout (long)", "stop": stop,
                           "why": f"Broke above the opening range on at least normal volume while above VWAP. "
                                  f"Stop at {m(stop)} (VWAP or the middle of the range, whichever is higher): if price falls back there, the breakout failed."})
    if trend == "up" and 0 <= vwap_diff <= 0.25 * atr / price:
        stop = round(vwap - 0.25 * atr, 2)
        setups.append({"name": "Trend pullback to VWAP (long)", "stop": stop,
                       "why": f"A stock in a daily uptrend has pulled back to VWAP, where buyers often step in. "
                              f"Stop at {m(stop)}, a quarter of a day's typical move below VWAP."})

    return {
        "symbol": symbol, "session": session.isoformat(), "as_of": f"{et[-1] + timedelta(minutes=5):%a %b %d %I:%M %p} ET",
        "price": price, "prev_close": prev_close, "change_pct": change, "gap_pct": gap,
        "vwap": vwap, "vwap_diff_pct": vwap_diff, "or_high": or_high, "or_low": or_low, "or_complete": or_complete,
        "rvol": rvol, "trend": trend, "sma20": sma20, "sma50": sma50, "atr": atr,
        "high20": high20, "low20": low20, "day_high": day_high, "day_low": day_low,
        "lean": lean, "score": score, "signals": signals, "setups": setups,
    }


def news(news_client, symbol, limit=6):
    items = news_client.get_news(NewsRequest(symbols=symbol, limit=limit)).data.get("news", [])
    # Headlines and summaries arrive HTML-escaped ("S&amp;P"); unescape so they read as plain text.
    return [{"headline": html.unescape(n.headline), "source": n.source, "url": n.url,
             "summary": html.unescape(n.summary or ""), "created_at": n.created_at.isoformat()}
            for n in items[:limit]]
