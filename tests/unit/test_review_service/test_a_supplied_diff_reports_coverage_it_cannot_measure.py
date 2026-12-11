"""A run over material the CALLER composed reports a coverage it cannot measure.

Source I4 — a diff handed to the product through MCP — differs from every other
source in one structural way: the list of files came from the caller, not from an
enumeration Council performed. Every other source has a denominator because the
list arrives from OUTSIDE the thing being measured (`git` on a tree Council can
read, a clone Council resolved, a hook's `numstat` Council checks the patch
against). Here the list and the measurement have one author, so coverage would be
measuring itself.

## Why `rate` must be absent even though the division succeeds

This is the trap, and it is worth stating before the assertions because the
arithmetic looks fine:

    reused + checked   both known — the run did them
    selected           known — the units the run built
    the quotient       COMPUTABLE, and semantically empty

What a reader takes from a coverage rate is *how much of the change was
reviewed*. Under a supplied list that number is `reviewed / what-the-caller-sent`,
and nothing anywhere relates the denominator to the change. The product cannot
know what the caller withheld — by construction, not by omission — so a run that
judged everything it was handed would publish `100%`.

That false maximum is the most durable one this system can produce. For every
other source a wrong denominator is refutable by the next run, which measures the
tree again. For I4 no later run can refute it: a denominator will never exist.

## The verdict, not a flag beside it

`verdict` becomes `unmeasurable` rather than staying `covered` with a caveat
alongside. A caveat is a field a renderer can drop — this repository has lost four
of them across one hop — and a dropped caveat leaves `covered` standing alone,
which is exactly the claim decision 5 forbids. Folding it into the verdict makes
the wrong value unreachable rather than merely accompanied.

What that costs is named where it is paid (`Ledger.finalise`): a supplied run that
also had failures reports `unmeasurable` and not `partial`. The failures do not
vanish — `failed` and `reasons` carry them in the same message, and the last test
here asserts it.

Design: review mechanics, block B1, decision 5 (knowledge base,
`knowledge/decision/233b44cb8bf14f8da5bcbed5a8b57107`: "Source I4 has
no denominator, and that is said plainly") and its acceptance check 3
("a run of source I4 → «coverage not measurable», not «fully covered»").
"""

from __future__ import annotations

import pytest
from review_service.domain.grouping import MAX_UNITS_PER_CALL
from review_service.domain.persist import compose_run
from review_service.domain.reconcile import SUPPLIED_LIST_HAS_NO_DENOMINATOR, Ledger
from review_service.domain.run import GroupJudgement, RunReport, run_review
from review_service.domain.unit_identity import DiffFile, OverlayWatermark

from .test_a_run_composes_its_pieces_in_the_only_order_that_works import (
    _LINE,
    _OVERLAY,
    _REVIEWER,
    _hunk,
    _Judge,
    _reply,
    _rules,
)


async def _run(*, unmeasurable: str, judge: _Judge | None = None) -> RunReport:
    """The SAME run twice over, differing only in who composed the file list.

    Both arms judge two files with rules that bind and a judge that answers, so
    the measured arm reaches `covered` with a rate of 1.0. That is what makes the
    supplied arm discriminating: a version that ignores the origin answers
    `covered` here, which is the defect these tests exist to fail on.
    """
    paths = ("a.py", "b.py")
    return await run_review(
        **_LINE,
        files=[DiffFile(operation="modified", path=p) for p in paths],
        hunks=[_hunk(p) for p in paths],
        rules=_rules(*paths),
        reviewer=_REVIEWER,
        overlay=_OVERLAY,
        stored={},
        judge=judge or _Judge(),
        allow_reuse=True,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=_OVERLAY,
        unmeasurable=unmeasurable, whole_change=False,
    )


@pytest.mark.asyncio
async def test_a_measured_run_over_this_input_is_covered_at_full_rate() -> None:
    """The positive control, and the reason every assertion below discriminates.

    Without it, a `rate` that came back `None` for an unrelated reason — an empty
    selection, a judge that never answered — would read as this mechanism
    working. The input has to be able to reach `covered` before its absence
    means anything.
    """
    report = await _run(unmeasurable="")

    assert report.coverage.verdict == "covered"
    assert report.coverage.rate == 1.0
    assert report.coverage.selected == 2
    assert report.coverage.unmeasurable_reason == ""


@pytest.mark.asyncio
async def test_a_supplied_list_is_never_reported_as_covered() -> None:
    """The acceptance criterion, on the input where a wrong version says covered.

    This arm differs from the control by ONE argument. A run that drops the origin
    on any hop — the wire, the servicer, the runner, the ledger — answers exactly
    as the control does, so this is the assertion that catches a break anywhere
    along that path rather than only in the ledger.
    """
    report = await _run(unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR)

    assert report.coverage.verdict == "unmeasurable"
    assert report.coverage.rate is None


@pytest.mark.asyncio
async def test_the_reason_travels_with_the_refusal() -> None:
    """A verdict of `unmeasurable` with no reason is a shrug.

    The reader's next question is *why can this not be measured*, and the answer
    decides what they do: a supplied list means "ask the caller what it sent", an
    empty selection means "there was nothing to review". Both end in no rate, and
    only the reason separates them.
    """
    report = await _run(unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR)

    assert report.coverage.unmeasurable_reason == SUPPLIED_LIST_HAS_NO_DENOMINATOR
    assert len(SUPPLIED_LIST_HAS_NO_DENOMINATOR.split()) >= 5, (
        "the constant is what a person reads when a review declines to state its "
        "coverage — a two-word reason is a label, not an explanation"
    )


