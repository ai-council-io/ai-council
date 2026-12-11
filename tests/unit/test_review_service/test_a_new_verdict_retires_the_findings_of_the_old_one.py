"""A unit's new verdict REPLACES what its old verdict said; nothing else does.

Measured 2026-09-23 on git_test. `review/block6-acceptance` holds one unit
(`export_report.py`). Its first run raised three findings; a re-run with nothing
moved judged the unit again (the root-anchor defect, pinned separately) and raised
three more, two of them the same issues in different words — the model called one
category "convention" where it had said "convention-violation", and "testing" where
it had said "test-coverage". A finding's identity signs its category and its quote,
so those were NEW nodes, and nothing retired the old ones: the stored line read
FIVE findings for one unit whose latest verdict said three. Publishing that line
would have posted two findings its reviewer no longer stands behind.

Findings are keyed by what they say, never by the unit — on purpose, see
`domain/authored.py` — so the unit relation has to be RECORDED. Every authored
finding now carries:

    review_units     the units it speaks for — the file it is placed in, or every
                     unit of the call when it is placed nowhere
    review_verdicts  the unit fingerprints (the verdicts) that produced it
    second_pass      the outcome of the pass that judged it (block B6)

and `GraphReviewStateWriter.store` retires, after every write, each model finding
of the line none of whose verdicts is current any more. Idempotent by design: a
retirement that failed once is repeated by the next run's write, so a missed one
heals instead of sticking — which a rule keyed on "what THIS run re-judged" could
not do, because the next run re-judges nothing and so would never try again.

The Cypher's semantics are pinned against a real Neo4j in
`tests/integration/test_a_superseded_finding_is_retired_neo4j.py`; here the
producer's half: what the run stamps, what it names, what the writer sends.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
    QueryRequest,
    QueryResponse,
)
from ai_council_shared.agent_job_contract import REVIEW_FINDING_FIELDS, REVIEW_FINDINGS_KEY
from ai_council_shared.graph_batch import NodeRow, decode_rows
from ai_council_shared.overlays import branch_overlay_id
from ai_council_shared.severity import Severity
from review_service.domain.anchoring import Hunk, anchor_fragment
from review_service.domain.authored import (
    FINDING_CONDITIONAL_PROPERTIES,
    author_finding,
)
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import FINDING_LABEL, UNIT_LABEL, OverlayNode
from review_service.domain.reply import RawFinding
from review_service.domain.run import (
    FindingRetirement,
    GroupJudgement,
    RunReport,
    SecondPassJudge,
    run_review,
)
from review_service.domain.second_pass import SecondPassVerdict
from review_service.domain.unit_identity import DiffFile, supplied_files
from review_service.graph_writer import RETIRE_SUPERSEDED_FINDINGS, GraphReviewStateWriter

from tests.graph_query_doubles import query_reply

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _Judge,
    _rules,
)

_A = "pkg/a.py"
_B = "pkg/b.py"


def _sent_nodes(request: BatchUpsertRequest) -> list[NodeRow]:
    """The nodes a request carries, read by the decoder graph-service itself uses."""
    return decode_rows(request.rows)[0]


def _hunks(*, a_marker: str = "ALPHA = 1") -> list[Hunk]:
    """Two files of one directory, so they go to the model in ONE call.

    `shared_call()` sits in both: a finding quoting it under a file nobody sent is
    placed NOWHERE (two candidates, and choosing would be a lie) — which is how an
    unplaced finding is produced here without inventing a cause.
    """
    return [
        Hunk(file_path=_A, new_start=1, lines=(" import os", f"+{a_marker}", "+shared_call()")),
        Hunk(file_path=_B, new_start=1, lines=(" import os", "+BETA = 2", "+shared_call()")),
    ]


def _reply(*findings: tuple[str, str, str]) -> str:
    return json.dumps({REVIEW_FINDINGS_KEY: [
        {
            REVIEW_FINDING_FIELDS["file_path"]: file,
            REVIEW_FINDING_FIELDS["fragment"]: quote,
            REVIEW_FINDING_FIELDS["comment"]: comment,
            REVIEW_FINDING_FIELDS["category"]: "robustness",
            REVIEW_FINDING_FIELDS["severity"]: "high",
        }
        for file, quote, comment in findings
    ]})


_PLACED = (_A, "ALPHA = 1", "a constant nobody reads")
_UNPLACED = ("pkg/elsewhere.py", "shared_call()", "the call swallows its error")


class _Pass:
    """A second-pass judge that answers — the PERFORMED arm."""

    async def __call__(self, findings: Sequence[object], hunks: Sequence[Hunk]) -> SecondPassVerdict:
        return SecondPassVerdict()


async def _run(
    *,
    judge: _Judge,
    hunks: list[Hunk] | None = None,
    stored: dict | None = None,
    second_pass: SecondPassJudge | None = None,
) -> RunReport:
    hunks = hunks if hunks is not None else _hunks()
    files = [DiffFile(operation="modified", path=h.file_path) for h in hunks]
    return await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=_rules(_A, _B),
        reviewer=_REVIEWER, overlay=_OVERLAY, stored=stored or {}, judge=judge,
        allow_reuse=True, units_per_call=MAX_UNITS_PER_CALL, tree=_OVERLAY,
        second_pass=second_pass, whole_change=False,
    )


def _finding_nodes(report: RunReport) -> dict[str, OverlayNode]:
    return {
        node.properties["judgement"]: node
        for node in report.nodes if node.label == FINDING_LABEL
    }


def _unit_prints(report: RunReport) -> dict[str, str]:
    return {
        node.properties["path"]: node.properties["fingerprint"]
        for node in report.nodes if node.label == UNIT_LABEL
    }


def _judging(*findings: tuple[str, str, str]) -> _Judge:
    return _Judge(pkg=GroupJudgement(reply=_reply(*findings)))


# --- what a finding records about where it came from --------------------------


@pytest.mark.asyncio
async def test_a_placed_finding_speaks_for_its_file_and_an_unplaced_one_for_its_call() -> None:
    report = await _run(judge=_judging(_PLACED, _UNPLACED))
    nodes = _finding_nodes(report)

    assert nodes[_PLACED[2]].properties["review_units"] == _A
    assert nodes[_UNPLACED[2]].properties["review_units"] == f"{_A}\n{_B}", (
        "a finding placed nowhere is about the call as a whole, so a new verdict on "
        "ONE of its units must not be able to retire it on its own"
    )


@pytest.mark.asyncio
async def test_a_finding_carries_the_verdicts_that_produced_it() -> None:
    report = await _run(judge=_judging(_PLACED, _UNPLACED))
    nodes, prints = _finding_nodes(report), _unit_prints(report)

    assert prints, "the control: the run stored unit verdicts to point at"
    assert nodes[_PLACED[2]].properties["review_verdicts"] == prints[_A]
    assert nodes[_UNPLACED[2]].properties["review_verdicts"] == "\n".join(
        sorted((prints[_A], prints[_B])),
    )


@pytest.mark.parametrize(
    ("second_pass", "expected"),
    [(None, "skipped"), (_Pass(), "performed")],
)
@pytest.mark.asyncio
async def test_a_finding_carries_the_second_pass_that_judged_it(
    second_pass: _Pass | None, expected: str,
) -> None:
    """Per FINDING, not per line: the page shows findings of many runs side by side
    (a reused unit keeps what an earlier run said), so a line-level stamp would
    vouch for findings that pass never saw."""
    report = await _run(judge=_judging(_PLACED), second_pass=second_pass)

    assert _finding_nodes(report)[_PLACED[2]].properties["second_pass"] == expected


# --- what the run names for retirement ----------------------------------------


@pytest.mark.asyncio
async def test_the_run_names_its_line_its_rejudged_units_and_what_it_keeps() -> None:
    report = await _run(judge=_judging(_PLACED, _UNPLACED))

    assert report.retirement == FindingRetirement(
        incarnation=_LINE["incarnation"],
        rejudged=frozenset({_A, _B}),
        keep=frozenset(node.fqn for node in _finding_nodes(report).values()),
    )


@pytest.mark.asyncio
async def test_a_reused_unit_is_not_rejudged() -> None:
    """The control for the one above: an implementation calling every selected unit
    re-judged would retire what a REUSED unit's stored verdict still says."""
    first = await _run(judge=_judging(_PLACED))
    stored = {
        node.properties["path"]: _stored_result(node)
        for node in first.nodes if node.label == UNIT_LABEL
    }

    second = await _run(
        judge=_judging(), hunks=_hunks(a_marker="ALPHA = 2"), stored=stored,
    )

    assert second.coverage.reused == 1
    assert second.retirement is not None
    assert second.retirement.rejudged == frozenset({_A})


