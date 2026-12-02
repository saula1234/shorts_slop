"""Название, описание и теги для шортса через LLM + жёсткие ограничения YouTube."""
from __future__ import annotations

import re
from typing import Any

from shorts_slop.highlights import Candidate, lang_name
from shorts_slop.llm import LLM

SYSTEM_PROMPT = """You are the growth editor of a successful YouTube Shorts channel that posts clips from
livestreams and podcasts. Write metadata that maximizes click-through and recommendation/search reach
WITHOUT misleading the viewer (the title must match what actually happens in the clip).

Rules:
- Language: {lang_name}. Title, description and tags in this language; tags may additionally include
  English spellings of names, games and shows.
- title: max 70 characters, curiosity or emotion hook, mention the streamer/guest name if they are well known,
  at most one emoji, no hashtags, no all-caps sentences.
- description: 1-2 short sentences that expand the hook and naturally include keywords
  (streamer name, game or podcast name, topic).
- tags: 8-15 search phrases: streamer/guest names, game or show name, topic, type of moment, generic clip terms.
- hashtags: 3-5 hashtags without spaces, most relevant first.
- no profanity, slurs or sexual words anywhere (not even censored like "f*ck") — they trigger age restriction.
- hook_text: 2-6 words shown big on screen during the first seconds. It sets up the moment and creates
  curiosity WITHOUT spoiling the payoff (e.g. "HE TRUSTED CHAT...", "WAIT FOR THE ENDING", "SHE HAD NO IDEA").
  Different from the title. Plain words, no emojis, no hashtags.

Respond with json only, in this format:
{{"title": "...", "description": "...", "tags": ["...", "..."], "hashtags": ["#...", "#..."], "hook_text": "..."}}"""

BAD_CHARS = re.compile(r"[<>]")


def _clean(text: str, limit: int) -> str:
    text = BAD_CHARS.sub("", re.sub(r"\s+", " ", str(text))).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut or text[:limit]


def fit_tags(tags: list[Any], limit: int = 450) -> list[str]:
    """YouTube: суммарно ≤500 символов, теги с пробелами считаются с кавычками (+2)."""
    out, seen, total = [], set(), 0
    for t in tags:
        t = re.sub(r"[<>#,\"]", "", str(t)).strip()
        if not t or len(t) > 60 or t.lower() in seen:
            continue
        cost = len(t) + (2 if " " in t else 0) + (1 if out else 0)
        if total + cost > limit:
            break
        out.append(t)
        seen.add(t.lower())
        total += cost
    return out


def _hashtags(items: list[Any]) -> list[str]:
    out = []
    for h in items:
        h = "#" + re.sub(r"[^\w]", "", str(h).lstrip("#"))
        if len(h) > 1 and h.lower() not in (x.lower() for x in out):
            out.append(h)
    out = out[:5]
    if "#shorts" not in (x.lower() for x in out):
        out.append("#shorts")
    return out


def build_metadata(llm: LLM, cand: Candidate, text: str, meta: dict, lang: str) -> dict[str, Any]:
    channel = meta.get("channel") or meta.get("uploader") or ""
    user = (
        f"Source video title: {meta.get('title', '')}\n"
        f"Channel/streamer: {channel}\n"
        f"Moment type: {cand.category}\n"
        f"Hook: {cand.hook}\n"
        f"Why it works: {cand.reason}\n"
        f"Editor's title idea: {cand.title_idea}\n\n"
        f"Clip transcript:\n{text[:4000]}"
    )
    data = llm.json(SYSTEM_PROMPT.format(lang_name=lang_name(lang)), user, temperature=0.8, max_tokens=1500,
                    thinking=False)

    title = _clean(data.get("title") or cand.title_idea or meta.get("title", "Clip"), 100)
    desc = _clean(data.get("description", ""), 1000)
    tags = fit_tags([*(data.get("tags") or []), channel])
    hashtags = _hashtags(data.get("hashtags") or [])

    credit_label = "Источник" if lang.startswith(("ru", "uk")) else "Source"
    credit = f"{credit_label}: {channel} — {meta.get('webpage_url', '')}".strip(" —")
    description = f"{desc}\n\n{credit}\n\n{' '.join(hashtags)}".strip()
    hook_text = _clean(re.sub(r"[#\U0001F000-\U0001FFFF]", "", str(data.get("hook_text") or "")), 40).upper()
    return {"title": title, "description": BAD_CHARS.sub("", description), "tags": tags, "hashtags": hashtags,
            "hook_text": hook_text}
