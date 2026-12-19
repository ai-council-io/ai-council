"""Read-only ticket projection endpoints (ADR-056) — thin proxy onto graph-service.

REST surface under ``/projects/{project_id}/tickets`` backing the UI Tickets page
and the ticket MCP tools. ticketing-service writes the ``:Ticket`` graph
projection (as analysis-worker writes ``:Finding``); this surface just reads it
back.

This router held Cypher until ADR-078, on the reasoning that ``search_entities``
could not serve it (true — ``Ticket`` is not a code label) and that a thin
passthrough over the generic ``Query`` RPC was therefore the cheap way out. It
was cheap in exactly one direction. The detail read folded in the distilled note
through ``(:KnowledgeEntry)-[:DISTILLED_FROM]->(:Ticket)`` with no visibility
predicate, so a deleted, archived, provisional or another user's draft note
rendered on the ticket screen — the rules that decide that live in graph-service
and were never going to reach a query written here.

So the projections moved to ``graph_service.domain.tickets`` and this file is
what it always claimed to be: a proxy. Node shape: ``knowledge/note/1149a495468347efa78da9a106d06e8a``
``:Ticket``.

The router is gated at ``include_router`` time on ``project_feature:knowledge``
view — tickets are knowledge-adjacent (distilled into ``KnowledgeEntry`` via
``:DISTILLED_FROM``) and the RBAC catalog has no dedicated ticketing feature yet
(deferred to the authz phase).
"""
from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from ai_council_proto.ai_council.graph.v1 import (
    ListTicketsRequest,
    TicketCodeLinksRequest,
    TicketDetailRequest,
)
from ai_council_proto.ai_council.rag.v1 import TicketAdviceRequest
from ai_council_proto.ai_council.state.v1 import ListProjectTicketSourcesRequest
from ai_council_proto.ai_council.ticketing.v1 import GetTicketAttachmentRequest
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from grpclib import GRPCError

from api_gateway.content_disposition import content_disposition
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.reader_at import NOWHERE, ReaderAt, reader_at
from api_gateway.schemas.tickets import TicketListResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["tickets"])

