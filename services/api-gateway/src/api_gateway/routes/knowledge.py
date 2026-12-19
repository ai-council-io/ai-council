"""Knowledge entry CRUD and merge — decisions, diagrams, notes, changelogs."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import unquote

from ai_council_proto.ai_council.graph.v1 import (
    ClearDraftsRequest,
    CreateKnowledgeRequest,
    DeclareSupersessionRequest,
    DeleteConventionRequest,
    ExplainOptionRequest,
    GetKnowledgeBatchRequest,
    KnowledgeAnchor,
    ListKnowledgeRequest,
    MergeKnowledgeRequest,
    MoveKnowledgeRequest,
    ProjectEntityRequest,
    ProjectRequest,
    RecordKnowledgeProvenanceRequest,
    RecordKnowledgeTreeRequest,
    UpdateKnowledgeRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import SeedProjectKnowledgeRequest
from ai_council_proto.ai_council.rag.v1 import (
    IndexKnowledgeEntryRequest,
    RemoveKnowledgeEntriesRequest,
)
from ai_council_proto.ai_council.state.v1 import ListKnowledgeSeedRunsRequest
from ai_council_proto.ai_council.vector.v1 import SearchRequest as VectorSearchRequest
from ai_council_proto.ai_council.vector.v1 import SearchResponse
from ai_council_shared.agent_job_contract import provenance_source_for_job
from ai_council_shared.embedding_model import model_that_answered
from ai_council_shared.knowledge_visibility import NO_LINE, ReaderLine, point_revision
from ai_council_shared.pattern_matching import PROJECT_FQN_SEPARATOR
from ai_council_shared.retrieval_floors import (
    duplicate_warning_floor_for_model,
    relevance_floor_for_model,
)
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from pydantic import BaseModel, Field

from api_gateway.author_enrichment import enrich_list_with_authors, enrich_with_authors
from api_gateway.dependencies import may_manage_project, require_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import graph_json_read
from api_gateway.knowledge_visibility import keep_visible_knowledge, search_line
from api_gateway.listing_layers import EVERY_LAYER, LayersAsked, layers_asked
from api_gateway.reader_at import NOWHERE, ReaderAt, reader_at
from api_gateway.schemas.knowledge import (
    KnowledgeCreate,
    KnowledgeListResponse,
    KnowledgeMerge,
    KnowledgeMove,
    KnowledgeUpdate,
)
from api_gateway.writer_line import remember_writer_line, writer_fields, writer_rule_fields

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["knowledge"])

# Per-route RBAC gates (ADR-041, phase 3.2.b): reads require ``knowledge:view``,
# writes require ``knowledge:edit``. Gating each route (instead of the whole
# router at ``view``) keeps the two actions independent — a role granted only
# ``edit`` can still write. ``require_project_permission`` additionally resolves
# the project and hides cross-company projects as 404 on every route.
# ``knowledge-similar`` is a read-only analysis → ``view``.
_view = Depends(require_project_permission("knowledge", "view"))
_edit = Depends(require_project_permission("knowledge", "edit"))

# The writer's line on every write by an existing entry (BR-1.1) — see `api_gateway.writer_line`.
_writer = Depends(remember_writer_line)


async def _graph_call(request: Request, coro: Awaitable[Any]) -> dict[str, Any]:  # noqa: ARG001
    """Execute a one-shot graph-service gRPC call and return parsed JSON.

    Used for **mutations** (POST/PUT/DELETE). Does not retry on
    transport failures — at-least-once retries on writes are unsafe
    without idempotency keys.
    """
    try:
        resp = await coro
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    # Must precede the catch-all: a GRPCError is a plain Exception, and swallowing
    # it into a generic 500 is how an actionable message (e.g. exactly which line
    # of a diagram will not parse) gets replaced by "Internal server error".
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Knowledge gRPC call failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


async def _graph_read(factory: Callable[[], Awaitable[Any]]) -> dict[str, Any]:
    """Execute an **idempotent** graph-service read with bounded retry.

    The factory must be a zero-arg callable that returns a fresh
    coroutine on each invocation, so tenacity can re-run it after a
    transient transport / upstream-fault blip.
    """
    return await graph_json_read(factory, what="Knowledge")


@dataclass(frozen=True)
class IndexedText:
    """The text a write left, as the vector index takes it. ``revision`` names it when the write recorded it as a
    revision of the writer's line (ADR-233): it gets a point of its own, and the entry's point keeps the text every
    other line reads — written under the entry's point, a branch's text would reach every reader of the index."""

    title: str
    entry_type: str
    content: str
    revision: str = ""

    @classmethod
    def written(cls, result: dict[str, Any], *, title: str, entry_type: str, content: str) -> IndexedText:
        """The text with the revision the write's answer names, if it recorded one."""
        return cls(title, entry_type, content, str(result.get("revision") or ""))


