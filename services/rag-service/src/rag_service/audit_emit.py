"""One way to write an ``audit_log`` row, for every rag-service flow that does.

The mechanism is identical wherever it appears — build one ``AuditEntry``, send
it on a one-shot state-service channel, swallow the failure so the flow it
describes is never blocked by its own bookkeeping — and it was written out twice
(``mr_audit``, ``push_audit``) before a third caller arrived. Two copies of one
idea is the defect this base has already paid for more than once, and the third
copy is where they start disagreeing: one of them grows a retry, or stops
sorting the payload, or logs at a different level, and nobody notices because
audit rows are read months later.

So the emit lives here and the callers keep only what is genuinely theirs: the
entity type, the action vocabulary and the structural payload fields. Those ARE
per-flow — an audit row whose action strings are invented at the call site
cannot be queried — which is why this module deliberately does not try to own
them.

**Best-effort by design.** A failed audit write is logged at WARNING and
swallowed. The alternative is refusing an operation the user already asked for
because the record of it could not be written, which trades a real action for a
paper trail; the flows here (push, MR create, whole-project export) all take the
same position, and it is stated once rather than three times.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Protocol

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AuditEntry,
    RecordAuditRequest,
    RecordAuditResponse,
    StateServiceStub,
)
from ai_council_shared.grpc_client import (
    one_shot_call,
)

from rag_service.config import settings

logger = logging.getLogger(__name__)


class SupportsRecordAudit(Protocol):
    """Subset of ``StateServiceStub`` this module depends on.

    Tests inject lightweight stubs implementing only this method — the same
    Protocol pattern as the other rag-service helpers.
    """

    async def record_audit(
        self, request: RecordAuditRequest,
    ) -> RecordAuditResponse: ...


StateStubFactory = Callable[[], SupportsRecordAudit]


async def emit_audit_row(
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    actor_id: str,
    project_id: str,
    payload: dict[str, Any],
    state_stub_factory: StateStubFactory | None = None,
) -> None:
    """Persist one audit row. Never raises, never blocks the caller's flow.

    ``payload`` is written as ``payload_after_json``; there is no before-state
    for the events that come through here (a push, an MR creation, an export all
    describe something that happened, not a field that changed).
    """
    factory = state_stub_factory or _default_state_stub_factory
    stub = factory()
    try:
        await stub.record_audit(
            RecordAuditRequest(
                entries=[
                    AuditEntry(
                        entity_type=entity_type,
                        entity_id=entity_id,
                        action=action,
                        actor_id=actor_id,
                        project_id=project_id,
                        payload_before_json="",
                        payload_after_json=encode_payload(payload),
                        at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
                    ),
                ],
            ),
        )
    except Exception:
        logger.warning(
            "audit emit failed: entity_type=%s entity=%s action=%s project=%s",
            entity_type, entity_id, action, project_id,
            exc_info=True,
        )


def encode_payload(payload: dict[str, Any]) -> str:
    """JSON-encode an audit payload deterministically.

    ``sort_keys=True`` so byte-identical inputs produce byte-identical rows —
    useful when diffing audit history in a DR drill. ``default=str`` catches a
    rogue datetime or Path without crashing the emit; an unencodable payload
    degrades to its repr rather than losing the row, because a row that says
    less is still evidence and a missing row is not.
    """
    try:
        return json.dumps(payload, default=str, sort_keys=True)
    except (TypeError, ValueError):
        logger.warning("audit payload not JSON-serialisable; falling back to repr")
        return json.dumps({"repr": repr(payload)})


def merge_payload(
    structural: dict[str, Any], extra: dict[str, Any] | None,
) -> dict[str, Any]:
    """Structural fields win over caller-supplied ones.

    Defensive against a call site that shadows ``action`` (or ``branch``, or
    whichever field the flow's queries key on) with something of its own.
    """
    payload = dict(structural)
    if extra:
        for key, value in extra.items():
            if key not in payload:
                payload[key] = value
    return payload


def _default_state_stub_factory() -> SupportsRecordAudit:
    """Production stub source — short-lived channel per RPC."""
    return _OneShotStateStub()


class _OneShotStateStub:
    """T31 locals-only pattern — channel + stub never on self."""

    async def record_audit(
        self, request: RecordAuditRequest,
    ) -> RecordAuditResponse:
        return await one_shot_call(
            StateServiceStub,
            settings.state_service_host,
            lambda stub: stub.record_audit(request),
        )


__all__ = [
    "StateStubFactory",
    "SupportsRecordAudit",
    "emit_audit_row",
    "encode_payload",
    "merge_payload",
]
