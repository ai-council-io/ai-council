"""`SweepClaimReviews` (ADR-195, KC-2.3): what the sweep did reaches the caller, field for field.

The fields are derived from the producer — `claim_reviews.SweepReport` — so a count the sweep learns
to report and the RPC forgets to carry fails here, not on a panel that reads zero. The pass also
draws and closes measurements of the reviewer (R-KR-20) and applies what waited (KC-2.7); each step
is stood in for here, and what the application did reaches the caller too.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    KnowledgeDeliveries,
    RaisePairReviewsRequest,
    SweepClaimReviewsRequest,
)
from ai_council_proto.ai_council.graph.v1 import (
    PairAsk as PairAskMessage,
)
from graph_service.config import settings
from graph_service.domain import (
    claim_application,
    claim_author_lines,
    claim_pairs,
    claim_review_calibration,
    claim_review_diagnostics,
    claim_review_queue,
    claim_reviews,
    ticket_links,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.domain.claim_application import ApplicationReport
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from neo4j.exceptions import DriverError

pytestmark = [pytest.mark.asyncio, pytest.mark.requirement("R-KR-04")]

REPORT = claim_reviews.SweepReport(
    enabled_at="2026-10-01T05:00:00+00:00", lines=3,
    found={claim_reviews.REASON_BORROWED: 2, claim_reviews.REASON_CODE_CHANGED: 1},
    raised=2, already=1, obsoleted=1, closed=4, paused=True, work_landed=5,
    old_base_left=6, old_base_waiting=7, old_base_skipped="the counts could not be read",
    baselined=8, baselines_retaken=9, pairs_initialised=10, pairs_reoriented=11, kind_exempt=12,
    carry_candidates=13, carry_holdouts=14, carry_paused=True, carry_answered=15, carry_agreed=16,
    borrowed_same_commit=17, lines_inactive=18, closed_line_inactive=19,
)


#: What `reopen_instrument_failures` answers: the failed requests the pass asked again (KC-2.33).
REOPENED = 3

APPLIED = ApplicationReport(states={
    "p::claim-review/1": (claim_reviews.APPLICATION_APPLIED, ""),
    "p::claim-review/2": (claim_reviews.APPLICATION_HELD, ""),
    "p::claim-review/3": (claim_reviews.APPLICATION_HELD, ""),
})


@pytest.fixture
def swept(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def sweep(repo: object, **kwargs: Any) -> claim_reviews.SweepReport:  # noqa: ANN401
        calls.append(kwargs)
        return REPORT

    async def nothing(*_: Any, **__: Any) -> list[Any]:  # noqa: ANN401
        return []

    async def apply(repo: object, **kwargs: Any) -> ApplicationReport:  # noqa: ANN401
        assert kwargs == {"project_id": "p"}, "the sweep's pass applies only its own project's verdicts"
        return APPLIED

    async def reopen(repo: object, **kwargs: Any) -> int:  # noqa: ANN401
        assert kwargs == {"project_id": "p"}, "the sweep reopens only its own project's failures"
        return REOPENED

    async def roots(_host: str, project_id: str) -> tuple[str, ...]:
        return ("ai-council",) if project_id == "p" else ()

    monkeypatch.setattr(claim_reviews, "sweep_claim_reviews", sweep)
    monkeypatch.setattr(ticket_links, "stamp_ticket_history", nothing)
    monkeypatch.setattr(repository_roots, "repo_roots", roots)
    monkeypatch.setattr(claim_review_calibration, "ensure_calibrations", nothing)
    monkeypatch.setattr(claim_review_calibration, "settle_calibrations", nothing)
    monkeypatch.setattr(claim_application, "apply_answered_reviews", apply)
    monkeypatch.setattr(claim_review_queue, "reopen_instrument_failures", reopen)
    monkeypatch.setattr(claim_review_diagnostics, "observe_review_queue", nothing)
    return calls


async def test_the_report_stood_in_sets_every_count_the_sweep_has() -> None:
    """A count left at its default reads the same carried or dropped: the gate below sees only what
    this report sets."""
    unset = [
        f.name for f in dataclasses.fields(claim_reviews.SweepReport)
        if getattr(REPORT, f.name) == getattr(claim_reviews.SweepReport(), f.name)
    ]
    assert unset == [], f"REPORT leaves {unset} at their defaults — a hop that dropped them would pass"


async def test_every_count_the_sweep_reports_reaches_the_caller(swept: list[dict[str, Any]]) -> None:
    response = await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
        SweepClaimReviewsRequest(project_id="p"),
    )

    for field in dataclasses.fields(claim_reviews.SweepReport):
        assert getattr(response, field.name) == getattr(REPORT, field.name), field.name
    assert swept == [{
        "project_id": "p", "quiet_window": claim_reviews.DEFAULT_QUIET_WINDOW,
        # A request that names no window gets the service's own, for both of them (KR-6).
        "code_quiet_window": claim_reviews.DEFAULT_CODE_QUIET_WINDOW,
        # The lines it serves are the ones the overlay refresh calls worked on — the same window (KR-16).
        "serving": claim_reviews.Serving(paused=False, active_days=settings.branch_overlay_active_days),
        "repo_roots": ("ai-council",), "reading": None,
    }], "the sweep reads a writer's paths under the project's repository directories (R-KR-55)"
    assert response.applications == {"applied": 1, "held": 2}
    assert response.instrument_failures_reopened == REOPENED, "the requests the pass asked again are not said"


async def test_the_sweep_observes_stock_even_while_paused(
    swept: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []

    async def observe(_repo: object, *, project_id: str) -> bool:
        seen.append(project_id)
        return True

    monkeypatch.setattr(claim_review_diagnostics, "observe_review_queue", observe)
    await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
        SweepClaimReviewsRequest(project_id="p", paused=True),
    )
    assert swept[0]["serving"].paused
    assert seen == ["p"]


async def test_a_missing_daily_observation_preserves_the_sweep_report(
    swept: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async def unavailable(_repo: object, *, project_id: str) -> bool:
        raise DriverError(f"database unavailable for {project_id}")

    monkeypatch.setattr(claim_review_diagnostics, "observe_review_queue", unavailable)
    response = await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
        SweepClaimReviewsRequest(project_id="p"),
    )
    assert swept
    assert response.instrument_failures_reopened == REOPENED
    assert any(record.exc_info and "observe knowledge-review stock" in record.message for record in caplog.records)


async def test_the_author_line_step_runs_over_the_sweep_s_report(
    swept: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HK-D25: a held entry the default line did not release is asked on its author's lines — the step runs after the
    sweep, on the sweep's own report and reading, so what it raised reaches the caller with the sweep's counts."""
    del swept
    steps: list[dict[str, Any]] = []

    async def step(repo: object, **kwargs: Any) -> None:  # noqa: ANN401
        steps.append(kwargs)
        kwargs["report"].count(["seen-by-the-caller"])

    monkeypatch.setattr(claim_author_lines, "raise_on_author_lines", step)
    reading = KnowledgeDeliveries(by_identifier={"p::knowledge/note/h1": 9}, window_days=14)
    response = await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
        SweepClaimReviewsRequest(project_id="p", deliveries=reading),
    )
    try:
        [kwargs] = steps
        assert kwargs["report"] is REPORT
        assert kwargs["reading"] == claim_reviews.Reading({"p::knowledge/note/h1": 9}, 14)
        assert kwargs["project_id"] == "p"
        assert kwargs["quiet_window"] == claim_reviews.DEFAULT_QUIET_WINDOW
        assert response.found.get("seen-by-the-caller") == 1, "what the step raised does not reach the caller"
    finally:
        REPORT.found.pop("seen-by-the-caller", None)


