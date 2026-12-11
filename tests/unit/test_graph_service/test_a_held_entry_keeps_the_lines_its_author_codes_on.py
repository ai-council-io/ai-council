"""A held entry keeps the lines its author's working trees reported on — the lines the review checks next (HK-D25).

HK-D25, second amendment: an entry held by the table (its writer's line not measured, tied to code, by a person who
codes on this project) is resolved by the knowledge review — on the default line first; failing that, on «one of the
person's measured lines». Those lines are known only at the moment of writing: the gateway's memo of readings lives
12 hours, the review runs later. So the write stores them beside the hold (`held_author_lines`), and every road that
lifts the hold takes them away with it — a list that outlived its hold would offer the review lines nobody asked for.

They are NOT `held_lines`: those are the lines an AGENT may choose among (`choose_line`); this hold is the system's to
resolve (HK-D25: «the agent chooses — the only place»), and a list the agent could choose from would be a freedom the
owner did not give.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.claim_hold import RELEASE_BY_REVIEW_CYPHER
from graph_service.domain.held import (
    HELD_AUTHOR_LINES,
    HELD_LINES,
    HELD_REASON,
    RELEASE_BY_LINE_CYPHER,
    RELEASE_HELD_CYPHER,
    EntryLayer,
    held_props,
)

_REASON = "the writer's line was not measured, and the writer codes on this project elsewhere"
_AT = "2026-12-09T00:00:00+00:00"
_LINES = ("feat/x", "feat/y")


class TestTheStamp:
    def test_a_hold_stores_its_author_s_lines(self) -> None:
        stamp = EntryLayer(held_reason=_REASON, hold_only_if_bound=True, held_author_lines=_LINES).stamp(_AT)
        assert json.loads(stamp[HELD_AUTHOR_LINES]) == list(_LINES)

    def test_they_are_not_the_lines_an_agent_chooses_among(self) -> None:
        stamp = EntryLayer(held_reason=_REASON, hold_only_if_bound=True, held_author_lines=_LINES).stamp(_AT)
        assert HELD_LINES not in stamp

    def test_no_hold_no_lines(self) -> None:
        """A list without a hold would be a question nobody asks: the review reads it only of a held entry."""
        assert HELD_AUTHOR_LINES not in EntryLayer(held_author_lines=_LINES).stamp(_AT)

    def test_an_empty_list_writes_nothing(self) -> None:
        assert HELD_AUTHOR_LINES not in EntryLayer(held_reason=_REASON, held_author_lines=("", "")).stamp(_AT)


class TestTheRead:
    def test_a_reader_is_told_the_lines(self) -> None:
        row = {HELD_REASON: _REASON, "held_at": _AT, HELD_AUTHOR_LINES: json.dumps(list(_LINES))}
        assert held_props(row)[HELD_AUTHOR_LINES] == list(_LINES)

    def test_an_entry_that_is_not_held_says_nothing_of_them(self) -> None:
        assert HELD_AUTHOR_LINES not in held_props({HELD_AUTHOR_LINES: json.dumps(list(_LINES))})

    def test_a_hold_without_them_carries_no_key(self) -> None:
        assert HELD_AUTHOR_LINES not in held_props({HELD_REASON: _REASON, "held_at": _AT})


@pytest.mark.parametrize("statement", [RELEASE_HELD_CYPHER, RELEASE_BY_LINE_CYPHER, RELEASE_BY_REVIEW_CYPHER],
                         ids=["write-found-no-code", "write-from-an-established-line", "review-on-the-base"])
def test_every_release_takes_the_lines_away(statement: str) -> None:
    assert f"k.{HELD_AUTHOR_LINES}" in statement, "a released entry would keep offering lines to the review"


def _repo() -> AsyncMock:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    return repo


async def _create(repo: AsyncMock, *, linked: int, layer: EntryLayer) -> dict[str, Any]:
    from graph_service.domain.knowledge import entries
    from graph_service.domain.pattern_bindings import LinkOutcome

    async def _link(*_args: object) -> tuple[LinkOutcome, list[object], list[str]]:
        return LinkOutcome(linked), [], []

    with patch.object(entries, "_link_new_entry", _link):
        return await entries.create_knowledge(repo, "proj", "note", "T", "c", layer=layer)


class TestTheWrite:
    @pytest.mark.asyncio
    async def test_a_held_write_stores_and_answers_them(self) -> None:
        repo = _repo()
        layer = EntryLayer(held_reason=_REASON, hold_only_if_bound=True, held_author_lines=_LINES)
        answer = await _create(repo, linked=2, layer=layer)
        assert repo.upsert_node.await_args is not None
        assert json.loads(repo.upsert_node.await_args.args[2][HELD_AUTHOR_LINES]) == list(_LINES)
        assert answer[HELD_AUTHOR_LINES] == list(_LINES)

    @pytest.mark.asyncio
    async def test_a_released_conditional_hold_answers_none(self) -> None:
        repo = _repo()
        layer = EntryLayer(held_reason=_REASON, hold_only_if_bound=True, held_author_lines=_LINES)
        answer = await _create(repo, linked=0, layer=layer)
        assert HELD_AUTHOR_LINES not in answer


@pytest.mark.asyncio
async def test_the_servicer_hands_them_to_the_domain() -> None:
    from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest
    from graph_service import knowledge_write_rpcs

    seen: dict[str, Any] = {}

    async def _domain(*_args: object, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {"fqn": "p::knowledge/note/x", "created": True}

    servicer = knowledge_write_rpcs.KnowledgeWriteRpcs.__new__(knowledge_write_rpcs.KnowledgeWriteRpcs)
    servicer._repo = AsyncMock()  # type: ignore[attr-defined]
    servicer._validator = None  # type: ignore[attr-defined]
    servicer._audit = AsyncMock()  # type: ignore[attr-defined]
    servicer._apoc_export = AsyncMock()  # type: ignore[attr-defined]
    with patch.object(knowledge_write_rpcs.knowledge_entries, "create_knowledge", _domain):
        await servicer.create_knowledge(CreateKnowledgeRequest(
            project_id="p", title="T", content="c", tags=json.dumps([]),
            held_reason=_REASON, hold_only_if_bound=True, held_author_lines=list(_LINES),
        ))
    assert seen["layer"].held_author_lines == _LINES
