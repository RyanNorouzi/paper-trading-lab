# Paper Trading Lab

A paper trading bot, a local dashboard and a set of backtests, built on [Alpaca](https://alpaca.markets) market data. I use it to learn how trading rules hold up when you test them properly.

**It trades a paper account only.** The bot refuses to start unless `ALPACA_PAPER_TRADE=true` and the account is a paper account. Nothing here is financial advice.

## Setup

Needs Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). Copy `.env.example` to `.env`, add your Alpaca paper keys, then:

```
uv run check_account.py
```

## The bot

`uv run bot.py --dry-run` logs its decisions without sending orders. `uv run bot.py` trades today's session on the paper account. It runs three sets of rules and tracks each one separately:

- **rsi2** buys short dips in index funds that are in an uptrend.
- **noise** follows intraday momentum on SPY and QQQ, from a 2024 paper by Zarattini, Aziz and Barbon.
- **orb** buys opening-range breakouts. It lost money in the backtest and runs only as a comparison.

Limits in the code: at most 25% of the account in one position, 2x total, 2% at risk per trade, and no new trades after a 5% daily loss. A file named `STOP` in the folder stops it.

## The rest

| File | What it does |
| --- | --- |
| `dashboard.py` | Read-only charts, positions, scanner and trade planner at `127.0.0.1:8765` |
| `analyze.py`, `market_scan.py` | Plain-language read-out of what a stock is doing, plus headlines |
| `plan_trade.py` | Suggests a stop and position size. Never places orders |
| `backtest_*.py` | Backtests with the rules written down before looking at the results |
| `insider_data.py` | Downloads the SEC's insider trading data sets |
| `bot_report.py`, `notify.py` | Summary of the bot, and Discord messages |
| `schedule_bot.ps1`, `weekly_review.ps1` | Optional Windows scheduled tasks, including a read-only weekly review by Claude |
