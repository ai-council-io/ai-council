"""Re-checking every stored diagram of a project against the validator (ADR-054).

`revalidate_knowledge` reads the project's live entries, sends each body that needs it through the
diagram validator and writes back the body it repaired; a body it left as it was gets only the
validator's new state, and only when that state changed. A body that cannot be repaired is
reported in `broken` and the pass goes on. Writing a single entry lives in
`graph_service.domain.knowledge.entries`.

It re-checks heads only. A revision (ADR-233) was validated by the edit that wrote it and is never rewritten —
later texts name its hash in `based_on`; one written while the validator was unreachable carries no
``unvalidated`` stamp and is not looked at again here.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from graph_service.diagram_validation import (
    DiagramValidator,
    InvalidDiagramError,
    NullDiagramValidator,
    needs_validation,
)
from graph_service.domain.knowledge.node_props import body_params
from graph_service.domain.knowledge.rows import _knowledge_hash_from_row

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


_REVALIDATE_SELECT_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid}) "
    "WHERE k.deleted_at IS NULL AND k.archived_at IS NULL "
    "AND k.provisional_until IS NULL AND k.held_reason IS NULL "
    "AND (k.is_draft IS NULL OR k.is_draft <> 'true') "
    "RETURN k.fqn AS fqn, k.type AS type, k.title AS title, k.content AS content, "
    "k.format AS format, k.tags AS tags, k.affected_patterns AS affected_patterns, "
    "k.validation_state AS validation_state"
)

_REVALIDATE_WRITE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "SET k.content = $content, k.content_chars = $content_chars, k.requirements_named = $requirements_named, "
    "k.requirements_named_rule = $requirements_named_rule, k.format = $fmt, "
    "k.validation_state = $validation_state, k.content_hash = $content_hash, "
    "k.updated_at = datetime()"
)

_REVALIDATE_STAMP_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "SET k.validation_state = $validation_state"
)


async def revalidate_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    validator: DiagramValidator | None = None,
) -> dict[str, Any]:
    """Re-check every diagram-bearing body in the project (ADR-054).

    Entries written before validation existed were never looked at, and one stored
    while the validator was unreachable is stamped ``unvalidated``. This is how both
    get caught up.

    Two things it deliberately does NOT do, because the obvious implementation —
    replaying every entry through ``update_knowledge`` — does them by accident:

    * It never touches ``author_ids``. Re-checking a diagram is not authorship;
      running the sweep must not quietly make the operator a co-author of every
      entry in the project.
    * It only writes ``updated_at`` for a body it actually changed. A sweep that
      bumped the timestamp of every clean entry would leave the whole knowledge
      list reading "updated just now" and destroy the one signal that says which
      entries are moving.

    A body that cannot be repaired is reported, not raised on: one broken diagram
    must not abort the sweep for the rest.
    """
    val = validator or NullDiagramValidator()
    rows = await repo.query(_REVALIDATE_SELECT_CYPHER, pid=project_id)

    checked = 0
    repaired: list[dict[str, Any]] = []
    broken: list[dict[str, Any]] = []

    for row in rows:
        content = row.get("content") or ""
        fmt = row.get("format") or "markdown"
        if not needs_validation(content, fmt):
            continue

        checked += 1
        fqn = row.get("fqn", "")
        title = row.get("title", "")

        try:
            outcome = await val.validate(content, fmt)
        except InvalidDiagramError as exc:
            broken.append({"fqn": fqn, "title": title, "error": exc.report})
            continue

        body_moved = outcome.content != content or outcome.fmt != fmt
        if not body_moved:
            if outcome.state != row.get("validation_state"):
                await repo.query(
                    _REVALIDATE_STAMP_CYPHER,
                    fqn=fqn, pid=project_id, validation_state=outcome.state,
                )
            continue

        await repo.query(
            _REVALIDATE_WRITE_CYPHER,
            fqn=fqn,
            pid=project_id,
            **body_params(outcome.content),
            fmt=outcome.fmt,
            validation_state=outcome.state,
            content_hash=_knowledge_hash_from_row(
                row, content=outcome.content, fmt=outcome.fmt,
            ),
        )
        repaired.append({
            "fqn": fqn,
            "title": title,
            "type": row.get("type", "note"),
            # The caller re-indexes the vector, so it needs the body we stored.
            "content": outcome.content,
            "fixes": outcome.fixes,
        })

    logger.info(
        "Revalidated knowledge for %s: checked=%d repaired=%d broken=%d",
        project_id, checked, len(repaired), len(broken),
    )
    return {"checked": checked, "repaired": repaired, "broken": broken}
