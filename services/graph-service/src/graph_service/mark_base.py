"""Mark base-graph nodes written without ``:BaseEntity`` — run by an operator, never by a start.

    docker compose exec graph-service python -m graph_service.mark_base

What it costs is the overlay nodes: it reads every ``:Entity`` without the mark, and every overlay node is
one (8.7 million on the stand, ~55 s of Neo4j's time, 2026-12-03). Until that date it ran behind the gRPC
server on every start (KR-63); the owner moved it here (2026-12-03). A writer that forgets the mark is held
where it is written (`test_every_entity_writer_marks_the_base.py`); `connect()` still runs the pass before
any server on a store where no node carries the mark yet (`repository._base_pass_before_serving`).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable
from typing import Any, Protocol

from ai_council_shared.overlays import OVERLAY_MARK

logger = logging.getLogger(__name__)


class _Store(Protocol):
    def query(self, cypher: str, **params: Any) -> Awaitable[list[dict[str, Any]]]: ...  # noqa: ANN401


async def mark_base_entity_label(store: _Store) -> int:
    """Mark every base-graph ``:Entity`` written without ``:BaseEntity``; return how many. Raises on failure.

    Every writer marks in the statement that writes (`ai_council_shared.graph_labels.base_entity_mark`, gated
    by `test_every_entity_writer_marks_the_base.py`), so on a steady store it marks nothing; a non-zero count
    is a writer that gate cannot see, or an earlier pass that did not finish. Batched in transactions of
    10 000 so the first run over hundreds of thousands of nodes does not hold one transaction's heap. The
    overlay rule is the same `OVERLAY_MARK` the writers use.
    """
    rows = await store.query(
        "// store-wide: on a store's first start without the mark, and when an operator asks\n"
        "MATCH (n:Entity) WHERE n.project_id IS NOT NULL AND NOT n:BaseEntity "
        "AND NOT n.project_id CONTAINS $mark "
        "CALL (n) { SET n:BaseEntity } IN TRANSACTIONS OF 10000 ROWS "
        "RETURN count(n) AS marked",
        mark=OVERLAY_MARK,
    )
    return int(rows[0]["marked"]) if rows else 0


async def mark_unmarked_base(store: _Store) -> int:
    """Run the pass and say what it found; a failure raises — an operator asked, and 0 would read as done."""
    marked = await mark_base_entity_label(store)
    if marked:
        logger.warning(
            "Marked %d base-graph node(s) :BaseEntity — a writer does not set the mark "
            "(test_every_entity_writer_marks_the_base.py does not see it), or an earlier pass did not finish",
            marked,
        )
    else:
        logger.info("The BaseEntity pass marked no node")
    return marked


async def _main() -> None:
    from graph_service.repository import Neo4jRepository  # noqa: PLC0415 — the command's own process only

    repo = Neo4jRepository()
    await repo.connect()
    try:
        await mark_unmarked_base(repo)
    finally:
        await repo.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(_main())
