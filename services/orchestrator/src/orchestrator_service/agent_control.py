"""Control frames addressed to a LIVE runner, dispatched straight to the agent.

Why this is not a Temporal signal
---------------------------------

``AnswerQuestion`` / ``AnswerPermission`` / ``CancelTurn`` hand ONE frame to the
runner currently executing ``prompt_request_id``.  They read no workflow state,
they produce no workflow decision, and their whole value is the answer to
"did the runner hear it?".

They used to travel as Temporal signals.  A signal is one-way by construction:
the workflow's handler dispatched the frame, read the agent's verdict, and had
nowhere to return it — so the orchestrator answered the caller the only thing it
could know at signal time, "the workflow accepted this", under the name
``delivered``.  On 2026-08-20 a person answered a question card on task
836b87d2 whose runner had been dead since the 18th: the agent replied
``delivered=false`` ("no active runner — late reply ignored"), that verdict died
inside the signal handler, the HTTP call returned 200, the card turned green,
and nothing ever happened.  The path had no way to be honest.

So the frame goes straight to agent-gateway from the servicer and the agent's
own verdict is what comes back.  This is the same shape rag-service already uses
for every synchronous agent op (``dispatch_push``, ``dispatch_commit``,
``dispatch_get_diff``); the turn dispatch itself (``RunPrompt``) stays on
Temporal, where it belongs — it is long-lived work, not a frame.

Reading the verdict honestly
----------------------------

:class:`DeliveryOutcome` splits "nobody was listening" from "we could not tell",
and the split is load-bearing rather than cosmetic — it decides whether a caller
may turn an undelivered answer into a fresh turn:

* ``NO_LISTENER`` is minted ONLY from an agent reply that says so.  The agent
  looked in its runner registry and found nothing (or the runner itself said
  nobody was waiting).  Nothing is running, so a fresh turn cannot collide.
* everything else — a refusal from agent-gateway, a transport failure, a
  deadline, an agent-side handler error — is ``UNREACHABLE``.  The runner may be
  alive and parked on that very question: an agent that restarts REATTACHES to
  its in-flight turns, so "no agent connected right now" is not proof its runner
  died.  Starting a fresh turn on that verdict would put a second worker into
  the same stand.

This mirrors ``AgentDispatchNeverStarted`` vs ``AgentDispatchLost`` on the
turn-dispatch path (``activities/dispatch_agent.py``) — same question, same
answer, one layer down.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from ai_council_proto.ai_council.agent.v1 import RpcRequest, RpcResponse
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_proto.ai_council.orchestrator.v1 import DeliveryOutcome
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

# How long agent-gateway may wait for the agent to answer one control frame.
#
# A person is holding an HTTP request open behind this, so it is deliberately
# far tighter than a turn's budget: handing a frame to a registered runner is
# an in-process lookup plus a queue put.  Anything that takes longer than this
# is not "slow", it is "not going to happen".
#
# The transport deadline is derived from it via ``deadline_for_budget`` (the
# project's MUST for any RPC carrying its own budget), which floors at the
# generic 120 s.  That is intentional and harmless: the GATEWAY's own timeout
# fires first, so the caller gets the gateway's specific error rather than a
# bare transport DEADLINE_EXCEEDED, and the HTTP request still returns in
# ~20 s worst case.
CONTROL_OP_BUDGET_SECONDS: Final[int] = 20

# Task statuses in which no runner can exist any more, so a control frame has
# nothing to reach.  Everything else is asked rather than assumed — deciding
# from a status that a runner is gone is exactly the guess this module exists
# to stop making.
_TERMINAL_TASK_STATUSES: Final[frozenset[str]] = frozenset(
    {"completed", "abandoned", "archived", "deleted"},
)


@dataclass(frozen=True)
class ControlOutcome:
    """What became of one control frame, and why in words.

    ``detail`` is empty on ``DELIVERED`` and non-empty on every other outcome:
    it is the sentence a person eventually reads, so "" would leave the UI
    inventing its own explanation.
    """

    outcome: DeliveryOutcome
    detail: str = ""

    @property
    def delivered(self) -> bool:
        # ``==``: betterproto coerces enum fields to plain ints on construction.
        return self.outcome == DeliveryOutcome.DELIVERED


class _SupportsDispatchToAgent(Protocol):
    """Subset of ``AgentGatewayServiceStub`` this module depends on.

    Narrow on purpose, and duplicated from the rag-service dispatch helpers
    rather than lifted into a shared module — same reason they duplicate it
    from each other: a test double for one op should not have to satisfy the
    whole gateway surface.
    """

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None,
    ) -> DispatchToAgentResponse: ...


AgentStubFactory = Callable[[], _SupportsDispatchToAgent]


def task_gone(detail: str) -> ControlOutcome:
    """The task cannot be running anything — no dispatch was attempted."""
    return ControlOutcome(DeliveryOutcome.TASK_GONE, detail)


def is_terminal_task_status(status: str) -> bool:
    """True when ``status`` rules out a live runner for this task."""
    return status in _TERMINAL_TASK_STATUSES


async def dispatch_control_op(
    *,
    vm_id: str,
    rpc_request_json: str,
    expected_branch: str,
    verdict_field: str = "delivered",
    agent_stub_factory: AgentStubFactory | None = None,
) -> ControlOutcome:
    """Hand one control frame to the agent on ``vm_id``; report what it said.

    ``expected_branch`` is the ``RpcResponse.payload`` oneof branch this op
    answers under (``"answer_question"``, …).  It is checked rather than
    assumed: betterproto RAISES on access to a non-selected oneof member, so an
    agent build that does not know this op — or a mismatched reply — would blow
    up the caller instead of degrading to an honest "could not tell".

    ``verdict_field`` is the boolean on that branch meaning "the runner had it".
    It is a parameter and not a constant because the ops do not agree on a name:
    the answer ops say ``delivered``, ``CancelTurn`` says ``was_running``.  A
    hardcoded ``delivered`` would read every cancel as "nobody was listening" —
    silently, since a missing attribute is indistinguishable from a false one.

    Never raises for a failed dispatch.  Every failure mode is a
    :class:`ControlOutcome` the caller can act on; letting a transport error
    escape here would put the caller back to guessing, which is the defect this
    module fixes.
    """
    if not vm_id:
        return task_gone("this task has no workspace VM assigned")

    # ``RpcRequest()`` bare is rejected by betterproto's oneof validator, so the
    # instance-method ``from_json`` never gets to run — build from the decoded
    # mapping instead (same trap documented in ``activities/dispatch_agent.py``).
    request = RpcRequest.from_dict(json.loads(rpc_request_json))
    factory = agent_stub_factory or _one_shot_agent_stub
    try:
        resp = await factory().dispatch_to_agent(
            DispatchToAgentRequest(
                vm_id=vm_id,
                rpc_request=request,
                timeout_seconds=CONTROL_OP_BUDGET_SECONDS,
            ),
            timeout=deadline_for_budget(CONTROL_OP_BUDGET_SECONDS),
        )
    except GRPCError as exc:
        # Includes agent-gateway's FAILED_PRECONDITION ("no agent connected for
        # vm_id"). That is NOT proof the runner died: an agent that restarts
        # reattaches to its in-flight turns, so the turn may well still be
        # parked on this very question. Unknown, therefore UNREACHABLE.
        detail = exc.message or exc.status.name
        logger.info(
            "control op refused by agent-gateway (vm_id=%s, branch=%s): %s",
            vm_id, expected_branch, detail,
        )
        return ControlOutcome(DeliveryOutcome.UNREACHABLE, detail)
    except Exception as exc:  # noqa: BLE001 — transport, deadline, reset
        detail = str(exc) or type(exc).__name__
        logger.warning(
            "control op could not reach the agent (vm_id=%s, branch=%s): %s",
            vm_id, expected_branch, detail,
        )
        return ControlOutcome(DeliveryOutcome.UNREACHABLE, detail)

    return _read_verdict(
        resp.rpc_response,
        expected_branch=expected_branch,
        verdict_field=verdict_field,
    )


def _read_verdict(
    rpc_response: RpcResponse,
    *,
    expected_branch: str,
    verdict_field: str,
) -> ControlOutcome:
    """Turn the agent's reply into a verdict, defensively.

    An agent-side ``error`` is UNREACHABLE, not NO_LISTENER, and the difference
    matters: ``runner.answer_question raised`` means a runner EXISTS and the
    frame bounced off it. Reading that as "nobody was listening" would let a
    caller start a second worker beside a live one.
    """
    if rpc_response.error:
        return ControlOutcome(DeliveryOutcome.UNREACHABLE, rpc_response.error)
    branch = (getattr(rpc_response, "_group_current", {}) or {}).get("payload")
    if branch != expected_branch:
        return ControlOutcome(
            DeliveryOutcome.UNREACHABLE,
            f"the agent answered with {branch or 'nothing'} instead of "
            f"{expected_branch}",
        )
    payload = getattr(rpc_response, expected_branch, None)
    if payload is None:
        return ControlOutcome(
            DeliveryOutcome.UNREACHABLE,
            f"the agent's {expected_branch} reply was empty",
        )
    verdict = getattr(payload, verdict_field, None)
    if verdict is None:
        return ControlOutcome(
            DeliveryOutcome.UNREACHABLE,
            f"the agent's {expected_branch} reply carries no "
            f"{verdict_field} verdict",
        )
    if verdict:
        return ControlOutcome(DeliveryOutcome.DELIVERED)
    # The one verdict the AGENT produced: it looked, and nothing was waiting.
    return ControlOutcome(
        DeliveryOutcome.NO_LISTENER,
        "the workspace agent has no runner executing this turn any more",
    )


def _one_shot_agent_stub() -> _SupportsDispatchToAgent:
    """Channel + stub as locals, closed after the single call."""
    return _OneShotAgentStub()


class _OneShotAgentStub:
    """T31 locals-only pattern — channel + stub never on self."""

    async def dispatch_to_agent(
        self,
        request: DispatchToAgentRequest,
        *,
        timeout: float | None,
    ) -> DispatchToAgentResponse:
        return await one_shot_call(
            AgentGatewayServiceStub,
            settings.agent_gateway_host,
            lambda stub: stub.dispatch_to_agent(request),
            timeout=timeout,
        )


__all__ = [
    "CONTROL_OP_BUDGET_SECONDS",
    "AgentStubFactory",
    "ControlOutcome",
    "dispatch_control_op",
    "is_terminal_task_status",
    "task_gone",
]