async def _index_knowledge_entry(request: Request, project_id: str, fqn: str, text: IndexedText) -> None:
    """Ask rag-service to (re-)index the entry vector. Best-effort.

    The chunk text format and Qdrant payload live inside rag-service —
    api-gateway is a thin proxy here.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        await grpc_pool.rag.index_knowledge_entry(
            IndexKnowledgeEntryRequest(
                project_id=project_id,
                fqn=fqn,
                title=text.title,
                content=text.content,
                entry_type=text.entry_type,
                revision=text.revision,
            ),
        )
        logger.info("Indexed knowledge entry: %s", fqn)
    except Exception:
        logger.warning("Failed to index knowledge entry (non-critical)", exc_info=True)


async def _remove_knowledge_vectors(
    request: Request,
    project_id: str,
    fqns: list[str],
) -> None:
    """Ask rag-service to drop vectors for these knowledge entries. Best-effort."""
    if not fqns:
        return
    grpc_pool = request.app.state.grpc_pool
    try:
        await grpc_pool.rag.remove_knowledge_entries(
            RemoveKnowledgeEntriesRequest(
                project_id=project_id,
                fqns=fqns,
            ),
        )
        logger.info("Removed %d knowledge vectors", len(fqns))
    except Exception:
        logger.warning("Failed to remove knowledge vectors (non-critical)", exc_info=True)


@router.get(
    "/{project_id}/knowledge",
    response_model=KnowledgeListResponse,
    dependencies=[_view],
)
async def list_knowledge(
    request: Request,
    project_id: str,
    type: str | None = None,
    include_deleted: bool = False,
    name_match: str = "",
    tags: str = "",  # comma-separated for REST friendliness
    tags_all: str = "",
    since: str = "",
    limit: int = 0,
    offset: int = 0,
    task_id: str = "",
    sort_by: Literal["", "updated_at", "created_at", "title", "type"] = "",
    sort_desc: bool = True,
    match_tags: bool = False,
    layers: Annotated[LayersAsked, Depends(layers_asked)] = EVERY_LAYER,
    reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE,
) -> dict[str, Any]:
    """List knowledge entries for a project.

    Filters (all optional, AND-combined):
      * ``type`` — decision | diagram | note | changelog | procedure
      * ``name_match`` — case-insensitive substring on title
      * ``tags`` — comma-separated tag list, any-of match
      * ``tags_all`` — comma-separated tag list, every tag on the entry (ADR-234, decision 9)
      * ``since`` — ISO-8601; only entries created at-or-after
      * ``limit`` / ``offset`` — pagination (limit=0 = unbounded; the Knowledge page reads
        100 at a time since ADR-203)
      * ``include_drafts`` — also return machine-written, unreviewed entries (AM-6.1)
      * ``only_my_drafts`` — only the caller's own Draft Mode drafts; with ``branch=*`` from
        every branch (ADR-167). A different thing from ``include_drafts``.
      * ``sort_by`` / ``sort_desc`` — the order, applied by graph-service with the fqn as the
        last key; empty = newest first (ADR-203)
      * ``match_tags`` — ``name_match`` also reaches tags by substring ("titles or tags")
      * ``exclude_ticket_history`` — leave out what a ticket's distillation wrote and count it in
        ``ticket_history_hidden`` (CD-1); the agent's tool asks for it, the Knowledge page does not
      * ``include_held`` — also list the entries held because their branch is not established (HK-D25)
      * ``only_line_unmeasured`` — only the entries whose writer's branch was not measured (HK-D25 rule 8)

    The layer flags above arrive as one value, ``layers`` (`api_gateway.listing_layers`).
    ``reader`` is where the reader stands — the query's ``branch``, ``repo_id`` and ``base`` (`ReaderAt`),
    with ``task_id`` beside it — forwarded as sent.

    ``include_drafts`` is what makes the provisional layer readable at all. Automatic
    capture (AM-11.2) and the history seed (AM-11.3) write into it, and until now nothing
    outside graph-service could ask for it — so a seeded project's drafts existed and were
    visible to nobody, which is a producer without a reader rather than a feature.

    It opens this listing ONLY. Knowledge delivery keeps the guard unconditionally: an
    unreviewed entry reaching an agent as trusted context is the failure the layer exists to
    prevent.
    """
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    result = await _graph_read(
        lambda: request.app.state.grpc_pool.graph.list_knowledge(
            ListKnowledgeRequest(
                project_id=project_id,
                type=type or "",
                include_deleted=include_deleted,
                caller_user_id=request.state.user_id,
                name_match=name_match,
                tags=tag_list,
                tags_all=[t.strip() for t in tags_all.split(",") if t.strip()],
                since=since,
                limit=limit,
                offset=offset,
                # Who is reading (ADR-061 §13). Whether it narrows the answer is
                # graph-service's setting, not this parameter.
                branch=reader.branch,
                repo_id=reader.repo_id,
                task_id=task_id,
                base=reader.base,
                sort_by=sort_by,
                sort_desc=sort_desc,
                match_tags=match_tags,
                **layers.request_fields(),
            ),
        ),
    )
    await enrich_list_with_authors(
        request.app.state.grpc_pool, result.get("entries", []),
    )
    return result


def _create_affected_patterns(body: KnowledgeCreate) -> str:
    """Encode explicit file bindings and preserve omitted patterns for server-side inference."""
    paths = [
        rf"^[^:]+{PROJECT_FQN_SEPARATOR}file/{re.escape(anchor.path)}$"
        for anchor in body.anchors if anchor.path is not None
    ]
    if paths:
        return json.dumps(list(dict.fromkeys([*(body.affected_patterns or []), *paths])))
    return "" if body.affected_patterns is None else json.dumps(body.affected_patterns)


@router.post(
    "/{project_id}/knowledge",
    status_code=status.HTTP_201_CREATED,
    dependencies=[_edit, _writer],
)
async def create_knowledge(
    request: Request,
    project_id: str,
    body: KnowledgeCreate,
) -> dict[str, Any]:
    """Create a knowledge entry, link to entities, and embed in Qdrant."""
    # Step 1: Create in Neo4j (node + DOCUMENTS edges)
    is_draft = getattr(request.state, "user_draft_mode", False)
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.create_knowledge(
            CreateKnowledgeRequest(
                project_id=project_id,
                type=body.type,
                title=body.title,
                content=body.content,
                format=body.format,
                tags=json.dumps(body.tags),
                affected_patterns=_create_affected_patterns(body),
                # AM-10.1: graph-service tolerates malformed JSON here and defaults
                # `provenance_source` to "session", so only the file list travels.
                cited_files=json.dumps(body.cited_files) if body.cited_files else "",
                # What the token says about the writer, never what the body claims: an entry the
                # ticket-distill job creates is ticket history, which review does not check
                # against the current code (R-KR-46). "" for everyone else.
                provenance_source=provenance_source_for_job(getattr(request.state, "job", "") or ""),
                author_ids=json.dumps([request.state.user_id]),
                is_draft="true" if is_draft else "",
                draft_owner_id=request.state.user_id if is_draft else "",
                upsert_by_title=body.upsert_by_title,
                # HK-7.31: the title road is an edit, and carries the same compare-and-set as the edit road.
                expected_content_hash=body.expected_content_hash,
                anchors=[
                    KnowledgeAnchor(repo_id=a.repo_id, branch=a.branch, commit_sha=a.commit_sha)
                    for a in body.anchors
                ],
                **writer_fields(request), **writer_rule_fields(body),
            ),
        ),
    )

    # Step 2: Index in Qdrant for RAG search.
    # Index what the graph STORED, not what the request carried: an auto-repaired
    # diagram body differs from the one that was sent, and indexing the request
    # would leave Qdrant describing a body that no longer exists.
    fqn = result.get("fqn", "")
    if fqn:
        await _index_knowledge_entry(request, project_id, fqn, IndexedText.written(
            result, title=body.title, entry_type=body.type, content=result.get("content", body.content),
        ))

    return result


@router.put("/{project_id}/knowledge/{knowledge_fqn:path}", dependencies=[_edit, _writer])
async def update_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
    body: KnowledgeUpdate,
) -> dict[str, Any]:
    """Update an existing knowledge entry. Only provided fields are changed."""
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.update_knowledge(
            UpdateKnowledgeRequest(
                project_id=project_id,
                fqn=knowledge_fqn,
                title=body.title or "",
                content=body.content or "",
                format=body.format or "",
                tags=json.dumps(body.tags) if body.tags is not None else "",
                affected_patterns=json.dumps(body.affected_patterns) if body.affected_patterns is not None else "",
                author_ids=json.dumps([request.state.user_id]),
                expected_content_hash=body.expected_content_hash, composed_over_hash=body.composed_over_hash,
                **writer_fields(request),
            ),
        ),
    )
    # A refusal — a stale compare-and-set (AF-82), a deleted entry, a number another entry holds —
    # arrives as graph-service's status and is answered by the one table in `_graph_call`.

    # Re-index in Qdrant when the stored body moved — which includes a repair the
    # caller never asked for (a fixed diagram, or a format downgraded to markdown),
    # not just an explicit content edit.
    if body.content is not None or result.get("fixes"):
        await _index_knowledge_entry(
            # The CANONICAL fqn the domain resolved, never the one the caller typed.
            #
            # Every surface prints the short form (`_short_fqn` strips the project uuid in the
            # Read hook, in the MCP renderers and in the UI), and the domain accepts it —
            # `qualify_fqn` canonicalises it before the graph write. Indexing on the raw path
            # parameter therefore wrote a SECOND Qdrant point under the short spelling while
            # Neo4j kept one node, so the same entry existed twice in search and once in the
            # graph. Observed 2026-08-23 the only way it can be: the tool's own
            # "similar entries" listed one entry under both spellings.
            #
            # The create route two functions up already did this correctly (`result["fqn"]`),
            # which is what makes the asymmetry easy to miss — one of the pair is right.
            request, project_id, result.get("fqn") or knowledge_fqn, IndexedText.written(
                result, title=result.get("title", ""), entry_type=result.get("type", "note"),
                content=result["content"] if result.get("content") is not None else (body.content or "")),
        )

    return result


@router.delete("/{project_id}/knowledge/{knowledge_fqn:path}", dependencies=[_edit, _writer])
async def delete_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
    superseded_by: str = "",
) -> dict[str, Any]:
    """Soft-delete a knowledge entry (sets deleted_at, preserves data).

    Also drops the entry's Qdrant vector so similarity search doesn't see
    stale data. Restoring the entry will re-index it from
    its preserved content (see :func:`restore_knowledge`).
    """
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.delete_knowledge(
            DeleteConventionRequest(
                project_id=project_id,
                fqn=knowledge_fqn,
                caller_user_id=request.state.user_id,
                # The entry that covers this one better, when the caller knows it. Optional;
                # empty keeps the honest "no successor was recorded" rather than inventing one.
                superseded_by=superseded_by,
                **writer_fields(request),
            ),
        ),
    )
    if result.get("deleted") and not result.get("revision"):
        # A refusal arrived as a status, and a repeat delete (`already_deleted`) has nothing left to
        # drop. A deletion recorded on the writer's branch (`revision`, ADR-233) leaves the entry's text to
        # every other line, and its vector with it. Canonical fqn, for the reason spelled out on the update
        # route above: the caller may have used the short form every surface prints, and dropping the vector under that
        # spelling would leave the real point behind — a deleted entry still answering
        # similarity search, which is the opposite of what this call promises.
        await _remove_knowledge_vectors(
            request, project_id, [result.get("fqn") or knowledge_fqn],
        )
    return result


@router.post("/{project_id}/knowledge/{knowledge_fqn:path}/restore", dependencies=[_edit, _writer])
async def restore_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
) -> dict[str, Any]:
    """Restore a soft-deleted knowledge entry.

    Re-indexes the vector that ``delete_knowledge`` had dropped, using
    the title/type/content returned by graph-service so similarity
    search finds the entry again.
    """
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.restore_knowledge(
            DeleteConventionRequest(
                project_id=project_id,
                fqn=knowledge_fqn,
                caller_user_id=request.state.user_id,
                **writer_fields(request),
            ),
        ),
    )
    if not result.get("restored") or result.get("revision"):
        # Live already (`already_live`), or brought back on the writer's branch only (`revision`, ADR-233): its
        # vector was never dropped, so there is nothing to index.
        return result
    await _index_knowledge_entry(
        request,
        project_id,
        # Canonical, same reason as the update and delete routes above.
        result.get("fqn") or knowledge_fqn,
        IndexedText(result.get("title", ""), result.get("type", "note"), result.get("content", "")),
    )
    return result


@router.post("/{project_id}/knowledge/{knowledge_fqn:path}/move", dependencies=[_edit])
async def move_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
    body: KnowledgeMove,
) -> dict[str, Any]:
    """Move an entry onto the branches its caller's working tree is on (ADR-116).

    Thin: graph-service decides everything about the entry — whether it exists, whether it
    is deleted, whether the caller wrote it — and refuses with a status that names who can
    fix it. The one thing only this layer knows is whether the caller ADMINISTERS the
    project, so that travels as a flag rather than a decision. No vector is touched: the
    knowledge index carries no branch, so a move changes nothing it holds.
    """
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.move_knowledge(
            MoveKnowledgeRequest(
                project_id=project_id,
                fqn=knowledge_fqn,
                anchors=[
                    KnowledgeAnchor(
                        repo_id=a.repo_id, branch=a.branch, commit_sha=a.commit_sha,
                    )
                    for a in body.anchors
                ],
                caller_user_id=request.state.user_id,
                caller_may_move_any=await may_manage_project(request, project_id),
                chosen_line=body.chosen_line,
            ),
        ),
    )


class SupersedeRequest(BaseModel):
    """One author's statement that an entry has been replaced."""

    superseded_by_fqn: str = Field(description="The entry that replaces this one")
    reason: str = Field(description="Why — shown to the reader beside the warning")


