"""A file the line no longer changes takes its verdict and its findings with it (ADR-171).

Until 2026-09-27 the graph's overlay prune did this job, by the wrong measure and with the
wrong effect. It deleted every review node whose file no longer differed from the base's
TIP. A merged branch's own files match the base's tip, so on PROJ-10387 (merged, reviewed
from its fork point per ADR-169) the prune took all 24 verdicts and the finding, and left
the line's state reading "covered" over nothing. The prune now leaves authored nodes to
their author, and the author measures the line's change itself.

What leaves is decided by the REVIEW's measure, on the one road that has it whole:

    ReviewBranch   this service measured the change from the fork point   whole_change=True
    RunReview      the caller's diff, a slice of the line (I5)            whole_change=False
    ReviewSupplied no line at all (I4)                                    no retirement

A slice must never retire: a pre-commit review of two files would otherwise erase the
verdicts of every other file of the line. `run_review` therefore takes the fact as a
keyword with no default, like `allow_reuse`, and the road decides it
(`test_each_review_road_decides_once_whether_its_hunks_travel.py` holds which road).

The Cypher's semantics against a real Neo4j: `tests/integration/test_a_stored_run_outlives_its_process_neo4j.py`.
Here the producer's half — what the run names — and the writer's half — what it sends, in
which order, and what a failure costs.
"""

from __future__ import annotations

import json

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
    QueryRequest,
    QueryResponse,
)
from ai_council_shared.graph_batch import NodeRow, decode_rows
from ai_council_shared.overlays import branch_overlay_id
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import OverlayNode
from review_service.domain.run import (
    FindingRetirement,
    GroupJudgement,
    RunReport,
    run_review,
)
from review_service.domain.unit_identity import DiffFile, supplied_files
from review_service.graph_writer import (
    RETIRE_DEPARTED_UNIT_RESULTS,
    RETIRE_SUPERSEDED_FINDINGS,
    GraphReviewStateWriter,
)

from tests.graph_query_doubles import query_reply

from .test_a_new_verdict_retires_the_findings_of_the_old_one import (
    _A,
    _B,
    _PLACED,
    _hunks,
    _judging,
)
from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _Judge,
    _rules,
)


async def _run(
    *, whole_change: bool, files: list[DiffFile] | None = None, judge: _Judge | None = None,
) -> RunReport:
    hunks = _hunks()
    files = files if files is not None else [
        DiffFile(operation="modified", path=h.file_path) for h in hunks
    ]
    return await run_review(
        **_LINE, files=supplied_files(files, hunks), hunks=hunks, rules=_rules(_A, _B),
        reviewer=_REVIEWER, overlay=_OVERLAY, tree=_OVERLAY, stored={},
        judge=judge or _judging(_PLACED), allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL, whole_change=whole_change,
    )


def _sent_nodes(request: BatchUpsertRequest) -> list[NodeRow]:
    """The nodes a request carries, read by the decoder graph-service itself uses."""
    return decode_rows(request.rows)[0]


# --- what the run names --------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_over_the_line_s_whole_change_names_every_path_of_it() -> None:
    report = await _run(whole_change=True)

    assert report.retirement is not None
    assert report.retirement.change == frozenset({_A, _B})


@pytest.mark.asyncio
async def test_a_renamed_file_keeps_its_old_path_in_the_change() -> None:
    """A stored verdict may be filed under the OLD path (`ReviewUnit.lookup_paths`) and
    the renamed unit still finds it there. Leaving the old path out of the change would
    retire the verdict the rename is about to reuse."""
    files = [
        DiffFile(operation="renamed", path=_A, previous_path="pkg/old.py"),
        DiffFile(operation="modified", path=_B),
    ]

    report = await _run(whole_change=True, files=files)

    assert report.retirement is not None
    assert report.retirement.change == frozenset({_A, "pkg/old.py", _B})


@pytest.mark.asyncio
async def test_a_slice_of_the_line_names_no_change() -> None:
    """The discriminating half: the same files, as a caller's diff. Its absent files are
    NOT gone from the line — they are simply not in this diff."""
    report = await _run(whole_change=False)

    assert report.retirement is not None
    assert report.retirement.change is None


