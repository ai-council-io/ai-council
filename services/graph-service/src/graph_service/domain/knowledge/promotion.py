"""Promoting a provisional draft into an entry, and keeping what it said before.

A machine-written draft carries `provisional_until`. When an author writes the same work
(`_find_provisional_by_work_ref`) or replaces the draft's text, `_promote_if_provisional` clears the
stamp in place; `_capture_promoted_draft` keeps the draft's words as a node linked by
`PROMOTED_FROM_EDGE` (`DRAFT_LABEL`). The writers that call this live in
`graph_service.domain.knowledge.entries`; the provisional rules in `graph_service.domain.provisional`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ai_council_shared.graph_labels import base_entity_mark

from graph_service.domain.provenance import PROVENANCE_WORK_REF
from graph_service.domain.provisional import PROMOTED_AT, PROMOTED_FROM_HASH, PROVISIONAL_UNTIL, promote_provisional

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


async def _find_provisional_by_work_ref(
    repo: Neo4jRepository, project_id: str, work_ref: str,
) -> str:
    """FQN of an existing entry THIS project captured from that unit of work.

    Deliberately NOT restricted to still-provisional entries: once a draft has been PROMOTED
    the work is captured, and re-seeding must not write a second draft alongside the reviewed
    entry. The slot is taken by the work, not by the draft's state.

    **An imported entry never takes the slot (AF-122).** A `work_ref` travels with a copied
    entry and keeps naming the SOURCE project's merge request, which is right — that is where
    the claim came from. But the slot answers a different question: "did WE already capture
    this unit of work?", and a copy is not our capture. Measured on the live graph, 389 entries
    carry a work_ref across 9 projects and exactly one ref is already shared by two of them,
    through an import. Without this clause the target project's own seed would eventually read
    that copy as "already captured" and skip a merge request it had never looked at — a silent
    hole in the history seed, findable only by noticing an absence.
    """
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid}) "
        f"WHERE k.{PROVENANCE_WORK_REF} = $work_ref AND k.deleted_at IS NULL "
        "  AND coalesce(k.imported_source_fqn, '') = '' "
        "RETURN k.fqn AS fqn LIMIT 1",
        pid=project_id, work_ref=work_ref,
    )
    return str(rows[0].get("fqn") or "") if rows else ""


#: The node that makes `promoted_from_hash` resolvable (AF-36).
#:
#: Written since AM-6.2 and read by NOBODY — measured twice, with a control: the sibling
#: `promoted_from_provisional` is found at a reader by the same grep, so the zero was about the
#: subject rather than the instrument. The cause is structural: promotion happens IN PLACE, so
#: the text the hash names is overwritten by the very write that records it.
#:
#: A NODE rather than a property on the entry, and the reason is not tidiness. A property is one
#: slot: a second promotion overwrites the first silently, which is the shape of loss this base
#: keeps finding. Keyed by the hash, the capture is idempotent under MERGE and accumulates —
#: which is what "draft history" means and what the owner asked for.
DRAFT_LABEL = "KnowledgeDraft"
PROMOTED_FROM_EDGE = "PROMOTED_FROM"

#: Keeps a draft's text under its hash. ON CREATE only: the text under a hash cannot change, so a second
#: promotion of the same body must not rewrite `captured_at` and claim the capture is newer than it is.
#: Born with :Entity: project reads and the purge reach nodes through Entity(project_id).
#: bare-write: `:KnowledgeDraft` has no fqn and nothing looks one up by it: one node per promoted body,
#: MERGEd by (project_id, content_hash), and no fqn index would serve that.
_CAPTURE_DRAFT_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    f"MERGE (d:{DRAFT_LABEL} {{project_id: $pid, content_hash: $content_hash}}) "
    "ON CREATE SET d.content = $content, d.title = $title, d.captured_at = $captured_at "
    "SET d:Entity "
    + base_entity_mark("d")
    + f"MERGE (k)-[:{PROMOTED_FROM_EDGE}]->(d)"
)


async def _capture_promoted_draft(
    repo: Neo4jRepository,
    *,
    fqn: str,
    content_hash: str,
    content: str,
    title: str,
    project_id: str,
    captured_at: str,
) -> None:
    """Keep the draft's text under the hash promotion is about to record.

    Inside the promotion rather than at its call sites, for the same reason the provisional
    stamp is applied inside `create_knowledge`: a writer cannot forget what it never has to
    remember. Two paths promote today and a third is easy to add.

    MERGE on (project_id, content_hash) — two entries whose draft bodies are byte-identical are
    the same text and get one record, which is right rather than merely cheap. The edge is per
    entry, so both still resolve.

    An empty hash writes nothing. Entries predating ADR-053 carry no `content_hash`, and a node
    keyed by "" would collect every one of them into one bucket whose content is whichever
    wrote last — a false record that reads exactly like a true one.
    """
    if not content_hash:
        return
    await repo.query(
        _CAPTURE_DRAFT_CYPHER,
        fqn=fqn, pid=project_id, content_hash=content_hash,
        content=content, title=title, captured_at=captured_at,
    )


#: The head's draft stamp, hash and text — only while it is stamped.
_PROVISIONAL_HEAD_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
    f"WHERE k.{PROVISIONAL_UNTIL} IS NOT NULL "
    f"RETURN k.{PROVISIONAL_UNTIL} AS until, k.content_hash AS content_hash, "
    # AF-36: the BODY, not only its hash. `promoted_from_hash` has been written since
    # AM-6.2 and resolved by nobody, because promotion happens in place and the text it
    # names is overwritten seconds later. Naming a reader a hash they cannot look up is
    # worse than silence, so the owner's decision is to keep the text.
    # Named for what it is — the draft's text, for its capture, not a body handed to a reader.
    "k.content AS draft_content, k.title AS title, k.project_id AS project_id"
)


async def _promote_if_provisional(repo: Neo4jRepository, fqn: str, *, head_takes_it: bool = True) -> bool:
    """Turn a provisional entry into trusted knowledge when it is written over (AM-6.2).

    Only a write the head takes promotes (``head_takes_it``, ``line_edits.head_takes_the_write``): the stamp is the
    head's, and so is the draft text this captures. A review recorded as a revision of another line (ADR-233 BR-D4)
    is that line's text and carries no stamp; the head stays the machine's draft on its own line, so nothing is
    promoted and nothing captured.

    Promotion needs no new tool: `store_knowledge` upserting onto a provisional entry IS the
    explicit act the roadmap asks for — an agent or a human deliberately writing this as
    knowledge. The draft's stamp comes off and the provenance goes on.

    The draft's ``content_hash`` is read BEFORE the overwrite, because that hash is the
    provenance link: promotion is a review, the text usually changes, and the hash is what
    says which draft text this entry grew out of. Reading it afterwards would record the hash
    of the reviewed body and claim it was the draft's.

    Returns whether a promotion happened, so the caller can report it rather than leaving the
    writer to guess whether their entry is now trusted.
    """
    rows = await repo.query(_PROVISIONAL_HEAD_CYPHER, fqn=fqn) if head_takes_it else []
    if not rows:
        return False

    changes = promote_provisional(
        {PROVISIONAL_UNTIL: rows[0].get("until")},
        draft_hash=str(rows[0].get("content_hash") or ""),
        now=datetime.now(UTC),
    )
    if not changes:
        return False

    # The body is captured BEFORE the stamp comes off, and before the caller overwrites it.
    # Order is the correctness here exactly as it is for the hash: afterwards there is nothing
    # left to capture, and a capture that ran late would store the REVIEWED text while
    # claiming it is the draft's.
    await _capture_promoted_draft(
        repo,
        fqn=fqn,
        content_hash=str(changes[PROMOTED_FROM_HASH]),
        content=str(rows[0].get("draft_content") or ""),
        title=str(rows[0].get("title") or ""),
        project_id=str(rows[0].get("project_id") or ""),
        captured_at=str(changes[PROMOTED_AT]),
    )
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        f"REMOVE k.{PROVISIONAL_UNTIL} "
        f"SET k.{PROMOTED_AT} = $promoted_at, "
        f"    k.{PROMOTED_FROM_HASH} = $promoted_from_hash",
        fqn=fqn,
        promoted_at=changes[PROMOTED_AT],
        promoted_from_hash=changes[PROMOTED_FROM_HASH],
    )
    logger.info("Promoted provisional knowledge entry to trusted: fqn=%s", fqn)
    return True
