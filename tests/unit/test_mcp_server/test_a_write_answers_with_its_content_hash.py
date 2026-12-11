"""A successful write names the entry's `content_hash` after it.

`expected_content_hash` guards a write against a body that moved since it was read (AF-82), and
an author editing a long entry in several steps needs the hash before each step. Until
2026-11-12 the answer to a write did not print it, so every next step began with a read whose
only purpose was the hash — done in practice with `get_knowledge(offset=900000)`, a window past
the end. The value comes from the store's answer and is never computed here: the hash covers
more than the body (`ai_council_shared.content_hash.knowledge_content_hash`).

The producer half — graph-service puts the stored hash into the write's answer — is pinned in
`tests/unit/test_graph_service/test_a_knowledge_write_answers_with_the_hash_it_stored.py` and,
against a real Neo4j, in `tests/integration/test_a_write_answers_with_the_hash_the_next_read_prints_neo4j.py`.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

FQN = "proj::knowledge/note/n"
AFTER = "e" * 64


def _client(write_answer: dict[str, object]) -> MagicMock:
    client = MagicMock()
    client.get_knowledge = AsyncMock(return_value={
        "fqn": FQN, "type": "note", "format": "markdown", "title": "N",
        "content": "body\n", "content_hash": "f" * 64, "tags": [], "affected_patterns": [],
    })
    client.update_knowledge = AsyncMock(return_value={"fqn": FQN, "title": "N", **write_answer})
    client.create_knowledge = AsyncMock(return_value={"fqn": FQN, "title": "N", **write_answer})
    client.find_similar_knowledge = AsyncMock(return_value={"results": []})
    return client


async def _update(client: MagicMock, **kwargs: Any) -> str:
    from mcp_server.tools.knowledge_tool import update_knowledge

    fn = getattr(update_knowledge, "fn", update_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
    ):
        return await fn(fqn=FQN, project="proj", **kwargs)


async def _store(client: MagicMock) -> str:
    from mcp_server.tools.branch_anchors import AnchorResolution
    from mcp_server.tools.knowledge_tool import store_knowledge

    fn = getattr(store_knowledge, "fn", store_knowledge)
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="proj-id")),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", new=AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch("mcp_server.tools.origin_line.resolve_anchors",
              new=AsyncMock(return_value=AnchorResolution(anchors=[]))),
    ):
        return await fn(title="N", content="body\n", project="proj", affected_patterns=["x"])


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [
    {"content": "a new body\n"},
    {"append_content": "a tail\n"},
    {"old_text": "body", "new_text": "text"},
    {"tags": ["only", "tags"]},
])
async def test_every_kind_of_update_names_the_hash_it_left(edit: dict[str, object]) -> None:
    client = _client({"content_hash": AFTER, "linked_count": 1})

    xml = await _update(client, **edit)

    assert f'content_hash="{AFTER}"' in xml, xml


@pytest.mark.asyncio
async def test_a_store_names_the_hash_it_left() -> None:
    client = _client({"content_hash": AFTER, "linked_count": 1})

    xml = await _store(client)

    assert f'content_hash="{AFTER}"' in xml, xml


@pytest.mark.asyncio
async def test_no_hash_in_the_answer_means_no_hash_printed() -> None:
    """A graph-service that predates the field answers without it — the receipt must not make
    one up, or the next write would carry a guard nobody computed."""
    client = _client({"linked_count": 1})

    xml = await _update(client, content="a new body\n")

    assert "content_hash=" not in xml
