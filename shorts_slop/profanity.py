"""Цензура мата для Shorts: маска в субтитрах + заглушение слова в звуке.

Зачем: YouTube ставит возрастное ограничение (18+) на ролики с явным матом/оскорблениями —
такие Shorts почти не попадают в ленту. Первый же наш клип ("YOU FUCKING LIARS" крупно на экране)
получил 18+. Лёгкие слова (damn, hell, ass, crap) не трогаем — с ними ограничений не ставят.
"""
from __future__ import annotations

import re

# корни сильного мата и оскорблений (en). Слово считается матом, если начинается с корня
# или содержит его (motherfucker, bullshit). Порядок неважен.
_ROOTS = (
    "fuck", "fck", "fuk", "shit", "bitch", "cunt", "pussy", "dick", "cock", "whore", "slut",
    "nigga", "nigger", "faggot", "fag", "retard", "bastard", "motherf",
)
# короткие корни, которые матчим только целым словом (иначе "fag" ловит "fagin", "dick" — "dickens")
_EXACT = {"fag", "fags", "dick", "dicks", "cock", "cocks"}
_WORD_RE = re.compile(r"[a-z]+")


def _core(word: str) -> str:
    return "".join(_WORD_RE.findall(word.lower()))


def is_profane(word: str) -> bool:
    core = _core(word)
    if not core:
        return False
    if core in _EXACT:
        return True
    return any(root in core for root in _ROOTS if root not in _EXACT)


def mask(word: str) -> str:
    """'fucking,' -> 'f******,' : первая буква и пунктуация остаются, остальное — звёздочки."""
    out, first = [], True
    for ch in word:
        if ch.isalpha():
            out.append(ch if first else "*")
            first = False
        else:
            out.append(ch)
    return "".join(out)


def mute_intervals(words: list[dict], clip_start: float, pad: float = 0.04) -> list[tuple[float, float]]:
    """Интервалы (от начала клипа) матерных слов для заглушения звука; соседние сливаются."""
    spans: list[tuple[float, float]] = []
    for w in words:
        if not is_profane(w["word"]):
            continue
        s, e = max(0.0, w["start"] - clip_start - pad), max(0.0, w["end"] - clip_start + pad)
        if spans and s <= spans[-1][1] + 0.05:
            spans[-1] = (spans[-1][0], max(spans[-1][1], e))
        else:
            spans.append((s, e))
    return spans
