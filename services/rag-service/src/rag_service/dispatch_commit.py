"""Council-side dispatch helper for Commit (T8.2.d.1.b.1).

Mirror of ``dispatch_get_diff`` and ``dispatch_suggest_commit_message``
for the agent's ``Commit`` op (T8.2.d.1.a). The agent's ``Commit``
returns ``(commit_sha, commit_subject, signed)`` inline in
``CommitResponse`` — no streaming — so this helper is pure envelope
translation:

  1. Mint a fresh uuid4 ``request_id``.
  2. Build ``DispatchToAgentRequest{vm_id, RpcRequest{commit=…}}``.
  3. Translate ``RpcResponse.error`` (agent-side: nothing-to-commit /
     git failure / GPG signing failure) and any transport exception
     (gRPC UNAVAILABLE, RuntimeError, etc.) into a single
     ``CommitDispatchError`` exception type — one thing for the
     upstream rag-service handler (T8.2.d.1.b.2) to catch.

Returns a small ``CommitResult`` dataclass (sha + subject + signed)
so callers don't have to navigate the proto envelope themselves —
mirrors the same convention `dispatch_get_diff` uses for returning a
plain ``str``.

Default timeout is **120s** (vs 60s elsewhere) because:
  * pre-commit hooks can be slow (tests, formatters, signing key
    unlock prompts on macOS).
  * GPG signing depends on gpg-agent latency, which on a cold cache
    can spike past the 60s mark.

Channel hygiene: production factory opens a short-lived
``create_stub(AgentGatewayServiceStub, settings.agent_gateway_host,
timeout=…)`` for the single RPC
and closes it with ``close_channel_safely`` in ``finally`` — same pattern as
``dispatch_get_diff`` / ``dispatch_suggest_commit_message`` /
``commit_prompt_assembler``. No pooling: «Commit» is a one-click
low-frequency action, not a hot path.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.agent.v1 import (
    CommitRequest,
    RpcRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import COMMIT_BUDGET_SECONDS
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommitResult:
    """Successful agent-side commit — what the rag-service RPC returns.

    Frozen because there's no good reason to mutate a commit record
    after the agent created it; pinning it down also makes the value
    safe to cache / log without worrying about later mutation.
    """

    sha: str
    subject: str
    signed: bool


class CommitDispatchError(RuntimeError):
    """Raised when the Commit dispatch fails.

    Covers both:
      * Agent-side errors via ``RpcResponse.error`` (canonical phrases:
        ``nothing to commit (working tree clean): …``,
        ``git commit failed (exit N): …``, GPG signing failures).
        See ``council_agent.handlers.commit`` for the source.
      * Transport / RPC failures — gRPC UNAVAILABLE, deadline exceeded,
        connection reset, generic exceptions.

    The rag-service servicer (T8.2.d.1.b.2) catches this and maps the
    ``nothing to commit`` substring → INVALID_ARGUMENT (api-gateway
    400), everything else → UNAVAILABLE (api-gateway 503).
    """


class _SupportsDispatchToAgent(Protocol):
    """Subset of ``AgentGatewayServiceStub`` we depend on.

    Same Protocol shape as the other rag-service dispatch helpers —
    duplicated rather than lifted into a shared module so each helper
    keeps its own narrow import surface.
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


AgentStubFactory = Callable[[], _SupportsDispatchToAgent]


async def dispatch_commit(
    *,
    vm_id: str,
    task_id: str,
    message: str,
    staged_paths: list[str] | None = None,
    timeout_seconds: float = float(COMMIT_BUDGET_SECONDS),
    agent_stub_factory: AgentStubFactory | None = None,
) -> CommitResult:
    """Dispatch a Commit to the agent on ``vm_id``.

    Returns the new commit's metadata (sha + subject + signed flag).

    ``staged_paths`` (optional) — when non-empty, only those repo-
    relative paths are staged (``git add -- <paths>`` rather than
    ``git add -A``). Lets the operator commit a subset of the
    working-tree changes without losing the rest.

    Raises:
        CommitDispatchError: validation failed locally, the agent
            returned a non-empty ``RpcResponse.error``, or the gRPC
            transport raised.
    """
    if not vm_id:
        msg = "vm_id is required"
        raise CommitDispatchError(msg)
    if not task_id:
        msg = "task_id is required"
        raise CommitDispatchError(msg)
    if not message or not message.strip():
        msg = "message is required"
        raise CommitDispatchError(msg)

    request = DispatchToAgentRequest(
        vm_id=vm_id,
        rpc_request=RpcRequest(
            request_id=uuid.uuid4().hex,
            commit=CommitRequest(
                task_id=task_id,
                message=message,
                staged_paths=list(staged_paths or []),
            ),
        ),
        # Budget rides the request (bounds the gateway wait_for); the
        # transport deadline is derived below so the server clock fires
        # first (see ai_council_shared.agent_budgets).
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
        raise CommitDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"agent-gateway dispatch raised: {exc}"
        raise CommitDispatchError(msg) from exc

    rpc_response = response.rpc_response
    if rpc_response.error:
        # Preserve the agent's error verbatim — the canonical
        # «nothing to commit (working tree clean)» phrase is what the
        # status mapper keys off.
        raise CommitDispatchError(rpc_response.error)

    payload = rpc_response.commit
    if payload is None:
        msg = (
            "agent-gateway returned empty commit response without error "
            "— agent contract violation"
        )
        raise CommitDispatchError(msg)
    return CommitResult(
        sha=payload.commit_sha,
        subject=payload.commit_subject,
        signed=payload.signed,
    )


def _default_agent_stub_factory() -> _SupportsDispatchToAgent:
    """Production stub source — short-lived channel per single RPC.

    Same ``_OneShotAgentStub`` pattern used by the sibling helpers.
    """
    return _OneShotAgentStub()


class _OneShotAgentStub:
    """Open channel on each RPC, close on completion.  T31 locals-only
    pattern — channel + stub live in the per-call frame, never on
    ``self`` (the latter would race under concurrent calls; see
    [[one-shot-grpc-stubs-must-use-locals-for-channel-state-concurrency-invariant]]).
    """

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
