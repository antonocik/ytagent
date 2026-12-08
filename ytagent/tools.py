from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Callable

from .repurpose import Repurposer
from .youtube import YouTubeError


def parse_when(value: str, tz: Any) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed


def parse_day(value: str | None, tz: Any) -> date:
    if not value:
        return datetime.now(tz).date()
    return date.fromisoformat(value)


def _slot_view(slot: dict[str, Any]) -> dict[str, Any]:
    view = dict(slot)
    raw = view.get("tags")
    if isinstance(raw, str):
        try:
            view["tags"] = json.loads(raw)
        except ValueError:
            view["tags"] = []
    return view


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Any]


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools = {tool.name: tool for tool in tools or []}

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            return {"error": f"unknown tool: {name}", "available": self.names()}
        try:
            result = tool.handler(arguments or {})
        except Exception as exc:  # noqa: BLE001 - the agent needs the message, not a traceback
            return {"error": f"{type(exc).__name__}: {exc}"}
        if isinstance(result, dict):
            return result
        return {"result": result}


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


def build_tools(
    store: Any,
    planner: Any,
    scheduler: Any,
    repurposer: Repurposer,
    client_factory: Callable[[str], Any],
    settings: Any,
    extra_tools: list[Tool] | None = None,
) -> ToolRegistry:
    tz = settings.timezone
    registry = ToolRegistry()

    def list_calendar(args: dict[str, Any]) -> dict[str, Any]:
        limit = int(args.get("limit", 50))
        slots = store.list_slots(status=args.get("status"), limit=limit)
        return {"slots": [_slot_view(s) for s in slots]}

    def plan_calendar(args: dict[str, Any]) -> dict[str, Any]:
        topics = args.get("topics") or []
        if isinstance(topics, str):
            topics = [t.strip() for t in topics.split(",") if t.strip()]
        at = time.fromisoformat(args.get("time_of_day") or "10:00")
        ids = planner.create_calendar(
            start=parse_day(args.get("start"), tz),
            days=int(args.get("days", 30)),
            per_week=int(args.get("per_week", 3)),
            topics=topics,
            at=at,
            account=args.get("account", "default"),
        )
        store.log("plan", payload={"topics": topics, "ids": ids})
        return {"created_slot_ids": ids, "count": len(ids)}

    def draft_slot(args: dict[str, Any]) -> dict[str, Any]:
        slot = store.get_slot(int(args["slot_id"]))
        if not slot:
            raise ValueError(f"slot {args['slot_id']} not found")
        draft = planner.draft(slot, force=bool(args.get("force", False)))
        return {
            "slot_id": slot["id"],
            "title": draft.title,
            "description": draft.description,
            "tags": draft.tags,
        }

    def attach_source(args: dict[str, Any]) -> dict[str, Any]:
        slot = store.get_slot(int(args["slot_id"]))
        if not slot:
            raise ValueError(f"slot {args['slot_id']} not found")
        path = Path(args["source_file"]).expanduser()
        if not path.is_file():
            raise ValueError(f"file not found: {path}")
        store.update_slot(slot["id"], source_file=str(path))
        if slot["status"] == "planned":
            planner.draft(store.get_slot(slot["id"]))
        return {
            "slot_id": slot["id"],
            "source_file": str(path),
            "status": store.get_slot(slot["id"])["status"],
        }

    def run_scheduler(args: dict[str, Any]) -> dict[str, Any]:
        now = parse_when(args["now"], tz) if args.get("now") else None
        results = scheduler.tick(now)
        return {"results": [str(r) for r in results], "count": len(results)}

    def list_channel_videos(args: dict[str, Any]) -> dict[str, Any]:
        client = client_factory(args.get("account", "default"))
        videos = client.list_my_videos(int(args.get("limit", 25)))
        return {
            "videos": [
                {
                    "id": v.id,
                    "title": v.title,
                    "privacy": v.privacy,
                    "publish_at": v.publish_at,
                    "duration": v.duration,
                }
                for v in videos
            ]
        }

    def channel_info(args: dict[str, Any]) -> dict[str, Any]:
        client = client_factory(args.get("account", "default"))
        channel = client.my_channel()
        return {
            "id": channel.get("id"),
            "title": (channel.get("snippet") or {}).get("title"),
            "subscribers": (channel.get("statistics") or {}).get("subscriberCount"),
            "videos": (channel.get("statistics") or {}).get("videoCount"),
        }

    def update_video(args: dict[str, Any]) -> dict[str, Any]:
        client = client_factory(args.get("account", "default"))
        video = client.update_metadata(
            video_id=args["video_id"],
            title=args.get("title"),
            description=args.get("description"),
            tags=args.get("tags"),
            privacy=args.get("privacy"),
        )
        store.log("update", target=video.id, payload=args)
        return {"id": video.id, "title": video.title, "privacy": video.privacy}

    def schedule_video(args: dict[str, Any]) -> dict[str, Any]:
        client = client_factory(args.get("account", "default"))
        publish_at = parse_when(args["publish_at"], tz)
        video = client.set_schedule(args["video_id"], publish_at)
        store.log("schedule", target=video.id, payload={"publish_at": publish_at.isoformat()})
        return {"id": video.id, "privacy": video.privacy, "publish_at": video.publish_at}

    def duplicate_video(args: dict[str, Any]) -> dict[str, Any]:
        source = client_factory(args.get("account", "default"))
        target = client_factory(args["target_account"])
        publish_at = parse_when(args["publish_at"], tz) if args.get("publish_at") else None
        video = repurposer.duplicate(
            source_client=source,
            video_id=args["video_id"],
            target_client=target,
            source_file=args["source_file"],
            publish_at=publish_at,
            title=args.get("title"),
            rewrite=bool(args.get("rewrite", False)),
            privacy=args.get("privacy", "private"),
        )
        store.log("duplicate", target=args["video_id"], result={"new_video_id": video.id})
        return {"new_video_id": video.id, "target_account": args["target_account"], "privacy": video.privacy}

    def shorts_plan(args: dict[str, Any]) -> dict[str, Any]:
        client = client_factory(args.get("account", "default"))
        video = client.get_video(args["video_id"])
        plan = repurposer.shorts_plan(
            video,
            clip_seconds=int(args.get("clip_seconds", 45)),
            max_clips=int(args.get("max_clips", 3)),
        )
        return {
            "source_id": plan.source_id,
            "clips": [
                {
                    "start": c.start_seconds,
                    "end": c.end_seconds,
                    "hook": c.hook,
                    "ffmpeg": c.ffmpeg_command("input.mp4", f"short_{i}.mp4"),
                }
                for i, c in enumerate(plan.clips, start=1)
            ],
        }

    registry.add(
        Tool(
            "list_calendar",
            "List scheduled content slots with status, title, tags and linked video ids.",
            _schema({"status": {"type": "string"}, "limit": {"type": "integer", "default": 50}}),
            list_calendar,
        )
    )
    registry.add(
        Tool(
            "plan_calendar",
            "Create recurring content slots (planned -> drafted by the scheduler) from a list of topics.",
            _schema(
                {
                    "topics": {"type": "array", "items": {"type": "string"}},
                    "start": {"type": "string", "description": "YYYY-MM-DD, defaults to today"},
                    "days": {"type": "integer", "default": 30},
                    "per_week": {"type": "integer", "default": 3},
                    "time_of_day": {"type": "string", "default": "10:00"},
                    "account": {"type": "string", "default": "default"},
                },
                ["topics"],
            ),
            plan_calendar,
        )
    )
    registry.add(
        Tool(
            "draft_slot",
            "Generate title, description and tags for one calendar slot.",
            _schema(
                {"slot_id": {"type": "integer"}, "force": {"type": "boolean", "default": False}}, ["slot_id"]
            ),
            draft_slot,
        )
    )
    registry.add(
        Tool(
            "attach_source",
            "Attach a local master video file to a slot so the scheduler can upload it.",
            _schema(
                {"slot_id": {"type": "integer"}, "source_file": {"type": "string"}},
                ["slot_id", "source_file"],
            ),
            attach_source,
        )
    )
    registry.add(
        Tool(
            "run_scheduler",
            "Run one scheduler pass: draft due slots, upload attached files, verify published videos.",
            _schema({"now": {"type": "string", "description": "Optional ISO timestamp for testing"}}),
            run_scheduler,
        )
    )
    registry.add(
        Tool(
            "channel_info",
            "Show the authenticated channel id, title and statistics.",
            _schema({"account": {"type": "string", "default": "default"}}),
            channel_info,
        )
    )
    registry.add(
        Tool(
            "list_channel_videos",
            "List videos uploaded by the authenticated channel (own content only).",
            _schema(
                {
                    "limit": {"type": "integer", "default": 25},
                    "account": {"type": "string", "default": "default"},
                }
            ),
            list_channel_videos,
        )
    )
    registry.add(
        Tool(
            "update_video",
            "Update title, description, tags or privacy of one of the channel's own videos.",
            _schema(
                {
                    "video_id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "privacy": {"type": "string", "enum": ["private", "unlisted", "public"]},
                    "account": {"type": "string", "default": "default"},
                },
                ["video_id"],
            ),
            update_video,
        )
    )
    registry.add(
        Tool(
            "schedule_video",
            "Set a future publish time (publishAt) on an uploaded private video.",
            _schema(
                {
                    "video_id": {"type": "string"},
                    "publish_at": {"type": "string", "description": "ISO 8601 datetime"},
                    "account": {"type": "string", "default": "default"},
                },
                ["video_id", "publish_at"],
            ),
            schedule_video,
        )
    )
    registry.add(
        Tool(
            "duplicate_video",
            "Re-upload one of the channel's own videos to another owned channel using a local master file.",
            _schema(
                {
                    "video_id": {"type": "string"},
                    "source_file": {"type": "string"},
                    "target_account": {"type": "string"},
                    "publish_at": {"type": "string"},
                    "title": {"type": "string"},
                    "rewrite": {"type": "boolean", "default": False},
                    "privacy": {
                        "type": "string",
                        "enum": ["private", "unlisted", "public"],
                        "default": "private",
                    },
                    "account": {"type": "string", "default": "default"},
                },
                ["video_id", "source_file", "target_account"],
            ),
            duplicate_video,
        )
    )
    registry.add(
        Tool(
            "shorts_plan",
            "Suggest Shorts clips with ffmpeg commands derived from one of the channel's own videos.",
            _schema(
                {
                    "video_id": {"type": "string"},
                    "clip_seconds": {"type": "integer", "default": 45},
                    "max_clips": {"type": "integer", "default": 3},
                    "account": {"type": "string", "default": "default"},
                },
                ["video_id"],
            ),
            shorts_plan,
        )
    )
    for tool in extra_tools or []:
        registry.add(tool)
    return registry


def default_client_factory(settings: Any, store: Any) -> Callable[[str], Any]:
    from .youtube import YouTubeClient

    cache: dict[str, YouTubeClient] = {}

    def factory(account: str) -> YouTubeClient:
        if account not in cache:
            cache[account] = YouTubeClient.from_account(settings, account, store)
        return cache[account]

    return factory


__all__ = [
    "Tool",
    "ToolRegistry",
    "build_tools",
    "default_client_factory",
    "parse_day",
    "parse_when",
    "YouTubeError",
]
