"""ATLAS built-in tools: fs (read/list/search/write), shell.exec, web.fetch,
code.run_python. Every tool owns its ToolSpec instance (never a shared class
attribute) so set_permission() cannot leak across registry instances."""
from __future__ import annotations

from atlas.tools.builtins.code_tool import CodeRunPythonTool
from atlas.tools.builtins.fs_tools import (
    FsListTool,
    FsReadTool,
    FsSearchTool,
    FsWriteTool,
    resolve_workspace_path,
)
from atlas.tools.builtins.shell_tool import ShellExecTool
from atlas.tools.builtins.web_tool import WebFetchTool

__all__ = [
    "CodeRunPythonTool",
    "FsListTool",
    "FsReadTool",
    "FsSearchTool",
    "FsWriteTool",
    "ShellExecTool",
    "WebFetchTool",
    "resolve_workspace_path",
]