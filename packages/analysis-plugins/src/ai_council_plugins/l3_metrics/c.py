"""L3 Metrics plugin for C — struct/union/enum as classes, functions, metrics, call edges.

C entities are file-scoped (no namespaces): the dotted scope prefix is the
file's project-relative path, which keeps FQNs unique across the project.
Call edges follow the translation unit and the linker (`_c_names`, ADR-158).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._c_names import CFileFacts, CNames
from ._cfamily import analyze_cfamily_file

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_C_SUFFIXES = frozenset({".c", ".h"})


class CMetricsPlugin:
    """L3 Code Metrics analysis for C projects."""

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.C:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics", language=Language.C,
                errors=["L1_structure results not available"],
            )
        return _run_c_metrics(context, l1_result)


def _run_c_metrics(context: AnalysisContext, l1_result: AnalysisResult) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    class_fqns: dict[str, str] = {}
    facts: list[CFileFacts] = []

    for file_path in context.files:
        if file_path.suffix not in _C_SUFFIXES:
            continue
        rel = str(file_path.relative_to(context.project_path))
        file_fqn = file_fqns.get(rel)
        if not file_fqn:
            continue
        try:
            source = file_path.read_bytes()
        except OSError:
            continue
        analysis = analyze_cfamily_file(
            source, lang="c", layer="c", project_id=context.project_id,
            file_fqn=file_fqn, file_path_str=rel, base_scope=rel,
        )
        nodes.extend(analysis.nodes)
        edges.extend(analysis.edges)
        class_fqns.update(analysis.class_fqns)
        facts.append(CFileFacts(rel, analysis.root))

    functions = {node.fqn for node in nodes if node.label == "Function"}
    calls = CNames(
        context.project_id, context.project_path, facts, functions, project_files=file_fqns.keys(),
    ).resolve_calls()
    edges.extend(calls.edges)
    for node in nodes:
        if node.label == "Function":
            sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
            node.properties["call_sites"] = sites
            node.properties["calls_resolved"] = resolved

    return AnalysisResult(
        layer="L3_metrics", language=Language.C, nodes=nodes, edges=edges,
        metadata={"class_fqns": class_fqns, "calls": calls.metadata()},
    )
