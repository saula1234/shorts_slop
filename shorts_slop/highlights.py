"""Поиск удачных моментов.

1. Транскрипт режется на «строки» по ~предложению (по таймкодам слов).
2. Строки группируются в куски по CHUNK_MINUTES, каждый кусок уходит в LLM
   с метками [LOUD]/[REPLAYED] от сигналов.
3. LLM возвращает кандидатов (start/end по таймкодам строк, оценка, хук).
4. Границы подгоняются к началу/концу фраз и под лимиты длительности.
5. Итоговый скор = LLM + громкость + heatmap; пересекающиеся клипы отсеиваются.
"""
from __future__ import annotations

import bisect
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from typing import Any, Iterator

from shorts_slop.config import Settings
from shorts_slop.llm import LLM
from shorts_slop.signals import Signals

log = logging.getLogger(__name__)

SENT_END = (".", "!", "?", "…")
PAD_START, PAD_END = 0.25, 0.35
# сколько кандидатов максимум отдаём в сравнительное ранжирование. На 7-часовом эфире 40 кандидатов
# с рассуждениями не влезали в ответ (обрезка → 3 повтора → лишние деньги); 25 хватает с запасом
MAX_RANK_POOL = 25
RANK_MAX_TOKENS = 24000

SYSTEM_PROMPT = """You are a senior short-form video editor running a top YouTube Shorts clip channel.
You receive a timestamped transcript fragment of a long livestream or podcast and pick moments
that will work as standalone vertical Shorts.

A great Short:
- opens with a hook in the first 1-2 seconds: a bold statement, a question, a sudden reaction, conflict. No slow intros.
- is self-contained: a viewer with zero context understands what is going on.
- has a payoff: punchline, twist, epic fail or win, heated argument, shocking fact, hot take, genuine emotion.
- is SHORT: {min_sec:.0f}-{max_sec:.0f} seconds, ideally {ideal_lo:.0f}-{ideal_hi:.0f}. Start as close to the hook as
  possible (cut the setup and warm-up talk) and end right after the payoff. Tighter clips get watched to the end.

Hints: lines tagged [SCREAMING], [LAUGHTER], [CHEERING], [APPLAUSE], [GASP] are sound events detected by
YouTube's captioning (real screaming/laughter in the audio). [LOUD] = one of the loudest moments of the stream.
[REPLAYED] = re-watched by many viewers. These are strong signals, but the actual content matters most.
The transcript is auto-generated, has no speaker labels and may contain recognition errors.

Avoid: sponsor reads/ads, reading donations routinely, waiting/loading screens, dead air, setup talk,
moments that need earlier context, things that are only funny visually with no sign of it in the text.
Also avoid moments whose payoff depends on slurs, sexual content or graphic violence: YouTube age-restricts
those and age-restricted Shorts get almost no reach. Strong swear words will be bleeped in the final clip,
so pick moments that still work with the swearing muted.

Be picky: return 0 to {per_chunk} clips for this fragment — only ones you would actually post.
Score honestly from 1 to 10 (10 = likely viral, 7 = solid, below 6 = don't post).

Timestamps: "start" = timestamp of the FIRST line of the clip, "end" = timestamp of the LAST line
to include (that line will be included fully). Use timestamps exactly as they appear in the transcript.

Respond with json only, in this format:
{{"clips": [{{"start": "HH:MM:SS", "end": "HH:MM:SS", "score": 8,
  "category": "funny|rage|fail|win|story|insight|hot_take|wholesome|drama|skill",
  "hook": "first sentence the viewer hears",
  "reason": "why it works, one sentence",
  "title_idea": "short catchy title in {lang_name}"}}]}}"""


@dataclass
class Candidate:
    start: float
    end: float
    llm_score: float
    category: str = ""
    hook: str = ""
    reason: str = ""
    title_idea: str = ""
    audio: float = 0.0
    heat: float | None = None
    rank: float | None = None      # 0..100 из сравнительного ранжирования всех кандидатов
    post: bool = True              # ранжировщик может забраковать клип целиком
    verdict: str = ""
    score: float = 0.0

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------- время ----------

