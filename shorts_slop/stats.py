"""Статистика загруженных шортсов: просмотры/лайки/комментарии/статус из YouTube Data API.

videos.list стоит 1 единицу квоты за запрос до 50 роликов — на фоне 1600 за загрузку это бесплатно.
Каждый вызов дописывает снимок в data/stats_history.csv (для динамики просмотров во времени).
"""
from __future__ import annotations

import csv
import json
import statistics
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shorts_slop.config import Settings
from shorts_slop.db import DB


@dataclass
class ClipStats:
    clip_id: int
    youtube_id: str
    title: str
    streamer: str
    category: str
    duration: float
    views: int = 0
    likes: int = 0
    comments: int = 0
    state: str = ""            # public | scheduled HH:MM | private | unlisted | deleted | ...
    age_restricted: bool = False
    published: datetime | None = None
    # YouTube Analytics (появляются с задержкой ~1-2 дня; None — данных ещё нет)
    avg_view_pct: float | None = None   # средний % просмотра ролика (досматриваемость)
    avg_view_sec: float | None = None
    engaged: int | None = None          # вовлечённые просмотры (engagedViews)
    shares: int | None = None
    subs: int | None = None

    @property
    def is_live(self) -> bool:
        return self.state == "public"


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch(settings: Settings, db: DB) -> list[ClipStats]:
    """Ролики текущего канала (того, под чьим токеном работаем)."""
    from shorts_slop.uploader import _youtube, get_credentials, my_channel_id

    creds = get_credentials(settings)
    channel_id = my_channel_id(creds)
    with db.lock:
        rows = db.conn.execute(
            """SELECT c.id, c.youtube_id, c.title, c.category, c.start, c.end, c.publish_at, v.channel
               FROM clips c LEFT JOIN videos v ON v.id = c.video_id
               WHERE c.status='uploaded' AND c.youtube_id IS NOT NULL AND c.channel_id=? ORDER BY c.id""",
            (channel_id,),
        ).fetchall()
    if not rows:
        return []
    out = {r["youtube_id"]: ClipStats(
        clip_id=r["id"], youtube_id=r["youtube_id"], title=r["title"] or "", streamer=r["channel"] or "?",
        category=r["category"] or "", duration=(r["end"] - r["start"]), state="deleted",
        published=_parse_dt(r["publish_at"]),
    ) for r in rows}

    yt = _youtube(creds)
    ids = list(out)
    now = datetime.now(timezone.utc)
    for i in range(0, len(ids), 50):
        resp = yt.videos().list(part="statistics,status,contentDetails", id=",".join(ids[i:i + 50])).execute()
        for item in resp.get("items", []):
            s = out[item["id"]]
            st, status = item.get("statistics", {}), item.get("status", {})
            s.views = int(st.get("viewCount", 0))
            s.likes = int(st.get("likeCount", 0))
            s.comments = int(st.get("commentCount", 0))
            s.age_restricted = item.get("contentDetails", {}).get("contentRating", {}).get("ytRating") == "ytAgeRestricted"
            publish_at = _parse_dt(status.get("publishAt"))
            privacy = status.get("privacyStatus", "")
            if privacy == "private" and publish_at and publish_at > now:
                s.state = "scheduled " + publish_at.astimezone().strftime("%d.%m %H:%M")
            else:
                s.state = privacy
            if status.get("uploadStatus") in ("rejected", "failed", "deleted"):
                s.state = status["uploadStatus"]
    return list(out.values())


ANALYTICS_METRICS = "views,engagedViews,averageViewDuration,averageViewPercentage,shares,subscribersGained"
ENABLE_URL = ("https://console.cloud.google.com/apis/library/youtubeanalytics.googleapis.com"
              "?project=youtubeuploadjava-415009")


def fetch_analytics(settings: Settings, items: list[ClipStats]) -> str | None:
    """Дополняет items досматриваемостью из YouTube Analytics API. Возвращает текст проблемы или None.
    Показов в ленте Shorts и доли «пролистали» в API нет — только в YouTube Studio."""
    from googleapiclient.errors import HttpError

    from shorts_slop.uploader import ANALYTICS_SCOPE, analytics_client, get_credentials, has_scope

    live = [s for s in items if s.is_live]
    if not live:
        return None
    creds = get_credentials(settings)
    if not has_scope(creds, ANALYTICS_SCOPE):
        return "нет разрешения на аналитику — выполните `shorts auth` (заодно продлит токен)"
    start = min((s.published or datetime.now(timezone.utc)) for s in live).astimezone(timezone.utc).date()
    end = datetime.now(timezone.utc).date()
    by_id = {s.youtube_id: s for s in live}
    ids = list(by_id)
    try:
        api = analytics_client(creds)
        for i in range(0, len(ids), 200):
            resp = api.reports().query(
                ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
                metrics=ANALYTICS_METRICS, dimensions="video", filters="video==" + ",".join(ids[i:i + 200]),
                maxResults=200,
            ).execute()
            cols = [h["name"] for h in resp.get("columnHeaders", [])]
            for row in resp.get("rows", []) or []:
                r = dict(zip(cols, row))
                s = by_id.get(r.get("video"))
                if not s:
                    continue
                s.avg_view_pct = float(r.get("averageViewPercentage") or 0)
                s.avg_view_sec = float(r.get("averageViewDuration") or 0)
                s.engaged = int(r.get("engagedViews") or 0)
                s.shares = int(r.get("shares") or 0)
                s.subs = int(r.get("subscribersGained") or 0)
    except HttpError as e:
        text = str(e)
        if "accessNotConfigured" in text or "has not been used" in text or "disabled" in text:
            return f"YouTube Analytics API не включено в проекте Google Cloud — включите: {ENABLE_URL}"
        return f"ошибка YouTube Analytics API: {text[:200]}"
    if not any(s.avg_view_pct is not None for s in live):
        return "аналитика пока пустая — YouTube отдаёт её с задержкой ~1-2 дня после публикации"
    return None


def save_snapshot(settings: Settings, items: list[ClipStats]) -> Path:
    path = settings.data_dir / "stats_history.csv"
    if path.exists():
        with path.open(encoding="utf-8") as f:
            header = f.readline()
        if "avg_view_pct" not in header:  # файл старого формата (до колонок аналитики) — откладываем
            path.replace(path.with_name("stats_history_v1.csv"))
    new = not path.exists()
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts", "clip_id", "youtube_id", "streamer", "views", "likes", "comments", "state",
                        "age_restricted", "avg_view_pct", "avg_view_sec", "engaged", "shares", "subs"])
        for s in items:
            w.writerow([ts, s.clip_id, s.youtube_id, s.streamer, s.views, s.likes, s.comments, s.state,
                        int(s.age_restricted), s.avg_view_pct, s.avg_view_sec, s.engaged, s.shares, s.subs])
    return path


def by_streamer(items: list[ClipStats]) -> list[dict[str, Any]]:
    """Сводка по стримерам — только по уже вышедшим публично роликам."""
    groups: dict[str, list[ClipStats]] = {}
    for s in items:
        if s.is_live:
            groups.setdefault(s.streamer, []).append(s)
    rows = []
    for name, g in groups.items():
        views = [s.views for s in g]
        pcts = [s.avg_view_pct for s in g if s.avg_view_pct is not None]
        rows.append({"streamer": name, "clips": len(g), "total": sum(views),
                     "median": int(statistics.median(views)), "best": max(views),
                     "likes": sum(s.likes for s in g),
                     "avg_pct": round(statistics.mean(pcts), 1) if pcts else None})
    return sorted(rows, key=lambda r: r["median"], reverse=True)
