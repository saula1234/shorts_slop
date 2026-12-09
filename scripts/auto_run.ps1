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
# PowerShell 5.1 декодирует вывод python.exe по [Console]::OutputEncoding (OEM 866) — без этого лог в кракозябрах
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# Не мешаем играм: если видеокарта занята (>= 40% в среднем за ~30 c), ждём и проверяем каждые 10 минут,
# максимум 8 часов. Работа/браузер видеокарту почти не грузят — тогда стартуем сразу.
function Get-GpuLoad {
    try {
        $samples = 1..3 | ForEach-Object {
            [int](& nvidia-smi --query-gpu=utilization.gpu --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
            Start-Sleep -Seconds 10
        }
        return ($samples | Measure-Object -Average).Average
    } catch { return 0 }   # нет nvidia-smi — не блокируем
}
$deadline = (Get-Date).AddHours(8)
while ($true) {
    $gpu = Get-GpuLoad
    if ($gpu -lt 40) { break }
    if ((Get-Date) -gt $deadline) {
        "$(Get-Date -Format s) GPU занят ($gpu%) 8 часов подряд — пропускаю сегодняшний прогон" |
            Out-File -FilePath $log -Encoding utf8 -Append
        exit 0
    }
    "$(Get-Date -Format s) GPU занят ($gpu%), похоже идёт игра — жду 10 минут" | Out-File -FilePath $log -Encoding utf8 -Append
    Start-Sleep -Seconds 600
}

# YouTube регулярно ломает скачивание, пока не выйдет свежий yt-dlp — обновляем перед каждым прогоном.
# Нет сети / ошибка pip — не страшно, прогон идёт на текущей версии.
"=== yt-dlp update ===" | Out-File -FilePath $log -Encoding utf8 -Append
& "$root\.venv\Scripts\python.exe" -m pip install -U -q --disable-pip-version-check yt-dlp *>&1 |
    Out-File -FilePath $log -Encoding utf8 -Append
& "$root\.venv\Scripts\python.exe" -c "import yt_dlp; print('yt-dlp', yt_dlp.version.__version__)" *>&1 |
    Out-File -FilePath $log -Encoding utf8 -Append

"=== shorts auto ===" | Out-File -FilePath $log -Encoding utf8 -Append
& "$root\.venv\Scripts\shorts.exe" auto *>&1 | Out-File -FilePath $log -Encoding utf8 -Append
$code = $LASTEXITCODE
"=== exit code $code ===" | Out-File -FilePath $log -Encoding utf8 -Append

# упал весь прогон (а не отдельное видео) — всплывающее уведомление со ссылкой на лог
if ($code -ne 0) {
    & "$root\.venv\Scripts\python.exe" -c "import sys; from shorts_slop.notify import toast; toast('Chat Was Right: прогон упал', 'Код ' + sys.argv[1] + '. Лог: ' + sys.argv[2])" $code $log
}

# Nerfed Chess: два Shorts в день из общей очереди всех выпусков (слоты 17:00 и 22:00 UTC, отложенная публикация;
# шортсы выпуска не раньше выхода его полного ролика).
# Падает обычно из-за истёкшего токена (режим Testing, 7 дней) — тогда уведомление.
"=== chess shorts ===" | Out-File -FilePath $log -Encoding utf8 -Append
& "$root\.venv\Scripts\python.exe" -m chess_slop shorts-upload data/chess --n 3 *>&1 | Out-File -FilePath $log -Encoding utf8 -Append
if ($LASTEXITCODE -ne 0) {
    & "$root\.venv\Scripts\python.exe" -c "from shorts_slop.notify import toast; toast('Nerfed Chess: Shorts не загрузился', 'Скорее всего истёк токен: python -m chess_slop auth')"
}

# логи старше 30 дней не храним
Get-ChildItem $logDir -Filter "auto-*.log" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
    Remove-Item -Force
