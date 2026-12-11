"""The graph-backed reader, on the inputs where the three answers diverge.

`state.py` keeps three answers apart and refuses the fourth. This is the half
that produces them from a real query, and every test below is an input where a
plausible wrong implementation answers differently:

    no state node       -> never_reviewed()   an empty findings list would say
                                              "reviewed, nothing raised"
    the read failed     -> unavailable(why)   the same empty list would report a
                                              broken pipe as a clean review
    no :Branch at all   -> unavailable(why)   NOT never_reviewed: that answers
                                              about a line the graph never heard of
    a node with zeros   -> reviewed(...)      a run happened and covered nothing

**Findings are read, never defaulted.** `ReviewState.findings` defaults to `()`,
so a reader that skipped the second query would return a `reviewed` answer whose
empty list means "nothing was raised" — the strongest claim this service makes,
from a query it never ran. The test for that is the one that fails a second stub
call rather than the first.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryRequest, QueryResponse
from ai_council_shared.severity import Severity
from review_service.domain.anchoring import Anchor
from review_service.domain.authored import author_finding
from review_service.domain.finding import Unplaceable
from review_service.domain.persist import STATE_LABEL, compose_run
from review_service.domain.reconcile import Ledger, Outcome
from review_service.domain.reply import RawFinding
from review_service.domain.unit_identity import (
    DiffFile,
    Fingerprint,
    select_units,
)
from review_service.graph_reader import READ_LINE_IDENTITY, GraphReviewStateReader

from tests.graph_query_doubles import query_reply

_LINE = {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"}


class _Graph:
    """A graph-service stub answering each query in turn.

    Answers are given as a LIST because the reader makes two calls with different
    shapes, and a stub returning one answer to both would let a reader that never
    asked for findings look identical to one that did.
    """

    def __init__(self, *answers: list[dict[str, Any]] | Exception) -> None:
        self._answers = list(answers)
        self.requests: list[QueryRequest] = []

    async def query(self, request: QueryRequest) -> QueryResponse:
        self.requests.append(request)
        answer = self._answers.pop(0) if self._answers else []
        if isinstance(answer, Exception):
            raise answer
        # Built by graph-service's own codec (ADR-218): the fixture standing in for another
        # component's output has to match that output, and here the mismatch is exactly where
        # a bug lived.
        return query_reply(*answer)


def _state_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "incarnation": "1", "reviewed": "true", "selected": "4", "reused": "1",
        "checked": "2", "failed": "1", "waived": "0", "verdict": "partial",
        "truncated": "",
    }
    row.update(overrides)
    return row


def _reader(*answers: list[dict[str, Any]] | Exception) -> GraphReviewStateReader:
    return GraphReviewStateReader(_Graph(*answers))  # type: ignore[arg-type]


def _row_the_writer_would_store(reason: str) -> dict[str, Any]:
    """A state row built by the REAL writer, not typed out here.

    Every other row in this file is hand-written, and that is fine for the
    questions they ask — they vary one projected value and read what the reader
    does with it. This one asks a different question: does what the writer STORES
    come back? A typed row answers that against my belief about the writer, which
    is the one thing a fixture cannot contradict — and the belief is exactly what
    was wrong until 2026-09-11, when `failed` crossed and its causes did not.

    `reviewed` is the projection's own (`s IS NOT NULL`), not a node property, so
    it is the one key added on top.
    """
    units = select_units([DiffFile(operation="modified", path=f"src/{n}.py")
                          for n in ("a", "b")])
    ledger = Ledger(units)
    prints = {u.key: Fingerprint(value=f"fp-{u.key.path}") for u in units}
    ledger.record(units[0].key, Outcome.CHECKED)
    ledger.record(units[1].key, Outcome.FAILED, reason=reason)

    nodes = compose_run(
        project_id="pid", repo_id="repo", branch="feat/x",
        incarnation="1", ledger=ledger, fingerprints=prints, reach=None,
    )
    state = next(n for n in nodes if n.label == STATE_LABEL)
    return {**dict(state.properties), "reviewed": "true"}


@pytest.mark.asyncio
async def test_the_causes_a_run_recorded_come_back_with_its_failures() -> None:
    """The seam the defect lived in, driven end to end.

    Measured live 2026-09-11: `GET /review-state` answered `failed: 5` with
    `reasons: {}` on a real branch review. Not a field lost in transit — the
    writer never stored the index, so the reader honestly had nothing and
    hard-coded an empty map. Five units were not reviewed and the report could
    not say why, which is the one thing `Coverage.reasons` exists to prevent.

    The control is the ASSERTION ITSELF being about the pair: a reader that
    answered `{}` here would still get `failed` right, which is how this survived
    every test in this file.
    """
    row = _row_the_writer_would_store("the model never answered")

    answer = await _reader([row], []).read(**_LINE)

    assert answer.state is not None
    assert answer.state.coverage.failed == 1
    assert answer.state.coverage.reasons == {"the model never answered": 1}


@pytest.mark.asyncio
async def test_a_clean_run_comes_back_with_no_causes_at_all() -> None:
    """The other half: an empty index is a FACT, not a shape to fill in.

    Without this, a reader that invented a cause for every run would satisfy the
    test above.
    """
    units = select_units([DiffFile(operation="modified", path="src/a.py")])
    ledger = Ledger(units)
    ledger.record(units[0].key, Outcome.CHECKED)
    nodes = compose_run(
        project_id="pid", repo_id="repo", branch="feat/x", incarnation="1",
        ledger=ledger,
        fingerprints={units[0].key: Fingerprint(value="fp-a")}, reach=None,
    )
    state = next(n for n in nodes if n.label == STATE_LABEL)

    answer = await _reader(
        [{**dict(state.properties), "reviewed": "true"}], [],
    ).read(**_LINE)

    assert answer.state is not None
    assert answer.state.coverage.failed == 0
    assert answer.state.coverage.reasons == {}


# --- the three answers, each on a discriminating input -----------------------


@pytest.mark.asyncio
async def test_a_reviewed_line_reports_its_coverage() -> None:
    answer = await _reader([_state_row()], []).read(**_LINE)

    assert answer.was_reviewed is True
    assert answer.state is not None
    assert (answer.state.coverage.selected, answer.state.coverage.failed) == (4, 1)
    assert answer.state.coverage.verdict == "partial"


@pytest.mark.asyncio
async def test_a_branch_with_no_state_node_was_never_reviewed() -> None:
    """The branch exists; nothing has reviewed it.

    The discriminating input against a reader that treats "no rows" as its only
    empty case: here there IS a row, and its `reviewed` flag is false.
    """
    answer = await _reader([_state_row(reviewed="false")]).read(**_LINE)

    assert answer.was_reviewed is False
    assert answer.unavailable_reason == ""


@pytest.mark.asyncio
async def test_a_branch_the_graph_does_not_know_is_unavailable() -> None:
    """NOT `never_reviewed`. That answer is about a line the graph has heard of,
    and a caller would read it as "this branch is clean" — a claim about a branch
    nothing in the system can see."""
    answer = await _reader([]).read(**_LINE)

    assert answer.was_reviewed is False
    assert "knows no branch" in answer.unavailable_reason
    # An answer about the line, not a failed read: asking again repeats it. The
    # publisher answers FAILED_PRECONDITION on it rather than "ask again" (ADR-162).
    assert answer.transient is False


@pytest.mark.asyncio
async def test_a_failed_read_says_so_rather_than_answering_empty() -> None:
    """The failure that must never look like a clean review."""
    answer = await _reader(RuntimeError("neo4j is down")).read(**_LINE)

    assert answer.was_reviewed is False
    assert "neo4j is down" in answer.unavailable_reason
    assert answer.transient is True, "the graph did not answer; asking again may"


# --- findings are measured, not inherited from a default ---------------------


@pytest.mark.asyncio
async def test_findings_are_read_and_reach_the_answer() -> None:
    findings = [{
        "rule": "convention/no-smart-gateway",
        "judgement": "this route holds business logic",
        "unplaceable": "",
        "places": [{"path": "api/routes.py", "line": "42"}],
    }]

    answer = await _reader([_state_row()], findings).read(**_LINE)

    assert answer.state is not None
    assert len(answer.state.findings) == 1
    assert answer.state.findings[0].places[0].file_path == "api/routes.py"
    assert answer.state.findings[0].places[0].line == 42


@pytest.mark.asyncio
async def test_a_failed_findings_read_is_unavailable_not_a_clean_review() -> None:
    """The load-bearing test of this file.

    A reader that never asked for findings returns `reviewed` with the dataclass
    default `()` — which means "nothing was raised". Every other test here passes
    for such a reader, because a successful coverage read is all they check. Only
    a failure on the SECOND call separates them.
    """
    answer = await _reader(
        [_state_row()], RuntimeError("the second query blew up")).read(**_LINE)

    assert answer.was_reviewed is False, (
        "the coverage was read and the findings were not, yet the answer claims "
        "a completed review — an empty findings list here says 'nothing raised'"
    )
    assert "findings were not" in answer.unavailable_reason
    assert answer.transient is True


@pytest.mark.asyncio
async def test_a_finding_with_no_line_keeps_absence() -> None:
    """An architectural finding is about a package; 650 such findings already
    exist in this graph. A zero would be a line number nobody recorded, and the
    forge would place a comment on it."""
    findings = [{
        "rule": "convention/no-god-service", "judgement": "too much here",
        "unplaceable": "", "places": [{"path": "svc/", "line": ""}],
    }]

    answer = await _reader([_state_row()], findings).read(**_LINE)

    assert answer.state is not None
    assert answer.state.findings[0].places[0].line is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", list(Unplaceable), ids=lambda cause: cause.name)
async def test_a_stored_finding_keeps_why_it_has_no_place(cause: Unplaceable) -> None:
    """The node stores the cause as the writer wrote it, and the read gives the CAUSE back.

    The stored value is taken from the real writer (`author_finding`), not typed here. Until
    ADR-171 the read kept only "some cause was recorded" (`lost_its_places`), so every stored
    finding without a place crossed the wire as UNSPECIFIED and the page could only guess
    why it had none — and guessed "the files no longer differ from the base", true of none.
    """
    authoring = author_finding(
        project_id="pid", repo_id="repo", branch="feat/x", rule="convention/x",
        raw=RawFinding(
            file_path="a.py", fragment="removed_call()", comment="y",
            category="robustness", severity=Severity.HIGH,
        ),
        anchor=Anchor(unplaceable=cause),
        speaks_for=("a.py",),
    )
    assert authoring.finding is not None
    findings = [{
        "rule": "convention/x", "judgement": "y", "places": [],
        "unplaceable": authoring.finding.properties["unplaceable"],
    }]

    answer = await _reader([_state_row()], findings).read(**_LINE)

    assert answer.state is not None
    assert answer.state.findings[0].unplaceable is cause


@pytest.mark.asyncio
async def test_a_cause_this_reader_does_not_know_is_no_cause_rather_than_a_guess() -> None:
    """A newer writer's cause read by an older reader: said to be unknown, never mapped to
    the nearest cause this reader knows."""
    findings = [{
        "rule": "convention/x", "judgement": "y", "places": [],
        "unplaceable": "A_CAUSE_FROM_A_NEWER_WRITER",
    }]

    answer = await _reader([_state_row()], findings).read(**_LINE)

    assert answer.state is not None
    assert answer.state.findings[0].unplaceable is None


# --- the query asks the right questions --------------------------------------


@pytest.mark.asyncio
async def test_the_state_read_is_scoped_by_the_overlay_prefix() -> None:
    """Without it the join leans on `repo_id` being globally unique — true of a
    UUID and a property of the DATA, not of the schema."""
    graph = _Graph([_state_row()], [])
    await GraphReviewStateReader(graph).read(**_LINE)  # type: ignore[arg-type]

    assert graph.requests[0].parameters["overlay_prefix"] == "pid::overlay/"
    assert "STARTS WITH $overlay_prefix" in graph.requests[0].cypher


@pytest.mark.asyncio
async def test_both_reads_declare_themselves_reads() -> None:
    """`write=False` on every call. The default already is false; asserting it
    keeps the calls inside the read transaction where Neo4j itself refuses a
    write, and makes a future `write=True` a visible change rather than a
    silent one."""
    graph = _Graph([_state_row()], [], [])
    await GraphReviewStateReader(graph).read(**_LINE)  # type: ignore[arg-type]

    # State, findings, and the "not an issue" marks whose finding is not raised
    # (ADR-162) — three reads, none of them a write.
    assert len(graph.requests) == 3, "the findings or the marks were never read"
    assert all(not r.write for r in graph.requests)


@pytest.mark.asyncio
async def test_an_unreadable_counter_is_unavailable_rather_than_zero() -> None:
    """Coercing an unparseable counter to zero would report "covered nothing"
    about a run whose numbers we failed to read — a claim, where the truth is an
    unreadable node."""
    answer = await _reader([_state_row(selected="not-a-number")]).read(**_LINE)

    assert answer.was_reviewed is False
    assert "not a number" in answer.unavailable_reason
    assert answer.transient is False, "the stored bytes decode the same way every time"


@pytest.mark.asyncio
async def test_a_null_counter_is_refused() -> None:
    """A NULL property arrives as `None` (ADR-218) — which a `or 0` fallback would read as
    "checked nothing". Pinned because the mitigation is invisible: it lives in the Cypher's
    COALESCE, and this is the case that says what happens when one is forgotten."""
    answer = await _reader([_state_row(checked=None)]).read(**_LINE)

    assert answer.was_reviewed is False
    assert "no checked" in answer.unavailable_reason


@pytest.mark.asyncio
async def test_a_stored_refusal_to_measure_comes_back_with_its_reason() -> None:
    """The read half of the pair the writer stores.

    `verdict` has always crossed. Without this the reason would not, and a stored
    `unmeasurable` would arrive as a refusal to state coverage with nothing saying
    why — which a reader takes as the OTHER absence, "there was nothing to cover",
    and that means the opposite.

    The fixture supplies the key because the PROJECTION asks for it; the assertion
    below pins that, so a projection that stopped asking cannot leave this test
    green on a fixture the server would never send.
    """
    row = _state_row(
        verdict="unmeasurable",
        unmeasurable_reason="the caller supplied this file list",
    )

    answer = await _reader([row], []).read(**_LINE)

    assert answer.state is not None
    assert answer.state.coverage.verdict == "unmeasurable"
    assert answer.state.coverage.unmeasurable_reason == "the caller supplied this file list"


def test_the_projection_asks_for_the_reason_it_reads() -> None:
    """A fixture cannot prove the server sends a key — the projection can.

    This is the fixture-versus-producer rule applied to its own file: every row
    above is hand-built, so a key the query never asks Neo4j for would still
    arrive here and every assertion would pass.
    """
    from review_service.graph_reader import READ_REVIEW_STATE

    assert "AS unmeasurable_reason" in READ_REVIEW_STATE, (
        "the state projection stopped asking for the reason, so a stored "
        "`unmeasurable` will come back as a refusal with no cause — and the "
        "fixtures in this file would not notice"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "expected"), [("true", True), ("false", False)])
async def test_the_identity_says_whether_the_line_is_the_base(stored: str, expected: bool) -> None:
    """The branch road refuses the base line before anything else (ADR-146), so the
    fact has to arrive. Both values, because a reader that hard-coded either would
    pass the other half."""
    reader = _reader([{
        "incarnation": "1", "overlay_sha": "tip", "overlay_base_sha": "base", "is_base": stored,
    }])

    identity = await reader.read_line_identity(**_LINE)

    assert identity.is_base is expected


@pytest.mark.asyncio
async def test_a_branch_the_graph_has_never_seen_is_refused_in_words_a_person_acts_on() -> None:
    """The sentence is read by a person beside a "Re-read branches and review" button
    (ADR-146), by the MR sweep's record of a refusal, and by API callers.

    Measured live 2026-09-23 on a branch pushed a minute earlier: the sentence said
    "no incarnation and no overlay watermark" — words from inside the graph — and told
    the reader to "let a sweep pick it up", the slow road beside the fast one. What the
    reader needs is the two causes it can tell apart: pushed after the last branch pass
    (re-read the branches) or a name the repository does not have (check it).
    """
    identity = await _reader([]).read_line_identity(**_LINE)

    reason = identity.unknown_reason
    assert "knows no branch 'feat/x'" in reason
    assert "re-read" in reason
    assert "name" in reason
    for jargon in ("incarnation", "watermark"):
        assert jargon not in reason, f"{jargon!r} is a word from inside the graph: {reason}"


def test_the_identity_query_asks_whether_the_line_is_the_base() -> None:
    """The stub above returns whatever its row says; only the projection proves the
    store is ASKED for the field — the fixture rule, applied at the query."""
    assert "AS is_base" in READ_LINE_IDENTITY


@pytest.mark.asyncio
@pytest.mark.parametrize(("stored", "expected"), [
    pytest.param("false", False, id="known-only-by-name"),
    pytest.param("true", True, id="seen-in-the-clone"),
    pytest.param(None, True, id="no-flag-reads-as-seen"),
])
async def test_the_identity_says_whether_the_clone_has_had_the_line(
    stored: str | None, expected: bool,
) -> None:
    """A branch the graph holds only by name — knowledge written on it before a pass found it —
    is repaired by a branch pass, not by an analysis, so the branch road has to know (2026-11-16).
    No flag reads as seen, the rule every reader of ``observed`` keeps: every branch written
    before the flag existed was seen."""
    row = {"incarnation": "1", "overlay_sha": "", "overlay_base_sha": "", "is_base": "false"}
    if stored is not None:
        row["observed"] = stored

    identity = await _reader([row]).read_line_identity(**_LINE)

    assert identity.in_clone is expected


def test_the_identity_query_asks_whether_the_clone_has_had_the_line() -> None:
    assert "AS observed" in READ_LINE_IDENTITY
    assert "coalesce(b.observed, 'true')" in READ_LINE_IDENTITY, (
        "an absent flag must arrive as seen, as graph-service reads it"
    )
