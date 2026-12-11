"""The Qdrant text index over identifier tokens (AM-13.1.b).

AM-13.1.a split names into words; this is the index that makes the split searchable, so
`user id` reaches `getUserById` without a substring scan.

## Why the whitespace tokenizer and `min_token_len=1`

Both were settled by measuring the real Qdrant in the container, not by reading docs. Four
combinations were probed with a control query that had to come back EMPTY (`xyzzy`):

| tokenizer  | min_token_len | `id`            | `user id`                        |
|------------|---------------|-----------------|----------------------------------|
| whitespace | 1             | 2 hits          | 1 hit  (`getUserById`)           |
| whitespace | 3             | **0 hits**      | 2 hits (`…ById`, `UserRepository`) |
| prefix     | 1             | 2 hits          | 1 hit                            |
| prefix     | 3             | **0 hits**      | 2 hits                           |

Two findings decided the configuration:

1. **`min_token_len` deletes whole tokens, not short prefixes** — at 3, `id` leaves the
   index entirely, which contradicts AM-13.1.a's conclusion that a token index needs no
   length bar (a whole-token match cannot hit inside another word).
2. **It deletes them from the QUERY as well** — so `user id` silently degenerates to `user`
   and returns MORE rows than the two-word query asked for. A dropped query term that
   widens the result is a precision loss disguised as a match, which is the worst of the
   four behaviours.

The `prefix` tokenizer would have given `dir` → `directory` for free, with no vocabulary at
all. It is rejected because it cannot express the decision this project actually took
(prefix expansion with a floor of 3 characters): at `min_token_len=1` it expands two-letter
tokens, which is the measured noise the decision rejected (621 links, `re` → `rework`), and
at 3 it triggers finding 2 above. So splitting stays in `tokenize_identifier`, whitespace
guarantees Qdrant cannot re-split it, and prefix expansion is a query-side choice, routed per token by
`token_query_fields` (AM-13.1.b) — a second index with the `prefix` tokenizer, decided and
measured after this file's first version.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from ai_council_shared.embedding_model import model_for
from ai_council_shared.identifier_tokens import (
    SEARCH_PREFIXES_FIELD,
    SEARCH_TOKENS_FIELD,
)
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import Record, TextIndexParams, TokenizerType
from vector_service.repository import QdrantRepository


def _client(existing: tuple[str, ...] = ()) -> AsyncMock:
    client = AsyncMock()
    collections = AsyncMock()
    collections.collections = [type("C", (), {"name": name})() for name in existing]
    client.get_collections = AsyncMock(return_value=collections)
    client.scroll = AsyncMock(return_value=([], None))
    # An existing collection is asked for its vector width now (AF-270), and a bare AsyncMock
    # answers `1` — `MagicMock.__int__` — which reads as a real 1-dimensional collection and
    # makes `ensure_collection` refuse. So the stand-in reports the width its model produces:
    # this file is about the text index, and a collection that disagrees with its model is a
    # different test, in test_a_mismatched_collection_is_refused.py.
    def _described(name: str) -> AsyncMock:
        info = AsyncMock()
        info.config.params.vectors.size = model_for(name).dim
        return info

    client.get_collection = AsyncMock(side_effect=lambda name, **_: _described(name))
    return client


def _repo(client: AsyncMock) -> QdrantRepository:
    return QdrantRepository(client=client)  # type: ignore[arg-type]


def _record(pid: int, payload: dict[str, Any]) -> Record:
    return Record(id=pid, payload=payload, vector=None)


def _index_calls(client: AsyncMock) -> dict[str, TextIndexParams]:
    """The index configuration per field, from the calls the repository actually made."""
    return {
        call.kwargs["field_name"]: call.kwargs["field_schema"]
        for call in client.create_payload_index.await_args_list
    }


class TestTheIndexIsCreatedWithTheMeasuredConfiguration:
    """Two indexes over the same token string, because the decided rule needs two tokenizers.

    A SHORT query token must match exactly (`id` is a word, not a stem); a LONG one must match
    as a prefix (`repo` → `repository`). Qdrant allows one index per field, and `min_token_len`
    cannot express the split — it deletes whole tokens from the QUERY as well.
    """

    @pytest.mark.asyncio
    async def test_the_exact_field_uses_whitespace_and_keeps_every_token(self) -> None:
        """Splitting belongs to `tokenize_identifier`; whitespace is the one tokenizer that
        cannot undo it. `word` would re-split on its own rules and shred the acronym handling
        AM-13.1.a was built for. And at min_token_len 3, `id` would leave both the index and
        the query — the measured trap."""
        client = _client()
        await _repo(client).ensure_text_index("code_elements")

        params = _index_calls(client)[SEARCH_TOKENS_FIELD]
        assert isinstance(params, TextIndexParams)
        assert params.tokenizer == TokenizerType.WHITESPACE
        assert params.min_token_len == 1

    @pytest.mark.asyncio
    async def test_the_prefix_field_starts_at_the_decided_bar(self) -> None:
        """AM-13.1.b's bar of 3, now expressed where it can act: prefixes shorter than that are
        never queried, so storing them would be pure index size."""
        client = _client()
        await _repo(client).ensure_text_index("code_elements")

        params = _index_calls(client)[SEARCH_PREFIXES_FIELD]
        assert params.tokenizer == TokenizerType.PREFIX
        assert params.min_token_len == 3

    @pytest.mark.asyncio
    async def test_both_fields_are_indexed(self) -> None:
        """A point reachable through only one of them is invisible to half the query tokens."""
        client = _client()
        await _repo(client).ensure_text_index("code_elements")
        assert set(_index_calls(client)) == {SEARCH_TOKENS_FIELD, SEARCH_PREFIXES_FIELD}


class TestAnExistingCollectionGetsTheIndexToo:
    """The half-wired failure this pins: put the index creation inside the "collection is
    missing" branch and every collection that already exists — 187 640 points on this stand
    — stays unindexed forever, while the code reads as if indexing were handled."""

    @pytest.mark.asyncio
    async def test_ensure_collection_indexes_a_collection_it_did_not_create(self) -> None:
        client = _client(existing=("code_elements",))
        await _repo(client).ensure_collection("code_elements")

        client.create_collection.assert_not_awaited()
        assert client.create_payload_index.await_count == 2  # exact + prefix

    @pytest.mark.asyncio
    async def test_ensure_collection_indexes_a_collection_it_just_created(self) -> None:
        client = _client()
        await _repo(client).ensure_collection("fresh")
        client.create_collection.assert_awaited_once()
        assert client.create_payload_index.await_count == 2  # exact + prefix


class TestIndexingIsIdempotent:
    @pytest.mark.asyncio
    async def test_an_already_indexed_field_is_not_an_error(self) -> None:
        """Ensuring runs on every collection touch, so the second call is the normal case."""
        client = _client()
        client.create_payload_index = AsyncMock(
            side_effect=UnexpectedResponse(
                status_code=409, reason_phrase="Conflict", content=b"exists",
                headers=httpx.Headers({}),
            ),
        )
        await _repo(client).ensure_text_index("code_elements")

    @pytest.mark.asyncio
    async def test_a_real_failure_still_raises(self) -> None:
        """A 500 means the index does not exist and searches will silently return nothing —
        swallowing it would turn a broken index into an empty result set."""
        client = _client()
        client.create_payload_index = AsyncMock(
            side_effect=UnexpectedResponse(
                status_code=500, reason_phrase="Internal", content=b"broken",
                headers=httpx.Headers({}),
            ),
        )
        with pytest.raises(UnexpectedResponse):
            await _repo(client).ensure_text_index("code_elements")


class TestSearchingTheIndex:
    @pytest.mark.asyncio
    async def test_a_query_matches_on_the_token_field(self) -> None:
        client = _client()
        client.scroll = AsyncMock(return_value=(
            [_record(1, {"fqn": "a::x/getUserById", "name": "getUserById", "text": "def …"})],
            None,
        ))
        rows = await _repo(client).text_search("code_elements", "user id")

        # One ANDed condition per token, and the FIELD carries the prefix rule: `user` is long
        # enough to match as a prefix, `id` must match exactly (a two-letter token that expanded
        # would reintroduce the measured noise the bar excludes).
        routed = {
            (c.key, c.match.text)
            for c in client.scroll.await_args.kwargs["scroll_filter"].must
        }
        assert routed == {(SEARCH_PREFIXES_FIELD, "user"), (SEARCH_TOKENS_FIELD, "id")}
        assert rows[0]["fqn"] == "a::x/getUserById"
        assert rows[0]["name"] == "getUserById"

    @pytest.mark.asyncio
    async def test_the_query_is_tokenized_the_same_way_the_index_was(self) -> None:
        """`getUserById` typed as a query must reach the same postings the writer produced,
        or the field the writer filled and the field the reader searches are two different
        vocabularies that happen to share a name."""
        client = _client()
        await _repo(client).text_search("code_elements", "getUserById")
        routed = {
            (c.key, c.match.text)
            for c in client.scroll.await_args.kwargs["scroll_filter"].must
        }
        assert routed == {
            (SEARCH_TOKENS_FIELD, "by"),
            (SEARCH_PREFIXES_FIELD, "get"),
            (SEARCH_TOKENS_FIELD, "id"),
            (SEARCH_PREFIXES_FIELD, "user"),
        }

    @pytest.mark.asyncio
    async def test_a_project_scoped_query_filters_on_the_project(self) -> None:
        """Collections are shared between projects (`code_elements` holds four here), so an
        unscoped text search leaks another project's identifiers."""
        client = _client()
        await _repo(client).text_search("code_elements", "user", project_id="p-1")

        keys = {c.key for c in client.scroll.await_args.kwargs["scroll_filter"].must}
        assert keys == {SEARCH_PREFIXES_FIELD, "project_id"}

    @pytest.mark.asyncio
    async def test_an_empty_query_returns_nothing_rather_than_everything(self) -> None:
        """A `MatchText` with no tokens matches every point, which would answer a typo with
        the whole collection."""
        client = _client()
        assert await _repo(client).text_search("code_elements", "  ") == []
        client.scroll.assert_not_awaited()


