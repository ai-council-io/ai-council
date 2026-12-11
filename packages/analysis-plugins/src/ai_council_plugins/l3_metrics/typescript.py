"""L3 Metrics plugin for TypeScript/JavaScript — classes, functions, complexity metrics, and the
supertypes and calls that name one declaration by the language's own rules (`_ts_names`, ADR-158).

Uses tree-sitter for accurate AST parsing (replaces regex-based approach).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, NamedTuple

from ai_council_shared.file_discovery import tree_sitter_grammar

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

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
from ._ts_names import TsCallFacts, TsNames

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext


_TS_JS_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})
_TS_JS_LANGUAGES = frozenset({Language.TYPESCRIPT, Language.JAVASCRIPT})



# ---------------------------------------------------------------------------
# Intermediate data carriers
# ---------------------------------------------------------------------------


class _LineRange(NamedTuple):
    start_line: int
    end_line: int
    loc: int


class _FuncInfo(NamedTuple):
    """Intermediate data extracted from a function/method AST node."""
    name: str
    fqn: str
    is_method: bool
    is_async: bool
    is_static: bool
    is_private: bool
    visibility: str
    params_count: int
    cyclomatic: int
    cognitive: int
    signature: str
    line_range: _LineRange


class TypeScriptMetricsPlugin:
    """L3 Code Metrics analysis for TypeScript/JavaScript projects.

    Uses tree-sitter for parsing. Creates:
      - Class nodes with metrics
      - Function nodes with metrics, `call_sites` and `calls_resolved`
      - DEFINES, HAS_METHOD, INHERITS, IMPLEMENTS, CALLS edges
    """

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language not in _TS_JS_LANGUAGES:
            return None

        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return _missing_l1_error(context.language)

        module_fqns: dict[str, str] = dict(l1_result.metadata.get("module_fqns", {}))
        analyses = _first_pass(context, module_fqns)
        nodes = [node for a in analyses for node in a.nodes]
        edges = [edge for a in analyses for edge in a.edges]

        names = TsNames(context.project_id, [a.calls for a in analyses if a.calls is not None])
        edges.extend(names.inheritance_edges())
        calls = names.resolve_calls()
        edges.extend(calls.edges)
        for node in nodes:
            if node.label == "Function":
                sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
                node.properties["call_sites"] = sites
                node.properties["calls_resolved"] = resolved

        fqn_map: dict[str, str] = {}
        for a in analyses:
            fqn_map.update(a.class_fqns)
        return AnalysisResult(
            layer="L3_metrics", language=context.language,
            nodes=nodes, edges=edges, metadata={"class_fqns": fqn_map, "calls": calls.metadata()},
        )


def _missing_l1_error(language: Language) -> AnalysisResult:
    """Return an error result when L1 data is unavailable."""
    return AnalysisResult(
        layer="L3_metrics", language=language,
        errors=["L1_structure results not available"],
    )


# ---------------------------------------------------------------------------
# Two-pass orchestration
# ---------------------------------------------------------------------------


def _first_pass(context: AnalysisContext, module_fqns: dict[str, str]) -> list[_FileAnalysis]:
    """Parse all files: their nodes and edges, and what each declares, exports and calls."""
    analyses: list[_FileAnalysis] = []
    for file_path in context.files:
        analysis = _try_parse_file(file_path, context, module_fqns)
        if analysis is not None:
            analyses.append(analysis)
    return analyses


def _try_parse_file(
    file_path: Path, context: AnalysisContext, module_fqns: dict[str, str],
) -> _FileAnalysis | None:
    """Parse a single file; return None if it should be skipped."""
    if file_path.suffix not in _TS_JS_SUFFIXES:
        return None
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    # `.tsx` needs the grammar that has JSX: read with the plain TypeScript one, 478 of Keycloak's
    # components had no node and 528 nested helpers were hoisted to module level (2026-09-23).
    grammar = tree_sitter_grammar(file_path.suffix, context.language.value)
    root = parse_source(source.encode("utf-8"), grammar).root_node

    source_dotted = _file_to_dotted(file_path, context.project_path)
    if source_dotted not in module_fqns:
        return None

    rel_path = file_path.relative_to(context.project_path)
    file_fqn = f"{context.project_id}::file/{rel_path}"

    analysis = _analyze_file(
        root=root, project_id=context.project_id, module_dotted=source_dotted,
        file_fqn=file_fqn, file_path=str(rel_path),
        language_value=context.language.value, grammar=grammar,
    )

    # File-level effective LOC (for large_file smell detection in L8)
    analysis.nodes.append(NodeData(
        fqn=file_fqn, label="File",
        properties={"effective_loc": effective_loc(root), "path": str(rel_path)},
    ))
    analysis.calls = TsCallFacts(rel_path.as_posix(), source_dotted, context.project_id, root)
    return analysis


def _file_to_dotted(file_path: Path, project_path: Path) -> str:
    """Convert a file path to a dotted module name (strip src/ prefix)."""
    rel = str(file_path.relative_to(project_path).with_suffix(""))
    if rel.startswith("src/"):
        rel = rel[4:]
    return rel.replace("/", ".")


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------


class _FileAnalysis:
    __slots__ = ("module_dotted", "nodes", "edges", "class_fqns", "calls", "module_functions")

    def __init__(self, module_dotted: str) -> None:
        self.module_dotted = module_dotted
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.calls: TsCallFacts | None = None
        self.module_functions: dict[str, NodeData] = {}


# ---------------------------------------------------------------------------
# Reusable AST extraction helpers
# ---------------------------------------------------------------------------


def _declaration_line_range(node: Node) -> _LineRange:
    """(start_line, end_line, effective_loc) of a declaration, started at its first decorator.

    tree-sitter puts a TypeScript decorator in three different places: inside a non-exported
    class, on the `export_statement` of an exported one, and as a SIBLING before a method in the
    class body. Every other language's L3 starts a declaration at its first annotation — tree-sitter
    nests them there — and L6 finds a doc comment on the line above `start_line`, so the JSDoc
    above `@HostListener(...)` read as missing. `effective_loc` stays the node's own.
    """
    first = node
    if node.parent is not None and node.parent.type == "export_statement":
        first = node.parent
    else:
        sibling = node.prev_sibling
        while sibling is not None and sibling.type == "decorator":
            first = sibling
            sibling = sibling.prev_sibling
    return _LineRange(first.start_point[0] + 1, node.end_point[0] + 1, declaration_loc(node))


def _body_complexity(parent: Node, grammar: str) -> tuple[int, int]:
    """Return (cyclomatic, cognitive) from a statement_block child."""
    block = find_child(parent, "statement_block")
    if block:
        return compute_cyclomatic(block, grammar), compute_cognitive(block)
    return 1, 0


def _make_func_node(
    info: _FuncInfo, language: str, file_path: str,
    *, is_accessor: bool = False,
) -> NodeData:
    """Build a Function NodeData from extracted info."""
    lr = info.line_range
    return NodeData(fqn=info.fqn, label="Function", properties={
        "name": info.name, "language": language,
        "is_method": info.is_method, "is_async": info.is_async,
        "is_static": info.is_static, "is_private": info.is_private,
        "is_accessor": is_accessor,
        "visibility": info.visibility, "params_count": info.params_count,
        "loc": lr.loc, "cyclomatic_complexity": info.cyclomatic,
        "cognitive_complexity": info.cognitive, "signature": info.signature,
        "start_line": lr.start_line, "end_line": lr.end_line,
        "file_path": file_path,
    })


def _make_class_node(
    fqn: str, name: str, language: str, file_path: str,
    lr: _LineRange, *, is_abstract: bool = False,
    is_interface: bool = False, is_enum: bool = False,
    methods_count: int = 0, complexity_avg: float = 0.0,
    decorators: str = "[]", base_names: str = "[]",
    public_attributes_count: int = 0,
) -> NodeData:
    """Build a Class NodeData."""
    return NodeData(fqn=fqn, label="Class", properties={
        "name": name, "language": language,
        "is_abstract": is_abstract, "is_interface": is_interface,
        "is_enum": is_enum, "methods_count": methods_count,
        "complexity_avg": complexity_avg,
        "loc": lr.loc, "start_line": lr.start_line,
        "end_line": lr.end_line, "file_path": file_path,
        "decorators": decorators, "base_names": base_names,
        "public_attributes_count": public_attributes_count,
    })


def _emit_defines(analysis: _FileAnalysis, source_fqn: str, target_fqn: str) -> None:
    """Append a DEFINES edge to the analysis."""
    analysis.edges.append(EdgeData(source_fqn=source_fqn, target_fqn=target_fqn, edge_type="DEFINES"))


# ---------------------------------------------------------------------------
# File analysis via tree-sitter
# ---------------------------------------------------------------------------

# Class-like declaration types (may appear inside export_statement)
_CLASS_DECL_TYPES = frozenset({"class_declaration", "abstract_class_declaration"})

# Dispatch table: declaration type -> handler name
_DECL_HANDLERS: dict[str, str] = {
    "class_declaration": "_class",
    "abstract_class_declaration": "_class",
    "interface_declaration": "_interface",
    "enum_declaration": "_enum",
    "function_declaration": "_function",
    "lexical_declaration": "_arrows",
}


def _analyze_file(
    *, root: Node, project_id: str, module_dotted: str,
    file_fqn: str, file_path: str,
    language_value: str = "typescript", grammar: str = "typescript",
) -> _FileAnalysis:
    """Analyze a single TS/JS file using its tree-sitter AST."""
    analysis = _FileAnalysis(module_dotted)
    ctx = (project_id, module_dotted, file_fqn, file_path, language_value, grammar)

    for child in root.children:
        decl = _unwrap_if_export(child)
        if decl is not None:
            _dispatch_declaration(decl, analysis, ctx)
    return analysis


def _unwrap_if_export(child: Node) -> Node | None:
    """Unwrap an export_statement, or return the node itself."""
    if child.type == "export_statement":
        return _unwrap_export(child)
    return child


def _dispatch_declaration(
    decl: Node, analysis: _FileAnalysis,
    ctx: tuple[str, str, str, str, str, str],
) -> None:
    """Route a declaration node to its processor."""
    handler = _DECL_HANDLERS.get(decl.type)
    if handler is None:
        return
    pid, mod, ffqn, fp, lang, gram = ctx
    if handler == "_class":
        _process_class(decl, pid, mod, ffqn, fp, analysis, lang, gram)
    elif handler == "_interface":
        _process_interface(decl, pid, mod, ffqn, fp, analysis, lang)
    elif handler == "_enum":
        _process_enum(decl, pid, mod, ffqn, fp, analysis, lang)
    elif handler == "_function":
        _process_function(decl, pid, mod, ffqn, fp, analysis, lang, gram)
    elif handler == "_arrows":
        _process_arrow_fns(decl, pid, mod, ffqn, fp, analysis, lang, gram)


def _unwrap_export(export_node: Node) -> Node | None:
    """The declaration an `export_statement` exports, or None (`export { … }`, `export default 1`).

    Read by its FIELD, not by position: a decorator stands before the `export` keyword
    (`@Component({…}) export class Widget`), and reading the first child took the decorator for the
    declaration — so a decorated exported class, every Angular component and NestJS controller,
    produced no Class and no Function at all (found 2026-09-23).
    """
    return export_node.child_by_field_name("declaration")


# ---------------------------------------------------------------------------
# Class processing
# ---------------------------------------------------------------------------


def _process_class(
    decl: Node, project_id: str, module_dotted: str,
    file_fqn: str, file_path: str, analysis: _FileAnalysis,
    language: str, grammar: str,
) -> None:
    """Process a class_declaration or abstract_class_declaration."""
    cls_name = _extract_class_name(decl)
    if not cls_name:
        return

    cls_fqn = f"{project_id}::ts_class/{module_dotted}.{cls_name}"
    analysis.class_fqns[cls_name] = cls_fqn

    body = find_child(decl, "class_body")
    methods = _parse_methods(body, project_id, module_dotted, cls_name, cls_fqn, analysis, file_path, language, grammar)
    lr = _declaration_line_range(decl)

    decorator_names = _extract_decorator_names(decl)
    base_name_list = _extract_base_names(decl)
    pub_attr_count = _count_public_attributes(body)

    analysis.nodes.append(_make_class_node(
        cls_fqn, cls_name, language, file_path, lr,
        is_abstract=decl.type == "abstract_class_declaration",
        methods_count=len(methods), complexity_avg=_avg_complexity(methods),
        decorators=json.dumps(decorator_names),
        base_names=json.dumps(base_name_list),
        public_attributes_count=pub_attr_count,
    ))
    _emit_defines(analysis, file_fqn, cls_fqn)


def _avg_complexity(methods: list[NodeData]) -> float:
    """Compute average cyclomatic complexity across methods."""
    if not methods:
        return 0.0
    ccs = [m.properties.get("cyclomatic_complexity", 1) for m in methods]
    return round(sum(ccs) / len(ccs), 2)


def _extract_class_name(decl: Node) -> str | None:
    """Extract the class name from a class/abstract_class declaration."""
    for c in decl.children:
        if c.type in ("type_identifier", "identifier"):
            return node_text(c)
    return None


def _extract_decorator_names(decl: Node) -> list[str]:
    """Extract decorator names from a class declaration.

    Decorators may be children of the class_declaration itself (non-exported)
    or of the parent export_statement (exported class).
    Handles simple decorators (@Injectable), call decorators (@Injectable()),
    and dotted decorators (@Ng.Component()).
    """
    names: list[str] = []
    # Collect decorator nodes from both the decl and its parent (export case)
    decorator_sources = [decl]
    if decl.parent and decl.parent.type == "export_statement":
        decorator_sources.append(decl.parent)
    for source in decorator_sources:
        for child in find_children(source, "decorator"):
            name = _decorator_name(child)
            if name:
                names.append(name)
    return names


def _decorator_name(decorator: Node) -> str | None:
    """Extract the name from a single decorator AST node.

    Handles: @Name, @Name(), @Dotted.Name, @Dotted.Name().
    """
    for child in decorator.children:
        if child.type == "@":
            continue
        if child.type == "identifier":
            return node_text(child)
        if child.type == "call_expression":
            callee = child.children[0] if child.children else None
            if callee:
                return _dotted_name(callee)
        if child.type == "member_expression":
            return _dotted_name(child)
    return None


def _dotted_name(node: Node) -> str | None:
    """Reconstruct a dotted name from identifier/member_expression."""
    if node.type == "identifier":
        return node_text(node)
    if node.type == "member_expression":
        parts: list[str] = []
        for child in node.children:
            if child.type in ("identifier", "property_identifier"):
                parts.append(node_text(child))
        return ".".join(parts) if parts else None
    return None


def _extract_base_names(decl: Node) -> list[str]:
    """Extract base class/interface names from class_heritage.

    Returns short names from extends and implements clauses.
    """
    heritage = find_child(decl, "class_heritage")
    if not heritage:
        return []
    names: list[str] = []
    for clause_type in ("extends_clause", "implements_clause"):
        clause = find_child(heritage, clause_type)
        if clause:
            for n in find_children(clause, "identifier", "type_identifier"):
                names.append(node_text(n))
    return names


def _count_public_attributes(body: Node | None) -> int:
    """Count public (non-private) field definitions in a class body.

    A field is public when it has no accessibility modifier (TS default),
    or has an explicit ``public`` modifier. Fields with ``private``/``protected``
    modifiers, ``#``-prefixed names, or ``_``-prefixed names are excluded.
    """
    if body is None:
        return 0
    count = 0
    for field in find_children(body, "public_field_definition"):
        # #private class fields use private_property_identifier
        if has_child(field, "private_property_identifier"):
            continue
        # Check accessibility modifier
        acc = find_child(field, "accessibility_modifier")
        if acc and node_text(acc).strip() not in ("public",):
            continue
        # Check _-prefixed names
        prop_id = find_child(field, "property_identifier")
        if prop_id and node_text(prop_id).startswith("_"):
            continue
        count += 1
    return count


# ---------------------------------------------------------------------------
# Interface / Enum processing
# ---------------------------------------------------------------------------


def _process_interface(
    decl: Node, project_id: str, module_dotted: str,
    file_fqn: str, file_path: str, analysis: _FileAnalysis,
    language: str,
) -> None:
    """Process an interface_declaration."""
    name_node = find_child(decl, "type_identifier") or find_child(decl, "identifier")
    if not name_node:
        return
    iface_name = node_text(name_node)
    iface_fqn = f"{project_id}::ts_class/{module_dotted}.{iface_name}"
    analysis.class_fqns[iface_name] = iface_fqn

    analysis.nodes.append(_make_class_node(
        iface_fqn, iface_name, language, file_path,
        _declaration_line_range(decl), is_abstract=True, is_interface=True,
    ))
    _emit_defines(analysis, file_fqn, iface_fqn)


def _process_enum(
    decl: Node, project_id: str, module_dotted: str,
    file_fqn: str, file_path: str, analysis: _FileAnalysis,
    language: str,
) -> None:
    """Process an enum_declaration."""
    name_node = find_child(decl, "identifier")
    if not name_node:
        return
    enum_name = node_text(name_node)
    enum_fqn = f"{project_id}::ts_class/{module_dotted}.{enum_name}"
    analysis.class_fqns[enum_name] = enum_fqn

    analysis.nodes.append(_make_class_node(
        enum_fqn, enum_name, language, file_path,
        _declaration_line_range(decl), is_enum=True,
    ))
    _emit_defines(analysis, file_fqn, enum_fqn)


# ---------------------------------------------------------------------------
# Method parsing
# ---------------------------------------------------------------------------


def _parse_methods(
    body: Node | None, project_id: str, module_dotted: str,
    cls_name: str, cls_fqn: str, analysis: _FileAnalysis,
    file_path: str, language: str, grammar: str,
) -> list[NodeData]:
    """Parse method_definition nodes from a class_body: one node per name.

    `get value()` and `set value(v)` are one property, which the language names once: the accessor
    written first is the node, and the other adds its lines and cognitive complexity to it, as a Python
    property's setter adds to its getter (`python._bound_entities`). Measured 2026-10-06: big-crm 100 and
    huge-crm 12 such pairs were two rows of one fqn, the graph keeping the setter's lines. A name defined
    twice otherwise is the later definition, which is the one the class holds.
    """
    if body is None:
        return []
    methods: dict[str, NodeData] = {}
    for meth in find_children(body, "method_definition"):
        info = _extract_method_info(meth, project_id, module_dotted, cls_name, grammar)
        if info is None:
            continue
        accessor = has_child(meth, "get") or has_child(meth, "set")
        known = methods.get(info.fqn)
        if known is not None and accessor and known.properties.get("is_accessor"):
            _add_accessor(known.properties, info)
            continue
        if known is not None:
            analysis.nodes.remove(known)
        methods[info.fqn] = _process_method(info, cls_fqn, analysis, file_path, language,
                                            accessor=accessor, member_edge=known is None)
    return list(methods.values())


def _add_accessor(props: dict[str, object], info: _FuncInfo) -> None:
    """The other half of a property: its lines and cognitive complexity join the node's."""
    lr = info.line_range
    props["start_line"] = min(int(str(props["start_line"])), lr.start_line)
    props["end_line"] = max(int(str(props["end_line"])), lr.end_line)
    props["loc"] = int(str(props["loc"])) + lr.loc
    props["cognitive_complexity"] = int(str(props["cognitive_complexity"])) + info.cognitive


