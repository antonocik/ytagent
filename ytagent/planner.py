from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from .llm import LLMError

MAX_TITLE = 100
MAX_DESCRIPTION = 5_000

SYSTEM_PROMPT = (
    "You are a YouTube content strategist. You write metadata that is accurate, "
    "specific and click-worthy without clickbait or misleading claims. "
    "Reply with a single JSON object and nothing else."
)

USER_PROMPT = """Buat metadata YouTube untuk video berikut.

Topik: {topic}
Tanggal tayang: {when}
Bahasa: {language}
Gaya channel: {style}
{context}

Balas dengan JSON:
{{
  "title": "maksimal 70 karakter, mengandung kata kunci utama",
  "description": "2-4 paragraf, paragraf pertama merangkum isi, akhiri dengan ajakan subscribe",
  "tags": ["5-12 tag huruf kecil"]
}}"""


@dataclass
class Draft:
    title: str
    description: str
    tags: list[str]
    lint: dict[str, Any] | None = None


def _slug_tags(topic: str, limit: int = 8) -> list[str]:
    words = re.findall(r"[a-z0-9]+", topic.lower())
    stop = {"dan", "atau", "yang", "untuk", "dengan", "the", "and", "for", "of", "in"}
    tags = [w for w in dict.fromkeys(words) if w not in stop and len(w) > 2]
    tags = tags[:limit]
    phrase = " ".join(words)
    if phrase and phrase not in tags:
        tags.insert(0, phrase)
    return tags[:limit]


def fallback_draft(topic: str, when: datetime | None = None) -> Draft:
    clean = " ".join(topic.split())
    title = clean[:1].upper() + clean[1:]
    if len(title) > MAX_TITLE:
        title = title[: MAX_TITLE - 1].rstrip() + "…"
    when_text = when.strftime("%d %B %Y") if when else "minggu ini"
    description = (
        f"{title}\n\n"
        f"Video ini membahas {clean} secara praktis, langkah demi langkah, "
        f"dengan contoh yang bisa langsung kamu terapkan.\n\n"
        f"Tayang: {when_text}.\n"
        "Kalau bermanfaat, subscribe dan aktifkan notifikasi supaya tidak ketinggalan video berikutnya."
    )
    return Draft(title=title, description=description[:MAX_DESCRIPTION], tags=_slug_tags(clean))


def _slot_tags(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(t) for t in raw]
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [str(t) for t in value] if isinstance(value, list) else []


class ContentPlanner:
    def __init__(
        self,
        store: Any,
        llm: Any = None,
        timezone: Any = None,
        language: str = "id",
        style: str = "edukatif dan ramah",
        playbook: str = "",
        voice: str = "",
        title_linter: Any = None,
    ) -> None:
        self.store = store
        self.llm = llm
        self.timezone = timezone
        self.language = language
        self.style = style
        self.playbook = playbook
        self.voice = voice
        self.title_linter = title_linter

    def create_calendar(
        self,
        start: date,
        days: int,
        per_week: int,
        topics: list[str],
        at: time = time(10, 0),
        account: str = "default",
    ) -> list[int]:
        if not 1 <= per_week <= 7:
            raise ValueError("per_week must be between 1 and 7")
        if not topics:
            raise ValueError("at least one topic is required")
        if days < 1:
            raise ValueError("days must be positive")

        step = 7 / per_week
        count = max(1, int(days * per_week / 7))
        created: list[int] = []
        used: set[date] = set()
        for index in range(count):
            day = start + timedelta(days=round(index * step))
            if day < start or day in used:
                continue
            used.add(day)
            when = datetime.combine(day, at, tzinfo=self.timezone)
            topic = topics[index % len(topics)]
            created.append(self.store.add_slot(when, topic, account=account))
        return created

    def draft(self, slot: dict[str, Any], force: bool = False) -> Draft:
        if slot.get("status") == "drafted" and slot.get("title") and not force:
            return Draft(
                title=slot["title"],
                description=slot.get("description") or "",
                tags=_slot_tags(slot.get("tags")),
            )
        when = datetime.fromisoformat(slot["scheduled_for"])
        draft = self._generate(slot["topic"], when)
        if self.title_linter is not None:
            try:
                draft.lint = self.title_linter(draft.title)
            except Exception:  # noqa: BLE001 - linting must never block a draft
                draft.lint = None
        self.store.update_slot(
            slot["id"],
            title=draft.title,
            description=draft.description,
            tags=draft.tags,
            status="drafted",
            error=None,
        )
        self.store.log("draft", target=str(slot["id"]), result={"title": draft.title})
        return draft

    def _context(self) -> str:
        parts = []
        if self.voice:
            parts.append("VOICE PROFILE (ikuti gaya ini):\n" + self.voice[:1500])
        if self.playbook:
            parts.append("CHANNEL PLAYBOOK (prinsip dari skill pack):\n" + self.playbook[:2500])
        return "\n\n".join(parts)

    def _generate(self, topic: str, when: datetime) -> Draft:
        if self.llm is None:
            return fallback_draft(topic, when)
        prompt = USER_PROMPT.format(
            topic=topic,
            when=when.strftime("%Y-%m-%d %H:%M %Z"),
            language=self.language,
            style=self.style,
            context=self._context(),
        )
        try:
            data = self.llm.complete_json(SYSTEM_PROMPT, prompt)
        except LLMError:
            return fallback_draft(topic, when)
        title = str(data.get("title") or "").strip()
        description = str(data.get("description") or "").strip()
        raw_tags = data.get("tags") or []
        tags = (
            [str(t).strip().lower() for t in raw_tags if str(t).strip()] if isinstance(raw_tags, list) else []
        )
        if not title:
            return fallback_draft(topic, when)
        return Draft(
            title=title[:MAX_TITLE],
            description=description[:MAX_DESCRIPTION],
            tags=tags[:15],
        )
