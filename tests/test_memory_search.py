"""Memory retrieval: FTS5 search, query sanitizer, category filter, context_for."""
from __future__ import annotations

import pytest

from atlas.contracts import EpistemicStatus, MemoryCategory, MemoryItem
from atlas.core.config import Settings
from atlas.core.db import Database
from atlas.memory.store import SqliteMemoryStore, sanitize_fts_query, seed_identity


@pytest.fixture()
async def store():
    db = await Database(":memory:").connect()
    yield SqliteMemoryStore(db, Settings())
    await db.close()


def _item(mid: str, content: str, **kw) -> MemoryItem:
    kw.setdefault("category", MemoryCategory.SEMANTIC)
    kw.setdefault("epistemic_status", EpistemicStatus.UNKNOWN)
    return MemoryItem(id=mid, content=content, **kw)


async def test_fts_finds_by_content_words(store):
    await store.store(_item("m1", "The catalyst accelerates the reaction"))
    await store.store(_item("m2", "Birds migrate south every winter"))
    await store.store(_item("m3", "neural networks learn representations"))

    hits = await store.search("catalyst")
    assert [m.id for m in hits] == ["m1"]

    hits = await store.search("migrate winter")
    assert [m.id for m in hits] == ["m2"]

    hits = await store.search("learn")
    assert [m.id for m in hits] == ["m3"]

    hits = await store.search("networks representations")
    assert "m3" in [m.id for m in hits]


async def test_fts_matches_tags_too(store):
    await store.store(_item("m1", "opaque content", tags=["kubernetes"]))
    hits = await store.search("kubernetes")
    assert [m.id for m in hits] == ["m1"]


async def test_fts_tracks_updates_and_hard_deletes(store):
    await store.store(_item("m1", "old wording about giraffes"))
    assert await store.search("giraffes")
    await store.update("m1", content="new wording about zebras")
    assert await store.search("giraffes") == []
    assert [m.id for m in await store.search("zebras")] == ["m1"]

    await store.delete("m1", hard=True)
    assert await store.search("zebras") == []


async def test_search_category_filter(store):
    await store.store(
        _item("m1", "project decision about deployment", category=MemoryCategory.PROJECT)
    )
    await store.store(
        _item("m2", "episodic note about deployment", category=MemoryCategory.EPISODIC)
    )
    all_hits = await store.search("deployment")
    assert {m.id for m in all_hits} == {"m1", "m2"}

    project_only = await store.search("deployment", category=MemoryCategory.PROJECT)
    assert [m.id for m in project_only] == ["m1"]

    episodic_only = await store.search("deployment", category=MemoryCategory.EPISODIC)
    assert [m.id for m in episodic_only] == ["m2"]


async def test_search_limit(store):
    for i in range(6):
        await store.store(_item(f"m{i}", f"shared token number {i}"))
    hits = await store.search("shared token", limit=3)
    assert len(hits) == 3


async def test_sanitizer_blocks_injection_style_queries(store):
    # a store that would be "dumped" if MATCH syntax leaked through
    for i in range(5):
        await store.store(_item(f"m{i}", f"ordinary memory {i}"))

    for nasty in ['" OR "', '" OR "1"="1', "'; DROP TABLE memories; --",
                  'x" OR 1=1 --', '*** OR ***', '") UNION SELECT * FROM memories --']:
        hits = await store.search(nasty, limit=100)
        assert isinstance(hits, list)
        assert len(hits) <= 5  # never more than the real store
        # every hit is a real MemoryItem, not a table dump
        assert all(isinstance(m, MemoryItem) for m in hits)

    # the table still exists and holds everything
    assert len(await store.list_all(limit=100)) == 5

    # the sanitizer output is always a disjunction of quoted literals
    assert sanitize_fts_query('" OR "') == '"OR"'
    assert sanitize_fts_query("hello world") == '"hello" OR "world"'
    assert sanitize_fts_query("!!! ???") is None
    assert sanitize_fts_query("") is None
    # unsearchable input yields no query at all, never a MATCH error
    assert await store.search("!!! ???") == []


async def test_context_for_includes_identity_and_respects_budget(store):
    await seed_identity(store.db, "I am Mouadh; I build ATLAS.")
    await store.store(
        _item(
            "m1",
            "ATLAS memory lives in SQLite with FTS5 retrieval",
            category=MemoryCategory.PROJECT,
            epistemic_status=EpistemicStatus.VERIFIED,
            source="docs/DECISIONS.md",
        )
    )
    await store.store(_item("m2", "unrelated note about cooking pasta"))

    ctx = await store.context_for("ATLAS memory SQLite", budget_tokens=2000)
    # identity is present
    assert "I am Mouadh" in ctx
    assert "user_provided" in ctx
    # relevant hit present with its epistemic marker + source
    assert "FTS5 retrieval" in ctx
    assert "[verified|source:docs/DECISIONS.md]" in ctx
    # unrelated note not pulled in by a specific query
    assert "cooking pasta" not in ctx
    # retrieval-only: bounded output, not a store dump
    assert len(ctx) <= 2000 * 4

    # tiny budget truncates hard
    small = await store.context_for("ATLAS memory SQLite", budget_tokens=20)
    assert len(small) <= 20 * 4
    assert isinstance(small, str)


async def test_context_for_without_identity_or_hits(store):
    await store.store(_item("m1", "some project state", category=MemoryCategory.PROJECT))
    ctx = await store.context_for("nothing matches this", budget_tokens=500)
    # recent project context still surfaces; no crash, bounded output
    assert len(ctx) <= 500 * 4
    assert "some project state" in ctx


async def test_context_for_empty_store(store):
    ctx = await store.context_for("anything")
    assert ctx == ""


async def test_context_for_dedupes(store):
    await seed_identity(store.db, "identity line")
    await store.store(
        _item(
            "m1",
            "identity line matching query identity",
            category=MemoryCategory.PROJECT,
            epistemic_status=EpistemicStatus.VERIFIED,
        )
    )
    ctx = await store.context_for("identity", budget_tokens=2000)
    # identity line appears under Identity (and as a hit) but only once as a section
    assert ctx.count("identity line matching query identity") + ctx.count(
        "identity line"
    ) >= 1
    assert ctx.count("- Identity:") == 1


async def test_context_for_never_dumps_store(store):
    for i in range(40):
        await store.store(_item(f"m{i}", f"filler memory number {i} about tokens"))
    ctx = await store.context_for("tokens", budget_tokens=500)
    assert len(ctx) <= 500 * 4
    # a handful of entries at most, not 40
    assert ctx.count("- ") <= 12