"""L2 Dependencies plugin for C — #include edges + directory coupling.

C has no namespaces, so file→file IMPORTS come from ``#include`` and
directory→directory DEPENDS_ON aggregates them (mirroring the directory-level
granularity TypeScript uses).
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language
from ai_council_plugins.hookspecs import hookimpl

from ._common import append_depends_on_edges
from ._include import parse_includes, resolve_include

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_C_SUFFIXES = frozenset({".c", ".h"})


class CDependencyPlugin:
    """L2 Dependency analysis for C projects."""

    @hookimpl
    def analyze_dependencies(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.C:
            return None
        l1_result = context.previous_results.get("L1_structure")
        if not l1_result:
            return AnalysisResult(
                layer="L2_dependencies", language=Language.C,
                errors=["L1_structure results not available"],
            )
        return _run_c_dependencies(context, l1_result)


def _dir_fqn(project_id: str, rel: str) -> str | None:
    parent = str(Path(rel).parent)
    if parent == ".":
        return None
    return f"{project_id}::directory/{parent}"


def _run_c_dependencies(context: AnalysisContext, l1_result: AnalysisResult) -> AnalysisResult:
    file_fqns: dict[str, str] = dict(l1_result.metadata.get("file_fqns", {}))
    relpaths = list(file_fqns.keys())
    pid = context.project_id

    edges: list[EdgeData] = []
    dir_deps: dict[tuple[str, str], int] = defaultdict(int)

    for file_path in context.files:
        if file_path.suffix not in _C_SUFFIXES:
            continue
        rel = str(file_path.relative_to(context.project_path))
        source_fqn = file_fqns.get(rel)
        if not source_fqn:
            continue
        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        src_dir = _dir_fqn(pid, rel)
        for path, is_system in parse_includes(source):
            resolved = None if is_system else resolve_include(path, relpaths)
            if resolved:
                target_fqn = file_fqns[resolved]
                internal = True
            else:
                target_fqn = f"external::c_file/{path}"
                internal = False
            edges.append(EdgeData(
                source_fqn=source_fqn, target_fqn=target_fqn, edge_type="IMPORTS",
                properties={
                    "import_name": path, "is_external": not internal,
                    "is_system": is_system,
                },
            ))
            if resolved:
                tgt_dir = _dir_fqn(pid, resolved)
                if src_dir and tgt_dir and src_dir != tgt_dir:
                    dir_deps[(src_dir, tgt_dir)] += 1

    append_depends_on_edges(edges, dir_deps)
    return AnalysisResult(
        layer="L2_dependencies", language=Language.C, nodes=[], edges=edges,
        metadata={"directory_dependencies": {f"{s}->{t}": c for (s, t), c in dir_deps.items()}},
    )
