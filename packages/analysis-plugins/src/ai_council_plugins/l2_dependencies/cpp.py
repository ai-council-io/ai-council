"""L2 Dependencies plugin for C++ — #include edges + namespace coupling.

``#include`` builds file→file IMPORTS edges; namespace→namespace DEPENDS_ON
is inferred from the namespaces declared in the including vs included files
(L1 ``file_namespaces`` metadata).
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language
from ai_council_plugins.hookspecs import hookimpl

from ._common import append_depends_on_edges, compute_coupling_metrics, test_marked_fqns
from ._include import parse_includes, resolve_include

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_CPP_SUFFIXES = frozenset({".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h"})


class CppDependencyPlugin:
    """L2 Dependency analysis for C++ projects."""

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.CPP:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies", language=Language.CPP,
                errors=["L1_structure results not available"],
            )
        return _run_cpp_dependencies(context, l1_result)


def _run_cpp_dependencies(context: AnalysisContext, l1_result: AnalysisResult) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))
    namespace_fqns: dict[str, str] = dict(l1_result.metadata.get("namespace_fqns", {}))
    file_namespaces: dict[str, list[str]] = dict(l1_result.metadata.get("file_namespaces", {}))
    relpaths = list(file_fqns.keys())

    edges: list[EdgeData] = []
    ns_deps: dict[tuple[str, str], int] = defaultdict(int)

    for file_path in context.files:
        if file_path.suffix not in _CPP_SUFFIXES:
            continue
        rel = str(file_path.relative_to(context.project_path))
        source_fqn = file_fqns.get(rel)
        if not source_fqn:
            continue
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        for path, is_system in parse_includes(source):
            resolved = None if is_system else resolve_include(path, relpaths)
            if resolved:
                target_fqn = file_fqns[resolved]
                internal = True
            else:
                target_fqn = f"external::cpp_file/{path}"
                internal = False
            edges.append(EdgeData(
                source_fqn=source_fqn, target_fqn=target_fqn, edge_type="IMPORTS",
                properties={
                    "import_name": path, "is_external": not internal,
                    "is_system": is_system,
                },
            ))
            if resolved:
                _track_ns_deps(rel, resolved, file_namespaces, namespace_fqns, ns_deps)

    append_depends_on_edges(edges, ns_deps)
    nodes = compute_coupling_metrics(
        ns_deps, set(namespace_fqns.values()), "CppNamespace",
        test_fqns=test_marked_fqns(l1_result),
        partial_scope=context.affected_scope is not None,
    )
    return AnalysisResult(
        layer="L2_dependencies", language=Language.CPP, nodes=nodes, edges=edges,
        metadata={"namespace_dependencies": {f"{s}->{t}": c for (s, t), c in ns_deps.items()}},
    )


def _track_ns_deps(
    src_rel: str,
    tgt_rel: str,
    file_namespaces: dict[str, list[str]],
    namespace_fqns: dict[str, str],
    ns_deps: dict[tuple[str, str], int],
) -> None:
    for s in file_namespaces.get(src_rel, []):
        for t in file_namespaces.get(tgt_rel, []):
            if s != t and s in namespace_fqns and t in namespace_fqns:
                ns_deps[(namespace_fqns[s], namespace_fqns[t])] += 1
