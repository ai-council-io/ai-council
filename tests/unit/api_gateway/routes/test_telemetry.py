"""Tests for telemetry API routes (thin proxy to telemetry-service gRPC)."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse, Timestamp
from ai_council_proto.ai_council.rag.v1 import (
    GetKnowledgeAccessReportResponse,
    GetSessionFeedResponse,
    ResolvedKnowledgeAddress,
)
from ai_council_proto.ai_council.telemetry.v1 import (
    AbCohortStats,
    ActiveSessionSummary,
    ClientHookEventType,
    FunnelStep,
    GetAbComparisonResponse,
    GetSlowestToolsResponse,
    GetWorkflowFunnelResponse,
    ListActiveSessionsResponse,
    RecordClientHookEventResponse,
    SlowToolEntry,
    TimelineEntry,
    TimelineGap,
)
from ai_council_shared.tenant_scope import TenantScope
from api_gateway.authz_cache import permission_cache
from api_gateway.routes import telemetry as telemetry_routes
from api_gateway.routes.telemetry import router
from fastapi import FastAPI
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient
from starlette.middleware.base import BaseHTTPMiddleware

from tests.unit.api_gateway.authz_stubs import stub_permissions

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_app(
    grpc_pool: object, *, role: str = "admin", company_id: str = "",
) -> FastAPI:
    app = FastAPI()
    app.state.grpc_pool = grpc_pool

    @app.middleware("http")
    async def _auth(request, call_next):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
        # Don't clobber a user_id stamped by an outer middleware (some tests
        # add their own to assert it flows through).
        if not getattr(request.state, "user_id", None):
            request.state.user_id = "caller"
        request.state.user_role = role
        request.state.company_id = company_id
        return await call_next(request)

    # The one per-project route in this router resolves its project through the
    # pool, so a pool built for the collection endpoints needs that arm too. A
    # MagicMock attribute is not awaitable, and the gate awaits it.
    if isinstance(grpc_pool, MagicMock) and not isinstance(
        getattr(grpc_pool.state, "get_project", None), AsyncMock,
    ):
        grpc_pool.state.get_project = AsyncMock(
            return_value=MagicMock(
                project=MagicMock(id="p-1", owner_id="someone-else", company_id=company_id),
            ),
        )

    app.include_router(router)
    return app


def _make_pool(
    *,
    telemetry_stub: AsyncMock | None = None,
    rag_stub: AsyncMock | None = None,
    state_stub: AsyncMock | None = None,
) -> MagicMock:
    pool = MagicMock()
    pool.telemetry = telemetry_stub or AsyncMock()
    pool.rag = rag_stub or AsyncMock()
    # `enforce_project_permission` reads the project row before asking the lattice, so a
    # route that authorises a project needs this side of the pool answering like the real
    # one: a project of this company, owned by nobody in particular.
    pool.state = state_stub or AsyncMock()
    if state_stub is None:
        pool.state.get_project = AsyncMock(
            return_value=SimpleNamespace(
                project=SimpleNamespace(id="p-1", company_id="co-1", owner_id=""),
            ),
        )
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return pool


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/sessions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_sessions_returns_summaries() -> None:
    stub = AsyncMock()
    stub.list_active_sessions = AsyncMock(
        return_value=ListActiveSessionsResponse(
            sessions=[
                ActiveSessionSummary(
                    session_id="s1",
                    project_id="p1",
                    user_id="u1",
                    client_name="claude-code",
                    started_at=Timestamp(seconds=1_700_000_000),
                    last_activity_at=Timestamp(seconds=1_700_000_100),
                    tool_calls_so_far=5,
                    edited_files_count=2,
                    latency_p50_ms=120,
                    latency_p95_ms=480,
                    latency_max_ms=1500,
                ),
            ],
            pagination=PaginatedResponse(total=1, page=1, page_size=50),
        ),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions")

    assert resp.status_code == 200
    data = resp.json()
    assert len(data["sessions"]) == 1
    sess = data["sessions"][0]
    assert sess["session_id"] == "s1"
    assert sess["tool_calls_so_far"] == 5
    assert sess["edited_files_count"] == 2
    assert sess["latency_p50_ms"] == 120
    assert sess["latency_p95_ms"] == 480
    assert sess["latency_max_ms"] == 1500


# ---------------------------------------------------------------------------
# ADR-041 phase 7.4: company scoping (MCP Live isolation)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sessions_non_admin_scoped_to_own_company() -> None:
    stub = AsyncMock()
    stub.list_active_sessions = AsyncMock(
        return_value=ListActiveSessionsResponse(
            sessions=[], pagination=PaginatedResponse(total=0, page=1, page_size=50),
        ),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool, role="user", company_id="co-9")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions")
    assert resp.status_code == 200
    # The caller's company is forwarded as the read filter.
    sent = stub.list_active_sessions.call_args[0][0]
    assert sent.scope == TenantScope(company_id="co-9")


@pytest.mark.asyncio
async def test_sessions_admin_sees_all_no_company_filter() -> None:
    stub = AsyncMock()
    stub.list_active_sessions = AsyncMock(
        return_value=ListActiveSessionsResponse(
            sessions=[], pagination=PaginatedResponse(total=0, page=1, page_size=50),
        ),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool, role="admin")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions")
    assert resp.status_code == 200
    sent = stub.list_active_sessions.call_args[0][0]
    # An admin gets the WIDE lens here, and now says so: MCP Live spans every
    # company. Before ADR-065 this rode on an empty string, indistinguishable
    # from a caller that had simply lost the tenant.
    assert sent.scope == TenantScope(all_companies=True)


@pytest.mark.asyncio
async def test_sessions_non_admin_no_company_fail_closed() -> None:
    stub = AsyncMock()
    stub.list_active_sessions = AsyncMock()
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool, role="user", company_id="")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions")
    assert resp.status_code == 200
    assert resp.json()["sessions"] == []
    # Fail-closed: telemetry-service is NOT called. Since ADR-065 an unscoped
    # request would also be refused there, so this is the first of two locks.
    stub.list_active_sessions.assert_not_awaited()


@pytest.mark.asyncio
async def test_slowest_tools_non_admin_scoped() -> None:
    stub = AsyncMock()
    stub.get_slowest_tools = AsyncMock(return_value=GetSlowestToolsResponse(tools=[]))
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool, role="user", company_id="co-9")
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/slowest-tools")
    assert resp.status_code == 200
    assert stub.get_slowest_tools.call_args[0][0].scope == TenantScope(
        company_id="co-9",
    )


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/sessions/{session_id}/timeline
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_session_timeline() -> None:
    stub = AsyncMock()
    stub.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(
            session_id="s1",
            entries=[
                TimelineEntry(
                    at=Timestamp(seconds=1_700_000_000),
                    kind="tool_call",
                    label="search_code",
                    duration_ms=42,
                    success=True,
                    attributes={},
                ),
            ],
        ),
    )
    pool = _make_pool(rag_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    assert resp.status_code == 200
    data = resp.json()
    assert data["session_id"] == "s1"
    assert len(data["entries"]) == 1


@pytest.mark.asyncio
async def test_a_session_s_own_lost_events_survive_the_gateway() -> None:
    """The count is per SESSION, and this route hand-lists its keys (AF-371).

    Four fields have already died on this hop, silently: pydantic drops what the
    projection does not name, with no error and no failing test. `dropped_events`
    lowered `tool_calls_so_far` and moved the latency percentiles on the very row it
    rides, so a row that loses it reports degraded numbers as healthy ones.
    """
    stub = AsyncMock()
    stub.list_active_sessions = AsyncMock(
        return_value=ListActiveSessionsResponse(
            sessions=[
                ActiveSessionSummary(
                    session_id="s1", project_id="p1", user_id="u1",
                    client_name="claude-code",
                    started_at=Timestamp(seconds=1_700_000_000),
                    last_activity_at=Timestamp(seconds=1_700_000_100),
                    tool_calls_so_far=5, edited_files_count=2,
                    latency_p50_ms=1, latency_p95_ms=2, latency_max_ms=3,
                    dropped_events=17,
                ),
            ],
            pagination=PaginatedResponse(total=1, page=1, page_size=50),
        ),
    )
    app = _make_app(_make_pool(telemetry_stub=stub))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions")

    assert resp.json()["sessions"][0]["dropped_events"] == 17


@pytest.mark.asyncio
async def test_the_timeline_says_which_attributes_hold_addresses_after_the_gateway() -> None:
    """Which keys are addresses crosses the hop — the fifth field this projection could eat.

    The feed turns an address into the entry's NAME, and it used to decide which attributes to
    try from a list kept in the UI; the producer says it now (`address_keys`). Dropped here the
    reader is back to guessing, and guessing is what printed `knowledge/note/h34e5c…` on every
    delivery row (ADR-205, amendment 2026-10-15).

    Derived from the PRODUCER rather than from a key list: the proto message's own field names
    are read off the response, so a field added to `TimelineEntry` later fails this gate until
    the projection names it — which is the defect this route has shipped four times.
    """
    stub = AsyncMock()
    entry = TimelineEntry(
        at=Timestamp(seconds=1_700_000_000),
        kind="hook_event",
        label="knowledge_delivered",
        duration_ms=0,
        success=True,
        attributes={"delivered": "p1::convention/habc1", "agent_id": ""},
        address_keys=["delivered"],
    )
    stub.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(session_id="s1", entries=[entry]),
    )
    app = _make_app(_make_pool(rag_stub=stub))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    rendered = resp.json()["entries"][0]
    assert rendered["address_keys"] == ["delivered"], (
        "the row's own answer to which attributes are addresses died on this hop"
    )
    produced = {field.name for field in dataclasses.fields(entry)}
    assert produced <= set(rendered), (
        f"the projection drops what the producer returned: {sorted(produced - set(rendered))}"
    )


@pytest.mark.asyncio
async def test_the_timeline_s_gaps_survive_the_gateway() -> None:
    """The INTERVALS cross, not a total — a number cannot say where the hole is.

    And they must stay out of `entries`: everything walking that list counts things
    that happened, so a gap folded in there would be counted as an event.
    """
    stub = AsyncMock()
    stub.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(
            session_id="s1",
            entries=[
                TimelineEntry(
                    at=Timestamp(seconds=1_700_000_000), kind="tool_call",
                    label="search_code", duration_ms=42, success=True, attributes={},
                ),
            ],
            gaps=[
                TimelineGap(
                    first_at=Timestamp(seconds=1_700_000_010),
                    last_at=Timestamp(seconds=1_700_000_070),
                    event_count=9,
                    reason="queue_full",
                ),
            ],
        ),
    )
    app = _make_app(_make_pool(rag_stub=stub))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    data = resp.json()
    assert len(data["entries"]) == 1, "a gap must not be counted among the events"
    assert data["gaps"] == [
        {
            "first_at": 1_700_000_010.0,
            "last_at": 1_700_000_070.0,
            "event_count": 9,
            "reason": "queue_full",
        },
    ]


@pytest.mark.asyncio
async def test_the_refused_timeline_still_names_its_gaps_key() -> None:
    """The refusal branch builds its own dict, which is where a key stops existing.

    A reader that finds `gaps` missing rather than empty cannot tell a session with
    no recorded loss from a response shape it does not recognise — and would have to
    guess, which on this surface means guessing "nothing was lost".
    """
    app = _make_app(_make_pool(rag_stub=AsyncMock()), role="member", company_id="")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    assert resp.json() == {
        "session_id": "s1", "entries": [], "gaps": [],
        "names": [], "vanished": [], "unresolvable_kind": [], "withheld": [],
        # The page's own keys too: a reader that finds no `total_entries` cannot tell a
        # refusal from a page of a session it may not read, and `older_cursor` missing
        # rather than empty reads as "there is more, ask again" — forever.
        "older_cursor": "", "newer_cursor": "", "total_entries": 0,
    }


@pytest.mark.asyncio
async def test_both_knowledge_access_coverage_figures_survive_the_gateway() -> None:
    """This route had NO test of its own until AF-371 — on any hop.

    Its chain is the longest in the program (telemetry → rag-service → gateway → UI),
    and the two coverage figures answer DIFFERENT losses on the same data: raw erased
    afterwards, versus events that never arrived. A hop that forwards one and drops
    the other leaves a reader who sees "nothing is frozen" reading it as "these
    numbers are whole".
    """
    rag = AsyncMock()
    rag.get_knowledge_access_report = AsyncMock(
        return_value=GetKnowledgeAccessReportResponse(
            # `items`, not `entries` — and the wrong name was ACCEPTED. betterproto's
            # generated __init__ takes any keyword and silently keeps none of it, so
            # the fixture fed a field that does not exist and the assertions below
            # still passed against the default. pyright named it; nothing at runtime
            # could, which is the permissive-default class exactly.
            items=[],
            vanished_count=2,
            vanished_access_count=42,
            frozen_days=4,
            days_with_lost_events=3,
        ),
    )
    app = _make_app(_make_pool(rag_stub=rag))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/knowledge-access?project_id=p-1")

    body = resp.json()
    assert resp.status_code == 200, body
    assert body["frozen_days"] == 4
    assert body["days_with_lost_events"] == 3, (
        "the second coverage figure died at the edge — the defect this hop has "
        "already caused four times"
    )


@pytest.mark.asyncio
async def test_knowledge_access_is_authorised_by_the_project_not_the_lens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A denied caller is refused before rag-service is asked anything (AF-86).

    Until 2026-08-26 this route had no project gate at all: it took `project_id`
    from the query string and the only thing between a caller and another
    project's report was the tenant lens on the aggregate ROWS. That lens stops a
    caller only when their company happens not to have read that project — an
    accident, not an authorisation.

    Asserting BOTH halves matters. A 403 alone would pass on a route that refuses
    after fetching the report, which is the shape that leaks through logs and
    timing; the rag stub's await count is what says the refusal came first.
    """
    calls: list[dict] = []

    async def _deny(_pool: object, **kwargs: object) -> bool:
        calls.append(kwargs)
        return False

    monkeypatch.setattr(permission_cache, "check", _deny)

    rag = AsyncMock()
    rag.get_knowledge_access_report = AsyncMock()
    app = _make_app(_make_pool(rag_stub=rag), role="member", company_id="co-1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/knowledge-access?project_id=p-1")

    assert resp.status_code == 403
    rag.get_knowledge_access_report.assert_not_awaited()
    # The gate was asked about the KNOWLEDGE feature of THIS project — the report
    # is that project's knowledge, and the Knowledge page it sits on reads under
    # exactly this pair.
    assert calls and calls[0].get("feature") == "knowledge"
    assert calls[0].get("action") == "view"


