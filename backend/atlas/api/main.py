"""ATLAS FastAPI application — the whole HTTP + WebSocket surface.

Implements docs/API_CONTRACT.md exactly. Boots every subsystem through
bootstrap() on lifespan startup; shuts down background DAG runs and the
database cleanly. Errors never echo request bodies or credentials.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from atlas import __version__
from atlas.api.bootstrap import bootstrap
from atlas.api.deps import scrub_json, scrub_secrets
from atlas.api.routes_agents import router as agents_router
from atlas.api.routes_chat import router as chat_router
from atlas.api.routes_conversations import router as conversations_router
from atlas.api.routes_health import router as health_router
from atlas.api.routes_memory import router as memory_router
from atlas.api.routes_providers import router as providers_router
from atlas.api.routes_settings import router as settings_router
from atlas.api.routes_tools import router as tools_router
from atlas.core.config import Settings, get_settings

log = logging.getLogger("atlas.api.main")

CORS_ORIGINS = [
    "http://localhost:5173",  # Vite dev server
    "http://127.0.0.1:5173",
]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app; `settings` overrides env resolution (tests)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved = settings if settings is not None else get_settings()
        state = await bootstrap(resolved)
        app.state.atlas = state
        try:
            yield
        finally:
            for task in list(state.background_tasks):
                task.cancel()
            if state.background_tasks:
                await asyncio.gather(*state.background_tasks, return_exceptions=True)
            await state.db.close()
            log.info("atlas api shutdown complete")

    app = FastAPI(title="ATLAS API", version=__version__, lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # -- security middleware: internal errors never echo request bodies ------
    @app.middleware("http")
    async def error_guard(request: Request, call_next):
        try:
            return await call_next(request)
        except StarletteHTTPException:
            raise
        except RequestValidationError:
            raise
        except Exception as exc:  # noqa: BLE001 - deliberate catch-all
            log.exception("unhandled error on %s", request.url.path)
            return JSONResponse(
                status_code=500, content={"detail": "Internal server error"}
            )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(_request: Request, exc: StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": scrub_secrets(exc.detail)},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        _request: Request, exc: RequestValidationError
    ):
        # pydantic errors can echo input values (which may hold credentials)
        return JSONResponse(
            status_code=422, content={"detail": scrub_json(exc.errors())}
        )

    for router in (
        health_router,
        conversations_router,
        chat_router,
        providers_router,
        agents_router,
        memory_router,
        tools_router,
        settings_router,
    ):
        app.include_router(router)

    return app


app = create_app()


if __name__ == "__main__":  # pragma: no cover - manual run entrypoint
    import uvicorn

    runtime = get_settings()
    uvicorn.run(app, host=runtime.host, port=runtime.port, log_level=runtime.log_level.lower())


__all__ = ["app", "create_app"]