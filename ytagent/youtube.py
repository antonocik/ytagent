from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

QUOTA_COST = {"list": 1, "update": 50, "upload": 1600, "thumbnail": 50}
DAILY_QUOTA = 10_000
MAX_TITLE = 100
MAX_DESCRIPTION = 5_000
MAX_TAGS_CHARS = 500


class YouTubeError(RuntimeError):
    """Raised when the YouTube API call cannot be completed."""


class OwnershipError(YouTubeError):
    """Raised when a video does not belong to the authenticated channel."""


@dataclass
class Video:
    id: str
    title: str
    description: str = ""
    tags: list[str] = field(default_factory=list)
    category_id: str = "22"
    privacy: str = "private"
    publish_at: str | None = None
    channel_id: str = ""
    upload_status: str = ""
    duration: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def _to_video(resource: dict[str, Any]) -> Video:
    snippet = resource.get("snippet") or {}
    status = resource.get("status") or {}
    details = resource.get("contentDetails") or {}
    return Video(
        id=resource.get("id", ""),
        title=snippet.get("title", ""),
        description=snippet.get("description", ""),
        tags=list(snippet.get("tags") or []),
        category_id=str(snippet.get("categoryId", "22")),
        privacy=status.get("privacyStatus", "private"),
        publish_at=status.get("publishAt"),
        channel_id=snippet.get("channelId", ""),
        upload_status=status.get("uploadStatus", ""),
        duration=details.get("duration", ""),
        raw=resource,
    )


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise YouTubeError("publish_at must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class ServiceLike(Protocol):  # pragma: no cover - structural typing only
    def videos(self) -> Any: ...
    def channels(self) -> Any: ...
    def playlistItems(self) -> Any: ...
    def thumbnails(self) -> Any: ...


class YouTubeClient:
    """Thin, ownership-aware wrapper around the YouTube Data API v3."""

    def __init__(self, service: ServiceLike, store: Any = None, channel_id: str | None = None) -> None:
        self.service = service
        self.store = store
        self._channel_id = channel_id

    # --- auth ------------------------------------------------------------
    @classmethod
    def from_account(cls, settings: Any, account: str = "default", store: Any = None) -> "YouTubeClient":
        token_path = settings.token_path(account)
        if not token_path.exists():
            raise YouTubeError(f"no token for account '{account}'. Run: ytagent auth --account {account}")
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials.from_authorized_user_file(str(token_path), None)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token_path.write_text(creds.to_json())
            os.chmod(token_path, 0o600)
        service = build("youtube", "v3", credentials=creds, cache_discovery=False)
        return cls(service, store=store)

    @classmethod
    def authorize(cls, settings: Any, account: str = "default") -> Path:
        from google_auth_oauthlib.flow import InstalledAppFlow

        from .config import SCOPES

        if not settings.client_secrets.exists():
            raise YouTubeError(f"OAuth client secrets not found: {settings.client_secrets}")
        flow = InstalledAppFlow.from_client_secrets_file(str(settings.client_secrets), SCOPES)
        try:
            creds = flow.run_local_server(port=0, open_browser=False)
        except Exception:
            creds = flow.run_console()
        settings.token_dir.mkdir(parents=True, exist_ok=True)
        token_path = settings.token_path(account)
        token_path.write_text(creds.to_json())
        os.chmod(token_path, 0o600)
        return token_path

    # --- read ------------------------------------------------------------
    @property
    def channel_id(self) -> str:
        if not self._channel_id:
            response = self.service.channels().list(part="id", mine=True).execute()
            items = response.get("items") or []
            if not items:
                raise YouTubeError("authenticated account has no YouTube channel")
            self._channel_id = items[0]["id"]
            self._charge(QUOTA_COST["list"])
        return self._channel_id

    def my_channel(self) -> dict[str, Any]:
        response = self.service.channels().list(part="snippet,statistics,contentDetails", mine=True).execute()
        items = response.get("items") or []
        if not items:
            raise YouTubeError("authenticated account has no YouTube channel")
        self._charge(QUOTA_COST["list"])
        channel = items[0]
        self._channel_id = channel["id"]
        return channel

    def list_my_videos(self, max_results: int = 50) -> list[Video]:
        channel = self.service.channels().list(part="contentDetails", mine=True).execute()
        items = channel.get("items") or []
        if not items:
            raise YouTubeError("authenticated account has no YouTube channel")
        uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        self._charge(QUOTA_COST["list"])

        video_ids: list[str] = []
        page_token = None
        while len(video_ids) < max_results:
            response = (
                self.service.playlistItems()
                .list(
                    part="contentDetails",
                    playlistId=uploads,
                    maxResults=min(50, max_results - len(video_ids)),
                    pageToken=page_token,
                )
                .execute()
            )
            self._charge(QUOTA_COST["list"])
            for item in response.get("items") or []:
                video_ids.append(item["contentDetails"]["videoId"])
            page_token = response.get("nextPageToken")
            if not page_token:
                break
        return self.get_videos(video_ids)

    def get_videos(self, video_ids: list[str]) -> list[Video]:
        videos: list[Video] = []
        for start in range(0, len(video_ids), 50):
            batch = video_ids[start : start + 50]
            response = (
                self.service.videos().list(part="snippet,status,contentDetails", id=",".join(batch)).execute()
            )
            self._charge(QUOTA_COST["list"])
            videos.extend(_to_video(item) for item in response.get("items") or [])
        return videos

    def get_video(self, video_id: str) -> Video:
        found = self.get_videos([video_id])
        if not found:
            raise YouTubeError(f"video not found: {video_id}")
        return found[0]

    # --- write -----------------------------------------------------------
    def update_metadata(
        self,
        video_id: str,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        category_id: str | None = None,
        privacy: str | None = None,
    ) -> Video:
        current = self.assert_owned(video_id)
        snippet = {
            "title": _clip(title if title is not None else current.title, MAX_TITLE),
            "description": _clip(
                description if description is not None else current.description, MAX_DESCRIPTION
            ),
            "tags": list(tags if tags is not None else current.tags),
            "categoryId": str(category_id or current.category_id),
        }
        parts = ["snippet"]
        body: dict[str, Any] = {"id": video_id, "snippet": snippet}
        if privacy:
            parts.append("status")
            status: dict[str, Any] = {"privacyStatus": privacy}
            if privacy == "private" and _is_future(current.publish_at):
                status["publishAt"] = current.publish_at
            body["status"] = status
        self._validate(snippet)
        self.service.videos().update(part=",".join(parts), body=body).execute()
        self._charge(QUOTA_COST["update"])
        return self.get_video(video_id)

    def set_schedule(self, video_id: str, publish_at: datetime) -> Video:
        if publish_at.tzinfo is None:
            raise YouTubeError("publish_at must be timezone-aware")
        if publish_at <= datetime.now(timezone.utc):
            raise YouTubeError("publish_at must be in the future")
        self.assert_owned(video_id)
        body = {
            "id": video_id,
            "status": {"privacyStatus": "private", "publishAt": _iso_utc(publish_at)},
        }
        self.service.videos().update(part="status", body=body).execute()
        self._charge(QUOTA_COST["update"])
        return self.get_video(video_id)

    def upload(
        self,
        path: str | Path,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        category_id: str | None = None,
        publish_at: datetime | None = None,
        privacy: str | None = None,
    ) -> Video:
        file_path = Path(path)
        if not file_path.is_file():
            raise YouTubeError(f"source file not found: {file_path}")
        snippet = {
            "title": _clip(title, MAX_TITLE),
            "description": _clip(description, MAX_DESCRIPTION),
            "tags": list(tags or []),
            "categoryId": str(category_id or "22"),
        }
        self._validate(snippet)
        status: dict[str, Any] = {
            "privacyStatus": "private" if publish_at else (privacy or "private"),
            "selfDeclaredMadeForKids": False,
        }
        if publish_at:
            if publish_at.tzinfo is None:
                raise YouTubeError("publish_at must be timezone-aware")
            status["publishAt"] = _iso_utc(publish_at)

        body = {"snippet": snippet, "status": status}
        media = self._media(file_path)
        request = self.service.videos().insert(
            part="snippet,status", body=body, media_body=media, notifySubscribers=True
        )
        response = None
        while response is None:
            _, response = request.next_chunk()
        self._charge(QUOTA_COST["upload"])
        if not response or "id" not in response:
            raise YouTubeError("upload finished without a video id")
        return self.get_video(response["id"])

    def set_thumbnail(self, video_id: str, path: str | Path) -> None:
        file_path = Path(path)
        if not file_path.is_file():
            raise YouTubeError(f"thumbnail not found: {file_path}")
        self.assert_owned(video_id)
        self.service.thumbnails().set(videoId=video_id, media_body=self._media(file_path)).execute()
        self._charge(QUOTA_COST["thumbnail"])

    # --- internals -------------------------------------------------------
    def _media(self, path: Path) -> Any:
        from googleapiclient.http import MediaFileUpload

        return MediaFileUpload(str(path), chunksize=8 * 1024 * 1024, resumable=True)

    def assert_owned(self, video_id: str) -> Video:
        video = self.get_video(video_id)
        if video.channel_id and video.channel_id != self.channel_id:
            raise OwnershipError(
                f"video {video_id} belongs to channel {video.channel_id}, "
                f"not the authenticated channel {self.channel_id}"
            )
        return video

    @staticmethod
    def _validate(snippet: dict[str, Any]) -> None:
        if not snippet["title"].strip():
            raise YouTubeError("title cannot be empty")
        if len(", ".join(snippet.get("tags") or [])) > MAX_TAGS_CHARS:
            raise YouTubeError(f"tags exceed {MAX_TAGS_CHARS} characters")

    def _charge(self, units: int) -> None:
        if self.store is None:
            return
        if self.store.quota_today() + units > DAILY_QUOTA:
            raise YouTubeError(
                f"YouTube quota exhausted for today ({self.store.quota_today()}/{DAILY_QUOTA} units)"
            )
        self.store.add_quota(units)


def _is_future(value: str | None) -> bool:
    if not value:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed > datetime.now(timezone.utc)


def _clip(value: str, limit: int) -> str:
    value = (value or "").strip()
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"
