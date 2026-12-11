"""Push audit_log writer (T8.3.4.c.1, ADR-023 / ADR-024).

Every push attempt — successful or refused — emits one
``audit_log`` row through state-service ``RecordAudit``.  The audit
captures the operator's intent, the policy decision, and the
outcome so post-hoc review can reconstruct who tried to push what
to which branch and why the system allowed or refused the push.

Design principles (mirror ``graph_service.audit.StateServiceAuditEmitter``):

* **Best-effort**: state-service outages MUST NOT block a push.  The
  T8.3.4.b glue fires this writer alongside the policy/dispatch
  result and never branches on whether the audit succeeded.  Failures
  are logged at WARNING and swallowed.
* **Synchronous**: the writer awaits the RPC so a healthy state-
  service guarantees durable audit before the operator sees a result.
  Durability is the whole point of the subsystem.
* **One-shot channel**: per-call ``create_channel`` + close in
  ``finally``; pushes are one-click low-frequency actions, no pooling
  needed.  Same pattern as the rag-service ``dispatch_*`` helpers.
* **Pluggable**: the ``state_stub_factory`` parameter lets tests
  inject lightweight stubs without touching grpclib internals.

Wire shape:

* ``entity_type = "workspace.push"`` — distinct from
  graph-service's existing audit kinds (``convention``,
  ``knowledge``, ``draft``).
* ``entity_id = task_id`` — pushes are per-task; one row per
  click, ordered by ``at`` timestamp.
* ``action`` ∈ ``{"pushed", "policy_blocked",
  "confirmations_missing", "dispatch_failed"}`` — covers the four
  terminal points of the T8.3.4.b glue.
* ``payload_after_json`` — JSON-encoded snapshot of the push
  context (branch, force_push, decision reasons, confirmed
  reasons, agent-side error if any).  Designed to be self-
  describing for ops who pull rows without joining other tables.
* ``payload_before_json`` — empty (``""``) for push events;
  pushes have no "before state" the way mutations do.
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from rag_service.audit_emit import (
    StateStubFactory,
    emit_audit_row,
    merge_payload,
)

logger = logging.getLogger(__name__)


# Stable action vocabulary for ``workspace.push`` audit rows.  Old
# rows must continue to deserialise — never repurpose a value.
PushAuditAction = Literal[
    "pushed",                       # Allow path: agent dispatched + push succeeded.
    "policy_blocked",               # PolicyBlockedError: BLOCK reason fired.
    "confirmations_missing",        # PolicyConfirmationsMissingError: delta non-empty.
    "dispatch_failed",              # PushDispatchError: agent / git push failed.
    # T-WD-011 — pre-MR critical-smell gate refused.  Payload carries
    # the smells that fired (smell_type, severity, file_path,
    # entity_fqn, description).  No "overridden" sibling — smells are
    # structural defects, not user-defined rules, so admin override
    # has no defensible semantics.
    "smell_delta_violation",
    # Historical: ``must_convention_violation`` /
    # ``must_convention_acknowledged`` were written by the T-WD-012
    # pre-MR acknowledgement gate (2026-05-03 redesign), removed when
    # must-conventions were demoted to advisory.  Old audit rows
    # carrying those action codes deserialise as plain strings; we
    # just stopped writing new ones.
]


# entity_type — distinct from graph-service's existing audit kinds.
ENTITY_TYPE = "workspace.push"


async def record_push_audit(
    *,
    user_id: str,
    project_id: str,
    task_id: str,
    branch: str,
    force_push: bool,
    action: PushAuditAction,
    payload_extra: dict[str, Any] | None = None,
    state_stub_factory: StateStubFactory | None = None,
) -> None:
    """Persist one audit_log row for a workspace push attempt.

    Args:
        user_id: Council session user (recorded as ``actor_id``).
        project_id: Project the task belongs to (recorded for fast
            project-scoped audit views).
        task_id: Task identifier — recorded as ``entity_id``.
        branch: Local branch the operator tried to push.
        force_push: Operator's explicit force-push flag.
        action: One of the four canonical action codes above.
        payload_extra: Additional fields to merge into
            ``payload_after_json`` — e.g. ``{"blocks": [...],
            "requires_confirmation": [...], "confirmed_reasons":
            [...], "error": "..."}``.  Caller-controlled so the
            T8.3.4.b glue can pack whatever the call site has at
            hand without a switch on action here.  Reserved keys
            (``branch``, ``force_push``, ``action``) are NOT
            overwritten by ``payload_extra`` — the writer's
            structural fields take priority.
        state_stub_factory: Override for the state-service stub
            source.  Defaults to the shared one-shot channel in
            ``audit_emit``.

    Returns:
        None.  Failures are logged at WARNING and silently
        swallowed — the push flow never branches on audit success.
    """
    await emit_audit_row(
        entity_type=ENTITY_TYPE,
        entity_id=task_id,
        action=action,
        actor_id=user_id,
        project_id=project_id,
        payload=merge_payload(
            {"branch": branch, "force_push": force_push, "action": action},
            payload_extra,
        ),
        state_stub_factory=state_stub_factory,
    )
