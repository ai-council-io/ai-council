"""The computers a hooks install reports from, through the gateway (HK-7.4, HK-D11).

Who a request acts for comes from the gateway's own authentication, never from the body; reporting
one's computer is not gated (like one's own profile); listing one's own needs Profile · View,
removing one Profile · Edit; every person's computers are the platform administrator's only. The
state-service answers are the real proto messages, so a field the route forgets fails here.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    DeleteHookMachineResponse,
    HookMachine,
    HookMachineAgent,
    HookMachineFunction,
    HookMachineReport,
    ListHookMachinesResponse,
    ReportHookMachineResponse,
)
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.hook_machines import admin_router, list_every_machine, router
from fastapi import APIRouter, FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

MACHINE = str(uuid.uuid4())
#: What the installer says of Cursor's hooks level (HK-D14): installed, and not checked in a live Cursor.
UNCHECKED = "hooks: built from Cursor's documentation"
#: One of Council's functions in Codex, as the computer's program judged it (HK-7.11).
PARTLY = {"id": "activity", "name": "Session activity in Council", "what": "Council records it.",
          "state": "partly", "why": ["agent-telemetry hook (without session-end): no end"]}


def _machine(problems: list[str]) -> HookMachine:
    return HookMachine(
        report=HookMachineReport(
            machine_id=MACHINE, platform="Linux riscv64", os_name="NixOS 24.05",
            program="unavailable: there is no build for this platform (Linux riscv64)",
            problems=problems, council_version="c" * 64,
            built_at="2026-12-10T20:27:00Z", working_copy="abc1234, with uncommitted changes",
            program_stale=True,
            agents=[HookMachineAgent(id="codex", name="Codex CLI", installed=["mcp"], missing=["hooks: no program"],
                                     functions=[HookMachineFunction(**PARTLY)]),
                    HookMachineAgent(id="cursor", name="Cursor", installed=["hooks", "mcp"],
                                     not_checked_live=[UNCHECKED])],
        ),
        user_id="user-1", user_name="Ivan Petrov", user_email="ivan@example.test",
        first_seen_at=Timestamp(seconds=1_763_400_000), reported_at=Timestamp(seconds=1_763_460_000),
        silent=True, silent_after_hours=72,
    )


def _app(*, role: str = "user") -> tuple[FastAPI, Any]:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    state = AsyncMock()
    state.report_hook_machine = AsyncMock(return_value=ReportHookMachineResponse(
        machine=_machine(["the hook program cannot run on this machine"]), first_report=True))
    state.list_hook_machines = AsyncMock(return_value=ListHookMachinesResponse(machines=[_machine([])]))
    state.delete_hook_machine = AsyncMock(return_value=DeleteHookMachineResponse())
    app.state.grpc_pool = MagicMock(state=state)

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        request.state.company_id = "co-1"
        request.state.user_role = role
        return await call_next(request)

    app.include_router(router)
    app.include_router(admin_router)
    return app, state


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


_BODY = {
    "platform": "Linux riscv64", "os_name": "NixOS 24.05",
    "program": "unavailable: there is no build for this platform (Linux riscv64)",
    "problems": ["the hook program cannot run on this machine"],
    "council_version": "", "built_at": "2026-12-10T20:27:00Z",
    "working_copy": "", "program_stale": False,
    "agents": [{"id": "codex", "name": "Codex CLI", "installed": ["mcp"], "missing": ["hooks: no program"],
                "functions": [PARTLY]},
               {"id": "cursor", "name": "Cursor", "installed": ["hooks", "mcp"], "missing": [],
                "not_checked_live": [UNCHECKED]}],
}


class TestReport:
    async def test_a_report_acts_for_the_authenticated_person_and_needs_no_permission(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, allow=[], is_platform_admin_bypass=False)
        app, state = _app()
        async with await _client(app) as c:
            answer = await c.put(f"/api/v1/profile/machines/{MACHINE}", json={**_BODY, "user_id": "someone-else"})

        assert answer.status_code == 200, answer.text
        sent = state.report_hook_machine.await_args.args[0]
        assert (sent.user_id, sent.company_id, sent.report.machine_id) == ("user-1", "co-1", MACHINE)
        assert sent.report.agents[0].missing == ["hooks: no program"]
        assert sent.report.agents[1].not_checked_live == [UNCHECKED], "the level not checked live crosses to state"
        assert sent.report.agents[0].not_checked_live == []
        body = answer.json()
        assert body["machine"]["agents"][1]["not_checked_live"] == [UNCHECKED], "and comes back to the computer"
        assert body["first_report"] is True and body["machine"]["fully_working"] is False
        assert body["machine"]["owner_name"] == "Ivan Petrov"
        assert sent.report.agents[0].functions == [HookMachineFunction(**PARTLY)], "the functions cross to state"
        assert body["machine"]["agents"][0]["functions"] == [PARTLY], "and come back"
        assert (body["machine"]["silent"], body["machine"]["silent_after_hours"]) == (True, 72)
        # Which build of the hook program computed these numbers (HK-7.50): it crosses to state and
        # comes back, so the screen can say it.
        assert (sent.report.built_at, sent.report.working_copy, sent.report.program_stale) == (
            "2026-12-10T20:27:00Z", "", False)
        assert (body["machine"]["built_at"], body["machine"]["working_copy"],
                body["machine"]["program_stale"]) == ("2026-12-10T20:27:00Z", "abc1234, with uncommitted changes", True)

    async def test_a_computer_id_that_is_no_uuid_is_not_found(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, allow=[])
        app, state = _app()
        async with await _client(app) as c:
            answer = await c.put("/api/v1/profile/machines/laptop-of-ivan", json=_BODY)
        assert answer.status_code == 404
        state.report_hook_machine.assert_not_awaited()

    async def test_a_report_past_the_bound_is_refused_before_state(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, allow=[])
        app, state = _app()
        async with await _client(app) as c:
            answer = await c.put(f"/api/v1/profile/machines/{MACHINE}", json={**_BODY, "problems": ["x"] * 65})
        assert answer.status_code == 422
        state.report_hook_machine.assert_not_awaited()


class TestOwnComputers:
    async def test_listing_ones_own_needs_profile_view_and_asks_for_the_caller(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, allow=[("settings", "profile")], is_platform_admin_bypass=False)
        app, state = _app()
        async with await _client(app) as c:
            answer = await c.get("/api/v1/profile/machines")

        assert answer.status_code == 200, answer.text
        assert state.list_hook_machines.await_args.args[0].user_id == "user-1"
        (machine,) = answer.json()["machines"]
        assert machine["fully_working"] is True and machine["reported_at"]
        cursor = machine["agents"][1]
        said = (cursor["installed"], cursor["missing"], cursor["not_checked_live"])
        assert said == (["hooks", "mcp"], [], [UNCHECKED])

    async def test_without_profile_view_the_listing_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, allow=[], is_platform_admin_bypass=False)
        app, state = _app()
        async with await _client(app) as c:
            answer = await c.get("/api/v1/profile/machines")
        assert answer.status_code == 403
        state.list_hook_machines.assert_not_awaited()

    async def test_removing_another_persons_computer_answers_the_servers_not_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, allow=[("settings", "profile")], is_platform_admin_bypass=False)
        app, state = _app()
        state.delete_hook_machine.side_effect = grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, f"No computer {MACHINE} of yours is known to Council")
        async with await _client(app) as c:
            answer = await c.delete(f"/api/v1/profile/machines/{MACHINE}")
        assert answer.status_code == 404
        assert "of yours" in answer.json()["detail"]
        assert state.delete_hook_machine.await_args.args[0].user_id == "user-1"


class TestEveryComputer:
    async def test_only_the_platform_administrator_sees_everyones(self, monkeypatch: pytest.MonkeyPatch) -> None:
        stub_permissions(monkeypatch, allow=[("settings", "profile")])
        app, state = _app(role="user")
        async with await _client(app) as c:
            refused = await c.get("/api/v1/admin/system-health/machines")
        admin_app, admin_state = _app(role="admin")
        async with await _client(admin_app) as c:
            allowed = await c.get("/api/v1/admin/system-health/machines")

        assert refused.status_code == 403
        state.list_hook_machines.assert_not_awaited()
        assert allowed.status_code == 200, allowed.text
        sent = admin_state.list_hook_machines.await_args.args[0]
        assert sent.scope.all_companies is True and not sent.user_id

    async def test_the_route_refuses_a_non_admin_even_off_the_admin_router(self) -> None:
        """The router's platform-admin guard is not the route's only one: mounted where no router
        guards it, the route still refuses before it mints the every-company lens."""
        app, state = _app(role="user")
        unguarded = APIRouter()
        unguarded.add_api_route("/elsewhere/machines", list_every_machine, methods=["GET"])
        app.include_router(unguarded)
        async with await _client(app) as c:
            refused = await c.get("/elsewhere/machines")

        assert refused.status_code == 403, refused.text
        state.list_hook_machines.assert_not_awaited()
