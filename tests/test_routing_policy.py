"""Tests for the ATLAS routing engine.

Seeds a temp in-memory DB via atlas.core.db.Database (schema applies on
connect). The providers subsystem is written in parallel, so a tiny fake
providers object stands in for the real registry — routing never calls it.
Model ids are obviously fake ('prov-a/model-one') and must never appear in
the routing source (see tests/test_routing_no_hardcoding.py).
"""
from __future__ import annotations

import json

import pytest

from atlas.contracts import RouteRequest
from atlas.core.config import get_settings
from atlas.core.db import Database, to_json
from atlas.routing.policy import RoutingEngine, RoutingError, build_router

PROVIDER_ROWS = [
    {
        "name": "prov-a",
        "kind": "openai_compatible",
        "base_url": None,
        "key_env": None,
        "status": "healthy",
        "detail": "",
        "last_check_at": "2026-12-01T00:00:00",
    },
    {
        "name": "prov-b",
        "kind": "openai_compatible",
        "base_url": None,
        "key_env": None,
        "status": "healthy",
        "detail": "",
        "last_check_at": "2026-12-01T00:00:00",
    },
]


class FakeProviders:
    """Stand-in for the ProviderRegistry seam — routing stores it, never calls it."""


def model_row(model_id: str, provider: str, **overrides) -> dict:
    row = {
        "id": model_id,
        "provider": provider,
        "display_name": model_id,
        "context_length": 128000,
        "modalities": '["text"]',
        "supports_tools": 1,
        "supports_vision": 0,
        "supports_reasoning": 0,
        "status": "healthy",
        "latency_ms_ema": None,
        "failure_count": 0,
        "source": "config",
        "extra": "{}",
        "discovered_at": "2026-12-01T00:00:00",
        "last_seen_at": "2026-12-01T00:00:00",
    }
    row.update(overrides)
    return row


async def make_engine(model_rows: list[dict], routing_settings: dict | None = None):
    db = Database(":memory:")
    await db.connect()
    for provider in PROVIDER_ROWS:
        await db.insert("providers", provider)
    for row in model_rows:
        await db.insert("models", row)
    if routing_settings is not None:
        await db.insert(
            "settings",
            {
                "key": "routing",
                "value": to_json(routing_settings),
                "updated_at": "2026-12-01T00:00:00",
            },
        )
    providers = FakeProviders()
    engine = await build_router(db, providers, get_settings())
    return db, engine


# ---------------------------------------------------------------------------
# route()
# ---------------------------------------------------------------------------

async def test_route_picks_healthy_capable_model():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", latency_ms_ema=500.0,
                      last_seen_at="2026-12-03T00:00:00"),
            model_row("prov-a/model-two", "prov-a", status="down", latency_ms_ema=100.0),
            model_row("prov-b/model-three", "prov-b", supports_tools=0, latency_ms_ema=50.0),
            model_row("prov-b/model-four", "prov-b", context_length=8000, latency_ms_ema=50.0),
        ]
    )
    try:
        decision = await engine.route(
            RouteRequest(task_type="coding", needs_tools=True, context_estimate=20000)
        )
        assert decision.model == "prov-a/model-one"
        assert decision.provider == "prov-a"
        assert decision.policy == "default"
        assert decision.alternatives == []
        assert "score=" in decision.reason
        assert "health=" in decision.reason
    finally:
        await db.close()


async def test_down_models_are_skipped():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", status="down", latency_ms_ema=10.0),
            model_row("prov-b/model-two", "prov-b", latency_ms_ema=9000.0),
        ]
    )
    try:
        decision = await engine.route(RouteRequest(task_type="chat"))
        assert decision.model == "prov-b/model-two"
    finally:
        await db.close()


async def test_route_raises_when_nothing_eligible():
    db, engine = await make_engine(
        [model_row("prov-a/model-one", "prov-a", status="down")]
    )
    try:
        with pytest.raises(RoutingError):
            await engine.route(RouteRequest(task_type="chat"))
    finally:
        await db.close()


