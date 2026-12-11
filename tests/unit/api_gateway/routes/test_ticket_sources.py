"""Tests for the project ticket-source binding REST surface (ADR-056).

RBAC-gated CRUD + ingest journal, thin-proxy behaviour (sibling of
``test_document_sources``). Routes gate per-route on ``project_feature:tickets``
(reads → ``view``, writes → ``edit``) via ``require_project_permission``, which
also applies the owner/admin bypass and cross-company 404 (pinned in
``test_dependencies``); here we pin the per-route action mapping and the proxy
shape. Built with the prod ``GLOBAL_DEPENDENCIES`` so the UUID edge-guard is
exercised — ``project_id`` is a real UUID.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ProjectTicketSource,
    SetProjectTicketSourceImportSinceResponse,
)
from ai_council_proto.ai_council.ticketing.v1 import ResolveProjectResponse, TicketCount
from api_gateway.authz_cache import permission_cache
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.ticket_sources import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

_PID = "11111111-1111-1111-1111-111111111111"
_BASE = f"/api/v1/projects/{_PID}/ticket-sources"


@dataclass
class _Ts:
    seconds: int = 0


def _Src(**over: Any) -> ProjectTicketSource:  # noqa: N802 — reads as the type it builds
    """A binding as state-service actually emits it.

    Built from the REAL message rather than a hand-written dataclass: a double invented
    here carries whatever its author believed the producer returns, so a field the
    gateway drops (or one the producer does not emit at all) is invisible to every test
    in this module. That is not hypothetical — the previous double predated
    ``status_mapping`` and the projection reading it failed here first, which is the
    cheap half; the expensive half is a double carrying a field the wire does not have.
    """
    fields: dict[str, Any] = {
        "id": "src-1",
        "project_id": _PID,
        "provider": "redmine",
        "base_url": "https://redmine.example",
        "project_identifier": "my-project",
        "owner_id": "owner-1",
        "enabled": True,
        "last_poll_status": "",
        "last_poll_error": "",
        "last_polled_at": Timestamp(seconds=0),
    }
    fields.update(over)
    return ProjectTicketSource(**fields)


@dataclass
class _Project:
    id: str = _PID
    owner_id: str = "owner-1"
    company_id: str = "co-1"  # same as the caller → cross-company 404 off


@dataclass
class _GetProjectResp:
    project: _Project = field(default_factory=_Project)


@dataclass
class _ListResp:
    sources: list[ProjectTicketSource] = field(default_factory=list)


@dataclass
class _AddResp:
    source: ProjectTicketSource = field(default_factory=_Src)


@dataclass
class _DeleteResp:
    deleted: bool = True


@dataclass
class _EnabledResp:
    updated: bool = True


@dataclass
class _Run:
    id: str = "run-1"
    external_id: str = "42"
    ticket_subject: str = "Login is broken"
    status: str = "distilled"
    entries_written: int = 2
    error: str = ""
    started_at: _Ts = field(default_factory=lambda: _Ts(seconds=100))
    finished_at: _Ts = field(default_factory=lambda: _Ts(seconds=200))


@dataclass
class _RunsResp:
    runs: list[_Run] = field(default_factory=list)


@dataclass
class _JsonResp:
    json_payload: str = "{}"


def _Resolved(**over: Any) -> ResolveProjectResponse:  # noqa: N802 — reads as the type it builds
    """ticketing-service's answer, as the real message — see ``_Src`` for why."""
    fields: dict[str, Any] = {"base_url": "https://rm.example", "project_identifier": "example_erp"}
    fields.update(over)
    return ResolveProjectResponse(**fields)


