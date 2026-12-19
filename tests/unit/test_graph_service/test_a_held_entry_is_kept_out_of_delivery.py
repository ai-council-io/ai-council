"""A held knowledge entry is saved and never served as knowledge until its line is established (HK-D25, HK-7.43 4a).

HK-D25: Council never refuses a new entry, and never takes a branch from another session. An entry tied to
code from a session whose line was not measured, written by a person who codes elsewhere, is kept HELD —
saved, not delivered by hooks, not counted as knowledge in a listing, never deleted — until the system
establishes its line. These tests pin the state on the producer's side: the stamp a write leaves, and every
read that keeps unverified layers out of an answer keeping this one out too.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.held import HELD_AT, HELD_REASON, EntryLayer, held_filter, held_stamp
from graph_service.domain.provisional import PROVISIONAL_UNTIL

_REASON = "the author's branch was not measured; the entry names code and the author codes elsewhere"


class TestTheStamp:
    def test_a_reason_marks_the_entry_held(self) -> None:
        stamp = held_stamp(_REASON, "2026-12-07T18:00:00+00:00")
        assert stamp == {HELD_REASON: _REASON, HELD_AT: "2026-12-07T18:00:00+00:00"}

    def test_no_reason_is_no_stamp(self) -> None:
        """Presence is the state: an empty reason must not leave a property that reads as held."""
        assert held_stamp("", "2026-12-07T18:00:00+00:00") == {}
        assert held_stamp("   ", "2026-12-07T18:00:00+00:00") == {}

    def test_held_is_its_own_name(self) -> None:
        """HK-D25: held is not a draft and not a machine draft — one name for two things is the defect."""
        stamp = held_stamp(_REASON, "t")
        assert not {"is_draft", "draft_owner_id", PROVISIONAL_UNTIL} & set(stamp)

    def test_the_layer_stamps_both_states_it_knows(self) -> None:
        assert set(EntryLayer(held_reason=_REASON).stamp("t")) == {HELD_REASON, HELD_AT}
        assert set(EntryLayer(provisional=True).stamp("2026-12-07T18:00:00+00:00")) == {PROVISIONAL_UNTIL}
        assert EntryLayer().stamp("t") == {}


class TestTheFilter:
    def test_by_default_a_held_entry_is_left_out(self) -> None:
        assert held_filter(include_held=False) == f"k.{HELD_REASON} IS NULL"

    def test_asking_widens_rather_than_inverts(self) -> None:
        assert held_filter(include_held=True) == ""


class TestDeliveryNeverServesAHeldEntry:
    def test_the_delivery_predicate_carries_the_term(self) -> None:
        from graph_service.domain.drafts import delivery_visibility_filter

        assert f"k.{HELD_REASON} IS NULL" in delivery_visibility_filter("k")
        assert f"x.{HELD_REASON} IS NULL" in delivery_visibility_filter("x", draft_stamp="(stamp)")

    def test_every_read_that_keeps_machine_drafts_out_keeps_held_entries_out(self) -> None:
        """Derived from the modules' own query constants, not from a list of names.

        A read that leaves out the provisional layer is deciding what counts as knowledge; a held entry is
        not knowledge yet either. A write is not a read: archival of expired drafts matches the stamp to
        find the rows it exists for.
        """
        from graph_service.domain.knowledge import revalidation

        from tests.knowledge_modules import knowledge_namespace

        def _is_write(cypher: str) -> bool:
            return any(verb in cypher for verb in (" SET ", "DELETE ", "CREATE ", "MERGE "))

        namespace = {**knowledge_namespace(), **vars(revalidation)}
        reads = [
            (name, value) for name, value in namespace.items()
            # A whole statement, not a fragment (`revision_select.DRAFT_HEAD_HAS_A_REVISION` is spliced into a
            # predicate that carries the held term beside it): a fragment is judged where it is used.
            if isinstance(value, str) and not name.startswith("__") and "MATCH " in value
            and f"k.{PROVISIONAL_UNTIL} IS NULL" in value and not _is_write(value)
        ]
        assert len(reads) >= 4, f"the probe stopped matching: {[name for name, _ in reads]}"
        missing = [name for name, cypher in reads if f"k.{HELD_REASON} IS NULL" not in cypher]
        assert not missing, f"these reads can serve a held entry as knowledge: {missing}"


class TestTheListing:
    @staticmethod
    def _build(**over: object) -> tuple[str, str]:
        from graph_service.domain.knowledge.listing import _build_list_knowledge_cypher

        args: dict[str, object] = {
            "entry_type": "", "include_deleted": False, "name_match": "",
            "tags": [], "since": "", "limit": 20, "offset": 0,
        }
        args.update(over)
        return _build_list_knowledge_cypher(**args)  # type: ignore[arg-type]

    def test_the_default_listing_leaves_held_entries_out_of_page_and_count(self) -> None:
        page, count = self._build()
        assert f"k.{HELD_REASON} IS NULL" in page
        assert f"k.{HELD_REASON} IS NULL" in count

    def test_asking_for_held_entries_lists_them(self) -> None:
        from graph_service.domain.knowledge.listing import ListingLayers
        from graph_service.domain.knowledge.project_scope import project_knowledge

        page, count = self._build(layers=ListingLayers(include_held=True))
        proof = project_knowledge()
        assert f"k.{HELD_REASON} IS NULL" not in page.replace(proof, "")
        assert f"k.{HELD_REASON} IS NULL" not in count.replace(proof, "")

    def test_the_reader_is_told_why_an_entry_is_held(self) -> None:
        """A held entry listed or read by address carries its reason — the column asked for reaches the entry."""
        from graph_service.domain.knowledge.queries import GET_KNOWLEDGE_CYPHER
        from graph_service.domain.knowledge.rows import _entry_from_row

        page, _ = self._build(layers=_layers_with_held())
        for cypher in (page, GET_KNOWLEDGE_CYPHER):
            assert f"k.{HELD_REASON} AS {HELD_REASON}" in cypher
            assert f"k.{HELD_AT} AS {HELD_AT}" in cypher
        entry = _entry_from_row({HELD_REASON: _REASON, HELD_AT: "t"}, include_content=False)
        assert (entry[HELD_REASON], entry[HELD_AT]) == (_REASON, "t")
        assert HELD_REASON not in _entry_from_row({}, include_content=False), (
            "an entry that is not held must not carry an empty reason that reads as one"
        )


def _layers_with_held() -> Any:
    from graph_service.domain.knowledge.listing import ListingLayers

    return ListingLayers(include_held=True)


class TestWritingAHeldEntry:
    @staticmethod
    def _props_of(repo: AsyncMock) -> dict[str, object]:
        assert repo.upsert_node.await_args is not None, "no node was written"
        return dict(repo.upsert_node.await_args.args[2])

    @pytest.mark.asyncio
    async def test_a_held_write_carries_its_reason(self) -> None:
        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        await create_knowledge(repo, "proj", "note", "T", "c", layer=EntryLayer(held_reason=_REASON))
        props = self._props_of(repo)
        assert props[HELD_REASON] == _REASON
        assert props[HELD_AT]
        assert PROVISIONAL_UNTIL not in props

    @pytest.mark.asyncio
    async def test_an_ordinary_write_is_not_held(self) -> None:
        from graph_service.domain.knowledge.entries import create_knowledge

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        await create_knowledge(repo, "proj", "note", "T", "c")
        assert HELD_REASON not in self._props_of(repo)

    @pytest.mark.asyncio
    async def test_a_held_write_never_rewrites_an_entry_by_its_title(self) -> None:
        """An unmeasured write must not change trusted knowledge: it is saved beside it, held."""
        from graph_service.domain.knowledge import entries, title_road
        from graph_service.domain.knowledge.rows import _TitleLookup

        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[])
        with patch.object(
            title_road, "_find_entry_by_title_type", AsyncMock(return_value=_TitleLookup(fqn="trusted")),
        ) as find:
            await entries.create_knowledge(
                repo, "proj", "note", "T", "c", upsert_by_title=True, layer=EntryLayer(held_reason=_REASON),
            )
        find.assert_not_awaited()
        assert self._props_of(repo)[HELD_REASON] == _REASON


class TestTheReasonCrossesEveryHop:
    def test_the_create_request_carries_a_held_reason(self) -> None:
        from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest, ListKnowledgeRequest

        assert CreateKnowledgeRequest(held_reason=_REASON).held_reason == _REASON
        assert ListKnowledgeRequest(include_held=True).include_held is True

    @pytest.mark.asyncio
    async def test_the_servicer_hands_the_reason_to_the_domain(self) -> None:
        from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest
        from graph_service import knowledge_write_rpcs

        seen: dict[str, Any] = {}

        async def _create(*_args: object, **kwargs: Any) -> dict[str, Any]:
            seen.update(kwargs)
            return {"fqn": "p::knowledge/note/x", "created": True}

        servicer = _servicer()
        with patch.object(knowledge_write_rpcs.knowledge_entries, "create_knowledge", _create):
            await servicer.create_knowledge(CreateKnowledgeRequest(
                project_id="p", title="T", content="c", held_reason=_REASON, tags=json.dumps([]),
            ))
        assert seen["layer"] == EntryLayer(held_reason=_REASON)

    @pytest.mark.asyncio
    async def test_the_servicer_reads_the_listing_s_ask_for_held_entries(self) -> None:
        from ai_council_proto.ai_council.graph.v1 import ListKnowledgeRequest
        from graph_service.knowledge_read_rpcs import _listing_layers

        assert _listing_layers(ListKnowledgeRequest(project_id="p", include_held=True)).include_held is True
        assert _listing_layers(ListKnowledgeRequest(project_id="p")).include_held is False


def _servicer() -> Any:
    from graph_service import knowledge_write_rpcs

    servicer = knowledge_write_rpcs.KnowledgeWriteRpcs.__new__(knowledge_write_rpcs.KnowledgeWriteRpcs)
    servicer._repo = AsyncMock()  # type: ignore[attr-defined]
    servicer._validator = None  # type: ignore[attr-defined]
    servicer._audit = AsyncMock()  # type: ignore[attr-defined]
    servicer._apoc_export = AsyncMock()  # type: ignore[attr-defined]
    return servicer