def _extract_method_info(
    meth: Node, project_id: str, module_dotted: str,
    cls_name: str, grammar: str,
) -> _FuncInfo | None:
    """Extract method data from a method_definition AST node."""
    name_node = find_child(meth, "property_identifier")
    if not name_node:
        return None
    name = node_text(name_node)
    fqn = f"{project_id}::ts_function/{module_dotted}.{cls_name}.{name}"
    vis = _method_visibility(meth)
    params = find_child(meth, "formal_parameters")
    cc, cog = _body_complexity(meth, grammar)
    sig = _build_method_signature(name, params, meth)
    return _FuncInfo(
        name=name, fqn=fqn, is_method=True,
        is_async=has_child(meth, "async"), is_static=has_child(meth, "static"),
        is_private=(vis == "private" or name.startswith("_")),
        visibility=vis, params_count=count_parameters(params),
        cyclomatic=cc, cognitive=cog, signature=sig,
        line_range=_declaration_line_range(meth),
    )


def _process_method(
    info: _FuncInfo, cls_fqn: str, analysis: _FileAnalysis, file_path: str, language: str,
    *, accessor: bool, member_edge: bool,
) -> NodeData:
    """Emit one method's node, and the class's HAS_METHOD edge unless the name already has one."""
    func_node = _make_func_node(info, language, file_path, is_accessor=accessor)
    analysis.nodes.append(func_node)
    if member_edge:
        analysis.edges.append(EdgeData(source_fqn=cls_fqn, target_fqn=info.fqn, edge_type="HAS_METHOD"))
    return func_node


