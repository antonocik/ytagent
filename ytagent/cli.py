from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import asdict
from datetime import datetime, time
from pathlib import Path
from typing import Any

from .agent import YouTubeAgent
from .config import PROJECT_ROOT, Settings
from .db import Store
from .llm import LLMError, build_llm
from .mimic import (
    DryRunGenerator,
    MimicPipeline,
    RightsError,
    VideoToolError,
    VisionAnalyser,
    build_generator,
    check_rights,
    load_brief,
)
from .planner import ContentPlanner
from .repurpose import Repurposer
from .scheduler import Scheduler
from .skills import SkillError, SkillLibrary, build_skill_tools
from .tools import Tool, build_tools, default_client_factory, parse_day, parse_when
from .youtube import YouTubeClient, YouTubeError


def _store(settings: Settings) -> Store:
    return Store(settings.db_path)


def _planner(settings: Settings, store: Store) -> ContentPlanner:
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


def _scheduler(settings: Settings, store: Store, planner: ContentPlanner) -> Scheduler:
    return Scheduler(
        store=store,
        planner=planner,
        client_factory=default_client_factory(settings, store),
        default_category_id=settings.default_category_id,
    )


def _format_slot(slot: dict[str, Any], tz: Any) -> str:
    when = datetime.fromisoformat(slot["scheduled_for"]).astimezone(tz)
    title = slot.get("title") or slot["topic"]
    video = slot.get("video_id") or "-"
    error = f"  ! {slot['error']}" if slot.get("error") else ""
    return f"{slot['id']:>3}  {when:%Y-%m-%d %H:%M}  {slot['status']:<9}  {video:<12}  {title[:58]}{error}"


def cmd_auth(args: argparse.Namespace, settings: Settings) -> int:
    path = YouTubeClient.authorize(settings, args.account)
    print(f"token saved: {path}")
    return 0


def cmd_accounts(args: argparse.Namespace, settings: Settings) -> int:
    if not settings.token_dir.exists():
        print("no accounts yet; run: ytagent auth --account main")
        return 0
    for token in sorted(settings.token_dir.glob("*.json")):
        print(token.stem)
    return 0


def cmd_plan(args: argparse.Namespace, settings: Settings) -> int:
    topics = [t.strip() for t in args.topics.split(",") if t.strip()]
    with _store(settings) as store:
        planner = _planner(settings, store)
        ids = planner.create_calendar(
            start=parse_day(args.start, settings.timezone),
            days=args.days,
            per_week=args.per_week,
            topics=topics,
            at=time.fromisoformat(args.time),
            account=args.account,
        )
        store.log("plan", payload={"topics": topics, "ids": ids})
        for slot_id in ids:
            print(_format_slot(store.get_slot(slot_id), settings.timezone))
    print(f"created {len(ids)} slots")
    return 0


