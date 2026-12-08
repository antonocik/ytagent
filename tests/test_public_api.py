from __future__ import annotations

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from ytagent.public_api import PublicAPIError, PublicYouTube, parse_channel_query
from ytagent.web import create_app


class _Request:
    def __init__(self, payload=None, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error

    def execute(self):
        if self.error:
            raise self.error
        return self.payload


class _Resource:
    def __init__(self, service: "_Service", name: str) -> None:
        self.service = service
        self.name = name

    def list(self, **kwargs):
        self.service.calls.append((self.name, kwargs))
        queue = self.service.responses.get(self.name, [])
        payload = queue.pop(0) if queue else {}
        return _Request(payload)


class _Service:
    def __init__(self, responses: dict[str, list[dict]]) -> None:
        self.responses = {key: list(value) for key, value in responses.items()}
        self.calls: list[tuple[str, dict]] = []

    def videos(self):
        return _Resource(self, "videos")

    def channels(self):
        return _Resource(self, "channels")

    def playlistItems(self):
        return _Resource(self, "playlistItems")

    def search(self):
        return _Resource(self, "search")


def _channel_item(channel_id: str = "UC123", uploads: str = "UU123") -> dict:
    return {
        "id": channel_id,
        "snippet": {
            "title": "Kopi Rumahan",
            "description": "channel kopi",
            "thumbnails": {"high": {"url": "https://img/high.jpg"}},
        },
        "statistics": {"subscriberCount": "1200", "videoCount": "34", "viewCount": "90000"},
        "contentDetails": {"relatedPlaylists": {"uploads": uploads}},
    }


def _video_item(video_id: str, title: str) -> dict:
    return {
        "id": video_id,
        "snippet": {
            "title": title,
            "publishedAt": "2026-01-02T03:04:05Z",
            "thumbnails": {"medium": {"url": f"https://img/{video_id}.jpg"}},
        },
        "statistics": {"viewCount": "1000", "likeCount": "50", "commentCount": "5"},
        "contentDetails": {"duration": "PT8M"},
    }


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("https://www.youtube.com/channel/UC123", ("id", "UC123")),
        ("https://youtube.com/@kopi", ("handle", "kopi")),
        ("@kopi", ("handle", "kopi")),
        ("https://www.youtube.com/c/KopiRumahan", ("username", "KopiRumahan")),
        ("UC" + "a" * 22, ("id", "UC" + "a" * 22)),
        ("kopi rumahan", ("search", "kopi rumahan")),
    ],
)
def test_parse_channel_query(query, expected) -> None:
    assert parse_channel_query(query) == expected


def test_parse_channel_query_rejects_other_hosts() -> None:
    with pytest.raises(PublicAPIError):
        parse_channel_query("https://vimeo.com/kopi")


def test_resolve_channel_by_handle() -> None:
    service = _Service({"channels": [{"items": [_channel_item()]}]})
    channel = PublicYouTube("key", service).resolve_channel("https://youtube.com/@kopi")
    assert channel["id"] == "UC123"
    assert channel["uploads"] == "UU123"
    assert service.calls[0] == (
        "channels",
        {"part": "snippet,statistics,contentDetails", "maxResults": 1, "forHandle": "kopi"},
    )


def test_resolve_channel_search_fallback() -> None:
    service = _Service(
        {
            "search": [{"items": [{"snippet": {"channelId": "UC999"}}]}],
            "channels": [{"items": [_channel_item("UC999")]}],
        }
    )
    channel = PublicYouTube("key", service).resolve_channel("kopi rumahan")
    assert channel["id"] == "UC999"
    assert service.calls[0][0] == "search"


def test_channel_videos_keep_playlist_order() -> None:
    service = _Service(
        {
            "playlistItems": [
                {"items": [{"contentDetails": {"videoId": "a"}}, {"contentDetails": {"videoId": "b"}}]}
            ],
            "videos": [{"items": [_video_item("b", "B"), _video_item("a", "A")]}],
        }
    )
    videos = PublicYouTube("key", service).channel_videos("UU123", max_results=2)
    assert [video["id"] for video in videos] == ["a", "b"]
    assert videos[0]["views"] == "1000"


def test_verify_reports_invalid_key() -> None:
    error = Exception("boom")
    error.resp = type("Resp", (), {"status": 400})()
    error.content = json.dumps(
        {"error": {"message": "API key not valid. Please pass a valid API key."}}
    ).encode()
    service = _Service({})
    service.responses["videos"] = []

    class _Broken(_Resource):
        def list(self, **kwargs):
            return _Request(error=error)

    service.videos = lambda: _Broken(service, "videos")  # type: ignore[assignment]
    with pytest.raises(PublicAPIError, match="tidak valid"):
        PublicYouTube("bad", service).verify()


class _FakePublic:
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def verify(self) -> None:
        if self.api_key != "good-key":
            raise PublicAPIError("API key tidak valid.")

    def resolve_channel(self, query: str) -> dict:
        return {"id": "UC123", "title": "Kopi", "uploads": "UU123", "subscribers": "10"}

    def channel_videos(self, uploads: str, max_results: int) -> list[dict]:
        return [{"id": "v1", "title": "Video satu", "views": "5"}]


def _app(settings, tmp_path):
    return create_app(settings, env_file=tmp_path / ".env", public_factory=_FakePublic)


def test_save_youtube_api_key(settings, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("YTAGENT_YOUTUBE_API_KEY", raising=False)
    app = _app(settings, tmp_path)
    with TestClient(app) as client:
        response = client.post("/api/youtube/api-key", json={"api_key": "good-key"})
        assert response.status_code == 200
        assert response.json()["key_set"] is True
        assert 'YTAGENT_YOUTUBE_API_KEY="good-key"' in (tmp_path / ".env").read_text()
        assert client.get("/api/settings").json()["youtube"]["public_key_set"] is True

        cleared = client.delete("/api/youtube/api-key")
        assert cleared.status_code == 200
        assert client.get("/api/settings").json()["youtube"]["public_key_set"] is False


def test_save_youtube_api_key_rejects_invalid(settings, tmp_path) -> None:
    app = _app(settings, tmp_path)
    with TestClient(app) as client:
        response = client.post("/api/youtube/api-key", json={"api_key": "bad"})
    assert response.status_code == 400
    assert "tidak valid" in response.json()["detail"]


def test_public_channel_requires_key(settings, tmp_path) -> None:
    app = _app(settings, tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/youtube/public/channel", params={"q": "@kopi"})
    assert response.status_code == 400
    assert "API key" in response.json()["detail"]


def test_public_channel_lookup(settings, tmp_path) -> None:
    configured = replace(settings, youtube_api_key="good-key")
    app = _app(configured, tmp_path)
    with TestClient(app) as client:
        response = client.get("/api/youtube/public/channel", params={"q": "@kopi", "videos": 3})
    assert response.status_code == 200
    body = response.json()
    assert body["channel"]["title"] == "Kopi"
    assert body["videos"][0]["id"] == "v1"
