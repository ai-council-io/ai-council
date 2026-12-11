"""The RPCs that ask the host processes something on a person's behalf (RN-1.0).

A class of its own, mixed into `servicer.OrchestratorServiceImpl` rather than written in it: that
class stands past the size limits (`tests/size_ratchet_baseline.json`), and a new RPC does not make
it longer. The state-service's `ConnectionRpcs` is the same shape.
"""
from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

import grpclib
import grpclib.const
from ai_council_proto.ai_council.orchestrator.v1 import (
    CheckClaudeConnectionRequest,
    CheckClaudeConnectionResponse,
)
from ai_council_shared.agent_budgets import CONNECTION_CHECK_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import ConnectionCheckResult
from temporalio.client import Client, WorkflowHandle

from orchestrator_service.config import settings
from orchestrator_service.failure_messages import activity_reason
from orchestrator_service.verdict_wait import await_verdict
from orchestrator_service.workflows.claude_connection_check import (
    ClaudeConnectionCheckInput,
    ClaudeConnectionCheckWorkflow,
)

logger = logging.getLogger(__name__)

#: The host process whose ``claude`` the check asks — the one that serves the agent-jobs queue.
CHECKED_PROCESS = "agent-job-worker"


class HostCheckRpcs:
    """«Check now»: one connection check through the host worker's ``claude``."""

    _client: Client

    async def check_claude_connection(
        self,
        check_claude_connection_request: CheckClaudeConnectionRequest,
    ) -> CheckClaudeConnectionResponse:
        """Ask the model once through the host worker and answer with what came back.

        A model that did not answer is a verdict in the response. UNAVAILABLE means the check
        itself could not run, and carries why (`_await_check`). Every press is its own check —
        the id is unique, never a re-attach to one in flight.
        """
        req = check_claude_connection_request
        budget = float(req.timeout_seconds or CONNECTION_CHECK_BUDGET_SECONDS)
        workflow_id = f"claude-connection-check-{uuid4().hex}"
        handle = await self._client.start_workflow(
            ClaudeConnectionCheckWorkflow.run,
            ClaudeConnectionCheckInput(user_id=req.user_id),
            id=workflow_id,
            task_queue=settings.task_queue,
        )
        result = await _await_check(handle, budget, f"{workflow_id}, user={req.user_id}")
        logger.info("CheckClaudeConnection: %s (%s, user=%s)", result.verdict, workflow_id, req.user_id)
        return _response(result)


async def _await_check(
    handle: WorkflowHandle[Any, ConnectionCheckResult], budget: float, audit: str,
) -> ConnectionCheckResult:
    """The workflow's verdict, or UNAVAILABLE carrying why the check could not run.

    The workflow's own sentence wins when it has one — a job nobody took names the worker and how
    to start it (`verdict_wait`); only a check still working when the window closes is told by
    the budget.
    """
    try:
        return await await_verdict(handle, budget)
    except TimeoutError:
        logger.info("CheckClaudeConnection outlived its %.0fs budget (%s)", budget, audit)
        raise grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE,
            f"the connection check did not finish within its {budget:.0f} s — the host "
            f"{CHECKED_PROCESS} took it and has not answered; press again, and if it "
            f"repeats, read that process's log",
        ) from None
    except Exception as exc:
        reason = activity_reason(exc)
        logger.warning("CheckClaudeConnection could not run (%s): %s", audit, reason)
        raise grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, f"the connection check could not run: {reason}",
        ) from exc


def _response(result: ConnectionCheckResult) -> CheckClaudeConnectionResponse:
    return CheckClaudeConnectionResponse(
        verdict=result.verdict,
        reason=result.reason,
        answered_by=list(result.answered_by),
        base_url=result.base_url,
        cli_version=result.cli_version,
        cli_version_problem=result.cli_version_problem,
        seconds=result.seconds,
        process=CHECKED_PROCESS,
    )
