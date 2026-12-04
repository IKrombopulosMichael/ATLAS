"""Filesystem tools: fs.read, fs.list, fs.search (AUTO) and fs.write (WORKSPACE).

Every path is resolved with Path.resolve() and must land UNDER the workspace
root (ctx.workspace_root, falling back to settings.workspace_root). Absolute
paths outside the workspace and '../' escapes are rejected after resolution —
symlink tricks included, because resolve() canonicalizes them first.
"""
from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

from atlas.contracts import PermissionLevel, ToolContext, ToolResult, ToolSpec
from atlas.core.config import Settings

MAX_READ_BYTES = 1_000_000            # 1 MB text cap for fs.read
MAX_SEARCH_FILE_BYTES = 2_000_000    # skip files larger than 2 MB in fs.search
MAX_SEARCH_MATCHES = 500
MAX_LIST_ENTRIES = 1000
SNIFF_BYTES = 8192                   # NUL-byte window for binary detection
EXCERPT_LIMIT = 200

# Directories fs.search never descends into.
SKIP_DIRS = frozenset({".venv", "node_modules", ".git", "__pycache__", "data"})


def resolve_workspace_path(raw: Any, root: str | Path) -> Path:
    """Resolve raw under root; raise ValueError on escape attempts."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("path must be a non-empty string")
    root_resolved = Path(root).resolve()
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root_resolved / candidate
    resolved = candidate.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ValueError(f"path {raw!r} escapes the workspace root")
    return resolved


def _root_for(ctx: ToolContext, settings: Settings | None) -> Path:
    return Path(ctx.workspace_root or (settings.workspace_root if settings else Path.cwd()))


def _looks_binary(raw: bytes) -> bool:
    return b"\x00" in raw[:SNIFF_BYTES]


class FsReadTool:
    """Read a UTF-8 text file from the workspace (AUTO)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="fs.read",
            description=(
                "Read a UTF-8 text file under the workspace root. Text only, "
                "1 MB cap. Paths that escape the workspace are rejected."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path, relative to the workspace root "
                                       "(or an absolute path inside it).",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            permission=PermissionLevel.AUTO,
            timeout_seconds=30,
        )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        try:
            path = resolve_workspace_path(arguments["path"], _root_for(ctx, self.settings))
        except (KeyError, ValueError) as exc:
            return ToolResult(ok=False, error=str(exc) or "invalid path")
        if not path.exists():
            return ToolResult(ok=False, error=f"file not found: {path}")
        if not path.is_file():
            return ToolResult(ok=False, error=f"not a file: {path}")
        raw = path.read_bytes()
        if _looks_binary(raw):
            return ToolResult(ok=False, error=f"binary file not supported: {path}")
        if len(raw) > MAX_READ_BYTES:
            return ToolResult(
                ok=False,
                error=f"file exceeds the {MAX_READ_BYTES} byte cap ({len(raw)} bytes): {path}",
            )
        return ToolResult(
            ok=True,
            output={
                "path": str(path),
                "content": raw.decode("utf-8", errors="replace"),
                "bytes": len(raw),
                "truncated": False,
            },
        )


