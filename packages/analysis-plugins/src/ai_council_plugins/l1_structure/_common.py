"""Shared L1 structure helpers — language-neutral Directory and File nodes.

PHP and TypeScript predate this module and keep their own copies; the
C#/C++/C plugins build on these helpers so the generic File/Directory
scaffolding is written once.  Output is byte-for-byte compatible with the
PHP/TS emitters (same FQN scheme, labels and properties).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai_council_plugins.context import EdgeData, NodeData

from ai_council_plugins.context import EdgeData, NodeData


def add_namespace_with_ancestors(ns: str, acc: set[str]) -> None:
    """Add a dotted namespace and all its ancestors to ``acc``.

    ``"App.Domain.Model"`` adds ``App``, ``App.Domain`` and
    ``App.Domain.Model``.  Shared by the C# and C++ L1 plugins.
    """
    parts = ns.split(".")
    for i in range(1, len(parts) + 1):
        acc.add(".".join(parts[:i]))


def collect_directory_keys(files: list[Path], project_path: Path) -> set[str]:
    """Collect unique relative directory paths from a file list."""
    seen: set[str] = set()
    for file_path in files:
        rel_path = file_path.relative_to(project_path)
        for parent in rel_path.parents:
            if parent != Path("."):
                seen.add(str(parent))
    return seen


def build_directory_nodes(
    files: list[Path],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> set[str]:
    """Create Directory nodes and Directory→Directory CONTAINS edges."""
    seen_dirs = collect_directory_keys(files, project_path)
    for dir_key in seen_dirs:
        nodes.append(NodeData(
            fqn=f"{project_id}::directory/{dir_key}",
            label="Directory",
            properties={"path": dir_key, "name": Path(dir_key).name},
        ))
    for dir_key in sorted(seen_dirs):
        parent_key = str(Path(dir_key).parent)
        if parent_key != "." and parent_key in seen_dirs:
            edges.append(EdgeData(
                source_fqn=f"{project_id}::directory/{parent_key}",
                target_fqn=f"{project_id}::directory/{dir_key}",
                edge_type="CONTAINS",
            ))
    return seen_dirs


def _read_file_loc(file_path: Path) -> int:
    """Return line count of a file, 0 on read failure."""
    try:
        return len(file_path.read_text(encoding="utf-8").splitlines())
    except (OSError, UnicodeDecodeError):
        return 0


def build_file_nodes(
    files: list[Path],
    project_id: str,
    project_path: Path,
    language: str,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Create File nodes and Directory→File CONTAINS edges.

    The ``extension`` property is taken from each file's actual suffix so a
    language with several extensions (e.g. C++ ``.cpp``/``.hpp``) records the
    correct one per file.
    """
    for file_path in files:
        rel_path = file_path.relative_to(project_path)
        nodes.append(NodeData(
            fqn=f"{project_id}::file/{rel_path}",
            label="File",
            properties={
                "path": str(rel_path),
                "language": language,
                "name": file_path.name,
                "extension": file_path.suffix,
                "loc": _read_file_loc(file_path),
            },
        ))
        parent_rel = rel_path.parent
        if parent_rel != Path("."):
            edges.append(EdgeData(
                source_fqn=f"{project_id}::directory/{parent_rel}",
                target_fqn=f"{project_id}::file/{rel_path}",
                edge_type="CONTAINS",
            ))
