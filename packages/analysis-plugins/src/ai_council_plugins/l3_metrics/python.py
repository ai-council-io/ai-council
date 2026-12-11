"""L3 Metrics plugin for Python — classes, functions, complexity metrics."""

from __future__ import annotations

import ast
import json
from collections import defaultdict
from typing import TYPE_CHECKING, TypeGuard

from radon.complexity import cc_visit

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData, build_python_fqn_maps
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ai_council_plugins.context import AnalysisContext
    from ai_council_plugins.l3_metrics.communication import (
        OutboundCall,
        ParamEndpointInfo,
    )


def _effective_loc(
    source: str,
    start_line: int,
    end_line: int,
    node: ast.AST | None = None,
) -> int:
    """Count effective code lines (excluding blanks, comments, docstrings).

    Excludes:
      - Blank lines
      - Comment-only lines (starting with #)
      - Docstring lines (detected via AST for functions/classes)
    """
    docstring_lines: set[int] = set()
    # ``body`` is present only on a subset of AST node types
    # (Module, FunctionDef, AsyncFunctionDef, ClassDef, ...). We
    # narrow via getattr so pyright sees a defined-attribute path.
    body = getattr(node, "body", None) if node is not None else None
    if isinstance(body, list) and body:
        first = body[0]
        if (isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            ds_start = first.lineno
            ds_end = first.end_lineno or ds_start
            docstring_lines = set(range(ds_start, ds_end + 1))

    lines = source.splitlines()[start_line - 1:end_line]
    return sum(
        1 for i, line in enumerate(lines, start=start_line)
        if (line.strip()
            and not line.strip().startswith("#")
            and i not in docstring_lines)
    )


def _file_effective_loc(source: str, tree: ast.Module) -> int:
    """Count effective lines for the entire file.

    Excludes blank lines, comment-only lines, and all docstring lines
    (module, class, and function docstrings).
    """
    docstring_lines: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list) or not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            ds_start = first.lineno
            ds_end = first.end_lineno or ds_start
            docstring_lines.update(range(ds_start, ds_end + 1))

    return sum(
        1 for i, line in enumerate(source.splitlines(), start=1)
        if (line.strip()
            and not line.strip().startswith("#")
            and i not in docstring_lines)
    )


class PythonMetricsPlugin:
    """L3 Code Metrics analysis for Python projects.

    Uses AST to extract classes, functions, and compute complexity metrics.

    Creates:
      - Class nodes with metrics (methods_count, complexity_avg, loc, is_abstract, is_enum)
      - Function nodes with metrics (cyclomatic_complexity, cognitive_complexity,
        params_count, loc, is_method, is_async, is_static, is_private, signature)
      - DEFINES edges (File → Class, File → top-level Function)
      - HAS_METHOD edges (Class → Function)
      - INHERITS edges (Class → Class)
      - IMPLEMENTS edges (Class → ABC/Protocol)
      - CALLS edges (Function → Function)
      - USES_TYPE edges (Function → Class)
    """

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.PYTHON:
            return None

        module_fqns, package_fqns = _load_fqn_maps(context)
        _build_src_layout_aliases(module_fqns)

        file_analyses, all_class_fqns, all_function_fqns, module_imports = (
            _collect_file_analyses(context, module_fqns)
        )

        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        _resolve_cross_references(
            file_analyses, module_imports, all_class_fqns,
            all_function_fqns, context.project_id, module_fqns,
            nodes, edges,
        )
        _resolve_cross_file_endpoints(file_analyses, nodes, edges)

        # A per-file run sees ONE file, and the stored metadata names every package of the project:
        # a sum written here replaced each package's with that file's — 198 of ai_council's 199
        # packages read `num_classes = 0` (2026-10-06; invariant 1, `knowledge/decision/e147e8af…`).
        if context.affected_scope is None:
            nodes.extend(_compute_package_metrics(context.project_id, nodes, package_fqns))

        return AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=nodes,
            edges=edges,
            metadata={"class_fqns": _merge_class_fqns(file_analyses)},
        )


# ---------------------------------------------------------------------------
# Extracted helpers for compute_metrics
# ---------------------------------------------------------------------------


def _merge_class_fqns(file_analyses: list[_FileAnalysis]) -> dict[str, str]:
    """Merge class FQN mappings from all file analyses."""
    result: dict[str, str] = {}
    for analysis in file_analyses:
        result.update(analysis.class_fqns)
    return result


def _load_fqn_maps(
    context: AnalysisContext,
) -> tuple[dict[str, str], dict[str, str]]:
    """Load module/package FQN maps from L1 results or reconstruct."""
    l1_result = context.previous_results.get("L1_structure")
    if l1_result and l1_result.metadata.get("module_fqns"):
        return (
            dict(l1_result.metadata["module_fqns"]),
            dict(l1_result.metadata.get("package_fqns", {})),
        )
    return build_python_fqn_maps(
        context.project_id, context.project_path, context.files,
    )


def _collect_file_analyses(
    context: AnalysisContext,
    module_fqns: dict[str, str],
) -> tuple[
    list[_FileAnalysis],
    dict[str, list[str]],
    dict[str, list[str]],
    dict[str, dict[str, str]],
]:
    """First pass: parse files, collect class/function registries."""
    all_class_fqns: dict[str, list[str]] = defaultdict(list)
    all_function_fqns: dict[str, list[str]] = defaultdict(list)
    module_imports: dict[str, dict[str, str]] = {}
    file_analyses: list[_FileAnalysis] = []

    for file_path in context.files:
        analysis, imports = _parse_and_analyze_file(
            file_path, context, module_fqns,
        )
        if analysis is None:
            continue
        source_dotted = analysis.module_dotted
        module_imports[source_dotted] = imports
        file_analyses.append(analysis)
        _register_fqns(analysis, all_class_fqns, all_function_fqns)

    return file_analyses, all_class_fqns, all_function_fqns, module_imports


def _parse_and_analyze_file(
    file_path: object, context: AnalysisContext, module_fqns: dict[str, str],
) -> tuple[_FileAnalysis | None, dict[str, str]]:
    """Parse a single file and run analysis; return (analysis, imports) or (None, {})."""
    from pathlib import Path
    fp = file_path if isinstance(file_path, Path) else Path(str(file_path))
    if fp.suffix != ".py" or fp.name == "__init__.py":
        return None, {}
    try:
        source = fp.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(fp))
    except (SyntaxError, UnicodeDecodeError):
        return None, {}

    rel_path = fp.relative_to(context.project_path)
    source_dotted = str(rel_path.with_suffix("")).replace("/", ".")
    if not module_fqns.get(source_dotted):
        return None, {}

    imports = _collect_imports(tree, source_dotted, module_fqns)
    analysis = _analyze_file(
        tree=tree, source=source, project_id=context.project_id,
        module_dotted=source_dotted,
        file_fqn=f"{context.project_id}::file/{rel_path}",
        file_path=str(rel_path), radon_cc=_get_radon_cc(source), imports=imports,
    )
    return analysis, imports


def _register_fqns(
    analysis: _FileAnalysis,
    all_class_fqns: dict[str, list[str]],
    all_function_fqns: dict[str, list[str]],
) -> None:
    """Register class and function FQNs from a file analysis into global maps."""
    for cls_name, cls_fqn in analysis.class_fqns.items():
        all_class_fqns[cls_name].append(cls_fqn)
    for func_name, func_fqn in analysis.function_fqns.items():
        all_function_fqns[func_name].append(func_fqn)


