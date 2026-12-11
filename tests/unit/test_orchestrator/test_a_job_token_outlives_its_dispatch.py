"""A token handed to a host job must stay valid for as long as the job can hold it.

Measured on prod 2026-09-15: about 290 ticket distillations failed with "MCP tools not
authenticated". The sweep minted ONE owner token per ticket source, valid 30 minutes, and
handed it to every distill batch of that source in turn. Each batch may run 20 minutes and
retry once, so any source with more than one batch outlived its token part-way through —
and the batches that ran after that had no Council tools at all.

The review groups had the ticket shape: one token for the whole run, spent wave after wave.
The paid build's document ingest holds the same property for its single dispatch, through
this file's recorder and assertion, in the paid build's tests.

## What is asserted, and where each number comes from

The gate runs the real workflow with fake activities and pairs two readings:

* the LIFETIME each token was minted with — recorded by the fake mint, because that is the
  argument the workflow chose;
* the BUDGET of the dispatch that carried it — read off the ``ActivityTaskScheduled`` event
  in the workflow's own history, i.e. what Temporal was actually told, not a constant this
  file imports.

A job can hold its token for every attempt's wait in the queue plus every attempt's run,
with the retry backoff between them. Temporal re-applies ``schedule_to_start`` to each
attempt, so the pickup wait is counted per attempt, not once.

The lifetime must cover that, and each dispatch must carry its OWN token: a token shared by
consecutive dispatches is exactly the defect, however long it lives, because the number of
batches a source brings is unbounded.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_QUEUE,
    ReviewGroupInput,
    TicketDistillResult,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from orchestrator_service.activities.ticket_distill_controls import TicketDistillControls
from orchestrator_service.activities.ticket_source_poll import (
    TicketDistillItem,
    TicketSourceToPoll,
    TicketSyncResult,
)
from orchestrator_service.config import settings
from orchestrator_service.workflows.review_groups import ReviewGroupsWorkflow
from orchestrator_service.workflows.ticket_source_poll import (
    TicketSourcePollSweepInput,
    TicketSourcePollSweepWorkflow,
)
from temporalio import activity
from temporalio.client import WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-job-token-lifetime"


@dataclass
class _Mint:
    token: str
    ttl_seconds: int | None


class _Recorder:
    """What the fakes saw: every mint with the lifetime asked for, every token a job got."""

    def __init__(self) -> None:
        self.mints: list[_Mint] = []
        self.dispatched_tokens: list[str] = []

    def mint(self, ttl_seconds: int | None) -> str:
        token = f"token-{len(self.mints) + 1}"
        self.mints.append(_Mint(token=token, ttl_seconds=ttl_seconds))
        return token

    def lifetime_of(self, token: str) -> int | None:
        return next(m.ttl_seconds for m in self.mints if m.token == token)


def _seconds(duration: Any) -> float:  # noqa: ANN401 — a protobuf Duration
    return duration.seconds + duration.nanos / 1e9


def _worst_case_hold_s(scheduled: Any) -> float:  # noqa: ANN401 — ActivityTaskScheduledEventAttributes
    """How long a job may hold its token, from what Temporal was told at dispatch.

    Every attempt may wait the full ``schedule_to_start`` for a worker (Temporal re-applies
    it per attempt) and then run the full ``start_to_close``. Between attempts the server
    waits ``initial_interval * backoff_coefficient ** n``, capped at ``maximum_interval``
    (100x the initial interval when unset). An unbounded retry policy has no worst case at
    all, and a token cannot be sized for it — that is a failure here, not a skip.
    """
    policy = scheduled.retry_policy
    attempts = policy.maximum_attempts
    assert attempts > 0, (
        f"{scheduled.activity_type.name} is dispatched with unlimited attempts, so no token "
        "lifetime can cover it"
    )
    pickup = _seconds(scheduled.schedule_to_start_timeout)
    run = _seconds(scheduled.start_to_close_timeout)
    assert pickup > 0, (
        f"{scheduled.activity_type.name} reached the host queue with no pickup bound — "
        "an absent worker would hold it (and its token) until the workflow expires"
    )
    initial = _seconds(policy.initial_interval) or 1.0
    ceiling = _seconds(policy.maximum_interval) or 100 * initial
    coefficient = policy.backoff_coefficient or 2.0
    backoff = sum(
        min(initial * coefficient ** n, ceiling) for n in range(attempts - 1)
    )
    return attempts * (pickup + run) + backoff


def _dispatches(history: WorkflowHistory, activity_type: str) -> list[Any]:
    return [
        event.activity_task_scheduled_event_attributes
        for event in history.events
        if event.HasField("activity_task_scheduled_event_attributes")
        and event.activity_task_scheduled_event_attributes.activity_type.name
        == activity_type
    ]


def _assert_every_job_holds_a_live_token(
    recorder: _Recorder,
    history: WorkflowHistory,
    activity_type: str,
    *,
    dispatch_groups: int,
) -> None:
    dispatches = _dispatches(history, activity_type)
    assert dispatches, f"the run dispatched no {activity_type} — the gate asserted nothing"
    hold = max(_worst_case_hold_s(d) for d in dispatches)

    distinct = list(dict.fromkeys(recorder.dispatched_tokens))
    assert len(distinct) == dispatch_groups, (
        f"{dispatch_groups} consecutive {activity_type} dispatch(es) shared "
        f"{len(distinct)} token(s): a token minted once and spent by the next dispatch is "
        "outlived by any source that brings enough work, whatever its lifetime"
    )
    for token in distinct:
        ttl = recorder.lifetime_of(token)
        assert ttl is not None, (
            f"the token for {activity_type} was minted without a lifetime from the "
            "dispatch, so it lives whatever the mint's own default happens to be"
        )
        assert ttl >= hold, (
            f"a {activity_type} job can hold its token for {hold:.0f}s "
            f"(attempts x (pickup + start_to_close) + backoff, read from the history) "
            f"and the token was minted for {ttl}s — it expires while the job still runs"
        )


async def _serve(workers: Iterable[Worker]) -> list[asyncio.Task[None]]:
    async def _run(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    return [asyncio.create_task(_run(w)) for w in workers]


async def _stop(tasks: list[asyncio.Task[None]]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# --- tickets ------------------------------------------------------------------------


def _ticket_fakes(recorder: _Recorder, tickets: int) -> list[Any]:
    @activity.defn(name="list_ticket_sources_for_poll")
    async def _list() -> list[TicketSourceToPoll]:
        return [TicketSourceToPoll(
            source_id="bind-1", project_id="proj-1", owner_id="owner-1",
            provider="redmine", base_url="https://redmine.example",
            project_identifier="proj",
        )]

    @activity.defn(name="sync_ticket_source")
    async def _sync(source: TicketSourceToPoll) -> TicketSyncResult:
        return TicketSyncResult(
            source_id=source.source_id, tickets_written=tickets,
            distillable=[
                TicketDistillItem(external_id=str(i), subject=f"T{i}", fingerprint=f"f{i}")
                for i in range(tickets)
            ],
        )

    @activity.defn(name="mint_ticket_distill_token")
    async def _mint(owner_id: str, project_id: str, ttl_seconds: int | None = None) -> str:
        del owner_id, project_id
        return recorder.mint(ttl_seconds)

    @activity.defn(name="run_ticket_distill")
    async def _distill(job: dict[str, Any]) -> list[TicketDistillResult]:
        recorder.dispatched_tokens.append(str(job["mcp_token"]))
        return [
            TicketDistillResult(external_id=str(t["external_id"]), status="distilled")
            for t in job["tickets"]
        ]

    @activity.defn(name="advance_ticket_distill")
    async def _advance(*_args: Any) -> None:  # noqa: ANN401
        return None

    @activity.defn(name="record_ticket_distill_run")
    async def _record(*_args: Any) -> None:  # noqa: ANN401
        return None

    @activity.defn(name="set_ticket_source_poll_status")
    async def _status(*_args: Any) -> None:  # noqa: ANN401
        return None

    @activity.defn(name="ticket_distill_controls")
    async def _controls(project_id: str) -> TicketDistillControls:
        del project_id
        return TicketDistillControls(model="m-project")

    return [_list, _sync, _mint, _distill, _advance, _record, _status, _controls]


@pytest.mark.asyncio
async def test_every_distill_batch_carries_a_token_that_outlives_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three batches, the shape of the prod failure: each must get its own live token."""
    monkeypatch.setattr(settings, "ticket_distill_batch_size", 2)
    recorder = _Recorder()
    fakes = _ticket_fakes(recorder, tickets=5)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        tasks = await _serve([
            Worker(
                env.client, task_queue=QUEUE,
                workflows=[TicketSourcePollSweepWorkflow], activities=fakes,
            ),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=fakes),
        ])
        try:
            handle = await env.client.start_workflow(
                TicketSourcePollSweepWorkflow.run, TicketSourcePollSweepInput(),
                id="job-token-tickets", task_queue=QUEUE,
            )
            out = await handle.result()
            history = await handle.fetch_history()
        finally:
            await _stop(tasks)

    assert out.tickets_distilled == 5
    _assert_every_job_holds_a_live_token(
        recorder, history, "run_ticket_distill", dispatch_groups=3,
    )


