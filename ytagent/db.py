from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scheduled_for TEXT NOT NULL,
    topic TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned',
    account TEXT NOT NULL DEFAULT 'default',
    title TEXT,
    description TEXT,
    tags TEXT,
    source_file TEXT,
    video_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_slots_status ON slots(status, scheduled_for);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT,
    payload TEXT,
    result TEXT
);

CREATE TABLE IF NOT EXISTS quota (
    day TEXT PRIMARY KEY,
    units INTEGER NOT NULL DEFAULT 0
);
"""

SLOT_STATUSES = ("planned", "drafted", "uploading", "scheduled", "published", "failed")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dump(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def add_slot(
        self,
        scheduled_for: datetime,
        topic: str,
        account: str = "default",
        source_file: str | None = None,
        title: str | None = None,
    ) -> int:
        now = _now_iso()
        cur = self._conn.execute(
            "INSERT INTO slots (scheduled_for, topic, status, account, source_file, title,"
            " created_at, updated_at)"
            " VALUES (?, ?, 'planned', ?, ?, ?, ?, ?)",
            (scheduled_for.isoformat(), topic, account, source_file, title, now, now),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def get_slot(self, slot_id: int) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM slots WHERE id = ?", (slot_id,)).fetchone()
        return dict(row) if row else None

    def list_slots(
        self,
        status: str | None = None,
        limit: int = 100,
        since: datetime | None = None,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM slots"
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if since:
            clauses.append("scheduled_for >= ?")
            params.append(since.isoformat())
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY scheduled_for ASC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self._conn.execute(query, params)]

    def due_planned(self, now: datetime, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM slots WHERE status = 'planned' AND scheduled_for <= ?"
            " ORDER BY scheduled_for ASC LIMIT ?",
            (now.isoformat(), limit),
        )
        return [dict(r) for r in rows]

    def ready_to_upload(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM slots WHERE status = 'drafted' AND source_file IS NOT NULL"
            " AND source_file != '' ORDER BY scheduled_for ASC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def due_scheduled(self, now: datetime, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM slots WHERE status = 'scheduled' AND scheduled_for <= ?"
            " ORDER BY scheduled_for ASC LIMIT ?",
            (now.isoformat(), limit),
        )
        return [dict(r) for r in rows]

    def update_slot(self, slot_id: int, **fields: Any) -> None:
        allowed = {
            "scheduled_for",
            "topic",
            "status",
            "account",
            "title",
            "description",
            "tags",
            "source_file",
            "video_id",
            "error",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update fields: {sorted(unknown)}")
        if "status" in fields and fields["status"] not in SLOT_STATUSES:
            raise ValueError(f"invalid status: {fields['status']}")
        if not fields:
            return
        fields["updated_at"] = _now_iso()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = [_dump(v) for v in fields.values()]
        values.append(slot_id)
        self._conn.execute(f"UPDATE slots SET {assignments} WHERE id = ?", values)
        self._conn.commit()

    def log(self, action: str, target: str | None = None, payload: Any = None, result: Any = None) -> None:
        self._conn.execute(
            "INSERT INTO audit (ts, action, target, payload, result) VALUES (?, ?, ?, ?, ?)",
            (_now_iso(), action, target, _dump(payload), _dump(result)),
        )
        self._conn.commit()

    def recent_actions(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def add_quota(self, units: int) -> None:
        day = datetime.now(timezone.utc).date().isoformat()
        self._conn.execute(
            "INSERT INTO quota (day, units) VALUES (?, ?)"
            " ON CONFLICT(day) DO UPDATE SET units = units + excluded.units",
            (day, units),
        )
        self._conn.commit()

    def quota_today(self) -> int:
        day = datetime.now(timezone.utc).date().isoformat()
        row = self._conn.execute("SELECT units FROM quota WHERE day = ?", (day,)).fetchone()
        return int(row["units"]) if row else 0
