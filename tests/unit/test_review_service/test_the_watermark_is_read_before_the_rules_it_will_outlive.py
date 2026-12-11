"""The run reads its watermark BEFORE the rules, and the order is the safety.

`RunReview` records the line's overlay watermark into every unit's fingerprint,
so the fingerprint is a claim about WHICH GRAPH STATE the verdict was taken
under. The branch sweep can move that state at any moment — it is a scheduled
Temporal workflow and nothing serialises it against a review run.

So the run and the sweep DO race, and this file exists because the race is
survivable in exactly one of its two orders:

    identity read, THEN rules      watermark recorded is OLD, rules used are NEW
                                   -> next run reads the newer watermark, the
                                      fingerprint differs, the unit is REVIEWED
                                      AGAIN. Wasteful, self-correcting, safe.

    rules, THEN identity read      watermark recorded is NEW, rules used are OLD
                                   -> next run at that same state finds a
                                      matching fingerprint and REUSES a verdict
                                      taken under rules that no longer apply.
                                      Silent, permanent, wrong.

That is the same asymmetry `FinishOverlayRecompute` is built around — prune then
watermark, never the reverse — arriving one service over.

## What held the order before this file

The statement order in `servicer.run_review`, and nothing else. The comment above
`_refuse_unaddressable` explains why the values are read from the GRAPH rather
than taken from the caller, which is a different question and was the defect
actually being fixed. Moving the identity read down beside the `runner.run` call
that consumes it is the obvious readability edit, it changes no test, and it
flips the race to the destructive direction.

## Why this asserts on CALLS, not on source text

A textual check ("`read_line_identity` appears before `rules_for` in the file")
passes on code that reads the identity into a variable at the top and re-reads
it later, and fails on a correct refactor that moves the call behind a helper.
The property is about what happens at RUN time, so the doubles record the order
they were actually asked in.
"""
from __future__ import annotations

from typing import Any

import pytest
from review_service.domain.review_settings import ReviewSettings
from review_service.rules_reader import RuleSet
from review_service.runner import ReviewRunner
from review_service.servicer import ReviewServicer

from ._project_settings import NoChoice
from .dispatched_run import ended
from .test_a_run_can_be_asked_for_and_its_answer_survives_the_wire import (
    _REVIEWER,
    _finding_judge,
    _Reader,
    _request,
    _Results,
    _Writer,
)


class _OrderedRules:
    """Records the moment it is asked, on a clock shared with the reader."""

    def __init__(self, log: list[str]) -> None:
        self._log = log

    async def rules_for(self, **_: object) -> dict[str, RuleSet]:
        self._log.append("rules")
        return {}


class _OrderedReader(_Reader):
    """The real reader double, with its identity read timestamped."""

    def __init__(self, log: list[str], identity: object = None) -> None:
        super().__init__(identity)
        self._log = log

    async def read_line_identity(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> Any:  # noqa: ANN401
        self._log.append("identity")
        return await super().read_line_identity(
            project_id=project_id, repo_id=repo_id, branch=branch,
        )


def _servicer_recording(log: list[str]) -> ReviewServicer:
    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:  # noqa: ARG001 - fixture shape
        return ReviewRunner(
            rules=_OrderedRules(log),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=_finding_judge(),  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        )

    return ReviewServicer(
        project_settings=NoChoice(),
        reader=_OrderedReader(log),  # type: ignore[arg-type]
        make_runner=make_runner,
    )


@pytest.mark.asyncio
async def test_the_watermark_is_read_before_the_rules_are_asked_for() -> None:
    """Both halves must have run, and the identity must be first."""
    log: list[str] = []
    servicer = _servicer_recording(log)

    # Driven to the END: the identity read is at the POST and the rules read is
    # inside the dispatched run, so a test that only awaited the handle would
    # see one half of the pair and read the order off a run that had not made
    # its second call yet.
    await ended(servicer, await servicer.run_review(_request()))

    assert log.count("identity") == 1 and log.count("rules") == 1, (
        f"the run did not make both reads exactly once: {log}. With one of them "
        "missing the ordering assertion below is vacuous — it would pass over a "
        "run that never asked for rules at all."
    )
    assert log == ["identity", "rules"], (
        f"the watermark was read AFTER the rules: {log}. The branch sweep can "
        "move the line between the two, so this order decides which way the "
        "race points: identity-first records a watermark OLDER than the rules "
        "used, and the next run re-reviews. Rules-first records one NEWER, and "
        "the next run REUSES a verdict taken under rules that no longer apply — "
        "silently, because a fingerprint that matches is indistinguishable from "
        "one that should."
    )


@pytest.mark.asyncio
async def test_a_run_that_cannot_place_the_line_never_asks_for_rules() -> None:
    """The control, and it is not decoration.

    A servicer that asked for rules unconditionally would satisfy the ordering
    above on the happy path while spending a graph read — and a rules fetch — on
    a line it has already decided it cannot review. It also proves the log is
    driven by the run rather than by the fixture: here it must come back SHORTER.
    """
    from review_service.graph_reader import LineIdentity

    # Built from the REAL dataclass: `known` is a derived property, not a field,
    # so an unplaceable line is one carrying a reason and no incarnation. A
    # hand-built stand-in here would have proved the ordering against my own
    # belief about the reader's output — which is what the first version of this
    # control did, and it reported a product defect that was my fixture.
    log: list[str] = []
    reader = _OrderedReader(
        log, LineIdentity(unknown_reason="this branch has never been swept"),
    )

    servicer = ReviewServicer(
        project_settings=NoChoice(),
        reader=reader,  # type: ignore[arg-type]
        make_runner=lambda *, settings: ReviewRunner(  # noqa: ARG005 - fixture shape
            rules=_OrderedRules(log),  # type: ignore[arg-type]
            results=_Results(),  # type: ignore[arg-type]
            writer=_Writer(),  # type: ignore[arg-type]
            judge=_finding_judge(),  # type: ignore[arg-type]
            model=_REVIEWER.reviewer_class,
            language=settings.language,
        ),
    )
    await servicer.run_review(_request())

    assert log == ["identity"], (
        f"an unplaceable line still reached the rules fetch: {log}. The refusal "
        "is supposed to happen before any work is spent on the line."
    )