@router.post(
    "/{project_id}/knowledge/{knowledge_fqn:path}/supersede", dependencies=[_edit, _writer],
)
async def supersede_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
    body: SupersedeRequest,
) -> dict[str, Any]:
    """Mark this entry as replaced by another (AF-241).

    Thin, deliberately: every rule about what a supersession is — two live entries,
    not the same one, a reason present — lives in graph-service, and a caller
    arriving by gRPC has to meet the same ones. The refusals come back as
    INVALID_ARGUMENT and `_graph_call` renders them as a 400 carrying the server's
    own sentence.

    `declared_at` is minted here rather than in the domain for the same reason
    `observed_at` is: a retried call must not re-date a declaration it did not change.
    """
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.declare_supersession(
            DeclareSupersessionRequest(
                project_id=project_id,
                superseded_fqn=knowledge_fqn,
                superseded_by_fqn=body.superseded_by_fqn,
                reason=body.reason,
                declared_at=datetime.now(UTC).isoformat(),
                **writer_fields(request),
            ),
        ),
    )


@router.get("/{project_id}/decision-options/{option:path}", dependencies=[_view])
async def explain_option(
    request: Request,
    project_id: str,
    option: str,
) -> dict[str, Any]:
    """Why option X was chosen (or rejected), from the CHOSE/REJECTED edges (AM-9.3).

    Deliberately NOT under `/knowledge/` — that prefix ends in a `{knowledge_fqn:path}`
    catch-all which would swallow this path as an FQN and answer "entry not found".
    A separate segment cannot collide with it whatever order the routes are registered in.
    """
    return await _graph_read(
        lambda: request.app.state.grpc_pool.graph.explain_option(
            ExplainOptionRequest(
                project_id=project_id,
                option=option,
                caller_user_id=request.state.user_id,
            ),
        ),
    )