async def test_exclude_respected():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", latency_ms_ema=100.0),
            model_row("prov-a/model-two", "prov-a", latency_ms_ema=1000.0),
            model_row("prov-b/model-three", "prov-b", latency_ms_ema=2000.0),
        ]
    )
    try:
        first = await engine.route(RouteRequest(task_type="chat"))
        assert first.model == "prov-a/model-one"
        second = await engine.route(
            RouteRequest(task_type="chat", exclude=[first.model])
        )
        assert second.model == "prov-a/model-two"
        third = await engine.route(
            RouteRequest(task_type="chat", exclude=[first.model, second.model])
        )
        assert third.model == "prov-b/model-three"
    finally:
        await db.close()


async def test_needs_vision_filtering():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", supports_vision=1, latency_ms_ema=900.0),
            model_row("prov-b/model-two", "prov-b", supports_vision=0, latency_ms_ema=100.0),
        ]
    )
    try:
        vision = await engine.route(
            RouteRequest(task_type="vision", needs_vision=True)
        )
        assert vision.model == "prov-a/model-one"
        no_vision = await engine.route(
            RouteRequest(task_type="chat", needs_vision=False)
        )
        assert no_vision.model == "prov-b/model-two"
    finally:
        await db.close()


async def test_needs_tools_filtering():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", supports_tools=0),
            model_row("prov-b/model-two", "prov-b", supports_tools=1),
        ]
    )
    try:
        with_tools = await engine.route(
            RouteRequest(task_type="coding", needs_tools=True)
        )
        assert with_tools.model == "prov-b/model-two"
        without_tools = await engine.route(
            RouteRequest(task_type="chat", needs_tools=False)
        )
        assert without_tools.model == "prov-a/model-one"
    finally:
        await db.close()


async def test_context_filter_and_null_penalty():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", context_length=None, latency_ms_ema=500.0),
            model_row("prov-b/model-two", "prov-b", context_length=128000, latency_ms_ema=500.0),
            model_row("prov-b/model-four", "prov-b", context_length=8000, latency_ms_ema=10.0),
        ]
    )
    try:
        req = RouteRequest(task_type="chat", needs_tools=False, context_estimate=20000)
        decision = await engine.route(req)
        # NULL context passes the filter but loses the headroom points to model-two
        assert decision.model == "prov-b/model-two"
        breakdown = {entry["model"]: entry for entry in await engine.explain(req)}
        assert set(breakdown) == {"prov-a/model-one", "prov-b/model-two"}
        assert breakdown["prov-a/model-one"]["factors"]["context_headroom"] == pytest.approx(7.5)
        assert breakdown["prov-b/model-two"]["factors"]["context_headroom"] == pytest.approx(15.0)
    finally:
        await db.close()


async def test_route_respects_settings_preferences():
    rows = [
        model_row("prov-a/model-one", "prov-a", latency_ms_ema=500.0),
        model_row("prov-b/model-two", "prov-b", latency_ms_ema=500.0),
    ]
    db_plain, engine_plain = await make_engine(list(rows))
    try:
        tie = await engine_plain.route(RouteRequest(task_type="chat"))
        assert tie.model == "prov-a/model-one"   # deterministic id tie-break
    finally:
        await db_plain.close()

    db_pref, engine_pref = await make_engine(
        list(rows), routing_settings={"preferred_providers": ["prov-b"]}
    )
    try:
        preferred = await engine_pref.route(RouteRequest(task_type="chat"))
        assert preferred.model == "prov-b/model-two"
    finally:
        await db_pref.close()

    db_req, engine_req = await make_engine(list(rows))
    try:
        via_request = await engine_req.route(
            RouteRequest(task_type="chat", preferred_provider="prov-b")
        )
        assert via_request.model == "prov-b/model-two"
    finally:
        await db_req.close()


# ---------------------------------------------------------------------------
# model preferences (user pinning)
# ---------------------------------------------------------------------------

