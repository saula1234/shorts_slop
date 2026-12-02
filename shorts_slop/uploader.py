"""Загрузка на YouTube через Data API v3 (OAuth, resumable upload, отложенная публикация)."""
from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shorts_slop.config import Settings

log = logging.getLogger(__name__)

ANALYTICS_SCOPE = "https://www.googleapis.com/auth/yt-analytics.readonly"
SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    ANALYTICS_SCOPE,  # досматриваемость для `shorts stats`; у старых токенов его нет — нужен `shorts auth`
]
RETRIABLE_STATUS = {500, 502, 503, 504}
QUOTA_REASONS = {"quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded", "rateLimitExceeded"}


class QuotaExceeded(RuntimeError):
    pass


def get_credentials(settings: Settings, interactive: bool = False, force: bool = False):
    """force=True (команда `shorts auth`) — всегда новый вход в браузере: иначе при живом токене
    новые разрешения (например, аналитика) не запросить, а срок жизни токена не продлить."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_path = settings.youtube_token
    creds = None
    if token_path.exists() and not force:
        # без явных scopes: берём те, что реально выданы при входе. Иначе обновление токена,
        # выданного до добавления нового разрешения, могло бы упасть на invalid_scope.
        creds = Credentials.from_authorized_user_file(str(token_path))
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token_path.write_text(creds.to_json(), "utf-8")
            return creds
        except Exception as e:
            log.warning("Не удалось обновить токен: %s", e)
    if not interactive:
        raise RuntimeError("Нет валидного токена YouTube — выполните `shorts auth`")
    secrets = settings.youtube_client_secrets
    if not secrets.exists():
        raise RuntimeError(f"Нет {secrets}: скачайте OAuth client (Desktop app) из Google Cloud Console")
    kind = next(iter(json.loads(secrets.read_text("utf-8"))), "")
    if kind != "installed":
        raise RuntimeError(
            f"{secrets} — OAuth-клиент типа '{kind}', а нужен 'Desktop app' (в JSON ключ 'installed'). "
            "Создайте новый клиент: Google Auth Platform → Clients → Create client → Desktop app"
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    token_path.write_text(creds.to_json(), "utf-8")
    mark_authorized(settings)
    return creds


# ---------- срок жизни токена ----------
# Пока OAuth-приложение в режиме Testing, Google отзывает refresh token через 7 дней после входа.
# token.json перезаписывается при каждом обновлении access token, поэтому время входа храним отдельно.
TESTING_TOKEN_DAYS = 7


def _auth_file(settings: Settings) -> Path:
    return settings.data_dir / "youtube_auth.json"


def mark_authorized(settings: Settings, when: datetime | None = None) -> None:
    when = when or datetime.now(timezone.utc)
    _auth_file(settings).parent.mkdir(parents=True, exist_ok=True)
    _auth_file(settings).write_text(json.dumps({"authorized_at": when.isoformat()}), "utf-8")


def token_hours_left(settings: Settings) -> float | None:
    """Сколько часов осталось до отзыва токена (режим Testing). None — время входа неизвестно."""
    path = _auth_file(settings)
    if not path.exists():
        return None
    at = datetime.fromisoformat(json.loads(path.read_text("utf-8"))["authorized_at"])
    return TESTING_TOKEN_DAYS * 24 - (datetime.now(timezone.utc) - at).total_seconds() / 3600


def _youtube(creds):
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def has_scope(creds, scope: str) -> bool:
    return scope in (getattr(creds, "scopes", None) or [])


def analytics_client(creds):
    from googleapiclient.discovery import build

    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)


def my_channel_id(creds) -> str:
    items = _youtube(creds).channels().list(part="id", mine=True).execute().get("items") or []
    return items[0]["id"] if items else ""


def channel_title(creds) -> str:
    resp = _youtube(creds).channels().list(part="snippet", mine=True).execute()
    items = resp.get("items") or []
    return items[0]["snippet"]["title"] if items else "(канал не найден)"


def _reason(err) -> str:
    try:
        return json.loads(err.content)["error"]["errors"][0]["reason"]
    except Exception:
        return ""


def upload_video(creds, file_path: Path, title: str, description: str, tags: list[str],
                 category_id: str, privacy: str = "private", publish_at: datetime | None = None,
                 language: str | None = None) -> str:
    import httplib2
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    status: dict[str, Any] = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
    if publish_at:
        status["privacyStatus"] = "private"  # обязательное условие для publishAt
        status["publishAt"] = publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    snippet: dict[str, Any] = {"title": title, "description": description, "tags": tags,
                               "categoryId": str(category_id)}
    if language:
        snippet["defaultLanguage"] = language
        snippet["defaultAudioLanguage"] = language

    media = MediaFileUpload(str(file_path), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    request = _youtube(creds).videos().insert(
        part="snippet,status", body={"snippet": snippet, "status": status}, media_body=media
    )

    response, attempt = None, 0
    while response is None:
        try:
            _, response = request.next_chunk()
        except HttpError as e:
            reason = _reason(e)
            if reason in QUOTA_REASONS:
                raise QuotaExceeded(reason) from e
            if e.resp.status not in RETRIABLE_STATUS or attempt >= 5:
                raise
            attempt += 1
        except (OSError, httplib2.HttpLib2Error):
            if attempt >= 5:
                raise
            attempt += 1
        else:
            continue
        delay = min(60, 2 ** attempt + random.random())
        log.warning("Ошибка загрузки, повтор через %.0f c (попытка %d)", delay, attempt)
        time.sleep(delay)

    if "id" not in response:
        raise RuntimeError(f"Неожиданный ответ YouTube: {response}")
    return response["id"]