# --- Seeding the base from repository history (AM-11.3, audit AF-3) ---
#
# Declared BEFORE the `{knowledge_fqn:path}` reader below, and that ordering is load-bearing:
# FastAPI matches in declaration order, so a catch-all path parameter swallows every literal
# route declared after it. Appended at the end of the file, `GET .../knowledge/seed-runs` came
# back as `{"error": "Knowledge entry not found", "fqn": "seed-runs"}` — a 200 describing a
# knowledge entry, for a request that asked for a journal. Found by calling it against the
# running gateway; pinned by `test_knowledge_seed_routes.py`.


# --- Seeding the base from repository history (AM-11.3, audit AF-3) ---


@router.post("/{project_id}/knowledge/seed", dependencies=[_edit])
async def seed_project_knowledge(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Walk this project's merge-request history now and write knowledge drafts.

    Thin proxy to the orchestrator, which starts the workflow. Returns immediately with the
    workflow id rather than waiting: the budget is thirty minutes PER REPOSITORY, and the
    outcome lands in the seed-run journal this same screen reads.

    Safe to press twice — one unit of work holds at most one draft slot, so a re-run captures
    nothing new. ``started`` is false when this call attached to a run already in flight,
    which the caller needs: reporting "started" for a run you merely joined teaches an
    operator to press again.
    """
    try:
        resp = await request.app.state.grpc_pool.orchestrator.seed_project_knowledge(
            SeedProjectKnowledgeRequest(
                project_id=project_id,
                user_id=getattr(request.state, "user_id", "") or "",
            ),
        )
    except GRPCError as exc:
        # A project with no forge repository, or none whose owner has forge credentials, is
        # the caller in a state they can fix — and the server phrased the reason for a human.
        # Letting it fall through to the generic 502 would tell them the server is broken.
        if exc.status == GRPCStatus.FAILED_PRECONDITION:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "error": "nothing_to_seed",
                    "message": str(exc.message) or (
                        "This project has no repository history to seed from."
                    ),
                },
            ) from exc
        raise grpc_error_to_http(exc) from exc

    return {
        "workflow_id": resp.workflow_id,
        "started": resp.started,
        "repositories": resp.repositories,
    }


@router.get("/{project_id}/knowledge/seed-runs", dependencies=[_view])
async def list_knowledge_seed_runs(
    request: Request,
    project_id: str,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """The seed journal for this project, newest first.

    One row per repository per attempt. `history_truncated` is the honest half: a sweep that
    stopped at its cap must not read like one that covered everything, and the answer is
    worth nothing while it has nowhere to be read.

    It is a tri-state and travels as one — `true`, `false`, or `null` for a run that never
    enumerated the history and therefore cannot say. Never widen it to a count on the way
    out: the seed asks the forge for one row past the cap, so the size of what was left
    behind is not a quantity anybody on this path holds (audit AF-71).
    """
    try:
        resp = await request.app.state.grpc_pool.state.list_knowledge_seed_runs(
            ListKnowledgeSeedRunsRequest(
                project_id=project_id, limit=limit, offset=offset,
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc

    return {
        "runs": [
            {
                "id": r.id,
                "repository_id": r.repository_id,
                "provider": r.provider,
                "provider_repo_id": r.provider_repo_id,
                "status": r.status,
                "captured": r.captured,
                "already_captured": r.already_captured,
                "failed_units": r.failed_units,
                "history_truncated": r.history_truncated,
                "reason": r.reason,
                "triggered_by": r.triggered_by,
                "started_at": _iso(r.started_at),
                "finished_at": _iso(r.finished_at),
            }
            for r in resp.runs
        ],
    }


def _iso(ts: object) -> str:
    """A wire timestamp as ISO-8601, or empty when the field was never set."""
    seconds = int(getattr(ts, "seconds", 0) or 0)
    if not seconds:
        return ""
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


@router.get("/{project_id}/knowledge/{knowledge_fqn:path}", dependencies=[_view])
async def get_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
    reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE,
) -> dict[str, Any]:
    """Get a single knowledge entry with content (idempotent, retried).

    ``reader`` is where the reader stands — the query's ``branch``, ``repo_id`` and ``base`` (`ReaderAt`).
    The entry is read by identity whatever they say; they decide only which line's position and label
    come with it (KC-2.8).
    """
    result = await _graph_read(
        lambda: request.app.state.grpc_pool.graph.get_knowledge(
            ProjectEntityRequest(
                project_id=project_id,
                fqn=knowledge_fqn,
                caller_user_id=request.state.user_id,
                branch=reader.branch, repo_id=reader.repo_id, base=reader.base,
            ),
        ),
    )
    await enrich_with_authors(request.app.state.grpc_pool, result)
    return result


@router.post("/{project_id}/knowledge/revalidate", dependencies=[_edit])
async def revalidate_knowledge(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Re-check every diagram-bearing entry, repairing what is repairable (ADR-054).

    The sweep itself is a single graph-service RPC — it is domain work, and driving
    it from here as a read-then-write loop over every entry would make the gateway a
    batch job (N+1 gRPC round-trips inside one HTTP request), would bump
    ``updated_at`` on entries it did not change, and would quietly add the operator
    to ``author_ids`` of every diagram in the project.

    What stays here is the part the gateway already owns: re-indexing the vectors of
    the bodies that actually moved.
    """
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.revalidate_knowledge(
            ProjectRequest(project_id=project_id),
        ),
    )

    repaired = result.get("repaired", [])
    for entry in repaired:
        await _index_knowledge_entry(request, project_id, entry.get("fqn", ""), IndexedText(
            entry.get("title", ""), entry.get("type", "note"), entry.get("content", ""),
        ))

    return result


