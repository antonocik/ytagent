from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import YouTubeAgent
from .config import Settings
from .db import Store
from .llm import build_llm
from .mimic import RightsError, VideoToolError
from .repurpose import Repurposer
from .runtime import build_extra_tools, build_planner, build_scheduler, run_mimic
from .skills import SkillError, SkillLibrary
from .tools import build_tools, default_client_factory, parse_day, parse_when
from .youtube import YouTubeError

STATIC_DIR = Path(__file__).resolve().parent / "static"


class PlanIn(BaseModel):
    topics: list[str] | str
    start: str | None = None
    days: int = Field(default=30, ge=1, le=365)
    per_week: int = Field(default=3, ge=1, le=21)
    at: str = "10:00"
    account: str = "default"


class AttachIn(BaseModel):
    path: str


class UpdateIn(BaseModel):
    title: str | None = None
    description: str | None = None
    tags: list[str] | None = None
    privacy: str | None = None


class ScheduleIn(BaseModel):
    publish_at: str


class SkillRunIn(BaseModel):
    script: str
    args: list[str] = Field(default_factory=list)


class HookIn(BaseModel):
    hooks: list[str]


class LintIn(BaseModel):
    title: str
    thumbnail: str | None = None


class AgentIn(BaseModel):
    message: str


class MimicIn(BaseModel):
    source_file: str
    rights: str | None = None
    license_ref: str | None = None
    video_id: str | None = None
    brief: str | None = None
    variations: int = Field(default=1, ge=1, le=8)
    frames: int = Field(default=6, ge=1, le=20)
    duration: int = Field(default=8, ge=1, le=60)
    aspect_ratio: str = "16:9"
    attach_slot: int | None = None
    dry_run: bool = False
    out: str = "data/mimic"


