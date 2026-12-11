"""L3 Metrics plugin for C++ — classes/structs, methods, complexity, call edges.

A method defined outside its class (`void Cart::add(int x) { ... }`) and a class defined outside its
enclosing class (`struct Widget::Impl { ... };`) are named by C++'s lookup of the qualifier, and each
function is one node: the definition's when there is one (`_one_node_per_function`). Bases and call
edges follow the translation unit and C++'s name lookup (`_cpp_names`, ADR-158).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._cfamily import CFamilyAnalysis, analyze_cfamily_file
from ._common import avg_complexity
from ._cpp_names import CppNames
from ._identity import one_row_per_entity

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_CPP_SUFFIXES = frozenset({".cpp", ".cc", ".cxx", ".c++", ".hpp", ".hh", ".hxx", ".h"})


class CppMetricsPlugin:
    """L3 Code Metrics analysis for C++ projects."""

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.CPP:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics", language=Language.CPP,
                errors=["L1_structure results not available"],
            )
        return _run_cpp_metrics(context, l1_result)


def _run_cpp_metrics(context: AnalysisContext, l1_result: AnalysisResult) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))
    namespace_fqns: dict[str, str] = dict(l1_result.metadata.get("namespace_fqns", {}))

    analyses: list[CFamilyAnalysis] = []
    for file_path in context.files:
        if file_path.suffix not in _CPP_SUFFIXES:
            continue
        rel = str(file_path.relative_to(context.project_path))
        file_fqn = file_fqns.get(rel)
        if not file_fqn:
            continue
        try:
            source = file_path.read_bytes()
        except OSError:
            continue
        analyses.append(analyze_cfamily_file(
            source, lang="cpp", layer="cpp", project_id=context.project_id,
            file_fqn=file_fqn, file_path_str=rel, base_scope="",
        ))

    names = CppNames(context.project_id, context.project_path, analyses, project_files=file_fqns.keys())
    names.name_qualified()
    nodes, edges = _one_node_per_function(analyses)
    nodes = one_row_per_entity(nodes)  # a class two programs of the tree define
    edges.extend(names.inheritance_edges())
    edges.extend(_namespace_contains_classes(nodes, namespace_fqns))

    functions = {node.fqn for node in nodes if node.label == "Function"}
    calls = names.resolve_calls(functions)
    edges.extend(calls.edges)
    for node in nodes:
        if node.label == "Function":
            sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
            node.properties["call_sites"] = sites
            node.properties["calls_resolved"] = resolved

    class_fqns = {name: fqn for analysis in analyses for name, fqn in analysis.class_fqns.items()}
    return AnalysisResult(
        layer="L3_metrics", language=Language.CPP, nodes=nodes, edges=edges,
        metadata={"class_fqns": class_fqns, "calls": calls.metadata()},
    )


def _one_node_per_function(analyses: list[CFamilyAnalysis]) -> tuple[list[NodeData], list[EdgeData]]:
    """One Function node per FQN: a method declared in its class and defined in a source file is one node,
    named alike (`_cpp_names.CppNames._name_definition` finds the declaration by its parameter types),
    while each overload has an fqn of its own (`_cfamily.cpp_parameter_types`). The first definition with
    a body wins over a declaration, whatever the file order; a class's complexity is then read from the
    nodes that stay (whether it is abstract, from its own declarations: `= 0`)."""
    defined = {id(d.data) for analysis in analyses for d in analysis.definitions}
    chosen: dict[str, NodeData] = {}
    for analysis in analyses:
        for node in analysis.nodes:
            if node.label != "Function":
                continue
            known = chosen.get(node.fqn)
            if known is None or (id(known) not in defined and id(node) in defined):
                chosen[node.fqn] = node
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    seen_edges: set[tuple[str, str, str]] = set()
    placed: set[str] = set()
    for analysis in analyses:
        for node in analysis.nodes:
            if node.label == "Function":
                if chosen[node.fqn] is node and node.fqn not in placed:
                    placed.add(node.fqn)
                    nodes.append(node)
            else:
                nodes.append(node)
        for edge in analysis.edges:
            key = (edge.source_fqn, edge.target_fqn, edge.edge_type)
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append(edge)
    methods: dict[str, list[NodeData]] = {}
    for edge in edges:
        if edge.edge_type == "HAS_METHOD" and edge.target_fqn in chosen:
            methods.setdefault(edge.source_fqn, []).append(chosen[edge.target_fqn])
    for node in nodes:
        if node.label == "Class" and node.fqn in methods:
            node.properties["complexity_avg"] = avg_complexity(methods[node.fqn])
    return nodes, edges


def _namespace_contains_classes(
    nodes: list[NodeData],
    namespace_fqns: dict[str, str],
) -> list[EdgeData]:
    """Link CppNamespace → Class for classes declared inside a namespace."""
    edges: list[EdgeData] = []
    for node in nodes:
        if node.label != "Class":
            continue
        path = node.fqn.split("/", 1)[-1]
        parts = path.rsplit(".", 1)
        if len(parts) == 2 and parts[0] in namespace_fqns:
            edges.append(EdgeData(namespace_fqns[parts[0]], node.fqn, "CONTAINS"))
    return edges
