"""Give review's supersession edges written before KR-41 the reviewer's words.

WHAT IT DOES NOT DO: it never guesses words or reads meaning into them — an edge whose verdict
cannot be read keeps no words and is counted with the reason; it never touches an edge that has
words, a dispute (its words were always written) or an author's declaration (`CONTRADICTS`); and it
is on no read path: graph-service runs it once per start, beside the other completions of stored
records (`main._complete_supersession_wording`).

Until KR-41 a supersession — `SUPERSEDES` between two positions, written by a pair verdict
«replaces» / «replaced by» — carried its delta and not the words the verdict had to give
(`knowledge_review._pair_problem` refuses one without `what`), so its reader was told only that an
entry was replaced. The words were never lost: the edge keeps the fqn of the delta that made it
(`delta`, set on create), and that delta keeps the verdict (`verdict`, the answer as JSON). One read
of the edges without words, each joined to its delta by the fqn index; writes in batches of
`WORDING_BATCH`, a statement per batch and never per edge. Idempotent: an edge is read and written
only while it has no words, so a second pass finds nothing.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.knowledge_review import REPLACED_BY, REPLACES

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

WORDING_BATCH = 500

LEFT_NO_DELTA = "the edge names no delta"
LEFT_DELTA_GONE = "the delta that made it is gone"
LEFT_UNREADABLE = "its verdict cannot be read"
LEFT_NOT_A_SUPERSESSION = "its verdict is not a supersession"
LEFT_NO_WORDS = "its verdict says nothing about what is superseded"

UNWORDED_CYPHER = """
// supersession-wording:unworded
MATCH (a:KnowledgeClaim)-[s:SUPERSEDES]->(b:KnowledgeClaim)
WHERE s.wording IS NULL
OPTIONAL MATCH (d:ClaimDelta {fqn: s.delta})
RETURN a.fqn AS source, b.fqn AS target, s.delta AS delta, d IS NOT NULL AS found, d.verdict AS verdict
"""

FILL_CYPHER = """
// supersession-wording:fill
UNWIND $rows AS row
MATCH (a:KnowledgeClaim {fqn: row.source})-[s:SUPERSEDES]->(b:KnowledgeClaim {fqn: row.target})
WHERE s.delta = row.delta AND s.wording IS NULL
SET s.wording = row.wording
RETURN count(s) AS filled
"""


@dataclass(frozen=True)
class WordingBackfill:
    """``filled`` is what the store said it wrote; ``left`` counts the edges kept without words, by why."""

    filled: int = 0
    left: Mapping[str, int] = field(default_factory=dict)


def words_of(row: Mapping[str, Any]) -> tuple[str, str]:
    """``(words, "")`` for an edge whose delta's verdict says what it supersedes, else ``("", why not)``."""
    if not row.get("delta"):
        return "", LEFT_NO_DELTA
    if not row.get("found"):
        return "", LEFT_DELTA_GONE
    try:
        verdict = json.loads(str(row.get("verdict") or ""))
    except ValueError:
        return "", LEFT_UNREADABLE
    if not isinstance(verdict, dict):
        return "", LEFT_UNREADABLE
    if verdict.get("form") != KNOWLEDGE_REVIEW_TASK_PAIR or verdict.get("relation") not in (REPLACES, REPLACED_BY):
        return "", LEFT_NOT_A_SUPERSESSION
    words = str(verdict.get("what") or "").strip()
    return (words, "") if words else ("", LEFT_NO_WORDS)


async def complete_supersession_wording(repo: Neo4jRepository) -> WordingBackfill:
    """Write onto every supersession edge without words the words of the verdict that made it."""
    rows: list[dict[str, str]] = []
    left: Counter[str] = Counter()
    for row in await repo.query(UNWORDED_CYPHER):
        words, why = words_of(row)
        if why:
            left[why] += 1
            continue
        rows.append({"source": row["source"], "target": row["target"], "delta": row["delta"], "wording": words})
    filled = 0
    for start in range(0, len(rows), WORDING_BATCH):
        written = await repo.query(FILL_CYPHER, rows=rows[start:start + WORDING_BATCH])
        filled += int(written[0]["filled"]) if written else 0
    if filled or left:
        logger.info(
            "Gave %d review supersession edge(s) the reviewer's words; %d left without them%s",
            filled, sum(left.values()), "".join(f"; {n}: {why}" for why, n in sorted(left.items())),
        )
    return WordingBackfill(filled=filled, left=dict(left))