def _jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _video_row(video: Any) -> dict[str, Any]:
    snippet = (video.raw or {}).get("snippet") or {}
    thumbs = snippet.get("thumbnails") or {}
    thumb = (thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
    return {
        "id": video.id,
        "title": video.title,
        "description": video.description,
        "tags": list(video.tags),
        "privacy": video.privacy,
        "publish_at": video.publish_at,
        "channel_id": video.channel_id,
        "thumbnail": thumb,
        "duration": video.duration,
    }


def create_app(
    settings: Settings | None = None,
    client_factory: Callable[[str], Any] | None = None,
) -> FastAPI:
    settings = settings or Settings.load()
    app = FastAPI(title="YTAgent Studio", version="0.1.0", docs_url="/api/docs")

    def get_store() -> Iterator[Store]:
        store = Store(settings.db_path)
        try:
            yield store
        finally:
            store.close()

    def factory_for(store: Store) -> Callable[[str], Any]:
        return client_factory or default_client_factory(settings, store)

    def fail(exc: Exception) -> None:
        message = str(exc)
        status = 401 if "no token" in message.lower() else 400
        raise HTTPException(status_code=status, detail=message)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "time": datetime.now(timezone.utc).isoformat()}

    @app.get("/api/config")
    def config() -> dict[str, Any]:
        accounts = (
            sorted(path.stem for path in settings.token_dir.glob("*.json"))
            if settings.token_dir.is_dir()
            else []
        )
        return {
            "timezone": settings.timezone_name,
            "language": settings.language,
            "style": settings.style,
            "llm_model": settings.llm_model,
            "llm_configured": bool(settings.llm_api_key),
            "video_provider": settings.video_provider,
            "video_configured": bool(settings.video_api_key),
            "default_privacy": settings.default_privacy,
            "skills": SkillLibrary([settings.skills_dir]).names(),
            "voice_configured": settings.voice_file.is_file(),
            "accounts": accounts,
            "db_path": str(settings.db_path),
        }

    @app.get("/api/overview")
    def overview(store: Store = Depends(get_store)) -> dict[str, Any]:
        slots = store.list_slots(limit=1000)
        counts: dict[str, int] = {}
        for slot in slots:
            counts[slot["status"]] = counts.get(slot["status"], 0) + 1
        upcoming = [slot for slot in slots if slot["status"] in {"planned", "drafted", "scheduled"}]
        upcoming.sort(key=lambda slot: slot["scheduled_for"])
        return _jsonable(
            {
                "total": len(slots),
                "counts": counts,
                "quota_today": store.quota_today(),
                "quota_limit": 10_000,
                "upcoming": upcoming[:6],
                "recent": store.recent_actions(8),
            }
        )

    @app.get("/api/slots")
    def list_slots(
        status: str | None = None,
        limit: int = 200,
        store: Store = Depends(get_store),
    ) -> list[dict[str, Any]]:
        return _jsonable(store.list_slots(status=status, limit=limit))

    @app.post("/api/plan")
    def plan(body: PlanIn, store: Store = Depends(get_store)) -> list[dict[str, Any]]:
        topics = (
            body.topics
            if isinstance(body.topics, list)
            else [item.strip() for item in body.topics.split(",") if item.strip()]
        )
        if not topics:
            raise HTTPException(status_code=400, detail="isi minimal satu topik")
        try:
            ids = build_planner(settings, store).create_calendar(
                start=parse_day(body.start, settings.timezone),
                days=body.days,
                per_week=body.per_week,
                topics=topics,
                at=time.fromisoformat(body.at),
                account=body.account,
            )
        except ValueError as exc:
            fail(exc)
        store.log("plan", payload={"topics": topics, "ids": ids, "source": "web"})
        return _jsonable([store.get_slot(slot_id) for slot_id in ids])

    @app.post("/api/slots/{slot_id}/draft")
    def draft_slot(
        slot_id: int,
        force: bool = False,
        store: Store = Depends(get_store),
    ) -> dict[str, Any]:
        slot = store.get_slot(slot_id)
        if not slot:
            raise HTTPException(status_code=404, detail=f"slot {slot_id} not found")
        draft = build_planner(settings, store).draft(slot, force=force)
        return _jsonable(draft.__dict__)

    @app.post("/api/slots/{slot_id}/attach")
    def attach(
        slot_id: int,
        body: AttachIn,
        store: Store = Depends(get_store),
    ) -> dict[str, Any]:
        path = Path(body.path).expanduser()
        if not path.is_file():
            raise HTTPException(status_code=400, detail=f"file not found: {path}")
        slot = store.get_slot(slot_id)
        if not slot:
            raise HTTPException(status_code=404, detail=f"slot {slot_id} not found")
        store.update_slot(slot_id, source_file=str(path.resolve()))
        if slot["status"] == "planned":
            build_planner(settings, store).draft(store.get_slot(slot_id))
        return _jsonable(store.get_slot(slot_id))

    @app.post("/api/slots/{slot_id}/retry")
    def retry(slot_id: int, store: Store = Depends(get_store)) -> dict[str, Any]:
        slot = store.get_slot(slot_id)
        if not slot:
            raise HTTPException(status_code=404, detail=f"slot {slot_id} not found")
        if slot["status"] != "failed":
            raise HTTPException(
                status_code=400, detail=f"slot is '{slot['status']}', only failed slots can be retried"
            )
        store.update_slot(slot_id, status="drafted", error=None)
        return _jsonable(store.get_slot(slot_id))

    @app.post("/api/tick")
    def tick(store: Store = Depends(get_store)) -> list[dict[str, Any]]:
        planner = build_planner(settings, store)
        scheduler = build_scheduler(settings, store, planner, factory_for(store))
        return _jsonable([result.__dict__ for result in scheduler.tick()])

    @app.get("/api/actions")
    def actions(limit: int = 40, store: Store = Depends(get_store)) -> list[dict[str, Any]]:
        return _jsonable(store.recent_actions(limit))

    @app.get("/api/skills")
    def skills() -> list[dict[str, Any]]:
        library = SkillLibrary([settings.skills_dir])
        return [{"name": skill.name, "description": skill.description} for skill in library.list()]

    @app.get("/api/skills/{name}")
    def skill_detail(name: str) -> dict[str, Any]:
        try:
            skill = SkillLibrary([settings.skills_dir]).get(name)
        except SkillError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"name": skill.name, "description": skill.description, "body": skill.body}

    @app.post("/api/skills/{name}/run")
    def skill_run(name: str, body: SkillRunIn) -> dict[str, Any]:
        try:
            result = SkillLibrary([settings.skills_dir]).run_script(name, body.script, body.args)
        except SkillError as exc:
            fail(exc)
        return {"result": result}

    @app.post("/api/tools/hooks")
    def tool_hooks(body: HookIn) -> dict[str, Any]:
        try:
            return {"results": SkillLibrary([settings.skills_dir]).score_hooks(body.hooks)}
        except SkillError as exc:
            fail(exc)

    @app.post("/api/tools/lint")
    def tool_lint(body: LintIn) -> dict[str, Any]:
        try:
            return SkillLibrary([settings.skills_dir]).lint_packaging(body.title, body.thumbnail)
        except SkillError as exc:
            fail(exc)

    @app.get("/api/videos")
    def videos(
        account: str = "default",
        limit: int = 50,
        store: Store = Depends(get_store),
    ) -> list[dict[str, Any]]:
        try:
            client = factory_for(store)(account)
            return [_video_row(video) for video in client.list_my_videos(max_results=limit)]
        except YouTubeError as exc:
            fail(exc)

    @app.post("/api/videos/{video_id}/update")
    def update_video(
        video_id: str,
        body: UpdateIn,
        account: str = "default",
        store: Store = Depends(get_store),
    ) -> dict[str, Any]:
        try:
            client = factory_for(store)(account)
            video = client.update_metadata(
                video_id,
                title=body.title,
                description=body.description,
                tags=body.tags,
                privacy=body.privacy,
            )
        except YouTubeError as exc:
            fail(exc)
        store.log("update", target=video_id, payload=body.model_dump(exclude_none=True))
        return _video_row(video)

    @app.post("/api/videos/{video_id}/schedule")
    def schedule_video(
        video_id: str,
        body: ScheduleIn,
        account: str = "default",
        store: Store = Depends(get_store),
    ) -> dict[str, Any]:
        try:
            client = factory_for(store)(account)
            when = parse_when(body.publish_at, settings.timezone)
            video = client.set_schedule(video_id, when)
        except (YouTubeError, ValueError) as exc:
            fail(exc)
        store.log("schedule", target=video_id, payload={"publish_at": when.isoformat()})
        return _video_row(video)

    @app.post("/api/agent")
    def agent(body: AgentIn, store: Store = Depends(get_store)) -> dict[str, Any]:
        llm = build_llm(settings)
        if llm is None:
            raise HTTPException(status_code=400, detail="set YTAGENT_LLM_API_KEY to use the agent")
        planner = build_planner(settings, store)
        factory = factory_for(store)
        tools = build_tools(
            store=store,
            planner=planner,
            scheduler=build_scheduler(settings, store, planner, factory),
            repurposer=Repurposer(llm, settings.language),
            client_factory=factory,
            settings=settings,
            extra_tools=build_extra_tools(settings, store, client_factory=factory),
        )
        trace: list[dict[str, Any]] = []
        try:
            reply = YouTubeAgent(llm, tools).run(body.message, trace=trace)
        except YouTubeError as exc:
            fail(exc)
        return {"reply": reply, "tools": _jsonable(trace)}

    @app.post("/api/mimic")
    def mimic(body: MimicIn, store: Store = Depends(get_store)) -> dict[str, Any]:
        try:
            return _jsonable(
                run_mimic(
                    settings,
                    store,
                    body.model_dump(),
                    client_factory=factory_for(store),
                )
            )
        except (RightsError, VideoToolError, YouTubeError, ValueError) as exc:
            fail(exc)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app
