import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.fakes import FakeBackend, FakeClient
from ytagent.db import Store
from ytagent.web import create_app


@pytest.fixture
def client(settings, backend):
    def factory(account):
        return FakeClient(backend, store=Store(settings.db_path))

    app = create_app(settings, client_factory=factory)
    with TestClient(app) as test_client:
        yield test_client


def test_index_serves_studio(client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert "YTAgent Studio" in response.text


def test_config_hides_secrets(client) -> None:
    data = client.get("/api/config").json()
    assert data["timezone"] == "UTC"
    assert data["skills"]
    assert "llm_api_key" not in data
    assert "video_api_key" not in data


def test_plan_and_list_slots(client) -> None:
    response = client.post(
        "/api/plan",
        json={"topics": "kopi, teh", "start": "2026-05-01", "days": 14, "per_week": 2},
    )
    assert response.status_code == 200
    slots = response.json()
    assert len(slots) == 4
    assert slots[0]["status"] == "planned"

    listed = client.get("/api/slots").json()
    assert len(listed) == 4


def test_draft_and_attach_slot(client, tmp_path: Path) -> None:
    slot_id = client.post(
        "/api/plan",
        json={"topics": "kopi", "start": "2026-05-01", "days": 1, "per_week": 1},
    ).json()[0]["id"]

    draft = client.post(f"/api/slots/{slot_id}/draft").json()
    assert draft["title"]
    assert "lint" in draft

    master = tmp_path / "master.mp4"
    master.write_bytes(b"x")
    attached = client.post(f"/api/slots/{slot_id}/attach", json={"path": str(master)}).json()
    assert attached["source_file"] == str(master.resolve())


def test_retry_requires_failed_slot(client) -> None:
    slot_id = client.post(
        "/api/plan",
        json={"topics": "kopi", "start": "2026-05-01", "days": 1, "per_week": 1},
    ).json()[0]["id"]
    response = client.post(f"/api/slots/{slot_id}/retry")
    assert response.status_code == 400


def test_tick_returns_results(client) -> None:
    response = client.post("/api/tick")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_overview_counts(client) -> None:
    client.post("/api/plan", json={"topics": "kopi", "start": "2026-05-01", "days": 7, "per_week": 1})
    data = client.get("/api/overview").json()
    assert data["total"] >= 1
    assert data["counts"]["planned"] >= 1
    assert data["quota_limit"] == 10_000


def test_skills_endpoints(client) -> None:
    skills = client.get("/api/skills").json()
    assert len(skills) == 11
    detail = client.get("/api/skills/yt-script").json()
    assert "hookscore.py" in detail["body"]

    result = client.post(
        "/api/skills/yt-package/run",
        json={"script": "title.py", "args": ["--title", "47 Coffee Grinders Tested"]},
    ).json()
    assert result["result"][0]["score"] > 0


def test_tool_hooks_and_lint(client) -> None:
    hooks = client.post(
        "/api/tools/hooks",
        json={"hooks": ["97% of creators quit before video 30", "hey guys welcome back"]},
    ).json()
    assert len(hooks["results"]) == 2
    assert hooks["results"][0]["verdict"] >= hooks["results"][1]["verdict"]

    lint = client.post(
        "/api/tools/lint",
        json={"title": "Short one", "thumbnail": "GRINDER"},
    ).json()
    assert lint["chars"] == len("Short one")


def test_video_list_update_and_schedule(client, backend: FakeBackend) -> None:
    video_id = backend.add_video("Lama", privacy="private")
    videos = client.get("/api/videos").json()
    assert videos[0]["id"] == video_id

    updated = client.post(
        f"/api/videos/{video_id}/update",
        json={"title": "Baru", "privacy": "unlisted", "tags": ["kopi"]},
    ).json()
    assert updated["title"] == "Baru"
    assert updated["privacy"] == "unlisted"

    scheduled = client.post(
        f"/api/videos/{video_id}/schedule",
        json={"publish_at": "2099-01-01T10:00:00Z"},
    ).json()
    assert scheduled["publish_at"].startswith("2099-01-01")


def test_agent_requires_llm(client) -> None:
    response = client.post("/api/agent", json={"message": "halo"})
    assert response.status_code == 400
    assert "YTAGENT_LLM_API_KEY" in response.json()["detail"]


def test_mimic_requires_rights(client, tmp_path: Path) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"x")
    response = client.post("/api/mimic", json={"source_file": str(source), "dry_run": True})
    assert response.status_code == 400
    assert "own video or licensed" in response.json()["detail"]


