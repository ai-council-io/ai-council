"""A review that could not start says WHY as a value, not only as a sentence.

Until 2026-09-23 a refusal was `unavailable_reason` alone — prose. Two readers need
more than prose and had nothing else:

* the MR sweep has to file "this branch has not been analysed yet" apart from a real
  refusal: the first clears by itself once the branch is analysed, the second needs
  a person, and folded together a branch nobody analysed reads as a broken one;
* the Review page has to offer "analyse it now" exactly for the first.

Either could only substring-match the sentence. `ReviewRunHandle.not_started` is the
value, one per party that repairs the cause, and every producer of a refusal sets it.

And a branch nobody has analysed is no longer only refused: its analysis is ORDERED
(`DemandBranchOverlay`), so the same request succeeds once the analysis lands —
the first review of a new branch, which until now could not happen at all.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from ai_council_proto.ai_council.graph.v1 import OverlayOrderRefused
from ai_council_proto.ai_council.review.v1 import (
    ReviewDiffFile,
    ReviewDiffHunk,
    ReviewNotStarted,
    ReviewRunHandle,
    ReviewSuppliedDiffRequest,
    RunReviewRequest,
)
from ai_council_shared.workflows.review_change import ReviewChangeMeasurement
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from review_service.change_measurer import Reading
from review_service.graph_reader import LineIdentity
from review_service.overlay_demand import OverlayDemandOutcome
from review_service.servicer import ReviewServicer, _no_run

from .dispatched_run import ended
from .test_a_branch_review_measures_its_own_material import (
    _Measurer,
    _Reader,
    _request,
    _servicer,
)

_FILES = [ReviewDiffFile(operation="modified", path="src/a.py")]
_HUNKS = [ReviewDiffHunk(file_path="src/a.py", new_start=1, lines=[" a", "+b"])]
_NOT_ANALYSED = LineIdentity(incarnation="1", overlay_base_sha="", overlay_tip_sha="tip")
#: The base line WITH both ends on record — a leftover of a time another branch was
#: the base, measured on the stand 2026-09-23 (`stable`, overlay from 2026-08-27).
#: Its ends resolving must not make it reviewable.
_BASE_WITH_ENDS = LineIdentity(
    incarnation="1", overlay_base_sha="base", overlay_tip_sha="tip", is_base=True,
)
_BASE_WITHOUT_ENDS = LineIdentity(incarnation="1", is_base=True)


def _refused_by_graph(refused: OverlayOrderRefused, reason: str) -> OverlayDemandOutcome:
    return OverlayDemandOutcome(demanded=False, reason=reason, refused=refused)


class _Overlays:
    """Records every order and answers with a scripted outcome."""

    def __init__(self, outcome: OverlayDemandOutcome | None = None) -> None:
        self.outcome = outcome or OverlayDemandOutcome(demanded=True)
        self.asked: list[tuple[str, str, str]] = []

    async def demand(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> OverlayDemandOutcome:
        self.asked.append((project_id, repo_id, branch))
        return self.outcome


def _run_review(servicer: ReviewServicer) -> Awaitable[ReviewRunHandle]:
    return servicer.run_review(RunReviewRequest(
        project_id="pid", repo_id="repo", branch="feat/x",
        base_sha="caller-base", files=_FILES, hunks=_HUNKS,
    ))


def _supplied(servicer: ReviewServicer) -> Awaitable[ReviewRunHandle]:
    return servicer.review_supplied_diff(ReviewSuppliedDiffRequest(
        project_id="pid", files=_FILES, hunks=_HUNKS,
    ))


def _branch(servicer: ReviewServicer) -> Awaitable[ReviewRunHandle]:
    return servicer.review_branch(_request())


#: Every refusal the servicer can produce, with the party that repairs it. The
#: unit test below `_no_run` refuses UNSPECIFIED, so a producer that forgets the
#: value fails loudly instead of reading as "a run was started".
#:
#: Except the refusals about the project's choice of reviewer (ADR-165) —
#: SETTINGS_UNUSABLE, SETTINGS_UNREADABLE, and NOT_WIRED without a settings store —
#: which need a settings store of their own and are driven on all three roads in
#: `test_every_road_reviews_with_the_projects_choice.py`.
_REFUSALS: list[tuple[str, Callable[[], Awaitable[ReviewRunHandle]], ReviewNotStarted]] = [
    ("review_branch without a runner",
     lambda: _branch(_servicer(with_runner=False)), ReviewNotStarted.NOT_WIRED),
    ("review_branch without a measurer",
     lambda: _branch(_servicer(with_measurer=False)), ReviewNotStarted.NOT_WIRED),
    ("review_branch on a line the graph never saw",
     lambda: _branch(_servicer(reader=_Reader(LineIdentity(unknown_reason="no such branch")))),
     ReviewNotStarted.LINE_UNKNOWN),
    ("review_branch on a line the graph knows only by name",
     lambda: _branch(_servicer(
         reader=_Reader(LineIdentity(incarnation="1", in_clone=False)), overlays=_Overlays(),
     )),
     ReviewNotStarted.LINE_UNKNOWN),
    ("review_branch when the graph could not be asked",
     lambda: _branch(_servicer(reader=_Reader(LineIdentity(unreadable_reason="graph down")))),
     ReviewNotStarted.GRAPH_UNREADABLE),
    ("review_branch on a line nobody analysed",
     lambda: _branch(_servicer(reader=_Reader(_NOT_ANALYSED), overlays=_Overlays())),
     ReviewNotStarted.LINE_NOT_ANALYSED),
    ("review_branch on the base line",
     lambda: _branch(_servicer(reader=_Reader(_BASE_WITH_ENDS), overlays=_Overlays())),
     ReviewNotStarted.LINE_IS_BASE),
    ("review_branch on a line no pass analyses",
     lambda: _branch(_servicer(
         reader=_Reader(_NOT_ANALYSED),
         overlays=_Overlays(_refused_by_graph(
             OverlayOrderRefused.NOT_A_LIVE_LINE, "feat/x is merged",
         )),
     )),
     ReviewNotStarted.LINE_NOT_LIVE),
    ("run_review without a runner",
     lambda: _run_review(_servicer(with_runner=False)), ReviewNotStarted.NOT_WIRED),
    ("run_review on a line the graph never saw",
     lambda: _run_review(_servicer(reader=_Reader(LineIdentity(unknown_reason="no such branch")))),
     ReviewNotStarted.LINE_UNKNOWN),
    ("run_review when the graph could not be asked",
     lambda: _run_review(_servicer(reader=_Reader(LineIdentity(unreadable_reason="graph down")))),
     ReviewNotStarted.GRAPH_UNREADABLE),
    ("review_supplied_diff without a runner",
     lambda: _supplied(_servicer(with_runner=False)), ReviewNotStarted.NOT_WIRED),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("drive", "expected"),
    [pytest.param(drive, expected, id=name) for name, drive, expected in _REFUSALS],
)
async def test_every_refusal_names_who_repairs_it(
    drive: Callable[[], Awaitable[ReviewRunHandle]], expected: ReviewNotStarted,
) -> None:
    handle = await drive()

    assert handle.run_id == "", "a refusal must not send the caller off to poll"
    assert handle.unavailable_reason, "the person still needs the sentence"
    assert handle.not_started == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("drive", [
    pytest.param(lambda s: _branch(s), id="review_branch"),
    pytest.param(lambda s: _run_review(s), id="run_review"),
    pytest.param(lambda s: _supplied(s), id="review_supplied_diff"),
])
async def test_a_started_run_carries_no_refusal(
    drive: Callable[[ReviewServicer], Awaitable[ReviewRunHandle]],
) -> None:
    """The positive control: without it a servicer that refused everything with a
    typed reason would pass every case above."""
    servicer = _servicer()
    handle = await drive(servicer)

    assert handle.run_id, "the control did not start a run, so it controls nothing"
    assert handle.not_started == ReviewNotStarted.UNSPECIFIED
    await ended(servicer, handle)


def test_a_refusal_cannot_be_minted_without_its_value() -> None:
    """`UNSPECIFIED` is what an UNSET field reads as, so a producer that passed it
    would say "a run was started" beside an empty run id."""
    with pytest.raises(ValueError, match="not_started"):
        _no_run("some reason", ReviewNotStarted.UNSPECIFIED)


# --- the first review of a new branch: its analysis is ordered ------------------


@pytest.mark.asyncio
async def test_a_line_nobody_analysed_has_its_analysis_ordered() -> None:
    overlays = _Overlays()
    measurer = _Measurer()
    servicer = _servicer(reader=_Reader(_NOT_ANALYSED), measurer=measurer, overlays=overlays)

    handle = await servicer.review_branch(_request())

    assert overlays.asked == [("pid", "repo", "feat/x")], (
        "the refusal must ORDER the analysis that would make the review possible"
    )
    assert "has been ordered" in handle.unavailable_reason, handle.unavailable_reason
    assert measurer.asked == [], "nothing is measured for a line with no two ends"


@pytest.mark.asyncio
async def test_an_order_that_did_not_land_says_so_and_what_to_do() -> None:
    """The order is best-effort; its failure must not read as an order placed."""
    overlays = _Overlays(OverlayDemandOutcome(demanded=False, reason="graph-service unreachable"))
    servicer = _servicer(reader=_Reader(_NOT_ANALYSED), overlays=overlays)

    handle = await servicer.review_branch(_request())

    assert handle.not_started == ReviewNotStarted.LINE_NOT_ANALYSED
    assert "graph-service unreachable" in handle.unavailable_reason
    assert "has been ordered" not in handle.unavailable_reason, (
        "a sentence that says the analysis was ordered when the order failed "
        "sends the reader to wait for something that will not come"
    )
    assert "Next step" in handle.unavailable_reason


@pytest.mark.asyncio
async def test_a_line_with_both_ends_orders_nothing() -> None:
    """The control for the order above: a line that CAN be reviewed must not
    queue an analysis — the sweep takes demanded branches first, so a spurious
    order jumps a queue somebody else is waiting in."""
    overlays = _Overlays()
    servicer = _servicer(overlays=overlays)

    handle = await servicer.review_branch(_request())

    assert handle.run_id
    assert overlays.asked == []
    await ended(servicer, handle)


# --- a line no pass will analyse is refused, never promised (ADR-146) ----------
#
# The branch-overlay pass does not build every branch: the base line is what the
# base graph describes, and a merged, deleted or never-seen line is not work. An
# order for such a line lands on nothing, so "its analysis has been ordered" would
# send a person to wait for a pass that never comes — and the page's "Analyse and
# review" would run that pass, get the same refusal, and offer the button again.


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", [
    pytest.param(_BASE_WITH_ENDS, id="with-ends"),
    pytest.param(_BASE_WITHOUT_ENDS, id="without-ends"),
])
async def test_the_base_line_is_refused_and_nothing_is_ordered(identity: LineIdentity) -> None:
    overlays = _Overlays()
    measurer = _Measurer()
    servicer = _servicer(reader=_Reader(identity), measurer=measurer, overlays=overlays)

    handle = await servicer.review_branch(_request())

    assert handle.not_started == ReviewNotStarted.LINE_IS_BASE
    assert handle.run_id == ""
    assert overlays.asked == [], "no pass builds the base line's overlay; ordering one is a lie"
    assert measurer.asked == []
    assert "base" in handle.unavailable_reason
    assert "has been ordered" not in handle.unavailable_reason


@pytest.mark.asyncio
@pytest.mark.parametrize(("refused", "reason", "expected"), [
    pytest.param(OverlayOrderRefused.BASE_LINE, "feat/x is the base line of repo",
                 ReviewNotStarted.LINE_IS_BASE, id="base-line"),
    pytest.param(OverlayOrderRefused.NOT_A_LIVE_LINE, "feat/x is merged",
                 ReviewNotStarted.LINE_NOT_LIVE, id="not-a-live-line"),
    pytest.param(OverlayOrderRefused.NOT_IN_GRAPH, "the graph has no branch feat/x",
                 ReviewNotStarted.LINE_UNKNOWN, id="left-the-graph"),
    pytest.param(OverlayOrderRefused.INCOMPLETE, "an overlay order needs branch",
                 ReviewNotStarted.LINE_NOT_ANALYSED, id="incomplete-order"),
    pytest.param(OverlayOrderRefused.UNSPECIFIED, "the order did not reach graph-service: boom",
                 ReviewNotStarted.LINE_NOT_ANALYSED, id="nobody-said-no"),
])
async def test_graph_services_no_decides_the_value_and_keeps_its_words(
    refused: OverlayOrderRefused, reason: str, expected: ReviewNotStarted,
) -> None:
    """The value comes from graph-service's VALUE, never from its prose, and its
    prose still reaches the person — it is the part that says which of merged,
    deleted or never-pushed this line is."""
    overlays = _Overlays(_refused_by_graph(refused, reason))
    servicer = _servicer(reader=_Reader(_NOT_ANALYSED), overlays=overlays)

    handle = await servicer.review_branch(_request())

    assert handle.not_started == expected
    assert reason in handle.unavailable_reason
    assert "has been ordered" not in handle.unavailable_reason


@pytest.mark.asyncio
async def test_only_a_line_nobody_can_analyse_loses_the_advice_to_analyse_it() -> None:
    """The control for the two above. A refusal that is NOT graph-service saying
    no — the order simply did not arrive — keeps the one step that may still work."""
    lost = _Overlays(_refused_by_graph(OverlayOrderRefused.UNSPECIFIED, "boom"))
    merged = _Overlays(_refused_by_graph(OverlayOrderRefused.NOT_A_LIVE_LINE, "feat/x is merged"))

    after_loss = await _servicer(reader=_Reader(_NOT_ANALYSED), overlays=lost).review_branch(_request())
    after_no = await _servicer(reader=_Reader(_NOT_ANALYSED), overlays=merged).review_branch(_request())

    assert "sync the branches" in after_loss.unavailable_reason
    assert "sync the branches" not in after_no.unavailable_reason


# --- the head the caller named ----------------------------------------------------
#
# The MR sweep records a merge request's head as reviewed after a dispatch. The
# branch road reviews the line at the commit Council ANALYSED last (`overlay_sha`),
# and the branch pass that moves it runs on its own schedule. So a push the pass has
# not read yet used to be reviewed at the commit before it and recorded at the new
# one — and a recorded head is never retried. The caller now names the head it
# means, and only the doer can compare it with what was analysed.

_ANALYSED = "a" * 40
_PUSHED = "b" * 40
_ANALYSED_UP_TO = LineIdentity(
    incarnation="1", overlay_base_sha="base", overlay_tip_sha=_ANALYSED,
)


@pytest.mark.asyncio
async def test_a_line_analysed_short_of_the_named_head_is_ordered_not_reviewed() -> None:
    """Reviewing now would judge `_ANALYSED` and let the sweep record `_PUSHED`.

    So nothing is measured or dispatched, the line's analysis is ordered — the pass
    rebuilds an overlay whose branch moved once it reads the new ref, and the order
    puts it first — and the value is the one the sweep files as "awaiting analysis".
    """
    overlays = _Overlays()
    measurer = _Measurer()
    servicer = _servicer(
        reader=_Reader(_ANALYSED_UP_TO), measurer=measurer, overlays=overlays,
    )

    handle = await servicer.review_branch(_request(head_sha=_PUSHED))

    assert handle.run_id == ""
    assert handle.not_started == ReviewNotStarted.LINE_NOT_ANALYSED
    assert measurer.asked == [], "nothing is measured at a commit nobody asked about"
    assert overlays.asked == [("pid", "repo", "feat/x")]
    reason = handle.unavailable_reason
    assert _ANALYSED[:12] in reason and _PUSHED[:12] in reason, reason
    assert "has been ordered" in reason
    assert "no overlay" not in reason, (
        "this line HAS an overlay — it is behind the head, and a sentence saying it "
        "was never analysed sends the reader looking for the wrong thing"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("head", [
    pytest.param(_ANALYSED, id="the-head-it-was-analysed-at"),
    pytest.param("", id="no-head-named-the-pages-road"),
])
async def test_a_line_analysed_at_the_named_head_is_reviewed_there(head: str) -> None:
    """The control: the same line asked about the commit it was analysed at — and a
    caller that names no head, which is the page asking for the latest analysed
    state. A version refusing every named head would pass the test above alone."""
    overlays = _Overlays()
    measurer = _Measurer()
    servicer = _servicer(
        reader=_Reader(_ANALYSED_UP_TO), measurer=measurer, overlays=overlays,
    )

    await ended(servicer, await servicer.review_branch(_request(head_sha=head)))

    assert [address.head_sha for address in measurer.asked] == [_ANALYSED]
    assert overlays.asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "expected", "words"), [
    pytest.param(
        _refused_by_graph(OverlayOrderRefused.NOT_A_LIVE_LINE, "feat/x is merged"),
        ReviewNotStarted.LINE_NOT_LIVE, "feat/x is merged", id="no-pass-analyses-it",
    ),
    pytest.param(
        _refused_by_graph(OverlayOrderRefused.UNSPECIFIED, "boom"),
        ReviewNotStarted.LINE_NOT_ANALYSED, "sync the branches", id="the-order-was-lost",
    ),
])
async def test_a_line_behind_its_head_comes_back_as_its_order_came_to(
    outcome: OverlayDemandOutcome, expected: ReviewNotStarted, words: str,
) -> None:
    """The order's fate decides the value here as it does for a line never analysed:
    one path, so the two refusals cannot drift apart."""
    servicer = _servicer(reader=_Reader(_ANALYSED_UP_TO), overlays=_Overlays(outcome))

    handle = await servicer.review_branch(_request(head_sha=_PUSHED))

    assert handle.run_id == ""
    assert handle.not_started == expected
    assert words in handle.unavailable_reason
    assert _PUSHED[:12] in handle.unavailable_reason


class _HeldMeasurer(_Measurer):
    """Holds a run inside its measurement until released, so a second request lands
    while the first is still going — the moment a shared run id is for."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()

    async def files(
        self, address: ReviewMaterialAddress, *, from_fork: bool = False,
    ) -> Reading[ReviewChangeMeasurement]:
        self.asked.append(address)
        await self.release.wait()
        return Reading(self.measurement, self.outcome)


@pytest.mark.asyncio
async def test_the_page_and_the_sweep_asking_for_one_line_share_one_run() -> None:
    """The head is a precondition, not part of what is reviewed.

    Once it holds, the head the sweep names IS the commit the page's request reviews,
    so the two are one run: the second re-attaches to the first. Measured 2026-09-23
    before this held: the run id digested the whole request, the page (no head) and
    the sweep (a head) got two ids, two runs started over one line within a second,
    and the second found its group already in flight — "this exact review is already
    running" landed in the line's stored state beside a clean result.
    """
    measurer = _HeldMeasurer()
    servicer = _servicer(
        reader=_Reader(_ANALYSED_UP_TO), measurer=measurer, overlays=_Overlays(),
    )

    page = await servicer.review_branch(_request())
    sweep = await servicer.review_branch(_request(head_sha=_ANALYSED))
    measurer.release.set()
    await ended(servicer, page)

    assert page.run_id and sweep.run_id == page.run_id
    assert len(measurer.asked) == 1, "one line, one reviewer, one run"