@router.get("/{project_id}/tickets", response_model=TicketListResponse)
async def list_tickets(
    request: Request,
    project_id: str,
    source_id: str = Query("", description="Filter to one ticket-source binding"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0, description="Skip this many tickets of the ordered list"),
    q: str = Query(
        "", max_length=200,
        description="A ticket number (53368 or #53368) or text in the subject or the assignee",
    ),
    # Named apart from `fastapi.status`, which the error paths below read; the wire name is `status`.
    status_filter: str = Query(
        "", alias="status", max_length=200, description="Only tickets in this tracker status",
    ),
) -> dict[str, Any]:
    """List the ``:Ticket`` nodes projected for a project, newest first, a page at a time.

    The envelope carries the whole filter's ``total``, ``has_more`` and the ``statuses`` facet
    (ADR-203): the Tickets page reads every ticket the graph holds through it — before, the newest
    200, and a search over those alone.
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.graph.list_tickets(
            ListTicketsRequest(
                project_id=project_id, source_id=source_id, limit=limit,
                offset=offset, query=q, status=status_filter,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to list tickets")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error",
        ) from exc
    return json.loads(resp.json_payload or '{"tickets": []}')


@router.get("/{project_id}/tickets/{external_id}")
async def get_ticket(
    request: Request, project_id: str, external_id: str,
    reader: Annotated[ReaderAt, Depends(reader_at)] = NOWHERE,
) -> dict[str, Any]:
    """Return one ``:Ticket`` node in full (description included), or 404.

    The reader's identity goes with the request: the distilled note folded into
    the answer is knowledge, and which knowledge a person may see is decided by
    the knowledge domain, not here.
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.graph.get_ticket_detail(
            TicketDetailRequest(
                project_id=project_id,
                external_id=external_id,
                caller_user_id=getattr(request.state, "user_id", "") or "",
                branch=reader.branch, repo_id=reader.repo_id, base=reader.base,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to fetch ticket")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error",
        ) from exc
    ticket = json.loads(resp.json_payload or "{}").get("ticket")
    if not ticket:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return ticket


@router.get("/{project_id}/ticket-links")
async def get_ticket_links(
    request: Request,
    project_id: str,
    fqn: list[str] = Query(  # noqa: B008 — FastAPI dep injection idiom
        default=[], description="Entity FQNs to look up",
    ),
    external_id: list[str] = Query(  # noqa: B008 — FastAPI dep injection idiom
        default=[], description="Ticket ids to look up",
    ),
) -> dict[str, Any]:
    """`(Ticket)-[:MENTIONS]->(code)` in either direction (AF-69).

    A sibling resource rather than a path under ``/tickets/{external_id}``: the code
    direction is not a sub-resource of one ticket, and a literal segment competing with
    ``{external_id}`` is a route that breaks the first time a ticket is named after it.
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.graph.get_ticket_code_links(
            TicketCodeLinksRequest(
                project_id=project_id,
                external_ids=list(external_id),
                entity_fqns=list(fqn),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    # Before the catch-all: a GRPCError is a plain Exception, and letting graph-service's
    # "connection refused" become "Internal server error" tells the caller the gateway is
    # broken when the thing that is down is downstream and named in the message.
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to read ticket links")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error",
        ) from exc
    return json.loads(resp.json_payload or "{}")


@router.get("/{project_id}/tickets/{external_id}/advice")
async def get_ticket_advice(
    request: Request,
    project_id: str,
    external_id: str,
    plan: str = Query("", description="Intended test/verification plan, free text"),
) -> dict[str, Any]:
    """Advice for one ticket, computed by rag-service from the graph (AF-70).

    A thin proxy, and returned as the report rag-service produced rather than through a
    response model: this endpoint and the MCP tool render the SAME payload, and a model
    listing the sections here would be a second place to forget one — the defect class
    this programme keeps rediscovering (AF-117, and the four-hop drop before it).
    """
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.rag.recommend_for_ticket(
            TicketAdviceRequest(
                project_id=project_id, external_id=external_id, plan=plan,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to compute ticket advice")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error",
        ) from exc

    payload = json.loads(resp.json_payload or "{}")
    # A ticket this project does not have is a 404 here, exactly as the detail endpoint
    # answers it — but ONLY when the lookup succeeded. When it failed, the report carries
    # its degradation markers and must reach the caller intact: answering 404 would turn
    # "I could not look" into "it is not there".
    if payload.get("ticket") is None and not payload.get("degraded"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    return payload


async def _resolve_source_owner(
    pool: GRPCClientPool, project_id: str, provider: str,
) -> str:
    """owner_id of the ticket-source binding for ``provider`` in this project —
    whose API key the attachment fetch runs under. '' when there is none."""
    resp = await pool.state.list_project_ticket_sources(
        ListProjectTicketSourcesRequest(project_id=project_id),
    )
    for src in resp.sources:
        if src.provider == provider and src.owner_id:
            return src.owner_id
    return ""


@router.get("/{project_id}/tickets/{external_id}/attachments/{filename:path}")
async def get_ticket_attachment(
    request: Request, project_id: str, external_id: str, filename: str,
) -> Response:
    """Proxy one ticket attachment's bytes from the source so the UI renders inline
    images without a source session. The requested ``filename`` is validated
    against the ticket's OWN attachments (from the graph) — the gateway never
    forwards an arbitrary URL — and the fetch runs under the binding owner's API
    key (resolved inside ticketing-service). Gated on ``tickets:view`` with the
    rest of the router."""
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.graph.get_ticket_attachments(
            TicketDetailRequest(project_id=project_id, external_id=external_id),
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to read ticket attachments")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error",
        ) from exc
    manifest = json.loads(resp.json_payload or "{}")
    if not manifest.get("found"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ticket not found")
    provider = str(manifest.get("provider") or "")
    attachments = manifest.get("attachments") or []
    match = next(
        (
            a
            for a in attachments
            if isinstance(a, dict)
            and a.get("filename") == filename
            and a.get("content_url")
        ),
        None,
    )
    if match is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Attachment not found")
    owner_id = await _resolve_source_owner(pool, project_id, provider)
    if not owner_id:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, detail="No ticket source for this provider",
        )
    try:
        got = await pool.ticketing.get_ticket_attachment(
            GetTicketAttachmentRequest(
                user_id=owner_id,
                provider=provider,
                content_url=str(match["content_url"]),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to proxy ticket attachment")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Internal server error",
        ) from exc
    if not got.found:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Attachment unavailable")
    return Response(
        content=got.data,
        media_type=got.content_type or "application/octet-stream",
        headers={
            # Built by the shared helper, which carries the name in BOTH forms. A ticket
            # in somebody else's tracker names its own attachments, and a Cyrillic name in a
            # hand-built header raises inside the ASGI server after this route returned —
            # the caller gets a dead connection, and the distillation worker silently skips
            # the file (measured on prod, ticket #10542).
            "Content-Disposition": content_disposition(
                got.filename or filename, disposition="inline",
            ),
            "Cache-Control": "private, max-age=300",
        },
    )