def _make_app(
    *,
    user_id: str = "caller-1",
    user_role: str = "user",
    project_owner: str = "owner-1",
    list_return: _ListResp | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    state = AsyncMock()
    state.get_project = AsyncMock(
        return_value=_GetProjectResp(_Project(owner_id=project_owner)),
    )
    state.list_project_ticket_sources = AsyncMock(return_value=list_return or _ListResp([_Src()]))
    state.add_project_ticket_source = AsyncMock(return_value=_AddResp())
    state.delete_project_ticket_source = AsyncMock(return_value=_DeleteResp())
    state.set_project_ticket_source_enabled = AsyncMock(return_value=_EnabledResp())
    state.list_ticket_ingest_runs = AsyncMock(return_value=_RunsResp([_Run()]))
    state.set_project_ticket_source_status_mapping = AsyncMock(
        return_value=_EnabledResp(),
    )
    state.set_project_ticket_source_import_since = AsyncMock(
        return_value=SetProjectTicketSourceImportSinceResponse(
            updated=True, source=_Src(import_since=Timestamp(seconds=1_782_604_800)),
        ),
    )
    pool.state = state
    graph = AsyncMock()
    graph.list_ticket_statuses = AsyncMock(
        return_value=_JsonResp(
            '{"statuses": [{"status_id": 12, "status": "Отклонён", '
            '"is_closed": true, "tickets": 4}]}',
        ),
    )
    pool.graph = graph
    ticketing = AsyncMock()
    ticketing.resolve_project = AsyncMock(return_value=_Resolved())
    pool.ticketing = ticketing
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = user_id
        request.state.user_role = user_role
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", follow_redirects=False)


@pytest.fixture
def deny_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Force every permission check to DENY and record its kwargs."""
    calls: list[dict[str, Any]] = []

    async def _deny(_pool: object, **kwargs: Any) -> bool:
        calls.append(kwargs)
        return False

    monkeypatch.setattr(permission_cache, "check", _deny)
    return calls


@pytest.fixture
def allow_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grant exactly what these routes gate on (thin-proxy tests focus on shape).

    Not a blanket allow: every other permission question falls through to the
    real lattice, so a gate added to this router later denies and fails loudly.
    """
    stub_permissions(monkeypatch, allow=[("project_feature", "tickets")])


# (method, path, expected_action) — reads gate on tickets:view, writes on
# tickets:edit. Body-less requests: the deny fires before body validation.
_GATE_CASES = [
    ("GET", _BASE, "view"),
    ("GET", f"{_BASE}/src-1/journal", "view"),
    ("POST", _BASE, "edit"),
    ("PATCH", f"{_BASE}/src-1", "edit"),
    ("DELETE", f"{_BASE}/src-1", "edit"),
    # The status vocabulary is a READ of what the project already holds; classifying
    # those statuses is a write that changes what every future distillation is told.
    ("GET", f"{_BASE}/src-1/statuses", "view"),
    ("PUT", f"{_BASE}/src-1/status-mapping", "edit"),
    # Resolving a link asks the tracker under the CALLER's key and is the first half of
    # a bind — the same grant as the bind itself.
    ("GET", f"{_BASE}/resolve", "edit"),
    # Moving the horizon changes what the next sweeps import.
    ("PUT", f"{_BASE}/src-1/import-since", "edit"),
]


@pytest.mark.asyncio
class TestRbacGate:
    @pytest.mark.parametrize(("method", "path", "action"), _GATE_CASES)
    async def test_route_gate_uses_expected_action(
        self, deny_calls: list[dict[str, Any]], method: str, path: str, action: str,
    ) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.request(method, path)
        assert resp.status_code == 403, (method, path, resp.text)
        assert len(deny_calls) == 1
        kw = deny_calls[0]
        assert kw["resource_type"] == "project_feature"
        assert kw["feature"] == "tickets"
        assert kw["action"] == action
        assert kw["scope_id"] == _PID
        assert kw["is_owner"] is False
        pool.state.list_project_ticket_sources.assert_not_awaited()
        pool.state.add_project_ticket_source.assert_not_awaited()

    async def test_owner_flag_reaches_permission_check(
        self, deny_calls: list[dict[str, Any]],
    ) -> None:
        # The owner bypass itself lives inside permission_cache.check (pinned in
        # test_dependencies); here we pin that the gate feeds it is_owner=True.
        app, _ = _make_app(user_id="owner-1", project_owner="owner-1")
        async with await _client(app) as c:
            await c.get(_BASE)
        assert deny_calls[0]["is_owner"] is True

    async def test_admin_flag_reaches_permission_check(
        self, deny_calls: list[dict[str, Any]],
    ) -> None:
        app, _ = _make_app(user_id="someone", user_role="admin")
        async with await _client(app) as c:
            await c.get(_BASE)
        assert deny_calls[0]["is_platform_admin"] is True

    async def test_malformed_project_id_404(self, allow_all: None) -> None:
        # Global UUID edge-guard rejects a non-UUID project id before the handler.
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get("/api/v1/projects/not-a-uuid/ticket-sources")
        assert resp.status_code == 404
        pool.state.list_project_ticket_sources.assert_not_awaited()


@pytest.mark.asyncio
class TestCrud:
    async def test_list_folds_poll_status(self, allow_all: None) -> None:
        app, _ = _make_app(
            list_return=_ListResp([_Src(last_poll_status="OK", last_polled_at=Timestamp(seconds=500))]),
        )
        async with await _client(app) as c:
            resp = await c.get(_BASE)
        assert resp.status_code == 200
        src = resp.json()["sources"][0]
        assert src["project_identifier"] == "my-project"
        assert src["enabled"] is True
        assert src["last_poll_status"] == "OK"
        assert src["last_polled_at"] == 500

    async def test_add_binds_what_redmine_resolved_not_what_was_typed(
        self, allow_all: None,
    ) -> None:
        # One pasted link; the stored base and identifier are the canonical pair
        # ticketing-service resolved against Redmine. owner_id of the binding is the
        # CALLER (their Redmine key drives the poll) — with RBAC gating the caller need
        # not be the project owner.
        app, pool = _make_app(user_id="editor-7", project_owner="owner-1")
        link = "https://rm.example/projects/12/issues?set_filter=1"
        async with await _client(app) as c:
            resp = await c.post(_BASE, json={"provider": "redmine", "project_url": link})
        assert resp.status_code == 200
        resolve = pool.ticketing.resolve_project.await_args.args[0]
        assert resolve.user_id == "editor-7"
        assert resolve.provider == "redmine"
        assert resolve.project_url == link
        req = pool.state.add_project_ticket_source.await_args.args[0]
        assert req.provider == "redmine"
        assert req.owner_id == "editor-7"
        assert req.base_url == "https://rm.example"
        assert req.project_identifier == "example_erp"

    async def test_the_old_two_field_body_is_refused(self, allow_all: None) -> None:
        # The two free-text fields are exactly how the 2026-09-18 binding went wrong.
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                _BASE,
                json={"base_url": "https://rm.example", "project_identifier": "Example_ERP"},
            )
        assert resp.status_code == 422
        pool.state.add_project_ticket_source.assert_not_awaited()

    @pytest.mark.parametrize(
        ("grpc_status", "http_status"),
        [
            (GRPCStatus.INVALID_ARGUMENT, 400),
            (GRPCStatus.NOT_FOUND, 404),
            (GRPCStatus.FAILED_PRECONDITION, 412),
            # A Redmine key that Redmine rejects or restricts is a precondition of the
            # BINDING. It must never surface as 401 (the client would end the Council
            # session) nor as 403 (that is Council's own RBAC answer).
            (GRPCStatus.UNAUTHENTICATED, 412),
            (GRPCStatus.PERMISSION_DENIED, 412),
            (GRPCStatus.UNAVAILABLE, 503),
            (GRPCStatus.UNKNOWN, 500),  # the one table: the server's own failure, not "unavailable"
        ],
    )
    async def test_a_refused_link_answers_with_the_server_s_sentence_and_binds_nothing(
        self, allow_all: None, grpc_status: GRPCStatus, http_status: int,
    ) -> None:
        app, pool = _make_app()
        sentence = f"what ticketing-service said for {grpc_status.name}"
        pool.ticketing.resolve_project.side_effect = GRPCError(grpc_status, sentence)
        async with await _client(app) as c:
            resp = await c.post(
                _BASE, json={"provider": "redmine", "project_url": "https://rm.example/issues/1"},
            )
        assert resp.status_code == http_status
        assert resp.json()["detail"] == sentence
        pool.state.add_project_ticket_source.assert_not_awaited()

    async def test_a_bind_carries_its_tracker_and_its_horizon(self, allow_all: None) -> None:
        app, pool = _make_app()
        pool.ticketing.resolve_project.return_value = _Resolved(
            base_url="https://api.github.com", project_identifier="keycloak/keycloak",
        )
        async with await _client(app) as c:
            resp = await c.post(_BASE, json={
                "provider": "github", "project_url": "https://github.com/keycloak/keycloak",
                "import_since": 1_782_604_800,
            })
        assert resp.status_code == 200
        assert pool.ticketing.resolve_project.await_args.args[0].provider == "github"
        req = pool.state.add_project_ticket_source.await_args.args[0]
        assert (req.provider, req.project_identifier) == ("github", "keycloak/keycloak")
        assert req.import_since.seconds == 1_782_604_800

    async def test_a_bind_with_no_horizon_imports_the_whole_history(self, allow_all: None) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            await c.post(_BASE, json={"provider": "redmine", "project_url": "https://rm.example/projects/x"})
        assert pool.state.add_project_ticket_source.await_args.args[0].import_since.seconds == 0

    async def test_a_bind_that_does_not_name_its_tracker_is_refused(self, allow_all: None) -> None:
        """Two trackers now: a default would bind a GitHub link as a Redmine project."""
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(_BASE, json={"project_url": "https://github.com/keycloak/keycloak"})
        assert resp.status_code == 422
        pool.ticketing.resolve_project.assert_not_awaited()

    async def test_a_binding_the_project_cannot_hold_is_a_conflict_with_its_reason(
        self, allow_all: None,
    ) -> None:
        app, pool = _make_app()
        reason = "this project already reads Redmine tickets ('northwind-dwh' at https://rm.example)"
        pool.state.add_project_ticket_source.side_effect = GRPCError(
            GRPCStatus.FAILED_PRECONDITION, reason,
        )
        async with await _client(app) as c:
            resp = await c.post(
                _BASE, json={"provider": "github", "project_url": "https://github.com/a/b"},
            )
        assert resp.status_code == 409
        assert resp.json()["detail"] == reason

    async def test_delete(self, allow_all: None) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.delete(f"{_BASE}/src-1")
        assert resp.status_code == 200
        assert resp.json() == {"deleted": True}
        pool.state.delete_project_ticket_source.assert_awaited_once()

    async def test_patch_toggle_enabled(self, allow_all: None) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.patch(f"{_BASE}/src-1", json={"enabled": False})
        assert resp.status_code == 200
        assert resp.json() == {"updated": True}
        req = pool.state.set_project_ticket_source_enabled.await_args.args[0]
        assert req.id == "src-1"
        assert req.enabled is False


