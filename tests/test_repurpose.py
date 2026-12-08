from datetime import datetime, timezone

import pytest
from fakes import FakeBackend, FakeClient

from ytagent.repurpose import Repurposer, parse_iso_duration
from ytagent.youtube import OwnershipError, YouTubeError

UTC = timezone.utc


def test_parse_iso_duration() -> None:
    assert parse_iso_duration("PT1H2M3S") == 3723
    assert parse_iso_duration("P1DT2H") == 93_600
    assert parse_iso_duration("PT45S") == 45
    assert parse_iso_duration("") == 0


def test_rewrite_without_llm_keeps_metadata(client, backend) -> None:
    video_id = backend.add_video("Judul asli", description="Deskripsi asli", tags=["kopi"])
    video = client.get_video(video_id)
    draft = Repurposer(llm=None).rewrite(video)
    assert draft.description == "Deskripsi asli"
    assert draft.tags == ["kopi"]


def test_duplicate_requires_local_master(client, backend, tmp_path) -> None:
    video_id = backend.add_video("Judul")
    target = FakeClient(FakeBackend(channel_id="UCsecond"))
    with pytest.raises(YouTubeError):
        Repurposer().duplicate(client, video_id, target, tmp_path / "missing.mp4")


def test_duplicate_rejects_foreign_video(client, backend, video_file) -> None:
    foreign = backend.add_video("Punya orang", channel_id="UCother")
    target = FakeClient(FakeBackend(channel_id="UCsecond"))
    with pytest.raises(OwnershipError):
        Repurposer().duplicate(client, foreign, target, video_file)


def test_duplicate_uploads_to_target_channel(client, backend, video_file) -> None:
    video_id = backend.add_video("Judul asli", description="Deskripsi", tags=["tag"])
    target_backend = FakeBackend(channel_id="UCsecond")
    target = FakeClient(target_backend)

    new_video = Repurposer().duplicate(
        client, video_id, target, video_file, publish_at=datetime(2027, 1, 1, tzinfo=UTC)
    )

    assert new_video.id in target_backend.videos
    assert new_video.title == "Judul asli"
    assert target_backend.insert_calls[-1]["status"]["privacyStatus"] == "private"
    assert "publishAt" in target_backend.insert_calls[-1]["status"]


def test_shorts_plan_stays_within_duration(client, backend) -> None:
    video_id = backend.add_video("Video panjang", duration="PT2M")
    plan = Repurposer().shorts_plan(client.get_video(video_id), clip_seconds=45, max_clips=3)
    assert len(plan.clips) == 3
    assert all(0 <= c.start_seconds < c.end_seconds <= 120 for c in plan.clips)
    assert all(c.start_seconds < c.end_seconds for c in plan.clips)


def test_shorts_plan_handles_short_video(client, backend) -> None:
    video_id = backend.add_video("Video pendek", duration="PT20S")
    plan = Repurposer().shorts_plan(client.get_video(video_id), clip_seconds=45)
    assert plan.clips == []


def test_ffmpeg_command_contains_vertical_crop(client, backend) -> None:
    video_id = backend.add_video("Video", duration="PT2M")
    clip = Repurposer().shorts_plan(client.get_video(video_id)).clips[0]
    command = clip.ffmpeg_command("in.mp4", "out.mp4")
    assert command.startswith("ffmpeg")
    assert "crop=1080:1920" in command
    assert "in.mp4" in command and "out.mp4" in command
