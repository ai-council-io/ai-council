"""L2 Dependencies plugin for Rust — `use` imports, module-to-module DEPENDS_ON, coupling.

A `use` names an item through a path; the path is read by Rust's own rules from the module the `use`
stands in (`ai_council_plugins.rust_paths`), and the module the item is declared in is the longest
project module the path passes through. Every name a `use` brings in is an IMPORTS edge from the
file; a path into the project is also a dependency of the module on that module. A path written in
code (`crate::config::load()`) is a dependency too, but not an import. `extern crate` of a project
crate is a dependency on that crate.

## What it does not do

A path into code the project does not contain — `std`, a crates.io dependency — is an import marked
external and no dependency (a library is not a module of the project). A path whose first segment is
a name the module imported is read as leading outside the project (see `rust_paths`). A `use` or a
path a macro produces is not seen.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.l3_metrics._treesitter_base import parse_source
from ai_council_plugins.rust_paths import Scope, absolute, module_prefix, path_segments, use_paths
from ai_council_plugins.rust_syntax import item_name

from ._common import append_depends_on_edges, compute_coupling_metrics, test_marked_fqns

if TYPE_CHECKING:
    from pathlib import Path

    from tree_sitter import Node

    from ai_council_plugins.context import AnalysisContext
    from ai_council_plugins.rust_paths import UsePath

_SCOPED_TYPES = frozenset({"scoped_identifier", "scoped_type_identifier"})
#: Items a module declares by name — what a path's first segment may name in that module.
_ITEM_TYPES = frozenset({
    "struct_item", "enum_item", "union_item", "trait_item", "type_item", "function_item",
    "const_item", "static_item", "mod_item", "macro_definition",
})


class RustDependencyPlugin:
    """L2 Dependency analysis for Rust projects."""

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.RUST:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies", language=Language.RUST,
                errors=["L1_structure results not available"],
            )
        return _run_rust_dependencies(context, l1_result)


@dataclass
class _ParsedFile:
    rel: str
    module: str
    crate_root: str
    root: Node


def _run_rust_dependencies(context: AnalysisContext, l1_result: AnalysisResult) -> AnalysisResult:
    meta = l1_result.metadata
    package_fqns: dict[str, str] = dict(meta.get("package_fqns", {}))
    file_fqns: dict[str, str] = dict(meta.get("file_fqns", {}))
    files = _parse(context, meta)
    items = _declared_items(files)
    reader = _Reader(package_fqns, file_fqns, frozenset(meta.get("crate_fqns", {})), items)
    for parsed in files:
        reader.read(parsed)
    append_depends_on_edges(reader.edges, reader.deps)
    nodes = compute_coupling_metrics(
        reader.deps, set(package_fqns.values()), "RustModule",
        test_fqns=test_marked_fqns(l1_result),
        partial_scope=context.affected_scope is not None,
    )
    return AnalysisResult(
        layer="L2_dependencies", language=Language.RUST, nodes=nodes, edges=reader.edges,
        metadata={"package_dependencies": {f"{s}->{t}": c for (s, t), c in reader.deps.items()}},
    )


def _parse(context: AnalysisContext, meta: dict) -> list[_ParsedFile]:
    file_modules: dict[str, str] = meta.get("file_modules", {})
    crate_roots: dict[str, str] = meta.get("file_crate_roots", {})
    parsed: list[_ParsedFile] = []
    for file in context.files:
        if file.suffix != ".rs":
            continue
        rel = str(file.relative_to(context.project_path))
        if rel not in file_modules:
            continue
        source = _read(file)
        if source is None:
            continue
        root = parse_source(source, "rust").root_node
        parsed.append(_ParsedFile(rel, file_modules[rel], crate_roots.get(rel, file_modules[rel]), root))
    return parsed


def _read(file: Path) -> bytes | None:
    try:
        return file.read_bytes()
    except OSError:
        return None


def _declared_items(files: list[_ParsedFile]) -> dict[str, set[str]]:
    items: dict[str, set[str]] = defaultdict(set)

    def collect(container: Node, module: str) -> None:
        for child in container.children:
            if child.type not in _ITEM_TYPES:
                continue
            name = item_name(child)
            if name:
                items[module].add(name)
            body = child.child_by_field_name("body") if child.type == "mod_item" else None
            if body is not None:
                collect(body, f"{module}.{name}")

    for parsed in files:
        collect(parsed.root, parsed.module)
    return items


class _Reader:
    """Reads one file's uses and paths into IMPORTS edges and module dependencies."""

    def __init__(
        self,
        package_fqns: dict[str, str],
        file_fqns: dict[str, str],
        crate_names: frozenset[str],
        items: dict[str, set[str]],
    ) -> None:
        self._package_fqns = package_fqns
        self._file_fqns = file_fqns
        self._modules = frozenset(package_fqns)
        self._crate_names = crate_names
        self._items = items
        self.edges: list[EdgeData] = []
        self.deps: dict[tuple[str, str], int] = defaultdict(int)

    def read(self, parsed: _ParsedFile) -> None:
        self._walk(parsed.root, parsed.module, parsed)

    def _scope(self, module: str, parsed: _ParsedFile) -> Scope:
        return Scope(
            module=module, crate_root=parsed.crate_root, modules=self._modules,
            crate_names=self._crate_names, local_items=self._items.get(module, frozenset()),
        )

    def _walk(self, node: Node, module: str, parsed: _ParsedFile) -> None:
        for child in node.children:
            if child.type == "use_declaration":
                for use in use_paths(child):
                    self._import(use, module, parsed)
            elif child.type == "extern_crate_declaration":
                self._depend(module, ("", item_name(child)), parsed)
            elif child.type in _SCOPED_TYPES:
                segments = path_segments(child)
                if segments is not None:
                    self._depend(module, segments, parsed)
            elif child.type == "mod_item":
                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk(body, f"{module}.{item_name(child)}", parsed)
            else:
                self._walk(child, module, parsed)

    def _target(self, segments: tuple[str, ...], module: str, parsed: _ParsedFile) -> str | None:
        path = absolute(segments, self._scope(module, parsed))
        return module_prefix(path, self._modules) if path is not None else None

    def _import(self, use: UsePath, module: str, parsed: _ParsedFile) -> None:
        source_fqn = self._file_fqns.get(parsed.rel)
        if source_fqn is None:
            return
        target = self._target(use.segments, module, parsed)
        written_path = ".".join(s for s in use.segments if s)
        self.edges.append(EdgeData(
            source_fqn=source_fqn,
            target_fqn=self._package_fqns[target] if target else f"external::rust_module/{written_path}",
            edge_type="IMPORTS",
            properties={
                "import_name": use.written,
                "is_external": target is None,
                "is_wildcard": use.glob,
                "symbols": ["*" if use.glob else (use.segments[-1] if use.segments else "")],
            },
        ))
        self._count(module, target)

    def _depend(self, module: str, segments: tuple[str, ...], parsed: _ParsedFile) -> None:
        self._count(module, self._target(segments, module, parsed))

    def _count(self, module: str, target: str | None) -> None:
        if target is None or target == module or module not in self._package_fqns:
            return
        self.deps[(self._package_fqns[module], self._package_fqns[target])] += 1
