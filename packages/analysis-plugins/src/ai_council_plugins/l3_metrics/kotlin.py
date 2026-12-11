"""L3 Metrics plugin for Kotlin — classes, objects, functions (tree-sitter), and the supertypes and
calls that name one declaration by kotlinc's own rules (`_kotlin_names`, ADR-158).

Kotlin differs from Java structurally: ``if``/``when`` are expressions, classes
and interfaces share ``class_declaration`` (distinguished by keyword),
``object`` declarations are singletons, supertypes are a single unified
``delegation_specifier`` list (a ``constructor_invocation`` is a superclass →
INHERITS; a bare ``user_type`` is an interface → IMPLEMENTS), and top-level
functions live directly under the file.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._common import avg_complexity, is_get_set_accessor
from ._identity import one_row_per_entity
from ._kotlin_names import KtCallFacts, KtNames, function_name, kotlin_member_names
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

_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*$", re.MULTILINE)

_TYPE_DECL_TYPES = ("class_declaration", "object_declaration")
_BODY_TYPES = ("class_body", "enum_class_body")


class KotlinMetricsPlugin:
    """L3 Code Metrics analysis for Kotlin projects."""

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.KOTLIN:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics",
                language=Language.KOTLIN,
                errors=["L1_structure results not available"],
            )
        return _run_kotlin_metrics(context, l1_result)


def _run_kotlin_metrics(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))

    analyses = _first_pass(context, file_fqns)
    nodes = one_row_per_entity(node for a in analyses for node in a.nodes)
    edges = [edge for a in analyses for edge in a.edges]

    names = KtNames(context.project_id, [a.calls for a in analyses if a.calls is not None])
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
        layer="L3_metrics", language=Language.KOTLIN,
        nodes=nodes, edges=edges,
        metadata={"class_fqns": class_fqns, "calls": calls.metadata()},
    )


class _FileAnalysis:
    __slots__ = ("pkg_dotted", "nodes", "edges", "class_fqns", "calls")

    def __init__(self, pkg_dotted: str) -> None:
        self.pkg_dotted = pkg_dotted
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.calls: KtCallFacts | None = None


def _first_pass(context: AnalysisContext, file_fqns: dict[str, str]) -> list[_FileAnalysis]:
    analyses: list[_FileAnalysis] = []
    for file_path in context.files:
        if file_path.suffix != ".kt":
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

    pkg_match = _PACKAGE_RE.search(source)
    pkg_dotted = pkg_match.group(1) if pkg_match else ""
    rel_path_str = str(file_path.relative_to(context.project_path))
    file_fqn = file_fqns.get(rel_path_str)
    if not file_fqn:
        return None

    root = parse_source(source.encode("utf-8"), "kotlin").root_node
    analysis = _FileAnalysis(pkg_dotted)

    _walk_file(root, context.project_id, pkg_dotted, file_fqn, rel_path_str, analysis)

    analysis.nodes.append(NodeData(
        fqn=f"{context.project_id}::file/{rel_path_str}", label="File",
        properties={"effective_loc": effective_loc(root), "path": rel_path_str},
    ))
    analysis.calls = KtCallFacts(rel_path_str, pkg_dotted, context.project_id, root)
    return analysis


def _walk_file(
    root: Node,
    project_id: str,
    pkg_dotted: str,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> None:
    """Walk the file top level: types plus Kotlin's top-level functions."""
    top_level = kotlin_member_names(root.children)
    for child in root.children:
        if child.type in _TYPE_DECL_TYPES:
            _process_type(child, project_id, pkg_dotted, file_fqn, file_path_str, analysis)
        elif child.id in top_level:
            _process_top_level_function(
                child, top_level[child.id], project_id, pkg_dotted, file_fqn, file_path_str, analysis)


