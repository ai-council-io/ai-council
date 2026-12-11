"""L1 Structure plugin for C# — files, directories, namespaces.

Mirrors the PHP plugin (C# also organises code into dotted namespaces), but
namespaces are already dot-separated so no separator conversion is needed,
and a namespace maps to a directory by folder convention rather than an
explicit autoload manifest.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.testness import test_only_namespaces

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._common import (
    add_namespace_with_ancestors,
    build_directory_nodes,
    build_file_nodes,
)

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# Matches both block (`namespace Foo.Bar { ... }`) and file-scoped
# (`namespace Foo.Bar;`, C# 10+) declarations.
_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([\w.]+)\s*[;{]", re.MULTILINE)


class CSharpStructurePlugin:
    """L1 Structure analysis for C# projects.

    Creates File, Directory, CSharpNamespace and CSharpFile nodes plus
    CONTAINS (namespace hierarchy, namespace→file, directory→file) and
    MAPPED_TO (file→File, namespace→Directory) edges.
    """

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.CSHARP:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        cs_files = [f for f in context.files if f.suffix == ".cs"]
        meta = _build_all_csharp_nodes(cs_files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure",
            language=Language.CSHARP,
            nodes=nodes,
            edges=edges,
            metadata=meta,
        )


def _build_all_csharp_nodes(
    cs_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict:
    """Orchestrate creation of all C# structure nodes and edges."""
    pid, pp = context.project_id, context.project_path
    file_namespaces, all_namespaces = _collect_file_namespaces(cs_files)

    seen_dirs = build_directory_nodes(cs_files, pid, pp, nodes, edges)
    build_file_nodes(cs_files, pid, pp, "csharp", nodes, edges)
    namespace_fqns = _build_namespace_nodes(
        all_namespaces, file_namespaces, cs_files, pid, pp, seen_dirs, nodes, edges,
    )
    file_fqns = _build_csharp_file_nodes(
        cs_files, file_namespaces, pid, pp, nodes, edges,
    )
    _build_namespace_hierarchy(
        all_namespaces, namespace_fqns, file_namespaces, file_fqns, cs_files, pp, edges,
    )
    return {"namespace_fqns": namespace_fqns, "file_fqns": file_fqns}


def _extract_namespace(source: str) -> str | None:
    """Return the first namespace declared in C# source, or None."""
    match = _NAMESPACE_RE.search(source)
    return match.group(1) if match else None


def _collect_file_namespaces(
    cs_files: list[Path],
) -> tuple[dict[Path, str | None], set[str]]:
    """Extract the primary namespace per file and the set of all namespaces
    (including ancestor namespaces)."""
    file_namespaces: dict[Path, str | None] = {}
    all_namespaces: set[str] = set()

    for file_path in cs_files:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            source = ""
        ns = _extract_namespace(source)
        file_namespaces[file_path] = ns
        if ns:
            add_namespace_with_ancestors(ns, all_namespaces)

    return file_namespaces, all_namespaces


def _build_namespace_nodes(
    all_namespaces: set[str],
    file_namespaces: dict[Path, str | None],
    cs_files: list[Path],
    project_id: str,
    project_path: Path,
    seen_dirs: set[str],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    """Create CSharpNamespace nodes; MAPPED_TO a directory when all files of
    the namespace share one (folder convention)."""
    ns_dirs = _namespace_directories(file_namespaces, cs_files, project_path)
    namespace_fqns: dict[str, str] = {}

    test_namespaces = test_only_namespaces([
        (str(fp.relative_to(project_path)), ns)
        for fp, ns in file_namespaces.items()
        if ns
    ])

    for ns in sorted(all_namespaces):
        ns_fqn = f"{project_id}::csharp_namespace/{ns}"
        namespace_fqns[ns] = ns_fqn
        properties: dict[str, object] = {"name": ns, "qualified_name": ns}
        if ns in test_namespaces:
            properties["is_test"] = True
        nodes.append(NodeData(
            fqn=ns_fqn,
            label="CSharpNamespace",
            properties=properties,
        ))
        dirs = ns_dirs.get(ns)
        if dirs and len(dirs) == 1:
            rel_dir = next(iter(dirs))
            if rel_dir in seen_dirs:
                edges.append(EdgeData(
                    source_fqn=ns_fqn,
                    target_fqn=f"{project_id}::directory/{rel_dir}",
                    edge_type="MAPPED_TO",
                    properties={"rule": "csharp_namespace_convention"},
                ))

    return namespace_fqns


def _namespace_directories(
    file_namespaces: dict[Path, str | None],
    cs_files: list[Path],
    project_path: Path,
) -> dict[str, set[str]]:
    """Map each declared namespace to the set of directories its files live in."""
    ns_dirs: dict[str, set[str]] = defaultdict(set)
    for file_path in cs_files:
        ns = file_namespaces.get(file_path)
        if not ns:
            continue
        parent = file_path.relative_to(project_path).parent
        if parent != Path("."):
            ns_dirs[ns].add(str(parent))
    return ns_dirs


def _build_csharp_file_nodes(
    cs_files: list[Path],
    file_namespaces: dict[Path, str | None],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    """Create CSharpFile nodes with MAPPED_TO edges to physical File nodes.

    Keyed by the project-relative path (not ``namespace.stem``): a C# file is
    not 1:1 with a namespace and its filename is not the type name, so two
    files sharing a namespace + filename in different folders must stay
    distinct.  ``file_fqns`` maps relpath -> CSharpFile FQN.
    """
    file_fqns: dict[str, str] = {}
    for file_path in cs_files:
        rel = str(file_path.relative_to(project_path))
        ns = file_namespaces[file_path]
        stem = file_path.stem
        csfile_fqn = f"{project_id}::csharp_file/{rel}"
        file_fqns[rel] = csfile_fqn
        nodes.append(NodeData(
            fqn=csfile_fqn,
            label="CSharpFile",
            properties={
                "name": stem,
                "qualified_name": f"{ns}.{stem}" if ns else stem,
                "namespace": ns or "",
                "path": rel,
            },
        ))
        edges.append(EdgeData(
            source_fqn=csfile_fqn,
            target_fqn=f"{project_id}::file/{rel}",
            edge_type="MAPPED_TO",
            properties={"rule": "single_file"},
        ))
    return file_fqns


def _build_namespace_hierarchy(
    all_namespaces: set[str],
    namespace_fqns: dict[str, str],
    file_namespaces: dict[Path, str | None],
    file_fqns: dict[str, str],
    cs_files: list[Path],
    project_path: Path,
    edges: list[EdgeData],
) -> None:
    """Build namespace containment edges (ns→ns and ns→file)."""
    for ns in sorted(all_namespaces):
        parts = ns.split(".")
        if len(parts) > 1:
            parent = ".".join(parts[:-1])
            if parent in namespace_fqns:
                edges.append(EdgeData(
                    source_fqn=namespace_fqns[parent],
                    target_fqn=namespace_fqns[ns],
                    edge_type="CONTAINS",
                ))

    for file_path in cs_files:
        ns = file_namespaces[file_path]
        if not ns or ns not in namespace_fqns:
            continue
        rel = str(file_path.relative_to(project_path))
        if rel in file_fqns:
            edges.append(EdgeData(
                source_fqn=namespace_fqns[ns],
                target_fqn=file_fqns[rel],
                edge_type="CONTAINS",
            ))
