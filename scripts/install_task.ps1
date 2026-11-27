# Регистрирует ежедневную задачу в Планировщике задач Windows (права администратора не нужны).
#   powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1            # каждый день в 12:00
#   powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1 -Time 15:30
#   Unregister-ScheduledTask -TaskName "shorts_slop auto" -Confirm:$false        # удалить
#
# 12:00 по Москве — сразу после сброса квоты YouTube API (полночь по тихоокеанскому времени = 11:00 МСК).
# Компьютер должен быть включён; если в 12:00 он спал — задача запустится, когда проснётся (StartWhenAvailable).
param([string]$Time = "12:00")

$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $root "scripts\auto_run.ps1"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName "shorts_slop auto" -Action $action -Trigger $trigger -Settings $settings `
    -Description "shorts_slop: daily auto clipping and YouTube upload" -Force | Out-Null

Get-ScheduledTask -TaskName "shorts_slop auto" | Get-ScheduledTaskInfo |
    Select-Object TaskName, NextRunTime
