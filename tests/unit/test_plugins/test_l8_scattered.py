"""L8 scattered_functionality — consumes git_coupling COUPLED_WITH edges."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
)
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin


def _coupled(a: str, b: str) -> EdgeData:
    return EdgeData(
        source_fqn=f"proj::file/{a}", target_fqn=f"proj::file/{b}",
        edge_type="COUPLED_WITH", properties={"strength": 0.9, "co_changes": 5},
    )


def _context(coupling_edges: list[EdgeData]) -> AnalysisContext:
    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp"),
        language=Language.PYTHON,
        previous_results={
            "L2_dependencies": AnalysisResult(
                layer="L2_dependencies", language=Language.PYTHON, edges=[],
            ),
            "git_coupling": AnalysisResult(
                layer="git_coupling", language=Language.PYTHON, edges=coupling_edges,
            ),
        },
    )


def _scattered(result: AnalysisResult) -> list:
    return [n for n in result.nodes if n.properties.get("smell_type") == "scattered_functionality"]


def test_file_coupled_across_many_dirs_is_flagged() -> None:
    # core/hub.py co-changes with files in 3 distinct other directories.
    edges = [
        _coupled("core/hub.py", "api/routes.py"),
        _coupled("core/hub.py", "ui/view.py"),
        _coupled("core/hub.py", "db/store.py"),
    ]
    result = SmellDetectionPlugin().detect_smells(context=_context(edges))
    assert result is not None
    scattered = _scattered(result)
    assert len(scattered) >= 1
    hub = next(n for n in scattered if "hub.py" in n.fqn)
    assert hub.properties["coupled_directories"] == 3


def test_same_directory_cochange_not_flagged() -> None:
    edges = [
        _coupled("core/a.py", "core/b.py"),
        _coupled("core/a.py", "core/c.py"),
        _coupled("core/a.py", "core/d.py"),
    ]
    result = SmellDetectionPlugin().detect_smells(context=_context(edges))
    assert result is not None
    assert _scattered(result) == []


def test_below_min_dirs_not_flagged() -> None:
    edges = [
        _coupled("core/hub.py", "api/routes.py"),
        _coupled("core/hub.py", "ui/view.py"),  # only 2 other dirs < min 3
    ]
    result = SmellDetectionPlugin().detect_smells(context=_context(edges))
    assert result is not None
    assert _scattered(result) == []
