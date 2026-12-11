"""L3 Metrics plugin for C# — classes, methods, complexity, call edges (tree-sitter).

Types are named by the namespace blocks they sit in (nested and file-scoped) and their enclosing
types; base types and calls resolve by the compiler's own name lookup (`_csharp_names`, ADR-158).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._common import avg_complexity, is_get_set_accessor
from ._csharp_names import CsCallFacts, CsNames, csharp_declarations, csharp_member_names
from ._treesitter_base import (
    compute_cognitive,
    compute_cyclomatic,
    count_parameters,
    declaration_loc,
    effective_loc,
    find_child,
    find_children,
    node_text,
    parse_source,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext

# Tree-sitter type-declaration node -> (is_interface, is_enum, is_record, is_struct)
_TYPE_DECL_KINDS: dict[str, tuple[bool, bool, bool, bool]] = {
    "class_declaration":     (False, False, False, False),
    "interface_declaration": (True,  False, False, False),
    "record_declaration":    (False, False, True,  False),
    "enum_declaration":      (False, True,  False, False),
    "struct_declaration":    (False, False, False, True),
}

_NAME_NODE_TYPES = ("identifier", "qualified_name", "generic_name")


class CSharpMetricsPlugin:
    """L3 Code Metrics analysis for C# projects."""

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.CSHARP:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics",
                language=Language.CSHARP,
                errors=["L1_structure results not available"],
            )
        return _run_csharp_metrics(context, l1_result)


def _run_csharp_metrics(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))

    analyses = _first_pass(context, file_fqns)
    nodes = _one_row_per_class([node for a in analyses for node in a.nodes])
    edges = [edge for a in analyses for edge in a.edges]

    names = CsNames(context.project_id, [a.calls for a in analyses if a.calls is not None])
    edges.extend(names.inheritance_edges())
    calls = names.resolve_calls()
    edges.extend(calls.edges)
    for node in nodes:
        if node.label == "Function":
            sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
            node.properties["call_sites"] = sites
            node.properties["calls_resolved"] = resolved

    class_fqns: dict[str, str] = {}
    for a in analyses:
        class_fqns.update(a.class_fqns)

    return AnalysisResult(
        layer="L3_metrics", language=Language.CSHARP,
        nodes=nodes, edges=edges,
        metadata={"class_fqns": class_fqns, "calls": calls.metadata()},
    )


def _one_row_per_class(nodes: list[NodeData]) -> list[NodeData]:
    """One Class row for a type its parts declare in several places — `partial class`, the parts in
    one or many files: the first part's place (in path order), the members, lines and public fields of
    all, its bases and attributes from every part, and `declarations` / `file_paths` naming them.
    Measured 2026-10-01: v2rayN 16 rows of two classes written into one node each, the last part's.

    A file analysed alone by the edit hook sees only its own parts: the node describes them until the
    next full analysis."""
    parts: dict[str, list[NodeData]] = {}
    for node in nodes:
        if node.label == "Class":
            parts.setdefault(node.fqn, []).append(node)
    result: list[NodeData] = []
    written: set[str] = set()
    for node in nodes:
        if node.label != "Class":
            result.append(node)
        elif node.fqn not in written:  # where its first part was
            written.add(node.fqn)
            rows = parts[node.fqn]
            result.append(node if len(rows) == 1 else _merged_class(sorted(rows, key=_part_order)))
    return result


def _part_order(row: NodeData) -> tuple[str, int]:
    return str(row.properties["file_path"]), int(str(row.properties["start_line"]))


def _count(row: NodeData, key: str) -> int:
    return int(str(row.properties[key]))


def _listed(rows: list[NodeData], key: str) -> list[str]:
    return list(dict.fromkeys(item for row in rows for item in json.loads(str(row.properties[key]))))