def _method_visibility(meth: Node) -> str:
    """Return the visibility modifier for a method node."""
    acc = find_child(meth, "accessibility_modifier")
    return node_text(acc).strip() if acc else "public"


# ---------------------------------------------------------------------------
# Top-level function / arrow function processing
# ---------------------------------------------------------------------------


def _extract_toplevel_info(
    decl: Node, project_id: str, module_dotted: str, grammar: str,
) -> _FuncInfo | None:
    """Extract info from a top-level function_declaration."""
    name_node = find_child(decl, "identifier")
    if not name_node:
        return None
    name = node_text(name_node)
    params = find_child(decl, "formal_parameters")
    cc, cog = _body_complexity(decl, grammar)
    sig = _build_function_signature(name, params, decl)
    return _FuncInfo(
        name=name, fqn=f"{project_id}::ts_function/{module_dotted}.{name}",
        is_method=False, is_async=has_child(decl, "async"),
        is_static=False, is_private=name.startswith("_"),
        visibility="public", params_count=count_parameters(params),
        cyclomatic=cc, cognitive=cog, signature=sig,
        line_range=_declaration_line_range(decl),
    )


def _process_function(
    decl: Node, project_id: str, module_dotted: str,
    file_fqn: str, file_path: str, analysis: _FileAnalysis,
    language: str, grammar: str,
) -> None:
    """Process a top-level function_declaration."""
    info = _extract_toplevel_info(decl, project_id, module_dotted, grammar)
    if info is None:
        return
    _bind_module_function(analysis, _make_func_node(info, language, file_path), file_fqn)


