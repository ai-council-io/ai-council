"""analysis-worker runs every external source its build's table names, and a broken extension stops it
(ADR-230, OC-5.4).

The table is one object: the pull activity, the connection routes and the health probe read the same
one, so a source an extension adds is pulled, tested, repaired and watched — or, missing anywhere, is
seen red here. A source here is a stand-in written by this test ("paidscan"): the open build runs
no external source (`OPEN_SOURCES`), and SonarQube's row is the paid build's.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from ai_council_plugins.providers.connection import SourceConfig
from ai_council_plugins.providers.connection_store import ReadOutcome, StoredConnection
from ai_council_shared.analysis_contract import ExternalAnalysisInput, ExternalSourceSelectionInput
from ai_council_shared.extensions import ExtensionContractError, extension_module_name
from analysis_worker import main, source_health
from analysis_worker.activities import external_analysis
from analysis_worker.extension import AnalysisWorkerExtension
from analysis_worker.external_source_table import OPEN_SOURCES, ExternalSource, SourceTable, table_with
from analysis_worker.routes.analysis_sources import router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from prometheus_client import REGISTRY
from temporalio import workflow
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.unit.test_analysis_worker.external_source_stand_in import (
    STAND_IN,
    STAND_IN_URL,
    StandInSource,
)


class _Adds(AnalysisWorkerExtension):
    def __init__(self, *sources: ExternalSource) -> None:
        self._sources = sources

    def external_sources(self) -> tuple[ExternalSource, ...]:
        return self._sources


def _table(paid: StandInSource) -> SourceTable:
    return table_with(OPEN_SOURCES, _Adds(paid.source()).external_sources())


def _connected(source_ids: list[str]) -> list[StoredConnection]:
    return [
        StoredConnection(
            source_id=s, outcome=ReadOutcome.FOUND,
            config=SourceConfig(source_id=s, url=STAND_IN_URL, token="t", enabled=True))
        if s == STAND_IN else StoredConnection(source_id=s, outcome=ReadOutcome.ABSENT)
        for s in source_ids
    ]


@pytest.fixture
def read_ids(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The stored-connection reader of every road, answering FOUND for the stand-in only."""
    asked: list[list[str]] = []

    async def read(source_ids: object) -> list[StoredConnection]:
        ids = list(source_ids)  # type: ignore[call-overload]
        asked.append(ids)
        return _connected(ids)

    monkeypatch.setattr(external_analysis, "read_source_connections", read)
    monkeypatch.setattr(source_health, "read_source_connections", read)
    return asked


# --- the table ----------------------------------------------------------------


def test_the_open_contract_adds_nothing() -> None:
    assert tuple(AnalysisWorkerExtension().external_sources()) == ()
    open_table = table_with(OPEN_SOURCES, AnalysisWorkerExtension().external_sources())
    assert open_table.source_ids() == ()


def test_an_extension_cannot_replace_an_open_source() -> None:
    """The open build runs none today; a build that did must keep it — the refusal is the mechanism's."""
    runs = StandInSource().source()
    with pytest.raises(ExtensionContractError, match=STAND_IN):
        table_with((runs,), (StandInSource().source(),))


def test_an_extension_cannot_name_one_source_twice() -> None:
    paid = StandInSource().source()
    with pytest.raises(ExtensionContractError, match=STAND_IN):
        table_with(OPEN_SOURCES, (paid, paid))


# --- the pull activity --------------------------------------------------------


@pytest.mark.asyncio
async def test_the_activity_reads_and_pulls_the_extension_s_source(
    monkeypatch: pytest.MonkeyPatch, read_ids: list[list[str]],
) -> None:
    paid = StandInSource()
    stored: dict[str, Any] = {}

    async def no_exclusions(_project_id: str) -> tuple[str, ...]:
        return ()

    async def store(project_id, source, findings, measures, scan_unit="", known_units=None):  # noqa: ANN001
        stored.update(source=source.source_id, findings=len(findings), languages=source.covered_languages)
        return 1, 0

    monkeypatch.setattr(external_analysis, "fetch_smell_exclusions", no_exclusions)
    monkeypatch.setattr(external_analysis, "store_external_findings", store)

    activities = external_analysis.ExternalAnalysisActivities(_table(paid))
    out = await activities.run_external_analysis(
        ExternalAnalysisInput(project_id="p", source_id=STAND_IN, project_key="k"))

    assert STAND_IN in read_ids[0], "the activity never asked the store for the extension's connection"
    assert paid.pulled == [(STAND_IN, "k")]
    assert stored == {"source": STAND_IN, "findings": 1, "languages": ("python",)}
    assert out["skipped"] is False


@workflow.defn(sandboxed=False)
class _CallsTheWorkerByName:
    @workflow.run
    async def run(self, project_id: str) -> dict[str, Any]:
        return await workflow.execute_activity(
            "run_external_analysis",
            ExternalAnalysisInput(project_id=project_id, source_id=STAND_IN, project_key="k"),
            start_to_close_timeout=timedelta(seconds=10), result_type=dict)


