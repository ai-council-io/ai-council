"""Council-side dispatch helper for ``council_agent.GetDiff``.

Mirror of ``rag_service.dispatch_get_diff`` but returns the **full**
typed ``GetDiffResponse`` rather than just the diff string — this
service needs the agent's identity fields (``head_sha``,
``working_tree_hash``) and the per-file numstat (``files``) to build
the cache key and the typed response shape.

Single exception type ``GetDiffDispatchError`` covers both transport
failures (gRPC UNAVAILABLE, anything else from the channel) and
agent-side errors (non-empty ``RpcResponse.error``).  Callers translate
to gRPC status at the servicer boundary.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Protocol

from ai_council_proto.ai_council.agent.v1 import (
    GetDiffRequest,
    GetDiffResponse,
    RpcRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

from task_workspace_service.config import settings

logger = logging.getLogger(__name__)


class GetDiffDispatchError(RuntimeError):
    """Raised when the GetDiff dispatch fails.

    Covers both transport (gRPC) failures and agent-side errors
    (non-empty ``RpcResponse.error``).  Callers translate to gRPC
    status at the servicer boundary.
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


async def dispatch_get_diff_for_task(
    *,
    vm_id: str,
    task_id: str,
    base_commit: str = "",
    include_untracked: bool = True,
    staged_only: bool = False,
    paths: tuple[str, ...] | list[str] | None = None,
    repo_anchors_json: str = "",
    commit_sha: str = "",
    working_tree_only: bool = False,
    timeout_seconds: float | None = None,
    agent_stub_factory: AgentStubFactory | None = None,
) -> GetDiffResponse:
    """Fetch the working-tree diff + identity for ``task_id`` on the VM.

    Returns the **full** ``GetDiffResponse`` so the caller has access
    to ``head_sha`` / ``working_tree_hash`` / ``files`` (the identity
    fields T-WD-005 added to the agent contract).

    ``staged_only=True`` switches the agent to ``git diff --cached`` —
    only currently-staged changes are returned, untracked files are
    dropped. Used by the SuggestCommitMessage path so the LLM prompt
    describes only what the operator chose to commit.

    ``working_tree_only=True`` anchors the diff on HEAD (``git diff HEAD``)
    instead of ``base_commit`` — what the NEXT commit would contain, which
    is what the workspace shows by default. A response in that mode carries
    no commit timeline and ``commits_ahead = -1``: see the proto field for
    why measuring "unpushed" against HEAD would report a confident zero.
    """
    if not vm_id:
        msg = "vm_id is required"
        raise GetDiffDispatchError(msg)
    if not task_id:
        msg = "task_id is required"
        raise GetDiffDispatchError(msg)

    timeout = timeout_seconds or float(settings.agent_dispatch_timeout_seconds)

    request = DispatchToAgentRequest(
        vm_id=vm_id,
        rpc_request=RpcRequest(
            request_id=uuid.uuid4().hex,
            get_diff=GetDiffRequest(
                task_id=task_id,
                base_commit=base_commit,
                include_untracked=include_untracked,
                staged_only=staged_only,
                paths=list(paths or []),
                repo_anchors_json=repo_anchors_json,
                commit_sha=commit_sha,
                working_tree_only=working_tree_only,
            ),
        ),
        timeout_seconds=int(timeout),
    )

    factory = agent_stub_factory or _default_agent_stub_factory
    stub = factory()
    try:
        # The request CARRIES its budget (``timeout_seconds`` above), so the
        # transport deadline must be derived from it — otherwise the two are
        # equal and the transport wins the race, replacing agent-gateway's
        # specific error with a bare DEADLINE_EXCEEDED. Measured 2026-07-29:
        # exactly that turned an over-budget diff into "clean working tree" in
        # the UI, with nothing anywhere naming the real cause.
        response = await stub.dispatch_to_agent(
            request, timeout=deadline_for_budget(timeout),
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
    return payload


def _default_agent_stub_factory() -> _SupportsDispatchToAgent:
    """Production stub source — short-lived channel per single RPC."""
    return _OneShotAgentStub()


class _OneShotAgentStub:
    """Open channel on first RPC, close it after the response resolves.

    Locals-only pattern (T31, 2026-05-27) — channel + stub live in
    the per-call frame, never on ``self``.  See the
    :class:`task_workspace_service.servicer._OneShotGraphStub`
    docstring for the concurrency rationale.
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
            settings.agent_gateway_address,
            lambda stub: stub.dispatch_to_agent(request),
            timeout=timeout,
        )
