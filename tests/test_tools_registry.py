"""Registry tests: schema validation, permission tiers, audit rows, oai_schemas,
permission persistence. Async style (asyncio_mode=auto)."""
from __future__ import annotations

import asyncio
import hashlib
import json

import pytest

from atlas.contracts import PermissionLevel, ToolResult, ToolSpec
from atlas.core.db import Database
from atlas.tools.registry import ToolRegistryImpl, build_default_tools, validate_arguments

EchoSchema = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
    "additionalProperties": False,
}


class EchoTool:
    """Minimal Tool: echoes its arguments back."""

    def __init__(self, permission=PermissionLevel.AUTO, timeout=10.0, delay=0.0):
        self.spec = ToolSpec(
            name="echo",
            description="Echo arguments back.",
            input_schema=dict(EchoSchema),
            permission=permission,
            timeout_seconds=timeout,
        )
        self.delay = delay
        self.calls: list[dict] = []

    async def __call__(self, arguments: dict, ctx) -> ToolResult:
        self.calls.append(dict(arguments))
        if self.delay:
            await asyncio.sleep(self.delay)
        return ToolResult(ok=True, output={"echo": arguments})


async def audit_rows(db, tool_name=None):
    sql = "SELECT * FROM audit_log"
    params: tuple = ()
    if tool_name is not None:
        sql += " WHERE tool_name = ?"
        params = (tool_name,)
    sql += " ORDER BY rowid"
    return await db.fetch_all(sql, params)


# ---------------------------------------------------------------------------
# schema validation
# ---------------------------------------------------------------------------

async def test_registry_rejects_unexpected_arguments_parity(tools_registry, tools_ctx):
    """Parity with the legacy suite's 'registry_rejects_unexpected_arguments'."""
    tools_registry.register(EchoTool())
    result = await tools_registry.execute(
        "echo", {"text": "hi", "bogus": 1, "extra": "x"}, tools_ctx()
    )
    assert result.ok is False
    assert "bogus" in result.error and "extra" in result.error


async def test_missing_required_argument_rejected(tools_registry, tools_ctx):
    tools_registry.register(EchoTool())
    result = await tools_registry.execute("echo", {}, tools_ctx())
    assert result.ok is False
    assert "text" in result.error


async def test_wrong_type_rejected(tools_registry, tools_ctx):
    tools_registry.register(EchoTool())
    result = await tools_registry.execute("echo", {"text": 5}, tools_ctx())
    assert result.ok is False
    assert "type" in result.error


async def test_nested_object_validated(tools_registry, tools_ctx):
    schema = {
        "type": "object",
        "properties": {
            "opts": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "depth": {"type": "integer"}},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        "required": ["opts"],
        "additionalProperties": False,
    }
    bad_tool = EchoTool()
    bad_tool.spec.input_schema = schema
    tools_registry.register(bad_tool)
    bad = await tools_registry.execute("echo", {"opts": {"path": 3, "nope": 1}}, tools_ctx())
    assert bad.ok is False
    assert "path" in bad.error and "nope" in bad.error

    good = await tools_registry.execute("echo", {"opts": {"path": "x", "depth": 2}}, tools_ctx())
    assert good.ok is True


async def test_unknown_tool(tools_registry, tools_ctx):
    result = await tools_registry.execute("nope.tool", {}, tools_ctx())
    assert result.ok is False
    assert result.error == "unknown tool"


def test_validate_arguments_helper():
    schema = {"type": "object", "properties": {"a": {"type": "string"}},
              "required": ["a"], "additionalProperties": False}
    assert validate_arguments(schema, {"a": "x"}) == []
    assert validate_arguments(schema, {"a": "x", "b": 1}) != []
    assert validate_arguments(schema, {}) != []
    assert validate_arguments(schema, {"a": 1}) != []
    # bool is not an integer
    assert validate_arguments({"type": "object", "properties": {"n": {"type": "integer"}}}, {"n": True}) != []
    assert validate_arguments({"type": "object", "properties": {"n": {"type": "integer"}}}, {"n": 3}) == []


# ---------------------------------------------------------------------------
# permission tiers
# ---------------------------------------------------------------------------