@pytest.mark.asyncio
async def test_the_worker_registers_the_activities_under_the_names_the_orchestrator_calls(
    monkeypatch: pytest.MonkeyPatch, read_ids: list[list[str]],
) -> None:
    del read_ids
    paid = StandInSource()

    async def no_exclusions(_project_id: str) -> tuple[str, ...]:
        return ()

    async def store(*_: object, **__: object) -> tuple[int, int]:
        return 1, 0

    monkeypatch.setattr(external_analysis, "fetch_smell_exclusions", no_exclusions)
    monkeypatch.setattr(external_analysis, "store_external_findings", store)

    async with await WorkflowEnvironment.start_time_skipping() as env:
        queue = f"aw-{uuid.uuid4()}"
        async with Worker(env.client, task_queue=queue, workflows=[_CallsTheWorkerByName],
                          activities=main.worker_activities(_table(paid))):
            # By the real clock: the time-skipping server does not shorten a wait for an
            # activity no worker registered, so a missing registration would hang here.
            out = await asyncio.wait_for(env.client.execute_workflow(
                _CallsTheWorkerByName.run, "p", id=f"wf-{uuid.uuid4()}", task_queue=queue), timeout=30)
    assert out["findings"] == 1
    assert paid.pulled == [(STAND_IN, "k")]


@pytest.mark.asyncio
async def test_the_selection_reads_the_extension_s_connection(
    monkeypatch: pytest.MonkeyPatch, read_ids: list[list[str]],
) -> None:
    async def no_project(_project_id: str) -> None:
        return None

    monkeypatch.setattr(external_analysis, "_fetch_project", no_project)
    activities = external_analysis.ExternalAnalysisActivities(_table(StandInSource()))
    await activities.get_enabled_external_sources(ExternalSourceSelectionInput(project_id="p"))
    assert STAND_IN in read_ids[0]


# --- the connection routes ----------------------------------------------------


def _app(table: SourceTable) -> FastAPI:
    app = FastAPI()
    main.install_sources(app, table)
    app.include_router(router)
    return app


@pytest.mark.asyncio
async def test_the_routes_list_test_and_repair_the_extension_s_source(read_ids: list[list[str]]) -> None:
    del read_ids
    paid = StandInSource()
    async with AsyncClient(transport=ASGITransport(app=_app(_table(paid))), base_url="http://t") as client:
        listing = (await client.get("/analysis-source-connections")).json()
        tested = (await client.post(f"/analysis-source-connections/{STAND_IN}/test")).json()
        repaired = (await client.post(f"/analysis-source-connections/{STAND_IN}/remedies/unpark")).json()

    assert {"source_id": STAND_IN, "url": STAND_IN_URL} in listing["bundled"]
    assert [c["source_id"] for c in listing["connections"]] == [STAND_IN]
    assert tested["status"] == "PARKED" and tested["remedy"]["id"] == "unpark"
    assert paid.repaired == [STAND_IN_URL]
    assert repaired["applied"] is True and repaired["status"] == "UP"


# --- the health probe ---------------------------------------------------------


@pytest.mark.asyncio
async def test_the_health_probe_watches_the_extension_s_source(read_ids: list[list[str]]) -> None:
    paid = StandInSource()
    verdicts = await source_health.probe_sources(_table(paid))
    assert STAND_IN in read_ids[0]
    assert verdicts[STAND_IN] == "PARKED"
    assert paid.probed == [(STAND_IN_URL, "t")]
    assert REGISTRY.get_sample_value("ai_council_external_source_bundled", {"source": STAND_IN}) == 1


# --- start-up -----------------------------------------------------------------


class _Started:
    """Records what main() starts, and with which table."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tables: dict[str, SourceTable] = {}

        def recorder(name: str) -> Callable[[SourceTable], Any]:
            async def run(sources: SourceTable) -> None:
                self.tables[name] = sources

            return run

        monkeypatch.setattr(main, "setup_tracing", lambda _settings: None)
        monkeypatch.setattr(main, "run_temporal_worker", recorder("worker"))
        monkeypatch.setattr(main, "serve_http", recorder("http"))
        monkeypatch.setattr(main, "run_source_health_loop", recorder("health"))


@pytest.mark.asyncio
async def test_main_hands_one_table_with_the_extension_s_sources_to_every_road(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _Started(monkeypatch)
    monkeypatch.setattr(main, "load_extension", lambda _package, _contract: _Adds(StandInSource().source()))
    await main.main()
    assert set(started.tables) == {"worker", "http", "health"}
    tables = list(started.tables.values())
    assert all(t is tables[0] for t in tables), "the roads were handed different tables"
    assert tables[0].source_ids() == (STAND_IN,)


@pytest.fixture
def broken_extension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """An `analysis_worker_ee` that is installed and fails to import — the module of a broken build.

    In the full tree the real one is installed and may already be imported: it is taken out of
    `sys.modules` for the test and put back after, so the broken one is what the import finds.
    """
    name = extension_module_name("analysis_worker")
    (tmp_path / name).mkdir()
    (tmp_path / name / "__init__.py").write_text("raise ImportError('a paid dependency is missing')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, name, raising=False)
    importlib.invalidate_caches()
    yield
    sys.modules.pop(name, None)


@pytest.mark.asyncio
@pytest.mark.usefixtures("broken_extension")
async def test_an_extension_that_fails_to_import_stops_the_worker_before_it_starts_anything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = _Started(monkeypatch)
    with pytest.raises(ImportError, match="a paid dependency is missing"):
        await asyncio.wait_for(main.main(), timeout=10)
    assert started.tables == {}, "analysis-worker started with a build it could not load"
