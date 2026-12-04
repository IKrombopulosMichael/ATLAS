"""ATLAS routing — dynamic model selection, health tracking, escalation."""

from atlas.routing.policy import (
    DEFAULT_WEIGHTS,
    RoutingEngine,
    RoutingError,
    build_router,
)

__all__ = ["DEFAULT_WEIGHTS", "RoutingEngine", "RoutingError", "build_router"]
