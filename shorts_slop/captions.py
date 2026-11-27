"""Звуковые события из автосубтитров YouTube: [screaming], [laughter], [applause]...

Текст субтитров нам не нужен (мат вырезан, пунктуация хуже whisper) — берём только пометки
звуковых событий: это бесплатный и точный сигнал эмоций, которого нет в транскрипте whisper.
Есть только у YouTube-видео (у Twitch VOD автосубтитров нет).
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import yt_dlp

from shorts_slop.config import Settings

log = logging.getLogger(__name__)

# нормализация пометок YouTube (en/ru) -> наши метки; музыку не берём — она на стримах фоном везде
EVENT_MAP = {
    "screaming": "SCREAMING", "screams": "SCREAMING", "scream": "SCREAMING",
    "yelling": "SCREAMING", "shouting": "SCREAMING", "крик": "SCREAMING", "крики": "SCREAMING",
    "laughter": "LAUGHTER", "laughs": "LAUGHTER", "laughing": "LAUGHTER", "laugh": "LAUGHTER",
    "смех": "LAUGHTER", "смеется": "LAUGHTER", "смеётся": "LAUGHTER",
    "applause": "APPLAUSE", "аплодисменты": "APPLAUSE",
    "cheering": "CHEERING", "cheers": "CHEERING", "крики радости": "CHEERING",
    "gasps": "GASP", "gasp": "GASP",
}
TAG_RE = re.compile(r"\[([^\]]+)\]")


def parse_json3(data: dict) -> list[tuple[float, str]]:
    events: list[tuple[float, str]] = []
    for ev in data.get("events") or []:
        base = (ev.get("tStartMs") or 0) / 1000
        for seg in ev.get("segs") or []:
            text = seg.get("utf8") or ""
            t = base + (seg.get("tOffsetMs") or 0) / 1000
            for raw in TAG_RE.findall(text):
                tag = EVENT_MAP.get(raw.strip().lower())
                if tag:
                    events.append((round(t, 2), tag))
    events.sort()
    return events


def fetch_sound_events(url: str, work_dir: Path, settings: Settings) -> list[tuple[float, str]]:
    """Кешируется в sound_events.json. Любая ошибка — пустой список (это доп. сигнал, не обязательный)."""
    cache = work_dir / "sound_events.json"
    if cache.exists():
        return [(float(t), str(tag)) for t, tag in json.loads(cache.read_text("utf-8"))]
    events: list[tuple[float, str]] = []
    try:
        opts = {"quiet": True, "no_warnings": True, "noplaylist": True, "skip_download": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            auto = info.get("automatic_captions") or {}
            # "<lang>-orig" — распознавание на языке оригинала (остальные — машинный перевод)
            lang = next((k for k in auto if k.endswith("-orig")), None)
            if lang is None and info.get("language") in auto:
                lang = info["language"]
            fmt = next((f for f in auto.get(lang) or [] if f.get("ext") == "json3"), None)
            if fmt:
                events = parse_json3(json.loads(ydl.urlopen(fmt["url"]).read().decode("utf-8")))
                counts = {}
                for _, tag in events:
                    counts[tag] = counts.get(tag, 0) + 1
                log.info("Звуковые события из автосубтитров YouTube (%s): %s", lang, counts or "нет")
            else:
                log.info("Автосубтитров YouTube нет — звуковых событий не будет")
    except Exception as e:
        log.warning("Не удалось получить автосубтитры YouTube: %s", e)
        return events  # не кешируем ошибку — попробуем в следующий раз
    cache.write_text(json.dumps(events, ensure_ascii=False), "utf-8")
    return events
