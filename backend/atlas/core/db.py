"""ATLAS database layer — thin async wrapper over aiosqlite.

Single shared module every subsystem uses. Applies core/schema.sql on first
connect. All rows come back as plain dicts. JSON columns are the caller's job:
use to_json()/from_json().
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Iterable

import aiosqlite

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def to_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def from_json(value: Any, default: Any = None) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class Database:
    """One connection guarded by a lock — right-sized for a personal ATLAS."""

    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Database.connect() was never awaited")
        return self._db

    async def connect(self) -> "Database":
        if self._db is not None:
            return self
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        async with self._lock:
            await self._db.execute("PRAGMA foreign_keys = ON")
            await self._db.execute("PRAGMA journal_mode = WAL")
            await self._db.execute("PRAGMA busy_timeout = 5000")
            applied = await self._db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
            )
            if not await applied.fetchone():
                schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
                await self._db.executescript(schema_sql)
                await self._db.commit()
        return self

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def __aenter__(self) -> "Database":
        return await self.connect()

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # -- generic helpers ---------------------------------------------------

    async def execute(self, sql: str, params: Iterable[Any] = ()) -> aiosqlite.Cursor:
        async with self._lock:
            cur = await self._db.execute(sql, tuple(params))
            await self._db.commit()
            return cur

    async def executescript(self, sql: str) -> None:
        async with self._lock:
            await self._db.executescript(sql)
            await self._db.commit()

    async def fetch_all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        async with self._lock:
            cur = await self._db.execute(sql, tuple(params))
            rows = await cur.fetchall()
            await cur.close()
            return [dict(row) for row in rows]

    async def fetch_one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    async def insert(self, table: str, data: dict) -> str:
        """Insert a row; returns the lastrowid as a string."""
        cols = ", ".join(data)
        marks = ", ".join("?" for _ in data)
        sql = f"INSERT INTO {table} ({cols}) VALUES ({marks})"
        async with self._lock:
            cur = await self._db.execute(sql, tuple(data.values()))
            await self._db.commit()
            rowid = cur.lastrowid
            await cur.close()
        return str(rowid)

    async def update(self, table: str, id_col: str, id_val: Any, data: dict) -> int:
        if not data:
            return 0
        assignments = ", ".join(f"{col} = ?" for col in data)
        sql = f"UPDATE {table} SET {assignments} WHERE {id_col} = ?"
        async with self._lock:
            cur = await self._db.execute(sql, (*data.values(), id_val))
            await self._db.commit()
            changed = cur.rowcount
            await cur.close()
        return changed

    async def model_flag(self, model_id: str, column: str = "supports_tools") -> bool | None:
        """Read a boolean capability column off a model row.

        None when the row (or the flag) is unknown — callers decide whether to
        attempt the capability and let runtime degradation learn the truth.
        """
        if column not in {"supports_tools", "supports_vision", "supports_reasoning"}:
            raise ValueError(f"unknown model flag column: {column}")
        row = await self.fetch_one(
            f"SELECT {column} AS flag FROM models WHERE id = ?", (model_id,)
        )
        if row is None or row.get("flag") is None:
            return None
        return bool(row["flag"])

    async def delete(self, table: str, id_col: str, id_val: Any) -> int:
        sql = f"DELETE FROM {table} WHERE {id_col} = ?"
        async with self._lock:
            cur = await self._db.execute(sql, (id_val,))
            await self._db.commit()
            changed = cur.rowcount
            await cur.close()
        return changed