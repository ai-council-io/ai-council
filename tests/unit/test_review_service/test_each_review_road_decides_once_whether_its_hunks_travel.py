"""Which road sends its evidence, and which reads it back — asked of the RPCs.

## What this file does NOT do

It says nothing about whether a review WORKS, nothing about the ceiling either
choice hits, and nothing about what the model is then shown. It drives every
RPC this service answers and records one thing per road: what reached
`domain.run.run_review`.

The neighbours that own the rest:

    the wall each choice produces  test_a_change_larger_than_one_message_is_reviewed_or_refused.py
    that a reader is wired at all  test_the_shipped_service_is_wired_with_every_road_it_has.py
    what the branch road measures  test_a_branch_review_measures_its_own_material.py

## Why it exists

The acceptance next door drives two arms — one whose hunks travel inside the
message that starts the workflow, one whose hunks stay behind — and RESTATES
both as literals. Restating is what lets it drift: the day a road changes which
side it is on, the acceptance keeps proving the old pairing, green, and so do
the entry points it once cited for provenance. `local_review.py` and
`api_gateway/routes/review.py` reach the domain function through this servicer
and pass none of these keywords themselves, so a change here is invisible from
both. Raised by the peer session `ai-council-4f`, which read all three sites and
named the mutation.

## Why it EXECUTES the roads instead of reading them

An AST walk over `runner.py` would count `read_hunks=` at a call site and call
that road late-reading — including a site passing `read_hunks=None`, which means
the exact opposite — and it stops seeing the call the day it moves behind a
helper. What is captured below is what production actually handed `run_review`
at runtime, so an explicitly-passed `None` reads as the absence it is, and a
road that stopped calling `run_review` at all fails by name rather than quietly.

## What it does NOT reach, measured rather than assumed

It enters through the servicer, so a caller reaching `domain.run.run_review`
some other way is outside it. Today there is no such caller — the domain
function has exactly two call sites, both in `runner.py`, and both are reached
only from the RPCs driven below:

    grep -rn 'run_review' services/ packages/ --include=*.py \
      | grep -v 'def run_review' | grep -v 'run_review_group'
    -> 2026-09-09: runner.py:286 (run) and runner.py:374 (review_supplied);
       every other hit is prose, the Temporal ACTIVITY of a different name,
       or an entry point that reaches this servicer over HTTP/gRPC

A third call site added tomorrow would not fail this file — it would simply not
be measured by it. That is the blind spot, and it is stated here rather than in
a report because this is where somebody would otherwise assume coverage.

## What it found, which is why it drives RPCs rather than the runner

The first cut asked the `ReviewRunner` directly and could not answer: whether
hunks travel is decided by the SERVICER, in the `Material` it builds, and a
runner driven with a material this file wrote measures this file. Driving the
RPCs put both halves of the decision inside the subject — and immediately showed
that `RunReview` made BOTH: the caller's diff travelled in the request AND a
second read was performed, at the graph's watermark rather than at the tree the
caller's diff came from. On source I5 that diff is often work that exists only
on the developer's machine, so the re-read replaces what the model was shown
with what some other tree holds — missing is the mild half, matching is the
worse one, because a coincidence then anchors.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, cast

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    CreateMrNoteResponse,
    ForgeMrNote,
    ListMrNotesResponse,
)
from ai_council_proto.ai_council.review.v1 import (
    DismissFindingRequest,
    GetKnowledgeReviewSettingsRequest,
    GetReviewRunRequest,
    GetReviewSettingsRequest,
    GetReviewStateRequest,
    GetTicketDistillSettingsRequest,
    ListPublishedFindingsRequest,
    ListReviewActivityRequest,
    ListReviewedLinesRequest,
    MergeRequestAddress,
    PublishFindingsRequest,
    RestoreFindingRequest,
    ReviewBranchRequest,
    ReviewDiffFile,
    ReviewDiffHunk,
    ReviewRunHandle,
    ReviewServiceBase,
    ReviewSuppliedDiffRequest,
    RunReviewRequest,
    SetKnowledgeReviewSettingsRequest,
    SetReviewSettingsRequest,
    SetTicketDistillSettingsRequest,
)
from ai_council_shared.agent_job_contract import (
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
)
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.workflows.review_change import ReviewChangeMeasurement
from review_service.change_measurer import MeasurementOutcome, Reading
from review_service.domain.dismissal import Dismissal
from review_service.domain.persist import StoredResult
from review_service.domain.review_settings import ReviewSettings
from review_service.domain.run import GroupJudgement, HunkReading, RunReport
from review_service.graph_reader import LineIdentity
from review_service.graph_writer import StoreOutcome
from review_service.publication import Publisher
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice, NothingMeasured

_PATH = "src/a.py"


# --- doubles ------------------------------------------------------------------


class _Rules:
    async def rules_for(self, **kwargs: Any) -> dict[str, Any]:
        return {}


class _Results:
    async def read_unit_results(self, **kwargs: Any) -> dict[str, StoredResult]:
        return {}


class _Writer:
    async def store(self, **kwargs: Any) -> StoreOutcome:
        return StoreOutcome(requested=0, written=0)


class _Reader:
    """Answers the identity read; refuses the two pure reads.

    Both read RPCs turn an exception into a named reason rather than raising, so
    refusing here still lets them run to completion — and what this file
    measures is only whether they reach a review, which a refused read cannot.
    """

    async def read(self, **kwargs: Any) -> object:
        msg = "this gate drives the read roads only to prove they start no review"
        raise AssertionError(msg)

    async def list_reviewed_lines(self, project_id: str) -> object:
        msg = "this gate drives the read roads only to prove they start no review"
        raise AssertionError(msg)

    async def read_line_identity(self, **kwargs: Any) -> LineIdentity:
        return LineIdentity(
            incarnation="7",
            overlay_tip_sha="graph-tip",
            overlay_base_sha="graph-base",
        )


class _Measurer:
    async def files(
        self, address: Any, *, from_fork: bool = False,
    ) -> Reading[ReviewChangeMeasurement]:
        return Reading(
            ReviewChangeMeasurement(
                files=[ChangedFile(
                    operation="modified", path=_PATH, blob_sha="a" * 40,
                    mode="100644",
                )],
                base_sha="measured-base",
                head_sha="measured-head",
                base_line_sha="measured-line",
            ),
            MeasurementOutcome.MEASURED,
        )


async def _judge(
    groups: Sequence[Any], *, address: Any, rules_project_id: str,
) -> Sequence[GroupJudgement]:
    """Raise one finding per group, so the late read is REACHED at all.

    The item's keys are built from the contract rather than typed. An item whose
    keys the reader does not know is dropped with a named cause and the reply
    counts as raising nothing — which is a run in which no road late-reads, for
    a reason having nothing to do with the roads. This gate reported exactly
    that zero twice before the keys came from `REVIEW_FINDING_FIELDS`.
    """
    finding = {
        REVIEW_FINDING_FIELDS["file_path"]: _PATH,
        REVIEW_FINDING_FIELDS["fragment"]: "x = 1",
        REVIEW_FINDING_FIELDS["comment"]: "something to place",
        REVIEW_FINDING_FIELDS["severity"]: "info",
    }
    return [
        GroupJudgement(reply=json.dumps({REVIEW_FINDINGS_KEY: [finding]}))
        for _ in groups
    ]


# --- the subject --------------------------------------------------------------


def _servicer(late_reads: list[Any]) -> ReviewServicer:
    """The servicer with every road wired, recording each late hunk read."""

    async def read_hunks(files: Sequence[Any], *, address: Any) -> HunkReading:
        late_reads.append(address)
        return HunkReading(hunks=())

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        return ReviewRunner(
            rules=cast(Any, _Rules()),
            results=cast(Any, _Results()),
            writer=cast(Any, _Writer()),
            judge=_judge,
            model=settings.model,
            language=settings.language,
            hunks=read_hunks,
        )

    return ReviewServicer(
        project_settings=NoChoice(),
        reader=cast(Any, _Reader()),
        make_runner=make_runner,
        measurer=cast(Any, _Measurer()),
        # The journal roads need a forge; one that holds no notes answers them.
        publisher=Publisher(cast(Any, _EmptyMergeRequest())),
        # The mark roads need a store; one that takes any mark answers them.
        dismissals=cast(Any, _AnyMark()),
        # The knowledge-reviewer roads read how each model measured; nothing was, here.
        knowledge_measurements=NothingMeasured(),
    )


class _AnyMark:
    """A mark store that takes every mark and holds none to take back (ADR-162)."""

    async def dismiss(self, **kwargs: str) -> Dismissal:
        return Dismissal(
            fingerprint=kwargs["fingerprint"], dismissed_by=kwargs["user_id"],
            dismissed_by_name=kwargs["user_name"],
        )

    async def restore(self, **_: str) -> int:
        return 0


class _EmptyMergeRequest:
    """A merge request with no notes, which takes one note when asked."""

    async def list_mr_notes(self, request: object) -> ListMrNotesResponse:
        return ListMrNotesResponse(notes=[])

    async def create_mr_note(self, request: object) -> CreateMrNoteResponse:
        return CreateMrNoteResponse(note=ForgeMrNote(provider_note_id="1"))


def _rpcs(cls: type) -> frozenset[str]:
    """Every RPC this service answers, read off the GENERATED base.

    A hand-written list here would be written by whoever added the next road and
    forgot it, and would forget the same one.

    The base rather than `ReviewServicer` itself, since 2026-09-09: the servicer
    also carries public coroutines that are not roads — `wait_for_run` is a
    shutdown/test affordance with no entry in the proto — and reading them as
    RPCs would demand a driver for something nothing can call over the wire.
    The base is exactly the set grpclib will dispatch, so a road added to the
    proto still fails here until it is driven.
    """
    return frozenset(
        name
        for name, _ in inspect.getmembers(cls, inspect.iscoroutinefunction)
        if not name.startswith("_")
    )


_MR = MergeRequestAddress(
    user_id="u", provider="gitlab", provider_repo_id="90", provider_mr_id="10",
)
_FILES = [ReviewDiffFile(operation="modified", path=_PATH)]
_HUNKS = [ReviewDiffHunk(file_path=_PATH, new_start=1, lines=["+    x = 1"])]

_DRIVERS: dict[str, Callable[[ReviewServicer], Awaitable[object]]] = {
    "get_review_state": lambda s: s.get_review_state(GetReviewStateRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
    )),
    "list_reviewed_lines": lambda s: s.list_reviewed_lines(
        ListReviewedLinesRequest(project_id="pid"),
    ),
    "review_branch": lambda s: s.review_branch(ReviewBranchRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
    )),
    "run_review": lambda s: s.run_review(RunReviewRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
        base_sha="caller-base", files=_FILES, hunks=_HUNKS,
    )),
    # An id nobody dispatched: the answer is UNKNOWN, which is the point — this
    # road is a map lookup and must start no review whatever it is asked about.
    "get_review_run": lambda s: s.get_review_run(GetReviewRunRequest(
        project_id="pid", run_id="0" * 32,
    )),
    "review_supplied_diff": lambda s: s.review_supplied_diff(
        ReviewSuppliedDiffRequest(
            project_id="pid", files=_FILES, hunks=_HUNKS,
        ),
    ),
    # The journal roads read and write a merge request's NOTES and start no
    # review — driven so that stays a recorded fact rather than an assumption.
    "list_published_findings": lambda s: s.list_published_findings(
        ListPublishedFindingsRequest(merge_request=_MR),
    ),
    "publish_findings": lambda s: s.publish_findings(PublishFindingsRequest(
        merge_request=_MR, body="the review", fingerprints=["a" * 64],
    )),
    # The mark roads write a person's "not an issue" beside a finding (ADR-162) and
    # start no review — driven so that stays a recorded fact too.
    "dismiss_finding": lambda s: s.dismiss_finding(DismissFindingRequest(
        project_id="pid", repo_id="repo", branch="feat/x", fingerprint="a" * 64,
        user_id="u", user_name="u@example.com",
    )),
    "restore_finding": lambda s: s.restore_finding(RestoreFindingRequest(
        project_id="pid", repo_id="repo", branch="feat/x", fingerprint="a" * 64,
    )),
    # The settings roads read and write the project's choice of reviewer (ADR-165)
    # and start no review — the choice applies to the NEXT run a person starts.
    "get_review_settings": lambda s: s.get_review_settings(
        GetReviewSettingsRequest(project_id="pid"),
    ),
    "set_review_settings": lambda s: s.set_review_settings(SetReviewSettingsRequest(
        project_id="pid", model="claude-sonnet-5", language="ru",
    )),
    # The activity road reads which lines have a run going or a person's request open
    # (ADR-184) and starts no review — the page's marks must never pay for one.
    "list_review_activity": lambda s: s.list_review_activity(
        ListReviewActivityRequest(project_id="pid"),
    ),
    # The knowledge-reviewer roads read and write which model reviews the project's KNOWLEDGE
    # (R-KR-38) and start no code review: the choice applies to the next knowledge review run.
    "get_knowledge_review_settings": lambda s: s.get_knowledge_review_settings(
        GetKnowledgeReviewSettingsRequest(project_id="pid"),
    ),
    "set_knowledge_review_settings": lambda s: s.set_knowledge_review_settings(
        SetKnowledgeReviewSettingsRequest(project_id="pid", model="claude-sonnet-5"),
    ),
    # The ticket-distillation roads read and write how the project's TICKETS are distilled
    # (KC-2.18) and start no code review: the choice applies to the next ticket sweep.
    "get_ticket_distill_settings": lambda s: s.get_ticket_distill_settings(
        GetTicketDistillSettingsRequest(project_id="pid"),
    ),
    "set_ticket_distill_settings": lambda s: s.set_ticket_distill_settings(
        SetTicketDistillSettingsRequest(project_id="pid", model="claude-sonnet-5"),
    ),
}


#: The roads that leave their evidence behind and read it back late.
#:
#: Which roads EXIST is derived — `_rpcs` against `_DRIVERS` — so one added
#: tomorrow cannot slip past. Which SIDE a road is on follows from nothing but
#: the servicer's own choice of material, so it is stated here, and the
#: assertion below is an equality in both directions: a new road that late-reads
#: fails until somebody names it, and a named road that stops reading fails too.
_ROADS_THAT_READ_LATE = frozenset({"review_branch"})

#: The roads whose material is the line's WHOLE change, so a stored verdict of a file
#: outside it belongs to a file the line no longer changes (ADR-171). The same road as
#: above, for the same reason — this service measured the change itself — and stated
#: separately because the two answers could drift: a road that measured a SLICE would
#: read late and must still not claim the whole.
_ROADS_THAT_KNOW_THE_WHOLE_CHANGE = frozenset({"review_branch"})


@dataclass(frozen=True)
class _Road:
    """What one RPC did with the evidence it was reviewing."""

    started_a_review: bool
    sends_hunks: bool
    reads_late: bool
    whole_change: bool = False

    def __str__(self) -> str:
        if not self.started_a_review:
            return "starts no review"
        travel = "sends its hunks" if self.sends_hunks else "sends no hunks"
        late = "reads them back late" if self.reads_late else "performs no late read"
        return f"{travel} and {late}"


async def _drive(rpc: str) -> _Road:
    """Run one RPC for real and report what reached `run_review`."""
    captured: dict[str, Any] = {}
    late_reads: list[Any] = []

    import review_service.runner as runner_module

    real_run_review = runner_module.run_review

    async def watched(*args: object, **kwargs: object) -> RunReport:
        assert not args, (
            f"{rpc} calls run_review positionally, and this gate reads keywords: "
            f"it cannot say which argument was which, so it refuses rather than "
            f"guessing"
        )
        captured.update(kwargs)
        return await real_run_review(**kwargs)  # type: ignore[arg-type]

    servicer = _servicer(late_reads)
    monkey = pytest.MonkeyPatch()
    try:
        monkey.setattr(runner_module, "run_review", watched)
        answer = await _DRIVERS[rpc](servicer)
        # The two roads that pay a model DISPATCH: they answer with a handle and
        # the review happens afterwards. Reading `captured` at the handle would
        # find it empty and report "starts no review" for exactly the roads this
        # gate exists to judge — a clean answer produced by asking too early.
        #
        # Written against the handle's SHAPE rather than against the two road
        # names, so a third dispatching road is waited for without anybody
        # remembering to add it here.
        if isinstance(answer, ReviewRunHandle) and answer.run_id:
            await servicer.wait_for_run(answer.run_id)
    finally:
        monkey.undo()

    if not captured:
        return _Road(started_a_review=False, sends_hunks=False, reads_late=False)
    return _Road(
        started_a_review=True,
        sends_hunks=bool(captured.get("hunks")),
        # Measured by whether the reader RAN, not by whether one was passed: a
        # reader is a callable and every callable is truthy, so "was one given"
        # cannot tell a live late read from an argument nobody uses.
        reads_late=bool(late_reads),
        # `is True`, not truthiness: the argument has no default, and anything but the
        # boolean the road decided is a road that did not decide.
        whole_change=captured.get("whole_change") is True,
    )


# --- the assertions -----------------------------------------------------------


def test_every_rpc_this_service_answers_is_driven_here() -> None:
    assert _rpcs(ReviewServiceBase) == frozenset(_DRIVERS), (
        f"ReviewServicer answers {sorted(_rpcs(ReviewServiceBase))} and this gate "
        f"drives {sorted(_DRIVERS)}. An RPC nobody drove here has made no "
        f"recorded decision about whether its evidence travels or is read back, "
        f"and the acceptance next door assumes every road has made one"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", sorted(_DRIVERS))
async def test_a_road_either_sends_its_evidence_or_reads_it_back_never_both(
    rpc: str,
) -> None:
    """Both is judging one tree and placing against another."""
    road = await _drive(rpc)
    if not road.started_a_review:
        return
    assert road.sends_hunks != road.reads_late, (
        f"the {rpc} road {road}. Both means the model is shown the material that "
        f"travelled and the findings are placed against material fetched from "
        f"somewhere else — a quote that misses is the mild half, one that matches "
        f"is worse, because it anchors to a line the reviewer never read. Neither "
        f"means the model is asked to quote a diff it was never given"
    )


@pytest.mark.asyncio
async def test_the_late_read_happens_only_where_this_service_measured_the_tree(
    ) -> None:
    """WHICH road reads back — the one thing the XOR above cannot see.

    The branch road measures its own two ends and reads at those. A road handed
    its material has no such address: `RunReview` would read at the graph's
    overlay watermark, which is where the LINE is, not where the caller's diff
    came from.

    The XOR is a property of each road ALONE and carries no memory of which road
    it was, so a road that swaps sides entirely satisfies it. Let `RunReview`
    stop sending the caller's hunks and start reading at that watermark:
    `sends != reads` still holds, while source I5's diff — work that often
    exists on no Council checkout — is dropped and replaced by whatever the
    watermark holds. That is the original defect wearing the healthy shape, and
    the same swap on the branch road passes just as quietly.

    An earlier cut asserted `reads_late -> not sends_hunks`, which the XOR
    implies and which therefore could not go red while the XOR was green: a
    restatement counted as a second detector, and three rows of the mutation
    table read `2 failed` for one defect. Raised by the peer session
    `ai-council-4f`, reading the two assertions side by side.
    """
    roads = {rpc: await _drive(rpc) for rpc in sorted(_DRIVERS)}
    late = frozenset(
        rpc
        for rpc, road in roads.items()
        if road.started_a_review and road.reads_late
    )
    assert late == _ROADS_THAT_READ_LATE, (
        f"{sorted(late) or 'no road'} reads its hunks back late, and this "
        f"service measured the tree on {sorted(_ROADS_THAT_READ_LATE)} and "
        f"nowhere else. A road reading at an address it did not resolve reads at "
        f"the LINE's watermark — where the branch stands, not where its material "
        f"came from"
    )


@pytest.mark.asyncio
async def test_only_the_road_that_measured_the_line_claims_its_whole_change() -> None:
    """A claim of the WHOLE change is what licenses retiring the verdicts outside it.

    `RunReview` (I5) judges the caller's diff — often two files of a line of thirty. Were it
    to claim the whole change, a pre-commit review would retire the stored verdicts and
    findings of the other twenty-eight files, which the line still changes (ADR-171).
    """
    roads = {rpc: await _drive(rpc) for rpc in sorted(_DRIVERS)}
    claiming = frozenset(rpc for rpc, road in roads.items() if road.whole_change)

    assert claiming == _ROADS_THAT_KNOW_THE_WHOLE_CHANGE, (
        f"{sorted(claiming) or 'no road'} hands run_review the line's whole change, and "
        f"this service measured the whole change on "
        f"{sorted(_ROADS_THAT_KNOW_THE_WHOLE_CHANGE)} and nowhere else"
    )


@pytest.mark.asyncio
async def test_both_shapes_the_acceptance_drives_are_roads_something_takes(
    ) -> None:
    """The provenance sentence of the acceptance, made executable.

    `test_a_change_larger_than_one_message_is_reviewed_or_refused.py` convicts
    one shape and clears the other. That is an acceptance only while each shape
    is a road something actually takes: an arm matching no road is a hypothesis,
    and the acceptance would stay green while it became one.
    """
    roads = {rpc: await _drive(rpc) for rpc in sorted(_DRIVERS)}
    reviews = {rpc: road for rpc, road in roads.items() if road.started_a_review}
    travelling = sorted(rpc for rpc, road in reviews.items() if road.sends_hunks)
    staying = sorted(rpc for rpc, road in reviews.items() if not road.sends_hunks)

    assert travelling and staying, (
        f"of the roads that start a review, {travelling or 'none'} send their "
        f"hunks inside the message and {staying or 'none'} leave them behind. The "
        f"acceptance next door drives one arm of each and calls them the two "
        f"roads of this service"
    )