@pytest.mark.asyncio
async def test_a_run_that_failed_its_calls_still_names_the_change() -> None:
    """What is IN the change does not depend on what the model managed to judge: a unit
    whose call failed is still part of the line, and its stored verdict must stay."""
    report = await _run(
        whole_change=True, judge=_Judge(pkg=GroupJudgement(reason="the reply was empty")),
    )

    assert report.retirement is not None
    assert report.retirement.change == frozenset({_A, _B})


# --- what the writer sends -----------------------------------------------------


class _Graph:
    def __init__(self, *, fail_first_query: bool = False) -> None:
        self.queries: list[QueryRequest] = []
        self._fail_first_query = fail_first_query

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        return BatchUpsertResponse(upserted_nodes=len(_sent_nodes(request)), created_edges=0)

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.queries.append(request)
        if self._fail_first_query and len(self.queries) == 1:
            raise ConnectionError("graph-service went away")
        column = "departed" if request.cypher == RETIRE_DEPARTED_UNIT_RESULTS else "retired"
        return query_reply({column: 3})


_NODE = OverlayNode(fqn="pid::review/state/1", label="ReviewState", properties={"x": "1"})
_SCOPE = branch_overlay_id("pid", "repo", "feat/x")


async def _store(graph: _Graph, retire: FindingRetirement):  # type: ignore[no-untyped-def]
    return await GraphReviewStateWriter(graph).store(  # type: ignore[arg-type]
        project_id="pid", repo_id="repo", branch="feat/x", nodes=[_NODE], retire=retire,
    )


@pytest.mark.asyncio
async def test_the_writer_retires_what_left_the_change_before_the_findings() -> None:
    """Units first: a finding whose verdicts no unit of the line holds any more then goes
    by the rule it already had (`standing = 0`), in the same write."""
    graph = _Graph()
    retire = FindingRetirement(
        incarnation="1", rejudged=frozenset(), keep=frozenset(), change=frozenset({_A}),
    )

    outcome = await _store(graph, retire)

    assert [q.cypher for q in graph.queries] == [
        RETIRE_DEPARTED_UNIT_RESULTS, RETIRE_SUPERSEDED_FINDINGS,
    ]
    departed, findings = graph.queries
    assert departed.write is True
    assert departed.project_id == _SCOPE
    assert departed.parameters["overlay_scope"] == _SCOPE
    assert departed.parameters["incarnation"] == "1"
    assert json.loads(departed.parameters["change"]) == [_A]
    assert findings.parameters["whole_change"] == "true"
    assert json.loads(findings.parameters["change"]) == [_A]
    assert outcome.departed == 3 and outcome.retired == 3 and not outcome.retire_reason


@pytest.mark.asyncio
async def test_a_slice_retires_nothing_that_left() -> None:
    graph = _Graph()
    retire = FindingRetirement(incarnation="1", rejudged=frozenset({_A}), keep=frozenset())

    outcome = await _store(graph, retire)

    assert [q.cypher for q in graph.queries] == [RETIRE_SUPERSEDED_FINDINGS]
    [findings] = graph.queries
    assert findings.parameters["whole_change"] == "false"
    assert outcome.departed == 0


@pytest.mark.asyncio
async def test_a_failed_departure_still_retires_the_findings_and_says_why() -> None:
    """Both halves are idempotent and the next run repeats them, so one failing costs
    nothing but time — as long as it is NAMED and does not stop the other half."""
    graph = _Graph(fail_first_query=True)
    retire = FindingRetirement(
        incarnation="1", rejudged=frozenset(), keep=frozenset(), change=frozenset({_A}),
    )

    outcome = await _store(graph, retire)

    assert outcome.stored
    assert [q.cypher for q in graph.queries] == [
        RETIRE_DEPARTED_UNIT_RESULTS, RETIRE_SUPERSEDED_FINDINGS,
    ]
    assert outcome.departed == 0 and outcome.retired == 3
    assert "no longer changes" in outcome.retire_reason, outcome.retire_reason


def test_the_departure_reads_only_this_line_and_this_incarnation() -> None:
    """Asserted on the QUERY — a fake graph answers whatever it is told, so only the text
    shows that the retirement cannot reach another line's or a dead incarnation's nodes."""
    executable = "\n".join(
        line for line in RETIRE_DEPARTED_UNIT_RESULTS.splitlines()
        if not line.strip().startswith("//")
    )
    assert "project_id: $overlay_scope" in executable
    assert "incarnation: $incarnation" in executable
    assert "NOT u.path IN $change" in executable
