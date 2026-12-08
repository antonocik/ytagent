from datetime import datetime, timedelta, timezone

import pytest

from ytagent.db import Store

UTC = timezone.utc


def test_slot_lifecycle(store: Store) -> None:
    when = datetime(2026, 1, 10, 10, 0, tzinfo=UTC)
    slot_id = store.add_slot(when, "cara membuat kopi", account="main")
    slot = store.get_slot(slot_id)
    assert slot["status"] == "planned"
    assert slot["account"] == "main"

    store.update_slot(slot_id, status="drafted", title="Judul", tags=["kopi", "resep"])
    slot = store.get_slot(slot_id)
    assert slot["title"] == "Judul"
    assert slot["tags"] == '["kopi", "resep"]'


def test_status_and_field_validation(store: Store) -> None:
    slot_id = store.add_slot(datetime(2026, 1, 10, tzinfo=UTC), "topik")
    with pytest.raises(ValueError):
        store.update_slot(slot_id, status="selesai")
    with pytest.raises(ValueError):
        store.update_slot(slot_id, unknown="x")


def test_due_and_ready_queries(store: Store) -> None:
    now = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)
    past = store.add_slot(now - timedelta(hours=2), "lalu")
    future = store.add_slot(now + timedelta(hours=2), "nanti")

    assert [s["id"] for s in store.due_planned(now)] == [past]
    assert future not in [s["id"] for s in store.due_planned(now)]

    store.update_slot(past, status="drafted", source_file="/tmp/a.mp4")
    store.update_slot(future, status="drafted")
    assert [s["id"] for s in store.ready_to_upload()] == [past]

    store.update_slot(past, status="scheduled", video_id="v1")
    assert [s["id"] for s in store.due_scheduled(now)] == [past]


def test_quota_accumulates_per_day(store: Store) -> None:
    assert store.quota_today() == 0
    store.add_quota(1600)
    store.add_quota(50)
    assert store.quota_today() == 1650


def test_audit_log(store: Store) -> None:
    store.log("upload", target="1", payload={"a": 1}, result="ok")
    actions = store.recent_actions()
    assert actions[0]["action"] == "upload"
    assert actions[0]["result"] == "ok"
