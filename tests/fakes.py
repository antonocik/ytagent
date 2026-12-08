from __future__ import annotations

from pathlib import Path

from ytagent.youtube import YouTubeClient


class FakeRequest:
    def __init__(self, fn):
        self._fn = fn

    def execute(self):
        return self._fn()


class FakeUploadRequest:
    def __init__(self, fn):
        self._fn = fn

    def next_chunk(self):
        return None, self._fn()


class FakeBackend:
    def __init__(self, channel_id: str = "UCme", title: str = "My Channel") -> None:
        self.channel_id = channel_id
        self.title = title
        self.videos: dict[str, dict] = {}
        self.uploads = "UU" + channel_id[2:]
        self.thumbnail_calls: list[str] = []
        self._seq = 0
        self.insert_calls: list[dict] = []
        self.update_calls: list[dict] = []

    def add_video(
        self,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        privacy: str = "private",
        channel_id: str | None = None,
        duration: str = "PT10M",
        publish_at: str | None = None,
    ) -> str:
        self._seq += 1
        video_id = f"vid{self._seq:03d}"
        self.videos[video_id] = {
            "id": video_id,
            "snippet": {
                "title": title,
                "description": description,
                "tags": list(tags or []),
                "categoryId": "22",
                "channelId": channel_id or self.channel_id,
            },
            "status": {
                "privacyStatus": privacy,
                "uploadStatus": "processed",
                **({"publishAt": publish_at} if publish_at else {}),
            },
            "contentDetails": {"duration": duration},
        }
        return video_id

    def _insert(self, body: dict) -> dict:
        self._seq += 1
        video_id = f"new{self._seq:03d}"
        snippet = dict(body["snippet"])
        snippet["channelId"] = self.channel_id
        status = dict(body["status"])
        if "publishAt" in status:
            status["privacyStatus"] = "private"
        self.videos[video_id] = {
            "id": video_id,
            "snippet": snippet,
            "status": {**status, "uploadStatus": "processed"},
            "contentDetails": {"duration": "PT1M"},
        }
        self.insert_calls.append(body)
        return {"id": video_id, "status": status}

    def _update(self, body: dict) -> dict:
        video = self.videos[body["id"]]
        if "snippet" in body:
            video["snippet"].update(body["snippet"])
        if "status" in body:
            # The real API replaces the status resource for the requested part,
            # so omitted fields (like publishAt) are cleared.
            status = {"uploadStatus": video["status"].get("uploadStatus", "processed")}
            status.update(body["status"])
            video["status"] = status
        self.update_calls.append(body)
        return {"id": body["id"]}

    def list_ids(self, playlist_id: str) -> list[str]:
        if playlist_id != self.uploads:
            return []
        return list(self.videos)


class FakeVideos:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend

    def list(self, part: str, id: str):
        ids = [i for i in id.split(",") if i in self.backend.videos]
        return FakeRequest(lambda: {"items": [self.backend.videos[i] for i in ids]})

    def insert(self, part: str, body: dict, media_body=None, notifySubscribers: bool = True):
        return FakeUploadRequest(lambda: self.backend._insert(body))

    def update(self, part: str, body: dict):
        return FakeRequest(lambda: self.backend._update(body))


class FakeChannels:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend

    def list(self, part: str, mine: bool = True):
        def run():
            return {
                "items": [
                    {
                        "id": self.backend.channel_id,
                        "snippet": {"title": self.backend.title},
                        "statistics": {"subscriberCount": "123", "videoCount": str(len(self.backend.videos))},
                        "contentDetails": {"relatedPlaylists": {"uploads": self.backend.uploads}},
                    }
                ]
            }

        return FakeRequest(run)


class FakePlaylistItems:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend

    def list(self, part: str, playlistId: str, maxResults: int = 50, pageToken: str | None = None):
        ids = self.backend.list_ids(playlistId)[:maxResults]
        return FakeRequest(lambda: {"items": [{"contentDetails": {"videoId": i}} for i in ids]})


class FakeThumbnails:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend

    def set(self, videoId: str, media_body=None):
        def run():
            self.backend.thumbnail_calls.append(videoId)
            return {}

        return FakeRequest(run)


class FakeService:
    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend

    def videos(self) -> FakeVideos:
        return FakeVideos(self.backend)

    def channels(self) -> FakeChannels:
        return FakeChannels(self.backend)

    def playlistItems(self) -> FakePlaylistItems:
        return FakePlaylistItems(self.backend)

    def thumbnails(self) -> FakeThumbnails:
        return FakeThumbnails(self.backend)


class FakeClient(YouTubeClient):
    def __init__(self, backend: FakeBackend, store=None) -> None:
        super().__init__(FakeService(backend), store=store)
        self.backend = backend

    def _media(self, path: Path):
        return object()


class ScriptedLLM:
    def __init__(self, replies: list[dict]) -> None:
        self.replies = replies
        self.calls: list[dict] = []

    def chat(self, messages, tools=None, temperature=0.7):
        self.calls.append({"messages": messages, "tools": tools})
        return self.replies.pop(0)

    def complete_json(self, system, user, temperature=0.6):
        return self.replies.pop(0)
