"""A stored review says WHICH commit it judged, by which model, and what it found there.

The review page answers "is this review of the current head?" and "where in the code?"
(ADR-160). Neither can be answered from anything the store held before: the reviewed
head was hashed into fingerprints and kept nowhere, and a finding kept its line but not
the code on it. These tests drive the real producers — the runner, `author_finding`,
`compose_run` — and read back through the real reader and the real mappers, so a field
dropped at any hop fails here rather than on the screen.

The inputs that separate a right version from a wrong one:

* the two roads that store state judge different things — the branch road judges the
  line's head, the pre-commit road an uncommitted diff over a base — so one version
  that stamps the same commit on both is wrong on one of them;
* a finding placed on a line carries the code; an unplaced one must carry none.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from ai_council_shared.agent_job_contract import REVIEW_FINDING_FIELDS, REVIEW_FINDINGS_KEY
from review_service.domain.anchoring import Hunk
from review_service.domain.persist import STATE_LABEL, OverlayNode, StoredResult
from review_service.domain.run import GroupJudgement, HunkReading
from review_service.domain.unit_identity import DiffFile, OverlayWatermark
from review_service.graph_reader import GraphReviewStateReader
from review_service.graph_writer import StoreOutcome
from review_service.runner import Material, ReviewRunner
from review_service.servicer import _coverage_to_proto, _finding_to_proto

from tests.graph_query_doubles import query_reply

_PATH = "src/a.py"
_MODEL = "claude-opus-5"
_HUNK = Hunk(
    file_path=_PATH, new_start=4,
    lines=(" def run():", "+    cursor.execute(sql)", "     return rows"),
)


class _Rules:
    async def rules_for(self, **kwargs: Any) -> dict[str, Any]:
        return {}


class _Results:
    async def read_unit_results(self, **kwargs: Any) -> dict[str, StoredResult]:
        return {}


class _Writer:
    def __init__(self) -> None:
        self.nodes: list[OverlayNode] = []

    async def store(self, *, nodes: Sequence[OverlayNode], **kwargs: Any) -> StoreOutcome:
        self.nodes.extend(nodes)
        return StoreOutcome(requested=len(nodes), written=len(nodes))


async def _judge(
    groups: Sequence[Any], *, address: Any, rules_project_id: str,
) -> Sequence[GroupJudgement]:
    finding = {
        REVIEW_FINDING_FIELDS["title"]: "Query runs outside the repository",
        REVIEW_FINDING_FIELDS["file_path"]: _PATH,
        REVIEW_FINDING_FIELDS["fragment"]: "cursor.execute(sql)",
        REVIEW_FINDING_FIELDS["comment"]: "the handler reaches the database itself",
        REVIEW_FINDING_FIELDS["category"]: "layering",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }
    return [
        GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: [finding]}))
        for _ in groups
    ]


async def _read_hunks(files: Sequence[Any], *, address: Any) -> HunkReading:
    return HunkReading(hunks=(_HUNK,))


async def _run(material: Material) -> tuple[_Writer, Any]:
    writer = _Writer()
    runner = ReviewRunner(
        rules=cast(Any, _Rules()),
        results=cast(Any, _Results()),
        writer=cast(Any, writer),
        judge=_judge,
        model=_MODEL,
        language="en",
        hunks=_read_hunks,
    )
    outcome = await runner.run(
        project_id="pid", repo_id="repo", branch="feat/x", incarnation="1",
        material=material,
        overlay=OverlayWatermark(tip_sha="head-sha", base_sha="base-sha"),
    )
    return writer, outcome.report


def _state(writer: _Writer) -> OverlayNode:
    [state] = [node for node in writer.nodes if node.label == STATE_LABEL]
    return state


_FILES = (DiffFile(operation="modified", path=_PATH),)


# --- which commit, by whom ------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_branch_road_stores_the_head_it_judged_and_the_model() -> None:
    writer, report = await _run(Material(files=_FILES))

    state = _state(writer)
    assert state.properties["reviewed_sha"] == "head-sha"
    assert state.properties["reviewer_model"] == _MODEL
    # The run's own answer says the same thing the stored line does.
    assert report.coverage.reviewed_sha == "head-sha"
    assert report.coverage.reviewer_model == _MODEL


@pytest.mark.asyncio
async def test_the_branch_road_stores_where_the_judged_change_starts_and_its_merge() -> None:
    """ADR-169: a branch is judged from where it left its base, and a merged one names the
    merge that took it in — on the stored line and in the run's own answer alike, so the page
    can say "Reviewed fork..head, as merged in M" without a second source for either."""
    writer, report = await _run(
        Material(files=_FILES, measured_from="fork-sha", merged_in="merge-sha"),
    )

    state = _state(writer)
    assert state.properties["reviewed_from_sha"] == "fork-sha"
    assert state.properties["merged_in_sha"] == "merge-sha"
    assert (report.coverage.reviewed_from_sha, report.coverage.merged_in_sha) == (
        "fork-sha", "merge-sha",
    )


@pytest.mark.asyncio
async def test_a_branch_not_merged_names_no_merge() -> None:
    """The control: an unmerged line names where it starts and NO merge — and clears one an
    earlier review of the same line may have stored before the branch was reopened."""
    writer, _ = await _run(Material(files=_FILES, measured_from="fork-sha"))

    state = _state(writer)
    assert state.properties["reviewed_from_sha"] == "fork-sha"
    assert "merged_in_sha" not in state.properties
    assert "merged_in_sha" in state.absent


@pytest.mark.asyncio
async def test_the_pre_commit_road_names_no_commit() -> None:
    """Its diff is uncommitted work over the caller's base: naming that base — or the
    line's head — would claim a commit was reviewed that was not."""
    writer, report = await _run(
        Material(files=_FILES, hunks=(_HUNK,), base_sha="caller-base"),
    )

    state = _state(writer)
    assert "reviewed_sha" not in state.properties
    assert "reviewed_sha" in state.absent, (
        "an earlier branch review's commit would survive the merge and vouch for "
        "this uncommitted one"
    )
    assert state.properties["reviewer_model"] == _MODEL
    assert report.coverage.reviewed_sha == ""


