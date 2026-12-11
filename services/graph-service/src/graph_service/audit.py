"""Audit emitter for convention/knowledge/draft mutations (ADR-023, P0.1).

Graph-service mirrors every successful mutation on ``:Convention``,
``:KnowledgeEntry`` and user draft-mode toggles to the state-service
``audit_log`` table via the ``RecordAudit`` gRPC RPC. Postgres WAL then
acts as the authoritative immutable history, independent of Neo4j.

Design principles:

* Best-effort: a state-service outage must **never** block a mutation.
  Failures are logged at WARNING and swallowed.
* Synchronous: the emitter awaits the RPC so that a healthy state-service
  guarantees durable audit before the caller sees success. Durability is
  the whole point of this subsystem.
* Pluggable: :class:`AuditEmitter` can be swapped for a no-op in tests or
  when ``audit_log_enabled`` is ``False``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AuditEntry,
    RecordAuditRequest,
    StateServiceStub,
)
from ai_council_shared.default_conventions import DEFAULT_CONVENTION_MARKER
from ai_council_shared.grpc_client import close_channel_safely, create_stub

if TYPE_CHECKING:
    from graph_service.domain.call_markup_repair import KnowledgeRepair
    from graph_service.domain.conventions import BindingReconciliation

logger = logging.getLogger(__name__)


class AuditEmitter(Protocol):
    """Contract for the audit emitter (real + no-op implementations)."""

    async def emit(
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        actor_id: str = "",
        project_id: str = "",
        payload_before: dict[str, Any] | None = None,
        payload_after: dict[str, Any] | None = None,
    ) -> None:
        """Persist a single audit entry. Never raises."""


class NullAuditEmitter:
    """No-op emitter used when audit logging is disabled or in tests."""

    async def emit(  # noqa: PLR0913 — mirrors AuditEmitter protocol
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        actor_id: str = "",
        project_id: str = "",
        payload_before: dict[str, Any] | None = None,
        payload_after: dict[str, Any] | None = None,
    ) -> None:
        return


class StateServiceAuditEmitter:
    """Calls ``StateService.RecordAudit`` for every mutation."""

    def __init__(self, state_service_host: str) -> None:
        self._host = state_service_host

    async def emit(  # noqa: PLR0913 — mirrors AuditEmitter protocol
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        actor_id: str = "",
        project_id: str = "",
        payload_before: dict[str, Any] | None = None,
        payload_after: dict[str, Any] | None = None,
    ) -> None:
        entry = AuditEntry(
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            actor_id=actor_id,
            project_id=project_id,
            payload_before_json=_encode_payload(payload_before),
            payload_after_json=_encode_payload(payload_after),
            at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
        )
        stub, channel = create_stub(StateServiceStub, self._host)
        try:
            await stub.record_audit(RecordAuditRequest(entries=[entry]))
        except Exception:
            # Durability degrades gracefully — we never block the mutation
            # on state-service health. An outage is logged here so operators
            # can notice without the user-facing flow breaking.
            logger.warning(
                "Audit emit failed for %s %s %s (project=%s)",
                entity_type, action, entity_id, project_id,
                exc_info=True,
            )
        finally:
            await close_channel_safely(channel)


async def emit_seed_updates(
    audit: AuditEmitter,
    project_id: str,
    updated: list[dict[str, str]],
) -> None:
    """Record one ``seed_update`` entry per default convention refreshed in place.

    CREATING a default stays unaudited — it is bootstrap, and it re-runs on every
    startup. Rewriting the text of a convention that already exists is a real
    mutation of a node an operator has been reading and relying on, so it belongs
    in ADR-023's durable history: without it, a rule would appear to change
    wording by itself. ``updated`` carries only the conventions actually
    refreshed (an un-edited copy whose YAML text did not move reports nothing),
    so a steady-state re-run emits no audit at all.

    Shared by both seed entry points — the ``SeedDefaultConventions`` RPC and the
    startup backfill, which calls the domain directly.
    """
    for entry in updated:
        await audit.emit(
            entity_type="convention",
            entity_id=entry["fqn"],
            action="seed_update",
            project_id=project_id,
            payload_after={
                "name": entry["name"],
                "seeded_default": DEFAULT_CONVENTION_MARKER,
            },
        )


async def emit_rekeys(audit: AuditEmitter, moved: list[dict[str, str]]) -> None:
    """Record a convention moved off the empty-slug identity (ADR-141), under BOTH identities.

    Under the old one because that is where the history of every rule the empty slug swallowed
    lives — a reader following `<project>::convention/` must learn where the surviving rule went.
    Under the new one because that is where the rule is read from now. Action ``update``: the
    identity changed, nothing else did. ``moved`` carries only the moves the graph made, so a
    steady-state start emits nothing.
    """
    for move in moved:
        before = {"fqn": move["old_fqn"], "name": move["name"]}
        after = {
            "fqn": move["new_fqn"],
            "reason": (
                "ADR-141: the name has no Latin letter or digit, so the pre-ADR-141 slug was empty and the "
                "identity ended in '/'; moved to an identity of its own at startup"
            ),
        }
        for entity_id in (move["old_fqn"], move["new_fqn"]):
            await audit.emit(
                entity_type="convention",
                entity_id=entity_id,
                action="update",
                project_id=move["project_id"],
                payload_before=before,
                payload_after=after,
            )


async def emit_binding_reconciliations(
    audit: AuditEmitter, reconciled: Iterable[BindingReconciliation],
) -> None:
    """Record each convention whose stored binding lost a half its scope never read (ADR-148).

    The removed half lives on only in ``payload_before``, so this row is the whole undo. Action
    ``update``: the binding and the body hash changed, nothing else did. ``reconciled`` carries
    only what the graph actually wrote, so a steady-state start emits nothing.
    """
    for rule in reconciled:
        await audit.emit(
            entity_type="convention",
            entity_id=rule.fqn,
            action="update",
            project_id=rule.project_id,
            payload_before={
                "name": rule.name,
                "scope": rule.scope,
                "binding_conditions": rule.conditions_before,
                "path_globs": list(rule.globs_before),
                "content_hash": rule.content_hash_before,
            },
            payload_after={
                "name": rule.name,
                "scope": rule.scope,
                "binding_conditions": rule.conditions_after,
                "path_globs": list(rule.globs_after),
                "content_hash": rule.content_hash_after,
                "reason": (
                    "ADR-148: the stored binding carried a half its scope never reads — "
                    "conditions are read only for scope='entity', globs only for scope='path' — "
                    "and it was taken away at startup"
                ),
            },
        )


async def emit_knowledge_repairs(audit: AuditEmitter, repairs: Iterable[KnowledgeRepair]) -> None:
    """Record each body the startup repair took the call's markup out of (ADR-144).

    ``payload_before`` carries the body exactly as it was stored, and the entry's own value of every
    list field the repair rewrote, which is what makes each decision reversible: the pass writes
    nothing an operator cannot put back from this row. ``discarded`` is every value written inside
    the body that the entry's own field won over, as written; ``kept_below`` a paragraph edited in
    below the markup that stays in the body. Action ``update``, actor empty — a system pass, the
    same shape the ADR-141 re-key records.
    """
    for repair in repairs:
        before: dict[str, Any] = {"content": repair.was, **repair.was_fields}
        after: dict[str, Any] = {
            "content": repair.content,
            "removed": repair.removed,
            "reason": (
                "ADR-144: the body carried the markup of the tool call that wrote it; removed at "
                "startup. Values written inside it filled empty fields and added tags; where one "
                "disagreed with the entry's own field, the field won and the value is listed under "
                "`discarded`"
            ),
        }
        for field in ("tags", "affected_patterns"):
            value = getattr(repair, field)
            if value is not None:
                after[field] = value
        if repair.discarded:
            after["discarded"] = [{"parameter": name, "value": value} for name, value in repair.discarded]
        if repair.kept_below:
            after["kept_below"] = repair.kept_below
        await audit.emit(
            entity_type="knowledge",
            entity_id=repair.fqn,
            action="update",
            project_id=repair.project_id,
            payload_before=before,
            payload_after=after,
        )


async def emit_retirements(
    audit: AuditEmitter,
    project_id: str,
    retired: list[dict[str, str]],
) -> None:
    """Record one ``retire`` entry per convention the default set switched off.

    Seeding a default is a system bootstrap and stays unaudited (it re-runs on
    every startup). Retirement is different: it disables a node a human authored,
    so ADR-023's durable history must capture it. ``retired`` carries only the
    conventions whose state actually flipped, so a re-run emits nothing.

    Shared by both seed entry points — the ``SeedDefaultConventions`` RPC and the
    startup backfill, which calls the domain directly.
    """
    for entry in retired:
        await audit.emit(
            entity_type="convention",
            entity_id=entry["fqn"],
            action="retire",
            project_id=project_id,
            payload_before={"enabled": True},
            payload_after={
                "enabled": False,
                "retired_by": DEFAULT_CONVENTION_MARKER,
                "superseded_by_fqn": entry["superseded_by_fqn"],
            },
        )


def _encode_payload(payload: dict[str, Any] | None) -> str:
    if payload is None:
        return ""
    try:
        return json.dumps(payload, default=str, sort_keys=True)
    except (TypeError, ValueError):
        # Payload has an unencodable object (shouldn't happen for the
        # dicts we emit) — degrade to a stringified version rather than
        # losing the audit entry.
        logger.warning("Audit payload not JSON-serialisable; falling back to repr")
        return json.dumps({"repr": repr(payload)})
