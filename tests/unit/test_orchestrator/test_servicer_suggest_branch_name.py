"""``OrchestratorServiceImpl.suggest_branch_name``.

The second RPC in this service that waits for its workflow, and the only one
ferrying a one-shot LLM generation to the host ``agent-job-worker``. The
behaviour worth pinning: a bounded wait that ANSWERS with the name, an empty
title rejected before any workflow starts, a budget overrun raised (not a
``still_running`` partial — a stale draft is worthless), and the activity's own
cause surfaced on failure instead of Temporal's wrapper.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.orchestrator.v1 import SuggestBranchNameRequest
from ai_council_shared.agent_budgets import SUGGEST_BRANCH_NAME_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from orchestrator_service import verdict_wait
from orchestrator_service.servicer import OrchestratorServiceImpl
from orchestrator_service.workflows.out_of_band import OUT_OF_BAND_PICKUP_BUDGET
from orchestrator_service.workflows.suggest_branch_name import (
    SuggestBranchNameInput,
    SuggestBranchNameWorkflow,
)


def _servicer_awaiting(
    result: Any,
) -> tuple[OrchestratorServiceImpl, MagicMock]:
    """Servicer whose workflow handle resolves via ``result`` (a coroutine fn)."""
    handle = MagicMock()
    handle.result = result
    client = MagicMock()
    client.start_workflow = AsyncMock(return_value=handle)
    return OrchestratorServiceImpl(temporal_client=client), client  # type: ignore[arg-type]


def _servicer(branch_name: str) -> tuple[OrchestratorServiceImpl, MagicMock]:
    return _servicer_awaiting(AsyncMock(return_value=branch_name))


class TestSuggestBranchName:
    pytestmark = pytest.mark.asyncio

    async def test_it_answers_with_the_drafted_name(self) -> None:
        servicer, client = _servicer("feature/add-oauth-login")

        resp = await servicer.suggest_branch_name(
            SuggestBranchNameRequest(task_title="Add OAuth login", timeout_seconds=5),
        )

        assert resp.branch_name == "feature/add-oauth-login"
        assert client.start_workflow.await_args.args[0] == SuggestBranchNameWorkflow.run

    async def test_title_is_trimmed_and_threaded_with_user(self) -> None:
        servicer, client = _servicer("feature/x")

        await servicer.suggest_branch_name(
            SuggestBranchNameRequest(
                task_title="  Add OAuth login  ", user_id="user-1", timeout_seconds=5,
            ),
        )

        inp = client.start_workflow.await_args.args[1]
        assert isinstance(inp, SuggestBranchNameInput)
        assert inp.task_title == "Add OAuth login"
        assert inp.user_id == "user-1"

    async def test_each_click_gets_a_unique_workflow_id(self) -> None:
        """Every press is an independent generation — never a re-attach to an
        in-flight run (unlike the branch sweep's deterministic id)."""
        servicer, client = _servicer("feature/x")

        await servicer.suggest_branch_name(
            SuggestBranchNameRequest(task_title="a", timeout_seconds=5),
        )
        first = client.start_workflow.await_args.kwargs["id"]
        await servicer.suggest_branch_name(
            SuggestBranchNameRequest(task_title="b", timeout_seconds=5),
        )
        second = client.start_workflow.await_args.kwargs["id"]

        assert first.startswith("suggest-branch-")
        assert second.startswith("suggest-branch-")
        assert first != second

    async def test_empty_title_is_rejected_before_any_workflow(self) -> None:
        servicer, client = _servicer("feature/x")
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.suggest_branch_name(SuggestBranchNameRequest())
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        client.start_workflow.assert_not_awaited()

    async def test_whitespace_only_title_is_rejected(self) -> None:
        servicer, client = _servicer("feature/x")
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.suggest_branch_name(
                SuggestBranchNameRequest(task_title="   \n\t "),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        client.start_workflow.assert_not_awaited()

    async def test_outliving_the_budget_raises_unavailable(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A branch-name draft that outlived its budget is a failed click — the
        operator retries. Unlike the branch sweep there is no ``still_running``
        answer, because a half-finished name is useless to the dialog.

        The verdict window is cut to keep this test fast: with a workflow that
        answers nothing, the RPC spends the budget AND the window, and the real
        window is seconds. Its actual size is pinned below, by the relation it
        has to hold rather than by its number.
        """
        monkeypatch.setattr(verdict_wait, "VERDICT_GRACE_S", 0.05)

        async def _never() -> str:
            await asyncio.sleep(3600)
            raise AssertionError("unreachable")

        servicer, _client = _servicer_awaiting(_never)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.suggest_branch_name(
                SuggestBranchNameRequest(task_title="Add OAuth login", timeout_seconds=1),
            )
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        assert "timed out" in (exc.value.message or "")

    async def test_a_verdict_the_workflow_already_holds_beats_our_own_patience(
        self,
    ) -> None:
        """Our budget expiring is not the worker's verdict, and here the worker's
        verdict exists.

        The dispatch bounds pickup at ``OUT_OF_BAND_PICKUP_BUDGET`` (60 s) and
        this RPC's default budget is the SAME 60 s, so when nobody polls the host
        queue the workflow fails at the instant our own patience runs out.
        Whichever clock wins decides what the person reads — and the workflow's
        sentence names the worker and how to start it, while ours names only a
        clock.

        Measured live 2026-09-16 with the host worker stopped: smoke leg 15d read
        ``branch-name generation timed out — try again`` and the cause was
        discarded one hop from the person it was written for.
        """
        wrapper = Exception("Activity task failed")
        wrapper.__cause__ = RuntimeError(
            "no agent-job-worker took run_suggest_branch_name within 60 s — the "
            "host agent-job-worker is not running; start it on the Council host",
        )
        asked = 0

        async def _verdict_lands_just_after_the_budget() -> str:
            nonlocal asked
            asked += 1
            if asked == 1:
                # Outlives the caller's budget: the pickup timeout has not been
                # turned into a workflow failure yet at the moment we give up.
                await asyncio.sleep(3600)
            raise wrapper

        servicer, _client = _servicer_awaiting(_verdict_lands_just_after_the_budget)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.suggest_branch_name(
                SuggestBranchNameRequest(
                    task_title="Add OAuth login", timeout_seconds=1,
                ),
            )

        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        message = exc.value.message or ""
        assert "agent-job-worker is not running" in message, (
            "the RPC reported its own timeout while the workflow already held a "
            "verdict naming the worker — the cause dies one hop from the dialog"
        )
        assert "timed out — try again" not in message

    async def test_activity_failure_surfaces_its_own_cause(self) -> None:
        """Temporal wraps the activity's raise ("Activity task failed"); the
        dialog needs the activity's actual sentence, not the wrapper."""
        cause = RuntimeError("agent run timed out")
        wrapper = Exception("Activity task failed")
        wrapper.__cause__ = cause
        servicer, _client = _servicer_awaiting(AsyncMock(side_effect=wrapper))

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.suggest_branch_name(
                SuggestBranchNameRequest(task_title="Add OAuth login", timeout_seconds=5),
            )
        assert exc.value.status == grpclib.const.Status.UNAVAILABLE
        message = exc.value.message or ""
        assert "agent run timed out" in message
        assert "Activity task failed" not in message

    async def test_a_zero_budget_means_server_picks(self) -> None:
        """proto3 cannot tell an unset field from a literal 0 — the server must
        apply its own default rather than treat the call as instantly expired."""
        started = asyncio.Event()

        async def _fast() -> str:
            started.set()
            return "feature/x"

        servicer, _client = _servicer_awaiting(_fast)

        resp = await servicer.suggest_branch_name(
            SuggestBranchNameRequest(task_title="Add OAuth login"),
        )

        assert started.is_set()
        assert resp.branch_name == "feature/x"


class TestTheVerdictWindowStaysBetweenItsNeighbours:
    """The window is bounded on BOTH sides, and neither bound is its number.

    Pinned as relations because the numbers move: every clock on this path
    derives from ``SUGGEST_BRANCH_NAME_BUDGET_SECONDS``, so raising that budget
    must not silently invalidate either side.
    """

    def test_the_caller_s_deadline_still_fires_last(self) -> None:
        """Otherwise the dialog reads a bare DEADLINE_EXCEEDED from its own
        transport instead of the sentence this service prepared for it — the
        window would have bought nothing."""
        budget = float(SUGGEST_BRANCH_NAME_BUDGET_SECONDS)
        deadline = deadline_for_budget(budget)
        assert deadline is not None, (
            "a budgeted call with no transport deadline has nothing above it, so "
            "nothing bounds the window this test is about"
        )
        assert budget + verdict_wait.VERDICT_GRACE_S < deadline, (
            "the verdict window pushes this RPC past the transport deadline the "
            "route derives from the same budget; the caller's own timer would "
            "fire first and the cause would die at the last hop"
        )

    def test_the_pickup_verdict_is_reachable_within_the_window(self) -> None:
        """The window exists for ONE verdict: a job nobody took. That verdict is
        minted at the pickup bound, so it has to be available by the time our own
        budget expires — otherwise five seconds of waiting collect nothing."""
        assert OUT_OF_BAND_PICKUP_BUDGET.total_seconds() <= float(
            SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
        ), (
            "the pickup bound now outlives this RPC's budget, so an unreached "
            "job has not failed yet when the verdict window opens — the window "
            "needs to cover the difference, not a handful of seconds"
        )


class TestSuggestBranchNameAudit:
    """``user_id`` is documented as the audit trail — pin that it is actually
    recorded on every outcome, and that the task title (PII) never rides along.
    A field whose stated purpose it never performs is a lie, not a feature."""

    pytestmark = pytest.mark.asyncio

    async def test_success_records_user_not_title(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        async def _ok() -> str:
            return "feature/x"

        servicer, _client = _servicer_awaiting(_ok)
        with caplog.at_level("INFO"):
            await servicer.suggest_branch_name(
                SuggestBranchNameRequest(
                    task_title="Add OAuth login", user_id="user-42",
                ),
            )
        text = caplog.text
        assert "user=user-42" in text
        assert "Add OAuth login" not in text

    async def test_failure_records_user_not_title(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        servicer, _client = _servicer_awaiting(
            AsyncMock(side_effect=RuntimeError("agent run timed out")),
        )
        with caplog.at_level("WARNING"), pytest.raises(grpclib.GRPCError):
            await servicer.suggest_branch_name(
                SuggestBranchNameRequest(
                    task_title="Add OAuth login", user_id="user-42",
                    timeout_seconds=5,
                ),
            )
        text = caplog.text
        assert "user=user-42" in text
        assert "Add OAuth login" not in text
