"""Anthropic provider adapter.

Speaks the Messages API (``POST /v1/messages``) which differs from the OpenAI
dialect in ways that cannot be papered over by renaming fields:

* the credential is an ``x-api-key`` header (no ``Authorization: Bearer``) and
  an ``anthropic-version`` header is mandatory;
* ``system`` is a top-level string, not a message;
* assistant tool calls are ``tool_use`` content *blocks*, and ``role: tool``
  results become ``tool_result`` blocks inside a **user** message;
* streaming is named SSE events (``content_block_start/delta/stop``,
  ``message_delta``, ``message_stop``) rather than OpenAI's choices[] deltas,
  and streamed tool arguments arrive as ``input_json_delta`` fragments.

``max_tokens`` is required by this API, so a request without one gets 1024.
"""
from __future__ import annotations

import json
import time
from typing import Any, AsyncIterator

import httpx

from atlas.contracts import (
    ChatMessage,
    CompletionChunk,
    CompletionRequest,
    CompletionResult,
    ModelInfo,
    ProviderError,
    ProviderKind,
    ProviderStatus,
    ToolCall,
    Usage,
)
from atlas.core.config import Settings
from atlas.providers.base import (
    BaseProviderClient,
    join_url,
    map_http_error,
    map_transport_error,
    normalize_base_url,
)

API_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 1024

_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "pause_turn": "stop",
    "refusal": "stop",
}
# Anthropic error types whose retry semantics differ from the HTTP status code.
_RETRYABLE_ERROR_TYPES = frozenset({"overloaded_error", "rate_limit_error", "api_error"})
_NON_RETRYABLE_ERROR_TYPES = frozenset(
    {"invalid_request_error", "authentication_error", "permission_error",
     "not_found_error", "request_too_large"}
)
_TOOL_HINTS = ("claude", "haiku", "sonnet", "opus")
_VISION_HINTS = ("claude-3", "claude-4", "claude-opus-4", "claude-sonnet-4", "vision")


