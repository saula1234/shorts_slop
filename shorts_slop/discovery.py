"""Автоматический выбор видео для нарезки.

Для каждого источника из sources.yaml берём последние `lookback` записей, получаем их просмотры и дату,
считаем «скорость» = просмотры в час с публикации и сравниваем с медианой этого же источника:
1.0 = обычное видео стримера, 3.0 = зашло втрое лучше обычного. Так стример с 100K просмотров
не проигрывает Спиду с 10M, а внутри одного канала выбирается то, что реально выстрелило.

Порядок источников — по кругу (кто дольше не обрабатывался — первый), чтобы канал не стал
нарезками одного стримера. Состояние круга — data/auto_state.json.
"""
from __future__ import annotations

import json
import logging
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shorts_slop import download as dl
from shorts_slop.config import Settings
from shorts_slop.db import DB

log = logging.getLogger(__name__)

DONE_STATUSES = {"done", "skipped", "failed"}


@dataclass
class Pick:
    url: str
    source: str
    title: str
    views: int
    age_hours: float
    velocity: float          # просмотров в час
    relative: float          # velocity / медиана источника
    opts: dict[str, Any] = field(default_factory=dict)


def _published_ts(info: dict[str, Any]) -> float | None:
    for key in ("release_timestamp", "timestamp"):
        if info.get(key):
            return float(info[key])
    if info.get("upload_date"):
        return datetime.strptime(info["upload_date"], "%Y%m%d").replace(tzinfo=timezone.utc).timestamp()
    return None


def _scan_source(settings: Settings, db: DB, src: dict[str, Any]) -> list[Pick]:
    name = src.get("name") or src["url"]
    lookback = int(src.get("lookback", 5))
    max_age_h = float(src.get("max_age_days", settings.auto_max_age_days)) * 24
    try:
        entries = dl.list_entries_meta(src["url"], settings, lookback)
    except Exception as e:
        log.warning("Источник %s недоступен: %s", name, str(e).splitlines()[0][:200])
        return []

    probed: list[Pick] = []
    velocities: list[float] = []
    for e in entries:
        if e.get("live_status") in ("is_live", "is_upcoming", "post_live"):
            continue
        dur = e.get("duration") or 0
        if dur and not (settings.min_source_duration <= dur <= settings.max_source_hours * 3600):
            continue
        try:
            info = dl.probe(e["url"], settings)
        except Exception as ex:
            log.debug("probe %s: %s", e["url"], ex)
            continue
        if info.get("live_status") in ("is_live", "is_upcoming", "post_live"):
            continue
        ts = _published_ts(info)
        views = int(info.get("view_count") or e.get("view_count") or 0)
        if ts is None or not views:
            continue
        age_h = max((time.time() - ts) / 3600, 6.0)  # первые часы скорость нестабильна
        vel = views / age_h
        velocities.append(vel)  # медиана — по всем свежим видео, в т.ч. уже обработанным
        if age_h > max_age_h:
            continue
        row = db.video_by_url(e["url"]) or db.get_video(dl.video_key(info))
        if row and row["status"] in DONE_STATUSES:
            continue
        probed.append(Pick(url=e["url"], source=name, title=info.get("title") or "", views=views,
                           age_hours=round(age_h, 1), velocity=round(vel, 1), relative=0.0, opts=src))
    if not probed:
        return []
    med = statistics.median(velocities) if velocities else 1.0
    for p in probed:
        p.relative = round(p.velocity / med, 2) if med else 1.0
    probed.sort(key=lambda p: p.relative, reverse=True)
    return probed


def _state_path(settings: Settings) -> Path:
    return settings.data_dir / "auto_state.json"


def load_state(settings: Settings) -> dict[str, float]:
    p = _state_path(settings)
    return json.loads(p.read_text("utf-8")) if p.exists() else {}


def mark_used(settings: Settings, source: str) -> None:
    state = load_state(settings)
    state[source] = time.time()
    _state_path(settings).write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")


def discover(settings: Settings, db: DB, sources_file: Path) -> list[Pick]:
    """Кандидаты в порядке обработки: по одному лучшему видео от источника, источники по кругу,
    затем остальные видео по относительной популярности."""
    import yaml

    cfg = yaml.safe_load(sources_file.read_text("utf-8")) or {}
    defaults = cfg.get("defaults") or {}
    sources = [{**defaults, **s} for s in cfg.get("sources") or []]
    with ThreadPoolExecutor(max_workers=6) as ex:
        per_source = list(ex.map(lambda s: _scan_source(settings, db, s), sources))

    state = load_state(settings)
    firsts = [ps[0] for ps in per_source if ps]
    # кто дольше не использовался — первым; при равенстве — кто сильнее выстрелил
    firsts.sort(key=lambda p: (state.get(p.source, 0.0), -p.relative))
    rest = sorted((p for ps in per_source for p in ps[1:]), key=lambda p: p.relative, reverse=True)
    picks = firsts + rest
    for p in picks[:10]:
        log.info("  кандидат: [%s] x%.2f от обычного, %s просм., %.0f ч назад — %s",
                 p.source, p.relative, f"{p.views:,}".replace(",", " "), p.age_hours, p.title[:70])
    return picks
