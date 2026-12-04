"""Tool registry — validation, permission tiers, audit trail, execution.

Implements the frozen ToolRegistry contract from atlas.contracts:

* JSON-schema validation of arguments (no external dependency; supports the
  subset the built-ins declare: type/required/properties/additionalProperties/
  enum/items, nested one or more levels).
* 4-tier permission enforcement (auto -> workspace -> sensitive -> denied)
  with default-deny for sensitive calls when no approval channel exists.
* An audit_log row for EVERY execution attempt — ok, error, denied, timeout —
  including validation failures and unknown tools. execute() never raises;
  an audit-write failure is logged via atlas.core.logging and swallowed.

A tool may additionally expose ``precheck(arguments) -> str | None``: a
refusal reason that must be enforced BEFORE approval (e.g. the shell tool's
destructive-command denylist). The registry calls it between validation and
the permission gate, so a denylisted call is refused even when approval is
granted.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import sqlite3
import time
import uuid
from typing import Any

from atlas.contracts import (
    PermissionLevel,
    Tool,
    ToolContext,
    ToolRegistry,
    ToolResult,
    ToolSpec,
    now_iso,
)
from atlas.core.config import Settings
from atlas.core.db import Database, from_json, to_json
from atlas.core.logging import get_logger

logger = get_logger("tools.registry")

PERMISSIONS_SETTINGS_KEY = "tools.permissions"
AUDIT_RESULT_LIMIT = 2000
AUDIT_ARGS_LIMIT = 8000
TRUNCATION_MARK = "...[truncated]"


# ---------------------------------------------------------------------------
# Minimal JSON-schema validation (jsonschema is not a dependency)
# ---------------------------------------------------------------------------

def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _check_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True  # unknown type keyword: don't invent failures


def validate_arguments(schema: Any, arguments: Any) -> list[str]:
    """Return a list of human-readable validation errors ([] == valid)."""
    if not isinstance(schema, dict) or not schema:
        return []
    if not isinstance(arguments, dict):
        return [f"arguments must be a JSON object, got {_json_type_name(arguments)}"]

    expected_type = schema.get("type")
    if expected_type and not _check_type(arguments, expected_type):
        return [f"arguments have wrong type: expected {expected_type}, "
                f"got {_json_type_name(arguments)}"]

    errors: list[str] = []
    properties = schema.get("properties") or {}
    for key in schema.get("required") or []:
        if key not in arguments:
            errors.append(f"missing required argument {key!r}")

    if schema.get("additionalProperties") is False:
        for key in arguments:
            if key not in properties:
                errors.append(f"unexpected argument {key!r}")

    for key, value in arguments.items():
        sub = properties.get(key)
        if not isinstance(sub, dict):
            continue
        sub_type = sub.get("type")
        if sub_type and not _check_type(value, sub_type):
            errors.append(f"argument {key!r} has wrong type: expected {sub_type}, "
                          f"got {_json_type_name(value)}")
            continue
        if "enum" in sub and value not in sub["enum"]:
            errors.append(f"argument {key!r} must be one of {sub['enum']!r}")
            continue
        if isinstance(value, dict) and (sub_type == "object" or "properties" in sub):
            for nested in validate_arguments(sub, value):
                errors.append(f"{key}.{nested}")
        items = sub.get("items")
        if isinstance(items, dict) and isinstance(value, list):
            item_type = items.get("type")
            for index, item in enumerate(value):
                if item_type and not _check_type(item, item_type):
                    errors.append(f"argument {key}[{index}] has wrong type: "
                                  f"expected {item_type}, got {_json_type_name(item)}")
    return errors


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class ToolRegistryImpl(ToolRegistry):
    """Validates, permission-checks, audits and executes tools."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self._tools: dict[str, Tool] = {}
        # Permission overrides persisted in settings['tools.permissions'];
        # applied to every tool as it is registered.
        self._overrides: dict[str, str] = self._load_permissions()

    # -- permission persistence ----------------------------------------------

    def _connect_settings(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.settings.db_path), timeout=10)
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _load_permissions(self) -> dict[str, str]:
        """Read persisted overrides. Synchronous on purpose: __init__ has no
        event loop, and a missing table/file simply means 'no overrides'."""
        try:
            conn = self._connect_settings()
            try:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?",
                    (PERMISSIONS_SETTINGS_KEY,),
                ).fetchone()
            finally:
                conn.close()
        except Exception:
            return {}
        if not row:
            return {}
        try:
            data = json.loads(row[0])
        except (TypeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items()}

    def _save_permissions(self) -> None:
        """Persist the override map. Never raises (log + carry on)."""
        try:
            conn = self._connect_settings()
            try:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS settings ("
                    " key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                    "updated_at = excluded.updated_at",
                    (PERMISSIONS_SETTINGS_KEY, json.dumps(self._overrides), now_iso()),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception:
            logger.exception("failed to persist %s", PERMISSIONS_SETTINGS_KEY)

    @staticmethod
    def _apply_permission(tool: Tool, level: str) -> None:
        tool.spec.permission = PermissionLevel(level)

    # -- registry management -------------------------------------------------

    def register(self, tool: Tool) -> None:
        name = tool.spec.name
        if not name:
            raise ValueError("tool spec must have a name")
        self._tools[name] = tool
        override = self._overrides.get(name)
        if override:
            self._apply_permission(tool, override)

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def list_tools(self) -> list[ToolSpec]:
        return [tool.spec for tool in self._tools.values()]

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def set_permission(self, name: str, level: PermissionLevel) -> None:
        """Change a tool's tier now AND persist the map in
        settings['tools.permissions'] (re-applied at registry construction)."""
        level = PermissionLevel(level)
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"unknown tool {name!r}")
        self._apply_permission(tool, level.value)
        self._overrides[name] = level.value
        self._save_permissions()

    # -- execution -----------------------------------------------------------

    async def execute(self, name: str, arguments: dict, ctx: ToolContext) -> ToolResult:
        started = time.perf_counter()
        ctx_args: Any = {} if arguments is None else arguments

        tool = self._tools.get(name)
        if tool is None:
            return await self._refuse(
                name, ctx_args, ctx, permission="unknown", approved=None,
                status="error", error="unknown tool", started=started,
            )

        spec = tool.spec
        permission = spec.permission

        # 1) schema validation (always audited)
        if not isinstance(ctx_args, dict):
            return await self._refuse(
                name, ctx_args, ctx, permission=permission, approved=None,
                status="error",
                error=f"arguments must be a JSON object, got {_json_type_name(ctx_args)}",
                started=started,
            )
        errors = validate_arguments(spec.input_schema, ctx_args)
        if errors:
            return await self._refuse(
                name, ctx_args, ctx, permission=permission, approved=None,
                status="error",
                error=f"invalid arguments for {name}: " + "; ".join(errors),
                started=started,
            )

        # 2) hard refusals (tool denylist) — before approval, not overridable
        precheck = getattr(tool, "precheck", None)
        if callable(precheck):
            refusal = str(precheck(ctx_args) or "")
            if refusal:
                return await self._refuse(
                    name, ctx_args, ctx, permission=permission, approved="denied",
                    status="denied", error=refusal, started=started,
                )

        # 3) permission gate
        approved = "auto"
        if permission is PermissionLevel.DENIED:
            return await self._refuse(
                name, ctx_args, ctx, permission=permission, approved="denied",
                status="denied", error=f"tool {name!r} is denied by policy",
                started=started,
            )
        if permission is PermissionLevel.SENSITIVE:
            ask = ctx.ask_approval
            if ask is None:
                # Default-deny: never silently allow background agents.
                return await self._refuse(
                    name, ctx_args, ctx, permission=permission, approved="denied",
                    status="denied",
                    error=(f"tool {name!r} is sensitive and requires approval, "
                           "but no approval channel is available"),
                    started=started,
                )
            granted = False
            failure = None
            try:
                outcome = ask(spec.description or name, ctx_args)
                if inspect.isawaitable(outcome):
                    outcome = await outcome
                granted = bool(outcome)
            except Exception as exc:  # approval channel broken -> deny
                failure = f"approval request failed: {exc}"
            if not granted:
                return await self._refuse(
                    name, ctx_args, ctx, permission=permission, approved="denied",
                    status="denied",
                    error=failure or f"approval denied for tool {name!r}",
                    started=started,
                )
            approved = "approved"

        # 4) execute with the spec's timeout
        timeout = spec.timeout_seconds if spec.timeout_seconds and spec.timeout_seconds > 0 else None
        try:
            if timeout is not None:
                result = await asyncio.wait_for(tool(ctx_args, ctx), timeout)
            else:
                result = await tool(ctx_args, ctx)
        except (TimeoutError, asyncio.TimeoutError):
            return await self._refuse(
                name, ctx_args, ctx, permission=permission, approved=approved,
                status="error",
                error=f"tool {name!r} timed out after {spec.timeout_seconds}s",
                started=started,
            )
        except Exception as exc:
            return await self._refuse(
                name, ctx_args, ctx, permission=permission, approved=approved,
                status="error", error=f"{type(exc).__name__}: {exc}",
                started=started,
            )

        # 5) success
        duration_ms = (time.perf_counter() - started) * 1000.0
        await self._audit(
            tool_name=name, arguments=ctx_args, permission=permission, ctx=ctx,
            approved=approved, status="ok", result=result.output, error=None,
            duration_ms=duration_ms,
        )
        if not result.duration_ms:
            result.duration_ms = round(duration_ms, 3)
        return result

    # -- audit ---------------------------------------------------------------

    @staticmethod
    def _truncate(text: str, limit: int) -> str:
        return text if len(text) <= limit else text[:limit] + TRUNCATION_MARK

    @staticmethod
    def _arguments_sha(arguments: Any) -> str:
        canonical = json.dumps(arguments, sort_keys=True, default=str, ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def _refuse(self, name: str, arguments: Any, ctx: ToolContext, *,
                      permission: Any, approved: str | None, status: str, error: str,
                      started: float) -> ToolResult:
        """Audit a non-executing outcome and return a failed ToolResult."""
        duration_ms = (time.perf_counter() - started) * 1000.0
        await self._audit(
            tool_name=name, arguments=arguments,
            permission=permission, ctx=ctx, approved=approved, status=status,
            result=None, error=error, duration_ms=duration_ms,
        )
        return ToolResult(ok=False, error=error, duration_ms=round(duration_ms, 3))

    async def _audit(self, *, tool_name: str, arguments: Any, permission: Any,
                     ctx: ToolContext, approved: str | None, status: str,
                     result: Any = None, error: str | None = None,
                     duration_ms: float = 0.0) -> None:
        """Write one audit_log row. Never raises — failures are logged only."""
        permission_value = (
            permission.value if isinstance(permission, PermissionLevel) else str(permission)
        )
        try:
            args_json = self._truncate(to_json(arguments), AUDIT_ARGS_LIMIT)
            result_json = None
            if result is not None:
                result_json = self._truncate(to_json(result), AUDIT_RESULT_LIMIT)
            await self.db.insert(
                "audit_log",
                {
                    "id": uuid.uuid4().hex,
                    "tool_name": tool_name,
                    "arguments": args_json,
                    "arguments_sha": self._arguments_sha(arguments),
                    "permission": permission_value,
                    "actor": ctx.actor,
                    "approved": approved,
                    "status": status,
                    "result": result_json,
                    "error": self._truncate(error, AUDIT_RESULT_LIMIT) if error else None,
                    "duration_ms": round(duration_ms, 3),
                    "request_id": ctx.request_id,
                    "created_at": now_iso(),
                },
            )
        except Exception:
            logger.exception("audit_log write failed for tool %s", tool_name)

    async def audit_recent(self, limit: int = 50) -> list[dict]:
        rows = await self.db.fetch_all(
            "SELECT * FROM audit_log ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        )
        for row in rows:
            row["arguments"] = from_json(row.get("arguments"), {})
        return rows

    # -- LLM tool schemas -----------------------------------------------------

    def oai_schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.input_schema,
                },
            }
            for spec in self.list_tools()
        ]


def build_default_tools(db: Database, settings: Settings) -> ToolRegistryImpl:
    """Registry preloaded with the built-in tool set (fs.read/list/search/write,
    shell.exec, web.fetch, code.run_python)."""
    from atlas.tools.builtins import code_tool, fs_tools, shell_tool, web_tool

    registry = ToolRegistryImpl(db, settings)
    for tool in (
        *fs_tools.build_tools(settings),
        shell_tool.build_tool(settings),
        web_tool.build_tool(settings),
        code_tool.build_tool(settings),
    ):
        registry.register(tool)
    return registry