class TestBackfillingExistingPoints:
    """The index answers only for points that carry the field, and 187 640 of them predate
    it. The derivation is pure and reads a field the payload already has, so a backfill adds
    no information — it only makes what is already stored searchable."""

    @pytest.mark.asyncio
    async def test_the_field_is_derived_from_the_name(self) -> None:
        client = _client()
        client.scroll = AsyncMock(side_effect=[
            ([_record(1, {"name": "getUserById"})], None),
        ])
        result = await _repo(client).backfill_search_tokens("code_elements")

        ops = client.batch_update_points.await_args.kwargs["update_operations"]
        # BOTH fields: a point carrying only the exact one is invisible to every query token of
        # three characters or more, which is most of them.
        assert ops[0].set_payload.payload == {
            SEARCH_TOKENS_FIELD: "by get id user",
            SEARCH_PREFIXES_FIELD: "by get id user",
        }
        assert ops[0].set_payload.points == [1]
        assert result["updated"] == 1

    @pytest.mark.asyncio
    async def test_a_point_that_already_carries_the_same_value_is_left_alone(self) -> None:
        """Ensuring is re-run on every deploy; rewriting 187 640 unchanged payloads each
        time would make a no-op the most expensive operation in the service."""
        client = _client()
        client.scroll = AsyncMock(side_effect=[
            ([_record(1, {
                "name": "getUserById",
                SEARCH_TOKENS_FIELD: "by get id user",
                SEARCH_PREFIXES_FIELD: "by get id user",
            })], None),
        ])
        result = await _repo(client).backfill_search_tokens("code_elements")

        client.batch_update_points.assert_not_awaited()
        assert result["updated"] == 0
        assert result["skipped"] == 1

    @pytest.mark.asyncio
    async def test_a_point_with_no_derivable_name_is_reported_not_written(self) -> None:
        """An empty token string would occupy the index with nothing in it."""
        client = _client()
        client.scroll = AsyncMock(side_effect=[([_record(1, {"text": "prose"})], None)])
        result = await _repo(client).backfill_search_tokens("code_elements")

        client.batch_update_points.assert_not_awaited()
        assert result["untokenizable"] == 1

    @pytest.mark.asyncio
    async def test_one_request_carries_a_whole_page(self) -> None:
        """187 640 points is 187 640 round trips if each payload goes on its own request."""
        client = _client()
        client.scroll = AsyncMock(side_effect=[
            ([_record(1, {"name": "First"}), _record(2, {"name": "Second"})], None),
        ])
        await _repo(client).backfill_search_tokens("code_elements")

        assert client.batch_update_points.await_count == 1
        assert len(client.batch_update_points.await_args.kwargs["update_operations"]) == 2

    @pytest.mark.asyncio
    async def test_every_page_is_visited(self) -> None:
        client = _client()
        client.scroll = AsyncMock(side_effect=[
            ([_record(1, {"name": "First"})], "cursor-2"),
            ([_record(2, {"name": "Second"})], None),
        ])
        result = await _repo(client).backfill_search_tokens("code_elements")
        assert result["updated"] == 2
        assert client.scroll.await_count == 2


