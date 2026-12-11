"""The host worker registers what its build's extension adds, and a broken extension stops it (ADR-230, OC-5.5).

A paid host job lives in another package than `agent_job_worker`, and nothing in the open package
names it: `registry.collect_host_activities` discovers only `agent_job_worker.activities`. The
worker the host starts therefore runs the open jobs plus whatever the build's extension returns —
and in the open build the document ingest is not among them.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from agent_job_worker import main
from agent_job_worker.extension import AgentJobWorkerExtension
from agent_job_worker.registry import collect_host_activities
from ai_council_shared.extensions import ExtensionContractError
from temporalio import activity
from temporalio.testing import WorkflowEnvironment

#: Wall-clock ceiling on the one test that starts a Temporal test server.
_SERVER_BUDGET_S = 60


@activity.defn(name="paid_probe")
async def paid_probe() -> str:
    return "paid"


class _Adds(AgentJobWorkerExtension):
    def __init__(self, *activities: Any) -> None:  # noqa: ANN401 — Temporal activities are any callable
        self._activities = list(activities)

    def activities(self) -> list[Any]:
        return self._activities


def _name(fn: object) -> str:
    return getattr(fn, "__temporal_activity_definition").name


async def _registered(monkeypatch: pytest.MonkeyPatch, extension: AgentJobWorkerExtension) -> list[Any]:
    built: dict[str, Any] = {}

    def _record(_client: object, **kwargs: Any) -> object:  # noqa: ANN401 — Worker's own kwargs
        built.update(kwargs)
        return object()

    monkeypatch.setattr(main, "Worker", _record)
    await main.build_worker(object(), extension)  # type: ignore[arg-type] — the recorder takes any client
    return list(built["activities"])


@pytest.mark.asyncio
async def test_the_worker_registers_the_extension_s_activities_after_the_open_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registered = await _registered(monkeypatch, _Adds(paid_probe))

    assert registered[-1] is paid_probe, "the extension's activity is not on the worker the host starts"
    assert registered[:-1] == collect_host_activities(), "the open jobs must come first, unchanged"


@pytest.mark.asyncio
async def test_the_open_worker_runs_no_document_ingest(monkeypatch: pytest.MonkeyPatch) -> None:
    names = {_name(fn) for fn in await _registered(monkeypatch, AgentJobWorkerExtension())}

    assert "run_ticket_distill" in names, "control: the open jobs must be found at all"
    assert "run_document_ingest" not in names, (
        "the open worker still serves the document ingest — Google Drive document sources are paid (OC-D8)"
    )


@activity.defn(name="run_ticket_distill")
async def _shadows_an_open_job() -> None:
    return None


async def _build_with_a_shadow() -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        await main.build_worker(env.client, _Adds(_shadows_an_open_job))


@pytest.mark.asyncio
async def test_an_extension_cannot_register_an_activity_under_an_open_activity_s_name() -> None:
    with pytest.raises((TypeError, ValueError), match="run_ticket_distill"):
        await asyncio.wait_for(_build_with_a_shadow(), timeout=_SERVER_BUDGET_S)


@pytest.mark.asyncio
async def test_a_broken_extension_stops_the_worker_before_it_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    reached: list[str] = []

    def _broken(_package: str, _contract: type) -> object:
        raise ExtensionContractError("agent_job_worker_ee.extension is not an AgentJobWorkerExtension")

    async def _connect(*_args: object, **_kwargs: object) -> object:
        reached.append("temporal")
        return object()

    monkeypatch.setattr(main, "load_extension", _broken, raising=False)
    monkeypatch.setattr(main.Client, "connect", _connect)
    monkeypatch.setattr(main, "start_call_metrics", lambda *_a: reached.append("metrics"))

    with pytest.raises(ExtensionContractError):
        await main.main()

    assert reached == [], f"a broken extension let the worker reach {reached} before it stopped"
