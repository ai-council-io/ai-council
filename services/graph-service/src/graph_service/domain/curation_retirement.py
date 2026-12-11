"""What the nightly curator and the contradiction judge left in the graph, cleared on start (KC-2.21).

The nightly curator sweep and the contradiction judge are removed (R-KR-43): a new entry that
resembles or disputes an old one is the knowledge review's pair task now, and its outcome is a mark
beside the entry. Their graph records had no writer left and only one reader, so this pass settles
each kind once, in one transaction, at graph-service start:

- ``:CuratorAction`` — the curator's journal: deleted. Its readers (the curation report, the
  journal panel, the resolve and unmerge calls it fed) are removed with it. An archived
  entry needs no journal row to come back: ``UnarchiveKnowledge`` reads the entry's own stamp.
- ``:ContradictionVerdict`` — the judge's cache: deleted, except the confident acquittals, which
  are relabelled ``:KnowledgeReviewAcquittal`` and kept. They are the negative half of the review
  calibration's known-answer set (pairs a right answer replaces neither of); without them every
  later calibration has no false-positive rate and its precision is not measurable. Nothing adds
  to that pool any more, and the calibration still drops an acquittal whose bodies changed since
  it was judged.
- ``:CONTRADICTS`` not declared — the judge's delivered links (and ``polarity`` ones from before
  KC-0.8): deleted. Declared supersessions are an author's statement and stay (`supersessions`).
- The freshness stamp on ``:KnowledgeEntry`` (``freshness_*``, AF-173) — the verdict the curator's
  staleness axis left by calling ``CheckFreshness``: removed. Its only writer went with the curator,
  so a stamp would only age while delivery and ranking kept reading it; whether a claim still holds
  is the knowledge review's mark now (KC-D7).

## What it does not do

- Keep anything else of the judge's: an accusation (``contradicts``), an unsure answer, and a link
  are gone, because no reader is left to act on them and nothing would ever retire them.
- Run in pieces. The five statements are one transaction: a start that fails half-way leaves the
  graph as it was, and the next start does it again.
- Say anything on a steady start. Idempotent: once the labels are gone every statement matches
  nothing, and the caller logs only when something changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from graph_service.domain.claim_review_calibration import ACQUITTAL_LABEL
from graph_service.domain.supersessions import DECLARED_SOURCE

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

__all__ = ["RETIRED_FRESHNESS_PROPERTIES", "CurationRetirement", "retire_curation_records"]


#: A confident acquittal becomes the calibration's own record of a pair it knows to be unrelated.
#: The booleans are read by comparison over every stored spelling (they were written as Neo4j
#: BOOLEANs; a string "true" decodes the same), and only what the calibration reads is kept.
KEEP_ACQUITTALS_CYPHER = f"""
// curation-retirement:keep-acquittals
MATCH (v:ContradictionVerdict)
WHERE toLower(toString(v.contradicts)) = 'false' AND toLower(toString(v.confident)) = 'true'
SET v:{ACQUITTAL_LABEL},
    v.fqn = v.project_id + '::knowledge-review-acquittal/' + v.pair_signature
REMOVE v:ContradictionVerdict, v.contradicts, v.confident, v.stale_fqn, v.stale_reason
RETURN count(v) AS kept
"""

DELETE_VERDICTS_CYPHER = """
// curation-retirement:verdicts
MATCH (v:ContradictionVerdict)
DETACH DELETE v
RETURN count(v) AS deleted
"""

DELETE_CURATOR_ACTIONS_CYPHER = """
// curation-retirement:curator-actions
MATCH (a:CuratorAction)
DETACH DELETE a
RETURN count(a) AS deleted
"""

#: The properties ``CheckFreshness`` stamped on an entry (AF-173). Spelled here, the one place left
#: that names them: nothing writes or reads them any more.
RETIRED_FRESHNESS_PROPERTIES: tuple[str, ...] = (
    "freshness_verdict",
    "freshness_reason",
    "freshness_changed_files",
    "freshness_checked_at",
    "freshness_checked_hash",
)

#: Built from the tuple, so the match and the removal name the same set. ``REMOVE`` leaves
#: ``updated_at`` and ``content_hash`` alone — the stamp was never part of either.
REMOVE_FRESHNESS_STAMPS_CYPHER = (
    "// curation-retirement:freshness-stamps\n"
    "MATCH (k:KnowledgeEntry) WHERE "
    + " OR ".join(f"k.{prop} IS NOT NULL" for prop in RETIRED_FRESHNESS_PROPERTIES)
    + " REMOVE "
    + ", ".join(f"k.{prop}" for prop in RETIRED_FRESHNESS_PROPERTIES)
    + " RETURN count(k) AS stripped"
)

DELETE_UNDECLARED_LINKS_CYPHER = """
// curation-retirement:undeclared-links
MATCH ()-[c:CONTRADICTS]->()
WHERE coalesce(c.source, '') <> $declared
DELETE c
RETURN count(c) AS deleted
"""


@dataclass(frozen=True)
class CurationRetirement:
    """What one start cleared — all zero once the graph has nothing of the curator left."""

    acquittals_kept: int = 0
    verdicts_deleted: int = 0
    curator_actions_deleted: int = 0
    links_deleted: int = 0
    freshness_stamps_removed: int = 0

    @property
    def changed(self) -> bool:
        return any((
            self.acquittals_kept, self.verdicts_deleted, self.curator_actions_deleted,
            self.links_deleted, self.freshness_stamps_removed,
        ))


def _count(rows: list[dict[str, Any]], key: str) -> int:
    return int(rows[0][key] or 0) if rows else 0


async def retire_curation_records(repo: Neo4jRepository) -> CurationRetirement:
    """Settle every curator and judge record in the graph; see the module docstring for each kind.

    The acquittals are relabelled BEFORE the verdicts are deleted — in the same transaction, so a
    failure between the two cannot have deleted what was to be kept.
    """
    async with repo.write_transaction(ACQUITTAL_LABEL) as tx:
        kept = await tx.query(KEEP_ACQUITTALS_CYPHER)
        verdicts = await tx.query(DELETE_VERDICTS_CYPHER)
        actions = await tx.query(DELETE_CURATOR_ACTIONS_CYPHER)
        links = await tx.query(DELETE_UNDECLARED_LINKS_CYPHER, declared=DECLARED_SOURCE)
        stamps = await tx.query(REMOVE_FRESHNESS_STAMPS_CYPHER)
    return CurationRetirement(
        acquittals_kept=_count(kept, "kept"),
        verdicts_deleted=_count(verdicts, "deleted"),
        curator_actions_deleted=_count(actions, "deleted"),
        links_deleted=_count(links, "deleted"),
        freshness_stamps_removed=_count(stamps, "stripped"),
    )