@pytest.mark.asyncio
async def test_knowledge_access_reads_the_project_whole_not_the_caller_s_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows are the project's, so the company filter is not the right one.

    `knowledge_access_daily` stamps the company of whoever DID the reading.
    Measured on the live stand 2026-08-26: 1827 of 1905 aggregate entries carry a
    reader company different from the project's own, so filtering by the viewer's
    company showed a member of the company that OWNS `ai_council` **1 entry of
    1618** — a panel reading "nobody reads this project's knowledge".

    The authorisation is the project gate above; what travels to rag-service is
    therefore the wide lens, deliberately and greppably (ADR-065).
    """

    # Grant exactly the pair the route is gated on. A blanket allow would keep
    # this test green after a mistyped feature name in routes/telemetry.py,
    # which is the whole point of the gate above it.
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])

    rag = AsyncMock()
    rag.get_knowledge_access_report = AsyncMock(
        return_value=GetKnowledgeAccessReportResponse(items=[]),
    )
    app = _make_app(_make_pool(rag_stub=rag), role="member", company_id="co-1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/knowledge-access?project_id=p-1")

    assert resp.status_code == 200
    sent = rag.get_knowledge_access_report.await_args.args[0]
    assert sent.scope.all_companies is True, (
        "the caller's company came back as the lens — that filter subtracts reads "
        "of THIS project performed by agents elsewhere"
    )
    # The control: the project is still what narrows the rows. Without it the wide
    # lens would be a wide lens over everything.
    assert sent.project_id == "p-1"


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/funnel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_funnel() -> None:
    stub = AsyncMock()
    stub.get_workflow_funnel = AsyncMock(
        return_value=GetWorkflowFunnelResponse(
            total_sessions=100,
            steps=[
                FunnelStep(name="sessions", reached_count=100, conversion_from_previous=1.0),
                FunnelStep(name="first_search", reached_count=80, conversion_from_previous=0.8),
            ],
        ),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/funnel", params={"project_id": "p1"})

    assert resp.status_code == 200
    data = resp.json()
    assert data["total_sessions"] == 100
    assert len(data["steps"]) == 2


@pytest.mark.asyncio
async def test_the_funnel_s_coverage_number_survives_the_gateway() -> None:
    """The hop where four fields have already died (AF-371).

    The route hand-lists the keys it forwards, and pydantic drops what is not named
    — silently, with no error and no failing test. `dropped_events` is the funnel's
    only statement about how complete its counts are, so losing it here returns the
    under-reported numbers with nothing saying they are under-reported.
    """
    stub = AsyncMock()
    stub.get_workflow_funnel = AsyncMock(
        return_value=GetWorkflowFunnelResponse(
            total_sessions=100, steps=[], dropped_events=41,
        ),
    )
    app = _make_app(_make_pool(telemetry_stub=stub))

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/funnel")

    assert resp.json()["dropped_events"] == 41


@pytest.mark.asyncio
async def test_the_refused_scope_answers_in_the_same_shape() -> None:
    """A caller with no resolvable tenant is answered without calling downstream.

    That branch builds its own dict, so it is where a key silently stops existing —
    and a reader that finds `dropped_events` missing rather than zero cannot tell a
    clean window from a shape it does not recognise.
    """
    app = _make_app(_make_pool(rag_stub=AsyncMock()), role="member", company_id="")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/funnel")

    assert resp.json() == {"total_sessions": 0, "steps": [], "dropped_events": 0}


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/ab-comparison
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_ab_comparison() -> None:
    stub = AsyncMock()
    stub.get_ab_comparison = AsyncMock(
        return_value=GetAbComparisonResponse(
            experiment_id="exp-1",
            metric_name="smells_introduced",
            cohort_a=AbCohortStats(cohort="A", n=50, mean=2.0, median=1.5),
            cohort_b=AbCohortStats(cohort="B", n=50, mean=3.0, median=2.5),
            test_statistic=120.0,
            p_value=0.03,
            is_significant=True,
            test_method="mann_whitney_u",
        ),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get(
            "/api/v1/telemetry/ab-comparison",
            params={"experiment_id": "exp-1", "metric_name": "smells_introduced"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["experiment_id"] == "exp-1"
    assert data["is_significant"] is True
    assert data["cohort_a"]["n"] == 50


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/slowest-tools
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_slowest_tools_returns_ordered_list() -> None:
    stub = AsyncMock()
    stub.get_slowest_tools = AsyncMock(
        return_value=GetSlowestToolsResponse(
            tools=[
                SlowToolEntry(tool_name="search_code", latency_p95_ms=2400, call_count=42),
                SlowToolEntry(tool_name="brief_me_on", latency_p95_ms=1800, call_count=17),
            ],
        ),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get(
            "/api/v1/telemetry/slowest-tools",
            params={"limit": 5},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["window_hours"] == 24
    assert len(data["tools"]) == 2
    assert data["tools"][0]["tool_name"] == "search_code"
    assert data["tools"][0]["latency_p95_ms"] == 2400
    assert data["tools"][0]["call_count"] == 42


@pytest.mark.asyncio
async def test_get_slowest_tools_rejects_out_of_range_limit() -> None:
    """FastAPI's Query(ge=1, le=20) should 422 a limit of 0 or 100."""
    stub = AsyncMock()
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get(
            "/api/v1/telemetry/slowest-tools",
            params={"limit": 100},
        )

    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Error handling — service unavailable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_grpc_failure_returns_503() -> None:
    stub = AsyncMock()
    stub.list_active_sessions = AsyncMock(side_effect=RuntimeError("circuit breaker open"))
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions")

    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_ab_comparison_requires_experiment_id() -> None:
    stub = AsyncMock()
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get(
            "/api/v1/telemetry/ab-comparison",
            params={"metric_name": "smells_introduced"},
        )

    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/v1/telemetry/hook-events
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hook_events_accepts_file_read() -> None:
    stub = AsyncMock()
    stub.record_client_hook_event = AsyncMock(
        return_value=RecordClientHookEventResponse(),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-events",
            json={
                "session_id": "sess-1",
                "event_type": "file_read",
                "payload": {"file_path": "/src/main.py"},
            },
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "accepted"

    stub.record_client_hook_event.assert_awaited_once()
    call_args = stub.record_client_hook_event.call_args[0][0]
    assert call_args.session_id == "sess-1"
    assert call_args.event_type == ClientHookEventType.FILE_READ
    assert call_args.payload == {"file_path": "/src/main.py"}


@pytest.mark.asyncio
async def test_hook_events_forward_the_whole_caller_identity() -> None:
    """Authenticating the request already resolved the caller — forward all of it.

    A SESSION_START hook event is what creates the ``agent_session`` row for an
    interactive client, and nothing downstream fills the row in later (the MCP
    boundary detector never sees such a client). So a field dropped here is
    absent from that session permanently.

    Sending ``user_id`` alone did not fail, it degraded into something
    believable: the sessions list held a UUID it could not render and showed
    the CLIENT ("claude-code") under a column headed User, so a page of
    software names read as a page of people. ``company_id`` going NULL was
    quieter — it is the tenant scope the read paths filter on (ADR-041).
    """
    stub = AsyncMock()
    stub.record_client_hook_event = AsyncMock(
        return_value=RecordClientHookEventResponse(),
    )
    app = _make_app(_make_pool(telemetry_stub=stub), company_id="co-7")

    @app.middleware("http")
    async def _identity(request, call_next):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
        request.state.user_id = "user-7"
        request.state.user_email = "dev@example.com"
        return await call_next(request)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-events",
            json={
                "session_id": "sess-1",
                "event_type": "session_start",
                "payload": {"git_head": "abc1234"},
            },
        )

    assert resp.status_code == 200
    sent = stub.record_client_hook_event.call_args[0][0]
    assert sent.user_id == "user-7"
    assert sent.user_name == "dev@example.com"
    assert sent.company_id == "co-7"


