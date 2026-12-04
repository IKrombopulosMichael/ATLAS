"""Shared pytest fixtures for the ATLAS test suite."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import pytest_asyncio

_REPO_ROOT = Path(__file__).resolve().parent
_BACKEND = _REPO_ROOT / "backend"
for path in (str(_BACKEND), str(_REPO_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture()
def tmp_db_path(tmp_path: Path) -> Path:
    return tmp_path / "test_atlas.db"