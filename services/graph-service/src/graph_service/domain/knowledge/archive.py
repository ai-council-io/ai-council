"""Archiving a knowledge entry and bringing it back.

An archived entry stays in the graph and keeps its anchors, but no delivery road hands it to a
reader (`queries._DELIVERY_FILTER`). `archive_knowledge` stamps it with a reason;
`unarchive_knowledge` removes the stamp, and says so as an outcome when there was none to remove.
Deleting an entry lives in `graph_service.domain.knowledge.lifecycle`.

Both reach every line the entry is on and keep no revision (ADR-233 BR-D4), so while edits are revisions they are
made from a line the head stands on only (:func:`line_edits.unless_on_the_head_s_line`); a branch that wants the
entry gone on itself alone deletes it there, which leaves a tombstone of that branch.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.queries import ARCHIVE_KNOWLEDGE_CYPHER, UNARCHIVE_KNOWLEDGE_CYPHER
from graph_service.rows import text

if TYPE_CHECKING:
    from graph_service.domain import visibility
    from graph_service.repository import Neo4jRepository


def _not_on_your_branch(fqn: str, *, undoing: bool) -> dict[str, Any]:
    """The refusal of an archive, or of its undoing, from a line the entry's head is not on."""
    error = (
        "Unarchiving brings this entry back on every branch it is on, and it is not on yours: unarchive it from a "
        "branch it is on"
        if undoing else
        "Archiving stops delivering this entry on every branch it is on, and it is not on yours: archive it from a "
        "branch it is on, or delete it on yours — a deletion on your branch stays there"
    )
    return {"error": error, "fqn": fqn, "precondition": "not_on_your_branch"}


_DRAFT_OWNER_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "RETURN k.is_draft AS is_draft, k.draft_owner_id AS draft_owner_id"
)


async def _refusal(
    repo: Neo4jRepository, project_id: str, fqn: str, caller: tuple[str, visibility.WriterLine | None],
    *, undoing: bool,
) -> dict[str, Any] | None:
    """Why ``fqn`` may not be archived (``undoing``: unarchived) by ``caller`` — its user and line: no such entry,
    another user's draft, or a line the head is not on."""
    rows = await repo.query(_DRAFT_OWNER_CYPHER, fqn=fqn, pid=project_id)
    if not rows:
        return {"error": f"knowledge entry not found: {fqn}", "fqn": fqn, "not_found": True}
    user_id, writer = caller
    if rows[0].get("is_draft") == "true" and rows[0].get("draft_owner_id") != user_id:
        done = "unarchived" if undoing else "archived"
        return {"error": f"draft entries can only be {done} by their owner", "fqn": fqn, "forbidden": True}
    return await line_edits.unless_on_the_head_s_line(
        repo, project_id, fqn, writer, _not_on_your_branch(fqn, undoing=undoing),
    )


async def archive_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    reason: str = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Soft-archive an entry: stamp it, keep the body, stop delivering it.

    Reversible by :func:`unarchive_knowledge`, and the stamp records who and why so
    the decision can be argued with later. Re-archiving an already-archived entry
    keeps the original stamp rather than rewriting history.

    Drafts follow the same ownership rule the delete path enforces — a draft is its
    author's scratch, not project policy.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    refusal = await _refusal(repo, project_id, fqn, (caller_user_id, writer), undoing=False)
    if refusal is not None:
        return refusal
    rows = await repo.query(
        ARCHIVE_KNOWLEDGE_CYPHER,
        fqn=fqn,
        pid=project_id,
        now=datetime.now(UTC).isoformat(),
        uid=caller_user_id,
        reason=reason,
    )
    if not rows:
        return {"error": "The entry was removed while this call ran — read it again", "fqn": fqn, "race": True}
    return {
        "archived": True,
        "fqn": text(rows[0], "fqn"),
        "archived_at": text(rows[0], "archived_at"),
        "already_archived": rows[0].get("was_archived") is not None,
    }


async def unarchive_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Remove the archive stamp, restoring delivery. Touches nothing else."""
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    refusal = await _refusal(repo, project_id, fqn, (caller_user_id, writer), undoing=True)
    if refusal is not None:
        return refusal
    rows = await repo.query(UNARCHIVE_KNOWLEDGE_CYPHER, fqn=fqn, pid=project_id)
    if not rows:
        # The entry exists and carries no archive stamp: nothing to undo, said as an outcome.
        return {"unarchived": False, "already_live": True, "fqn": fqn}
    return {"unarchived": True, "fqn": text(rows[0], "fqn")}
