"""SQLite-состояние: какие видео обработаны, какие клипы нарезаны/загружены."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id          TEXT PRIMARY KEY,           -- <extractor>_<id>
    url         TEXT NOT NULL,
    title       TEXT,
    channel     TEXT,
    duration    REAL,
    status      TEXT NOT NULL DEFAULT 'new', -- new|downloaded|transcribed|analyzed|done|skipped|failed
    error       TEXT,
    created_at  REAL,
    updated_at  REAL
);
CREATE INDEX IF NOT EXISTS idx_videos_url ON videos(url);

CREATE TABLE IF NOT EXISTS clips (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id     TEXT NOT NULL REFERENCES videos(id),
    start        REAL NOT NULL,
    end          REAL NOT NULL,
    score        REAL,
    llm_score    REAL,
    audio_score  REAL,
    heat_score   REAL,
    category     TEXT,
    hook         TEXT,
    reason       TEXT,
    title        TEXT,
    description  TEXT,
    tags         TEXT,                      -- JSON list
    language     TEXT,
    category_id  TEXT,
    file_path    TEXT,
    status       TEXT NOT NULL DEFAULT 'candidate', -- candidate|rendered|uploaded|failed
    youtube_id   TEXT,
    publish_at   TEXT,                      -- ISO-8601 UTC
    error        TEXT,
    created_at   REAL,
    updated_at   REAL
);
CREATE INDEX IF NOT EXISTS idx_clips_status ON clips(status);
"""

CLIP_COLUMNS = {
    "start", "end", "score", "llm_score", "audio_score", "heat_score", "category", "hook",
    "reason", "title", "description", "tags", "language", "category_id", "file_path",
    "status", "youtube_id", "publish_at", "error",
    "channel_id", "uploaded_at", "hook_text",
}
# колонки, добавленные после первой версии схемы: (имя, тип) — досоздаются в существующей базе
MIGRATIONS = [("channel_id", "TEXT"), ("uploaded_at", "REAL"), ("hook_text", "TEXT")]


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # одно соединение на процесс; discovery читает базу из нескольких потоков — всё под блокировкой
        self.lock = threading.RLock()
        self.conn.executescript(SCHEMA)
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(clips)").fetchall()}
        with self.conn:
            for name, typ in MIGRATIONS:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE clips ADD COLUMN {name} {typ}")

    # ---- videos ----
    def upsert_video(self, key: str, url: str, info: dict[str, Any]) -> None:
        now = time.time()
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO videos(id, url, title, channel, duration, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET url=excluded.url, title=excluded.title,
                       channel=excluded.channel, duration=excluded.duration, updated_at=excluded.updated_at""",
                (key, url, info.get("title"), info.get("channel") or info.get("uploader"),
                 info.get("duration"), now, now),
            )

    def set_video_status(self, key: str, status: str, error: str | None = None) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE videos SET status=?, error=?, updated_at=? WHERE id=?",
                (status, error, time.time(), key),
            )

    def _one(self, sql: str, args: tuple = ()) -> sqlite3.Row | None:
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def get_video(self, key: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM videos WHERE id=?", (key,))

    def video_by_url(self, url: str) -> sqlite3.Row | None:
        return self._one("SELECT * FROM videos WHERE url=?", (url,))

    def get_clip(self, clip_id: int) -> sqlite3.Row | None:
        return self._one("SELECT * FROM clips WHERE id=?", (clip_id,))

    # ---- clips ----
    def add_clip(self, video_id: str, **fields: Any) -> int:
        fields = {k: v for k, v in fields.items() if k in CLIP_COLUMNS}
        now = time.time()
        cols = ["video_id", *fields.keys(), "created_at", "updated_at"]
        vals = [video_id, *fields.values(), now, now]
        with self.lock, self.conn:
            cur = self.conn.execute(
                f"INSERT INTO clips({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals
            )
        return int(cur.lastrowid)

    def update_clip(self, clip_id: int, **fields: Any) -> None:
        bad = set(fields) - CLIP_COLUMNS
        if bad:
            raise ValueError(f"unknown clip columns: {bad}")
        fields["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.lock, self.conn:
            self.conn.execute(f"UPDATE clips SET {sets} WHERE id=?", (*fields.values(), clip_id))

    def clips(self, status: str | None = None, video_id: str | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM clips WHERE 1=1", []
        if status:
            q += " AND status=?"
            args.append(status)
        if video_id:
            q += " AND video_id=?"
            args.append(video_id)
        q += " ORDER BY score DESC, id"
        with self.lock:
            return self.conn.execute(q, args).fetchall()

    def delete_unpublished_clips(self, video_id: str) -> None:
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM clips WHERE video_id=? AND status != 'uploaded'", (video_id,))

    def uploads_since(self, channel_id: str, since_ts: float) -> int:
        row = self._one("SELECT COUNT(*) FROM clips WHERE status='uploaded' AND channel_id=? AND uploaded_at>=?",
                        (channel_id, since_ts))
        return int(row[0]) if row else 0

    def last_publish_at(self, channel_id: str | None = None) -> str | None:
        if channel_id:
            row = self._one("SELECT MAX(publish_at) FROM clips WHERE status='uploaded' AND publish_at IS NOT NULL "
                            "AND channel_id=?", (channel_id,))
        else:
            row = self._one("SELECT MAX(publish_at) FROM clips WHERE status='uploaded' AND publish_at IS NOT NULL")
        return row[0] if row else None
