"""The transport half of the second pass, where an outage must not become a clean bill.

`read_second_pass_reply` guards what the MODEL said. This guards everything
between review-service and that reply: Temporal down, the workflow refusing a
duplicate, the host worker absent, an empty answer.

Every one of those has an obvious wrong handling that reads as careful — catch
the exception and return `SecondPassVerdict()`. That is an empty verdict with no
reason, which `apply_second_pass` reports as PERFORMED, which is the state that
lets a run be published into somebody else's merge request with no person
confirming a comment. So this file asserts, on every failure path, that a
SENTENCE comes back rather than an absence.

No Temporal server is involved: the client is the seam, and it is replaced.
"""

from __future__ import annotations

import pytest
from ai_council_shared.workflows.second_pass import SecondPassOutcome
from review_service.domain.anchoring import Hunk
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.second_pass import PassOutcome, apply_second_pass
from review_service.second_pass_judge import TemporalSecondPassJudge
from temporalio.exceptions import WorkflowAlreadyStartedError

HUNKS = [
    Hunk(file_path="a.py", new_start=10,
         lines=(" def send(payload):", "+    retry_count = 3")),
]
FINDINGS = (
    ReviewFinding(rule="retries", judgement="this call never retries",
                  places=(Place(file_path="a.py", line=11),)),
)


def _judge() -> TemporalSecondPassJudge:
    return TemporalSecondPassJudge(
        host="temporal:7233", namespace="ai-council", task_queue="q",
    )


class _Client:
    """A Temporal client stand-in whose `execute_workflow` is scripted."""

    def __init__(self, *, result: object = None, raises: Exception | None = None) -> None:
        self._result = result
        self._raises = raises
        self.calls = 0

    async def execute_workflow(self, *_: object, **__: object) -> object:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        return self._result


def _with(judge: TemporalSecondPassJudge, client: _Client) -> _Client:
    judge._client = client  # type: ignore[assignment]  # noqa: SLF001
    return client


@pytest.mark.asyncio
async def test_an_unreachable_temporal_becomes_a_reason_not_an_empty_verdict() -> None:
    """The failure whose careful-looking handling is the dangerous one."""
    judge = _judge()
    _with(judge, _Client(raises=OSError("connection refused")))

    verdict = await judge(FINDINGS, HUNKS)

    assert verdict.refuted == frozenset()
    assert "could not reach the model" in verdict.unreadable_reason
    assert "connection refused" in verdict.unreadable_reason, (
        "the cause was swallowed — a reader of this record cannot open our logs"
    )


@pytest.mark.asyncio
async def test_a_refused_duplicate_says_the_run_is_in_flight() -> None:
    """A healthy system doing exactly what was asked must not read as a fault.

    Reporting it as "could not reach the model" sends the reader to check
    Temporal and the vendor CLI for a dispatch that is at that moment working.
    """
    judge = _judge()
    _with(judge, _Client(raises=WorkflowAlreadyStartedError("dup", "SecondPassWorkflow")))

    verdict = await judge(FINDINGS, HUNKS)

    assert "already running" in verdict.unreadable_reason
    assert "could not reach" not in verdict.unreadable_reason


@pytest.mark.asyncio
async def test_a_workflow_that_reports_a_reason_passes_it_through_verbatim() -> None:
    """The host worker being absent is the named boundary of the whole feature."""
    judge = _judge()
    _with(judge, _Client(result=SecondPassOutcome(reason="no agent-job-worker took it")))

    verdict = await judge(FINDINGS, HUNKS)

    assert verdict.unreadable_reason == "no agent-job-worker took it"


@pytest.mark.asyncio
async def test_a_real_reply_reaches_a_verdict() -> None:
    """The control. Without it every assertion above passes on a judge that only fails."""
    judge = _judge()
    _with(judge, _Client(result=SecondPassOutcome(
        reply='{"refuted": [{"finding": 1, "line": "retry_count = 3"}]}',
    )))

    verdict = await judge(FINDINGS, HUNKS)

    assert verdict.unreadable_reason == ""
    assert verdict.refuted == frozenset({0})


@pytest.mark.asyncio
async def test_a_run_with_no_findings_is_a_complete_pass_and_asks_nobody() -> None:
    """Not skipped, and no model spent to be told what is already known.

    A reason here would say the pass failed on a run where nothing could fail,
    and would then require a person to confirm each of zero comments.
    """
    judge = _judge()
    client = _with(judge, _Client(result=SecondPassOutcome(reply="{}")))

    verdict = await judge((), HUNKS)

    assert client.calls == 0, "a model was asked to re-check an empty list"
    _, report = apply_second_pass((), verdict=verdict)
    assert report.outcome is PassOutcome.PERFORMED
    assert report.dropped_by_model == 0


@pytest.mark.asyncio
async def test_a_run_with_no_diff_refuses_rather_than_manufacturing_a_verdict() -> None:
    """The judge's only ground is a diff line, so with no diff there is no check.

    The empty answer would be PERFORMED — publishable unconfirmed — obtained by
    asking a question that could not have had content.
    """
    judge = _judge()
    client = _with(judge, _Client(result=SecondPassOutcome(reply="{}")))

    verdict = await judge(FINDINGS, [])

    assert client.calls == 0
    assert "no change to judge against" in verdict.unreadable_reason


@pytest.mark.asyncio
async def test_two_different_asks_do_not_share_a_dispatch_id() -> None:
    """The id keeps two questions apart; sharing one loses the second answer.

    Both halves of the ask are folded in, because the same comments over a
    different diff and different comments over the same diff are two questions —
    and Temporal refuses a duplicate id while the first is still running, so a
    collision reports the second ask as "already in flight" and never asks it.
    """
    other = (
        ReviewFinding(rule="logging", judgement="the payload is not logged",
                      places=(Place(file_path="a.py", line=11),)),
    )
    other_hunks = [
        Hunk(file_path="b.py", new_start=1, lines=("+log.info(payload)",)),
    ]

    ids: list[str] = []

    class _Recorder(_Client):
        async def execute_workflow(self, *args: object, **kwargs: object) -> object:
            ids.append(str(kwargs["id"]))
            return SecondPassOutcome(reply='{"refuted": []}')

    for findings, hunks in ((FINDINGS, HUNKS), (other, HUNKS), (FINDINGS, other_hunks)):
        judge = _judge()
        _with(judge, _Recorder())
        await judge(findings, hunks)

    assert len(set(ids)) == 3, f"two different asks collided on one id: {ids}"

    # And the same ask twice is the SAME id — a genuine retry must not pay for a
    # second model pass over a question already in flight.
    judge = _judge()
    _with(judge, _Recorder())
    await judge(FINDINGS, HUNKS)
    assert ids[-1] == ids[0]
