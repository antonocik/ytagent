import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from ytagent.cli import main
from ytagent.planner import ContentPlanner
from ytagent.skills import SkillError, SkillLibrary, build_skill_tools
from ytagent.tools import ToolRegistry

UTC = timezone.utc
ROOT = Path(__file__).resolve().parent.parent
LIBRARY = SkillLibrary([ROOT / ".agents" / "skills"])

EXPECTED = {
    "yt-audit",
    "yt-chapters",
    "yt-comment",
    "yt-edit",
    "yt-package",
    "yt-plan",
    "yt-retention",
    "yt-script",
    "yt-seo",
    "yt-shorts",
    "yt-viral",
}


def test_all_skills_installed() -> None:
    assert EXPECTED <= set(LIBRARY.names())


def test_skill_metadata_is_parsed() -> None:
    skill = LIBRARY.get("yt-script")
    assert skill.description.startswith("Write a YouTube video script")
    assert not skill.description.startswith(">-")
    assert "hookscore.py" in skill.body
    assert not skill.body.startswith("---")


def test_playbook_joins_bodies_within_limit() -> None:
    text = LIBRARY.playbook(["yt-script", "yt-package"], limit=1500)
    assert text.startswith("## yt-script")
    assert "## yt-package" in text
    assert len(text) <= 1500 + 40


def test_unknown_skill_raises() -> None:
    with pytest.raises(SkillError):
        LIBRARY.get("does-not-exist")


def test_score_hooks_ranks_better_hook_first() -> None:
    results = LIBRARY.score_hooks(
        [
            "97% of creators quit before video 30. Here is what the other 3% do differently.",
            "hey guys welcome back to my video, today we are going to talk about stuff",
        ]
    )
    assert len(results) == 2
    assert results[0]["verdict"] >= results[1]["verdict"]
    assert "SPECIFICITY" in results[0]["properties"]


def test_score_hooks_requires_input() -> None:
    with pytest.raises(SkillError):
        LIBRARY.score_hooks([])


def test_lint_packaging_flags_problems() -> None:
    result = LIBRARY.lint_packaging(
        "This Is An Extremely Long Title That Keeps Going And Going Well Beyond The Desktop Cut",
        "SAME WORDS HERE",
    )
    assert result["score"] < 100
    assert result["issues"]
    issue_kinds = {kind for kind, _ in result["issues"]}
    assert {"mobile", "length"} & issue_kinds


def test_chapters_are_validated(tmp_path) -> None:
    transcript = tmp_path / "good.srt"
    cues = [
        ("00:00:01,000", "00:00:06,000", "Cara menyeduh kopi susu di rumah dimulai dari rasio."),
        ("00:00:06,000", "00:00:12,000", "Saya pakai dua puluh gram kopi untuk seratus mililiter susu."),
        ("00:00:12,000", "00:00:18,000", "Pertama, giling kopi dengan ukuran medium fine."),
        ("00:00:18,000", "00:00:24,000", "Kedua, seduh dengan air sembilan puluh derajat."),
        ("00:00:24,000", "00:00:31,000", "Ketiga, tuang susu perlahan supaya teksturnya lembut."),
        ("00:00:31,000", "00:00:38,000", "Terakhir, cicipi dan sesuaikan rasio sesuai selera."),
        ("00:00:38,000", "00:00:46,000", "Itu resep kopi susu rumahan yang paling konsisten."),
    ]
    transcript.write_text(
        "\n".join(f"{i}\n{start} --> {end}\n{text}\n" for i, (start, end, text) in enumerate(cues, 1))
    )
    result = LIBRARY.chapters(str(transcript), target=3)
    assert result["valid"] is True
    assert result["chapters"][0]["start"] == 0.0
    assert len(result["chapters"]) >= 3


def test_edit_decisions_reads_transcript(tmp_path) -> None:
    transcript = tmp_path / "clip.srt"
    transcript.write_text(
        "1\n00:00:00,000 --> 00:00:03,000\nhello there\n\n"
        "2\n00:00:03,000 --> 00:00:08,000\num so basically we start\n\n"
        "3\n00:00:08,000 --> 00:00:14,000\nand here is the real point\n\n"
    )
    result = LIBRARY.edit_decisions(str(transcript))
    assert result["duration"] > 0
    assert "cuts" in result and "removed" in result