def _resolve_cross_references(
    file_analyses: list[_FileAnalysis],
    module_imports: dict[str, dict[str, str]],
    all_class_fqns: dict[str, list[str]],
    all_function_fqns: dict[str, list[str]],
    project_id: str,
    module_fqns: dict[str, str],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Second pass: resolve inheritance, calls, and type edges."""
    for analysis in file_analyses:
        nodes.extend(analysis.nodes)
        edges.extend(analysis.edges)
        file_imports = module_imports.get(analysis.module_dotted, {})

        _resolve_inheritance_edges(
            analysis, file_imports, all_class_fqns, project_id, module_fqns, edges,
        )
        _resolve_calls_edges(
            analysis, file_imports, all_class_fqns, all_function_fqns,
            project_id, module_fqns, edges,
        )
        _resolve_type_edges(
            analysis, file_imports, all_class_fqns, project_id, module_fqns, edges,
        )


def _resolve_inheritance_edges(
    analysis: _FileAnalysis,
    file_imports: dict[str, str],
    all_class_fqns: dict[str, list[str]],
    project_id: str,
    module_fqns: dict[str, str],
    edges: list[EdgeData],
) -> None:
    """Resolve pending base classes into INHERITS/IMPLEMENTS edges."""
    for child_fqn, base_name in analysis.pending_bases:
        if base_name in _ABC_MARKER_NAMES:
            edges.append(EdgeData(
                source_fqn=child_fqn,
                target_fqn=f"external::python_class/abc.{base_name}",
                edge_type="IMPLEMENTS",
            ))
            continue
        target_fqn = _resolve_class(
            base_name, analysis.module_dotted, file_imports,
            all_class_fqns, project_id, module_fqns,
        )
        if target_fqn:
            edges.append(EdgeData(
                source_fqn=child_fqn, target_fqn=target_fqn, edge_type="INHERITS",
            ))


def _resolve_calls_edges(
    analysis: _FileAnalysis,
    file_imports: dict[str, str],
    all_class_fqns: dict[str, list[str]],
    all_function_fqns: dict[str, list[str]],
    project_id: str,
    module_fqns: dict[str, str],
    edges: list[EdgeData],
) -> None:
    """Resolve pending calls into CALLS edges."""
    for caller_fqn, call_info in analysis.pending_calls:
        target_fqn = _resolve_call(
            call_info, analysis.module_dotted, analysis.class_fqns,
            analysis.function_fqns, file_imports, all_class_fqns,
            all_function_fqns, project_id, module_fqns,
            class_attr_types=analysis.class_attr_types,
        )
        if target_fqn:
            edges.append(EdgeData(
                source_fqn=caller_fqn, target_fqn=target_fqn,
                edge_type="CALLS",
                properties={"confidence": call_info.confidence, "line": call_info.line},
            ))


def _resolve_type_edges(
    analysis: _FileAnalysis,
    file_imports: dict[str, str],
    all_class_fqns: dict[str, list[str]],
    project_id: str,
    module_fqns: dict[str, str],
    edges: list[EdgeData],
) -> None:
    """Resolve pending type references into USES_TYPE edges."""
    for func_fqn, type_info in analysis.pending_types:
        target_fqn = _resolve_class(
            type_info.name, analysis.module_dotted, file_imports,
            all_class_fqns, project_id, module_fqns,
        )
        if target_fqn:
            edges.append(EdgeData(
                source_fqn=func_fqn, target_fqn=target_fqn,
                edge_type="USES_TYPE", properties={"role": type_info.role},
            ))


def _resolve_cross_file_endpoints(
    file_analyses: list[_FileAnalysis],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> None:
    """Resolve cross-file MQ parameters and match endpoints."""
    from ai_council_plugins.l3_metrics.communication import (
        match_endpoints,
    )

    all_ep_nodes = [ep for a in file_analyses for ep in a.endpoint_nodes]
    all_ep_edges = [e for a in file_analyses for e in a.endpoint_edges]
    all_pending_out = [out for a in file_analyses for out in a.pending_outbound]
    all_param_infos = [p for a in file_analyses for p in a.unresolved_params]

    _resolve_params_cross_file(
        file_analyses, all_ep_nodes, all_ep_edges,
        all_pending_out, all_param_infos,
    )

    nodes.extend(all_ep_nodes)
    edges.extend(all_ep_edges)

    if all_ep_nodes and all_pending_out:
        edges.extend(match_endpoints(all_ep_nodes, all_pending_out))


def _resolve_params_cross_file(
    file_analyses: list[_FileAnalysis],
    all_ep_nodes: list[NodeData],
    all_ep_edges: list[EdgeData],
    all_pending_out: list[OutboundCall],
    all_param_infos: list[ParamEndpointInfo],
) -> None:
    """Merge call-arg bindings across files and resolve parameters."""
    if not all_param_infos:
        return
    from ai_council_plugins.l3_metrics.communication import resolve_cross_file_params

    merged_bindings: dict[str, list[dict[int, str]]] = {}
    for analysis in file_analyses:
        for callee, sites in analysis.call_arg_bindings.items():
            merged_bindings.setdefault(callee, []).extend(sites)
    if merged_bindings:
        resolve_cross_file_params(
            all_ep_nodes, all_ep_edges, all_pending_out,
            all_param_infos, merged_bindings,
        )


# ---------------------------------------------------------------------------
# Internal data structures
# ---------------------------------------------------------------------------

_ABC_MARKER_NAMES = frozenset({"ABC", "Protocol"})


class _CallInfo:
    __slots__ = ("name", "attr", "confidence", "line", "is_self_call", "caller_class")

    def __init__(
        self,
        name: str,
        attr: str | None,
        confidence: float,
        line: int,
        *,
        is_self_call: bool = False,
        caller_class: str | None = None,
    ) -> None:
        self.name = name
        self.attr = attr
        self.confidence = confidence
        self.line = line
        self.is_self_call = is_self_call
        self.caller_class = caller_class


class _TypeInfo:
    __slots__ = ("name", "role")

    def __init__(self, name: str, role: str) -> None:
        self.name = name
        self.role = role


class _FileAnalysis:
    __slots__ = (
        "module_dotted",
        "nodes",
        "edges",
        "class_fqns",
        "function_fqns",
        "pending_bases",
        "pending_calls",
        "pending_types",
        "class_attr_types",
        "endpoint_nodes",
        "endpoint_edges",
        "pending_outbound",
        "unresolved_params",
        "call_arg_bindings",
    )

    def __init__(self, module_dotted: str) -> None:
        self.module_dotted = module_dotted
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.function_fqns: dict[str, str] = {}
        # (child_class_fqn, base_name)
        self.pending_bases: list[tuple[str, str]] = []
        # (caller_fqn, _CallInfo)
        self.pending_calls: list[tuple[str, _CallInfo]] = []
        # (func_fqn, _TypeInfo)
        self.pending_types: list[tuple[str, _TypeInfo]] = []
        # {class_name: {attr_name: type_name}}
        self.class_attr_types: dict[str, dict[str, str]] = {}
        # Endpoint nodes from communication detection
        self.endpoint_nodes: list[NodeData] = []
        # Endpoint-related edges (EXPOSES, CALLS_EXTERNAL) — kept separate for
        # cross-file resolution before merging into the main edges list
        self.endpoint_edges: list[EdgeData] = []
        # Outbound calls pending Phase 2 cross-service matching
        self.pending_outbound: list[OutboundCall] = []
        # Cross-file parameter resolution data
        self.unresolved_params: list[ParamEndpointInfo] = []
        self.call_arg_bindings: dict[str, list[dict[int, str]]] = {}


# ---------------------------------------------------------------------------
# File analysis
# ---------------------------------------------------------------------------


def _analyze_file(
    *,
    tree: ast.Module,
    source: str,
    project_id: str,
    module_dotted: str,
    file_fqn: str,
    file_path: str,
    radon_cc: dict[str, int],
    imports: dict[str, str],
) -> _FileAnalysis:
    """Analyze a single Python file, extracting classes and functions."""
    analysis = _FileAnalysis(module_dotted)

    defined = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))]
    for node, accessors in _bound_entities(defined):
        if isinstance(node, ast.ClassDef):
            _process_class(
                node, project_id, module_dotted, file_fqn,
                file_path, source, radon_cc, analysis,
            )
        else:
            _process_function(
                node, project_id, module_dotted, file_fqn,
                file_path, source, radon_cc, analysis, class_name=None, accessors=accessors,
            )

    _detect_file_communications(tree, imports, project_id, module_dotted, file_path, analysis)

    # File-level effective LOC (for large_file smell detection in L8)
    analysis.nodes.append(NodeData(
        fqn=file_fqn, label="File",
        properties={"effective_loc": _file_effective_loc(source, tree), "path": file_path},
    ))

    return analysis


def _detect_file_communications(
    tree: ast.Module,
    imports: dict[str, str],
    project_id: str,
    module_dotted: str,
    file_path: str,
    analysis: _FileAnalysis,
) -> None:
    """Detect inter-service communication patterns and collect cross-file data."""
    from ai_council_plugins.l3_metrics.communication import (
        collect_call_arg_bindings,
        collect_unresolved_params,
        detect_communications,
    )

    ep_nodes, ep_edges, pending_out = detect_communications(
        tree=tree, imports=imports, project_id=project_id,
        module_dotted=module_dotted, file_path=file_path,
        class_attr_types=analysis.class_attr_types,
    )
    # One endpoint per fqn: a module declaring a route or a queue twice — a throwaway app in each test,
    # two consumers of one queue — declares one endpoint twice, and every EXPOSES edge stands.
    ep_nodes = list({node.fqn: node for node in reversed(ep_nodes)}.values())[::-1]
    analysis.endpoint_nodes = ep_nodes
    analysis.endpoint_edges = ep_edges
    analysis.pending_outbound = pending_out
    analysis.unresolved_params = collect_unresolved_params(ep_nodes, ep_edges, tree)
    analysis.call_arg_bindings = collect_call_arg_bindings(tree, imports)


def _collect_class_attr_types(
    cls_node: ast.ClassDef,
    analysis: _FileAnalysis,
) -> None:
    """Infer instance attribute types from ``__init__`` assignments.

    Handles three patterns:
    - ``self.X = SomeClass(...)`` — type = SomeClass
    - ``self.X: SomeClass = ...`` — type = SomeClass (annotated assignment)
    - ``self.X = param`` where *param* has a type annotation — type from annotation
    """
    for item in cls_node.body:
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if item.name != "__init__":
            continue

        param_types = _build_init_param_types(item)
        for stmt in ast.walk(item):
            attr_type = _extract_attr_type_from_stmt(stmt, param_types)
            if attr_type:
                attr_name, type_name = attr_type
                analysis.class_attr_types.setdefault(
                    cls_node.name, {},
                )[attr_name] = type_name


def _build_init_param_types(
    init_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> dict[str, str]:
    """Build param name → type mapping from __init__ annotations."""
    param_types: dict[str, str] = {}
    for arg in init_node.args.args:
        if arg.annotation:
            type_name = _get_name(arg.annotation)
            if type_name and type_name not in _BUILTIN_TYPES:
                param_types[arg.arg] = type_name
    return param_types


def _extract_attr_type_from_stmt(
    stmt: ast.AST,
    param_types: dict[str, str],
) -> tuple[str, str] | None:
    """Extract (attr_name, type_name) from a self.X assignment, or None."""
    if isinstance(stmt, ast.Assign):
        return _attr_type_from_assign(stmt, param_types)
    if isinstance(stmt, ast.AnnAssign):
        return _attr_type_from_ann_assign(stmt)
    return None


def _attr_type_from_assign(
    stmt: ast.Assign, param_types: dict[str, str],
) -> tuple[str, str] | None:
    """Extract attr type from ``self.X = value``."""
    if not (
        len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Attribute)
        and isinstance(stmt.targets[0].value, ast.Name)
        and stmt.targets[0].value.id == "self"
    ):
        return None
    target_attr = stmt.targets[0].attr
    if isinstance(stmt.value, ast.Call):
        type_name = _get_name(stmt.value.func)
        if type_name and type_name not in _BUILTIN_TYPES:
            return target_attr, type_name
    elif isinstance(stmt.value, ast.Name):
        type_name = param_types.get(stmt.value.id)
        if type_name:
            return target_attr, type_name
    return None


def _attr_type_from_ann_assign(stmt: ast.AnnAssign) -> tuple[str, str] | None:
    """Extract attr type from ``self.X: Type = ...``."""
    if not (
        isinstance(stmt.target, ast.Attribute)
        and isinstance(stmt.target.value, ast.Name)
        and stmt.target.value.id == "self"
        and stmt.annotation
    ):
        return None
    type_name = _get_name(stmt.annotation)
    if type_name and type_name not in _BUILTIN_TYPES:
        return stmt.target.attr, type_name
    return None


def _process_class(
    node: ast.ClassDef,
    project_id: str,
    module_dotted: str,
    file_fqn: str,
    file_path: str,
    source: str,
    radon_cc: dict[str, int],
    analysis: _FileAnalysis,
) -> None:
    """Process a class definition node."""
    cls_name = node.name
    cls_fqn = f"{project_id}::python_class/{module_dotted}.{cls_name}"
    analysis.class_fqns[cls_name] = cls_fqn

    _collect_pending_bases(node, cls_fqn, analysis)
    _collect_class_attr_types(node, analysis)

    methods, method_complexities = _process_class_methods(
        node, project_id, module_dotted, file_fqn,
        file_path, source, radon_cc, analysis, cls_name,
    )

    properties = _build_class_properties(
        node, cls_name, file_path, source, methods, method_complexities,
    )
    analysis.nodes.append(NodeData(fqn=cls_fqn, label="Class", properties=properties))
    analysis.edges.append(EdgeData(
        source_fqn=file_fqn, target_fqn=cls_fqn, edge_type="DEFINES",
    ))


def _collect_pending_bases(
    node: ast.ClassDef, cls_fqn: str, analysis: _FileAnalysis,
) -> None:
    """Collect base classes for later inheritance resolution."""
    for base in node.bases:
        base_name = _get_name(base)
        if base_name and base_name not in ("object",):
            analysis.pending_bases.append((cls_fqn, base_name))


def _process_class_methods(
    node: ast.ClassDef,
    project_id: str,
    module_dotted: str,
    file_fqn: str,
    file_path: str,
    source: str,
    radon_cc: dict[str, int],
    analysis: _FileAnalysis,
    cls_name: str,
) -> tuple[list[NodeData], list[int]]:
    """Process all methods in a class, returning method nodes and complexities."""
    methods: list[NodeData] = []
    method_complexities: list[int] = []
    defined = [item for item in node.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for item, accessors in _bound_entities(defined):
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func_node = _process_function(
                item, project_id, module_dotted, file_fqn,
                file_path, source, radon_cc, analysis, class_name=cls_name, accessors=accessors,
            )
            if func_node:
                methods.append(func_node)
                cc = func_node.properties.get("cyclomatic_complexity", 1)
                method_complexities.append(cc)
    return methods, method_complexities


def _build_class_properties(
    node: ast.ClassDef, cls_name: str, file_path: str,
    source: str, methods: list[NodeData], method_complexities: list[int],
) -> dict[str, object]:
    """Build the properties dict for a Class node."""
    start = node.lineno
    end = node.end_lineno or start
    loc = _effective_loc(source, start, end, node)
    complexity_avg = (
        round(sum(method_complexities) / len(method_complexities), 2)
        if method_complexities else 0.0
    )
    properties: dict[str, object] = {
        "name": cls_name, "language": "python",
        "is_abstract": _is_abstract_class(node), "is_interface": False,
        "is_enum": _is_enum_class(node), "methods_count": len(methods),
        "complexity_avg": complexity_avg, "loc": loc,
        "start_line": node.lineno,
        "end_line": node.end_lineno or (node.lineno + loc - 1),
        "file_path": file_path,
        "decorators": json.dumps(_extract_decorator_names(node)),
        "base_names": json.dumps(_extract_base_names(node)),
        "public_attributes_count": _count_public_attributes(node),
    }
    sm_flow = _extract_state_machine_flow(node)
    if sm_flow:
        properties["is_state_machine"] = True
        properties["state_machine_flow"] = json.dumps(sm_flow)
    return properties


def _process_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    project_id: str, module_dotted: str, file_fqn: str,
    file_path: str, source: str, radon_cc: dict[str, int],
    analysis: _FileAnalysis, *, class_name: str | None,
    accessors: Sequence[ast.FunctionDef | ast.AsyncFunctionDef] = (),
) -> NodeData | None:
    """Process a function/method definition node — with a property's setter and deleter, which add
    their lines, complexity and calls to its getter's node (`_bound_entities`)."""
    func_fqn, radon_key = _compute_function_fqn(
        node.name, project_id, module_dotted, class_name,
    )
    analysis.function_fqns[radon_key] = func_fqn

    props = _build_function_properties(node, class_name, radon_key, radon_cc, file_path, source)
    for accessor in accessors:
        end = accessor.end_lineno or accessor.lineno
        props["end_line"] = max(int(str(props["end_line"])), end)
        props["loc"] = int(str(props["loc"])) + _effective_loc(source, accessor.lineno, end, accessor)
        props["cognitive_complexity"] = (
            int(str(props["cognitive_complexity"])) + _compute_cognitive_complexity(accessor)
        )
    func_node = NodeData(fqn=func_fqn, label="Function", properties=props)
    analysis.nodes.append(func_node)

    _emit_function_edge(func_fqn, project_id, module_dotted, file_fqn, class_name, analysis)
    for body in (node, *accessors):
        _collect_calls(body, func_fqn, class_name, analysis)
        _collect_type_refs(body, func_fqn, analysis)
    return func_node


_Def = ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
_FunctionDef = ast.FunctionDef | ast.AsyncFunctionDef
_OVERLOAD_DECORATORS = frozenset({"overload", "typing.overload", "typing_extensions.overload"})
_PROPERTY_DECORATORS = frozenset({"property", "cached_property", "functools.cached_property"})


def _decorator_names(node: _FunctionDef) -> list[str]:
    return [
        _get_dotted_name(d.func if isinstance(d, ast.Call) else d) or "" for d in node.decorator_list
    ]


def _property_role(node: _FunctionDef) -> str | None:
    """`getter` for `@property`, `accessor` for `@name.setter` / `.deleter` / `.getter`, else None."""
    for name in _decorator_names(node):
        if name in _PROPERTY_DECORATORS:
            return "getter"
        owner, _, role = name.rpartition(".")
        if owner == node.name and role in ("setter", "deleter", "getter"):
            return "accessor"
    return None


def _bound_entities(defined: Sequence[_Def]) -> list[tuple[_Def, tuple[_FunctionDef, ...]]]:
    """Each name a scope binds to a class or function — one entity, one node — with the definition that
    is it and the definitions that add to it, in the order the names first appear.

    Python binds a name to its last definition, so a name defined twice is the second. Two cases are
    one entity written in several definitions: `@overload` stubs, which the implementation stands for
    (the last stub, in a stub file without one), and a property, whose setter and deleter add to its
    getter. Measured 2026-10-01: serena 13 and ai_council 2 rows written into another's node."""
    groups: dict[str, list[_Def]] = {}
    for node in defined:
        groups.setdefault(node.name, []).append(node)
    bound: list[tuple[_Def, tuple[_FunctionDef, ...]]] = []
    for group in groups.values():
        functions = [n for n in group if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        if len(group) == 1 or len(functions) != len(group):
            bound.append((group[-1], ()))
            continue
        getter = next((f for f in functions if _property_role(f) == "getter"), None)
        if getter is not None:
            bound.append((getter, tuple(f for f in functions if f is not getter and _property_role(f) == "accessor")))
            continue
        implementations = [f for f in functions if not set(_decorator_names(f)) & _OVERLOAD_DECORATORS]
        bound.append(((implementations or functions)[-1], ()))
    return bound


def _compute_function_fqn(
    func_name: str,
    project_id: str,
    module_dotted: str,
    class_name: str | None,
) -> tuple[str, str]:
    """Return (func_fqn, radon_key) for a function or method."""
    if class_name:
        fqn = f"{project_id}::python_function/{module_dotted}.{class_name}.{func_name}"
        return fqn, f"{class_name}.{func_name}"
    fqn = f"{project_id}::python_function/{module_dotted}.{func_name}"
    return fqn, func_name


def _build_function_properties(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    class_name: str | None,
    radon_key: str,
    radon_cc: dict[str, int],
    file_path: str,
    source: str,
) -> dict[str, object]:
    """Build the properties dict for a Function node."""
    func_name = node.name
    is_method = class_name is not None
    start = node.lineno
    end = node.end_lineno or start
    loc = _effective_loc(source, start, end, node)
    return {
        "name": func_name,
        "language": "python",
        "is_method": is_method,
        "is_async": isinstance(node, ast.AsyncFunctionDef),
        "is_static": _is_static_method(node),
        # `_x` and the name-mangled `__x` are private; only a `__x__` dunder is public protocol.
        "is_private": func_name.startswith("_") and not (
            func_name.startswith("__") and func_name.endswith("__")
        ),
        "is_accessor": _is_accessor_method(node) if is_method else False,
        "params_count": _count_params(node, is_method),
        "loc": loc,
        "cyclomatic_complexity": radon_cc.get(radon_key, 1),
        "cognitive_complexity": _compute_cognitive_complexity(node),
        "signature": _build_signature(node),
        "start_line": node.lineno,
        "end_line": node.end_lineno or (node.lineno + loc - 1),
        "file_path": file_path,
    }


def _count_params(node: ast.FunctionDef | ast.AsyncFunctionDef, is_method: bool) -> int:
    """Count parameters excluding self/cls for methods."""
    all_args = list(node.args.args) + list(node.args.kwonlyargs)
    if is_method and all_args and all_args[0].arg in ("self", "cls"):
        return len(all_args) - 1
    return len(all_args)


def _is_static_method(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Check if a function has the @staticmethod decorator."""
    return any(
        isinstance(d, ast.Name) and d.id == "staticmethod"
        for d in node.decorator_list
    )


def _has_accessor_decorator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Check for @property, @X.setter, or @X.deleter decorators."""
    for d in node.decorator_list:
        if isinstance(d, ast.Name) and d.id == "property":
            return True
        if isinstance(d, ast.Attribute) and d.attr in ("setter", "deleter"):
            return True
    return False


def _effective_body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    """Return body statements excluding pass and standalone docstrings."""
    return [s for s in node.body if not (
        isinstance(s, ast.Pass)
        or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
    )]


def _is_self_attr_return(stmt: ast.stmt) -> bool:
    """Check if statement is ``return self.<attr>``."""
    return (
        isinstance(stmt, ast.Return)
        and isinstance(stmt.value, ast.Attribute)
        and isinstance(stmt.value.value, ast.Name)
        and stmt.value.value.id == "self"
    )


def _is_self_attr_assign(stmt: ast.stmt) -> bool:
    """Check if statement is ``self.<attr> = <value>``."""
    return (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Attribute)
        and isinstance(stmt.targets[0].value, ast.Name)
        and stmt.targets[0].value.id == "self"
    )


def _is_accessor_method(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Detect accessor methods: @property, @X.setter, or trivial get_/set_ patterns."""
    if _has_accessor_decorator(node):
        return True
    body = _effective_body(node)
    if len(body) != 1:
        return False
    stmt = body[0]
    if node.name.startswith("get_") and _is_self_attr_return(stmt):
        return True
    return node.name.startswith("set_") and _is_self_attr_assign(stmt)


def _get_dotted_name(node: ast.expr) -> str | None:
    """Reconstruct a dotted name from an AST expression (e.g., attr.s → 'attr.s')."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = _get_dotted_name(node.value)
        return f"{prefix}.{node.attr}" if prefix else node.attr
    return None


def _extract_decorator_names(node: ast.ClassDef) -> list[str]:
    """Extract decorator names from a class definition.

    Handles simple decorators (@dataclass), call decorators (@dataclass(frozen=True)),
    and dotted decorators (@attr.s). Returns dotted names for Attribute decorators.
    """
    names: list[str] = []
    for d in node.decorator_list:
        if isinstance(d, ast.Name):
            names.append(d.id)
        elif isinstance(d, ast.Call):
            name = _get_dotted_name(d.func)
            if name:
                names.append(name)
        elif isinstance(d, ast.Attribute):
            name = _get_dotted_name(d)
            if name:
                names.append(name)
    return names


def _extract_base_names(node: ast.ClassDef) -> list[str]:
    """Extract base class names from a class definition (raw, before resolution)."""
    names: list[str] = []
    for base in node.bases:
        name = _get_name(base)
        if name and name != "object":
            names.append(name)
    return names


def _is_public_self_attr(node: ast.expr) -> TypeGuard[ast.Attribute]:
    """Check if *node* is ``self.<public_name>`` (non-underscore-prefixed).

    TypeGuard return narrows the argument to ``ast.Attribute`` for the
    caller, so subsequent ``node.attr`` access is well-typed.
    """
    return (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        and not node.attr.startswith("_")
    )


def _collect_class_level_public_attrs(body: list[ast.stmt]) -> set[str]:
    """Collect public attribute names from class-level Assign / AnnAssign."""
    attrs: set[str] = set()
    for item in body:
        if isinstance(item, ast.Assign):
            for target in item.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    attrs.add(target.id)
        elif (isinstance(item, ast.AnnAssign)
                and isinstance(item.target, ast.Name)
                and not item.target.id.startswith("_")):
            attrs.add(item.target.id)
    return attrs


def _collect_init_public_attrs(body: list[ast.stmt]) -> set[str]:
    """Collect public attribute names from ``self.x`` assignments in ``__init__``."""
    attrs: set[str] = set()
    for item in body:
        if not (
            isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            and item.name == "__init__"
        ):
            continue
        for stmt in ast.walk(item):
            if isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if _is_public_self_attr(target):
                        attrs.add(target.attr)
            elif isinstance(stmt, ast.AnnAssign) and _is_public_self_attr(stmt.target):
                attrs.add(stmt.target.attr)
    return attrs


def _count_public_attributes(node: ast.ClassDef) -> int:
    """Count public (non-underscore-prefixed) attributes of a class.

    Counts both class-level assignments and instance attributes in __init__.
    Excludes dunder attributes (__slots__, __all__, etc.).
    """
    return len(
        _collect_class_level_public_attrs(node.body)
        | _collect_init_public_attrs(node.body)
    )


def _emit_function_edge(
    func_fqn: str,
    project_id: str,
    module_dotted: str,
    file_fqn: str,
    class_name: str | None,
    analysis: _FileAnalysis,
) -> None:
    """Emit HAS_METHOD or DEFINES edge for a function."""
    if class_name:
        cls_fqn = f"{project_id}::python_class/{module_dotted}.{class_name}"
        analysis.edges.append(EdgeData(
            source_fqn=cls_fqn, target_fqn=func_fqn, edge_type="HAS_METHOD",
        ))
    else:
        analysis.edges.append(EdgeData(
            source_fqn=file_fqn, target_fqn=func_fqn, edge_type="DEFINES",
        ))


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _is_abstract_class(node: ast.ClassDef) -> bool:
    """Check if class is abstract (inherits ABC or has @abstractmethod)."""
    for base in node.bases:
        name = _get_name(base)
        if name in ("ABC", "ABCMeta"):
            return True

    for item in ast.walk(node):
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in item.decorator_list:
                dec_name = _get_name(dec)
                if dec_name == "abstractmethod":
                    return True
    return False


def _is_enum_class(node: ast.ClassDef) -> bool:
    """Check if class inherits from Enum."""
    for base in node.bases:
        name = _get_name(base)
        if name in ("Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"):
            return True
    return False


def _flatten_bitor_chain(node: ast.expr) -> list[ast.expr]:
    """Recursively flatten a chain of ``|`` (BitOr) binary ops into leaf nodes.

    python-statemachine uses ``event = state_a.to(state_b) | state_c.to(state_d)``
    to combine multiple transitions under one event.
    """
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten_bitor_chain(node.left) + _flatten_bitor_chain(node.right)
    return [node]


def _extract_state_machine_flow(node: ast.ClassDef) -> dict[str, object] | None:
    """Extract state machine flow from python-statemachine DSL.

    Returns ``{"states": [...], "transitions": [...]}`` or ``None``.
    """
    if not _is_state_machine_class(node):
        return None

    states: dict[str, dict[str, object]] = {}
    transitions: list[dict[str, object]] = []

    for item in node.body:
        if not isinstance(item, ast.Assign):
            continue
        if len(item.targets) != 1 or not isinstance(item.targets[0], ast.Name):
            continue
        attr_name = item.targets[0].id

        state = _try_parse_state(item.value, attr_name)
        if state:
            states[attr_name] = state
            continue
        _collect_sm_transitions(item.value, transitions)

    if not states and not transitions:
        return None
    return {"states": list(states.values()), "transitions": transitions}


def _is_state_machine_class(node: ast.ClassDef) -> bool:
    """Check if class inherits from StateMachine."""
    return any(
        (name := _get_name(base)) and "StateMachine" in name
        for base in node.bases
    )


def _try_parse_state(
    value: ast.expr, attr_name: str,
) -> dict[str, object] | None:
    """Parse a State() call, returning state info or None."""
    if not isinstance(value, ast.Call):
        return None
    func_name = (
        _get_name(value.func)
        if isinstance(value.func, (ast.Name, ast.Attribute))
        else None
    )
    if func_name != "State":
        return None
    state_info: dict[str, object] = {"name": attr_name}
    for kw in value.keywords:
        if (
            kw.arg in ("initial", "final")
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
        ):
            state_info[kw.arg] = True
    return state_info


def _collect_sm_transitions(
    value: ast.expr, transitions: list[dict[str, object]],
) -> None:
    """Flatten BitOr chain and collect transition calls."""
    for leaf in _flatten_bitor_chain(value):
        trans = _parse_transition_call(leaf)
        if trans:
            transitions.append(trans)


def _parse_transition_call(node: ast.expr) -> dict[str, object] | None:
    """Parse a single ``.to(target, ...)`` or ``.from_(source, ...)`` call.

    Returns ``{"source": str, "target": str, "cond": str|None, "unless": str|None}``
    or ``None``.
    """
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return None

    method_name = node.func.attr
    source_name = _get_name(node.func.value)
    if not source_name or not node.args:
        return None
    target_name = _get_name(node.args[0])
    if not target_name:
        return None

    cond, unless = _extract_transition_kwargs(node.keywords)

    if method_name == "to":
        return {"source": source_name, "target": target_name, "cond": cond, "unless": unless}
    if method_name == "from_":
        return {"source": target_name, "target": source_name, "cond": cond, "unless": unless}
    return None


def _extract_transition_kwargs(
    keywords: list[ast.keyword],
) -> tuple[str | None, str | None]:
    """Extract cond and unless values from transition keyword arguments."""
    cond: str | None = None
    unless: str | None = None
    for kw in keywords:
        if kw.arg in ("cond", "validators") and isinstance(kw.value, (ast.Name, ast.Attribute)):
            cond = _get_name(kw.value)
        elif kw.arg == "unless" and isinstance(kw.value, (ast.Name, ast.Attribute)):
            unless = _get_name(kw.value)
    return cond, unless


def _get_name(node: ast.expr) -> str | None:
    """Extract a simple name from an AST expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _get_radon_cc(source: str) -> dict[str, int]:
    """Get cyclomatic complexity per function from radon.

    Returns dict mapping qualified name (e.g., 'ClassName.method' or 'func') to CC value.
    """
    result: dict[str, int] = {}
    try:
        blocks = cc_visit(source)
    except Exception:
        return result

    for block in blocks:
        key = f"{block.classname}.{block.name}" if hasattr(block, "classname") and block.classname else block.name
        result[key] = block.complexity
    return result


def _build_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """Build a human-readable signature string, every parameter in Python's own order.

    Positional-only parameters and the annotations on `*args` / `**kwargs` are part of it: L6
    measures type coverage from this string, and a parameter left out of it — or printed without
    the annotation it carries — used to read as untyped (found 2026-09-23).
    """
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args = node.args
    parts = [_param_text(arg) for arg in args.posonlyargs]
    if args.posonlyargs:
        parts.append("/")
    parts.extend(_param_text(arg) for arg in args.args)
    if args.vararg:
        parts.append(f"*{_param_text(args.vararg)}")
    elif args.kwonlyargs:
        parts.append("*")
    parts.extend(_param_text(arg) for arg in args.kwonlyargs)
    if args.kwarg:
        parts.append(f"**{_param_text(args.kwarg)}")

    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({', '.join(parts)}){ret}"


def _param_text(arg: ast.arg) -> str:
    return f"{arg.arg}: {ast.unparse(arg.annotation)}" if arg.annotation else arg.arg


# ---------------------------------------------------------------------------
# Cognitive complexity
# ---------------------------------------------------------------------------


def _compute_cognitive_complexity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    """Compute cognitive complexity for a function.

    Rules:
    - +1 for each: if, elif, else, for, while, except, and, or, ternary
    - +nesting for nested control flow structures
    """
    return _walk_cognitive(node.body, nesting=0)


def _walk_cognitive(stmts: list[ast.stmt], nesting: int) -> int:
    total = 0
    for stmt in stmts:
        if isinstance(stmt, ast.If):
            total += _cognitive_if(stmt, nesting)
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            total += _cognitive_loop(stmt, nesting)
        elif isinstance(stmt, ast.Try):
            total += _cognitive_try(stmt, nesting)
        elif isinstance(stmt, ast.With):
            total += _walk_cognitive(stmt.body, nesting)
        elif isinstance(stmt, ast.Match):
            total += _cognitive_match(stmt, nesting)
        else:
            total += _count_expression_complexity(stmt)
    return total


def _cognitive_if(stmt: ast.If, nesting: int) -> int:
    """Compute cognitive complexity contribution of an if/elif/else chain."""
    total = 1 + nesting
    total += _walk_cognitive(stmt.body, nesting + 1)
    orelse = stmt.orelse
    while orelse:
        if len(orelse) == 1 and isinstance(orelse[0], ast.If):
            total += 1  # elif: +1, no nesting increment
            total += _walk_cognitive(orelse[0].body, nesting + 1)
            orelse = orelse[0].orelse
        else:
            total += 1  # else: +1
            total += _walk_cognitive(orelse, nesting + 1)
            orelse = []
    return total


def _cognitive_loop(
    stmt: ast.For | ast.AsyncFor | ast.While, nesting: int,
) -> int:
    """Compute cognitive complexity contribution of a loop."""
    total = 1 + nesting
    total += _walk_cognitive(stmt.body, nesting + 1)
    if stmt.orelse:
        total += 1
        total += _walk_cognitive(stmt.orelse, nesting + 1)
    return total


def _cognitive_try(stmt: ast.Try, nesting: int) -> int:
    """Compute cognitive complexity contribution of a try block."""
    total = _walk_cognitive(stmt.body, nesting)
    for handler in stmt.handlers:
        total += 1 + nesting
        total += _walk_cognitive(handler.body, nesting + 1)
    if stmt.orelse:
        total += _walk_cognitive(stmt.orelse, nesting)
    if stmt.finalbody:
        total += _walk_cognitive(stmt.finalbody, nesting)
    return total


def _cognitive_match(stmt: ast.Match, nesting: int) -> int:
    """Compute cognitive complexity contribution of a match statement."""
    total = 1 + nesting
    for case in stmt.cases:
        total += _walk_cognitive(case.body, nesting + 1)
    return total


def _count_expression_complexity(node: ast.AST) -> int:
    """Count complexity from boolean operators in expressions."""
    count = 0
    for child in ast.walk(node):
        if isinstance(child, ast.BoolOp):
            # Each sequence of and/or adds 1
            count += 1
        elif isinstance(child, ast.IfExp):
            count += 1
    return count


# ---------------------------------------------------------------------------
# CALLS collection
# ---------------------------------------------------------------------------


def _collect_calls(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    func_fqn: str,
    class_name: str | None,
    analysis: _FileAnalysis,
) -> None:
    """Collect function/method calls from a function body."""
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        call_func = child.func
        if isinstance(call_func, ast.Attribute):
            _handle_attribute_call(
                call_func, child.lineno, func_fqn, class_name, analysis,
            )
        elif isinstance(call_func, ast.Name):
            _handle_name_call(call_func, child.lineno, func_fqn, analysis)


def _handle_attribute_call(
    call_func: ast.Attribute,
    line: int,
    func_fqn: str,
    class_name: str | None,
    analysis: _FileAnalysis,
) -> None:
    """Handle an attribute-style call (obj.method, self.method, self.attr.method)."""
    info = _classify_attribute_call(call_func, line, class_name)
    if info:
        analysis.pending_calls.append((func_fqn, info))


def _classify_attribute_call(
    call_func: ast.Attribute, line: int, class_name: str | None,
) -> _CallInfo | None:
    """Classify an attribute call and return a CallInfo, or None."""
    # self.method()
    if isinstance(call_func.value, ast.Name) and call_func.value.id == "self":
        if class_name:
            return _CallInfo(
                name=call_func.attr, attr=None,
                confidence=0.8, line=line, is_self_call=True,
            )
        return None
    # self.attr.method()
    if (
        isinstance(call_func.value, ast.Attribute)
        and isinstance(call_func.value.value, ast.Name)
        and call_func.value.value.id == "self"
        and class_name
    ):
        return _CallInfo(
            name=call_func.value.attr, attr=call_func.attr,
            confidence=0.6, line=line, caller_class=class_name,
        )
    # obj.method()
    obj_name = _get_name(call_func.value)
    if obj_name:
        return _CallInfo(
            name=obj_name, attr=call_func.attr, confidence=0.6, line=line,
        )
    return None


def _handle_name_call(
    call_func: ast.Name,
    line: int,
    func_fqn: str,
    analysis: _FileAnalysis,
) -> None:
    """Handle a direct name call (function() or ClassName())."""
    analysis.pending_calls.append((
        func_fqn,
        _CallInfo(name=call_func.id, attr=None, confidence=0.9, line=line),
    ))


# ---------------------------------------------------------------------------
# USES_TYPE collection
# ---------------------------------------------------------------------------


def _collect_type_refs(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    func_fqn: str,
    analysis: _FileAnalysis,
) -> None:
    """Collect type references from function annotations."""
    # Parameter annotations
    for arg in node.args.args + node.args.kwonlyargs:
        if arg.annotation:
            for name in _extract_type_names(arg.annotation):
                analysis.pending_types.append((
                    func_fqn,
                    _TypeInfo(name=name, role="param"),
                ))

    # Return annotation
    if node.returns:
        for name in _extract_type_names(node.returns):
            analysis.pending_types.append((
                func_fqn,
                _TypeInfo(name=name, role="return"),
            ))


def _extract_type_names(node: ast.expr) -> list[str]:
    """Extract class names from a type annotation."""
    names: list[str] = []
    if isinstance(node, ast.Name):
        # Filter out builtins
        if node.id not in _BUILTIN_TYPES:
            names.append(node.id)
    elif isinstance(node, ast.Attribute):
        # e.g., models.User → extract "User"
        if node.attr not in _BUILTIN_TYPES:
            names.append(node.attr)
    elif isinstance(node, ast.Subscript):
        # e.g., list[Book] → extract Book
        if isinstance(node.slice, ast.Tuple):
            for elt in node.slice.elts:
                names.extend(_extract_type_names(elt))
        else:
            names.extend(_extract_type_names(node.slice))
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        # X | Y union syntax
        names.extend(_extract_type_names(node.left))
        names.extend(_extract_type_names(node.right))
    return names


_BUILTIN_TYPES = frozenset({
    "int", "str", "float", "bool", "bytes", "None", "type",
    "list", "dict", "set", "tuple", "frozenset",
    "Any", "Optional", "Union", "Callable", "Iterator", "Generator",
    "Sequence", "Mapping", "Iterable", "MutableMapping",
})


# ---------------------------------------------------------------------------
# Resolution helpers
# ---------------------------------------------------------------------------


def _collect_imports(
    tree: ast.Module,
    source_dotted: str,
    module_fqns: dict[str, str],
) -> dict[str, str]:
    """Collect import mappings: local name → source module dotted name."""
    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local = alias.asname or alias.name.split(".")[-1]
                imports[local] = alias.name
        elif isinstance(node, ast.ImportFrom):
            module_name = node.module or ""
            if node.level > 0:
                module_name = _resolve_relative(source_dotted, node.level, module_name)
            if module_name:
                for alias in node.names:
                    local = alias.asname or alias.name
                    imports[local] = module_name
    return imports


def _resolve_relative(source_dotted: str, level: int, module_name: str) -> str:
    """Resolve relative import to absolute dotted name."""
    parts = source_dotted.split(".")
    if level > len(parts) - 1:
        return ""
    base_parts = parts[: len(parts) - level]
    if module_name:
        return ".".join(base_parts) + "." + module_name
    return ".".join(base_parts)


def _resolve_class(
    name: str,
    module_dotted: str,
    imports: dict[str, str],
    all_class_fqns: dict[str, list[str]],
    project_id: str,
    module_fqns: dict[str, str],
) -> str | None:
    """Resolve a class name to its FQN."""
    candidates = all_class_fqns.get(name, [])

    # 1. Same-module class
    same_fqn = f"{project_id}::python_class/{module_dotted}.{name}"
    if same_fqn in candidates:
        return same_fqn

    # 2. Imported class
    result = _resolve_imported_class(name, imports, candidates, project_id)
    if result:
        return result

    # 3. Unique candidate
    if len(candidates) == 1:
        return candidates[0]
    return None


def _resolve_imported_class(
    name: str,
    imports: dict[str, str],
    candidates: list[str],
    project_id: str,
) -> str | None:
    """Try to resolve a class via import mappings."""
    if name not in imports:
        return None
    source_mod = imports[name]
    candidate_fqn = f"{project_id}::python_class/{source_mod}.{name}"
    if candidate_fqn in candidates:
        return candidate_fqn
    # Try src-layout alias
    if source_mod.startswith("src."):
        alias_fqn = f"{project_id}::python_class/{source_mod[4:]}.{name}"
        if alias_fqn in candidates:
            return alias_fqn
    return None


def _extract_service_prefix(module_dotted: str) -> str | None:
    """Extract service name from monorepo module path.

    'logic.src.clients.users.client' → 'logic'
    'src.bookshop.config' → None (simple project)
    'pkg.utils' → None (no .src. segment)
    """
    idx = module_dotted.find(".src.")
    if idx >= 0:
        return module_dotted[:idx]
    return None


def _best_candidate(
    candidates: list[str],
    source_mod: str,
    caller_module_dotted: str,
) -> str | None:
    """Pick best candidate FQN with same-service preference.

    When multiple FQNs match the source module substring, prefer the one
    belonging to the same monorepo service as the caller.  This prevents
    cross-service mis-resolution when several services share identical
    internal paths (e.g. ``{svc}/src/clients/users/client.py``).
    """
    matching = [fqn for fqn in candidates if source_mod in fqn]
    if not matching:
        return None
    if len(matching) == 1:
        return matching[0]

    # Prefer same-service match in monorepo layouts
    caller_svc = _extract_service_prefix(caller_module_dotted)
    if caller_svc:
        svc_prefix = f"/{caller_svc}."  # e.g. "/logic."
        same_svc = [fqn for fqn in matching if svc_prefix in fqn]
        if len(same_svc) == 1:
            return same_svc[0]
        if same_svc:
            return same_svc[0]

    return matching[0]


def _resolve_call(
    call_info: _CallInfo,
    module_dotted: str,
    local_class_fqns: dict[str, str],
    local_function_fqns: dict[str, str],
    imports: dict[str, str],
    all_class_fqns: dict[str, list[str]],
    all_function_fqns: dict[str, list[str]],
    project_id: str,
    module_fqns: dict[str, str],
    class_attr_types: dict[str, dict[str, str]] | None = None,
) -> str | None:
    """Resolve a call to a target function FQN."""
    if call_info.is_self_call:
        return _resolve_self_call(call_info, local_function_fqns)
    if call_info.attr:
        return _resolve_attr_call(
            call_info, module_dotted, imports,
            all_function_fqns, class_attr_types,
        )
    return _resolve_direct_call(
        call_info.name, local_class_fqns, local_function_fqns,
        imports, all_function_fqns, module_dotted,
    )


def _resolve_self_call(
    call_info: _CallInfo,
    local_function_fqns: dict[str, str],
) -> str | None:
    """Resolve self.method() to a local method FQN."""
    target = call_info.name
    for key, fqn in local_function_fqns.items():
        if key.endswith(f".{target}"):
            return fqn
    return None


def _resolve_attr_call(
    call_info: _CallInfo,
    module_dotted: str,
    imports: dict[str, str],
    all_function_fqns: dict[str, list[str]],
    class_attr_types: dict[str, dict[str, str]] | None,
) -> str | None:
    """Resolve obj.method() or self.attr.method() calls."""
    # Strategy 1: self.attr.method() via class attribute type inference
    if call_info.caller_class and class_attr_types:
        attr_types = class_attr_types.get(call_info.caller_class, {})
        type_name = attr_types.get(call_info.name)
        if type_name:
            method_key = f"{type_name}.{call_info.attr}"
            candidates = all_function_fqns.get(method_key, [])
            if len(candidates) == 1:
                return candidates[0]
            result = _best_candidate(candidates, module_dotted, module_dotted)
            if result:
                return result
            if candidates:
                return candidates[0]

    # Strategy 2: module.function() via imports.
    # Reaches `_resolve_attr_call` only when ``attr`` is set (the
    # call_info originated from an `obj.method` access), so coerce to
    # ``str`` for the lookup; pyright can't see the producer-side
    # invariant.
    if call_info.attr is not None and call_info.name in imports:
        source_mod = imports[call_info.name]
        candidates = all_function_fqns.get(call_info.attr, [])
        return _best_candidate(candidates, source_mod, module_dotted)
    return None


def _resolve_direct_call(
    name: str,
    local_class_fqns: dict[str, str],
    local_function_fqns: dict[str, str],
    imports: dict[str, str],
    all_function_fqns: dict[str, list[str]],
    module_dotted: str,
) -> str | None:
    """Resolve a direct function call (no attribute)."""
    if name in local_function_fqns:
        return local_function_fqns[name]
    if name in local_class_fqns:
        return None  # Class instantiation is USES_TYPE, not CALLS
    if name in imports:
        source_mod = imports[name]
        candidates = all_function_fqns.get(name, [])
        return _best_candidate(candidates, source_mod, module_dotted)
    return None


def _extract_importable_name(dotted: str) -> str | None:
    """Extract the importable Python name from a filesystem dotted path.

    Handles src-layout and monorepo structures:
    - ``src.bookshop.config``                           → ``bookshop.config``
    - ``logic.src.clients.users.client``                → ``clients.users.client``
    - ``services.api_gateway.src.api_gateway.config``   → ``api_gateway.config``

    Uses the **last** ``.src.`` occurrence for pathological nesting.
    """
    idx = dotted.rfind(".src.")
    if idx >= 0:
        return dotted[idx + 5:]  # len(".src.") == 5
    if dotted.startswith("src."):
        return dotted[4:]
    return None


def _build_src_layout_aliases(module_fqns: dict[str, str]) -> None:
    """Register src-layout aliases in module_fqns.

    Handles both simple src layouts (``src/package/``) and monorepo
    structures (``logic/src/clients/``) by extracting the importable
    name after the last ``src`` segment.
    """
    aliases: dict[str, str] = {}
    for dotted, fqn in module_fqns.items():
        alias = _extract_importable_name(dotted)
        if alias and alias != dotted and alias not in module_fqns:
            aliases[alias] = fqn
    module_fqns.update(aliases)


# ---------------------------------------------------------------------------
# Package-level metrics aggregation
# ---------------------------------------------------------------------------


def _compute_package_metrics(
    project_id: str,
    nodes: list[NodeData],
    package_fqns: dict[str, str],
) -> list[NodeData]:
    """Compute num_classes, num_functions, abstractness per package."""
    pkg_classes, pkg_functions = _group_nodes_by_package(nodes, package_fqns)

    result: list[NodeData] = []
    for dotted, pkg_fqn in package_fqns.items():
        classes = pkg_classes.get(dotted, [])
        functions = pkg_functions.get(dotted, [])
        num_classes = len(classes)
        num_abstract = sum(1 for c in classes if c.properties.get("is_abstract"))
        # No classes at all → abstractness is UNMEASURABLE, and the key is omitted.
        #
        # `abstract / total` has no value with no classes, and `0.0` claims "fully concrete" —
        # a verdict a package of pure functions never earned. Measured: 1 511 of 4 546 stored
        # zeros were packages with no classes, and together with the instability default they put
        # 1 370 packages at D = 1.0, the worst possible architectural verdict, produced by two
        # absences of data rather than by anything in the code.
        properties: dict[str, object] = {
            "num_classes": num_classes,
            "num_functions": len(functions),
        }
        if num_classes > 0:
            properties["abstractness"] = round(num_abstract / num_classes, 3)
        result.append(NodeData(fqn=pkg_fqn, label="PythonPackage", properties=properties))
    return result


def _group_nodes_by_package(
    nodes: list[NodeData],
    package_fqns: dict[str, str],
) -> tuple[dict[str, list[NodeData]], dict[str, list[NodeData]]]:
    """Group class and top-level function nodes by their parent package."""
    pkg_classes: dict[str, list[NodeData]] = defaultdict(list)
    pkg_functions: dict[str, list[NodeData]] = defaultdict(list)

    for node in nodes:
        if node.label == "Class":
            pkg = _package_for_node(node, package_fqns)
            if pkg:
                pkg_classes[pkg].append(node)
        elif node.label == "Function" and not node.properties.get("is_method"):
            pkg = _package_for_node(node, package_fqns)
            if pkg:
                pkg_functions[pkg].append(node)

    return pkg_classes, pkg_functions


def _package_for_node(
    node: NodeData, package_fqns: dict[str, str],
) -> str | None:
    """Find the parent package dotted name for a node by its FQN."""
    fqn_path = node.fqn.split("/", 1)[-1]
    parts = fqn_path.rsplit(".", 1)
    if len(parts) == 2:
        return _find_package_dotted(parts[0], package_fqns)
    return None


def _find_package_dotted(
    module_dotted: str,
    package_fqns: dict[str, str],
) -> str | None:
    """Find the immediate package dotted name for a module."""
    parts = module_dotted.split(".")
    for i in range(len(parts), 0, -1):
        candidate = ".".join(parts[:i])
        if candidate in package_fqns:
            return candidate
    return None
