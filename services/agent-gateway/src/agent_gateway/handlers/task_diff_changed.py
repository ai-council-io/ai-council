"""Council-side handler for the agent-initiated ``task_diff_changed`` op.

T-WD-010, ADR-034 — when an agent's per-VM file watcher debounces a
working-tree mutation under one of its task directories, it fires
this op via the existing ``AgentRpcRequest`` framing (the same
reverse-channel pattern ``request_push_credential`` uses).  This
handler:

  1. Validates the payload + vm_id (defensive — upstream auth + agent
     should already enforce, but raising loud locally protects
     against bugs in either layer).
  2. Publishes a ``task.diff_changed`` event to NATS carrying the
     same identity bits the agent reports (``task_id``, ``head_sha``,
     ``working_tree_hash``, ``at_unix_nanos``).
  3. Returns the ack response (empty ``TaskDiffChangedResponse``).

NATS publish failure does NOT raise — the agent's notification is
fire-and-forget; we log the failure and still ack the agent so it
doesn't enter a retry storm against a degraded NATS.  Cache will
recover via TTL or the next pull-time identity check.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Protocol

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    TaskDiffChangedRequest,
    TaskDiffChangedResponse,
)

logger = structlog.get_logger(__name__)


# T-WD-010 — canonical NATS subject for «agent reports working-tree
# changed for this task».  task-workspace-service subscribes; future
# consumers can join without changing this constant.
DIFF_CHANGED_SUBJECT = "task.diff_changed"


class _NatsConn(Protocol):
    """Minimal NATS connection surface this handler needs."""

    async def publish(
        self, subject: str, payload: bytes, **kwargs: object,
    ) -> None: ...


_TaskDiffChangedHandler = Callable[
    [TaskDiffChangedRequest, str],
    Awaitable[TaskDiffChangedResponse],
]


def make_task_diff_changed_handler(
    *, nats_conn: _NatsConn,
) -> _TaskDiffChangedHandler:
    """Build the handler closure with an injected NATS connection.

    Returned callable matches the
    ``AgentRpcHandlerHub.register_task_diff_changed`` signature:
    ``async def(payload, vm_id) -> TaskDiffChangedResponse``.
    """

    async def _handler(
        payload: TaskDiffChangedRequest, vm_id: str,
    ) -> TaskDiffChangedResponse:
        if not vm_id:
            msg = "vm_id is required (should be set from stream JWT)"
            raise ValueError(msg)
        if not payload.task_id:
            msg = "task_id is required"
            raise ValueError(msg)

        body = {
            "task_id": payload.task_id,
            "head_sha": payload.head_sha,
            "working_tree_hash": payload.working_tree_hash,
            "at_unix_nanos": payload.at_unix_nanos,
            # vm_id rides along so a multi-VM observer can attribute
            # the event back to a specific developer machine without a
            # state-service lookup.
            "vm_id": vm_id,
        }
        try:
            await nats_conn.publish(
                DIFF_CHANGED_SUBJECT,
                json.dumps(body).encode("utf-8"),
            )
        except Exception as exc:  # noqa: BLE001 — fire-and-forget intent
            # Do NOT raise — the agent's notification is best-effort;
            # surfacing a failure to the agent would invite retry
            # storms against degraded NATS.  Cache recovers via TTL.
            logger.warning(
                "task_diff_changed: NATS publish failed (best-effort)",
                vm_id=vm_id, task_id=payload.task_id, exc=str(exc),
            )
        else:
            logger.info(
                "task_diff_changed: published",
                vm_id=vm_id,
                task_id=payload.task_id,
                head_sha=payload.head_sha,
                working_tree_hash=payload.working_tree_hash,
            )
        return TaskDiffChangedResponse()

    return _handler
