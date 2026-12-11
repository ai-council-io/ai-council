"""L1 Structure plugin for Python — detects files, directories, packages, modules."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext


class PythonStructurePlugin:
    """L1 Structure analysis for Python projects.

    Creates:
      - File nodes (each .py file)
      - Directory nodes (deduplicated)
      - PythonPackage nodes (directories with __init__.py)
      - PythonModule nodes (each .py file except __init__.py)
      - CONTAINS edges (Directory→File, PythonPackage→PythonPackage, PythonPackage→PythonModule)
      - MAPPED_TO edges (PythonModule→File, PythonPackage→Directory)
    """

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.PYTHON:
            return None

        py_files = [f for f in context.files if f.suffix == ".py"]
        package_dirs, namespace_pkg_dirs = _classify_directories(py_files, context.project_path)

        nodes: list[NodeData] = []
        edges: list[EdgeData] = []

        seen_dirs = _build_directory_nodes(py_files, context, nodes, edges)
        _build_file_nodes(py_files, context, nodes, edges, seen_dirs)

        package_fqns: dict[str, str] = {}
        package_dotted_names: set[str] = set()
        _build_package_nodes(
            package_dirs, namespace_pkg_dirs, context,
            nodes, edges, package_fqns, package_dotted_names,
        )

        module_fqns: dict[str, str] = {}
        _build_module_nodes(py_files, context, nodes, edges, module_fqns)
        _build_containment_edges(package_dotted_names, package_fqns, module_fqns, edges)

        return AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            nodes=nodes,
            edges=edges,
            metadata={"module_fqns": module_fqns, "package_fqns": package_fqns},
        )


def _classify_directories(
    py_files: list[Path], project_path: Path,
) -> tuple[set[Path], set[Path]]:
    """Identify regular packages (with __init__.py) and namespace packages."""
    package_dirs: set[Path] = set()
    for f in py_files:
        if f.name == "__init__.py":
            package_dirs.add(f.parent)

    namespace_pkg_dirs: set[Path] = set()
    for f in py_files:
        if f.name != "__init__.py":
            parent = f.parent
            if parent not in package_dirs and parent.relative_to(project_path) != Path("."):
                namespace_pkg_dirs.add(parent)

    return package_dirs, namespace_pkg_dirs


def _build_directory_nodes(
    py_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> set[str]:
    """Create Directory nodes and Directory→Directory CONTAINS edges."""
    seen_dirs: set[str] = set()
    for file_path in py_files:
        rel_path = file_path.relative_to(context.project_path)
        for parent in rel_path.parents:
            if parent == Path("."):
                continue
            dir_key = str(parent)
            if dir_key not in seen_dirs:
                seen_dirs.add(dir_key)
                nodes.append(NodeData(
                    fqn=f"{context.project_id}::directory/{parent}",
                    label="Directory",
                    properties={"path": str(parent), "name": parent.name},
                ))

    for dir_key in sorted(seen_dirs):
        parent_key = str(Path(dir_key).parent)
        if parent_key != "." and parent_key in seen_dirs:
            edges.append(EdgeData(
                source_fqn=f"{context.project_id}::directory/{parent_key}",
                target_fqn=f"{context.project_id}::directory/{dir_key}",
                edge_type="CONTAINS",
            ))
    return seen_dirs


def _build_file_nodes(
    py_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
    seen_dirs: set[str],
) -> None:
    """Create File nodes and Directory→File CONTAINS edges."""
    for file_path in py_files:
        rel_path = file_path.relative_to(context.project_path)
        file_fqn = f"{context.project_id}::file/{rel_path}"
        try:
            loc = len(file_path.read_text(encoding="utf-8").splitlines())
        except (OSError, UnicodeDecodeError):
            loc = 0
        nodes.append(NodeData(
            fqn=file_fqn, label="File",
            properties={"path": str(rel_path), "language": "python",
                        "name": file_path.name, "extension": ".py", "loc": loc},
        ))
        parent_rel = rel_path.parent
        if parent_rel != Path("."):
            edges.append(EdgeData(
                source_fqn=f"{context.project_id}::directory/{parent_rel}",
                target_fqn=file_fqn, edge_type="CONTAINS",
            ))


def _build_package_nodes(
    package_dirs: set[Path],
    namespace_pkg_dirs: set[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
    package_fqns: dict[str, str],
    package_dotted_names: set[str],
) -> None:
    """Create PythonPackage nodes (regular + namespace) with MAPPED_TO edges."""
    for pkg_dir, is_namespace in [
        *((d, False) for d in sorted(package_dirs)),
        *((d, True) for d in sorted(namespace_pkg_dirs)),
    ]:
        rel_dir = pkg_dir.relative_to(context.project_path)
        dotted = str(rel_dir).replace("/", ".")
        pkg_fqn = f"{context.project_id}::python_package/{dotted}"
        package_dotted_names.add(dotted)
        package_fqns[dotted] = pkg_fqn
        nodes.append(NodeData(
            fqn=pkg_fqn, label="PythonPackage",
            properties={"name": dotted, "path": str(rel_dir),
                        "has_init": not is_namespace, "is_namespace_pkg": is_namespace},
        ))
        edges.append(EdgeData(
            source_fqn=pkg_fqn,
            target_fqn=f"{context.project_id}::directory/{rel_dir}",
            edge_type="MAPPED_TO",
        ))


def _build_module_nodes(
    py_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
    module_fqns: dict[str, str],
) -> None:
    """Create PythonModule nodes with MAPPED_TO edges to files."""
    for file_path in py_files:
        if file_path.name == "__init__.py":
            continue
        rel_path = file_path.relative_to(context.project_path)
        dotted = str(rel_path.with_suffix("")).replace("/", ".")
        mod_fqn = f"{context.project_id}::python_module/{dotted}"
        module_fqns[dotted] = mod_fqn
        nodes.append(NodeData(
            fqn=mod_fqn, label="PythonModule",
            properties={"name": dotted, "path": str(rel_path), "simple_name": file_path.stem},
        ))
        edges.append(EdgeData(
            source_fqn=mod_fqn,
            target_fqn=f"{context.project_id}::file/{rel_path}",
            edge_type="MAPPED_TO",
        ))


def _build_containment_edges(
    package_dotted_names: set[str],
    package_fqns: dict[str, str],
    module_fqns: dict[str, str],
    edges: list[EdgeData],
) -> None:
    """Build CONTAINS edges: Package→Package and Package→Module."""
    for dotted in package_dotted_names:
        parent_dotted = ".".join(dotted.split(".")[:-1])
        if parent_dotted and parent_dotted in package_fqns:
            edges.append(EdgeData(
                source_fqn=package_fqns[parent_dotted],
                target_fqn=package_fqns[dotted],
                edge_type="CONTAINS",
            ))

    for dotted, mod_fqn in module_fqns.items():
        parent_dotted = ".".join(dotted.split(".")[:-1])
        if parent_dotted in package_fqns:
            edges.append(EdgeData(
                source_fqn=package_fqns[parent_dotted],
                target_fqn=mod_fqn,
                edge_type="CONTAINS",
            ))
