from __future__ import annotations

import logging
from typing import Any

import grpclib
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.vector.v1 import (
    BulkFetchVectorsRequest,
    BulkFetchVectorsResponse,
    CollectionGeneration,
    DeleteCollectionRequest,
    DeleteCollectionResponse,
    DeletePointsRequest,
    DeletePointsResponse,
    DeleteProjectDataRequest,
    DeleteProjectDataResponse,
    Embedding,
    EmbeddingSide,
    EmbedRequest,
    EmbedResponse,
    FetchedVector,
    GenerationMove,
    ListGenerationsRequest,
    ListGenerationsResponse,
    ListPointHashesRequest,
    ListPointHashesResponse,
    MoveFailure,
    ScrollPointsRequest,
    ScrollPointsResponse,
    SearchRequest,
    SearchResponse,
    SearchResult,
    TextSearchRequest,
    UpsertRequest,
    UpsertResponse,
    VectorPoint,
    VectorServiceBase,
)
from ai_council_shared.embedding_model import model_for
from ai_council_shared.identifier_tokens import (
    stamp_search_tokens,
)
from ai_council_shared.point_hashes import encode_point_hashes
from ai_council_shared.vector_scroll import PointRow, encode_point_rows
from grpclib.const import Status
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential

from vector_service.config import settings
from vector_service.embedder import Embedder
from vector_service.generations import Generation, Generations
from vector_service.repository import QdrantRepository

logger = logging.getLogger(__name__)


def _payload_with_tokens(point: VectorPoint) -> dict[str, Any]:
    """The point's payload plus its identifier tokens (AM-13.1.b).

    Derived HERE, on the write path every caller already goes through, rather than in each
    writer. A field the writers had to remember to fill would be missing from whichever one
    was added next, and the failure is invisible: the text index simply never returns that
    point. Same reasoning as `Correctness must not depend on a hand-maintained registry`.

    Absent when nothing is derivable, rather than empty: an empty token string would sit in
    the index carrying nothing.
    """
    payload: dict[str, Any] = {
        "fqn": point.fqn.value,
        "text": point.text,
        **dict(point.metadata),
    }
    # Both fields carry the same string; the two indexes over them implement the two halves
    # of the prefix rule (exact for short tokens, prefix for long ones). Stamped by one shared
    # function rather than assigned here, so no writer can fill one field and forget the other.
    return stamp_search_tokens(payload)


def _given_vectors(
    req: UpsertRequest, serving: Generation, building: Generation | None,
) -> list[list[float]] | None:
    """The vectors the request carries, when every point carries one and they can be stored as given.

    ``None`` when no point carries a vector: the ordinary writers, whose text the server embeds. A
    vector is a point in ONE model's space, so it is stored only when the request names that model
    and it is the model of the generation serving the collection, and never while a move builds a
    generation of another model (ADR-199), which could not take it. Anything else is a refusal that
    names itself, raised before anything is written. The exact copy of a project is the writer this
    exists for: an analysis point's text names its project, so embedding the copy's text again would
    give the copy other vectors than the original's.
    """
    carried = [p.embedding for p in req.points if p.embedding is not None]
    if not carried:
        return None
    if len(carried) != len(req.points):
        msg = (f"{len(carried)} of {len(req.points)} points carry a vector: a request carries one for every "
               "point or for none")
        raise grpclib.GRPCError(Status.INVALID_ARGUMENT, msg)
    if not req.embedding_model:
        msg = "the points carry vectors and embedding_model does not name the model they were computed with"
        raise grpclib.GRPCError(Status.INVALID_ARGUMENT, msg)
    if building is not None:
        msg = (
            f"collection {req.collection_name} is moving from {serving.model.name} to {building.model.name}: "
            "a given vector cannot be written to the generation being built — write it once the move has switched"
        )
        raise grpclib.GRPCError(Status.FAILED_PRECONDITION, msg)
    if req.embedding_model != serving.model.name:
        msg = (f"the vectors are of {req.embedding_model}; collection {req.collection_name} is served by "
               f"{serving.model.name}")
        raise grpclib.GRPCError(Status.FAILED_PRECONDITION, msg)
    for point, embedding in zip(req.points, carried, strict=True):
        if len(embedding.values) != serving.model.dim:
            msg = (f"point {point.id} carries {len(embedding.values)} values; {serving.model.name} vectors "
                   f"have {serving.model.dim}")
            raise grpclib.GRPCError(Status.INVALID_ARGUMENT, msg)
    return [list(embedding.values) for embedding in carried]