@pytest.mark.asyncio
async def test_hook_events_rejects_unknown_event_type() -> None:
    stub = AsyncMock()
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-events",
            json={"session_id": "sess-1", "event_type": "unknown"},
        )

    assert resp.status_code == 400
    assert "unknown" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_hook_events_grpc_failure_returns_503() -> None:
    stub = AsyncMock()
    stub.record_client_hook_event = AsyncMock(
        side_effect=RuntimeError("circuit breaker open"),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-events",
            json={"session_id": "sess-1", "event_type": "file_edit"},
        )

    assert resp.status_code == 503


@pytest.mark.asyncio
async def test_hook_failure_increments_counter_and_accepts() -> None:
    """POST /hook-failure increments the prom counter and returns 202 always."""
    from api_gateway.routes.telemetry import hook_failures_total

    pool = _make_pool(telemetry_stub=AsyncMock())
    app = _make_app(pool)

    before = hook_failures_total.labels(hook="context", reason="curl_rc_28")._value.get()

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-failure",
            json={"hook": "context", "reason": "curl_rc_28"},
        )

    assert resp.status_code == 200
    assert resp.json() == {"status": "accepted"}
    after = hook_failures_total.labels(hook="context", reason="curl_rc_28")._value.get()
    assert after == before + 1


@pytest.mark.asyncio
async def test_hook_events_sets_user_id_from_request_state() -> None:

    class FakeAuthMiddleware(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):  # type: ignore[override]
            request.state.user_id = "test-user-123"
            return await call_next(request)

    stub = AsyncMock()
    stub.record_client_hook_event = AsyncMock(
        return_value=RecordClientHookEventResponse(),
    )
    pool = _make_pool(telemetry_stub=stub)
    app = _make_app(pool)
    app.add_middleware(FakeAuthMiddleware)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/v1/telemetry/hook-events",
            json={"session_id": "sess-2", "event_type": "session_start"},
        )

    assert resp.status_code == 200
    call_args = stub.record_client_hook_event.call_args[0][0]
    assert call_args.user_id == "test-user-123"


