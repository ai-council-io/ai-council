"""L3 Metrics plugin for Rust — types, traits, functions and methods (tree-sitter), the edges between
them, and the calls that name one function by rustc's own rules (`_rust_names`, ADR-158).

A struct, an enum, a union and a trait are each a `Class` (`kind` says which; a trait is the
interface of the graph's vocabulary). A free function is defined by its file; a method by the `impl`
that writes it, named where that impl stands — `{impl module}.{Type}.{method}` — and attached to its
type's class by HAS_METHOD wherever the type is declared. A method of a TRAIT impl always carries a
suffix of the trait it implements (`fmt@…`): another impl of the same type, with a method of that
name, may stand in a file the edit hook does not read, and a name computed differently there than by
the full analysis would replace the node on every edit.

## What it does not do

A type the project does not contain (`impl MyTrait for String`) has no class: its methods are defined
by their file and nothing hangs them under a type. Inherent methods of one type in two files under one
name (`impl Foo<u8>` and `impl Foo<u16>`, each with `new`) are told apart only within one file. Items
inside a function body and those a macro expands are not read (`_rust_items`), nor are calls inside a
macro's tokens (`_rust_calls`).
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.node_identity import distinct_names, entity_suffix
from ai_council_plugins.rust_syntax import attribute_paths, first_row

from ._calls import CallResolution, resolve_calls
from ._common import avg_complexity, is_get_set_accessor
from ._identity import one_row_per_entity
from ._rust_calls import RustCallReader
from ._rust_items import RsFile, RsFunction, RsImpl, RsType, read_file
from ._rust_names import ProjectModules, RustNames
from ._treesitter_base import (
    compute_cognitive,
    compute_cyclomatic,
    count_parameters,
    declaration_loc,
    effective_loc,
    node_text,
    parse_source,
)

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext

_NOT_IDENTIFIER = re.compile(r"\W+")
_WHITESPACE = re.compile(r"\s+")


class RustMetricsPlugin:
    """L3 Code Metrics analysis for Rust projects."""

    @hookimpl
    def compute_metrics(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.RUST:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L3_metrics", language=Language.RUST, errors=["L1_structure results not available"],
            )
        return _RustMetrics(context, l1_result).run()


class _RustMetrics:
    """One run over a project's (or one file's) Rust sources."""

    def __init__(self, context: AnalysisContext, l1_result: AnalysisResult) -> None:
        self._context = context
        self._pid = context.project_id
        meta = l1_result.metadata
        self._file_fqns: dict[str, str] = dict(meta.get("file_fqns", {}))
        self._files = _read_files(context, meta)
        for rs_file in self._files:
            _name_functions(self._pid, rs_file)
        self._names = RustNames(self._pid, self._files, ProjectModules.from_l1(meta))
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []

    def run(self) -> AnalysisResult:
        methods = self._functions()
        self._classes(methods)
        self.edges.extend(self._names.inheritance_edges())
        calls = self._calls()
        for node in self.nodes:
            if node.label == "Function":
                sites, resolved = calls.per_caller.get(node.fqn, (0, 0))
                node.properties["call_sites"] = sites
                node.properties["calls_resolved"] = resolved
        self.edges.extend(calls.edges)
        for rs_file in self._files:
            self.nodes.append(NodeData(
                fqn=f"{self._pid}::file/{rs_file.rel}", label="File",
                properties={"effective_loc": effective_loc(rs_file.root), "path": rs_file.rel},
            ))
        class_fqns = {t.dotted: self._names.class_fqn(t) for f in self._files for t in f.types}
        return AnalysisResult(
            layer="L3_metrics", language=Language.RUST, nodes=one_row_per_entity(self.nodes), edges=self.edges,
            metadata={"class_fqns": class_fqns, "calls": calls.metadata()},
        )

    def _calls(self) -> CallResolution:
        functions = [f for rs_file in self._files for f in _all_functions(rs_file)]
        reader = RustCallReader(self._names, functions)
        for function in functions:
            reader.read(function)
        return resolve_calls(reader.sites, self._names.index)

    def _functions(self) -> dict[str, list[NodeData]]:
        """Every function's node; returns the method nodes each class fqn holds."""
        held: dict[str, list[NodeData]] = {}
        for rs_file in self._files:
            for function in _all_functions(rs_file):
                node = _function_node(function, rs_file.rel)
                self.nodes.append(node)
                owner = self._owner_class(function)
                if owner is not None:
                    held.setdefault(owner, []).append(node)
                    self.edges.append(EdgeData(owner, function.fqn, "HAS_METHOD"))
                if owner is None or self._declared_elsewhere(owner, rs_file.rel):
                    self.edges.append(EdgeData(self._file_fqns[rs_file.rel], function.fqn, "DEFINES"))
        return held

    def _owner_class(self, function: RsFunction) -> str | None:
        owner = function.owner
        if isinstance(owner, RsType):
            return self._names.class_fqn(owner)
        if isinstance(owner, RsImpl):
            answer = self._names.owner_of(owner)
            return answer.fqn if answer.kind == "class" and answer.fqn in self._names.type_by_class else None
        return None

    def _declared_elsewhere(self, class_fqn: str, rel: str) -> bool:
        rs_type = self._names.type_by_class.get(class_fqn)
        return rs_type is None or rs_type.file != rel

    def _classes(self, held: dict[str, list[NodeData]]) -> None:
        for rs_file in self._files:
            for rs_type in rs_file.types:
                fqn = self._names.class_fqn(rs_type)
                self.nodes.append(_class_node(rs_type, fqn, held.get(fqn, [])))
                self.edges.append(EdgeData(self._file_fqns[rs_file.rel], fqn, "DEFINES"))
                self.edges.append(EdgeData(f"{self._pid}::file/{rs_file.rel}", fqn, "DEFINES"))


