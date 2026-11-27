"""Тонкая обёртка над ffmpeg."""
from __future__ import annotations

import logging
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np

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


def read_pcm(settings: Settings, path: Path, start: float, dur: float, sr: int = 16000) -> np.ndarray:
    """Кусок звука любого медиафайла как float32 mono через ffmpeg (stdout, без временных файлов)."""
    cmd = [ffmpeg_path(settings), "-hide_banner", "-loglevel", "error", "-nostdin",
           "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(path),
           "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0:
        raise FFmpegError(proc.stderr.decode("utf-8", "replace")[-1500:])
    return np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0


def read_wav_window(wav: Path, start: float, dur: float) -> tuple[np.ndarray, float]:
    """Окно из нашего 16 kHz mono WAV без загрузки всего файла. Возвращает (сэмплы, фактическое начало)."""
    with wave.open(str(wav), "rb") as w:
        sr, n = w.getframerate(), w.getnframes()
        lo = max(0, int(start * sr))
        w.setpos(min(lo, n))
        data = w.readframes(int(dur * sr))
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0, lo / sr


def find_offset(settings: Settings, section: Path, wav: Path, expected: float,
                search: float = 15.0, probe_at: float = 2.0, probe_len: float = 8.0) -> float:
    """Где (в секундах исходника) на самом деле начинается скачанный кусок видео.
    yt-dlp режет без перекодирования — по ключевому кадру/сегменту HLS, т.е. с погрешностью
    до ~10 c. Ищем кусок звука из начала section в полном WAV взаимной корреляцией (FFT)."""
    sr = 16000
    probe = read_pcm(settings, section, probe_at, probe_len, sr)
    ref, ref_start = read_wav_window(wav, expected + probe_at - search, probe_len + 2 * search)
    if len(probe) < sr or len(ref) <= len(probe):
        log.warning("find_offset: мало данных, берём ожидаемое смещение %.2f", expected)
        return expected
    probe = probe - probe.mean()
    nfft = 1 << int(np.ceil(np.log2(len(ref) + len(probe))))
    corr = np.fft.irfft(np.fft.rfft(ref, nfft) * np.conj(np.fft.rfft(probe, nfft)), nfft)[: len(ref) - len(probe) + 1]
    # нормируем на энергию окна ref, чтобы громкие места не «перетягивали» пик
    csum = np.concatenate(([0.0], np.cumsum(ref.astype(np.float64) ** 2)))
    win = np.maximum(csum[len(probe):] - csum[: len(csum) - len(probe)], 0.0)  # энергия каждого окна ref
    energy = np.sqrt(win) * np.sqrt(float((probe * probe).sum())) + 1e-9
    ncc = corr / energy
    k = int(np.argmax(ncc))
    if ncc[k] < 0.3:
        log.warning("find_offset: слабое совпадение (%.2f), берём ожидаемое смещение %.2f", ncc[k], expected)
        return expected
    offset = ref_start + k / sr - probe_at
    log.debug("find_offset: ожидали %.2f, нашли %.2f (ncc=%.2f)", expected, offset, ncc[k])
    return offset


def extract_audio(settings: Settings, video: Path, wav: Path) -> Path:
    """16 kHz mono PCM — формат, который ест whisper и который легко анализировать numpy."""
    if wav.exists() and wav.stat().st_size > 0:
        return wav
    tmp = wav.with_name(wav.stem + ".tmp.wav")
    log.info("Извлекаю аудио -> %s", wav.name)
    run_ffmpeg(settings, ["-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(tmp)])
    tmp.replace(wav)
    return wav
