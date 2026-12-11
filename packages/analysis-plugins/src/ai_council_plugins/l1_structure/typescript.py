"""L1 Structure plugin for TypeScript/JavaScript — detects packages, modules."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_REEXPORT_RE = re.compile(r"""export\s+\{[^}]*\}\s+from\s+['"]([^'"]+)['"]""")

_TS_JS_SUFFIXES = frozenset({".ts", ".tsx", ".js", ".jsx"})
_TS_JS_LANGUAGES = frozenset({Language.TYPESCRIPT, Language.JAVASCRIPT})


class TypeScriptStructurePlugin:
    """L1 Structure analysis for TypeScript/JavaScript projects.

    Creates:
      - File nodes (each .ts/.tsx/.js/.jsx file)
      - Directory nodes (deduplicated)
      - TSPackage node (from package.json)
      - TSModule nodes (each .ts/.tsx/.js/.jsx file)
      - CONTAINS edges (TSPackage→TSModule, Directory→File)
      - MAPPED_TO edges (TSModule→File, TSPackage→Directory)
    """

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language not in _TS_JS_LANGUAGES:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        ts_files = [f for f in context.files if f.suffix in _TS_JS_SUFFIXES]
        meta = _build_all_ts_nodes(ts_files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure",
            language=context.language,
            nodes=nodes,
            edges=edges,
            metadata=meta,
        )


def _build_all_ts_nodes(
    ts_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict:
    """Orchestrate creation of all TS/JS structure nodes and edges."""
    pkg_info = _parse_package_json(context.project_path)
    pkg_fqn, pkg_name_dotted = _create_package_node(
        pkg_info, context.project_id, context.project_path, nodes,
    )
    _build_directory_nodes(
        ts_files, context.project_path, context.project_id, pkg_fqn, nodes, edges,
    )
    module_fqns = _build_file_and_module_nodes(
        ts_files, context.project_path, context.project_id,
        pkg_fqn, nodes, edges, language_value=context.language.value,
    )
    return {"module_fqns": module_fqns, "package_fqn": pkg_fqn, "package_name": pkg_name_dotted}


# ---------------------------------------------------------------------------
# Package node
# ---------------------------------------------------------------------------


def _create_package_node(
    pkg_info: dict,
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
) -> tuple[str, str]:
    """Create a TSPackage node and return (pkg_fqn, dotted_name)."""
    pkg_name = pkg_info.get("name", project_path.name)
    dotted_pkg = _normalize_npm_name(pkg_name)
    pkg_fqn = f"{project_id}::ts_package/{dotted_pkg}"

    nodes.append(NodeData(
        fqn=pkg_fqn,
        label="TSPackage",
        properties={
            "name": pkg_name,
            "qualified_name": dotted_pkg,
            "version": pkg_info.get("version", ""),
            "is_workspace": False,
            "package_manager": "npm",
        },
    ))
    return pkg_fqn, dotted_pkg


# ---------------------------------------------------------------------------
# Directory nodes
# ---------------------------------------------------------------------------


def _collect_directory_keys(
    ts_files: list[Path], project_path: Path,
) -> set[str]:
    """Collect unique relative directory paths from file list."""
    seen: set[str] = set()
    for file_path in ts_files:
        rel_path = file_path.relative_to(project_path)
        for parent in rel_path.parents:
            if parent != Path("."):
                seen.add(str(parent))
    return seen


def _emit_directory_nodes(
    seen_dirs: set[str], project_id: str, nodes: list[NodeData],
) -> None:
    """Create a Directory NodeData for each unique directory."""
    for dir_key in seen_dirs:
        nodes.append(NodeData(
            fqn=f"{project_id}::directory/{dir_key}",
            label="Directory",
            properties={"path": dir_key, "name": Path(dir_key).name},
        ))


def _emit_directory_containment_edges(
    seen_dirs: set[str], project_id: str, edges: list[EdgeData],
) -> None:
    """Create Directory CONTAINS Directory edges."""
    for dir_key in sorted(seen_dirs):
        parent_key = str(Path(dir_key).parent)
        if parent_key != "." and parent_key in seen_dirs:
            edges.append(EdgeData(
                source_fqn=f"{project_id}::directory/{parent_key}",
                target_fqn=f"{project_id}::directory/{dir_key}",
                edge_type="CONTAINS",
            ))


def _emit_package_root_mapping(
    seen_dirs: set[str],
    project_id: str,
    pkg_fqn: str,
    edges: list[EdgeData],
) -> None:
    """Add a MAPPED_TO edge from the package to its root directory."""
    root_dir = "src" if "src" in seen_dirs else ""
    if root_dir:
        edges.append(EdgeData(
            source_fqn=pkg_fqn,
            target_fqn=f"{project_id}::directory/{root_dir}",
            edge_type="MAPPED_TO",
            properties={"rule": "package_json_directory"},
        ))


def _build_directory_nodes(
    ts_files: list[Path],
    project_path: Path,
    project_id: str,
    pkg_fqn: str,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> set[str]:
    """Create Directory nodes and MAPPED_TO edge for package root."""
    seen_dirs = _collect_directory_keys(ts_files, project_path)
    _emit_directory_nodes(seen_dirs, project_id, nodes)
    _emit_directory_containment_edges(seen_dirs, project_id, edges)
    _emit_package_root_mapping(seen_dirs, project_id, pkg_fqn, edges)
    return seen_dirs


# ---------------------------------------------------------------------------
# File + Module nodes
# ---------------------------------------------------------------------------


def _read_file_source(file_path: Path) -> tuple[str, int]:
    """Read file content and return (source, line_count)."""
    try:
        source = file_path.read_text(encoding="utf-8")
        return source, len(source.splitlines())
    except (OSError, UnicodeDecodeError):
        return "", 0


def _make_file_node(
    rel_path: Path,
    file_path: Path,
    project_id: str,
    language_value: str,
    loc: int,
) -> NodeData:
    """Build a single File NodeData."""
    return NodeData(
        fqn=f"{project_id}::file/{rel_path}",
        label="File",
        properties={
            "path": str(rel_path),
            "language": language_value,
            "name": file_path.name,
            "extension": file_path.suffix,
            "loc": loc,
        },
    )


def _make_module_node(
    mod_fqn: str,
    dotted: str,
    rel_path: Path,
    source: str,
    file_path: Path,
) -> NodeData:
    """Build a single TSModule NodeData."""
    is_barrel = file_path.stem == "index" and bool(_REEXPORT_RE.search(source))
    is_declaration = file_path.suffix == ".d.ts" or file_path.name.endswith(".d.ts")

    return NodeData(
        fqn=mod_fqn,
        label="TSModule",
        properties={
            "name": dotted,
            "qualified_name": dotted,
            "module_system": "esm",
            "is_declaration": is_declaration,
            "is_barrel": is_barrel,
            "path": str(rel_path),
        },
    )


def _compute_module_dotted(rel_path: Path) -> str:
    """Derive dotted module name from a relative file path."""
    module_path = str(rel_path.with_suffix(""))
    if module_path.startswith("src/"):
        module_path = module_path[4:]
    return module_path.replace("/", ".")


def _emit_file_and_module(
    file_path: Path, rel_path: Path, project_id: str,
    pkg_fqn: str, language_value: str,
    nodes: list[NodeData], edges: list[EdgeData],
) -> tuple[str, str]:
    """Create one File + TSModule node with edges; return (dotted, mod_fqn)."""
    source, loc = _read_file_source(file_path)
    file_fqn = f"{project_id}::file/{rel_path}"
    nodes.append(_make_file_node(rel_path, file_path, project_id, language_value, loc))
    _emit_dir_contains_file_edge(rel_path, file_fqn, project_id, edges)

    dotted = _compute_module_dotted(rel_path)
    mod_fqn = f"{project_id}::ts_module/{dotted}"
    nodes.append(_make_module_node(mod_fqn, dotted, rel_path, source, file_path))
    _emit_module_edges(mod_fqn, file_fqn, pkg_fqn, edges)
    return dotted, mod_fqn


def _build_file_and_module_nodes(
    ts_files: list[Path],
    project_path: Path,
    project_id: str,
    pkg_fqn: str,
    nodes: list[NodeData],
    edges: list[EdgeData],
    *,
    language_value: str = "typescript",
) -> dict[str, str]:
    """Create File and TSModule nodes with edges."""
    module_fqns: dict[str, str] = {}
    for file_path in ts_files:
        rel_path = file_path.relative_to(project_path)
        dotted, mod_fqn = _emit_file_and_module(
            file_path, rel_path, project_id, pkg_fqn,
            language_value, nodes, edges,
        )
        module_fqns[dotted] = mod_fqn
    return module_fqns


def _emit_dir_contains_file_edge(
    rel_path: Path,
    file_fqn: str,
    project_id: str,
    edges: list[EdgeData],
) -> None:
    """Add a Directory CONTAINS File edge if not at project root."""
    parent_rel = rel_path.parent
    if parent_rel != Path("."):
        edges.append(EdgeData(
            source_fqn=f"{project_id}::directory/{parent_rel}",
            target_fqn=file_fqn,
            edge_type="CONTAINS",
        ))


def _emit_module_edges(
    mod_fqn: str,
    file_fqn: str,
    pkg_fqn: str,
    edges: list[EdgeData],
) -> None:
    """Add MAPPED_TO (module→file) and CONTAINS (package→module) edges."""
    edges.append(EdgeData(
        source_fqn=mod_fqn,
        target_fqn=file_fqn,
        edge_type="MAPPED_TO",
        properties={"rule": "single_file_module"},
    ))
    edges.append(EdgeData(
        source_fqn=pkg_fqn,
        target_fqn=mod_fqn,
        edge_type="CONTAINS",
    ))


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------


def _parse_package_json(project_path: Path) -> dict:
    """Parse package.json if present."""
    pkg_path = project_path / "package.json"
    if not pkg_path.exists():
        return {}
    try:
        return json.loads(pkg_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _normalize_npm_name(name: str) -> str:
    """Normalize npm package name to dotted form.

    @scope/pkg → scope.pkg
    pkg → pkg
    """
    name = name.lstrip("@")
    return name.replace("/", ".").replace("-", "_")
