from __future__ import annotations

import asyncio
import json
import logging
from enum import StrEnum
from typing import Annotated, Any

from ai_council_proto.ai_council.graph.v1 import (
    ResolveEntityFilesRequest,
    SearchEntitiesRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    SearchRequest as VectorSearchRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    TextSearchRequest as VectorTextSearchRequest,
)
from ai_council_shared.embedding_model import model_that_answered
from ai_council_shared.knowledge_visibility import NO_LINE, ReaderLine, point_revision
from ai_council_shared.ranking import order_across_scales
from ai_council_shared.vector_collections import SEARCHABLE_COLLECTIONS
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError

from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.knowledge_visibility import keep_visible_knowledge, search_line
from api_gateway.schemas.search import (
    SearchResponse,
    SemanticSearchResponse,
    SemanticSearchResultItem,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["search"])


@router.get(
    "/{project_id}/search",
    response_model=SearchResponse,
)
async def search_entities(
    request: Request,
    project_id: str,
    q: str = Query("", max_length=200, description="Search query (optional when using label/filters)"),
    limit: int = Query(30, ge=1, le=100),
    label: str = Query("", description="Filter by node label (e.g. Endpoint, Class, Function)"),
    endpoint_type: str = Query("", description="Filter: endpoint_type"),
    direction: str = Query("", description="Filter: direction"),
    protocol: str = Query("", description="Filter: protocol"),
    framework: str = Query("", description="Filter: framework"),
) -> dict[str, Any]:
    """Search for entities by FQN or name, optionally filtered by label/properties."""
    # Build filters dict from non-empty query params
    filters: dict[str, str] = {}
    for key, value in [
        ("endpoint_type", endpoint_type),
        ("direction", direction),
        ("protocol", protocol),
        ("framework", framework),
    ]:
        if value:
            filters[key] = value

    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.graph.search_entities(
            SearchEntitiesRequest(
                project_id=project_id,
                query=q,
                limit=limit,
                label=label,
                filters=filters,
            )
        )
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to search entities")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


#: Collections a semantic search reads when the caller asks for all of them. Taken from the
#: shared registry rather than restated: the hand-written version omitted the knowledge
#: collection, so a person typing a question into the UI's semantic search could not reach a
#: single one of the project's own written decisions (AF-144).
VECTOR_COLLECTIONS = SEARCHABLE_COLLECTIONS


class CollectionFilter(StrEnum):
    """Allowed collection filter values.

    Spelled out rather than generated from `SEARCHABLE_COLLECTIONS`, because this enum is the
    public API contract: FastAPI renders it into the OpenAPI schema and pyright checks its
    members at the call sites. What keeps it honest is a gate that derives the expected member
    set from the shared registry and fails on a difference
    (`tests/unit/test_api_gateway/test_vector_collection_registry.py`) — the same direction
    this repository uses for hook definitions and RPC delegation: the registry is executed by
    the test, not copied into it.
    """

    ALL = "all"
    CODE_ELEMENTS = "code_elements"
    ARCHITECTURE = "architecture"
    QUALITY = "quality"
    ARCHITECTURE_INSIGHTS = "architecture_insights"


async def _search_collection(
    grpc_pool: object,
    collection_name: str,
    query_text: str,
    limit: int,
    project_id: str,
    label: str = "",
) -> tuple[str, list[SemanticSearchResultItem]]:
    """Search a single vector collection: the model that scored it, and its typed results.

    The model is the one the answer named (ADR-199) — the scale its scores are on, which the
    page needs to order them against another collection's.

    `label` filters on the node label carried in the point's payload. Three of the four
    collections stamp it on every point; `architecture_insights` holds knowledge entries,
    which carry `type`/`chunk_type` and no node label, so a labelled search returns nothing
    from it. That is the correct answer rather than a gap to special-case — no knowledge
    entry IS a `Class` — and it is written down because an undocumented omission reads as an
    oversight to the next person here (AF-381).
    """
    payload_filter = {"project_id": project_id}
    if label:
        payload_filter["label"] = label
    resp = await grpc_pool.vector.search(  # type: ignore[attr-defined]
        VectorSearchRequest(
            collection_name=collection_name,
            query_text=query_text,
            limit=limit,
            filter=payload_filter,
        )
    )
    return model_that_answered(resp.model, collection_name), [
        SemanticSearchResultItem(
            fqn=result.fqn.value if result.fqn else "",
            text=result.text,
            score=result.score,
            collection=collection_name,
            metadata=dict(result.metadata) if result.metadata else {},
        )
        for result in resp.results
    ]