@pytest.mark.requirement("R-KR-20")
async def test_every_count_a_drawn_set_reports_reaches_the_caller(
    swept: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A set the pass drew says what it holds, field for field from `BuildReport`: a count the wire
    drops leaves the sweep's line to name the set by what it no longer is (a set of fixtures and
    carried answers read «371 pair probes», KC-2.36)."""
    del swept
    names = [f.name for f in dataclasses.fields(claim_review_calibration.BuildReport) if f.name != "project_id"]
    values: dict[str, Any] = {
        name: (True if name == "built" else f"v-{name}" if name in {"calibration_fqn", "reason"} else 100 + i)
        for i, name in enumerate(names)
    }
    drawn = claim_review_calibration.BuildReport(project_id="p", **values)

    async def ensure(*_: Any, **__: Any) -> list[claim_review_calibration.BuildReport]:  # noqa: ANN401
        return [drawn]

    monkeypatch.setattr(claim_review_calibration, "ensure_calibrations", ensure)

    response = await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
        SweepClaimReviewsRequest(project_id="p"),
    )

    assert response.calibration is not None
    assert {name: getattr(response.calibration, name, None) for name in names} == values


@pytest.mark.requirement("R-KR-07")
async def test_the_delivery_counts_reach_the_sweep_and_their_absence_stays_absent(
    swept: list[dict[str, Any]],
) -> None:
    """The old base is queued most delivered first (KC-3.1): counts handed over reach the sweep as
    they are, and counts the orchestrator could not read reach it as None — never as "nobody read
    anything", which would queue the old base in an order nobody asked for."""
    service = GraphServiceImpl(repository=object())  # type: ignore[arg-type]
    await service.sweep_claim_reviews(SweepClaimReviewsRequest(
        project_id="p",
        deliveries=KnowledgeDeliveries(by_identifier={"p::knowledge/note/h1": 9}, window_days=14),
    ))
    await service.sweep_claim_reviews(SweepClaimReviewsRequest(
        project_id="p", deliveries=KnowledgeDeliveries(),
    ))
    await service.sweep_claim_reviews(SweepClaimReviewsRequest(project_id="p"))

    assert [call["reading"] for call in swept] == [
        claim_reviews.Reading({"p::knowledge/note/h1": 9}, 14), claim_reviews.Reading({}, 0), None,
    ], "the weights and the days they cover reach the sweep, which keeps the days for the queue's page (KR-9)"


