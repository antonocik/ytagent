from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .llm import LLMError
from .planner import Draft, fallback_draft
from .youtube import YouTubeError

REWRITE_SYSTEM = (
    "You rewrite YouTube metadata for a second channel owned by the same creator. "
    "Keep the facts, change the wording, and reply with a single JSON object."
)

REWRITE_PROMPT = """Tulis ulang metadata video berikut agar terasa segar, tanpa mengubah fakta.

Judul lama: {title}
Deskripsi lama: {description}
Tag lama: {tags}
Bahasa: {language}

Balas JSON: {{"title": "...", "description": "...", "tags": ["..."]}}"""


@dataclass
class ShortClip:
    start_seconds: int
    end_seconds: int
    hook: str

    def ffmpeg_command(self, source: str, output: str) -> str:
        return (
            f'ffmpeg -ss {self.start_seconds} -to {self.end_seconds} -i "{source}" '
            f'-vf "scale=-2:1920,crop=1080:1920" -c:v libx264 -crf 20 '
            f'-c:a aac -b:a 128k "{output}"'
        )


@dataclass
class RepurposePlan:
    source_id: str
    title: str
    description: str
    tags: list[str] = field(default_factory=list)
    clips: list[ShortClip] = field(default_factory=list)


def parse_iso_duration(value: str) -> int:
    match = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value or "")
    if not match:
        return 0
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return days * 86_400 + hours * 3_600 + minutes * 60 + seconds


class Repurposer:
    """Derives new content from videos the authenticated account already owns."""

    def __init__(self, llm: Any = None, language: str = "id") -> None:
        self.llm = llm
        self.language = language

    def rewrite(self, video: Any, style: str = "fresh") -> Draft:
        if self.llm is None:
            draft = fallback_draft(video.title)
            return Draft(
                title=f"{draft.title}",
                description=video.description or draft.description,
                tags=list(video.tags) or draft.tags,
            )
        prompt = REWRITE_PROMPT.format(
            title=video.title,
            description=(video.description or "")[:1500],
            tags=", ".join(video.tags),
            language=self.language,
        )
        try:
            data = self.llm.complete_json(REWRITE_SYSTEM, prompt, temperature=0.8)
        except LLMError:
            return Draft(video.title, video.description, list(video.tags))
        tags = data.get("tags") if isinstance(data.get("tags"), list) else list(video.tags)
        return Draft(
            title=str(data.get("title") or video.title).strip()[:100],
            description=str(data.get("description") or video.description).strip()[:5000],
            tags=[str(t).strip().lower() for t in tags if str(t).strip()][:15],
        )

    def duplicate(
        self,
        source_client: Any,
        video_id: str,
        target_client: Any,
        source_file: str | Path,
        publish_at: datetime | None = None,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        privacy: str = "private",
        rewrite: bool = False,
    ) -> Any:
        video = source_client.assert_owned(video_id)
        file_path = Path(source_file)
        if not file_path.is_file():
            raise YouTubeError(
                f"source file not found: {file_path}. The YouTube API cannot download videos; "
                "export the original master from YouTube Studio and pass it here."
            )
        draft = self.rewrite(video) if rewrite else Draft(video.title, video.description, list(video.tags))
        return target_client.upload(
            path=file_path,
            title=title or draft.title,
            description=description if description is not None else draft.description,
            tags=tags if tags is not None else draft.tags,
            publish_at=publish_at,
            privacy=privacy,
        )

    def shorts_plan(self, video: Any, clip_seconds: int = 45, max_clips: int = 3) -> RepurposePlan:
        total = parse_iso_duration(getattr(video, "duration", "")) or 0
        clips: list[ShortClip] = []
        if total >= clip_seconds:
            starts = _even_starts(total, clip_seconds, max_clips)
            for index, start in enumerate(starts, start=1):
                clips.append(
                    ShortClip(
                        start_seconds=start,
                        end_seconds=min(start + clip_seconds, total),
                        hook=f"Potongan {index}: {video.title}",
                    )
                )
        return RepurposePlan(
            source_id=video.id,
            title=video.title,
            description=video.description,
            tags=list(video.tags),
            clips=clips,
        )


def _even_starts(total: int, clip_seconds: int, max_clips: int) -> list[int]:
    usable = max(total - clip_seconds, 0)
    if max_clips <= 1 or usable == 0:
        return [0]
    step = usable / (max_clips - 1)
    return sorted({int(round(index * step)) for index in range(max_clips)})
