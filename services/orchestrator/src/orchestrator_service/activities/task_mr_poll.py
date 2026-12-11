"""Temporal activities for the ``task_mr_poll`` sweep (T1.9.b, ADR-024).

Three activities, each narrow so the sweep workflow can compose them with
per-call retry policies — same pattern as ``activities/project_poll.py``:

* :func:`list_submitted_tasks_for_poll` — cross-user listing via
  state-service ``ListTasksForPoll``.
* :func:`poll_task_mr_state` — ask forge-service for the current MR state.
  Forge failures degrade to "no change" so a forge outage does not pause
  the sweep or overwrite the stored state.
* :func:`set_task_mr_after_poll` — stamp the refreshed state + polling
  timestamp via state-service ``SetTaskMR``.

Error model:

* State-service calls are the source of truth for the sweep; failures
  propagate for Temporal-level retry.
* Forge failures are swallowed — the watchdog logs them and returns a
  ``TaskMrPollResult`` with ``state_changed=False`` and ``error=<msg>``.
  The next sweep cycle retries naturally.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from ai_council_proto.ai_council.forge.v1 import (
    ForgeMrState,
    ForgeServiceStub,
    GetMrStateRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ListTasksForPollRequest,
    SetTaskMrRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


# Reverse map ForgeMrState enum → task.mr_state vocabulary (migration 012).
# Adapter-side normalisation is one-way (StrEnum → int); this is the
# inverse used when the sweep writes back to state-service.  Betterproto
# strips the ``FORGE_MR_STATE_`` prefix (same fold that maps ``MR`` →
# ``Mr`` in class names — see T4.5 gotcha), so values are bare
# ``OPEN`` / ``MERGED`` / ...
_MR_STATE_PROTO_TO_STRING: dict[int, str] = {
    ForgeMrState.OPEN: "open",
    ForgeMrState.MERGED: "merged",
    ForgeMrState.CLOSED: "closed",
    ForgeMrState.LOCKED: "locked",
}


@dataclass
class RepoMrToPoll:
    """One repository MR of a multi-repo task (ADR-046, M5.4)."""

    repo_name: str
    provider: str
    provider_repo_id: str
    mr_provider_id: str
    mr_state: str


@dataclass
class SubmittedTaskToPoll:
    """Minimal view of a submitted task carried through the sweep.

    Matches proto ``SubmittedTaskForPoll`` verbatim but lives on the
    orchestrator side so Temporal history payloads are dataclass-shaped
    (easier to read in the UI than proto JSON).
    """

    task_id: str
    user_id: str
    provider: str
    provider_repo_id: str
    mr_provider_id: str
    mr_state: str
    # ADR-046 (M5.4): the task's per-repo MR set. Non-empty switches the
    # sweep to the multi-MR path (the legacy scalar fields above are the
    # first-repo mirror then).
    repo_mrs: list[RepoMrToPoll] = field(default_factory=list)


@dataclass
class TaskMrPollResult:
    """Outcome of one ``GetMRState`` call for a single task."""

    task_id: str
    # Previous state carried through so the workflow can compute the
    # transition without another state-service call.
    previous_state: str = ""
    # Current state as reported by forge, normalised to the
    # ``task.mr_state`` vocabulary. Empty string means "forge returned
    # nothing useful" (outage, unknown state, or empty response).
    new_state: str = ""
    # True iff ``new_state`` is non-empty AND differs from
    # ``previous_state``.
    state_changed: bool = False
    # Populated on forge-side failure; workflow records it without
    # aborting the sweep.
    error: str = ""


@activity.defn
async def list_submitted_tasks_for_poll() -> list[SubmittedTaskToPoll]:
    """Return tasks with status=submitted that have an MR to poll.

    Delegates filtering (status, non-null mr_provider_id, non-local
    provider) to the state-service SQL join so only the poll-shaped
    rows cross the wire.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_tasks_for_poll(
            ListTasksForPollRequest(status_filter=["submitted"]),
        )
    finally:
        await close_channel_safely(channel)
    return [
        SubmittedTaskToPoll(
            task_id=t.task_id,
            user_id=t.user_id,
            provider=t.provider,
            provider_repo_id=t.provider_repo_id,
            mr_provider_id=t.mr_provider_id,
            mr_state=t.mr_state,
            repo_mrs=_parse_repo_mrs(t.repo_mrs_json),
        )
        for t in resp.tasks
    ]