@pytest.mark.asyncio
async def test_an_unmeasurable_run_still_counts_what_it_did() -> None:
    """Unmeasurable coverage is not absent coverage.

    The run judged real units and the counts describe it truthfully. Zeroing them
    — or omitting `coverage` altogether — would report a review that happened as
    one that did not, which is the same class of lie pointed the other way.
    """
    report = await _run(unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR)

    assert (report.coverage.selected, report.coverage.checked) == (2, 2)
    assert report.coverage.failed == 0


@pytest.mark.asyncio
async def test_findings_are_reported_exactly_as_a_measured_run_reports_them() -> None:
    """Not knowing the completeness does not make what was found untrue.

    Suppressing findings on an unmeasurable run would be the natural-looking
    over-correction, and it destroys the only thing this road produces: I4 exists
    to review a diff nobody else can see.
    """
    judge = _Judge(
        root=GroupJudgement(reply=_reply(file="a.py", quote="cursor.execute(sql)")),
    )

    report = await _run(unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR, judge=judge)

    assert len(report.findings) == 1
    assert [p.file_path for p in report.findings[0].places] == ["a.py"]


@pytest.mark.asyncio
async def test_a_failure_under_a_supplied_list_keeps_its_count_and_its_reason() -> None:
    """What folding the verdict costs, asserted where it is paid.

    `unmeasurable` outranks `partial`, so the WORD stops distinguishing a run that
    lost a group. Everything the reader acts on survives in the same message: the
    failed unit is counted and its cause is named. If this ever fails, the fold is
    no longer safe and the verdict needs a second axis.
    """
    judge = _Judge(root=GroupJudgement(reason="no agent-job-worker took this group"))

    report = await _run(unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR, judge=judge)

    assert report.coverage.verdict == "unmeasurable"
    assert report.coverage.failed == 2
    assert report.coverage.reasons, "a failed unit must carry why it failed"


@pytest.mark.asyncio
async def test_a_run_with_no_line_composes_nothing_to_store() -> None:
    """The second axis, and it is NOT the same as the first.

    Coverage being unmeasurable is about what the run may claim; having no line is
    about whether the result has an address. They coincide on this road and are
    different questions — a source that measured its own file list and still had
    no line would need this and not the other, so they are decided separately.

    The concrete failure without it is loud rather than silent: `branch_overlay_id`
    refuses half an address, so composing here raises and the whole run is lost.
    That is what this asserts, from the side a reader cares about — a run that
    finishes and leaves nothing behind.
    """
    paths = ("a.py",)
    report = await run_review(
        project_id="pid", repo_id="", branch="", incarnation="",
        files=[DiffFile(operation="modified", path=p) for p in paths],
        hunks=[_hunk(p) for p in paths],
        rules=_rules(*paths),
        reviewer=_REVIEWER,
        overlay=OverlayWatermark(tip_sha="", base_sha=""),
        stored={},
        judge=_Judge(),
        allow_reuse=False,
        units_per_call=MAX_UNITS_PER_CALL,
        tree=OverlayWatermark(tip_sha="", base_sha=""),
        unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR, whole_change=False,
    )

    assert report.nodes == ()
    assert report.coverage.selected == 1
    assert report.coverage.verdict == "unmeasurable"


def test_a_stored_run_keeps_the_reason_beside_the_verdict_it_explains() -> None:
    """The trap this closes is LATENT, and that is why it is closed here.

    `verdict` already crosses to the read path. A stored `unmeasurable` whose
    reason stayed behind would come back as a refusal to state coverage with
    nothing saying why — indistinguishable from the OTHER absence, "there was
    nothing to cover", which means the opposite.

    Unreachable today: the only producer of a reason is the supplied road, and it
    has no line to store on. The property is written and read anyway, because "the
    verdict is stored and its reason is not" is the shape a later road falls into
    silently — and it is the same class of loss this hop has already paid for four
    times over.
    """
    ledger = Ledger([])
    nodes = compose_run(
        project_id="pid", repo_id="repo", branch="feat/x", incarnation="1",
        ledger=ledger, fingerprints={}, reach=None,
        unmeasurable=SUPPLIED_LIST_HAS_NO_DENOMINATOR,
    )

    state = nodes[0]
    assert state.properties["verdict"] == "unmeasurable"
    assert state.properties["unmeasurable_reason"] == SUPPLIED_LIST_HAS_NO_DENOMINATOR


def test_an_ordinary_run_stores_no_reason_rather_than_an_empty_one() -> None:
    """The control, and it is not decoration.

    An empty property and an absent one are the pair this node type already keeps
    apart for `rules_with` — absent means the run recorded nothing, a value means
    it recorded something. Writing `""` on every measured run would make the key
    meaningless the day a reader starts branching on its presence.
    """
    nodes = compose_run(
        project_id="pid", repo_id="repo", branch="feat/x", incarnation="1",
        ledger=Ledger([]), fingerprints={}, reach=None,
    )

    assert nodes[0].properties["verdict"] == "covered"
    assert "unmeasurable_reason" not in nodes[0].properties
