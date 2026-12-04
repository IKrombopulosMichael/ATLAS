"""Shared fixtures for the tools subsystem tests.

Everything is tmp_path-based: a real aiosqlite Database (schema applied on
connect) and a Settings whose data_dir/workspace_dir point inside the test's
temporary tree, so permission persistence and fs sandboxing are exercised
against real paths. Fixture names are prefixed `tools_` so sibling suites in
tests/ never pick them up accidentally.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from atlas.contracts import ToolContext
from atlas.core.config import Settings
from atlas.core.db import Database
from atlas.tools.registry import ToolRegistryImpl, build_default_tools


class ToolsApprover:
    """ask_approval implementation that grants (or denies) and records previews."""

    def __init__(self, grant: bool) -> None:
        self.grant = grant
        self.previews: list[tuple[str, dict]] = []

    async def __call__(self, description: str, arguments: dict) -> bool:
        self.previews.append((description, arguments))
        return self.grant


@pytest.fixture()
def tools_workspace(tmp_path: Path) -> Path:
    path = tmp_path / "workspace"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture()
def tools_settings(tmp_path: Path, tools_workspace: Path) -> Settings:
    return Settings(data_dir=tmp_path, workspace_dir=tools_workspace)


@pytest_asyncio.fixture()
async def tools_db(tools_settings: Settings):
    database = Database(tools_settings.db_path)
    await database.connect()
    yield database
    await database.close()


@pytest_asyncio.fixture()
async def tools_registry(tools_db: Database, tools_settings: Settings) -> ToolRegistryImpl:
    return build_default_tools(tools_db, tools_settings)


@pytest.fixture()
def tools_grant() -> ToolsApprover:
    return ToolsApprover(True)


@pytest.fixture()
def tools_deny() -> ToolsApprover:
    return ToolsApprover(False)


@pytest.fixture()
def tools_ctx(tools_workspace: Path):
    def _make(*, actor: str = "tester", ask_approval: Any = None,
              request_id: str = "req-test") -> ToolContext:
        return ToolContext(
            workspace_root=str(tools_workspace),
            actor=actor,
            request_id=request_id,
            ask_approval=ask_approval,
        )
    return _make