"""A change to the knowledge embedding format repairs itself (AF-143).

## Why this mechanism exists at all

Changing `knowledge_embedding_text` invalidates every stored knowledge vector. The analysis
pipeline has never had that problem: it stores a `content_hash` of the embed text beside each
point and re-embeds only what changed, so a change to `node_to_text` heals on the next run.
The knowledge index stored no hash, so a change to ITS producer left the whole base
permanently stale with nothing able to notice — which is why AF-143's fix would otherwise
have needed a hand-run migration, i.e. a "somebody will remember to do this" step.

## Who asks

The hourly vector index reconcile, through `RefreshKnowledgeVectors` (KC-2.21: the nightly
curator sweep that asked before was removed with the curator). These tests pin what
`KnowledgeIndexer` decides and does when asked; the caller and the listing it refreshes are in
`test_the_reconcile_refreshes_stale_knowledge_vectors.py`.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.degradation import Fetched
from ai_council_shared.embedding_model import MULTILINGUAL_E5_SMALL, model_for
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from rag_service.knowledge_index import (
    KnowledgeIndexer,
    knowledge_point_text,
    knowledge_source_hash,
)

from tests.vector_hash_doubles import hash_page

# Shaped like a real `ListKnowledge` row: a `content_hash`, and NO `content`. That is not a
# convenience — it is the fact the whole mechanism turned on. See
# `test_the_refresh_puts_the_body_back.py` for what the previous shape of these fixtures
# (`content=""` everywhere, matching the RPC and therefore looking correct) was hiding.
ENTRIES: list[dict[str, Any]] = [
    {
        "fqn": "p::knowledge/decision/a",
        "title": "Why the gateway stays thin",
        "type": "decision",
        "content_hash": "a" * 64,
    },
    {
        "fqn": "p::knowledge/note/b",
        "title": "Hook latency measured",
        "type": "note",
        "content_hash": "b" * 64,
    },
]

BODIES: dict[str, str] = {
    ENTRIES[0]["fqn"]: "The gateway proxies and does not decide. Business logic lives in the "
                       "domain services, so a rule added here would be invisible to gRPC callers.",
    ENTRIES[1]["fqn"]: "Measured 96ms per Write on the prompt boundary, for a POST nobody awaits.",
}


def _current_hash(entry: dict[str, Any]) -> str:
    return knowledge_source_hash(
        title=entry["title"],
        entry_type=entry["type"],
        entry_content_hash=entry["content_hash"],
    )


def _graph_stub(bodies: dict[str, str] | None = None) -> AsyncMock:
    """Stands in for graph-service's `GetKnowledge`, which is where bodies come from."""
    import json as _json

    supplied = BODIES if bodies is None else bodies

    async def _get(req: Any, **_kw: Any) -> Any:  # noqa: ANN401 — proto request
        return SimpleNamespace(
            json_payload=_json.dumps({"content": supplied.get(req.fqn, "")}),
        )

    stub = AsyncMock()
    stub.get_knowledge = _get
    return stub


def _stub(stored: dict[str, str], *, hashes_fail: bool = False) -> AsyncMock:
    stub = AsyncMock()
    if hashes_fail:
        stub.list_point_hashes = AsyncMock(side_effect=ConnectionError("refused"))
    else:
        stub.list_point_hashes = AsyncMock(return_value=hash_page(stored))
    stub.upsert = AsyncMock(return_value=object())
    return stub


def _indexer(stub: AsyncMock) -> KnowledgeIndexer:
    return KnowledgeIndexer(channel_factory=lambda _: AsyncMock(close=lambda: None))


async def _stale(stub: AsyncMock) -> list[str]:
    """Just the list, for the cases that are about WHICH entries are stale."""
    return (await _fetch_stale(stub)).entries


async def _fetch_stale(stub: AsyncMock) -> Fetched[list[str]]:
    """The whole answer. `Fetched`, not a bare list: "nothing is stale" and "the peer would
    not answer" are different answers, and the curator reports the first one to a person."""
    with patch("rag_service.knowledge_index.VectorServiceStub", return_value=stub):
        return await _indexer(stub).stale_fqns(project_id="p", entries=ENTRIES)


async def _reindex(stub: AsyncMock, bodies: dict[str, str] | None = None) -> int:
    """How many entries the refresh rebuilt."""
    with (
        patch("rag_service.knowledge_index.VectorServiceStub", return_value=stub),
        patch(
            "rag_service.knowledge_index.create_stub",
            return_value=(_graph_stub(bodies), AsyncMock(close=lambda: None)),
        ),
    ):
        return (await _indexer(stub).reindex(project_id="p", entries=ENTRIES)).rebuilt


