"""ATLAS memory store — SQLite + FTS5 implementation of the MemoryStore protocol.

Design rules (FOUNDATIONS §4, DECISIONS D4):
- Storage is not truth: every claim carries an epistemic_status + source, and a
  claim never becomes fact because it was stored or repeated.
- History is preserved: correction happens via supersede() (both rows stay
  queryable, linked by superseded_by), never via silent overwrite.
- Retrieval, not dumping: search/context_for return a bounded, ranked slice.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from atlas.contracts import (
    EpistemicStatus,
    MemoryCategory,
    MemoryItem,
    MemoryStore,
    now_iso,
)
from atlas.core.config import Settings
from atlas.core.db import Database, from_json, to_json

# The only fields update() may touch. Anything else is a programming error and
# must fail loudly rather than silently reshaping the schema contract.
_EDITABLE_FIELDS = frozenset(
    {"content", "category", "tags", "confidence", "epistemic_status", "source", "extra"}
)

_IDENTITY_TAG = "identity"

# Rough chars-per-token heuristic for budget accounting (mission §6).
_CHARS_PER_TOKEN = 4


def _enum_value(value: Any) -> Any:
    """MemoryCategory/EpistemicStatus -> their str value; pass anything else through."""
    return value.value if hasattr(value, "value") else value


def _row_to_item(row: dict) -> MemoryItem:
    tags = from_json(row["tags"], [])
    extra = from_json(row["extra"], {})
    return MemoryItem(
        id=row["id"],
        category=MemoryCategory(row["category"]),
        content=row["content"],
        epistemic_status=EpistemicStatus(row["epistemic_status"]),
        source=row["source"],
        confidence=float(row["confidence"]),
        tags=list(tags) if isinstance(tags, list) else [],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        superseded_by=row["superseded_by"],
        deleted=bool(row["deleted"]),
        extra=extra if isinstance(extra, dict) else {},
    )


def sanitize_fts_query(query: str) -> str | None:
    """Turn arbitrary user text into a safe FTS5 MATCH expression.

    Split into alphanumeric tokens, double-quote each one and OR them. A query
    like `" OR "` becomes `"OR"` — a literal token, not MATCH syntax — so no
    user input can break out of the MATCH string or dump the whole table.
    Returns None when nothing searchable remains.
    """
    tokens = re.findall(r"\w+", query or "", re.UNICODE)
    tokens = [t for t in (tok.replace('"', "") for tok in tokens) if t]
    if not tokens:
        return None
    return " OR ".join(f'"{t}"' for t in tokens)


class SqliteMemoryStore(MemoryStore):
    """memories + memory_fts + evidence over SQLite."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # -- CRUD ----------------------------------------------------------------

    async def store(self, item: MemoryItem) -> str:
        memory_id = item.id or uuid.uuid4().hex
        item.id = memory_id
        now = now_iso()
        if not item.created_at:
            item.created_at = now
        item.updated_at = now
        await self.db.execute(
            """
            INSERT INTO memories
                (id, category, content, epistemic_status, source, confidence,
                 tags, created_at, updated_at, superseded_by, deleted, extra)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id,
                _enum_value(item.category),
                item.content,
                _enum_value(item.epistemic_status),
                item.source,
                float(item.confidence),
                to_json(list(item.tags)),
                item.created_at,
                item.updated_at,
                item.superseded_by,
                1 if item.deleted else 0,
                to_json(dict(item.extra)),
            ),
        )
        return memory_id

    async def get(self, memory_id: str) -> MemoryItem | None:
        row = await self.db.fetch_one(
            "SELECT * FROM memories WHERE id = ?", (memory_id,)
        )
        return _row_to_item(row) if row else None

    async def update(self, memory_id: str, **fields: Any) -> None:
        unknown = set(fields) - _EDITABLE_FIELDS
        if unknown:
            raise ValueError(
                f"non-editable memory field(s): {', '.join(sorted(unknown))}"
            )
        data: dict[str, Any] = {}
        for key, value in fields.items():
            if key in ("category", "epistemic_status"):
                data[key] = _enum_value(value)
            elif key in ("tags", "extra"):
                data[key] = to_json(value)
            else:
                data[key] = value
        # Corrections are corrections: the row is never silently rewritten.
        data["updated_at"] = now_iso()
        await self.db.update("memories", "id", memory_id, data)

    async def supersede(self, memory_id: str, new_item: MemoryItem) -> str:
        old = await self.get(memory_id)
        if old is None:
            raise ValueError(f"cannot supersede unknown memory {memory_id!r}")
        # Carry history forward: the correction inherits the old tags unless it
        # sets its own, so context assembly never loses the memory's labels.
        if not new_item.tags:
            new_item.tags = list(old.tags)
        new_id = await self.store(new_item)
        # Both rows stay queryable — linked, never overwritten.
        await self.db.update(
            "memories",
            "id",
            memory_id,
            {"superseded_by": new_id, "updated_at": now_iso()},
        )
        return new_id

    async def delete(self, memory_id: str, hard: bool = False) -> None:
        if hard:
            # memories_ad trigger keeps memory_fts in sync; evidence cascades.
            await self.db.delete("memories", "id", memory_id)
        else:
            await self.db.update(
                "memories",
                "id",
                memory_id,
                {"deleted": 1, "updated_at": now_iso()},
            )

    async def list_all(
        self, limit: int = 100, category: MemoryCategory | None = None
    ) -> list[MemoryItem]:
        sql = "SELECT * FROM memories WHERE deleted = 0"
        params: list[Any] = []
        if category is not None:
            sql += " AND category = ?"
            params.append(_enum_value(category))
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(int(limit))
        rows = await self.db.fetch_all(sql, params)
        return [_row_to_item(r) for r in rows]

    # -- search --------------------------------------------------------------

    async def search(
        self, query: str, limit: int = 10, category: MemoryCategory | None = None
    ) -> list[MemoryItem]:
        match = sanitize_fts_query(query)
        if match is None:
            return []
        sql = """
            SELECT m.*, snippet(memory_fts, 0, '[[', ']]', '…', 12) AS highlight
            FROM memories m
            JOIN memory_fts ON memory_fts.rowid = m.rowid
            WHERE memory_fts MATCH ? AND m.deleted = 0
        """
        params: list[Any] = [match]
        if category is not None:
            sql += " AND m.category = ?"
            params.append(_enum_value(category))
        sql += " ORDER BY rank LIMIT ?"
        params.append(int(limit))
        rows = await self.db.fetch_all(sql, params)
        return [_row_to_item(r) for r in rows]

    # -- evidence ------------------------------------------------------------

    async def add_evidence(
        self,
        memory_id: str,
        source_type: str,
        source_ref: str,
        quote: str | None = None,
    ) -> str:
        row = await self.db.fetch_one(
            "SELECT deleted FROM memories WHERE id = ?", (memory_id,)
        )
        if row is None:
            raise ValueError(f"cannot attach evidence to unknown memory {memory_id!r}")
        if row["deleted"]:
            raise ValueError(f"cannot attach evidence to deleted memory {memory_id!r}")
        evidence_id = uuid.uuid4().hex
        await self.db.execute(
            """
            INSERT INTO evidence (id, memory_id, source_type, source_ref, quote, retrieved_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (evidence_id, memory_id, source_type, source_ref, quote, now_iso()),
        )
        return evidence_id

    async def list_evidence(self, memory_id: str) -> list[dict]:
        return await self.db.fetch_all(
            "SELECT * FROM evidence WHERE memory_id = ? "
            "ORDER BY retrieved_at DESC, rowid DESC",
            (memory_id,),
        )

    # -- context assembly ----------------------------------------------------

    async def identity_memory(self) -> MemoryItem | None:
        """The single identity memory (project category, 'identity' tag)."""
        rows = await self.db.fetch_all(
            """
            SELECT * FROM memories
            WHERE deleted = 0 AND category = ? AND superseded_by IS NULL
            ORDER BY created_at DESC, rowid DESC
            """,
            (MemoryCategory.PROJECT.value,),
        )
        for row in rows:
            tags = from_json(row["tags"], [])
            if isinstance(tags, list) and _IDENTITY_TAG in tags:
                return _row_to_item(row)
        return None

    async def context_for(
        self,
        query: str,
        budget_tokens: int = 2000,
        history: list[dict] | None = None,
    ) -> str:
        """Retrieval-only context block. Never dumps the whole store: bounded
        search hits + recent project memories + identity, each marked with its
        epistemic status, truncated to the token budget (~4 chars/token).

        `history` is accepted for conversational callers; retrieval here is
        query-based and conversation history is never re-stored.
        """
        char_budget = max(0, int(budget_tokens)) * _CHARS_PER_TOKEN

        hits = await self.search(query, limit=5)
        project_rows = await self.list_all(limit=100, category=MemoryCategory.PROJECT)
        identity = await self.identity_memory()

        def _mark(item: MemoryItem) -> str:
            status = _enum_value(item.epistemic_status)
            if item.source:
                return f"[{status}|source:{item.source}]"
            return f"[{status}]"

        # Ordered, de-duplicated sections: identity first, then ranked hits,
        # then recent project context.
        sections: list[tuple[str, MemoryItem]] = []
        seen: set[str] = set()

        def _add(label: str, item: MemoryItem) -> None:
            if item.id not in seen:
                seen.add(item.id)
                sections.append((label, item))

        if identity is not None:
            _add("Identity", identity)
        for item in hits:
            _add("Relevant", item)
        for item in project_rows[:5]:
            if item.superseded_by is None:
                _add("Project", item)

        lines: list[str] = []
        if sections:
            lines.append("ATLAS memory context (retrieved; storage is not truth):")
        used = 0
        for label, item in sections:
            line = f"- {label}: {_mark(item)} {item.content.strip()}"
            cost = len(line) + 1
            if used + cost > char_budget:
                continue  # skip rather than overrun; smaller later entries may fit
            lines.append(line)
            used += cost

        block = "\n".join(lines)
        if len(block) > char_budget:
            block = block[:char_budget]
        return block


async def build_memory_store(db: Database, settings: Settings) -> SqliteMemoryStore:
    """Factory: ensure the connection is up, return the store."""
    await db.connect()
    return SqliteMemoryStore(db, settings)


async def seed_identity(
    db: Database, text: str, store: SqliteMemoryStore | None = None
) -> str:
    """Store (or correct, via supersede) the single identity memory:
    category=project, tag 'identity', epistemic_status=user_provided."""
    store = store or SqliteMemoryStore(db, Settings())

    def _identity_item() -> MemoryItem:
        return MemoryItem(
            id=uuid.uuid4().hex,
            category=MemoryCategory.PROJECT,
            content=text,
            epistemic_status=EpistemicStatus.USER_PROVIDED,
            source="user",
            confidence=1.0,
            tags=[_IDENTITY_TAG],
            extra={"seeded": True},
        )

    existing = await store.identity_memory()
    if existing is None:
        return await store.store(_identity_item())
    return await store.supersede(existing.id, _identity_item())


__all__ = [
    "SqliteMemoryStore",
    "build_memory_store",
    "seed_identity",
    "sanitize_fts_query",
]