async def test_preferred_models_win_over_ties():
    rows = [
        model_row("prov-a/model-one", "prov-a", latency_ms_ema=100.0),
        model_row("prov-a/model-two", "prov-a", latency_ms_ema=100.0),
    ]
    db_plain, engine_plain = await make_engine(list(rows))
    try:
        tie = await engine_plain.route(RouteRequest(task_type="chat"))
        assert tie.model == "prov-a/model-one"   # deterministic id tie-break
    finally:
        await db_plain.close()

    db_pin, engine_pin = await make_engine(
        list(rows),
        routing_settings={"preferred_models": ["prov-a/model-two"]},
    )
    try:
        pinned = await engine_pin.route(RouteRequest(task_type="chat"))
        assert pinned.model == "prov-a/model-two"
        breakdown = {
            e["model"]: e for e in await engine_pin.explain(RouteRequest(task_type="chat"))
        }
        assert breakdown["prov-a/model-two"]["factors"]["model_preference"] == pytest.approx(20.0)
        assert breakdown["prov-a/model-one"]["factors"]["model_preference"] == pytest.approx(0.0)
    finally:
        await db_pin.close()

    db_req, engine_req = await make_engine(list(rows))
    try:
        via_request = await engine_req.route(
            RouteRequest(task_type="chat", preferred_models=["prov-a/model-two"])
        )
        assert via_request.model == "prov-a/model-two"
    finally:
        await db_req.close()


# ---------------------------------------------------------------------------
# escalate()
# ---------------------------------------------------------------------------

async def test_escalate_returns_a_different_model():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", latency_ms_ema=100.0, context_length=32000),
            model_row("prov-b/model-two", "prov-b", latency_ms_ema=9000.0, context_length=200000),
        ]
    )
    try:
        req = RouteRequest(task_type="reasoning", complexity="high")
        initial = await engine.route(req)
        assert initial.model == "prov-a/model-one"
        handoff = await engine.escalate(req, initial.model, "answer quality insufficient")
        assert handoff.model == "prov-b/model-two"
        assert handoff.model != initial.model
        assert handoff.provider == "prov-b"
        assert handoff.policy == "escalation"
        assert "escalation from prov-a/model-one" in handoff.reason
    finally:
        await db.close()


async def test_escalate_tie_breaks_toward_larger_context():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-alpha", "prov-a", context_length=32000),
            model_row("prov-a/model-beta", "prov-a", context_length=128000),
            model_row("prov-a/model-zero", "prov-a", latency_ms_ema=100000.0),
        ]
    )
    try:
        req = RouteRequest(task_type="chat", needs_tools=False, context_estimate=0)
        initial = await engine.route(req)
        assert initial.model == "prov-a/model-alpha"   # equal scores -> id tie-break
        handoff = await engine.escalate(req, "prov-a/model-zero", "needs more capacity")
        assert handoff.model == "prov-a/model-beta"    # tie -> larger context wins
    finally:
        await db.close()


async def test_escalate_falls_back_when_no_alternative():
    db, engine = await make_engine(
        [model_row("prov-a/model-one", "prov-a")]
    )
    try:
        req = RouteRequest(task_type="chat")
        handoff = await engine.escalate(req, "prov-a/model-one", "quality")
        assert handoff.model == "prov-a/model-one"
        assert handoff.policy == "escalation"
        assert "no eligible alternative" in handoff.reason
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# health tracking
# ---------------------------------------------------------------------------

async def test_report_failure_marks_down_only_after_three():
    db, engine = await make_engine(
        [model_row("prov-a/model-one", "prov-a")]
    )
    try:
        await engine.report_failure("prov-a/model-one", "timeout")
        row = await db.fetch_one("SELECT * FROM models WHERE id = ?", ["prov-a/model-one"])
        assert row["failure_count"] == 1
        assert row["status"] == "healthy"

        await engine.report_failure("prov-a/model-one", "timeout again")
        row = await db.fetch_one("SELECT * FROM models WHERE id = ?", ["prov-a/model-one"])
        assert row["failure_count"] == 2
        assert row["status"] == "healthy"

        await engine.report_failure("prov-a/model-one", "third failure")
        row = await db.fetch_one("SELECT * FROM models WHERE id = ?", ["prov-a/model-one"])
        assert row["failure_count"] == 3
        assert row["status"] == "down"
        extra = json.loads(row["extra"])
        assert extra["last_error"] == "third failure"

        with pytest.raises(RoutingError):
            await engine.route(RouteRequest(task_type="chat"))

        # success resets the streak; a fresh single failure no longer trips 'down'
        await engine.report_success("prov-a/model-one", 250.0)
        await engine.report_failure("prov-a/model-one", "late blip")
        row = await db.fetch_one("SELECT * FROM models WHERE id = ?", ["prov-a/model-one"])
        assert row["failure_count"] == 1
        assert row["status"] == "down"  # 'down' only clears via recovery, not success
    finally:
        await db.close()


