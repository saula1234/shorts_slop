"""Транскрипция faster-whisper с таймкодами слов. Результат кешируется в transcript.json."""
from __future__ import annotations

import json
import logging
import os
import site
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np

from shorts_slop.config import Settings

log = logging.getLogger(__name__)


def _add_cuda_dll_paths() -> None:
    """На Windows ctranslate2 ищет cuBLAS/cuDNN в PATH. Если они стоят pip-пакетами
    (pip install -e .[cuda]) — добавляем их bin-папки в PATH."""
    if os.name != "nt":
        return
    roots = [*site.getsitepackages(), site.getusersitepackages()]
    for root in roots:
        for lib in ("cublas", "cudnn", "cuda_nvrtc"):
            bin_dir = Path(root) / "nvidia" / lib / "bin"
            if bin_dir.is_dir():
                os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
                try:
                    os.add_dll_directory(str(bin_dir))
                except OSError:
                    pass


def _resolve_device(settings: Settings) -> tuple[str, str]:
    device, compute = settings.whisper_device, settings.whisper_compute_type
    if device == "auto":
        import ctranslate2

        device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    if compute == "auto":
        compute = "float16" if device == "cuda" else "int8"
    return device, compute


def load_wav_16k(path: Path) -> np.ndarray:
    """Читаем наш 16 kHz mono WAV сами, блоками в заранее выделенный массив.
    Путь в faster-whisper не передаём: его decode_audio ломается на свежих PyAV
    (`open() got an unexpected keyword argument 'metadata_errors'`), а заодно
    экономим память — 8 ч аудио = ~1.8 ГБ float32 без промежуточных копий."""
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise ValueError(f"{path}: ожидается 16 kHz mono 16-bit PCM")
        n = w.getnframes()
        out = np.empty(n, dtype=np.float32)
        pos, block = 0, 16000 * 60
        while pos < n:
            chunk = np.frombuffer(w.readframes(block), dtype=np.int16)
            if not len(chunk):
                break
            out[pos:pos + len(chunk)] = chunk / 32768.0
            pos += len(chunk)
    return out[:pos]


def _params(settings: Settings) -> dict[str, Any]:
    return {"model": settings.whisper_model, "batch_size": settings.whisper_batch_size,
            "language": settings.whisper_language or None}


def transcribe(audio_path: Path, out_path: Path, settings: Settings) -> dict[str, Any]:
    if out_path.exists():
        cached = json.loads(out_path.read_text("utf-8"))
        if cached.get("params") == _params(settings):
            return cached
        log.info("Параметры whisper изменились (%s -> %s) — транскрибирую заново",
                 cached.get("params"), _params(settings))

    _add_cuda_dll_paths()
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    device, compute = _resolve_device(settings)
    log.info("Транскрибирую (%s, %s/%s)...", settings.whisper_model, device, compute)
    model = WhisperModel(settings.whisper_model, device=device, compute_type=compute)

    audio = load_wav_16k(audio_path)
    common = dict(word_timestamps=True, vad_filter=True, beam_size=5,
                  language=settings.whisper_language or None)
    if settings.whisper_batch_size > 1:
        segments, info = BatchedInferencePipeline(model=model).transcribe(
            audio, batch_size=settings.whisper_batch_size, **common
        )
    else:
        segments, info = model.transcribe(audio, condition_on_previous_text=False, **common)

    result: dict[str, Any] = {"language": info.language, "duration": info.duration,
                              "params": _params(settings), "segments": []}
    last_log = time.time()
    for seg in segments:
        words = [
            {"start": round(w.start, 2), "end": round(w.end, 2), "word": w.word.strip(), "p": round(w.probability, 3)}
            for w in (seg.words or [])
            if w.word.strip()
        ]
        result["segments"].append(
            {"start": round(seg.start, 2), "end": round(seg.end, 2), "text": seg.text.strip(), "words": words}
        )
        if time.time() - last_log > 15:
            last_log = time.time()
            log.info("  транскрипция: %.0f%%", 100 * seg.end / max(info.duration, 1))

    result["segments"].sort(key=lambda s: s["start"])
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False), "utf-8")
    tmp.replace(out_path)
    log.info("Транскрипция готова: язык=%s, сегментов=%d", info.language, len(result["segments"]))
    return result
