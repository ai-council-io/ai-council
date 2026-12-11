"""An external finding or measure names the commit its source analysed, in the source's own words.

Measured 2026-10-21 on ai_council: every SonarQube measure and finding in the graph dated from a
pull on 2026-08-21, and the SonarQube instance running that day held no analysis of the project
before 15:33 UTC (`/api/project_analyses/search?project=ai_council-ai-council` — the per-repo
key — lists exactly one, of that afternoon): the August numbers came from the instance whose
volumes were renamed on a version rollback. Nothing stored with the numbers said which code they
described, so a two-month-old rating E kept setting Reliability and Security to 0% beside a
native analysis of that morning, and nobody could tell.

The revision is read from SonarQube's record of its LAST analysis, not from the commit Council
asked it to scan: when the scan fails and the pull reads the analysis before it, the old
revision is the true one. How SonarQube's row reads it is tested with that row, in
the paid build.
"""

from __future__ import annotations

from typing import Any

from ai_council_plugins.providers import Finding, Measure
from ai_council_plugins.providers.types import (
    AnalysedRevision,
    FindingCategory,
    Severity,
    SourceInfo,
    SourceKind,
)
from analysis_worker.external_findings import build_external_graph_data

_PID = "proj-id"
_SHA = "4eafac398ff8b1c2d3e4f5a6b7c8d9e0f1a2b3c4"


# ---------------------------------------------------------------------------
# The graph carries it — on findings and measures, absent when unknown
# ---------------------------------------------------------------------------


_SOURCE = SourceInfo(source_id="sonarqube", name="SonarQube", kind=SourceKind.EXTERNAL)


_ANALYSED = AnalysedRevision(revision=_SHA, analyzed_at="2026-10-21T15:40:02+0000")


def _finding(analysed: AnalysedRevision = _ANALYSED) -> Finding:
    return Finding(
        source="sonarqube", rule_id="python:S1", severity=Severity.HIGH,
        category=FindingCategory.BUG, message="x", file_path="src/a.py", line=3,
        source_key="AZ-1", analysed=analysed,
    )


def _root_measure(analysed: AnalysedRevision = _ANALYSED) -> Measure:
    return Measure(
        source="sonarqube", metric_key="reliability_rating", value="5.0", analysed=analysed)


def _by_label(nodes: list[Any], label: str) -> list[dict[str, Any]]:
    return [n.properties for n in nodes if n.label == label]


def test_findings_and_measures_carry_the_revision_and_date_of_their_analysis() -> None:
    nodes, _ = build_external_graph_data(
        _PID, _SOURCE, [_finding()], [_root_measure()], scan_unit="ai-council")

    for props in _by_label(nodes, "Finding") + _by_label(nodes, "Measure"):
        assert props["revision"] == _SHA
        assert props["analyzed_at"] == "2026-10-21T15:40:02+0000"


def test_an_unknown_revision_is_absent_never_an_empty_string() -> None:
    """`""` would compare unequal to every native head and read as 'not current' — a verdict.
    Absent reads as 'unknown', which is what it is."""
    dated = AnalysedRevision(revision=None, analyzed_at="2026-10-21T15:40:02+0000")
    nodes, _ = build_external_graph_data(_PID, _SOURCE, [_finding(dated)], [_root_measure(dated)])

    for props in _by_label(nodes, "Finding") + _by_label(nodes, "Measure"):
        assert "revision" not in props
        assert props["analyzed_at"] == "2026-10-21T15:40:02+0000"


def test_the_source_node_is_not_stamped_with_one_unit_s_revision() -> None:
    """The :AnalysisSource node is one per project and source; a multi-repo project has one
    revision PER UNIT. Stamping it would let the last unit pulled speak for all of them."""
    nodes, _ = build_external_graph_data(_PID, _SOURCE, [_finding()], [], scan_unit="ai-council")

    (source,) = _by_label(nodes, "AnalysisSource")
    assert "revision" not in source
