"""Memory store CRUD, supersede, delete, evidence — temp DB, no fixtures on disk."""
from __future__ import annotations

import pytest

from atlas.contracts import EpistemicStatus, MemoryCategory, MemoryItem
from atlas.core.config import Settings
from atlas.core.db import Database
from atlas.memory.store import (
    SqliteMemoryStore,
    build_memory_store,
    seed_identity,
)


@pytest.fixture()
async def store():
    db = await Database(":memory:").connect()
    yield SqliteMemoryStore(db, Settings())
    await db.close()


def _item(**kw) -> MemoryItem:
    kw.setdefault("id", "m-" + kw.get("content", "x")[:8])
    kw.setdefault("category", MemoryCategory.SEMANTIC)
    kw.setdefault("content", "the sky is blue")
    return MemoryItem(**kw)


async def test_crud_roundtrip(store):
    item = _item(
        id="m1",
        content="Water boils at 100C at sea level",
        category=MemoryCategory.SEMANTIC,
        epistemic_status=EpistemicStatus.VERIFIED,
        source="textbook",
        confidence=0.9,
        tags=["physics", "facts"],
        extra={"note": "check altitude"},
    )
    mid = await store.store(item)
    assert mid == "m1"

    got = await store.get("m1")
    assert got is not None
    assert got.content == "Water boils at 100C at sea level"
    assert got.category is MemoryCategory.SEMANTIC
    assert got.epistemic_status is EpistemicStatus.VERIFIED
    assert got.source == "textbook"
    assert got.confidence == pytest.approx(0.9)
    assert got.tags == ["physics", "facts"]
    assert got.extra == {"note": "check altitude"}
    assert got.created_at and got.updated_at

    listed = await store.list_all()
    assert [m.id for m in listed] == ["m1"]


async def test_get_missing_returns_none(store):
    assert await store.get("nope") is None


async def test_update_whitelist_and_timestamp(store):
    await store.store(_item(id="m1", content="old", tags=["a"]))
    before = await store.get("m1")

    await store.update(
        "m1",
        content="new content",
        category=MemoryCategory.EPISODIC,
        tags=["b", "c"],
        confidence=0.7,
        epistemic_status=EpistemicStatus.INFERENCE,
        source="user",
        extra={"k": 1},
    )
    after = await store.get("m1")
    assert after.content == "new content"
    assert after.category is MemoryCategory.EPISODIC
    assert after.tags == ["b", "c"]
    assert after.confidence == pytest.approx(0.7)
    assert after.epistemic_status is EpistemicStatus.INFERENCE
    assert after.source == "user"
    assert after.extra == {"k": 1}
    # update always bumps updated_at
    assert after.updated_at >= before.updated_at
    # identity of the row is preserved — no silent replacement
    assert after.id == before.id
    assert after.created_at == before.created_at


async def test_update_rejects_unknown_field(store):
    await store.store(_item(id="m1"))
    with pytest.raises(ValueError):
        await store.update("m1", id="hacked")
    with pytest.raises(ValueError):
        await store.update("m1", created_at="1999-01-01T00:00:00")
    with pytest.raises(ValueError):
        await store.update("m1", superseded_by="x")


async def test_supersede_preserves_both_rows_and_links(store):
    await store.store(
        _item(
            id="old",
            content="The capital is Lyon",
            epistemic_status=EpistemicStatus.SOURCE_ATTRIBUTED,
            tags=["geography"],
        )
    )
    new_id = await store.supersede(
        "old",
        _item(
            id="new",
            content="The capital is Paris",
            epistemic_status=EpistemicStatus.VERIFIED,
        ),
    )
    assert new_id == "new"

    old = await store.get("old")
    new = await store.get("new")
    assert old is not None and new is not None
    # old row still exists, still queryable, and points forward
    assert old.content == "The capital is Lyon"
    assert old.superseded_by == "new"
    assert old.deleted is False
    # correction inherits the carried-forward tags
    assert new.tags == ["geography"]
    assert new.epistemic_status is EpistemicStatus.VERIFIED
    # history preserved: both rows in list_all
    assert sorted(m.id for m in await store.list_all()) == ["new", "old"]


async def test_supersede_unknown_raises(store):
    with pytest.raises(ValueError):
        await store.supersede("ghost", _item(id="new"))


async def test_soft_delete_hides_from_list_and_search(store):
    await store.store(_item(id="m1", content="transient thought about zebras"))
    assert len(await store.list_all()) == 1

    await store.delete("m1")  # soft by default
    assert await store.list_all() == []
    assert await store.search("zebras") == []
    # the row itself is recoverable/inspectable by id
    row = await store.get("m1")
    assert row is not None and row.deleted is True


async def test_hard_delete_removes_row_and_fts_entry(store):
    await store.store(_item(id="m1", content="permanent thought about giraffes"))
    await store.delete("m1", hard=True)
    assert await store.get("m1") is None
    assert await store.search("giraffes") == []


async def test_evidence_requires_existing_memory(store):
    with pytest.raises(ValueError):
        await store.add_evidence("ghost", "url", "https://example.com")

    await store.store(_item(id="m1", content="claim with evidence"))
    ev_id = await store.add_evidence(
        "m1", "url", "https://example.com/paper", quote="exactly this"
    )
    assert ev_id

    rows = await store.list_evidence("m1")
    assert len(rows) == 1
    assert rows[0]["memory_id"] == "m1"
    assert rows[0]["source_type"] == "url"
    assert rows[0]["source_ref"] == "https://example.com/paper"
    assert rows[0]["quote"] == "exactly this"
    assert rows[0]["retrieved_at"]


async def test_evidence_rejected_for_deleted_memory(store):
    await store.store(_item(id="m1"))
    await store.delete("m1")
    with pytest.raises(ValueError):
        await store.add_evidence("m1", "url", "https://example.com")


async def test_hard_delete_cascades_evidence(store):
    await store.store(_item(id="m1"))
    await store.add_evidence("m1", "file", "notes.md")
    await store.delete("m1", hard=True)
    assert await store.list_evidence("m1") == []


async def test_build_memory_store_factory():
    db = await Database(":memory:").connect()
    st = await build_memory_store(db, Settings())
    assert isinstance(st, SqliteMemoryStore)
    mid = await st.store(_item(id="m1"))
    assert await st.get(mid) is not None
    await db.close()


async def test_seed_identity(store):
    iid = await seed_identity(store.db, "I am Mouadh, building ATLAS.")
    ident = await store.identity_memory()
    assert ident is not None
    assert ident.id == iid
    assert ident.category is MemoryCategory.PROJECT
    assert ident.epistemic_status is EpistemicStatus.USER_PROVIDED
    assert "identity" in ident.tags

    # re-seeding corrects via supersede, never a second identity row
    iid2 = await seed_identity(store.db, "I am Mouadh; ATLAS is my environment.")
    assert iid2 != iid
    ident2 = await store.identity_memory()
    assert ident2.id == iid2
    assert ident2.content == "I am Mouadh; ATLAS is my environment."
    old = await store.get(iid)
    assert old.superseded_by == iid2
    project_rows = await store.list_all(category=MemoryCategory.PROJECT)
    assert len(project_rows) == 2  # old + new, both preserved