class TestWhatCountsAsStale:
    @pytest.mark.asyncio
    async def test_an_entry_whose_hash_matches_is_left_alone(self) -> None:
        """The control case. Without it, "re-index everything, always" passes every other
        test here — and re-embedding a base nightly for no reason is the expensive failure."""
        stored = {knowledge_point_id(e["fqn"]): _current_hash(e) for e in ENTRIES}
        assert await _stale(_stub(stored)) == []

    @pytest.mark.asyncio
    async def test_an_entry_indexed_under_the_old_format_is_stale(self) -> None:
        """The migration case: the format changed, so the stored hash is another text's."""
        stored = {knowledge_point_id(e["fqn"]): "0123456789abcdef" for e in ENTRIES}
        assert set(await _stale(_stub(stored))) == {e["fqn"] for e in ENTRIES}

    @pytest.mark.asyncio
    async def test_an_entry_with_no_stored_hash_is_stale(self) -> None:
        """Unknown is not current.

        Every knowledge vector written before this mechanism carries no hash at all, so
        reading absence as "up to date" would leave behind exactly the points the mechanism
        was built to repair.
        """
        stored = {knowledge_point_id(e["fqn"]): "" for e in ENTRIES}
        assert set(await _stale(_stub(stored))) == {e["fqn"] for e in ENTRIES}

    @pytest.mark.asyncio
    async def test_an_entry_with_no_point_at_all_is_stale(self) -> None:
        assert set(await _stale(_stub({}))) == {e["fqn"] for e in ENTRIES}

    @pytest.mark.asyncio
    async def test_only_the_changed_entry_is_rebuilt(self) -> None:
        stored = {knowledge_point_id(e["fqn"]): _current_hash(e) for e in ENTRIES}
        stored[knowledge_point_id(ENTRIES[0]["fqn"])] = "stale"
        assert await _stale(_stub(stored)) == [ENTRIES[0]["fqn"]]


class TestAnUnreadablePeerDoesNotTriggerAFullRebuild:
    @pytest.mark.asyncio
    async def test_hash_read_failure_reports_nothing_stale(self) -> None:
        """Re-embedding a whole base because a peer blinked is worse than a late refresh."""
        assert await _stale(_stub({}, hashes_fail=True)) == []

    @pytest.mark.asyncio
    async def test_but_it_says_so_rather_than_passing_for_a_fresh_base(self) -> None:
        """The empty list is only half the answer.

        "No vector is stale" said about a check that never ran is the swallow this base keeps
        finding, so the failure has to travel WITH the empty list rather than be inferred
        from it.
        """
        fetched = await _fetch_stale(_stub({}, hashes_fail=True))

        assert fetched.entries == []
        assert fetched.degraded is not None
        assert fetched.degraded["kind"] == "vector_freshness"

    @pytest.mark.asyncio
    async def test_a_healthy_read_carries_no_marker(self) -> None:
        """The control: without it, "always declares a failure" passes the assertion above."""
        stored = {knowledge_point_id(e["fqn"]): _current_hash(e) for e in ENTRIES}

        fetched = await _fetch_stale(_stub(stored))

        assert fetched.degraded is None

    @pytest.mark.asyncio
    async def test_and_therefore_rebuilds_nothing(self) -> None:
        stub = _stub({}, hashes_fail=True)
        assert await _reindex(stub) == 0
        stub.upsert.assert_not_called()


class TestTheRebuild:
    @pytest.mark.asyncio
    async def test_it_upserts_the_stale_entries_with_the_current_text(self) -> None:
        stub = _stub({})
        assert await _reindex(stub) == 2
        texts = [c.args[0].points[0].text for c in stub.upsert.await_args_list]
        assert texts == [
            knowledge_point_text(
                title=e["title"], entry_type=e["type"], content=BODIES[e["fqn"]],
            )
            for e in ENTRIES
        ]

    @pytest.mark.asyncio
    async def test_the_rebuilt_point_carries_the_new_hash(self) -> None:
        """Otherwise the next run finds it stale again, forever."""
        stub = _stub({})
        await _reindex(stub)
        point = stub.upsert.await_args_list[0].args[0].points[0]
        assert dict(point.metadata)["content_hash"] == _current_hash(ENTRIES[0])

    @pytest.mark.asyncio
    async def test_one_failing_entry_does_not_stop_the_others(self) -> None:
        stub = _stub({})
        calls = {"n": 0}

        async def _flaky(_req: object, **_kw: object) -> object:
            calls["n"] += 1
            if calls["n"] == 1:
                raise ConnectionError("refused")
            return object()

        stub.upsert = AsyncMock(side_effect=_flaky)
        assert await _reindex(stub) == 1


