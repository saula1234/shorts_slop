"""Скачивание исходников через yt-dlp (YouTube, Twitch VOD и всё, что умеет yt-dlp)."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import yt_dlp

from shorts_slop.config import Settings

log = logging.getLogger(__name__)

# Что сохраняем из info-словаря yt-dlp (полный info весит мегабайты из-за списка форматов)
INFO_KEYS = (
    "id", "title", "fulltitle", "channel", "uploader", "channel_id", "duration", "webpage_url",
    "extractor_key", "heatmap", "chapters", "tags", "categories", "description", "upload_date",
    "width", "height", "live_status", "language",
)
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov"}


def _base_opts(settings: Settings) -> dict[str, Any]:
    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noplaylist": True}
    if settings.ffmpeg:
        opts["ffmpeg_location"] = settings.ffmpeg
    return opts


def probe(url: str, settings: Settings) -> dict[str, Any]:
    with yt_dlp.YoutubeDL(_base_opts(settings)) as ydl:
        info = ydl.extract_info(url, download=False)
    return yt_dlp.YoutubeDL.sanitize_info(info)


def video_key(info: dict[str, Any]) -> str:
    return f"{(info.get('extractor_key') or 'web').lower()}_{info['id']}"


def trim_info(info: dict[str, Any]) -> dict[str, Any]:
    return {k: info[k] for k in INFO_KEYS if info.get(k) is not None}


def list_entries_meta(url: str, settings: Settings, limit: int) -> list[dict[str, Any]]:
    """Последние видео канала/плейлиста с длительностью и просмотрами (быстро, без полной загрузки info)."""
    opts = {**_base_opts(settings), "noplaylist": False, "extract_flat": "in_playlist", "playlistend": limit}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    out = []
    for entry in (info.get("entries") or [])[:limit]:
        if not entry:
            continue
        u = entry.get("webpage_url") or entry.get("url")
        if not u or not u.startswith("http"):
            continue
        out.append({"url": u, "title": entry.get("title"), "duration": entry.get("duration"),
                    "view_count": entry.get("view_count"), "live_status": entry.get("live_status")})
    return out


def list_entries(url: str, settings: Settings, limit: int) -> list[str]:
    """Последние видео канала/плейлиста (без скачивания)."""
    return [e["url"] for e in list_entries_meta(url, settings, limit)
            if e.get("live_status") not in ("is_live", "is_upcoming")]


def _find_source(work_dir: Path) -> Path | None:
    for p in sorted(work_dir.glob("source.*")):
        if p.suffix.lower() in VIDEO_EXTS:
            return p
    return None


class _Progress:
    def __init__(self) -> None:
        self.last = 0.0

    def __call__(self, d: dict[str, Any]) -> None:
        if d.get("status") == "downloading" and time.time() - self.last > 10:
            self.last = time.time()
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done = d.get("downloaded_bytes") or 0
            pct = f"{100 * done / total:.0f}%" if total else f"{done / 1e6:.0f} MB"
            log.info("  скачивание: %s", pct)
        elif d.get("status") == "finished":
            log.info("  файл скачан, склеиваю дорожки...")


def download(url: str, work_dir: Path, settings: Settings) -> tuple[Path, dict[str, Any]]:
    """Скачивает видео в work_dir/source.mp4 и сохраняет урезанный info.json. Идемпотентно."""
    work_dir.mkdir(parents=True, exist_ok=True)
    info_path = work_dir / "info.json"
    existing = _find_source(work_dir)
    if existing and info_path.exists():
        return existing, json.loads(info_path.read_text("utf-8"))

    h = settings.max_height
    opts = {
        **_base_opts(settings),
        # avc1 предпочтительнее: быстрее декодируется при рендере
        "format": f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(work_dir / "source.%(ext)s"),
        "concurrent_fragment_downloads": 4,
        "retries": 10,
        "fragment_retries": 10,
        "progress_hooks": [_Progress()],
        "noprogress": True,  # свой _Progress логирует раз в 10 c вместо сотен строк
    }
    log.info("Скачиваю %s", url)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.sanitize_info(ydl.extract_info(url, download=True))

    src = _find_source(work_dir)
    if not src:
        raise RuntimeError(f"yt-dlp не создал файл в {work_dir}")
    meta = trim_info(info)
    info_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    return src, meta


# ---------- режим "sections": сначала только звук, потом только нужные куски видео ----------

AUDIO_EXTS = {".m4a", ".webm", ".opus", ".mp3", ".aac", ".ogg", ".mp4", ".ts"}


def _find_audio(work_dir: Path) -> Path | None:
    for p in sorted(work_dir.glob("audio_src.*")):
        if p.suffix.lower() in AUDIO_EXTS:
            return p
    return None


def download_audio(url: str, work_dir: Path, settings: Settings) -> tuple[Path, dict[str, Any]]:
    """Только аудиодорожка (8 ч стрима ≈ 0.5 ГБ вместо 15+ ГБ видео). Идемпотентно."""
    work_dir.mkdir(parents=True, exist_ok=True)
    info_path = work_dir / "info.json"
    existing = _find_audio(work_dir)
    if existing and info_path.exists():
        return existing, json.loads(info_path.read_text("utf-8"))
    opts = {
        **_base_opts(settings),
        # у Twitch отдельная дорожка audio_only есть не всегда — тогда самый лёгкий видеоформат
        "format": "bestaudio[ext=m4a]/bestaudio/worst",
        "outtmpl": str(work_dir / "audio_src.%(ext)s"),
        "concurrent_fragment_downloads": 4,
        "retries": 10,
        "fragment_retries": 10,
        "progress_hooks": [_Progress()],
        "noprogress": True,
    }
    log.info("Скачиваю только звук: %s", url)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.sanitize_info(ydl.extract_info(url, download=True))
    src = _find_audio(work_dir)
    if not src:
        raise RuntimeError(f"yt-dlp не создал аудиофайл в {work_dir}")
    meta = trim_info(info)
    info_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    return src, meta


def download_section(url: str, start: float, end: float, out_dir: Path, settings: Settings) -> Path:
    """Кусок видео [start, end] без скачивания всего стрима. Начало режется по ключевому кадру
    (быстро, без перекодирования), поэтому точное смещение потом меряется по звуку (media.find_offset)."""
    from yt_dlp.utils import download_range_func

    out_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(out_dir.glob("section*")):
        if p.suffix.lower() in VIDEO_EXTS:
            return p
    h = settings.max_height
    opts = {
        **_base_opts(settings),
        "format": f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "section.%(ext)s"),
        "download_ranges": download_range_func(None, [(start, end)]),
        "retries": 10,
        "fragment_retries": 10,
        "noprogress": True,
    }
    # googlevideo/Twitch иногда отвечают 403 на прямые ссылки (протухли, антиспам) — это лечится
    # повтором со свежими ссылками: каждый заход заново извлекает info и форматы.
    delays = (0, 10, 30, 90)
    last_err: Exception | None = None
    for attempt, delay in enumerate(delays, 1):
        if delay:
            log.warning("  кусок видео: попытка %d/%d через %d c (%s)", attempt, len(delays), delay,
                        str(last_err).splitlines()[0][:120] if last_err else "")
            time.sleep(delay)
        for junk in out_dir.glob("section*"):
            junk.unlink(missing_ok=True)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([url])
        except yt_dlp.utils.DownloadError as e:
            last_err = e
            continue
        for p in sorted(out_dir.glob("section*")):
            if p.suffix.lower() in VIDEO_EXTS:
                return p
        last_err = RuntimeError(f"yt-dlp не создал кусок видео в {out_dir}")
    raise RuntimeError(f"кусок видео не скачался за {len(delays)} попыток: {last_err}")