# --- review groups ------------------------------------------------------------------


def _review_fakes(recorder: _Recorder) -> list[Any]:
    @activity.defn(name="resolve_review_identity")
    async def _identity(project_id: str, repo_id: str) -> dict[str, str]:
        del project_id, repo_id
        return {
            "remote": "https://forge.example/acme/web.git", "remote_reason": "",
            "owner_id": "owner-1", "owner_role": "admin", "company_id": "co-1",
            "provider": "gitlab", "provider_repo_id": "42", "unknown_reason": "",
        }

    @activity.defn(name="resolve_review_bases")
    async def _bases(
        project_id: str, repo_id: str, remote: str, wanted: list[str],
        owner_id: str = "", provider: str = "", provider_repo_id: str = "",
    ) -> dict[str, Any]:
        del project_id, repo_id, remote, wanted, owner_id, provider, provider_repo_id
        return {"unreadable_reason": "", "unresolved_reason": ""}

    @activity.defn(name="stand_up_review_checkout")
    async def _checkout(
        project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
    ) -> dict[str, str]:
        del project_id, repo_id, sha, name, hold_seconds
        return {"reason": ""}

    @activity.defn(name="mint_ingest_token")
    async def _mint(
        owner_id: str, owner_role: str, company_id: str, ttl_seconds: int | None = None,
    ) -> str:
        del owner_id, owner_role, company_id
        return recorder.mint(ttl_seconds)

    @activity.defn(name="run_review_group")
    async def _group(group: ReviewGroupInput) -> str:
        recorder.dispatched_tokens.append(group.mcp_token)
        return json.dumps({"findings": []})

    return [_identity, _bases, _checkout, _mint, _group]