def _merged_class(rows: list[NodeData]) -> NodeData:
    first = dict(rows[0].properties)
    methods = sum(_count(r, "methods_count") for r in rows)
    weighted = sum(float(str(r.properties["complexity_avg"])) * _count(r, "methods_count") for r in rows)
    first.update({
        "methods_count": methods,
        "complexity_avg": round(weighted / methods, 2) if methods else 0.0,
        "loc": sum(_count(r, "loc") for r in rows),
        "public_attributes_count": sum(_count(r, "public_attributes_count") for r in rows),
        "is_abstract": any(r.properties["is_abstract"] for r in rows),
        "decorators": json.dumps(_listed(rows, "decorators")),
        "base_names": json.dumps(_listed(rows, "base_names")),
        "declarations": len(rows),
        "file_paths": json.dumps(sorted({str(r.properties["file_path"]) for r in rows})),
    })
    return NodeData(fqn=rows[0].fqn, label="Class", properties=first)


class _FileAnalysis:
    __slots__ = ("nodes", "edges", "class_fqns", "calls")

    def __init__(self) -> None:
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.calls: CsCallFacts | None = None


def _first_pass(context: AnalysisContext, file_fqns: dict[str, str]) -> list[_FileAnalysis]:
    analyses: list[_FileAnalysis] = []
    for file_path in context.files:
        if file_path.suffix != ".cs":
            continue
        analysis = _analyze_file(file_path, context, file_fqns)
        if analysis is not None:
            analyses.append(analysis)
    return analyses


def _analyze_file(
    file_path: Path,
    context: AnalysisContext,
    file_fqns: dict[str, str],
) -> _FileAnalysis | None:
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    rel_path_str = str(file_path.relative_to(context.project_path))
    file_fqn = file_fqns.get(rel_path_str)
    if not file_fqn:
        return None

    root = parse_source(source.encode("utf-8"), "csharp").root_node
    analysis = _FileAnalysis()
    declarations, global_usings = csharp_declarations(root, rel_path_str)
    for decl, dotted, _enclosing, _names in declarations:
        _process_type(decl, dotted, context.project_id, file_fqn, rel_path_str, analysis)
    analysis.calls = CsCallFacts(rel_path_str, context.project_id, declarations, global_usings)

    analysis.nodes.append(NodeData(
        fqn=f"{context.project_id}::file/{rel_path_str}", label="File",
        properties={"effective_loc": effective_loc(root), "path": rel_path_str},
    ))
    return analysis


