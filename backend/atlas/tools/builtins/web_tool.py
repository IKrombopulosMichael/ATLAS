"""web.fetch — fetch a URL and extract readable text (AUTO).

No web.search: there is no reliable key-free search API, and building on a
scraped endpoint would break silently. web.fetch is deterministic and
dependency-light (httpx already ships with the stack).
"""
from __future__ import annotations

import html as html_module
import re

import httpx

from atlas.contracts import PermissionLevel, ToolContext, ToolResult, ToolSpec
from atlas.core.config import Settings

MAX_TEXT_CHARS = 50_000
DEFAULT_TIMEOUT = 20
MAX_TIMEOUT = 60

_SCRIPT_STYLE_RE = re.compile(
    r"<\s*(script|style|noscript|template)\b.*?<\s*/\s*\1\s*>", re.IGNORECASE | re.DOTALL
)
_TAG_RE = re.compile(r"<[^>]+>")
_SPACES_RE = re.compile(r"[ \t\r\f\v\xa0]+")
_LINE_EDGES_RE = re.compile(r" *\n *")
_BLANK_LINES_RE = re.compile(r"\n{2,}")


def html_to_text(raw: str) -> str:
    """Crude HTML -> text: drop script/style blocks, strip tags, unescape
    entities, collapse whitespace (&nbsp; included) while keeping paragraph
    breaks."""
    text = _SCRIPT_STYLE_RE.sub(" ", raw)
    text = _TAG_RE.sub(" ", text)
    text = html_module.unescape(text)
    text = _SPACES_RE.sub(" ", text)
    text = _LINE_EDGES_RE.sub("\n", text)
    text = _BLANK_LINES_RE.sub("\n\n", text)
    return text.strip()


class WebFetchTool:
    """GET a URL and return {url, status, text} (AUTO)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="web.fetch",
            description=(
                "Fetch an http(s) URL (redirects followed) and return readable "
                "text with script/style stripped. 50 KB text cap. No web "
                "search exists: no reliable key-free search API."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Absolute http:// or https:// URL.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": f"Timeout in seconds, 1-{MAX_TIMEOUT}. Default {DEFAULT_TIMEOUT}.",
                        "default": DEFAULT_TIMEOUT,
                    },
                },
                "required": ["url"],
                "additionalProperties": False,
            },
            permission=PermissionLevel.AUTO,
            timeout_seconds=60,
        )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        url = arguments.get("url")
        if not isinstance(url, str) or not url.strip():
            return ToolResult(ok=False, error="url must be a non-empty string")
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            return ToolResult(ok=False, error=f"only http(s) URLs are supported: {url}")

        timeout = arguments.get("timeout", DEFAULT_TIMEOUT)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            timeout = DEFAULT_TIMEOUT
        timeout = min(timeout, MAX_TIMEOUT)

        try:
            async with httpx.AsyncClient(
                follow_redirects=True, timeout=timeout
            ) as client:
                response = await client.get(url)
        except httpx.HTTPError as exc:
            return ToolResult(ok=False, error=f"fetch failed for {url}: {exc}")
        except Exception as exc:  # never let a tool take the registry down
            return ToolResult(ok=False, error=f"fetch failed for {url}: {exc}")

        text = html_to_text(response.text)
        truncated = len(text) > MAX_TEXT_CHARS
        if truncated:
            text = text[:MAX_TEXT_CHARS]
        return ToolResult(
            ok=True,
            output={
                "url": str(response.url),
                "status": response.status_code,
                "text": text,
                "truncated": truncated,
            },
        )


def build_tool(settings: Settings) -> WebFetchTool:
    return WebFetchTool(settings)