def _row_point(row: SemanticSearchResultItem) -> tuple[str, str]:
    """The point a row was found at: its fqn, and the revision it was built from — ``""`` for an entry's own text
    (ADR-233, BR-4.5)."""
    return row.fqn or "", point_revision(row.metadata)


async def _with_file_paths(grpc_pool: Any, project_id: str, rows: list[SemanticSearchResultItem]) -> None:  # noqa: ANN401
    """Each row's ``file_path``, looked up in one batch; the rows go out without them when graph-service fails."""
    fqns = [r.fqn for r in rows if r.fqn]
    if not fqns:
        return
    try:
        asked = ResolveEntityFilesRequest(project_id=project_id, fqns=fqns)
        fp_resp = await grpc_pool.graph.resolve_entity_files(asked)
        fqn_to_path: dict[str, str] = json.loads(fp_resp.json_payload or "{}").get("files", {})
        for r in rows:
            r.file_path = fqn_to_path.get(r.fqn)
    except Exception:
        # The answer still goes out, without file paths — but the cause must land in the
        # log. At `debug` it did not, and the step that cost 80 s per search on production
        # (2026-09-15) was invisible from the gateway's side.
        logger.warning(
            "ResolveEntityFiles call to graph-service failed; semantic results for "
            "project %s are returned without file paths",
            project_id, exc_info=True,
        )


