"""The removed contradiction judge's graph records, planted in the shape its writer stored them.

The judge and the curator are gone (KC-2.21), so no code of the product writes `:ContradictionVerdict`,
`:CuratorAction` or a judged `:CONTRADICTS` edge any more — but installations hold them, and the
start-up retirement (`graph_service.domain.curation_retirement`) is what turns them into what the
product still reads. Tests that need those records plant them here, in the removed writer's own
shape (its MERGE key, its `:Entity` co-label and base mark, booleans stored as Neo4j BOOLEANs —
measured on the stand 2026-10-07: `valueType(v.contradicts)` = "BOOLEAN NOT NULL" for all 892
verdicts), and then run the real retirement: the acquittals a calibration draws are made by the
only producer that makes them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ai_council_shared.graph_labels import base_entity_mark
from graph_service.domain.claim_review_calibration import acquitted_bodies_signature
from graph_service.domain.supersessions import pair_signature
from graph_service.repository import Neo4jRepository

PLANT_VERDICTS_CYPHER = (
    "UNWIND $rows AS row "
    "MERGE (v:ContradictionVerdict:Entity {project_id: $pid, pair_signature: row.pair_signature}) "
    "SET v.fqn = $pid + '::contradiction_verdict/' + row.pair_signature, "
    "    v.fqn_a = row.fqn_a, v.fqn_b = row.fqn_b, v.content_signature = row.content_signature, "
    "    v.contradicts = row.contradicts, v.confident = row.confident, v.reason = row.reason, "
    "    v.judged_at = row.judged_at, v.stale_fqn = row.stale_fqn, v.stale_reason = '' "
    + base_entity_mark("v")
)


@dataclass(frozen=True)
class JudgedPair:
    """One pair as the judge answered it, about the two bodies it read."""

    fqn_a: str
    hash_a: str
    fqn_b: str
    hash_b: str
    contradicts: bool = False
    confident: bool = True
    reason: str = "different subjects"
    stale_fqn: str = ""

    def row(self, judged_at: str) -> dict[str, Any]:
        first, second = sorted(((self.fqn_a, self.hash_a), (self.fqn_b, self.hash_b)))
        return {
            "pair_signature": pair_signature(self.fqn_a, self.fqn_b),
            "fqn_a": first[0], "fqn_b": second[0],
            "content_signature": acquitted_bodies_signature(
                self.fqn_a, self.hash_a, self.fqn_b, self.hash_b,
            ),
            "contradicts": self.contradicts, "confident": self.confident,
            "reason": self.reason, "judged_at": judged_at, "stale_fqn": self.stale_fqn,
        }


async def plant_verdicts(
    repo: Neo4jRepository, project_id: str, pairs: list[JudgedPair], judged_at: str,
) -> None:
    """Store the judge's verdicts on these pairs as its cache held them."""
    await repo.query(
        PLANT_VERDICTS_CYPHER, pid=project_id, rows=[pair.row(judged_at) for pair in pairs],
    )


async def plant_curator_actions(repo: Neo4jRepository, project_id: str, count: int) -> None:
    """Rows of the curator's journal, as its writer created them."""
    await repo.query(
        "UNWIND range(1, $n) AS i "
        "CREATE (a:CuratorAction:Entity {project_id: $pid, "
        "        fqn: $pid + '::curator_action/' + toString(i), action: 'review', "
        "        status: 'pending_review', members: '2'}) "
        + base_entity_mark("a"),
        pid=project_id, n=count,
    )


async def plant_link(
    repo: Neo4jRepository, fqn_a: str, fqn_b: str, *, source: str | None, stale_fqn: str = "",
) -> None:
    """A `:CONTRADICTS` edge between two existing entries; ``source=None`` leaves it unset."""
    await repo.query(
        "MATCH (a:KnowledgeEntry {fqn: $a}), (b:KnowledgeEntry {fqn: $b}) "
        "CREATE (a)-[c:CONTRADICTS {pair_signature: $sig, fqn_a: $a, fqn_b: $b, reason: 'r', "
        "                            stale_fqn: $stale, since: '2026-10-01T00:00:00Z'}]->(b) "
        "FOREACH (_ IN CASE WHEN $source IS NULL THEN [] ELSE [1] END | SET c.source = $source)",
        a=fqn_a, b=fqn_b, sig=pair_signature(fqn_a, fqn_b), stale=stale_fqn, source=source,
    )
