from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeBackend, FakeClient

from ytagent.config import Settings
from ytagent.db import Store


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        client_secrets=tmp_path / "client_secret.json",
        token_dir=tmp_path / "tokens",
        db_path=tmp_path / "db.sqlite3",
        timezone=ZoneInfo("UTC"),
        llm_base_url="http://llm.test/v1",
        llm_api_key="",
        llm_model="test-model",
    )


@pytest.fixture
def store(tmp_path: Path) -> Store:
    with Store(tmp_path / "store.sqlite3") as store:
        yield store


@pytest.fixture
def backend() -> FakeBackend:
    return FakeBackend()


@pytest.fixture
def client(backend: FakeBackend, store: Store) -> FakeClient:
    return FakeClient(backend, store=store)


@pytest.fixture
def video_file(tmp_path: Path) -> Path:
    path = tmp_path / "master.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 1024)
    return path


@pytest.fixture
def fixed_now() -> datetime:
    return datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
