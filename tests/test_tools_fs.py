"""Filesystem tool tests: sandboxing, size caps, search skipping, write semantics."""
from __future__ import annotations

from atlas.contracts import PermissionLevel
from atlas.tools.builtins.fs_tools import resolve_workspace_path


def make_tree(root):
    """Workspace tree: normal files, junk dirs that search must skip, a
    binary file and an oversized text file."""
    (root / "hello.py").write_text("print('hello world')\nneedle here\n", encoding="utf-8")
    (root / "notes.txt").write_text("plain notes\n", encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "deep.md").write_text("deep needle\n", encoding="utf-8")
    (root / ".venv" / "lib").mkdir(parents=True)
    (root / ".venv" / "lib" / "junk.py").write_text("needle in venv\n", encoding="utf-8")
    (root / "node_modules" / "pkg").mkdir(parents=True)
    (root / "node_modules" / "pkg" / "index.js").write_text("needle in node\n", encoding="utf-8")
    (root / "bin.dat").write_bytes(b"PK\x03\x04binary\x00needle")
    (root / "big.txt").write_text("a" * 1_200_000, encoding="utf-8")
    return root


# ---------------------------------------------------------------------------
# sandbox resolution
# ---------------------------------------------------------------------------

def test_resolve_workspace_path_rejects_escapes(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    inside = root / "file.txt"
    assert resolve_workspace_path("file.txt", root) == inside.resolve()
    assert resolve_workspace_path("./sub/../file.txt", root) == inside.resolve()
    assert resolve_workspace_path(str(inside), root) == inside.resolve()
    for bad in ("../..", "../../etc/passwd", str(tmp_path / "outside.txt")):
        try:
            resolve_workspace_path(bad, root)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad!r} should have been rejected")


# ---------------------------------------------------------------------------
# fs.read
# ---------------------------------------------------------------------------