@router.get(
    "/{project_id}/semantic-search",
    response_model=SemanticSearchResponse,
)
async def semantic_search(
    request: Request,
    project_id: str,
    q: str = Query(..., min_length=1, max_length=500, description="Semantic search query"),
    collection: CollectionFilter = CollectionFilter.ALL,
    limit: int = Query(10, ge=1, le=50, description="Maximum number of results"),
    label: str = Query("", description="Filter by node label (e.g. Endpoint, Class, Function)"),
    line: Annotated[ReaderLine, Depends(search_line)] = NO_LINE,
) -> dict[str, Any]:
    """Semantic search across vector collections using embeddings; knowledge as the caller's ``line`` sees it."""
    grpc_pool = request.app.state.grpc_pool

    collections = (
        list(VECTOR_COLLECTIONS)
        if collection == CollectionFilter.ALL
        else [collection.value]
    )

    try:
        search_tasks = [
            _search_collection(grpc_pool, coll, q, limit, project_id, label)
            for coll in collections
        ]
        search_results = await asyncio.gather(
            *search_tasks, return_exceptions=True,
        )

        all_results: list[SemanticSearchResultItem] = []
        model_of: dict[str, str] = {}
        for coll_name, answered in zip(collections, search_results, strict=False):
            # ``asyncio.gather(..., return_exceptions=True)`` may yield
            # ``BaseException`` (CancelledError pre-3.13). Broaden the
            # guard so pyright narrows the else-branch to the tuple.
            if isinstance(answered, BaseException):
                logger.warning(
                    "Semantic search failed for collection '%s': %s",
                    coll_name, answered,
                )
                continue
            model_of[coll_name], results = answered
            all_results.extend(results)

        # Order by score within the model that scored a row and by position across models
        # (KC-2.26: a cosine is its own model's, and an e5 cosine reads ~0.18 above a bge one on
        # this base; ADR-199: the model is the answer's, not the registry's), drop the knowledge
        # this caller may not see (ADR-126), and only then trim to the requested limit —
        # trimming first would return short.
        all_results = order_across_scales(
            all_results,
            scale_of=lambda r: model_of[r.collection],
            key_of=lambda r: r.fqn,
            score_of=lambda r: r.score,
        )
        all_results = await keep_visible_knowledge(request, project_id, all_results, _row_point, line=line)
        all_results = all_results[:limit]
        await _with_file_paths(grpc_pool, project_id, all_results)

        return {
            "results": [r.model_dump() for r in all_results],
            "total": len(all_results),
            "query": q,
        }
    except HTTPException:
        # Already an answer — the visibility check's 503 says why knowledge was withheld, and
        # the catch-all below would flatten it into "Internal server error".
        raise
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to perform semantic search")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.get(
    "/{project_id}/token-search",
    response_model=SemanticSearchResponse,
)
async def token_search(
    request: Request,
    project_id: str,
    q: str = Query(..., min_length=1, max_length=200, description=(
        "Identifier-shaped query. Split into words the way the writer split identifiers, so "
        "`find_by_user_id` reaches `findByUserId`. EVERY word must match."
    )),
    limit: int = Query(30, ge=1, le=100),
    collection: CollectionFilter = CollectionFilter.ALL,
    line: Annotated[ReaderLine, Depends(search_line)] = NO_LINE,
) -> dict[str, Any]:
    """Whole-token search over the identifier tokens in the vector payload (AM-13.2).

    The path between literal `grep_code` and semantic search. Measured on the corpus written for
    it (`ts_clean_arch_identifier_retrieval`): `find_by_user_id` against code that says
    `findByUserId` scores 0.000 on the lexical path and 1.000 here, because a `CONTAINS` cannot
    see inside an identifier while shared tokens can.

    Thin proxy. The BACKOFF policy — consult this only when the lexical path came back empty —
    lives in the MCP tool beside the other retrieval policies, because that is where
    over-fetching and per-file diversification already live, and because putting it here would
    make the gateway decide which retriever answers.

    `score` stays 0: this is a payload filter, and every hit satisfies the query equally.
    Inventing a ranking would invite a caller to sort by it.

    ## It reaches every collection now, not just code (AF-226)

    `stamp_search_tokens` writes tokens onto EVERY point of every collection, and it takes
    `title` when there is no `name` — so knowledge entries have been tokenised since the day
    the index existed. This route pinned itself to `code_elements` anyway, which made half a
    built capability unreachable and, more importantly, made one sentence impossible to say:
    "this term occurs in no name in this project" cannot be claimed from an index the caller
    can only consult over code. That sentence is the only signal that can refuse a well-formed
    nonsense question (AF-198), and it needed this.
    """
    grpc_pool = request.app.state.grpc_pool
    collections = (
        list(SEARCHABLE_COLLECTIONS)
        if collection == CollectionFilter.ALL
        else [collection.value]
    )
    results: list[SemanticSearchResultItem] = []
    for name in collections:
        try:
            resp = await grpc_pool.vector.text_search(
                VectorTextSearchRequest(collection_name=name, query=q, limit=limit, project_id=project_id),
            )
        except GRPCError as exc:
            logger.warning("token-search refused for project %s: %s", project_id, exc.message)
            raise grpc_error_to_http(exc) from exc
        results.extend(
            SemanticSearchResultItem(
                fqn=result.fqn.value if result.fqn else "",
                text=result.text,
                score=result.score,
                collection=name,
                metadata=dict(result.metadata) if result.metadata else {},
            )
            for result in resp.results
        )

    # Ordered by collection then by arrival, and NOT by score: every hit satisfies the query
    # equally, so any ordering here would be an invented ranking (see above). The window is
    # applied per collection, so `limit` is a per-collection ceiling. Knowledge rows carry a
    # title, so they pass the same visibility check as every other reader (ADR-126).
    return {"results": await keep_visible_knowledge(request, project_id, results, _row_point, line=line)}
