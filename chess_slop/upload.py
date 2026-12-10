"""Загрузка длинного ролика на шахматный канал: отдельный токен, главы в описании, своя обложка.

Токен канала Nerfed Chess — token_chess.json (у клипового канала свой token.json, их не путаем),
время входа — data/chess/youtube_auth.json. Перед загрузкой сверяем название канала.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shorts_slop.config import Settings

CHANNEL_TITLE = "Nerfed Chess"
CATEGORY_GAMING = "20"
HASHTAGS = "#chess #stockfish #chessbut"


def chess_settings() -> Settings:
    s = Settings.from_env()
    return replace(s, youtube_token=Path("token_chess.json"), data_dir=s.data_dir / "chess")


def auth() -> None:
    from shorts_slop.uploader import channel_title, get_credentials, token_hours_left

    s = chess_settings()
    creds = get_credentials(s, interactive=True, force=True)
    title = channel_title(creds)
    print(f"Вход выполнен, канал: {title}")
    if title != CHANNEL_TITLE:
        print(f"!! Ожидался канал «{CHANNEL_TITLE}». Повторите auth и выберите его в списке каналов.")
    left = token_hours_left(s)
    if left is not None:
        print(f"Токен действует ~{left / 24:.1f} дн. (режим Testing)")


def _ts(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def chapters(ep: dict, script: dict, work: Path) -> list[str]:
    """Главы YouTube: 0:00 + начало каждого раунда + итог (тайминги из таймлайна рендера, TTS из кеша)."""
    if ep.get("variant") == "multiverse":
        chapters_out = []
        previous = -10
        for start, label in json.loads((work / "chapters.json").read_text("utf-8")):
            if int(start) >= previous + 10:
                chapters_out.append(f"{_ts(start)} {label}")
                previous = int(start)
        return chapters_out

    from chess_slop.render import Renderer

    r = Renderer(ep, script, work)
    who = {"bomb": "The bomb pawns", "villain": "Endgame"}.get(ep.get("variant"), "The alien")
    out = [f"0:00 {who} vs Stockfish"]
    for s in r.segs:
        if s.kind == "card" and s.title.startswith("ROUND"):
            rnd = ep["rounds"][s.rnd]
            what = "full power" if s.rnd == 0 else rnd["nerf"].replace("·", "+")
            out.append(f"{_ts(s.start)} Round {rnd['no']} — {what}")
        elif s.kind == "card" and s.title == "FINAL SCORE":
            out.append(f"{_ts(s.start)} Final score")
    return out


def build_description(ep: dict, script: dict, work: Path) -> str:
    parts = [script.get("description", "").strip(), "", *chapters(ep, script, work), "",
             "Every game is real: White's moves are picked by a program, Black is played by Stockfish.",
             "", HASHTAGS]
    return "\n".join(parts)[:4900]


def upload(work: Path, publish_in_min: int = 20, publish_at: datetime | None = None) -> str:
    from shorts_slop.uploader import channel_title, get_credentials, upload_video

    done = work / "upload.json"
    if done.exists():
        info = json.loads(done.read_text("utf-8"))
        print(f"Уже загружено: https://youtu.be/{info['video_id']}")
        return info["video_id"]
    s = chess_settings()
    creds = get_credentials(s)
    title_ch = channel_title(creds)
    if title_ch != CHANNEL_TITLE:
        raise RuntimeError(f"Токен от канала «{title_ch}», а нужен «{CHANNEL_TITLE}» — выполните auth")
    ep = json.loads((work / "episode.json").read_text("utf-8"))
    script = json.loads((work / "script.json").read_text("utf-8"))
    desc = build_description(ep, script, work)
    title = script["title"][:100]
    tags = [t for t in script.get("tags", []) if len(t) < 60][:20]
    publish_at = publish_at or datetime.now(timezone.utc) + timedelta(minutes=publish_in_min)
    print(f"Загружаю «{title}» → {CHANNEL_TITLE}, публикация {publish_at.astimezone():%d.%m %H:%M}")
    vid = upload_video(creds, work / "video.mp4", title, desc, tags, CATEGORY_GAMING,
                       privacy="private", publish_at=publish_at, language="en")
    done.write_text(json.dumps({"video_id": vid, "title": title, "publish_at": publish_at.isoformat()},
                               ensure_ascii=False), "utf-8")
    print(f"Видео: https://youtu.be/{vid}")
    set_thumbnail(work, vid, creds)
    return vid


def set_thumbnail(work: Path, video_id: str | None = None, creds=None) -> bool:
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    from shorts_slop.uploader import _youtube, get_credentials

    creds = creds or get_credentials(chess_settings())
    video_id = video_id or json.loads((work / "upload.json").read_text("utf-8"))["video_id"]
    thumb = work / "thumbnail.jpg"
    try:
        _youtube(creds).thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(thumb), mimetype="image/jpeg")).execute()
        print("Обложка установлена")
        return True
    except HttpError as e:
        print(f"!! Обложку поставить не удалось ({e.resp.status}): {e._get_reason()}\n"
              "   Обычно это значит, что канал не подтверждён по телефону. После подтверждения: "
              "python -m chess_slop thumb data/chess/ep1")
        return False
