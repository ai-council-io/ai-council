"""A stored finding comes back with its identity and with the pass that judged it.

The page that publishes into a merge request reads findings from the STORED line
state, never from a run's response — and two facts it acts on did not survive the
store until 2026-09-23:

    fingerprint   WHICH finding this is — what the publication journal is keyed by,
                  so a second press can tell what the merge request already holds
    second_pass   whether the second pass checked THIS finding — the difference
                  between "publish" and "publish, and a person must confirm"
                  (design, block B7 rule 2; tracker step 10)

Both are written onto the node (the fingerprint since step 2, the pass stamp since
2026-09-23); the read did not ask for either, so the page answered "this state
does not record whether the second pass checked these findings" on every line.

The row the fake graph answers with is built from what the REAL composer wrote,
and the Cypher is asserted on separately — a fake that hands back any row it is
given cannot say what the query asks for.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from ai_council_proto.ai_council.review.v1 import SecondPassOutcome
from review_service.domain.finding import ReviewFinding
from review_service.domain.persist import FINDING_LABEL
from review_service.domain.second_pass import SecondPassVerdict
from review_service.graph_reader import READ_REVIEW_FINDINGS, GraphReviewStateReader
from review_service.servicer import _finding_to_proto

from tests.graph_query_doubles import query_reply

from .test_a_new_verdict_retires_the_findings_of_the_old_one import (
    _PLACED,
    _UNPLACED,
    _judging,
    _Pass,
    _run,
)


def test_the_findings_read_asks_for_what_the_publisher_acts_on() -> None:
    for prop in ("fingerprint", "second_pass"):
        assert f"f.{prop}" in READ_REVIEW_FINDINGS, (
            f"the read does not ask for `{prop}`, so every stored finding arrives "
            f"without it however faithfully the run wrote it"
        )


class _Graph:
    """Answers the findings read with ONE row, projected from a real node."""

    def __init__(self, properties: dict[str, str]) -> None:
        self._row: dict[str, Any] = {
            "rule": properties["rule"],
            "judgement": properties["judgement"],
            "unplaceable": properties.get("unplaceable", ""),
            "severity": properties["severity"],
            "category": properties["category"],
            "suggestion": properties.get("suggestion", ""),
            "reasoning": properties.get("reasoning", ""),
            "places": [
                {"path": properties["file_path"], "line": properties.get("line", "")},
            ] if "file_path" in properties else [],
            "fingerprint": properties.get("fingerprint", ""),
            "second_pass": properties.get("second_pass", ""),
        }
        self.asked: list[QueryRequest] = []

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.asked.append(request)
        return query_reply(self._row)


async def _stored_back(second_pass: _Pass | None) -> tuple[dict[str, str], ReviewFinding]:
    report = await _run(judge=_judging(_PLACED), second_pass=second_pass)
    [node] = [n for n in report.nodes if n.label == FINDING_LABEL]
    graph = _Graph(dict(node.properties))
    [finding] = await GraphReviewStateReader(graph)._read_findings(  # type: ignore[arg-type]  # noqa: SLF001
        "scope", project_id="pid",
    )
    return dict(node.properties), finding


@pytest.mark.parametrize(("judge", "expected"), [(None, "skipped"), (_Pass(), "performed")])
@pytest.mark.asyncio
async def test_a_stored_finding_comes_back_with_its_identity_and_its_pass(
    judge: _Pass | None, expected: str,
) -> None:
    written, read = await _stored_back(judge)

    assert read.fingerprint == written["fingerprint"] != ""
    assert read.second_pass == expected


@pytest.mark.asyncio
async def test_the_pass_crosses_the_wire_by_name_and_its_absence_as_unspecified() -> None:
    _, read = await _stored_back(_Pass())
    on_wire = _finding_to_proto(read)

    assert on_wire.second_pass == SecondPassOutcome.PERFORMED
    assert on_wire.fingerprint == read.fingerprint

    # A finding stored before the stamp existed: NOT "skipped" — nobody recorded
    # whether a pass ran, and saying it was skipped is a claim nobody made.
    old = _finding_to_proto(ReviewFinding(rule="r", judgement="j"))
    assert old.second_pass == SecondPassOutcome.UNSPECIFIED


@pytest.mark.asyncio
async def test_the_run_response_findings_carry_the_same_stamp() -> None:
    """One field, one meaning on both roads: the run's own findings answer the
    same question the stored ones do."""
    report = await _run(judge=_judging(_PLACED), second_pass=_Pass())

    assert {f.second_pass for f in report.findings} == {"performed"}


class _PartialPass:
    """A pass asked in parts whose SECOND finding's part did not answer (ADR-169)."""

    def __init__(self) -> None:
        self.shown: list[ReviewFinding] = []

    async def __call__(self, findings: Sequence[ReviewFinding], hunks: Sequence[object]) -> SecondPassVerdict:
        self.shown = list(findings)
        return SecondPassVerdict(unchecked=frozenset({1}), unreadable_reason="a part did not answer")


@pytest.mark.asyncio
async def test_a_partial_pass_stamps_each_finding_by_whether_it_was_judged() -> None:
    """Per FINDING, never per run (ADR-170): the comment a judged part kept was checked.

    Stamping both with the run's `not_performed` made the checked comment read as unchecked —
    and a stored verdict with an unconfirmed finding is judged again, so its unit would go back
    to the reviewer for nothing.
    """
    judge_pass = _PartialPass()
    report = await _run(judge=_judging(_PLACED, _UNPLACED), second_pass=judge_pass)

    judged, unchecked = (f.judgement for f in judge_pass.shown)
    nodes = {n.properties["judgement"]: n for n in report.nodes if n.label == FINDING_LABEL}
    assert nodes[judged].properties["second_pass"] == "performed"
    assert nodes[unchecked].properties["second_pass"] == "not_performed"
    assert {f.judgement: f.second_pass for f in report.findings} == {
        judged: "performed", unchecked: "not_performed",
    }, "the run's own answer and the stored line say one thing"
    assert report.second_pass is not None
    assert report.second_pass.outcome.value == "not_performed", "the RUN is still not vouched for"
