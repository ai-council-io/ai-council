"""The entry as it stood before a write replaced it — what that write's audit row keeps (BR-1.6, ADR-023).

Every road that writes over an entry reads the text it replaces the same way: the read `get_knowledge` answers a
reader with, on the writer's line — the text an edit recorded on that line replaces (BR-4.3, BR-4.4b).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graph_service.domain import visibility
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge import reads

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

#: Where a write over an entry (a store by title, an import) leaves what it replaced, for the
#: servicer's audit row. Never part of the answer sent back: the prior body is history, not a receipt.
WRITTEN_OVER = "written_over"


async def prior_state(
    repo: Neo4jRepository, project_id: str, fqn: str, caller_user_id: str = "", *,
    line: visibility.ReaderLine | None = None,
) -> dict[str, Any] | None:
    """The entry as ``caller_user_id`` reads it now on ``line`` (``None``: its head); ``None`` when there is nothing
    there to read."""
    entry = await reads.get_knowledge(
        repo, project_id, qualify_fqn(project_id, fqn), caller_user_id=caller_user_id, line=line,
    )
    return None if "error" in entry else entry