#: What a caller of `/knowledge-similar` may ask "similar" to mean. A NAME, never a cosine: the
#: number belongs to the model that answers (ADR-199), and the caller cannot know which one that is
#: — during a move between models the registry and the generation serving the index disagree.
#: `duplicate` — "is this the same entry?" (`store_knowledge`'s warning); `relevance` — "does this
#: bear on what I am doing?" (recall, the unbound-rule net).
SimilarityBar = Literal["duplicate", "relevance"]


def _bar_floor(bar: SimilarityBar, model_name: str) -> float | None:
    """The cosine ``bar`` means on ``model_name``'s scale; ``None`` — nobody measured a relevance
    floor for that model — carries the rows unfiltered rather than cut by another model's number."""
    if bar == "relevance":
        return relevance_floor_for_model(model_name)
    return duplicate_warning_floor_for_model(model_name)


async def _search_vector(
    request: Request,
    project_id: str,
    query_text: str,
    limit: int,
) -> SearchResponse:
    """Execute a vector search against the architecture_insights collection.

    No floor travels with the request (ADR-199): the answer names its model, and the bar is read
    on that model's scale afterwards. The answer is ordered by score, so cutting it then keeps
    exactly what a threshold at the source would have kept.
    """
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.vector.search(
            VectorSearchRequest(
                collection_name=KNOWLEDGE_COLLECTION,
                query_text=query_text,
                limit=limit * 3,  # over-fetch to compensate for non-knowledge filtering
                filter={"project_id": project_id},
            ),
        )
        return resp
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Similar knowledge search failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Search failed",
        ) from exc