@pytest.mark.asyncio
class TestTheHorizon:
    """ADR-174: how far back a binding imports, chosen from counts the tracker gave."""

    async def test_a_link_is_resolved_with_a_count_per_horizon(self, allow_all: None) -> None:
        app, pool = _make_app()
        pool.ticketing.resolve_project.return_value = _Resolved(
            base_url="https://api.github.com", project_identifier="keycloak/keycloak",
            counts=[
                TicketCount(since=Timestamp(seconds=1_787_875_200), tickets=1177, known=True),
                TicketCount(since=Timestamp(), tickets=0, known=False),
            ],
        )
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/resolve", params=[
                ("provider", "github"), ("url", "https://github.com/keycloak/keycloak"),
                ("since", "1787875200"), ("since", "0"),
            ])
        assert resp.status_code == 200
        assert resp.json() == {
            "base_url": "https://api.github.com",
            "project_identifier": "keycloak/keycloak",
            # An unknown count is null, never 0 — 0 would read as "nothing to import".
            "counts": [{"since": 1_787_875_200, "tickets": 1177}, {"since": None, "tickets": None}],
        }
        req = pool.ticketing.resolve_project.await_args.args[0]
        assert (req.user_id, req.provider) == ("caller-1", "github")
        assert [ts.seconds for ts in req.count_since] == [1_787_875_200, 0]
        pool.state.add_project_ticket_source.assert_not_awaited()

    async def test_a_refused_link_is_refused_the_way_a_bind_refuses_it(
        self, allow_all: None,
    ) -> None:
        app, pool = _make_app()
        pool.ticketing.resolve_project.side_effect = GRPCError(
            GRPCStatus.UNAUTHENTICATED, "GitHub rejected the token",
        )
        async with await _client(app) as c:
            resp = await c.get(
                f"{_BASE}/resolve", params={"provider": "github", "url": "https://github.com/a/b"},
            )
        assert resp.status_code == 412  # never 401: that would end the Council session
        assert resp.json()["detail"] == "GitHub rejected the token"

    async def test_the_horizon_is_moved_and_the_binding_comes_back_as_stored(
        self, allow_all: None,
    ) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.put(f"{_BASE}/src-1/import-since", json={"import_since": 1_782_604_800})
        assert resp.status_code == 200
        assert resp.json()["import_since"] == 1_782_604_800
        req = pool.state.set_project_ticket_source_import_since.await_args.args[0]
        assert (req.id, req.import_since.seconds) == ("src-1", 1_782_604_800)

    async def test_the_whole_history_is_a_horizon_too(self, allow_all: None) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.put(f"{_BASE}/src-1/import-since", json={"import_since": None})
        assert resp.status_code == 200
        assert pool.state.set_project_ticket_source_import_since.await_args.args[0].import_since.seconds == 0

    async def test_a_binding_gone_between_the_check_and_the_write_is_404(
        self, allow_all: None,
    ) -> None:
        app, pool = _make_app()
        pool.state.set_project_ticket_source_import_since.return_value = (
            SetProjectTicketSourceImportSinceResponse(updated=False)
        )
        async with await _client(app) as c:
            resp = await c.put(f"{_BASE}/src-1/import-since", json={"import_since": None})
        assert resp.status_code == 404

    async def test_the_listing_carries_the_horizon_and_the_backlog(self, allow_all: None) -> None:
        app, _ = _make_app(list_return=_ListResp([
            _Src(id="a", import_since=Timestamp(seconds=1_782_604_800),
                 records_total=4, records_distilled=1, records_pending=2,
                 records_to_reread=3),
            _Src(id="b"),
        ]))
        async with await _client(app) as c:
            resp = await c.get(_BASE)
        by_id = {s["id"]: s for s in resp.json()["sources"]}
        assert by_id["a"]["import_since"] == 1_782_604_800
        assert (by_id["a"]["records_total"], by_id["a"]["records_distilled"],
                by_id["a"]["records_pending"]) == (4, 1, 2)
        # What an older reading of the tracker wrote and the sweep reads again (ADR-173).
        assert by_id["a"]["records_to_reread"] == 3
        assert by_id["b"]["records_to_reread"] is None
        # Not counted is null, and no horizon is the whole history — neither is a zero.
        assert by_id["b"]["import_since"] is None
        assert by_id["b"]["records_total"] is None


