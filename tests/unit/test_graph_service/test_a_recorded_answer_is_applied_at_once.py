"""`RecordClaimReviewOutcomes` applies what it just recorded (KC-2.7): the code of each answered,
not-lost verdict is read while its line still stands on the commit checked, then the verdicts are
applied — in that order, for exactly those requests. A calibration run applies nothing, and an
application that fails leaves the recorded answers and the receipt as they are.

Without this, a record that stopped applying would stay green everywhere: the domain's own tests
call the applier directly, and the hourly sweep applies the verdicts later anyway — an hour late.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import ClaimReviewOutcome, RecordClaimReviewOutcomesRequest
from graph_service.domain import claim_application
from graph_service.domain import claim_review_calibration as calibration
from graph_service.domain import claim_review_queue as queue
from graph_service.servicer import GraphServiceImpl

pytestmark = pytest.mark.asyncio

LOST = "p::claim-review/lost"
REPORT = queue.RecordReport(answered=2, closed=0, retried=0, failed=1, waiting=0, lost=(LOST,))
OUTCOMES = [
    ClaimReviewOutcome(request_fqn="p::claim-review/1", kind=queue.OUTCOME_ANSWERED, answer_json="{}"),
    ClaimReviewOutcome(request_fqn="p::claim-review/2", kind=queue.OUTCOME_FAILED, cause="boom"),
    ClaimReviewOutcome(request_fqn=LOST, kind=queue.OUTCOME_ANSWERED, answer_json="{}"),
    ClaimReviewOutcome(request_fqn="p::claim-review/3", kind=queue.OUTCOME_ANSWERED, answer_json="{}"),
]


@pytest.fixture
def applied(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def record(repo: object, **kwargs: Any) -> queue.RecordReport:  # noqa: ANN401
        return REPORT

    def step(name: str) -> Any:  # noqa: ANN401
        async def _step(repo: object, **kwargs: Any) -> int:  # noqa: ANN401
            calls.append((name, kwargs))
            return 0
        return _step

    async def settle(repo: object, **kwargs: Any) -> list[str]:  # noqa: ANN401
        return []

    monkeypatch.setattr(queue, "record_claim_review_outcomes", record)
    monkeypatch.setattr(calibration, "settle_calibrations", settle)
    monkeypatch.setattr(claim_application, "capture_code_checks", step("capture"))
    monkeypatch.setattr(claim_application, "apply_answered_reviews", step("apply"))
    return calls


async def _record(*, probes: bool = False) -> object:
    return await GraphServiceImpl(repository=object()).record_claim_review_outcomes(  # type: ignore[arg-type]
        RecordClaimReviewOutcomesRequest(project_id="p", run_id="run-1", probes=probes, outcomes=OUTCOMES),
    )


async def test_the_answered_verdicts_are_read_then_applied_and_nothing_else_is(
    applied: list[tuple[str, dict[str, Any]]],
) -> None:
    await _record()

    answered = ["p::claim-review/1", "p::claim-review/3"]
    assert applied == [
        ("capture", {"project_id": "p", "request_fqns": answered}),
        ("apply", {"project_id": "p", "request_fqns": answered}),
    ]


async def test_a_calibration_run_applies_nothing(applied: list[tuple[str, dict[str, Any]]]) -> None:
    await _record(probes=True)

    assert applied == []


async def test_an_application_that_fails_leaves_the_receipt_as_recorded(
    applied: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(repo: object, **kwargs: Any) -> int:  # noqa: ANN401
        raise RuntimeError("the graph went away")

    monkeypatch.setattr(claim_application, "apply_answered_reviews", broken)

    response = await _record()

    assert [name for name, _ in applied] == ["capture"], "the capture ran before the failing apply"
    assert (response.answered, response.failed, list(response.lost)) == (2, 1, [LOST])  # type: ignore[attr-defined]
