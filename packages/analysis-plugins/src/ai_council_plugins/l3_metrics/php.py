"""L3 Metrics plugin for PHP — classes, functions, complexity metrics, call edges.

Uses tree-sitter for accurate AST parsing (replaces regex-based approach). Every class-like type and
every function a file declares becomes a node — at the top level, inside a braced `namespace X { }`,
under an `if` — each named by the namespace block it sits in. Base classes, interfaces, traits and
calls resolve by PHP's own name rules (`_php_names`, ADR-158).
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.php_namespace import php_file_namespace

from ._identity import one_row_per_entity
from ._php_names import TYPE_DECLARATIONS, PhpCallFacts, PhpNames, PhpScope, php_declarations, php_entity_name
from ._treesitter_base import (
    compute_cognitive,
    compute_cyclomatic,
    count_parameters,
    declaration_loc,
    effective_loc,
    find_child,
    find_children,
    has_child,
    node_text,
    parse_source,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext


class PHPMetricsPlugin:
    """L3 Code Metrics analysis for PHP projects.

    Uses tree-sitter for parsing. Creates:
      - Class nodes with metrics
      - Function nodes with metrics, methods and free functions
      - DEFINES, HAS_METHOD, INHERITS, IMPLEMENTS, USES_TRAIT, CALLS edges
    """

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.PHP:
            return None

        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics",
                language=Language.PHP,
                errors=["L1_structure results not available"],
            )

        return _run_php_metrics(context, l1_result)


def _run_php_metrics(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    """Execute the full PHP metrics pipeline."""
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))
    namespace_fqns: dict[str, str] = dict(l1_result.metadata.get("namespace_fqns", {}))

    file_analyses = _first_pass_analyze_files(context, file_fqns)
    nodes = one_row_per_entity(node for analysis in file_analyses for node in analysis.nodes)
    edges = [edge for analysis in file_analyses for edge in analysis.edges]

    names = PhpNames(context.project_id, [a.calls for a in file_analyses if a.calls is not None])
    edges.extend(names.inheritance_edges())
    calls = names.resolve_calls()
    edges.extend(calls.edges)
    for node in nodes:
        if node.label == "Function":
            sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
            node.properties["call_sites"] = sites
            node.properties["calls_resolved"] = resolved
    # A per-file run sees ONE file, and the stored metadata names every namespace of the project: a
    # sum written here would replace each namespace's with that file's (invariant 1,
    # `knowledge/decision/e147e8af…`).
    if context.affected_scope is None:
        nodes.extend(_compute_namespace_metrics(context.project_id, nodes, namespace_fqns))

    return AnalysisResult(
        layer="L3_metrics", language=Language.PHP,
        nodes=nodes, edges=edges,
        metadata={"class_fqns": _collect_class_fqns(file_analyses), "calls": calls.metadata()},
    )


def _collect_class_fqns(file_analyses: list[_FileAnalysis]) -> dict[str, str]:
    """Merge class FQN maps from all file analyses."""
    result: dict[str, str] = {}
    for analysis in file_analyses:
        result.update(analysis.class_fqns)
    return result


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------


def _first_pass_analyze_files(
    context: AnalysisContext,
    file_fqns: dict[str, str],
) -> list[_FileAnalysis]:
    """Parse each PHP file into its nodes, edges and call facts."""
    file_analyses: list[_FileAnalysis] = []
    for file_path in context.files:
        if file_path.suffix != ".php":
            continue
        analysis = _analyze_single_php_file(file_path, context, file_fqns)
        if analysis is not None:
            file_analyses.append(analysis)
    return file_analyses


def _read_and_parse_php(file_path: Path) -> tuple[Node, str] | None:
    """Read and parse a PHP file: (root, the dotted namespace L1 keys the file by) or None."""
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    root = parse_source(source.encode("utf-8"), "php").root_node
    return root, (php_file_namespace(source) or "").replace("\\", ".")


def _analyze_single_php_file(
    file_path: Path,
    context: AnalysisContext,
    file_fqns: dict[str, str],
) -> _FileAnalysis | None:
    """Parse a single PHP file and return its analysis, or None if skipped."""
    parsed = _read_and_parse_php(file_path)
    if parsed is None:
        return None
    root, ns_dotted = parsed

    # L1 keys a file by its path (`php_namespace`).
    rel_path_str = str(file_path.relative_to(context.project_path))
    file_fqn = file_fqns.get(rel_path_str)
    if not file_fqn:
        return None

    analysis = _analyze_file(
        root=root, project_id=context.project_id, file_fqn=file_fqn, file_path_str=rel_path_str,
    )

    physical_file_fqn = f"{context.project_id}::file/{rel_path_str}"
    analysis.nodes.append(NodeData(
        fqn=physical_file_fqn, label="File",
        properties={"effective_loc": effective_loc(root), "path": rel_path_str},
    ))
    return analysis


class _FileAnalysis:
    __slots__ = ("nodes", "edges", "class_fqns", "calls")

    def __init__(self) -> None:
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.calls: PhpCallFacts | None = None


# ---------------------------------------------------------------------------
# File analysis via tree-sitter
# ---------------------------------------------------------------------------

# Map tree-sitter type-declaration node types to classification flags
_TYPE_DECL_KINDS: dict[str, tuple[bool, bool, bool, bool]] = {
    # (is_interface, is_trait, is_enum, force_abstract)
    "class_declaration":     (False, False, False, False),
    "interface_declaration": (True,  False, False, True),
    "trait_declaration":     (False, True,  False, False),
    "enum_declaration":      (False, False, True,  False),
}


def _analyze_file(
    *,
    root: Node,
    project_id: str,
    file_fqn: str,
    file_path_str: str,
) -> _FileAnalysis:
    """Analyze a single PHP file using its tree-sitter AST."""
    analysis = _FileAnalysis()
    declarations = php_declarations(root, file_path_str)
    for node, scope in declarations:
        if node.type in TYPE_DECLARATIONS:
            _process_type_declaration(node, project_id, scope, file_fqn, file_path_str, analysis)
        else:
            _process_function(node, project_id, scope, file_fqn, file_path_str, analysis)
    analysis.calls = PhpCallFacts(file_path_str, project_id, declarations)
    return analysis


def _process_function(
    fn: Node,
    project_id: str,
    scope: PhpScope,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> None:
    """A free function: a node its file defines, named by its namespace (`php_entity_name`)."""
    name_node = fn.child_by_field_name("name")
    if name_node is None:
        return
    name = node_text(name_node)
    fqn = f"{project_id}::php_function/{php_entity_name(scope, name)}"
    analysis.nodes.append(_build_method_node(fn, name, fqn, file_path_str, is_method=False))
    _add_defines_edges(analysis, file_fqn, fqn, project_id, file_path_str)


def _resolve_type_identity(
    decl_node: Node,
    project_id: str,
    scope: PhpScope,
) -> tuple[str, str, str, bool, bool, bool, bool] | None:
    """Resolve class name, FQN and type flags from a declaration node.

    Returns (cls_name, cls_fqn, cls_dotted, is_abstract, is_interface, is_trait, is_enum)
    or None if the declaration has no name.
    """
    is_interface, is_trait, is_enum, force_abstract = _TYPE_DECL_KINDS[decl_node.type]
    name_node = find_child(decl_node, "name")
    if not name_node:
        return None
    cls_name = node_text(name_node)
    is_abstract = force_abstract or has_child(decl_node, "abstract_modifier")
    cls_dotted = php_entity_name(scope, cls_name)
    cls_fqn = f"{project_id}::php_class/{cls_dotted}"
    return cls_name, cls_fqn, cls_dotted, is_abstract, is_interface, is_trait, is_enum


def _process_type_declaration(
    decl_node: Node,
    project_id: str,
    scope: PhpScope,
    file_fqn: str,
    file_path_str: str,
    analysis: _FileAnalysis,
) -> None:
    """Process a class/interface/trait/enum declaration node."""
    identity = _resolve_type_identity(decl_node, project_id, scope)
    if identity is None:
        return
    cls_name, cls_fqn, cls_dotted, is_abstract, is_interface, is_trait, is_enum = identity
    analysis.class_fqns[cls_name] = cls_fqn

    body_node = find_child(decl_node, "declaration_list")
    methods = _parse_methods(body_node, project_id, cls_dotted, cls_fqn, analysis, file_path_str)

    analysis.nodes.append(_build_class_node(
        decl_node, cls_fqn, cls_name, methods,
        is_abstract=is_abstract, is_interface=is_interface,
        is_trait=is_trait, is_enum=is_enum, file_path_str=file_path_str,
        base_names=_extract_base_names(decl_node),
        decorators=_extract_php_attributes(decl_node),
        public_attributes_count=_count_public_attributes(body_node),
    ))
    _add_defines_edges(analysis, file_fqn, cls_fqn, project_id, file_path_str)


def _class_properties(
    decl_node: Node,
    cls_name: str,
    methods: list[NodeData],
    *,
    is_abstract: bool,
    is_interface: bool,
    is_trait: bool,
    is_enum: bool,
    file_path_str: str,
    base_names: list[str],
    decorators: list[str],
    public_attributes_count: int,
) -> dict[str, object]:
    """Build the properties dict for a PHP Class node."""
    return {
        "name": cls_name, "language": "php",
        "is_abstract": is_abstract, "is_interface": is_interface,
        "is_trait": is_trait, "is_enum": is_enum,
        "methods_count": len(methods),
        "complexity_avg": _avg_complexity(methods),
        "loc": declaration_loc(decl_node),
        "start_line": decl_node.start_point[0] + 1,
        "end_line": decl_node.end_point[0] + 1,
        "file_path": file_path_str,
        "decorators": json.dumps(decorators),
        "base_names": json.dumps(base_names),
        "public_attributes_count": public_attributes_count,
    }


def _build_class_node(
    decl_node: Node,
    cls_fqn: str,
    cls_name: str,
    methods: list[NodeData],
    **kwargs: Any,  # noqa: ANN401  — passthrough to _class_properties
) -> NodeData:
    """Build a Class NodeData from declaration info and parsed methods."""
    return NodeData(
        fqn=cls_fqn, label="Class",
        properties=_class_properties(decl_node, cls_name, methods, **kwargs),
    )


def _avg_complexity(methods: list[NodeData]) -> float:
    """Compute average cyclomatic complexity across methods."""
    if not methods:
        return 0.0
    total = sum(m.properties.get("cyclomatic_complexity", 1) for m in methods)
    return round(total / len(methods), 2)


def _add_defines_edges(
    analysis: _FileAnalysis,
    file_fqn: str,
    cls_fqn: str,
    project_id: str,
    file_path_str: str,
) -> None:
    """Add DEFINES edges from logical file and physical file to a class."""
    analysis.edges.append(EdgeData(
        source_fqn=file_fqn,
        target_fqn=cls_fqn,
        edge_type="DEFINES",
    ))

    physical_file_fqn = f"{project_id}::file/{file_path_str}"
    if physical_file_fqn != file_fqn:
        analysis.edges.append(EdgeData(
            source_fqn=physical_file_fqn,
            target_fqn=cls_fqn,
            edge_type="DEFINES",
        ))


def _short_name(name_node: Node) -> str:
    """Extract short (unqualified) class name from a name/qualified_name node."""
    if name_node.type == "qualified_name":
        # Last `name` child is the unqualified name
        names = find_children(name_node, "name")
        return node_text(names[-1]) if names else node_text(name_node)
    return node_text(name_node)


def _extract_base_names(decl_node: Node) -> list[str]:
    """Extract base class / interface names from a type declaration.

    Collects names from ``base_clause`` (extends) and
    ``class_interface_clause`` (implements).
    """
    names: list[str] = []
    base_clause = find_child(decl_node, "base_clause")
    if base_clause:
        for n in find_children(base_clause, "name", "qualified_name"):
            names.append(_short_name(n))
    iface_clause = find_child(decl_node, "class_interface_clause")
    if iface_clause:
        for n in find_children(iface_clause, "name", "qualified_name"):
            names.append(_short_name(n))
    return names


def _extract_php_attributes(decl_node: Node) -> list[str]:
    """Extract PHP 8 attribute names (#[Attr]) from a type declaration.

    Tree-sitter structure: ``attribute_list`` → ``attribute_group`` →
    ``attribute`` → ``name``.
    """
    names: list[str] = []
    for attr_list in find_children(decl_node, "attribute_list"):
        for attr_group in find_children(attr_list, "attribute_group"):
            for attr in find_children(attr_group, "attribute"):
                name_node = find_child(attr, "name")
                if name_node:
                    names.append(node_text(name_node))
    return names


def _is_public_visibility(parent_node: Node) -> bool:
    """Check if a node has an explicit ``public`` visibility modifier."""
    vis = find_child(parent_node, "visibility_modifier")
    return vis is not None and node_text(vis).strip() == "public"


def _is_public_property_name(parent_node: Node) -> bool:
    """Check if a node contains a variable_name that doesn't start with ``_``."""
    var_name = find_child(parent_node, "variable_name")
    if var_name is None:
        return False
    name_node = find_child(var_name, "name")
    return name_node is not None and not node_text(name_node).startswith("_")


def _count_explicit_public_properties(body_node: Node) -> int:
    """Count explicit ``property_declaration`` nodes with public visibility."""
    count = 0
    for prop_decl in find_children(body_node, "property_declaration"):
        if not _is_public_visibility(prop_decl):
            continue
        for prop_elem in find_children(prop_decl, "property_element"):
            if _is_public_property_name(prop_elem):
                count += 1
    return count


def _count_promoted_public_properties(body_node: Node) -> int:
    """Count constructor ``property_promotion_parameter`` nodes with public visibility (PHP 8.0+)."""
    count = 0
    for meth in find_children(body_node, "method_declaration"):
        meth_name_node = find_child(meth, "name")
        if not meth_name_node or node_text(meth_name_node) != "__construct":
            continue
        params = find_child(meth, "formal_parameters")
        if params is None:
            continue
        for promo in find_children(params, "property_promotion_parameter"):
            if _is_public_visibility(promo) and _is_public_property_name(promo):
                count += 1
    return count


def _count_public_attributes(body_node: Node | None) -> int:
    """Count public (non-underscore-prefixed) class properties.

    Includes:
    - Explicit ``property_declaration`` nodes with ``public`` visibility
    - ``property_promotion_parameter`` nodes in the constructor with
      ``public`` visibility (PHP 8.0+)

    Property names that start with ``_`` are excluded by convention.
    """
    if body_node is None:
        return 0
    return (
        _count_explicit_public_properties(body_node)
        + _count_promoted_public_properties(body_node)
    )


_MAGIC_ACCESSOR_METHODS: frozenset[str] = frozenset({"__get", "__set"})


def _is_accessor(method_name: str, cyclomatic: int, loc: int) -> bool:
    """Detect accessor methods in PHP.

    A method is considered an accessor if:
    - It is a magic accessor (``__get`` / ``__set``)
    - Its name starts with ``get`` or ``set`` AND it has low complexity
      (cyclomatic == 1) and small body (loc <= 3)
    """
    if method_name in _MAGIC_ACCESSOR_METHODS:
        return True
    if method_name.startswith(("get", "set")) and len(method_name) > 3:
        return cyclomatic == 1 and loc <= 3
    return False


def _parse_methods(
    body_node: Node | None, project_id: str, cls_dotted: str,
    cls_fqn: str, analysis: _FileAnalysis, file_path_str: str,
) -> list[NodeData]:
    """Parse method declarations from a declaration_list node."""
    if body_node is None:
        return []
    methods: list[NodeData] = []
    for meth in find_children(body_node, "method_declaration"):
        name_node = find_child(meth, "name")
        if not name_node:
            continue
        method_name = node_text(name_node)
        func_fqn = f"{project_id}::php_function/{cls_dotted}.{method_name}"

        func_node = _build_method_node(meth, method_name, func_fqn, file_path_str)
        analysis.nodes.append(func_node)
        methods.append(func_node)
        analysis.edges.append(EdgeData(
            source_fqn=cls_fqn, target_fqn=func_fqn, edge_type="HAS_METHOD",
        ))
    return methods


def _build_method_node(
    meth: Node,
    method_name: str,
    func_fqn: str,
    file_path_str: str,
    *,
    is_method: bool = True,
) -> NodeData:
    """Build a Function NodeData from a method_declaration (or a function_definition) AST node."""
    is_abstract_method = has_child(meth, "abstract_modifier")
    visibility = _get_visibility(meth)
    params_node = find_child(meth, "formal_parameters")
    cyclomatic, cognitive = _compute_method_complexity(meth, is_abstract_method)
    loc = declaration_loc(meth)
    start_line = meth.start_point[0] + 1
    end_line = meth.end_point[0] + 1

    properties = _method_properties(
        method_name, visibility, is_abstract_method,
        has_child(meth, "static_modifier"),
        count_parameters(params_node), loc,
        cyclomatic, cognitive,
        _build_signature(method_name, params_node, meth),
        start_line, end_line, file_path_str,
        _is_accessor(method_name, cyclomatic, loc),
    )
    properties["is_method"] = is_method
    return NodeData(fqn=func_fqn, label="Function", properties=properties)


def _get_visibility(meth: Node) -> str:
    """Extract visibility modifier from a method declaration."""
    vis_node = find_child(meth, "visibility_modifier")
    return node_text(vis_node).strip() if vis_node else "public"


def _method_properties(
    name: str, visibility: str, is_abstract: bool, is_static: bool,
    params_count: int, loc: int, cyclomatic: int, cognitive: int,
    signature: str, start_line: int, end_line: int, file_path: str,
    is_accessor: bool,
) -> dict:
    """Build properties dict for a Function node."""
    return {
        "name": name, "language": "php",
        "is_method": True, "is_async": False,
        "is_static": is_static,
        "is_private": visibility == "private" or name.startswith("_"),
        "is_abstract": is_abstract, "visibility": visibility,
        "params_count": params_count, "loc": loc,
        "cyclomatic_complexity": cyclomatic,
        "cognitive_complexity": cognitive,
        "signature": signature,
        "start_line": start_line, "end_line": end_line,
        "file_path": file_path,
        "is_accessor": is_accessor,
    }


def _compute_method_complexity(
    meth: Node,
    is_abstract: bool,
) -> tuple[int, int]:
    """Compute cyclomatic and cognitive complexity for a method."""
    compound = find_child(meth, "compound_statement")
    if compound and not is_abstract:
        return compute_cyclomatic(compound, "php"), compute_cognitive(compound)
    return 1, 0


def _build_signature(
    method_name: str,
    params_node: Node | None,
    meth_node: Node,
) -> str:
    """Build a human-readable signature string."""
    params_text = node_text(params_node) if params_node else "()"
    sig = f"function {method_name}{params_text}"

    # Extract return type: children after `:` token, before compound_statement/`;`
    colon_seen = False
    for c in meth_node.children:
        if c.type == ":":
            colon_seen = True
            continue
        if colon_seen and c.type not in ("compound_statement", ";"):
            sig += f": {node_text(c)}"
            break

    return sig


# ---------------------------------------------------------------------------
# PHP helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Namespace-level metrics aggregation
# ---------------------------------------------------------------------------


def _compute_namespace_metrics(
    project_id: str,
    nodes: list[NodeData],
    namespace_fqns: dict[str, str],
) -> list[NodeData]:
    """Compute num_classes, num_functions, abstractness per namespace."""
    ns_classes = _group_classes_by_namespace(nodes, namespace_fqns)

    result: list[NodeData] = []
    for dotted, ns_fqn in namespace_fqns.items():
        classes = ns_classes.get(dotted, [])
        num_classes = len(classes)
        num_abstract = sum(
            1 for c in classes if c.properties.get("is_abstract")
        )
        # No classes at all → abstractness is UNMEASURABLE, and the key is omitted.
        #
        # `abstract / total` has no value with no classes, and `0.0` claims "fully concrete" —
        # a verdict a package of pure functions never earned. Measured: 1 511 of 4 546 stored
        # zeros were packages with no classes, and together with the instability default they put
        # 1 370 packages at D = 1.0, the worst possible architectural verdict, produced by two
        # absences of data rather than by anything in the code.
        properties: dict[str, object] = {"num_classes": num_classes}
        if num_classes > 0:
            properties["abstractness"] = round(num_abstract / num_classes, 3)

        result.append(NodeData(fqn=ns_fqn, label="PHPNamespace", properties=properties))

    return result


def _group_classes_by_namespace(
    nodes: list[NodeData],
    namespace_fqns: dict[str, str],
) -> dict[str, list[NodeData]]:
    """Group Class nodes by their containing namespace."""
    ns_classes: dict[str, list[NodeData]] = defaultdict(list)
    for node in nodes:
        if node.label != "Class":
            continue
        fqn_path = node.fqn.split("/", 1)[-1]
        parts = fqn_path.rsplit(".", 1)
        if len(parts) == 2:
            matched_ns = _find_namespace(parts[0], namespace_fqns)
            if matched_ns:
                ns_classes[matched_ns].append(node)
    return ns_classes


def _find_namespace(
    ns_dotted: str,
    namespace_fqns: dict[str, str],
) -> str | None:
    """Find the matching namespace for a dotted path."""
    dotted_bs = ns_dotted.replace(".", "\\")
    if dotted_bs in namespace_fqns:
        return dotted_bs
    if ns_dotted in namespace_fqns:
        return ns_dotted
    return None
