"""web.fetch tests: HTML->text extraction and schema gating.

No network calls — live fetching is environment-dependent; the extraction
logic and the registry gating are what this suite verifies.
"""
from __future__ import annotations

import pytest

from atlas.contracts import PermissionLevel
from atlas.tools.builtins.web_tool import html_to_text


def test_html_to_text_strips_scripts_and_styles():
    raw = """
    <html><head>
      <script>evilTracking()</script>
      <style>body { color: red }</style>
    </head><body>
      <h1>Title & more</h1>
      <p>Hello&nbsp;world</p>
    </body></html>
    """
    text = html_to_text(raw)
    assert "evilTracking" not in text
    assert "color: red" not in text
    assert "Title & more" in text
    assert "Hello world" in text          # &nbsp; collapsed
    assert "<" not in text and ">" not in text


def test_html_to_text_handles_no_paragraph_markup():
    assert html_to_text("just plain words") == "just plain words"
    assert html_to_text("") == ""


def test_html_to_text_collapses_whitespace():
    text = html_to_text("<p>a</p>   <p>b</p>\n\n\n<p>c</p>")
    assert "\n\n\n" not in text
    assert text.replace("\n", " ").split() == ["a", "b", "c"]


async def test_web_fetch_requires_url(tools_registry, tools_ctx):
    result = await tools_registry.execute("web.fetch", {}, tools_ctx())
    assert result.ok is False
    assert "url" in result.error


async def test_web_fetch_rejects_non_http(tools_registry, tools_ctx):
    result = await tools_registry.execute(
        "web.fetch", {"url": "file:///etc/passwd"}, tools_ctx()
    )
    assert result.ok is False
    assert "http" in result.error


async def test_web_fetch_rejects_unexpected_args(tools_registry, tools_ctx):
    result = await tools_registry.execute(
        "web.fetch", {"url": "https://example.com", "method": "POST"}, tools_ctx()
    )
    assert result.ok is False
    assert "method" in result.error


def test_web_fetch_is_auto_tier_and_no_search_tool(tools_registry):
    tiers = {s.name: s.permission for s in tools_registry.list_tools()}
    assert tiers["web.fetch"] is PermissionLevel.AUTO
    # Deliberate: no key-free search API is reliable, so none is offered.
    assert "web.search" not in tiers