def _parse_repo_mrs(raw: str) -> list[RepoMrToPoll]:
    """Decode the server-built per-repo MR set (defensive)."""
    if not raw:
        return []
    try:
        loaded = json.loads(raw)
    except ValueError:
        logger.warning("list_tasks_for_poll: invalid repo_mrs_json ignored")
        return []
    out: list[RepoMrToPoll] = []
    for item in loaded if isinstance(loaded, list) else []:
        if not isinstance(item, dict):
            continue
        out.append(RepoMrToPoll(
            repo_name=str(item.get("repo_name") or ""),
            provider=str(item.get("provider") or ""),
            provider_repo_id=str(item.get("provider_repo_id") or ""),
            mr_provider_id=str(item.get("mr_provider_id") or ""),
            mr_state=str(item.get("mr_state") or ""),
        ))
    return out


@activity.defn
async def poll_task_mr_state(task: SubmittedTaskToPoll) -> TaskMrPollResult:
    """Fetch the current MR state from forge-service.

    Forge outages are swallowed: a rate-limited GitLab or a GitHub that
    returned 502 should not flip the task's stored state to empty or
    abort the sweep. The next cycle retries naturally.
    """
    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        try:
            resp = await stub.get_mr_state(
                GetMrStateRequest(
                    user_id=task.user_id,
                    provider=task.provider,
                    provider_repo_id=task.provider_repo_id,
                    provider_mr_id=task.mr_provider_id,
                ),
            )
        except Exception as exc:
            logger.warning(
                "Forge GetMRState failed for task %s (%s/%s MR=%s): %s",
                task.task_id,
                task.provider,
                task.provider_repo_id,
                task.mr_provider_id,
                exc,
            )
            return TaskMrPollResult(
                task_id=task.task_id,
                previous_state=task.mr_state,
                error=str(exc),
            )
    finally:
        await close_channel_safely(channel)

    # Betterproto exposes the enum value as ``int``; fall back to empty
    # string for UNSPECIFIED / unknown variants rather than writing junk
    # into the ``task.mr_state`` CHECK-constrained column.
    new_state = _MR_STATE_PROTO_TO_STRING.get(int(resp.mr.state), "")
    return TaskMrPollResult(
        task_id=task.task_id,
        previous_state=task.mr_state,
        new_state=new_state,
        state_changed=bool(new_state) and new_state != task.mr_state,
    )


@activity.defn
async def set_task_mr_after_poll(
    task_id: str,
    new_state: str,
    polled_at_unix_seconds: int,
    repo_name: str = "",
) -> bool:
    """Persist the refreshed state + polling timestamp.

    Empty ``new_state`` means "leave unchanged" (matches the SetTaskMR
    partial-update semantics) — useful when the sweep wants to stamp
    ``mr_last_polled_at`` after a no-change poll. ``polled_at_unix_seconds``
    must be positive; the caller (workflow) passes ``workflow.now()`` so
    the timestamp survives replay.

    Returns ``True`` when the row was updated, ``False`` when the task
    was deleted between listing and this write (benign race).
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_task_mr(
            SetTaskMrRequest(
                task_id=task_id,
                mr_state=new_state,
                mr_last_polled_at=polled_at_unix_seconds,
                repo_name=repo_name,
            ),
        )
    finally:
        await close_channel_safely(channel)
    return bool(resp.updated)
