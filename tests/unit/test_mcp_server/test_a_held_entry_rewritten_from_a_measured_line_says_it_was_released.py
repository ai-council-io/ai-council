"""The store receipt says a held entry was released when the SERVER says so (HK-7.43 4d).

The keys are graph-service's own (`held.HOLD_RELEASED`, `held.RELEASED_FROM`), so a rename on the producer's side
turns this red instead of leaving the receipt silent. A measured write whose answer carries no release is the
control: the receipt must not claim one.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.held import HOLD_RELEASED, RELEASED_FROM
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution

_PROJECT = "pid"
_MEASURED = AnchorResolution(anchors=[{"repo_id": "r", "branch": "feat/b"}], derived_branch="feat/b",
                             derived_source="session")


class _FakeGateway:
    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


async def _receipt(answer: dict[str, Any]) -> str:
    return await knowledge_tool._render_stored(
        _FakeGateway(),  # type: ignore[arg-type] — structural stand-in
        _PROJECT, {"fqn": "pid::knowledge/note/h1", "linked_count": 1, "upserted": True, **answer},
        title="t", content="c", entry_type="note", patterns=[], resolution=_MEASURED,
    )


@pytest.mark.asyncio
async def test_a_released_hold_is_said_with_where_the_entry_was_and_is() -> None:
    text = await _receipt({HOLD_RELEASED: True, RELEASED_FROM: ["main"], "anchored_branches": ["feat/b"]})
    assert '<hold_released from="main" to="feat/b">' in text, text
    assert "branch_moved" not in text, "nothing was revived — the revival's words would be false here"


@pytest.mark.asyncio
async def test_no_release_in_the_answer_means_none_in_the_receipt() -> None:
    text = await _receipt({"anchored_branches": ["feat/b"]})
    assert "hold_released" not in text


@pytest.mark.asyncio
async def test_a_hold_the_write_could_not_release_is_said() -> None:
    """The writer's line was measured but the entry could not be placed on it: the server says it is still held."""
    from graph_service.domain.held import HELD_REASON

    text = await _receipt({HELD_REASON: "the branch the claim holds on is not established"})
    assert '<held reason="the branch the claim holds on is not established">' in text, text
    assert "hold_released" not in text
