from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest

from ytagent.db import Store
from ytagent.llm import LLMError
from ytagent.planner import ContentPlanner, fallback_draft

UTC = timezone.utc


class GoodLLM:
    def complete_json(self, system, user, temperature=0.6):
        return {"title": "Judul dari LLM", "description": "Deskripsi", "tags": ["Kopi", "Pagi"]}


class BrokenLLM:
    def complete_json(self, system, user, temperature=0.6):
        raise LLMError("boom")


def test_calendar_creates_even_slots(store: Store) -> None:
    planner = ContentPlanner(store, llm=None, timezone=UTC)
    ids = planner.create_calendar(
        start=date(2026, 2, 1),
        days=28,
        per_week=3,
        topics=["kopi", "teh"],
        at=time(9, 30),
    )
    assert len(ids) == 12
    slots = store.list_slots(limit=20)
    dates = [datetime.fromisoformat(s["scheduled_for"]).date() for s in slots]
    assert len(dates) == len(set(dates))
    assert all(datetime.fromisoformat(s["scheduled_for"]).hour == 9 for s in slots)
    topics = [s["topic"] for s in slots]
    assert set(topics) == {"kopi", "teh"}


def test_calendar_rejects_bad_input(store: Store) -> None:
    planner = ContentPlanner(store, llm=None, timezone=UTC)
    with pytest.raises(ValueError):
        planner.create_calendar(date(2026, 1, 1), 7, 0, ["x"])
    with pytest.raises(ValueError):
        planner.create_calendar(date(2026, 1, 1), 7, 3, [])


def test_fallback_draft_is_usable() -> None:
    draft = fallback_draft("cara membuat kopi susu", datetime(2026, 3, 1, tzinfo=UTC))
    assert draft.title.startswith("Cara membuat kopi susu")
    assert len(draft.title) <= 100
    assert "cara membuat kopi susu" in draft.description
    assert "cara membuat kopi susu" in draft.tags


def test_draft_uses_llm_and_persists(store: Store) -> None:
    slot_id = store.add_slot(datetime(2026, 3, 1, tzinfo=UTC), "es kopi")
    planner = ContentPlanner(store, llm=GoodLLM(), timezone=UTC)
    draft = planner.draft(store.get_slot(slot_id))
    assert draft.title == "Judul dari LLM"
    slot = store.get_slot(slot_id)
    assert slot["status"] == "drafted"
    assert slot["tags"] == '["kopi", "pagi"]'


def test_draft_falls_back_when_llm_fails(store: Store) -> None:
    slot_id = store.add_slot(datetime(2026, 3, 1, tzinfo=UTC), "es kopi")
    planner = ContentPlanner(store, llm=BrokenLLM(), timezone=UTC)
    draft = planner.draft(store.get_slot(slot_id))
    assert "Es kopi" in draft.title
    assert store.get_slot(slot_id)["status"] == "drafted"


def test_draft_is_idempotent_without_force(store: Store) -> None:
    slot_id = store.add_slot(datetime(2026, 3, 1, tzinfo=UTC), "es kopi")
    planner = ContentPlanner(store, llm=GoodLLM(), timezone=UTC)
    first = planner.draft(store.get_slot(slot_id))
    second = planner.draft(store.get_slot(slot_id))
    assert first.title == second.title


def test_calendar_respects_timezone(store: Store) -> None:
    tz = ZoneInfo("Asia/Jakarta")
    planner = ContentPlanner(store, llm=None, timezone=tz)
    ids = planner.create_calendar(date(2026, 5, 1), 7, 1, ["x"], at=time(8, 0))
    slot = store.get_slot(ids[0])
    when = datetime.fromisoformat(slot["scheduled_for"])
    assert when.utcoffset().total_seconds() == 7 * 3600
    assert when.hour == 8
