import wave
from pathlib import Path

import numpy as np

from shorts_slop.captions import parse_json3
from shorts_slop.config import Settings
from shorts_slop.highlights import (Candidate, build_lines, combine_score, parse_ts, rank_candidates, select,
                                   snap)
from shorts_slop.layout import Layout, _best_static_face, center_crop, facecam_crop
from shorts_slop.media import find_offset
from shorts_slop.profanity import is_profane, mask, mute_intervals
from shorts_slop.metadata import _hashtags, fit_tags
from shorts_slop.render import build_filter
from shorts_slop.signals import Signals
from shorts_slop.subtitles import build_ass, group_words, rgb_to_ass


def _transcript(n_sentences=30, words_per=6, word_dur=0.4):
    """Синтетический транскрипт: предложения по 6 слов, каждое ~2.4 c, паузы 0.3 c."""
    segs, t = [], 0.0
    for s in range(n_sentences):
        words = []
        for k in range(words_per):
            w = f"слово{s}_{k}" + ("." if k == words_per - 1 else "")
            words.append({"start": round(t, 2), "end": round(t + word_dur, 2), "word": w, "p": 0.9})
            t += word_dur
        t += 0.3
        segs.append({"start": words[0]["start"], "end": words[-1]["end"],
                     "text": " ".join(w["word"] for w in words), "words": words})
    return {"language": "ru", "duration": t, "segments": segs}


def test_parse_ts():
    assert parse_ts("00:01:30") == 90
    assert parse_ts("1:30") == 90
    assert parse_ts("[01:00:00]") == 3600
    assert parse_ts(42) == 42
    assert parse_ts("abc") is None


def test_build_lines_splits_on_sentences():
    lines = build_lines(_transcript(5))
    assert len(lines) == 5
    assert lines[0]["text"].endswith(".")


def test_snap_extends_short_and_trims_long():
    lines = build_lines(_transcript(40))
    starts = [l["start"] for l in lines]
    # LLM выбрала одну строку — должны дотянуть до min
    c = snap(Candidate(start=starts[3], end=starts[3], llm_score=8), lines, starts, 20, 59)
    assert c and 20 <= c.duration <= 59
    # LLM выбрала слишком много — должны обрезать по концу предложения
    c = snap(Candidate(start=starts[0], end=starts[35], llm_score=8), lines, starts, 20, 59)
    assert c and c.duration <= 59


def test_select_removes_overlaps():
    a = Candidate(0, 30, 9, score=0.9)
    b = Candidate(5, 35, 8, score=0.8)   # сильно пересекается с a
    c = Candidate(100, 130, 7, score=0.7)
    assert select([a, b, c], 5) == [a, c]


def test_subtitles():
    s = Settings.from_env()
    tr = _transcript(3)
    ass = build_ass(tr, 0, 8, s)
    assert "Dialogue:" in ass and "PlayResY: 1920" in ass
    assert rgb_to_ass("FFE400") == "&H00E4FF&"
    groups = group_words(tr["segments"][0]["words"])
    assert all(len(g) <= 3 for g in groups)


def test_tags_limits():
    tags = fit_tags(["a b"] + [f"tag{i}" for i in range(200)])
    total = sum(len(t) + (2 if " " in t else 0) for t in tags) + len(tags) - 1
    assert total <= 450
    assert _hashtags(["игра", "#fun moments"])[-1] == "#shorts"


def test_signals(tmp_path: Path):
    sr = 16000
    x = np.random.default_rng(0).normal(0, 0.02, sr * 60)
    x[sr * 30: sr * 32] *= 20  # «крик» на 30-й секунде
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    wav = tmp_path / "a.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(pcm.tobytes())
    sig = Signals.build(wav, [{"start_time": 25, "end_time": 35, "value": 1.0}], 60)
    assert "LOUD" in sig.marks(29, 33) and "REPLAYED" in sig.marks(29, 33)
    assert "LOUD" not in sig.marks(5, 10)
    assert sig.audio_score(28, 34) > sig.audio_score(5, 11)


