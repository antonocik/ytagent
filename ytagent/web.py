from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, is_dataclass, replace
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import YouTubeAgent
from .config import PROJECT_ROOT, SCOPES, Settings
from .db import Store
from .export import build_archive
from .llm import LLMError, build_llm
from .mimic import RightsError, VideoToolError
from .public_api import PublicAPIError, PublicYouTube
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


class LLMIn(BaseModel):
    base_url: str
    model: str
    api_key: str | None = None
    language: str = "id"
    timezone: str = "UTC"


class TestLLMIn(BaseModel):
    base_url: str
    model: str
    api_key: str | None = None


class YouTubeIn(BaseModel):
    public_url: str = ""


class ClientSecretIn(BaseModel):
    content: str


class YouTubeKeyIn(BaseModel):
    api_key: str = ""


class RedirectIn(BaseModel):
    redirect_url: str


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


def _write_env(path: Path, values: dict[str, str]) -> None:
    lines = path.read_text().splitlines() if path.is_file() else []
    pending = dict(values)
    output: list[str] = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in pending:
            output.append(f"{key}={json.dumps(pending.pop(key))}")
        else:
            output.append(line)
    output.extend(f"{key}={json.dumps(value)}" for key, value in pending.items())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(output) + "\n")
    os.chmod(path, 0o600)


def _normalize_client_secret(content: str) -> tuple[str, str]:
    try:
        data = json.loads(content)
    except ValueError as exc:
        raise ValueError(
            "File bukan JSON yang valid. Pastikan memakai file client_secret.json dari Google Cloud."
        ) from exc
    if not isinstance(data, dict):
        raise ValueError("JSON harus berupa objek.")
    if "installed" in data or "web" in data:
        kind = "installed" if "installed" in data else "web"
        config = data[kind]
    elif "client_id" in data:
        kind = "installed"
        config = data
    else:
        raise ValueError(
            "JSON tidak dikenali. Ambil file dari Google Cloud: "
            "Credentials → OAuth client ID → Download JSON."
        )
    if not isinstance(config, dict) or not config.get("client_id") or not config.get("client_secret"):
        raise ValueError("client_id atau client_secret tidak ditemukan di file ini.")
    config.setdefault("auth_uri", "https://accounts.google.com/o/oauth2/auth")
    config.setdefault("token_uri", "https://oauth2.googleapis.com/token")
    config.setdefault("redirect_uris", ["http://localhost"])
    return json.dumps({kind: config}, indent=2), kind


def _client_type(path: Path) -> str:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return ""
    if "installed" in data:
        return "installed"
    if "web" in data:
        return "web"
    return ""


ACCOUNT_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _check_account(account: str) -> str:
    if not ACCOUNT_RE.match(account):
        raise HTTPException(status_code=400, detail="nama akun tidak valid")
    return account


def _channel_cache_path(settings: Settings, account: str) -> Path:
    return settings.db_path.parent / "channels" / f"{account}.json"


def _read_channel_cache(settings: Settings, account: str) -> dict[str, Any] | None:
    try:
        return json.loads(_channel_cache_path(settings, account).read_text())
    except (OSError, ValueError):
        return None


def _write_channel_cache(settings: Settings, account: str, info: dict[str, Any]) -> None:
    path = _channel_cache_path(settings, account)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info))
    os.chmod(path, 0o600)


