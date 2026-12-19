"""The head edit that promotes a provisional draft, in the same transaction as its capture.

The statement texts are module constants so the write-transaction label gate can read every
statement a block runs; the draft capture and the head edit commit together or not at all.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.promotion import (
    DRAFT_LABEL,
    HeadEditNotWrittenError,
    _promote_if_provisional,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

#: The head takes a guarded edit only while it still holds the hash read before the edit (``$read_hash``).
_STILL_AS_READ = "SET k._LOCK_ = true REMOVE k._LOCK_ WITH k WHERE k.content_hash = $read_hash "

#: The head edit on the promotion path, with a fixed text so the write-transaction label gate can read it.
_PROMOTED_HEAD_EDIT = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "SET k += $assigned, k.updated_at = datetime() "
    f"RETURN {line_edits.EDITED_HEAD_ROW}"
)
_PROMOTED_HEAD_EDIT_AS_READ = (
    f"MATCH (k:KnowledgeEntry {{fqn: $fqn, project_id: $pid}}) {_STILL_AS_READ}"
    "SET k += $assigned, k.updated_at = datetime() "
    f"RETURN {line_edits.EDITED_HEAD_ROW}"
)


async def _write_promoted_head(
    repo: Neo4jRepository, params: dict[str, Any], assigned: dict[str, Any], *, verified: bool,
) -> dict[str, Any] | None:
    """Preserve the draft before its body changes and roll it back if the guarded head edit refuses."""
    try:
        async with repo.write_transaction(DRAFT_LABEL) as tx:
            promoted = await _promote_if_provisional(tx, str(params["fqn"]))
            rows = await tx.query(
                _PROMOTED_HEAD_EDIT_AS_READ if verified else _PROMOTED_HEAD_EDIT,
                fqn=params["fqn"], pid=params["pid"], assigned=assigned,
                read_hash=params.get("read_hash", ""),
            )
            if not rows:
                raise HeadEditNotWrittenError
    except HeadEditNotWrittenError:
        return None
    return {**rows[0], "promoted_from_provisional": promoted}
