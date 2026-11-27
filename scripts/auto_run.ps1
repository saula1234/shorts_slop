# Ежедневный автопрогон shorts_slop: найти популярные видео -> нарезать -> загрузить.
# Вызывается Планировщиком задач (см. install_task.ps1). Лог — data\logs\auto-*.log
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$logDir = Join-Path $root "data\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("auto-" + (Get-Date -Format "yyyy-MM-dd_HHmm") + ".log")

$env:PYTHONIOENCODING = "utf-8"
$env:COLUMNS = "200"
& "$root\.venv\Scripts\shorts.exe" auto *>&1 | Out-File -FilePath $log -Encoding utf8

# логи старше 30 дней не храним
Get-ChildItem $logDir -Filter "auto-*.log" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
    Remove-Item -Force