def _normalize_public_url(value: str) -> str:
    raw = value.strip().rstrip("/")
    if not raw:
        return ""
    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL tidak valid. Contoh: https://studio.example.com")
    host = parsed.hostname.lower()
    if host.endswith(".youtube.com") or host == "youtube.com" or host.endswith(".google.com"):
        raise ValueError(
            "Itu URL channel YouTube, bukan URL Studio. Kosongkan kolom ini kalau Studio "
            "dibuka dari alamat sekarang."
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def _safe_public_url(settings: Settings) -> str:
    try:
        return _normalize_public_url(settings.public_url)
    except ValueError:
        return ""


def _redirect_uri(request: Request, settings: Settings) -> str:
    public = _safe_public_url(settings)
    if public:
        return f"{public}/api/auth/callback"
    base = _public_base(request, settings)
    host = urlparse(base).hostname or ""
    if _client_type(settings.client_secrets) == "installed" and host not in ("localhost", "127.0.0.1", "::1"):
        # Desktop clients accept any loopback port; a remote Studio can still finish by
        # pasting the redirected URL back into /api/auth/exchange.
        return "http://localhost:8000/api/auth/callback"
    return f"{base}/api/auth/callback"


def _verification_path(settings: Settings) -> Path:
    return settings.db_path.parent / "llm_verified.json"


def _read_verification(settings: Settings) -> dict[str, Any]:
    try:
        return json.loads(_verification_path(settings).read_text())
    except (OSError, ValueError):
        return {}


def _write_verification(settings: Settings, base_url: str, model: str) -> None:
    path = _verification_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.write_text(json.dumps({"base_url": base_url, "model": model, "at": stamp}))
    os.chmod(path, 0o600)


def _clear_verification(settings: Settings) -> None:
    _verification_path(settings).unlink(missing_ok=True)


def _llm_verified(settings: Settings) -> bool:
    record = _read_verification(settings)
    return bool(
        settings.llm_api_key
        and record.get("base_url") == settings.llm_base_url
        and record.get("model") == settings.llm_model
    )


def _friendly_llm_error(exc: Exception, probe: Settings) -> str:
    message = str(exc)
    lowered = message.lower()
    if "401" in message or "403" in message:
        return "API key ditolak oleh provider (401/403). Cek key dan pastikan providernya sesuai."
    if "404" in message:
        return f"Model '{probe.llm_model}' atau base URL tidak ditemukan (404). Coba model lain."
    if "429" in message:
        if "insufficient_quota" in lowered or "exceeded your current quota" in lowered:
            return (
                "Kuota/billing provider habis. Isi saldo di provider itu, atau pakai Groq "
                "(gratis) / model gratis OpenRouter."
            )
        return "Rate limit provider tercapai (429). Tunggu sebentar atau ganti model."
    if "connect" in lowered or "timeout" in lowered or "timed out" in lowered:
        return f"Tidak bisa menghubungi {probe.llm_base_url}. Cek koneksi internet atau base URL."
    return message


def _public_base(request: Request, current: Settings) -> str:
    public = _safe_public_url(current)
    if public:
        return public
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
    host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if not host:
        host = request.headers.get("host", "").strip()
    if proto and host:
        return f"{proto}://{host}"
    return str(request.base_url).rstrip("/")


def create_app(
    settings: Settings | None = None,
    client_factory: Callable[[str], Any] | None = None,
    env_file: Path | None = None,
    public_factory: Callable[[str], Any] | None = None,
) -> FastAPI:
    app = FastAPI(title="YTAgent Studio", version="0.1.0", docs_url="/api/docs")
    app.state.settings = settings or Settings.load()
    app.state.oauth_flows = {}
    app.state.public_factory = public_factory or PublicYouTube
    env_path = Path(env_file) if env_file is not None else PROJECT_ROOT / ".env"

    def get_store() -> Iterator[Store]:
        store = Store(app.state.settings.db_path)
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
            sorted(path.stem for path in app.state.settings.token_dir.glob("*.json"))
            if app.state.settings.token_dir.is_dir()
            else []
        )
        return {
            "timezone": app.state.settings.timezone_name,
            "language": app.state.settings.language,
            "style": app.state.settings.style,
            "llm_model": app.state.settings.llm_model,
            "llm_configured": bool(app.state.settings.llm_api_key),
            "llm_verified": _llm_verified(app.state.settings),
            "video_provider": app.state.settings.video_provider,
            "video_configured": bool(app.state.settings.video_api_key),
            "default_privacy": app.state.settings.default_privacy,
            "skills": SkillLibrary([app.state.settings.skills_dir]).names(),
            "voice_configured": app.state.settings.voice_file.is_file(),
            "accounts": accounts,
            "channel": _read_channel_cache(app.state.settings, accounts[0]) if accounts else None,
            "db_path": str(app.state.settings.db_path),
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
                start=parse_day(body.start, app.state.settings.timezone),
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
        library = SkillLibrary([app.state.settings.skills_dir])
        return [{"name": skill.name, "description": skill.description} for skill in library.list()]

    @app.get("/api/skills/{name}")
    def skill_detail(name: str) -> dict[str, Any]:
        try:
            skill = SkillLibrary([app.state.settings.skills_dir]).get(name)
        except SkillError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"name": skill.name, "description": skill.description, "body": skill.body}

    @app.post("/api/skills/{name}/run")
    def skill_run(name: str, body: SkillRunIn) -> dict[str, Any]:
        try:
            result = SkillLibrary([app.state.settings.skills_dir]).run_script(name, body.script, body.args)
        except SkillError as exc:
            fail(exc)
        return {"result": result}

    @app.post("/api/tools/hooks")
    def tool_hooks(body: HookIn) -> dict[str, Any]:
        try:
            return {"results": SkillLibrary([app.state.settings.skills_dir]).score_hooks(body.hooks)}
        except SkillError as exc:
            fail(exc)

    @app.post("/api/tools/lint")
    def tool_lint(body: LintIn) -> dict[str, Any]:
        try:
            return SkillLibrary([app.state.settings.skills_dir]).lint_packaging(body.title, body.thumbnail)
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
            when = parse_when(body.publish_at, app.state.settings.timezone)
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
            repurposer=Repurposer(llm, app.state.settings.language),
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

    @app.get("/api/settings")
    def get_settings(request: Request) -> dict[str, Any]:
        current = app.state.settings
        accounts = (
            sorted(path.stem for path in current.token_dir.glob("*.json"))
            if current.token_dir.is_dir()
            else []
        )
        return {
            "llm": {
                "base_url": current.llm_base_url,
                "model": current.llm_model,
                "key_set": bool(current.llm_api_key),
                "verified": _llm_verified(current),
                "verified_at": _read_verification(current).get("at") if _llm_verified(current) else None,
                "language": current.language,
                "timezone": current.timezone_name,
            },
            "youtube": {
                "client_secret": current.client_secrets.is_file(),
                "client_secret_path": str(current.client_secrets),
                "accounts": accounts,
                "token_dir": str(current.token_dir),
                "public_url": current.public_url,
                "client_type": _client_type(current.client_secrets),
                "redirect_uri": _redirect_uri(request, current),
                "public_key_set": bool(current.youtube_api_key),
            },
            "video": {
                "provider": current.video_provider,
                "key_set": bool(current.video_api_key),
            },
            "env_file": str(env_path),
            "env_file_exists": env_path.is_file(),
        }

    @app.post("/api/settings/llm")
    def save_llm(body: LLMIn) -> dict[str, Any]:
        if not body.base_url.strip() or not body.model.strip():
            raise HTTPException(status_code=400, detail="base URL dan model wajib diisi")
        try:
            ZoneInfo(body.timezone.strip() or "UTC")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"timezone tidak dikenal: {body.timezone}") from exc
        values = {
            "YTAGENT_LLM_BASE_URL": body.base_url.strip().rstrip("/"),
            "YTAGENT_LLM_MODEL": body.model.strip(),
            "YTAGENT_LANGUAGE": body.language.strip() or "id",
            "YTAGENT_TIMEZONE": body.timezone.strip() or "UTC",
        }
        if body.api_key and body.api_key.strip():
            values["YTAGENT_LLM_API_KEY"] = body.api_key.strip()
        try:
            _write_env(env_path, values)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"cannot write {env_path}: {exc}") from exc
        os.environ.update(values)
        current = app.state.settings
        app.state.settings = replace(
            current,
            llm_base_url=values["YTAGENT_LLM_BASE_URL"],
            llm_model=values["YTAGENT_LLM_MODEL"],
            llm_api_key=values.get("YTAGENT_LLM_API_KEY", current.llm_api_key),
            language=values["YTAGENT_LANGUAGE"],
            timezone=ZoneInfo(values["YTAGENT_TIMEZONE"]),
        )
        current = app.state.settings
        _clear_verification(current)
        return {
            "ok": True,
            "model": current.llm_model,
            "key_set": bool(current.llm_api_key),
            "verified": False,
            "timezone": current.timezone_name,
        }

    @app.post("/api/settings/test-llm")
    def test_llm(body: TestLLMIn) -> dict[str, Any]:
        current = app.state.settings
        key = (body.api_key or "").strip() or current.llm_api_key
        if not key:
            raise HTTPException(status_code=400, detail="isi API key terlebih dahulu")
        probe = replace(
            current,
            llm_base_url=body.base_url.strip().rstrip("/") or current.llm_base_url,
            llm_model=body.model.strip() or current.llm_model,
            llm_api_key=key,
        )
        llm = build_llm(probe)
        if llm is None:
            raise HTTPException(status_code=400, detail="LLM tidak terkonfigurasi")
        try:
            reply = llm.chat([{"role": "user", "content": "Reply with the single word: OK"}])
        except LLMError as exc:
            _clear_verification(app.state.settings)
            raise HTTPException(status_code=400, detail=_friendly_llm_error(exc, probe)) from exc
        _write_verification(app.state.settings, probe.llm_base_url, probe.llm_model)
        return {"ok": True, "model": probe.llm_model, "reply": (reply.get("content") or "").strip()[:200]}

    @app.post("/api/settings/youtube")
    def save_youtube(body: YouTubeIn) -> dict[str, Any]:
        try:
            public_url = _normalize_public_url(body.public_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        values = {"YTAGENT_PUBLIC_URL": public_url}
        try:
            _write_env(env_path, values)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"cannot write {env_path}: {exc}") from exc
        os.environ.update(values)
        app.state.settings = replace(app.state.settings, public_url=public_url)
        return {"ok": True, "public_url": app.state.settings.public_url}

    @app.post("/api/settings/client-secret")
    def save_client_secret(body: ClientSecretIn) -> dict[str, Any]:
        try:
            normalized, _ = _normalize_client_secret(body.content)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        path = app.state.settings.client_secrets
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(normalized)
            os.chmod(path, 0o600)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"cannot write {path}: {exc}") from exc
        return {"ok": True, "path": str(path), "client_type": _client_type(path)}

    @app.get("/api/auth/google-url")
    def google_url(request: Request, account: str = "default") -> dict[str, str]:
        from google_auth_oauthlib.flow import Flow

        current = app.state.settings
        if not current.client_secrets.is_file():
            raise HTTPException(status_code=400, detail="client_secret.json belum ada")
        redirect_uri = _redirect_uri(request, current)
        flow = Flow.from_client_secrets_file(str(current.client_secrets), SCOPES, redirect_uri=redirect_uri)
        url, state = flow.authorization_url(
            access_type="offline", include_granted_scopes="true", prompt="consent"
        )
        if not state:
            raise HTTPException(status_code=500, detail="Google tidak mengembalikan state")
        app.state.oauth_flows[state] = (flow, account)
        return {"url": url, "redirect_uri": redirect_uri}

    @app.get("/api/auth/callback")
    def google_callback(code: str = "", state: str = "") -> HTMLResponse:
        entry = app.state.oauth_flows.pop(state, None)
        if entry is None:
            return HTMLResponse("<h2>State tidak dikenal.</h2><p>Ulangi dari Studio.</p>", status_code=400)
        flow, account = entry
        try:
            flow.fetch_token(code=code)
        except Exception as exc:
            return HTMLResponse(f"<h2>Gagal menukar kode.</h2><pre>{exc}</pre>", status_code=400)
        current = app.state.settings
        current.token_dir.mkdir(parents=True, exist_ok=True)
        token_path = current.token_path(account)
        token_path.write_text(flow.credentials.to_json())
        os.chmod(token_path, 0o600)
        return HTMLResponse(
            "<body style='font-family:system-ui;background:#0b0d12;color:#e9ecf4;padding:40px'>"
            f"<h2>Channel terhubung sebagai '{account}'.</h2>"
            "<p>Kembali ke Studio dan klik Cek status.</p></body>"
        )

    @app.get("/api/download")
    def download() -> FileResponse:
        target = app.state.settings.db_path.parent / "ytagent-studio.zip"
        path = build_archive(target)
        return FileResponse(path, filename="ytagent-studio.zip", media_type="application/zip")

    @app.post("/api/auth/exchange")
    def auth_exchange(body: RedirectIn) -> dict[str, Any]:
        parsed = urlparse(body.redirect_url.strip())
        params = parse_qs(parsed.query)
        code = (params.get("code") or [""])[0]
        state = (params.get("state") or [""])[0]
        if not code or not state:
            raise HTTPException(status_code=400, detail="URL tidak berisi parameter code dan state")
        entry = app.state.oauth_flows.pop(state, None)
        if entry is None:
            raise HTTPException(status_code=400, detail="Sesi OAuth kedaluwarsa. Klik Hubungkan lagi.")
        flow, account = entry
        try:
            flow.fetch_token(code=code)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Gagal menukar kode: {exc}") from exc
        current = app.state.settings
        current.token_dir.mkdir(parents=True, exist_ok=True)
        token_path = current.token_path(account)
        token_path.write_text(flow.credentials.to_json())
        os.chmod(token_path, 0o600)
        return {"ok": True, "account": account}

    @app.post("/api/youtube/api-key")
    def save_youtube_key(body: YouTubeKeyIn) -> dict[str, Any]:
        key = body.api_key.strip()
        if not key:
            raise HTTPException(status_code=400, detail="API key kosong.")
        try:
            app.state.public_factory(key).verify()
        except PublicAPIError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            _write_env(env_path, {"YTAGENT_YOUTUBE_API_KEY": key})
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"cannot write {env_path}: {exc}") from exc
        os.environ["YTAGENT_YOUTUBE_API_KEY"] = key
        app.state.settings = replace(app.state.settings, youtube_api_key=key)
        return {"ok": True, "key_set": True}

    @app.delete("/api/youtube/api-key")
    def clear_youtube_key() -> dict[str, Any]:
        try:
            _write_env(env_path, {"YTAGENT_YOUTUBE_API_KEY": ""})
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"cannot write {env_path}: {exc}") from exc
        os.environ.pop("YTAGENT_YOUTUBE_API_KEY", None)
        app.state.settings = replace(app.state.settings, youtube_api_key="")
        return {"ok": True, "key_set": False}

    @app.get("/api/youtube/public/channel")
    def public_channel(q: str, videos: int = 12) -> dict[str, Any]:
        key = app.state.settings.youtube_api_key
        if not key:
            raise HTTPException(status_code=400, detail="Belum ada API key YouTube. Simpan dulu di panel.")
        client = app.state.public_factory(key)
        try:
            channel = client.resolve_channel(q)
            items = client.channel_videos(channel.get("uploads", ""), videos)
        except PublicAPIError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"channel": channel, "videos": items}

    @app.delete("/api/auth/accounts/{account}")
    def delete_account(account: str) -> dict[str, Any]:
        safe = _check_account(account)
        current = app.state.settings
        try:
            token_path = current.token_path(safe)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        token_path.unlink(missing_ok=True)
        _channel_cache_path(current, safe).unlink(missing_ok=True)
        return {"ok": True, "account": safe}

    @app.get("/api/channel")
    def channel(account: str = "default", store: Store = Depends(get_store)) -> dict[str, Any]:
        account = _check_account(account)
        try:
            info = factory_for(store)(account).my_channel()
        except YouTubeError as exc:
            fail(exc)
            raise
        snippet = info.get("snippet") or {}
        stats = info.get("statistics") or {}
        thumbnails = snippet.get("thumbnails") or {}
        thumb = (thumbnails.get("medium") or thumbnails.get("default") or {}).get("url")
        payload = {
            "account": account,
            "id": info.get("id"),
            "title": snippet.get("title"),
            "description": snippet.get("description"),
            "thumbnail": thumb,
            "subscribers": stats.get("subscriberCount"),
            "videos": stats.get("videoCount"),
        }
        _write_channel_cache(app.state.settings, account, payload)
        return payload

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app
