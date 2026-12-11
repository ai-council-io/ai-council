"""graph-service's knowledge writes answer with the `content_hash` the node holds after them.

The MCP tools print the hash a write left (`test_a_write_answers_with_its_content_hash.py`), and
their double answers with one; this file is the other side of that seam — the producer emits the
field, read from what was STORED rather than recomputed by a reader. The update path reads it back
in the statement that writes (`RETURN k.content_hash`), the create path answers with the hash it
wrote, and the upsert road, which builds its own answer, carries it across.

It also pins the create path's second write: when anchors the write itself guessed are measured
as unrescuable and dropped, the stored `affected_patterns` change — and the hash covers them, so
it has to change in the same statement or the node describes patterns it no longer holds.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.content_hash import knowledge_content_hash
from graph_service.domain.knowledge import anchoring as knowledge_anchoring
from graph_service.domain.knowledge import delivery_report as knowledge_delivery_report
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.domain.knowledge.rows import _TitleLookup
from graph_service.domain.pattern_bindings import TOPIC_WORD, LinkOutcome, PatternBinding

PID = "proj-1"
FQN = f"{PID}::knowledge/note/abc"
STORED = "9" * 64


def _row(**over: Any) -> dict[str, Any]:
    return {"fqn": FQN, "type": "note", "title": "T", "format": "markdown", "content": "body",
            "tags": "[]", "affected_patterns": "[]", "content_hash": STORED, **over}


@pytest.mark.asyncio
async def test_the_update_statement_reads_the_stored_hash_back() -> None:
    repo = AsyncMock()
    calls: list[str] = []

    async def query(cypher: str, **_: Any) -> list[dict[str, Any]]:
        calls.append(cypher)
        if "SET" in cypher:
            return [_row(content_hash="1" * 64)]
        if "count(" in cypher:
            return [{"linked": 0}]
        return [_row()]

    repo.query.side_effect = query
    with patch.object(knowledge_reads, "get_knowledge", new=AsyncMock(return_value=_row())):
        result = await knowledge_entries.update_knowledge(repo, PID, FQN, content="new body")

    writes = [c for c in calls if "SET" in c and "k.content_hash = $content_hash" in c]
    assert writes, "no statement wrote the hash"
    assert "k.content_hash AS content_hash" in writes[0], (
        "the write must read the hash it stored back, not leave the reader to compute one"
    )
    assert result.get("content_hash") == "1" * 64


@pytest.mark.asyncio
async def test_a_created_entry_answers_with_the_hash_it_wrote() -> None:
    repo = AsyncMock()
    repo.query.return_value = []

    result = await knowledge_entries.create_knowledge(
        repo, PID, "note", "A title", "A body.", "markdown", ["t"], ["some_module"],
    )

    written = repo.upsert_node.await_args.args[2]["content_hash"]
    assert result.get("content_hash") == written


@pytest.mark.asyncio
async def test_the_upsert_road_carries_the_hash_of_the_update_it_ran() -> None:
    with patch.object(knowledge_entries, "update_knowledge",
                      new=AsyncMock(return_value={"fqn": FQN, "content_hash": "2" * 64})):
        repo = AsyncMock()
        repo.query.return_value = []
        result = await knowledge_entries._upsert_existing_entry(  # noqa: SLF001
            repo, PID, FQN, entry_type="note", title="T", content="b", fmt="markdown",
            tags=None, affected_patterns=None, author_ids=None, found=_TitleLookup(),
        )

    assert result.get("content_hash") == "2" * 64


@pytest.mark.asyncio
async def test_dropping_guessed_anchors_rewrites_the_hash_with_them() -> None:
    """The guesses are written with the node; a guess measured as a topic word is then dropped.
    The hash covers `affected_patterns`, so the second write must move it too."""
    repo = AsyncMock()
    repo.query.return_value = []
    guesses = ["knowledge", "graph_service.domain.knowledge"]
    first = LinkOutcome(
        linked=3,
        bindings=(PatternBinding("knowledge", 400, TOPIC_WORD),
                  PatternBinding("graph_service.domain.knowledge", 3, "bound")),
    )
    second = LinkOutcome(linked=3, bindings=(PatternBinding("graph_service.domain.knowledge", 3, "bound"),))
    # One linker, its answers in order, for every module of the write road that reads it: the
    # second answer is the relink `delivery_report._drop_unrescuable_guesses` asks for.
    link = AsyncMock(side_effect=[first, second])
    with (
        patch.object(knowledge_entries, "infer_patterns_from_text", return_value=list(guesses)),
        patch.object(knowledge_entries, "_link_and_record", new=link),
        patch.object(knowledge_delivery_report, "_link_and_record", new=link),
        patch.object(knowledge_anchoring, "_link_and_record", new=link),
    ):
        result = await knowledge_entries.create_knowledge(
            repo, PID, "note", "Title", "Body about graph_service.domain.knowledge.", "markdown", [],
        )

    kept = ["graph_service.domain.knowledge"]
    expected = knowledge_content_hash(
        entry_type="note", title="Title", content="Body about graph_service.domain.knowledge.",
        fmt="markdown", tags=[], affected_patterns=kept,
    )
    rewrites = [c for c in repo.query.await_args_list if "SET k.affected_patterns" in c.args[0]]
    assert rewrites, "the dropped guesses were not written back"
    assert rewrites[0].kwargs.get("content_hash") == expected, (
        "the stored hash still describes the anchors that were dropped"
    )
    assert result.get("content_hash") == expected