async def test_auto_tool_runs_without_approval(tools_registry, tools_ctx):
    tools_registry.register(EchoTool(permission=PermissionLevel.AUTO))
    result = await tools_registry.execute("echo", {"text": "free"}, tools_ctx())
    assert result.ok is True
    assert result.output == {"echo": {"text": "free"}}


async def test_workspace_tool_runs_without_approval(tools_registry, tools_ctx):
    tools_registry.register(EchoTool(permission=PermissionLevel.WORKSPACE))
    result = await tools_registry.execute("echo", {"text": "ws"}, tools_ctx())
    assert result.ok is True


async def test_sensitive_default_deny_without_ask_approval(tools_registry, tools_ctx):
    tools_registry.register(EchoTool(permission=PermissionLevel.SENSITIVE))
    result = await tools_registry.execute("echo", {"text": "s"}, tools_ctx())
    assert result.ok is False
    assert "approval" in result.error


async def test_sensitive_approval_granted_executes(tools_registry, tools_ctx, tools_grant, tools_db):
    tool = EchoTool(permission=PermissionLevel.SENSITIVE)
    tools_registry.register(tool)
    ctx = tools_ctx(ask_approval=tools_grant, actor="user")
    result = await tools_registry.execute("echo", {"text": "yes"}, ctx)
    assert result.ok is True
    assert tool.calls == [{"text": "yes"}]
    assert len(tools_grant.previews) == 1  # preview shown before running
    description, arguments = tools_grant.previews[0]
    assert "Echo" in description and arguments == {"text": "yes"}

    rows = await audit_rows(tools_db, "echo")
    approved_row = rows[-1]
    assert approved_row["status"] == "ok"
    assert approved_row["approved"] == "approved"
    assert approved_row["permission"] == "sensitive"
    assert approved_row["actor"] == "user"


async def test_sensitive_approval_denied_does_not_execute(tools_registry, tools_ctx, tools_deny):
    tool = EchoTool(permission=PermissionLevel.SENSITIVE)
    tools_registry.register(tool)
    ctx = tools_ctx(ask_approval=tools_deny)
    result = await tools_registry.execute("echo", {"text": "no"}, ctx)
    assert result.ok is False
    assert "denied" in result.error
    assert tool.calls == []
    assert len(tools_deny.previews) == 1


async def test_denied_tier_never_runs_even_with_approval(tools_registry, tools_ctx, tools_grant):
    tool = EchoTool(permission=PermissionLevel.DENIED)
    tools_registry.register(tool)
    ctx = tools_ctx(ask_approval=tools_grant)
    result = await tools_registry.execute("echo", {"text": "x"}, ctx)
    assert result.ok is False
    assert "denied" in result.error
    assert tool.calls == []


async def test_tool_timeout(tools_registry, tools_ctx):
    tools_registry.register(EchoTool(permission=PermissionLevel.AUTO, timeout=0.1, delay=1.0))
    result = await tools_registry.execute("echo", {"text": "slow"}, tools_ctx())
    assert result.ok is False
    assert "timed out" in result.error


async def test_tool_exception_becomes_error_result(tools_registry, tools_ctx):
    class BoomTool(EchoTool):
        async def __call__(self, arguments, ctx):
            raise RuntimeError("boom")

    tools_registry.register(BoomTool())
    result = await tools_registry.execute("echo", {"text": "x"}, tools_ctx())
    assert result.ok is False
    assert "boom" in result.error


# ---------------------------------------------------------------------------
# audit trail
# ---------------------------------------------------------------------------

