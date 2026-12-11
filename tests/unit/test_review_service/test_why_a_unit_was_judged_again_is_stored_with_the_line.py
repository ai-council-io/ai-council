"""Why each unit was judged rather than reused travels with the line's STORED review (ADR-170).

The planner always knew (`decide_reuse` names a reason for every unit it does not reuse), and the
reason crossed the wire on the run's own answer — and nowhere else. The review page reads the
line's stored state, so a person saw "23 reused from an earlier review" and never why the 24th was
not; after ADR-170 that is exactly the question a retry raises. The reason now lives in
`Coverage.rechecked_because`, beside the counts it explains: written on the state node, read back
by both state reads, and handed to every reader of a coverage.

    first run of a line      every unit: "no stored result for this file"
    retry after ADR-170      the unit whose finding was never confirmed: its own reason
    everything reused        nothing to explain — and the index is REMOVED from the node, so an
                             earlier run's reasons cannot outlive the run they describe
    a supplied diff (I4)     nothing: reuse is impossible there by construction (the proto says
                             so on `ReviewSuppliedDiffResponse`)
    an unreadable index      a named unknown over the units the node says were not reused

The rows the reader is handed come from the REAL writer's node, never typed out here.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import STATE_LABEL, OverlayNode
from review_service.domain.reconcile import UNCONFIRMED_BY_SECOND_PASS, decide_reuse
from review_service.domain.run import RunReport, run_review
from review_service.domain.unit_identity import DiffFile, Fingerprint, supplied_files
from review_service.graph_reader import GraphReviewStateReader
from review_service.servicer import _coverage_to_proto

from .test_a_finding_the_second_pass_did_not_confirm_is_judged_again import _Refusing, _stored_after
from .test_a_new_verdict_retires_the_findings_of_the_old_one import (
    _PLACED,
    _hunks,
    _judging,
    _Pass,
    _run,
)
from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _rules,
)
from .test_the_reader_tells_absence_from_failure import _Graph

#: What a unit nobody stored a result for is judged because of — asked of the planner itself,
#: so a reworded reason moves this test with it instead of leaving it asserting an old sentence.
_NOTHING_STORED = decide_reuse(
    stored="", current=Fingerprint(value="now"), allow_reuse=True,
    stored_awaits_second_pass=False,
).reason


def _state(report: RunReport) -> OverlayNode:
    [state] = [n for n in report.nodes if n.label == STATE_LABEL]
    return state


def _stored_index(report: RunReport) -> dict[str, int] | None:
    raw = _state(report).properties.get("rechecked_because")
    return None if raw is None else json.loads(raw)


async def _k3_retry() -> RunReport:
    """The retry the stand ran on PROJ-10387: its first run's second pass was refused."""
    first = await _run(judge=_judging(_PLACED), second_pass=_Refusing())
    return await _run(judge=_judging(_PLACED), stored=await _stored_after(first), second_pass=_Pass())


# --- the run records it, and the node keeps it ----------------------------------------------


@pytest.mark.asyncio
async def test_a_first_run_records_that_nothing_was_stored_for_any_unit() -> None:
    report = await _run(judge=_judging(_PLACED))

    assert dict(report.coverage.rechecked_because) == {_NOTHING_STORED: 2}
    assert _stored_index(report) == {_NOTHING_STORED: 2}, "the line's stored review keeps it"


@pytest.mark.asyncio
async def test_a_retry_names_the_finding_nobody_confirmed_as_its_reason() -> None:
    retry = await _k3_retry()

    assert dict(retry.coverage.rechecked_because) == {UNCONFIRMED_BY_SECOND_PASS: 1}
    assert _stored_index(retry) == {UNCONFIRMED_BY_SECOND_PASS: 1}
    assert retry.coverage.reused == 1, "the control: the other unit was reused"


@pytest.mark.asyncio
async def test_a_run_that_reused_everything_removes_the_index_an_earlier_run_wrote() -> None:
    """The node is REWRITTEN each run, and graph-service merges properties. A reason the run did
    not hold must be named for removal, or the retry's "never confirmed" would still stand on the
    line after the run that reused everything."""
    retry = await _k3_retry()
    after = await _run(judge=_judging(_PLACED), stored=await _stored_after(retry), second_pass=_Pass())

    assert dict(after.coverage.rechecked_because) == {}
    assert after.coverage.reused == 2, "the control: nothing was judged, so nothing needs a reason"
    assert "rechecked_because" not in _state(after).properties
    assert "rechecked_because" in _state(after).absent


@pytest.mark.asyncio
async def test_a_supplied_diff_records_no_reason_because_it_could_reuse_nothing() -> None:
    hunks = _hunks()
    files = [DiffFile(operation="modified", path=h.file_path) for h in hunks]
    report = await run_review(
        project_id=_LINE["project_id"], repo_id="", branch="", incarnation="",
        files=supplied_files(files, hunks), hunks=hunks, rules=_rules(),
        reviewer=_REVIEWER, overlay=_OVERLAY, stored={}, judge=_judging(_PLACED),
        allow_reuse=False, units_per_call=MAX_UNITS_PER_CALL, tree=_OVERLAY, whole_change=False,
    )

    assert report.coverage.checked == 2, "the control: both units were judged"
    assert dict(report.coverage.rechecked_because) == {}


# --- both reads hand back what the writer stored ---------------------------------------------


def _row(report: RunReport, **extra: Any) -> dict[str, Any]:
    """The state row as the REAL writer stored it; `reviewed` is the projection's own key."""
    return {**dict(_state(report).properties), "reviewed": "true", **extra}


@pytest.mark.asyncio
async def test_the_line_read_hands_back_the_reason_the_run_stored() -> None:
    retry = await _k3_retry()
    reader = GraphReviewStateReader(_Graph([_row(retry)], []))  # type: ignore[arg-type]

    answer = await reader.read(
        project_id=_LINE["project_id"], repo_id=_LINE["repo_id"], branch=_LINE["branch"],
    )

    assert answer.state is not None
    assert dict(answer.state.coverage.rechecked_because) == {UNCONFIRMED_BY_SECOND_PASS: 1}


@pytest.mark.asyncio
async def test_the_queue_read_hands_back_the_reason_too() -> None:
    retry = await _k3_retry()
    reader = GraphReviewStateReader(_Graph(  # type: ignore[arg-type]
        [_row(retry, severities=["high"])],
        [{"total": "3"}],
    ))

    [line] = (await reader.list_reviewed_lines("pid")).lines

    assert dict(line.coverage.rechecked_because) == {UNCONFIRMED_BY_SECOND_PASS: 1}


def test_an_unreadable_index_is_an_unknown_over_the_units_not_reused() -> None:
    """Never `{}`: that would say every unit was reused about a node whose record we failed to
    parse. The count is the node's own — the units it says were not reused."""
    from review_service.domain.persist import coverage_rechecked_because

    decoded = coverage_rechecked_because(
        {"rechecked_because": "{not json", "selected": "24", "reused": "23"},
    )

    assert decoded == {"the stored recheck index could not be read": 1}


def test_a_node_from_before_the_index_reads_as_none_recorded() -> None:
    from review_service.domain.persist import coverage_rechecked_because

    assert coverage_rechecked_because({"selected": "24", "reused": "23"}) == {}


# --- and the wire carries it ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_coverage_on_the_wire_carries_the_reason() -> None:
    retry = await _k3_retry()

    assert dict(_coverage_to_proto(retry.coverage).rechecked_because) == {
        UNCONFIRMED_BY_SECOND_PASS: 1,
    }
