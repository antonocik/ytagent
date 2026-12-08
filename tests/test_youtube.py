from datetime import datetime, timedelta, timezone

import pytest

from ytagent.youtube import OwnershipError, YouTubeError

UTC = timezone.utc


def test_list_my_videos(client, backend) -> None:
    backend.add_video("Satu")
    backend.add_video("Dua", privacy="public")
    videos = client.list_my_videos()
    assert [v.title for v in videos] == ["Satu", "Dua"]


def test_update_metadata_merges_current_values(client, backend) -> None:
    video_id = backend.add_video("Lama", description="Deskripsi lama", tags=["a"])
    video = client.update_metadata(video_id, title="Baru")
    assert video.title == "Baru"
    assert video.description == "Deskripsi lama"
    assert video.tags == ["a"]


def test_update_metadata_clips_long_title(client, backend) -> None:
    video_id = backend.add_video("Lama")
    video = client.update_metadata(video_id, title="x" * 150)
    assert len(video.title) == 100


def test_update_metadata_changes_privacy_and_drops_schedule(client, backend) -> None:
    video_id = backend.add_video("Lama", privacy="private", publish_at="2026-02-01T10:00:00Z")
    video = client.update_metadata(video_id, privacy="public")
    assert video.privacy == "public"
    assert video.publish_at is None


def test_update_keeps_future_schedule_when_still_private(client, backend) -> None:
    future = "2099-02-01T10:00:00Z"
    video_id = backend.add_video("Lama", privacy="private", publish_at=future)
    video = client.update_metadata(video_id, title="Baru", privacy="private")
    assert video.publish_at == future


def test_update_drops_stale_schedule(client, backend) -> None:
    video_id = backend.add_video("Lama", privacy="private", publish_at="2020-02-01T10:00:00Z")
    video = client.update_metadata(video_id, privacy="private")
    assert video.publish_at is None


def test_schedule_rejects_past(client, backend) -> None:
    video_id = backend.add_video("Lama")
    with pytest.raises(YouTubeError):
        client.set_schedule(video_id, datetime.now(UTC) - timedelta(hours=1))


def test_schedule_sets_publish_at(client, backend) -> None:
    video_id = backend.add_video("Lama")
    when = datetime.now(UTC) + timedelta(days=2)
    video = client.set_schedule(video_id, when)
    assert video.privacy == "private"
    assert video.publish_at.startswith(when.strftime("%Y-%m-%dT"))


def test_schedule_requires_timezone(client, backend) -> None:
    video_id = backend.add_video("Lama")
    with pytest.raises(YouTubeError):
        client.set_schedule(video_id, datetime(2026, 5, 1, 10, 0))


def test_upload_creates_private_scheduled_video(client, backend, video_file) -> None:
    when = datetime.now(UTC) + timedelta(days=1)
    video = client.upload(video_file, "Judul", "Deskripsi", ["tag"], publish_at=when)
    assert video.privacy == "private"
    assert video.publish_at is not None
    assert backend.insert_calls[-1]["snippet"]["title"] == "Judul"


def test_upload_rejects_missing_file(client, tmp_path) -> None:
    with pytest.raises(YouTubeError):
        client.upload(tmp_path / "nope.mp4", "Judul")


def test_upload_rejects_empty_title(client, video_file) -> None:
    with pytest.raises(YouTubeError):
        client.upload(video_file, "   ")


def test_cannot_modify_other_channels_video(client, backend) -> None:
    foreign_id = backend.add_video("Punya orang lain", channel_id="UCother")
    with pytest.raises(OwnershipError):
        client.update_metadata(foreign_id, title="Hijack")


def test_cannot_schedule_other_channels_video(client, backend) -> None:
    foreign_id = backend.add_video("Punya orang lain", channel_id="UCother")
    with pytest.raises(OwnershipError):
        client.set_schedule(foreign_id, datetime.now(UTC) + timedelta(days=1))


def test_quota_is_charged(client, backend, store, video_file) -> None:
    backend.add_video("Satu")
    client.list_my_videos()
    before = store.quota_today()
    assert before >= 2
    client.upload(video_file, "Baru")
    assert store.quota_today() - before >= 1600


def test_quota_guard_blocks_when_exhausted(client, backend, store, video_file) -> None:
    store.add_quota(9_900)
    with pytest.raises(YouTubeError, match="quota"):
        client.upload(video_file, "x")
