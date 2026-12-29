# Trading workspace

Alpaca brokerage via the `alpaca` MCP server (`.mcp.json`) and `alpaca-py` (`uv run <script>.py`). Keys live in `.env`; never print, log, or commit them.

## Rules for AI agents
- Paper trading only (`ALPACA_PAPER_TRADE=true`). Never change it to `false`; only the user does that, by hand.
- Before placing, modifying, or cancelling any order, state the symbol, side, quantity, order type and price, and wait for the user's explicit OK.
- Every entry needs a defined exit (stop-loss or bracket order). No market orders outside regular hours.
- Max 10% of account equity in any single position.

## Exception: the paper bot (`bot.py`), approved by the user on 2026-10-21
The paper bot may place, change and cancel PAPER orders on its own, without asking first, within these limits:
- Paper account only: it refuses to run unless ALPACA_PAPER_TRADE=true and the account is a paper account.
- Up to 2x margin: total position value <= 2x equity; max 25% of equity in one position.
- Every entry has a stop (bracket or one-triggers-other order); at most 2% of equity at risk per trade.
- Daily loss limit 5%: no new entries for the rest of the day and intraday positions are closed.
- Kill switch: a file named STOP in this folder stops the bot.
Everything else (live trading, manual orders, raising these limits) still needs the user's explicit OK.

## Tools in this folder (all read-only; none place orders)
- `uv run dashboard.py`: local dashboard at http://127.0.0.1:8765 (charts, scanner, news, planner).
- `uv run analyze.py SYM [SYM...]`: scanner read-out + headlines. When the user asks to "analyze X", run this, then give a plain-language read: what the signals and news say, the setup (if any) with entry/stop/target from `plan_trade.py`, and what would invalidate it. Describe, don't predict.
- `uv run plan_trade.py SYM [--risk %] [--stop price]`: position size and stop for a long trade.
- Scanner rules live in `market_scan.py`.
- `bot.py` (paper bot, see exception above), `bot_report.py` (summary), `notify.py` (Discord alerts via DISCORD_WEBHOOK_URL),
  `weekly_review.ps1` (headless read-only Claude review, Fridays), `schedule_bot.ps1` (the user runs it to create both scheduled tasks).
- Backtests: `backtest_insider.py`, `backtest_orb.py`, `backtest_shortterm.py`, `backtest_rsi2_universe.py`,
  `backtest_orb_fib.py`, `backtest_intraday_suite.py` (data in data/, git-ignored).
- Bot playbooks (2026-10-22): rsi2 (IVV/QQQM/IWM/DIA), noise (SPY/QQQ intraday, can short), orb (comparison only; lost in backtest).
