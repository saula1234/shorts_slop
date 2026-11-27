"""Невербальные сигналы «тут что-то происходит»: всплески громкости и YouTube heatmap (Most replayed)."""
from __future__ import annotations

import bisect
import math
import wave
from pathlib import Path
from typing import Any

import numpy as np


def loudness_per_second(wav_path: Path) -> np.ndarray:
    """Громкость (dB) для каждой секунды: максимум RMS по 100-мс окнам — так ловятся короткие крики/смех."""
    out: list[float] = []
    with wave.open(str(wav_path), "rb") as w:
        sr, ch = w.getframerate(), w.getnchannels()
        if w.getsampwidth() != 2:
            raise ValueError("ожидается 16-bit PCM")
        sub = max(1, sr // 10)
        while True:
            frames = w.readframes(sr)
            if not frames:
                break
            x = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            if ch > 1:
                x = x.reshape(-1, ch).mean(axis=1)
            n = (len(x) // sub) * sub
            if n == 0:
                rms = float(np.sqrt(np.mean(x * x) + 1e-12))
            else:
                rms = float(np.sqrt(np.mean(x[:n].reshape(-1, sub) ** 2, axis=1) + 1e-12).max())
            out.append(20 * math.log10(max(rms, 1e-6)))
    return np.asarray(out, dtype=np.float32)


def robust_z(x: np.ndarray) -> np.ndarray:
    med = float(np.median(x))
    mad = float(np.median(np.abs(x - med))) * 1.4826 + 1e-6
    return (x - med) / mad


def smooth(x: np.ndarray, k: int = 3) -> np.ndarray:
    if len(x) < k:
        return x
    return np.convolve(x, np.ones(k) / k, mode="same")


class Signals:
    def __init__(self, loud_z: np.ndarray, heat: np.ndarray | None,
                 events: list[tuple[float, str]] | None = None):
        self.loud_z = loud_z
        self.heat = heat
        self.events = sorted(events or [])
        self._event_times = [t for t, _ in self.events]
        self._sorted_z = np.sort(loud_z) if len(loud_z) else loud_z
        # «громко» = топ-3% секунд ЭТОГО видео. Абсолютный порог (раньше z>=2) не работал:
        # звук стримов сильно компрессирован, на реальном стриме max z был 1.64 → ноль меток.
        # Пол 0.5 — чтобы на совсем ровном звуке не размечать шум.
        self.loud_threshold = max(0.5, float(np.percentile(loud_z, 97))) if len(loud_z) else 0.5

    @classmethod
    def build(cls, wav_path: Path, heatmap: list[dict[str, Any]] | None, duration: float | None,
              events: list[tuple[float, str]] | None = None) -> "Signals":
        loud = loudness_per_second(wav_path)
        loud_z = smooth(robust_z(loud), 3) if len(loud) else loud
        heat = None
        if heatmap:
            n = int(math.ceil(duration or len(loud) or 1))
            heat = np.zeros(n, dtype=np.float32)
            for h in heatmap:
                s = max(0, int(h.get("start_time", 0)))
                e = min(n, max(s + 1, int(math.ceil(h.get("end_time", s + 1)))))
                heat[s:e] = np.maximum(heat[s:e], float(h.get("value", 0)))
        return cls(loud_z, heat, events)

    def events_in(self, start: float, end: float) -> list[str]:
        """Звуковые события (SCREAMING, LAUGHTER...) в окне, без повторов, в порядке появления."""
        i = bisect.bisect_left(self._event_times, start)
        j = bisect.bisect_left(self._event_times, end)
        return list(dict.fromkeys(tag for _, tag in self.events[i:j]))

    def event_counts(self, start: float, end: float) -> dict[str, int]:
        i = bisect.bisect_left(self._event_times, start)
        j = bisect.bisect_left(self._event_times, end)
        counts: dict[str, int] = {}
        for _, tag in self.events[i:j]:
            counts[tag] = counts.get(tag, 0) + 1
        return counts

    @staticmethod
    def _slice(arr: np.ndarray, start: float, end: float) -> np.ndarray:
        s = max(0, int(start))
        e = min(len(arr), max(s + 1, int(math.ceil(end))))
        return arr[s:e]

    def audio_score(self, start: float, end: float) -> float:
        """0..1: перцентиль «пиковой» громкости окна среди всех секунд видео
        (0.9 = громче 90% стрима). Относительная шкала — не зависит от компрессии звука."""
        z = self._slice(self.loud_z, start, end)
        if not len(z):
            return 0.0
        p90 = float(np.percentile(z, 90))
        return float(np.searchsorted(self._sorted_z, p90, side="right")) / len(self._sorted_z)

    def heat_score(self, start: float, end: float) -> float | None:
        """0..1: средняя «пересматриваемость» окна (None, если heatmap нет)."""
        if self.heat is None:
            return None
        v = self._slice(self.heat, start, end)
        return float(v.mean()) if len(v) else 0.0

    def marks(self, start: float, end: float) -> list[str]:
        """Метки для строки транскрипта, которые видит LLM."""
        out = self.events_in(start, end)
        z = self._slice(self.loud_z, start, end)
        if len(z) and float(z.max()) >= self.loud_threshold:
            out.append("LOUD")
        if self.heat is not None:
            v = self._slice(self.heat, start, end)
            if len(v) and float(v.max()) >= 0.7:
                out.append("REPLAYED")
        return out
