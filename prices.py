"""Daily price history from Alpaca, cached per symbol under data/daily/ (split- and dividend-adjusted)."""
import json
import os
from datetime import datetime, timezone

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "daily")
BATCH = 100

load_dotenv(os.path.join(HERE, ".env"))
_client = StockHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))


def _path(symbol):
    return os.path.join(CACHE, f"{symbol.replace('.', '_')}.pkl")


def daily(symbols, start, end=None):
    """Return {symbol: DataFrame[open, high, low, close, volume]} indexed by date (no tz).

    Symbols Alpaca has no data for (e.g. delisted or renamed) are left out.
    Cached files are reused; delete data/daily/ to refresh.
    """
    os.makedirs(CACHE, exist_ok=True)
    start = pd.Timestamp(start)
    end = pd.Timestamp(end) if end else pd.Timestamp.now().normalize() - pd.Timedelta(days=1)
    # Remember the earliest start each symbol was fetched from, so a longer history triggers a re-download.
    index_path = os.path.join(CACHE, "_index.json")
    fetched_from = json.load(open(index_path)) if os.path.exists(index_path) else {}
    missing = [s for s in symbols if not os.path.exists(_path(s))
               or pd.Timestamp(fetched_from.get(s, "2100-01-01")) > start]
    for i in range(0, len(missing), BATCH):
        batch = missing[i:i + BATCH]
        df = _client.get_stock_bars(StockBarsRequest(
            symbol_or_symbols=batch, timeframe=TimeFrame.Day,
            start=start.to_pydatetime().replace(tzinfo=timezone.utc),
            end=end.to_pydatetime().replace(tzinfo=timezone.utc),
            adjustment=Adjustment.ALL, feed=DataFeed.SIP,
        )).df
        have = set(df.index.get_level_values(0)) if not df.empty else set()
        for s in batch:
            bars = df.loc[s][["open", "high", "low", "close", "volume"]] if s in have else pd.DataFrame()
            if not bars.empty:
                bars.index = bars.index.tz_convert("America/New_York").tz_localize(None).normalize()
            bars.to_pickle(_path(s))  # empty frame marks "no data" so we don't ask again
            fetched_from[s] = start.strftime("%Y-%m-%d")
        with open(index_path, "w") as f:
            json.dump(fetched_from, f)
        print(f"  downloaded prices {min(i + BATCH, len(missing))}/{len(missing)}", flush=True)
    out = {}
    for s in symbols:
        bars = pd.read_pickle(_path(s))
        if not bars.empty:
            out[s] = bars.loc[start:end]
    return out