async def _confirm_mentions(
    request: Request, project_id: str, results: list[dict[str, Any]], term: str, *, line: ReaderLine,
) -> list[dict[str, Any]]:
    """Keep only the hits whose BODY actually contains the term — the body ``line`` reads (BR-4.5b).

    The confirmation cannot come from the vector index. Measured 2026-08-23: a point's stored
    `text` in `architecture_insights` is **116 characters** — `title | type`, not the body —
    so filtering on it silently rejects every entry that says the word anywhere below its
    heading. It rejected `provisional_until`, which is the exact term that cost three sessions
    a night, while admitting a generic one whose title happened to carry it. The wrong filter
    is worse than none: it looks like discrimination and is a title match.

    One batch RPC for all candidates rather than one call each — this sits behind a hook that
    is awaited, and N round trips per suggestion is how a nudge becomes a cost.
    """
    fqns = [str(r.get("fqn") or "") for r in results if r.get("fqn")]
    if not fqns:
        return []
    payload = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.get_knowledge_batch(
            GetKnowledgeBatchRequest(
                project_id=project_id,
                fqns=fqns,
                caller_user_id=request.state.user_id,
                branch=line.branch, repo_id=line.repo_id, task_id=line.task_id, base=line.base,
            ),
        ),
    )
    entries = payload if isinstance(payload, list) else (payload or {}).get("entries") or []
    needle = term.strip().lower()
    mentions = {
        str(e.get("fqn") or "")
        for e in entries
        if isinstance(e, dict)
        and needle in (str(e.get("content") or "") + str(e.get("title") or "")).lower()
    }
    return [r for r in results if str(r.get("fqn") or "") in mentions]


def _filter_knowledge_results(
    resp: SearchResponse, limit: int, must_mention: str = "", floor: float | None = None,
) -> list[dict[str, Any]]:
    """Filter vector search results to knowledge entries only.

    ``must_mention`` additionally requires the entry to actually CONTAIN the term — a
    confirmation the vector score cannot give, because a cosine search always returns a top
    result. Measured 2026-08-23 on eight identifiers a session had been reasoning about:

    ==========================  =================  ====================
    term                        top hit correct?   mentions the term?
    ==========================  =================  ====================
    provisional_until           yes                yes
    rebind_all_knowledge        yes                yes
    pattern_bindings            yes                no
    merged_patterns             yes                no
    delivery_reach              **no**             no
    ==========================  =================  ====================

    `delivery_reach` — a concept about knowledge binding — returned a runbook for shipping a
    release over VPN, matched on the English word "delivery". Requiring the mention drops it,
    keeps the two hits that matter, and costs half the true ones. That trade is right for a
    surface that VOLUNTEERS: a plausible wrong answer is more expensive than a missing one,
    and the filter is what gives such a surface the ability to say nothing at all.

    The text was already on the wire (`SearchResult.text`) and thrown away here.
    """
    needle = must_mention.strip().lower()
    results: list[dict[str, Any]] = []
    for sr in resp.results:
        fqn = sr.fqn.value
        if "knowledge/" not in fqn:
            continue
        if floor is not None and sr.score < floor:
            continue
        metadata = dict(sr.metadata)
        if needle:
            # Deferred to the caller: the BODY decides, and it is not here. See
            # `_confirm_mentions`.
            pass
        results.append({
            "fqn": fqn,
            "title": metadata.get("title", ""),
            "type": metadata.get("type", ""),
            "score": round(sr.score, 3),
            # The revision the point was built from, "" for the entry's own text (ADR-233, BR-4.5).
            "revision": point_revision(metadata),
        })
        if len(results) >= limit:
            break
    return results


