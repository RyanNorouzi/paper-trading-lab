"""5-minute regular-hours bars (ET, split/dividend-adjusted) from Alpaca SIP, cached in data/intraday_5m_2016/."""
import os
from datetime import datetime, timezone

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "data", "intraday_5m_2016")
START = "2016-01-01"

load_dotenv(os.path.join(HERE, ".env"))
_client = StockHistoricalDataClient(os.getenv("ALPACA_API_KEY"), os.getenv("ALPACA_SECRET_KEY"))


def bars(symbol):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f"{symbol}.pkl")
    if os.path.exists(path):
        return pd.read_pickle(path)
    end = pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=1)
    df = _client.get_stock_bars(StockBarsRequest(
        symbol_or_symbols=symbol, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
        start=datetime.fromisoformat(START).replace(tzinfo=timezone.utc), end=end.to_pydatetime(),
        adjustment=Adjustment.ALL, feed=DataFeed.SIP)).df.loc[symbol]
    df.index = df.index.tz_convert("America/New_York").tz_localize(None)
    minutes = df.index.hour * 60 + df.index.minute
    df = df[(minutes >= 570) & (minutes < 960)][["open", "high", "low", "close", "volume"]]
    df.to_pickle(path)
    print(f"  downloaded {symbol}: {len(df)} bars", flush=True)
    return df


if __name__ == "__main__":
    for s in ("SPY", "QQQ"):
        b = bars(s)
        print(s, b.index[0], b.index[-1], len(b))
