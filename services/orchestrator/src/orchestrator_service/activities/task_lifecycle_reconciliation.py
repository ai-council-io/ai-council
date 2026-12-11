"""Orphan ``TaskLifecycleWorkflow`` reconciliation sweep activity (T14.3, KI-2).

When a task row is deleted from state-DB, the owning
``task-lifecycle-<task_id>`` workflow is NOT terminated — it lingers in
Temporal as ``Running`` indefinitely (13 such orphans were observed in
the T13.1.c review, 2-3 days old). Deleting the state row does not reach
into Temporal, so nothing cleans these up.

This activity is the durable backstop. It lists every ``Running``
``TaskLifecycleWorkflow`` via the Temporal visibility API and, for each
one whose task row no longer exists in state-DB **and** which is older
than the orphan-age floor, terminates it. The double gate is what makes
the sweep safe by construction:

  * **row absent** (``state.GetTask`` → ``NOT_FOUND``) — the only signal
    that the workflow serves nothing. A workflow with a row (any status)
    is left alone: an ``active`` task's lifecycle workflow legitimately
    stays ``Running`` for the task's whole life (it waits for signals).
  * **age > floor** — guards the create-race: ``StartTaskLifecycle``
    writes the task row within seconds of starting the workflow, so a
    1h floor guarantees a young workflow whose row hasn't landed yet is
    never killed.

Any lookup uncertainty (transport error, non-NOT_FOUND gRPC status) is
fail-safe: the workflow is left running, never terminated on a guess.

The sweep reuses the worker's already-connected Temporal client
(``get_temporal_client``) rather than opening a new connection per run.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

import grpclib
import grpclib.const
from ai_council_proto.ai_council.agent.v1 import DeleteTaskRequest, RpcRequest
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
)
from ai_council_proto.ai_council.state.v1 import GetTaskRequest, StateServiceStub
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity
from temporalio.client import Client

from orchestrator_service.config import settings
from orchestrator_service.health import get_temporal_client

logger = logging.getLogger(__name__)

#: How long the on-VM worktree delete may take, and the single source of both caps on it.
#: Case 3 of the deadline convention: the REQUEST carries this as `timeout_seconds`, so the
#: transport deadline is derived from the same constant instead of being left on the generic
#: default. At today's value the derivation is a no-op — `deadline_for_budget` never returns
#: below the generic default, so 60 s yields 120 s — and that is the point: the ordering
#: (agent-gateway's 60 s fires, the transport does not) holds by RULE rather than by the
#: coincidence of two unrelated numbers. Raise this to 180 and the transport relaxes with it
#: instead of cutting the dispatch at 120 s with a bare DEADLINE_EXCEEDED — which the sweep
#: reads to decide whether to retry, so the substitution would not be cosmetic.
#:
#: Named `_TIMEOUT_SECONDS`, not `_BUDGET_S`, and that is deliberate: in this package the
#: `*_BUDGET_S` suffix is a CONTRACT, not a spelling. `test_activity_budget_deadlines.py`
#: reads every module carrying it and requires the value to exceed the generic default and
#: to be spent by an activity's own `start_to_close_timeout`. This budget is the SERVER's,
#: it is smaller than the default, and no workflow spends it — so claiming the suffix would
#: assert three things that are not true. `PROVISION_TIMEOUT_SECONDS` is the same shape.
RECLAIM_WORKTREE_TIMEOUT_SECONDS = 60

_LIFECYCLE_WORKFLOW_TYPE = "TaskLifecycleWorkflow"
_LIFECYCLE_ID_PREFIX = "task-lifecycle-"
# Server-side visibility filter: only Running workflows of the lifecycle
# type ever reach the per-workflow gate below.
_LIST_QUERY = (
    f"WorkflowType = '{_LIFECYCLE_WORKFLOW_TYPE}' "
    "AND ExecutionStatus = 'Running'"
)
# Cap surfaced ids so a pathological mass-orphan sweep keeps Temporal
# history compact. The counts are always exact; only the id list is capped.
_MAX_TERMINATED_IDS_IN_OUTPUT = 50

_TERMINATE_REASON = "orphaned: task row deleted from state-DB (T14.3/KI-2)"


@dataclass
class TaskLifecycleReconcileResult:
    """Sweep telemetry surfaced to operators via the Temporal UI."""

    examined: int = 0
    terminated: int = 0
    skipped_active: int = 0
    skipped_young: int = 0
    failed: int = 0
    # On-VM worktrees reclaimed (council-agent DeleteTask dispatched OK)
    # for orphaned tasks — the durable backstop for the eager cleanup in
    # api-gateway delete_task that a delete-while-agent-offline missed.
    worktrees_reclaimed: int = 0
    terminated_task_ids: list[str] = field(default_factory=list)


def _resolve_temporal_client() -> Client | None:
    """Seam: the worker's process-wide client (patched in tests)."""
    return get_temporal_client()


