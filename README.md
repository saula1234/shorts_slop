# shorts_slop

Нарезает длинные стримы и подкасты в YouTube Shorts: находит удачные моменты, монтирует вертикальное видео с субтитрами, придумывает название и теги, загружает на канал.

## Как работает

```
URL (YouTube / Twitch VOD / всё, что умеет yt-dlp)
  │
  ├─ download.py     yt-dlp → source.mp4 + info.json (вкл. YouTube heatmap «Most replayed»)
  ├─ media.py        ffmpeg → audio.wav (16 kHz mono)
  ├─ transcribe.py   faster-whisper (GPU) → transcript.json с таймкодами каждого слова
  ├─ signals.py      всплески громкости (крик/смех/хайп) + heatmap → метки [LOUD]/[REPLAYED]
  ├─ highlights.py   транскрипт кусками по 15 мин → DeepSeek → кандидаты
  │                  → подгонка границ к фразам (20–59 c) → скор = LLM + звук + heatmap
  │                  → отсев пересечений → топ-N
  ├─ subtitles.py    ASS-субтитры по 1–3 слова, активное слово подсвечено
  ├─ render.py       ffmpeg → 1080x1920: видео на размытом фоне (или кроп), loudnorm -14 LUFS
  ├─ metadata.py     DeepSeek → title / description / tags / hashtags (+ ссылка на источник)
  └─ uploader.py     YouTube Data API v3, resumable upload, отложенная публикация
```

Каждый шаг кешируется в `data/videos/<id>/`: если процесс упал, повторный запуск продолжит с того же места. Состояние (какие видео и клипы обработаны и загружены) хранится в `data/state.db` (SQLite).

**Почему транскрипт, а не «анализ видео».** DeepSeek не принимает видео на вход, а для стримов и подкастов почти вся ценность в речи и реакциях. Невербальные сигналы закрываем дёшево: громкостью звука и heatmap'ом зрителей. Анализ кадров через vision-модель можно добавить следующим шагом.

## Установка (Windows)

```powershell
winget install Gyan.FFmpeg          # затем перезапустить терминал
python -m venv .venv
.\.venv\Scripts\activate
pip install -e ".[dev,cuda]"        # cuda = cuBLAS/cuDNN для whisper на GPU (~1 ГБ)
copy .env.example .env              # вписать DEEPSEEK_API_KEY
```

Без `[cuda]` транскрипция упадёт на GPU с ошибкой про `cudnn*.dll` / `cublas*.dll`. В этом случае поставьте extra или задайте `WHISPER_DEVICE=cpu` (будет медленно: часы на длинный стрим).

## Использование

```powershell
shorts find  "https://www.youtube.com/watch?v=..."         # только найти моменты, вывести таблицу
shorts process "https://www.youtube.com/watch?v=..." -n 3  # найти + отрендерить 3 шортса
shorts list                                                # что есть в базе
shorts auth                                                # один раз: OAuth в YouTube
shorts upload                                              # загрузить отрендеренные
shorts watch --once --upload                               # пройти по sources.yaml, обработать новое, загрузить
shorts auto [--dry-run]                                    # полный автомат: популярные свежие видео → клипы → загрузка
shorts stats [--sort views|date|likes]                     # просмотры/лайки/статус роликов + сводка по стримерам
```

Ежедневный автозапуск: `powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1` (Планировщик задач,
старт после 10 мин простоя, пониженный приоритет, yt-dlp обновляется перед каждым прогоном, лог в `data\logs\`).

Готовые клипы лежат в `data/videos/<id>/clips/<NNNNN>/short.mp4`, рядом `meta.json` с названием и тегами. Начинайте с `find` и `process` без загрузки: посмотрите глазами, что выбирает модель, и подкрутите `MIN_LLM_SCORE`, промпт в [highlights.py](shorts_slop/highlights.py) и `LAYOUT`.

Для автоматического режима: `sources.example.yaml` → `sources.yaml`, затем `shorts watch --once --upload` в Планировщике задач Windows раз в несколько часов.

## Настройка YouTube API (важно)

1. [Google Cloud Console](https://console.cloud.google.com/): создать проект и включить **YouTube Data API v3**.
2. OAuth consent screen: External, добавить свой аккаунт в Test users.
3. Credentials → OAuth client ID → **Desktop app** → скачать JSON в `client_secret.json`.
4. `shorts auth`.

Подводные камни:

- **Видео из непроверенного API-проекта блокируются как private.** Проект нужно провести через [YouTube API Services audit](https://support.google.com/youtube/contact/yt_api_form). Пока аудита нет, видео можно загружать для проверки пайплайна, но публичными они не станут.
- **Квота**: 10 000 единиц в день, одна загрузка стоит около 1600, то есть примерно 6 шортсов в день на проект. Отсюда `UPLOADS_PER_RUN=6`. Увеличение квоты запрашивается через ту же форму.
- **Токен в режиме Testing живёт 7 дней.** Чтобы не перелогиниваться, переведите consent screen в «In production»: для себя достаточно и непроверенного приложения.
- `PUBLISH_INTERVAL_HOURS=3` загружает пачкой, а публикует по расписанию, раз в 3 часа (через `publishAt`).

## Что дальше (roadmap)

- **Чат Twitch как сигнал**: всплески сообщений и эмоутов (`KEKW`, `OMEGALUL`) точнее громкости показывают, где был момент.
- **Twitch Clips API**: топ клипов канала по просмотрам. Зрители уже разметили лучшие моменты, `vod_offset` указывает место в VOD.
- **Умный кадр**: детекция лица (mediapipe) и раскладка «вебка сверху, геймплей снизу», это классика стрим-шортсов.
- **Обратная связь**: YouTube Analytics API (удержание, просмотры) → какие категории и хуки заходят → подстройка промпта и весов.
- Несколько каналов и токенов, очередь задач, веб-панель для модерации перед публикацией.

## Авторские права и монетизация

Это отдельная большая тема, к ней вернёмся. Главный риск не Content ID на отдельных роликах, а политика YPP о **reused content**: канал из чистых нарезок чужого контента обычно не пускают в монетизацию. Рабочие направления: стримеры, которые официально разрешают клипать (у многих есть программы для клиперов, иногда с оплатой), собственная добавленная ценность (монтаж, комментарий, контекст) и всегда указание источника (уже есть в описании).
