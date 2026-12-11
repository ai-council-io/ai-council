"""The `path` label carries the ROUTE, never the values in it (AF-291).

## The failure

Live Prometheus held series like

    path="/api/v1/projects/{id}/knowledge/a1000000-…::knowledge/changelog/8a19…"

— one per knowledge entry ever opened. The normaliser collapsed the segment following one of
four hard-coded words (`projects`, `analysis`, `jobs`, `entities`); every parameter behind any
other word kept its value.

The list was the defect, not its contents. It has to be edited by whoever adds a route, which
is exactly the person who does not know it exists — and a missing entry costs unbounded
cardinality, silently, in a system nobody reads until it is slow.

## The fix, and why the test drives a real app

Starlette records the matched route on the scope, and the route knows its own template. Asking
the router removes the registry entirely: the answer comes from the routing table that already
exists and cannot drift from it.

So this drives a real `FastAPI` app through a real `TestClient` rather than calling the helper
with a made-up string. The property under test is "the label equals what the ROUTER declared",
and only the router can supply that side of the comparison.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from api_gateway.middleware.telemetry import TelemetryMiddleware
from fastapi import FastAPI
from fastapi.testclient import TestClient

#: A path-converter parameter — the exact shape that leaked, since an FQN contains slashes.
_FQN = "a1000000-0000-4000-8000-000000000001::knowledge/changelog/8a19deadbeef"


@pytest.fixture
def observed() -> Any:
    """Every `path` label the middleware recorded during a request."""
    seen: list[str] = []

    class _Recorder:
        def labels(self, **kw: Any) -> Any:
            seen.append(kw.get("path", ""))
            return self

        def observe(self, _v: float) -> None: ...
        def inc(self) -> None: ...

    recorder = _Recorder()
    with (
        patch("api_gateway.middleware.telemetry.http_request_duration_seconds", recorder),
        patch("api_gateway.middleware.telemetry.http_requests_total", recorder),
    ):
        yield seen


def _template_of(app: FastAPI, endpoint_name: str) -> str:
    """What the ROUTER declares for this route — the expectation's only honest source.

    Written out by hand, the first version of this test expected `{knowledge_fqn:path}` and
    failed: `path_format` drops the converter. Correcting the literal would have made the test
    agree with today's Starlette rather than with the router, which is the same restating this
    whole change removed from the code.
    """
    for route in app.routes:
        if getattr(route, "name", None) == endpoint_name:
            return str(getattr(route, "path_format", route.path))  # type: ignore[attr-defined]
    raise AssertionError(f"no route named {endpoint_name!r}")


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.add_middleware(TelemetryMiddleware)

    @app.get("/api/v1/projects/{project_id}/knowledge/{knowledge_fqn:path}")
    async def _entry(project_id: str, knowledge_fqn: str) -> dict[str, str]:
        return {"project_id": project_id, "knowledge_fqn": knowledge_fqn}

    @app.get("/api/v1/widgets/{widget_id}")
    async def _widget(widget_id: str) -> dict[str, str]:
        return {"widget_id": widget_id}

    return TestClient(app)


class TestTheLabelIsTheTemplate:
    def test_an_fqn_never_reaches_the_label(
        self, client: TestClient, observed: list[str],
    ) -> None:
        client.get(f"/api/v1/projects/proj-1/knowledge/{_FQN}")

        assert observed, "the middleware recorded nothing, so this proves nothing"
        for label in observed:
            assert "8a19deadbeef" not in label and "proj-1" not in label, (
                f"a value reached the metric label: {label!r} — one time series per entry"
            )
            assert label == _template_of(client.app, "_entry"), (  # type: ignore[arg-type]
                f"the label must be exactly what the router declared; got {label!r}"
            )

    def test_a_route_behind_no_known_resource_word_is_still_collapsed(
        self, client: TestClient, observed: list[str],
    ) -> None:
        """`widgets` is in nobody's list — which is the whole point of not keeping one."""
        client.get("/api/v1/widgets/w-42")

        assert observed
        expected = _template_of(client.app, "_widget")  # type: ignore[arg-type]
        assert all(label == expected for label in observed), f"got {observed!r}"

    def test_an_unmatched_path_becomes_one_constant_label(
        self, client: TestClient, observed: list[str],
    ) -> None:
        """A 404 on an arbitrary URL is unbounded cardinality from the one uncontrolled side."""
        client.get("/api/v1/nothing/here/at/all/deadbeef")

        assert observed
        assert all(label == "<unmatched>" for label in observed), (
            f"an unmatched request must not mint a series per URL; got {observed!r}"
        )
