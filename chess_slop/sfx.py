"""Синтез звуков (без сторонних ассетов): стук фигуры, взятие, луч, шах, победа/поражение, фоновый пэд."""
from __future__ import annotations

from functools import lru_cache

import numpy as np

SR = 48_000


def _t(dur: float) -> np.ndarray:
    return np.arange(int(dur * SR)) / SR


def _env(n: int, attack: float, release: float) -> np.ndarray:
    e = np.ones(n, dtype=np.float32)
    a, r = max(1, int(attack * SR)), max(1, int(release * SR))
    e[:a] = np.linspace(0, 1, a)
    e[-r:] *= np.linspace(1, 0, r)
    return e


def _lowpass(x: np.ndarray, alpha: float) -> np.ndarray:
    y = np.empty_like(x)
    acc = 0.0
    for i, v in enumerate(x):  # короткие сигналы — цикл приемлем
        acc += alpha * (v - acc)
        y[i] = acc
    return y


@lru_cache(maxsize=None)
def get(name: str) -> np.ndarray:
    rng = np.random.default_rng(7)
    if name in ("move", "capture"):
        dur = 0.09 if name == "move" else 0.16
        t = _t(dur)
        noise = _lowpass(rng.standard_normal(len(t)).astype(np.float32), 0.25)
        body = np.sin(2 * np.pi * (190 if name == "move" else 140) * t)
        x = (0.6 * noise + 0.7 * body) * np.exp(-t * (55 if name == "move" else 30))
        if name == "capture":
            t2 = _t(dur)
            x += 0.4 * np.sin(2 * np.pi * 95 * t2) * np.exp(-t2 * 22)
        return (x / np.abs(x).max() * (0.55 if name == "move" else 0.8)).astype(np.float32)
    if name == "beam":
        t = _t(1.1)
        f = 220 + 1300 * (t / t[-1]) ** 1.6
        ph = 2 * np.pi * np.cumsum(f) / SR
        wob = 1 + 0.35 * np.sin(2 * np.pi * 11 * t)
        x = (np.sin(ph) + 0.4 * np.sin(2 * ph + 0.5) + 0.25 * np.sign(np.sin(0.5 * ph))) * wob
        x += 0.15 * rng.standard_normal(len(t))
        x *= _env(len(t), 0.05, 0.35)
        return (x / np.abs(x).max() * 0.7).astype(np.float32)
    if name == "check":
        t = _t(0.45)
        x = np.sin(2 * np.pi * 880 * t) + 0.5 * np.sin(2 * np.pi * 1320 * t)
        return (x * np.exp(-t * 9) * 0.35).astype(np.float32)
    if name in ("win", "lose"):
        notes = [523.3, 659.3, 784.0, 1046.5] if name == "win" else [392.0, 370.0, 349.2, 261.6]
        step = 0.13 if name == "win" else 0.28
        out = np.zeros(int((step * len(notes) + 0.9) * SR), dtype=np.float32)
        for i, f0 in enumerate(notes):
            t = _t(0.9 if i == len(notes) - 1 else step * 1.6)
            x = np.sin(2 * np.pi * f0 * t) + 0.3 * np.sin(4 * np.pi * f0 * t) + 0.15 * np.sin(6 * np.pi * f0 * t)
            x *= np.exp(-t * 4)
            s = int(i * step * SR)
            out[s:s + len(x)] += x[: len(out) - s]
        return (out / np.abs(out).max() * 0.5).astype(np.float32)
    if name == "boom":
        t = _t(1.6)
        n = rng.standard_normal(len(t)).astype(np.float32)
        rumble = _lowpass(n, 0.02) * 3.0 + _lowpass(n, 0.12) * 0.6
        thump = np.sin(2 * np.pi * (70 - 30 * t / t[-1]) * t) * np.exp(-t * 5)
        crack = n * np.exp(-t * 40) * 0.8
        x = (rumble * np.exp(-t * 2.2) + 1.4 * thump + crack)
        return (x / np.abs(x).max() * 0.9).astype(np.float32)
    if name == "control":
        # «психическая» волна: два расстроенных тона с вибрато, тон уходит вверх, плюс низкий гул
        t = _t(1.2)
        f = 180 + 520 * (t / t[-1]) ** 1.3
        vib = 1 + 0.03 * np.sin(2 * np.pi * 7 * t)
        ph = 2 * np.pi * np.cumsum(f * vib) / SR
        x = np.sin(ph) + 0.7 * np.sin(ph * 1.012) + 0.35 * np.sin(2 * ph + 1.0)
        x += 0.6 * np.sin(2 * np.pi * 55 * t) * np.exp(-t * 1.5)
        x *= _env(len(t), 0.08, 0.4)
        return (x / np.abs(x).max() * 0.7).astype(np.float32)
    if name == "whoosh":
        t = _t(0.6)
        n = rng.standard_normal(len(t)).astype(np.float32)
        lp = _lowpass(n, 0.08) * 0.6 + _lowpass(n, 0.3) * 0.4
        x = lp * np.sin(np.pi * t / t[-1]) ** 2
        return (x / np.abs(x).max() * 0.35).astype(np.float32)
    raise KeyError(name)


def pad(duration: float) -> np.ndarray:
    """Тихий фоновый пэд: Am – F – C – G по 4 с, мягкие синусы с расстройкой."""
    chords = [(220.0, 261.6, 329.6), (174.6, 220.0, 261.6), (130.8, 164.8, 196.0), (196.0, 246.9, 293.7)]
    step = 4.0
    n = int(duration * SR) + SR
    out = np.zeros(n, dtype=np.float32)
    seg = int((step + 1.5) * SR)
    t = np.arange(seg) / SR
    env = _env(seg, 1.2, 1.8)
    i = 0
    while i * step * SR < n:
        notes = chords[i % len(chords)]
        x = np.zeros(seg, dtype=np.float32)
        for f0 in notes + (notes[0] / 2,):
            for det in (-0.6, 0.6):
                x += np.sin(2 * np.pi * (f0 + det) * t).astype(np.float32)
        x *= env
        s = int(i * step * SR)
        e = min(n, s + seg)
        out[s:e] += x[: e - s]
        i += 1
    return out / np.abs(out).max()
