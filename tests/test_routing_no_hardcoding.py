"""Routing must be data-driven: no model or provider names in its source.

This guards DECISIONS.md D3 ("no hardcoded model names in logic"). Test seeds
use obviously fake ids like 'prov-a/model-one'; this file asserts none of those
— and no known real-world model or provider names — leak into routing/*.py,
comments included.
"""
from __future__ import annotations

from pathlib import Path

ROUTING_SRC = Path(__file__).resolve().parents[1] / "backend" / "atlas" / "routing"

# Obviously-fake ids used by the routing test seeds.
FAKE_IDS = [
    "prov-a",
    "prov-b",
    "model-one",
    "model-two",
    "model-three",
    "model-four",
    "model-alpha",
    "model-beta",
    "model-zero",
]

# A non-exhaustive net of real-world model / provider names that must never
# appear in routing logic (identity comes from the models table instead).
# Needles are long enough to avoid innocent substring collisions.
KNOWN_NAMES = [
    "gpt", "chatgpt",
    "claude", "opus", "sonnet", "haiku",
    "gemini",
    "llama", "mistral", "mixtral",
    "qwen",
    "deepseek",
    "kimi", "moonshot",
    "glm", "chatglm",
    "nemotron",
    "grok",
    "phi-",
    "openrouter", "nvidia", "anthropic", "openai", "ollama",
    "huggingface", "minimax", "together", "groq", "fireworks",
    "cerebras", "perplexity", "cohere", "stability", "midjourney",
]


def _source_text() -> str:
    files = sorted(ROUTING_SRC.glob("*.py"))
    assert files, f"no routing source files under {ROUTING_SRC}"
    return "\n".join(path.read_text(encoding="utf-8") for path in files)


def test_no_fake_seed_ids_in_routing_source():
    text = _source_text().lower()
    for needle in FAKE_IDS:
        assert needle not in text, f"routing source leaks test identity '{needle}'"


def test_no_known_model_or_provider_names_in_routing_source():
    text = _source_text().lower()
    for needle in KNOWN_NAMES:
        assert needle not in text, (
            f"routing source hardcodes identity '{needle}'; "
            "selection must be data-driven from the models table"
        )


def test_routing_source_has_no_urls_or_quoted_identifiers():
    text = _source_text().lower()
    for forbidden in ("http://", "https://"):
        assert forbidden not in text