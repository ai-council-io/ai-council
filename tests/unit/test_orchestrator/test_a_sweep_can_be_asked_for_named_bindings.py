"""A ticket sweep can be asked for named bindings, and told not to distill (ADR-174 amendment).

The scheduled sweep walks every enabled binding in turn and distils each one's changes right
after its sync. To sync ONE binding — the smoke's GitHub leg (17g) binds a scripted tracker and has
to see its tickets reach the project — that road makes it wait for everybody else's sync and
distillation (keycloak: up to ~20 minutes during an import) and hands its tickets to a real
``claude -p``.

``TicketSourcePollSweepInput`` therefore carries three options, each defaulting to what a scheduled
sweep did before:

* ``project_id`` + ``source_ids`` — sweep exactly these bindings of this project, read through
  ``ListProjectTicketSources``, DISABLED ones included: a named binding is an explicit request, and a
  disabled one is what the schedule leaves alone;
* ``distill`` — ``False`` syncs and writes the graph, and dispatches nothing to the host worker; the
  tickets stay ``pending`` for a sweep that distils.

Replay: the new commands exist only on inputs that did not exist before, so every recorded history
takes the old path (ADR-047, rules 1 and 5). ``ticket_source_poll_named_no_distill.json`` pins the
new path; the legacy and per-dispatch histories pin the old one.

What this does not see: whether the leg's own run reaches the orchestrator — that is the leg's
business, and the live run's.
"""
from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import ProjectTicketSource
from ai_council_shared.agent_job_contract import TicketDistillInput, TicketDistillResult
from orchestrator_service.activities import ticket_source_poll as mod
from orchestrator_service.activities.ticket_distill_controls import TicketDistillControls
from orchestrator_service.activities.ticket_source_poll import (
    TicketDistillItem,
    TicketSourceToPoll,
    TicketSyncResult,
    list_named_ticket_sources,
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

QUEUE = "test-named-ticket-sweep"

_polled: list[str] = []
_named: list[tuple[str, list[str]]] = []
_synced: list[str] = []
_minted: list[str] = []
_distilled: list[str] = []
_advanced: list[str] = []


def _binding(source_id: str) -> TicketSourceToPoll:
    return TicketSourceToPoll(
        source_id=source_id, project_id="proj-1", owner_id="owner-1",
        provider="github", base_url="https://api.github.com",
        project_identifier="smoke/tickets",
    )


@activity.defn(name="list_ticket_sources_for_poll")
async def fake_poll_list() -> list[TicketSourceToPoll]:
    _polled.append("all")
    return [_binding("scheduled-1")]


@activity.defn(name="list_named_ticket_sources")
async def fake_named_list(project_id: str, source_ids: list[str]) -> list[TicketSourceToPoll]:
    _named.append((project_id, list(source_ids)))
    return [_binding(source_id) for source_id in source_ids]


@activity.defn(name="sync_ticket_source")
async def fake_sync(source: TicketSourceToPoll) -> TicketSyncResult:
    _synced.append(source.source_id)
    return TicketSyncResult(
        source_id=source.source_id, tickets_written=2,
        distillable=[
            TicketDistillItem(
                external_id=number, subject=f"Issue {number}", fingerprint=f"fp-{number}",
                updated_on_seconds=100, graph_fqn=f"proj-1::ticket/github/{number}",
                reading_version=1,
            )
            for number in ("1", "2")
        ],
    )


@activity.defn(name="set_ticket_source_poll_status")
async def fake_status(source_id: str, status: str, error: str) -> None:
    del source_id, status, error


@activity.defn(name="ticket_distill_controls")
async def fake_controls(project_id: str) -> TicketDistillControls:
    del project_id
    return TicketDistillControls(model="m-project")


@activity.defn(name="mint_ticket_distill_token")
async def fake_mint(owner_id: str, project_id: str, ttl_seconds: int = 0) -> str:
    del project_id, ttl_seconds
    _minted.append(owner_id)
    return "token"


@activity.defn(name="run_ticket_distill")
async def fake_distill(job: TicketDistillInput) -> list[TicketDistillResult]:
    _distilled.extend(str(t["external_id"]) for t in job.tickets)
    return [
        TicketDistillResult(external_id=str(t["external_id"]), status="distilled")
        for t in job.tickets
    ]


@activity.defn(name="advance_ticket_distill")
async def fake_advance(
    source_id: str, external_id: str, fingerprint: str, subject: str,
    updated_on_seconds: int, graph_fqn: str, knowledge_fqn: str, reading_version: int = 0,
) -> None:
    del source_id, fingerprint, subject, updated_on_seconds, graph_fqn, knowledge_fqn
    del reading_version
    _advanced.append(external_id)


@activity.defn(name="record_ticket_distill_run")
async def fake_record(
    source_id: str, external_id: str, subject: str, status: str,
    entries_written: int, error: str, corrected: bool | None = None, attempts: int = 0,
    refused_tools: list[str] | None = None,
) -> None:
    del source_id, external_id, subject, status, entries_written, error
    del corrected, attempts, refused_tools


@pytest.fixture(autouse=True)
def _reset() -> None:
    for captured in (_polled, _named, _synced, _minted, _distilled, _advanced):
        captured.clear()


async def _sweep(inp: TicketSourcePollSweepInput) -> TicketSourcePollSweepOutput:
    async def _serve(worker: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await worker.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        workers = [
            Worker(
                env.client, task_queue=QUEUE, workflows=[TicketSourcePollSweepWorkflow],
                activities=[fake_poll_list, fake_named_list, fake_sync, fake_status, fake_mint,
                            fake_advance, fake_record, fake_controls],
            ),
            Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=[fake_distill]),
        ]
        tasks = [asyncio.create_task(_serve(worker)) for worker in workers]
        try:
            return await env.client.execute_workflow(
                TicketSourcePollSweepWorkflow.run, inp,
                id="test-named-ticket-sweep", task_queue=QUEUE,
            )
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


# --- the workflow --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_named_sweep_reads_only_the_named_bindings() -> None:
    out = await _sweep(TicketSourcePollSweepInput(project_id="proj-1", source_ids=["smoke-1"]))

    assert _named == [("proj-1", ["smoke-1"])]
    assert _polled == [], "a named sweep listed every enabled binding of the install"
    assert _synced == ["smoke-1"]
    assert out.sources_considered == 1
    # Distillation is its own choice: named, and still distilled by default.
    assert _distilled == ["1", "2"]


@pytest.mark.asyncio
async def test_a_sweep_told_not_to_distill_dispatches_nothing_to_the_host() -> None:
    out = await _sweep(TicketSourcePollSweepInput(
        project_id="proj-1", source_ids=["smoke-1"], distill=False,
    ))

    assert _synced == ["smoke-1"]
    assert out.tickets_written == 2
    assert (_minted, _distilled, _advanced) == ([], [], []), (
        "a sweep told not to distill minted a token or reached the host worker"
    )
    assert out.tickets_distilled == 0


@pytest.mark.asyncio
async def test_the_scheduled_sweep_is_the_sweep_it_was() -> None:
    """The control: the default input lists every enabled binding and distils their changes."""
    out = await _sweep(TicketSourcePollSweepInput())

    assert (_polled, _named) == (["all"], [])
    assert _synced == ["scheduled-1"]
    assert _distilled == ["1", "2"] and _advanced == ["1", "2"]
    assert out.tickets_distilled == 2


# --- the activity --------------------------------------------------------------------------


def _state_answering(*sources: ProjectTicketSource) -> MagicMock:
    stub = MagicMock()
    stub.list_project_ticket_sources = AsyncMock(return_value=MagicMock(sources=list(sources)))
    return stub


@pytest.mark.asyncio
async def test_named_bindings_are_read_whether_or_not_they_are_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _state_answering(
        ProjectTicketSource(id="named-off", project_id="p", provider="github", owner_id="o",
                            enabled=False, base_url="http://tracker", project_identifier="o/r"),
        ProjectTicketSource(id="unnamed", project_id="p", provider="github", owner_id="o",
                            enabled=True),
    )
    monkeypatch.setattr(mod, "create_stub", lambda *_a, **_k: (stub, MagicMock()))
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())

    got = await list_named_ticket_sources("p", ["named-off"])

    assert [(s.source_id, s.base_url, s.project_identifier) for s in got] == [
        ("named-off", "http://tracker", "o/r"),
    ]
    request = stub.list_project_ticket_sources.await_args.args[0]
    assert request.project_id == "p"


@pytest.mark.asyncio
async def test_a_name_the_project_does_not_hold_is_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = _state_answering(ProjectTicketSource(id="there", project_id="p", owner_id="o"))
    monkeypatch.setattr(mod, "create_stub", lambda *_a, **_k: (stub, MagicMock()))
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())

    with pytest.raises(ApplicationError) as refused:
        await list_named_ticket_sources("p", ["there", "gone"])

    assert refused.value.non_retryable
    assert "gone" in str(refused.value) and "there" not in str(refused.value).split(":")[-1]


@pytest.mark.asyncio
async def test_a_named_binding_without_an_owner_is_refused_not_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheduled listing skips an ownerless binding quietly — nobody asked for it. A NAMED
    one was asked for, and silence would read as "synced nothing"."""
    stub = _state_answering(ProjectTicketSource(id="orphan", project_id="p", owner_id=""))
    monkeypatch.setattr(mod, "create_stub", lambda *_a, **_k: (stub, MagicMock()))
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())

    with pytest.raises(ApplicationError) as refused:
        await list_named_ticket_sources("p", ["orphan"])

    assert refused.value.non_retryable
    assert "orphan" in str(refused.value) and "owner" in str(refused.value)