def fmt_ts(sec: float) -> str:
    s = max(0, int(sec))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def parse_ts(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    value = value.strip().strip("[]")
    try:
        parts = [float(p) for p in value.split(":")]
    except ValueError:
        return None
    if not parts or len(parts) > 3:
        return None
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec


# ---------- строки транскрипта ----------

def _mk_line(words: list[dict]) -> dict:
    return {"start": words[0]["start"], "end": words[-1]["end"],
            "text": " ".join(w["word"] for w in words), "words": words}


def build_lines(transcript: dict, max_line_sec: float = 10.0, gap_sec: float = 1.0) -> list[dict]:
    """Режет сегменты whisper на короткие строки ~ по предложениям — так у LLM
    и у подгонки границ точность лучше, чем у длинных сегментов батчевого whisper."""
    lines: list[dict] = []
    for seg in transcript.get("segments", []):
        words = seg.get("words") or []
        if not words:
            if seg.get("text", "").strip():
                lines.append({"start": seg["start"], "end": seg["end"], "text": seg["text"].strip(), "words": []})
            continue
        cur: list[dict] = []
        for w in words:
            if cur and (w["start"] - cur[-1]["end"] > gap_sec or w["end"] - cur[0]["start"] > max_line_sec):
                lines.append(_mk_line(cur))
                cur = []
            cur.append(w)
            if w["word"].rstrip("\"'»)").endswith(SENT_END) and cur[-1]["end"] - cur[0]["start"] >= 1.5:
                lines.append(_mk_line(cur))
                cur = []
        if cur:
            lines.append(_mk_line(cur))
    lines.sort(key=lambda l: l["start"])
    return lines


def clip_text(lines: list[dict], start: float, end: float) -> str:
    return " ".join(l["text"] for l in lines if l["end"] > start and l["start"] < end)


def _chunks(lines: list[dict], chunk_sec: float, overlap_sec: float) -> Iterator[list[dict]]:
    if not lines:
        return
    total = lines[-1]["end"]
    t = 0.0
    while t < total:
        w_end = t + chunk_sec
        chunk = [l for l in lines if t <= l["start"] < w_end]
        if chunk:
            yield chunk
        t = w_end - overlap_sec


# ---------- LLM ----------

LANG_NAMES = {"ru": "Russian", "en": "English", "uk": "Ukrainian", "de": "German", "es": "Spanish",
              "pt": "Portuguese", "fr": "French", "it": "Italian", "pl": "Polish", "tr": "Turkish"}


def lang_name(code: str) -> str:
    return LANG_NAMES.get(code, code)


def _context_header(meta: dict) -> str:
    parts = [f"Source video title: {meta.get('title', '?')}",
             f"Channel/streamer: {meta.get('channel') or meta.get('uploader') or '?'}"]
    if meta.get("tags"):
        parts.append("Tags: " + ", ".join(meta["tags"][:15]))
    if meta.get("description"):
        parts.append("Description (start): " + meta["description"][:300].replace("\n", " "))
    return "\n".join(parts)


def _ask_chunk(llm: LLM, chunk: list[dict], idx: int, total: int, meta: dict, signals: Signals,
               settings: Settings, lang: str) -> list[Candidate]:
    rows = []
    for ln in chunk:
        tags = "".join(f" [{m}]" for m in signals.marks(ln["start"], ln["end"]))
        rows.append(f"[{fmt_ts(ln['start'])}] {ln['text']}{tags}")
    system = SYSTEM_PROMPT.format(min_sec=settings.clip_min_sec, max_sec=settings.clip_max_sec,
                                  ideal_lo=max(settings.clip_min_sec, 20), ideal_hi=min(settings.clip_max_sec, 35),
                                  per_chunk=3, lang_name=lang_name(lang))
    user = f"{_context_header(meta)}\n\nTranscript fragment {idx + 1}/{total}:\n" + "\n".join(rows)
    # первичный поиск — без рассуждений: это ~90% стоимости, а финальное решение всё равно за ранжированием
    data = llm.json(system, user, thinking=settings.llm_think_scan)

    out = []
    for item in data.get("clips") or []:
        if not isinstance(item, dict):
            continue
        s, e = parse_ts(item.get("start")), parse_ts(item.get("end"))
        if s is None or e is None or e < s:
            continue
        try:
            score = float(item.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0
        out.append(Candidate(
            start=s, end=e, llm_score=score,
            category=str(item.get("category", ""))[:40],
            hook=str(item.get("hook", ""))[:300],
            reason=str(item.get("reason", ""))[:500],
            title_idea=str(item.get("title_idea", ""))[:150],
        ))
    log.info("  фрагмент %d/%d: кандидатов %d", idx + 1, total, len(out))
    return out


# ---------- подгонка и отбор ----------

def _nearest(starts: list[float], t: float) -> int:
    i = bisect.bisect_left(starts, t)
    best = min((j for j in (i - 1, i) if 0 <= j < len(starts)), key=lambda j: abs(starts[j] - t))
    return best


def snap(c: Candidate, lines: list[dict], starts: list[float], min_sec: float, max_sec: float) -> Candidate | None:
    i, j = _nearest(starts, c.start), _nearest(starts, c.end)
    j = max(i, j)
    start = max(0.0, lines[i]["start"] - PAD_START)
    end = lines[j]["end"] + PAD_END

    # слишком коротко — добираем следующие строки
    while end - start < min_sec and j + 1 < len(lines) and lines[j + 1]["end"] + PAD_END - start <= max_sec:
        j += 1
        end = lines[j]["end"] + PAD_END

    # слишком длинно — режем по последнему концу предложения в пределах лимита
    if end - start > max_sec:
        limit = start + max_sec - PAD_END
        words = [w for k in range(i, j + 1) for w in lines[k]["words"] if w["end"] <= limit]
        if words:
            best = None
            for w in words:
                if w["end"] - start >= min_sec and w["word"].rstrip("\"'»)").endswith(SENT_END):
                    best = w
            end = (best or words[-1])["end"] + PAD_END
        else:
            end = start + max_sec

    if end - start < max(10.0, min_sec * 0.6):
        return None
    c.start, c.end = round(start, 2), round(end, 2)
    return c


def combine_score(c: Candidate) -> float:
    """Итоговый балл 0..1. Основа — сравнительный ранг (если есть), иначе оценка из фрагмента."""
    base = c.rank / 100.0 if c.rank is not None else max(0.0, min(c.llm_score, 10.0)) / 10.0
    if c.heat is None:
        return round(0.8 * base + 0.2 * c.audio, 4)
    return round(0.7 * base + 0.15 * c.audio + 0.15 * c.heat, 4)


RANK_PROMPT = """You are the head editor of a top YouTube Shorts clip channel. Below are candidate clips
cut from ONE long stream or podcast by junior editors. Rank them against each other by how well each would
perform as a standalone Short:
- hook strength in the first 1-2 seconds,
- understandable with zero context,
- payoff (punchline, twist, fail/win, emotion) and rewatch/share potential,
- pacing: shorter and tighter beats long and slow,
- advertiser-friendly: penalize clips built around slurs, sexual content or nonstop swearing (they get
  age-restricted and lose reach); strong swear words will be bleeped.

Compare the clips with each other and use the full 0-100 range — scores MUST differentiate (no ties at the top).
Set "post": false for clips you would not publish at all.
"audio" is how loud/intense the clip is compared to the rest of the stream (percentile).
"sound events" are screaming/laughter/cheering detected in the audio by YouTube captioning.

Keep each verdict under 15 words.
Respond with json only, in this format (include every id exactly once, best first):
{"ranking": [{"id": 3, "score": 87, "post": true, "verdict": "one short sentence"}]}"""


def rank_candidates(llm: LLM, cands: list[Candidate], lines: list[dict], meta: dict,
                    signals: Signals | None = None) -> None:
    """Один запрос: LLM видит всех кандидатов сразу и ставит сравнительный балл. Мутирует cands."""
    blocks = []
    for i, c in enumerate(cands):
        text = clip_text(lines, c.start, c.end)
        counts = signals.event_counts(c.start, c.end) if signals else {}
        ev = ", ".join(f"{k.lower()} x{v}" for k, v in counts.items()) or "none"
        blocks.append(
            f"### Clip {i} | {c.duration:.0f}s | {c.category} | audio {c.audio:.0%} | sound events: {ev}\n"
            f"Hook: {c.hook}\nJunior editor's note: {c.reason}\nTranscript: {text[:1500]}"
        )
    user = _context_header(meta) + "\n\nCandidates:\n\n" + "\n\n".join(blocks)
    data = llm.json(RANK_PROMPT, user, temperature=0.3, max_tokens=RANK_MAX_TOKENS)
    seen = set()
    for item in data.get("ranking") or []:
        try:
            i = int(item.get("id"))
            score = float(item.get("score"))
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(cands) and i not in seen:
            seen.add(i)
            cands[i].rank = max(0.0, min(score, 100.0))
            cands[i].post = bool(item.get("post", True))
            cands[i].verdict = str(item.get("verdict", ""))[:300]
    missing = len(cands) - len(seen)
    if missing:
        log.warning("Ранжирование: LLM не оценила %d кандидатов — для них оценка из фрагмента", missing)


def select(cands: list[Candidate], max_clips: int, max_overlap: float = 0.3) -> list[Candidate]:
    picked: list[Candidate] = []
    for c in sorted(cands, key=lambda x: x.score, reverse=True):
        clash = any(
            max(0.0, min(c.end, p.end) - max(c.start, p.start)) > max_overlap * min(c.duration, p.duration)
            for p in picked
        )
        if not clash:
            picked.append(c)
        if len(picked) >= max_clips:
            break
    return picked


def find_highlights(transcript: dict, signals: Signals, meta: dict, llm: LLM, settings: Settings,
                    max_clips: int, lang: str) -> list[Candidate]:
    lines = build_lines(transcript)
    if not lines:
        log.warning("Пустой транскрипт — нечего анализировать")
        return []
    starts = [l["start"] for l in lines]
    chunks = list(_chunks(lines, settings.chunk_minutes * 60, 60))
    log.info("Анализ LLM: %d фрагментов по %.0f мин", len(chunks), settings.chunk_minutes)

    raw: list[Candidate] = []
    with ThreadPoolExecutor(max_workers=max(1, settings.llm_workers)) as ex:
        futs = [ex.submit(_ask_chunk, llm, ch, i, len(chunks), meta, signals, settings, lang)
                for i, ch in enumerate(chunks)]
        for f in as_completed(futs):
            try:
                raw.extend(f.result())
            except Exception as e:  # один упавший фрагмент не должен ронять всё видео
                log.warning("Фрагмент не обработан: %s", e)

    scored = []
    for c in raw:
        if c.llm_score < settings.min_llm_score:
            continue
        c = snap(c, lines, starts, settings.clip_min_sec, settings.clip_max_sec)
        if c is None:
            continue
        c.audio = round(signals.audio_score(c.start, c.end), 4)
        heat = signals.heat_score(c.start, c.end)
        c.heat = None if heat is None else round(heat, 4)
        c.score = combine_score(c)
        scored.append(c)

    # пул без пересечений (дубли из перекрытия фрагментов), затем сравнительное ранжирование
    pool = select(scored, MAX_RANK_POOL)
    if len(pool) > 1:
        try:
            rank_candidates(llm, pool, lines, meta, signals)
            for c in pool:
                c.score = combine_score(c)
        except Exception as e:
            log.warning("Ранжирование не удалось (%s) — оставляем оценки из фрагментов", e)
    rejected = sum(1 for c in pool if not c.post)
    picked = sorted((c for c in pool if c.post), key=lambda c: c.score, reverse=True)[:max_clips]
    log.info("Кандидатов от LLM: %d, прошли порог: %d, без дублей: %d, забраковано ранжированием: %d, выбрано: %d",
             len(raw), len(scored), len(pool), rejected, len(picked))
    return picked