async def _task_row_exists(task_id: str) -> bool | None:
    """Whether a task row exists in state-DB.

    Returns ``True`` if the row exists (workflow is NOT orphaned),
    ``False`` on ``NOT_FOUND`` (orphan — safe to terminate), and ``None``
    when the lookup itself failed (transport / unexpected status) — the
    caller must treat ``None`` as "uncertain, do not terminate".
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.get_task(GetTaskRequest(task_id=task_id))
        return True
    except grpclib.GRPCError as exc:
        if exc.status == grpclib.const.Status.NOT_FOUND:
            return False
        logger.warning("get_task lookup failed for task %s: %s", task_id, exc)
        return None
    except Exception as exc:  # noqa: BLE001 — transport/unknown → uncertain
        logger.warning("get_task transport error for task %s: %s", task_id, exc)
        return None
    finally:
        await close_channel_safely(channel)


async def _reclaim_worktree(vm_id: str, task_id: str) -> bool:
    """Best-effort: dispatch ``council-agent.DeleteTask`` to ``rmtree`` the
    orphaned task's on-VM worktree.

    Returns ``True`` on a clean dispatch (agent reachable, op accepted),
    ``False`` on anything else — an offline / unreachable agent is the
    expected case (the task was likely deleted while it was down), so a
    failure is logged at INFO and the next sweep retries. NEVER raises:
    the caller's per-orphan loop must keep going. The agent handler is
    idempotent (absent dir → ``existed=false``), so a redundant dispatch
    (e.g. eager cleanup already ran) is harmless.
    """
    if not vm_id:
        return False
    stub, channel = create_stub(
        AgentGatewayServiceStub,
        settings.agent_gateway_host,
        timeout=deadline_for_budget(RECLAIM_WORKTREE_TIMEOUT_SECONDS),
    )
    try:
        await stub.dispatch_to_agent(
            DispatchToAgentRequest(
                vm_id=vm_id,
                rpc_request=RpcRequest(
                    request_id=uuid.uuid4().hex,
                    delete_task=DeleteTaskRequest(task_id=task_id),
                ),
                timeout_seconds=RECLAIM_WORKTREE_TIMEOUT_SECONDS,
            ),
        )
        return True
    except Exception as exc:  # noqa: BLE001 — offline agent is expected
        logger.info(
            "worktree reclaim dispatch failed (task=%s vm=%s): %s — "
            "will retry on the next sweep",
            task_id, vm_id, exc,
        )
        return False
    finally:
        await close_channel_safely(channel)


async def _orphan_vm_id(wf: object) -> str:
    """Read the ``vm_id`` the lifecycle workflow was tagged with at start
    (memo). Empty string when absent (pre-memo workflows) or unreadable —
    the caller then skips worktree reclaim (the workflow is still
    terminated; the bare worktree, if any, is reclaimed once it gets the
    memo on a future run or by an operator)."""
    try:
        memo = await wf.memo()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 — memo decode is best-effort
        logger.warning("could not read memo for orphan workflow", exc_info=True)
        return ""
    if not isinstance(memo, dict):
        return ""
    return str(memo.get("vm_id", "") or "")


@activity.defn
async def sweep_orphan_task_lifecycle_workflows() -> TaskLifecycleReconcileResult:
    """List Running TaskLifecycleWorkflows and terminate the orphaned ones."""
    client = _resolve_temporal_client()
    if client is None:
        # The worker always sets the client before serving; its absence
        # means a misconfigured run — fail loudly rather than silently
        # no-op (a swallowed no-op would hide a broken sweep forever).
        raise RuntimeError(
            "Temporal client unavailable — cannot run lifecycle "
            "reconciliation sweep",
        )

    row_exists: Callable[[str], Awaitable[bool | None]] = _task_row_exists
    min_age = settings.task_lifecycle_orphan_min_age_seconds
    now = datetime.now(UTC)
    result = TaskLifecycleReconcileResult()

    async for wf in client.list_workflows(_LIST_QUERY):
        result.examined += 1
        wf_id = wf.id
        if not wf_id.startswith(_LIFECYCLE_ID_PREFIX):
            # Defensive: the query already filters by type, but never act
            # on an id we can't parse a task_id from.
            continue
        task_id = wf_id[len(_LIFECYCLE_ID_PREFIX):]

        # Age gate (create-race guard): skip anything younger than the floor.
        start = wf.start_time
        if start is None or (now - start).total_seconds() < min_age:
            result.skipped_young += 1
            continue

        exists = await row_exists(task_id)
        if exists is None:
            # Lookup failed — never terminate on uncertainty.
            result.failed += 1
            continue
        if exists:
            result.skipped_active += 1
            continue

        # Orphan: no task row + older than floor. Two independent
        # best-effort actions: terminate the lingering workflow AND
        # reclaim the on-VM worktree it left behind. The worktree reclaim
        # is the disk-hygiene half — without it, a task deleted while its
        # agent was offline leaks its ~0.5-1 GiB clone forever (the eager
        # cleanup in api-gateway only fires when the agent is reachable).
        vm_id = await _orphan_vm_id(wf)

        try:
            handle = client.get_workflow_handle(wf_id, run_id=wf.run_id)
            await handle.terminate(reason=_TERMINATE_REASON)
            result.terminated += 1
            if len(result.terminated_task_ids) < _MAX_TERMINATED_IDS_IN_OUTPUT:
                result.terminated_task_ids.append(task_id)
            logger.info(
                "Terminated orphan lifecycle workflow %s (task %s)",
                wf_id, task_id,
            )
        except Exception as exc:  # noqa: BLE001 — per-workflow isolation
            logger.warning(
                "Failed to terminate orphan workflow %s: %s", wf_id, exc,
            )
            result.failed += 1

        # Reclaim the worktree even if the terminate above failed — the
        # two are independent and a stranded clone is the costlier leak.
        if vm_id and await _reclaim_worktree(vm_id, task_id):
            result.worktrees_reclaimed += 1
            logger.info(
                "Reclaimed orphan worktree (task %s on vm %s)", task_id, vm_id,
            )

    logger.info(
        "Lifecycle reconciliation sweep: examined=%d terminated=%d "
        "worktrees_reclaimed=%d active=%d young=%d failed=%d",
        result.examined, result.terminated, result.worktrees_reclaimed,
        result.skipped_active, result.skipped_young, result.failed,
    )
    return result
