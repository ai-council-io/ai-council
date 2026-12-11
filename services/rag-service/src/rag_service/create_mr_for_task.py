"""Council-side «Create MR» orchestration glue (T8.4, ADR-024 §4 / ADR-025).

Sequential chain:

  0. **Idempotency pre-check** (T8.5.followup-b) via state-service
     ``GetTask``.  If the task row already carries an
     ``mr_provider_id``, short-circuit with :class:`MRAlreadyExistsError`
     so a double-click on "Create MR" — or a retry from a future MCP/CLI
     client — does not fire a duplicate forge ``CreateMR``.  The
     existing MR's web_url is bubbled up so the caller can render
     "MR already exists → <link>" instead of a confusing 503.
  1. **Forge call** via :func:`dispatch_create_mr` (T8.4 dispatcher).
     Mandatory.  Failure aborts the chain — the MR doesn't exist on
     the forge so the post-forge state writes would carry phantom data.
  2. **Stamp MR fields onto the task row** via state-service
     ``SetTaskMR``.  Best-effort — failure logs at WARNING but does
     NOT block.  The MR exists on the forge; ``task_mr_poll`` (T1.7)
     will eventually detect and stamp via the polling sweep.
  3. **Flip task status to ``"submitted"``** via state-service
     ``UpdateTask``.  Best-effort, same rationale.  Status flip is what
     makes the sweep pick the task up (it filters
     ``status_filter=["submitted"]``).
  4. **Best-effort audit row** alongside via :func:`record_mr_audit`
     — the writer's own contract swallows errors; the glue defensively
     wraps in a try/except too in case a test injects a mis-behaving
     writer.

Why "post-forge state writes are best-effort":
The forge call is the durable fact.  Once it succeeds the MR exists,
operator can navigate via the URL, and the polling sweep eventually
converges the row.  Bubbling state-service errors as a 503 here would
push the operator into a retry loop where the second forge call
either:

  * succeeds with a duplicate MR (rare, depends on forge), or
  * is rejected by the forge with a confusing "MR already exists"
    error that's not parseable by the api-gateway's status mapper.

Both worse than "log loud, return success, let the sweep catch up".

Each step is a separate injection point so tests can mock them
independently.  Production defaults wire the real module-level
functions.
"""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from rag_service.dispatch_create_mr import (
    CreateMrResult,
    dispatch_create_mr,
)
from rag_service.mr_audit import record_mr_audit

logger = logging.getLogger(__name__)


class MRAlreadyExistsError(Exception):
    """Raised by the glue's step-0 idempotency pre-check (T8.5.followup-b).

    Carries the existing MR's identity so callers can render a
    "MR already exists → <link>" affordance instead of a generic
    "duplicate request" error.  The servicer maps this to gRPC
    ``ALREADY_EXISTS`` → api-gateway HTTP 409.
    """

    def __init__(
        self,
        task_id: str,
        provider_mr_id: str,
        mr_web_url: str,
    ) -> None:
        self.task_id = task_id
        self.provider_mr_id = provider_mr_id
        self.mr_web_url = mr_web_url
        super().__init__(
            f"task {task_id} already has MR !{provider_mr_id} "
            f"({mr_web_url or 'no url stored'})",
        )


# Type aliases for the injection points.  Kept narrow so test
# fakes don't need to match the full implementation's signature — only
# the kwargs the glue actually passes in.
_GetTaskMrFields = Callable[..., Awaitable[tuple[str, str]]]
"""Step 0 pre-check: returns ``(mr_provider_id, mr_web_url)`` for the task.

A tuple-of-strings shape rather than a full Task proto keeps test fakes
trivial.  Empty ``mr_provider_id`` means "no MR yet"; non-empty triggers
the short-circuit.
"""
_Dispatch = Callable[..., Awaitable[CreateMrResult]]
_SetTaskMr = Callable[..., Awaitable[None]]
_UpdateTaskStatus = Callable[..., Awaitable[None]]
_RecordAudit = Callable[..., Awaitable[None]]
_SignalMrCreated = Callable[..., Awaitable[None]]


