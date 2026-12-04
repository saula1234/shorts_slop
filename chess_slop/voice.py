"""Озвучка edge-tts с таймингами слов (для субтитров) + декодирование в numpy."""
from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import time
from pathlib import Path

import edge_tts
import numpy as np

SR = 48_000
VOICE = "en-US-AndrewMultilingualNeural"
RATE = "+6%"


def ffmpeg_bin() -> str:
    from shorts_slop.config import Settings
    return Settings.from_env().ffmpeg or "ffmpeg"


async def _synth(text: str, voice: str, rate: str, mp3: Path) -> list[dict]:
    com = edge_tts.Communicate(text, voice, rate=rate, boundary="WordBoundary")
    words, audio = [], bytearray()
    async for chunk in com.stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
        elif chunk["type"] == "WordBoundary":
            words.append({"text": chunk["text"], "t0": chunk["offset"] / 1e7,
                          "t1": (chunk["offset"] + chunk["duration"]) / 1e7})
    mp3.write_bytes(bytes(audio))
    return words


def decode(path: Path) -> np.ndarray:
    raw = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def tts(text: str, cache: Path, voice: str = VOICE, rate: str = RATE) -> tuple[np.ndarray, list[dict]]:
    """Возвращает (аудио 48 кГц моно, слова с t0/t1 в секундах). Кеширует по тексту+голосу."""
    cache.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(f"{voice}|{rate}|{text}".encode()).hexdigest()[:16]
    mp3, js = cache / f"{key}.mp3", cache / f"{key}.json"
    if not (mp3.exists() and js.exists()):
        for attempt in range(6):
            try:
                words = asyncio.run(_synth(text, voice, rate, mp3))
                if words:
                    break
            except Exception:
                if attempt == 5:
                    raise
            time.sleep(2 + 3 * attempt)  # сервис иногда рвёт соединение / ограничивает частоту
        js.write_text(json.dumps(words, ensure_ascii=False), "utf-8")
    return decode(mp3), json.loads(js.read_text("utf-8"))
