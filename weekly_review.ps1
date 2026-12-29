# Weekly AI review of the paper bot: Claude Code runs headless with READ-ONLY tools, writes a review,
# saves it to data\reviews\<date>.md and sends it to Discord.
# Run by hand:  powershell -ExecutionPolicy Bypass -File .\weekly_review.ps1
Set-Location $PSScriptRoot
$env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")

# The CLI ships inside the VS Code extension; its folder changes with each update, so pick the newest.
$claude = Get-ChildItem "$env:USERPROFILE\.vscode\extensions" -Directory -Filter 'anthropic.claude-code-*' |
    Sort-Object { [version](($_.Name -split '-')[2]) } -Descending |
    ForEach-Object { Join-Path $_.FullName 'resources\native-binary\claude.exe' } |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $claude) { uv run notify.py "Weekly review failed: Claude Code CLI not found."; exit 1 }

New-Item -ItemType Directory -Force data\reviews | Out-Null
uv run bot_report.py | Out-File data\reviews\_report.txt -Encoding utf8
$out = "data\reviews\$(Get-Date -Format yyyy-MM-dd).md"

$prompt = @'
You are reviewing an autonomous PAPER trading bot. Read files only: never place
orders, edit files or run commands. Read these files in this folder:
- CLAUDE.md (the rules and the bot's limits)
- data/reviews/_report.txt (current account, positions and today's decisions)
- data/bot_log.csv (every decision the bot made, with reasons)
- data/bot_equity.csv (equity at each close, if it exists)

Backtest expectations: playbook "rsi2" (entry RSI2 < 30 since 2026-10-21; trades IVV, QQQM, IWM, DIA) made
about 6-7 trades a month, won about 72-74% of them, averaged about +0.2% per trade, and was in a trade on
about 30% of days. Playbook "noise" (added 2026-10-22; intraday momentum on SPY and QQQ, long or short) won
only about 37-43% of trades but with larger winners than losers; at full size it made about +6-10% a year
(Sharpe about 1.0-1.4), and the bot runs it at 25% per position, so expect roughly a quarter to half of that.
Expect many small losing days and occasional big winning trend days; judge it over months, not a week. Playbook "orb" LOST money in its backtest (38% win rate, about
-0.08R per trade); it runs as a comparison.

Review the last 7 days and write, in plain language for a beginner, under 1500 characters, plain text
with short headings and no tables:
1. What happened: trades and result per playbook.
2. How that compares with the backtest expectations (and whether a week is too few trades to judge).
3. Anything wrong: errors, missing stops, limit breaches, halts, odd behaviour.
4. One or two lessons.
5. Recommendation: keep running, investigate something specific, or stop - and why.
'@

& $claude -p $prompt --allowedTools Read Grep Glob | Out-File $out -Encoding utf8
if ((Get-Item $out).Length -lt 50) { uv run notify.py "Weekly review failed: Claude returned no review."; exit 1 }
uv run notify.py --file $out