class FsListTool:
    """List a workspace directory with entry types and sizes (AUTO)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="fs.list",
            description=(
                "List a directory under the workspace root: entry name, path, "
                "type (file/dir/symlink) and size for files. Depth-capped."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory path relative to the workspace root.",
                        "default": ".",
                    },
                    "depth": {
                        "type": "integer",
                        "description": "Recursion depth cap, 1-3. Default 1.",
                        "default": 1,
                    },
                },
                "additionalProperties": False,
            },
            permission=PermissionLevel.AUTO,
            timeout_seconds=30,
        )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        try:
            base = resolve_workspace_path(
                arguments.get("path") or ".", _root_for(ctx, self.settings)
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if not base.exists():
            return ToolResult(ok=False, error=f"directory not found: {base}")
        if not base.is_dir():
            return ToolResult(ok=False, error=f"not a directory: {base}")
        depth = arguments.get("depth", 1)
        if not isinstance(depth, int) or isinstance(depth, bool) or depth < 1:
            depth = 1
        depth = min(depth, 3)

        entries: list[dict] = []

        def walk(current: Path, left: int) -> None:
            try:
                children = sorted(current.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                return
            for child in children:
                if len(entries) >= MAX_LIST_ENTRIES:
                    return
                rel = child.relative_to(base).as_posix()
                if child.is_symlink():
                    entries.append({"name": child.name, "path": rel, "type": "symlink", "size": None})
                elif child.is_dir():
                    entries.append({"name": child.name, "path": rel, "type": "dir", "size": None})
                    if left > 1:
                        walk(child, left - 1)
                elif child.is_file():
                    try:
                        size: int | None = child.stat().st_size
                    except OSError:
                        size = None
                    entries.append({"name": child.name, "path": rel, "type": "file", "size": size})

        walk(base, depth)
        return ToolResult(
            ok=True,
            output={"path": str(base), "entries": entries, "count": len(entries)},
        )


class FsSearchTool:
    """Search workspace files by glob filename and/or regex content (AUTO).

    Skips .venv/, node_modules/, .git/, __pycache__/ and data/ directories,
    files over 2 MB, and binary files.
    """

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="fs.search",
            description=(
                "Search files under the workspace root by filename glob "
                "('pattern') and/or regex over file content ('regex'). Skips "
                ".venv, node_modules, .git, __pycache__ and data directories, "
                "files over 2 MB, and binary files."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Directory to search, relative to the workspace root.",
                        "default": ".",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "Glob matched against file names, e.g. '*.py'.",
                    },
                    "regex": {
                        "type": "string",
                        "description": "Regular expression searched in file content.",
                    },
                },
                "additionalProperties": False,
            },
            permission=PermissionLevel.AUTO,
            timeout_seconds=60,
        )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        pattern = arguments.get("pattern")
        content_re = arguments.get("regex")
        if not pattern and not content_re:
            return ToolResult(
                ok=False,
                error="fs.search needs at least one of 'pattern' (glob) or 'regex'",
            )
        try:
            base = resolve_workspace_path(
                arguments.get("path") or ".", _root_for(ctx, self.settings)
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if not base.is_dir():
            return ToolResult(ok=False, error=f"search root not found or not a directory: {base}")

        compiled = None
        if content_re:
            try:
                compiled = re.compile(content_re)
            except re.error as exc:
                return ToolResult(ok=False, error=f"invalid regex {content_re!r}: {exc}")

        matches: list[dict] = []
        scanned = 0

        def walk(current: Path) -> None:
            nonlocal scanned
            try:
                children = sorted(current.iterdir(), key=lambda p: p.name.lower())
            except OSError:
                return
            for child in children:
                if len(matches) >= MAX_SEARCH_MATCHES:
                    return
                if child.is_symlink():
                    continue
                if child.is_dir():
                    if child.name in SKIP_DIRS:
                        continue
                    walk(child)
                    continue
                if not child.is_file():
                    continue
                try:
                    if child.stat().st_size > MAX_SEARCH_FILE_BYTES:
                        continue
                except OSError:
                    continue
                rel = child.relative_to(base).as_posix()
                scanned += 1
                if pattern and fnmatch.fnmatch(child.name, pattern):
                    matches.append({"path": rel, "match": "name", "line": None, "excerpt": child.name})
                if compiled is not None:
                    self._scan_content(child, rel, compiled, matches)
                if len(matches) >= MAX_SEARCH_MATCHES:
                    return

        walk(base)
        return ToolResult(
            ok=True,
            output={
                "root": str(base),
                "pattern": pattern,
                "regex": content_re,
                "matches": matches,
                "count": len(matches),
                "files_scanned": scanned,
            },
        )

    @staticmethod
    def _scan_content(path: Path, rel: str, compiled: re.Pattern, matches: list[dict]) -> None:
        try:
            raw = path.read_bytes()[:MAX_SEARCH_FILE_BYTES]
        except OSError:
            return
        if _looks_binary(raw):
            return
        try:
            text = raw.decode("utf-8", errors="replace")
        except ValueError:
            return
        for number, line in enumerate(text.splitlines(), start=1):
            if compiled.search(line):
                matches.append({
                    "path": rel,
                    "match": "content",
                    "line": number,
                    "excerpt": line.strip()[:EXCERPT_LIMIT],
                })
                if len(matches) >= MAX_SEARCH_MATCHES:
                    return


class FsWriteTool:
    """Write a UTF-8 text file under the workspace (WORKSPACE tier)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self.spec = ToolSpec(
            name="fs.write",
            description=(
                "Write a UTF-8 text file under the workspace root, creating "
                "parent directories. Refuses to overwrite an existing file "
                "unless allow_overwrite=true."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Target file path, relative to the workspace root.",
                    },
                    "content": {
                        "type": "string",
                        "description": "Full text content to write.",
                    },
                    "allow_overwrite": {
                        "type": "boolean",
                        "description": "Overwrite an existing file. Default false.",
                        "default": False,
                    },
                },
                "required": ["path", "content"],
                "additionalProperties": False,
            },
            permission=PermissionLevel.WORKSPACE,
            timeout_seconds=30,
        )

    async def __call__(self, arguments: dict, ctx: ToolContext) -> ToolResult:
        content = arguments.get("content")
        if not isinstance(content, str):
            return ToolResult(ok=False, error="content must be a string")
        try:
            path = resolve_workspace_path(arguments["path"], _root_for(ctx, self.settings))
        except (KeyError, ValueError) as exc:
            return ToolResult(ok=False, error=str(exc) or "invalid path")
        overwrite = bool(arguments.get("allow_overwrite", False))
        existed = path.exists()
        if existed and not overwrite:
            return ToolResult(
                ok=False,
                error=f"refusing to overwrite existing file (pass allow_overwrite=true): {path}",
            )
        if path.exists() and path.is_dir():
            return ToolResult(ok=False, error=f"target is a directory: {path}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            data = content.encode("utf-8")
            path.write_bytes(data)
        except OSError as exc:
            return ToolResult(ok=False, error=f"write failed: {exc}")
        return ToolResult(
            ok=True,
            output={
                "path": str(path),
                "bytes_written": len(data),
                "overwritten": existed,
                "created": not existed,
            },
        )


def build_tools(settings: Settings) -> list[Any]:
    return [
        FsReadTool(settings),
        FsListTool(settings),
        FsSearchTool(settings),
        FsWriteTool(settings),
    ]