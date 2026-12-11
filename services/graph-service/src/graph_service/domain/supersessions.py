"""An author's declaration that one knowledge entry replaced another (AF-241).

    (:KnowledgeEntry)-[:CONTRADICTS {source: 'declared', stale_fqn, stale_reason, reason, since,
                                     fqn_a, fqn_b, hash_a, hash_b, pair_signature}]->(:KnowledgeEntry)

## What it does not do

- Infer anything. A supersession is written only when an author (a person, or an agent acting as
  one, through `supersede_knowledge`) names both entries and says why. Nothing in the corpus can
  confirm or refute that, so nothing here re-derives, expires or closes a declaration: the edge
  stays until its author takes it back, and none of this module's code removes one.
- Hold a contradiction that nobody declared. The contradiction judge, which wrote `source: 'judge'`
  edges and cached its verdicts as `:ContradictionVerdict`, was removed with the nightly curator
  (KC-2.21, R-KR-43); its edges and cache are cleared on start by `curation_retirement`. A new entry
  that disputes an old one is the knowledge review's pair task now, and its outcome is a mark beside
  the entry, not an edge here.

## What it does

`declare_supersession` writes one `:CONTRADICTS` edge between the two entries, ordered by FQN so a
re-declaration lands on the same edge; `stale_fqn` names the retired side. Every knowledge read
splices `knowledge.queries.KNOWLEDGE_CONTRADICTIONS_PROJECTION`, so the reader of either entry meets the
notice beside the body in `brief_me_on`, the context hook and `get_knowledge`, and the review
calibration reads the same edges as the replacements it measures the reviewer against.

A relationship rather than a property on the node: an entry can be replaced by more than one
sibling, and nothing is written into the BODY, so `knowledge_content_hash` never moves.

## Which line declares it (ADR-233 BR-D4)

The edge marks both entries for every line they are on, and no revision records it, so while edits are revisions a
declaration is made only from a line both heads stand on (`line_edits.unless_on_the_head_s_line`); from another line
it is refused, and a branch that wants the older entry gone on itself alone deletes it there with `superseded_by`,
which leaves a tombstone of that branch. The edge carries no line of its own: who sees it is decided by the two
entries, not by a second rule beside the anchors.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

from graph_service.domain.fqn import qualify_fqn

if TYPE_CHECKING:
    from graph_service.domain import visibility
    from graph_service.repository import Neo4jRepository

__all__ = [
    "DECLARED_SOURCE",
    "declare_supersession",
    "pair_signature",
]


#: The `source` every supersession edge carries. Named once because three readers compare against
#: it — the delivery projection, the review calibration and the start-up retirement of the judge's
#: edges — and a second spelling would diverge the first time either is edited.
DECLARED_SOURCE = "declared"


#: Both sides of a declaration, in one round trip, with the hashes the edge records.
#:
#: `deleted_at IS NULL` on both: declaring that a deleted entry supersedes something, or that
#: something supersedes a deleted entry, produces a warning pointing at nothing.
FETCH_DECLARATION_SIDES_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid}) "
    "WHERE k.fqn IN $fqns AND k.deleted_at IS NULL "
    "RETURN k.fqn AS fqn, coalesce(k.title, '') AS title, "
    "       coalesce(k.content_hash, '') AS content_hash"
)

#: MERGE on the ordered pair, so a re-declaration updates the edge rather than adding a second one
#: in the other direction. `since` is ON CREATE only: the age of a notice is the age of the first
#: declaration. A re-declaration takes the newer reason, direction and hashes.
DECLARE_SUPERSESSION_CYPHER = (
    "MATCH (a:KnowledgeEntry {project_id: $pid, fqn: $fqn_a}), "
    "      (b:KnowledgeEntry {project_id: $pid, fqn: $fqn_b}) "
    "MERGE (a)-[c:CONTRADICTS {pair_signature: $pair_signature}]->(b) "
    "ON CREATE SET c.since = $declared_at "
    "SET c.fqn_a = $fqn_a, c.fqn_b = $fqn_b, c.hash_a = $hash_a, c.hash_b = $hash_b, "
    "    c.reason = $reason, c.source = $source, "
    "    c.stale_fqn = $stale_fqn, c.stale_reason = $stale_reason "
    "RETURN c.since AS since"
)


def _not_on_your_branch(fqn: str) -> dict[str, Any]:
    """The refusal of a declaration from a line the head of one of its entries is not on."""
    return {
        "error": (
            f"A supersession marks both entries on every branch they are on, and {fqn} is not on yours: declare it "
            "from a branch both entries are on, or delete the older one on yours with superseded_by — a deletion on "
            "your branch stays there"
        ),
        "fqn": fqn, "precondition": "not_on_your_branch",
    }


async def _line_refusal(
    repo: Neo4jRepository, project_id: str, fqns: tuple[str, str], writer: visibility.WriterLine | None,
) -> dict[str, Any] | None:
    """Why ``writer``'s line may not declare a supersession between ``fqns``: one of their heads is not on it."""
    # `queries` imports this module for DECLARED_SOURCE, and `line_edits` imports `queries`.
    from graph_service.domain.knowledge import line_edits  # noqa: PLC0415 — avoid cycle at module load

    for fqn in fqns:
        refusal = await line_edits.unless_on_the_head_s_line(repo, project_id, fqn, writer, _not_on_your_branch(fqn))
        if refusal is not None:
            return refusal
    return None