async def test_report_success_resets_and_updates_ema():
    db, engine = await make_engine(
        [
            model_row(
                "prov-a/model-one",
                "prov-a",
                status="degraded",
                failure_count=2,
                latency_ms_ema=1000.0,
            )
        ]
    )
    try:
        await engine.report_success("prov-a/model-one", 500.0)
        row = await db.fetch_one("SELECT * FROM models WHERE id = ?", ["prov-a/model-one"])
        assert row["failure_count"] == 0
        assert row["status"] == "healthy"
        assert row["latency_ms_ema"] == pytest.approx(850.0)  # 0.7*1000 + 0.3*500
    finally:
        await db.close()

    db_null, engine_null = await make_engine(
        [model_row("prov-b/model-two", "prov-b", latency_ms_ema=None)]
    )
    try:
        await engine_null.report_success("prov-b/model-two", 500.0)
        row = await db_null.fetch_one(
            "SELECT * FROM models WHERE id = ?", ["prov-b/model-two"]
        )
        assert row["latency_ms_ema"] == pytest.approx(500.0)  # NULL-safe seed
    finally:
        await db_null.close()


async def test_report_on_unknown_model_raises():
    db, engine = await make_engine([])
    try:
        with pytest.raises(RoutingError):
            await engine.report_failure("prov-a/nope", "boom")
        with pytest.raises(RoutingError):
            await engine.report_success("prov-a/nope", 100.0)
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# explain()
# ---------------------------------------------------------------------------

async def test_explain_returns_full_breakdown():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", latency_ms_ema=100.0),
            model_row("prov-a/model-two", "prov-a", latency_ms_ema=800.0),
            model_row("prov-b/model-three", "prov-b", latency_ms_ema=2000.0),
        ]
    )
    try:
        req = RouteRequest(task_type="chat")
        breakdown = await engine.explain(req)
        assert [entry["model"] for entry in breakdown] == [
            "prov-a/model-one",
            "prov-a/model-two",
            "prov-b/model-three",
        ]
        for entry in breakdown:
            assert set(entry) == {"model", "score", "factors"}
            assert isinstance(entry["score"], float)
            assert set(entry["factors"]) == {
                "health",
                "latency",
                "context_headroom",
                "failure",
                "recency",
                "provider_preference",
                "model_preference",
                "task_affinity",
                "reasoning",
            }
        scores = [entry["score"] for entry in breakdown]
        assert scores == sorted(scores, reverse=True)
        decision = await engine.route(req)
        assert breakdown[0]["model"] == decision.model
    finally:
        await db.close()


async def test_explain_task_affinity_from_settings():
    db, engine = await make_engine(
        [
            model_row("prov-a/model-one", "prov-a", latency_ms_ema=500.0),
            model_row("prov-a/model-two", "prov-a", latency_ms_ema=500.0),
        ],
        routing_settings={"task_affinities": {"coding": 1.0}, "weights": {"health": 10.0}},
    )
    try:
        breakdown = {
            entry["model"]: entry
            for entry in await engine.explain(RouteRequest(task_type="coding"))
        }
        # 10.0 * 1.0 (health) + 5.0 * 1.0 (task affinity 'coding') ...
        assert breakdown["prov-a/model-one"]["factors"]["health"] == pytest.approx(10.0)
        assert breakdown["prov-a/model-two"]["factors"]["task_affinity"] == pytest.approx(5.0)
        other = await engine.explain(RouteRequest(task_type="chat"))
        assert all(
            entry["factors"]["task_affinity"] == pytest.approx(0.0) for entry in other
        )
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# factory
# ---------------------------------------------------------------------------

async def test_build_router_returns_engine():
    db = Database(":memory:")
    await db.connect()
    try:
        providers = FakeProviders()
        router = await build_router(db, providers, get_settings())
        assert isinstance(router, RoutingEngine)
        assert router.db is db
        assert router.providers is providers
        assert router.settings is not None
    finally:
        await db.close()