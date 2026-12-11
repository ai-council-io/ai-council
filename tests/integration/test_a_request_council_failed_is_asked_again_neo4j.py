"""A knowledge-review request Council's OWN instrument failed is asked again once that code has changed.

Before 2026-10-14 a request that failed `MAX_ATTEMPTS` times was final, whatever failed it. One of the
two old-base entries left without a verdict (KC-3.1) had failed only because the gateway answered a
rule's address with a 200 and an error body — Council's defect, fixed the same day — and nothing could
ask it again: the old-base raise keeps one request per text, and a request for review (R-KR-53) only
moves a request that still waits.

Now each failure says whose it was (`failure_kind`: the instrument or the reviewer) and is written
under the review code that ran it (`failed_under`: the orchestrator's identity and the worker's). The
hourly sweep (`reopen_instrument_failures`) puts back in the queue an instrument failure whose code is
no longer the one running — no person decides it.

WHAT TURNS THESE RED: an instrument failure never asked again after the code changed; one asked again
while the same code runs (every hour, for ever); a reviewer's failure asked again; a failure recorded
before its kind was said asked again more than once; a crash that named no worker failing under no
worker, so it is "changed" on every sweep; a request of the removed road asked again; anything asked
again while the running code is unknown.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

import pytest
from graph_service.domain.claim_review_queue import (
    FAILED_BY_INSTRUMENT,
    MAX_ATTEMPTS,
    OUTCOME_FAILED,
    REOPEN_INSTRUMENT_FAILURES_CYPHER,
    ReviewOutcome,
    record_claim_review_outcomes,
    reopen_instrument_failures,
)
from graph_service.repository import Neo4jRepository

from tests.integration.test_a_review_run_takes_its_requests_once_neo4j import (
    PID,
    T0,
    _entry,
    _lease,
    _request,
    _status,
    graph,  # noqa: F401 — the fixture, reused so requests come from the sweep's own writer
)
from tests.scale_profile import FAILED_REVIEW_REQUESTS_LARGEST, HEADROOM

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

REVIEWER = "reviewer"
#: The sweep that reopens runs after the failures, on the test's clock (the lease reads `not_before`).
SWEEP = T0 + timedelta(days=10)


async def _fail_out(
    repo: Neo4jRepository, fqn: str, *, kind: str, worker: str = "w1", orchestrator: str = "o1",
    first_run: int = 1, start: datetime = T0 + timedelta(hours=1),
) -> dict[str, Any]:
    """Fail ``fqn`` until its attempts run out, each failure saying ``kind`` under the given code."""
    at = start
    for attempt in range(first_run, first_run + MAX_ATTEMPTS):
        lease = await _lease(repo, run=f"run-{attempt}", at=at)
        assert [i.request_fqn for i in lease.items] == [fqn], f"attempt {attempt} was not handed out"
        await record_claim_review_outcomes(
            repo, project_id=PID, run_id=f"run-{attempt}", now=at, orchestrator_identity=orchestrator,
            outcomes=[ReviewOutcome(
                request_fqn=fqn, kind=OUTCOME_FAILED, cause=f"crash {attempt}", failure_kind=kind,
                failed_in="worker", worker_identity=worker,
            )],
        )
        at += timedelta(days=1)
    stored = await _status(repo, fqn)
    assert stored["status"] == "failed", stored
    return stored


async def _code_changes(repo: Neo4jRepository, *, orchestrator: str = "", worker: str = "") -> None:
    """A record from code other than before — what a restarted service writes with its next outcome."""
    await record_claim_review_outcomes(
        repo, project_id=PID, run_id="heard", outcomes=[], orchestrator_identity=orchestrator,
        now=T0 + timedelta(days=30),
    )
    if worker:
        await repo.query(
            "MATCH (i:ClaimReviewInstrument {fqn: 'claim-review-queue/instrument'}) SET i.worker = $w",
            w=worker,
        )


class TestAFailureIsAskedAgainOnlyWhenTheCodeThatFailedItChanged:
    async def test_an_instrument_failure_waits_for_new_code_then_goes_back_to_the_queue(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        stored = await _fail_out(graph, fqn, kind=FAILED_BY_INSTRUMENT)
        assert (stored["failure_kind"], stored["failed_in"], stored["failed_under"]) == (
            FAILED_BY_INSTRUMENT, "worker", "o1/w1",
        )

        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 0, (
            "asked again while the same code runs — it would fail the same way, every hour"
        )

        await _code_changes(graph, orchestrator="o2")
        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 1

        stored = await _status(graph, fqn)
        assert (stored["status"], stored["attempts"], stored["reopened_from"]) == ("pending", 0, "o1/w1")
        assert "waiting_for" not in stored, "a reopened request still says it waits for a retry"
        lease = await _lease(graph, run="after", at=SWEEP + timedelta(hours=1))
        assert [i.request_fqn for i in lease.items] == [fqn], "a reopened request is not handed out"

    async def test_a_reviewer_s_failure_stays_failed_whatever_code_runs(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        await _fail_out(graph, fqn, kind=REVIEWER)

        await _code_changes(graph, orchestrator="o2", worker="w2")

        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 0
        assert (await _status(graph, fqn))["status"] == "failed"

    async def test_a_failure_whose_kind_was_never_said_is_asked_again_once(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        """Recorded before the field, or by a worker older than it: whose failure it was cannot be told
        from its words, so each is given one more attempt under the current code — once."""
        fqn = await _request(graph, await _entry(graph, "x"))
        await _fail_out(graph, fqn, kind="")

        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 1
        await _fail_out(graph, fqn, kind="", first_run=10, start=SWEEP + timedelta(hours=1))
        await _code_changes(graph, orchestrator="o9")

        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 0, "asked again a second time"
        assert (await _status(graph, fqn))["status"] == "failed"

    async def test_a_run_that_named_no_worker_fails_under_the_worker_last_heard(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        """A worker job that crashed returns no identity. Written under no worker, the failure would
        read as "the code changed" on every sweep and be asked again every hour."""
        heard = await _request(graph, await _entry(graph, "h"))
        await _fail_out(graph, heard, kind=REVIEWER, worker="w1")  # the queue now knows worker w1
        fqn = await _request(graph, await _entry(graph, "x"))

        stored = await _fail_out(graph, fqn, kind=FAILED_BY_INSTRUMENT, worker="", first_run=20)

        assert stored["failed_under"] == "o1/w1"
        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 0

    async def test_nothing_is_asked_again_while_the_running_code_is_unknown(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        fqn = await _request(graph, await _entry(graph, "x"))
        await _fail_out(graph, fqn, kind=FAILED_BY_INSTRUMENT, worker="", orchestrator="")
        await graph.query("MATCH (i:ClaimReviewInstrument) DETACH DELETE i")

        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 0

    async def test_a_request_of_the_removed_road_is_never_asked_again(
        self, graph: Neo4jRepository,  # noqa: F811
    ) -> None:
        """Before KC-2.19 a request had no task; no worker answers that form any more."""
        fqn = await _request(graph, await _entry(graph, "x"))
        await _fail_out(graph, fqn, kind="")
        await graph.query("MATCH (r:ClaimReviewRequest {fqn: $f}) REMOVE r.task", f=fqn)

        assert await reopen_instrument_failures(graph, project_id=PID, now=SWEEP) == 0


@pytest.mark.requirement("R-KR-42")
async def test_ten_times_the_largest_failed_queue_is_reopened_in_one_statement(
    graph: Neo4jRepository,  # noqa: F811
) -> None:
    """``FAILED_REVIEW_REQUESTS_LARGEST`` × ``HEADROOM`` failed requests, half Council's, half the
    reviewer's: one sweep reopens exactly Council's, in one statement, within its bound."""
    count = HEADROOM * FAILED_REVIEW_REQUESTS_LARGEST
    await graph.query(
        "UNWIND range(1, $n) AS i "
        "CREATE (:ClaimReviewRequest {fqn: $pid + '::claim-review/scale-' + toString(i), project_id: $pid, "
        "  status: 'failed', task: 'code', attempts: 3, failed_under: 'o1/w1', "
        "  failure_kind: CASE WHEN i % 2 = 0 THEN $instrument ELSE 'reviewer' END})",
        n=count, pid=PID, instrument=FAILED_BY_INSTRUMENT,
    )
    await _code_changes(graph, orchestrator="o2", worker="w1")
    asked: list[str] = []
    real_query = graph.query

    async def counting(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        asked.append(cypher)
        return await real_query(cypher, **params)

    graph.query = counting  # type: ignore[method-assign]
    started = time.monotonic()
    reopened = await reopen_instrument_failures(graph, project_id=PID, now=SWEEP)
    took = time.monotonic() - started
    graph.query = real_query  # type: ignore[method-assign]

    assert reopened == count // 2
    assert asked.count(REOPEN_INSTRUMENT_FAILURES_CYPHER) == 1, "the reopen went one request at a time"
    assert took < 10, f"{count} failed requests took {took:.1f}s to sweep"
