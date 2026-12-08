from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .tools import Tool

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ROOTS = [PROJECT_ROOT / ".agents" / "skills", Path.home() / ".claude" / "skills"]


class SkillError(RuntimeError):
    """Raised when a bundled skill cannot be loaded or fails to run."""


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path
    description: str
    body: str


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text.strip()
    _, frontmatter, body = text.split("---", 2)
    meta: dict[str, str] = {}
    key: str | None = None
    for line in frontmatter.splitlines():
        if line.strip() and ":" in line and not line.startswith(" "):
            key, value = line.split(":", 1)
            key = key.strip()
            meta[key] = value.strip()
        elif key and line.startswith(" "):
            meta[key] = f"{meta[key]} {line.strip()}".strip()
    for name, value in meta.items():
        meta[name] = value.lstrip(">-").strip()
    return meta, body.strip()


class SkillLibrary:
    """Loads SKILL.md playbooks and runs their bundled stdlib Python tools."""

    def __init__(self, roots: Iterable[str | Path] | None = None, timeout: float = 60.0) -> None:
        self.roots = [Path(root) for root in (roots if roots is not None else DEFAULT_ROOTS)]
        self.timeout = timeout

    def _skill_dirs(self) -> list[Path]:
        found: dict[str, Path] = {}
        for root in self.roots:
            if not root.is_dir():
                continue
            for child in sorted(root.iterdir()):
                if child.is_dir() and (child / "SKILL.md").is_file():
                    found.setdefault(child.name, child)
        return [found[name] for name in sorted(found)]

    def _load(self, path: Path) -> Skill:
        meta, body = _parse_frontmatter((path / "SKILL.md").read_text(encoding="utf-8"))
        return Skill(
            name=meta.get("name") or path.name,
            path=path,
            description=meta.get("description", ""),
            body=body,
        )

    def list(self) -> list[Skill]:
        return [self._load(path) for path in self._skill_dirs()]

    def names(self) -> list[str]:
        return [path.name for path in self._skill_dirs()]

    def get(self, name: str) -> Skill:
        for path in self._skill_dirs():
            if path.name == name:
                return self._load(path)
        raise SkillError(f"skill not found: {name}. Available: {', '.join(self.names()) or 'none'}")

    def playbook(self, names: Iterable[str] | None = None, limit: int = 3000) -> str:
        skills = self.list() if names is None else [self.get(name) for name in names]
        if not skills:
            return ""
        share = max(600, limit // len(skills))
        chunks: list[str] = []
        used = 0
        for skill in skills:
            if used >= limit:
                break
            body = skill.body[: min(share, limit - used)]
            if body:
                chunks.append(f"## {skill.name}\n{body}")
                used += len(body)
        return "\n\n".join(chunks)

    def voice(self, path: str | Path) -> str:
        file = Path(path)
        return file.read_text(encoding="utf-8").strip() if file.is_file() else ""

    # --- tool runners ----------------------------------------------------
    def run_script(
        self,
        skill: str,
        script: str,
        args: Iterable[str | int | float] = (),
        timeout: float | None = None,
    ) -> Any:
        script_path = self.get(skill).path / script
        if not script_path.is_file():
            raise SkillError(f"script not found: {script_path}")
        command = [sys.executable, str(script_path), *[str(arg) for arg in args], "--json"]
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=timeout or self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise SkillError(f"{skill}/{script} timed out") from exc
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "skill failed").strip()
            raise SkillError(message[:600])
        output = proc.stdout.strip()
        try:
            return json.loads(output)
        except json.JSONDecodeError as exc:
            raise SkillError(f"{skill}/{script} returned non-JSON output: {output[:300]}") from exc

    def score_hooks(self, hooks: list[str], timeout: float | None = None) -> list[dict[str, Any]]:
        cleaned = [hook.strip() for hook in hooks if hook and hook.strip()]
        if not cleaned:
            raise SkillError("at least one hook is required")
        if len(cleaned) == 1:
            return self.run_script("yt-script", "hookscore.py", ["--hook", cleaned[0]], timeout)
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
            handle.write("\n".join(cleaned))
            temp_path = Path(handle.name)
        try:
            return self.run_script("yt-script", "hookscore.py", [temp_path], timeout)
        finally:
            temp_path.unlink(missing_ok=True)

    def lint_packaging(
        self, title: str, thumbnail: str | None = None, timeout: float | None = None
    ) -> dict[str, Any]:
        args: list[str] = ["--title", title]
        if thumbnail:
            args += ["--thumb", thumbnail]
        rows = self.run_script("yt-package", "title.py", args, timeout)
        return rows[0] if rows else {}

    def edit_decisions(self, transcript: str, floor: float | None = None) -> dict[str, Any]:
        args: list[str | float] = [transcript]
        if floor is not None:
            args += ["--floor", floor]
        return self.run_script("yt-edit", "deadair.py", args)

    def chapters(self, transcript: str, target: int | None = None) -> dict[str, Any]:
        args: list[str | int] = [transcript]
        if target is not None:
            args += ["--target", target]
        return self.run_script("yt-chapters", "chapters.py", args)

    def retention(
        self, csv_path: str, duration: int | None = None, transcript: str | None = None
    ) -> dict[str, Any]:
        args: list[str | int] = [csv_path]
        if duration is not None:
            args += ["--duration", duration]
        if transcript:
            args += ["--transcript", transcript]
        return self.run_script("yt-retention", "retention.py", args)

    def viral_outliers(self, collected: str, min_multiple: float | None = None) -> dict[str, Any]:
        args: list[str | float] = [collected]
        if min_multiple is not None:
            args += ["--min", min_multiple]
        return self.run_script("yt-viral", "swipe.py", args)