@pytest.mark.asyncio
async def test_a_unit_whose_call_failed_is_not_rejudged() -> None:
    """A failed call leaves no verdict, so what the last verdict said stands."""
    report = await _run(judge=_Judge(pkg=GroupJudgement(reason="the reply was empty")))

    assert report.retirement is not None
    assert report.retirement.rejudged == frozenset()


def _stored_result(node: OverlayNode) -> object:
    from review_service.domain.persist import restore_results

    [(_, result)] = restore_results([node.properties]).items()
    return result


# --- a rewritten finding keeps nothing from the run before ---------------------


def _authored(*, raw: RawFinding, anchor_on: str | None):
    hunks = _hunks()
    anchor = anchor_fragment(
        raw.fragment, hunks=hunks, claimed_file=anchor_on or "pkg/elsewhere.py",
    )
    authoring = author_finding(
        project_id="pid", repo_id="repo", branch="feat/x", rule="robustness",
        raw=raw, anchor=anchor, speaks_for=(_A, _B),
    )
    assert authoring.finding is not None, authoring.refused_reason
    return authoring.finding


def test_a_finding_names_every_optional_property_it_did_not_write() -> None:
    """Same merge as the state node's, one label over: `BatchUpsert` does
    `SET n += props`, so a finding re-authored without its suggestion, or placed
    nowhere after being placed on a line, would keep the old run's text and line.

    The optional set is DERIVED from `author_finding`'s own output — everything the
    fullest composition writes that the barest does not, and back — never typed
    into this test by the author who might forget the next optional property.
    """
    full = _authored(
        raw=RawFinding(
            file_path=_A, fragment="ALPHA = 1", comment="c", category="robustness",
            severity=Severity.HIGH, suggestion="s", reasoning="r",
            title="Constant shadows the module setting",
        ),
        anchor_on=_A,
    )
    bare = _authored(
        raw=RawFinding(
            file_path="pkg/elsewhere.py", fragment="shared_call()", comment="c",
            category="robustness", severity=Severity.HIGH,
        ),
        anchor_on=None,
    )
    optional = set(full.properties) ^ set(bare.properties)

    assert optional >= {
        "suggestion", "reasoning", "file_path", "line", "unplaceable", "title", "excerpt",
    }, (
        f"the derivation found {sorted(optional)}; it lost a known optional property"
    )
    assert set(FINDING_CONDITIONAL_PROPERTIES) == optional, (
        "the declared optional set and the composer's behaviour disagree"
    )
    for finding in (full, bare):
        assert set(finding.absent) == optional - set(finding.properties)