@pytest.mark.asyncio
class TestBindingScope:
    """Per-binding routes must reject a source_id from another project (IDOR)."""

    @pytest.mark.parametrize(
        ("method", "path", "proxy"),
        [
            ("GET", f"{_BASE}/foreign-src/journal", "list_ticket_ingest_runs"),
            ("PATCH", f"{_BASE}/foreign-src", "set_project_ticket_source_enabled"),
            ("DELETE", f"{_BASE}/foreign-src", "delete_project_ticket_source"),
        ],
    )
    async def test_foreign_source_id_404(
        self, allow_all: None, method: str, path: str, proxy: str,
    ) -> None:
        # The project's bindings contain only src-1 — foreign-src belongs to some
        # other project, so the route must 404 before touching the proxy RPC.
        app, pool = _make_app(list_return=_ListResp([_Src(id="src-1")]))
        async with await _client(app) as c:
            resp = await c.request(
                method, path, json={"enabled": False} if method == "PATCH" else None,
            )
        assert resp.status_code == 404, (method, path, resp.text)
        getattr(pool.state, proxy).assert_not_awaited()


@pytest.mark.asyncio
class TestJournal:
    async def test_lists_journal(self, allow_all: None) -> None:
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/src-1/journal")
        assert resp.status_code == 200
        run = resp.json()["runs"][0]
        assert run["status"] == "distilled"
        assert run["entries_written"] == 2
        assert run["external_id"] == "42"
        req = pool.state.list_ticket_ingest_runs.await_args.args[0]
        assert req.source_id == "src-1"