def _read_files(context: AnalysisContext, meta: dict) -> list[RsFile]:
    file_modules: dict[str, str] = meta.get("file_modules", {})
    crate_roots: dict[str, str] = meta.get("file_crate_roots", {})
    files: list[RsFile] = []
    for path in context.files:
        rel = str(path.relative_to(context.project_path))
        if path.suffix != ".rs" or rel not in file_modules:
            continue
        source = _read(path)
        if source is not None:
            root = parse_source(source, "rust").root_node
            files.append(read_file(rel, file_modules[rel], crate_roots.get(rel, file_modules[rel]), root))
    return files


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _all_functions(rs_file: RsFile) -> list[RsFunction]:
    return [
        *rs_file.functions,
        *(m for t in rs_file.types for m in t.methods),
        *(m for impl in rs_file.impls for m in impl.methods),
    ]


def _name_functions(project_id: str, rs_file: RsFile) -> None:
    """Give every function its fqn — from the file alone, so the edit hook names it as the full run does."""
    prefix = f"{project_id}::rust_function"
    for function in rs_file.functions:
        function.fqn = f"{prefix}/{function.module}.{function.name}"
    for rs_type in rs_file.types:
        for method in rs_type.methods:
            method.fqn = f"{prefix}/{rs_type.dotted}.{method.name}"
    inherent = [(impl, m) for impl in rs_file.impls if impl.trait is None for m in impl.methods]
    names = distinct_names([(f"{_type_name(impl)}.{m.name}", _normalised(impl.self_type)) for impl, m in inherent])
    for (impl, method), name in zip(inherent, names, strict=True):
        method.fqn = f"{prefix}/{impl.module}.{name}"
    for impl in rs_file.impls:
        if impl.trait is not None:
            suffix = entity_suffix(_normalised(impl.trait))
            for method in impl.methods:
                method.fqn = f"{prefix}/{impl.module}.{_type_name(impl)}.{method.name}{suffix}"


