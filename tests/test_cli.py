from pathlib import Path

from ytagent.cli import main


def _env(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("YTAGENT_DB", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("YTAGENT_TOKEN_DIR", str(tmp_path / "tokens"))
    monkeypatch.setenv("YTAGENT_CLIENT_SECRETS", str(tmp_path / "client_secret.json"))
    monkeypatch.setenv("YTAGENT_TIMEZONE", "Asia/Jakarta")
    monkeypatch.setenv("YTAGENT_LLM_API_KEY", "")


def test_plan_list_and_draft_offline(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)

    assert (
        main(["plan", "--topics", "kopi,teh", "--start", "2026-03-01", "--days", "7", "--per-week", "2"]) == 0
    )
    assert "created 2 slots" in capsys.readouterr().out

    assert main(["list"]) == 0
    listed = capsys.readouterr().out
    assert "planned" in listed

    assert main(["draft", "1"]) == 0
    drafted = capsys.readouterr().out
    assert "Kopi" in drafted or "kopi" in drafted

    assert main(["list", "--status", "drafted"]) == 0
    assert "drafted" in capsys.readouterr().out


def test_attach_missing_file_fails(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)
    main(["plan", "--topics", "kopi", "--start", "2026-03-01", "--days", "1", "--per-week", "1"])
    capsys.readouterr()
    assert main(["attach", "1", "--file", str(tmp_path / "nope.mp4")]) == 1


def test_attach_existing_file_drafts(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)
    master = tmp_path / "master.mp4"
    master.write_bytes(b"x")
    main(["plan", "--topics", "kopi", "--start", "2026-03-01", "--days", "1", "--per-week", "1"])
    capsys.readouterr()
    assert main(["attach", "1", "--file", str(master)]) == 0
    assert "drafted" in capsys.readouterr().out


def test_retry_rejects_non_failed_slot(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)
    main(["plan", "--topics", "kopi", "--start", "2026-03-01", "--days", "1", "--per-week", "1"])
    capsys.readouterr()
    assert main(["retry", "1"]) == 1


def test_agent_without_llm_key_fails(tmp_path, monkeypatch, capsys) -> None:
    _env(monkeypatch, tmp_path)
    assert main(["agent", "halo"]) == 1
    assert "YTAGENT_LLM_API_KEY" in capsys.readouterr().err
