"""Council-side dispatch helper for Push (T8.3.4.b.1).

Mirror of ``dispatch_commit`` for the agent's ``Push`` op (T8.3.2).
The agent's ``Push`` returns ``(pushed_sha, remote_ref)`` inline in
``PushResponse`` — no streaming — so this helper is pure envelope
translation:

  1. Mint a fresh uuid4 ``request_id``.
  2. Build ``DispatchToAgentRequest{vm_id, RpcRequest{push=…}}``.
  3. Translate ``RpcResponse.error`` (agent-side: credential mint
     failure / git push rejection / no-active-stream) and any
     transport exception (gRPC UNAVAILABLE, RuntimeError, etc.) into
     a single ``PushDispatchError`` exception type — one thing for
     the upstream rag-service handler (T8.3.4.b.2) to catch.

Returns a small ``PushResult`` dataclass (sha + remote_ref) so callers
don't have to navigate the proto envelope themselves — mirrors the
``CommitResult`` convention from ``dispatch_commit``.

Default timeout is **120s** (vs 60s elsewhere) because:
  * Push includes the agent-initiated ``RequestPushCredential`` op
    (T8.3.0 / T8.3.1) which itself round-trips through agent-gateway
    → forge-service → forge — adds a few seconds at minimum on top
    of the actual git transfer.
  * Slow self-hosted GitLab TLS handshakes (the same kind of latency
    the OAuthFlowProvider configures generous httpx timeouts for)
    can push the wall time past the 60s threshold on cold caches.

Channel hygiene: production factory opens a short-lived
``create_stub(AgentGatewayServiceStub, settings.agent_gateway_host,
timeout=…)`` for the single RPC
and closes it with ``close_channel_safely`` in ``finally`` — same pattern as
``dispatch_commit`` / ``dispatch_get_diff``. No pooling: «Push» is
a one-click low-frequency action, not a hot path.

Why a separate dispatcher per op (not a generic ``DispatchToAgent``
wrapper): each caller gets a typed return (``PushResult`` not
``RpcResponse`` oneof switch) and a per-op exception type the
servicer can map to a per-op gRPC status. ~25 LOC envelope
duplication is the price; the alternative is leaking proto details
into every upstream handler.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.agent.v1 import (
    PushRequest,
    RpcRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import PUSH_BUDGET_SECONDS
from ai_council_shared.forge_providers import forge_names
from ai_council_shared.git_http import is_permanent_remote_error
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PushResult:
    """Successful agent-side push — what the rag-service RPC returns.

    Frozen because there's no good reason to mutate a push record
    after the agent published it; pinning it down also makes the
    value safe to log / persist to audit_log (T8.3.4.c) without
    worrying about later mutation.

    Mirrors ``CommitResult`` (sha + subject + signed) shape — kept
    parallel so future audit_log row builders can use the same
    `(*, sha, ...)` keyword pattern across both ops.
    """

    pushed_sha: str
    remote_ref: str
    #: Set by ``push_for_task`` from the policy decision: the forge's sentence for branch rules it
    #: did not show this connection (ADR-213). The agent's push itself knows nothing of it.
    protection_unreadable_because: str = ""


class PushDispatchError(RuntimeError):
    """Raised when the Push dispatch fails.

    Covers both:
      * Agent-side errors via ``RpcResponse.error`` — see
        ``council_agent.handlers.push`` for the canonical phrases:
        ``no active ControlChannel session: …`` (agent between
        reconnects), ``credential mint failed: …`` (Council-side
        forge mint via T8.3.0/T8.3.1), ``credential mint timed
        out: …``, ``git push failed (exit N): …`` (forge rejected,
        non-fast-forward, network blip, forge pre-receive backstop).
      * Transport / RPC failures — gRPC UNAVAILABLE, deadline
        exceeded, connection reset, generic exceptions.

    The rag-service ``PushForTask`` servicer (T8.3.4.b.2) maps this to
    ``UNAVAILABLE`` — the operator clicks retry. Failures that retry
    CANNOT fix raise the subclass below instead. Policy violations are
    a separate path (handled BEFORE dispatch via T8.3.4.a evaluator)
    and never reach this helper.
    """


class PushDispatchPermanentError(PushDispatchError):
    """A push failure no retry can fix — the remote was reached over SSH.

    ``Host key verification failed`` / ``Permission denied (publickey)``
    on an ADR-025 push means one thing: something re-routed the HTTPS
    URL to SSH (an ambient ``insteadOf`` / ``pushInsteadOf`` rewrite in
    the git config of the user the agent runs as). Under systemd there
    is no TTY to accept a host key, so every retry fails identically.

    It exists as a distinct type so the servicer can answer
    FAILED_PRECONDITION → 409 instead of UNAVAILABLE → 503. On
    2026-08-21 an operator pushed three times in thirteen seconds
    against exactly this error, because a 503 reads as "transient, try
    again" and the actual sentence never left the audit_log.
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