async def test_fs_read_ok(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    result = await tools_registry.execute("fs.read", {"path": "hello.py"}, tools_ctx())
    assert result.ok is True
    assert "needle here" in result.output["content"]
    assert result.output["bytes"] > 0


async def test_fs_read_rejects_relative_traversal(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    result = await tools_registry.execute("fs.read", {"path": "../.."}, tools_ctx())
    assert result.ok is False
    assert "escapes" in result.error


async def test_fs_read_rejects_absolute_outside_workspace(tools_registry, tools_workspace, tools_ctx):
    outside = tools_workspace.parent / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    result = await tools_registry.execute("fs.read", {"path": str(outside)}, tools_ctx())
    assert result.ok is False
    assert "escapes" in result.error


async def test_fs_read_rejects_binary_and_oversize(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    binary = await tools_registry.execute("fs.read", {"path": "bin.dat"}, tools_ctx())
    assert binary.ok is False
    assert "binary" in binary.error
    big = await tools_registry.execute("fs.read", {"path": "big.txt"}, tools_ctx())
    assert big.ok is False
    assert "cap" in big.error


async def test_fs_read_missing_file(tools_registry, tools_workspace, tools_ctx):
    result = await tools_registry.execute("fs.read", {"path": "nope.txt"}, tools_ctx())
    assert result.ok is False
    assert "not found" in result.error


# ---------------------------------------------------------------------------
# fs.list
# ---------------------------------------------------------------------------

async def test_fs_list_entries(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    result = await tools_registry.execute("fs.list", {"path": "."}, tools_ctx())
    assert result.ok is True
    entries = {e["name"]: e for e in result.output["entries"]}
    assert entries["hello.py"]["type"] == "file" and entries["hello.py"]["size"] > 0
    assert entries["sub"]["type"] == "dir" and entries["sub"]["size"] is None
    assert result.output["count"] >= 5


async def test_fs_list_depth_cap(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    shallow = await tools_registry.execute("fs.list", {"path": ".", "depth": 1}, tools_ctx())
    deep = await tools_registry.execute("fs.list", {"path": ".", "depth": 3}, tools_ctx())
    assert not any(e["name"] == "deep.md" for e in shallow.output["entries"])
    assert any(e["name"] == "deep.md" for e in deep.output["entries"])


# ---------------------------------------------------------------------------
# fs.search
# ---------------------------------------------------------------------------

async def test_fs_search_skips_venv_and_node_modules(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    by_name = await tools_registry.execute("fs.search", {"pattern": "*.py"}, tools_ctx())
    paths = [m["path"] for m in by_name.output["matches"]]
    assert "hello.py" in paths
    assert not any(".venv" in p for p in paths)
    assert not any("node_modules" in p for p in paths)

    by_content = await tools_registry.execute("fs.search", {"regex": "needle"}, tools_ctx())
    content_paths = [m["path"] for m in by_content.output["matches"]]
    assert "hello.py" in content_paths and "sub/deep.md" in content_paths
    assert not any(".venv" in p for p in content_paths)
    assert not any("node_modules" in p for p in content_paths)
    # binary and >2 MB files are skipped
    assert "bin.dat" not in content_paths


async def test_fs_search_requires_pattern_or_regex(tools_registry, tools_ctx):
    result = await tools_registry.execute("fs.search", {}, tools_ctx())
    assert result.ok is False
    assert "pattern" in result.error and "regex" in result.error


async def test_fs_search_invalid_regex(tools_registry, tools_workspace, tools_ctx):
    make_tree(tools_workspace)
    result = await tools_registry.execute("fs.search", {"regex": "([unclosed"}, tools_ctx())
    assert result.ok is False
    assert "regex" in result.error


# ---------------------------------------------------------------------------
# fs.write
# ---------------------------------------------------------------------------

async def test_fs_write_creates_parents(tools_registry, tools_workspace, tools_ctx):
    result = await tools_registry.execute(
        "fs.write", {"path": "nested/dir/out.txt", "content": "hello write"}, tools_ctx()
    )
    assert result.ok is True
    assert result.output["bytes_written"] == len("hello write")
    assert (tools_workspace / "nested" / "dir" / "out.txt").read_text(encoding="utf-8") == "hello write"
    assert result.output["created"] is True


async def test_fs_write_overwrite_guard(tools_registry, tools_workspace, tools_ctx):
    target = tools_workspace / "g.txt"
    target.write_text("first", encoding="utf-8")
    blocked = await tools_registry.execute(
        "fs.write", {"path": "g.txt", "content": "second"}, tools_ctx()
    )
    assert blocked.ok is False
    assert "overwrite" in blocked.error
    assert target.read_text(encoding="utf-8") == "first"

    allowed = await tools_registry.execute(
        "fs.write", {"path": "g.txt", "content": "second", "allow_overwrite": True}, tools_ctx()
    )
    assert allowed.ok is True
    assert allowed.output["overwritten"] is True
    assert target.read_text(encoding="utf-8") == "second"


async def test_fs_write_rejects_traversal(tools_registry, tools_workspace, tools_ctx):
    relative = await tools_registry.execute(
        "fs.write", {"path": "../escape.txt", "content": "x"}, tools_ctx()
    )
    assert relative.ok is False
    assert "escapes" in relative.error

    outside = tools_workspace.parent / "outside-write.txt"
    absolute = await tools_registry.execute(
        "fs.write", {"path": str(outside), "content": "x"}, tools_ctx()
    )
    assert absolute.ok is False
    assert "escapes" in absolute.error
    assert not outside.exists()


async def test_fs_tools_are_workspace_tier_or_lower(tools_registry):
    tiers = {spec.name: spec.permission for spec in tools_registry.list_tools()}
    assert tiers["fs.read"] is PermissionLevel.AUTO
    assert tiers["fs.list"] is PermissionLevel.AUTO
    assert tiers["fs.search"] is PermissionLevel.AUTO
    assert tiers["fs.write"] is PermissionLevel.WORKSPACE