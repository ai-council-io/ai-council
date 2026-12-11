"""MR audit_log writer (T8.4, ADR-023 / ADR-024).

Best-effort writer for one ``audit_log`` row per workspace «Create MR»
click — captures actor, target task, MR identity (forge-side id + URL),
target branch, and the four-field canonical envelope alongside the
existing :mod:`push_audit` family.

Design principles mirror :mod:`push_audit`:

* **Best-effort**: state-service outages MUST NOT block MR creation.
  The caller fires this writer alongside the forge round-trip and never
  branches on whether the audit succeeded.  Failures are logged at
  WARNING and swallowed.
* **Synchronous**: writer awaits the RPC so a healthy state-service
  guarantees durable audit before the operator sees a result.  Durability
  is the whole point of the subsystem.
* **One-shot channel**: per-call ``create_channel`` + close in
  ``finally``; create-MR is a one-click low-frequency action, no pooling
  needed.
* **Pluggable**: the ``state_stub_factory`` parameter lets tests inject
  lightweight stubs without touching grpclib internals.

Wire shape:

* ``entity_type = "workspace.mr"`` — distinct from :mod:`push_audit`'s
  ``"workspace.push"`` and graph-service's ``convention`` /
  ``knowledge`` / ``draft`` kinds.
* ``entity_id = task_id`` — MR creates are per-task; one row per click.
* ``action`` — currently the ``"created"`` literal.  The vocabulary is
  open-ended for future MR-related events (close / reopen / merge_to_main
  observed by the sweep, etc.); add new literals to :data:`MrAuditAction`
  rather than repurposing existing values.
* ``payload_after_json`` — JSON-encoded snapshot of the create context
  (provider_mr_id, web_url, title, target_branch).  Designed to be
  self-describing.
* ``payload_before_json`` — empty (``""``) — MR creation has no
  "before state" the way mutations do.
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


# Stable action vocabulary for ``workspace.mr`` audit rows.  Old rows
# must continue to deserialise — never repurpose a value.
MrAuditAction = Literal[
    "created",  # MR opened on the forge; mr_provider_id stamped onto task.
]


# entity_type — distinct from graph-service / push audit kinds.
ENTITY_TYPE = "workspace.mr"


async def record_mr_audit(
    *,
    user_id: str,
    project_id: str,
    task_id: str,
    action: MrAuditAction,
    payload_extra: dict[str, Any] | None = None,
    state_stub_factory: StateStubFactory | None = None,
) -> None:
    """Persist one audit_log row for a workspace MR event.

    Args:
        user_id: Council session user (recorded as ``actor_id``).
        project_id: Project the task belongs to.
        task_id: Task identifier — recorded as ``entity_id``.
        action: One of the canonical :data:`MrAuditAction` literals.
        payload_extra: Additional fields merged into
            ``payload_after_json`` (e.g. ``{"provider_mr_id": "42",
            "web_url": "...", "title": "...", "target_branch":
            "main"}``).  Reserved key (``action``) is NOT overwritten
            by ``payload_extra``.
        state_stub_factory: Override for the state-service stub source.
            Defaults to the shared one-shot channel in ``audit_emit``.

    Returns:
        None.  Failures are logged at WARNING and silently swallowed —
        the MR-create flow never branches on audit success.
    """
    await emit_audit_row(
        entity_type=ENTITY_TYPE,
        entity_id=task_id,
        action=action,
        actor_id=user_id,
        project_id=project_id,
        payload=merge_payload({"action": action}, payload_extra),
        state_stub_factory=state_stub_factory,
    )