def _checked_reason(superseded_fqn: str, superseded_by_fqn: str, reason: str) -> str:
    """The reason, trimmed; ValueError naming what the caller must fix in the declaration."""
    reason = (reason or "").strip()
    if not superseded_fqn or not superseded_by_fqn:
        msg = "both superseded_fqn and superseded_by_fqn are required"
        raise ValueError(msg)
    if superseded_fqn == superseded_by_fqn:
        msg = f"an entry cannot supersede itself: {superseded_fqn}"
        raise ValueError(msg)
    if not reason:
        msg = (
            "reason is required — a supersession with no reason leaves the reader who "
            "meets it with nothing to act on"
        )
        raise ValueError(msg)
    return reason


def pair_signature(fqn_a: str, fqn_b: str) -> str:
    """Stable identity of a pair of entries, independent of which one came first.

    The pair is the subject of the edge, so its key must not depend on argument order — otherwise
    declaring A over B and then B over A would leave two edges about one pair.
    """
    first, second = sorted((fqn_a, fqn_b))
    return hashlib.sha256(f"{first}\x00{second}".encode()).hexdigest()


async def declare_supersession(
    repo: Neo4jRepository,
    project_id: str,
    superseded_fqn: str,
    superseded_by_fqn: str,
    reason: str,
    declared_at: str,
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Record that one entry replaces another, on an author's word (AF-241).

    ## Why this cannot be inferred

    "This supersedes X" is written in a BODY, by convention. Mining it afterwards was measured and
    rejected: of 348 supersession sentences in 179 live entries of this install, 62 name a target
    that resolves against another entry's title, and roughly half of those resolve to the WRONG
    entry — curation reports quoting titles, and self-narration pointing at a paragraph of the
    same document ("superseded by the fix below"). In a base whose rule is that it holds only
    verified truth, a link that is right half the time is worse than no link.

    ## Not the same thing as `delete_knowledge(superseded_by=…)`

    That one RETIRES the entry: it stops being delivered, and a reader who lands on the old FQN is
    told where the content went. Right when the whole entry is obsolete.

    This one leaves the entry LIVE and delivered, and attaches a warning. Right when the entry
    still carries something nobody wants to lose — measurements, a reproduction, the history of how
    a thing was decided — and only its CONCLUSION was replaced. Keep both: collapsing them means
    choosing between losing the good half of an entry and leaving a retired claim reading as current.

    ## What it refuses, and why each refusal beats a silent success

    * An entry that does not exist, or is deleted, on either side — the edge would render as a
      warning pointing at nothing.
    * The same entry on both sides — an entry cannot supersede itself, and the pair key would
      collapse.
    * An empty reason — "superseded" with no reason is a dead end for the reader who meets it; this
      is an authorial act, so somebody always knows the answer.

    Those three raise ValueError. A declaration from a line one of the heads is not on, while edits are revisions,
    is answered with a refusal (``precondition: not_on_your_branch``) — see the module's docstring.
    """
    # Accept the SHORT fqn every surface prints. `supersede_knowledge`'s own docstring says the fqn
    # comes "from list_knowledge", and list_knowledge prints `knowledge/decision/<hash>` without the
    # project prefix; this was once the one knowledge tool that refused the form its documentation
    # named.
    superseded_fqn = qualify_fqn(project_id, (superseded_fqn or "").strip())
    superseded_by_fqn = qualify_fqn(project_id, (superseded_by_fqn or "").strip())
    reason = _checked_reason(superseded_fqn, superseded_by_fqn, reason)
    refusal = await _line_refusal(repo, project_id, (superseded_fqn, superseded_by_fqn), writer)
    if refusal is not None:
        return refusal

    rows = await repo.query(
        FETCH_DECLARATION_SIDES_CYPHER,
        pid=project_id,
        fqns=[superseded_fqn, superseded_by_fqn],
    )
    found = {str(r.get("fqn") or ""): r for r in rows}
    missing = [f for f in (superseded_fqn, superseded_by_fqn) if f not in found]
    if missing:
        msg = (
            f"not found in project {project_id} (or deleted): {', '.join(missing)}. "
            f"A declaration must point at two live entries."
        )
        raise ValueError(msg)

    old, new = found[superseded_fqn], found[superseded_by_fqn]
    # Ordered, so MERGE is idempotent whichever way round the pair is declared. Direction lives in
    # `stale_fqn`, never in the edge's direction.
    first, second = sorted((superseded_fqn, superseded_by_fqn))
    hashes = {
        superseded_fqn: str(old.get("content_hash") or ""),
        superseded_by_fqn: str(new.get("content_hash") or ""),
    }
    written = await repo.query(
        DECLARE_SUPERSESSION_CYPHER,
        pid=project_id,
        pair_signature=pair_signature(superseded_fqn, superseded_by_fqn),
        fqn_a=first,
        fqn_b=second,
        hash_a=hashes[first],
        hash_b=hashes[second],
        reason=reason,
        source=DECLARED_SOURCE,
        stale_fqn=superseded_fqn,
        # BOTH carry the author's sentence, and that is not redundancy at the writer. Two surfaces
        # render `stale_reason` and never look at `reason` — the context hook's render (`file_context`)
        # and the UI detail panel — so blanking it would leave those two showing a supersession
        # with no reason at all. The duplication is the FORMATTER's to resolve, and it does.
        stale_reason=reason,
        declared_at=declared_at,
    )
    return {
        # No row means one side vanished between the lookup and the write.
        "declared": bool(written),
        "superseded_fqn": superseded_fqn,
        "superseded_title": str(old.get("title") or ""),
        "superseded_by_fqn": superseded_by_fqn,
        "superseded_by_title": str(new.get("title") or ""),
        "reason": reason,
        "declared_at": declared_at,
    }
