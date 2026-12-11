"""L1 Structure plugin for Rust — crates and modules (`RustModule`), files (`RustFile`), directories.

Which module a file is comes from `ai_council_plugins.rust_crates` (Cargo's layout), the modules a
file declares inline from `ai_council_plugins.rust_syntax`. A module is written with every ancestor
up to its crate, so `crate::a::b` hangs under `crate::a` and the crate even where no file is
`crate::a`.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.testness import test_only_namespaces

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.l3_metrics._treesitter_base import parse_source
from ai_council_plugins.rust_crates import RustCrates
from ai_council_plugins.rust_syntax import inline_modules

from ._common import add_namespace_with_ancestors, build_directory_nodes, build_file_nodes

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

#: A file with one of these stems is the module of the directory it stands in.
_DIRECTORY_MODULE_STEMS = frozenset({"mod", "lib", "main"})


class RustStructurePlugin:
    """L1 Structure analysis for Rust projects."""

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.RUST:
            return None
        files = [f for f in context.files if f.suffix == ".rs"]
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        metadata = _build(files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure", language=Language.RUST, nodes=nodes, edges=edges, metadata=metadata,
        )


class _Modules:
    """What the files declare: each file's module, the inline ones, and which are test code."""

    def __init__(self, files: list[Path], project_path: Path) -> None:
        crates = RustCrates(project_path, files)
        self.file_modules: dict[str, str] = {}
        self.file_crate_roots: dict[str, str] = {}
        self.declared: list[tuple[str, str]] = []
        self.declaring_file: dict[str, str] = {}
        self.inline_test: set[str] = set()
        self.all: set[str] = set()
        for file in files:
            rel = str(file.relative_to(project_path))
            module = crates.module_of(file)
            self.file_modules[rel] = module
            self.file_crate_roots[rel] = crates.crate_root_of(file)
            self._declare(rel, module)
            for dotted, is_test in _inline_modules_of(file, module):
                self._declare(rel, dotted)
                if is_test:
                    self.inline_test.add(dotted)
        self.test = test_only_namespaces(self.declared) | self.inline_test

    def _declare(self, rel: str, module: str) -> None:
        self.declared.append((rel, module))
        self.declaring_file.setdefault(module, rel)
        add_namespace_with_ancestors(module, self.all)


def _inline_modules_of(file: Path, module: str) -> list[tuple[str, bool]]:
    try:
        source = file.read_bytes()
    except OSError:
        return []
    root = parse_source(source, "rust").root_node
    return [(dotted, is_test) for dotted, _body, is_test in inline_modules(root, module)]


def _build(
    files: list[Path], context: AnalysisContext, nodes: list[NodeData], edges: list[EdgeData],
) -> dict:
    pid, pp = context.project_id, context.project_path
    modules = _Modules(files, pp)
    seen_dirs = build_directory_nodes(files, pid, pp, nodes, edges)
    build_file_nodes(files, pid, pp, "rust", nodes, edges)
    package_fqns = _module_nodes(modules, pid, nodes, edges)
    _module_directories(modules, pid, seen_dirs, edges)
    file_fqns = _file_nodes(modules, pid, package_fqns, nodes, edges)
    crate_fqns = {m: fqn for m, fqn in package_fqns.items() if "." not in m}
    return {
        "package_fqns": package_fqns,
        "file_fqns": file_fqns,
        "file_modules": dict(modules.file_modules),
        "file_crate_roots": dict(modules.file_crate_roots),
        # A dict, not a list: the edit hook's per-file run merges its own L1's dicts into the full
        # run's (`reanalyze._with_own_l1`), so a module of another file stays declared there.
        "declared_modules": dict(modules.declaring_file),
        "crate_fqns": crate_fqns,
    }


def _module_nodes(
    modules: _Modules, pid: str, nodes: list[NodeData], edges: list[EdgeData],
) -> dict[str, str]:
    package_fqns: dict[str, str] = {}
    for dotted in sorted(modules.all):
        fqn = f"{pid}::rust_module/{dotted}"
        package_fqns[dotted] = fqn
        properties: dict[str, object] = {
            "name": dotted,
            "qualified_name": RustCrates.rust_path(dotted),
            "crate": dotted.split(".", 1)[0],
        }
        if dotted in modules.test:
            properties["is_test"] = True
        nodes.append(NodeData(fqn=fqn, label="RustModule", properties=properties))
        parent, _, _ = dotted.rpartition(".")
        if parent:
            edges.append(EdgeData(f"{pid}::rust_module/{parent}", fqn, "CONTAINS"))
    return package_fqns


def _module_directories(modules: _Modules, pid: str, seen_dirs: set[str], edges: list[EdgeData]) -> None:
    """A module whose files stand for one directory maps to it: `a/mod.rs`, `a/lib.rs`, or `a.rs` beside `a/`."""
    directories: dict[str, set[str]] = defaultdict(set)
    for rel, module in modules.file_modules.items():
        path = Path(rel)
        directory = path.parent if path.stem in _DIRECTORY_MODULE_STEMS else path.parent / path.stem
        if str(directory) in seen_dirs:
            directories[module].add(str(directory))
    for module, dirs in sorted(directories.items()):
        if len(dirs) == 1:
            edges.append(EdgeData(
                f"{pid}::rust_module/{module}", f"{pid}::directory/{next(iter(dirs))}", "MAPPED_TO",
                properties={"rule": "rust_module_directory"},
            ))


def _file_nodes(
    modules: _Modules, pid: str, package_fqns: dict[str, str], nodes: list[NodeData], edges: list[EdgeData],
) -> dict[str, str]:
    file_fqns: dict[str, str] = {}
    for rel, module in modules.file_modules.items():
        fqn = f"{pid}::rust_file/{rel}"
        file_fqns[rel] = fqn
        nodes.append(NodeData(fqn=fqn, label="RustFile", properties={
            "name": Path(rel).stem,
            "qualified_name": RustCrates.rust_path(module),
            "module": module,
            "crate": module.split(".", 1)[0],
            "path": rel,
        }))
        edges.append(EdgeData(fqn, f"{pid}::file/{rel}", "MAPPED_TO", properties={"rule": "single_file"}))
        edges.append(EdgeData(package_fqns[module], fqn, "CONTAINS"))
    return file_fqns
