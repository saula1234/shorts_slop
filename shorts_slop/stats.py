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

    @property
    def is_live(self) -> bool:
        return self.state == "public"


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch(settings: Settings, db: DB) -> list[ClipStats]:
    from shorts_slop.uploader import _youtube, get_credentials

    with db.lock:
        rows = db.conn.execute(
            """SELECT c.id, c.youtube_id, c.title, c.category, c.start, c.end, c.publish_at, v.channel
               FROM clips c LEFT JOIN videos v ON v.id = c.video_id
               WHERE c.status='uploaded' AND c.youtube_id IS NOT NULL ORDER BY c.id"""
        ).fetchall()
    if not rows:
        return []
    out = {r["youtube_id"]: ClipStats(
        clip_id=r["id"], youtube_id=r["youtube_id"], title=r["title"] or "", streamer=r["channel"] or "?",
        category=r["category"] or "", duration=(r["end"] - r["start"]), state="deleted",
        published=_parse_dt(r["publish_at"]),
    ) for r in rows}

    yt = _youtube(get_credentials(settings))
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


def save_snapshot(settings: Settings, items: list[ClipStats]) -> Path:
    path = settings.data_dir / "stats_history.csv"
    new = not path.exists()
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["ts", "clip_id", "youtube_id", "streamer", "views", "likes", "comments", "state", "age_restricted"])
        for s in items:
            w.writerow([ts, s.clip_id, s.youtube_id, s.streamer, s.views, s.likes, s.comments, s.state, int(s.age_restricted)])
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
        rows.append({"streamer": name, "clips": len(g), "total": sum(views),
                     "median": int(statistics.median(views)), "best": max(views),
                     "likes": sum(s.likes for s in g)})
    return sorted(rows, key=lambda r: r["median"], reverse=True)
