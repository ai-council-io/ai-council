"""An unmeasurable quality score must be DISTINGUISHABLE from a real zero at the reader.

Why this gate exists, and why it is shaped as an end-to-end walk rather than a
unit test per hop.

The producer-side fix (L9 omits `score` when it has no inputs) was written,
reviewed and verified on 2026-08-23, and the entry recording it claimed absence
survived to the reader. It did not: `graph_service.domain.quality` read the row
back with `float_or_zero`, and a NULL became `0.0` one hop before the API. Two
peer sessions found it independently.

What makes that worth a permanent gate is WHEN it happened. The rule — *a metric
that cannot be computed says so, and never reports zero* — was already a project
MUST, delivered on every single prompt. The defect was written anyway, because a
defensive coercion looks correct AT THE CALL SITE and the damage is only visible
four hops later on a screen. No amount of restating the rule fixes that; only a
check that spans the hops does.

2026-09-23 the premise itself moved. Omitting the key was the only honest write while a `None`
could travel only as the string "null" — but the graph writes with `SET n += $props`, a MERGE,
and an omitted key KEEPS whatever an earlier analysis stored. A score that stopped being
measurable went on reading as its last number. So the producer now WRITES `None`, the proto
carries it as `absent_properties`, and graph-service hands the store a null, which removes the
property (measured on a real Neo4j: tests/integration/test_an_absent_property_is_removed_neo4j.py).

So this test walks the REAL chain, with no fakes at the seams:

    l9_quality._make_quality_node        the producer
    → analysis_worker.node_row           the row (absence named, never "null")
    → ai_council_shared.graph_batch      the wire, encoded and decoded
    → graph_service._node_properties     what `SET n += $props` receives
    → property dict as Neo4j keeps it    (a null in the merge removes the key)
    → graph_service._parse_quality_rows  the reader
    → api_gateway.schemas.QualityScore   the wire contract
    → mcp_server.formatters.format_quality   what an agent actually sees

Both halves are required, and the second is the one that keeps the gate honest:

* absence must arrive as absence, AND
* a genuine 0.0 must still arrive as 0.0.

Without the positive control, an implementation that simply stopped reporting
zeros at all would pass — and that failure mode is worse than the one being
fixed, because a real zero is the product's most important verdict.

Verified non-decorative — both repairs were reverted on purpose and re-run:

    float_or_none → float_or_zero in _parse_quality_rows
        3 failed (absence at reader, wire contract, agent-facing text),
        3 passed — every positive control among them

    _parse_evidence back to {"raw": …} without parsing
        1 failed (the overall attribute stops naming what it could not measure),
        5 passed

    both repairs in place
        6 passed

A check that stays green against a deliberately broken implementation measures
nothing; this one goes red on each half independently, and never on the controls.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ai_council_plugins.context import AnalysisContext, AnalysisResult, EdgeData, Language, NodeData
from ai_council_plugins.l6_conventions.common import CONVENTION_SCORES as L6_PAIRS
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin
from ai_council_plugins.l9_quality.common import (
    SECURITY_NOT_MEASURED_REASON,
    _build_config,
    _ff_type_hints,
    _make_quality_node,
    compute_reliability,
    compute_security,
)
from ai_council_shared.graph_batch import batch_upsert_requests, decode_rows
from analysis_worker.storage import node_row
from api_gateway.schemas.metrics import ConventionsSummary, FitnessFunctionItem, QualityScore
from graph_service.domain.quality import CONVENTION_SCORES as READER_PAIRS
from graph_service.domain.quality import (
    _parse_convention_rows,
    _parse_fitness_rows,
    _parse_quality_rows,
)
from graph_service.graph_primitive_rpcs import _node_properties
from mcp_server.tools.formatters import CONVENTION_SCORES as AGENT_PAIRS
from mcp_server.tools.formatters import NOT_MEASURED, format_quality

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
#:
#: Two instruments were built on 2026-08-23 to answer "which rules are enforced?" and
#: BOTH produced false hits and false misses, in both directions, because a gate and
#: its rule were linked only by a human having read two pieces of English and noticed
#: they agreed. A real gate for `an-empty-result-is-a-fact` was missed by both; a gate
#: covering one instance was credited with a whole class. The true count is unknown.
#:
#: One line, written by the person who already knows why the test exists, removes that
#: dependency. Slugs are the convention FQN tail — the identity the graph uses.
ENFORCES = (
    "a-metric-that-cannot-be-computed-says-so-and-never-reports-zero",
    "a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader",
)


PID = "p1"


def _stored(node: NodeData) -> dict[str, Any]:
    """The properties a node holds after the real write path.

    `SET n += $props` removes a key whose value is null, so what graph-service hands over as
    `None` is not on the node afterwards; everything else is stored as sent.
    """
    (request,) = batch_upsert_requests(nodes=[node_row(node, PID)])
    (sent,), _ = decode_rows(request.rows)
    written = _node_properties(sent.properties, sent.absent_properties, sent.project_id)
    return {key: value for key, value in written.items() if value is not None}


def _row_as_neo4j_returns_it(props: dict[str, Any]) -> dict[str, Any]:
    """`RETURN q.score AS score` on a node with no `score` property yields NULL.

    Modelled with ``dict.get``, which is what a missing key does.
    """
    return {
        "attribute": props.get("attribute"),
        "sub_attribute": props.get("sub_attribute"),
        "score": props.get("score"),
        "evidence": props.get("evidence"),
    }


def _unmeasurable_node_props() -> dict[str, Any]:
    node = _make_quality_node(PID, "maintainability", "modifiability", None, {"unjudged": 7})
    # The gate's own premise: the absence is WRITTEN, and it travels as absence — named in
    # `absent_properties`, never the string "null" in `properties`, which every reader would
    # take for a value. Left out, the key would keep an earlier analysis's number on the node.
    assert node.properties["score"] is None, "producer must WRITE the absence, not omit the key"
    assert node.properties["measurable"] is False
    row = node_row(node, PID)
    assert "score" in row.absent_properties
    assert "score" not in row.properties, "a None must never travel as a value"
    return _stored(node)


def test_absence_reaches_the_reader_as_absence() -> None:
    row = _row_as_neo4j_returns_it(_unmeasurable_node_props())

    parsed = _parse_quality_rows([row])[0]

    assert parsed["score"] is None, (
        "the reader turned 'could not be measured' into a number; with "
        "float_or_zero this is 0.0 — a perfect-failure verdict the product "
        "never computed"
    )


def test_a_real_zero_reaches_the_reader_as_zero() -> None:
    """Positive control — the fix must not simply erase zeros."""
    props = _stored(_make_quality_node(PID, "maintainability", "modifiability", 0.0, {}))
    assert props["score"] == "0.0", "a measured zero is stored as a value"

    parsed = _parse_quality_rows([_row_as_neo4j_returns_it(props)])[0]

    assert parsed["score"] == 0.0


def test_the_wire_contract_carries_absence() -> None:
    """A field the producer can return must be declared at every hop to the reader.

    pydantic drops — or rejects — what the model does not declare, so a nullable
    value with a non-nullable schema loses the distinction here, silently.
    """
    row = _row_as_neo4j_returns_it(_unmeasurable_node_props())
    parsed = _parse_quality_rows([row])[0]

    model = QualityScore(**parsed)

    assert model.score is None
    assert model.model_dump()["score"] is None


def test_the_agent_facing_text_says_not_measured() -> None:
    """The surface an agent reads must not print a number, nor the word None."""
    rows = _parse_quality_rows([_row_as_neo4j_returns_it(_unmeasurable_node_props())])

    text = format_quality({"quality_scores": rows})

    assert NOT_MEASURED in text
    assert 'score="0.0"' not in text
    assert 'score="None"' not in text, (
        "str(None) reached the output — the older formatter did exactly this"
    )


def test_a_real_zero_still_prints_as_a_number() -> None:
    """Positive control on the agent-facing surface.

    The group carries an `overall` row, because that is what the formatter reads
    for the attribute-level score. A group with no overall row legitimately
    prints `not measured` at attribute level — which is itself a repair: the
    older formatter printed a fabricated `0.0` there via `… or "0.0"`.
    """
    nodes = [
        _make_quality_node(PID, "maintainability", "overall", 0.0, {}),
        _make_quality_node(PID, "maintainability", "modifiability", 0.0, {}),
    ]
    rows = _parse_quality_rows(
        [_row_as_neo4j_returns_it(_stored(n)) for n in nodes],
    )

    text = format_quality({"quality_scores": rows})

    assert 'score="0.0"' in text
    assert NOT_MEASURED not in text


def test_the_overall_attribute_names_what_it_could_not_measure() -> None:
    """A blind spot is declared where it is READ, not only in a report.

    L9 puts the unmeasurable sub-attributes in `evidence.unmeasured` precisely so
    an overall average cannot be mistaken for a complete one; the formatter has
    to carry that across or the honesty stops at the service boundary.
    """
    overall = _make_quality_node(
        PID, "maintainability", "overall", 0.8, {"unmeasured": ["modifiability"]},
    )
    rows = _parse_quality_rows([_row_as_neo4j_returns_it(_stored(overall))])

    text = format_quality({"quality_scores": rows})

    assert "unmeasured=" in text
    assert "modifiability" in text


# ---------------------------------------------------------------------------
# What a score stands on, and why there is none (2026-09-23, defect 4 of 873fe9d4)
# ---------------------------------------------------------------------------


def _agent_text_for(node: NodeData) -> str:
    """The node through the write path, the reader, the WIRE CONTRACT and the formatter."""
    row = _parse_quality_rows([_row_as_neo4j_returns_it(_stored(node))])[0]
    return format_quality({"quality_scores": [QualityScore(**row).model_dump()]})


def test_an_attribute_nothing_measures_tells_the_agent_why(tmp_path: Path) -> None:
    """Security: no number, and the reason L9 wrote. Without it `not measured` reads as a gap in
    this project's data rather than a limit of the product — and says nothing about the remedy."""
    context = AnalysisContext(
        project_id=PID, project_path=tmp_path, language=Language.PYTHON, previous_results={}, config={},
    )
    (security,) = compute_security(context, _build_config({}))

    text = _agent_text_for(security)

    assert NOT_MEASURED in text
    assert SECURITY_NOT_MEASURED_REASON in text