# ---------------------------------------------------------------------------
# GET /api/v1/telemetry/config
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_config_proxies_to_mcp_server() -> None:
    """Config endpoint proxies HTTP GET to mcp-server /config."""
    from unittest.mock import patch  # noqa: PLC0415

    mock_config = {
        "profile": "dev",
        "context": "standalone",
        "modes": [],
        "active_tools": ["list_projects", "explore_entity"],
        "total_registered": 31,
        "active_tool_count": 2,
    }

    mock_response = MagicMock()
    mock_response.json.return_value = mock_config
    mock_response.raise_for_status = MagicMock()

    mock_client_instance = AsyncMock()
    mock_client_instance.get = AsyncMock(return_value=mock_response)
    mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
    mock_client_instance.__aexit__ = AsyncMock(return_value=False)

    pool = _make_pool()
    app = _make_app(pool)

    with patch("api_gateway.routes.telemetry.httpx.AsyncClient", return_value=mock_client_instance):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.get("/api/v1/telemetry/config")

    assert resp.status_code == 200
    data = resp.json()
    assert data["profile"] == "dev"
    assert len(data["active_tools"]) == 2


@pytest.mark.asyncio
async def test_config_returns_503_when_mcp_unavailable() -> None:
    """Config endpoint returns 503 when mcp-server is unreachable."""
    from unittest.mock import patch  # noqa: PLC0415

    mock_client_instance = AsyncMock()
    mock_client_instance.get = AsyncMock(side_effect=ConnectionError("down"))
    mock_client_instance.__aenter__ = AsyncMock(return_value=mock_client_instance)
    mock_client_instance.__aexit__ = AsyncMock(return_value=False)

    pool = _make_pool()
    app = _make_app(pool)

    with patch("api_gateway.routes.telemetry.httpx.AsyncClient", return_value=mock_client_instance):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test",
        ) as client:
            resp = await client.get("/api/v1/telemetry/config")

    assert resp.status_code == 503


