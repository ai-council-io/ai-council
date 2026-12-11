"""A task's budget is caps per kind of token, checked before each turn (owner decision 2026-10-28).

The spend side is the real proto `GetTaskTokenSummaryResponse` — what state-service answers — never a
dataclass written here: a fake could carry a figure the producer never sends.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.orchestrator.v1 import SubmitUserPromptRequest
from ai_council_proto.ai_council.state.v1 import GetTaskTokenSummaryResponse
from api_gateway.schemas.tasks import CreateTaskRequest
from api_gateway.task_submit import (
    CAP_KINDS,
    BudgetExceededError,
    check_budget,
    parse_token_caps,
    submit_task_prompt,
)
from grpclib import GRPCError
from grpclib import Status as GrpcStatus
from pydantic import ValidationError

TASK = "11111111-1111-4111-8111-111111111111"


@dataclass
class _Task:
    backend_config_json: str = "{}"


@dataclass
class _GetTaskResp:
    task: _Task = field(default_factory=_Task)


def _pool(caps: dict[str, int] | None, summary: GetTaskTokenSummaryResponse | None = None, *,
          summary_exc: BaseException | None = None, task_exc: BaseException | None = None) -> MagicMock:
    config = {"provider": "claude-code"} | ({"token_caps": caps} if caps is not None else {})
    pool = MagicMock()
    pool.state.get_task = AsyncMock(return_value=_GetTaskResp(_Task(json.dumps(config))), side_effect=task_exc)
    pool.state.get_task_token_summary = AsyncMock(
        return_value=summary or GetTaskTokenSummaryResponse(), side_effect=summary_exc)
    pool.orchestrator.submit_user_prompt = AsyncMock(return_value=MagicMock(prompt_request_id="prid-1"))
    return pool


def test_a_cap_names_only_a_kind_the_summary_sums() -> None:
    """The kinds are read off the proto the gate compares against: a cap on a kind state-service does not
    sum would never be reached."""
    summed = {f.name for f in dataclasses.fields(GetTaskTokenSummaryResponse)} - {
        "turns_with_tokens", "turns_without_tokens"}
    assert set(CAP_KINDS) == summed


class TestParseTokenCaps:
    def test_a_cap_per_kind_any_of_them_left_out(self) -> None:
        assert parse_token_caps({"output_tokens": 100_000, "cache_read_tokens": 5_000_000}) == {
            "output_tokens": 100_000, "cache_read_tokens": 5_000_000}
        assert parse_token_caps(None) == {}
        assert parse_token_caps({}) == {}

    @pytest.mark.parametrize("caps", [
        {"output": 10},                      # a kind the summary does not have
        {"output_tokens": 0},                 # zero is no cap, and saying it is one is a mistake
        {"output_tokens": -5},
        {"output_tokens": True},              # a JSON boolean is not a count
        {"output_tokens": 1.5},               # tokens are whole
        {"output_tokens": "100"},
        ["output_tokens"],
    ])
    def test_a_cap_that_cannot_mean_a_limit_is_refused_by_name(self, caps: object) -> None:
        with pytest.raises(ValueError, match="token_caps"):
            parse_token_caps(caps)

    def test_the_new_task_request_refuses_it_before_the_task_exists(self) -> None:
        base = {"project_id": "p", "vm_id": "v", "branch": "main"}
        with pytest.raises(ValidationError, match="token_caps"):
            CreateTaskRequest(**base, backend_config={"token_caps": {"output": 10}})
        ok = CreateTaskRequest(**base, backend_config={"model": "m", "token_caps": {"output_tokens": 10}})
        assert ok.backend_config["token_caps"] == {"output_tokens": 10}

    def test_a_dollar_cap_is_refused_and_names_what_replaced_it(self) -> None:
        # Nothing reads it and migration 082 removed the stored ones: accepted, it would be a limit
        # the person believes the task has.
        base = {"project_id": "p", "vm_id": "v", "branch": "main"}
        with pytest.raises(ValidationError, match=r"budget_usd_cap.*token_caps"):
            CreateTaskRequest(**base, backend_config={"model": "m", "budget_usd_cap": 5.0})


@pytest.mark.asyncio
class TestCheckBudget:
    async def test_no_caps_asks_nothing(self) -> None:
        pool = _pool(None)
        assert await check_budget(pool, TASK) is None
        pool.state.get_task_token_summary.assert_not_awaited()

    async def test_under_every_cap_lets_the_turn_go(self) -> None:
        pool = _pool({"output_tokens": 1000, "input_tokens": 50},
                     GetTaskTokenSummaryResponse(output_tokens=999, input_tokens=49, cache_read_tokens=10**9))
        assert await check_budget(pool, TASK) is None

    async def test_a_reached_cap_refuses_and_names_only_the_kinds_reached(self) -> None:
        pool = _pool({"output_tokens": 1000, "input_tokens": 50},
                     GetTaskTokenSummaryResponse(output_tokens=1000, input_tokens=10, turns_with_tokens=3))
        refusal = await check_budget(pool, TASK)
        assert isinstance(refusal, BudgetExceededError)
        assert [(r.kind, r.cap, r.spent) for r in refusal.reached] == [("output_tokens", 1000, 1000)]
        assert "output 1,000 of 1,000" in str(refusal) and "input" not in str(refusal)

    async def test_turns_nobody_measured_are_named_never_counted_as_zero(self) -> None:
        """A client too old to report a turn's own tokens leaves the sums a lower bound: the refusal says
        how many turns it could not count, so "reached at 1,000" is not read as the whole spend."""
        pool = _pool({"output_tokens": 1000},
                     GetTaskTokenSummaryResponse(output_tokens=1500, turns_with_tokens=2, turns_without_tokens=3))
        refusal = await check_budget(pool, TASK)
        assert refusal is not None and refusal.turns_without_tokens == 3
        assert "3 turns reported no tokens" in str(refusal)

    async def test_a_state_service_failure_lets_the_turn_go(self) -> None:
        down = GRPCError(GrpcStatus.UNAVAILABLE, "down")
        assert await check_budget(_pool({"output_tokens": 1}, summary_exc=down), TASK) is None
        assert await check_budget(_pool({"output_tokens": 1}, task_exc=down), TASK) is None


@pytest.mark.asyncio
class TestSubmit:
    async def test_a_refused_turn_is_never_submitted(self) -> None:
        pool = _pool({"output_tokens": 10}, GetTaskTokenSummaryResponse(output_tokens=10))
        with pytest.raises(BudgetExceededError):
            await submit_task_prompt(pool, TASK, "go on", [])
        pool.orchestrator.submit_user_prompt.assert_not_awaited()

    async def test_an_allowed_turn_carries_no_dollar_allowance(self) -> None:
        pool = _pool({"output_tokens": 10}, GetTaskTokenSummaryResponse(output_tokens=1))
        assert await submit_task_prompt(pool, TASK, "go on", ["a.txt"]) == "prid-1"
        (req,), _ = pool.orchestrator.submit_user_prompt.await_args
        assert (req.task_id, req.message, req.attachment_paths) == (TASK, "go on", ["a.txt"])
        assert "max_budget_usd" not in {f.name for f in dataclasses.fields(SubmitUserPromptRequest)}


def _route_app(caps: dict[str, int] | None, summary: GetTaskTokenSummaryResponse, *, owner: str = "user-1"):  # noqa: ANN202
    from api_gateway.routes.tasks import router
    from fastapi import FastAPI, Request

    pool = _pool(caps, summary)
    pool.state.get_task.return_value.task.user_id = owner
    app = FastAPI()
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN202
        request.state.user_id = "user-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


@pytest.mark.asyncio
class TestTheReadoutTheTaskPageShows:
    """The page's meter reads the summary the gate judges by — not a sum over the transcript it has
    loaded, which on a long task is a window and would read "under the cap" after the gate refused."""

    async def test_every_figure_and_the_caps_the_gate_reads(self) -> None:
        from httpx import ASGITransport, AsyncClient

        summary = GetTaskTokenSummaryResponse(output_tokens=1500, cache_read_tokens=9, turns_with_tokens=2,
                                              turns_without_tokens=1)
        app, pool = _route_app({"output_tokens": 1000}, summary)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(f"/api/v1/tasks/{TASK}/token-summary")
        assert resp.status_code == 200
        body = resp.json()
        produced = {f.name for f in dataclasses.fields(GetTaskTokenSummaryResponse)}
        assert produced <= set(body), "every figure the summary carries reaches the page"
        assert (body["output_tokens"], body["turns_without_tokens"]) == (1500, 1)
        assert body["token_caps"] == {"output_tokens": 1000}
        pool.state.get_task_token_summary.assert_awaited_once()

    async def test_another_users_task_is_not_found(self) -> None:
        from httpx import ASGITransport, AsyncClient

        app, pool = _route_app(None, GetTaskTokenSummaryResponse(), owner="someone-else")
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get(f"/api/v1/tasks/{TASK}/token-summary")
        assert resp.status_code == 404
        pool.state.get_task_token_summary.assert_not_awaited()
