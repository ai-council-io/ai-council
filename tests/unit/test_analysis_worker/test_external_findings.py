"""Tests for source-first external Finding/Measure graph building (phase 1.8.a, ADR-040)."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from ai_council_plugins.providers import (
    Finding,
    FindingCategory,
    Measure,
    Severity,
    SourceInfo,
    SourceKind,
)
from ai_council_shared.graph_batch import decode_rows
from analysis_worker.external_findings import (
    build_external_graph_data,
    build_source_node,
    store_external_findings,
    store_native_source,
)

from tests.graph_query_doubles import query_reply

_SRC = SourceInfo(
    source_id="sonarqube",
    name="SonarQube",
    kind=SourceKind.EXTERNAL,
    edition="community",
    url="http://s:9000",
)
_PID = "proj"


def _labels(nodes, label):
    return [n for n in nodes if n.label == label]


def test_builds_analysis_source_node() -> None:
    nodes, _ = build_external_graph_data(_PID, _SRC, [], [])
    src = _labels(nodes, "AnalysisSource")
    assert len(src) == 1
    assert src[0].fqn == "proj::source/sonarqube"
    assert src[0].properties["kind"] == "external"
    assert src[0].properties["source_id"] == "sonarqube"


def test_builds_finding_node_with_reported_by_and_detected_in() -> None:
    f = Finding(
        source="sonarqube", rule_id="python:S1", severity=Severity.HIGH,
        category=FindingCategory.BUG, message="x", file_path="src/a.py",
        line=5, component_key="proj:src/a.py", raw_severity="CRITICAL",
    )
    nodes, edges = build_external_graph_data(_PID, _SRC, [f], [])
    finding = _labels(nodes, "Finding")[0]
    assert finding.properties["source"] == "sonarqube"
    assert finding.properties["severity"] == "high"  # enum -> value
    assert finding.properties["category"] == "bug"
    assert finding.properties["file_path"] == "src/a.py"
    assert finding.properties["raw_severity"] == "CRITICAL"

    detected = [e for e in edges if e.edge_type == "DETECTED_IN"]
    reported = [e for e in edges if e.edge_type == "REPORTED_BY"]
    assert detected[0].source_fqn == finding.fqn
    assert detected[0].target_fqn == "proj::file/src/a.py"  # file-level link
    assert reported[0].target_fqn == "proj::source/sonarqube"


def test_finding_without_file_path_has_no_detected_in() -> None:
    f = Finding(
        source="sonarqube", rule_id="r", severity=Severity.LOW,
        category=FindingCategory.CODE_SMELL, message="x", file_path=None,
    )
    _, edges = build_external_graph_data(_PID, _SRC, [f], [])
    assert not [e for e in edges if e.edge_type == "DETECTED_IN"]


def test_builds_measure_node_with_measured_on() -> None:
    m = Measure(source="sonarqube", metric_key="ncloc", value="42",
                component_key="proj:src/a.py", file_path="src/a.py")
    nodes, edges = build_external_graph_data(_PID, _SRC, [], [m])
    measure = _labels(nodes, "Measure")[0]
    assert measure.properties["metric_key"] == "ncloc"
    assert measure.properties["value"] == "42"
    measured = [e for e in edges if e.edge_type == "MEASURED_ON"]
    assert measured[0].target_fqn == "proj::file/src/a.py"


def test_finding_fqns_are_unique_within_batch() -> None:
    findings = [
        Finding(source="sonarqube", rule_id="r", severity=Severity.LOW,
                category=FindingCategory.CODE_SMELL, message="x", file_path="a.py")
        for _ in range(3)
    ]
    fqns = {n.fqn for n in build_external_graph_data(_PID, _SRC, findings, [])[0]
            if n.label == "Finding"}
    assert len(fqns) == 3


def test_finding_is_vectorizable_in_quality_collection() -> None:
    from analysis_worker.storage import LABEL_TO_COLLECTION, VECTORIZABLE_LABELS

    assert "Finding" in VECTORIZABLE_LABELS
    assert LABEL_TO_COLLECTION["Finding"] == "quality"


def test_node_to_text_carries_finding_semantic_fields() -> None:
    from ai_council_plugins.context import NodeData
    from analysis_worker.storage import node_to_text

    node = NodeData(
        fqn="p::finding/sonarqube/0", label="Finding",
        properties={"source": "sonarqube", "rule_id": "python:S3776",
                    "message": "Refactor this function", "file_path": "a.py"},
    )
    text = node_to_text(node)
    assert "python:S3776" in text
    assert "Refactor this function" in text
    assert "a.py" in text


def test_build_source_node_for_native_engine() -> None:
    from ai_council_plugins.providers import NativeProvider

    node = build_source_node(_PID, NativeProvider().source_info())
    assert node.label == "AnalysisSource"
    assert node.fqn == "proj::source/ai-council"
    assert node.properties["source_id"] == "ai-council"
    assert node.properties["kind"] == "native"
    # version/edition/url are None for native -> cleaned out, not persisted.
    assert "url" not in node.properties
    # native carries no covered_languages (honest-state targets external only)
    assert "covered_languages" not in node.properties


def test_build_source_node_persists_covered_languages_as_json() -> None:
    import json
    from dataclasses import replace

    src = replace(_SRC, covered_languages=("python", "go", "javascript"))
    node = build_source_node(_PID, src)
    assert json.loads(node.properties["covered_languages"]) == ["python", "go", "javascript"]


async def test_store_native_source_upserts_single_source_node() -> None:
    stub = AsyncMock()
    with (
        patch(
            "analysis_worker.external_findings.create_stub",
            return_value=(stub, AsyncMock()),
        ),
        patch("analysis_worker.external_findings.close_channel_safely", AsyncMock()),
    ):
        await store_native_source(_PID)

    stub.batch_upsert.assert_awaited_once()
    nodes, edges = decode_rows(stub.batch_upsert.await_args.args[0].rows)
    assert len(nodes) == 1
    assert not edges
    assert nodes[0].label == "AnalysisSource"
    assert nodes[0].fqn == "proj::source/ai-council"


# --- ADR-046 scan-unit scoping (multi-repo per-repo pulls) -------------------


def _finding(file_path: str = "a.py") -> Finding:
    return Finding(
        source="sonarqube", rule_id="r", severity=Severity.LOW,
        category=FindingCategory.CODE_SMELL, message="x", file_path=file_path)


def test_unit_scoped_fqns_carry_the_unit_segment() -> None:
    """The unit is asserted as a SEGMENT, not as a whole literal FQN.

    The trailing segment is the finding's identity and is derived from the
    finding itself (see test_a_finding_keeps_its_identity_across_pulls); pinning
    the literal here would tie this test to a scheme it is not about, and it did
    — this assertion used to read ``.../api/0`` and broke when the batch ordinal
    was removed.
    """
    m = Measure(source="sonarqube", metric_key="ncloc", value="1")
    nodes, _ = build_external_graph_data(
        _PID, _SRC, [_finding("api/a.py")], [m], scan_unit="api")
    finding = _labels(nodes, "Finding")[0]
    measure = _labels(nodes, "Measure")[0]
    assert finding.fqn.startswith("proj::finding/sonarqube/api/")
    assert finding.properties["scan_unit"] == "api"
    assert measure.fqn.startswith("proj::measure/sonarqube/api/")
    assert measure.properties["scan_unit"] == "api"


def test_legacy_build_keeps_unitless_fqns() -> None:
    nodes, _ = build_external_graph_data(_PID, _SRC, [_finding()], [])
    finding = _labels(nodes, "Finding")[0]
    head, _, identity = finding.fqn.rpartition("/")
    assert head == "proj::finding/sonarqube"
    assert "/" not in identity  # one segment, so segment-parsing readers hold
    assert "scan_unit" not in finding.properties


def test_two_units_do_not_collide_on_fqn() -> None:
    """The multi-repo wipe's second half: index-based FQNs collided across units,
    so unit B MERGE-overwrote unit A even before any cleanup ran."""
    api = build_external_graph_data(_PID, _SRC, [_finding("api/a.py")], [],
                                    scan_unit="api")[0]
    web = build_external_graph_data(_PID, _SRC, [_finding("web/a.py")], [],
                                    scan_unit="web")[0]
    api_fqns = {n.fqn for n in api if n.label == "Finding"}
    web_fqns = {n.fqn for n in web if n.label == "Finding"}
    assert api_fqns.isdisjoint(web_fqns)


async def _store_with_captures(
    old_fqns: list[str] | None = None,
    scan_unit: str = "",
    known_units: list[str] | None = None,
):
    """Run store_external_findings with the graph/vector boundary captured."""
    stub = AsyncMock()
    stub.query = AsyncMock(return_value=query_reply(*({"fqn": fqn} for fqn in (old_fqns or []))))
    deleted: list = []
    stored: list = []
    with (
        patch(
            "analysis_worker.external_findings.create_stub",
            return_value=(stub, AsyncMock()),
        ),
        patch("analysis_worker.external_findings.close_channel_safely", AsyncMock()),
        patch(
            "analysis_worker.external_findings._delete_vectors_for_fqns",
            AsyncMock(side_effect=lambda pairs: deleted.append(pairs)),
        ),
        patch(
            "analysis_worker.external_findings._store_vectors",
            AsyncMock(side_effect=lambda pid, nodes, **kw: stored.append((nodes, kw))),
        ),
    ):
        await store_external_findings(
            _PID, _SRC, [_finding("api/a.py")], [],
            scan_unit=scan_unit, known_units=known_units)
    return stub, deleted, stored


async def test_store_stub_outlives_the_generic_transport_default() -> None:
    """The ingestion runs an unbounded cleanup Cypher plus a whole batch series
    on ONE stub. The generic 120 s deadline is sized for a single batched write,
    so a findings-heavy project would have its healthy write aborted mid-flight
    and the whole external pull fail with a bare DEADLINE_EXCEEDED."""
    from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S

    stub = AsyncMock()
    stub.query = AsyncMock(return_value=query_reply())
    captured: list = []

    def _capture(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        captured.append(kwargs.get("timeout"))
        return (stub, AsyncMock())

    with (
        patch("analysis_worker.external_findings.create_stub", side_effect=_capture),
        patch("analysis_worker.external_findings.close_channel_safely", AsyncMock()),
        patch(
            "analysis_worker.external_findings._delete_vectors_for_fqns", AsyncMock(),
        ),
        patch("analysis_worker.external_findings._store_vectors", AsyncMock()),
    ):
        await store_external_findings(_PID, _SRC, [_finding("a.py")], [])

    assert DEFAULT_GRPC_TIMEOUT_S is not None
    assert captured and captured[0] is not None
    assert captured[0] > DEFAULT_GRPC_TIMEOUT_S


async def test_store_cleanup_scopes_to_unit_and_prunes_removed_units() -> None:
    """Per-unit replace (M2.5 invariant): a unit's pull deletes ONLY its own
    nodes plus nodes of units that no longer exist — never the sibling repos'."""
    stub, deleted, _ = await _store_with_captures(
        old_fqns=["proj::finding/sonarqube/api/0"],
        scan_unit="api", known_units=["api", "web"])
    # Both boundary queries (old-vector fqns + graph cleanup) carry the scope.
    assert stub.query.await_count == 2
    for call in stub.query.await_args_list:
        request = call.args[0]
        assert "scan_unit" in request.cypher
        assert request.parameters["unit"] == "api"
        assert request.parameters["known_units"] == "api\nweb"
    # The vector deleter receives exactly what the scoped query returned —
    # the scoping itself is proven against real Neo4j in
    # tests/integration/test_external_findings_unit_scope_neo4j.py.
    assert deleted == [[("proj::finding/sonarqube/api/0", "Finding")]]


