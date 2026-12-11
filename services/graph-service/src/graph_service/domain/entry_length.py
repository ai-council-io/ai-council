"""The stored length of a knowledge entry's body, `content_chars` — completed on graph-service's start (KR-49).

WHAT IT DOES NOT DO: measure an entry on any read path, or rewrite a length a writer stored. Every writer of a body
stores its length beside it (`len()`, held by `test_every_body_write_states_its_length.py`); this pass gives one to
an entry written before that, once per start, a batch per statement, and is idempotent: a second pass finds none.
It counts in Cypher — `size()` of Neo4j 5.26 counts code points, as `len()` does (`size('😀')` is 1, measured on the
stand 2026-11-16) — and were the two ever to part on a body, the orchestrator, which measures with `len()` when it
takes a request, would still close one too long to read. It completes heads only: a revision (ADR-233) stores no
length, and a reader that weighs a line's text measures it where it reads it (`claim_review_queue`, `claim_line_text`).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: Entries completed per statement.
BATCH: Final = 2_000

#: An entry with no stored length: absent from the index on `(project_id, content_chars)` and read as short by
#: the review sweep (`claim_reviews.read_whole`). Found through the label — an absent property is in no index.
COMPLETE_CYPHER = """
// entry-length:complete
MATCH (k:KnowledgeEntry)
WHERE k.content_chars IS NULL
WITH k LIMIT $batch
SET k.content_chars = size(coalesce(k.content, ''))
RETURN count(k) AS completed
"""


async def complete_content_chars(repo: Neo4jRepository) -> int:
    """Give every entry without `content_chars` the length of its body; how many it gave."""
    completed = 0
    while True:
        rows = await repo.query(COMPLETE_CYPHER, batch=BATCH)
        written = int(rows[0]["completed"]) if rows else 0
        completed += written
        if written < BATCH:
            break
    # Said at zero too: a start that found none and a start that never ran this read alike otherwise.
    logger.info("Gave %d knowledge entr(y/ies) without a stored length the length of their body", completed)
    return completed
