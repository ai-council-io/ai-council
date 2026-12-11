"""Unit tests for the workspace load-test driver (T13.1.a).

Hermetic — every request runs through an ``httpx.MockTransport`` routing the
api-gateway + Prometheus paths; no real network, no live stack.
"""
from __future__ import annotations

import httpx
import pytest

from tests.load.workspace.driver import (
    LoadConfig,
    LoadError,
    create_task,
    enrol_vm,
    login,
    percentile,
    run_workspace_load,
    scrape_prometheus,
    summarize,
)


def _client(handler: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        base_url="http://test",
    )


def _api_handler() -> object:
    """Route login / enrol / create-task / prometheus with incrementing ids."""
    counters = {"vm": 0, "task": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/auth/login":
            return httpx.Response(200, json={"access_token": "tok-123"})
        if path == "/api/v1/vms":
            counters["vm"] += 1
            return httpx.Response(201, json={"vm": {"id": f"vm-{counters['vm']:03d}"}})
        if path == "/api/v1/tasks":
            counters["task"] += 1
            # Real CreateTaskResponse envelope: the id is nested under
            # "task" (NOT a bare top-level "id"), alongside "workflow_id".
            # Pinning the true shape here guards the driver's parser against
            # the contract drift that made tasks_created read 0 live.
            return httpx.Response(
                201,
                json={
                    "task": {"id": f"task-{counters['task']:03d}"},
                    "workflow_id": f"wf-{counters['task']:03d}",
                },
            )
        if path == "/api/v1/query":  # Prometheus
            return httpx.Response(200, json={"data": {"result": [{"value": [0, "0.42"]}]}})
        return httpx.Response(404)

    return handler


# --------------------------------------------------------------------------- #
# percentile                                                                  #
# --------------------------------------------------------------------------- #


def test_percentile_empty_is_zero() -> None:
    assert percentile([], 0.95) == 0.0


def test_percentile_single_value() -> None:
    assert percentile([5.0], 0.95) == 5.0


def test_percentile_interpolates() -> None:
    assert percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.5
    # rank = 9 * 0.9 = 8.1 → s[8]=9 + (10-9)*0.1
    assert percentile([float(i) for i in range(1, 11)], 0.9) == pytest.approx(9.1)


# --------------------------------------------------------------------------- #
# individual ops                                                              #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_login_parses_token() -> None:
    async with _client(_api_handler()) as c:
        sample, token = await login(c, LoadConfig())
    assert token == "tok-123"
    assert sample.op == "login" and sample.ok and sample.status == 200


@pytest.mark.asyncio
async def test_login_failure_yields_no_token() -> None:
    async with _client(lambda _r: httpx.Response(401)) as c:
        sample, token = await login(c, LoadConfig())
    assert token is None
    assert sample.op == "login" and not sample.ok and sample.status == 401


@pytest.mark.asyncio
async def test_enrol_vm_parses_vm_id() -> None:
    async with _client(_api_handler()) as c:
        sample, vm_id = await enrol_vm(c, LoadConfig(), "load-vm-001")
    assert vm_id == "vm-001"
    assert sample.op == "enrol_vm" and sample.ok and sample.latency_ms >= 0


@pytest.mark.asyncio
async def test_create_task_parses_task_id() -> None:
    async with _client(_api_handler()) as c:
        sample, task_id = await create_task(c, LoadConfig(project_id="p1"), "vm-1", "load/b-0")
    assert task_id == "task-001"
    assert sample.op == "create_task" and sample.ok


@pytest.mark.asyncio
async def test_transport_error_is_a_failed_sample() -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async with _client(boom) as c:
        sample, vm_id = await enrol_vm(c, LoadConfig(), "x")
    assert vm_id is None
    assert sample.ok is False and sample.status == 0


# --------------------------------------------------------------------------- #
# prometheus snapshot                                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_scrape_prometheus_parses_values() -> None:
    cfg = LoadConfig(prometheus_url="http://prom:9090", prometheus_queries={"p95": "q"})
    async with _client(_api_handler()) as c:
        snap = await scrape_prometheus(c, cfg)
    assert snap == {"p95": 0.42}


@pytest.mark.asyncio
async def test_scrape_prometheus_skipped_without_config() -> None:
    async with _client(_api_handler()) as c:
        assert await scrape_prometheus(c, LoadConfig()) == {}


@pytest.mark.asyncio
async def test_scrape_prometheus_missing_metric_is_none() -> None:
    cfg = LoadConfig(prometheus_url="http://prom:9090", prometheus_queries={"absent": "q"})
    async with _client(lambda _r: httpx.Response(200, json={"data": {"result": []}})) as c:
        assert await scrape_prometheus(c, cfg) == {"absent": None}


# --------------------------------------------------------------------------- #
# full run + summary                                                          #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_run_requires_project_id() -> None:
    with pytest.raises(LoadError, match="project_id"):
        await run_workspace_load(LoadConfig(project_id=""))


@pytest.mark.asyncio
async def test_run_aborts_and_records_sample_on_login_failure() -> None:
    cfg = LoadConfig(project_id="p1", n_vms=2, tasks_per_vm=1)
    async with _client(lambda _r: httpx.Response(401)) as c:
        with pytest.raises(LoadError, match="login failed"):
            await run_workspace_load(cfg, client=c)


@pytest.mark.asyncio
async def test_full_run_enrols_vms_and_creates_tasks() -> None:
    cfg = LoadConfig(project_id="p1", n_vms=3, tasks_per_vm=2)
    async with _client(_api_handler()) as c:
        report = await run_workspace_load(cfg, client=c)

    assert len(report.vm_ids) == 3
    assert len(report.task_ids) == 6  # 3 VMs × 2 tasks
    # One login + 3 enrols + 6 creates = 10 samples.
    assert len(report.samples) == 10

    s = summarize(report)
    assert s["vms_enrolled"] == 3
    assert s["tasks_created"] == 6
    ops = s["ops"]
    assert isinstance(ops, dict)
    assert ops["enrol_vm"]["count"] == 3
    assert ops["create_task"]["count"] == 6
    assert ops["create_task"]["errors"] == 0
    assert "p95_ms" in ops["create_task"]
