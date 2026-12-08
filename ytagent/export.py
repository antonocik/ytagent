from __future__ import annotations

import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .config import PROJECT_ROOT

EXCLUDED_DIRS = {
    ".git",
    "__pycache__",
    ".venv",
    "venv",
    "data",
    "tokens",
    "dist",
    "build",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "node_modules",
}

EXCLUDED_NAMES = {".env", "client_secret.json"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".sqlite3", ".db"}


def _skip(rel: Path) -> bool:
    if any(part in EXCLUDED_DIRS or part.endswith(".egg-info") for part in rel.parts):
        return True
    if rel.name in EXCLUDED_NAMES or rel.suffix in EXCLUDED_SUFFIXES:
        return True
    return False


def build_archive(dest: str | Path, root: str | Path = PROJECT_ROOT) -> Path:
    """Zip the project without credentials, databases, caches or build output."""
    destination = Path(dest).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    base = Path(root).resolve()
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for dirpath, dirnames, filenames in os.walk(base):
            rel_dir = Path(dirpath).relative_to(base)
            dirnames[:] = sorted(
                name for name in dirnames if name not in EXCLUDED_DIRS and not name.endswith(".egg-info")
            )
            for name in sorted(filenames):
                path = Path(dirpath) / name
                rel = rel_dir / name
                if _skip(rel) or not path.is_file():
                    continue
                archive.write(path, f"ytagent-studio/{rel.as_posix()}")
        archive.writestr(
            "ytagent-studio/BUILD.txt",
            f"built {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n",
        )
    return destination
