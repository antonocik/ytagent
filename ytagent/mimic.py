from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

import httpx


class VideoToolError(RuntimeError):
    """Raised when frame extraction or video generation fails."""


class RightsError(RuntimeError):
    """Raised when the source video is neither owned nor licensed."""


NEGATIVE_CONSTRAINTS = (
    "original interpretation of the brief, no logos, no watermarks, no readable text overlays, "
    "no recognizable real people, no copyrighted characters or brands"
)

STYLE_VARIATIONS = [
    "cinematic, shallow depth of field, warm color grade",
    "clean documentary look, natural light, subtle handheld motion",
    "bright studio setup, soft key light, minimal background",
    "moody low-key lighting, slow dolly movement",
]

VISION_SYSTEM = (
    "You analyse video frames and return a structured scene brief as a single JSON object. "
    "Describe only what is visible. Never identify real people. Never reproduce logos or text."
)

VISION_PROMPT = """Frame-frame ini berasal dari video yang pengguna miliki atau lisensikan.

Tugas: buat brief untuk video BARU yang punya topik dan gaya serupa, bukan salinan frame.
Fokus pada struktur: subjek, aksi, latar, kamera, cahaya, gerak, gaya visual, dan audio.

Balas JSON dengan kunci berikut (semua nilai string, tulis dalam bahasa Inggris):
{
  "summary": "satu kalimat ringkas adegan",
  "subject": "objek/subjek utama",
  "setting": "lokasi dan latar",
  "action": "apa yang terjadi",
  "camera": "angle, lensa, gerakan kamera",
  "lighting": "kualitas dan arah cahaya",
  "style": "gaya visual dan color grade",
  "motion": "arah dan tempo gerakan",
  "audio": "suara atau musik yang cocok"
}"""


@dataclass
class VideoBrief:
    summary: str = ""
    subject: str = ""
    setting: str = ""
    action: str = ""
    camera: str = ""
    lighting: str = ""
    style: str = ""
    motion: str = ""
    audio: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "VideoBrief":
        def get(key: str) -> str:
            return str(data.get(key) or "").strip()

        brief = cls(
            summary=get("summary"),
            subject=get("subject"),
            setting=get("setting"),
            action=get("action"),
            camera=get("camera"),
            lighting=get("lighting"),
            style=get("style"),
            motion=get("motion"),
            audio=get("audio"),
        )
        if not brief.summary:
            parts = [brief.subject, brief.action, brief.setting]
            brief.summary = " ".join(p for p in parts if p) or "original scene"
        return brief


def load_brief(path: str | Path) -> VideoBrief:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise VideoToolError("brief file must contain a JSON object")
    return VideoBrief.from_dict(data)


def build_video_prompt(
    brief: VideoBrief,
    variation: int = 0,
    duration: int = 8,
    aspect_ratio: str = "16:9",
) -> str:
    style = STYLE_VARIATIONS[variation % len(STYLE_VARIATIONS)]
    lines = [
        f"{brief.summary.strip().rstrip('.')}.",
        f"Subject: {brief.subject}.",
        f"Setting: {brief.setting}.",
        f"Action: {brief.action}.",
        f"Camera: {brief.camera}.",
        f"Lighting: {brief.lighting}.",
        f"Motion: {brief.motion}.",
        f"Visual style: {brief.style}; {style}.",
    ]
    if brief.audio:
        lines.append(f"Audio: {brief.audio}.")
    lines.append(f"{duration} seconds, {aspect_ratio}, high detail.")
    lines.append(f"Constraints: {NEGATIVE_CONSTRAINTS}.")
    return " ".join(line for line in lines if line.strip() and line.strip() != ".")


# --- frames --------------------------------------------------------------
def ffmpeg_executable() -> str:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        pass
    found = shutil.which("ffmpeg")
    if not found:
        raise VideoToolError("ffmpeg not found. Install it with: pip install imageio-ffmpeg")
    return found


