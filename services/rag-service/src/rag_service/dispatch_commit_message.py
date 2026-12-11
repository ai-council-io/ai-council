"""Council-side dispatch helper for SuggestCommitMessage (T8.2.b.2).

Wraps a single ``AgentGatewayService.DispatchToAgent`` round-trip that
ships a ``SuggestCommitMessage`` op to the council-agent on the
developer's VM (T8.2.a). Council-side responsibilities here:

  1. Stamp a fresh ``request_id`` (uuid4) on the inner ``RpcRequest``
     so the agent-gateway's ``InFlightRegistry`` can correlate the
     terminal response back to this caller.
  2. Drop the assembled prompt + provider + model + budget into the
     ``suggest_commit_message`` oneof branch. The budget copy inside
     the inner request is what the agent enforces around the runner
     spawn (gateway never inspects the oneof payload).
  3. Carry the shared application budget
     (``agent_budgets.SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS``) in
     ``DispatchToAgentRequest.timeout_seconds`` and derive the unary
     transport deadline from it via ``deadline_for_budget`` — the
     gateway's ``wait_for`` must fire first so this caller receives the
     server's specific error instead of a bare ``DEADLINE_EXCEEDED``.
     (Incident 2026-08-06: a local 60 s budget cut a healthy LLM draft
     over a 92 KB diff mid-generation.)
  4. Translate **both** ``RpcResponse.error`` (agent-side filesystem /
     runner failure) and any transport exception (gRPC UNAVAILABLE,
     RuntimeError, etc.) into a single ``CommitMessageDispatchError`` —
     one exception type for the caller to catch.

Validation runs **before** the gRPC call: empty vm_id / prompt /
provider all produce ``CommitMessageDispatchError`` locally so we
don't waste a round-trip on a request the agent will reject anyway.

Channel hygiene: production factory opens a short-lived
``create_stub(AgentGatewayServiceStub, settings.agent_gateway_host,
timeout=…)`` for the single RPC and
closes it with ``close_channel_safely`` in ``finally`` — same pattern as ``commit_prompt_assembler``
and ``grpc_server.py::_fetch_graph_data``. No pooling: «Generate
Message» is a one-click, low-frequency action, not a hot path.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Protocol

from ai_council_proto.ai_council.agent.v1 import (
    RpcRequest,
    SuggestCommitMessageRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import (
    SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
)
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


class CommitMessageDispatchError(RuntimeError):
    """Raised when ``SuggestCommitMessage`` dispatch fails.

    Covers both:
      * agent-side failures surfaced via ``RpcResponse.error`` —
        unknown provider, missing task dir, runner subprocess crash,
        ``CommitMessageGenerationError`` from the extractor.
      * transport / RPC failures — gRPC UNAVAILABLE, deadline exceeded,
        connection reset.

    The orchestrator (T8.2.b.3) catches this and renders the message
    in the api-gateway response so the UI can show a meaningful error
    instead of a 500.
    """


class _SupportsDispatchToAgent(Protocol):
    """Subset of ``AgentGatewayServiceStub`` we depend on.

    Narrowed to the keyword args we actually pass — the real stub also
    accepts ``deadline`` / ``metadata``, but we never use them; keeping
    them in the Protocol would force ``Any`` (banned by ANN401).
    """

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


# Factory type alias — sync callable returning a stub-shaped object.
AgentStubFactory = Callable[[], _SupportsDispatchToAgent]


async def dispatch_suggest_commit_message(
    *,
    vm_id: str,
    task_id: str,
    prompt: str,
    provider: str,
    model: str,
    timeout_seconds: float = float(SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS),
    agent_stub_factory: AgentStubFactory | None = None,
) -> str:
    """Dispatch a one-shot SuggestCommitMessage to the agent on ``vm_id``.

    Returns the commit-message text the agent's runner produced.

    Raises:
        CommitMessageDispatchError: validation failed locally, agent
            returned a non-empty ``RpcResponse.error``, or the gRPC
            transport raised.
    """
    if not vm_id:
        msg = "vm_id is required"
        raise CommitMessageDispatchError(msg)
    if not prompt or not prompt.strip():
        msg = "prompt is required"
        raise CommitMessageDispatchError(msg)
    if not provider:
        msg = "provider is required"
        raise CommitMessageDispatchError(msg)

    request = DispatchToAgentRequest(
        vm_id=vm_id,
        rpc_request=RpcRequest(
            request_id=uuid.uuid4().hex,
            suggest_commit_message=SuggestCommitMessageRequest(
                task_id=task_id,
                prompt=prompt,
                provider=provider,
                model=model,
                # The agent enforces the budget around the runner spawn
                # (grace margin inside the handler) so its honest error
                # beats the gateway's wait_for race. The gateway never
                # inspects the oneof payload — this inner copy is the
                # only channel the VM side learns the budget through.
                timeout_seconds=int(timeout_seconds),
            ),
        ),
        # DispatchToAgentRequest.timeout_seconds is uint32 — passing the
        # int part is what reaches the gateway's wait_for. The transport
        # deadline is derived separately below.
        timeout_seconds=int(timeout_seconds),
    )

    factory = agent_stub_factory or _default_agent_stub_factory
    stub = factory()
    try:
        response = await stub.dispatch_to_agent(
            request, timeout=deadline_for_budget(timeout_seconds),
        )
    except GRPCError as exc:
        # Surface status name + message so the orchestrator can map to
        # 503 / 504 etc. without re-parsing.
        status_name = exc.status.name if exc.status is not None else "UNKNOWN"
        msg = f"agent-gateway dispatch failed ({status_name}): {exc.message or exc}"
        raise CommitMessageDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"agent-gateway dispatch raised: {exc}"
        raise CommitMessageDispatchError(msg) from exc

    rpc_response = response.rpc_response
    if rpc_response.error:
        # Agent surfaced a structured failure; pass it through verbatim.
        raise CommitMessageDispatchError(rpc_response.error)

    payload = rpc_response.suggest_commit_message
    if payload is None:
        # Defence-in-depth: oneof branch should be populated when error
        # is empty (agent contract — see council_agent.proto).
        msg = (
            "agent-gateway returned empty suggest_commit_message response "
            "without error — agent contract violation"
        )
        raise CommitMessageDispatchError(msg)
    return payload.commit_message


def _default_agent_stub_factory() -> _SupportsDispatchToAgent:
    """Production stub source — short-lived channel per single RPC.

    Mirrors the pattern used in ``commit_prompt_assembler`` and the
    rag-service ``grpc_server`` graph fetches. Channel created via
    the shared ``create_channel`` helper (gRPC channels only via
    shared helpers convention) and closed in ``finally``.
    """
    return _OneShotAgentStub()


class _OneShotAgentStub:
    """Open channel on each RPC, close on completion.  T31 locals-only
    pattern; see sibling stubs for rationale."""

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