@pytest.mark.asyncio
async def test_the_run_hands_the_absent_names_to_the_node_it_writes() -> None:
    """Naming them is worth nothing unless the node the WRITER sends carries them —
    `GraphReviewStateWriter` turns `OverlayNode.absent` into `absent_properties`."""
    report = await _run(judge=_judging(_PLACED, _UNPLACED))
    nodes = _finding_nodes(report)

    assert {"file_path", "line"} <= set(nodes[_UNPLACED[2]].absent), (
        "a finding placed nowhere must remove a place an earlier run gave it"
    )
    assert "unplaceable" in nodes[_PLACED[2]].absent, (
        "the control: a placed finding must remove an earlier 'could not place'"
    )


# --- the writer ---------------------------------------------------------------


class _Graph:
    def __init__(self, *, upsert_fails: bool = False, query_fails: bool = False) -> None:
        self.calls: list[str] = []
        self.queries: list[QueryRequest] = []
        self._upsert_fails = upsert_fails
        self._query_fails = query_fails

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        self.calls.append("batch_upsert")
        if self._upsert_fails:
            raise ConnectionError("graph-service went away")
        return BatchUpsertResponse(upserted_nodes=len(_sent_nodes(request)), created_edges=0)

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.calls.append("query")
        self.queries.append(request)
        if self._query_fails:
            raise ConnectionError("graph-service went away")
        return query_reply({"retired": 2})


_RETIRE = FindingRetirement(
    incarnation="1", rejudged=frozenset({_A}), keep=frozenset({"pid::finding/x"}),
)
_NODE = OverlayNode(fqn="pid::review/state/1", label="ReviewState", properties={"x": "1"})


@pytest.mark.asyncio
async def test_the_writer_retires_after_the_write_lands() -> None:
    graph = _Graph()

    outcome = await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        project_id="pid", repo_id="repo", branch="feat/x", nodes=[_NODE], retire=_RETIRE,
    )

    assert graph.calls == ["batch_upsert", "query"], (
        "retire AFTER the write: the other order loses findings when the write fails"
    )
    [sent] = graph.queries
    scope = branch_overlay_id("pid", "repo", "feat/x")
    assert sent.write is True
    assert sent.project_id == scope
    assert sent.cypher == RETIRE_SUPERSEDED_FINDINGS
    assert sent.parameters["overlay_scope"] == scope
    assert sent.parameters["incarnation"] == "1"
    assert json.loads(sent.parameters["rejudged"]) == [_A]
    assert json.loads(sent.parameters["keep"]) == ["pid::finding/x"]
    assert outcome.stored and outcome.retired == 2 and not outcome.retire_reason


@pytest.mark.asyncio
async def test_nothing_is_retired_when_the_write_did_not_land() -> None:
    graph = _Graph(upsert_fails=True)

    outcome = await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        project_id="pid", repo_id="repo", branch="feat/x", nodes=[_NODE], retire=_RETIRE,
    )

    assert graph.calls == ["batch_upsert"]
    assert not outcome.stored


@pytest.mark.asyncio
async def test_a_failed_retirement_keeps_the_write_and_says_why() -> None:
    """The run's own nodes landed, so the line IS reviewed — what failed is the
    clean-up, and it names itself. The next run's write repeats it."""
    graph = _Graph(query_fails=True)

    outcome = await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        project_id="pid", repo_id="repo", branch="feat/x", nodes=[_NODE], retire=_RETIRE,
    )

    assert outcome.stored
    assert "superseded" in outcome.retire_reason
    assert outcome.retired == 0
