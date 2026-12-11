"""Council → agent dispatch wrapper for the ``RunPreCommitCheck`` op
(T8.2.d.2.d, ADR-035).

Mirrors ``dispatch_commit``:
  1. Validate inputs locally (saves a round-trip on empty vm_id/task_id/command).
  2. Build ``DispatchToAgentRequest{vm_id, RpcRequest{run_precommit_check=…}}``.
  3. Await agent-gateway, return a ``PreCommitCheckResult``.

A non-zero ``exit_code`` is a NORMAL RESULT (lint/test findings), returned in
``PreCommitCheckResult`` — NOT raised. Only local validation, a non-empty
agent ``RpcResponse.error`` (spawn/validation failure), or a transport failure
raise ``PreCommitCheckDispatchError``.

Default timeout is generous (300s): test suites can be slow. The api-gateway
endpoint is the operator-facing bound; the linter path is fast, the test path
is the reason for the headroom.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.agent.v1 import (
    RpcRequest,
    RunPreCommitCheckRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import PRECOMMIT_CHECK_BUDGET_SECONDS
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


# The agent enforces its own 300s wall-clock bound on the command and always
# returns a result (a timeout becomes exit 124). The shared budget (360s)
# outlives that bound, and the transport deadline is DERIVED from the budget
# (deadline_for_budget) so Council waits for the agent's bounded result
# rather than giving up first and leaving the result orphaned.


@dataclass(frozen=True)
class PreCommitCheckResult:
    """Successful agent-side check run — exit code + combined output.

    A non-zero ``exit_code`` is a valid result (findings), not a failure.
    """

    exit_code: int
    output: str


class PreCommitCheckDispatchError(RuntimeError):
    """Raised when the RunPreCommitCheck dispatch FAILS (distinct from a
    command that ran and exited non-zero).

    Covers local validation, a non-empty agent ``RpcResponse.error``
    (couldn't spawn the shell / validation), and transport failures. The
    rag-service servicer maps this → UNAVAILABLE (api-gateway 503).
    """


class _SupportsDispatchToAgent(Protocol):
    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        # No default. The request carries its own budget, so the caller MUST
        # decide the transport deadline (`deadline_for_budget(budget)`, or an
        # explicit None meaning "no deadline"). A default here would silently
        # answer that question for whoever forgets to.
        timeout: float | None,
    ) -> DispatchToAgentResponse: ...


AgentStubFactory = Callable[[], _SupportsDispatchToAgent]


async def dispatch_run_precommit_check(
    *,
    vm_id: str,
    task_id: str,
    command: str,
    timeout_seconds: float = float(PRECOMMIT_CHECK_BUDGET_SECONDS),
    agent_stub_factory: AgentStubFactory | None = None,
) -> PreCommitCheckResult:
    """Dispatch a RunPreCommitCheck to the agent on ``vm_id``.

    Returns the check's exit code + output. Raises
    ``PreCommitCheckDispatchError`` on local validation, an agent-reported
    spawn/validation error, or a transport failure.
    """
    if not vm_id:
        msg = "vm_id is required"
        raise PreCommitCheckDispatchError(msg)
    if not task_id:
        msg = "task_id is required"
        raise PreCommitCheckDispatchError(msg)
    if not command or not command.strip():
        msg = "command is required"
        raise PreCommitCheckDispatchError(msg)

    request = DispatchToAgentRequest(
        vm_id=vm_id,
        rpc_request=RpcRequest(
            request_id=uuid.uuid4().hex,
            run_pre_commit_check=RunPreCommitCheckRequest(
                task_id=task_id,
                command=command,
            ),
        ),
        timeout_seconds=int(timeout_seconds),
    )

    factory = agent_stub_factory or _default_agent_stub_factory
    stub = factory()
    try:
        response = await stub.dispatch_to_agent(
            request, timeout=deadline_for_budget(timeout_seconds),
        )
    except GRPCError as exc:
        status_name = exc.status.name if exc.status is not None else "UNKNOWN"
        msg = f"agent-gateway dispatch failed ({status_name}): {exc.message or exc}"
        raise PreCommitCheckDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"agent-gateway dispatch raised: {exc}"
        raise PreCommitCheckDispatchError(msg) from exc

    rpc_response = response.rpc_response
    if rpc_response.error:
        # Agent-side spawn / validation failure — distinct from a command
        # that ran and exited non-zero (which has no error + carries exit_code).
        raise PreCommitCheckDispatchError(rpc_response.error)

    payload = rpc_response.run_pre_commit_check
    if payload is None:
        msg = (
            "agent-gateway returned empty run_precommit_check response without "
            "error — agent contract violation"
        )
        raise PreCommitCheckDispatchError(msg)
    return PreCommitCheckResult(
        exit_code=payload.exit_code,
        output=payload.output,
    )


def _default_agent_stub_factory() -> _SupportsDispatchToAgent:
    """Production stub source — short-lived channel per single RPC."""
    return _OneShotAgentStub()


class _OneShotAgentStub:
    """Open channel on each RPC, close on completion. Channel + stub live in
    the per-call frame, never on ``self`` (the latter races under concurrent
    calls)."""

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None,
    ) -> DispatchToAgentResponse:
        # The deadline goes on the STUB, never on the call: betterproto reads a
        # per-call `timeout=None` as "inherit the stub's default", so the one
        # spelling that means "no deadline at all" works only here
        # (post-mortem 836b87d2 / b3e3e78c — every armed turn went out with
        # grpc-timeout: 120s and died at 119 s, fourteen times).
        return await one_shot_call(
            AgentGatewayServiceStub,
            settings.agent_gateway_host,
            lambda stub: stub.dispatch_to_agent(request),
            timeout=timeout,
        )
