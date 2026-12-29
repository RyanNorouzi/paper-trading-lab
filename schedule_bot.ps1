# Creates two Windows scheduled tasks:
#   "Trading Paper Bot"     - starts the paper bot (bot.py) at 9:20 AM every weekday
#   "Trading Weekly Review" - Claude reviews the week (read-only) and sends it to Discord, Fridays 4:30 PM
# Run it yourself:   powershell -ExecutionPolicy Bypass -File .\schedule_bot.ps1
# Remove them later: Unregister-ScheduledTask -TaskName "Trading Paper Bot" -Confirm:$false
#                    Unregister-ScheduledTask -TaskName "Trading Weekly Review" -Confirm:$false
# The PC must be on and you must be logged in at those times (they start late if the PC was off).
$env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
$uv = (Get-Command uv).Source
# Re-running replaces the existing tasks.
Unregister-ScheduledTask -TaskName "Trading Paper Bot" -Confirm:$false -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName "Trading Weekly Review" -Confirm:$false -ErrorAction SilentlyContinue
$cmd = "Set-Location '$PSScriptRoot'; & '$uv' run bot.py *>> '$PSScriptRoot\data\bot_console.log'"
# Hidden (not minimized): there is no console window that can be closed by accident and kill the bot.
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -Command `"$cmd`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At 9:20am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 8) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Trading Paper Bot" -Description "Runs bot.py (paper account only) on weekdays." `
    -Action $action -Trigger $trigger -Settings $settings | Out-Null
$review = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSScriptRoot\weekly_review.ps1`""
$friday = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Friday -At 4:30pm
Register-ScheduledTask -TaskName "Trading Weekly Review" -Description "Claude Code reviews the paper bot's week (read-only) and sends it to Discord." `
    -Action $review -Trigger $friday -Settings $settings | Out-Null
Get-ScheduledTask "Trading Paper Bot", "Trading Weekly Review" | Select-Object TaskName, State