def test_a_score_names_what_it_stands_on(tmp_path: Path) -> None:
    """Reliability, produced by the real L8 and L9 over a two-package cycle beside a clean one."""
    pkg = "{}::python_package/{}".format
    l2 = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON, edges=[
        EdgeData(source_fqn=pkg(PID, s), target_fqn=pkg(PID, t), edge_type="DEPENDS_ON")
        for s, t in (("app.a", "app.b"), ("app.b", "app.a"), ("app.c", "app.a"))
    ])
    context = AnalysisContext(
        project_id=PID, project_path=tmp_path, language=Language.PYTHON,
        previous_results={"L2_dependencies": l2}, config={},
    )
    l8 = SmellDetectionPlugin().detect_smells(context)
    assert l8 is not None
    context.previous_results["L8_smells"] = l8
    (reliability,) = compute_reliability(context, _build_config({}))

    text = _agent_text_for(reliability)

    assert 'score="0.33"' in text
    assert 'basis="2 of 3 production packages are named by an architecture smell"' in text


# ---------------------------------------------------------------------------
# Conventions and fitness checks: the same walk, for the scores L6 feeds (2026-09-23)
# ---------------------------------------------------------------------------


def test_every_hop_reads_the_same_convention_pairs() -> None:
    """Producer, graph reader and agent formatter name each score and its count identically."""
    assert L6_PAIRS == READER_PAIRS == AGENT_PAIRS