def _process_top_level_function(
    fn: Node,
    local: str,
    project_id: str,
    scope_dotted: str,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> None:
    """`local` is the function's name at the file's top level — `name@hash` for an overload."""
    name = function_name(fn)
    dotted = f"{scope_dotted}.{local}" if scope_dotted else local
    func_fqn = f"{project_id}::kotlin_function/{dotted}"
    node = _build_function_node(fn, name, func_fqn, file_path_str, is_method=False)
    analysis.nodes.append(node)
    analysis.edges.append(EdgeData(file_fqn, func_fqn, "DEFINES"))


def _process_type(
    decl: Node,
    project_id: str,
    scope_dotted: str,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> str:
    is_interface = _has_keyword(decl, "interface")
    is_enum = _has_keyword(decl, "enum") or find_child(decl, "enum_class_body") is not None
    modifiers = _modifier_words(decl)
    is_data = "data" in modifiers
    is_object = decl.type == "object_declaration"

    name_node = find_child(decl, "type_identifier")
    cls_name = node_text(name_node) if name_node else "<anonymous>"
    cls_dotted = f"{scope_dotted}.{cls_name}" if scope_dotted else cls_name
    cls_fqn = f"{project_id}::kotlin_class/{cls_dotted}"
    analysis.class_fqns[cls_name] = cls_fqn

    is_abstract = is_interface or "abstract" in modifiers
    body = _find_body(decl)
    methods = _parse_methods(body, project_id, cls_dotted, cls_fqn, file_path_str, analysis)

    analysis.nodes.append(NodeData(
        fqn=cls_fqn, label="Class",
        properties={
            "name": cls_name, "language": "kotlin",
            "is_abstract": is_abstract, "is_interface": is_interface,
            "is_trait": False, "is_enum": is_enum,
            # A Kotlin ``data class`` is a value type analogous to a record.
            "is_record": is_data, "is_struct": False,
            "is_object": is_object,
            "methods_count": len(methods),
            "complexity_avg": avg_complexity(methods),
            "loc": declaration_loc(decl),
            "start_line": decl.start_point[0] + 1,
            "end_line": decl.end_point[0] + 1,
            "file_path": file_path_str,
            "decorators": json.dumps(_annotations(decl)),
            "base_names": json.dumps([n for n, _ in _supertypes(decl)]),
            "public_attributes_count": _count_public_properties(decl, body),
        },
    ))
    analysis.edges.append(EdgeData(file_fqn, cls_fqn, "DEFINES"))
    physical = f"{project_id}::file/{file_path_str}"
    if physical != file_fqn:
        analysis.edges.append(EdgeData(physical, cls_fqn, "DEFINES"))

    # Recurse into the body for nested types.
    if body is not None:
        for child in body.children:
            if child.type in _TYPE_DECL_TYPES:
                _process_type(
                    child, project_id, cls_dotted, file_fqn, file_path_str, analysis)
    return cls_dotted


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
    # An overload is a node of its own (`_kotlin_names.kotlin_member_names`, which the resolver names
    # its targets with too).
    local_names = kotlin_member_names(body.children)
    for meth in find_children(body, "function_declaration"):
        if meth.id not in local_names:
            continue
        name = function_name(meth)
        func_fqn = f"{project_id}::kotlin_function/{cls_dotted}.{local_names[meth.id]}"
        node = _build_function_node(meth, name, func_fqn, file_path_str, is_method=True)
        analysis.nodes.append(node)
        methods.append(node)
        analysis.edges.append(EdgeData(cls_fqn, func_fqn, "HAS_METHOD"))
    return methods


def _build_function_node(
    fn: Node, name: str, func_fqn: str, file_path_str: str, *, is_method: bool,
) -> NodeData:
    modifiers = _modifier_words(fn)
    visibility = _visibility(modifiers)
    params_node = find_child(fn, "function_value_parameters")
    body = find_child(fn, "function_body")
    is_abstract = "abstract" in modifiers or body is None
    if body is not None:
        cyclomatic = compute_cyclomatic(body, "kotlin")
        cognitive = compute_cognitive(body)
    else:
        cyclomatic, cognitive = 1, 0
    loc = declaration_loc(fn)
    return NodeData(
        fqn=func_fqn, label="Function",
        properties={
            "name": name, "language": "kotlin",
            "is_method": is_method, "is_async": "suspend" in modifiers,
            "is_static": False,
            "is_private": visibility == "private" or name.startswith("_"),
            "is_abstract": is_abstract, "visibility": visibility,
            "params_count": count_parameters(params_node), "loc": loc,
            "cyclomatic_complexity": cyclomatic,
            "cognitive_complexity": cognitive,
            "signature": f"{name}{node_text(params_node) if params_node else '()'}",
            "start_line": fn.start_point[0] + 1,
            "end_line": fn.end_point[0] + 1,
            "file_path": file_path_str,
            "is_accessor": is_get_set_accessor(name, cyclomatic, loc),
        },
    )


# ---------------------------------------------------------------------------
# Node helpers
# ---------------------------------------------------------------------------


def _find_body(decl: Node) -> Node | None:
    for body_type in _BODY_TYPES:
        body = find_child(decl, body_type)
        if body is not None:
            return body
    return None


def _has_keyword(decl: Node, keyword: str) -> bool:
    return any(c.type == keyword for c in decl.children)


def _modifier_words(decl: Node) -> set[str]:
    """Collect keyword tokens from the ``modifiers`` node (class/function/visibility
    /inheritance modifiers), excluding annotations."""
    mods = find_child(decl, "modifiers")
    if mods is None:
        return set()
    words: set[str] = set()
    for child in mods.children:
        if child.type == "annotation":
            continue
        words.add(node_text(child).strip())
    return words


def _visibility(modifiers: set[str]) -> str:
    for vis in ("private", "protected", "internal"):
        if vis in modifiers:
            return vis
    return "public"  # Kotlin default


def _supertypes(decl: Node) -> list[tuple[str, str]]:
    """Return (type_name, edge_type) for each supertype.

    A ``constructor_invocation`` (``Base()``) is a superclass → INHERITS; a bare
    ``user_type`` is an interface → IMPLEMENTS.
    """
    result: list[tuple[str, str]] = []
    for spec in find_children(decl, "delegation_specifier"):
        ctor = find_child(spec, "constructor_invocation")
        if ctor is not None:
            name = _first_type_name(ctor)
            if name:
                result.append((name, "INHERITS"))
            continue
        user_type = find_child(spec, "user_type")
        if user_type is not None:
            name = _type_ident_text(user_type)
            if name:
                result.append((name, "IMPLEMENTS"))
    return result


def _first_type_name(node: Node) -> str | None:
    user_type = find_child(node, "user_type")
    return _type_ident_text(user_type) if user_type is not None else None


def _type_ident_text(user_type: Node) -> str | None:
    ident = find_child(user_type, "type_identifier")
    return node_text(ident) if ident is not None else None


def _annotations(decl: Node) -> list[str]:
    """Annotation names on a declaration (``@Entity`` -> ``Entity``)."""
    mods = find_child(decl, "modifiers")
    if mods is None:
        return []
    names: list[str] = []
    for ann in find_children(mods, "annotation"):
        ctor = find_child(ann, "constructor_invocation")
        target = ctor if ctor is not None else ann
        name = _first_type_name(target)
        if name:
            names.append(name)
    return names


def _count_public_properties(decl: Node, body: Node | None) -> int:
    """Count public properties: primary-constructor ``val``/``var`` params
    (public by default) plus ``property_declaration`` members without a
    private/protected modifier."""
    count = 0
    ctor = find_child(decl, "primary_constructor")
    if ctor is not None:
        for cp in find_children(ctor, "class_parameter"):
            if find_child(cp, "binding_pattern_kind") is not None:
                count += 1
    if body is not None:
        for prop in find_children(body, "property_declaration"):
            mods = _modifier_words(prop)
            if "private" not in mods and "protected" not in mods:
                count += 1
    return count
