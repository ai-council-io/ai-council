from __future__ import annotations

import logging
import uuid
from typing import Any
from uuid import uuid4

from ai_council_shared.embedding_model import model_for
from ai_council_shared.identifier_tokens import (
    BODY_TERM_COUNTS_FIELD,
    SEARCH_PREFIXES_FIELD,
    SEARCH_TOKENS_FIELD,
    search_tokens,
    token_query_fields,
    tokenize_identifier,
)
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    Condition,
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchText,
    MatchValue,
    PointStruct,
    SetPayload,
    SetPayloadOperation,
    TextIndexParams,
    TextIndexType,
    TokenizerType,
    VectorParams,
)

from vector_service.config import settings

logger = logging.getLogger(__name__)

#: Where the generation pointers live (ADR-199): which physical collection serves each logical
#: collection name, and which model built it. A collection of this service, like every other here.
GENERATIONS_COLLECTION = "vector_generations"


#: How many rows to pull before ranking, as a multiple of what the caller asked for. Ranking the
#: first `limit` rows of an unordered scan ranks an arbitrary sample, so the window has to be
#: wider than the answer. Five is a bound on a budgeted call, not a measured optimum.
_TEXT_OVERFETCH = 5

#: …and an absolute ceiling, because a common token matches thousands of points and this call
#: sits inside a five-second budget.
_TEXT_OVERFETCH_CAP = 500

#: What a term in the TITLE is worth against a term used once in the body.
#:
#: A title names what an entry is about; a body mentions what it touches. The bonus is large
#: enough that any title hit outranks any body count seen in this corpus (the largest observed
#: is in the low hundreds) and it is deliberately a constant rather than a tuned weight — there
#: is no measurement behind a particular number, only behind the ORDER, and a fitted weight
#: would claim precision this has not earned.
_TITLE_HIT_BONUS = 1000.0


def _text_rank(row: dict[str, Any], routed: tuple[tuple[str, str], ...]) -> float:
    """How strongly one point answers the query, from what the point already carries.

    Two signals, both per-document, because a single-identifier query gives no others: corpus
    frequency is identical across every row of one query and cannot order them.

    * the term is in the TITLE — the entry is ABOUT it;
    * how often the body uses it — `body_term_counts`, written by the knowledge indexer.

    A row that carries neither scores zero and keeps its arbitrary place, which is honest: the
    filter matched it on something this function cannot see.
    """
    counts: dict[str, int] = {}
    for pair in str(row.get(BODY_TERM_COUNTS_FIELD) or "").split():
        term, _, raw = pair.rpartition(":")
        if term and raw.isdigit():
            for token in tokenize_identifier(term):
                counts[token] = max(counts.get(token, 0), int(raw))
    title_tokens = set(tokenize_identifier(str(row.get("title") or "")))

    score = 0.0
    for _field, token in routed:
        if token in title_tokens:
            score += _TITLE_HIT_BONUS
        score += float(counts.get(token, 0))
    return score


class VectorDimensionMismatchError(RuntimeError):
    """A live collection's vector width disagrees with the model that would write into it.

    Its own type rather than a bare RuntimeError so the servicer can map it to a status that
    says "this deployment is misconfigured" instead of "Qdrant had a problem" (AF-270).
    """