class AnthropicProvider(BaseProviderClient):
    """Adapter for the Anthropic Messages API."""

    kind = ProviderKind.ANTHROPIC

    def __init__(
        self,
        name: str = "anthropic",
        base_url: str | None = None,
        api_key: str | None = None,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        default_base_url: str = "https://api.anthropic.com",
    ) -> None:
        super().__init__(name, normalize_base_url(base_url, default_base_url), api_key)
        self.settings = settings or Settings()
        self._transport = transport
        self._models: dict[str, ModelInfo] = {}

    # -- auth plumbing -----------------------------------------------------
    def _auth_headers(self, api_key: str) -> dict[str, str]:
        # Anthropic uses x-api-key; the key value stays in this dict only.
        return {"x-api-key": api_key, "anthropic-version": API_VERSION}

    def _client(self) -> httpx.AsyncClient:
        return self.new_client(
            transport=self._transport,
            extra_headers={"anthropic-version": API_VERSION},
        )

    def _messages_path(self) -> str:
        base = self._base_url
        if base.endswith("/v1"):
            return join_url(base, "messages")
        return join_url(base, "v1/messages")

    def _models_path(self) -> str:
        base = self._base_url
        if base.endswith("/v1"):
            return join_url(base, "models")
        return join_url(base, "v1/models")

    # -- discovery ---------------------------------------------------------
    async def discover_models(self) -> list[ModelInfo]:
        client = self._client()
        try:
            entries = await self.request_list(client, "GET", self._models_path())
        finally:
            await client.aclose()
        models: list[ModelInfo] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_id = entry.get("id")
            if not isinstance(raw_id, str) or not raw_id:
                continue
            info = ModelInfo(
                id=f"{self.name}/{raw_id}",
                provider=self.name,
                display_name=str(entry.get("display_name") or raw_id),
                context_length=None,   # not reported by /v1/models; never guessed
                modalities=["text"] if not _vision_hint(raw_id) else ["text", "image"],
                supports_tools=True,   # every current Anthropic model does tools
                supports_vision=_vision_hint(raw_id),
                supports_reasoning=False,
                extra={"heuristic_capabilities": True, "heuristics": True},
            )
            self._models[raw_id] = info
            models.append(info)
        return models

    # -- capabilities ------------------------------------------------------
    def supports(self, capability: str, model: str | None = None) -> bool:
        """From discovery metadata when available, else id/name heuristics."""
        if model:
            bare = model.partition("/")[2] if "/" in model else model
            info = self._models.get(bare)
            if info is not None:
                return self._flag(info, capability)
        if self._models:
            return any(self._flag(info, capability) for info in self._models.values())
        if capability == "tools":
            return True          # all Anthropic chat models support tools
        if capability == "vision":
            return _vision_hint("")
        if capability == "reasoning":
            return False         # Anthropic exposes no reasoning flag
        return False

    @staticmethod
    def _flag(info: ModelInfo, capability: str) -> bool:
        return {
            "tools": info.supports_tools,
            "vision": info.supports_vision,
            "reasoning": info.supports_reasoning,
        }.get(capability, False)

    # -- health ------------------------------------------------------------
    async def health_check(self, model_id: str | None = None) -> ProviderStatus:
        """Minimal probe: the models list, else a 1-token completion."""
        started = time.perf_counter()
        try:
            models = await self.discover_models()
        except ProviderError as exc:
            candidates = [model_id] if model_id else sorted(self._models)
            for candidate in candidates:
                bare = candidate.partition("/")[2] if "/" in candidate else candidate
                probe = CompletionRequest(
                    messages=[ChatMessage(role="user", content="ping")],
                    model=f"{self.name}/{bare}",
                    provider=self.name,
                    max_tokens=1,
                    temperature=0.0,
                )
                try:
                    await self.complete(probe)
                except ProviderError:
                    continue
                latency = (time.perf_counter() - started) * 1000.0
                return ProviderStatus(
                    provider=self.name,
                    kind=self.kind,
                    status="healthy",
                    latency_ms=round(latency, 2),
                    detail="completion probe",
                )
            raise exc
        latency = (time.perf_counter() - started) * 1000.0
        return ProviderStatus(
            provider=self.name,
            kind=self.kind,
            status="healthy",
            latency_ms=round(latency, 2),
            detail=f"{len(models)} models",
        )

    # -- completion --------------------------------------------------------
    async def complete(self, req: CompletionRequest) -> CompletionResult:
        payload = self.build_payload(req, stream=False)
        started = time.perf_counter()
        client = self._client()
        try:
            body = await self.request_json(
                client, "POST", self._messages_path(), json_body=payload
            )
        finally:
            await client.aclose()
        latency_ms = (time.perf_counter() - started) * 1000.0
        return self._parse_completion(req, body, latency_ms)

    # -- message translation -----------------------------------------------
    def build_payload(self, req: CompletionRequest, stream: bool) -> dict[str, Any]:
        system_text, messages = self.translate_messages(req.messages)
        payload: dict[str, Any] = {
            "model": self._bare_model(req),
            "messages": messages,
            "max_tokens": req.max_tokens if req.max_tokens is not None else DEFAULT_MAX_TOKENS,
            "stream": stream,
        }
        if system_text:
            payload["system"] = system_text
        if req.tools:
            payload["tools"] = self.translate_tools(req.tools)
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        return payload

    @staticmethod
    def _bare_model(req: CompletionRequest) -> str:
        model = req.model or ""
        return model.partition("/")[2] if "/" in model else model

    def translate_messages(
        self, messages: list[ChatMessage]
    ) -> tuple[str, list[dict[str, Any]]]:
        """ATLAS ChatMessage list -> (system text, Anthropic messages)."""
        system_parts: list[str] = []
        out: list[dict[str, Any]] = []
        pending_tool_results: list[dict[str, Any]] = []

        def flush_tools() -> None:
            if pending_tool_results:
                out.append({"role": "user", "content": pending_tool_results.copy()})
                pending_tool_results.clear()

        for message in messages:
            role = getattr(message, "role", "user")
            if role == "system":
                text = self._as_text(getattr(message, "content", ""))
                if text:
                    system_parts.append(text)
                continue
            if role == "tool":
                tool_call_id = getattr(message, "tool_call_id", None) or ""
                pending_tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_call_id,
                        "content": self._as_text(getattr(message, "content", "")),
                    }
                )
                continue
            # Any non-tool role closes the tool_result batch.
            flush_tools()
            if role == "assistant":
                blocks = self._assistant_blocks(message)
                if blocks:
                    out.append({"role": "assistant", "content": blocks})
                continue
            # user
            content = getattr(message, "content", "")
            if isinstance(content, list):
                blocks = [self._translate_part(part) for part in content]
                blocks = [b for b in blocks if b is not None]
            else:
                blocks = [{"type": "text", "text": self._as_text(content)}]
            if blocks:
                out.append({"role": "user", "content": blocks})
        flush_tools()
        if not out:
            # Anthropic rejects an empty message list; keep an explicit user turn.
            out.append({"role": "user", "content": [{"type": "text", "text": ""}]})
        return "\n\n".join(system_parts), out

    def _assistant_blocks(self, message: ChatMessage) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        text = self._as_text(getattr(message, "content", ""))
        if text:
            blocks.append({"type": "text", "text": text})
        for call in getattr(message, "tool_calls", None) or []:
            if not isinstance(call, dict):
                continue
            blocks.append(
                {
                    "type": "tool_use",
                    "id": str(call.get("id", "")),
                    "name": str(call.get("name", "")),
                    "input": call.get("arguments") or {},
                }
            )
        return blocks

    @staticmethod
    def _translate_part(part: Any) -> dict[str, Any] | None:
        """OAI content part -> Anthropic block (unknown types are dropped)."""
        if isinstance(part, str):
            return {"type": "text", "text": part}
        if not isinstance(part, dict):
            return None
        kind = part.get("type")
        if kind == "text":
            return {"type": "text", "text": str(part.get("text", ""))}
        if kind == "image_url":
            image = part.get("image_url") or {}
            url = image.get("url") if isinstance(image, dict) else None
            if not url:
                return None
            if isinstance(url, str) and url.startswith("data:"):
                # data URL -> base64 source block
                header, _, data = url.partition(",")
                media_type = "image/png"
                if ";" in header:
                    media_type = header[len("data:"):].split(";", 1)[0] or media_type
                return {
                    "type": "image",
                    "source": {"type": "base64", "media_type": media_type, "data": data},
                }
            return {"type": "image", "source": {"type": "url", "url": str(url)}}
        return None

    @staticmethod
    def translate_tools(tools: list[dict]) -> list[dict[str, Any]]:
        """OAI tool schemas -> Anthropic {name, description, input_schema}."""
        out: list[dict[str, Any]] = []
        for tool in tools or []:
            if not isinstance(tool, dict):
                continue
            if "input_schema" in tool or (
                "name" in tool and "function" not in tool
            ):
                out.append(
                    {
                        "name": str(tool.get("name", "")),
                        "description": str(tool.get("description", "")),
                        "input_schema": tool.get("input_schema")
                        or tool.get("parameters")
                        or {"type": "object", "properties": {}},
                    }
                )
                continue
            function = tool.get("function") or {}
            out.append(
                {
                    "name": str(function.get("name", "")),
                    "description": str(function.get("description", "")),
                    "input_schema": function.get("parameters")
                    or {"type": "object", "properties": {}},
                }
            )
        return [t for t in out if t["name"]]

    @staticmethod
    def _as_text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, str):
                    parts.append(part)
                elif isinstance(part, dict) and part.get("type") == "text":
                    parts.append(str(part.get("text", "")))
            return "".join(parts)
        return ""

    # -- response parsing --------------------------------------------------
    def _parse_completion(
        self, req: CompletionRequest, body: dict[str, Any], latency_ms: float
    ) -> CompletionResult:
        content_blocks = body.get("content")
        if not isinstance(content_blocks, list):
            raise ProviderError(self.name, "response missing content[]", retryable=False)
        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in content_blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text_parts.append(str(block.get("text", "")))
            elif block.get("type") == "tool_use":
                arguments = block.get("input")
                if not isinstance(arguments, dict):
                    arguments = {}
                tool_calls.append(
                    ToolCall(
                        id=str(block.get("id", "")),
                        name=str(block.get("name", "")),
                        arguments=arguments,
                    )
                )
        usage_raw = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        stop_reason = body.get("stop_reason")
        finish_reason = _STOP_REASON_MAP.get(str(stop_reason or ""))
        if finish_reason is None:
            finish_reason = "tool_calls" if tool_calls else "stop"
        return CompletionResult(
            content="".join(text_parts),
            tool_calls=tool_calls,
            reasoning="",          # extended thinking arrives as thinking blocks
            usage=Usage(
                input_tokens=int(usage_raw.get("input_tokens") or 0),
                output_tokens=int(usage_raw.get("output_tokens") or 0),
            ),
            model=req.model,
            provider=req.provider or self.name,
            latency_ms=round(latency_ms, 2),
            finish_reason=finish_reason,
        )

    # -- streaming ---------------------------------------------------------
    async def stream(self, req: CompletionRequest) -> AsyncIterator[CompletionChunk]:
        payload = self.build_payload(req, stream=True)
        client = self._client()
        try:
            response = await client.send(
                client.build_request("POST", self._messages_path(), json=payload), stream=True
            )
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
                httpx.ProxyError, httpx.InvalidURL) as exc:
            await client.aclose()
            raise map_transport_error(self.name, exc) from exc
        if response.status_code >= 400:
            await response.aclose()
            await client.aclose()
            raise map_http_error(self.name, response)
        try:
            async for chunk in self._iter_sse(req, response):
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    async def _iter_sse(
        self, req: CompletionRequest, response: httpx.Response
    ) -> AsyncIterator[CompletionChunk]:
        """Consume Anthropic's event/data SSE pairs."""
        current: dict[str, Any] | None = None   # in-flight content block
        block_text: list[str] = []
        block_json: list[str] = []
        stop_reason = "end_turn"
        usage_seen = False

        async def emit_block() -> AsyncIterator[CompletionChunk]:
            """Emit a block at its stop boundary.

            Text blocks are already streamed as ``text_delta`` chunks, so only
            ``tool_use`` blocks are re-emitted here — with the accumulated
            ``input_json_delta`` fragments finally assembled into an object.
            """
            if current is None:
                return
            if current.get("type") != "tool_use":
                return
            buffer = "".join(block_json)
            arguments: dict[str, Any] = {}
            if buffer.strip():
                try:
                    parsed = json.loads(buffer)
                except ValueError as exc:
                    raise ProviderError(
                        self.name, "malformed tool_use input JSON", retryable=False
                    ) from exc
                if isinstance(parsed, dict):
                    arguments = parsed
            yield CompletionChunk(
                kind="tool_call",
                tool_call=ToolCall(
                    id=str(current.get("id", "")),
                    name=str(current.get("name", "")),
                    arguments=arguments,
                ),
                model=req.model,
                provider=self.name,
            )

        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("event:"):
                continue        # the type also lives inside the data payload
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if not data:
                continue
            try:
                event = json.loads(data)
            except ValueError as exc:
                raise ProviderError(self.name, "malformed SSE data", retryable=False) from exc
            if not isinstance(event, dict):
                raise ProviderError(self.name, "malformed SSE event", retryable=False)
            etype = event.get("type")

            if etype == "error":
                raise self._error_from_event(event.get("error"))
            if etype == "message_start":
                message = event.get("message") or {}
                usage = message.get("usage")
                if isinstance(usage, dict):
                    usage_seen = True
                    yield CompletionChunk(
                        kind="usage",
                        usage=Usage(
                            input_tokens=int(usage.get("input_tokens") or 0),
                            output_tokens=int(usage.get("output_tokens") or 0),
                        ),
                        model=req.model,
                        provider=self.name,
                    )
                continue
            if etype == "content_block_start":
                async for chunk in emit_block():
                    yield chunk
                block = event.get("content_block") or {}
                current = block if isinstance(block, dict) else None
                block_text.clear()
                block_json.clear()
                continue
            if etype == "content_block_delta":
                delta = event.get("delta") or {}
                if not isinstance(delta, dict):
                    continue
                dtype = delta.get("type")
                if dtype == "text_delta":
                    block_text.append(str(delta.get("text", "")))
                    yield CompletionChunk(
                        kind="text",
                        text=str(delta.get("text", "")),
                        model=req.model,
                        provider=self.name,
                    )
                elif dtype == "thinking_delta":
                    yield CompletionChunk(
                        kind="reasoning",
                        text=str(delta.get("thinking", "")),
                        model=req.model,
                        provider=self.name,
                    )
                elif dtype == "input_json_delta":
                    block_json.append(str(delta.get("partial_json", "")))
                continue
            if etype == "content_block_stop":
                async for chunk in emit_block():
                    yield chunk
                current = None
                block_text.clear()
                block_json.clear()
                continue
            if etype == "message_delta":
                delta = event.get("delta") or {}
                if isinstance(delta, dict) and delta.get("stop_reason"):
                    stop_reason = str(delta["stop_reason"])
                usage = event.get("usage")
                if isinstance(usage, dict):
                    usage_seen = True
                    yield CompletionChunk(
                        kind="usage",
                        usage=Usage(
                            input_tokens=int(usage.get("input_tokens") or 0),
                            output_tokens=int(usage.get("output_tokens") or 0),
                        ),
                        model=req.model,
                        provider=self.name,
                    )
                continue
            if etype == "message_stop":
                if not usage_seen:
                    yield CompletionChunk(
                        kind="usage",
                        usage=Usage(),
                        model=req.model,
                        provider=self.name,
                    )
                break

        async for chunk in emit_block():
            yield chunk
        yield CompletionChunk(
            kind="done",
            model=req.model,
            provider=self.name,
            text=_STOP_REASON_MAP.get(stop_reason, "stop"),
        )

    def _error_from_event(self, error: Any) -> ProviderError:
        message = "stream error"
        etype = ""
        if isinstance(error, dict):
            message = str(error.get("message") or "stream error")
            etype = str(error.get("type") or "")
        if etype in _RETRYABLE_ERROR_TYPES:
            return ProviderError(self.name, message, retryable=True)
        if etype in _NON_RETRYABLE_ERROR_TYPES:
            return ProviderError(self.name, message, retryable=False)
        # Unknown error type: the request was accepted then failed, so treat it
        # as transient rather than blinding fallback to other providers.
        return ProviderError(self.name, message, retryable=True)


def _vision_hint(model_id: str) -> bool:
    lowered = model_id.lower()
    return any(hint in lowered for hint in _VISION_HINTS)


__all__ = ["AnthropicProvider", "API_VERSION"]