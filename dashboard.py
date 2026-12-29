"""Local, read-only trading dashboard: charts, account, positions, orders and a trade planner.

Runs only on this computer (http://127.0.0.1:8765), so your API keys never leave it.
It cannot place, change or cancel orders.

Usage:  uv run dashboard.py            (opens your browser)
        uv run dashboard.py --no-browser
Stop it with Ctrl+C.
"""
import json
import math
import os
import re
import sys
import threading
import webbrowser
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pandas as pd
from alpaca.data.enums import DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.historical.news import NewsClient
from alpaca.data.requests import StockBarsRequest, StockSnapshotRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import QueryOrderStatus
from alpaca.trading.requests import GetOrdersRequest
from dotenv import load_dotenv

import market_scan

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = 8765
MAX_POSITION_PCT = 10.0  # CLAUDE.md rule: max 10% of equity per position
ATR_DAYS = 14
SYMBOL_RE = re.compile(r"^[A-Z][A-Z.]{0,9}$")
# timeframe -> (Alpaca timeframe, calendar days of history to load)
TIMEFRAMES = {
    "1Min": (TimeFrame(1, TimeFrameUnit.Minute), 5),
    "5Min": (TimeFrame(5, TimeFrameUnit.Minute), 10),
    "15Min": (TimeFrame(15, TimeFrameUnit.Minute), 20),
    "1Hour": (TimeFrame(1, TimeFrameUnit.Hour), 60),
    "1Day": (TimeFrame(1, TimeFrameUnit.Day), 400),
}

load_dotenv(os.path.join(HERE, ".env"))
key, secret = os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY")
paper = os.getenv("ALPACA_PAPER_TRADE", "true").lower() != "false"
if not key or not secret:
    raise SystemExit("Add your ALPACA_API_KEY and ALPACA_SECRET_KEY to .env first.")

trading = TradingClient(key, secret, paper=paper)
data = StockHistoricalDataClient(key, secret)
news_client = NewsClient(key, secret)


class BadRequest(Exception):
    pass


def val(x):
    """Enum -> plain value, for JSON."""
    return getattr(x, "value", x)


def num(x):
    return None if x is None else float(x)


def parse_symbol(q, name="symbol"):
    symbol = q.get(name, "").upper()
    if not SYMBOL_RE.match(symbol):
        raise BadRequest(f"'{symbol}' doesn't look like a stock symbol.")
    return symbol


def parse_float(q, name, default, lo, hi):
    if not q.get(name):
        return default
    try:
        v = float(q[name])
    except ValueError:
        raise BadRequest(f"{name} must be a number.")
    if not lo <= v <= hi:
        raise BadRequest(f"{name} must be between {lo} and {hi}.")
    return v


def fetch_bars(symbol, timeframe, days):
    df = data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbol,
        timeframe=timeframe,
        start=datetime.now(timezone.utc) - timedelta(days=days),
        feed=DataFeed.IEX,
    )).df
    if df.empty or symbol not in df.index.get_level_values(0):
        return df.iloc[0:0]
    return df.loc[symbol]


def api_account(q):
    a, c = trading.get_account(), trading.get_clock()
    return {
        "paper": paper,
        "status": val(a.status),
        "equity": num(a.equity),
        "last_equity": num(a.last_equity),
        "buying_power": num(a.buying_power),
        "cash": num(a.cash),
        "daytrade_count": a.daytrade_count,
        "is_open": c.is_open,
        "next_open": c.next_open.isoformat(),
        "next_close": c.next_close.isoformat(),
    }


def api_bars(q):
    symbol = parse_symbol(q)
    tf = q.get("tf", "5Min")
    if tf not in TIMEFRAMES:
        raise BadRequest(f"Unknown timeframe {tf}.")
    df = fetch_bars(symbol, *TIMEFRAMES[tf])
    if df.empty:
        return []
    et = df.index.tz_convert("America/New_York")
    if tf != "1Day":  # regular hours only (9:30 AM - 4:00 PM ET)
        minutes = et.hour * 60 + et.minute
        keep = (et.hour >= 9) & (et.hour < 16) if tf == "1Hour" else (minutes >= 570) & (minutes < 960)
        df, et = df[keep], et[keep]
    out = []
    for (_, row), t in zip(df.iterrows(), et):
        # The chart library shows times as UTC, so shift intraday timestamps to Eastern Time.
        time = t.strftime("%Y-%m-%d") if tf == "1Day" else int(t.timestamp() + t.utcoffset().total_seconds())
        out.append({"time": time, "open": row.open, "high": row.high, "low": row.low,
                    "close": row.close, "volume": row.volume})
    return out


def api_quotes(q):
    symbols = parse_symbols(q)
    if not symbols:
        return {}
    snaps = data.get_stock_snapshot(StockSnapshotRequest(symbol_or_symbols=symbols, feed=DataFeed.IEX))
    out = {}
    for symbol, s in snaps.items():
        if not s or not s.latest_trade:
            continue
        price = s.latest_trade.price
        prev = s.previous_daily_bar.close if s.previous_daily_bar else None
        out[symbol] = {"price": price, "prev_close": prev,
                       "change": price - prev if prev else None,
                       "change_pct": price / prev - 1 if prev else None}
    return out


def parse_symbols(q):
    return [s for s in dict.fromkeys(q.get("symbols", "").upper().split(",")) if SYMBOL_RE.match(s)][:30]


