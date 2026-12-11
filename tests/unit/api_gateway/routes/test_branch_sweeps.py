"""GET /api/v1/admin/branch-sweeps — the reader AF-340 said the journal did not have.

Four properties are load-bearing and each has its own control:

* the admin gate fires BEFORE state-service is reached;
* the default lens is the ACTIVE company, and the cross-tenant pass has to be asked for;
* no active company fails closed — empty AND state-service not called, because passing an
  unset lens on would be read downstream as "every tenant";
* every key the producer returns is declared here, derived from the producer rather than
  from a list somebody maintains.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    BranchSyncRun,
    BranchSyncRunListItem,
    ListBranchSyncRunsResponse,
)
from api_gateway.routes.branch_sweeps import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


def _run(**over: object) -> BranchSyncRun:
    fields: dict[str, object] = {
        "id": "run-1",
        "project_id": "p-1",
        "trigger": "sweep",
        "repos_synced": 1,
        "branches_upserted": 4,
        "edges_written": 4,
        "marked_deleted": 0,
        "overlays_ordered": 3,
        "overlays_rebuilt": 2,
        "overlays_deferred": 1,
        "overlays_dormant": 0,
        "overlays_inactive": 2,
        "nothing_to_sweep": False,
        "refused": [],
        "errors": ["repo git_test: connection refused"],
        "started_at": Timestamp(seconds=1_756_000_000),
        "finished_at": Timestamp(seconds=1_756_000_060),
    }
    fields.update(over)
    return BranchSyncRun(**fields)  # type: ignore[arg-type]


def _make_app(
    *,
    user_role: str | None = "admin",
    company_id: str = "co-1",
    resp: ListBranchSyncRunsResponse | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.state.list_branch_sync_runs = AsyncMock(
        return_value=resp
        if resp is not None
        else ListBranchSyncRunsResponse(
            items=[BranchSyncRunListItem(run=_run(), project_name="council")],
            total=1,
            examined=3552,
        ),
    )
    app.state.grpc_pool = pool

    if user_role is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = "u-1"
            request.state.user_role = user_role
            request.state.company_id = company_id
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
async def test_a_non_admin_is_refused_and_state_service_is_never_called() -> None:
    app, pool = _make_app(user_role="user")
    async with await _client(app) as c:
        resp = await c.get("/api/v1/admin/branch-sweeps")
    assert resp.status_code == 403
    # The security invariant, not the status: a 403 that still read the journal is a leak.
    pool.state.list_branch_sync_runs.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_default_lens_is_the_active_company() -> None:
    app, pool = _make_app()
    async with await _client(app) as c:
        resp = await c.get("/api/v1/admin/branch-sweeps")
    assert resp.status_code == 200
    scope = pool.state.list_branch_sync_runs.await_args.args[0].scope
    assert scope.company_id == "co-1"
    assert scope.all_companies is False


@pytest.mark.asyncio
async def test_the_cross_tenant_pass_has_to_be_asked_for() -> None:
    app, pool = _make_app()
    async with await _client(app) as c:
        await c.get("/api/v1/admin/branch-sweeps?all_companies=true")
    scope = pool.state.list_branch_sync_runs.await_args.args[0].scope
    assert scope.all_companies is True
    assert scope.company_id == ""


@pytest.mark.asyncio
async def test_no_active_company_fails_closed_without_querying() -> None:
    app, pool = _make_app(company_id="")
    async with await _client(app) as c:
        resp = await c.get("/api/v1/admin/branch-sweeps")
    body = resp.json()
    assert resp.status_code == 200
    assert body["items"] == []
    assert body["unscoped"] is True
    # An unset lens forwarded to state-service reads as "every tenant" — the one thing that
    # must never happen here.
    pool.state.list_branch_sync_runs.assert_not_awaited()


@pytest.mark.asyncio
async def test_every_field_the_producer_returns_is_declared_by_this_route() -> None:
    """Derived from the producer, not from a list of expected keys.

    A test that enumerates the keys is written by the same person who forgot one, so it
    forgets the same key. This walks the proto message the servicer actually returns.
    """
    app, _ = _make_app()
    async with await _client(app) as c:
        body = (await c.get("/api/v1/admin/branch-sweeps")).json()

    item = body["items"][0]
    produced = set(BranchSyncRun.__dataclass_fields__)
    # ``project_name`` is the join, and lives on the wrapper rather than on the row.
    assert "project_name" in item
    missing = produced - set(item)
    assert missing == set(), f"dropped by the gateway: {sorted(missing)}"


@pytest.mark.asyncio
async def test_the_denominator_survives_an_empty_failed_page() -> None:
    app, _ = _make_app(
        resp=ListBranchSyncRunsResponse(items=[], total=0, examined=3552),
    )
    async with await _client(app) as c:
        body = (await c.get("/api/v1/admin/branch-sweeps?only_failed=true")).json()
    assert (body["total"], body["examined"]) == (0, 3552)


@pytest.mark.asyncio
async def test_an_unfinished_sweep_renders_null_rather_than_1970() -> None:
    app, _ = _make_app(
        resp=ListBranchSyncRunsResponse(
            items=[
                BranchSyncRunListItem(
                    run=_run(finished_at=Timestamp(seconds=0)), project_name="council",
                ),
            ],
            total=1,
            examined=1,
        ),
    )
    async with await _client(app) as c:
        body = (await c.get("/api/v1/admin/branch-sweeps")).json()
    assert body["items"][0]["finished_at"] is None
    assert body["items"][0]["started_at"] is not None


@pytest.mark.asyncio
async def test_an_unmeasured_adr167_counter_renders_null_and_a_measured_zero_renders_zero() -> None:
    """ADR-167/168: the four counters are ``optional`` on the wire. A pass that never ran the step
    must not read as "checked, nothing to report" — and a pass that did and found nothing must
    not read as unmeasured. Both in one page, so the two cannot share a code path by accident."""
    app, _ = _make_app(
        resp=ListBranchSyncRunsResponse(
            items=[
                BranchSyncRunListItem(run=_run(id="old"), project_name="council"),
                BranchSyncRunListItem(
                    run=_run(
                        id="new", anchors_readmitted=20, anchors_undecided=0,
                        deletions_deferred=0, content_merges_unchecked=0,
                    ),
                    project_name="council",
                ),
            ],
            total=2,
            examined=2,
        ),
    )
    async with await _client(app) as c:
        body = (await c.get("/api/v1/admin/branch-sweeps")).json()

    old, new = body["items"]
    counters = (
        "anchors_readmitted", "anchors_undecided", "deletions_deferred", "content_merges_unchecked",
    )
    assert tuple(old[name] for name in counters) == (None, None, None, None)
    assert tuple(new[name] for name in counters) == (20, 0, 0, 0)


@pytest.mark.asyncio
async def test_every_journal_field_reaches_the_admin_page() -> None:
    """Derived from the proto message the servicer returns, not from a list somebody keeps:
    ADR-167 and ADR-168 added four fields, and a hand list is how the route drops the fifth."""
    from ai_council_proto.ai_council.state.v1 import BranchSyncRun

    app, _ = _make_app(
        resp=ListBranchSyncRunsResponse(
            items=[BranchSyncRunListItem(run=_run(id="r1"), project_name="council")],
            total=1,
            examined=1,
        ),
    )
    async with await _client(app) as c:
        item = (await c.get("/api/v1/admin/branch-sweeps")).json()["items"][0]

    missing = set(BranchSyncRun.__dataclass_fields__) - set(item)
    assert missing == set(), f"dropped by the gateway: {sorted(missing)}"
