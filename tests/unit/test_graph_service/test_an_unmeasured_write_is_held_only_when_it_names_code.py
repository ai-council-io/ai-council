"""An unmeasured write is held only when it turns out tied to code — decided by the write itself (HK-D25).

HK-D25's table holds an entry whose writer's line was not measured, written by a person who codes elsewhere, only
when the entry is tied to code: its patterns bound code entities, or it names files. Whether the patterns bind is
the graph's answer, and only `create_knowledge` has it — after the link step, in the same call. So the writer
rule (mcp-server) asks for a CONDITIONAL hold, and the write settles it: stamped before the links are written, so no
reader ever finds the entry unheld while it may still be tied to code, and released when it turned out tied to
nothing. Both ways, the answer says what happened — the writer's receipt prints the server's word, not its own guess.

The mark "the writer's line was not measured" is a separate fact on the node: an entry that is not held still
carries it, so the readers HK-D25 rule 8 names can show it.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.held import HELD_AT, HELD_REASON, LINE_UNMEASURED, EntryLayer

_REASON = "the writer's line was not measured, and the writer codes on this project elsewhere"
_WHY = "this client names no session"


class TestTheLayer:
    def test_a_conditional_hold_leaves_the_title_road_open(self) -> None:
        """A rewrite by title edits an entry that is already there — HK-D25 rule 6 judges it, not the hold."""
        assert EntryLayer(held_reason=_REASON, hold_only_if_bound=True).outside_trusted is False

    def test_an_unconditional_hold_still_closes_it(self) -> None:
        assert EntryLayer(held_reason=_REASON).outside_trusted is True

    def test_the_mark_is_stamped_with_its_reason(self) -> None:
        assert EntryLayer(line_unmeasured=_WHY).stamp("2026-12-07T00:00:00+00:00") == {LINE_UNMEASURED: _WHY}

    def test_no_reason_no_mark(self) -> None:
        assert LINE_UNMEASURED not in EntryLayer(line_unmeasured="  ").stamp("2026-12-07T00:00:00+00:00")

    def test_the_mark_is_not_a_hold(self) -> None:
        layer = EntryLayer(line_unmeasured=_WHY)
        assert layer.outside_trusted is False
        assert HELD_REASON not in layer.stamp("2026-12-07T00:00:00+00:00")


def _repo() -> AsyncMock:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    return repo


def _released(repo: AsyncMock) -> bool:
    return any("REMOVE k.held_reason" in str(call.args[0]) for call in repo.query.await_args_list if call.args)


async def _create(repo: AsyncMock, *, linked: int, layer: EntryLayer, **kwargs: Any) -> dict[str, Any]:
    from graph_service.domain.knowledge import entries
    from graph_service.domain.pattern_bindings import LinkOutcome

    async def _link(*_args: object) -> tuple[LinkOutcome, list[object], list[str]]:
        return LinkOutcome(linked), [], []

    with patch.object(entries, "_link_new_entry", _link):
        return await entries.create_knowledge(repo, "proj", "note", "T", "c", layer=layer, **kwargs)


class TestTheWriteSettlesTheHold:
    @pytest.mark.asyncio
    async def test_held_before_the_links_are_written(self) -> None:
        repo = _repo()
        await _create(repo, linked=0, layer=EntryLayer(held_reason=_REASON, hold_only_if_bound=True))
        assert repo.upsert_node.await_args is not None
        assert repo.upsert_node.await_args.args[2][HELD_REASON] == _REASON

    @pytest.mark.asyncio
    async def test_an_entry_tied_to_no_code_is_released(self) -> None:
        repo = _repo()
        answer = await _create(repo, linked=0, layer=EntryLayer(held_reason=_REASON, hold_only_if_bound=True))
        assert _released(repo)
        assert HELD_REASON not in answer

    @pytest.mark.asyncio
    async def test_an_entry_whose_patterns_bound_code_stays_held(self) -> None:
        repo = _repo()
        answer = await _create(repo, linked=2, layer=EntryLayer(held_reason=_REASON, hold_only_if_bound=True))
        assert not _released(repo)
        assert answer[HELD_REASON] == _REASON
        assert answer[HELD_AT]

    @pytest.mark.asyncio
    async def test_an_entry_that_names_files_stays_held_even_unlinked(self) -> None:
        """HK-D25: naming files ties an entry to code, whether or not the graph has analysed them yet."""
        from graph_service.domain.provenance import Citation

        repo = _repo()
        answer = await _create(
            repo, linked=0, layer=EntryLayer(held_reason=_REASON, hold_only_if_bound=True),
            citation=Citation(paths=("billing/ledger.py",)),
        )
        assert not _released(repo)
        assert answer[HELD_REASON] == _REASON

    @pytest.mark.asyncio
    async def test_an_unconditional_hold_is_never_released(self) -> None:
        repo = _repo()
        answer = await _create(repo, linked=0, layer=EntryLayer(held_reason=_REASON))
        assert not _released(repo)
        assert answer[HELD_REASON] == _REASON

    @pytest.mark.asyncio
    async def test_the_answer_carries_the_mark(self) -> None:
        repo = _repo()
        answer = await _create(repo, linked=0, layer=EntryLayer(line_unmeasured=_WHY))
        assert repo.upsert_node.await_args is not None
        assert repo.upsert_node.await_args.args[2][LINE_UNMEASURED] == _WHY
        assert answer[LINE_UNMEASURED] == _WHY

    @pytest.mark.asyncio
    async def test_a_measured_write_says_nothing_of_either(self) -> None:
        repo = _repo()
        answer = await _create(repo, linked=0, layer=EntryLayer())
        assert HELD_REASON not in answer
        assert LINE_UNMEASURED not in answer


class TestTheServicerHandsBothToTheDomain:
    @pytest.mark.asyncio
    async def test_the_request_s_fields_reach_the_layer(self) -> None:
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
                held_reason=_REASON, hold_only_if_bound=True, line_unmeasured=_WHY,
            ))
        assert seen["layer"] == EntryLayer(held_reason=_REASON, hold_only_if_bound=True, line_unmeasured=_WHY)