# --- what was found, and where ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stored_finding_keeps_its_title_and_the_code_it_was_placed_on() -> None:
    writer, report = await _run(Material(files=_FILES))

    [finding] = report.findings
    assert finding.title == "Query runs outside the repository"
    assert finding.excerpt is not None
    assert [line.text for line in finding.excerpt.lines] == [
        "def run():", "    cursor.execute(sql)", "    return rows",
    ]
    assert (finding.excerpt.focus_first, finding.excerpt.focus_last) == (5, 5)

    [node] = [n for n in writer.nodes if n.properties.get("source_kind") == "model"]
    assert node.properties["title"] == "Query runs outside the repository"
    assert "excerpt" in node.properties


# --- read back, and across the wire -------------------------------------------------------


class _Graph:
    """Answers each query in turn, through graph-service's own reply codec."""

    def __init__(self, *answers: list[dict[str, Any]]) -> None:
        self._answers = list(answers)

    async def query(self, request: QueryRequest) -> QueryResponse:
        answer = self._answers.pop(0) if self._answers else []
        return query_reply(*answer)


def _finding_row(node: OverlayNode) -> dict[str, Any]:
    """The finding read row as the query projects it, off the node the writer stored."""
    props = node.properties
    return {
        **{key: props.get(key, "") for key in (
            "rule", "judgement", "unplaceable", "severity", "category", "suggestion",
            "reasoning", "fingerprint", "second_pass", "title", "excerpt",
        )},
        "places": [{"path": props.get("file_path", ""), "line": props.get("line", "")}],
    }


@pytest.mark.asyncio
async def test_what_the_writer_stored_comes_back_through_the_reader_and_the_wire() -> None:
    writer, _ = await _run(Material(files=_FILES))
    state = _state(writer)
    [finding_node] = [n for n in writer.nodes if n.properties.get("source_kind") == "model"]

    reader = GraphReviewStateReader(_Graph(  # type: ignore[arg-type]
        [{**dict(state.properties), "reviewed": "true"}],
        [_finding_row(finding_node)],
    ))
    answer = await reader.read(project_id="pid", repo_id="repo", branch="feat/x")

    assert answer.state is not None
    coverage = answer.state.coverage
    assert (coverage.reviewed_sha, coverage.reviewer_model) == ("head-sha", _MODEL)
    [finding] = answer.state.findings
    assert finding.title == "Query runs outside the repository"
    assert finding.excerpt is not None and finding.excerpt.focus_first == 5

    on_wire = _coverage_to_proto(coverage)
    assert (on_wire.reviewed_sha, on_wire.reviewer_model) == ("head-sha", _MODEL)
    wired = _finding_to_proto(finding)
    assert wired.title == "Query runs outside the repository"
    assert wired.excerpt is not None
    assert [line.text for line in wired.excerpt.lines][1] == "    cursor.execute(sql)"
    assert [line.added for line in wired.excerpt.lines] == [False, True, False]


@pytest.mark.asyncio
async def test_the_queue_carries_which_commit_each_line_was_reviewed_at() -> None:
    writer, _ = await _run(Material(files=_FILES))
    state = _state(writer)

    reader = GraphReviewStateReader(_Graph(  # type: ignore[arg-type]
        [{**dict(state.properties), "severities": ["high"]}],
        [{"total": "3"}],
    ))
    listing = await reader.list_reviewed_lines("pid")

    [line] = listing.lines
    assert line.coverage.reviewed_sha == "head-sha"
    assert line.coverage.reviewer_model == _MODEL


def test_an_unplaced_finding_crosses_with_no_code_at_all() -> None:
    """ABSENT, not an empty excerpt: zero lines of code reads as "the code is empty"."""
    from review_service.domain.finding import ReviewFinding

    wired = _finding_to_proto(ReviewFinding(rule="r", judgement="j"))
    assert wired.excerpt is None
    assert wired.title == ""
