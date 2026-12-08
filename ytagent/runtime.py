from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable

from .config import Settings
from .llm import build_llm
from .mimic import (
    DryRunGenerator,
    MimicPipeline,
    VisionAnalyser,
    build_generator,
    check_rights,
    load_brief,
)
from .planner import ContentPlanner
from .scheduler import Scheduler
from .skills import SkillLibrary, build_skill_tools
from .tools import Tool, default_client_factory


def build_planner(settings: Settings, store: Any) -> ContentPlanner:
    library = SkillLibrary([settings.skills_dir])
    names = library.names()
    return ContentPlanner(
        store=store,
        llm=build_llm(settings),
        timezone=settings.timezone,
        language=settings.language,
        style=settings.style,
        playbook=library.playbook(["yt-script", "yt-package", "yt-seo"], limit=2500) if names else "",
        voice=library.voice(settings.voice_file),
        title_linter=library.lint_packaging if "yt-package" in names else None,
    )


def build_scheduler(
    settings: Settings,
    store: Any,
    planner: ContentPlanner,
    client_factory: Callable[[str], Any] | None = None,
) -> Scheduler:
    return Scheduler(
        store=store,
        planner=planner,
        client_factory=client_factory or default_client_factory(settings, store),
        default_category_id=settings.default_category_id,
    )


def run_mimic(
    settings: Settings,
    store: Any,
    params: dict[str, Any],
    client_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    source = Path(params["source_file"]).expanduser()
    if not source.is_file():
        raise ValueError(f"file not found: {source}")

    attestation = check_rights(
        video_id=params.get("video_id"),
        rights=params.get("rights"),
        license_ref=params.get("license_ref"),
        account=params.get("account", "default"),
        client_factory=(client_factory or default_client_factory(settings, store))
        if params.get("video_id")
        else None,
        store=store,
    )
    brief = load_brief(params["brief"]) if params.get("brief") else None
    llm = build_llm(settings)
    vision = VisionAnalyser(llm) if llm else None
    if brief is None and vision is None:
        raise ValueError("set YTAGENT_LLM_API_KEY for frame analysis, or pass a brief file")

    generator = build_generator(settings, dry_run=bool(params.get("dry_run")))
    result = MimicPipeline(vision, generator, store=store).run(
        source_file=source,
        out_dir=params.get("out") or "data/mimic",
        variations=int(params.get("variations", 1)),
        frame_count=int(params.get("frames", 6)),
        duration=int(params.get("duration", 8)),
        aspect_ratio=params.get("aspect_ratio", "16:9"),
        brief=brief,
        attach_slot=params.get("attach_slot"),
    )

    slot_id = params.get("attach_slot")
    if slot_id is not None:
        slot = store.get_slot(int(slot_id))
        if slot and slot["status"] == "planned":
            build_planner(settings, store).draft(store.get_slot(slot["id"]))

    return {
        "brief": result.brief.to_dict(),
        "prompts": result.prompts,
        "outputs": result.outputs,
        "rights": asdict(attestation),
        "dry_run": isinstance(generator, DryRunGenerator),
    }


def build_extra_tools(
    settings: Settings,
    store: Any,
    client_factory: Callable[[str], Any] | None = None,
) -> list[Tool]:
    factory = client_factory or default_client_factory(settings, store)
    mimic_tool = Tool(
        name="mimic_video",
        description=(
            "Analyse one of the user's owned or licensed videos and generate new variation "
            "videos from a scene brief (video -> prompt -> video). Never accepts third-party "
            "content without a license reference."
        ),
        parameters={
            "type": "object",
            "properties": {
                "source_file": {"type": "string"},
                "video_id": {"type": "string", "description": "own video id to verify ownership"},
                "rights": {"type": "string", "enum": ["own", "licensed"]},
                "license_ref": {"type": "string"},
                "variations": {"type": "integer", "default": 1},
                "duration": {"type": "integer", "default": 8},
                "aspect_ratio": {"type": "string", "default": "16:9"},
                "attach_slot": {"type": "integer"},
                "dry_run": {"type": "boolean", "default": False},
                "out": {"type": "string", "default": "data/mimic"},
            },
            "required": ["source_file"],
            "additionalProperties": False,
        },
        handler=lambda payload: run_mimic(settings, store, payload, client_factory=factory),
    )
    library = SkillLibrary([settings.skills_dir])
    tools = [mimic_tool]
    if library.names():
        tools.extend(build_skill_tools(library))
    return tools
