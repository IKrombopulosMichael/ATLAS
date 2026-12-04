"""ATLAS bootstrap — assemble every subsystem once per app lifespan.

Seams (providers / routing / tools / memory / agents) are imported lazily
INSIDE `bootstrap()` so the API package imports cleanly even while a sibling
module is mid-edit. Provider discovery failures are logged and degraded
(never fatal): ATLAS boots with whatever came up.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from atlas.contracts import now_iso
from atlas.core.config import Settings, get_settings
from atlas.core.db import Database
from atlas.core.logging import get_logger

log = get_logger("api.bootstrap")

ATLAS_IDENTITY_TEXT = (
    "ATLAS is an independent personal AI environment. Its identity, memory and "
    "continuity are independent of any particular AI provider or model: models "
    "are capabilities ATLAS uses, never the owner of its identity. ATLAS "
    "distinguishes facts from inferences and verified results from attempts, "
    "communicates uncertainty honestly, keeps an auditable record of "
    "consequential actions, and leaves the user in control."
)


@dataclass(slots=True)
class ApprovalEntry:
    approval_id: str
    tool: str
    preview: str
    arguments: dict
    created_at: str
    future: "asyncio.Future[bool]"


class ApprovalRegistry:
    """Pending sensitive-op approvals keyed by approval_id.

    Backs both the WebSocket ``approve`` client frame and
    ``POST /api/approvals/{id}/resolve``. Timeout = deny is enforced by the
    awaiter (see chat_service / routes_chat), never by running the tool.
    """

    def __init__(self) -> None:
        self._entries: dict[str, ApprovalEntry] = {}

    def add(
        self,
        approval_id: str,
        tool: str,
        preview: str,
        arguments: dict,
        future: "asyncio.Future[bool]",
    ) -> ApprovalEntry:
        entry = ApprovalEntry(
            approval_id=approval_id,
            tool=tool,
            preview=preview,
            arguments=dict(arguments or {}),
            created_at=now_iso(),
            future=future,
        )
        self._entries[approval_id] = entry
        return entry

    def resolve(self, approval_id: str, approved: bool) -> bool:
        entry = self._entries.get(approval_id)
        if entry is None or entry.future.done():
            return False
        entry.future.set_result(bool(approved))
        return True

    def remove(self, approval_id: str) -> None:
        self._entries.pop(approval_id, None)

    def pending(self) -> list[dict]:
        return [
            {
                "approval_id": e.approval_id,
                "tool": e.tool,
                "preview": e.preview,
                "arguments": e.arguments,
                "created_at": e.created_at,
            }
            for e in self._entries.values()
            if not e.future.done()
        ]


@dataclass
class AppState:
    """Everything the API surface needs, built once per app lifespan."""

    db: Database
    settings: Settings
    providers: Any
    router: Any
    tools: Any
    memory: Any
    orchestrator: Any
    started_at: float
    approvals: ApprovalRegistry = field(default_factory=ApprovalRegistry)
    background_tasks: list[asyncio.Task] = field(default_factory=list)


async def bootstrap(settings: Settings | None = None) -> AppState:
    """Wire every subsystem against a live Database. Lazy seam imports."""
    if settings is None:
        settings = get_settings()

    db = await Database(settings.db_path).connect()

    from atlas.providers.registry import build_provider_registry

    providers = await build_provider_registry(db, settings)
    await providers.load()
    try:
        await providers.discover_all()
    except Exception as exc:  # degraded, not fatal
        log.warning("provider discovery degraded: %s", exc)

    from atlas.routing.policy import build_router

    router = await build_router(db, providers, settings)

    # Model-level fallback: when the routed model's provider fails retryably
    # (overload, 5xx), the registry asks the router for the next-best models.
    from atlas.contracts import RouteRequest

    async def _model_fallback(req: Any, exclude: list[str]) -> list[str]:
        decision = await router.route(
            RouteRequest(needs_tools=True, context_estimate=0, exclude=list(exclude))
        )
        return [decision.model, *decision.alternatives]

    # Tolerate test doubles that predate this seam; the real registry has it.
    _install_fallback = getattr(providers, "set_model_fallback", None)
    if _install_fallback is not None:
        _install_fallback(_model_fallback)

    from atlas.tools.registry import build_default_tools

    tools = build_default_tools(db, settings)

    from atlas.memory.store import build_memory_store, seed_identity

    memory = await build_memory_store(db, settings)

    # First boot: plant the identity memory so every session starts knowing
    # what ATLAS is — grounded in docs/legacy-reference/ATLAS_FOUNDATIONS.md §1.
    # Stored as a user-provided project memory, correctable through the UI.
    try:
        await seed_identity(db, ATLAS_IDENTITY_TEXT, store=memory)
    except Exception as exc:  # degraded, not fatal
        log.warning("identity seed skipped: %s", exc)

    from atlas.agents.orchestrator import build_orchestrator

    orchestrator = await build_orchestrator(
        db, providers, router, tools, memory, settings
    )

    log.info("bootstrap complete (db=%s)", settings.db_path)
    return AppState(
        db=db,
        settings=settings,
        providers=providers,
        router=router,
        tools=tools,
        memory=memory,
        orchestrator=orchestrator,
        started_at=time.time(),
    )