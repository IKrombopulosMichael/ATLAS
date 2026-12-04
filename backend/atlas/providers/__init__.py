"""ATLAS providers — Provider adapters, discovery, health, fallback.

Public surface used by api/, agents/ and routing/:

    from atlas.providers import build_provider_registry, ProviderRegistry

Adapters own their own ``httpx`` client and credential resolution; keys live
only in request headers, never in logs, exceptions or the database.
"""
from __future__ import annotations

from atlas.providers.anthropic import AnthropicProvider
from atlas.providers.base import (
    BaseProviderClient,
    join_url,
    map_http_error,
    map_transport_error,
    normalize_base_url,
)
from atlas.providers.openai_compat import OpenAICompatibleProvider
from atlas.providers.registry import (
    SEED_PROVIDERS,
    ProviderRegistry,
    build_provider_registry,
)

__all__ = [
    "AnthropicProvider",
    "BaseProviderClient",
    "OpenAICompatibleProvider",
    "ProviderRegistry",
    "SEED_PROVIDERS",
    "build_provider_registry",
    "join_url",
    "map_http_error",
    "map_transport_error",
    "normalize_base_url",
]
