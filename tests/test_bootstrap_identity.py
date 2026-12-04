"""Bootstrap wiring: identity memory is planted on first boot."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

PROVIDER_KEY_VARS = (
    "OPENROUTER_API_KEY", "OPENAI_API_KEY", "NOUS_API_KEY", "ANTHROPIC_API_KEY",
    "NVIDIA_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY",
    "XAI_API_KEY", "GLM_API_KEY", "ZAI_API_KEY", "KIMI_API_KEY", "MINIMAX_API_KEY",
    "HF_TOKEN", "ATLAS_OLLAMA_ENABLED", "OLLAMA_HOST", "ATLAS_ANTHROPIC_ENABLED",
)


@pytest.fixture()
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in PROVIDER_KEY_VARS:
        monkeypatch.delenv(name, raising=False)


async def test_bootstrap_seeds_identity_memory(tmp_path: Path, clean_env: None) -> None:
    from atlas.api.bootstrap import ATLAS_IDENTITY_TEXT, bootstrap
    from atlas.core.config import Settings

    settings = Settings(data_dir=tmp_path / "data")
    state = await bootstrap(settings)

    identity = await state.memory.identity_memory()
    assert identity is not None, "identity memory must exist after bootstrap"
    assert identity.content == ATLAS_IDENTITY_TEXT
    assert "independent" in identity.content.lower()

    block = await state.memory.context_for("what is ATLAS?")
    assert "ATLAS memory context" in block
    assert "independent personal AI environment" in block

    await state.db.close()


async def test_bootstrap_identity_is_not_duplicated_on_reboot(tmp_path: Path, clean_env: None) -> None:
    from atlas.api.bootstrap import bootstrap
    from atlas.core.config import Settings

    settings = Settings(data_dir=tmp_path / "data")
    state = await bootstrap(settings)
    await state.db.close()

    state2 = await bootstrap(settings)
    identities = await state2.db.fetch_all(
        "SELECT * FROM memories WHERE deleted = 0 AND category = 'project'"
    )
    current = [r for r in identities if r["superseded_by"] is None]
    assert len(current) == 1
    await state2.db.close()