def _process_arrow_fns(
    decl: Node, project_id: str, module_dotted: str,
    file_fqn: str, file_path: str, analysis: _FileAnalysis,
    language: str, grammar: str,
) -> None:
    """Process arrow functions in a lexical_declaration."""
    for var in find_children(decl, "variable_declarator"):
        _process_single_arrow(var, decl, project_id, module_dotted, file_fqn, file_path, analysis, language, grammar)


def _extract_arrow_info(
    var: Node, lexical: Node, project_id: str,
    module_dotted: str, grammar: str,
) -> _FuncInfo | None:
    """Extract info from a single arrow function variable_declarator."""
    arrow = find_child(var, "arrow_function")
    if not arrow:
        return None
    name_node = find_child(var, "identifier")
    if not name_node:
        return None
    name = node_text(name_node)
    params = find_child(arrow, "formal_parameters")
    cc, cog = _body_complexity(arrow, grammar)
    return _FuncInfo(
        name=name, fqn=f"{project_id}::ts_function/{module_dotted}.{name}",
        is_method=False, is_async=has_child(arrow, "async"),
        is_static=False, is_private=name.startswith("_"),
        visibility="public", params_count=count_parameters(params),
        cyclomatic=cc, cognitive=cog,
        # The same builder as a method: an arrow's declared return type is part of its
        # signature, and L6 reads type coverage from this string.
        signature=_build_method_signature(name, params, arrow),
        line_range=_declaration_line_range(lexical),
    )