class TestStatusClassification:
    """The operator's per-binding status mapping crosses the gateway (ADR-112).

    Two directions, both load-bearing. Outward: the stored mapping must reach the editor,
    or the form opens empty over a classification that exists and the operator re-enters
    it. Inward: state-service's refusal names the offending status id, and that sentence
    is the whole value of validating there — a 503 with "internal error" would send the
    person back to the form with nothing to fix.
    """

    @pytest.mark.asyncio
    async def test_the_stored_mapping_reaches_the_editor(self, allow_all: None) -> None:
        app, _ = _make_app(
            project_owner="caller-1",
            list_return=_ListResp([_Src(status_mapping='{"12": "rejected"}')]),
        )

        async with await _client(app) as c:
            resp = await c.get(_BASE)

        assert resp.status_code == 200
        assert resp.json()["sources"][0]["status_mapping"] == {"12": "rejected"}

    @pytest.mark.asyncio
    async def test_a_binding_that_classified_nothing_reads_as_nothing(
        self, allow_all: None,
    ) -> None:
        """THE CONTROL: without it, a projection that always returned `{"12": "rejected"}`
        would pass the test above."""
        app, _ = _make_app(project_owner="caller-1", list_return=_ListResp([_Src()]))

        async with await _client(app) as c:
            resp = await c.get(_BASE)

        assert resp.json()["sources"][0]["status_mapping"] == {}

    @pytest.mark.asyncio
    async def test_an_unreadable_stored_mapping_does_not_take_the_page_down(
        self, allow_all: None,
    ) -> None:
        app, _ = _make_app(
            project_owner="caller-1",
            list_return=_ListResp([_Src(status_mapping="{not json")]),
        )

        async with await _client(app) as c:
            resp = await c.get(_BASE)

        assert resp.status_code == 200
        assert resp.json()["sources"][0]["status_mapping"] == {}

    @pytest.mark.asyncio
    async def test_saving_sends_the_whole_mapping_as_json(self, allow_all: None) -> None:
        app, pool = _make_app(project_owner="caller-1")

        async with await _client(app) as c:
            resp = await c.put(
                f"{_BASE}/src-1/status-mapping",
                json={"status_mapping": {"12": "rejected", "9": "awaiting_acceptance"}},
            )

        assert resp.status_code == 200
        sent = pool.state.set_project_ticket_source_status_mapping.await_args.args[0]
        assert sent.id == "src-1"
        assert json.loads(sent.status_mapping) == {
            "12": "rejected", "9": "awaiting_acceptance",
        }

    @pytest.mark.asyncio
    async def test_clearing_the_mapping_is_a_call_not_a_skip(self, allow_all: None) -> None:
        """Un-classifying every status returns the binding to the tracker's own answer,
        so an empty object must travel rather than be optimised away."""
        app, pool = _make_app(project_owner="caller-1")

        async with await _client(app) as c:
            resp = await c.put(
                f"{_BASE}/src-1/status-mapping", json={"status_mapping": {}},
            )

        assert resp.status_code == 200
        sent = pool.state.set_project_ticket_source_status_mapping.await_args.args[0]
        assert json.loads(sent.status_mapping) == {}

    @pytest.mark.asyncio
    async def test_a_refused_mapping_comes_back_as_400_with_the_reason(
        self, allow_all: None,
    ) -> None:
        app, pool = _make_app(project_owner="caller-1")
        pool.state.set_project_ticket_source_status_mapping = AsyncMock(
            side_effect=GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "'finished' is not a state (status id 5); the states are open, "
                "awaiting_acceptance, done, rejected",
            ),
        )

        async with await _client(app) as c:
            resp = await c.put(
                f"{_BASE}/src-1/status-mapping",
                json={"status_mapping": {"5": "finished"}},
            )

        assert resp.status_code == 400
        assert "status id 5" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_the_vocabulary_comes_from_the_tickets_the_project_holds(
        self, allow_all: None,
    ) -> None:
        app, pool = _make_app(project_owner="caller-1")

        async with await _client(app) as c:
            resp = await c.get(f"{_BASE}/src-1/statuses")

        assert resp.status_code == 200
        rows = resp.json()["statuses"]
        assert rows[0]["status_id"] == 12
        assert rows[0]["status"] == "Отклонён"
        asked = pool.graph.list_ticket_statuses.await_args.args[0]
        # The PROVIDER, not the binding UUID: `:Ticket.source_id` carries the provider
        # kind (ADR-056), so asking by UUID matches nothing and answers "no statuses" —
        # a silence indistinguishable from an unsynced source. Measured on the stand.
        assert (asked.project_id, asked.source_id) == (_PID, "redmine")

    @pytest.mark.asyncio
    async def test_a_binding_of_another_project_is_not_reachable(
        self, allow_all: None,
    ) -> None:
        """Both new routes address a bare source_id, so both inherit the existence check
        the journal and toggle already carry — otherwise a caller authorized on their own
        project could classify, or read, any binding in the install."""
        app, _ = _make_app(project_owner="caller-1", list_return=_ListResp([]))

        async with await _client(app) as c:
            statuses = await c.get(f"{_BASE}/other/statuses")
            saved = await c.put(
                f"{_BASE}/other/status-mapping", json={"status_mapping": {}},
            )

        assert statuses.status_code == 404
        assert saved.status_code == 404
