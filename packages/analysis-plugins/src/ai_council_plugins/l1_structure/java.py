"""L1 Structure plugin for Java — files, directories, packages.

Mirrors the C# plugin (Java also organises code into dotted packages).  A Java
file declares at most one ``package a.b.c;`` and, by the Maven/Gradle folder
convention, lives under ``a/b/c/``, so a package maps to a directory the same
way a C# namespace does.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_shared.testness import test_only_namespaces

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._common import (
    add_namespace_with_ancestors,
    build_directory_nodes,
    build_file_nodes,
)

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# ``package a.b.c;`` — Java requires the trailing semicolon.
_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)


class JavaStructurePlugin:
    """L1 Structure analysis for Java projects.

    Creates File, Directory, JavaPackage and JavaFile nodes plus CONTAINS
    (package hierarchy, package→file, directory→file) and MAPPED_TO
    (file→File, package→Directory) edges.
    """

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.JAVA:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        java_files = [f for f in context.files if f.suffix == ".java"]
        meta = _build_all_java_nodes(java_files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure",
            language=Language.JAVA,
            nodes=nodes,
            edges=edges,
            metadata=meta,
        )


def _build_all_java_nodes(
    java_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict:
    """Orchestrate creation of all Java structure nodes and edges."""
    pid, pp = context.project_id, context.project_path
    file_packages, all_packages = _collect_file_packages(java_files)

    seen_dirs = build_directory_nodes(java_files, pid, pp, nodes, edges)
    build_file_nodes(java_files, pid, pp, "java", nodes, edges)
    package_fqns = _build_package_nodes(
        all_packages, file_packages, java_files, pid, pp, seen_dirs, nodes, edges,
    )
    file_fqns = _build_java_file_nodes(
        java_files, file_packages, pid, pp, nodes, edges,
    )
    _build_package_hierarchy(
        all_packages, package_fqns, file_packages, file_fqns, java_files, pp, edges,
    )
    return {"package_fqns": package_fqns, "file_fqns": file_fqns}


def _extract_package(source: str) -> str | None:
    """Return the package declared in Java source, or None."""
    match = _PACKAGE_RE.search(source)
    return match.group(1) if match else None


def _collect_file_packages(
    java_files: list[Path],
) -> tuple[dict[Path, str | None], set[str]]:
    """Extract the package per file and the set of all packages
    (including ancestor packages)."""
    file_packages: dict[Path, str | None] = {}
    all_packages: set[str] = set()

    for file_path in java_files:
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            source = ""
        pkg = _extract_package(source)
        file_packages[file_path] = pkg
        if pkg:
            add_namespace_with_ancestors(pkg, all_packages)

    return file_packages, all_packages


def _build_package_nodes(
    all_packages: set[str],
    file_packages: dict[Path, str | None],
    java_files: list[Path],
    project_id: str,
    project_path: Path,
    seen_dirs: set[str],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    """Create JavaPackage nodes; MAPPED_TO a directory when all files of the
    package share one (folder convention)."""
    pkg_dirs = _package_directories(file_packages, java_files, project_path)
    package_fqns: dict[str, str] = {}

    test_packages = test_only_namespaces([
        (str(fp.relative_to(project_path)), pkg)
        for fp, pkg in file_packages.items()
        if pkg
    ])

    for pkg in sorted(all_packages):
        pkg_fqn = f"{project_id}::java_package/{pkg}"
        package_fqns[pkg] = pkg_fqn
        properties: dict[str, object] = {"name": pkg, "qualified_name": pkg}
        if pkg in test_packages:
            properties["is_test"] = True
        nodes.append(NodeData(
            fqn=pkg_fqn,
            label="JavaPackage",
            properties=properties,
        ))
        dirs = pkg_dirs.get(pkg)
        if dirs and len(dirs) == 1:
            rel_dir = next(iter(dirs))
            if rel_dir in seen_dirs:
                edges.append(EdgeData(
                    source_fqn=pkg_fqn,
                    target_fqn=f"{project_id}::directory/{rel_dir}",
                    edge_type="MAPPED_TO",
                    properties={"rule": "java_package_convention"},
                ))

    return package_fqns


def _package_directories(
    file_packages: dict[Path, str | None],
    java_files: list[Path],
    project_path: Path,
) -> dict[str, set[str]]:
    """Map each declared package to the set of directories its files live in."""
    pkg_dirs: dict[str, set[str]] = defaultdict(set)
    for file_path in java_files:
        pkg = file_packages.get(file_path)
        if not pkg:
            continue
        parent = file_path.relative_to(project_path).parent
        if parent != Path("."):
            pkg_dirs[pkg].add(str(parent))
    return pkg_dirs


def _build_java_file_nodes(
    java_files: list[Path],
    file_packages: dict[Path, str | None],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    """Create JavaFile nodes with MAPPED_TO edges to physical File nodes.

    Keyed by the project-relative path.  ``file_fqns`` maps relpath -> JavaFile
    FQN.
    """
    file_fqns: dict[str, str] = {}
    for file_path in java_files:
        rel = str(file_path.relative_to(project_path))
        pkg = file_packages[file_path]
        stem = file_path.stem
        jfile_fqn = f"{project_id}::java_file/{rel}"
        file_fqns[rel] = jfile_fqn
        nodes.append(NodeData(
            fqn=jfile_fqn,
            label="JavaFile",
            properties={
                "name": stem,
                "qualified_name": f"{pkg}.{stem}" if pkg else stem,
                "package": pkg or "",
                "path": rel,
            },
        ))
        edges.append(EdgeData(
            source_fqn=jfile_fqn,
            target_fqn=f"{project_id}::file/{rel}",
            edge_type="MAPPED_TO",
            properties={"rule": "single_file"},
        ))
    return file_fqns


def _build_package_hierarchy(
    all_packages: set[str],
    package_fqns: dict[str, str],
    file_packages: dict[Path, str | None],
    file_fqns: dict[str, str],
    java_files: list[Path],
    project_path: Path,
    edges: list[EdgeData],
) -> None:
    """Build package containment edges (pkg→pkg and pkg→file)."""
    for pkg in sorted(all_packages):
        parts = pkg.split(".")
        if len(parts) > 1:
            parent = ".".join(parts[:-1])
            if parent in package_fqns:
                edges.append(EdgeData(
                    source_fqn=package_fqns[parent],
                    target_fqn=package_fqns[pkg],
                    edge_type="CONTAINS",
                ))

    for file_path in java_files:
        pkg = file_packages[file_path]
        if not pkg or pkg not in package_fqns:
            continue
        rel = str(file_path.relative_to(project_path))
        if rel in file_fqns:
            edges.append(EdgeData(
                source_fqn=package_fqns[pkg],
                target_fqn=file_fqns[rel],
                edge_type="CONTAINS",
            ))
