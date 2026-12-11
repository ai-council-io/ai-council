"""The nightly refresh must leave the body IN the index, not take it out.

## The defect this exists to keep out

ADR-080 measured that putting an entry's body into its embedding text lifts R@50 from 0.458 to
0.708, and the writer does exactly that. The nightly curation sweep then re-indexed the entries
it judged stale — from rows supplied by `ListKnowledge`, **which returns no bodies**. So the
refresh rebuilt every stale entry as `title | type`, and the comparison that decided staleness
hashed a body-less text too, which made a body-less point hash equal and look permanently fresh.

Measured on the live stand, 2026-08-23, before the fix:

    points whose indexed text still carried a body        734
       ...that the next sweep would rewrite without it    734      ← all of them
    points already reduced to `title | type`             1326
       ...that the sweep would call fresh forever         1302

A one-way ratchet, and it explains the retrieval result the same day's work kept hitting from
the query side: on 120 blind intents — a sentence from an entry's own body, its title words
struck out — the lexical path put the source entry in the top 5 once. `title | type` was all
there was to match against.

## Why the existing gate did not catch it

`test_knowledge_vectors_heal_themselves.py` passed `content=""` in every fixture. That was not
a sloppy fixture: it is exactly what the real RPC returns, so the fixture was FAITHFUL and the
test was green. What nobody asserted was the product promise on the other side of the seam —
that an entry with a body ends up with that body in its indexed text.

That is the difference between checking a component against its caller's shape and checking it
against what the product claims. This file does the second.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.knowledge_ids import knowledge_point_id
from rag_service.knowledge_index import KnowledgeIndexer, knowledge_source_hash

from tests.vector_hash_doubles import hash_page

BODY = (
    "The refresh fetches the body from graph-service, because the rows it is handed carry "
    "none. Without this the vector means the title and nothing else."
)

#: A row in the shape `ListKnowledge` actually returns: `content_hash`, and NO `content`.
ROW: dict[str, Any] = {
    "fqn": "p::knowledge/decision/a",
    "title": "Why the refresh needs the body",
    "type": "decision",
    "content_hash": "f" * 64,
}


def _vector_stub(stored: dict[str, str]) -> AsyncMock:
    stub = AsyncMock()
    stub.list_point_hashes = AsyncMock(return_value=hash_page(stored))
    stub.upsert = AsyncMock(return_value=object())
    return stub


def _graph_stub(bodies: dict[str, str]) -> AsyncMock:
    async def _get(req: Any, **_kw: Any) -> Any:  # noqa: ANN401 — proto request
        if req.fqn not in bodies:
            raise ConnectionError("graph-service refused")
        return SimpleNamespace(json_payload=json.dumps({"content": bodies[req.fqn]}))

    stub = AsyncMock()
    stub.get_knowledge = _get
    return stub


async def _refresh(vector: AsyncMock, bodies: dict[str, str]) -> int:
    indexer = KnowledgeIndexer(channel_factory=lambda _host: AsyncMock(close=lambda: None))
    with (
        patch("rag_service.knowledge_index.VectorServiceStub", return_value=vector),
        patch(
            "rag_service.knowledge_index.create_stub",
            return_value=(_graph_stub(bodies), AsyncMock(close=lambda: None)),
        ),
    ):
        return (await indexer.reindex(project_id="p", entries=[ROW])).rebuilt


@pytest.mark.asyncio
async def test_the_rebuilt_vector_carries_the_body() -> None:
    """The promise, asserted on the path that broke it: rows in, body in the stored text."""
    vector = _vector_stub({})

    assert await _refresh(vector, {ROW["fqn"]: BODY}) == 1

    text = vector.upsert.await_args_list[0].args[0].points[0].text
    assert BODY[:80] in text, (
        "the refresh rebuilt the vector from a row that carries no body, so the stored text "
        "is the title alone — the ratchet this file exists to keep out"
    )
    assert ROW["title"] in text


@pytest.mark.asyncio
async def test_an_unreadable_body_writes_no_point_at_all() -> None:
    """Silence beats a healthy-looking lie.

    Writing the point anyway would stamp it with the current freshness key and retire it from
    every future sweep: the entry would be searchable by its title alone, forever, and nothing
    would ever look at it again. Skipping leaves it stale, so the next run retries.
    """
    vector = _vector_stub({})

    assert await _refresh(vector, {}) == 0

    vector.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_an_entry_already_built_from_this_row_is_left_alone() -> None:
    """The control. Without it, "fetch and rewrite everything nightly" passes both tests above,
    and a base re-embedded every night for no reason is the expensive way to be correct."""
    stored = {
        knowledge_point_id(ROW["fqn"]): knowledge_source_hash(
            title=ROW["title"],
            entry_type=ROW["type"],
            entry_content_hash=ROW["content_hash"],
        ),
    }
    vector = _vector_stub(stored)

    assert await _refresh(vector, {ROW["fqn"]: BODY}) == 0

    vector.upsert.assert_not_called()


@pytest.mark.asyncio
async def test_an_edited_body_restales_the_entry() -> None:
    """And the other half of the control: an edit must still reach the index.

    `content_hash` is the entry's own ADR-053 body hash and rides every row, so a body edit
    changes the freshness key without anyone fetching the body to notice.
    """
    stored = {
        knowledge_point_id(ROW["fqn"]): knowledge_source_hash(
            title=ROW["title"], entry_type=ROW["type"], entry_content_hash="0" * 64,
        ),
    }
    vector = _vector_stub(stored)

    assert await _refresh(vector, {ROW["fqn"]: BODY}) == 1
