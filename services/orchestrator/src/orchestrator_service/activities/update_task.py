"""Temporal activity that persists a task's lifecycle state via state-service.

Used by ``TaskLifecycleWorkflow`` (T4.2.b) after every state transition. The
activity is a thin wrapper over ``StateService.UpdateTask`` (T4.2.a): empty-
string semantics on the request mean "leave unchanged" so the workflow can
push only the fields it knows about (status alone after a signal, or
status + base_commit + stand_path after CloneRepo completes).

The activity does NOT validate the state-machine transition — that gate lives
in the workflow. Postgres' CHECK constraint on ``task.status`` is the floor:
anything outside the 8-state vocabulary surfaces as an INTEGRITY_ERROR
propagating as ``UNKNOWN`` to the workflow's retry policy. Same trade-off as
the rest of the state-service CRUD surface (T4.2.a knowledge entry).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    StateServiceStub,
    UpdateTaskRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@dataclass
class UpdateTaskStateResult:
    """Outcome of one ``UpdateTask`` round-trip.

    Mirrors the proto ``Task`` surface but only carries fields the workflow
    needs to reason about — keeps Temporal history compact and avoids
    leaking the full proto shape into workflow code (which would force
    workflows to depend on betterproto stubs).
    """

    task_id: str
    status: str
    # Empty string when the column is still NULL on the DB side (e.g. before
    # CloneRepo runs).
    base_commit: str
    stand_path: str


# Error type surfaced by ``update_task_state`` when state-service returns
# ``NOT_FOUND`` — the task row was hard-deleted out from under a running
# ``TaskLifecycleWorkflow`` (user hit Delete, admin SQL, etc.).  We use a
# non-retryable ``ApplicationError`` so Temporal stops retrying
# immediately and the workflow can translate it into a terminal
# ``deleted`` exit instead of failing after exhausting the retry budget.
TASK_NOT_FOUND_ERROR_TYPE = "TaskNotFound"


@activity.defn
async def update_task_state(
    task_id: str,
    status: str = "",
    base_commit: str = "",
    stand_path: str = "",
    error_message: str = "",
    repo_state_json: str = "",
) -> UpdateTaskStateResult:
    """Push a partial state update to state-service for one task.

    Empty-string args mean "leave unchanged" — the contract matches the
    underlying proto/repo path. ``task_id`` is the only required field; a
    no-op call (all four optional fields empty) still returns the current
    row, so the workflow can use this as a cheap "fetch + ack".

    ``error_message`` is the workflow's diagnosis when the transition is
    terminal-by-failure (typically ``status='abandoned'``). Persisted on
    the row so the UI can render the reason instead of a silent
    ``abandoned`` pill.

    Raises:
        ValueError: ``task_id`` empty.
        ApplicationError(type=TASK_NOT_FOUND_ERROR_TYPE, non_retryable=True):
            state-service returned ``NOT_FOUND`` — the task row was
            hard-deleted.  Non-retryable so Temporal stops immediately;
            the workflow catches it and exits with ``final_status='deleted'``
            rather than wedging on repeated retries.
        grpclib.GRPCError: other state-service errors (e.g.
            INVALID_ARGUMENT for bad input, UNAVAILABLE for a downed
            state-service).  Propagate so Temporal retry decides whether
            to retry.
    """
    if not task_id:
        raise ValueError("task_id is required")

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        try:
            resp = await stub.update_task(
                UpdateTaskRequest(
                    task_id=task_id,
                    status=status,
                    base_commit=base_commit,
                    stand_path=stand_path,
                    error_message=error_message,
                    repo_state_json=repo_state_json,
                ),
            )
        except grpclib.GRPCError as exc:
            if exc.status == grpclib.const.Status.NOT_FOUND:
                # Task row gone — no amount of retrying will bring it
                # back.  Raise non-retryable so the activity fails fast.
                raise ApplicationError(
                    f"Task {task_id} not found in state-service",
                    type=TASK_NOT_FOUND_ERROR_TYPE,
                    non_retryable=True,
                ) from exc
            raise
    finally:
        await close_channel_safely(channel)

    task = resp.task
    logger.info(
        "Task state updated: id=%s status=%s base_commit=%s stand_path=%s err=%s",
        task_id, task.status, task.base_commit, task.stand_path,
        (error_message[:80] + "...") if len(error_message) > 80 else error_message,
    )
    return UpdateTaskStateResult(
        task_id=task.id,
        status=task.status,
        base_commit=task.base_commit,
        stand_path=task.stand_path,
    )
