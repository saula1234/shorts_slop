"""Субтитры в стиле Shorts: 1-3 слова на экране, активное слово подсвечено (ASS/libass)."""
from __future__ import annotations

from pathlib import Path

from shorts_slop.config import Settings
from shorts_slop.profanity import is_profane, mask

W, H = 1080, 1920


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def rgb_to_ass(hex_rgb: str) -> str:
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        h = "FFE400"
    return f"&H{h[4:6]}{h[2:4]}{h[0:2]}&".upper()


def _esc(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def clip_words(transcript: dict, start: float, end: float) -> list[dict]:
    words = []
    for seg in transcript.get("segments", []):
        if seg["end"] < start or seg["start"] > end:
            continue
        for w in seg.get("words") or []:
            if w["start"] >= start - 0.05 and w["end"] <= end + 0.05:
                words.append(w)
    return words


def group_words(words: list[dict], max_words: int = 3, max_chars: int = 18, gap: float = 0.6) -> list[list[dict]]:
    groups: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        if cur:
            text_len = len(" ".join(x["word"] for x in cur + [w]))
            if len(cur) >= max_words or text_len > max_chars or w["start"] - cur[-1]["end"] > gap:
                groups.append(cur)
                cur = []
        cur.append(w)
        if w["word"][-1:] in ".!?…,":
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def _display(word: str, upper: bool, censor: bool = True) -> str:
    word = word.rstrip(",.")  # запятые/точки на экране только мешают, ?! оставляем
    if censor and is_profane(word):
        word = mask(word)
    return _esc(word.upper() if upper else word)


HOOK_SECONDS = 3.5


def build_ass(transcript: dict, start: float, end: float, settings: Settings, margin_v: int | None = None,
              hook_text: str | None = None) -> str:
    hl = rgb_to_ass(settings.subtitle_highlight)
    margin_v = settings.subtitle_margin_v if margin_v is None else margin_v
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{settings.subtitle_font},{settings.subtitle_size},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,3,2,70,70,{margin_v},1
Style: Hook,{settings.subtitle_font},64,&H00000000,&H000000FF,&H00FFFFFF,&H00FFFFFF,-1,0,0,0,100,100,0,0,3,16,0,8,90,90,140,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    groups = group_words(clip_words(transcript, start, end))
    for gi, g in enumerate(groups):
        g_start, g_end = g[0]["start"], g[-1]["end"]
        next_start = groups[gi + 1][0]["start"] if gi + 1 < len(groups) else g_end + 0.5
        if next_start - g_end < 0.6:  # без мигания между группами
            g_end = next_start
        for wi, w in enumerate(g):
            ws = g_start if wi == 0 else w["start"]
            we = g[wi + 1]["start"] if wi + 1 < len(g) else g_end
            if we <= ws:
                we = ws + 0.05
            parts = []
            for k, x in enumerate(g):
                t = _display(x["word"], settings.subtitle_uppercase, settings.censor_profanity)
                parts.append(f"{{\\c{hl}\\fscx110\\fscy110}}{t}{{\\r}}" if k == wi else t)
            events.append(
                f"Dialogue: 0,{_ass_time(ws - start)},{_ass_time(we - start)},Default,,0,0,0,,{' '.join(parts)}"
            )
    if hook_text:
        # текст-хук крупно сверху в первые секунды: чёрный текст на белой плашке (BorderStyle 3)
        words = [mask(w) if settings.censor_profanity and is_profane(w) else w for w in hook_text.split()]
        events.insert(0, f"Dialogue: 1,{_ass_time(0)},{_ass_time(min(HOOK_SECONDS, end - start))},Hook,,0,0,0,,"
                         f"{{\\fad(150,250)}}{_esc(' '.join(words).upper())}")
    return header + "\n".join(events) + "\n"


def write_ass(transcript: dict, start: float, end: float, path: Path, settings: Settings,
              margin_v: int | None = None, hook_text: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig: libass корректно читает BOM, а кириллица точно не поломается
    path.write_text(build_ass(transcript, start, end, settings, margin_v, hook_text), encoding="utf-8-sig")
    return path