async def test_audit_rows_for_ok_error_denied(tools_registry, tools_ctx, tools_db):
    tools_registry.register(EchoTool())
    sensitive = EchoTool()
    sensitive.spec.name = "echo_sensitive"
    sensitive.spec.permission = PermissionLevel.SENSITIVE
    tools_registry.register(sensitive)

    ok_ctx = tools_ctx(actor="user", request_id="r-ok")
    assert (await tools_registry.execute("echo", {"text": "fine"}, ok_ctx)).ok is True
    assert (await tools_registry.execute("echo", {}, ok_ctx)).ok is False          # validation error
    assert (await tools_registry.execute("ghost", {}, ok_ctx)).ok is False         # unknown tool
    assert (await tools_registry.execute("echo_sensitive", {"text": "x"}, tools_ctx())).ok is False

    rows = await audit_rows(tools_db)
    by_name = {row["tool_name"]: row for row in rows}
    assert by_name["ghost"]["status"] == "error"          # unknown tool is audited too
    assert by_name["echo"]["status"] == "error"           # last plain-echo row is the validation failure
    assert by_name["echo_sensitive"]["status"] == "denied"

    ok_row = [r for r in rows if r["tool_name"] == "echo" and r["status"] == "ok"][-1]
    assert ok_row["actor"] == "user"
    assert ok_row["request_id"] == "r-ok"
    assert ok_row["approved"] == "auto"
    assert ok_row["permission"] == "auto"
    assert json.loads(ok_row["arguments"]) == {"text": "fine"}
    assert ok_row["arguments_sha"] == hashlib.sha256(b'{"text": "fine"}').hexdigest()
    assert ok_row["duration_ms"] >= 0
    assert ok_row["result"] and "echo" in ok_row["result"]
    assert ok_row["error"] is None

    error_row = by_name["echo"]
    assert error_row["error"] and "text" in error_row["error"]

    denied_row = by_name["echo_sensitive"]
    assert denied_row["approved"] == "denied"
    assert denied_row["permission"] == "sensitive"

    recent = await tools_registry.audit_recent(limit=10)
    assert len(recent) >= 4


async def test_audit_recent_parses_arguments(tools_registry, tools_ctx):
    tools_registry.register(EchoTool())
    await tools_registry.execute("echo", {"text": "a"}, tools_ctx())
    recent = await tools_registry.audit_recent(limit=1)
    assert recent[0]["arguments"] == {"text": "a"}


# ---------------------------------------------------------------------------
# oai_schemas + set_permission
# ---------------------------------------------------------------------------

async def test_oai_schemas_shape(tools_registry):
    schemas = tools_registry.oai_schemas()
    names = {s["function"]["name"] for s in schemas}
    assert names == {"fs.read", "fs.list", "fs.search", "fs.write",
                     "shell.exec", "web.fetch", "code.run_python"}
    for schema in schemas:
        assert schema["type"] == "function"
        fn = schema["function"]
        assert set(fn) >= {"name", "description", "parameters"}
        assert isinstance(fn["parameters"], dict)
        assert fn["parameters"]["type"] == "object"
        assert isinstance(fn["description"], str) and fn["description"]


async def test_set_permission_persists_across_rebuild(tools_registry, tools_db,
                                                      tools_settings, tools_workspace, tools_ctx):
    tools_registry.set_permission("fs.read", PermissionLevel.SENSITIVE)
    assert tools_registry.get("fs.read").spec.permission is PermissionLevel.SENSITIVE

    # Rebuild the registry on a fresh Database object over the same file.
    db2 = Database(tools_settings.db_path)
    await db2.connect()
    try:
        rebuilt = build_default_tools(db2, tools_settings)
        assert rebuilt.get("fs.read").spec.permission is PermissionLevel.SENSITIVE
        # the override actually gates execution
        result = await rebuilt.execute("fs.read", {"path": "notes.txt"}, tools_ctx())
        assert result.ok is False
        assert "approval" in result.error
    finally:
        await db2.close()


async def test_set_permission_unknown_tool_raises(tools_registry):
    with pytest.raises(KeyError):
        tools_registry.set_permission("no.such.tool", PermissionLevel.DENIED)


async def test_unregister_removes_tool(tools_registry, tools_ctx):
    tools_registry.register(EchoTool())
    tools_registry.unregister("echo")
    assert tools_registry.get("echo") is None
    result = await tools_registry.execute("echo", {"text": "x"}, tools_ctx())
    assert result.error == "unknown tool"


async def test_execute_never_raises_when_audit_write_fails(tools_registry, tools_ctx, monkeypatch):
    """execute() must swallow audit failures (log and carry on)."""
    tools_registry.register(EchoTool())

    async def exploding_insert(*args, **kwargs):
        raise RuntimeError("audit sink is down")

    monkeypatch.setattr(tools_registry.db, "insert", exploding_insert)
    result = await tools_registry.execute("echo", {"text": "x"}, tools_ctx())
    assert result.ok is True