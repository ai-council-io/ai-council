from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.rag.v1 import QueryRequest as ProtoQueryRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.query import QueryRequest, QueryResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/query", tags=["query"])

# No language instruction is appended to the question any more. It used to become
# "…\n\n[Respond in Russian]" for an LLM to obey; there is no LLM on this path (ADR-072), so
# the sentence went into the retrievers as query text — nine words of instruction competing with
# the two or three that identify what the caller asked about.


@router.post("", response_model=QueryResponse)
async def ask_question(
    request: Request,
    body: QueryRequest,
) -> dict[str, Any]:
    """Retrieve what the knowledge base holds for a free-text question.

    Nothing is synthesized: rag-service routes the question, queries the graph and the vector
    store, fuses the rankings, and returns the rows. See `rag_service.evidence_answer`.
    """
    # Tenant isolation + read gate (ADR-041 phase 3.3.c): asking about a project is a
    # ``chat:view``. project_id is body-supplied, so the route-level dependency
    # cannot gate it — enforce here (BEFORE the try) so a cross-company / missing
    # project is hidden as 404 and rag-service is never reached on denial.
    await enforce_project_permission(
        request, body.project_id, feature="chat", action="view",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.rag.query(ProtoQueryRequest(
            question=body.question, project_id=body.project_id, include_sources=True,
            branch=body.branch, repo_id=body.repo, base=body.base, task_id=body.task_id,
        ))

        sources = [
            {
                "fqn": s.fqn.value if s.fqn else "",
                "text": s.text,
                "score": s.score,
                "source_type": s.source_type.name.lower() if s.source_type else "unknown",
            }
            for s in resp.sources
        ]

        # No `routing` and no `model`: the proto response carries neither, and both were
        # hard-coded null here for as long as the route existed. The retrieval path IS reported
        # — inside `answer`, where the MCP reader and the UI both see it — so a null field
        # promising it a second time only invites the next reader to look for it.
        return {
            "answer": resp.answer,
            "sources": sources,
            "degraded": [
                {"kind": d.kind, "target": d.target, "detail": d.detail}
                for d in resp.degraded
            ],
        }
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.warning(
            "rag-service returned gRPC error: status=%s message=%s",
            exc.status, exc.message,
        )
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to process question")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