class QdrantRepository:
    """Repository for Qdrant vector store operations.

    Provides upsert, search, and collection management operations.
    Uses the async Qdrant client.
    """

    def __init__(self, client: AsyncQdrantClient | None = None) -> None:
        self._client = client

    async def connect(self) -> None:
        """Initialize the Qdrant client."""
        if self._client is None:
            self._client = AsyncQdrantClient(
                url=settings.qdrant_url,
                api_key=settings.qdrant_api_key,
                # qdrant-client expects ``int`` seconds; settings store
                # the timeout as ``float`` for env-knob ergonomics.
                timeout=int(settings.qdrant_timeout),
            )
        logger.info("Connected to Qdrant: %s", settings.qdrant_url)

    async def close(self) -> None:
        """Close the Qdrant client."""
        if self._client:
            await self._client.close()
            self._client = None
            logger.info("Qdrant connection closed")

    def _get_client(self) -> AsyncQdrantClient:
        """Get the client, verifying it is initialized."""
        if self._client is None:
            raise RuntimeError("Qdrant client not initialized. Call connect() first.")
        return self._client

    # --- generation pointers (ADR-199) -------------------------------------------------------------
    #
    # One point per logical collection in `GENERATIONS_COLLECTION`, owned by this service like every
    # other collection here. The vector is a single 1.0: Qdrant stores points, not rows, and the
    # payload is the whole record.

    async def read_generations(self) -> dict[str, dict[str, Any]]:
        """Every recorded pointer document, by logical collection (ADR-199).

        An absent pointer collection is "nothing recorded yet", the state before generations.
        """
        client = self._get_client()
        if not await client.collection_exists(GENERATIONS_COLLECTION):
            return {}
        points, _next = await client.scroll(
            collection_name=GENERATIONS_COLLECTION, limit=1_000, with_payload=True,
        )
        recorded: dict[str, dict[str, Any]] = {}
        for point in points:
            payload = dict(point.payload or {})
            collection = str(payload.get("collection") or "")
            if collection and payload.get("physical") and payload.get("model"):
                recorded[collection] = payload
        return recorded

    async def write_generation(self, payload: dict[str, Any], /) -> None:
        """Record one logical collection's pointer document — one point, one write, replacing the
        previous one (the id is derived from the logical name)."""
        client = self._get_client()
        if not await client.collection_exists(GENERATIONS_COLLECTION):
            try:
                await client.create_collection(
                    collection_name=GENERATIONS_COLLECTION,
                    vectors_config=VectorParams(size=1, distance=Distance.COSINE),
                )
            except UnexpectedResponse as exc:
                if exc.status_code != 409:  # a concurrent create is the same collection
                    raise
        await client.upsert(
            collection_name=GENERATIONS_COLLECTION,
            points=[PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"vector-generation:{payload['collection']}")),
                vector=[1.0],
                payload=payload,
            )],
            wait=True,
        )

    async def scroll_payloads(
        self, collection_name: str, *, limit: int, offset: str = "",
    ) -> tuple[list[tuple[str, dict[str, Any]]], str]:
        """ONE page of a collection's points with their whole payload — ``(id, payload)`` each — and
        the cursor ("" = exhausted). No vectors: a move re-embeds the text, it never copies a vector
        from one model's space into another's. A collection that does not exist is an empty page."""
        client = self._get_client()
        if not await client.collection_exists(collection_name):
            return [], ""
        records, next_offset = await client.scroll(
            collection_name=collection_name,
            with_payload=True,
            with_vectors=False,
            limit=limit,
            offset=offset or None,
        )
        page = [(str(record.id), dict(record.payload or {})) for record in records]
        return page, "" if next_offset is None else str(next_offset)

    async def count_points(self, collection_name: str) -> int:
        """Exactly how many points ``collection_name`` holds; 0 for a collection that does not exist."""
        client = self._get_client()
        if not await client.collection_exists(collection_name):
            return 0
        return int((await client.count(collection_name, exact=True)).count)

    async def payloads(self, collection_name: str, point_ids: list[str]) -> dict[str, dict[str, Any]]:
        """The payload of each of ``point_ids`` that the collection holds; the absent are absent."""
        if not point_ids:
            return {}
        client = self._get_client()
        if not await client.collection_exists(collection_name):
            return {}
        records = await client.retrieve(
            collection_name=collection_name, ids=list(point_ids), with_vectors=False, with_payload=True,
        )
        return {str(record.id): dict(record.payload or {}) for record in records}

    async def collection_exists(self, name: str, /) -> bool:
        """Whether Qdrant holds a collection called ``name``."""
        return bool(await self._get_client().collection_exists(name))

    async def ping(self) -> None:
        """List the collections; raise with what Qdrant answered when it does not answer.

        The one check of "does Qdrant answer": readiness asks it through `check_connectivity`,
        the datastore probe on /metrics (`ai_council_shared.datastore_probe`) directly, so the
        cause reaches its log.
        """
        if await self._get_client().get_collections() is None:
            raise RuntimeError("Qdrant answered the collection listing with nothing")

    async def check_connectivity(self) -> bool:
        """Check Qdrant availability."""
        try:
            await self.ping()
        except Exception:
            logger.exception("Failed to check Qdrant connectivity")
            return False
        return True

    async def ensure_collection(
        self,
        collection_name: str,
        vector_size: int | None = None,
        distance: Distance = Distance.COSINE,
        model_name: str = "",
    ) -> None:
        """Create a collection if it does not exist, and refuse to use a mismatched one.

        Args:
            collection_name: Collection name
            vector_size: Vector dimensionality. Defaults to what the collection's model
                produces (`ai_council_shared.embedding_model`).
            distance: Distance metric
            model_name: The model of the generation being ensured (ADR-199), named in a refusal.
                Defaults to the collection's registered model.

        ## Why the size of an EXISTING collection is checked (AF-270)

        This used to be create-if-absent and nothing else, and there is no `recreate_collection`
        anywhere in this repository — so a collection created at 384 dims stayed 384 dims no
        matter what the code believed. Moving to a model of another width would then produce
        the worst failure shape this system has: every `Upsert` rejected by Qdrant with a 400,
        `analysis_worker.storage` catching it as best-effort and logging a warning, and the
        analysis **reporting success having written zero vectors** while search kept answering
        from the old model's vectors at the old model's cosines.

        Nothing about that is visible from the outside: the collection is the right name, the
        points are the right count, the payloads are right. So the mismatch is refused HERE,
        loudly, naming both numbers — the check costs one `get_collection` per collection per
        process (the servicer caches which ones it has ensured) and it converts a silent,
        permanent data defect into a container that says what is wrong with it.

        Reconciling automatically is deliberately NOT done: the only reconciliation possible is
        dropping the collection and rebuilding it from the graph, and a service that silently
        deletes a collection on startup because a constant changed is a worse failure than the
        one being fixed. Re-dimensioning is an operator action.

        ## THE OPERATOR ACTION AND ITS MEANS — `scripts/qdrant_redimension.py` (AF-273)

        This paragraph twice said something untrue about the operator's options, in opposite
        directions, and both are worth keeping because the second was caused by fixing the first.

            until 2026-08-27   "an operator action WITH A RUNBOOK" — there was no runbook, so
                               the sentence read as a pointer and sent the reader looking for a
                               document that did not exist.
            on 2026-08-27      corrected to "no tool exists for either half yet", measured:
                               DeleteCollection had ZERO callers anywhere, and "rebuild from the
                               graph" was not one recipe but two. Control for that grep:
                               `remove_knowledge_entries`, a sibling capability, IS found in
                               api-gateway, so the search discriminated.
            since 2026-08-27   the tool was built, and the refusal above still denied it. A
                               message about the reader's options is a claim that ages, and it
                               ages hardest right after somebody removes the limit it names.

        The means now exist. `scripts/qdrant_redimension.py status` reports every collection's
        live width against the width its model produces, and prints, per mismatched collection,
        the drop command and WHAT REBUILDS THAT COLLECTION — which is still two recipes, because
        code_elements / architecture / quality are written by the analysis pipeline while
        architecture_insights is written by `rag_service.knowledge_index`.

        The rebuild needs no tool at all, and that is why this one is small: a MISSING point is
        counted stale on both sides (`stale_fqns` treats an absent hash as stale;
        `_store_vectors` under full_sync compares against `None` for an absent point), so
        content returns on the next sweep or the next analysis without anybody asking it to.
        Only the drop was missing.
        """
        client = self._get_client()
        size = vector_size or model_for(collection_name).dim

        collections = await client.get_collections()
        existing_names = {c.name for c in collections.collections}

        if collection_name not in existing_names:
            try:
                await client.create_collection(
                    collection_name=collection_name,
                    vectors_config=VectorParams(
                        size=size,
                        distance=distance,
                    ),
                )
                logger.info("Collection '%s' created (size=%d)", collection_name, size)
            except UnexpectedResponse as exc:
                if exc.status_code == 409:
                    # Concurrent create — collection already exists, safe to ignore
                    logger.debug("Collection '%s' already exists (concurrent create)", collection_name)
                else:
                    raise
        else:
            await self._refuse_a_mismatched_collection(
                collection_name, size, model_name or model_for(collection_name).name,
            )

        # Outside the branch on purpose. Every collection here predates the text index, so
        # indexing only what this call CREATED would leave every existing collection —
        # 187 640 points on the development stand — permanently unindexed, while the code
        # above reads as if indexing were handled.
        await self.ensure_text_index(collection_name)

    async def _refuse_a_mismatched_collection(
        self, collection_name: str, size: int, model_name: str,
    ) -> None:
        """Raise when a live collection's vector width is not the one this model produces.

        A width that cannot be READ is not a mismatch: an unreadable config is a Qdrant
        problem, and turning it into "your model is wrong" would send the reader after the
        wrong thing. It is logged and allowed through, where the upsert reports the real fault.
        """
        client = self._get_client()
        try:
            info = await client.get_collection(collection_name)
            vectors = info.config.params.vectors
            live = getattr(vectors, "size", None)
        except Exception:
            logger.warning(
                "Could not read the vector width of collection '%s' — proceeding; an upsert "
                "will report the real fault", collection_name, exc_info=True,
            )
            return

        if live is None or int(live) == size:
            return

        message = (
            f"Collection '{collection_name}' stores {int(live)}-dimensional vectors but "
            f"{model_name} produces {size}. Every write would be rejected "
            f"by Qdrant and swallowed as best-effort, so the analysis would report success "
            f"having stored nothing. Re-dimensioning means dropping this collection and letting "
            f"it rebuild — an operator action, not a startup side effect. "
            f"Next step: run `uv run python scripts/qdrant_redimension.py status`. It names what "
            f"rebuilds THIS collection and prints the drop command for it, and it refuses to drop "
            f"a collection whose width is already right. The drop costs nothing that was not "
            f"already lost: a model change folds model.identity into every content hash, so every "
            f"vector here is stale by construction. To restore service WITHOUT a rebuild instead, "
            f"revert the model change."
        )
        logger.error(message)
        raise VectorDimensionMismatchError(message)

    async def ensure_text_index(self, collection_name: str) -> None:
        """Create the payload text index over identifier tokens (AM-13.1.b).

        The configuration was settled by probing the real Qdrant, and both values are
        load-bearing:

        * **whitespace tokenizer** — splitting is `tokenize_identifier`'s job (it is what
          keeps `HTTPServer` from becoming five letters). Whitespace is the one tokenizer
          that cannot re-split what it is given, so the two halves compose instead of
          fighting.
        * **min_token_len=1** — the knob deletes whole tokens rather than short prefixes, and
          it deletes them from the QUERY as well. At 3, `id` left the index entirely and
          `user id` matched MORE points than `getUserById`, because the dropped term widened
          the query. A silently widening query is worse than a miss.

        ## Two indexes, because the decided rule needs two tokenizers

        A SHORT query token must match exactly (`id` is a word, not a stem) while a LONG one
        must match as a prefix (`repo` → `repository`, AM-13.1.b). Qdrant allows one index per
        field and `min_token_len` cannot express the split — measured: it deletes whole tokens
        from the QUERY as well, so `user id` became `user` and returned more rows than asked.

        So the same token string is indexed twice, and `token_query_fields` routes each query
        token to the field whose tokenizer is right for it. The cost is one duplicated payload
        field (~40 chars per point) and a prefix index that stores prefixes from length 3 up.

        Idempotent: it runs on every collection touch, so an existing index is the normal
        case, not an error. A non-409 failure is raised — an absent index turns every text
        search into an empty result, which reads exactly like "nothing matches".
        """
        client = self._get_client()
        for field, tokenizer, min_len in (
            (SEARCH_TOKENS_FIELD, TokenizerType.WHITESPACE, 1),
            # From 3 up: shorter prefixes would only be reachable by a query token this design
            # never sends to this field, so storing them is pure index size.
            (SEARCH_PREFIXES_FIELD, TokenizerType.PREFIX, 3),
        ):
            try:
                await client.create_payload_index(
                    collection_name=collection_name,
                    field_name=field,
                    field_schema=TextIndexParams(
                        type=TextIndexType.TEXT,
                        tokenizer=tokenizer,
                        min_token_len=min_len,
                        lowercase=True,
                    ),
                )
            except UnexpectedResponse as exc:
                if exc.status_code == 409:
                    logger.debug(
                        "Text index on '%s.%s' already exists", collection_name, field,
                    )
                else:
                    raise

    async def text_search(
        self,
        collection_name: str,
        query: str,
        project_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Find points whose identifier contains every word of the query.

        The query goes through the same `tokenize_identifier` the writer used, so `getUserById`
        typed as a query reaches the postings the writer produced. Skipping that would leave
        the written field and the searched field two vocabularies sharing a name.

        Every token is a separate ANDed condition — measured: `user id` returns the entities
        carrying both words and not those carrying one. Token order therefore carries nothing.

        The prefix rule of AM-13.1.b lives in `token_query_fields`: a token of three characters
        or more is matched against the prefix-tokenized field (`repo` → `repository`), a shorter
        one against the exact-token field (`id` is a word, and `re` must not expand).

        An empty query returns nothing rather than the whole collection: a `MatchText` with no
        tokens matches every point, which would answer a typo with 187 640 rows.
        """
        routed = token_query_fields(query)
        if not routed:
            logger.debug("text_search: no tokens in query %r, returning nothing", query)
            return []

        # One condition per token, ANDed: every word of the query must match. The FIELD carries
        # the prefix rule — long tokens go to the prefix-tokenized field, short ones to the
        # exact-token field — so `repo` reaches `repository` while `re` cannot reach anything.
        conditions: list[Condition] = [
            FieldCondition(key=field, match=MatchText(text=token))
            for field, token in routed
        ]
        if project_id:
            # Collections are shared between projects, so an unscoped text search would
            # serve another project's identifiers.
            conditions.append(
                FieldCondition(key="project_id", match=MatchValue(value=project_id)),
            )

        # Over-fetch, then RANK. `scroll` has no ordering of its own — it walks Qdrant's
        # internal layout — so a filter that matches thirty entries returns thirty in an
        # arbitrary order and the caller sees whichever the storage happened to hold first.
        #
        # Measured on the live stand when body identifiers first reached this surface: 0.900 of
        # entries became reachable by an identifier from their body, and R@1 stayed at 0.133
        # with a median rank of 8 among 20-50 equal matches. Being in the index and being
        # findable are different things the moment more than a handful of points match.
        #
        # Over-fetching first is not an optimisation: ranking the first `limit` rows of an
        # arbitrary order ranks an arbitrary sample. The multiplier is bounded because the
        # filter can match thousands and this is a budgeted call.
        client = self._get_client()
        records, _ = await client.scroll(
            collection_name=collection_name,
            scroll_filter=Filter(must=conditions),
            limit=min(limit * _TEXT_OVERFETCH, _TEXT_OVERFETCH_CAP),
            with_payload=True,
            with_vectors=False,
        )
        rows = [{"id": str(record.id), **(record.payload or {})} for record in records]
        rows.sort(key=lambda row: -_text_rank(row, routed))
        return rows[:limit]

    async def backfill_search_tokens(
        self,
        collection_name: str,
        batch_size: int = 512,
    ) -> dict[str, int]:
        """Fill the token field on points written before the index existed.

        The derivation reads a field the payload already carries, so this adds no information
        — it only makes what is already stored searchable. Two properties matter at this
        scale:

        * **A whole page goes in one request.** Per-point writes would be one round trip per
          point, and this collection holds 187 640.
        * **A point already carrying the same value is skipped.** Ensuring re-runs on deploy,
          and rewriting unchanged payloads would make the no-op case the most expensive
          operation in the service.
        """
        client = self._get_client()
        counts = {"scanned": 0, "updated": 0, "skipped": 0, "untokenizable": 0}
        offset: Any = None

        while True:
            records, offset = await client.scroll(
                collection_name=collection_name,
                limit=batch_size,
                offset=offset,
                with_payload=True,
                with_vectors=False,
            )
            operations: list[SetPayloadOperation] = []
            for record in records:
                payload = record.payload or {}
                counts["scanned"] += 1
                tokens = search_tokens(payload)
                if not tokens:
                    # An empty token string would occupy the index with nothing in it.
                    counts["untokenizable"] += 1
                    continue
                if (
                    payload.get(SEARCH_TOKENS_FIELD) == tokens
                    and payload.get(SEARCH_PREFIXES_FIELD) == tokens
                ):
                    counts["skipped"] += 1
                    continue
                operations.append(
                    SetPayloadOperation(
                        set_payload=SetPayload(
                            # Both fields, same string: one index matches whole tokens, the
                            # other prefixes. A point carrying only the first is invisible to
                            # every query token of three characters or more.
                            payload={
                                SEARCH_TOKENS_FIELD: tokens,
                                SEARCH_PREFIXES_FIELD: tokens,
                            },
                            points=[record.id],
                        ),
                    ),
                )

            if operations:
                await client.batch_update_points(
                    collection_name=collection_name,
                    update_operations=operations,
                    wait=False,
                )
                counts["updated"] += len(operations)

            if offset is None:
                break

        logger.info("backfill_search_tokens('%s'): %s", collection_name, counts)
        return counts

    async def upsert(
        self,
        collection_name: str,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        ids: list[str] | None = None,
    ) -> int:
        """Insert or update points in a collection.

        Args:
            collection_name: Collection name
            vectors: List of embedding vectors
            payloads: List of metadata for each vector
            ids: List of identifiers (auto-generated if not provided)

        Returns:
            Number of processed points
        """
        client = self._get_client()
        point_ids = ids or [str(uuid4()) for _ in vectors]

        points = [
            PointStruct(
                id=pid,
                vector=vector,
                payload=payload,
            )
            for pid, vector, payload in zip(point_ids, vectors, payloads, strict=False)
        ]

        await client.upsert(
            collection_name=collection_name,
            points=points,
            wait=False,
        )
        logger.debug("Upserted %d points into collection '%s'", len(points), collection_name)
        return len(points)

    async def search(
        self,
        collection_name: str,
        query_vector: list[float],
        limit: int | None = None,
        filter_conditions: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Search for nearest neighbors by vector.

        No similarity floor is applied here (ADR-199): a floor is a number on one model's scale,
        and the caller applies it to the answer by the model the answer names.

        Args:
            collection_name: Collection name
            query_vector: Query vector
            limit: Maximum number of results
            filter_conditions: Filters on payload fields

        Returns:
            List of results with payload and score
        """
        client = self._get_client()
        search_limit = limit or settings.default_search_limit

        # Build filter
        qdrant_filter: Filter | None = None
        if filter_conditions:
            # ``Filter.must`` is typed as ``Condition | List[Condition] | None``
            # — the variant list-typing is wider than ``list[FieldCondition]``,
            # so cast the homogeneous list at the boundary.
            must_conditions: list[Condition] = [
                FieldCondition(key=key, match=MatchValue(value=value))
                for key, value in filter_conditions.items()
            ]
            qdrant_filter = Filter(must=must_conditions)

        try:
            response = await client.query_points(
                collection_name=collection_name,
                query=query_vector,
                limit=search_limit,
                query_filter=qdrant_filter,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                logger.warning(
                    "Collection '%s' not found, returning empty results",
                    collection_name,
                )
                return []
            raise

        return [
            {
                "id": str(hit.id),
                "score": hit.score,
                **(hit.payload or {}),
            }
            for hit in response.points
        ]

    async def search_by_point_id(
        self,
        collection_name: str,
        point_id: str,
        limit: int | None = None,
        filter_conditions: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Search for nearest neighbors of an already-stored point.

        Skips embedding entirely — Qdrant uses the stored vector keyed
        by ``point_id`` as the query vector.

        Returns the same shape as :meth:`search`. The point itself is NOT among the results —
        Qdrant excludes the query point from its own neighbours; whether a point exists is asked
        with `BulkFetchVectors` (pinned against a real Qdrant by
        `tests/integration/test_a_point_s_neighbours_never_include_the_point_qdrant.py`).
        """
        from qdrant_client.models import NearestQuery

        client = self._get_client()
        search_limit = limit or settings.default_search_limit

        qdrant_filter: Filter | None = None
        if filter_conditions:
            must_conditions: list[Condition] = [
                FieldCondition(key=key, match=MatchValue(value=value))
                for key, value in filter_conditions.items()
            ]
            qdrant_filter = Filter(must=must_conditions)

        try:
            response = await client.query_points(
                collection_name=collection_name,
                query=NearestQuery(nearest=point_id),
                limit=search_limit,
                query_filter=qdrant_filter,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                logger.warning(
                    "Collection '%s' not found, returning empty results",
                    collection_name,
                )
                return []
            raise

        return [
            {
                "id": str(hit.id),
                "score": hit.score,
                **(hit.payload or {}),
            }
            for hit in response.points
        ]

    async def bulk_fetch_vectors(
        self,
        collection_name: str,
        point_ids: list[str],
    ) -> list[dict[str, Any]]:
        """Retrieve stored vectors and payloads for a list of point ids.

        Skips embedding entirely. Missing points are silently dropped —
        callers can detect them by diffing the request and response id sets.
        Returns a list of dicts: ``{"id", "vector", **payload}``.
        """
        if not point_ids:
            return []

        client = self._get_client()
        try:
            records = await client.retrieve(
                collection_name=collection_name,
                ids=list(point_ids),
                with_vectors=True,
                with_payload=True,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                logger.warning(
                    "Collection '%s' not found, returning empty bulk-fetch",
                    collection_name,
                )
                return []
            raise

        results: list[dict[str, Any]] = []
        for r in records:
            vector = r.vector
            # qdrant-client may return either a list[float] (dense) or
            # a dict[str, list[float]] (named vectors). We only use
            # single-vector collections, so unwrap the dict if needed.
            if isinstance(vector, dict):
                vector = next(iter(vector.values())) if vector else []
            results.append({
                "id": str(r.id),
                "vector": list(vector) if vector else [],
                **(r.payload or {}),
            })
        return results

    async def list_point_hashes(
        self,
        collection_name: str,
        project_id: str,
        labels: list[str],
        *,
        limit: int,
        offset: str = "",
    ) -> tuple[dict[str, str], str]:
        """Return ONE page of ``{point_id: content_hash}`` plus the cursor.

        Payload-only scroll (no vectors). ``labels`` scopes the scan to a
        layer's node labels so a shared collection isn't over-read.
        Missing/legacy points report an empty hash (treated as "changed" by
        the caller).

        Paginated: at most ``limit`` points per call; the returned cursor
        (Qdrant's ``next_page_offset`` point id, "" = exhausted) goes back in
        as ``offset``. Aggregating the whole project into one response put
        every point hash in a single gRPC message — the same unbounded-unary
        failure class as the vectorize-read truncation.
        """
        client = self._get_client()
        collections = await client.get_collections()
        if collection_name not in {c.name for c in collections.collections}:
            return {}, ""

        must: list[Condition] = [
            FieldCondition(key="project_id", match=MatchValue(value=project_id)),
        ]
        if labels:
            must.append(FieldCondition(key="label", match=MatchAny(any=list(labels))))
        scroll_filter = Filter(must=must)

        records, next_offset = await client.scroll(
            collection_name=collection_name,
            scroll_filter=scroll_filter,
            with_payload=["content_hash"],
            with_vectors=False,
            limit=limit,
            offset=offset or None,
        )
        out = {
            str(r.id): (r.payload or {}).get("content_hash", "")
            for r in records
        }
        return out, "" if next_offset is None else str(next_offset)

    async def scroll_points(
        self, collection_name: str, *, limit: int, offset: str = "",
    ) -> tuple[list[tuple[str, str, str, str]], str]:
        """ONE page of every point of a collection — ``(id, fqn, project_id, label)`` each — plus
        the cursor (Qdrant's ``next_page_offset`` point id, "" = exhausted).

        Payload-only, three keys, no vectors, no filter: the index reconcile (ADR-191) must see
        every stored point, and the payload it needs to judge one is its FQN and whose it is. A
        collection that does not exist is an empty page, not an error — there is nothing to judge.
        """
        client = self._get_client()
        collections = await client.get_collections()
        if collection_name not in {c.name for c in collections.collections}:
            return [], ""
        records, next_offset = await client.scroll(
            collection_name=collection_name,
            with_payload=["fqn", "project_id", "label"],
            with_vectors=False,
            limit=limit,
            offset=offset or None,
        )
        page = [
            (
                str(record.id),
                str((record.payload or {}).get("fqn") or ""),
                str((record.payload or {}).get("project_id") or ""),
                str((record.payload or {}).get("label") or ""),
            )
            for record in records
        ]
        return page, "" if next_offset is None else str(next_offset)

    async def delete_collection(self, collection_name: str) -> bool:
        """Delete a collection.

        Args:
            collection_name: Name of the collection to delete

        Returns:
            True if the collection was deleted
        """
        client = self._get_client()
        result = await client.delete_collection(collection_name=collection_name)
        logger.info("Collection '%s' deleted", collection_name)
        return result

    async def delete_points(
        self, collection_name: str, point_ids: list[str],
    ) -> int:
        """Delete specific points by their IDs from a collection.

        Safe to call with IDs that don't exist — Qdrant treats them as no-ops.

        Args:
            collection_name: Collection name
            point_ids: List of point IDs to delete

        Returns:
            Number of points that ACTUALLY existed and were removed — not the
            number of ids submitted. Qdrant's ``delete`` reports no count, so the
            ids are looked up first; ``delete_by_project`` below already pays for
            the same honesty with a count before/after, and this call can be exact
            rather than estimated because it knows the ids it is removing.

            The distinction is the whole value of the number. A maintenance sweep
            resubmits its entire retired set on every run, so a count of SUBMITTED
            ids is a constant: it reported "dropped 161" on the run that removed
            108 and again on the next run, which removed none. That is the one
            axis such a sweep exists to demonstrate — that it converges — and the
            metric was incapable of ever showing it (AF-320).

            What it still cannot see: a point another writer re-creates between the
            lookup and the delete. That is a genuinely concurrent state and no
            single count describes it; the sweep is idempotent, so the next run
            reports it (AF-323).
        """
        if not point_ids:
            return 0

        client = self._get_client()

        # Guard: skip if collection does not exist
        collections = await client.get_collections()
        existing = {c.name for c in collections.collections}
        if collection_name not in existing:
            logger.debug(
                "Collection '%s' does not exist, skipping delete_points",
                collection_name,
            )
            return 0

        from qdrant_client.models import ExtendedPointId, PointIdsList

        # ``PointIdsList.points`` is typed as ``list[ExtendedPointId]``
        # which is ``str | int | UUID``; the call site passes plain str
        # ids — narrow with an explicit cast.
        ext_point_ids: list[ExtendedPointId] = list(point_ids)
        # Asked BEFORE the delete, and for the ids themselves rather than a count, so the
        # answer survives `wait=False`: the removal is asynchronous, and a count taken
        # afterwards reads a store that has not finished applying it. Measured on the live
        # install: two consecutive sweeps of the same 161 ids saw the collection fall by 43
        # and then by 65 — the same 108 points, split across the observation window.
        present = await client.retrieve(
            collection_name=collection_name,
            ids=ext_point_ids,
            with_payload=False,
            with_vectors=False,
        )
        # `wait=True`, and it is what makes the number above a RESULT rather than an
        # intention. Detached, the call returns before Qdrant has applied anything, so
        # "these ids existed a moment ago" is all that could honestly be claimed — a
        # removal that never landed would still be reported as done, which is the same
        # class of statement AF-320 was closed for, one step smaller. Applied, the count
        # of ids that existed IS the count removed.
        #
        # The cost is bounded and lands where it belongs: every caller of this method is
        # either a maintenance sweep or a person deleting one entry, and both would rather
        # wait than be told a number that was never true.
        await client.delete(
            collection_name=collection_name,
            points_selector=PointIdsList(points=ext_point_ids),
            wait=True,
        )
        logger.info(
            "Deleted %d of %d submitted points from '%s'",
            len(present), len(point_ids), collection_name,
        )
        return len(present)

    async def delete_by_project(
        self, collection_name: str, project_id: str,
    ) -> int:
        """Delete all points belonging to a project from a collection.

        Uses a filter on the ``project_id`` payload field.

        Returns:
            Number of deleted points (estimated via count before/after).
        """
        client = self._get_client()

        collections = await client.get_collections()
        existing = {c.name for c in collections.collections}
        if collection_name not in existing:
            return 0

        project_filter = Filter(
            must=[FieldCondition(key="project_id", match=MatchValue(value=project_id))],
        )

        # Count before deletion for reporting
        count_before = await client.count(
            collection_name=collection_name,
            count_filter=project_filter,
            exact=True,
        )
        deleted = count_before.count

        if deleted > 0:
            from qdrant_client.models import FilterSelector

            await client.delete(
                collection_name=collection_name,
                points_selector=FilterSelector(filter=project_filter),
            )
            logger.info(
                "Deleted %d points from '%s' for project '%s'",
                deleted, collection_name, project_id,
            )

        return deleted
