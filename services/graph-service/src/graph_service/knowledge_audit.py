"""One shape of the audit row for every write that reaches an existing knowledge entry (BR-1.6, ADR-023).

A road that writes over an entry's body keeps what it replaced in ``payload_before`` — the entry as
`prior_state` reads it, the read `update_knowledge` has always taken. A road that moves a mark (archive,
deletion, draft) says which mark, before and after. The action names what happened: a store by title
that found its entry is an ``update``, not a ``create``.

`tests/unit/test_contracts/test_every_write_by_an_existing_entry_leaves_its_audit_row.py` holds every
such road to this; `record_knowledge_tree` is the one declared exception there.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from graph_service.domain.knowledge.prior_state import WRITTEN_OVER

if TYPE_CHECKING:
    from graph_service.audit import AuditEmitter


@dataclass(frozen=True)
class Written:
    """Which entry a write reached, in which project, and who wrote."""

    fqn: str
    project_id: str
    actor_id: str = ""


async def record(
    audit: AuditEmitter, action: str, at: Written,
    before: dict[str, Any] | None = None, after: dict[str, Any] | None = None,
) -> None:
    """One audit row for one write to one knowledge entry."""
    await audit.emit(
        entity_type="knowledge", entity_id=at.fqn, action=action, actor_id=at.actor_id,
        project_id=at.project_id, payload_before=before, payload_after=after,
    )


async def record_store(audit: AuditEmitter, project_id: str, actor_id: str, result: dict[str, Any]) -> None:
    """The row of a `create_knowledge` that landed: a ``create``, or an ``update`` of the entry its title found.

    Takes the prior state off ``result``, which the caller then sends as the answer.
    """
    before = result.pop(WRITTEN_OVER, None)
    action = "update" if result.get("upserted") else "create"
    await record(audit, action, Written(str(result.get("fqn", "")), project_id, actor_id), before, result)


def keep_written_over(result: dict[str, Any], before: dict[str, Any] | None) -> None:
    """Keep ``before`` for the row of an import that landed on that very entry; elsewhere it replaced nothing."""
    if before is not None and before.get("fqn") == result.get("final_fqn"):
        result[WRITTEN_OVER] = before


def mark(name: str, now: object, **after: object) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(before, after)`` of a write that flipped one boolean mark, the rest of ``after`` beside it."""
    return {name: not now}, {name: now, **after}