def test_mimic_dry_run_with_brief(client, tmp_path: Path) -> None:
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"x")
    brief = tmp_path / "brief.json"
    brief.write_text(
        json.dumps(
            {
                "summary": "A barista pours milk",
                "subject": "barista",
                "setting": "cafe",
                "action": "pouring",
                "camera": "close-up",
                "lighting": "soft",
                "style": "warm",
                "motion": "slow",
                "audio": "ambient",
            }
        )
    )
    response = client.post(
        "/api/mimic",
        json={
            "source_file": str(source),
            "rights": "own",
            "brief": str(brief),
            "variations": 2,
            "dry_run": True,
            "out": str(tmp_path / "out"),
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["dry_run"] is True
    assert len(data["outputs"]) == 2
    assert all(path.endswith(".prompt.txt") for path in data["outputs"])


def test_videos_without_token_returns_401(settings) -> None:
    app = create_app(settings)
    with TestClient(app) as test_client:
        response = test_client.get("/api/videos")
    assert response.status_code == 401
    assert "no token" in response.json()["detail"].lower()


def test_settings_hides_key(client) -> None:
    data = client.get("/api/settings").json()
    assert data["llm"]["key_set"] is False
    assert "api_key" not in json.dumps(data)
    assert data["youtube"]["client_secret"] is False
    assert data["env_file"].endswith(".env")


def test_save_llm_updates_runtime(settings, backend, tmp_path, monkeypatch) -> None:
    for key in ("YTAGENT_LLM_API_KEY", "YTAGENT_LLM_BASE_URL", "YTAGENT_LLM_MODEL"):
        monkeypatch.setenv(key, "")
    env_file = tmp_path / "env"
    app = create_app(settings, client_factory=lambda account: FakeClient(backend), env_file=env_file)
    with TestClient(app) as test_client:
        response = test_client.post(
            "/api/settings/llm",
            json={
                "base_url": "https://llm.example/v1",
                "model": "m1",
                "api_key": "sk-test",
                "timezone": "Asia/Jakarta",
                "language": "id",
            },
        )
        assert response.status_code == 200
        assert response.json()["key_set"] is True
        assert "sk-test" in env_file.read_text()
        config = test_client.get("/api/config").json()
        assert config["llm_model"] == "m1"
        assert config["llm_configured"] is True
        assert config["timezone"] == "Asia/Jakarta"


def test_test_llm_requires_key(client) -> None:
    response = client.post(
        "/api/settings/test-llm",
        json={"base_url": "https://llm.example/v1", "model": "m1", "api_key": ""},
    )
    assert response.status_code == 400
    assert "API key" in response.json()["detail"]


def test_client_secret_validation_and_save(client, settings) -> None:
    bad = client.post("/api/settings/client-secret", json={"content": "not json"})
    assert bad.status_code == 400

    payload = json.dumps({"installed": {"client_id": "cid", "client_secret": "secret"}})
    good = client.post("/api/settings/client-secret", json={"content": payload})
    assert good.status_code == 200
    assert settings.client_secrets.is_file()
    assert "cid" in settings.client_secrets.read_text()


def test_google_url_requires_client_secret(client) -> None:
    response = client.get("/api/auth/google-url")
    assert response.status_code == 400
    assert "client_secret.json" in response.json()["detail"]


def test_oauth_callback_rejects_unknown_state(client) -> None:
    response = client.get("/api/auth/callback", params={"code": "x", "state": "nope"})
    assert response.status_code == 400


def test_save_llm_rejects_bad_timezone(settings, tmp_path) -> None:
    env_file = tmp_path / ".env"
    app = create_app(settings, env_file=env_file)
    with TestClient(app) as test_client:
        response = test_client.post(
            "/api/settings/llm",
            json={
                "base_url": "https://llm.example/v1",
                "model": "m1",
                "api_key": "sk-test",
                "timezone": "Mars/Olympus",
            },
        )
    assert response.status_code == 400
    assert not env_file.exists()


def test_download_archive_is_safe(client) -> None:
    response = client.get("/api/download")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = archive.namelist()
    assert "ytagent-studio/pyproject.toml" in names
    assert "ytagent-studio/ytagent/web.py" in names
    assert "ytagent-studio/.agents/skills/yt-seo/SKILL.md" in names
    assert "ytagent-studio/BUILD.txt" in names
    assert not any(
        name.endswith(".env") or name.endswith("client_secret.json") or "/tokens/" in name for name in names
    )


def _fake_client_secret(settings) -> None:
    settings.client_secrets.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "cid.apps.googleusercontent.com",
                    "client_secret": "shh",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["http://localhost"],
                }
            }
        )
    )


