"""FastAPI dependencies + small security helpers for the ATLAS API.

Nothing here ever touches key material: `scrub_secrets` is applied to every
error string that could reach a client.
"""
from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from atlas.api.bootstrap import AppState

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_\-]{6,}"), "sk-***REDACTED***"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._\-]{6,}"), r"\1 ***REDACTED***"),
    (
        re.compile(
            r"(?i)\b(api[-_]?key|apikey|token|secret|password|authorization|credential)"
            r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;}]{4,}"
        ),
        r"\1\2***REDACTED***",
    ),
    # long opaque blobs that look like keys/pems
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
     "***REDACTED PRIVATE KEY***"),
)


def scrub_secrets(text: object) -> str:
    """Best-effort redaction of credential-looking text for API responses."""
    out = str(text)
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def scrub_json(value: object) -> object:
    """Structure-preserving scrub: walks dicts/lists, scrubs every string."""
    if isinstance(value, dict):
        return {str(k): scrub_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_json(v) for v in value]
    if isinstance(value, str):
        return scrub_secrets(value)
    return value


def not_found(what: str, ident: object = None) -> HTTPException:
    detail = f"{what} not found" if ident is None else f"{what} not found: {ident}"
    return HTTPException(status_code=404, detail=detail)


def get_state(request: Request) -> AppState:
    state = getattr(request.app.state, "atlas", None)
    if state is None:  # lifespan never ran — wiring bug, fail loud and safe
        raise HTTPException(status_code=503, detail="app state unavailable")
    return state


StateDep = Annotated[AppState, Depends(get_state)]