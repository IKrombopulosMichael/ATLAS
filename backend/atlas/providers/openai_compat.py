"""OpenAI-compatible provider adapter.

Covers NVIDIA NIM, OpenRouter, Ollama and any other endpoint speaking the
`/chat/completions` dialect. Two dialects of the wire format are handled:

* ``POST {base_url}/chat/completions`` (JSON in, JSON out);
* the same path with ``"stream": true`` returning SSE lines consumed with
  ``httpx``'s ``aiter_lines()``, where tool calls arrive as *deltas* keyed by
  ``index``: ``id``/``name`` show up once, ``arguments`` arrives as string
  fragments that must be concatenated before ``json.loads``.

Discovery is ``GET {base_url}/models`` and both response shapes are accepted:
``{"data": [...]}`` and a bare ``[...]``. Fields that are missing are left at
their defaults (``context_length=None``) — nothing is ever invented.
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
from atlas.core.logging import get_logger
from atlas.providers.base import (
    BaseProviderClient,
    join_url,
    map_http_error,
    map_transport_error,
    normalize_base_url,
)

log = get_logger("providers.openai_compat")

# -- capability heuristics --------------------------------------------------
# Discovery metadata is authoritative. When an endpoint gives us no capability
# flags we fall back to these id/name hints. HEURISTIC ONLY: it lets routing
# ask a provider "can you do tools" without a round trip, and it is documented
# in ModelInfo.extra["heuristic_capabilities"] so a consumer can tell inferred
# from reported facts.
_TOOL_HINTS = (
    "gpt", "qwen", "llama", "deepseek", "glm", "kimi", "step", "mistral",
    "mixtral", "gemma", "phi", "command", "grok", "nemotron", "yi", "ernie",
    "chat", "instruct",
)
_VISION_HINTS = ("vl", "vision", "-v-", "image", "multimodal")
_REASONING_HINTS = ("r1", "reason", "thinking", "qwq", "o1", "o3", "o4", "magistral")
# Model-family patterns marking a NON-conversational model (guard/guardrail,
# embedding, rerank, moderation, ASR/TTS, detectors). Routing refuses these for
# conversational tasks. Family-level patterns only, never model names.
_NON_CHAT_PATTERNS = (
    "guard", "topic-control", "safety", "moderation", "embed", "rerank",
    "classifier", "detector", "tts", "asr", "transcribe", "speech", "ocr",
    "parakeet", "canary", "whisper", "xtts", "fastpitch", "megatron",
    "nvclip", "cosmos", "sdxl", "diffusion", "segformer",
)
_CONTEXT_FIELDS = (
    "context_length", "max_context_length", "context_window", "ctx_length",
    "max_context_tokens", "context_length_tokens",
)
_SENSITIVE_KEY_PARTS = ("key", "token", "secret", "auth", "password", "credential", "cookie")


def _hint(haystack: str, hints: tuple[str, ...]) -> bool:
    lowered = haystack.lower()
    return any(h in lowered for h in hints)


class OpenAICompatibleProvider(BaseProviderClient):
    """Adapter for any OpenAI-dialect ``/chat/completions`` endpoint."""

    kind = ProviderKind.OPENAI_COMPATIBLE
    CHAT_PATH = "chat/completions"
    MODELS_PATH = "models"

    def __init__(
        self,
        name: str,
        base_url: str | None = None,
        api_key: str | None = None,
        settings: Settings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        default_base_url: str = "https://api.openai.com/v1",
        timeout: float | None = None,
    ) -> None:
        super().__init__(name, normalize_base_url(base_url, default_base_url), api_key)
        self.settings = settings or Settings()
        self._transport = transport
        self._timeout = timeout
        self._models: dict[str, ModelInfo] = {}   # vendor model id -> ModelInfo
        # internal id ("<provider>/<vendor id>") -> exact wire model name
        self._wire_models: dict[str, str] = {}
        self._discovered = False
        # Features an endpoint rejected at runtime (bare model id -> features).
        # Learned in-memory, drained by the registry into the models table.
        self._downgrades: dict[str, set[str]] = {}

    # -- helpers -----------------------------------------------------------
    def _client(self, extra_headers: dict[str, str] | None = None) -> httpx.AsyncClient:
        return self.new_client(transport=self._transport, extra_headers=extra_headers)

    def _known_model_ids(self) -> list[str]:
        return sorted(self._models)

    def _payload_model(self, req: CompletionRequest) -> str:
        """The exact wire model name. Vendors' /models lists sometimes prefix
        their own name ("nvidia/llama-..." from provider "nvidia"); the mapping
        recorded at discovery is authoritative, with a strip-prefix fallback."""
        model = req.model or ""
        wire = self._wire_models.get(model)
        if wire:
            return wire
        if model.startswith(f"{self.name}/"):
            return model[len(self.name) + 1 :]
        return model

    # -- lifecycle ---------------------------------------------------------
    async def discover_models(self) -> list[ModelInfo]:
        client = self._client()
        try:
            entries = await self.request_list(client, "GET", self.MODELS_PATH)
        finally:
            await client.aclose()
        models: list[ModelInfo] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("id") or entry.get("name") or entry.get("model")
            if not isinstance(model_id, str) or not model_id:
                continue
            info = self._model_info_from_entry(model_id, entry)
            self._models[info.id] = info
            # wire name recorded per internal id (see _payload_model)
            self._wire_models[info.id] = model_id
            models.append(info)
        self._discovered = True
        return models

    def _model_info_from_entry(self, model_id: str, entry: dict[str, Any]) -> ModelInfo:
        display = entry.get("display_name") or entry.get("title") or entry.get("name") or model_id
        context = None
        for field in _CONTEXT_FIELDS:
            value = entry.get(field)
            if isinstance(value, bool):
                continue
            if isinstance(value, int) and value > 0:
                context = value
                break
            if isinstance(value, str) and value.isdigit() and int(value) > 0:
                context = int(value)
                break
        modalities = self._modalities(entry)
        # Explicit capability flags win; otherwise fall back to id/name hints.
        # Both the plain and the `supports_*` spellings are accepted because
        # vendors disagree on which one they emit.
        explicit_tools = self._explicit_cap(
            entry, "tools", "supports_tools", "tool_use", "function_calling"
        )
        explicit_vision = self._explicit_cap(
            entry, "vision", "supports_vision", "image_input", "multimodal"
        )
        explicit_reasoning = self._explicit_cap(
            entry, "reasoning", "supports_reasoning", "reasoning_effort", "thinking"
        )
        hints = f"{model_id} {display}"
        tools = explicit_tools if explicit_tools is not None else _hint(hints, _TOOL_HINTS)
        vision = explicit_vision if explicit_vision is not None else _hint(hints, _VISION_HINTS)
        reasoning = (
            explicit_reasoning if explicit_reasoning is not None else _hint(hints, _REASONING_HINTS)
        )
        inferred = (
            explicit_tools is None or explicit_vision is None or explicit_reasoning is None
        )
        # Vendors sometimes list their own name in the id ("nvidia/llama-..."
        # from provider "nvidia") — double-prefixing would corrupt the internal
        # id and the wire mapping. Keep the id as-is when already prefixed.
        internal_id = (
            model_id if model_id.startswith(f"{self.name}/") else f"{self.name}/{model_id}"
        )
        non_chat = _hint(f"{model_id} {display}", _NON_CHAT_PATTERNS)
        return ModelInfo(
            id=internal_id,
            provider=self.name,
            display_name=str(display),
            context_length=context,
            modalities=modalities,
            supports_tools=bool(tools),
            supports_vision=bool(vision),
            supports_reasoning=bool(reasoning),
            extra={
                "heuristic_capabilities": bool(inferred),
                "heuristics": bool(inferred),
                "chat_capable": not non_chat,
                "chat_capable_inferred": True,
            },
        )

    @staticmethod
    def _modalities(entry: dict[str, Any]) -> list[str]:
        for field in ("modalities", "input_modalities", "supported_modalities"):
            value = entry.get(field)
            if isinstance(value, list) and value:
                cleaned = [str(v) for v in value if isinstance(v, (str, int))]
                if cleaned:
                    return cleaned
        if isinstance(entry.get("architecture"), dict):
            arch_modalities = entry["architecture"].get("input_modalities")
            if isinstance(arch_modalities, list) and arch_modalities:
                return [str(v) for v in arch_modalities if isinstance(v, (str, int))]
        return ["text"]

    @staticmethod
    def _explicit_cap(entry: dict[str, Any], *names: str) -> bool | None:
        """Read a capability flag from the top level or a nested capabilities dict."""
        for name in names:
            if name in entry:
                value = entry[name]
                if isinstance(value, bool):
                    return value
                if isinstance(value, str) and value.lower() in ("true", "false", "yes", "no"):
                    return value.lower() in ("true", "yes")
        for container in ("capabilities", "features", "supported_features", "metadata"):
            nested = entry.get(container)
            if isinstance(nested, dict):
                for name in names:
                    if name in nested and isinstance(nested[name], bool):
                        return nested[name]
        return None

    # -- capabilities ------------------------------------------------------
    def supports(self, capability: str, model: str | None = None) -> bool:
        """Report a capability from discovery metadata; hints only as fallback.

        Resolution order: exact model (if discovered) -> any discovered model
        of this provider -> id/name heuristic -> False. Never optimistic.
        """
        if model:
            info = self._models.get(model)
            if info is None and "/" in model:
                info = self._models.get(model.partition("/")[2])
            if info is not None:
                return self._flag(info, capability)
        if self._models:
            return any(self._flag(info, capability) for info in self._models.values())
        if capability == "tools":
            return _hint(self.name, _TOOL_HINTS)
        if capability == "vision":
            return _hint(self.name, _VISION_HINTS)
        if capability == "reasoning":
            return _hint(self.name, _REASONING_HINTS)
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
            # A models list failure is often a 404 on this endpoint; fall back
            # to the cheapest possible completion if we know a model to ask.
            candidates = [model_id] if model_id else self._known_model_ids()
            for candidate in candidates:
                if not candidate:
                    continue
                probe = CompletionRequest(
                    messages=[ChatMessage(role="user", content="ping")],
                    model=candidate,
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
        payload = self._build_payload(req, stream=False)
        client = self._client()
        try:
            # Some endpoints reject specific parameter combinations with a 400
            # (observed: tools + tool_choice + stream_options together). One
            # optional feature at a time is removed and the request retried;
            # the rejection is recorded so routing never asks for it again.
            while True:
                started = time.perf_counter()
                try:
                    body = await self.request_json(
                        client, "POST", self.CHAT_PATH, json_body=payload
                    )
                    break
                except ProviderError as exc:
                    if exc.status != 400:
                        raise
                    reduced, dropped = self._degrade_payload(payload)
                    if reduced is None or dropped is None:
                        raise
                    log.info(
                        "%s rejected HTTP 400 for model %s; retrying without %s",
                        self.name, payload.get("model"), dropped,
                    )
                    self._record_downgrade(str(req.model or ""), dropped)
                    payload = reduced
        finally:
            await client.aclose()
        latency_ms = (time.perf_counter() - started) * 1000.0
        return self._parse_completion(req, body, latency_ms)

    def _build_payload(self, req: CompletionRequest, stream: bool) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._payload_model(req),
            "messages": [self._to_wire(m) for m in req.messages],
            "temperature": req.temperature,
            "stream": stream,
        }
        if req.max_tokens is not None:
            payload["max_tokens"] = req.max_tokens
        if req.tools:
            payload["tools"] = req.tools
            payload["tool_choice"] = "auto"
        if req.reasoning_effort:
            # OpenAI-dialect field name; providers that ignore it are unaffected.
            payload["reasoning_effort"] = req.reasoning_effort
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    @staticmethod
    def _to_wire(message: Any) -> dict[str, Any]:
        role = getattr(message, "role", "user")
        wire: dict[str, Any] = {"role": role}
        content = getattr(message, "content", "")
        wire["content"] = content if content is not None else ""
        name = getattr(message, "name", None)
        if name:
            wire["name"] = name
        tool_calls = getattr(message, "tool_calls", None)
        if tool_calls:
            wire["tool_calls"] = [
                {
                    "id": tc.get("id", ""),
                    "type": "function",
                    "function": {
                        "name": tc.get("name", ""),
                        "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False),
                    },
                }
                for tc in tool_calls
            ]
        tool_call_id = getattr(message, "tool_call_id", None)
        if tool_call_id and role == "tool":
            wire["tool_call_id"] = tool_call_id
        return wire

    def _parse_completion(
        self, req: CompletionRequest, body: dict[str, Any], latency_ms: float
    ) -> CompletionResult:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderError(self.name, "response missing choices[0]", retryable=False)
        choice = choices[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        if isinstance(content, list):
            # Some endpoints return content parts instead of a string.
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        tool_calls = [
            ToolCall(
                id=str(tc.get("id", "")),
                name=str((tc.get("function") or {}).get("name", "")),
                arguments=self._parse_arguments((tc.get("function") or {}).get("arguments")),
            )
            for tc in (message.get("tool_calls") or [])
            if isinstance(tc, dict)
        ]
        reasoning = message.get("reasoning_content") or message.get("reasoning") or ""
        usage = self._parse_usage(body.get("usage"))
        return CompletionResult(
            content=str(content),
            tool_calls=tool_calls,
            reasoning=str(reasoning),
            usage=usage,
            model=req.model,
            provider=req.provider or self.name,
            latency_ms=round(latency_ms, 2),
            finish_reason=str(choice.get("finish_reason") or "stop"),
        )

    def _parse_arguments(self, raw: Any) -> dict[str, Any]:
        if raw is None:
            return {}
        if isinstance(raw, dict):
            return raw
        if isinstance(raw, str):
            if not raw.strip():
                return {}
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                raise ProviderError(
                    self.name, "malformed tool_call arguments in response", retryable=False
                ) from exc
            if isinstance(parsed, dict):
                return parsed
            raise ProviderError(self.name, "tool_call arguments were not an object", retryable=False)
        raise ProviderError(self.name, "tool_call arguments had an unexpected type", retryable=False)

    @staticmethod
    def _parse_usage(raw: Any) -> Usage:
        if not isinstance(raw, dict):
            return Usage()
        details = raw.get("completion_tokens_details")
        reasoning_tokens = 0
        if isinstance(details, dict):
            value = details.get("reasoning_tokens")
            if isinstance(value, int):
                reasoning_tokens = value
        return Usage(
            input_tokens=int(raw.get("prompt_tokens") or 0),
            output_tokens=int(raw.get("completion_tokens") or 0),
            reasoning_tokens=reasoning_tokens,
        )

    # -- streaming ---------------------------------------------------------
    _DEGRADE_LADDER = ("stream_options", "tools", "reasoning_effort")

    def _degrade_payload(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """Remove ONE optional feature the endpoint may have rejected.

        Safest drops first: usage-in-stream stats, then tool schemas, then the
        reasoning-effort hint. Returns (None, None) when nothing is optional.
        """
        for feature in self._DEGRADE_LADDER:
            if feature == "stream_options" and "stream_options" in payload:
                reduced = dict(payload)
                del reduced["stream_options"]
                return reduced, feature
            if feature == "tools" and "tools" in payload:
                reduced = dict(payload)
                del reduced["tools"]
                reduced.pop("tool_choice", None)
                return reduced, feature
            if feature == "reasoning_effort" and "reasoning_effort" in payload:
                reduced = dict(payload)
                del reduced["reasoning_effort"]
                return reduced, feature
        return None, None

    def _record_downgrade(self, internal_model: str, feature: str) -> None:
        """Remember that this endpoint rejected a feature for this model, and
        flip the in-memory capability so supports() stops being optimistic."""
        if not internal_model:
            return
        self._downgrades.setdefault(internal_model, set()).add(feature)
        info = self._models.get(internal_model)
        if info is not None:
            if feature == "tools":
                info.supports_tools = False
            elif feature == "vision":
                info.supports_vision = False

    def drain_downgrades(self) -> dict[str, list[str]]:
        """Hand learned capability downgrades to the registry (clears them)."""
        drained = {model: sorted(features) for model, features in self._downgrades.items()}
        self._downgrades = {}
        return drained

    async def stream(self, req: CompletionRequest) -> AsyncIterator[CompletionChunk]:
        payload = self._build_payload(req, stream=True)
        client = self._client()
        try:
            while True:
                try:
                    response = await client.send(
                        client.build_request("POST", self.CHAT_PATH, json=payload), stream=True
                    )
                except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError,
                        httpx.ProxyError, httpx.InvalidURL) as exc:
                    await client.aclose()
                    raise map_transport_error(self.name, exc) from exc
                if response.status_code >= 400:
                    status = response.status_code
                    await response.aclose()
                    if status == 400:
                        reduced, dropped = self._degrade_payload(payload)
                        if reduced is not None and dropped is not None:
                            log.info(
                                "%s rejected HTTP 400 for model %s; retrying without %s",
                                self.name, payload.get("model"), dropped,
                            )
                            self._record_downgrade(str(req.model or ""), dropped)
                            payload = reduced
                            continue
                    await client.aclose()
                    raise map_http_error(self.name, response)
                break
        except ProviderError:
            await client.aclose()
            raise
        try:
            async for chunk in self._iter_sse(req, response):
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()

    async def _iter_sse(
        self, req: CompletionRequest, response: httpx.Response
    ) -> AsyncIterator[CompletionChunk]:
        # Tool-call deltas arrive keyed by index; id/name once, arguments in
        # fragments that only form valid JSON once concatenated.
        pending: dict[int, dict[str, Any]] = {}
        finish_reason = "stop"
        async for raw_line in response.aiter_lines():
            line = raw_line.strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if not data:
                continue
            if data == "[DONE]":
                break
            try:
                event = json.loads(data)
            except ValueError as exc:
                raise ProviderError(
                    self.name, "malformed SSE data", retryable=False
                ) from exc
            if not isinstance(event, dict):
                raise ProviderError(self.name, "malformed SSE event", retryable=False)
            error = event.get("error")
            if error:
                raise self._stream_error(error)
            usage = self._parse_usage(event.get("usage"))
            if event.get("usage") is not None:
                yield CompletionChunk(
                    kind="usage",
                    usage=usage,
                    model=req.model,
                    provider=self.name,
                )
            choices = event.get("choices") or []
            for choice in choices:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta") or {}
                if not isinstance(delta, dict):
                    continue
                text = delta.get("content")
                if isinstance(text, list):
                    text = "".join(
                        part.get("text", "") for part in text if isinstance(part, dict)
                    )
                if text:
                    yield CompletionChunk(
                        kind="text",
                        text=str(text),
                        model=req.model,
                        provider=self.name,
                    )
                reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                if reasoning:
                    yield CompletionChunk(
                        kind="reasoning",
                        text=str(reasoning),
                        model=req.model,
                        provider=self.name,
                    )
                for call in delta.get("tool_calls") or []:
                    if not isinstance(call, dict):
                        continue
                    index = call.get("index")
                    if not isinstance(index, int):
                        index = len(pending)
                    slot = pending.setdefault(index, {"id": "", "name": "", "arguments": ""})
                    if call.get("id"):
                        slot["id"] = str(call["id"])
                    function = call.get("function") or {}
                    if isinstance(function, dict):
                        if function.get("name"):
                            slot["name"] = str(function["name"])
                        fragment = function.get("arguments")
                        if isinstance(fragment, str):
                            slot["arguments"] += fragment
                        elif isinstance(fragment, dict):
                            slot["arguments"] += json.dumps(
                                fragment, ensure_ascii=False
                            )
                    arguments = self._partial_arguments(slot["arguments"])
                    yield CompletionChunk(
                        kind="tool_call",
                        tool_call=ToolCall(
                            id=slot["id"], name=slot["name"], arguments=arguments
                        ),
                        model=req.model,
                        provider=self.name,
                    )
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
        for chunk in self._flush_tool_calls(pending, req):
            yield chunk
        yield CompletionChunk(
            kind="done",
            model=req.model,
            provider=self.name,
            text=finish_reason,
        )

    @staticmethod
    def _partial_arguments(buffer: str) -> dict[str, Any]:
        """Best-effort parse of an in-flight arguments buffer (may be empty)."""
        if not buffer.strip():
            return {}
        try:
            parsed = json.loads(buffer)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _flush_tool_calls(
        self, pending: dict[int, dict[str, Any]], req: CompletionRequest
    ) -> list[CompletionChunk]:
        chunks: list[CompletionChunk] = []
        for index in sorted(pending):
            slot = pending[index]
            buffer = slot.get("arguments", "")
            try:
                arguments = self._parse_arguments(buffer)
            except ProviderError as exc:
                raise ProviderError(
                    self.name, f"malformed tool_call arguments (index {index})", retryable=False
                ) from exc
            chunks.append(
                CompletionChunk(
                    kind="tool_call",
                    tool_call=ToolCall(
                        id=slot.get("id", ""), name=slot.get("name", ""), arguments=arguments
                    ),
                    model=req.model,
                    provider=self.name,
                )
            )
        return chunks

    def _stream_error(self, error: Any) -> ProviderError:
        """Map an in-stream ``{"error": ...}`` payload."""
        message = "stream error"
        status: int | None = None
        if isinstance(error, dict):
            message = str(error.get("message") or "stream error")
            code = error.get("code")
            if isinstance(code, bool):
                code = None
            if isinstance(code, int):
                status = code
            elif isinstance(code, str) and code.isdigit():
                status = int(code)
            nested = error.get("status")
            if status is None and isinstance(nested, int):
                status = nested
        if status is not None:
            retryable = status in (408, 409, 425, 429) or status >= 500
            if status in (400, 401, 403, 404, 422):
                retryable = False
            return ProviderError(self.name, f"HTTP {status}", retryable=retryable)
        # Unrecognisable failure after the request was accepted: assume transient.
        return ProviderError(self.name, message, retryable=True)


__all__ = ["OpenAICompatibleProvider"]