@router.get("/{project_id}/knowledge-similar", dependencies=[_view])
async def find_similar_knowledge(
    request: Request,
    project_id: str,
    q: str = Query(..., min_length=1, max_length=1000),
    limit: int = Query(5, ge=1, le=20),
    bar: Annotated[SimilarityBar, Query()] = "duplicate",
    must_mention: str = Query("", max_length=120),
    line: Annotated[ReaderLine, Depends(search_line)] = NO_LINE,
) -> dict[str, Any]:
    """Find knowledge entries semantically similar to the query text, as the caller's ``line`` sees them.

    Searches Qdrant architecture_insights collection, filters to knowledge
    entries only, and enriches with metadata from Neo4j.

    ``bar`` names what "similar" means and the cosine is resolved by the model that answered,
    which the answer carries back as ``model`` beside the ``floor`` it was read with (ADR-199).
    A caller still sending a number (``min_score``, removed with ADR-199) gets the gateway's 400
    for an undeclared parameter (`strict_query`) rather than quietly the duplicate bar: it was
    asking a different question.

    The index carries no branch; graph-service answers which hits the caller's ``line`` sees, and which text of
    each (``keep_visible_knowledge``, BR-4.5b); a caller that sends no line gets the default branch's view.
    """
    # Over-fetch: both filters run AFTER the vector search — who may see an entry (ADR-126),
    # and, when asked, whether it mentions the term — so asking for `limit` hits and then
    # dropping some returns short. Four times is enough for the measured mention pass rate
    # (2 of 8) without turning a nudge into a scan.
    fetched = min(limit * 4, 20)
    resp = await _search_vector(request, project_id, q, fetched)
    model = model_that_answered(resp.model, KNOWLEDGE_COLLECTION)
    floor = _bar_floor(bar, model)
    results = _filter_knowledge_results(resp, fetched, must_mention, floor)
    results = await keep_visible_knowledge(
        request, project_id, results, lambda row: (str(row.get("fqn") or ""), str(row["revision"])), line=line,
    )
    if must_mention:
        results = await _confirm_mentions(request, project_id, results, must_mention, line=line)
    results = results[:limit]
    # `model` and `floor` travel with the scores: a caller comparing a score with a bar of its own
    # (`store_knowledge`'s likely-duplicate line) reads it on this model's scale.
    return {"results": results, "total": len(results), "model": model, "floor": floor}


@router.post("/{project_id}/knowledge/merge", dependencies=[_edit, _writer])
async def merge_knowledge(
    request: Request,
    project_id: str,
    body: KnowledgeMerge,
) -> dict[str, Any]:
    """Merge multiple knowledge entries into one.

    Updates target with merged content, unions patterns/tags,
    and soft-deletes source entries. Thin proxy to graph-service.
    """
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.merge_knowledge(
            MergeKnowledgeRequest(
                project_id=project_id,
                target_fqn=body.target_fqn,
                source_fqns=body.source_fqns,
                merged_content=body.merged_content,
                merged_title=body.merged_title or "",
                merged_tags=json.dumps(body.merged_tags) if body.merged_tags is not None else "",
                merged_patterns=json.dumps(body.merged_patterns) if body.merged_patterns is not None else "",
                author_ids=json.dumps([request.state.user_id]),
                expected_content_hash=body.expected_content_hash,
                **writer_fields(request),
            ),
        ),
    )
    # A refusal (a body that moved, AF-82; a missing or deleted target) arrives as a status.

    # Re-index the STORED body (it can be repaired or format-downgraded on the way in); drop the vectors of the
    # sources every reader lost. A merge recorded on the writer's branch (`revision`, ADR-233) leaves the target's
    # text and those sources to every other line: the merged text is that branch's revision, with a point of its own.
    await _index_knowledge_entry(request, project_id, result.get("fqn", body.target_fqn), IndexedText.written(
        result, title=result.get("title", ""), entry_type=result.get("type", "note"),
        content=result.get("content", body.merged_content),
    ))
    await _remove_knowledge_vectors(request, project_id, result.get("retired_for_everyone", body.source_fqns))

    return result


# --- Draft operations ---


@router.post("/{project_id}/knowledge/{knowledge_fqn:path}/approve", dependencies=[_edit, _writer])
async def approve_knowledge(
    request: Request,
    project_id: str,
    knowledge_fqn: str,
) -> dict[str, Any]:
    """Approve a draft knowledge entry — makes it visible to everyone."""
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.approve_knowledge(
            ProjectEntityRequest(
                project_id=project_id,
                fqn=knowledge_fqn,
                caller_user_id=request.state.user_id,
                **writer_fields(request),
            ),
        ),
    )
    return result


