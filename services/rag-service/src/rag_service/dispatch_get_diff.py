"""Council-side dispatch helper for GetDiff (T8.2.b.3.a).

Mirror of ``dispatch_commit_message.py`` for the ``GetDiff`` op
(T4.6). The agent's ``GetDiff`` returns the diff blob inline in
``GetDiffResponse.diff`` — no streaming, single round-trip — so this
helper is a straight envelope translation just like
``dispatch_suggest_commit_message``:

  1. Mint a fresh uuid4 ``request_id``.
  2. Build ``DispatchToAgentRequest{vm_id, RpcRequest{get_diff=...}}``.
  3. Translate ``RpcResponse.error`` and any transport exception into
     ``GetDiffDispatchError`` — single exception type for the glue.

Why a separate dispatcher (vs reusing ``dispatch_suggest_commit_message``)
-------------------------------------------------------------------------

The two ops carry different payload shapes (``GetDiffRequest`` vs
``SuggestCommitMessageRequest``) and different response payloads —
generic dispatch on ``DispatchToAgent`` already exists in proto, but
the helper-level seam is per-op so each caller gets a typed return
(`str` here, `str` there) instead of a `RpcResponse` to switch on. We
intentionally accept a small amount of per-op duplication (~25 LOC of
envelope construction) over a generic helper that pushes oneof
discrimination back onto every caller.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Protocol

from ai_council_proto.ai_council.agent.v1 import (
    GetDiffRequest,
    RpcRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import GET_DIFF_BUDGET_SECONDS
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


class GetDiffDispatchError(RuntimeError):
    """Raised when the GetDiff dispatch fails.

    Covers both agent-side errors (via ``RpcResponse.error``: missing
    task dir, malformed base_commit, etc.) and transport failures
    (gRPC UNAVAILABLE, generic exceptions). Single exception type so
    the glue function (T8.2.b.3.b) only has one thing to catch.
    """


class _SupportsDispatchToAgent(Protocol):
    """Subset of ``AgentGatewayServiceStub`` we depend on.

    Same Protocol shape as ``dispatch_commit_message._SupportsDispatchToAgent``;
    duplicated here to keep each helper's import surface narrow rather
    than introduce a shared module that itself depends on agent_gateway.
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


async def dispatch_get_diff(
    *,
    vm_id: str,
    task_id: str,
    base_commit: str = "",
    include_untracked: bool = True,
    timeout_seconds: float = float(GET_DIFF_BUDGET_SECONDS),
    agent_stub_factory: AgentStubFactory | None = None,
) -> str:
    """Fetch the working-tree diff for ``task_id`` on the given VM.

    Args:
        vm_id: Target VM id (matches the ``vm_id`` claim in the
            agent's JWT). Empty string → local fail-fast.
        task_id: Task whose stand directory the agent diff'd against.
            Empty string → local fail-fast.
        base_commit: Anchor for ``git diff``. Empty string → ``HEAD``
            on the agent side per ``GetDiffRequest.base_commit``
            semantics. Workspace-task default is empty (we want what
            the AI changed since the latest commit on the task branch).
        include_untracked: When True, untracked files appear as
            synthetic ``new file`` diffs so the prompt sees them.
            Default True for the workspace-task model — AI runners
            commonly create new files.
        timeout_seconds: Hard timeout for the dispatch. Default 60s
            (matches agent-gateway service-default).
        agent_stub_factory: Test injection point. Defaults to
            ``_default_agent_stub_factory`` (real channel).

    Returns:
        The unified-diff blob as a string. Empty string when the
        branch is clean against ``base_commit`` and
        ``include_untracked`` produced nothing — caller decides
        whether to treat empty as an error («no changes to commit»).

    Raises:
        GetDiffDispatchError: validation failed locally, the agent
            returned a non-empty ``RpcResponse.error``, or the gRPC
            transport raised.
    """
    if not vm_id:
        msg = "vm_id is required"
        raise GetDiffDispatchError(msg)
    if not task_id:
        msg = "task_id is required"
        raise GetDiffDispatchError(msg)

    request = DispatchToAgentRequest(
        vm_id=vm_id,
        rpc_request=RpcRequest(
            request_id=uuid.uuid4().hex,
            get_diff=GetDiffRequest(
                task_id=task_id,
                base_commit=base_commit,
                include_untracked=include_untracked,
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
        raise GetDiffDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"agent-gateway dispatch raised: {exc}"
        raise GetDiffDispatchError(msg) from exc

    rpc_response = response.rpc_response
    if rpc_response.error:
        raise GetDiffDispatchError(rpc_response.error)

    payload = rpc_response.get_diff
    if payload is None:
        msg = (
            "agent-gateway returned empty get_diff response without error "
            "— agent contract violation"
        )
        raise GetDiffDispatchError(msg)
    return payload.diff


def _default_agent_stub_factory() -> _SupportsDispatchToAgent:
    """Production stub source — short-lived channel per single RPC.

    Same ``_OneShotAgentStub`` pattern used by
    ``dispatch_suggest_commit_message`` and ``commit_prompt_assembler``.
    A future refactor could lift the one-shot stub into a shared
    helper once we have a third caller; for two callers the duplication
    is cheap and the contract differences (different RPCs) make the
    abstraction premature today.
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
