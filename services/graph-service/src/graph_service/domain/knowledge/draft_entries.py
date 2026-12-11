"""What an author does with their own drafts: approve one, or clear them all.

A draft is an entry only its owner reads (`graph_service.domain.drafts` decides who sees what).
`approve_knowledge` makes a draft visible to everyone, and when it cannot, `_not_a_draft_reason`
says why in words its reader can act on; `clear_all_draft_knowledge` deletes a user's drafts.
Writing an entry lives in `graph_service.domain.knowledge.entries`.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ai_council_shared.knowledge_source_key import source_keys

from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.rows import _parse_tags
from graph_service.domain.provisional import PROVISIONAL_UNTIL

if TYPE_CHECKING:
    from graph_service.domain import visibility
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


_APPROVE_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "WHERE k.is_draft = 'true' "
    "REMOVE k.is_draft, k.draft_owner_id "
    "SET k.updated_at = datetime() "
    "RETURN k.fqn AS fqn, k.title AS title"
)

# A draft keeps no revision (ADR-233, BR-D4), and one written by the one writer still goes with it rather than stand
# on its line with no entry to be a text of.
_CLEAR_DRAFT_KNOWLEDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid}) "
    "WHERE k.is_draft = 'true' AND k.draft_owner_id = $uid "
    "WITH k, k.fqn AS fqn "
    "CALL (k) { MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(k) DETACH DELETE r } "
    "DETACH DELETE k "
    "RETURN fqn"
)


def _not_a_draft_reason(row: dict[str, Any]) -> str:
    """Why `approve_knowledge` cannot approve this entry, in words its reader can act on.

    Pure, so the wording is testable without a graph — the composition rule the "carry the
    cause into the user-visible failure record" convention states, and the reason this is not
    an f-string at the call site.

    TWO MECHANISMS SHARE THE WORD "REVIEW" AND ARE UNRELATED (AF-377):

        draft mode          `is_draft` — a PERSON hid their own entry; approve clears it
        provisional layer   `provisional_until` — a MACHINE wrote it; a WRITE clears it

    The projection used to ask only about the first, so a provisional entry and ordinary
    trusted knowledge were answered identically: `Entry is not a draft`. True of both,
    actionable for neither, and pointed at the axis the entry is not on — while the UI badge
    the reader is looking at says `unreviewed`.

    AND THE NEXT STEP DIFFERS, which is why one sentence would have replaced a useless answer
    with a wrong one. Both roads now exist and neither is obvious from the badge: a full-body
    write on the FQN carrying the hash the reader just read, or storing your own version under
    the same title and type.

    UPDATED AFTER AF-111 WAS SETTLED (2026-08-27). This message used to end "no surface
    promotes it" for a slotted draft, which was true and is now false — the source-key guard
    yields for a provisional candidate. A message naming a door that has since opened is worse
    than one naming none, because a reader who believed it stops looking. The slot is still
    named: the write overwrites another unit of work's text, and that is the writer's to know.
    """
    if not row.get(PROVISIONAL_UNTIL):
        return "Entry is not a draft"
    # The SAME function the guard uses, never a second reading of "slotted": two definitions
    # of one idea drift, and the drift would be invisible — both look right in isolation.
    slots = source_keys(_parse_tags(row.get("tags")), str(row.get("work_ref") or ""))
    head = (
        "Entry is not a draft. It is a PROVISIONAL machine-written entry, which is a "
        "different mechanism from draft mode (AM-6.1): approve clears `is_draft`, and a "
        "provisional stamp is cleared by REVIEW, which is a write rather than an approval. "
    )
    step = (
        "Next step: read this entry (get_knowledge prints its content_hash), then "
        "update_knowledge(fqn=..., content=<your reviewed version>, "
        "expected_content_hash=<that hash>). The hash is what says you read the draft "
        "rather than merely holding its address, and the write promotes it and reports "
        "that it did. Without the hash the edit still lands and the stamp STAYS — that is "
        "deliberate, not a failure."
    )
    if not slots:
        return head + step + (
            " Storing your own version under this entry's exact title and type promotes it "
            "too."
        )
    # AF-111 SETTLED, 2026-08-27: the source-key guard yields for a provisional candidate, so
    # the slot no longer blocks either road. Named anyway — the writer is about to overwrite
    # something another unit of work produced, and that is worth knowing before doing it.
    return head + step + (
        " This draft claims the source slot "
        + ", ".join(sorted(slots))
        + ", which no longer refuses the write — the audit settled that a provisional entry "
        "yields to a review. What you overwrite belonged to that unit of work."
    )


#: What an approval is judged by. AF-377: without the last three the refusal cannot tell a provisional entry from
#: ordinary knowledge, and answers both with a sentence about draft mode.
_DRAFT_TO_APPROVE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "RETURN k.is_draft AS is_draft, k.draft_owner_id AS draft_owner_id, "
    f"k.{PROVISIONAL_UNTIL} AS {PROVISIONAL_UNTIL}, k.tags AS tags, "
    "k.provenance_work_ref AS work_ref"
)


async def _approval_refusal(
    repo: Neo4jRepository, project_id: str, fqn: str, caller_user_id: str, writer: visibility.WriterLine | None,
) -> dict[str, Any] | None:
    """Why ``fqn`` may not be approved: no such entry, not a draft, another user's draft, or — a draft keeps no
    revisions (BR-D4) — a line it does not stand on, where its publication would reach its own line too."""
    rows = await repo.query(_DRAFT_TO_APPROVE_CYPHER, fqn=fqn, pid=project_id)
    if not rows:
        return {"error": "Knowledge entry not found", "fqn": fqn, "not_found": True}
    row = rows[0]
    if row.get("is_draft") != "true":
        return {"error": _not_a_draft_reason(row), "fqn": fqn, "precondition": "not_a_draft"}
    if caller_user_id and row.get("draft_owner_id") != caller_user_id:
        return {"error": "Only the draft owner can approve", "fqn": fqn, "forbidden": True}
    return await line_edits.unless_on_the_head_s_line(
        repo, project_id, fqn, writer, line_edits.draft_of_another_line(fqn),
    )


async def approve_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Approve a draft knowledge entry — makes it visible to everyone.

    ``writer``: the approver's line. While edits are revisions, a draft is approved from a line it stands on only.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    refusal = await _approval_refusal(repo, project_id, fqn, caller_user_id, writer)
    if refusal is not None:
        return refusal
    result = await repo.query(_APPROVE_KNOWLEDGE_CYPHER, fqn=fqn, pid=project_id)
    if not result:
        return {
            "error": "The draft was approved or removed while this call ran — read it again",
            "fqn": fqn, "race": True,
        }

    logger.info("Approved draft knowledge entry: %s", fqn)
    return {"fqn": fqn, "approved": True, "title": result[0].get("title", "")}


async def clear_all_draft_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    user_id: str,
) -> dict[str, Any]:
    """Delete all draft knowledge entries for a user. Returns deleted FQNs."""
    rows = await repo.query(_CLEAR_DRAFT_KNOWLEDGE_CYPHER, pid=project_id, uid=user_id)
    deleted_fqns = [r.get("fqn", "") for r in rows if r.get("fqn")]
    logger.info("Cleared %d draft knowledge entries for user %s", len(deleted_fqns), user_id)
    return {"deleted_fqns": deleted_fqns, "deleted_count": len(deleted_fqns)}
