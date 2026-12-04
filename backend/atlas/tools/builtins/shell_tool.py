"""shell.exec — the only shell in ATLAS, and it is not a backdoor.

SENSITIVE tier (approval required), subprocess.run(shell=False) with
shlex-split argv, timeout arg (default 30 s, hard max 300 s), stdout/stderr
truncated to 20 KB. The denylist runs BEFORE approval (via the registry's
precheck hook) and is never overridable: destructive filesystem commands,
disk formatting, registry edits, shutdown/reboot, fork bombs and piping
downloads into a shell are refused outright.
"""
from __future__ import annotations

import asyncio
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from atlas.contracts import PermissionLevel, ToolContext, ToolResult, ToolSpec
from atlas.core.config import Settings

MAX_OUTPUT_CHARS = 20_000
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 300

# Substring/regex denylist applied to the whole command string.
DENYLIST_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\brm\s+-[a-z]*[rf]",                    # rm -rf / -r / -fr variants
        r"\bformat\b",                            # format C:
        r"\bdiskpart\b",
        r"\bmkfs\b",
        r"\bdel\s+/[a-z]*[fq]",                   # del /f
        r"\berase\s+/[a-z]*[fq]",
        r"\breg(\.exe)?\s+delete\b",
        r"\bshutdown\b",
        r"\breboot\b",
        r":\(\)\s*\{",                            # fork bomb :(){ :|:& };:
        r"\|\s*(bash|sh|zsh|dash|ksh|fish)\b",    # curl ... | bash
        r"\bof=/dev/(sd|hd|nvme|vd)",             # dd of=/dev/sda
        r">\s*/dev/(sd|hd|nvme|vd)",              # redirect onto a raw disk
        r"\bchmod\s+777\s+/",                     # recursive-permission silliness
    )
)


def denylist_reason(command: str) -> str | None:
    """Return a refusal reason for a command, or None when it is allowed to
    proceed to the approval gate.

    Any rm carrying a recursive/force flag is refused outright (including
    outside-workspace targets); shell.exec is SENSITIVE, so every surviving
    command still needs explicit approval before it runs.
    """
    try:
        tokens = shlex.split(command)
    except ValueError as exc:
        return f"could not parse command: {exc}"
    if not tokens:
        return "empty command"
    for pattern in DENYLIST_PATTERNS:
        if pattern.search(command):
            return f"command matches denylist pattern {pattern.pattern!r}"
    return None


class ShellExecTool:
    """Run a command line with shell=False (SENSITIVE)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="shell.exec",
            description=(
                "Run one command (argv, no shell) inside the workspace with a "
                "timeout. SENSITIVE: requires approval. A static denylist "
                "(destructive rm, format, diskpart, reg delete, shutdown, "
                "fork bombs, piping to shells) refuses before approval."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Command line, split with shlex rules (no shell).",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": f"Timeout in seconds, {DEFAULT_TIMEOUT}-{MAX_TIMEOUT}. Default {DEFAULT_TIMEOUT}.",
                        "default": DEFAULT_TIMEOUT,
                    },
                },
                "required": ["command"],
                "additionalProperties": False,
            },
            permission=PermissionLevel.SENSITIVE,
            timeout_seconds=float(MAX_TIMEOUT + 30),
        )

    def precheck(self, arguments: dict) -> str | None:
        """Registry hook: runs BEFORE approval and is not overridable."""
        command = arguments.get("command")
        if not isinstance(command, str):
            return "command must be a string"
        return denylist_reason(command)

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        command = arguments.get("command")
        if not isinstance(command, str):
            return ToolResult(ok=False, error="command must be a string")

        # Defense in depth: the registry already prechecked, but a direct
        # tool call must not sneak past the denylist.
        refusal = denylist_reason(command)
        if refusal:
            return ToolResult(ok=False, error=refusal)

        try:
            tokens = shlex.split(command)
        except ValueError as exc:
            return ToolResult(ok=False, error=f"could not parse command: {exc}")

        timeout = arguments.get("timeout", DEFAULT_TIMEOUT)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 1:
            timeout = DEFAULT_TIMEOUT
        timeout = min(timeout, MAX_TIMEOUT)

        cwd: str | None = None
        if ctx.workspace_root:
            workspace = Path(ctx.workspace_root)
            cwd = str(workspace) if workspace.is_dir() else None

        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                tokens,
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=cwd,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(ok=False, error=f"command timed out after {timeout}s")
        except FileNotFoundError:
            return ToolResult(ok=False, error=f"command not found: {tokens[0]}")
        except OSError as exc:
            return ToolResult(ok=False, error=f"failed to run command: {exc}")

        stdout = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
        stderr = (proc.stderr or "")[:MAX_OUTPUT_CHARS]
        return ToolResult(
            ok=proc.returncode == 0,
            error=None if proc.returncode == 0 else f"command exited with {proc.returncode}",
            output={
                "command": tokens,
                "returncode": proc.returncode,
                "stdout": stdout,
                "stderr": stderr,
                "stdout_truncated": len(proc.stdout or "") > MAX_OUTPUT_CHARS,
                "stderr_truncated": len(proc.stderr or "") > MAX_OUTPUT_CHARS,
            },
        )


def build_tool(settings: Settings) -> ShellExecTool:
    return ShellExecTool(settings)