@pytest.mark.requirement("R-KR-07")
async def test_a_pair_raise_hands_its_weights_on_and_their_absence_stays_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KR-9: a pair task is weighed like every request, by the weights the sweep read — and a raise
    whose sender could not read them weighs nothing rather than writing zeros."""
    asked: list[dict[str, Any]] = []

    async def raise_pairs(repo: object, **kwargs: Any) -> claim_pairs.PairOutcome:  # noqa: ANN401
        asked.append(kwargs)
        return claim_pairs.PairOutcome()

    monkeypatch.setattr(claim_pairs, "raise_pair_candidates", raise_pairs)
    service = GraphServiceImpl(repository=object())  # type: ignore[arg-type]

    item = PairAskMessage(entry_fqn="p::knowledge/note/e", line_fqn="p::branch/r/main", entry_hash="h")
    await service.raise_pair_reviews(RaisePairReviewsRequest(
        project_id="p", items=[item], deliveries=KnowledgeDeliveries(by_identifier={"p::knowledge/note/h1": 4}),
    ))
    await service.raise_pair_reviews(RaisePairReviewsRequest(project_id="p", items=[item]))

    assert [[ask.reading for ask in call["asks"]] for call in asked] == [
        [claim_reviews.Reading({"p::knowledge/note/h1": 4}, 0)], [None],
    ], "every ask carries the reading, or none when the sender had none"


async def test_the_caller_may_name_the_quiet_window(swept: list[dict[str, Any]]) -> None:
    await GraphServiceImpl(repository=object()).sweep_claim_reviews(  # type: ignore[arg-type]
        SweepClaimReviewsRequest(project_id="p", quiet_window_seconds=60),
    )
    assert swept[0]["quiet_window"] == timedelta(seconds=60)


@pytest.mark.parametrize(
    "request_",
    [
        SweepClaimReviewsRequest(project_id=""),
        SweepClaimReviewsRequest(project_id="p", quiet_window_seconds=-1),
        SweepClaimReviewsRequest(project_id="p", code_quiet_window_seconds=-1),
    ],
    ids=["no-project", "negative-window", "negative-code-window"],
)
async def test_a_malformed_request_is_refused(
    swept: list[dict[str, Any]], request_: SweepClaimReviewsRequest,
) -> None:
    with pytest.raises(GRPCError) as refused:
        await GraphServiceImpl(repository=object()).sweep_claim_reviews(request_)  # type: ignore[arg-type]
    assert refused.value.status == GRPCStatus.INVALID_ARGUMENT
    assert swept == []


async def test_a_pair_raise_with_a_negative_window_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same window rule as the sweep's: a negative length is refused, not read as one."""
    asked: list[dict[str, Any]] = []

    async def raise_pairs(repo: object, **kwargs: Any) -> claim_pairs.PairOutcome:  # noqa: ANN401
        asked.append(kwargs)
        return claim_pairs.PairOutcome()

    monkeypatch.setattr(claim_pairs, "raise_pair_candidates", raise_pairs)
    with pytest.raises(GRPCError) as refused:
        await GraphServiceImpl(repository=object()).raise_pair_reviews(  # type: ignore[arg-type]
            RaisePairReviewsRequest(project_id="p", quiet_window_seconds=-1),
        )
    assert (refused.value.status, refused.value.message, asked) == (
        GRPCStatus.INVALID_ARGUMENT, "quiet_window_seconds is a length of time, not -1", [],
    )