async def create_mr_for_task(  # noqa: PLR0913 — glue's own contract is wide
    *,
    user_id: str,
    project_id: str,
    task_id: str,
    provider: str,
    provider_repo_id: str,
    source_branch: str,
    target_branch: str,
    title: str,
    description: str,
    repo_name: str = "",
    get_task_mr_fields: _GetTaskMrFields | None = None,
    dispatch: _Dispatch | None = None,
    set_task_mr: _SetTaskMr | None = None,
    update_task_status: _UpdateTaskStatus | None = None,
    record_audit: _RecordAudit | None = None,
    signal_mr_created: _SignalMrCreated | None = None,
) -> CreateMrResult:
    """Run the «Create MR» orchestration end-to-end.

    Args:
        user_id: Council session user.
        project_id: AI Council project id.  Threaded into the audit row.
        task_id: Task whose MR is being opened.
        provider: ``"gitlab"`` or ``"github"``.
        provider_repo_id: Forge-side repo id.
        source_branch: Branch to merge in.
        target_branch: Branch to merge into.
        title: Operator-edited MR title.
        description: Operator-edited MR body (empty allowed).
        dispatch / set_task_mr / update_task_status / record_audit: Test
            injection points.  Default to the real module-level functions.

    Returns:
        :class:`CreateMrResult` with forge-assigned id + URL + state.

    Raises:
        ValueError: ``task_id`` or ``project_id`` empty (glue-local
            validation), or any field the dispatcher itself validates.
        MRAlreadyExistsError: step-0 pre-check found a non-empty
            ``mr_provider_id`` on the task row.  Carries the existing
            MR's identity for the caller's "view MR" affordance.
        CreateMrDispatchError: forge-service unreachable, returned an
            error status, or the forge rejected the create.
    """
    # Glue-local validation for fields the dispatcher doesn't see.
    # task_id / project_id are not part of the forge call but are
    # essential to the post-forge state writes — fail-fast before the
    # forge round-trip rather than land a phantom MR.
    if not task_id:
        msg = "task_id is required"
        raise ValueError(msg)
    if not project_id:
        msg = "project_id is required"
        raise ValueError(msg)

    do_get_task_mr_fields = get_task_mr_fields or _default_get_task_mr_fields
    do_dispatch = dispatch or dispatch_create_mr
    do_set_task_mr = set_task_mr or _default_set_task_mr
    do_update_status = update_task_status or _default_update_task_status
    do_record_audit = record_audit or record_mr_audit
    do_signal_mr_created = signal_mr_created or _default_signal_mr_created

    # Step 0 — idempotency pre-check (T8.5.followup-b).  A rapid
    # double-click on the "Create MR" button — or a retry from a future
    # MCP/CLI client — must not fire two forge ``CreateMR`` calls; the
    # second would either succeed with a duplicate (some providers) or
    # fail with a provider-specific "already exists" error whose shape
    # is not parseable by our status mapper.  Catch the race here, on
    # the Council side, so the operator sees a clear ALREADY_EXISTS
    # response carrying the existing MR's URL instead of a 503.  A
    # GetTask failure (state-service down, task deleted mid-flight)
    # propagates verbatim; we will NOT proceed with a forge call when
    # we cannot prove the task row is in the "no MR yet" state.
    mr_provider_id, mr_web_url = await do_get_task_mr_fields(
        task_id=task_id, repo_name=repo_name,
    )
    if mr_provider_id:
        raise MRAlreadyExistsError(
            task_id=task_id,
            provider_mr_id=mr_provider_id,
            mr_web_url=mr_web_url,
        )

    # Step 1 — forge call (mandatory).  Either ValueError (validation)
    # or CreateMrDispatchError (forge / transport) propagates verbatim
    # to the caller.  Both shapes the servicer already maps.
    result = await do_dispatch(
        user_id=user_id,
        provider=provider,
        provider_repo_id=provider_repo_id,
        source_branch=source_branch,
        target_branch=target_branch,
        title=title,
        description=description,
    )

    # Step 2 — stamp MR fields onto the task row (best-effort).
    # SetTaskMR partial-update shape: empty strings mean "leave
    # unchanged" so the sweep's later updates don't reset our fields.
    try:
        await do_set_task_mr(
            task_id=task_id,
            mr_provider_id=result.provider_mr_id,
            mr_state=result.mr_state,
            mr_web_url=result.web_url,
            mr_target_branch=result.target_branch,
            repo_name=repo_name,
        )
    except Exception:
        logger.warning(
            "SetTaskMR failed after MR creation for task=%s "
            "(MR exists on forge, sweep will catch up): "
            "provider_mr_id=%s",
            task_id, result.provider_mr_id,
            exc_info=True,
        )

    # Step 3 — flip task status to "submitted" (best-effort).  Status
    # flip is what makes ``task_mr_poll`` pick the task up — without it
    # the sweep filter (status="submitted") excludes the row.  But we
    # still don't block on this because: (a) operator can manually
    # retry by clicking the «Submitted» badge in the UI; (b) the next
    # SetTaskMR call from the sweep will see a non-submitted task and
    # the operator can drive a manual sweep via the existing affordance.
    try:
        await do_update_status(
            task_id=task_id,
            status="submitted",
        )
    except Exception:
        logger.warning(
            "UpdateTask status='submitted' failed after MR creation for "
            "task=%s provider_mr_id=%s — task_mr_poll won't pick this "
            "task up until status is flipped manually",
            task_id, result.provider_mr_id,
            exc_info=True,
        )

    # Step 4 — audit row (best-effort).  The writer itself swallows
    # errors per its contract; we wrap defensively in case a test
    # injects a mis-behaving writer (the writer interface is wide and
    # nothing structurally prevents a stray exception escaping).
    try:
        await do_record_audit(
            user_id=user_id,
            project_id=project_id,
            task_id=task_id,
            action="created",
            payload_extra=_audit_payload_extra(result, title=title),
        )
    except Exception:
        logger.warning(
            "MR audit emit raised for task=%s (caller broke best-effort "
            "contract; ignoring)",
            task_id,
            exc_info=True,
        )

    # Step 5 — signal ``TaskLifecycleWorkflow.mr_created`` so the
    # workflow advances ``active → submitted`` (P8.5, T8.5). Best-effort
    # — the persisted ``status='submitted'`` from step 3 is what
    # ``task_mr_poll`` keys on; the signal is what makes the workflow's
    # own state machine wake from its ``_wait_for_signal_or_abandon``
    # in step 3, so the subsequent ``mr_merged`` signal from the sweep
    # is observed (the workflow advances submitted → completed). A
    # failure here means the workflow stays at its own internal step 3
    # forever even though the DB row is correct — operator-visible
    # symptom is the task pill stuck on `active` in some UI corners
    # that read workflow state directly; the sidebar (which reads the
    # DB row) shows submitted correctly.
    try:
        await do_signal_mr_created(task_id=task_id)
    except Exception:
        logger.warning(
            "SignalMrCreated failed after MR creation for task=%s "
            "provider_mr_id=%s — TaskLifecycleWorkflow won't advance "
            "from active until the workflow is restarted or the signal "
            "is fired manually",
            task_id, result.provider_mr_id,
            exc_info=True,
        )

    return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _audit_payload_extra(
    result: CreateMrResult,
    *,
    title: str,
) -> dict[str, Any]:
    """Audit payload — captures the forge-side identity tuple + title +
    target branch.  ``description`` is intentionally NOT included to
    keep audit rows compact (descriptions can be paragraphs of free
    text and bloat the audit_log fast)."""
    return {
        "provider_mr_id": result.provider_mr_id,
        "number": result.number,
        "web_url": result.web_url,
        "title": title,
        "source_branch": result.source_branch,
        "target_branch": result.target_branch,
    }