def test_retention_reports_hook_leak(tmp_path) -> None:
    csv_path = tmp_path / "retention.csv"
    rows = [0, 10, 30, 60, 120, 180, 300, 420, 540, 600]
    ratios = [1.0, 0.86, 0.7, 0.62, 0.55, 0.5, 0.4, 0.3, 0.2, 0.1]
    csv_path.write_text(
        "elapsed_video_time,audience_watch_ratio\n" + "\n".join(f"{t},{r}" for t, r in zip(rows, ratios))
    )
    result = LIBRARY.retention(str(csv_path), duration=600)
    assert result["points"] == 10
    assert 0 <= result["hook_leak"] <= 1


def test_viral_outliers_ranks_by_channel_multiple(tmp_path) -> None:
    collected = tmp_path / "collected.json"
    videos = [
        {"channel": "Cafe Lab", "title": f"Coffee video {i}", "views": views, "url": "u"}
        for i, views in enumerate([100_000, 20_000, 21_000, 19_000, 500_000], 1)
    ]
    collected.write_text(json.dumps(videos))
    result = LIBRARY.viral_outliers(str(collected), min_multiple=2.0)
    assert result["outliers"][0]["views"] == 500_000
    assert result["outliers"][0]["multiple"] > 20


def test_missing_script_raises() -> None:
    with pytest.raises(SkillError):
        LIBRARY.run_script("yt-script", "nope.py", [])


def test_skill_tools_work_through_registry() -> None:
    registry = ToolRegistry(build_skill_tools(LIBRARY))
    result = registry.call("score_hook", {"hooks": ["Why your first 100 videos fail"]})
    assert result["results"][0]["hook"].startswith("Why")

    skill = registry.call("read_skill", {"name": "yt-package"})
    assert "thumbnail" in skill["body"].lower()

    missing = registry.call("make_chapters", {"transcript": "/does/not/exist.srt"})
    assert "error" in missing


class CapturingLLM:
    def __init__(self) -> None:
        self.user_prompt = ""

    def complete_json(self, system, user, temperature=0.6):
        self.user_prompt = user
        return {"title": "Judul 47 Kopi", "description": "Deskripsi", "tags": ["kopi"]}


def test_planner_uses_playbook_voice_and_linter(store) -> None:
    slot_id = store.add_slot(datetime(2026, 6, 1, tzinfo=UTC), "kopi")
    llm = CapturingLLM()
    planner = ContentPlanner(
        store,
        llm=llm,
        timezone=UTC,
        playbook="PLAYBOOK-MARKER",
        voice="VOICE-MARKER",
        title_linter=lambda title: {"title": title, "score": 91},
    )
    draft = planner.draft(store.get_slot(slot_id))
    assert "PLAYBOOK-MARKER" in llm.user_prompt
    assert "VOICE-MARKER" in llm.user_prompt
    assert draft.lint == {"title": "Judul 47 Kopi", "score": 91}


def test_cli_skill_list_and_run(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("YTAGENT_DB", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("YTAGENT_TOKEN_DIR", str(tmp_path / "tokens"))
    monkeypatch.setenv("YTAGENT_SKILLS_DIR", str(ROOT / ".agents" / "skills"))

    assert main(["skill", "list"]) == 0
    out = capsys.readouterr().out
    assert "yt-script" in out and "yt-viral" in out

    assert main(["skill", "run", "yt-package", "title.py", "--title", "47 Coffee Grinders Tested"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["chars"] == len("47 Coffee Grinders Tested")


def test_cli_skill_show(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("YTAGENT_DB", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("YTAGENT_TOKEN_DIR", str(tmp_path / "tokens"))
    monkeypatch.setenv("YTAGENT_SKILLS_DIR", str(ROOT / ".agents" / "skills"))
    assert main(["skill", "show", "yt-shorts"]) == 0
    assert "A Short cut out of a long video" in capsys.readouterr().out


def test_cli_voice_init(tmp_path, monkeypatch, capsys) -> None:
    voice = tmp_path / "voice.md"
    monkeypatch.setenv("YTAGENT_DB", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("YTAGENT_VOICE_FILE", str(voice))
    assert main(["voice", "--init"]) == 0
    assert voice.is_file()
    assert "Who I am talking to" in voice.read_text()
    capsys.readouterr()
    assert main(["voice", "--init"]) == 1
    assert main(["voice", "--init", "--force"]) == 0