class TestTheCapIsPartOfWhatAVectorIs:
    """Raising or lowering a collection's cap must make its stored vectors stale (AF-221).

    Until this block the cap lived in `vector-service`, two services downstream of whoever
    computed the hash — so the hash was taken over the FULL text and the cap was not part of a
    vector's identity at all. Changing it changed no hash, nothing looked stale, and the
    self-healing machinery this file tests would not have fired: the base would have stayed on
    the old cap silently and permanently while the code reported the new number.

    Stated as a behaviour of the staleness READER rather than as a property of the hash
    function, because "the hash changes" is trivially true of any input change; what matters is
    that the component which decides what to re-embed notices.
    """

    @pytest.mark.asyncio
    async def test_a_narrower_cap_makes_stored_entries_stale(self) -> None:
        long_entry = {
            "fqn": "p::knowledge/decision/long",
            "title": "A decision whose title is comfortably longer than a narrow cap would allow",
            "type": "decision",
            "content_hash": "c" * 64,
        }
        stored = {knowledge_point_id(long_entry["fqn"]): _current_hash(long_entry)}
        indexer = KnowledgeIndexer(channel_factory=lambda _host: AsyncMock())

        with patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)):
            before = (await indexer.stale_fqns(project_id="p", entries=[long_entry])).entries
        assert before == [], "the entry was stale before the cap even moved — fixture is wrong"

        with (
            patch.dict(
                "ai_council_shared.embedding_text._MAX_CHARS_BY_COLLECTION",
                {KNOWLEDGE_COLLECTION: 24},
                clear=False,
            ),
            patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)),
        ):
            after = (await indexer.stale_fqns(project_id="p", entries=[long_entry])).entries
        assert after == [long_entry["fqn"]], (
            "narrowing the cap left the stored vector looking current, so nothing would "
            "re-embed it — the vector would keep meaning the old amount of text forever"
        )

    @pytest.mark.asyncio
    async def test_another_collection_s_cap_changes_nothing_here(self) -> None:
        """The control: without it, "everything is stale whenever anyone edits the registry"
        passes the test above.

        ## A precision this deliberately gave up, named rather than left to be discovered

        The control this replaced asserted that a cap change too SMALL to touch an entry's
        text left that entry fresh — identity followed the text, not the number. That property
        cannot survive the fix it was written against: freshness is now decided from a
        `ListKnowledge` row, and a row carries no body, so nothing at decision time can know
        whether a given entry's text reached the cap.

        The trade is one full re-embed on a cap change that would have spared the short
        entries, against a comparison that is correct every night rather than one night in a
        thousand. The cap has moved once in this project's history; the everyday case ran
        wrong for months (see `test_the_refresh_puts_the_body_back.py`).

        What must NOT happen is a restale on an edit that has nothing to do with this
        collection, and that is what this asserts.
        """
        short_entry = {
            "fqn": "p::knowledge/note/short",
            "title": "Short",
            "type": "note",
            "content_hash": "c" * 64,
        }
        stored = {knowledge_point_id(short_entry["fqn"]): _current_hash(short_entry)}
        indexer = KnowledgeIndexer(channel_factory=lambda _host: AsyncMock())

        with (
            patch.dict(
                "ai_council_shared.embedding_text._MAX_CHARS_BY_COLLECTION",
                {"some_other_collection": 400},
                clear=False,
            ),
            patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)),
        ):
            assert (
                await indexer.stale_fqns(project_id="p", entries=[short_entry])
            ).entries == []