def _schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }


def build_skill_tools(library: SkillLibrary) -> list[Tool]:
    def score_hook(args: dict[str, Any]) -> dict[str, Any]:
        hooks = args.get("hooks")
        if isinstance(hooks, str):
            hooks = [hooks]
        return {"results": library.score_hooks(list(hooks or []))}

    def lint_packaging(args: dict[str, Any]) -> dict[str, Any]:
        return library.lint_packaging(args["title"], args.get("thumbnail"))

    def make_chapters(args: dict[str, Any]) -> dict[str, Any]:
        return library.chapters(args["transcript"], args.get("target"))

    def make_edit_list(args: dict[str, Any]) -> dict[str, Any]:
        return library.edit_decisions(args["transcript"], args.get("floor"))

    def read_retention(args: dict[str, Any]) -> dict[str, Any]:
        return library.retention(args["csv"], args.get("duration"), args.get("transcript"))

    def find_viral_outliers(args: dict[str, Any]) -> dict[str, Any]:
        return library.viral_outliers(args["collected"], args.get("min_multiple"))

    def read_skill(args: dict[str, Any]) -> dict[str, Any]:
        skill = library.get(args["name"])
        return {"name": skill.name, "description": skill.description, "body": skill.body}

    return [
        Tool(
            "score_hook",
            "Score one or more opening hooks with the yt-script five-property panel.",
            _schema(
                {
                    "hooks": {"type": "array", "items": {"type": "string"}},
                },
                ["hooks"],
            ),
            score_hook,
        ),
        Tool(
            "lint_packaging",
            "Lint a title paired with thumbnail text for truncation, duplication and vagueness.",
            _schema(
                {"title": {"type": "string"}, "thumbnail": {"type": "string"}},
                ["title"],
            ),
            lint_packaging,
        ),
        Tool(
            "make_chapters",
            "Build YouTube chapters from a timestamped transcript and validate them.",
            _schema(
                {
                    "transcript": {"type": "string", "description": "path to .srt/.vtt/whisper json"},
                    "target": {"type": "integer"},
                },
                ["transcript"],
            ),
            make_chapters,
        ),
        Tool(
            "make_edit_list",
            "Turn a transcript into an edit decision list (dead air, filler, retakes).",
            _schema(
                {
                    "transcript": {"type": "string"},
                    "floor": {"type": "number", "description": "minimum gap in seconds, default 0.35"},
                },
                ["transcript"],
            ),
            make_edit_list,
        ),
        Tool(
            "read_retention",
            "Read a YouTube audience-retention CSV: hook leak, cliffs and slide.",
            _schema(
                {
                    "csv": {"type": "string"},
                    "duration": {"type": "integer"},
                    "transcript": {"type": "string"},
                },
                ["csv"],
            ),
            read_retention,
        ),
        Tool(
            "find_viral_outliers",
            "Rank collected videos by multiple over their own channel's median.",
            _schema(
                {
                    "collected": {"type": "string", "description": "JSON list of collected videos"},
                    "min_multiple": {"type": "number"},
                },
                ["collected"],
            ),
            find_viral_outliers,
        ),
        Tool(
            "read_skill",
            "Read the full playbook of an installed YouTube skill before doing content work.",
            _schema({"name": {"type": "string"}}, ["name"]),
            read_skill,
        ),
    ]
