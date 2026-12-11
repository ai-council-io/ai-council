"""L2 Dependencies plugin for Java — import declarations, DEPENDS_ON, coupling.

A Java ``import a.b.C;`` imports a *type* from package ``a.b`` (unlike a C#
``using`` which names the namespace itself), so the imported package is the path
with its type segment removed.  ``import a.b.*;`` names the package directly and
``import static a.b.C.m;`` a static member of a type.  Imports resolve to
JavaPackage nodes and package-level coupling is tracked between the importing
file's package and the imported one.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language
from ai_council_plugins.hookspecs import hookimpl

from ._common import append_depends_on_edges, compute_coupling_metrics, test_marked_fqns

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisContext

_PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)

# Matches: import a.b.C; / import static a.b.C.m; / import a.b.*;
_IMPORT_RE = re.compile(
    r"^\s*import\s+"
    r"(static\s+)?"          # optional ``static``
    r"([\w.]+?)"             # dotted path (type or package)
    r"(\.\*)?"               # optional wildcard
    r"\s*;",
    re.MULTILINE,
)


class JavaDependencyPlugin:
    """L2 Dependency analysis for Java projects."""

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.JAVA:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies",
                language=Language.JAVA,
                errors=["L1_structure results not available"],
            )
        return _run_java_dependencies(context, l1_result)


def _run_java_dependencies(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    package_fqns: dict[str, str] = dict(l1_result.metadata.get("package_fqns", {}))
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))

    edges, pkg_deps = _collect_import_edges(context, file_fqns, package_fqns)
    append_depends_on_edges(edges, pkg_deps)

    canonical = set(package_fqns.values())
    nodes = compute_coupling_metrics(
        pkg_deps, canonical, "JavaPackage",
        test_fqns=test_marked_fqns(l1_result),
        partial_scope=context.affected_scope is not None,
    )

    return AnalysisResult(
        layer="L2_dependencies", language=Language.JAVA,
        nodes=nodes, edges=edges,
        metadata={"package_dependencies": {
            f"{s}->{t}": c for (s, t), c in pkg_deps.items()
        }},
    )


def _collect_import_edges(
    context: AnalysisContext,
    file_fqns: dict[str, str],
    package_fqns: dict[str, str],
) -> tuple[list[EdgeData], dict[tuple[str, str], int]]:
    edges: list[EdgeData] = []
    pkg_deps: dict[tuple[str, str], int] = defaultdict(int)

    for file_path in context.files:
        if file_path.suffix != ".java":
            continue
        resolved = _resolve_java_file(file_path, context.project_path, file_fqns)
        if resolved is None:
            continue
        source, source_fqn, file_pkg = resolved
        source_pkg_fqn = package_fqns.get(file_pkg) if file_pkg else None

        for match in _IMPORT_RE.finditer(source):
            is_static = match.group(1) is not None
            dotted = match.group(2)
            is_wildcard = match.group(3) is not None
            imported_pkg, symbol = _split_import(dotted, is_static, is_wildcard)
            target_fqn, internal_pkg = _resolve_import(imported_pkg, package_fqns)
            edges.append(EdgeData(
                source_fqn=source_fqn,
                target_fqn=target_fqn,
                edge_type="IMPORTS",
                properties={
                    "import_name": f"{dotted}.*" if is_wildcard else dotted,
                    "is_external": internal_pkg is None,
                    "is_static": is_static,
                    "is_wildcard": is_wildcard,
                    "symbols": [symbol],
                },
            ))
            if internal_pkg and source_pkg_fqn and internal_pkg != source_pkg_fqn:
                pkg_deps[(source_pkg_fqn, internal_pkg)] += 1

    return edges, pkg_deps


def _split_import(
    dotted: str, is_static: bool, is_wildcard: bool,
) -> tuple[str, str]:
    """Return (imported_package, symbol) for one import path.

    * ``a.b.*``            -> ("a.b", "*")
    * ``a.b.C``            -> ("a.b", "C")
    * ``static a.b.C.m``   -> ("a.b", "m") — drop the member and its type
    """
    parts = dotted.split(".")
    if is_wildcard:
        return dotted, "*"
    if is_static and len(parts) >= 2:
        # ``a.b.C.m`` -> package ``a.b``, symbol ``m`` (drop member + type).
        return ".".join(parts[:-2]), parts[-1]
    if len(parts) >= 2:
        return ".".join(parts[:-1]), parts[-1]
    return dotted, dotted


def _resolve_java_file(
    file_path: Path,
    project_path: Path,
    file_fqns: dict[str, str],
) -> tuple[str, str, str | None] | None:
    """Read a Java file; return (source, source_java_file_fqn, file_package)."""
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    rel = str(file_path.relative_to(project_path))
    source_fqn = file_fqns.get(rel)
    if not source_fqn:
        return None
    pkg_match = _PACKAGE_RE.search(source)
    file_pkg = pkg_match.group(1) if pkg_match else None
    return source, source_fqn, file_pkg


def _resolve_import(
    imported_pkg: str,
    package_fqns: dict[str, str],
) -> tuple[str, str | None]:
    """Resolve an imported package to a target FQN.

    Returns (target_fqn, internal_package_fqn_or_None).  The exact package name
    is matched first; failing that, a known package prefix counts only when what
    follows it is a TYPE — a nested type (`a.b.Outer.Inner` imports from `a.b`)
    or the class of a static member. What follows a package is a type when it
    starts with a capital letter, which is Java's naming convention and not a rule
    of the language: a package named with a capital, or a type named without one,
    is read the other way. Without the check, every `org.apache.…` import of a
    project under `org.keycloak` was a dependency on the project's empty `org`
    (Keycloak: 979 edges into packages with no files).
    """
    if imported_pkg in package_fqns:
        return package_fqns[imported_pkg], package_fqns[imported_pkg]

    parts = imported_pkg.split(".")
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in package_fqns and parts[i][:1].isupper():
            return package_fqns[prefix], package_fqns[prefix]

    return f"external::java_package/{imported_pkg}", None