class TestTheModelIsPartOfWhatAVectorIs:
    """Changing a collection's embedding MODEL must make its stored vectors stale (AF-270).

    The sibling class above is about the cap, and this is the same hole one level up — the
    larger half of it. A cap change at least altered the stored TEXT, so a hash over the text
    caught it once the writer capped first. A model change alters nothing a hash over the text
    can see: the same characters go in, a vector of the same width comes out, and it lands in
    the same collection with the same payload. Only every cosine it participates in becomes
    meaningless, and no part of the system was able to notice.

    That mattered because both re-index paths are hash-gated. `stale_fqns` would have returned
    the empty list, `reindex` would have done nothing, and `analysis_worker.storage` would have
    logged "N/N point(s) unchanged → skipped (no re-embed)" — three components reporting a
    healthy base that was entirely on the previous model.

    Stated, like the cap, as a behaviour of the staleness READER: "the hash changed" is trivial
    for any input change; that the thing deciding what to re-embed NOTICES is the property.
    """

    @pytest.mark.asyncio
    async def test_a_different_model_makes_every_stored_entry_stale(self) -> None:
        entry = {
            "fqn": "p::knowledge/decision/a",
            "title": "Why the gateway stays thin",
            "type": "decision",
            "content_hash": "c" * 64,
        }
        stored = {knowledge_point_id(entry["fqn"]): _current_hash(entry)}
        indexer = KnowledgeIndexer(channel_factory=lambda _host: AsyncMock())

        with patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)):
            before = (await indexer.stale_fqns(project_id="p", entries=[entry])).entries
        assert before == [], "the entry was stale before the model moved — fixture is wrong"

        with (
            patch.dict(
                "ai_council_shared.embedding_model._MODEL_BY_COLLECTION",
                {KNOWLEDGE_COLLECTION: MULTILINGUAL_E5_SMALL},
                clear=False,
            ),
            patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)),
        ):
            after = (await indexer.stale_fqns(project_id="p", entries=[entry])).entries
        assert after == [entry["fqn"]], (
            "swapping the embedding model left the stored vector looking current. Nothing "
            "would re-embed it, and every search would compare new-model queries against "
            "old-model documents — the failure with no symptom."
        )

    @pytest.mark.asyncio
    async def test_the_same_model_declared_twice_changes_nothing(self) -> None:
        """The control: identity follows what the model IS, not the act of naming one.

        Registering the collection's existing model explicitly must not restale the base.
        Without this, "every entry is stale whenever anyone touches the registry" would pass
        the test above — and on ~190 000 code points that is an hour of re-embedding bought
        by an edit that changed nothing.
        """
        entry = {
            "fqn": "p::knowledge/note/b",
            "title": "Hook latency measured",
            "type": "note",
            "content_hash": "c" * 64,
        }
        stored = {knowledge_point_id(entry["fqn"]): _current_hash(entry)}
        indexer = KnowledgeIndexer(channel_factory=lambda _host: AsyncMock())

        with (
            patch.dict(
                "ai_council_shared.embedding_model._MODEL_BY_COLLECTION",
                {KNOWLEDGE_COLLECTION: model_for(KNOWLEDGE_COLLECTION)},
                clear=False,
            ),
            patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)),
        ):
            assert (
                await indexer.stale_fqns(project_id="p", entries=[entry])
            ).entries == []

    @pytest.mark.asyncio
    async def test_a_changed_prefix_alone_is_enough_to_restale(self) -> None:
        """A model keeps its name and changes what it PUTS IN FRONT of a text.

        The narrow case that says the identity is the model's behaviour rather than its label.
        A corrected document prefix produces different vectors from the same checkpoint, and a
        base that kept the old ones would be silently half-migrated.
        """
        entry = {
            "fqn": "p::knowledge/note/c",
            "title": "Anything at all",
            "type": "note",
            "content_hash": "c" * 64,
        }
        stored = {knowledge_point_id(entry["fqn"]): _current_hash(entry)}
        current = model_for(KNOWLEDGE_COLLECTION)
        reprefixed = replace(current, document_prefix=current.document_prefix + "passage: ")
        indexer = KnowledgeIndexer(channel_factory=lambda _host: AsyncMock())

        with (
            patch.dict(
                "ai_council_shared.embedding_model._MODEL_BY_COLLECTION",
                {KNOWLEDGE_COLLECTION: reprefixed},
                clear=False,
            ),
            patch("rag_service.knowledge_index.VectorServiceStub", return_value=_stub(stored)),
        ):
            assert (
                await indexer.stale_fqns(project_id="p", entries=[entry])
            ).entries == [entry["fqn"]]


class TestThePointFormatIsPartOfWhatAVectorIs:
    """A change to what a point CONTAINS must restale it, even when the embedded text is identical.

    The cap and the model enter the key through `embedding_text_hash` because both change the
    text. `body_terms` does not — it is payload beside the text. So the day it was added, every
    stored point became wrong while every freshness key stayed right, and only entries whose
    bodies happened to be edited would ever have picked it up.

    That is the same silent half-migration AF-221 recorded for the cap, one field over, and the
    guard is the same: the format identity is part of the key.
    """

    @pytest.mark.asyncio
    async def test_a_format_bump_makes_every_stored_entry_stale(self) -> None:
        from rag_service import knowledge_index as ki

        stored = {knowledge_point_id(e["fqn"]): _current_hash(e) for e in ENTRIES}
        assert await _stale(_stub(stored)) == [], "fixture wrong — stale before anything moved"

        with patch.object(ki, "_POINT_FORMAT", "v3-something-else"):
            after = await _stale(_stub(stored))

        assert set(after) == {e["fqn"] for e in ENTRIES}, (
            "the point format moved and nothing noticed — the base would keep points that no "
            "longer hold what a reader expects, each correct by its own key"
        )

    @pytest.mark.asyncio
    async def test_the_same_format_declared_twice_changes_nothing(self) -> None:
        """The control: without it, "always stale" passes the test above."""
        from rag_service import knowledge_index as ki

        stored = {knowledge_point_id(e["fqn"]): _current_hash(e) for e in ENTRIES}

        with patch.object(ki, "_POINT_FORMAT", ki._POINT_FORMAT):
            assert await _stale(_stub(stored)) == []