#: Page size when a `TextSearch` caller omits `limit` (AM-13.2). betterproto sends an unset
#: int32 as 0, and a limit of 0 returns nothing — so the default must live here, not in the
#: caller's memory.
_TEXT_SEARCH_LIMIT_DEFAULT = 20

# ``ListPointHashes`` page bounds. A page of 10k {uuid, sha256} pairs is
# ~1 MB on the wire — far below any transport threshold; the max cap keeps a
# buggy caller from requesting the old unbounded whole-project response.
_HASH_PAGE_SIZE_DEFAULT = 10_000
_HASH_PAGE_SIZE_MAX = 50_000
#: One reconcile page (ADR-191): its FQNs are judged by graph-service's VectorSources in one
#: request, whose bound is 5 000 FQNs — so the page must stay at or under it.
_SCROLL_PAGE_SIZE_DEFAULT = 1_000
_SCROLL_PAGE_SIZE_MAX = 5_000

# Transient exceptions worth retrying
_TRANSIENT_EXCEPTIONS = (
    ResponseHandlingException,
    ConnectionError,
    OSError,
)


def _is_retryable(exc: BaseException) -> bool:
    """Return True for transient failures that may succeed on retry."""
    if isinstance(exc, UnexpectedResponse):
        return exc.status_code in (408, 429, 503)
    return isinstance(exc, _TRANSIENT_EXCEPTIONS)


def _to_grpc_error(exc: Exception, operation: str) -> grpclib.GRPCError:
    """Map a Qdrant/transport exception to a gRPC error with proper status."""
    if isinstance(exc, UnexpectedResponse):
        if exc.status_code == 404:
            return grpclib.GRPCError(Status.NOT_FOUND, f"{operation}: collection not found")
        if exc.status_code in (408, 429, 503):
            return grpclib.GRPCError(
                Status.UNAVAILABLE, f"{operation}: Qdrant temporarily unavailable ({exc.status_code})",
            )
        return grpclib.GRPCError(Status.INTERNAL, f"{operation}: Qdrant error ({exc.status_code})")
    if isinstance(exc, _TRANSIENT_EXCEPTIONS):
        return grpclib.GRPCError(Status.UNAVAILABLE, f"{operation}: connection failed")
    return grpclib.GRPCError(Status.INTERNAL, f"{operation}: {exc}")