@router.delete("/{project_id}/drafts", dependencies=[_edit])
async def clear_all_drafts(
    request: Request,
    project_id: str,
) -> dict[str, Any]:
    """Delete all draft knowledge entries and conventions for the current user.

    Also cleans up Qdrant embeddings for deleted knowledge entries.
    """
    result = await _graph_call(
        request,
        request.app.state.grpc_pool.graph.clear_all_drafts(
            ClearDraftsRequest(
                project_id=project_id,
                user_id=request.state.user_id,
            ),
        ),
    )

    # Clean up Qdrant embeddings for deleted knowledge entries (best-effort).
    deleted_fqns = result.get("knowledge_fqns", [])
    await _remove_knowledge_vectors(request, project_id, list(deleted_fqns))
    return result


class ProvenanceRecord(BaseModel):
    """Which files an existing entry rests on (AM-10.1)."""

    cited_files: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Repo-relative paths. At least one: recording an empty list is the positive claim "
            "'this entry rests on no files', which a later backfill must never overwrite, "
            "so silence must stay silence."
        ),
    )
    provenance_source: str = Field(
        "session", description='"session" (default), "mr", "seed".',
    )
    only_if_absent: bool = Field(
        True,
        description=(
            "Keep files the entry already names. Default true because the usual caller is the "
            "knowledge-provenance hook, and an agent that named files explicitly knew "
            "something the session log does not."
        ),
    )
    basis: Literal["cited", "session_window"] = Field(
        "session_window",
        description=(
            '"cited" — somebody named the files the claim rests on; "session_window" — the files the '
            "writing session touched since its previous write. A window reaches TOUCHED and never marks "
            "the entry as describing work in those files. Default session_window because the usual "
            "caller is the knowledge-provenance hook, and a hook older than this field sends a window "
            "without naming it."
        ),
    )


class HeadAhead(BaseModel):
    """Whether the tree's HEAD was ahead of Council's default branch when the entry was written — the
    branch's own work, measured where the history is whole (ADR-061 amendment 2026-10-28)."""

    default: str = Field("", description="The default branch the hook measured against, as Council names it.")
    ahead: Literal["yes", "no", "unknown"] = Field(
        "unknown", description='"yes" — no ref of the default holds HEAD; "no" — one does; "unknown" — not measured.',
    )


class WriterTree(BaseModel):
    """The writer's working tree as the `knowledge-tree` hook read it right after a write (R-KR-55)."""

    state: Literal["read", "unknown"] = Field(
        ..., description='"read" — git answered; "unknown" — the hook could not read the tree.',
    )
    head: str = Field("", description="The commit the tree stood on.")
    root: str = Field("", description="The tree's top directory on the writer's machine.")
    dirty: list[str] = Field(
        default_factory=list,
        description="Paths relative to root that git called modified, added, deleted, renamed or untracked.",
    )
    fingerprints: dict[str, str] = Field(
        default_factory=dict,
        description='Each dirty path\'s working copy by the line\'s fingerprint rule; "" for a file deleted '
        "in the tree; a path missing was not measured.",
    )
    truncated: bool = Field(False, description="The hook stopped at its ceiling; more paths may be dirty.")
    head_ahead: HeadAhead | None = Field(
        None, description="HEAD measured against the default branch; absent from a hook that predates it.",
    )


class KnowledgeTreeRecord(BaseModel):
    """The entries one knowledge write produced, and the tree they were written from."""

    fqns: list[str] = Field(
        ..., min_length=1,
        description="The texts the write produced: an entry, or the revision an edit from another branch wrote "
        "(`<entry>@<n>`).",
    )
    tree: WriterTree


@router.post("/{project_id}/knowledge-tree", dependencies=[_edit])
async def record_knowledge_tree(
    request: Request,
    project_id: str,
    body: KnowledgeTreeRecord,
) -> dict[str, Any]:
    """Record what the writer's tree held when these entries were written (R-KR-55).

    Thin proxy to graph-service RecordKnowledgeTree, which decides what the reading means for each
    entry and refuses one it could not have come from a hook. The hook sends at most 256 KB, far
    under the server-wide `client_max_body_size 300m` in `ui/nginx-server-common.conf`.
    """
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.record_knowledge_tree(
            RecordKnowledgeTreeRequest(
                project_id=project_id,
                fqns=[unquote(fqn) for fqn in body.fqns],
                tree_json=body.tree.model_dump_json(),
            ),
        ),
    )


@router.post("/{project_id}/knowledge/{fqn:path}/provenance", dependencies=[_edit])
async def record_knowledge_provenance(
    request: Request,
    project_id: str,
    fqn: str,
    body: ProvenanceRecord,
) -> dict[str, Any]:
    """Record an entry's cited files without touching what it says.

    Thin proxy to graph-service RecordKnowledgeProvenance. Separate from the content update
    because provenance is excluded from `knowledge_content_hash` (ADR-053) — a metadata write
    must not travel the path that can change an entry's identity.
    """
    return await _graph_call(
        request,
        request.app.state.grpc_pool.graph.record_knowledge_provenance(
            RecordKnowledgeProvenanceRequest(
                project_id=project_id,
                fqn=unquote(fqn),
                cited_files=json.dumps(body.cited_files),
                provenance_source=body.provenance_source,
                only_if_absent=body.only_if_absent,
                basis=body.basis,
            ),
        ),
    )