class TestTheWriterFillsTheFieldWithoutBeingAsked:
    """The field is derived on the shared write path, not by each writer.

    A field the writers had to remember would be missing from whichever writer is added
    next, and the failure is silent: the text index simply never returns that point.
    """

    @pytest.mark.asyncio
    async def test_an_upserted_point_carries_its_tokens(self) -> None:
        from ai_council_proto.ai_council.common.v1 import Fqn
        from ai_council_proto.ai_council.vector.v1 import UpsertRequest, VectorPoint
        from vector_service.servicer import VectorServiceImpl

        repo = AsyncMock()
        embedder = AsyncMock()
        embedder.embed_documents_async = AsyncMock(return_value=[[0.1, 0.2]])
        servicer = VectorServiceImpl(repo, embedder)  # type: ignore[arg-type]

        await servicer.upsert(UpsertRequest(
            collection_name="code_elements",
            points=[VectorPoint(
                id="1",
                fqn=Fqn(value="p::python_class/x.UserRepository"),
                text="class UserRepository: …",
                metadata={"name": "UserRepository"},
            )],
        ))

        payload = repo.upsert.await_args.kwargs["payloads"][0]
        assert payload[SEARCH_TOKENS_FIELD] == "repository user"
        assert payload[SEARCH_PREFIXES_FIELD] == "repository user"

    @pytest.mark.asyncio
    async def test_a_point_with_nothing_derivable_gets_no_empty_field(self) -> None:
        from ai_council_proto.ai_council.common.v1 import Fqn
        from ai_council_proto.ai_council.vector.v1 import UpsertRequest, VectorPoint
        from vector_service.servicer import VectorServiceImpl

        repo = AsyncMock()
        embedder = AsyncMock()
        embedder.embed_documents_async = AsyncMock(return_value=[[0.1, 0.2]])
        servicer = VectorServiceImpl(repo, embedder)  # type: ignore[arg-type]

        await servicer.upsert(UpsertRequest(
            collection_name="c",
            points=[VectorPoint(id="1", fqn=Fqn(value=""), text="prose")],
        ))
        assert SEARCH_TOKENS_FIELD not in repo.upsert.await_args.kwargs["payloads"][0]


