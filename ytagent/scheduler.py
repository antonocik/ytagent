from __future__ import annotations

import json
import time as time_module
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable


@dataclass
class TickResult:
    action: str
    slot_id: int | None
    detail: str
    ok: bool = True

    def __str__(self) -> str:
        status = "ok" if self.ok else "error"
        slot = f"slot={self.slot_id} " if self.slot_id is not None else ""
        return f"[{status}] {self.action} {slot}{self.detail}"


class Scheduler:
    """Moves slots through: planned -> drafted -> scheduled -> published."""

    def __init__(
        self,
        store: Any,
        planner: Any,
        client_factory: Callable[[str], Any],
        default_category_id: str = "22",
    ) -> None:
        self.store = store
        self.planner = planner
        self.client_factory = client_factory
        self.default_category_id = default_category_id

    def tick(self, now: datetime | None = None) -> list[TickResult]:
        now = now or datetime.now(timezone.utc)
        results: list[TickResult] = []
        results.extend(self._draft_due(now))
        results.extend(self._upload_ready(now))
        results.extend(self._verify_published(now))
        return results

    def run_forever(self, interval: int = 300) -> None:
        while True:
            for result in self.tick():
                print(result, flush=True)
            time_module.sleep(interval)

    def _draft_due(self, now: datetime) -> list[TickResult]:
        results: list[TickResult] = []
        for slot in self.store.due_planned(now):
            try:
                draft = self.planner.draft(slot)
                results.append(TickResult("draft", slot["id"], draft.title))
            except Exception as exc:  # noqa: BLE001 - keep the daemon alive
                self.store.update_slot(slot["id"], error=str(exc))
                results.append(TickResult("draft", slot["id"], str(exc), ok=False))
        return results

    def _upload_ready(self, now: datetime) -> list[TickResult]:
        results: list[TickResult] = []
        for slot in self.store.ready_to_upload():
            results.append(self._upload_slot(slot, now))
        return results

    def _upload_slot(self, slot: dict[str, Any], now: datetime) -> TickResult:
        publish_at = datetime.fromisoformat(slot["scheduled_for"])
        if publish_at <= now:
            publish_at = now + timedelta(minutes=5)
        self.store.update_slot(slot["id"], status="uploading", error=None)
        try:
            client = self.client_factory(slot["account"])
            video = client.upload(
                path=slot["source_file"],
                title=slot["title"] or slot["topic"],
                description=slot.get("description") or "",
                tags=slot.get("tags") and _load_tags(slot["tags"]),
                category_id=self.default_category_id,
                publish_at=publish_at,
            )
            self.store.update_slot(slot["id"], status="scheduled", video_id=video.id, error=None)
            self.store.log(
                "upload",
                target=str(slot["id"]),
                result={"video_id": video.id, "publish_at": publish_at.isoformat()},
            )
            return TickResult("upload", slot["id"], f"{video.id} -> {publish_at.isoformat()}")
        except Exception as exc:  # noqa: BLE001 - surface the reason to the operator
            self.store.update_slot(slot["id"], status="failed", error=str(exc))
            self.store.log("upload_error", target=str(slot["id"]), result=str(exc))
            return TickResult("upload", slot["id"], str(exc), ok=False)

    def _verify_published(self, now: datetime) -> list[TickResult]:
        results: list[TickResult] = []
        for slot in self.store.due_scheduled(now):
            if not slot.get("video_id"):
                self.store.update_slot(slot["id"], status="failed", error="missing video_id")
                results.append(TickResult("verify", slot["id"], "missing video_id", ok=False))
                continue
            try:
                client = self.client_factory(slot["account"])
                video = client.get_video(slot["video_id"])
            except Exception as exc:  # noqa: BLE001
                results.append(TickResult("verify", slot["id"], str(exc), ok=False))
                continue
            if video.privacy == "public":
                self.store.update_slot(slot["id"], status="published")
                results.append(TickResult("published", slot["id"], video.id))
            else:
                results.append(
                    TickResult(
                        "verify",
                        slot["id"],
                        f"still {video.privacy} (publishAt={video.publish_at})",
                    )
                )
        return results


def _load_tags(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except (TypeError, ValueError):
        return []
