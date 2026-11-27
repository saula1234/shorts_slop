# Регистрирует ежедневную задачу в Планировщике задач Windows (права администратора не нужны).
#   powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1            # каждый день в 12:00
#   powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1 -Time 15:30
#   Unregister-ScheduledTask -TaskName "shorts_slop auto" -Confirm:$false        # удалить
#
# 12:00 по Москве — сразу после сброса квоты YouTube API (полночь по тихоокеанскому времени = 11:00 МСК).
# Компьютер выключен/спит в 12:00 — задача запустится после включения (StartWhenAvailable).
#
# Чтобы не мешать играм/работе:
#   - старт только после 10 минут простоя (нет ввода с мыши/клавиатуры); ждём простоя до 12 ч,
#     не дождались — пропускаем день (видео до 14 дней свежести, назавтра подберутся);
#   - пониженный приоритет (BelowNormal) для всего прогона — Python и ffmpeg наследуют его;
#   - если вернулся посреди прогона — он не обрывается (иначе теряется сделанная транскрипция),
#     а дорабатывает свои 10-20 минут на низком приоритете.
param([string]$Time = "12:00", [int]$IdleMinutes = 10)

$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $root "scripts\auto_run.ps1"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`"" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4) -MultipleInstances IgnoreNew `
    -RunOnlyIfIdle -IdleDuration (New-TimeSpan -Minutes $IdleMinutes) -IdleWaitTimeout (New-TimeSpan -Hours 12) `
    -DontStopOnIdleEnd -Priority 7

Register-ScheduledTask -TaskName "shorts_slop auto" -Action $action -Trigger $trigger -Settings $settings `
    -Description "shorts_slop: daily auto clipping and YouTube upload" -Force | Out-Null

Get-ScheduledTask -TaskName "shorts_slop auto" | Get-ScheduledTaskInfo |
    Select-Object TaskName, NextRunTime
