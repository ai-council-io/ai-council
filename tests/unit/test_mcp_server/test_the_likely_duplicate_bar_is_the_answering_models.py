"""`store_knowledge` calls a neighbour a LIKELY DUPLICATE on the scale of the model that answered.

`/knowledge-similar` returns the model that scored its rows beside them (ADR-199), because the
likely-duplicate bar is a number on one model's scale: 0.85 on bge-small, 0.90 on e5-large. During
a move between models the registry and the generation serving the index disagree, and the bar the
registry names would call a merely related e5 neighbour a duplicate. The writer acts on that line —
it is the one place the base tells an author "you may have written this twice".
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import _render_stored

#: 0.88 clears bge-small's likely-duplicate bar (0.85) and not e5-large's (0.90).
_NEIGHBOUR = {
    "fqn": "p::knowledge/decision/twin", "title": "Written yesterday", "type": "decision", "score": 0.88,
}


async def _render(model: str) -> str:
    client = AsyncMock()
    client.list_knowledge = AsyncMock(return_value={"entries": [], "total": 0, "has_more": False})
    # The gateway's own answer shape: rows, and the model and bar they were read with.
    client.find_similar_knowledge = AsyncMock(
        return_value={"results": [_NEIGHBOUR], "total": 1, "model": model, "floor": 0.7},
    )
    # The neighbour's body is the entry's own text, so whether it is CALLED a duplicate is decided by
    # the bar alone — which is what this file is about (the bodies are judged after it, 7a99f9e4).
    client.get_knowledge = AsyncMock(return_value={"content": "body"})
    with patch.object(knowledge_tool, "get_client", return_value=client):
        out = await _render_stored(
            client, "pid", {"fqn": "p::knowledge/decision/x", "linked_count": 0, "upserted": False},
            title="t", content="body", entry_type="decision", patterns=[],
            resolution=AnchorResolution(anchors=[], warning=""),
        )
    [call] = client.find_similar_knowledge.await_args_list
    assert call.kwargs.get("bar") == "duplicate", "the write asks 'is this the same entry?'"
    return out


@pytest.mark.asyncio
async def test_an_answer_from_bge_names_the_neighbour_a_likely_duplicate() -> None:
    assert "likely_duplicates" in await _render(BGE_SMALL_EN.name)


@pytest.mark.asyncio
async def test_the_same_score_from_e5_is_only_similar() -> None:
    out = await _render(MULTILINGUAL_E5_LARGE.name)

    assert "likely_duplicates" not in out, "an e5 cosine was read on bge-small's scale"
    assert "Written yesterday" in out, "the neighbour is still shown, as similar"
