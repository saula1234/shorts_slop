from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _get(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return value.strip() if value not in (None, "") else default


def _int(name: str, default: int) -> int:
    return int(_get(name, str(default)))


def _float(name: str, default: float) -> float:
    return float(_get(name, str(default)))


def _bool(name: str, default: bool) -> bool:
    return _get(name, str(default)).lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    data_dir: Path
    ffmpeg: str

    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    llm_workers: int
    llm_think_scan: bool
    llm_price_in: float
    llm_price_in_cached: float
    llm_price_out: float

    whisper_model: str
    whisper_device: str
    whisper_compute_type: str
    whisper_language: str
    whisper_batch_size: int

    max_height: int
    min_source_duration: int
    keep_source: bool
    download_mode: str
    section_pad: float
    max_source_hours: float
    auto_max_age_days: float
    auto_videos_per_run: int
    auto_paused: bool
    channel_start_date: str

    clips_per_video: int
    clip_min_sec: float
    clip_max_sec: float
    min_llm_score: float
    chunk_minutes: float

    layout: str
    fg_zoom: float
    facecam_ratio: float
    facecam_zoom: float
    video_encoder: str
    subtitle_font: str
    subtitle_size: int
    subtitle_margin_v: int
    subtitle_uppercase: bool
    subtitle_highlight: str
    censor_profanity: bool

    output_language: str

    youtube_client_secrets: Path
    youtube_token: Path
    youtube_privacy: str
    youtube_category_id: str
    publish_interval_hours: float
    uploads_per_run: int

    @property
    def db_path(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def videos_dir(self) -> Path:
        return self.data_dir / "videos"

    @classmethod
    def from_env(cls) -> "Settings":
        ffmpeg = _get("FFMPEG_PATH")
        if ffmpeg:
            # yt-dlp проверяет ffmpeg для частичного скачивания (download_ranges) через PATH,
            # игнорируя ffmpeg_location — добавляем папку с ffmpeg в PATH этого процесса
            ff_dir = str(Path(ffmpeg).parent if Path(ffmpeg).suffix else Path(ffmpeg))
            if ff_dir not in os.environ.get("PATH", "").split(os.pathsep):
                os.environ["PATH"] = ff_dir + os.pathsep + os.environ.get("PATH", "")
        return cls(
            data_dir=Path(_get("DATA_DIR", "data")).resolve(),
            ffmpeg=_get("FFMPEG_PATH"),
            deepseek_api_key=_get("DEEPSEEK_API_KEY"),
            deepseek_base_url=_get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            deepseek_model=_get("DEEPSEEK_MODEL", "deepseek-flash"),
            llm_workers=_int("LLM_WORKERS", 4),
            llm_think_scan=_bool("LLM_THINK_SCAN", False),
            # USD за 1M токенов, дневной (peak) тариф deepseek-flash на 2026-11
            llm_price_in=_float("LLM_PRICE_IN", 0.30),
            llm_price_in_cached=_float("LLM_PRICE_IN_CACHED", 0.006),
            llm_price_out=_float("LLM_PRICE_OUT", 1.20),
            whisper_model=_get("WHISPER_MODEL", "large-v3-turbo"),
            whisper_device=_get("WHISPER_DEVICE", "auto"),
            whisper_compute_type=_get("WHISPER_COMPUTE_TYPE", "auto"),
            whisper_language=_get("WHISPER_LANGUAGE"),
            # 1 = последовательный режим: на реальном стриме +8% слов (тихие реплики игры, повторы в крике)
            # ценой ~2x времени (75 мин аудио ≈ 1.5 мин на RTX 3060 Laptop). >1 = батчевый, быстрее.
            whisper_batch_size=_int("WHISPER_BATCH_SIZE", 1),
            max_height=_int("MAX_HEIGHT", 1080),
            min_source_duration=_int("MIN_SOURCE_DURATION", 300),
            keep_source=_bool("KEEP_SOURCE", True),
            # sections: качаем только звук, а видео — кусками под найденные клипы (8 ч стрима: ~0.5 ГБ вместо 15+)
            download_mode=_get("DOWNLOAD_MODE", "sections"),
            section_pad=_float("SECTION_PAD", 12),
            max_source_hours=_float("MAX_SOURCE_HOURS", 16),
            auto_max_age_days=_float("AUTO_MAX_AGE_DAYS", 14),
            auto_videos_per_run=_int("AUTO_VIDEOS_PER_RUN", 2),
            auto_paused=_bool("AUTO_PAUSED", False),
            # разгон нового канала: 1 ролик/день первую неделю, 2 — вторую, дальше UPLOADS_PER_RUN.
            # Пусто — без разгона. Формат YYYY-MM-DD.
            channel_start_date=_get("CHANNEL_START_DATE"),
            clips_per_video=_int("CLIPS_PER_VIDEO", 5),
            clip_min_sec=_float("CLIP_MIN_SEC", 15),
            clip_max_sec=_float("CLIP_MAX_SEC", 45),
            min_llm_score=_float("MIN_LLM_SCORE", 7),
            chunk_minutes=_float("CHUNK_MINUTES", 15),
            layout=_get("LAYOUT", "auto"),
            fg_zoom=_float("FG_ZOOM", 1.25),
            facecam_ratio=_float("FACECAM_RATIO", 0.4),
            facecam_zoom=_float("FACECAM_ZOOM", 3.2),
            video_encoder=_get("VIDEO_ENCODER", "libx264"),
            subtitle_font=_get("SUBTITLE_FONT", "Arial"),
            subtitle_size=_int("SUBTITLE_SIZE", 72),
            subtitle_margin_v=_int("SUBTITLE_MARGIN_V", 440),
            subtitle_uppercase=_bool("SUBTITLE_UPPERCASE", True),
            subtitle_highlight=_get("SUBTITLE_HIGHLIGHT", "FFE400"),
            # маска мата в субтитрах + заглушение в звуке (иначе YouTube ставит 18+ и ролик не идёт в ленту)
            censor_profanity=_bool("CENSOR_PROFANITY", True),
            output_language=_get("OUTPUT_LANGUAGE", "auto"),
            youtube_client_secrets=Path(_get("YOUTUBE_CLIENT_SECRETS", "client_secret.json")),
            youtube_token=Path(_get("YOUTUBE_TOKEN", "token.json")),
            youtube_privacy=_get("YOUTUBE_PRIVACY", "private"),
            youtube_category_id=_get("YOUTUBE_CATEGORY_ID", "20"),
            publish_interval_hours=_float("PUBLISH_INTERVAL_HOURS", 0),
            uploads_per_run=_int("UPLOADS_PER_RUN", 6),
        )