class VectorServiceImpl(VectorServiceBase):
    """gRPC implementation of VectorService (betterproto/grpclib)."""

    def __init__(
        self,
        repository: QdrantRepository,
        embedder: Embedder,
        generations: Generations | None = None,
    ) -> None:
        self._repo = repository
        self._embedder = embedder
        # Which physical collection serves a requested name, and which model built it (ADR-199).
        # Every handler reads it ONCE and uses the pair for the whole request, so a question is
        # never embedded by one model and compared against another's vectors. Unloaded — as in a
        # unit test that does not care — every name is served by itself on its registered model.
        self._generations = generations if generations is not None else Generations(repository)
        # Keyed by PHYSICAL collection: two generations of one name are two collections.
        self._ensured_collections: set[str] = set()

    async def embed(self, embed_request: EmbedRequest) -> EmbedResponse:
        """Raw vectors for texts whose side the CALLER declares.

        Unlike `Search` and `Upsert`, this RPC cannot infer the side from what it is doing —
        the caller might be embedding a question, a stored fragment, or (as `_check_intent`
        once did) both in one batch. So the side is a required field and an unset one is
        refused rather than defaulted: a default here would silently reproduce the symmetric
        call this whole change exists to remove, and the next caller would never learn.
        """
        # `==`, never `is`: betterproto keeps an explicitly-assigned enum field as the raw
        # int and only materialises the Enum member for a DEFAULTED field. So an identity
        # check is true exactly for the unset case and false for every caller that actually
        # declared a side — it would have routed every query down the document path while the
        # test for the default path stayed green.
        side = embed_request.side
        if side == EmbeddingSide.UNSPECIFIED:
            raise grpclib.GRPCError(
                Status.INVALID_ARGUMENT,
                "EmbedRequest.side is required: this model is asymmetric, so a query and a "
                "document are not the same call. Set EMBEDDING_SIDE_QUERY for text you are "
                "searching WITH, EMBEDDING_SIDE_DOCUMENT for text you are searching THROUGH.",
            )
        try:
            texts = list(embed_request.texts)
            # The serving generation's model: these vectors are compared against its points.
            model = self._generations.serving(embed_request.collection_name).model
            vectors = (
                await self._embedder.embed_queries_async(texts, embed_request.collection_name, model)
                if side == EmbeddingSide.QUERY
                else await self._embedder.embed_documents_async(
                    texts, embed_request.collection_name, model,
                )
            )
            embeddings = [Embedding(values=list(v)) for v in vectors]
            return EmbedResponse(embeddings=embeddings)
        except Exception as exc:
            logger.error("Embed failed: %s", exc)
            raise grpclib.GRPCError(Status.INTERNAL, f"Embedding failed: {exc}") from exc

    async def upsert(self, upsert_request: UpsertRequest) -> UpsertResponse:
        try:
            return await self._do_upsert(upsert_request)
        except grpclib.GRPCError as refusal:
            logger.warning("Upsert refused: collection=%s: %s", upsert_request.collection_name, refusal.message)
            raise
        except Exception as exc:
            logger.error(
                "Upsert failed: collection=%s, points=%d, error=%s",
                upsert_request.collection_name, len(upsert_request.points), exc,
            )
            raise _to_grpc_error(exc, "upsert") from exc

    @retry(
        stop=stop_after_attempt(settings.upsert_max_retries),
        wait=wait_exponential(
            multiplier=settings.upsert_retry_min_wait,
            max=settings.upsert_retry_max_wait,
        ),
        retry=retry_if_exception(_is_retryable),
        reraise=True,
    )
    async def _do_upsert(self, req: UpsertRequest) -> UpsertResponse:
        """Internal upsert with retry on transient failures.

        During a move (ADR-199) the points go to BOTH generations, each embedded by its own model:
        the one being built must not fall behind the one serving while it is built. Embedding happens
        before the lock; the two writes happen under it, so a move's page never interleaves with them.
        Points that carry their vector are stored with it (`_given_vectors`), into the serving
        generation only — a move refuses them.
        """
        serving = self._generations.serving(req.collection_name)
        building = self._generations.building(req.collection_name)
        given = _given_vectors(req, serving, building)
        targets = [serving] if building is None else [serving, building]
        for generation in targets:
            await self._ensure(generation)

        payloads = [_payload_with_tokens(p) for p in req.points]
        ids = [p.id for p in req.points] if req.points else None
        vectors = [given] if given is not None else await self._embed_documents(req, targets)
        async with self._generations.lock(req.collection_name):
            for generation, generation_vectors in zip(targets, vectors, strict=True):
                try:
                    await self._repo.upsert(
                        collection_name=generation.physical,
                        vectors=generation_vectors,
                        payloads=payloads,
                        ids=ids,
                    )
                except UnexpectedResponse as exc:
                    if exc.status_code == 404:
                        # Collection may have been dropped — invalidate cache so retry re-creates
                        self._ensured_collections.discard(generation.physical)
                    raise

        logger.info(
            "upsert: %d points into %s", len(req.points), " and ".join(f"'{g.physical}'" for g in targets),
        )
        return UpsertResponse()

    async def _embed_documents(self, req: UpsertRequest, targets: list[Generation]) -> list[list[list[float]]]:
        """The points' text embedded by each target generation's model. Stored text is the document
        side by construction — nothing here is searched WITH."""
        texts = [p.text for p in req.points]
        return [
            await self._embedder.embed_documents_async(texts, req.collection_name, generation.model)
            for generation in targets
        ]

    async def _ensure(self, generation: Generation) -> None:
        """Create ``generation``'s physical collection at its model's width, once per process."""
        if generation.physical in self._ensured_collections:
            return
        await self._repo.ensure_collection(
            generation.physical,
            vector_size=generation.model.dim,
            model_name=generation.model.name,
        )
        self._ensured_collections.add(generation.physical)

    def _written(self, collection: str) -> list[Generation]:
        """Every generation a removal must reach: the serving one, and the one being built."""
        building = self._generations.building(collection)
        serving = self._generations.serving(collection)
        return [serving] if building is None else [serving, building]

    async def search(self, search_request: SearchRequest) -> SearchResponse:
        try:
            req = search_request
            generation = self._generations.serving(req.collection_name)
            filter_conditions = dict(req.filter) if req.filter else None
            if req.point_id:
                # Nearest-by-id: reuse the stored vector, no ONNX inference.
                results = await self._repo.search_by_point_id(
                    collection_name=generation.physical,
                    point_id=req.point_id,
                    limit=req.limit or 10,
                    filter_conditions=filter_conditions,
                )
                query_label = f"point_id={req.point_id}"
            else:
                # A search text is the query side by construction, embedded by the model that
                # built the vectors it is about to be compared against.
                query_vector = await self._embedder.embed_query_async(
                    req.query_text, req.collection_name, generation.model,
                )
                results = await self._repo.search(
                    collection_name=generation.physical,
                    query_vector=query_vector,
                    limit=req.limit or 10,
                    filter_conditions=filter_conditions,
                )
                query_label = req.query_text[:50]
            search_results = [
                SearchResult(
                    id=str(r.get("id", "")),
                    fqn=Fqn(value=r.get("fqn", "")),
                    text=r.get("text", ""),
                    score=r.get("score", 0.0),
                    metadata={k: str(v) for k, v in r.items() if k not in ("id", "fqn", "text", "score")},
                )
                for r in results
            ]
            logger.debug("search: '%s' -> %d results", query_label, len(search_results))
            # The model travels with the cosines: a caller reads `score` on this scale only.
            return SearchResponse(results=search_results, model=generation.model.name)
        except Exception as exc:
            logger.error("Search failed: collection=%s, error=%s", search_request.collection_name, exc)
            raise _to_grpc_error(exc, "search") from exc

    async def text_search(
        self, text_search_request: TextSearchRequest,
    ) -> SearchResponse:
        """Find entities whose identifier contains every word of the query (AM-13.2).

        The path between literal `grep_code` and semantic `Search`: no embedding is computed
        and no vector is compared, so this is a payload-index filter rather than a ranking —
        every hit satisfies the query equally, and `score` stays 0.

        Its own RPC rather than a flag on `Search`, because `point_id` has no meaning without a
        vector, and a mode flag would leave every reader to work out which fields are ignored
        when.
        """
        req = text_search_request
        try:
            generation = self._generations.serving(req.collection_name)
            results = await self._repo.text_search(
                collection_name=generation.physical,
                query=req.query,
                project_id=req.project_id or None,
                # An unset int32 arrives as 0, and a limit of 0 returns nothing — a caller
                # that omits the field would silently get an empty answer instead of a page.
                limit=req.limit or _TEXT_SEARCH_LIMIT_DEFAULT,
            )
            return SearchResponse(results=[
                SearchResult(
                    id=str(row.get("id", "")),
                    fqn=Fqn(value=str(row.get("fqn", ""))),
                    text=str(row.get("text", "")),
                    # No score: a filter has no ranking to report, and inventing one would
                    # invite a caller to sort by it.
                    metadata={
                        k: str(v) for k, v in row.items()
                        if k not in ("id", "fqn", "text", "score")
                    },
                )
                for row in results
            ], model=generation.model.name)
        except Exception as exc:
            logger.error(
                "text_search failed: collection=%s, error=%s", req.collection_name, exc,
            )
            raise _to_grpc_error(exc, "text_search") from exc

    async def delete_collection(
        self, delete_collection_request: DeleteCollectionRequest
    ) -> DeleteCollectionResponse:
        try:
            collection = delete_collection_request.collection_name
            logger.info("delete_collection: %s", collection)
            async with self._generations.lock(collection):
                for generation in self._written(collection):
                    await self._repo.delete_collection(generation.physical)
            return DeleteCollectionResponse()
        except Exception as exc:
            logger.error("delete_collection failed: %s", exc)
            raise _to_grpc_error(exc, "delete_collection") from exc

    async def delete_points(
        self, delete_points_request: DeletePointsRequest,
    ) -> DeletePointsResponse:
        try:
            req = delete_points_request
            logger.info(
                "delete_points: collection=%s, count=%d",
                req.collection_name, len(req.point_ids),
            )
            # Under the lock and from both generations during a move, or a move's page written a
            # moment later would bring the point back into the generation being built.
            async with self._generations.lock(req.collection_name):
                deleted = [
                    await self._repo.delete_points(generation.physical, list(req.point_ids))
                    for generation in self._written(req.collection_name)
                ]
            return DeletePointsResponse(deleted_count=deleted[0])
        except Exception as exc:
            logger.error("delete_points failed: %s", exc)
            raise _to_grpc_error(exc, "delete_points") from exc

    async def bulk_fetch_vectors(
        self,
        bulk_fetch_vectors_request: BulkFetchVectorsRequest,
    ) -> BulkFetchVectorsResponse:
        try:
            req = bulk_fetch_vectors_request
            serving = self._generations.serving(req.collection_name)
            records = await self._repo.bulk_fetch_vectors(
                collection_name=serving.physical, point_ids=list(req.point_ids),
            )
            vectors = [
                FetchedVector(
                    id=str(r.get("id", "")),
                    fqn=Fqn(value=str(r.get("fqn", ""))),
                    vector=list(r.get("vector", [])),
                    metadata={
                        k: str(v)
                        for k, v in r.items()
                        if k not in ("id", "vector")
                    },
                )
                for r in records
            ]
            logger.debug(
                "bulk_fetch_vectors: collection=%s requested=%d returned=%d",
                req.collection_name, len(req.point_ids), len(vectors),
            )
            return BulkFetchVectorsResponse(vectors=vectors, model=serving.model.name)
        except Exception as exc:
            logger.error("bulk_fetch_vectors failed: %s", exc)
            raise _to_grpc_error(exc, "bulk_fetch_vectors") from exc

    async def list_point_hashes(
        self,
        list_point_hashes_request: ListPointHashesRequest,
    ) -> ListPointHashesResponse:
        try:
            req = list_point_hashes_request
            # Page size is caller-driven but clamped: 0 → default, and an
            # oversized request must not recreate the unbounded-unary
            # response this RPC is paginated to avoid.
            page_size = min(
                req.page_size or _HASH_PAGE_SIZE_DEFAULT, _HASH_PAGE_SIZE_MAX,
            )
            hashes, next_offset = await self._repo.list_point_hashes(
                # The generation built by the model a WRITER hashes with (ADR-199): during a move
                # that is the one being built, or every point would look stale to every writer.
                collection_name=self._generations.hashes_view(req.collection_name).physical,
                project_id=req.project_id,
                labels=list(req.labels),
                limit=page_size,
                offset=req.page_offset,
            )
            # One document for the page, not a message a point (ADR-219): the writer decodes it in its
            # event loop, ~53 us a message.
            return ListPointHashesResponse(
                hashes=encode_point_hashes(hashes), next_page_offset=next_offset,
            )
        except Exception as exc:
            logger.error("list_point_hashes failed: %s", exc)
            raise _to_grpc_error(exc, "list_point_hashes") from exc

    async def scroll_points(
        self, scroll_points_request: ScrollPointsRequest,
    ) -> ScrollPointsResponse:
        """One page of every point of a collection, for the index reconcile (ADR-191).

        What it does not do: filter. The reconcile must see each stored point — a project, label
        or payload filter would hide exactly the points whose source is gone. The page size is
        the caller's, clamped: 0 takes the default, and an oversized one must not recreate the
        unbounded response this RPC is paginated to avoid. The points travel as one document
        (`ai_council_shared.vector_scroll`): as messages, one page cost its reader 84.8 ms of parse.
        """
        try:
            req = scroll_points_request
            page_size = min(req.page_size or _SCROLL_PAGE_SIZE_DEFAULT, _SCROLL_PAGE_SIZE_MAX)
            points, next_offset = await self._repo.scroll_points(
                self._generations.serving(req.collection_name).physical,
                limit=page_size, offset=req.page_offset,
            )
            return ScrollPointsResponse(
                rows=encode_point_rows(
                    PointRow(id=point_id, fqn=fqn, project_id=project_id, label=label)
                    for point_id, fqn, project_id, label in points
                ),
                next_page_offset=next_offset,
            )
        except Exception as exc:
            logger.error("scroll_points failed: %s", exc)
            raise _to_grpc_error(exc, "scroll_points") from exc

    async def list_generations(
        self, list_generations_request: ListGenerationsRequest,
    ) -> ListGenerationsResponse:
        """Every logical collection's pointer, for the operator (ADR-199).

        A count that cannot be read is -1 rather than 0: "the store did not answer" and "the
        generation is empty" send an operator to different places.
        """
        del list_generations_request
        collections: list[CollectionGeneration] = []
        for pointer in self._generations.all():
            serving = pointer.serving
            try:
                points = await self._repo.count_points(serving.physical)
            except Exception:  # noqa: BLE001 — the view says it could not count, and the log why
                logger.warning("Counting '%s' failed", serving.physical, exc_info=True)
                points = -1
            one = CollectionGeneration(
                collection=serving.collection,
                physical=serving.physical,
                model=serving.model.name,
                registered_model=model_for(serving.collection).name,
                points=points,
                previous_physical=pointer.previous[0] if pointer.previous else "",
                previous_model=pointer.previous[1] if pointer.previous else "",
            )
            move = pointer.building
            if move is not None:
                one.building = GenerationMove(
                    physical=move.physical, model=move.model.name, stage=move.stage,
                    copied=move.copied, failed=move.failed,
                    failures=[MoveFailure(point_id=f.point_id, reason=f.reason) for f in move.failures],
                    last_error=move.last_error, started_at=move.started_at, updated_at=move.updated_at,
                )
            collections.append(one)
        return ListGenerationsResponse(collections=collections)

    async def delete_project_data(
        self, delete_project_data_request: DeleteProjectDataRequest
    ) -> DeleteProjectDataResponse:
        try:
            req = delete_project_data_request
            logger.info(
                "delete_project_data: project=%s, collections=%s",
                req.project_id, list(req.collection_names),
            )
            total_deleted = 0
            for coll in req.collection_names:
                async with self._generations.lock(coll):
                    deleted = [
                        await self._repo.delete_by_project(generation.physical, req.project_id)
                        for generation in self._written(coll)
                    ]
                total_deleted += deleted[0]
            return DeleteProjectDataResponse(deleted_count=total_deleted)
        except Exception as exc:
            logger.error("delete_project_data failed: %s", exc)
            raise _to_grpc_error(exc, "delete_project_data") from exc