# ---------------------------------------------------------------------------
# Default state-service writers
# ---------------------------------------------------------------------------


async def _default_get_task_mr_fields(
    *,
    task_id: str,
    repo_name: str = "",
) -> tuple[str, str]:
    """Production wrapper around state-service ``GetTask``.

    Returns ``(mr_provider_id, mr_web_url)`` tuple for the idempotency
    pre-check (T8.5.followup-b).  Empty strings ↔ no MR yet.

    Errors propagate verbatim:
      * ``NOT_FOUND`` — task was deleted; the servicer maps it to
        ``INVALID_ARGUMENT`` so the api-gateway returns 400 (operator's
        click targets a stale row).
      * ``UNAVAILABLE`` — state-service flap; the servicer leaves it as
        ``UNAVAILABLE`` → 503 so the operator retries cleanly.
    """
    from ai_council_proto.ai_council.state.v1 import (
        GetTaskRequest,
        StateServiceStub,
    )
    from ai_council_shared.grpc_client import close_channel_safely, create_stub

    from rag_service.config import settings

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.get_task(GetTaskRequest(task_id=task_id))
        # Both fields default to empty string when the column is NULL
        # (state-service surface contract, T1.9.a).  Tuple shape keeps
        # the glue test boundary minimal.
        if repo_name:
            # ADR-046 (M5.4): per-repo replay protection — the MR identity
            # of a multi-repo task lives in repo_state, not the legacy
            # columns.
            import json as _json

            try:
                state = _json.loads(resp.task.repo_state_json or "{}")
            except ValueError:
                state = {}
            entry = state.get(repo_name) or {}
            return (
                str(entry.get("mr_provider_id") or ""),
                str(entry.get("mr_web_url") or ""),
            )
        return (resp.task.mr_provider_id, resp.task.mr_web_url)
    finally:
        await close_channel_safely(channel)


