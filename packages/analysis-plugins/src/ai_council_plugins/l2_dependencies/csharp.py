"""L2 Dependencies plugin for C# — using directives, DEPENDS_ON, coupling.

C# ``using`` directives import namespaces (not individual files), so imports
resolve to CSharpNamespace nodes and namespace-level coupling is tracked
between the importing file's namespace and the imported namespace.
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

_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([\w.]+)\s*[;{]", re.MULTILINE)

# Matches: using System; / using static System.Math; / using Foo = Bar.Baz;
# / global using System.Text;
_USING_RE = re.compile(
    r"^\s*(?:global\s+)?using\s+"
    r"(?:static\s+)?"
    r"(?:(\w+)\s*=\s*)?"     # optional alias
    r"([\w.]+)"              # imported namespace / type
    r"\s*;",
    re.MULTILINE,
)


class CSharpDependencyPlugin:
    """L2 Dependency analysis for C# projects."""

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.CSHARP:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies",
                language=Language.CSHARP,
                errors=["L1_structure results not available"],
            )
        return _run_csharp_dependencies(context, l1_result)


def _run_csharp_dependencies(
    context: AnalysisContext, l1_result: AnalysisResult,
) -> AnalysisResult:
    namespace_fqns: dict[str, str] = dict(l1_result.metadata.get("namespace_fqns", {}))
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))

    edges, ns_deps = _collect_import_edges(context, file_fqns, namespace_fqns)
    append_depends_on_edges(edges, ns_deps)

    canonical = set(namespace_fqns.values())
    nodes = compute_coupling_metrics(
        ns_deps, canonical, "CSharpNamespace",
        test_fqns=test_marked_fqns(l1_result),
        partial_scope=context.affected_scope is not None,
    )

    return AnalysisResult(
        layer="L2_dependencies", language=Language.CSHARP,
        nodes=nodes, edges=edges,
        metadata={"namespace_dependencies": {
            f"{s}->{t}": c for (s, t), c in ns_deps.items()
        }},
    )


def _collect_import_edges(
    context: AnalysisContext,
    file_fqns: dict[str, str],
    namespace_fqns: dict[str, str],
) -> tuple[list[EdgeData], dict[tuple[str, str], int]]:
    edges: list[EdgeData] = []
    ns_deps: dict[tuple[str, str], int] = defaultdict(int)

    for file_path in context.files:
        if file_path.suffix != ".cs":
            continue
        resolved = _resolve_csharp_file(file_path, context.project_path, file_fqns)
        if resolved is None:
            continue
        source, source_fqn, file_ns = resolved
        source_ns_fqn = namespace_fqns.get(file_ns) if file_ns else None

        for match in _USING_RE.finditer(source):
            alias = match.group(1)
            imported = match.group(2)
            target_fqn, internal_ns = _resolve_using(imported, namespace_fqns)
            edges.append(EdgeData(
                source_fqn=source_fqn,
                target_fqn=target_fqn,
                edge_type="IMPORTS",
                properties={
                    "import_name": imported,
                    "is_external": internal_ns is None,
                    "is_aliased": alias is not None,
                    **({"alias": alias} if alias else {}),
                    "symbols": [alias or imported.rsplit(".", 1)[-1]],
                },
            ))
            if internal_ns and source_ns_fqn and internal_ns != source_ns_fqn:
                ns_deps[(source_ns_fqn, internal_ns)] += 1

    return edges, ns_deps


def _resolve_csharp_file(
    file_path: Path,
    project_path: Path,
    file_fqns: dict[str, str],
) -> tuple[str, str, str | None] | None:
    """Read a C# file; return (source, source_csharp_file_fqn, file_namespace).

    The CSharpFile is keyed by project-relative path (matches L1).
    """
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    rel = str(file_path.relative_to(project_path))
    source_fqn = file_fqns.get(rel)
    if not source_fqn:
        return None
    ns_match = _NAMESPACE_RE.search(source)
    file_ns = ns_match.group(1) if ns_match else None
    return source, source_fqn, file_ns


def _resolve_using(
    imported: str,
    namespace_fqns: dict[str, str],
) -> tuple[str, str | None]:
    """Resolve a using directive to a target FQN.

    Returns (target_fqn, internal_namespace_fqn_or_None).  ``using static``
    targets a type, so we fall back to longest-prefix namespace matching.
    """
    if imported in namespace_fqns:
        return namespace_fqns[imported], namespace_fqns[imported]

    parts = imported.split(".")
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in namespace_fqns:
            return namespace_fqns[prefix], namespace_fqns[prefix]

    return f"external::csharp_namespace/{imported}", None