def test_parse_youtube_sound_events():
    data = {"events": [
        {"tStartMs": 1000, "segs": [{"utf8": "It's the wrong one."}, {"utf8": " [screaming]", "tOffsetMs": 500}]},
        {"tStartMs": 5000, "segs": [{"utf8": "You [ __ ] liars [Laughter]"}]},
        {"tStartMs": 9000, "segs": [{"utf8": "[music]"}, {"utf8": "[смех]", "tOffsetMs": 200}]},
    ]}
    assert parse_json3(data) == [(1.5, "SCREAMING"), (5.0, "LAUGHTER"), (9.2, "LAUGHTER")]
    sig = Signals(np.zeros(20, dtype=np.float32), None, [(1.5, "SCREAMING"), (5.0, "LAUGHTER"), (6.0, "LAUGHTER")])
    assert sig.marks(1, 2)[0] == "SCREAMING"
    assert sig.event_counts(0, 10) == {"SCREAMING": 1, "LAUGHTER": 2}
    assert sig.events_in(7, 10) == []


def test_find_offset_by_audio(tmp_path: Path):
    sr = 16000
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 0.1, sr * 60).astype(np.float32)
    envelope = np.repeat(rng.uniform(0.1, 1.0, 60 * 4), sr // 4).astype(np.float32)  # «речь» с паузами
    x = noise * envelope
    full = tmp_path / "full.wav"
    section = tmp_path / "section.wav"
    true_start = 20.37
    for path, data in ((full, x), (section, x[int(true_start * sr):int(45 * sr)])):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
            w.writeframes((np.clip(data, -1, 1) * 32767).astype(np.int16).tobytes())
    found = find_offset(Settings.from_env(), section, full, expected=18.0)
    assert abs(found - true_start) < 0.01


def test_profanity_mask_and_mute():
    assert is_profane("FUCKING,") and is_profane("motherfucker") and is_profane("Bullshit!")
    assert is_profane("nigga") and is_profane("dick")
    assert not is_profane("damn") and not is_profane("hell") and not is_profane("Dickens") \
        and not is_profane("cocktail") and not is_profane("assassin")
    assert mask("fucking,") == "f******,"
    words = [{"start": 10.0, "end": 10.3, "word": "you"}, {"start": 10.3, "end": 10.7, "word": "fucking"},
             {"start": 10.72, "end": 11.0, "word": "liars."}, {"start": 12.0, "end": 12.4, "word": "shit!"}]
    spans = mute_intervals(words, clip_start=9.0)
    assert len(spans) == 2 and abs(spans[0][0] - 1.26) < 1e-6 and abs(spans[1][1] - 3.44) < 1e-6
    s = Settings.from_env()
    fc = build_filter(s, None, None, mute=spans)
    assert "volume=enable='between(t,1.26,1.74)+between(t,2.96,3.44)':volume=0" in fc
    tr = {"segments": [{"start": 10.0, "end": 11.0, "words": words[:3]}]}
    assert "F******" in build_ass(tr, 9.0, 12.0, s) and "FUCKING" not in build_ass(tr, 9.0, 12.0, s)


def test_warmup_daily_limit():
    from datetime import date, timedelta
    from types import SimpleNamespace

    from shorts_slop.pipeline import Pipeline

    s = Settings.from_env()
    s.uploads_per_run = 3
    fake = SimpleNamespace(s=s)
    for days, expected in ((0, 1), (6, 1), (7, 2), (13, 2), (14, 3), (40, 3)):
        s.channel_start_date = (date.today() - timedelta(days=days)).isoformat()
        assert Pipeline.daily_upload_limit(fake) == expected, days
    s.channel_start_date = ""
    assert Pipeline.daily_upload_limit(fake) == 3


def test_hook_text_overlay():
    s = Settings.from_env()
    tr = _transcript(3)
    ass = build_ass(tr, 0, 8, s, hook_text="he trusted chat...")
    assert "Style: Hook," in ass
    hook_line = next(l for l in ass.splitlines() if ",Hook," in l)
    assert hook_line.startswith("Dialogue: 1,0:00:00.00,0:00:03.50,Hook") and "HE TRUSTED CHAT..." in hook_line
    assert ",Hook," not in build_ass(tr, 0, 8, s)  # без хука — без события


def test_filter_graph():
    s = Settings.from_env()
    fc = build_filter(s, "subs.ass")
    assert "subtitles=subs.ass" in fc and "[v]" in fc and "[a]" in fc


def test_ranking_reorders_and_rejects():
    class StubLLM:
        def json(self, system, user, **kw):
            assert "Clip 0" in user and "Clip 2" in user
            return {"ranking": [{"id": 2, "score": 95, "post": True, "verdict": "best"},
                                {"id": 0, "score": 60, "post": True},
                                {"id": 1, "score": 20, "post": False}]}

    lines = build_lines(_transcript(40))
    cands = [Candidate(0, 20, 8, hook="a"), Candidate(30, 50, 8, hook="b"), Candidate(60, 80, 8, hook="c")]
    rank_candidates(StubLLM(), cands, lines, {"title": "t"})
    for c in cands:
        c.score = combine_score(c)
    assert [c.rank for c in cands] == [60, 20, 95] and cands[1].post is False
    assert max(cands, key=lambda c: c.score) is cands[2]


def test_static_face_wins_over_moving():
    # вебка в (150, 550) на всех кадрах + «персонаж игры», который бегает по экрану
    frames = [[(150.0, 550.0, 80.0, 100.0, 0.9), (400.0 + 100 * i, 300.0, 90.0, 110.0, 0.9)] for i in range(10)]
    face, presence = _best_static_face(frames, 1920, 1080)
    assert presence == 1.0 and abs(face[0] + face[2] / 2 - 150) < 2


def test_centered_face_is_scene_not_overlay(monkeypatch):
    import shorts_slop.layout as lay

    s = Settings.from_env()
    s.layout = "auto"
    # лицо 153x224 в центре кадра (видеозвонок с Обамой) — сцена → facecrop, а не stack
    frames = [[(886.0, 405.0, 153.0, 224.0, 0.9)] for _ in range(12)]
    monkeypatch.setattr(lay, "_sample_faces", lambda *a, **k: (frames, 1920, 1080))
    assert lay.choose_layout(s, Path("x.mp4"), 0, 30).mode == "facecrop"
    # маленькое лицо в углу — вебка-оверлей → stack
    frames = [[(150.0, 560.0, 60.0, 80.0, 0.9)] for _ in range(12)]
    monkeypatch.setattr(lay, "_sample_faces", lambda *a, **k: (frames, 1920, 1080))
    assert lay.choose_layout(s, Path("x.mp4"), 0, 30).mode == "stack"


def test_no_static_face():
    frames = [[(100.0 + 150 * i, 500.0, 80.0, 100.0, 0.9)] for i in range(10)]
    face, _ = _best_static_face(frames, 1920, 1080)
    assert face is None


def test_crops_inside_frame_and_even():
    s = Settings.from_env()
    for face in [(0, 0, 60, 80), (1850, 1000, 70, 80), (900, 500, 80, 100)]:
        lay = Layout(mode="stack", src_w=1920, src_h=1080, face=face)
        for (cw, ch, x, y) in (facecam_crop(lay, 1080, 768, s.facecam_zoom), center_crop(1920, 1080, 1080, 1152)):
            assert cw % 2 == ch % 2 == x % 2 == y % 2 == 0
            assert 0 <= x and x + cw <= 1920 and 0 <= y and y + ch <= 1080
    s.layout = "auto"
    fc = build_filter(s, "subs.ass", Layout(mode="stack", src_w=1920, src_h=1080, face=(150, 520, 80, 105)))
    assert "vstack" in fc and "subtitles=subs.ass" in fc
