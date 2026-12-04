"""code.run_python — run a Python snippet in a subprocess (SENSITIVE).

Always the project interpreter (settings.repo_root/.venv) when it exists so
the snippet sees the same environment as ATLAS itself; cwd = the workspace;
timeout 60 s (arg, max 300); stdout/stderr captured and truncated. Runs via
asyncio.to_thread so the event loop is never blocked.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

from atlas.contracts import PermissionLevel, ToolContext, ToolResult, ToolSpec
from atlas.core.config import Settings

MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 300


def resolve_python(settings: Settings | None = None) -> str:
    """Project venv interpreter when present, else the running interpreter."""
    root = settings.repo_root if settings else Path(__file__).resolve().parents[4]
    # Also try the parent: config derives repo_root relative to its own file,
    # so a relocated checkout must still find the venv.
    candidates = [root / ".venv/Scripts/python.exe", root / ".venv/bin/python"]
    candidates += [root.parent / c for c in (".venv/Scripts/python.exe", ".venv/bin/python")]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return sys.executable


class CodeRunPythonTool:
    """Execute a Python snippet (SENSITIVE)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="code.run_python",
            description=(
                "Run a Python snippet in a subprocess with the project venv "
                "interpreter, cwd=workspace, timeout (default 60 s). Returns "
                "stdout, stderr and returncode."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "Python source to execute.",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": f"Timeout in seconds, 1-{MAX_TIMEOUT}. Default {DEFAULT_TIMEOUT}.",
                        "default": DEFAULT_TIMEOUT,
                    },
                },
                "required": ["code"],
                "additionalProperties": False,
            },
            permission=PermissionLevel.SENSITIVE,
            timeout_seconds=float(MAX_TIMEOUT + 30),
        )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        code = arguments.get("code")
        if not isinstance(code, str) or not code.strip():
            return ToolResult(ok=False, error="code must be a non-empty string")

        timeout = arguments.get("timeout", DEFAULT_TIMEOUT)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            timeout = DEFAULT_TIMEOUT
        timeout = min(timeout, MAX_TIMEOUT)

        cwd = Path(ctx.workspace_root) if ctx.workspace_root else Path.cwd()
        try:
            cwd.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return ToolResult(ok=False, error=f"cannot prepare workspace {cwd}: {exc}")

        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                [resolve_python(self.settings), "-c", code],
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(cwd),
            )
        except subprocess.TimeoutExpired:
            return ToolResult(ok=False, error=f"snippet timed out after {timeout}s")
        except OSError as exc:
            return ToolResult(ok=False, error=f"failed to run snippet: {exc}")

        stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
        stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS]
        return ToolResult(
            ok=proc.returncode == 0,
            error=None if proc.returncode == 0 else f"snippet exited with {proc.returncode}",
            output={
                "stdout": stdout,
                "stderr": stderr,
                "returncode": proc.returncode,
                "stdout_truncated": len(proc.stdout or "") > MAX_OUTPUT_CHARS,
                "stderr_truncated": len(proc.stderr or "") > MAX_OUTPUT_CHARS,
            },
        )


def build_tool(settings: Settings) -> CodeRunPythonTool:
    return CodeRunPythonTool(settings)