def cmd_list(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        for slot in store.list_slots(status=args.status, limit=args.limit):
            print(_format_slot(slot, settings.timezone))
    return 0


def cmd_draft(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        slot = store.get_slot(args.slot_id)
        if not slot:
            print(f"slot {args.slot_id} not found", file=sys.stderr)
            return 1
        draft = _planner(settings, store).draft(slot, force=args.force)
        print(json.dumps(draft.__dict__, ensure_ascii=False, indent=2))
    return 0


def cmd_attach(args: argparse.Namespace, settings: Settings) -> int:
    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"file not found: {path}", file=sys.stderr)
        return 1
    with _store(settings) as store:
        slot = store.get_slot(args.slot_id)
        if not slot:
            print(f"slot {args.slot_id} not found", file=sys.stderr)
            return 1
        store.update_slot(slot["id"], source_file=str(path.resolve()))
        if slot["status"] == "planned":
            _planner(settings, store).draft(store.get_slot(slot["id"]))
        print(_format_slot(store.get_slot(slot["id"]), settings.timezone))
    return 0


def cmd_tick(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        scheduler = _scheduler(settings, store, _planner(settings, store))
        if args.watch:
            print(f"watching every {args.interval}s; Ctrl+C to stop", flush=True)
            try:
                scheduler.run_forever(args.interval)
            except KeyboardInterrupt:
                print("stopped")
            return 0
        results = scheduler.tick()
        for result in results:
            print(result)
        if not results:
            print("nothing due")
    return 0


def cmd_retry(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        slot = store.get_slot(args.slot_id)
        if not slot:
            print(f"slot {args.slot_id} not found", file=sys.stderr)
            return 1
        if slot["status"] != "failed":
            print(f"slot {args.slot_id} is '{slot['status']}', only failed slots can be retried")
            return 1
        store.update_slot(slot["id"], status="drafted", error=None)
        print(_format_slot(store.get_slot(slot["id"]), settings.timezone))
    return 0


def cmd_videos(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        client = default_client_factory(settings, store)(args.account)
        videos = client.list_my_videos(args.limit)
        for video in videos:
            print(f"{video.id}  {video.privacy:<8}  {video.duration:<10}  {video.title[:60]}")
        print(f"{len(videos)} videos")
    return 0


def cmd_update(args: argparse.Namespace, settings: Settings) -> int:
    description = args.description
    if args.description_file:
        description = Path(args.description_file).read_text(encoding="utf-8")
    tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
    if not any([args.title, description, tags, args.privacy]):
        print("nothing to update; pass --title, --description, --tags or --privacy", file=sys.stderr)
        return 1
    with _store(settings) as store:
        client = default_client_factory(settings, store)(args.account)
        video = client.update_metadata(
            video_id=args.video_id,
            title=args.title,
            description=description,
            tags=tags,
            privacy=args.privacy,
        )
        store.log("update", target=video.id, payload=vars(args))
        print(f"{video.id}  {video.privacy}  {video.title}")
    return 0


def cmd_schedule(args: argparse.Namespace, settings: Settings) -> int:
    publish_at = parse_when(args.at, settings.timezone)
    with _store(settings) as store:
        client = default_client_factory(settings, store)(args.account)
        video = client.set_schedule(args.video_id, publish_at)
        store.log("schedule", target=video.id, payload={"publish_at": publish_at.isoformat()})
        print(f"{video.id} scheduled for {video.publish_at} ({video.privacy})")
    return 0


def cmd_duplicate(args: argparse.Namespace, settings: Settings) -> int:
    publish_at = parse_when(args.at, settings.timezone) if args.at else None
    with _store(settings) as store:
        factory = default_client_factory(settings, store)
        repurposer = Repurposer(build_llm(settings), settings.language)
        video = repurposer.duplicate(
            source_client=factory(args.from_account),
            video_id=args.video_id,
            target_client=factory(args.to),
            source_file=args.file,
            publish_at=publish_at,
            title=args.title,
            rewrite=args.rewrite,
            privacy=args.privacy,
        )
        store.log("duplicate", target=args.video_id, result={"new_video_id": video.id})
        print(f"{video.id}  {video.privacy}  {video.title}")
    return 0


def cmd_shorts(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        client = default_client_factory(settings, store)(args.account)
        video = client.get_video(args.video_id)
        plan = Repurposer(build_llm(settings), settings.language).shorts_plan(
            video, clip_seconds=args.clip_seconds, max_clips=args.max_clips
        )
        print(f"{plan.title} ({plan.source_id})")
        if not plan.clips:
            print("video is shorter than one clip")
        for index, clip in enumerate(plan.clips, start=1):
            print(f"\nclip {index}: {clip.start_seconds}s-{clip.end_seconds}s  {clip.hook}")
            print(clip.ffmpeg_command(args.file, f"short_{index}.mp4"))
    return 0


def _mimic(settings: Settings, store: Store, params: dict[str, Any]) -> dict[str, Any]:
    source = Path(params["source_file"]).expanduser()
    if not source.is_file():
        raise ValueError(f"file not found: {source}")

    attestation = check_rights(
        video_id=params.get("video_id"),
        rights=params.get("rights"),
        license_ref=params.get("license_ref"),
        account=params.get("account", "default"),
        client_factory=default_client_factory(settings, store) if params.get("video_id") else None,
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
            _planner(settings, store).draft(store.get_slot(slot["id"]))

    return {
        "brief": result.brief.to_dict(),
        "prompts": result.prompts,
        "outputs": result.outputs,
        "rights": asdict(attestation),
        "dry_run": isinstance(generator, DryRunGenerator),
    }


def cmd_mimic(args: argparse.Namespace, settings: Settings) -> int:
    params = dict(vars(args))
    params["source_file"] = params.pop("file")
    with _store(settings) as store:
        result = _mimic(settings, store, params)
        rights = result["rights"]
        verified = "verified" if rights["verified"] else "attested"
        print(f"rights: {rights['mode']} ({verified})")
        print("brief:", json.dumps(result["brief"], ensure_ascii=False, indent=2))
        for index, prompt in enumerate(result["prompts"], start=1):
            print(f"\nprompt {index}:\n{prompt}")
        print("\noutputs:")
        for output in result["outputs"]:
            print(f"  {output}")
        if result["dry_run"]:
            print(
                "\ndry-run: prompts saved, no video generated. "
                "Set YTAGENT_VIDEO_API_KEY to render with the provider."
            )
        if args.attach_slot:
            print(_format_slot(store.get_slot(args.attach_slot), settings.timezone))
    return 0


def cmd_skill(args: argparse.Namespace, settings: Settings) -> int:
    library = SkillLibrary([settings.skills_dir])
    if args.action == "list":
        skills = library.list()
        if not skills:
            print(f"no skills installed in {settings.skills_dir}")
            return 0
        for skill in skills:
            first_sentence = skill.description.split(". ")[0]
            print(f"{skill.name:<14} {first_sentence[:105]}")
        return 0
    if not args.name:
        print("usage: ytagent skill show NAME | ytagent skill run NAME SCRIPT [args...]", file=sys.stderr)
        return 1
    if args.action == "show":
        print(library.get(args.name).body)
        return 0
    if not args.script:
        print("usage: ytagent skill run NAME SCRIPT [args...]", file=sys.stderr)
        return 1
    extra = list(args.extra)
    if extra and extra[0] == "--":
        extra = extra[1:]
    print(json.dumps(library.run_script(args.name, args.script, extra), ensure_ascii=False, indent=2))
    return 0


def cmd_voice(args: argparse.Namespace, settings: Settings) -> int:
    if args.init:
        if settings.voice_file.exists() and not args.force:
            print(f"{settings.voice_file} already exists; use --force to overwrite")
            return 1
        template = PROJECT_ROOT / "templates" / "voice.md"
        settings.voice_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(template, settings.voice_file)
        print(f"created {settings.voice_file} - fill it in before drafting")
        return 0
    if settings.voice_file.is_file():
        print(settings.voice_file.read_text(encoding="utf-8"))
    else:
        print(f"no voice file at {settings.voice_file}; run: ytagent voice --init")
    return 0


def cmd_agent(args: argparse.Namespace, settings: Settings) -> int:
    llm = build_llm(settings)
    if llm is None:
        print("set YTAGENT_LLM_API_KEY to use the agent", file=sys.stderr)
        return 1
    with _store(settings) as store:
        planner = _planner(settings, store)
        factory = default_client_factory(settings, store)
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
            handler=lambda payload: _mimic(settings, store, payload),
        )
        library = SkillLibrary([settings.skills_dir])
        skill_tools = build_skill_tools(library) if library.names() else []
        tools = build_tools(
            store=store,
            planner=planner,
            scheduler=_scheduler(settings, store, planner),
            repurposer=Repurposer(llm, settings.language),
            client_factory=factory,
            settings=settings,
            extra_tools=[mimic_tool, *skill_tools],
        )
        agent = YouTubeAgent(llm, tools, max_steps=args.max_steps)
        print(agent.run(" ".join(args.message)))
    return 0


def cmd_actions(args: argparse.Namespace, settings: Settings) -> int:
    with _store(settings) as store:
        for row in store.recent_actions(args.limit):
            print(f"{row['ts']}  {row['action']:<12}  {row['target'] or '-'}  {row['result'] or ''}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ytagent", description="Scheduled YouTube content agent")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("auth", help="run OAuth flow for a channel account")
    p.add_argument("--account", default="default")
    p.set_defaults(func=cmd_auth)

    p = sub.add_parser("accounts", help="list authorised accounts")
    p.set_defaults(func=cmd_accounts)

    p = sub.add_parser("plan", help="create a recurring content calendar")
    p.add_argument("--topics", required=True, help="comma separated topics")
    p.add_argument("--start", help="YYYY-MM-DD, default today")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--per-week", type=int, default=3, dest="per_week")
    p.add_argument("--time", default="10:00", help="HH:MM in channel timezone")
    p.add_argument("--account", default="default")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("list", help="list calendar slots")
    p.add_argument("--status")
    p.add_argument("--limit", type=int, default=100)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("draft", help="draft metadata for a slot")
    p.add_argument("slot_id", type=int)
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_draft)

    p = sub.add_parser("attach", help="attach a local master file to a slot")
    p.add_argument("slot_id", type=int)
    p.add_argument("--file", required=True)
    p.set_defaults(func=cmd_attach)

    p = sub.add_parser("tick", help="run one scheduler pass (or watch continuously)")
    p.add_argument("--watch", action="store_true")
    p.add_argument("--interval", type=int, default=300)
    p.set_defaults(func=cmd_tick)

    p = sub.add_parser("retry", help="reset a failed slot so it is retried")
    p.add_argument("slot_id", type=int)
    p.set_defaults(func=cmd_retry)

    p = sub.add_parser("videos", help="list videos on the authorised channel")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--account", default="default")
    p.set_defaults(func=cmd_videos)

    p = sub.add_parser("update", help="update metadata of your own video")
    p.add_argument("video_id")
    p.add_argument("--title")
    p.add_argument("--description")
    p.add_argument("--description-file")
    p.add_argument("--tags", help="comma separated")
    p.add_argument("--privacy", choices=["private", "unlisted", "public"])
    p.add_argument("--account", default="default")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("schedule", help="set publish time for an uploaded video")
    p.add_argument("video_id")
    p.add_argument("--at", required=True, help="ISO 8601 datetime")
    p.add_argument("--account", default="default")
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("duplicate", help="re-upload your own video to another owned channel")
    p.add_argument("video_id")
    p.add_argument("--file", required=True, help="local master file")
    p.add_argument("--to", required=True, help="target account name")
    p.add_argument("--from-account", default="default", dest="from_account")
    p.add_argument("--at", help="ISO 8601 publish time")
    p.add_argument("--title")
    p.add_argument("--rewrite", action="store_true", help="let the LLM rewrite metadata")
    p.add_argument("--privacy", default="private", choices=["private", "unlisted", "public"])
    p.set_defaults(func=cmd_duplicate)

    p = sub.add_parser("shorts", help="propose Shorts cuts for your own video")
    p.add_argument("video_id")
    p.add_argument("--file", default="input.mp4", help="source file used in the ffmpeg command")
    p.add_argument("--clip-seconds", type=int, default=45, dest="clip_seconds")
    p.add_argument("--max-clips", type=int, default=3, dest="max_clips")
    p.add_argument("--account", default="default")
    p.set_defaults(func=cmd_shorts)

    p = sub.add_parser("mimic", help="generate new variations from your own or licensed video")
    p.add_argument("--file", required=True, help="local source video")
    p.add_argument("--video-id", dest="video_id", help="verify ownership against this video id")
    p.add_argument("--rights", choices=["own", "licensed"])
    p.add_argument("--license-ref", dest="license_ref", help="license or permission reference")
    p.add_argument("--account", default="default")
    p.add_argument("--out", default="data/mimic")
    p.add_argument("--variations", type=int, default=1)
    p.add_argument("--frames", type=int, default=6)
    p.add_argument("--duration", type=int, default=8)
    p.add_argument("--aspect-ratio", default="16:9", dest="aspect_ratio")
    p.add_argument("--brief", help="JSON brief to skip frame analysis")
    p.add_argument("--attach-slot", type=int, dest="attach_slot")
    p.add_argument("--dry-run", action="store_true", dest="dry_run")
    p.set_defaults(func=cmd_mimic)

    p = sub.add_parser("skill", help="list, show or run bundled YouTube skills")
    p.add_argument("action", choices=["list", "show", "run"])
    p.add_argument("name", nargs="?")
    p.add_argument("script", nargs="?")
    p.add_argument("extra", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_skill)

    p = sub.add_parser("voice", help="create or show the voice profile used by drafting")
    p.add_argument("--init", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_voice)

    p = sub.add_parser("agent", help="ask the agent to do something")
    p.add_argument("message", nargs="+")
    p.add_argument("--max-steps", type=int, default=10, dest="max_steps")
    p.set_defaults(func=cmd_agent)

    p = sub.add_parser("actions", help="show recent actions")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=cmd_actions)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = Settings.load()
    try:
        return args.func(args, settings)
    except (YouTubeError, LLMError, VideoToolError, RightsError, SkillError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
