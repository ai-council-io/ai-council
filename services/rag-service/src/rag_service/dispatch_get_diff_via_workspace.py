"""Council-side diff-fetch via task-workspace-service (T-WD-011, ADR-034).

Drop-in replacement for :func:`rag_service.dispatch_get_diff.dispatch_get_diff`
that goes through ``task-workspace-service.GetTaskDiff`` instead of
dispatching ``council_agent.GetDiff`` directly via agent-gateway.

Why the indirection — what used to be one hop becomes two, BUT:

* **Cache reuse**: when the operator iterates on the commit message
  ("regenerate"), the second click goes to a Redis cache hit (no
  agent dispatch, no `git diff` invocation).  Same for any UI tab
  that happens to be reading the diff at the same moment.
* **Single source of truth**: UI and MCP both consume diff via
  task-workspace-service (T-WD-007/008/009); rag joining the same
  path means a future cache invalidation (T-WD-010 NATS push) takes
  effect for the commit-message flow too without extra wiring.
* **Auth + ownership** are enforced once at the gateway proxy
  layer (T-WD-007); rag-service is internal-only so we go directly
  to task-workspace's gRPC port and skip the gateway hop.

Exception contract is identical to the original
``dispatch_get_diff``: gRPC failures + empty agent task collapse to
``GetDiffDispatchError``.  The orchestrator (``servicer.suggest_commit_message_for_task``)
catches that single type and maps to gRPC ``UNAVAILABLE``.

The signature mirrors ``dispatch_get_diff`` exactly so the migration
in ``suggest_commit_message_for_task.py`` is a single import swap —
``vm_id`` is accepted but ignored at this layer (task-workspace
derives it from the task row), kept on the surface so the test
injection seam stays compatible with both implementations.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskDiffRequest,
    GetTaskDiffResponse,
    TaskWorkspaceServiceStub,
)
from ai_council_shared.agent_budgets import GET_DIFF_BUDGET_SECONDS
from ai_council_shared.grpc_client import (
    deadline_for_budget,
    one_shot_call,
)
from grpclib import GRPCError

# Reuse the original error type so the servicer's existing
# ``except (GetDiffDispatchError, …)`` clause keeps working without
# changes — keeps the migration's risk-surface to one file.
from rag_service.config import settings
from rag_service.dispatch_get_diff import GetDiffDispatchError

logger = logging.getLogger(__name__)


class _SupportsGetTaskDiff(Protocol):
    """Subset of ``TaskWorkspaceServiceStub`` we depend on (test seam)."""

    async def get_task_diff(
        self,
        get_task_diff_request: GetTaskDiffRequest,
        *,
        timeout: float | None,
    ) -> GetTaskDiffResponse: ...


TaskWorkspaceStubFactory = Callable[[], _SupportsGetTaskDiff]


async def dispatch_get_diff_via_workspace(
    *,
    vm_id: str = "",  # noqa: ARG001 — accepted for signature symmetry
    task_id: str,
    base_commit: str = "",
    include_untracked: bool = True,
    staged_only: bool = False,
    paths: tuple[str, ...] | list[str] | None = None,
    timeout_seconds: float = float(GET_DIFF_BUDGET_SECONDS),
    task_workspace_stub_factory: TaskWorkspaceStubFactory | None = None,
) -> str:
    """Fetch the working-tree diff for ``task_id`` via task-workspace-service.

    Returns the unified-diff blob as a string (matches the legacy
    ``dispatch_get_diff`` shape so the prompt assembler doesn't need
    to know which path produced the bytes).

    Raises:
        GetDiffDispatchError: validation failed, the gRPC transport
            raised, or task-workspace-service surfaced an upstream
            failure (state lookup / agent dispatch).  Single exception
            type so the orchestrator keeps one ``except`` clause.
    """
    if not task_id:
        msg = "task_id is required"
        raise GetDiffDispatchError(msg)

    factory = task_workspace_stub_factory or _default_stub_factory
    stub = factory()
    request = GetTaskDiffRequest(
        task_id=task_id,
        base_commit=base_commit,
        include_untracked=include_untracked,
        staged_only=staged_only,
        paths=list(paths or []),
    )
    try:
        response = await stub.get_task_diff(
            request, timeout=deadline_for_budget(timeout_seconds),
        )
    except GRPCError as exc:
        status_name = exc.status.name if exc.status is not None else "UNKNOWN"
        msg = (
            f"task-workspace-service.GetTaskDiff failed ({status_name}): "
            f"{exc.message or exc}"
        )
        raise GetDiffDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"task-workspace-service.GetTaskDiff raised: {exc}"
        raise GetDiffDispatchError(msg) from exc

    return response.raw_diff


def _default_stub_factory() -> _SupportsGetTaskDiff:
    """Production stub source — short-lived channel per single RPC.

    Same one-shot pattern ``dispatch_get_diff`` uses for agent-gateway;
    a future channel-pool retrofit (ADR-032) lands behind this Protocol
    without changing call sites.
    """
    return _OneShotTaskWorkspaceStub()


class _OneShotTaskWorkspaceStub:
    """T31 locals-only pattern — channel + stub never on self."""

    async def get_task_diff(
        self,
        get_task_diff_request: GetTaskDiffRequest,
        *,
        timeout: float | None,
    ) -> GetTaskDiffResponse:
        # No default: the caller decides the deadline, and a default here would
        # answer that question for whoever forgets. The value goes on the STUB,
        # not on the call — betterproto reads a per-call `timeout=None` as
        # "inherit the stub's default" (post-mortem 836b87d2 / b3e3e78c).
        return await one_shot_call(
            TaskWorkspaceServiceStub,
            settings.task_workspace_service_host,
            lambda stub: stub.get_task_diff(get_task_diff_request),
            timeout=timeout,
        )
