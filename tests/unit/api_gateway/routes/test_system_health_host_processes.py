"""System health, host processes: alive, and does the model answer through each (RN-1.0).

claude-bridge and agent-job-worker are not in compose; Prometheus scrapes them on the Council
host (jobs with `runs_on="host"`), and each counts how its real claude calls ended
(`ai_council_shared.claude_cli_calls`). This route reads both off Prometheus and returns facts:
whether the scrape answered, the counts, how the LATEST call ended and when, the latest failure's
words. It decides nothing — the page says what those facts mean.

The load-bearing cases are the ones that must NOT read as health: Prometheus unreachable, a
process down (its counts are stale and gone), and a process that made no call since it started
(nothing measured, never "no failures").
"""
from __future__ import annotations

from typing import Any

import httpx
import pytest
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import system_health
from api_gateway.schemas.system_health import HostProcessesResponse, HostProcessView
from fastapi import FastAPI
from fastapi.testclient import TestClient

_PATH = "/api/v1/admin/system-health/host-processes"
_T_ANSWER = 1_793_350_000.0
_T_FAIL = 1_793_350_600.0


def _sample(name: str, value: float, **labels: str) -> dict[str, Any]:
    return {"metric": {"__name__": name, **labels}, "value": [0, repr(value)]}


def _bridge_failing() -> list[dict[str, Any]]:
    job = {"job": "claude-bridge", "process": "claude-bridge", "instance": "host.docker.internal:9100"}
    return [
        _sample("claude_cli_calls_total", 4, outcome="answered", **job),
        _sample("claude_cli_calls_total", 2, outcome="error_result", **job),
        _sample("claude_cli_calls_total", 0, outcome="account_limit", **job),
        _sample("claude_cli_calls_total", 0, outcome="cli_failed", **job),
        _sample("claude_cli_last_call_timestamp_seconds", _T_ANSWER, outcome="answered", **job),
        _sample("claude_cli_last_call_timestamp_seconds", _T_FAIL, outcome="error_result", **job),
        _sample("claude_cli_last_failure", _T_FAIL, outcome="error_result",
                reason="API Error: 401 invalid token", **job),
        _sample("claude_cli_last_answer", 1, base_url="http://proxy.corp:8317",
                answered_by="", **job),
    ]


def _worker_never_called() -> list[dict[str, Any]]:
    job = {"job": "agent-job-worker", "process": "agent-job-worker",
           "instance": "host.docker.internal:9102"}
    return [
        _sample("claude_cli_calls_total", 0, outcome=outcome, **job)
        for outcome in ("answered", "error_result", "account_limit", "cli_failed")
    ]


class _Prometheus:
    """Stands in for httpx.AsyncClient against Prometheus' instant-query API."""

    def __init__(
        self, *, up: list[dict[str, Any]], series: list[dict[str, Any]],
        fail: Exception | None = None,
    ) -> None:
        self._up, self._series, self._fail = up, series, fail
        self.queries: list[str] = []

    def __call__(self, **_: Any) -> _Prometheus:  # noqa: ANN401 — httpx.AsyncClient(**kw) stand-in
        return self

    async def __aenter__(self) -> _Prometheus:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get(self, url: str, params: dict[str, str] | None = None, **_: Any) -> httpx.Response:
        if self._fail is not None:
            raise self._fail
        query = (params or {}).get("query", "")
        self.queries.append(query)
        result = self._up if query.startswith("up") else self._series
        return httpx.Response(200, json={"data": {"result": result}}, request=httpx.Request("GET", url))


def _up(job: str, port: int, value: str) -> dict[str, Any]:
    return {"metric": {"job": job, "instance": f"host.docker.internal:{port}", "runs_on": "host"},
            "value": [0, value]}


def _get(monkeypatch: pytest.MonkeyPatch, prometheus: _Prometheus) -> dict[str, Any]:
    monkeypatch.setattr(system_health.httpx, "AsyncClient", prometheus)
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    app.dependency_overrides[system_health.require_platform_admin] = lambda: None
    app.include_router(system_health.router)
    response = TestClient(app).get(_PATH)
    assert response.status_code == 200, response.text
    return response.json()


def _process(body: dict[str, Any], name: str) -> dict[str, Any]:
    (row,) = [row for row in body["processes"] if row["process"] == name]
    return row


def test_an_unreachable_prometheus_says_so_and_lists_no_process(monkeypatch: pytest.MonkeyPatch) -> None:
    body = _get(monkeypatch, _Prometheus(up=[], series=[], fail=httpx.ConnectError("refused")))

    assert body["reachable"] is False
    assert "ConnectError" in body["unreachable_reason"]
    assert body["processes"] == []


def test_the_latest_call_decides_and_its_words_come_with_it(monkeypatch: pytest.MonkeyPatch) -> None:
    body = _get(monkeypatch, _Prometheus(up=[_up("claude-bridge", 9100, "1")], series=_bridge_failing()))

    bridge = _process(body, "claude-bridge")
    assert bridge["scrape_up"] is True
    assert bridge["calls"] == {"answered": 4, "error_result": 2, "account_limit": 0, "cli_failed": 0}
    assert bridge["latest_call_outcome"] == "error_result"
    assert bridge["latest_call_at"] == "2026-10-30T08:56:40Z"
    assert bridge["latest_answer_at"] == "2026-10-30T08:46:40Z"
    assert bridge["latest_failure_reason"] == "API Error: 401 invalid token"
    assert bridge["base_url"] == "http://proxy.corp:8317"


def test_a_process_with_no_call_since_it_started_is_not_measured(monkeypatch: pytest.MonkeyPatch) -> None:
    body = _get(monkeypatch, _Prometheus(
        up=[_up("agent-job-worker", 9102, "1")], series=_worker_never_called(),
    ))

    worker = _process(body, "agent-job-worker")
    assert worker["scrape_up"] is True
    assert worker["latest_call_outcome"] == ""
    assert worker["latest_call_at"] == ""
    assert worker["calls"] == {"answered": 0, "error_result": 0, "account_limit": 0, "cli_failed": 0}


def test_a_process_that_does_not_answer_the_scrape_carries_no_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its series went stale with the scrape: counts here would be a guess."""
    body = _get(monkeypatch, _Prometheus(
        up=[_up("claude-bridge", 9100, "0"), _up("agent-job-worker", 9102, "1")],
        series=_worker_never_called(),
    ))

    bridge = _process(body, "claude-bridge")
    assert bridge["scrape_up"] is False
    assert bridge["calls"] == {}
    assert bridge["latest_call_outcome"] == ""


def test_the_population_is_what_prometheus_scrapes_on_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    prometheus = _Prometheus(
        up=[_up("claude-bridge", 9100, "1"), _up("agent-job-worker", 9102, "1")],
        series=_bridge_failing() + _worker_never_called(),
    )

    body = _get(monkeypatch, prometheus)

    assert [row["process"] for row in body["processes"]] == ["agent-job-worker", "claude-bridge"]
    assert 'up{runs_on="host"}' in prometheus.queries


def test_every_key_the_route_builds_is_declared_by_its_response_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The response model is a filter: a key it does not declare is dropped without a word."""
    body = _get(monkeypatch, _Prometheus(up=[_up("claude-bridge", 9100, "1")], series=_bridge_failing()))

    assert set(body) == set(HostProcessesResponse.model_fields)
    assert set(body["processes"][0]) == set(HostProcessView.model_fields)
