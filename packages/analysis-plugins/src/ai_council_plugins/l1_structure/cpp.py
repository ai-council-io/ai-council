"""L1 Structure plugin for C++ — files, directories, namespaces.

C++ namespaces don't map 1:1 to files, so the file entity (CppFile) is keyed
by its project-relative path while CppNamespace nodes are collected from the
AST (supporting nested ``namespace A { namespace B { ... } }`` and C++17
``namespace A::B``).
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.testness import test_only_namespaces

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.l3_metrics._cfamily import namespace_name
from ai_council_plugins.l3_metrics._treesitter_base import (
    find_child,
    parse_source,
)

from ._common import (
    add_namespace_with_ancestors,
    build_directory_nodes,
    build_file_nodes,
)

if TYPE_CHECKING:
    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext

_CPP_SUFFIXES = frozenset({".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h"})

# Container nodes to descend into for namespace collection — includes the
# preprocessor wrappers produced by ``#ifndef`` include guards.
_NS_RECURSE_TYPES = frozenset({
    "translation_unit", "declaration_list", "linkage_specification",
    "preproc_ifdef", "preproc_if", "preproc_else", "preproc_elif", "preproc_def",
})


class CppStructurePlugin:
    """L1 Structure analysis for C++ projects."""

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.CPP:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        cpp_files = [f for f in context.files if f.suffix in _CPP_SUFFIXES]
        meta = _build_all_cpp_nodes(cpp_files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure", language=Language.CPP,
            nodes=nodes, edges=edges, metadata=meta,
        )


def _build_all_cpp_nodes(
    cpp_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict:
    pid, pp = context.project_id, context.project_path
    build_directory_nodes(cpp_files, pid, pp, nodes, edges)
    build_file_nodes(cpp_files, pid, pp, "cpp", nodes, edges)

    file_fqns: dict[str, str] = {}
    file_namespaces: dict[str, list[str]] = {}
    all_namespaces: set[str] = set()

    for file_path in cpp_files:
        rel = str(file_path.relative_to(pp))
        cppfile_fqn = f"{pid}::cpp_file/{rel}"
        file_fqns[rel] = cppfile_fqn
        nodes.append(NodeData(
            fqn=cppfile_fqn, label="CppFile",
            properties={"name": file_path.name, "qualified_name": rel, "path": rel},
        ))
        edges.append(EdgeData(
            source_fqn=cppfile_fqn,
            target_fqn=f"{pid}::file/{rel}",
            edge_type="MAPPED_TO",
            properties={"rule": "single_file"},
        ))
        namespaces = _collect_file_namespaces(file_path)
        file_namespaces[rel] = namespaces
        for ns in namespaces:
            add_namespace_with_ancestors(ns, all_namespaces)

    namespace_fqns = _build_namespace_nodes(
        all_namespaces, file_namespaces, pid, nodes, edges,
    )
    return {
        "namespace_fqns": namespace_fqns,
        "file_fqns": file_fqns,
        "file_namespaces": file_namespaces,
    }


def _collect_file_namespaces(file_path: Path) -> list[str]:
    """Collect dotted namespace names (with nesting) from a C++ file."""
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    root = parse_source(source.encode("utf-8"), "cpp").root_node
    found: list[str] = []
    _walk_namespaces(root, "", found)
    return found


def _walk_namespaces(node: Node, scope: str, found: list[str]) -> None:
    for child in node.children:
        if child.type == "namespace_definition":
            name = namespace_name(child)
            new_scope = f"{scope}.{name}" if scope and name else (name or scope)
            if new_scope:
                found.append(new_scope)
            body = find_child(child, "declaration_list")
            if body is not None:
                _walk_namespaces(body, new_scope, found)
        elif child.type in _NS_RECURSE_TYPES:
            _walk_namespaces(child, scope, found)


def _build_namespace_nodes(
    all_namespaces: set[str],
    file_namespaces: dict[str, list[str]],
    project_id: str,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    namespace_fqns: dict[str, str] = {}
    test_namespaces = test_only_namespaces([
        (rel, ns)
        for rel, ns_list in file_namespaces.items()
        for ns in ns_list
    ])
    for ns in sorted(all_namespaces):
        ns_fqn = f"{project_id}::cpp_namespace/{ns}"
        namespace_fqns[ns] = ns_fqn
        properties: dict[str, object] = {"name": ns, "qualified_name": ns}
        if ns in test_namespaces:
            properties["is_test"] = True
        nodes.append(NodeData(
            fqn=ns_fqn, label="CppNamespace",
            properties=properties,
        ))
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
    return namespace_fqns
