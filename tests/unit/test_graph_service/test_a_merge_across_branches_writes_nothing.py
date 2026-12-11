"""`merge_knowledge` refuses entries that stand on different branches, and refuses BEFORE it writes anything.

`test_merge_respects_branches.py` pins `branch_placement_conflict` itself: which placements differ.
Nothing pinned that `merge_knowledge` acts on its answer — that a conflict comes back as a refusal
the servicer maps (`precondition: branch_placement`) and that neither the target is rewritten nor
the sources soft-deleted. Without that a merge could report the conflict and move the knowledge
anyway, which is the leak D21 was written to stop.

Driven through `merge_knowledge` with its helpers stood in, the shape of
`test_knowledge_compare_and_set.py`; the conflict text comes from the stand-in, so what this pins
is the wiring, not the placement rule.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import merge as knowledge_merge

_TARGET = "p::knowledge/decision/target"


def _target_row() -> dict[str, Any]:
    return {
        "fqn": _TARGET, "title": "Target", "content": "body", "format": "markdown",
        "tags": "[]", "affected_patterns": "[]", "author_ids": "[]", "content_hash": "a" * 64,
    }


async def _merge(conflict: str) -> tuple[dict[str, Any], AsyncMock, AsyncMock]:
    with (
        patch.object(knowledge_merge, "_verify_active_entry", AsyncMock(return_value=_target_row())),
        patch.object(knowledge_merge, "_collect_source_metadata", AsyncMock(return_value=(["src"], None))),
        patch.object(knowledge_merge, "branch_placement_conflict", return_value=conflict),
        patch.object(knowledge_merge, "_update_merge_target", AsyncMock(return_value={})) as write,
        patch.object(knowledge_linking, "_link_to_entities", AsyncMock(return_value=0)),
        patch.object(knowledge_merge, "_soft_delete_sources", AsyncMock(return_value=1)) as delete,
    ):
        result = await knowledge_merge.merge_knowledge(AsyncMock(), "p", _TARGET, ["src"], "merged body")
    return result, write, delete


@pytest.mark.asyncio
async def test_entries_on_different_branches_are_refused_and_nothing_is_written() -> None:
    result, write, delete = await _merge("the target stands on master, a source on feat/x")
    assert result.get("precondition") == "branch_placement", result
    assert "feat/x" in result.get("error", ""), "the refusal carries the conflict it found"
    write.assert_not_awaited()
    assert delete.await_count == 0, "a refused merge must not soft-delete the sources"


@pytest.mark.asyncio
async def test_entries_on_one_placement_are_merged() -> None:
    """The control: a merge that refused everything would pass the test above."""
    result, write, delete = await _merge("")
    assert "error" not in result, result
    write.assert_awaited()
    assert delete.await_count == 1
