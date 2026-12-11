"""Tests for ``TicketSourcePollSweepWorkflow`` distill dispatch (ADR-056, phase 5).

Activities are replaced with capture-style fakes so we can assert the sweep's
distill branching without any real gRPC / host agent. The one load-bearing
structural fact — the distill runs on the DEDICATED ``ai-council-agent-jobs``
queue, never the shared orchestrator queue — is proven by registering the fake
``run_ticket_distill`` ONLY on a worker polling ``AGENT_JOB_QUEUE``: if the
workflow dispatched it anywhere else the workflow would never complete.
"""
from __future__ import annotations

import asyncio
import contextlib

import pytest
from ai_council_shared.agent_job_contract import (
    TicketDistillInput,
    TicketDistillResult,
)
from orchestrator_service.activities.ticket_distill_controls import TicketDistillControls
from orchestrator_service.activities.ticket_source_poll import (
    TicketDistillItem,
    TicketSourceToPoll,
    TicketSyncResult,
)
from orchestrator_service.workflows.ticket_source_poll import (
    AGENT_JOB_QUEUE,
    TicketSourcePollSweepInput,
    TicketSourcePollSweepOutput,
    TicketSourcePollSweepWorkflow,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-ticket-poll"


# --- capture-style fakes -----------------------------------------------------

_sources: list[TicketSourceToPoll] = []
_sync_results: dict[str, TicketSyncResult] = {}
_distill_map: dict[str, list[TicketDistillResult]] = {}
_minted: list[tuple[str, str]] = []
_dispatched: list[dict] = []
_advanced: list[tuple] = []
_journaled_correction: list[tuple[str, bool | None, int]] = []
_journaled_refusals: list[tuple[str, tuple[str, ...]]] = []
_journaled: list[tuple] = []
_statuses: list[tuple] = []
_token = {"value": "tok-xyz"}
#: How the project distills (KC-2.18) — what review-service answers, or its failure.
_controls: dict[str, TicketDistillControls | Exception] = {"value": TicketDistillControls(model="m-project")}
_controls_asked: list[str] = []


@activity.defn(name="list_ticket_sources_for_poll")
async def fake_list() -> list[TicketSourceToPoll]:
    return list(_sources)


@activity.defn(name="sync_ticket_source")
async def fake_sync(source: TicketSourceToPoll) -> TicketSyncResult:
    return _sync_results[source.source_id]


@activity.defn(name="set_ticket_source_poll_status")
async def fake_set_status(source_id: str, status: str, error: str) -> None:
    _statuses.append((source_id, status))


@activity.defn(name="mint_ticket_distill_token")
async def fake_mint(owner_id: str, project_id: str, ttl_seconds: int = 0) -> str:
    # The lifetime is asserted by test_a_job_token_outlives_its_dispatch.py, against the
    # dispatch it rides on; here only WHO the token is minted as, and how often.
    del ttl_seconds
    _minted.append((owner_id, project_id))
    return _token["value"]


@activity.defn(name="ticket_distill_controls")
async def fake_controls(project_id: str) -> TicketDistillControls:
    _controls_asked.append(project_id)
    answer = _controls["value"]
    if isinstance(answer, Exception):
        raise answer
    return answer


@activity.defn(name="run_ticket_distill")
async def fake_run_distill(job: TicketDistillInput) -> list[TicketDistillResult]:
    _dispatched.append({
        "project_id": job.project_id, "source_id": job.source_id,
        "provider": job.provider, "token": job.mcp_token, "tickets": job.tickets,
        "model": job.model,
    })
    return _distill_map.get(job.source_id, [])


@activity.defn(name="advance_ticket_distill")
async def fake_advance(
    source_id: str, external_id: str, fingerprint: str, subject: str,
    updated_on_seconds: int, graph_fqn: str, knowledge_fqn: str,
    reading_version: int = 0,
) -> None:
    _advanced.append(
        (source_id, external_id, fingerprint, graph_fqn, knowledge_fqn, reading_version),
    )


@activity.defn(name="record_ticket_distill_run")
async def fake_record(
    source_id: str, external_id: str, subject: str, status: str,
    entries_written: int, error: str,
    corrected: bool | None = None, attempts: int = 0,
    refused_tools: list[str] | None = None,
) -> None:
    _journaled.append((external_id, status, entries_written))
    # The self-correction facts must reach the journal, not stop at the activity boundary —
    # the metric is worth nothing until it is written where a reader looks.
    _journaled_correction.append((external_id, corrected, attempts))
    # Same duty for what the agent could not do: a refused tool that stops at the
    # activity boundary leaves the admin screen unable to tell a healthy quiet run
    # from a degraded one.
    _journaled_refusals.append((external_id, tuple(refused_tools or ())))


@pytest.fixture(autouse=True)
def _reset() -> None:
    _sources.clear()
    _sync_results.clear()
    _distill_map.clear()
    _minted.clear()
    _dispatched.clear()
    _advanced.clear()
    _journaled.clear()
    _journaled_correction.clear()
    _journaled_refusals.clear()
    _statuses.clear()
    _token["value"] = "tok-xyz"
    _controls["value"] = TicketDistillControls(model="m-project")
    _controls_asked.clear()


def _source(source_id: str = "bind-1") -> TicketSourceToPoll:
    return TicketSourceToPoll(
        source_id=source_id, project_id="proj-1", owner_id="owner-1",
        provider="redmine", base_url="https://r.example.com",
        project_identifier="myproj",
    )


def _item(external_id: str, fingerprint: str) -> TicketDistillItem:
    return TicketDistillItem(
        external_id=external_id, subject=f"Ticket {external_id}",
        fingerprint=fingerprint, updated_on_seconds=100,
        graph_fqn=f"proj-1::ticket/redmine/{external_id}",
        # The reading that produced the fingerprint (ADR-173): re-supplied with it.
        reading_version=1,
    )


async def _run(env: WorkflowEnvironment) -> TicketSourcePollSweepOutput:
    async def _worker_run(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[TicketSourcePollSweepWorkflow],
        activities=[
            fake_list, fake_sync, fake_set_status, fake_mint,
            fake_advance, fake_record, fake_controls,
        ],
    )
    # ``run_ticket_distill`` is served ONLY on the dedicated agent-jobs queue —
    # this is what proves the dispatch targets AGENT_JOB_QUEUE.
    host_worker = Worker(
        env.client,
        task_queue=AGENT_JOB_QUEUE,
        activities=[fake_run_distill],
    )
    tasks = [
        asyncio.create_task(_worker_run(main_worker)),
        asyncio.create_task(_worker_run(host_worker)),
    ]
    try:
        return await env.client.execute_workflow(
            TicketSourcePollSweepWorkflow.run,
            TicketSourcePollSweepInput(),
            id="test-ticket-poll-sweep",
            task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_distill_dispatched_on_agent_queue_and_advances_only_distilled() -> None:
    """Two changed tickets: one distilled, one failed. The distilled one advances
    (watermark re-supplied); the failed one is NOT advanced (stays pending)."""
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(
        source_id="bind-1", tickets_written=2,
        distillable=[_item("a", "fp-a"), _item("b", "fp-b")],
    )
    _distill_map["bind-1"] = [
        TicketDistillResult(
            external_id="a", status="distilled", entries_written=2,
            knowledge_fqn="proj-1::knowledge/note/aaa",
        ),
        TicketDistillResult(external_id="b", status="failed", error="agent boom"),
    ]

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    # The distill ran on the agent-jobs queue (else the workflow never completes).
    assert len(_dispatched) == 1
    call = _dispatched[0]
    assert call["token"] == "tok-xyz"
    assert call["provider"] == "redmine"
    # Only a REFERENCE crossed the queue (id + subject) — the agent fetches the
    # full ticket via get_ticket; no ticket body or watermark fields leaked.
    sent = {t["external_id"]: t for t in call["tickets"]}
    assert set(sent) == {"a", "b"}
    assert set(sent["a"]) == {"external_id", "subject"}

    # Token minted AS the owner, once.
    assert _minted == [("owner-1", "proj-1")]

    # Advance ONLY for the distilled ticket, carrying the re-supplied watermark.
    assert _advanced == [
        ("bind-1", "a", "fp-a", "proj-1::ticket/redmine/a",
         "proj-1::knowledge/note/aaa", 1),
    ]
    # A failed distill leaves its record ``pending`` (never advanced).
    assert all(a[1] != "b" for a in _advanced)

    # Both attempts journaled for the UI.
    assert set(_journaled) == {("a", "distilled", 2), ("b", "failed", 0)}
    assert out.tickets_distilled == 1


@pytest.mark.asyncio
async def test_no_distillable_skips_mint_and_dispatch() -> None:
    """A sweep that changed nothing distillable must not mint a token or spawn."""
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(source_id="bind-1")

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _minted == []
    assert _dispatched == []
    assert _advanced == []
    assert out.tickets_distilled == 0


@pytest.mark.asyncio
async def test_all_distilled_advances_every_ticket() -> None:
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(
        source_id="bind-1", tickets_written=2,
        distillable=[_item("a", "fp-a"), _item("b", "fp-b")],
    )
    _distill_map["bind-1"] = [
        TicketDistillResult(external_id="a", status="distilled", entries_written=1),
        TicketDistillResult(external_id="b", status="distilled", entries_written=3),
    ]

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert out.tickets_distilled == 2
    assert {a[1] for a in _advanced} == {"a", "b"}


@pytest.mark.asyncio
async def test_distill_splits_large_change_set_into_sequential_batches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """More changed tickets than the batch size → several SEQUENTIAL
    ``run_ticket_distill`` dispatches (never one giant turn), a token minted for
    EACH of them, and every distilled ticket advanced.

    This is the fix for the observed initial backfill sitting at 0 distilled
    while one 95-ticket turn ran: bounded batches surface knowledge incrementally
    and advance each batch's records the moment it returns.

    The token used to be minted ONCE for the source and reused across batches, and
    this test asserted exactly that. It was the defect: a source with enough batches
    outlived its token part-way through (~290 distills "MCP tools not
    authenticated" on 2026-09-15). One mint per batch is what fixes it.
    """
    from orchestrator_service.config import settings
    monkeypatch.setattr(settings, "ticket_distill_batch_size", 2)

    ids = ["a", "b", "c", "d", "e"]
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(
        source_id="bind-1", tickets_written=len(ids),
        distillable=[_item(i, f"fp-{i}") for i in ids],
    )
    _distill_map["bind-1"] = [
        TicketDistillResult(external_id=i, status="distilled", entries_written=1)
        for i in ids
    ]

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    # 5 tickets, batch size 2 → 3 dispatches of sizes 2, 2, 1.
    assert [len(c["tickets"]) for c in _dispatched] == [2, 2, 1]
    # The batches partition the change set exactly, in order — no overlap, no loss.
    dispatched_ids = [t["external_id"] for c in _dispatched for t in c["tickets"]]
    assert dispatched_ids == ids
    # A token minted AS the owner for EACH batch, right before it is dispatched.
    assert _minted == [("owner-1", "proj-1")] * 3
    assert all(c["token"] == "tok-xyz" for c in _dispatched)
    # Every ticket advanced (all distilled), counted once.
    assert sorted(a[1] for a in _advanced) == ids
    assert out.tickets_distilled == 5


@pytest.mark.asyncio
async def test_missing_distill_result_treated_as_failed() -> None:
    """A ticket the host didn't return for is failed (never silently advanced)."""
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(
        source_id="bind-1", tickets_written=1,
        distillable=[_item("a", "fp-a")],
    )
    _distill_map["bind-1"] = []  # host returned nothing

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _advanced == []            # stays pending
    assert _journaled == [("a", "failed", 0)]
    assert out.tickets_distilled == 0


@pytest.mark.asyncio
async def test_the_correction_facts_reach_the_journal() -> None:
    """The metric is worth nothing until it is written where a reader looks.

    `corrected` is produced on the HOST worker, travels back as a field on each result, and
    must land in the journal row the admin already reads on the ticket-source page. This asserts
    the whole carry — a mutant that drops the fields at any layer between the two ends fails
    here, which a test of either end alone would not.

    ``None`` for a ticket with no result at all is deliberate: that run was never measured, and
    that is not the same statement as "no correction was needed".
    """
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(
        source_id="bind-1", tickets_written=2,
        distillable=[_item("a", "fp-a"), _item("b", "fp-b")],
    )
    _distill_map["bind-1"] = [
        TicketDistillResult(
            external_id="a", status="distilled", entries_written=1,
            corrected=True, attempts=2,
        ),
    ]

    async with await WorkflowEnvironment.start_time_skipping() as env:
        await _run(env)

    by_id = {e[0]: e for e in _journaled_correction}
    assert by_id["a"] == ("a", True, 2), "the run's correction never reached the journal"
    assert by_id["b"] == ("b", None, 0), "an unmeasured row must not claim it needed nothing"


# --- the project controls its distillation (KC-2.18) -------------------------


def _three_changed() -> None:
    _sources.append(_source())
    _sync_results["bind-1"] = TicketSyncResult(
        source_id="bind-1", tickets_written=3,
        distillable=[_item("a", "fp-a"), _item("b", "fp-b"), _item("c", "fp-c")],
    )
    _distill_map["bind-1"] = [
        TicketDistillResult(external_id=x, status="distilled") for x in ("a", "b", "c")
    ]


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-38")
async def test_the_project_s_model_rides_in_the_job() -> None:
    _three_changed()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert [call["model"] for call in _dispatched] == ["m-project"]
    assert _controls_asked == ["proj-1"]
    assert (out.tickets_distilled, out.tickets_held_back, out.distill_held_back) == (3, 0, [])


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-52")
async def test_a_project_switched_off_hands_nothing_out_and_says_so() -> None:
    _three_changed()
    _controls["value"] = TicketDistillControls(model="m-project", enabled=False)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert (_dispatched, _minted, _advanced, _journaled) == ([], [], [], [])
    assert out.tickets_held_back == 3
    [held] = out.distill_held_back
    assert held.startswith("bind-1: ") and "switched off" in held


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-53")
@pytest.mark.parametrize(("spent", "handed"), [(0, 3), (4, 1), (5, 0), (9, 0)])
async def test_the_daily_budget_cuts_what_goes_to_the_agent(spent: int, handed: int) -> None:
    _three_changed()
    _controls["value"] = TicketDistillControls(model="m-project", daily_budget=5, spent_today=spent)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    sent = [t["external_id"] for call in _dispatched for t in call["tickets"]]
    assert sent == ["a", "b", "c"][:handed], "the oldest changed tickets go first"
    assert out.tickets_held_back == 3 - handed
    if handed < 3:
        [held] = out.distill_held_back
        assert "daily budget of 5" in held and "00:00 UTC" in held


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-53")
async def test_a_budget_whose_spending_could_not_be_read_hands_nothing_out() -> None:
    _three_changed()
    _controls["value"] = TicketDistillControls(
        daily_budget=5, spent_today=None, queue_unknown="the queue could not be read: state-service is down",
    )

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _dispatched == []
    assert "state-service is down" in out.distill_held_back[0]


@pytest.mark.asyncio
@pytest.mark.requirement("R-KR-52")
async def test_settings_that_could_not_be_read_hand_nothing_out_and_the_sweep_goes_on() -> None:
    _three_changed()
    _controls["value"] = ApplicationError("review-service is restarting", non_retryable=True)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _dispatched == []
    assert out.failed_source_ids == [], "the sync itself went fine"
    [held] = out.distill_held_back
    assert "could not be read" in held and "review-service is restarting" in held


@pytest.mark.asyncio
async def test_a_stored_model_nobody_offers_hands_nothing_out() -> None:
    _three_changed()
    _controls["value"] = TicketDistillControls(
        model="claude-opus-4", unusable="the ticket distillation model 'claude-opus-4' is not offered",
    )

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await _run(env)

    assert _dispatched == []
    assert "'claude-opus-4' is not offered" in out.distill_held_back[0]
