"""GET /projects/{id}/mr-watch/sweep: the MR sweep's last look, whole, to the review page (ADR-147).

The hop that has eaten five fields on this gateway, so the field set is DERIVED from the
proto messages the producer answers with — every field of `GetMrSweepResponse`,
`MrSweepRepository` and `MrSweepMergeRequest` must reach the JSON — rather than listed.

Three readings the wire forces, each asserted on the input where the wrong version answers
differently:

* `open_merge_requests` is null for a repository that was not read, and a real 0 for one
  that was read and has none open — the control that keeps "null" from being "always null";
* a moment of 0 is null, never 1970;
* enums arrive as their lower-cased names, read off the generated enum.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetMrSweepResponse,
    MrSweepMergeRequest,
    MrSweepOutcome,
    MrSweepRepository,
    MrSweepRepositoryState,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import projects as projects_module
from api_gateway.routes.projects import router as projects_router
from fastapi import FastAPI, HTTPException, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

_PROJECT = "22222222-2222-2222-2222-222222222222"
_URL = f"/api/v1/projects/{_PROJECT}/mr-watch/sweep"
_AT = 1788340447


class _State:
    def __init__(self, answer: GetMrSweepResponse | Exception) -> None:
        self._answer = answer
        self.requests: list[Any] = []

    async def get_mr_sweep(self, request: Any) -> GetMrSweepResponse:  # noqa: ANN401
        self.requests.append(request)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


class _Gate:
    def __init__(self, *, refuse: HTTPException | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self._refuse = refuse

    async def __call__(
        self, _request: Any, project_id: str, *, feature: str, action: str, **_: Any,  # noqa: ANN401
    ) -> ProtoProject:
        self.calls.append((project_id, feature, action))
        if self._refuse is not None:
            raise self._refuse
        return ProtoProject(id=project_id, name="watched")


def _app(state: _State, gate: _Gate, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(projects_module, "enforce_project_permission", gate)
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.state = state
    app.state.grpc_pool = pool
    app.include_router(projects_router)
    return app


async def _get(state: _State, monkeypatch: pytest.MonkeyPatch, gate: _Gate | None = None) -> Any:  # noqa: ANN401
    app = _app(state, gate or _Gate(), monkeypatch)
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw",
    ) as client:
        return await client.get(_URL)


def _full() -> GetMrSweepResponse:
    """Every field of every message set to a value its default cannot be mistaken for."""
    return GetMrSweepResponse(
        swept=True, swept_at=_AT, interval_seconds=300, failure="the pass stopped",
        repositories=[
            MrSweepRepository(repo_id="r1", state=MrSweepRepositoryState.READ, cause="c",
                              open_merge_requests=3, capped=True, observed_at=_AT),
        ],
        merge_requests=[
            MrSweepMergeRequest(
                repo_id="r1", provider_mr_id="m1", number=12, title="t",
                source_branch="feat/x", head_sha="h2", web_url="https://forge/mr/12",
                opened_at=_AT, outcome=MrSweepOutcome.REFUSED, cause="not wired",
                observed_at=_AT, reviewed_head_sha="h1", review_run_id="run-1",
                review_dispatched_at=_AT,
            ),
        ],
    )


def _names(message: type) -> set[str]:
    return {f.name for f in dataclasses.fields(message)}


@pytest.mark.asyncio
async def test_every_field_the_producer_answers_with_reaches_the_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = await _get(_State(_full()), monkeypatch)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert _names(GetMrSweepResponse) <= set(body)
    assert _names(MrSweepRepository) <= set(body["repositories"][0])
    assert _names(MrSweepMergeRequest) <= set(body["merge_requests"][0])
    mr = body["merge_requests"][0]
    assert (mr["outcome"], mr["reviewed_head_sha"], mr["review_run_id"], mr["number"]) == (
        "refused", "h1", "run-1", 12,
    )
    assert mr["review_dispatched_at"] is not None
    assert (body["swept"], body["interval_seconds"], body["failure"]) == (True, 300, "the pass stopped")


@pytest.mark.asyncio
async def test_a_repository_that_was_not_read_has_no_count_and_a_read_one_has_a_real_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = GetMrSweepResponse(swept=True, swept_at=_AT, repositories=[
        MrSweepRepository(repo_id="gone", state=MrSweepRepositoryState.UNREADABLE,
                          cause="401", open_merge_requests=9),
        MrSweepRepository(repo_id="local", state=MrSweepRepositoryState.NO_FORGE),
        MrSweepRepository(repo_id="quiet", state=MrSweepRepositoryState.READ,
                          open_merge_requests=0),
    ])

    body = (await _get(_State(answer), monkeypatch)).json()

    counts = {r["repo_id"]: (r["state"], r["open_merge_requests"]) for r in body["repositories"]}
    assert counts == {
        "gone": ("unreadable", None),
        "local": ("no_forge", None),
        "quiet": ("read", 0),
    }


@pytest.mark.asyncio
async def test_never_looked_crosses_as_its_own_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    body = (await _get(_State(GetMrSweepResponse(swept=False)), monkeypatch)).json()

    assert body == {
        "swept": False, "swept_at": None, "interval_seconds": None, "failure": "",
        "repositories": [], "merge_requests": [],
    }


@pytest.mark.asyncio
async def test_every_outcome_crosses_as_its_own_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Derived from the enum, so an outcome added to the proto is covered here unasked."""
    outcomes = [m for m in MrSweepOutcome if m != MrSweepOutcome.UNSPECIFIED]
    answer = GetMrSweepResponse(swept=True, merge_requests=[
        MrSweepMergeRequest(repo_id="r", provider_mr_id=str(i), outcome=o)
        for i, o in enumerate(outcomes)
    ])

    body = (await _get(_State(answer), monkeypatch)).json()

    assert [m["outcome"] for m in body["merge_requests"]] == [str(o.name).lower() for o in outcomes]


@pytest.mark.asyncio
async def test_the_gate_asks_for_review_view_and_a_refusal_never_reaches_the_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _State(_full())
    gate = _Gate(refuse=HTTPException(status_code=403, detail="needs Code Review · View"))

    response = await _get(state, monkeypatch, gate)

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert gate.calls == [(_PROJECT, "review", "view")]
    assert state.requests == []


@pytest.mark.parametrize(
    ("grpc_status", "http_status"),
    [
        (GRPCStatus.UNAVAILABLE, status.HTTP_503_SERVICE_UNAVAILABLE),
        (GRPCStatus.INTERNAL, status.HTTP_500_INTERNAL_SERVER_ERROR),
        (GRPCStatus.INVALID_ARGUMENT, status.HTTP_400_BAD_REQUEST),
    ],
)
@pytest.mark.asyncio
async def test_a_failed_read_is_answered_through_the_one_table_with_the_servers_words(
    monkeypatch: pytest.MonkeyPatch, grpc_status: GRPCStatus, http_status: int,
) -> None:
    state = _State(GRPCError(grpc_status, "state-service said why"))

    response = await _get(state, monkeypatch)

    assert response.status_code == http_status
    assert "state-service said why" in response.text