async def dispatch_push(
    *,
    vm_id: str,
    task_id: str,
    remote: str,
    branch: str,
    provider: str,
    provider_repo_id: str,
    repo_name: str = "",
    timeout_seconds: float = float(PUSH_BUDGET_SECONDS),
    agent_stub_factory: AgentStubFactory | None = None,
) -> PushResult:
    """Dispatch a Push to the agent on ``vm_id``.

    Returns the published ref's metadata (``pushed_sha`` + canonical
    ``remote_ref`` like ``refs/heads/<branch>``). The agent's
    ``provider`` and ``provider_repo_id`` arguments are forwarded
    verbatim so the agent's helper can mint credentials JIT via
    T8.3.0 (see :mod:`council_agent.fetch_push_credential`).

    Raises:
        PushDispatchError: validation failed locally, the agent
            returned a non-empty ``RpcResponse.error``, or the gRPC
            transport raised.
    """
    if not vm_id:
        msg = "vm_id is required"
        raise PushDispatchError(msg)
    if not task_id:
        msg = "task_id is required"
        raise PushDispatchError(msg)
    if not remote:
        msg = "remote is required"
        raise PushDispatchError(msg)
    if not branch:
        msg = "branch is required"
        raise PushDispatchError(msg)
    if not provider:
        msg = f"provider is required ({forge_names()})"
        raise PushDispatchError(msg)
    if not provider_repo_id:
        msg = "provider_repo_id is required"
        raise PushDispatchError(msg)

    request = DispatchToAgentRequest(
        vm_id=vm_id,
        rpc_request=RpcRequest(
            request_id=uuid.uuid4().hex,
            push=PushRequest(
                task_id=task_id,
                remote=remote,
                branch=branch,
                provider=provider,
                provider_repo_id=provider_repo_id,
                repo_name=repo_name,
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
        raise PushDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"agent-gateway dispatch raised: {exc}"
        raise PushDispatchError(msg) from exc

    rpc_response = response.rpc_response
    if rpc_response.error:
        # Preserve the agent's error verbatim — canonical phrases
        # (``git push failed (exit N): …`` / ``credential mint
        # failed: …`` / ``no active ControlChannel session: …``) are
        # what operator-facing logs and any future status-mapper
        # would key off.
        #
        # Classified HERE, on the message, rather than trusting a flag from
        # the agent: a VM whose toolkit has not been updated yet still sends
        # the old unadorned string, and it is precisely the un-updated VM
        # that hits this error.
        if is_permanent_remote_error(rpc_response.error):
            raise PushDispatchPermanentError(rpc_response.error)
        raise PushDispatchError(rpc_response.error)

    payload = rpc_response.push
    if payload is None:
        msg = (
            "agent-gateway returned empty push response without error "
            "— agent contract violation"
        )
        raise PushDispatchError(msg)
    return PushResult(
        pushed_sha=payload.pushed_sha,
        remote_ref=payload.remote_ref,
    )


def _default_agent_stub_factory() -> _SupportsDispatchToAgent:
    """Production stub source — short-lived channel per single RPC.

    Same ``_OneShotAgentStub`` pattern used by the sibling helpers.
    """
    return _OneShotAgentStub()


class _OneShotAgentStub:
    """T31 locals-only pattern — channel + stub never on self."""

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
