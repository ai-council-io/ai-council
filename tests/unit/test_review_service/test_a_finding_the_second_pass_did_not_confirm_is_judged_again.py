"""A finding the second pass did not confirm brings its unit back to be judged (ADR-170).

Measured 2026-09-27 on the stand's big-crm mirror. The first review of PROJ-10387 checked 12 of 24
files: the model's weekly limit refused the other 12, and the second pass was refused too, so
the one finding raised was stored `second_pass: not_performed`. After the limit reset the review
was run again: 9 of 9 calls answered, all 24 files covered, verdict `covered` — and the finding
still said `not_performed`. The second pass is asked about the findings of the units judged IN
THIS RUN; the unit that raised it was reused, and a reused unit keeps its findings with their
stamp. So a finding whose second pass once failed stayed unconfirmed until its file changed.

The rule now: a stored verdict is reusable only when it is final, and a verdict with a finding the
second pass never confirmed is not. `read_unit_results` reads the unconfirmed findings' units
beside the unit results, and `decide_reuse` sends such a unit back with its own reason.

Which stamps count as unconfirmed is ONE definition, `UNCONFIRMED_STAMPS`, passed to the query
as a parameter — the fake graph below applies the parameter the reader sends, and the Cypher that
applies it is pinned against a real Neo4j in
`tests/integration/test_a_stored_run_outlives_its_process_neo4j.py`.

    not_performed   the pass was asked and did not answer        -> judged again
    ""              stored before stamps existed (ADR-156)       -> judged again, once — its unit
                                                                    is the file it is placed in;
                                                                    one placed nowhere names none
    skipped         no judge on this deployment — configuration  -> reused, or it never converges
    marked          a person said "not an issue"                 -> reused: a person judged it

Which units a finding speaks for is ONE definition too, `graph_writer.FINDING_UNITS`, read by the
unconfirmed read and by the retirement alike: were the two to disagree, a unit would come back and
its finding never go, or the other way round.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from review_service.domain.persist import (
    FINDING_LABEL,
    UNIT_LABEL,
    StoredResult,
    mark_awaiting_second_pass,
    restore_results,
)
from review_service.domain.plan import plan_run
from review_service.domain.reconcile import UNCONFIRMED_BY_SECOND_PASS, decide_reuse
from review_service.domain.run import RunReport, SecondPassJudge
from review_service.domain.second_pass import UNCONFIRMED_STAMPS, SecondPassVerdict
from review_service.domain.unit_identity import (
    DiffFile,
    Fingerprint,
    OverlayWatermark,
    ReviewerIdentity,
    fingerprint,
    select_units,
)
from review_service.graph_reader import (
    READ_UNIT_RESULTS,
    READ_UNITS_AWAITING_SECOND_PASS,
    GraphReviewStateReader,
)
from review_service.graph_writer import FINDING_UNITS, RETIRE_SUPERSEDED_FINDINGS

from tests.graph_query_doubles import query_reply
from tests.scale_profile import BIG_CRM, HEADROOM

from .test_a_new_verdict_retires_the_findings_of_the_old_one import (
    _A,
    _B,
    _PLACED,
    _UNPLACED,
    _judging,
    _Pass,
    _run,
)
from .test_a_run_composes_its_pieces_in_the_only_order_that_works import _LINE, _Judge

#: What `READ_UNIT_RESULTS` projects, so a row of this fake has the columns a row of the graph has.
_UNIT_COLUMNS = ("path", "fingerprint", "operation", "outcome", "answered_as")


class _Refusing:
    """The second pass the stand met: asked, and the answer was not an answer."""

    async def __call__(self, findings: Sequence[object], hunks: Sequence[object]) -> SecondPassVerdict:
        return SecondPassVerdict(unreadable_reason="You've hit your weekly limit")


#: What a finding written before ADR-156 lacks: the three properties arrived in one change, so a
#: node from before it carries none of them — measured on the stand, where not one stamp-less
#: finding has `review_units` (`TestAFindingStoredBeforeStampsExistedIsJudgedOnce`).
_ARRIVED_WITH_STAMPS = ("second_pass", "review_units", "review_verdicts")


def _units_of(row: dict[str, str]) -> str:
    """`FINDING_UNITS`, restated for this fake. What the Cypher does is pinned on a real Neo4j."""
    if row.get("review_units"):
        return row["review_units"]
    return "" if row.get("review_verdicts") else row.get("file_path", "")


class _Graph:
    """Answers the reconciliation's two reads from what a run WROTE.

    The rows are the real composer's nodes, not rows typed here. The unconfirmed read is answered
    with the stamps the reader ASKS for — the parameter, not a copy of the rule — and without the
    findings a person marked, as the query's `NOT EXISTS` does. ``before_stamps`` stands in for a
    finding stored before ADR-156, in the shape the graph holds: the properties are absent, not
    empty.
    """

    def __init__(
        self, report: RunReport, *, marked: frozenset[str] = frozenset(),
        before_stamps: bool = False,
    ) -> None:
        self._units = [dict(n.properties) for n in report.nodes if n.label == UNIT_LABEL]
        self._findings = [dict(n.properties) for n in report.nodes if n.label == FINDING_LABEL]
        if before_stamps:
            for row in self._findings:
                for name in _ARRIVED_WITH_STAMPS:
                    row.pop(name, None)
        self._marked = marked
        self.asked: list[QueryRequest] = []

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.asked.append(request)
        if request.cypher == READ_UNIT_RESULTS:
            # `READ_UNIT_RESULTS` coalesces every column to '', so an absent property is "".
            return query_reply(*({column: row.get(column, "") for column in _UNIT_COLUMNS} for row in self._units))
        if request.cypher == READ_UNITS_AWAITING_SECOND_PASS:
            stamps = set(json.loads(request.parameters["stamps"]))
            return query_reply(*(
                {"review_units": _units_of(row)}
                for row in self._findings
                if row.get("second_pass", "") in stamps
                and row.get("fingerprint") not in self._marked
            ))
        msg = f"an unexpected read: {request.cypher[:80]}"
        raise AssertionError(msg)


async def _stored_after(
    report: RunReport, *, marked: frozenset[str] = frozenset(), before_stamps: bool = False,
) -> dict[str, StoredResult]:
    graph = _Graph(report, marked=marked, before_stamps=before_stamps)
    return await GraphReviewStateReader(graph).read_unit_results(  # type: ignore[arg-type]
        project_id=_LINE["project_id"], repo_id=_LINE["repo_id"], branch=_LINE["branch"],
    )


def _judged_paths(judge: _Judge) -> set[str]:
    return {unit.path for group in judge.asked for unit in group.units}


# --- the K3 shape ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_unit_whose_finding_the_second_pass_did_not_confirm_is_judged_again() -> None:
    first = await _run(judge=_judging(_PLACED), second_pass=_Refusing())
    [raised] = [n for n in first.nodes if n.label == FINDING_LABEL]
    assert raised.properties["second_pass"] == "not_performed", "the control: the stand's state"

    judge = _judging(_PLACED)
    second = await _run(judge=judge, stored=await _stored_after(first), second_pass=_Pass())

    assert _judged_paths(judge) == {_A}, (
        "the unit whose finding nothing confirmed must go back to the reviewer, and only it"
    )
    assert second.coverage.reused == 1
    assert dict(second.coverage.rechecked_because) == {UNCONFIRMED_BY_SECOND_PASS: 1}
    [again] = [n for n in second.nodes if n.label == FINDING_LABEL]
    assert again.properties["second_pass"] == "performed", (
        "judged again, the finding is confirmed this time — the whole point of the retry"
    )


@pytest.mark.asyncio
async def test_a_retry_that_confirmed_it_leaves_nothing_to_do() -> None:
    """Convergence: the run after the retry asks the model nothing."""
    first = await _run(judge=_judging(_PLACED), second_pass=_Refusing())
    second = await _run(judge=_judging(_PLACED), stored=await _stored_after(first),
                        second_pass=_Pass())

    judge = _judging(_PLACED)
    third = await _run(judge=judge, stored=await _stored_after(second), second_pass=_Pass())

    assert judge.asked == []
    assert third.coverage.reused == 2


@pytest.mark.parametrize(("first_pass", "marked", "why"), [
    (_Pass(), False, "confirmed by the second pass"),
    (None, False, "no judge on this deployment: judging again would never converge"),
    (_Refusing(), True, "a person marked it not an issue: the person judged it"),
])
@pytest.mark.asyncio
async def test_a_final_verdict_is_reused(
    first_pass: SecondPassJudge | None, marked: bool, why: str,
) -> None:
    first = await _run(judge=_judging(_PLACED), second_pass=first_pass)
    [raised] = [n for n in first.nodes if n.label == FINDING_LABEL]
    stored = await _stored_after(
        first, marked=frozenset({raised.properties["fingerprint"]}) if marked else frozenset(),
    )

    judge = _judging(_PLACED)
    second = await _run(judge=judge, stored=stored, second_pass=_Pass())

    assert judge.asked == [], why
    assert second.coverage.reused == 2


@pytest.mark.asyncio
async def test_a_finding_that_speaks_for_two_units_brings_both_back() -> None:
    first = await _run(judge=_judging(_UNPLACED), second_pass=_Refusing())

    judge = _judging(_UNPLACED)
    await _run(judge=judge, stored=await _stored_after(first), second_pass=_Pass())

    assert _judged_paths(judge) == {_A, _B}


@pytest.mark.asyncio
async def test_a_finding_stored_before_stamps_existed_is_judged_again() -> None:
    first = await _run(judge=_judging(_PLACED), second_pass=_Pass())

    judge = _judging(_PLACED)
    await _run(judge=judge, stored=await _stored_after(first, before_stamps=True),
               second_pass=_Pass())

    assert _judged_paths(judge) == {_A}, "the file it is placed in is the unit it names"


# --- the reader and the decision ------------------------------------------------------


def test_the_read_asks_for_the_units_and_leaves_out_what_a_person_marked() -> None:
    executable = "\n".join(
        line.split("//", 1)[0] for line in READ_UNITS_AWAITING_SECOND_PASS.splitlines()
    )
    assert f"{FINDING_UNITS} AS review_units" in executable
    assert "$stamps" in executable
    assert "ReviewDismissal" in executable


def test_the_read_and_the_retirement_name_a_findings_units_one_way() -> None:
    """A unit the read sends back must be one the retirement can close, and the other way round.

    Otherwise a retry judges a unit and its finding stays, and the next run sends it back again.
    """
    assert FINDING_UNITS in RETIRE_SUPERSEDED_FINDINGS
    assert "review_units" in FINDING_UNITS and "file_path" in FINDING_UNITS


@pytest.mark.asyncio
async def test_the_reader_passes_the_one_definition_of_unconfirmed() -> None:
    first = await _run(judge=_judging(_PLACED), second_pass=_Refusing())
    graph = _Graph(first)
    await GraphReviewStateReader(graph).read_unit_results(  # type: ignore[arg-type]
        project_id=_LINE["project_id"], repo_id=_LINE["repo_id"], branch=_LINE["branch"],
    )

    [awaiting] = [r for r in graph.asked if r.cypher == READ_UNITS_AWAITING_SECOND_PASS]
    assert set(json.loads(awaiting.parameters["stamps"])) == set(UNCONFIRMED_STAMPS)
    assert {"not_performed", ""} <= set(UNCONFIRMED_STAMPS)
    assert "skipped" not in UNCONFIRMED_STAMPS
    assert awaiting.parameters["pid"] == _LINE["project_id"]


def test_inputs_that_moved_are_named_before_an_unconfirmed_finding() -> None:
    current = Fingerprint(value="new")
    moved = decide_reuse(stored="old", current=current, allow_reuse=True,
                         stored_awaits_second_pass=True)
    same = decide_reuse(stored="new", current=current, allow_reuse=True,
                        stored_awaits_second_pass=True)
    final = decide_reuse(stored="new", current=current, allow_reuse=True,
                         stored_awaits_second_pass=False)

    assert (moved.reuse, moved.reason) == (
        False, "the stored result was computed from different inputs",
    )
    assert (same.reuse, same.reason) == (False, UNCONFIRMED_BY_SECOND_PASS)
    assert final.reuse


# --- ten times the largest measured ----------------------------------------------------


def test_ten_times_big_crm_of_unconfirmed_findings_brings_every_unit_back() -> None:
    """5 970 findings (199 calls x 3 findings x 10) over 2 700 files, every one unconfirmed.

    A finding speaks for one unit, or for every unit of its call when it is placed nowhere —
    here every tenth speaks for two. The control is the same line with nothing unconfirmed.
    """
    files = BIG_CRM.review_files * HEADROOM
    findings = BIG_CRM.review_calls * 3 * HEADROOM
    units = select_units([
        DiffFile(operation="modified", path=f"mod{i % 97}/pkg{i % 13}/File{i}.py")
        for i in range(files)
    ])
    reviewer = ReviewerIdentity(reviewer_class="review", prompt_text="judge the diff")
    overlay = OverlayWatermark(tip_sha="tip1", base_sha="base1")
    prints = {
        unit.key: fingerprint(key=unit.key, material=unit.key.path, rules=(),
                              reviewer=reviewer, group_anchor="", overlay=overlay)
        for unit in units
    }
    rows = [
        {"path": unit.key.path, "fingerprint": prints[unit.key].value,
         "operation": "modified", "outcome": "checked", "answered_as": ""}
        for unit in units
    ]
    paths = [unit.key.path for unit in units]
    review_units = [
        "\n".join(paths[i % files: i % files + (2 if i % 10 == 0 else 1)])
        for i in range(findings)
    ]

    unconfirmed = plan_run(units, fingerprints=prints, allow_reuse=True,
                           stored=mark_awaiting_second_pass(restore_results(rows), review_units))
    confirmed = plan_run(units, fingerprints=prints, allow_reuse=True,
                         stored=restore_results(rows))

    assert len(unconfirmed.pending) == files
    assert {p.reason for p in unconfirmed.pending} == {UNCONFIRMED_BY_SECOND_PASS}
    assert confirmed.nothing_to_do and confirmed.reused == files
