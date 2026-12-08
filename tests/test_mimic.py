import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ytagent.cli import main
from ytagent.mimic import (
    DryRunGenerator,
    MimicPipeline,
    RightsError,
    VideoBrief,
    VideoToolError,
    build_video_prompt,
    check_rights,
    extract_frames,
    ffmpeg_executable,
    frame_timestamps,
    load_brief,
    probe_duration,
)
from ytagent.youtube import OwnershipError

UTC = timezone.utc

BRIEF = VideoBrief(
    summary="A barista pours milk into a cup",
    subject="barista",
    setting="small cafe",
    action="pouring latte art",
    camera="close-up, 50mm",
    lighting="soft window light",
    style="warm color grade",
    motion="slow hands",
    audio="ambient cafe noise",
)


class FakeVision:
    def __init__(self) -> None:
        self.frames: list[Path] = []

    def analyse(self, frames):
        self.frames = frames
        return BRIEF


class FakeGenerator:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def generate(self, prompt, out_path, duration=8, aspect_ratio="16:9"):
        self.calls.append(prompt)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fake-video")
        return out_path


def test_build_video_prompt_contains_brief_and_constraints() -> None:
    prompt = build_video_prompt(BRIEF, variation=0, duration=10)
    assert "barista pours milk" in prompt
    assert "no logos" in prompt
    assert "10 seconds" in prompt
    assert build_video_prompt(BRIEF, 0) != build_video_prompt(BRIEF, 1)


def test_brief_from_dict_fills_summary() -> None:
    brief = VideoBrief.from_dict({"subject": "barista", "action": "pouring", "setting": "cafe"})
    assert brief.summary == "barista pouring cafe"


def test_load_brief_roundtrip(tmp_path) -> None:
    path = tmp_path / "brief.json"
    path.write_text(json.dumps(BRIEF.to_dict()))
    assert load_brief(path) == BRIEF


def test_frame_timestamps_stay_inside_video() -> None:
    stamps = frame_timestamps(10.0, 5)
    assert len(stamps) == 5
    assert stamps == sorted(stamps)
    assert all(0 <= s <= 10 for s in stamps)
    assert frame_timestamps(10.0, 1) == [5.0]


def test_check_rights_requires_a_basis() -> None:
    with pytest.raises(RightsError):
        check_rights()
    with pytest.raises(RightsError):
        check_rights(rights="licensed")
    with pytest.raises(RightsError):
        check_rights(rights="other")


def test_check_rights_accepts_attestations(store) -> None:
    attestation = check_rights(rights="licensed", license_ref="contract-42", store=store)
    assert attestation.mode == "licensed"
    assert attestation.verified is False
    assert store.recent_actions()[0]["action"] == "rights"


def test_check_rights_verifies_video_ownership() -> None:
    class OwnClient:
        def assert_owned(self, video_id):
            return None

    class ForeignClient:
        def assert_owned(self, video_id):
            raise OwnershipError("not yours")

    assert check_rights(video_id="v1", client_factory=lambda account: OwnClient()).verified is True
    with pytest.raises(OwnershipError):
        check_rights(video_id="v2", client_factory=lambda account: ForeignClient())


def test_pipeline_generates_variations_and_attaches_slot(store, tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    slot_id = store.add_slot(datetime(2026, 5, 1, tzinfo=UTC), "kopi")
    frame = tmp_path / "frame_00.jpg"
    frame.write_bytes(b"jpeg")
    vision = FakeVision()
    generator = FakeGenerator()
    pipeline = MimicPipeline(vision, generator, frame_extractor=lambda *a, **k: [frame], store=store)

    result = pipeline.run(source, tmp_path / "out", variations=2, brief=None, attach_slot=slot_id)

    assert len(result.outputs) == 2
    assert all(Path(p).exists() for p in result.outputs)
    assert len(generator.calls) == 2
    assert vision.frames == [frame]
    assert store.get_slot(slot_id)["source_file"] == result.outputs[0]
    assert store.recent_actions()[0]["action"] == "mimic"


def test_pipeline_with_brief_skips_frame_extraction(store, tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")

    def exploding_extractor(*args, **kwargs):
        raise AssertionError("frames should not be extracted when a brief is supplied")

    pipeline = MimicPipeline(None, FakeGenerator(), frame_extractor=exploding_extractor, store=store)
    result = pipeline.run(source, tmp_path / "out", variations=1, brief=BRIEF)
    assert len(result.outputs) == 1


def test_dry_run_writes_prompts(store, tmp_path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    result = MimicPipeline(None, DryRunGenerator(), store=store).run(
        source, tmp_path / "out", variations=2, brief=BRIEF
    )
    assert all(p.endswith(".prompt.txt") for p in result.outputs)
    assert all(Path(p).read_text() for p in result.outputs)


def test_pipeline_rejects_missing_source(tmp_path) -> None:
    with pytest.raises(VideoToolError):
        MimicPipeline(None, FakeGenerator()).run(tmp_path / "nope.mp4", tmp_path / "out", brief=BRIEF)


def _has_imageio() -> bool:
    try:
        import imageio_ffmpeg  # noqa: F401
    except ImportError:
        return False
    return True


@pytest.mark.skipif(shutil.which("ffmpeg") is None and not _has_imageio(), reason="ffmpeg unavailable")
def test_extract_frames_with_real_ffmpeg(tmp_path) -> None:
    exe = ffmpeg_executable()
    video = tmp_path / "clip.mp4"
    subprocess.run(
        [
            exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=2:size=320x240:rate=10",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(video),
        ],
        check=True,
    )
    assert 1.5 < probe_duration(video) < 2.5
    frames = extract_frames(video, count=3, out_dir=tmp_path / "frames")
    assert len(frames) == 3
    assert all(frame.stat().st_size > 0 for frame in frames)


def _env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("YTAGENT_DB", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("YTAGENT_TOKEN_DIR", str(tmp_path / "tokens"))
    monkeypatch.setenv("YTAGENT_CLIENT_SECRETS", str(tmp_path / "client.json"))
    monkeypatch.setenv("YTAGENT_TIMEZONE", "Asia/Jakarta")
    monkeypatch.setenv("YTAGENT_LLM_API_KEY", "")
    monkeypatch.setenv("YTAGENT_VIDEO_API_KEY", "")


def test_cli_mimic_dry_run_attaches_slot(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    brief_file = tmp_path / "brief.json"
    brief_file.write_text(json.dumps(BRIEF.to_dict()))
    main(["plan", "--topics", "kopi", "--start", "2026-05-01", "--days", "1", "--per-week", "1"])
    capsys.readouterr()

    code = main(
        [
            "mimic",
            "--file",
            str(source),
            "--rights",
            "own",
            "--brief",
            str(brief_file),
            "--out",
            str(tmp_path / "out"),
            "--variations",
            "2",
            "--dry-run",
            "--attach-slot",
            "1",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "dry-run" in out
    assert "variation_2.prompt.txt" in out
    assert "drafted" in out


def test_cli_mimic_without_rights_fails(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    brief_file = tmp_path / "brief.json"
    brief_file.write_text(json.dumps(BRIEF.to_dict()))

    code = main(["mimic", "--file", str(source), "--brief", str(brief_file), "--dry-run"])
    assert code == 1
    assert "own video or licensed" in capsys.readouterr().err