@pytest.mark.asyncio
async def test_every_review_wave_carries_a_token_that_outlives_it() -> None:
    """Two waves: the second must not spend a token the first one started the clock on."""
    wave = REVIEW_CALLS_IN_FLIGHT
    recorder = _Recorder()
    fakes = _review_fakes(recorder)
    inp = ReviewGroupsInput(
        groups=[
            ReviewGroupInput(anchor=f"dir{i}", units=[], rules=[]) for i in range(wave + 1)
        ],
        address=ReviewMaterialAddress(
            project_id="proj-1", repo_id="repo-1", base_sha="base", head_sha="head",
        ),
    )

    async with await WorkflowEnvironment.start_time_skipping() as env:
        tasks = await _serve([
            Worker(
                env.client, task_queue=QUEUE,
                workflows=[ReviewGroupsWorkflow], activities=fakes,
            ),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=fakes),
        ])
        try:
            handle = await env.client.start_workflow(
                ReviewGroupsWorkflow.run, inp, id="job-token-review", task_queue=QUEUE,
            )
            outcomes = await handle.result()
            history = await handle.fetch_history()
        finally:
            await _stop(tasks)

    assert all(o.reviewed for o in outcomes), [o.reason for o in outcomes if o.reason]
    _assert_every_job_holds_a_live_token(
        recorder, history, "run_review_group", dispatch_groups=2,
    )


# --- the derivation itself ----------------------------------------------------------


def test_an_unbounded_retry_has_no_token_lifetime() -> None:
    """A dispatch retried forever cannot be covered by any finite token; say so at once."""
    from orchestrator_service.workflows.out_of_band import job_token_ttl_seconds
    from temporalio.common import RetryPolicy

    with pytest.raises(ValueError, match="unlimited"):
        job_token_ttl_seconds(
            start_to_close=timedelta(minutes=1), retry_policy=RetryPolicy(),
        )