# ---------------------------------------------------------------------------
# The feed's names: resolved by rag-service, filtered by this gateway
# ---------------------------------------------------------------------------


def _feed_with_names(*, project: str = "p-1") -> GetSessionFeedResponse:
    """What rag-service answers: rows, and one name per distinct address."""
    return GetSessionFeedResponse(
        session_id="s1",
        entries=[
            TimelineEntry(
                at=Timestamp(seconds=1_700_000_000),
                kind="hook_event",
                label="knowledge_delivered",
                duration_ms=0,
                success=True,
                attributes={"delivered": f"{project}::knowledge/note/habc"},
                address_keys=["delivered"],
            ),
        ],
        names=[
            ResolvedKnowledgeAddress(
                address=f"{project}::knowledge/note/habc",
                fqn=f"{project}::knowledge/note/why-the-worker-exists",
                title="Why the worker exists",
                type="note",
                kind="knowledge",
            ),
        ],
        vanished=[f"{project}::knowledge/decision/hdead"],
        unresolvable_kind=[f"{project}::file/ui/src/App.tsx"],
    )


@pytest.mark.asyncio
async def test_the_feed_arrives_named_from_one_upstream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The names come WITH the rows, and telemetry is not asked by this route at all.

    Until 2026-10-15 this route returned rows only and the browser asked a second endpoint
    for the names — the reader saw the feed redraw itself seconds later. Both halves are
    asserted: the names are in the answer, and the composition is NOT done here (one
    upstream, rag-service, which owns the join).
    """
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(return_value=_feed_with_names())
    telemetry = AsyncMock()
    app = _make_app(
        _make_pool(rag_stub=rag, telemetry_stub=telemetry), role="member", company_id="co-1",
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    body = resp.json()
    assert resp.status_code == 200, body
    assert body["names"] == [
        {
            "address": "p-1::knowledge/note/habc",
            "fqn": "p-1::knowledge/note/why-the-worker-exists",
            "title": "Why the worker exists",
            "type": "note",
            "kind": "knowledge",
        },
    ]
    # Both residuals reach the reader. `vanished` says an entry is gone,
    # `unresolvable_kind` says only that nothing resolves that kind — and a surface given
    # just the first prints a deletion that never happened. This hop has eaten a field of
    # this very report before (`not_knowledge`, 7 856 reads).
    assert body["vanished"] == ["p-1::knowledge/decision/hdead"]
    assert body["unresolvable_kind"] == ["p-1::file/ui/src/App.tsx"]
    assert body["withheld"] == []
    telemetry.get_session_timeline.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_project_the_caller_may_not_read_loses_its_names_not_the_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Authorisation stayed here when the join moved, and it is per project.

    A title is project content, so the same `knowledge:view` check that guarded the old
    resolver endpoint now runs over the names rag returned. What must NOT happen is the
    defect measured on session `760c812d`: one unreadable project blanked every name on
    1 345 rows.
    """
    calls: list[dict] = []

    async def _deny(_pool: object, **kwargs: object) -> bool:
        calls.append(kwargs)
        return False

    monkeypatch.setattr(permission_cache, "check", _deny)
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(return_value=_feed_with_names())
    app = _make_app(_make_pool(rag_stub=rag), role="member", company_id="co-1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    body = resp.json()
    assert resp.status_code == 200, "one unreadable project must not refuse the whole feed"
    assert body["names"] == [], "a title of a project the caller may not read was served"
    assert body["withheld"] == [
        {
            "project_id": "p-1",
            "reason": "no access to this project — an administrator can grant it",
        },
    ]
    # The rows themselves are unaffected: the feed is still readable, just unnamed there.
    assert len(body["entries"]) == 1
    assert calls and calls[0].get("feature") == "knowledge"
    assert calls[0].get("action") == "view"


@pytest.mark.asyncio
async def test_a_deleted_project_says_so_rather_than_claiming_no_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three refusals, three readers — and the one nobody can fix says so.

    A session outlives the projects it names: `760c812d` carries an address of a project
    that has been deleted. "No access" would send the operator to an administrator who has
    nothing to grant.
    """
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(return_value=_feed_with_names(project="gone-1"))
    state = AsyncMock()
    state.get_project = AsyncMock(
        side_effect=GRPCError(GRPCStatus.NOT_FOUND, "Project not found"),
    )
    app = _make_app(
        _make_pool(rag_stub=rag, state_stub=state), role="member", company_id="co-1",
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    body = resp.json()
    assert resp.status_code == 200, body
    assert body["names"] == []
    assert body["withheld"] == [
        {"project_id": "gone-1", "reason": "project no longer exists"},
    ]

# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_project_that_resolved_nothing_is_still_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The case this hop exists for: a DELETED project resolves no names at all.

    Judging only the names that came back leaves its addresses with no verdict, and the feed
    then prints "no longer in the base" for them — blaming the entry for the project's
    absence. Measured on session `760c812d`, whose rows name `a056cbdf`, deleted.
    """
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(
            session_id="s1",
            entries=[
                TimelineEntry(
                    at=Timestamp(seconds=1_700_000_000),
                    kind="hook_event",
                    label="knowledge_delivered",
                    duration_ms=0,
                    success=True,
                    attributes={"delivered": "gone-1::knowledge/note/habc"},
                    address_keys=["delivered"],
                ),
            ],
            # Nothing resolved and nothing named — what a deleted project answers.
            names=[],
            vanished=["gone-1::knowledge/note/habc"],
            projects=["gone-1"],
        ),
    )
    state = AsyncMock()
    state.get_project = AsyncMock(
        side_effect=GRPCError(GRPCStatus.NOT_FOUND, "Project not found"),
    )
    app = _make_app(
        _make_pool(rag_stub=rag, state_stub=state), role="member", company_id="co-1",
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    body = resp.json()
    assert body["withheld"] == [
        {"project_id": "gone-1", "reason": "project no longer exists"},
    ], "a project that resolved nothing got no verdict, so its rows will blame the entry"


@pytest.mark.asyncio
async def test_each_project_is_asked_about_once_not_each_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One authorisation question per project, however many names that project resolved.

    A feed names an entry once per ROW — 1 015 names over four projects on the stand — so a
    check per name is a thousand round trips for four answers. Measured at ~10 s on the feed
    the reader actually opens, which is the whole cost of the page.
    """
    asked: list[str] = []

    async def _count_and_allow(_request: object, project_id: str, **_kw: object) -> None:
        asked.append(project_id)

    monkeypatch.setattr(telemetry_routes, "enforce_project_permission", _count_and_allow)
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(
            session_id="s1",
            entries=[],
            names=[
                ResolvedKnowledgeAddress(
                    address=f"p-{index % 2}::knowledge/note/h{index}",
                    fqn=f"p-{index % 2}::knowledge/note/h{index}",
                    title=f"Entry {index}",
                    type="note",
                    kind="knowledge",
                )
                for index in range(40)
            ],
            projects=["p-0", "p-1"],
        ),
    )
    app = _make_app(_make_pool(rag_stub=rag), role="member", company_id="co-1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    assert len(resp.json()["names"]) == 40
    assert sorted(asked) == ["p-0", "p-1"], (
        f"asked {len(asked)} times for 2 projects — one question per name, not per project"
    )


@pytest.mark.asyncio
async def test_the_page_the_caller_asked_for_reaches_rag_and_comes_back_whole() -> None:
    """The three things a page needs, across the one hop that drops keys silently.

    A reader handed 200 rows of 8 658 with no total and no cursors cannot tell a bounded page
    from a short session, and has no way to ask for the rest — the feed would look complete
    and be a fortieth of itself.
    """
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(
            session_id="s1",
            entries=[],
            older_cursor="1760000000000000:1:7",
            newer_cursor="1760000009000000:0:9",
            total_entries=8_658,
        ),
    )
    app = _make_app(_make_pool(rag_stub=rag), role="admin", company_id="co-1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get(
            "/api/v1/telemetry/sessions/s1/timeline",
            params={"limit": 25, "before": "1760000000000000:1:7"},
        )

    asked = rag.get_session_feed.await_args.args[0]
    assert (asked.limit, asked.before, asked.after) == (25, "1760000000000000:1:7", ""), (
        "the page the caller asked for never reached the service that reads it"
    )
    body = resp.json()
    assert body["older_cursor"] == "1760000000000000:1:7"
    assert body["newer_cursor"] == "1760000009000000:0:9"
    assert body["total_entries"] == 8_658, (
        "a page that does not say how long the session is reads as the whole trail"
    )


@pytest.mark.asyncio
async def test_a_row_carries_its_place_so_the_next_page_can_be_asked_for() -> None:
    rag = AsyncMock()
    rag.get_session_feed = AsyncMock(
        return_value=GetSessionFeedResponse(
            session_id="s1",
            entries=[
                TimelineEntry(
                    at=Timestamp(seconds=1_700_000_000),
                    kind="hook_event",
                    label="file_edit",
                    duration_ms=0,
                    success=True,
                    attributes={},
                    address_keys=[],
                    cursor="1700000000000000:1:42",
                ),
            ],
            total_entries=1,
        ),
    )
    app = _make_app(_make_pool(rag_stub=rag), role="admin", company_id="co-1")

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        resp = await client.get("/api/v1/telemetry/sessions/s1/timeline")

    assert resp.json()["entries"][0]["cursor"] == "1700000000000000:1:42", (
        "the row's place in the order died at this hop, so no page can be asked for from it"
    )
