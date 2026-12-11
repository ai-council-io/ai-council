"""L1 Structure plugin for C — files and directories (no namespaces).

C has no namespace/package construct, so the only language-specific node is
CFile (one per translation unit / header), keyed by project-relative path.
Directory nodes (created by the shared helper) provide the grouping that
namespaces give other languages; L2 aggregates dependencies at the directory
level.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.hookspecs import hookimpl

from ._common import build_directory_nodes, build_file_nodes

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

_C_SUFFIXES = frozenset({".c", ".h"})


class CStructurePlugin:
    """L1 Structure analysis for C projects."""

    @hookimpl
    def analyze_structure(self, context: AnalysisContext) -> AnalysisResult | None:
        if context.language != Language.C:
            return None
        nodes: list[NodeData] = []
        edges: list[EdgeData] = []
        c_files = [f for f in context.files if f.suffix in _C_SUFFIXES]
        pid, pp = context.project_id, context.project_path

        build_directory_nodes(c_files, pid, pp, nodes, edges)
        build_file_nodes(c_files, pid, pp, "c", nodes, edges)

        file_fqns: dict[str, str] = {}
        for file_path in c_files:
            rel = str(file_path.relative_to(pp))
            cfile_fqn = f"{pid}::c_file/{rel}"
            file_fqns[rel] = cfile_fqn
            nodes.append(NodeData(
                fqn=cfile_fqn, label="CFile",
                properties={"name": file_path.name, "qualified_name": rel, "path": rel},
            ))
            edges.append(EdgeData(
                source_fqn=cfile_fqn,
                target_fqn=f"{pid}::file/{rel}",
                edge_type="MAPPED_TO",
                properties={"rule": "single_file"},
            ))

        return AnalysisResult(
            layer="L1_structure", language=Language.C,
            nodes=nodes, edges=edges,
            metadata={"file_fqns": file_fqns},
        )