class TestTheRpcSurface:
    """AM-13.2 — the token path is reachable as its own RPC.

    A separate RPC rather than a flag on `Search`: the token path has no vector and no
    cosine, so `point_id` is meaningless for it. A flag
    would make every reader work out which fields are ignored in which mode, and that is the
    kind of contract whose misuse is silent.
    """

    @pytest.mark.asyncio
    async def test_the_query_and_project_reach_the_repository(self) -> None:
        from ai_council_proto.ai_council.vector.v1 import TextSearchRequest
        from vector_service.servicer import VectorServiceImpl

        repo = AsyncMock()
        repo.text_search = AsyncMock(return_value=[
            {"id": "1", "fqn": "p::python_class/x.UserRepository", "text": "class …",
             "name": "UserRepository"},
        ])
        servicer = VectorServiceImpl(repo, AsyncMock())  # type: ignore[arg-type]

        resp = await servicer.text_search(TextSearchRequest(
            collection_name="code_elements", query="user id", limit=5, project_id="p-1",
        ))

        kwargs = repo.text_search.await_args.kwargs
        assert kwargs["query"] == "user id"
        assert kwargs["project_id"] == "p-1"
        assert kwargs["limit"] == 5
        assert resp.results[0].fqn.value == "p::python_class/x.UserRepository"

    @pytest.mark.asyncio
    async def test_the_payload_travels_as_metadata_minus_the_reserved_keys(self) -> None:
        """`name` is what a caller ranks and renders, so it must survive the trip."""
        from ai_council_proto.ai_council.vector.v1 import TextSearchRequest
        from vector_service.servicer import VectorServiceImpl

        repo = AsyncMock()
        repo.text_search = AsyncMock(return_value=[
            {"id": "1", "fqn": "f", "text": "t", "name": "UserRepository",
             "file_path": "src/x.py"},
        ])
        servicer = VectorServiceImpl(repo, AsyncMock())  # type: ignore[arg-type]

        resp = await servicer.text_search(
            TextSearchRequest(collection_name="code_elements", query="user"),
        )
        assert resp.results[0].metadata["name"] == "UserRepository"
        assert resp.results[0].metadata["file_path"] == "src/x.py"
        assert "fqn" not in resp.results[0].metadata

    @pytest.mark.asyncio
    async def test_a_missing_collection_is_a_caller_fault_not_a_500(self) -> None:
        """The project's rule: a caller-fault gRPC status never falls through to INTERNAL."""
        import grpclib
        from ai_council_proto.ai_council.vector.v1 import TextSearchRequest
        from vector_service.servicer import VectorServiceImpl

        repo = AsyncMock()
        repo.text_search = AsyncMock(side_effect=UnexpectedResponse(
            status_code=404, reason_phrase="Not Found", content=b"",
            headers=httpx.Headers({}),
        ))
        servicer = VectorServiceImpl(repo, AsyncMock())  # type: ignore[arg-type]

        with pytest.raises(grpclib.GRPCError) as caught:
            await servicer.text_search(
                TextSearchRequest(collection_name="nope", query="user"),
            )
        assert caught.value.status == grpclib.const.Status.NOT_FOUND

    @pytest.mark.asyncio
    async def test_the_default_limit_is_applied_rather_than_zero(self) -> None:
        """betterproto sends an unset int32 as 0, and a limit of 0 returns nothing — the
        failure mode where a caller that omits the field silently gets an empty answer."""
        from ai_council_proto.ai_council.vector.v1 import TextSearchRequest
        from vector_service.servicer import VectorServiceImpl

        repo = AsyncMock()
        repo.text_search = AsyncMock(return_value=[])
        servicer = VectorServiceImpl(repo, AsyncMock())  # type: ignore[arg-type]

        await servicer.text_search(
            TextSearchRequest(collection_name="code_elements", query="user"),
        )
        assert repo.text_search.await_args.kwargs["limit"] > 0
