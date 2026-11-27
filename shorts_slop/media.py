"""Тонкая обёртка над ffmpeg."""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

from shorts_slop.config import Settings

log = logging.getLogger(__name__)


class FFmpegError(RuntimeError):
    pass


def ffmpeg_path(settings: Settings) -> str:
    path = settings.ffmpeg or shutil.which("ffmpeg")
    if not path:
        raise FFmpegError(
            "ffmpeg не найден. Установите: `winget install Gyan.FFmpeg` "
            "(и перезапустите терминал) или укажите FFMPEG_PATH в .env"
        )
    return path


def run_ffmpeg(settings: Settings, args: list[str], cwd: Path | None = None) -> None:
    cmd = [ffmpeg_path(settings), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args]
    log.debug("ffmpeg %s", " ".join(args))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise FFmpegError(f"ffmpeg exited with {proc.returncode}:\n{proc.stderr[-3000:]}")


def extract_audio(settings: Settings, video: Path, wav: Path) -> Path:
    """16 kHz mono PCM — формат, который ест whisper и который легко анализировать numpy."""
    if wav.exists() and wav.stat().st_size > 0:
        return wav
    tmp = wav.with_name(wav.stem + ".tmp.wav")
    log.info("Извлекаю аудио -> %s", wav.name)
    run_ffmpeg(settings, ["-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(tmp)])
    tmp.replace(wav)
    return wav
