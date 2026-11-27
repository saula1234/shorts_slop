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

# YouTube регулярно ломает скачивание, пока не выйдет свежий yt-dlp — обновляем перед каждым прогоном.
# Нет сети / ошибка pip — не страшно, прогон идёт на текущей версии.
"=== yt-dlp update ===" | Out-File -FilePath $log -Encoding utf8
& "$root\.venv\Scripts\python.exe" -m pip install -U -q --disable-pip-version-check yt-dlp *>&1 |
    Out-File -FilePath $log -Encoding utf8 -Append
& "$root\.venv\Scripts\python.exe" -c "import yt_dlp; print('yt-dlp', yt_dlp.version.__version__)" *>&1 |
    Out-File -FilePath $log -Encoding utf8 -Append

"=== shorts auto ===" | Out-File -FilePath $log -Encoding utf8 -Append
& "$root\.venv\Scripts\shorts.exe" auto *>&1 | Out-File -FilePath $log -Encoding utf8 -Append

# логи старше 30 дней не храним
Get-ChildItem $logDir -Filter "auto-*.log" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
    Remove-Item -Force
