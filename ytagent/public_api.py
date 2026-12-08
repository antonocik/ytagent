from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")


class PublicAPIError(RuntimeError):
    """Raised when a read-only YouTube Data API call fails."""


def _friendly(exc: Exception) -> str:
    status = getattr(getattr(exc, "resp", None), "status", None)
    raw = getattr(exc, "content", b"")
    message = ""
    try:
        payload = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        message = ((payload.get("error") or {}).get("message") or "").strip()
    except (ValueError, AttributeError):
        message = str(exc).strip()
    lowered = message.lower()
    if "api key not valid" in lowered or "invalid api key" in lowered:
        return "API key tidak valid. Salin ulang dari Google Cloud → Credentials → API key."
    if "quota" in lowered:
        return "Kuota harian YouTube API habis. Coba lagi besok atau pakai project lain."
    if "accessnotconfigured" in lowered or "has not been used" in lowered:
        return "YouTube Data API v3 belum aktif di project ini. Klik 'Aktifkan YouTube Data API v3'."
    if status == 403:
        return f"Akses ditolak YouTube API: {message or 'periksa API key dan pembatasan key'}"
    if status == 400:
        return f"Permintaan ditolak YouTube API: {message or 'parameter tidak valid'}"
    return f"YouTube API gagal: {message or exc}"


def _channel_view(item: dict[str, Any]) -> dict[str, Any]:
    snippet = item.get("snippet") or {}
    stats = item.get("statistics") or {}
    details = item.get("contentDetails") or {}
    thumbs = snippet.get("thumbnails") or {}
    thumb = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
    uploads = ((details.get("relatedPlaylists") or {}).get("uploads")) or ""
    return {
        "id": item.get("id", ""),
        "title": snippet.get("title", ""),
        "description": snippet.get("description", ""),
        "thumbnail": thumb,
        "subscribers": stats.get("subscriberCount"),
        "videos": stats.get("videoCount"),
        "views": stats.get("viewCount"),
        "uploads": uploads,
        "url": f"https://www.youtube.com/channel/{item.get('id', '')}",
    }


def _video_view(item: dict[str, Any]) -> dict[str, Any]:
    snippet = item.get("snippet") or {}
    stats = item.get("statistics") or {}
    details = item.get("contentDetails") or {}
    thumbs = snippet.get("thumbnails") or {}
    thumb = (thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
    return {
        "id": item.get("id", ""),
        "title": snippet.get("title", ""),
        "description": snippet.get("description", ""),
        "published_at": snippet.get("publishedAt", ""),
        "views": stats.get("viewCount"),
        "likes": stats.get("likeCount"),
        "comments": stats.get("commentCount"),
        "duration": details.get("duration", ""),
        "thumbnail": thumb,
        "url": f"https://www.youtube.com/watch?v={item.get('id', '')}",
    }


def parse_channel_query(query: str) -> tuple[str, str]:
    raw = (query or "").strip()
    if not raw:
        raise PublicAPIError("Isi URL channel, @handle, atau ID channel.")
    parsed = urlparse(raw if "://" in raw else "")
    if parsed.netloc:
        host = parsed.netloc.lower().removeprefix("www.").removeprefix("m.")
        if not host.endswith("youtube.com"):
            raise PublicAPIError("Itu bukan URL YouTube.")
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] == "channel":
            return "id", parts[1]
        if parts and parts[0].startswith("@"):
            return "handle", parts[0][1:]
        if len(parts) >= 2 and parts[0] in ("c", "user"):
            return "username", parts[1]
        raise PublicAPIError("URL tidak dikenali. Pakai /channel/UC…, /@handle, /c/nama, atau /user/nama.")
    if CHANNEL_ID_RE.match(raw):
        return "id", raw
    if raw.startswith("@"):
        return "handle", raw[1:]
    return "search", raw


class PublicYouTube:
    """Read-only YouTube Data API access with an API key (no OAuth)."""

    def __init__(self, api_key: str, service: Any = None) -> None:
        if not api_key:
            raise PublicAPIError("YouTube API key kosong.")
        self.api_key = api_key
        self._service = service

    @property
    def service(self) -> Any:
        if self._service is None:
            from googleapiclient.discovery import build

            self._service = build("youtube", "v3", developerKey=self.api_key, cache_discovery=False)
        return self._service

    def _execute(self, request: Any) -> dict[str, Any]:
        try:
            return request.execute()
        except Exception as exc:  # googleapiclient raises HttpError
            raise PublicAPIError(_friendly(exc)) from exc

    def verify(self) -> None:
        response = self._execute(self.service.videos().list(part="id", id="dQw4w9WgXcQ"))
        if "items" not in response:
            raise PublicAPIError("Respons YouTube API tidak dikenali.")

    def resolve_channel(self, query: str) -> dict[str, Any]:
        kind, value = parse_channel_query(query)
        if kind == "search":
            found = self._execute(
                self.service.search().list(part="snippet", q=value, type="channel", maxResults=1)
            )
            items = found.get("items") or []
            if not items:
                raise PublicAPIError(f"Channel '{value}' tidak ditemukan.")
            kind, value = "id", items[0]["snippet"]["channelId"]
        params: dict[str, Any] = {"part": "snippet,statistics,contentDetails", "maxResults": 1}
        if kind == "id":
            params["id"] = value
        elif kind == "handle":
            params["forHandle"] = value
        else:
            params["forUsername"] = value
        response = self._execute(self.service.channels().list(**params))
        items = response.get("items") or []
        if not items:
            raise PublicAPIError("Channel tidak ditemukan.")
        return _channel_view(items[0])

    def channel_videos(self, uploads: str, max_results: int = 12) -> list[dict[str, Any]]:
        if not uploads:
            return []
        limit = max(1, min(int(max_results), 50))
        listing = self._execute(
            self.service.playlistItems().list(part="contentDetails", playlistId=uploads, maxResults=limit)
        )
        ids = [(item.get("contentDetails") or {}).get("videoId", "") for item in listing.get("items") or []]
        ids = [video_id for video_id in ids if video_id]
        if not ids:
            return []
        details = self._execute(
            self.service.videos().list(
                part="snippet,statistics,contentDetails", id=",".join(ids), maxResults=len(ids)
            )
        )
        by_id = {item.get("id"): item for item in details.get("items") or []}
        return [_video_view(by_id[video_id]) for video_id in ids if video_id in by_id]


__all__ = ["PublicAPIError", "PublicYouTube", "parse_channel_query"]
