"""The store receipt says when a same-titled entry on another branch was left alone (BR-1.3).

`store_knowledge` asks for an update by title. When graph-service finds the only namesake on a
line the writer does not see, it writes a new entry instead and answers `upsert_unseen`. A writer
who asked for an update and silently got a second entry would keep editing the wrong one, so the
receipt the agent reads — `_render_stored` — must name the untouched entry, its branches, and the
way to reach it. The server's side is pinned on a real Neo4j in
`tests/integration/test_a_store_by_title_never_overwrites_an_entry_its_line_cannot_see_neo4j.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_server.tools import knowledge_tool as kt


class _Client:
    """The gateway reads `_render_stored` makes on the way: none of them matters here."""

    async def list_branches(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"branches": []}

    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


async def _receipt(result: dict[str, Any]) -> str:
    return await kt._render_stored(
        _Client(),  # type: ignore[arg-type]
        "proj",
        {"fqn": "p::knowledge/note/mine", "linked_count": 0, "title": "Cache policy", **result},
        title="Cache policy", content="body", entry_type="note",
        patterns=[],
        resolution=kt.AnchorResolution(anchors=[]),
    )


@pytest.mark.asyncio
async def test_the_receipt_names_the_namesake_and_its_branches() -> None:
    text = await _receipt({"upsert_unseen": {"entries": [
        {"fqn": "p::knowledge/note/theirs", "branches": ["feat-a", "feat-c"]},
    ]}})

    assert '<namesake_not_seen fqn="p::knowledge/note/theirs" branches="feat-a, feat-c">' in text, text
    assert "NOT updated" in text and "new entry on your branch" in text
    assert "move_to_current_branch=True" in text


@pytest.mark.asyncio
async def test_every_namesake_gets_its_own_line() -> None:
    text = await _receipt({"upsert_unseen": {"entries": [
        {"fqn": "p::knowledge/note/one", "branches": ["feat-a"]},
        {"fqn": "p::knowledge/note/two", "branches": []},
    ]}})

    assert text.count("<namesake_not_seen ") == 2
    assert 'fqn="p::knowledge/note/two" branches="no branch"' in text


@pytest.mark.asyncio
async def test_a_store_with_no_unseen_namesake_says_nothing_of_one() -> None:
    assert "namesake_not_seen" not in await _receipt({})