def test_settings_reports_redirect_uri(client) -> None:
    data = client.get("/api/settings").json()
    assert data["youtube"]["redirect_uri"].endswith("/api/auth/callback")
    assert data["youtube"]["public_url"] == ""


def test_google_url_builds_consent_url(settings, monkeypatch) -> None:
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    _fake_client_secret(settings)
    app = create_app(settings, env_file=Path("/tmp") / "unused.env")
    with TestClient(app) as test_client:
        response = test_client.get("/api/auth/google-url")
    assert response.status_code == 200
    body = response.json()
    assert body["url"].startswith("https://accounts.google.com/")
    assert "api%2Fauth%2Fcallback" in body["url"]
    assert body["redirect_uri"].endswith("/api/auth/callback")


def test_google_url_uses_public_url(settings, monkeypatch) -> None:
    from dataclasses import replace

    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    _fake_client_secret(settings)
    custom = replace(settings, public_url="https://studio.example")
    app = create_app(custom, env_file=Path("/tmp") / "unused.env")
    with TestClient(app) as test_client:
        response = test_client.get("/api/auth/google-url")
    assert response.status_code == 200
    assert "studio.example%2Fapi%2Fauth%2Fcallback" in response.json()["url"]


def test_save_public_url(settings, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("YTAGENT_PUBLIC_URL", "")
    env_file = tmp_path / ".env"
    app = create_app(settings, env_file=env_file)
    with TestClient(app) as test_client:
        response = test_client.post("/api/settings/youtube", json={"public_url": "https://studio.example/"})
        assert response.status_code == 200
        assert response.json()["public_url"] == "https://studio.example"
        assert "YTAGENT_PUBLIC_URL" in env_file.read_text()

        prefixed = test_client.post("/api/settings/youtube", json={"public_url": "studio.example"})
        assert prefixed.status_code == 200
        assert prefixed.json()["public_url"] == "https://studio.example"

        channel = test_client.post(
            "/api/settings/youtube",
            json={"public_url": "https://studio.youtube.com/channel/UC123"},
        )
        assert channel.status_code == 400
        assert "channel YouTube" in channel.json()["detail"]

        cleared = test_client.post("/api/settings/youtube", json={"public_url": ""})
        assert cleared.status_code == 200
        assert cleared.json()["public_url"] == ""


def test_forwarded_headers_shape_redirect(client) -> None:
    response = client.get(
        "/api/settings",
        headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "studio.example"},
    )
    assert response.json()["youtube"]["redirect_uri"] == "https://studio.example/api/auth/callback"


def test_test_llm_reports_unreachable_base_url(client) -> None:
    response = client.post(
        "/api/settings/test-llm",
        json={"base_url": "http://127.0.0.1:9/v1", "model": "m1", "api_key": "sk-test"},
    )
    assert response.status_code == 400
    assert "Tidak bisa menghubungi" in response.json()["detail"]


def test_friendly_llm_error_maps_quota(settings) -> None:
    from ytagent.llm import LLMError
    from ytagent.web import _friendly_llm_error

    exc = LLMError('LLM request failed: HTTP 429 {"error":{"type":"insufficient_quota"}}')
    message = _friendly_llm_error(exc, settings)
    assert "Kuota" in message
    assert "Groq" in message