def _process_single_arrow(
    var: Node, lexical: Node, project_id: str,
    module_dotted: str, file_fqn: str, file_path: str,
    analysis: _FileAnalysis, language: str, grammar: str,
) -> None:
    """Process a single arrow function from a variable_declarator."""
    info = _extract_arrow_info(var, lexical, project_id, module_dotted, grammar)
    if info is None:
        return
    _bind_module_function(analysis, _make_func_node(info, language, file_path), file_fqn)


def _bind_module_function(analysis: _FileAnalysis, node: NodeData, file_fqn: str) -> None:
    """A module-level name is the declaration that binds it last: JavaScript hoists every
    `function f()` and the later one wins, as `var f = …` reassigned does. big-crm's `menu.js` declares
    `closeMenusOrig` twice (2026-10-06): two rows of one fqn, of which the graph kept whichever came
    last. The file DEFINES the name once."""
    earlier = analysis.module_functions.get(node.fqn)
    if earlier is not None:
        analysis.nodes.remove(earlier)
    analysis.module_functions[node.fqn] = node
    analysis.nodes.append(node)
    if earlier is None:
        _emit_defines(analysis, file_fqn, node.fqn)


# ---------------------------------------------------------------------------
# Signature helpers
# ---------------------------------------------------------------------------


def _build_method_signature(name: str, params: Node | None, meth: Node) -> str:
    """Build a human-readable method signature."""
    params_text = node_text(params) if params else "()"
    sig = f"{name}{params_text}"
    ret = _extract_return_type(meth)
    return f"{sig}: {ret}" if ret else sig


def _build_function_signature(name: str, params: Node | None, decl: Node) -> str:
    """Build a human-readable function signature."""
    params_text = node_text(params) if params else "()"
    sig = f"function {name}{params_text}"
    ret = _extract_return_type(decl)
    return f"{sig}: {ret}" if ret else sig


def _extract_return_type(node: Node) -> str | None:
    """Extract the return type annotation text from a function/method node."""
    ta = find_child(node, "type_annotation")
    if ta:
        for c in ta.children:
            if c.type != ":":
                return node_text(c)
    return None
