"""L1 Structure plugin for Kotlin — files, directories, packages.

Kotlin shares the JVM package model with Java (a file declares one
``package a.b.c`` and lives under ``a/b/c/`` by convention), so this mirrors the
Java plugin.  The only surface differences are the missing semicolon on the
package declaration, the ``.kt`` suffix and the Kotlin FQN/label prefixes.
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

# ``package a.b.c`` — Kotlin has no trailing semicolon.
_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*$", re.MULTILINE)


class KotlinStructurePlugin:
    """L1 Structure analysis for Kotlin projects.

    Creates File, Directory, KotlinPackage and KotlinFile nodes plus CONTAINS
    (package hierarchy, package→file, directory→file) and MAPPED_TO
    (file→File, package→Directory) edges.
    """

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.KOTLIN:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        kt_files = [f for f in context.files if f.suffix == ".kt"]
        meta = _build_all_kotlin_nodes(kt_files, context, nodes, edges)
        return AnalysisResult(
            layer="L1_structure",
            language=Language.KOTLIN,
            nodes=nodes,
            edges=edges,
            metadata=meta,
        )


def _build_all_kotlin_nodes(
    kt_files: list[Path],
    context: AnalysisContext,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict:
    """Orchestrate creation of all Kotlin structure nodes and edges."""
    pid, pp = context.project_id, context.project_path
    file_packages, all_packages = _collect_file_packages(kt_files)

    seen_dirs = build_directory_nodes(kt_files, pid, pp, nodes, edges)
    build_file_nodes(kt_files, pid, pp, "kotlin", nodes, edges)
    package_fqns = _build_package_nodes(
        all_packages, file_packages, kt_files, pid, pp, seen_dirs, nodes, edges,
    )
    file_fqns = _build_kotlin_file_nodes(
        kt_files, file_packages, pid, pp, nodes, edges,
    )
    _build_package_hierarchy(
        all_packages, package_fqns, file_packages, file_fqns, kt_files, pp, edges,
    )
    return {"package_fqns": package_fqns, "file_fqns": file_fqns}


def _extract_package(source: str) -> str | None:
    match = _PACKAGE_RE.search(source)
    return match.group(1) if match else None


def _collect_file_packages(
    kt_files: list[Path],
) -> tuple[dict[Path, str | None], set[str]]:
    file_packages: dict[Path, str | None] = {}
    all_packages: set[str] = set()

    for file_path in kt_files:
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
    kt_files: list[Path],
    project_id: str,
    project_path: Path,
    seen_dirs: set[str],
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    pkg_dirs = _package_directories(file_packages, kt_files, project_path)
    package_fqns: dict[str, str] = {}

    test_packages = test_only_namespaces([
        (str(fp.relative_to(project_path)), pkg)
        for fp, pkg in file_packages.items()
        if pkg
    ])

    for pkg in sorted(all_packages):
        pkg_fqn = f"{project_id}::kotlin_package/{pkg}"
        package_fqns[pkg] = pkg_fqn
        properties: dict[str, object] = {"name": pkg, "qualified_name": pkg}
        if pkg in test_packages:
            properties["is_test"] = True
        nodes.append(NodeData(
            fqn=pkg_fqn,
            label="KotlinPackage",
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
                    properties={"rule": "kotlin_package_convention"},
                ))

    return package_fqns


def _package_directories(
    file_packages: dict[Path, str | None],
    kt_files: list[Path],
    project_path: Path,
) -> dict[str, set[str]]:
    pkg_dirs: dict[str, set[str]] = defaultdict(set)
    for file_path in kt_files:
        pkg = file_packages.get(file_path)
        if not pkg:
            continue
        parent = file_path.relative_to(project_path).parent
        if parent != Path("."):
            pkg_dirs[pkg].add(str(parent))
    return pkg_dirs


def _build_kotlin_file_nodes(
    kt_files: list[Path],
    file_packages: dict[Path, str | None],
    project_id: str,
    project_path: Path,
    nodes: list[NodeData],
    edges: list[EdgeData],
) -> dict[str, str]:
    file_fqns: dict[str, str] = {}
    for file_path in kt_files:
        rel = str(file_path.relative_to(project_path))
        pkg = file_packages[file_path]
        stem = file_path.stem
        ktfile_fqn = f"{project_id}::kotlin_file/{rel}"
        file_fqns[rel] = ktfile_fqn
        nodes.append(NodeData(
            fqn=ktfile_fqn,
            label="KotlinFile",
            properties={
                "name": stem,
                "qualified_name": f"{pkg}.{stem}" if pkg else stem,
                "package": pkg or "",
                "path": rel,
            },
        ))
        edges.append(EdgeData(
            source_fqn=ktfile_fqn,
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
    kt_files: list[Path],
    project_path: Path,
    edges: list[EdgeData],
) -> None:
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

    for file_path in kt_files:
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