def test_llm_verified_flag_follows_record(settings, tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    for key in ("YTAGENT_LLM_API_KEY", "YTAGENT_LLM_BASE_URL", "YTAGENT_LLM_MODEL"):
        monkeypatch.setenv(key, "")
    configured = replace(settings, llm_api_key="sk-test")
    record = configured.db_path.parent / "llm_verified.json"
    record.write_text(
        json.dumps({"base_url": configured.llm_base_url, "model": configured.llm_model, "at": "now"})
    )
    app = create_app(configured, env_file=tmp_path / ".env")
    with TestClient(app) as test_client:
        assert test_client.get("/api/settings").json()["llm"]["verified"] is True
        assert test_client.get("/api/config").json()["llm_verified"] is True

        saved = test_client.post(
            "/api/settings/llm",
            json={
                "base_url": configured.llm_base_url,
                "model": configured.llm_model,
                "api_key": "sk-test",
                "timezone": "UTC",
            },
        )
        assert saved.status_code == 200
        assert not record.exists()
        assert test_client.get("/api/settings").json()["llm"]["verified"] is False


def test_save_client_secret_reports_type(client, settings) -> None:
    installed = json.dumps({"installed": {"client_id": "cid", "client_secret": "shh"}})
    response = client.post("/api/settings/client-secret", json={"content": installed})
    assert response.status_code == 200
    assert response.json()["client_type"] == "installed"

    web = json.dumps({"web": {"client_id": "cid", "client_secret": "shh"}})
    response = client.post("/api/settings/client-secret", json={"content": web})
    assert response.json()["client_type"] == "web"


def test_google_url_installed_uses_loopback_for_remote(settings, monkeypatch) -> None:
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    _fake_client_secret(settings)
    app = create_app(settings, env_file=Path("/tmp") / "unused.env")
    with TestClient(app) as test_client:
        body = test_client.get("/api/auth/google-url").json()
    assert body["redirect_uri"] == "http://localhost:8000/api/auth/callback"


def test_google_url_web_uses_request_host(settings, monkeypatch) -> None:
    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    settings.client_secrets.write_text(
        json.dumps(
            {
                "web": {
                    "client_id": "cid.apps.googleusercontent.com",
                    "client_secret": "shh",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["http://testserver/api/auth/callback"],
                }
            }
        )
    )
    app = create_app(settings, env_file=Path("/tmp") / "unused.env")
    with TestClient(app) as test_client:
        body = test_client.get("/api/auth/google-url").json()
    assert "testserver" in body["redirect_uri"]
    assert body["redirect_uri"].endswith("/api/auth/callback")


def test_auth_exchange_validates_input(client) -> None:
    missing = client.post("/api/auth/exchange", json={"redirect_url": "http://localhost:8000/x"})
    assert missing.status_code == 400

    unknown = client.post(
        "/api/auth/exchange",
        json={"redirect_url": "http://localhost:8000/api/auth/callback?code=abc&state=zzz"},
    )
    assert unknown.status_code == 400
    assert "kedaluwarsa" in unknown.json()["detail"]


def test_channel_endpoint_returns_channel(client, backend) -> None:
    data = client.get("/api/channel?account=default").json()
    assert data["title"] == backend.title
    assert data["id"] == backend.channel_id


def test_redirect_ignores_channel_url(settings, monkeypatch) -> None:
    from dataclasses import replace

    monkeypatch.setenv("OAUTHLIB_INSECURE_TRANSPORT", "1")
    _fake_client_secret(settings)
    configured = replace(settings, public_url="https://studio.youtube.com/channel/UC123")
    app = create_app(configured, env_file=Path("/tmp") / "unused2.env")
    with TestClient(app) as test_client:
        body = test_client.get("/api/auth/google-url").json()
    assert body["redirect_uri"] == "http://localhost:8000/api/auth/callback"


def test_channel_endpoint_caches_metadata(client, settings) -> None:
    data = client.get("/api/channel?account=default").json()
    cache = settings.db_path.parent / "channels" / "default.json"
    assert cache.is_file()
    assert json.loads(cache.read_text())["title"] == data["title"]


def test_logout_removes_token_and_cache(settings, tmp_path) -> None:
    token = settings.token_path("default")
    token.parent.mkdir(parents=True, exist_ok=True)
    token.write_text("{}")
    cache = settings.db_path.parent / "channels" / "default.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"account": "default", "title": "Kopi"}))

    app = create_app(settings, env_file=tmp_path / ".env")
    with TestClient(app) as test_client:
        config = test_client.get("/api/config").json()
        assert config["channel"]["title"] == "Kopi"

        response = test_client.delete("/api/auth/accounts/default")
        assert response.status_code == 200
        assert not token.exists()
        assert not cache.exists()
        assert test_client.get("/api/config").json()["accounts"] == []


def test_logout_rejects_unsafe_account_name(client) -> None:
    response = client.delete("/api/auth/accounts/bad.name")
    assert response.status_code == 400


def test_save_client_secret_accepts_flat_json(client, settings) -> None:
    response = client.post(
        "/api/settings/client-secret",
        json={"content": json.dumps({"client_id": "cid", "client_secret": "shh"})},
    )
    assert response.status_code == 200
    assert response.json()["client_type"] == "installed"
    saved = json.loads(settings.client_secrets.read_text())
    assert saved["installed"]["auth_uri"].startswith("https://accounts.google.com")


def test_save_client_secret_rejects_unknown_json(client) -> None:
    response = client.post("/api/settings/client-secret", json={"content": json.dumps({"foo": 1})})
    assert response.status_code == 400
    assert "tidak dikenali" in response.json()["detail"]
