from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

SCOPES = ["https://www.googleapis.com/auth/youtube.force-ssl"]

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str) -> str:
    value = os.environ.get(name, "").strip()
    return value or default


@dataclass(frozen=True)
class Settings:
    client_secrets: Path
    token_dir: Path
    db_path: Path
    timezone: ZoneInfo
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    language: str = "id"
    style: str = "edukatif dan ramah"
    video_provider: str = "replicate"
    video_api_key: str = ""
    video_model: str = "minimax/video-01"
    video_api_url: str = "https://api.replicate.com/v1"
    youtube_api_key: str = ""
    public_url: str = ""
    skills_dir: Path = PROJECT_ROOT / ".agents" / "skills"
    voice_file: Path = PROJECT_ROOT / "data" / "voice.md"
    default_privacy: str = "private"
    default_category_id: str = "22"

    @property
    def timezone_name(self) -> str:
        return getattr(self.timezone, "key", "UTC")

    def token_path(self, account: str) -> Path:
        if not account or any(
            ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for ch in account
        ):
            raise ValueError("account name may only contain letters, digits, '-' and '_'")
        return self.token_dir / f"{account}.json"

    @classmethod
    def load(cls) -> "Settings":
        try:
            from dotenv import load_dotenv

            load_dotenv(PROJECT_ROOT / ".env")
        except ImportError:
            pass

        def path(name: str, default: str) -> Path:
            raw = Path(_env(name, default)).expanduser()
            return raw if raw.is_absolute() else PROJECT_ROOT / raw

        return cls(
            client_secrets=path("YTAGENT_CLIENT_SECRETS", "client_secret.json"),
            token_dir=path("YTAGENT_TOKEN_DIR", "tokens"),
            db_path=path("YTAGENT_DB", "data/ytagent.sqlite3"),
            timezone=ZoneInfo(_env("YTAGENT_TIMEZONE", "UTC")),
            llm_base_url=_env("YTAGENT_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            llm_api_key=_env("YTAGENT_LLM_API_KEY", ""),
            llm_model=_env("YTAGENT_LLM_MODEL", "gpt-4o-mini"),
            language=_env("YTAGENT_LANGUAGE", "id"),
            style=_env("YTAGENT_STYLE", "edukatif dan ramah"),
            video_provider=_env("YTAGENT_VIDEO_PROVIDER", "replicate"),
            video_api_key=_env("YTAGENT_VIDEO_API_KEY", ""),
            video_model=_env("YTAGENT_VIDEO_MODEL", "minimax/video-01"),
            video_api_url=_env("YTAGENT_VIDEO_API_URL", "https://api.replicate.com/v1").rstrip("/"),
            youtube_api_key=_env("YTAGENT_YOUTUBE_API_KEY", ""),
            public_url=_env("YTAGENT_PUBLIC_URL", "").rstrip("/"),
            skills_dir=path("YTAGENT_SKILLS_DIR", ".agents/skills"),
            voice_file=path("YTAGENT_VOICE_FILE", "data/voice.md"),
            default_privacy=_env("YTAGENT_DEFAULT_PRIVACY", "private"),
            default_category_id=_env("YTAGENT_DEFAULT_CATEGORY_ID", "22"),
        )
