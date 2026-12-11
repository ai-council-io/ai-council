"""L7 subsystem detection via Leiden community detection (ADR-008)."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
)
from ai_council_plugins.l7_ddd.common import detect_bounded_contexts

_AUTH = [f"proj::python_package/auth.{m}" for m in ("api", "core", "db")]
_BILLING = [f"proj::python_package/billing.{m}" for m in ("api", "core", "db")]


def _dep(src: str, tgt: str) -> EdgeData:
    return EdgeData(source_fqn=src, target_fqn=tgt, edge_type="DEPENDS_ON",
                    properties={"weight": 1})


def _two_subsystem_context() -> AnalysisContext:
    a1, a2, a3 = _AUTH
    b1, b2, b3 = _BILLING
    edges = [
        _dep(a1, a2), _dep(a2, a3), _dep(a3, a1),   # auth triangle
        _dep(b1, b2), _dep(b2, b3), _dep(b3, b1),   # billing triangle
        _dep(a1, b1),                                # single integration edge
    ]
    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp"),
        language=Language.PYTHON,
        previous_results={
            "L2_dependencies": AnalysisResult(
                layer="L2_dependencies", language=Language.PYTHON, edges=edges,
            ),
        },
    )


def test_two_clusters_become_two_subsystems() -> None:
    bcs = detect_bounded_contexts(_two_subsystem_context(), {"domain"})
    assert len(bcs) == 2
    assert all(bc["detected_by"] == "community_detection" for bc in bcs)


def test_subsystems_named_from_dominant_prefix() -> None:
    bcs = detect_bounded_contexts(_two_subsystem_context(), {"domain"})
    assert {bc["name"] for bc in bcs} == {"auth", "billing"}


def test_members_grouped_by_cluster() -> None:
    bcs = detect_bounded_contexts(_two_subsystem_context(), {"domain"})
    by_name = {bc["name"]: set(bc["structural_fqns"]) for bc in bcs}
    assert by_name["auth"] == set(_AUTH)
    assert by_name["billing"] == set(_BILLING)


def test_small_graph_falls_back_to_naming() -> None:
    # Below MIN_PACKAGES_FOR_COMMUNITY community detection is skipped.
    ctx = AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp"),
        language=Language.PYTHON,
        previous_results={
            "L2_dependencies": AnalysisResult(
                layer="L2_dependencies", language=Language.PYTHON,
                edges=[_dep(_AUTH[0], _AUTH[1])],
            ),
        },
    )
    bcs = detect_bounded_contexts(ctx, {"domain"})
    # Falls through to the single-context fallback (detected_by="naming").
    assert all(bc["detected_by"] != "community_detection" for bc in bcs)
