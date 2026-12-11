"""The RPC that makes a review runnable, and the hop it must not lose anything on.

Everything a run needs existed before this file: `run_review` composes, the runner
assembles, the judge dispatches. What was missing between them and any caller was
the RPC, and the service served exactly one method — a READ. Nothing anywhere
could start a review.

Two properties are load-bearing here, and neither is checkable from either side
alone:

**The material travels in the REQUEST.** Review has no clone, so a fetch here
would have nowhere to read from; for source I5 there is nothing to fetch by
construction. That makes this the first reachable road rather than a convenience.

**The run is DISPATCHED, and its answer is fetched.** `RunReview` answers with
a handle; the review's own result is read back with `GetReviewRun`. Every test
below that wants a run's answer therefore goes through `dispatched_run.completed`,
which does the three steps in one place — see that module for why the two failure
fields are deliberately not folded into one.

**Three facts stay apart on the wire.** Coverage says what was judged, `stored`
says whether the next run will find it, `degraded` says the run paid full price
for a reason unrelated to either. The discriminating input is a run that judged
everything and FAILED TO WRITE: a response folding the pair reports a complete
review of a line whose ledger never landed, and every other assertion here passes
for such a response.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from typing import Any

import pytest
from ai_council_proto.ai_council.review.v1 import (
    GetReviewStateRequest,
    ReviewDiffFile,
    ReviewDiffHunk,
    ReviewRunHandle,
    ReviewRunState,
    RunReviewRequest,
    RunReviewResponse,
)
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    REVIEW_REQUIRED_FIELDS,
    ReviewGroupInput,
)
from ai_council_shared.severity import Severity
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from grpclib import GRPCError, Status
from review_service.domain.persist import StoredResult
from review_service.domain.review_settings import ReviewSettings
from review_service.domain.run import GroupJudgement, RunReport
from review_service.domain.unit_identity import ReviewerIdentity, RuleIdentity
from review_service.graph_writer import StoreOutcome
from review_service.rules_reader import DeliveredRule, RuleSet
from review_service.runner import ReviewRunner, RunOutcome
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice
from .dispatched_run import completed, ended

_REVIEWER = ReviewerIdentity(reviewer_class="review", prompt_text="judge it")


# --- doubles for everything the runner reaches for ---------------------------


class _Rules:
    async def rules_for(
        self, *, project_id: str, repo_id: str, branch: str, paths: list[str],
    ) -> dict[str, RuleSet]:
        return {
            p: RuleSet(path=p, rules=(DeliveredRule(
                identity=RuleIdentity(fqn="convention/x", content_hash="h"),
                text="a rule",
            ),))
            for p in paths
        }


class _Results:
    async def read_unit_results(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> dict[str, StoredResult]:
        return {}


class _Writer:
    def __init__(self, outcome: StoreOutcome | None = None) -> None:
        self._outcome = outcome

    async def store(
        self, *, project_id: str, repo_id: str, branch: str, nodes: object,
        retire: object = None,
    ) -> StoreOutcome:
        sent = list(nodes)  # type: ignore[arg-type]
        return self._outcome or StoreOutcome(requested=len(sent), written=len(sent))


class _Reader:
    """The READ side, and — since 2026-09-02 — the source of the line's IDENTITY.

    `read_line_identity` is derived from the real dataclass rather than hand-built:
    the run path now reads the incarnation and the overlay watermark instead of
    being told them, and a fixture that invented those fields would prove the
    mechanism against this author's belief about the reader's output.
    """

    def __init__(self, identity: object = None) -> None:
        from review_service.graph_reader import LineIdentity

        self._identity = identity if identity is not None else LineIdentity(
            incarnation="1", overlay_tip_sha="tip", overlay_base_sha="base",
        )
        self.identity_calls: list[dict[str, str]] = []

    async def read(self, *, project_id: str, repo_id: str, branch: str) -> object:
        raise AssertionError("the run path must not read state through this reader")

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> object:
        self.identity_calls.append(
            {"project_id": project_id, "repo_id": repo_id, "branch": branch},
        )
        return self._identity


def _finding_judge(judgement: str = "") -> object:
    """A model reply built from the CONTRACT, not from memory of its shape.

    The first version of this fixture invented `rule` and `judgement` as wire
    keys. The reader dropped the item with a named cause (`NO_COMMENT`) and the
    test went red — the mechanism working, on a fixture that stood in for the
    host activity's output and did not match it. Deriving the body from
    `REVIEW_FINDING_FIELDS` means the next contract change fails here rather than
    in production.
    """
    def _item() -> dict[str, str]:
        value = {
            REVIEW_FINDING_FIELDS["file_path"]: "src/a.py",
            REVIEW_FINDING_FIELDS["fragment"]: "+b",
            REVIEW_FINDING_FIELDS["comment"]: judgement,
            # The SHARED scale, read from it. `"major"` is not on it, and the
            # reader drops such an item as a typo rather than coercing it to a
            # default — so a fixture inventing a severity produces a run that
            # reports a clean review, which is what this file exists to catch.
            REVIEW_FINDING_FIELDS["severity"]: Severity.HIGH.value,
        }
        missing = set(REVIEW_REQUIRED_FIELDS) - set(value)
        assert not missing, (
            f"the reply contract requires {sorted(missing)} and this fixture "
            f"does not supply it — a dropped finding would look like a clean run"
        )
        return value

    async def judge(
        groups: Sequence[ReviewGroupInput],
        *,
        address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        findings = [_item()] if judgement else []
        return [
            GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: findings}))
            for _ in groups
        ]
    return judge


def _servicer(
    *, writer: _Writer | None = None, judge: object | None = None,
    with_runner: bool = True, reader: _Reader | None = None,
) -> ReviewServicer:
    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=_Rules(),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=writer or _Writer(),  # type: ignore[arg-type]
            judge=judge or _finding_judge(),  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    return ReviewServicer(
        project_settings=NoChoice(),
        reader=reader or _Reader(),  # type: ignore[arg-type]
        make_runner=make_runner if with_runner else None,
    )


def _request(**overrides: object) -> RunReviewRequest:
    base: dict[str, object] = {
        "project_id": "pid", "repo_id": "repo", "branch": "feat/x", "base_sha": "caller-base",
        "files": [ReviewDiffFile(operation="modified", path="src/a.py")],
        "hunks": [ReviewDiffHunk(
            file_path="src/a.py", new_start=1, lines=[" a", "+b"],
        )],
    }
    base.update(overrides)
    return RunReviewRequest(**base)  # type: ignore[arg-type]


# --- the run happens, and its answer crosses ---------------------------------


@pytest.mark.asyncio
async def test_a_run_is_started_and_its_coverage_reaches_the_caller() -> None:
    """The road this file exists to open, end to end through the real domain."""
    servicer = _servicer()

    response = await completed(servicer, await servicer.run_review(_request()))

    assert response.coverage is not None
    assert (response.coverage.selected, response.coverage.checked) == (1, 1)
    assert response.coverage.verdict == "covered"
    assert response.stored is True


@pytest.mark.asyncio
async def test_a_finding_the_model_made_arrives_placed() -> None:
    """The model's judgement is what a caller asked for; a run that produced it
    and dropped it on the wire would report a clean review."""
    servicer = _servicer(judge=_finding_judge("this line is wrong"))

    response = await completed(servicer, await servicer.run_review(_request()))

    assert len(response.findings) == 1, (
        "the model produced a finding and the response reports a clean review"
    )
    finding = response.findings[0]
    assert finding.judgement == "this line is wrong"
    # Line 2, not 1: the hunk starts at 1 with a CONTEXT line, so the added
    # line the model quoted is the second. Asserted as a number rather than a
    # formula because the arithmetic is what is under test — a placer that
    # ignored context lines would answer 1 here and look right everywhere else.
    assert [(p.file_path, p.line) for p in finding.places] == [("src/a.py", 2)]


# --- the discriminating input: judged everything, wrote nothing ---------------


@pytest.mark.asyncio
async def test_a_complete_run_that_failed_to_store_says_both() -> None:
    """Coverage full, `stored` false — and the two must not be folded.

    A response that reported storage from coverage passes every other test in
    this file, because there the two agree. Only a write that lands FEWER rows
    than it was given separates them, and the fact a reader needs is that this
    line must not be presented as reviewed even though the review happened.
    """
    servicer = _servicer(writer=_Writer(StoreOutcome(requested=3, written=1)))

    # `completed` asserts the run reached COMPLETED, which is the half of the
    # old `unavailable_reason == ""` assertion that survived the move: a failed
    # write is not a failed review, and the state is now where that is said.
    response = await completed(servicer, await servicer.run_review(_request()))

    assert response.coverage is not None
    assert response.coverage.selected == 1
    assert response.coverage.verdict == "covered"
    assert response.stored is False, (
        "the ledger did not land, yet the response says the next run will find it"
    )


# --- nothing the producer sets may be dropped on this hop --------------------


def test_every_field_the_run_produces_has_a_home_on_the_wire() -> None:
    """Derived from the PRODUCER, never from a list of expected keys.

    A test enumerating the fields is written by whoever forgot one, so it forgets
    the same one. This walks `RunReport` and `RunOutcome` — the two dataclasses
    `_run_to_proto` reads — and requires a decision for each: a wire field that
    carries it, or a written reason it must not cross. Adding a field to either
    then fails the build until somebody chooses.

    This hop has eaten four fields in this repository already.
    """
    carried = {
        "coverage": "coverage",
        "findings": "findings",
        "grouping": "grouping",
        "placement": "placement",
        "stored": "stored",
        "degraded": "degraded",
        # Whether the findings were checked a second time. It crosses because a
        # PUBLISHER acts on it: only a run whose pass was PERFORMED may go into
        # somebody else's merge request without a person confirming each comment,
        # and "skipped" and "performed, nothing removed" are the same empty
        # removal list without this field.
        "second_pass": "second_pass",
        # Why the findings have no places. It crosses because it is the only
        # thing that tells a reader "the model DID find something here" apart
        # from "the model found nothing" — both arrive as an empty placement.
        # `RunReview` never sets it (its caller supplied the hunks, so there is
        # nothing to read back); `ReviewBranch`, which returns this same message,
        # is the road that can.
        "hunks_unreadable": "hunks_unreadable",
    }
    # `nodes` is the ledger the run WROTE, not a fact about the run: it is the
    # input to the store, and `stored` is what a caller can act on. Sending it
    # would ship the overlay's internal shape to every reader.
    #
    # `retirement` is the same kind of thing one step on: an instruction to the
    # writer (which superseded findings to remove), consumed by the store and
    # visible to a reader only as the findings the stored line no longer shows.
    not_carried = {"nodes", "report", "retirement"}

    produced = {f.name for f in dataclasses.fields(RunReport)}
    produced |= {f.name for f in dataclasses.fields(RunOutcome)}
    undecided = produced - set(carried) - not_carried
    assert not undecided, (
        f"the run produces {sorted(undecided)} and nothing here says whether it "
        f"crosses; a field a schema does not name is dropped in silence"
    )

    declared = {f.name for f in dataclasses.fields(RunReviewResponse)}
    missing = set(carried.values()) - declared
    assert not missing, f"{sorted(missing)} is produced and not on the wire"


@pytest.mark.asyncio
async def test_a_degraded_run_carries_why_it_cost_what_it_cost() -> None:
    """`degraded` is about COST and must not arrive as truncation or as coverage.

    A run whose stored results could not be read does the whole line again and
    FINISHES. Stamping that as truncated would report a complete run as cut short;
    dropping it would leave an expensive run with no explanation.
    """
    class _BrokenResults:
        async def read_unit_results(
            self, *, project_id: str, repo_id: str, branch: str,
        ) -> dict[str, StoredResult]:
            raise RuntimeError("neo4j refused the read")

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=_Rules(),  # type: ignore[arg-type]
            results=_BrokenResults(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=_finding_judge(),  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    servicer = ReviewServicer(project_settings=NoChoice(), reader=_Reader(), make_runner=make_runner)  # type: ignore[arg-type]

    response = await completed(servicer, await servicer.run_review(_request()))

    assert "neo4j refused the read" in response.degraded
    assert response.coverage is not None
    assert response.coverage.verdict == "covered", (
        "the run finished; a failed reuse read makes it expensive, not partial"
    )
    assert response.coverage.rechecked_because, (
        "every unit was checked instead of reused and the reason was dropped"
    )


# --- the four values that fail toward SILENT REUSE ----------------------------


@pytest.mark.parametrize("field", ["base_sha"])
@pytest.mark.asyncio
async def test_a_value_that_would_sign_every_run_alike_is_refused(
    field: str,
) -> None:
    """Each of these decides a unit's IDENTITY, and empty makes it constant.

    A reused branch name would read the dead line's verdicts; an empty watermark
    keeps a regrouped overlay looking current (AF-66). Every one of them fails
    toward reuse — the unsafe direction — so none may be defaulted.

    The model left this list with ADR-165: no request names it any more. It is
    the project's setting, which cannot be empty — no choice is the default, and
    a stored value nobody offers is refused
    (`test_every_road_reviews_with_the_projects_choice.py`).

    Parametrised one at a time: a test that emptied all four at once would pass
    for a servicer that checks only one.
    """
    with pytest.raises(GRPCError) as caught:
        await _servicer().run_review(_request(**{field: ""}))

    assert caught.value.status == Status.INVALID_ARGUMENT
    assert field in str(caught.value.message)


@pytest.mark.asyncio
@pytest.mark.parametrize("overlay", [("", ""), ("tip", "base")], ids=["no-overlay", "overlay"])
async def test_a_supplied_diff_is_judged_standing_at_the_base_it_applies_to(
    overlay: tuple[str, str],
) -> None:
    """The reviewer's checkout is the commit the caller's diff applies to.

    Measured live 2026-09-22 on `ai_council`: a pre-commit review of the line `stable`
    — which carries no overlay — dispatched, and every group was refused by the
    orchestrator's prologue ("a checkout without resolving both ends"), because the
    address was built from the LINE's watermark and that line has none. The tool then
    reported the run.

    The line's watermark is the wrong pair for this road even where it exists: it
    names where the BRANCH was analysed, and a working tree is often behind it or
    ahead of it, so the reviewer would read code the hunks were not written against.
    The caller's base is the commit the hunks apply to, and the tool has already asked
    Council's review clone whether it can see it (`ResolveReviewBases`).
    """
    from review_service.graph_reader import LineIdentity

    addresses: list[ReviewMaterialAddress] = []
    answer = _finding_judge()

    async def judge(
        groups: Sequence[ReviewGroupInput], *, address: ReviewMaterialAddress,
        rules_project_id: str = "",
    ) -> Sequence[GroupJudgement]:
        addresses.append(address)
        return await answer(groups, address=address)  # type: ignore[operator]

    tip, base = overlay
    servicer = _servicer(judge=judge, reader=_Reader(LineIdentity(
        incarnation="1", overlay_tip_sha=tip, overlay_base_sha=base,
    )))

    await completed(servicer, await servicer.run_review(_request()))

    assert addresses, "the run never reached the reviewer"
    assert (addresses[0].base_sha, addresses[0].head_sha) == (
        "caller-base", "caller-base",
    ), f"the reviewer was stood somewhere other than the diff's own base: {addresses[0]}"
    assert addresses[0].ends_resolved


@pytest.mark.asyncio
async def test_an_overlay_scope_is_refused_by_the_run_side_too() -> None:
    """The same refusal as the read side, and it must be the SAME one.

    A caller that can compose an overlay id can address a line it was never
    granted — and on the run side that writes into somebody else's overlay rather
    than merely reading it. Two copies of this check would be two answers to one
    question, and this is the copy where the wrong answer costs more.
    """
    with pytest.raises(GRPCError) as caught:
        await _servicer().run_review(
            _request(project_id="pid::overlay/branch/repo/feat/x"))

    assert caught.value.status == Status.INVALID_ARGUMENT
    assert "overlay" in str(caught.value.message)


@pytest.mark.asyncio
async def test_both_rpcs_refuse_the_same_addresses() -> None:
    """Pinned as a PROPERTY, not as two similar assertions.

    The read and the run share one `_refuse_unaddressable`; if a later change
    gives either its own, this is the test that notices before the two drift.
    """
    servicer = _servicer()
    for project_id in ("", "pid::overlay/branch/repo/feat/x"):
        with pytest.raises(GRPCError):
            await servicer.get_review_state(GetReviewStateRequest(
                project_id=project_id, repo_id="repo", branch="feat/x"))
        with pytest.raises(GRPCError):
            await servicer.run_review(_request(project_id=project_id))


# --- a bad diff is the caller's, a broken run is ours -------------------------


@pytest.mark.asyncio
async def test_a_diff_naming_one_path_twice_is_the_caller_s_to_fix() -> None:
    """INVALID_ARGUMENT, never `unavailable_reason`.

    The denominator counts files and two files cannot be one unit. Filing that
    under "we could not review this line" would send the caller looking at our
    graph for a defect in their diff.
    """
    with pytest.raises(GRPCError) as caught:
        await _servicer().run_review(_request(files=[
            ReviewDiffFile(operation="modified", path="src/a.py"),
            ReviewDiffFile(operation="modified", path="src/a.py"),
        ]))

    assert caught.value.status == Status.INVALID_ARGUMENT
    assert "src/a.py" in str(caught.value.message)


@pytest.mark.asyncio
async def test_a_run_that_blew_up_is_a_reason_not_an_empty_review() -> None:
    """The failure that must never look like a clean review.

    An empty `findings` list is the strongest claim this service makes. Reached
    from an exception it would report a review that never happened as one that
    found nothing.

    On the dispatched road the state carries that distinction instead of an
    absent coverage: FAILED has no `result` AT ALL, so there is nothing for a
    reader to mistake for an empty review. `result is None` under FAILED is the
    stronger form of the old "coverage must be absent" — it removes the object a
    misreading would have to be about.
    """
    class _Exploding:
        async def rules_for(self, **_: object) -> dict[str, RuleSet]:
            raise RuntimeError("graph-service is unreachable")

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=_Exploding(),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=_finding_judge(),  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    servicer = ReviewServicer(
        project_settings=NoChoice(),
        reader=_Reader(), make_runner=make_runner,  # type: ignore[arg-type]
    )

    run = await ended(servicer, await servicer.run_review(_request()))

    assert run.started, "the run never began, so this is not the failure under test"
    assert run.state == ReviewRunState.FAILED
    assert run.read is not None
    assert run.read.result is None
    assert "graph-service is unreachable" in run.failure_reason


@pytest.mark.asyncio
async def test_a_service_with_no_runner_says_so_rather_than_reviewing_nothing() -> None:
    """A deployment that can read and cannot run is a configuration, not a crash —
    and it must be distinguishable from a line nobody has reviewed."""
    handle = await _servicer(with_runner=False).run_review(_request())

    assert isinstance(handle, ReviewRunHandle)
    assert handle.run_id == "", (
        "an id was handed back for a run nothing started, and polling it would "
        "answer UNKNOWN — which a caller reads as a run it lost"
    )
    assert "cannot review" in handle.unavailable_reason or (
        "without a runner" in handle.unavailable_reason)


# --- the identity is READ, and its three outcomes stay apart ------------------
#
# Until 2026-09-02 the caller supplied `incarnation`, `overlay_tip_sha` and
# `overlay_base_sha`. All three are graph facts, so a caller could only guess —
# and a guessed watermark is the dangerous half: it is STABLE across recomputes,
# so every unit looks current and reuses verdicts taken under a graph state
# nobody can name. Refusing on every call would at least be visible.


@pytest.mark.asyncio
async def test_the_run_reads_the_line_identity_rather_than_being_told() -> None:
    """The discriminating check: the values the RUN uses come from the READER.

    A servicer that kept reading them off the request passes every other test
    here, because the fixtures would simply supply the same strings.
    """
    from review_service.graph_reader import LineIdentity

    reader = _Reader(LineIdentity(
        incarnation="7", overlay_tip_sha="tip-from-graph",
        overlay_base_sha="base-from-graph",
    ))
    seen: dict[str, Any] = {}

    class _Recording:
        async def run(self, **kwargs: Any) -> Any:  # noqa: ANN401
            seen.update(kwargs)
            from review_service.domain.reconcile import Ledger
            from review_service.domain.run import RunReport
            from review_service.graph_writer import StoreOutcome
            from review_service.runner import RunOutcome

            return RunOutcome(
                report=RunReport(coverage=Ledger(()).finalise(reach=None)),
                stored=StoreOutcome(requested=0, written=0),
            )

    servicer = ReviewServicer(
        project_settings=NoChoice(),
        reader=reader,  # type: ignore[arg-type]
        make_runner=lambda *, settings: _Recording(),  # type: ignore[arg-type,return-value]
    )
    await ended(servicer, await servicer.run_review(_request()))

    assert reader.identity_calls == [
        {"project_id": "pid", "repo_id": "repo", "branch": "feat/x"},
    ], "the identity was not read for the line under review"
    assert seen["incarnation"] == "7"
    assert seen["overlay"].tip_sha == "tip-from-graph"
    assert seen["overlay"].base_sha == "base-from-graph"


@pytest.mark.asyncio
async def test_a_branch_the_graph_never_saw_is_not_reviewed() -> None:
    """The caller's to fix, and the message says how.

    Not a refusal about their diff: the line simply has no incarnation and no
    watermark yet, so any verdict stored against it would be addressed to a line
    that does not exist.
    """
    from review_service.graph_reader import LineIdentity

    reader = _Reader(LineIdentity(unknown_reason="knows no branch 'feat/x'"))
    servicer = _servicer(reader=reader)

    handle = await servicer.run_review(_request())

    assert handle.run_id == "", (
        "a line that was never placed got a run id — a caller would poll it and "
        "read UNKNOWN, which says nothing about the branch"
    )
    assert "knows no branch" in handle.unavailable_reason


@pytest.mark.asyncio
async def test_an_unreadable_graph_is_not_an_unknown_branch() -> None:
    """The two causes must not share a sentence.

    'We have never seen this branch' sends the developer to push it; 'we could
    not ask' sends an operator to the graph. One message for both sends half the
    readers to the wrong system — and the wrong half wastes the developer's time
    on infrastructure that is not theirs.
    """
    from review_service.graph_reader import LineIdentity

    reader = _Reader(LineIdentity(unreadable_reason="neo4j refused the read"))

    response = await _servicer(reader=reader).run_review(_request())

    assert "neo4j refused the read" in response.unavailable_reason
    assert "push" not in response.unavailable_reason.lower(), (
        "an unreadable graph tells the developer to push their branch"
    )


@pytest.mark.asyncio
async def test_an_unplaced_line_costs_no_model_time() -> None:
    """The refusal happens BEFORE the runner is built.

    A run dispatched and then discarded would spend model time on a line whose
    verdict cannot be stored anywhere — the most expensive way to answer nothing.
    """
    from review_service.graph_reader import LineIdentity

    built: list[str] = []

    def make_runner(*, settings: ReviewSettings) -> Any:  # noqa: ANN401
        built.append(settings.model)
        raise AssertionError("a runner was built for a line the graph cannot place")

    servicer = ReviewServicer(
        project_settings=NoChoice(),
        reader=_Reader(LineIdentity(unknown_reason="no such branch")),  # type: ignore[arg-type]
        make_runner=make_runner,
    )
    response = await servicer.run_review(_request())

    assert built == []
    assert response.unavailable_reason


def test_an_empty_watermark_is_a_state_not_a_failure() -> None:
    """A branch whose overlay has never been computed is PLACED.

    Reading an empty watermark as failure would refuse a line that is merely new,
    and this project's own reading rule says an absent value is a value.
    """
    from review_service.graph_reader import LineIdentity

    fresh = LineIdentity(incarnation="1", overlay_tip_sha="", overlay_base_sha="")

    assert fresh.known is True
    assert LineIdentity(unknown_reason="x").known is False
    assert LineIdentity(unreadable_reason="y").known is False