async def _default_set_task_mr(
    *,
    task_id: str,
    mr_provider_id: str,
    mr_state: str,
    mr_web_url: str,
    mr_target_branch: str,
    repo_name: str = "",
) -> None:
    """Production wrapper around state-service ``SetTaskMR``.

    Same one-shot channel pattern as the rag-service ``dispatch_*``
    helpers.  Imports inline so tests that don't exercise this path
    don't pay for the gRPC machinery.
    """
    from ai_council_proto.ai_council.state.v1 import (
        SetTaskMrRequest,
        StateServiceStub,
    )
    from ai_council_shared.grpc_client import close_channel_safely, create_stub

    from rag_service.config import settings

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.set_task_mr(
            SetTaskMrRequest(
                task_id=task_id,
                mr_provider_id=mr_provider_id,
                mr_state=mr_state,
                mr_web_url=mr_web_url,
                mr_target_branch=mr_target_branch,
                repo_name=repo_name,
            ),
        )
    finally:
        await close_channel_safely(channel)


async def _default_update_task_status(
    *,
    task_id: str,
    status: str,
) -> None:
    """Production wrapper around state-service ``UpdateTask``.

    Only flips the ``status`` column; other partial-update fields are
    empty strings (= "leave unchanged") per the proto contract.
    """
    from ai_council_proto.ai_council.state.v1 import (
        StateServiceStub,
        UpdateTaskRequest,
    )
    from ai_council_shared.grpc_client import close_channel_safely, create_stub

    from rag_service.config import settings

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.update_task(
            UpdateTaskRequest(task_id=task_id, status=status),
        )
    finally:
        await close_channel_safely(channel)


async def _default_signal_mr_created(*, task_id: str) -> None:
    """Production wrapper around orchestrator ``SignalMrCreated``.

    Signal-only RPC: the orchestrator forwards to
    ``TaskLifecycleWorkflow.mr_created`` (signal handler defined in
    ``workflows/task_lifecycle.py``). The orchestrator already collapses
    a terminated workflow into ``delivered=false`` rather than raising —
    we treat both shapes as success because the persisted task row
    (``status='submitted'`` + ``mr_*`` columns) is authoritative for
    ``task_mr_poll`` regardless of workflow health.
    """
    from ai_council_proto.ai_council.orchestrator.v1 import (
        OrchestratorServiceStub,
        SignalMrCreatedRequest,
    )
    from ai_council_shared.grpc_client import close_channel_safely, create_stub

    from rag_service.config import settings

    stub, channel = create_stub(OrchestratorServiceStub, settings.orchestrator_host)
    try:
        await stub.signal_mr_created(SignalMrCreatedRequest(task_id=task_id))
    finally:
        await close_channel_safely(channel)


__all__ = ["MRAlreadyExistsError", "create_mr_for_task"]
