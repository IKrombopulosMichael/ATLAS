"""Shared HTTP plumbing for provider adapters.

Every adapter owns its own ``httpx.AsyncClient`` (transport is injectable so
tests can bind a MockTransport). Responsibilities kept here so adapters stay
thin and consistent:

* credential resolution through ``Settings.resolve_provider_key`` — the KEY
  VALUE is only ever put into a header; it is never logged, never placed in an
  exception message, and never persisted;
* base_url joining so a provider may be configured with or without a trailing
  slash and callers pass path fragments (``"chat/completions"``);
* error mapping from HTTP status / transport failure onto ``ProviderError``
  with the right ``retryable`` flag.

Retryable: 408, 409, 425, 429, 5xx, timeouts, connection/transport errors.
Non-retryable: 400, 401, 403, 404, 422 — retrying the same provider would
produce the same outcome.

Network is NEVER hit in tests: adapters accept a ``transport`` argument that
the test suite binds to ``httpx.MockTransport``.
"""
from __future__ import annotations

from typing import Any

import httpx

from atlas.contracts import ProviderError

DEFAULT_TIMEOUT = 60.0
CONNECT_TIMEOUT = 10.0
_RETRYABLE_STATUS = frozenset({408, 409, 425, 429})
_NON_RETRYABLE_STATUS = frozenset({400, 401, 403, 404, 422})
_TRANSPORT_ERRORS = (
    httpx.TimeoutException,
    httpx.NetworkError,
    httpx.RemoteProtocolError,
    httpx.ProxyError,
    httpx.InvalidURL,
)


def join_url(base_url: str, path: str) -> str:
    """Join a base URL with a path fragment, handling trailing/leading slashes."""
    if not path:
        return (base_url or "").rstrip("/")
    if not base_url:
        return path
    return base_url.rstrip("/") + "/" + path.lstrip("/")


def normalize_base_url(base_url: str | None, default: str) -> str:
    """Prefer the configured base_url; strip trailing slashes. Never invented."""
    value = (base_url or "").strip() or default
    return value.rstrip("/")


def map_http_error(provider: str, response: httpx.Response) -> ProviderError:
    """Turn an error response into a ProviderError.

    Only the status code is reported — never the response body (it can echo
    the credential) and never the key value itself.
    """
    status = response.status_code
    retryable = status in _RETRYABLE_STATUS or status >= 500
    if status in _NON_RETRYABLE_STATUS:
        retryable = False
    return ProviderError(provider, f"HTTP {status}", retryable=retryable, status=status)


def map_transport_error(provider: str, exc: Exception) -> ProviderError:
    """Timeouts / connection failures are always retryable."""
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(provider, "timeout", retryable=True)
    return ProviderError(provider, "connection error", retryable=True)


class BaseProviderClient:
    """Base class holding the per-instance base URL + resolved credential.

    Adapters override ``_auth_headers`` so the credential *scheme* differs
    (Bearer vs x-api-key) while the key value stays out of every log/error.
    """

    def __init__(self, name: str, base_url: str, api_key: str | None) -> None:
        self.name = name
        self._base_url = base_url.rstrip("/")
        self.api_key = api_key  # internal use only; never logged/emitted

    # -- client lifecycle --------------------------------------------------
    def new_client(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> httpx.AsyncClient:
        headers: dict[str, str] = {"Accept": "application/json"}
        if extra_headers:
            headers.update(extra_headers)
        if self.api_key is not None:
            headers.update(self._auth_headers(self.api_key))
        return httpx.AsyncClient(
            base_url=self._base_url,
            headers=headers,
            timeout=httpx.Timeout(DEFAULT_TIMEOUT, connect=CONNECT_TIMEOUT),
            transport=transport,
            follow_redirects=True,
        )

    def _auth_headers(self, api_key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {api_key}"}

    # -- requests ----------------------------------------------------------
    async def request_json(
        self,
        client: httpx.AsyncClient,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = await client.request(method, path, json=json_body)
        except _TRANSPORT_ERRORS as exc:
            raise map_transport_error(self.name, exc) from exc
        if response.status_code >= 400:
            raise map_http_error(self.name, response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(self.name, "non-JSON response body", retryable=False) from exc
        if not isinstance(payload, dict):
            raise ProviderError(self.name, "unexpected response shape", retryable=False)
        return payload

    async def request_list(self, client: httpx.AsyncClient, method: str, path: str) -> list[Any]:
        """GET accepting either ``{"data": [...]}`` or a bare ``[...]``."""
        try:
            response = await client.request(method, path)
        except _TRANSPORT_ERRORS as exc:
            raise map_transport_error(self.name, exc) from exc
        if response.status_code >= 400:
            raise map_http_error(self.name, response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(self.name, "non-JSON response body", retryable=False) from exc
        if isinstance(payload, dict):
            data = payload.get("data")
            if data is None:
                # Common list variants; entries are still never invented.
                for alt in ("models", "objects", "items", "results"):
                    if isinstance(payload.get(alt), list):
                        return payload[alt]
                return []
            if not isinstance(data, list):
                raise ProviderError(self.name, "unexpected response shape", retryable=False)
            return data
        if isinstance(payload, list):
            return payload
        raise ProviderError(self.name, "unexpected response shape", retryable=False)


__all__ = [
    "BaseProviderClient",
    "join_url",
    "map_http_error",
    "map_transport_error",
    "normalize_base_url",
]