from datetime import datetime, timedelta, timezone

from ytagent.planner import ContentPlanner
from ytagent.scheduler import Scheduler

UTC = timezone.utc


def _scheduler(store, backend, now):
    planner = ContentPlanner(store, llm=None, timezone=UTC)
    from fakes import FakeClient

    return Scheduler(store, planner, lambda account: FakeClient(backend, store=store))


def test_tick_drafts_uploads_and_schedules(store, backend, video_file, fixed_now) -> None:
    slot_id = store.add_slot(
        fixed_now - timedelta(hours=1), "cara menyeduh kopi", source_file=str(video_file)
    )
    scheduler = _scheduler(store, backend, fixed_now)
    results = scheduler.tick(fixed_now)

    slot = store.get_slot(slot_id)
    assert slot["status"] == "scheduled"
    assert slot["video_id"] in backend.videos
    stored = backend.videos[slot["video_id"]]
    assert stored["status"]["privacyStatus"] == "private"
    assert stored["status"]["publishAt"]
    assert any(r.action == "upload" and r.ok for r in results)


def test_tick_marks_published_when_video_goes_public(store, backend, video_file, fixed_now) -> None:
    slot_id = store.add_slot(fixed_now - timedelta(hours=1), "topik", source_file=str(video_file))
    scheduler = _scheduler(store, backend, fixed_now)
    scheduler.tick(fixed_now)
    video_id = store.get_slot(slot_id)["video_id"]

    backend.videos[video_id]["status"]["privacyStatus"] = "public"
    scheduler.tick(fixed_now + timedelta(minutes=10))
    assert store.get_slot(slot_id)["status"] == "published"


def test_tick_keeps_private_video_scheduled(store, backend, video_file, fixed_now) -> None:
    slot_id = store.add_slot(fixed_now - timedelta(hours=1), "topik", source_file=str(video_file))
    scheduler = _scheduler(store, backend, fixed_now)
    scheduler.tick(fixed_now)
    scheduler.tick(fixed_now + timedelta(minutes=10))
    assert store.get_slot(slot_id)["status"] == "scheduled"


def test_tick_marks_failed_when_file_missing(store, backend, fixed_now) -> None:
    slot_id = store.add_slot(fixed_now - timedelta(hours=1), "topik", source_file="/missing.mp4")
    scheduler = _scheduler(store, backend, fixed_now)
    scheduler.tick(fixed_now)
    slot = store.get_slot(slot_id)
    assert slot["status"] == "failed"
    assert "source file not found" in slot["error"]


def test_future_slot_is_not_touched(store, backend, fixed_now) -> None:
    slot_id = store.add_slot(fixed_now + timedelta(days=2), "topik")
    scheduler = _scheduler(store, backend, fixed_now)
    assert scheduler.tick(fixed_now) == []
    assert store.get_slot(slot_id)["status"] == "planned"


def test_upload_of_past_slot_moves_publish_time_to_future(store, backend, video_file, fixed_now) -> None:
    slot_id = store.add_slot(fixed_now - timedelta(days=1), "topik", source_file=str(video_file))
    scheduler = _scheduler(store, backend, fixed_now)
    scheduler.tick(fixed_now)
    video_id = store.get_slot(slot_id)["video_id"]
    publish_at = backend.videos[video_id]["status"]["publishAt"]
    assert datetime.fromisoformat(publish_at.replace("Z", "+00:00")) > fixed_now