def _conventions_row(**values: object) -> dict[str, Any]:
    """The one row `CONVENTIONS_CYPHER` returns: every score (NULL = not measured) and its count.

    The query itself runs on a real Neo4j in tests/integration/test_conventions_weighted_neo4j.py.
    """
    row: dict[str, Any] = {}
    for score, count in READER_PAIRS:
        row[score] = values.get(score)
        row[count] = values.get(count, 0)
    return row


def test_a_convention_nothing_measured_reaches_the_agent_as_not_measured() -> None:
    row = _conventions_row(
        type_hint_coverage=None, type_hint_measured=0,
        docstring_coverage=0.0, docstring_applicable=12,
        naming_style_score=1.0, naming_judged=14,
    )
    parsed = _parse_convention_rows([row])
    assert parsed is not None

    model = ConventionsSummary.model_validate(parsed)
    assert model.type_hint_coverage is None, "the wire contract dropped the absence"
    assert model.docstring_coverage == 0.0, "the control: a measured zero stays a zero"

    text = format_quality({"conventions": model.model_dump()})
    assert '<convention name="type_hint_coverage" compliance="not measured" entities="0" />' in text
    assert '<convention name="docstring_coverage" compliance="0.0" entities="12" />' in text
    assert 'name="type_hint_measured"' not in text, "a count printed as a convention of its own"


def test_a_fitness_check_nothing_measured_reaches_the_agent_without_a_number() -> None:
    node = _ff_type_hints(PID, None, _build_config({}))
    assert node.properties["status"] == "not_measured"
    stored = _stored(node)
    assert "current_value" not in stored, "a lapsed measurement would keep its old value"

    row = {
        "name": stored.get("name"), "quality_attribute": stored.get("quality_attribute"),
        "threshold": stored.get("threshold"), "current_value": stored.get("current_value"),
        "ff_status": stored.get("status"), "severity": stored.get("severity"),
    }
    functions, summary = _parse_fitness_rows([row])
    item = FitnessFunctionItem(**functions[0])
    assert item.current_value is None, "str(None) would have printed the word None"
    assert summary["not_measured"] == 1

    text = format_quality({"fitness_functions": [item.model_dump()]})
    assert 'not_measured="1"' in text
    assert 'status="not_measured"' in text
    assert "value=" not in text


def test_a_measured_fitness_value_reaches_the_agent() -> None:
    """The positive control, and a defect of its own: the formatter read `value`, which nothing
    sends — the API field is `current_value` — so no check's value ever reached an agent."""
    item = FitnessFunctionItem(
        name="Naming compliance >= 90%", quality_attribute="maintainability.analysability",
        threshold=">= 0.9", current_value="0.97", status="pass",
    )
    text = format_quality({"fitness_functions": [item.model_dump()]})
    assert 'value="0.97"' in text