def probe_duration(path: str | Path) -> float:
    exe = ffmpeg_executable()
    result = subprocess.run(
        [exe, "-hide_banner", "-i", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr)
    if not match:
        raise VideoToolError(f"cannot read duration of {path}")
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def frame_timestamps(duration: float, count: int) -> list[float]:
    if count < 1:
        raise VideoToolError("frame count must be >= 1")
    if duration <= 0:
        return [0.0]
    if count == 1:
        return [round(duration / 2, 3)]
    start = duration * 0.05
    end = duration * 0.95
    if end <= start:
        start, end = 0.0, max(duration - 0.1, 0.0)
    step = (end - start) / (count - 1)
    return [round(start + index * step, 3) for index in range(count)]


def extract_frames(
    path: str | Path,
    count: int = 6,
    out_dir: str | Path | None = None,
) -> list[Path]:
    source = Path(path)
    if not source.is_file():
        raise VideoToolError(f"source video not found: {source}")
    exe = ffmpeg_executable()
    duration = probe_duration(source)
    target_dir = Path(out_dir) if out_dir else Path(tempfile.mkdtemp(prefix="ytagent_frames_"))
    target_dir.mkdir(parents=True, exist_ok=True)

    frames: list[Path] = []
    for index, timestamp in enumerate(frame_timestamps(duration, count)):
        frame = target_dir / f"frame_{index:02d}.jpg"
        result = subprocess.run(
            [
                exe,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{timestamp:.3f}",
                "-i",
                str(source),
                "-frames:v",
                "1",
                "-vf",
                r"scale=min(768\,iw):-2",
                "-q:v",
                "3",
                "-y",
                str(frame),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not frame.exists():
            raise VideoToolError(f"failed to extract frame at {timestamp}s: {result.stderr[-300:]}")
        frames.append(frame)
    return frames


# --- brief generation ----------------------------------------------------
class VisionAnalyser:
    def __init__(self, llm: Any) -> None:
        self.llm = llm

    def analyse(self, frames: list[Path]) -> VideoBrief:
        if not frames:
            raise VideoToolError("no frames to analyse")
        images = [(frame.name, frame.read_bytes()) for frame in frames]
        data = self.llm.describe_images(images, VISION_SYSTEM, VISION_PROMPT)
        return VideoBrief.from_dict(data)


# --- video generation ----------------------------------------------------
class VideoGenerator(Protocol):  # pragma: no cover - structural typing only
    def generate(
        self, prompt: str, out_path: Path, duration: int = 8, aspect_ratio: str = "16:9"
    ) -> Path: ...


class DryRunGenerator:
    """Writes prompts to disk without calling a paid video API."""

    def generate(self, prompt: str, out_path: Path, duration: int = 8, aspect_ratio: str = "16:9") -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        prompt_path = out_path.with_suffix(".prompt.txt")
        prompt_path.write_text(prompt, encoding="utf-8")
        return prompt_path


class ReplicateGenerator:
    def __init__(
        self,
        api_key: str,
        model: str = "minimax/video-01",
        base_url: str = "https://api.replicate.com/v1",
        timeout: float = 600.0,
        poll_interval: float = 3.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise VideoToolError("video API key is empty; set YTAGENT_VIDEO_API_KEY")
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.poll_interval = poll_interval
        self._client = httpx.Client(timeout=60.0, transport=transport)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Prefer": "wait"}

    def generate(self, prompt: str, out_path: Path, duration: int = 8, aspect_ratio: str = "16:9") -> Path:
        payload = {
            "input": {
                "prompt": prompt,
                "duration": duration,
                "aspect_ratio": aspect_ratio,
            }
        }
        try:
            response = self._client.post(
                f"{self.base_url}/models/{self.model}/predictions",
                headers=self._headers(),
                json=payload,
            )
            response.raise_for_status()
            prediction = response.json()
            prediction = self._wait(prediction)
            video_url = _output_url(prediction.get("output"))
            video = self._client.get(video_url)
            video.raise_for_status()
        except httpx.HTTPError as exc:
            raise VideoToolError(f"video generation failed: {exc}") from exc

        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(video.content)
        return out_path

    def _wait(self, prediction: dict[str, Any]) -> dict[str, Any]:
        deadline = time.monotonic() + self.timeout
        while prediction.get("status") not in {"succeeded", "failed", "canceled"}:
            if time.monotonic() > deadline:
                raise VideoToolError("timed out waiting for the video provider")
            poll_url = (prediction.get("urls") or {}).get("get")
            if not poll_url:
                raise VideoToolError("provider response has no polling url")
            time.sleep(self.poll_interval)
            response = self._client.get(poll_url, headers=self._headers())
            response.raise_for_status()
            prediction = response.json()
        if prediction.get("status") != "succeeded":
            raise VideoToolError(f"video provider returned status {prediction.get('status')}")
        return prediction


def _output_url(output: Any) -> str:
    if isinstance(output, str) and output:
        return output
    if isinstance(output, list):
        for item in output:
            if isinstance(item, str) and item:
                return item
            if isinstance(item, dict) and item.get("url"):
                return str(item["url"])
    if isinstance(output, dict) and output.get("url"):
        return str(output["url"])
    raise VideoToolError("video provider returned no output url")


def build_generator(settings: Any, dry_run: bool = False) -> VideoGenerator:
    if dry_run or not settings.video_api_key:
        return DryRunGenerator()
    if settings.video_provider == "replicate":
        return ReplicateGenerator(settings.video_api_key, settings.video_model, settings.video_api_url)
    raise VideoToolError(f"unsupported video provider: {settings.video_provider}")


# --- rights + pipeline ---------------------------------------------------
@dataclass
class RightsAttestation:
    mode: str
    verified: bool
    license_ref: str | None = None


def check_rights(
    *,
    video_id: str | None = None,
    rights: str | None = None,
    license_ref: str | None = None,
    account: str = "default",
    client_factory: Callable[[str], Any] | None = None,
    store: Any = None,
) -> RightsAttestation:
    if video_id:
        if client_factory is None:
            raise RightsError("cannot verify video ownership without a YouTube client")
        client_factory(account).assert_owned(video_id)
        attestation = RightsAttestation("own", verified=True)
    elif rights == "licensed":
        if not (license_ref or "").strip():
            raise RightsError("--license-ref is required when using --rights licensed")
        attestation = RightsAttestation("licensed", verified=False, license_ref=license_ref.strip())
    elif rights == "own":
        attestation = RightsAttestation("own", verified=False)
    else:
        raise RightsError(
            "source must be your own video or licensed content. "
            "Use --video-id (verified against your channel) or --rights own|licensed."
        )
    if store is not None:
        store.log("rights", target=video_id, payload=asdict(attestation))
    return attestation


@dataclass
class MimicResult:
    brief: VideoBrief
    prompts: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)


class MimicPipeline:
    """Turns an owned/licensed video into a brief, then into new generated videos."""

    def __init__(
        self,
        vision: VisionAnalyser | None,
        generator: VideoGenerator,
        frame_extractor: Callable[..., list[Path]] = extract_frames,
        store: Any = None,
    ) -> None:
        self.vision = vision
        self.generator = generator
        self.frame_extractor = frame_extractor
        self.store = store

    def run(
        self,
        source_file: str | Path,
        out_dir: str | Path,
        variations: int = 1,
        frame_count: int = 6,
        duration: int = 8,
        aspect_ratio: str = "16:9",
        brief: VideoBrief | None = None,
        attach_slot: int | None = None,
    ) -> MimicResult:
        source = Path(source_file)
        if not source.is_file():
            raise VideoToolError(f"source video not found: {source}")
        if variations < 1:
            raise VideoToolError("variations must be >= 1")
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)

        if brief is None:
            if self.vision is None:
                raise VideoToolError("no vision model available; pass --brief to skip analysis")
            frames = self.frame_extractor(source, frame_count, out / "frames")
            brief = self.vision.analyse(frames)

        prompts = [
            build_video_prompt(brief, index, duration=duration, aspect_ratio=aspect_ratio)
            for index in range(variations)
        ]
        outputs: list[str] = []
        for index, prompt in enumerate(prompts, start=1):
            produced = self.generator.generate(
                prompt, out / f"variation_{index}.mp4", duration=duration, aspect_ratio=aspect_ratio
            )
            outputs.append(str(produced))

        if attach_slot is not None:
            if self.store is None:
                raise VideoToolError("cannot attach a slot without a store")
            slot = self.store.get_slot(int(attach_slot))
            if not slot:
                raise VideoToolError(f"slot {attach_slot} not found")
            self.store.update_slot(slot["id"], source_file=outputs[0])
        if self.store is not None:
            self.store.log(
                "mimic",
                target=str(source),
                result={"outputs": outputs, "variations": variations},
            )
        return MimicResult(brief=brief, prompts=prompts, outputs=outputs)