def _type_name(impl: RsImpl) -> str:
    """The name an impl's type is written with — `Foo` for `impl<T> Tr for &'a Foo<T>`."""
    written = impl.self_type
    while written is not None and written.type in ("reference_type", "pointer_type", "generic_type"):
        written = written.child_by_field_name("type")
    if written is None:
        return "_"
    return _NOT_IDENTIFIER.sub("_", node_text(written).rsplit("::", 1)[-1]).strip("_") or "_"


def _normalised(node: Node | None) -> str:
    return _WHITESPACE.sub("", node_text(node)) if node is not None else ""


def _visibility(item: Node, function: RsFunction) -> str:
    modifier = next((c for c in item.children if c.type == "visibility_modifier"), None)
    if modifier is None:
        trait_bound = isinstance(function.owner, RsType) or (
            isinstance(function.owner, RsImpl) and function.owner.trait is not None
        )
        return "public" if trait_bound else "private"
    text = _WHITESPACE.sub("", node_text(modifier))
    if text == "pub":
        return "public"
    return "crate" if text == "pub(crate)" else "restricted"


def _function_node(function: RsFunction, rel: str) -> NodeData:
    node = function.node
    body = node.child_by_field_name("body")
    params = node.child_by_field_name("parameters")
    modifiers = next((c for c in node.children if c.type == "function_modifiers"), None)
    visibility = _visibility(node, function)
    cyclomatic = compute_cyclomatic(body, "rust") if body is not None else 1
    loc = declaration_loc(node)
    properties: dict[str, object] = {
        "name": function.name, "language": "rust",
        "is_method": function.owner is not None,
        "is_async": modifiers is not None and "async" in node_text(modifiers).split(),
        "is_static": function.owner is not None and not function.has_self,
        "is_private": visibility == "private", "is_abstract": body is None, "visibility": visibility,
        "params_count": count_parameters(params), "loc": loc,
        "cyclomatic_complexity": cyclomatic,
        "cognitive_complexity": compute_cognitive(body, "rust") if body is not None else 0,
        "signature": f"{function.name}{node_text(params) if params is not None else '()'}",
        "start_line": first_row(node) + 1, "end_line": node.end_point[0] + 1, "file_path": rel,
        "is_accessor": is_get_set_accessor(function.name, cyclomatic, loc),
    }
    if function.is_test:
        properties["is_test"] = True
    return NodeData(fqn=function.fqn, label="Function", properties=properties)


def _class_node(rs_type: RsType, fqn: str, methods: list[NodeData]) -> NodeData:
    node = rs_type.node
    is_trait = rs_type.kind == "trait"
    bounds = node.child_by_field_name("bounds")
    properties: dict[str, object] = {
        "name": rs_type.name, "language": "rust", "kind": rs_type.kind,
        "is_abstract": is_trait, "is_interface": is_trait, "is_trait": False,
        "is_enum": rs_type.kind == "enum", "is_record": False, "is_struct": rs_type.kind == "struct",
        "is_object": False, "methods_count": len(methods), "complexity_avg": avg_complexity(methods),
        "loc": declaration_loc(node), "start_line": first_row(node) + 1, "end_line": node.end_point[0] + 1,
        "file_path": rs_type.file, "decorators": json.dumps(attribute_paths(node)),
        "base_names": json.dumps([node_text(b) for b in bounds.named_children] if bounds is not None else []),
        "public_attributes_count": _public_fields(node),
    }
    if rs_type.is_test:
        properties["is_test"] = True
    return NodeData(fqn=fqn, label="Class", properties=properties)


def _public_fields(node: Node) -> int:
    body = node.child_by_field_name("body")
    if body is None or body.type != "field_declaration_list":
        return 0
    return sum(
        1 for field in body.named_children
        if field.type == "field_declaration" and any(c.type == "visibility_modifier" for c in field.children)
    )
