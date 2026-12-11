"""``CheckClaudeConnection`` — the RPC behind «Check now» on System health (RN-1.0).

A model that did not answer is a VERDICT in the response; only a check that could not run is
UNAVAILABLE, and then with the workflow's own sentence (a job nobody took names the worker), not
the RPC's clock. The wait shares `verdict_wait` with `SuggestBranchName`, so the relations that keep
the workflow's sentence on the screen are pinned here for this budget too.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import CheckClaudeConnectionRequest
from ai_council_shared.agent_budgets import CONNECTION_CHECK_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import ConnectionCheckResult
from ai_council_shared.grpc_client import deadline_for_budget
from orchestrator_service import verdict_wait
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.claude_connection_check import (
    ClaudeConnectionCheckInput,
    ClaudeConnectionCheckWorkflow,
)
from orchestrator_service.workflows.out_of_band import OUT_OF_BAND_PICKUP_BUDGET
from temporalio.exceptions import ApplicationError


def _servicer_awaiting(result: Any) -> tuple[OrchestratorServiceImpl, MagicMock]:  # noqa: ANN401
    handle = MagicMock()
    handle.result = result
    client = MagicMock()
    client.start_workflow = AsyncMock(return_value=handle)
    return OrchestratorServiceImpl(temporal_client=client), client  # type: ignore[arg-type]


def _answered() -> ConnectionCheckResult:
    return ConnectionCheckResult(
        verdict="answered", answered_by=["gpt-5-codex"], base_url="http://proxy.corp:8317",
        cli_version="2.1.281 (Claude Code)", seconds=2.25,
    )


class TestCheckClaudeConnection:
    pytestmark = pytest.mark.asyncio

    async def test_the_verdict_comes_back_field_by_field(self) -> None:
        servicer, client = _servicer_awaiting(AsyncMock(return_value=_answered()))

        resp = await servicer.check_claude_connection(
            CheckClaudeConnectionRequest(user_id="admin-1", timeout_seconds=5),
        )

        assert resp.verdict == "answered"
        assert resp.answered_by == ["gpt-5-codex"]
        assert resp.base_url == "http://proxy.corp:8317"
        assert resp.cli_version == "2.1.281 (Claude Code)"
        assert resp.seconds == pytest.approx(2.25)
        assert resp.process == "agent-job-worker"
        assert client.start_workflow.await_args.args[0] == ClaudeConnectionCheckWorkflow.run
        inp = client.start_workflow.await_args.args[1]
        assert isinstance(inp, ClaudeConnectionCheckInput)
        assert inp.user_id == "admin-1"

    async def test_a_model_that_did_not_answer_is_a_verdict_not_an_error(self) -> None:
        servicer, _client = _servicer_awaiting(AsyncMock(return_value=ConnectionCheckResult(
            verdict="not_answered", reason="API Error: 401 invalid token",
            cli_version_problem="claude --version exited 1: boom",
        )))

        resp = await servicer.check_claude_connection(
            CheckClaudeConnectionRequest(timeout_seconds=5),
        )

        assert resp.verdict == "not_answered"
        assert resp.reason == "API Error: 401 invalid token"
        assert resp.cli_version_problem == "claude --version exited 1: boom"

    async def test_every_press_is_its_own_check(self) -> None:
        servicer, client = _servicer_awaiting(AsyncMock(return_value=_answered()))

        await servicer.check_claude_connection(CheckClaudeConnectionRequest(timeout_seconds=5))
        first = client.start_workflow.await_args.kwargs["id"]
        await servicer.check_claude_connection(CheckClaudeConnectionRequest(timeout_seconds=5))
        second = client.start_workflow.await_args.kwargs["id"]

        assert first.startswith("claude-connection-check-")
        assert first != second

    async def test_a_check_nobody_took_names_the_worker_not_a_clock(self) -> None:
        servicer, _client = _servicer_awaiting(AsyncMock(side_effect=ApplicationError(
            "no agent-job-worker took run_claude_connection_check within 60 s — the host "
            "agent-job-worker is not running", type="OutOfBandUnreached",
        )))

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.check_claude_connection(
                CheckClaudeConnectionRequest(timeout_seconds=5),
            )

        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        assert "agent-job-worker is not running" in (exc.value.message or "")

    async def test_a_check_that_outlived_its_budget_says_so(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(verdict_wait, "VERDICT_GRACE_S", 0.05)

        async def _never() -> ConnectionCheckResult:
            await asyncio.sleep(3600)
            raise AssertionError("unreachable")

        servicer, _client = _servicer_awaiting(_never)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.check_claude_connection(
                CheckClaudeConnectionRequest(timeout_seconds=1),
            )

        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        assert "1 s" in (exc.value.message or "")

    async def test_a_zero_budget_means_server_picks(self) -> None:
        servicer, _client = _servicer_awaiting(AsyncMock(return_value=_answered()))

        resp = await servicer.check_claude_connection(CheckClaudeConnectionRequest())

        assert resp.verdict == "answered"


class TestTheVerdictWindowFitsThisBudget:
    """The same two relations `SuggestBranchName` pins, for the check's own budget."""

    def test_the_caller_s_deadline_still_fires_last(self) -> None:
        budget = float(CONNECTION_CHECK_BUDGET_SECONDS)
        deadline = deadline_for_budget(budget)
        assert deadline is not None
        assert budget + verdict_wait.VERDICT_GRACE_S < deadline

    def test_the_pickup_verdict_is_reachable_within_the_window(self) -> None:
        assert OUT_OF_BAND_PICKUP_BUDGET.total_seconds() <= float(CONNECTION_CHECK_BUDGET_SECONDS)