async def test_store_without_units_keeps_full_source_replace() -> None:
    """Legacy single-root call: unchanged semantics — the whole source is
    replaced (unit '' matches every unit-less node, and nothing else is known)."""
    stub, _, _ = await _store_with_captures()
    for call in stub.query.await_args_list:
        request = call.args[0]
        assert request.parameters["unit"] == ""
        assert request.parameters["known_units"] == ""


async def test_store_external_findings_cleans_source_scope_then_upserts() -> None:
    """The store path: drop this source's stale vectors + graph, then upsert + vectorize."""
    finding = Finding(
        source="sonarqube", rule_id="r", severity=Severity.HIGH,
        category=FindingCategory.BUG, message="x", file_path="a.py", line=1)
    measure = Measure(source="sonarqube", metric_key="ncloc", value="9",
                      file_path="a.py")

    stub = AsyncMock()
    # The first query (old finding fqns) returns no prior vectors; the second
    # (graph cleanup) ignores its return.
    stub.query = AsyncMock(return_value=query_reply())
    deleted: list = []
    stored: list = []

    with (
        patch(
            "analysis_worker.external_findings.create_stub",
            return_value=(stub, AsyncMock()),
        ),
        patch("analysis_worker.external_findings.close_channel_safely", AsyncMock()),
        patch(
            "analysis_worker.external_findings._delete_vectors_for_fqns",
            AsyncMock(side_effect=lambda pairs: deleted.append(pairs)),
        ),
        patch(
            "analysis_worker.external_findings._store_vectors",
            AsyncMock(side_effect=lambda pid, nodes, **kw: stored.append((nodes, kw))),
        ),
    ):
        node_count, edge_count = await store_external_findings(
            _PID, _SRC, [finding], [measure])

    # source node + finding + measure = 3 nodes; REPORTED_BY x2 + DETECTED_IN +
    # MEASURED_ON = 4 edges.
    assert node_count == 3
    assert edge_count == 4
    # source-scoped cleanup ran (old-fqns query + DETACH DELETE query)
    assert stub.query.await_count == 2
    assert stub.batch_upsert.await_count >= 1
    # only :Finding nodes are vectorized (not the source or measure node)
    assert len(stored) == 1
    nodes_arg, kw_arg = stored[0]
    assert [n.label for n in nodes_arg] == ["Finding"]
    # source-scoped path manages its own vector lifecycle → must NOT full-sync
    # (a full sync would prune OTHER sources' Finding vectors).
    assert kw_arg.get("full_sync") is False


def test_two_findings_alike_on_either_side_of_a_part_keep_two_identities() -> None:
    """The batch is built into nodes a part at a time (ADR-220), and an occurrence number is scoped to its
    group over the WHOLE batch: two findings alike in rule, file and line hash, with no key of the source's
    own, are two nodes even when a part boundary falls between them."""
    from analysis_worker.external_findings import _RECORDS_PER_TURN

    alike = Finding(source="sonarqube", rule_id="r", severity=Severity.LOW, category=FindingCategory.CODE_SMELL,
                    message="x", file_path="a.py", hash="h")
    others = [_finding(f"f{i}.py") for i in range(_RECORDS_PER_TURN - 1)]
    nodes, _ = build_external_graph_data(_PID, _SRC, [*others, alike, alike], [])

    fqns = [n.fqn for n in nodes if n.label == "Finding"]
    assert len(fqns) == len(set(fqns)) == _RECORDS_PER_TURN + 1
