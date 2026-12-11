"""The orchestrator registers what its build's extension adds, and a broken extension stops it (ADR-230, OC-5.4).

A paid workflow lives in another package than `orchestrator_service`. The first test writes such a
package into a temporary directory on the import path and runs its workflow and activity on a real
Temporal test server, under the worker's default sandbox — the same road a paid module takes in the
paid image, where its source sits at the end of PYTHONPATH.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, cast

import pytest
from ai_council_shared.extensions import extension_module_name
from orchestrator_service import main
from orchestrator_service.config import settings
from orchestrator_service.extension import OrchestratorExtension
from orchestrator_service.worker import OPEN_WORKFLOWS, build_worker
from temporalio.testing import WorkflowEnvironment

if TYPE_CHECKING:
    from temporalio.client import Client

_PROBE = '''
from datetime import timedelta

from temporalio import activity, workflow


@activity.defn
async def paid_probe(name: str) -> str:
    return f"paid:{name}"


@workflow.defn
class PaidProbeWorkflow:
    @workflow.run
    async def run(self, name: str) -> str:
        return await workflow.execute_activity(
            paid_probe, name, start_to_close_timeout=timedelta(seconds=10))


@workflow.defn(name="{open_name}")
class ShadowsAnOpenWorkflow:
    @workflow.run
    async def run(self) -> None:
        return None
'''


@pytest.fixture
def write_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str, str], None]]:
    """Writes a top-level package into a directory first on the import path; forgets it afterwards."""
    written: list[str] = []

    def write(name: str, body: str) -> None:
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").write_text(body)
        written.append(name)
        # A module of that name another test already imported — the build's real extension, in a
        # full tree — would answer the import instead of the one written here. monkeypatch puts
        # it back after the teardown below has dropped the written one.
        monkeypatch.delitem(sys.modules, name, raising=False)
        importlib.invalidate_caches()

    monkeypatch.syspath_prepend(str(tmp_path))
    yield write
    for name in written:
        sys.modules.pop(name, None)


def _probe(write_package: Callable[[str, str], None]) -> ModuleType:
    write_package("paid_orchestrator_probe", _PROBE.replace("{open_name}", OPEN_WORKFLOWS[0].__name__))
    return importlib.import_module("paid_orchestrator_probe")


class _Adds(OrchestratorExtension):
    def __init__(self, workflows: list[type], activities: list[Callable[..., object]]) -> None:
        self._workflows = workflows
        self._activities = activities

    def workflows(self) -> list[type]:
        return self._workflows

    def activities(self) -> list[Callable[..., object]]:
        return self._activities


@pytest.mark.asyncio
async def test_an_extension_s_workflow_and_activity_run_under_the_default_sandbox(
    write_package: Callable[[str, str], None],
) -> None:
    probe = _probe(write_package)
    extension = _Adds([probe.PaidProbeWorkflow], [probe.paid_probe])

    async with await WorkflowEnvironment.start_time_skipping() as env, build_worker(env.client, extension):
        # Unregistered, the workflow or its activity waits for a worker for ever, and the
        # time-skipping server does not cut that wait short: the bound is wall-clock.
        answer = await asyncio.wait_for(
            env.client.execute_workflow(
                probe.PaidProbeWorkflow.run, "x", id=f"paid-probe-{uuid.uuid4()}",
                task_queue=settings.task_queue),
            timeout=30,
        )

    assert answer == "paid:x", "the extension's workflow did not run its activity on the orchestrator's worker"


@pytest.mark.asyncio
async def test_an_extension_cannot_register_a_workflow_under_an_open_workflow_s_name(
    write_package: Callable[[str, str], None],
) -> None:
    probe = _probe(write_package)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        with pytest.raises(ValueError, match=OPEN_WORKFLOWS[0].__name__):
            build_worker(env.client, _Adds([probe.ShadowsAnOpenWorkflow], []))


@pytest.mark.asyncio
async def test_the_open_contract_adds_nothing() -> None:
    open_build = OrchestratorExtension()

    assert tuple(open_build.workflows()) == ()
    assert tuple(open_build.activities()) == ()
    assert await open_build.ensure_schedules(cast("Client", _RefusesEveryCall())) is None


class _RefusesEveryCall:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the open contract touched the Temporal client: {name}")


class _Started:
    """Stands in for everything `main.main` starts, and records what it was handed."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.client = object()
        self.connects = 0
        self.order: list[str] = []
        self.worker_args: tuple[object, ...] = ()

        async def connect(*_: object, **__: object) -> object:
            self.connects += 1
            self.order.append("connect")
            return self.client

        async def open_schedules(client: object) -> None:
            assert client is self.client
            self.order.append("open schedules")

        async def idle(*_: object, **__: object) -> None:
            return None

        class _Worker:
            async def run(self) -> None:
                return None

        def worker(*args: object) -> _Worker:
            self.worker_args = args
            return _Worker()

        monkeypatch.setattr(main, "setup_tracing", lambda _settings: None)
        monkeypatch.setattr(main.Client, "connect", connect)
        monkeypatch.setattr(main, "set_temporal_client", lambda _client: None)
        monkeypatch.setattr(main, "ensure_open_schedules", open_schedules)
        monkeypatch.setattr(main, "build_worker", worker)
        monkeypatch.setattr(main, "OrchestratorServiceImpl", lambda _client: object())
        monkeypatch.setattr(main, "serve_grpc", idle)
        monkeypatch.setattr(main, "serve_http", idle)
        monkeypatch.setattr(main, "watch_schedule_liveness", idle)


class _RecordsSchedules(OrchestratorExtension):
    def __init__(self, started: _Started) -> None:
        self._started = started

    async def ensure_schedules(self, client: Any) -> None:
        assert client is self._started.client
        self._started.order.append("extension schedules")


@pytest.mark.asyncio
async def test_the_orchestrator_starts_with_its_extension_s_schedules_and_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _Started(monkeypatch)
    extension = _RecordsSchedules(started)
    monkeypatch.setattr(main, "load_extension", lambda package, contract: extension)

    await main.main()

    assert started.order == ["connect", "open schedules", "extension schedules"]
    assert started.worker_args == (started.client, extension), "the worker was not built with the build's extension"


@pytest.mark.asyncio
async def test_an_extension_that_fails_to_import_stops_the_orchestrator_before_it_connects(
    write_package: Callable[[str, str], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _Started(monkeypatch)
    write_package(
        extension_module_name("orchestrator_service"),
        'raise RuntimeError("the paid orchestrator failed to import")\n',
    )

    with pytest.raises(RuntimeError, match="the paid orchestrator failed to import"):
        await main.main()

    assert started.connects == 0, "the orchestrator connected to Temporal with a build it could not load"
