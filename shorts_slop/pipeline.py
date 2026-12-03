"""Оркестрация: URL -> скачать -> транскрипт -> сигналы -> LLM -> рендер -> (загрузка)."""
from __future__ import annotations

import json
import logging
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from shorts_slop import download as dl
from shorts_slop.captions import fetch_sound_events
from shorts_slop.config import Settings
from shorts_slop.db import DB
from shorts_slop.highlights import Candidate, build_lines, clip_text, find_highlights
from shorts_slop.llm import LLM
from shorts_slop.media import extract_audio, find_offset
from shorts_slop.metadata import build_metadata
from shorts_slop.layout import choose_layout
from shorts_slop.render import render_clip, subtitle_margin
from shorts_slop.signals import Signals
from shorts_slop.profanity import mute_intervals
from shorts_slop.subtitles import clip_words, write_ass
from shorts_slop.transcribe import transcribe

log = logging.getLogger(__name__)

LIVE_STATUSES = {"is_live", "is_upcoming", "post_live"}


class Skip(Exception):
    pass


class Pipeline:
    def __init__(self, settings: Settings):
        self.s = settings
        self.db = DB(settings.db_path)
        self._llm: LLM | None = None

    @property
    def llm(self) -> LLM:
        if self._llm is None:
            self._llm = LLM(self.s)
        return self._llm

    def _lang(self, transcript: dict) -> str:
        if self.s.output_language != "auto":
            return self.s.output_language
        return transcript.get("language") or "en"

    # ---------- анализ ----------

    def analyze(self, url: str, max_clips: int | None = None, force: bool = False) -> dict[str, Any]:
        """Скачивание + транскрипт + поиск моментов. Каждый шаг кешируется в data/videos/<key>/."""
        info = dl.probe(url, self.s)
        key = dl.video_key(info)
        if info.get("live_status") in LIVE_STATUSES:
            raise Skip(f"{key}: трансляция ещё идёт / не обработана ({info.get('live_status')})")
        existing = self.db.get_video(key)
        if existing and existing["status"] == "done" and not force:
            raise Skip(f"{key}: уже обработано (используйте --force)")

        self.db.upsert_video(key, url, info)
        duration = info.get("duration") or 0
        if duration and duration < self.s.min_source_duration:
            self.db.set_video_status(key, "skipped", f"too short: {duration}s")
            raise Skip(f"{key}: слишком короткое видео ({duration:.0f} c)")

        work = self.s.videos_dir / key
        try:
            if self.s.download_mode == "sections":
                audio_src, meta = dl.download_audio(url, work, self.s)
                video_path = None  # видео докачаем кусками под конкретные клипы
                wav = extract_audio(self.s, audio_src, work / "audio.wav")
            else:
                video_path, meta = dl.download(url, work, self.s)
                audio_src = None
                wav = extract_audio(self.s, video_path, work / "audio.wav")
            self.db.set_video_status(key, "downloaded")
            transcript = transcribe(wav, work / "transcript.json", self.s)
            self.db.set_video_status(key, "transcribed")

            events = (fetch_sound_events(meta.get("webpage_url") or url, work, self.s)
                      if (meta.get("extractor_key") or "").lower() == "youtube" else [])
            signals = Signals.build(wav, meta.get("heatmap"), transcript.get("duration"), events)
            if meta.get("heatmap"):
                log.info("Есть YouTube heatmap (Most replayed) — используем как сигнал")
            lang = self._lang(transcript)
            hl_path = work / "highlights.json"
            limit = max_clips or self.s.clips_per_video
            if hl_path.exists() and not force:
                # кеш: повторный find/process не тратит LLM и даёт тот же набор моментов
                cands = [Candidate(**d) for d in json.loads(hl_path.read_text("utf-8"))][:limit]
                log.info("Моменты взяты из кеша %s (--force для нового анализа)", hl_path.name)
            else:
                cands = find_highlights(transcript, signals, meta, self.llm, self.s, limit, lang)
                hl_path.write_text(json.dumps([c.to_dict() for c in cands], ensure_ascii=False, indent=2), "utf-8")
            self.db.set_video_status(key, "analyzed")
        except Exception as e:
            self.db.set_video_status(key, "failed", str(e)[:2000])
            raise
        return {"key": key, "url": meta.get("webpage_url") or url, "work": work, "video": video_path,
                "audio_src": audio_src, "wav": wav, "meta": meta, "transcript": transcript, "lang": lang,
                "candidates": cands}

    # ---------- полный цикл ----------

    def process(self, url: str, max_clips: int | None = None, upload: bool = False,
                category_id: str | None = None, force: bool = False) -> list[int]:
        a = self.analyze(url, max_clips=max_clips, force=force)
        key = a["key"]
        if force:
            for r in self.db.clips(video_id=key):
                if r["status"] != "uploaded":
                    shutil.rmtree(a["work"] / "clips" / f"{r['id']:05d}", ignore_errors=True)
            self.db.delete_unpublished_clips(key)
        lines = build_lines(a["transcript"])
        clip_ids = []
        for c in a["candidates"]:
            cid = self._make_clip(key, c, a, lines, category_id or self.s.youtube_category_id)
            if cid:
                clip_ids.append(cid)
        self.db.set_video_status(key, "done")
        self.log_cost()

        if not self.s.keep_source:
            for p in (a["video"], a["audio_src"], a["wav"]):
                if p:
                    Path(p).unlink(missing_ok=True)
        if upload:
            self.upload_pending()
        return clip_ids

    def _clip_source(self, a: dict, c: Candidate, clip_dir: Path) -> tuple[Path, float]:
        """Файл, из которого рендерим клип, и его смещение в секундах исходника.
        full: весь исходник, смещение 0. sections: кусок с запасом SECTION_PAD, смещение меряем по звуку."""
        if a["video"] is not None:
            return a["video"], 0.0
        want = max(0.0, c.start - self.s.section_pad)
        section = dl.download_section(a["url"], want, c.end + self.s.section_pad, clip_dir, self.s)
        offset = find_offset(self.s, section, a["wav"], want)
        if c.start - offset < 0:
            raise RuntimeError(f"кусок начинается позже клипа ({offset:.1f} > {c.start:.1f})")
        log.info("  кусок видео: %s, начало %.2f c (запрашивали %.2f)", section.name, offset, want)
        return section, offset

    def _mute(self, transcript: dict, start: float, end: float) -> list[tuple[float, float]]:
        if not self.s.censor_profanity:
            return []
        spans = mute_intervals(clip_words(transcript, start, end), start)
        if spans:
            log.info("  цензура: заглушено слов/фрагментов: %d", len(spans))
        return spans

    def log_cost(self) -> None:
        if self._llm is not None:
            log.info(self._llm.report())

    def rerender(self, clip_ids: list[int] | None = None) -> list[int]:
        """Пересобрать видео уже найденных клипов (раскладка/субтитры/кодек), не трогая моменты
        и метаданные и без вызовов LLM. Без clip_ids — все не загруженные клипы."""
        rows = ([self.db.get_clip(i) for i in clip_ids]
                if clip_ids else [r for r in self.db.clips() if r["status"] in ("rendered", "failed")])
        done = []
        cache: dict[str, tuple[Path, dict]] = {}
        for r in rows:
            if r is None or r["status"] == "uploaded":
                continue
            work = self.s.videos_dir / r["video_id"]
            if r["video_id"] not in cache:
                cache[r["video_id"]] = (dl._find_source(work),
                                        json.loads((work / "transcript.json").read_text("utf-8")))
            full_src, transcript = cache[r["video_id"]]
            clip_dir = work / "clips" / f"{r['id']:05d}"
            meta_path = clip_dir / "meta.json"
            m = json.loads(meta_path.read_text("utf-8")) if meta_path.exists() else {}
            if full_src:
                src, offset = full_src, 0.0
            elif m.get("source_file") and Path(m["source_file"]).exists():
                src, offset = Path(m["source_file"]), float(m.get("source_offset", 0.0))
            else:
                # куска нет (например, упал на 403) — скачиваем заново. Полного WAV уже может не быть,
                # тогда смещение по звуку не измерить: берём запрошенное (yt-dlp+ffmpeg режут точно)
                video = self.db.get_video(r["video_id"])
                if not video:
                    log.warning("Клип #%d: нет ни исходника, ни ссылки на видео — пропуск", r["id"])
                    continue
                want = max(0.0, r["start"] - self.s.section_pad)
                try:
                    src = dl.download_section(video["url"], want, r["end"] + self.s.section_pad, clip_dir, self.s)
                except Exception as e:
                    log.warning("Клип #%d: кусок видео не скачался: %s", r["id"], e)
                    continue
                wav = work / "audio.wav"
                offset = find_offset(self.s, src, wav, want) if wav.exists() else want
                m = {**m, "source_file": str(src), "source_offset": offset}
            try:
                has_title = bool(r["title"])
                if not has_title:  # клип упал до генерации метаданных — догенерируем (1 дешёвый запрос)
                    info = json.loads((work / "info.json").read_text("utf-8"))
                    lang = r["language"] or self._lang(transcript)
                    cand = Candidate(start=r["start"], end=r["end"], llm_score=r["llm_score"] or 0,
                                     category=r["category"] or "", hook=r["hook"] or "", reason=r["reason"] or "")
                    md = build_metadata(self.llm, cand, clip_text(build_lines(transcript), r["start"], r["end"]),
                                        info, lang)
                    self.db.update_clip(r["id"], title=md["title"], description=md["description"],
                                        tags=json.dumps(md["tags"], ensure_ascii=False), hook_text=md.get("hook_text"))
                    m = {**m, **md, "source": info.get("webpage_url")}
                    has_title = True
                layout = choose_layout(self.s, src, r["start"] - offset, r["end"] - offset)
                ass = write_ass(transcript, r["start"], r["end"], clip_dir / "subs.ass", self.s,
                                margin_v=subtitle_margin(self.s, layout),
                                hook_text=m.get("hook_text") or r["hook_text"])
                out = render_clip(self.s, src, r["start"] - offset, r["end"] - offset, ass,
                                  clip_dir / "short.mp4", layout, mute=self._mute(transcript, r["start"], r["end"]))
                m["layout"] = layout.to_dict()
                meta_path.parent.mkdir(parents=True, exist_ok=True)
                meta_path.write_text(json.dumps(m, ensure_ascii=False, indent=2), "utf-8")
                self.db.update_clip(r["id"], status="rendered" if has_title else r["status"],
                                    file_path=str(out), error=None)
                done.append(r["id"])
            except Exception as e:
                log.exception("Клип #%d не пересобран", r["id"])
                self.db.update_clip(r["id"], error=str(e)[:2000])
        return done

    def _make_clip(self, key: str, c: Candidate, a: dict, lines: list[dict], category_id: str) -> int | None:
        cid = self.db.add_clip(
            key, start=c.start, end=c.end, score=c.score, llm_score=c.llm_score, audio_score=c.audio,
            heat_score=c.heat, category=c.category, hook=c.hook, reason=c.reason,
            language=a["lang"], category_id=str(category_id),
        )
        clip_dir = a["work"] / "clips" / f"{cid:05d}"
        try:
            md = build_metadata(self.llm, c, clip_text(lines, c.start, c.end), a["meta"], a["lang"])
            src, offset = self._clip_source(a, c, clip_dir)
            layout = choose_layout(self.s, src, c.start - offset, c.end - offset)
            # субтитры считаются от абсолютного времени транскрипта — смещение куска на них не влияет
            ass = write_ass(a["transcript"], c.start, c.end, clip_dir / "subs.ass", self.s,
                            margin_v=subtitle_margin(self.s, layout), hook_text=md.get("hook_text"))
            out = render_clip(self.s, src, c.start - offset, c.end - offset, ass, clip_dir / "short.mp4", layout,
                              mute=self._mute(a["transcript"], c.start, c.end))
            (clip_dir / "meta.json").write_text(
                json.dumps({**md, "candidate": c.to_dict(), "layout": layout.to_dict(),
                            "source": a["meta"].get("webpage_url"), "source_file": str(src),
                            "source_offset": offset}, ensure_ascii=False, indent=2), "utf-8")
            self.db.update_clip(cid, status="rendered", file_path=str(out), title=md["title"],
                                description=md["description"], tags=json.dumps(md["tags"], ensure_ascii=False),
                                hook_text=md.get("hook_text"))
            log.info("Клип #%d готов: «%s» -> %s", cid, md["title"], out)
            return cid
        except Exception as e:
            log.exception("Клип #%d не собран", cid)
            self.db.update_clip(cid, status="failed", error=str(e)[:2000])
            return None

    # ---------- загрузка ----------

    def _next_slot(self, channel_id: str | None = None) -> datetime | None:
        if self.s.publish_interval_hours <= 0:
            return None
        base = datetime.now(timezone.utc) + timedelta(minutes=15)
        last = self.db.last_publish_at(channel_id)  # расписание у каждого канала своё
        if last:
            nxt = datetime.fromisoformat(last) + timedelta(hours=self.s.publish_interval_hours)
            return max(base, nxt)
        return base

    def daily_upload_limit(self) -> int:
        """Сколько роликов в сутки можно грузить. С CHANNEL_START_DATE — разгон нового канала:
        неделя 1 — 1/день, неделя 2 — 2/день, дальше UPLOADS_PER_RUN. Резкий старт с десятков
        перезаливов в день, похоже, и «уронил» первый канал."""
        if not self.s.channel_start_date:
            return self.s.uploads_per_run
        start = datetime.strptime(self.s.channel_start_date, "%Y-%m-%d").date()
        age = (datetime.now().date() - start).days
        if age < 7:
            return min(1, self.s.uploads_per_run)
        if age < 14:
            return min(2, self.s.uploads_per_run)
        return self.s.uploads_per_run

    def upload_pending(self, limit: int | None = None) -> list[str]:
        from shorts_slop.uploader import QuotaExceeded, get_credentials, my_channel_id, upload_video

        creds = get_credentials(self.s)
        channel_id = my_channel_id(creds)
        if limit is None:
            # лимит — за календарные сутки (локальная полночь) для текущего канала. Скользящие 24 ч не подходят:
            # ежедневный запуск стартует в разное время (ждёт свободную видеокарту) и «съедал» день целиком
            midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            done_today = self.db.uploads_since(channel_id, midnight)
            limit = max(0, self.daily_upload_limit() - done_today)
            if limit == 0:
                log.info("Дневной лимит загрузок исчерпан (%d за сутки) — остальное завтра", done_today)
                return []
        # по очереди (старые первыми): при сортировке по оценке свежие клипы каждый день оказывались выше,
        # и хвост очереди мог не уйти никогда. Отбор по качеству уже сделан при нарезке.
        pending = sorted(self.db.clips(status="rendered"), key=lambda r: r["id"])[:limit]
        if not pending:
            log.info("Нет клипов для загрузки")
            return []
        uploaded = []
        for clip in pending:
            path = Path(clip["file_path"] or "")
            if not path.exists():
                self.db.update_clip(clip["id"], status="failed", error="file missing")
                continue
            slot = self._next_slot(channel_id)
            try:
                vid = upload_video(
                    creds, path, clip["title"], clip["description"], json.loads(clip["tags"] or "[]"),
                    clip["category_id"] or self.s.youtube_category_id, self.s.youtube_privacy, slot,
                    clip["language"],
                )
            except QuotaExceeded as e:
                if str(e) == "uploadLimitExceeded":
                    # это не квота API, а суточный лимит загрузок самого канала (у новых каналов он низкий)
                    log.error("YouTube: достигнут лимит загрузок канала (uploadLimitExceeded) — остальное завтра")
                    from shorts_slop.notify import toast
                    toast("YouTube: лимит загрузок канала",
                          "YouTube ограничил число загрузок в сутки. Подтверди канал по телефону: "
                          "youtube.com/verify — лимиты станут выше. Клипы в очереди уйдут завтра")
                else:
                    log.error("Квота YouTube API исчерпана (%s) — продолжим в следующий запуск", e)
                break
            except Exception as e:
                log.exception("Загрузка клипа #%d не удалась", clip["id"])
                self.db.update_clip(clip["id"], error=str(e)[:2000])  # остаётся rendered -> повторим позже
                continue
            self.db.update_clip(clip["id"], status="uploaded", youtube_id=vid, error=None,
                                publish_at=slot.isoformat() if slot else datetime.now(timezone.utc).isoformat(),
                                channel_id=channel_id, uploaded_at=time.time())
            when = f", публикация {slot:%Y-%m-%d %H:%M} UTC" if slot else ""
            log.info("Загружено #%d: https://youtube.com/shorts/%s%s", clip["id"], vid, when)
            uploaded.append(vid)
        return uploaded

    # ---------- полностью автоматический режим ----------

    def auto(self, sources_file: Path, videos: int | None = None, upload: bool = True) -> dict[str, int]:
        """Выбрать популярные свежие видео из источников → нарезать → загрузить (с расписанием)."""
        from shorts_slop.discovery import discover, mark_used
        from shorts_slop.notify import toast
        from shorts_slop.uploader import token_hours_left

        if self.s.auto_paused:
            log.info("AUTO_PAUSED=true — автопрогон на паузе: ничего не скачиваю и не загружаю")
            return {"videos": 0, "clips": 0, "uploaded": 0}

        left = token_hours_left(self.s)
        if left is not None and left < 30:
            # прогон раз в сутки: если до отзыва < 30 ч, завтрашний прогон уже не загрузит
            toast("YouTube: обнови токен",
                  f"Токен истекает через ~{max(left, 0):.0f} ч. Запусти: ./.venv/Scripts/shorts.exe auth "
                  "и выбери свой канал")

        target = videos or self.s.auto_videos_per_run
        backlog = len(self.db.clips(status="rendered"))
        if upload and backlog >= self.daily_upload_limit() * 2:
            # при разгоне грузим мало — не копим очередь, иначе клипы устаревают, пока ждут
            log.info("В очереди уже %d клипов (лимит %d/день) — новые видео сегодня не нарезаю",
                     backlog, self.daily_upload_limit())
            target = 0
        picks = []
        if target > 0:
            log.info("Ищу видео в источниках из %s...", sources_file)
            picks = discover(self.s, self.db, sources_file)
            if not picks:
                log.info("Новых подходящих видео нет")
        done = clips = 0
        for p in picks:
            if done >= target:
                break
            log.info("▶ [%s] %s (x%.2f от обычного)", p.source, p.title[:80], p.relative)
            try:
                ids = self.process(p.url, max_clips=p.opts.get("max_clips"), category_id=p.opts.get("category_id"))
            except Skip as e:
                log.info("Пропуск: %s", e)
                continue
            except Exception:
                log.exception("Не удалось обработать %s", p.url)
                continue
            mark_used(self.s, p.source)
            done += 1
            clips += len(ids)
        uploaded = []
        if upload:
            try:
                uploaded = self.upload_pending()
            except Exception as e:  # чаще всего — отозванный токен; клипы остаются в очереди
                log.error("Загрузка не удалась: %s", e)
                toast("Chat Was Right: загрузка остановлена",
                      "Токен YouTube истёк или отозван. Запусти: .venv\\Scripts\\shorts.exe auth — "
                      "клипы в очереди загрузятся следующим прогоном")
        log.info("Итог прогона: видео %d, новых клипов %d, загружено %d, в очереди %d",
                 done, clips, len(uploaded), len(self.db.clips(status="rendered")))
        return {"videos": done, "clips": clips, "uploaded": len(uploaded)}

    # ---------- автоматический режим (старый: все новые видео источников) ----------

    def watch_once(self, sources_file: Path, upload: bool = False) -> None:
        cfg = yaml.safe_load(sources_file.read_text("utf-8")) or {}
        defaults = cfg.get("defaults") or {}
        for src in cfg.get("sources") or []:
            opts = {**defaults, **src}
            name = opts.get("name") or opts["url"]
            try:
                urls = dl.list_entries(opts["url"], self.s, int(opts.get("lookback", 3)))
            except Exception as e:
                log.warning("Источник %s недоступен: %s", name, e)
                continue
            log.info("Источник %s: %d последних видео", name, len(urls))
            for u in urls:
                row = self.db.video_by_url(u)
                if row and row["status"] in ("done", "skipped"):
                    continue
                try:
                    self.process(u, max_clips=opts.get("max_clips"), category_id=opts.get("category_id"))
                except Skip as e:
                    log.info("Пропуск: %s", e)
                except Exception:
                    log.exception("Не удалось обработать %s", u)
        if upload:
            self.upload_pending()
