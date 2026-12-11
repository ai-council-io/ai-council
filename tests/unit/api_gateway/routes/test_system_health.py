"""The system-health page must never report health it did not measure.

The route exists because five alert rules had no reader. The one way to make
that worse is a page that answers "nothing is firing" when it could not ask —
so the unreachable branch is the load-bearing test here, not the happy path.
"""
from __future__ import annotations

from typing import Any

import httpx
import pytest
from api_gateway.routes import system_health
from api_gateway.schemas.system_health import SystemHealthResponse
from fastapi import FastAPI
from fastapi.testclient import TestClient

_ALERT = {
    "labels": {"alertname": "ServiceDown", "severity": "critical", "job": "rag-service"},
    "annotations": {"summary": "rag-service has not answered", "description": "Check docker ps."},
    "state": "firing",
    "activeAt": "2026-08-27T16:00:00Z",
}
_UP_SERIES = {
    "data": {"result": [
        {"metric": {"job": "rag-service"}, "value": [0, "0"]},
        {"metric": {"job": "graph-service"}, "value": [0, "1"]},
        {"metric": {"job": "api-gateway"}, "value": [0, "1"]},
    ]},
}


class _FakeClient:
    """Stands in for httpx.AsyncClient; `fail` makes every call raise."""

    def __init__(self, *, fail: Exception | None = None, **_: Any) -> None:
        self._fail = fail

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def get(self, url: str, **_: Any) -> httpx.Response:
        if self._fail is not None:
            raise self._fail
        body = {"data": {"alerts": [_ALERT]}} if url.endswith("/alerts") else _UP_SERIES
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))


def _app() -> FastAPI:
    app = FastAPI()
    app.dependency_overrides[system_health.require_platform_admin] = lambda: None
    app.include_router(system_health.router)
    return app


class TestAnUnreachableWatchdogIsNotAHealthyStack:
    """The inversion this whole surface exists to prevent."""

    @pytest.mark.parametrize("boom", [
        httpx.ConnectError("Connection refused"),
        httpx.ReadTimeout("timed out"),
    ])
    def test_it_says_it_could_not_ask_instead_of_returning_no_alerts(
        self, monkeypatch: pytest.MonkeyPatch, boom: Exception,
    ) -> None:
        monkeypatch.setattr(
            system_health.httpx, "AsyncClient",
            lambda **kw: _FakeClient(fail=boom, **kw),
        )
        body = TestClient(_app()).get("/api/v1/admin/system-health").json()

        assert body["reachable"] is False, (
            "an empty alert list with reachable=true is the page reporting health "
            "it never measured — the exact defect this route was built for"
        )
        assert body["alerts"] == []
        assert type(boom).__name__ in body["unreachable_reason"], (
            "the cause must travel: 'could not reach it' with no reason sends the "
            "admin to read container logs, which is what the page replaces"
        )

    def test_a_message_less_exception_does_not_leave_a_dangling_colon(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Found live, not by a test: several httpx timeouts stringify to "".

        The first version rendered "ConnectTimeout:" — a colon promising a detail
        that does not exist. The class and the address are what always exist.
        """
        monkeypatch.setattr(
            system_health.httpx, "AsyncClient",
            lambda **kw: _FakeClient(fail=httpx.ConnectTimeout(""), **kw),
        )
        reason = TestClient(_app()).get("/api/v1/admin/system-health").json()[
            "unreachable_reason"
        ]
        assert not reason.rstrip().endswith(":"), f"dangling colon: {reason!r}"
        assert "ConnectTimeout" in reason
        assert "prometheus" in reason, "the address is half the diagnosis"

    def test_the_route_does_not_raise(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A 503 renders as an error banner over an empty list, i.e. as health."""
        monkeypatch.setattr(
            system_health.httpx, "AsyncClient",
            lambda **kw: _FakeClient(fail=httpx.ConnectError("nope"), **kw),
        )
        assert TestClient(_app()).get("/api/v1/admin/system-health").status_code == 200


class TestWhatItReportsWhenItCanAsk:
    def test_an_alert_arrives_with_the_fields_a_reader_needs(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(system_health.httpx, "AsyncClient", lambda **kw: _FakeClient(**kw))
        body = TestClient(_app()).get("/api/v1/admin/system-health").json()

        assert body["reachable"] is True
        assert body["unreachable_reason"] == ""
        (alert,) = body["alerts"]
        assert alert["name"] == "ServiceDown"
        assert alert["severity"] == "critical"
        assert alert["target"] == "rag-service"
        assert alert["summary"] and alert["description"], (
            "the rule's own words are what tell the admin what to do; dropping "
            "them leaves a name and no next step"
        )

    def test_targets_are_counted_from_the_up_series(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(system_health.httpx, "AsyncClient", lambda **kw: _FakeClient(**kw))
        body = TestClient(_app()).get("/api/v1/admin/system-health").json()
        assert (body["targets_up"], body["targets_down"]) == (2, 1)


class TestTheSchemaDeclaresWhatTheProducerReturns:
    """Derived from the producer, not from a list somebody maintains.

    A key the route returns and the schema does not name is dropped silently by
    pydantic. Two of these fields are the difference between "healthy" and "we
    could not ask", so the drop would be invisible AND wrong.
    """

    def test_every_key_the_route_builds_is_declared(self) -> None:
        import inspect

        source = inspect.getsource(system_health.system_health)
        built = {
            line.split("=")[0].strip()
            for line in source.splitlines()
            if "=" in line and line.strip().endswith(",")
            and line.strip().split("=")[0].strip().isidentifier()
        }
        declared = set(SystemHealthResponse.model_fields)
        undeclared = {k for k in built if k in {
            "reachable", "unreachable_reason", "alerts", "targets_up", "targets_down",
        }} - declared
        assert not undeclared, f"the route returns keys the schema drops: {undeclared}"
        assert declared >= {"reachable", "unreachable_reason"}, (
            "the two fields that carry 'we could not ask' must survive the hop"
        )