def _process_type(
    decl: Node,
    cls_dotted: str,
    project_id: str,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> None:
    is_interface, is_enum, is_record, is_struct = _TYPE_DECL_KINDS[decl.type]
    cls_name = cls_dotted.rsplit(".", 1)[-1]
    cls_fqn = f"{project_id}::csharp_class/{cls_dotted}"
    analysis.class_fqns[cls_name] = cls_fqn

    modifiers = _modifiers(decl)
    is_abstract = is_interface or "abstract" in modifiers
    body = find_child(decl, "declaration_list")
    methods = _parse_methods(body, project_id, cls_dotted, cls_fqn, file_path_str, analysis)
    base_names = _base_names(decl)

    analysis.nodes.append(NodeData(
        fqn=cls_fqn, label="Class",
        properties={
            "name": cls_name, "language": "csharp",
            "is_abstract": is_abstract, "is_interface": is_interface,
            "is_trait": False, "is_enum": is_enum,
            "is_record": is_record, "is_struct": is_struct,
            "methods_count": len(methods),
            "complexity_avg": avg_complexity(methods),
            "loc": declaration_loc(decl),
            "start_line": decl.start_point[0] + 1,
            "end_line": decl.end_point[0] + 1,
            "file_path": file_path_str,
            "decorators": json.dumps(_attributes(decl)),
            "base_names": json.dumps(base_names),
            "public_attributes_count": _count_public_attributes(body),
        },
    ))
    analysis.edges.append(EdgeData(file_fqn, cls_fqn, "DEFINES"))
    physical = f"{project_id}::file/{file_path_str}"
    if physical != file_fqn:
        analysis.edges.append(EdgeData(physical, cls_fqn, "DEFINES"))


def _parse_methods(
    body: Node | None,
    project_id: str,
    cls_dotted: str,
    cls_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> list[NodeData]:
    if body is None:
        return []
    methods: list[NodeData] = []
    # An overload, a constructor of several and an explicit interface implementation are nodes of their
    # own (`_csharp_names.csharp_member_names`, which the resolver names its targets with too).
    local_names = csharp_member_names(body.children)
    for meth in find_children(body, "method_declaration", "constructor_declaration"):
        # The `name` field: the first identifier of a method is its return type when that is a class
        # (`public Repo Make()`), and 322 of v2rayN's 1 353 methods were named after it.
        name_node = meth.child_by_field_name("name")
        if meth.id not in local_names or name_node is None:
            continue
        name = node_text(name_node)
        func_fqn = f"{project_id}::csharp_function/{cls_dotted}.{local_names[meth.id]}"
        node = _build_method_node(meth, name, func_fqn, file_path_str)
        analysis.nodes.append(node)
        methods.append(node)
        analysis.edges.append(EdgeData(cls_fqn, func_fqn, "HAS_METHOD"))
    return methods


def _build_method_node(
    meth: Node, name: str, func_fqn: str, file_path_str: str,
) -> NodeData:
    modifiers = _modifiers(meth)
    visibility = _visibility(modifiers)
    params_node = find_child(meth, "parameter_list")
    body = find_child(meth, "block")
    is_abstract = "abstract" in modifiers
    if body is not None and not is_abstract:
        cyclomatic = compute_cyclomatic(body, "csharp")
        cognitive = compute_cognitive(body)
    else:
        cyclomatic, cognitive = 1, 0
    loc = declaration_loc(meth)
    return NodeData(
        fqn=func_fqn, label="Function",
        properties={
            "name": name, "language": "csharp",
            "is_method": True, "is_async": "async" in modifiers,
            "is_static": "static" in modifiers,
            "is_private": visibility == "private" or name.startswith("_"),
            "is_abstract": is_abstract, "visibility": visibility,
            "params_count": count_parameters(params_node), "loc": loc,
            "cyclomatic_complexity": cyclomatic,
            "cognitive_complexity": cognitive,
            "signature": f"{name}{node_text(params_node) if params_node else '()'}",
            "start_line": meth.start_point[0] + 1,
            "end_line": meth.end_point[0] + 1,
            "file_path": file_path_str,
            "is_accessor": is_get_set_accessor(name, cyclomatic, loc),
        },
    )


# ---------------------------------------------------------------------------
# Node helpers
# ---------------------------------------------------------------------------


def _modifiers(decl: Node) -> set[str]:
    return {node_text(m).strip() for m in find_children(decl, "modifier")}


def _visibility(modifiers: set[str]) -> str:
    for vis in ("public", "private", "protected", "internal"):
        if vis in modifiers:
            return vis
    return "internal"  # C# default for type members


def _base_names(decl: Node) -> list[str]:
    base_list = find_child(decl, "base_list")
    if base_list is None:
        return []
    names: list[str] = []
    for n in find_children(base_list, *_NAME_NODE_TYPES):
        text = node_text(n).split("<")[0]
        names.append(text.split(".")[-1])
    return names


def _attributes(decl: Node) -> list[str]:
    names: list[str] = []
    for attr_list in find_children(decl, "attribute_list"):
        for attr in find_children(attr_list, "attribute"):
            ident = find_child(attr, "identifier") or find_child(attr, "qualified_name")
            if ident:
                names.append(node_text(ident).split(".")[-1])
    return names


def _count_public_attributes(body: Node | None) -> int:
    """Count public properties + public fields (non-underscore names)."""
    if body is None:
        return 0
    count = 0
    for prop in find_children(body, "property_declaration"):
        if "public" in _modifiers(prop):
            name = find_child(prop, "identifier")
            if name and not node_text(name).startswith("_"):
                count += 1
    for field in find_children(body, "field_declaration"):
        if "public" not in _modifiers(field):
            continue
        var_decl = find_child(field, "variable_declaration")
        if var_decl is None:
            continue
        for declarator in find_children(var_decl, "variable_declarator"):
            ident = find_child(declarator, "identifier")
            if ident and not node_text(ident).startswith("_"):
                count += 1
    return count
