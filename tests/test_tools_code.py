"""code.run_python tests: real subprocess execution behind the SENSITIVE tier."""
from __future__ import annotations

from atlas.contracts import PermissionLevel


async def test_run_python_default_deny(tools_registry, tools_ctx):
    result = await tools_registry.execute(
        "code.run_python", {"code": "print(6 * 7)"}, tools_ctx()
    )
    assert result.ok is False
    assert "approval" in result.error


async def test_run_python_with_approval(tools_registry, tools_ctx, tools_workspace, tools_grant):
    result = await tools_registry.execute(
        "code.run_python", {"code": "print(6 * 7)"},
        tools_ctx(ask_approval=tools_grant),
    )
    assert result.ok is True, result.error
    assert result.output["returncode"] == 0
    assert result.output["stdout"].strip() == "42"
    assert len(tools_grant.previews) == 1


async def test_run_python_reports_errors(tools_registry, tools_ctx, tools_grant):
    result = await tools_registry.execute(
        "code.run_python", {"code": "raise ValueError('kaboom')"},
        tools_ctx(ask_approval=tools_grant),
    )
    assert result.ok is False
    assert result.output["returncode"] != 0
    assert "kaboom" in result.output["stderr"]


async def test_run_python_rejects_empty_code(tools_registry, tools_ctx, tools_grant):
    result = await tools_registry.execute(
        "code.run_python", {"code": "   "}, tools_ctx(ask_approval=tools_grant)
    )
    assert result.ok is False


async def test_run_python_is_sensitive(tools_registry, tools_ctx):
    spec = {s.name: s for s in tools_registry.list_tools()}["code.run_python"]
    assert spec.permission is PermissionLevel.SENSITIVE