def api_levels(q):
    """Key levels: today's open, previous day/week/month high and low (consolidated SIP daily bars)."""
    symbol = parse_symbol(q)
    now = pd.Timestamp.now(tz="America/New_York")
    df = data.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbol, timeframe=TimeFrame.Day, start=(now - pd.Timedelta(days=75)).to_pydatetime(),
        end=(now - pd.Timedelta(minutes=20)).to_pydatetime(), feed=DataFeed.SIP)).df
    if df.empty:
        return []
    d = df.loc[symbol]
    d.index = d.index.tz_convert("America/New_York").normalize()
    done = d[d.index < now.normalize()]
    levels = []
    if len(d) and d.index[-1] == now.normalize():
        levels.append({"label": "Today open", "price": float(d["open"].iloc[-1])})
    if len(done):
        levels += [{"label": "PDH", "price": float(done["high"].iloc[-1])}, {"label": "PDL", "price": float(done["low"].iloc[-1])}]
    for label, period in (("W", "W"), ("M", "M")):
        p = done.index.tz_localize(None).to_period(period)
        prev = done[p == now.tz_localize(None).to_period(period) - 1]
        if len(prev):
            levels += [{"label": f"P{label}H", "price": float(prev["high"].max())},
                       {"label": f"P{label}L", "price": float(prev["low"].min())}]
    return levels


def api_scan(q):
    symbols = parse_symbols(q)
    return market_scan.scan(data, symbols) if symbols else []


def api_news(q):
    return market_scan.news(news_client, parse_symbol(q))


def api_positions(q):
    return [{
        "symbol": p.symbol, "side": val(p.side), "qty": num(p.qty),
        "avg_entry": num(p.avg_entry_price), "price": num(p.current_price),
        "market_value": num(p.market_value), "pl": num(p.unrealized_pl), "pl_pct": num(p.unrealized_plpc),
    } for p in trading.get_all_positions()]


def order_dict(o, leg=False):
    return {
        "symbol": o.symbol, "side": val(o.side), "qty": num(o.qty), "type": val(o.order_type),
        "limit": num(o.limit_price), "stop": num(o.stop_price), "status": val(o.status),
        "submitted": o.submitted_at.isoformat() if o.submitted_at else None, "leg": leg,
    }


def api_orders(q):
    out = []
    for o in trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN, nested=True)):
        out.append(order_dict(o))
        out.extend(order_dict(leg, leg=True) for leg in (o.legs or []))
    return out


def api_plan(q):
    """Same sizing logic as plan_trade.py: risk-based size, capped at 10% of equity."""
    symbol = parse_symbol(q)
    risk_pct = parse_float(q, "risk", 1.0, 0.01, 10)
    atr_mult = parse_float(q, "atr_mult", 0.5, 0.05, 5)
    stop = parse_float(q, "stop", None, 0.01, 1_000_000)

    daily = fetch_bars(symbol, TimeFrame.Day, 40)
    if len(daily) < ATR_DAYS + 1:
        raise BadRequest(f"Not enough daily price data for {symbol}.")
    prev_close = daily["close"].shift(1)
    true_range = pd.concat([daily["high"] - daily["low"],
                            (daily["high"] - prev_close).abs(),
                            (daily["low"] - prev_close).abs()], axis=1).max(axis=1)
    atr = float(true_range.tail(ATR_DAYS).mean())

    snap = data.get_stock_snapshot(StockSnapshotRequest(symbol_or_symbols=symbol, feed=DataFeed.IEX))[symbol]
    price = float(snap.latest_trade.price)
    equity = float(trading.get_account().equity)

    auto_stop = stop is None
    if auto_stop:
        stop = round(price - atr_mult * atr, 2)
    if stop >= price:
        raise BadRequest(f"Stop ${stop:.2f} must be below the current price ${price:.2f} for a long trade.")
    risk_per_share = price - stop
    risk_dollars = equity * risk_pct / 100
    shares_by_risk = math.floor(risk_dollars / risk_per_share)
    shares_by_cap = math.floor(equity * MAX_POSITION_PCT / 100 / price)
    shares = min(shares_by_risk, shares_by_cap)
    target = round(price + 2 * risk_per_share, 2)
    return {
        "symbol": symbol, "equity": equity, "price": price, "atr": atr, "atr_mult": atr_mult,
        "stop": stop, "auto_stop": auto_stop, "risk_pct": risk_pct, "risk_dollars": risk_dollars,
        "risk_per_share": risk_per_share, "shares_by_risk": shares_by_risk,
        "shares_by_cap": shares_by_cap, "cap_dollars": equity * MAX_POSITION_PCT / 100,
        "shares": shares, "cost": shares * price, "max_loss": shares * risk_per_share,
        "target": target, "max_gain": shares * (target - price),
    }


ROUTES = {
    "/api/account": api_account,
    "/api/bars": api_bars,
    "/api/quotes": api_quotes,
    "/api/positions": api_positions,
    "/api/orders": api_orders,
    "/api/plan": api_plan,
    "/api/scan": api_scan,
    "/api/levels": api_levels,
    "/api/news": api_news,
}
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        # Only answer requests addressed to this machine (blocks DNS-rebinding tricks from other sites).
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            return self.send(403, b"Forbidden", "text/plain")
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            if url.path in ("/", "/index.html"):
                with open(os.path.join(HERE, "dashboard.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            route = ROUTES.get(url.path)
            if route is None:
                return self.send_json(404, {"error": "Not found"})
            self.send_json(200, route(q))
        except BadRequest as e:
            self.send_json(400, {"error": str(e)})
        except Exception as e:
            self.send_json(500, {"error": f"{type(e).__name__}: {e}"})

    def send_json(self, status, payload):
        self.send(status, json.dumps(payload, default=str).encode(), "application/json")

    def send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # keep the terminal quiet


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://127.0.0.1:{PORT}"
    print(f"Dashboard running at {url}  ({'PAPER' if paper else 'LIVE'} account, read-only). Ctrl+C to stop.")
    if "--no-browser" not in sys.argv:
        threading.Timer(1, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
