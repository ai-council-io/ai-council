"""REST endpoints for enforcement tools — thin proxy to rag-service gRPC."""
from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.rag.v1 import (
    BriefMeOnRequest as ProtoBriefRequest,
)
from ai_council_proto.ai_council.rag.v1 import (
    BriefMeOnResponse as ProtoBriefResponse,
)
from ai_council_proto.ai_council.rag.v1 import (
    CheckConventionsRequest as ProtoCheckRequest,
)
from ai_council_proto.ai_council.rag.v1 import (
    FindSimilarRequest as ProtoFindRequest,
)
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.schemas.contradictions import ContradictionItemSchema
from api_gateway.schemas.enforcement import (
    ArchContextSchema,
    BriefMeOnRequest,
    BriefMeOnResponse,
    CheckConventionsRequest,
    CheckConventionsResponse,
    ConventionCheckResultSchema,
    ConventionItemSchema,
    DegradedSourceSchema,
    DependencyItemSchema,
    FindingItemSchema,
    FindSimilarRequest,
    FindSimilarResponse,
    IntentWarningSchema,
    KnowledgeItemSchema,
    ProcedureItemSchema,
    SimilarItemSchema,
    SmellItemSchema,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["enforcement"])


def _degraded(resp: object) -> list[DegradedSourceSchema]:
    """Map declared degradation onto the HTTP response (AM-1.6.b-1).

    Explicit because these routes map field by field: a new field that nobody
    copies here silently stops existing at the gateway boundary.
    """
    return [
        DegradedSourceSchema(kind=d.kind, target=d.target, detail=d.detail)
        for d in (getattr(resp, "degraded", None) or [])
    ]


def _review_claim(item: object) -> dict[str, Any] | None:
    """What review marked on a wire item, carried as JSON (KC-2.8, KC-2.19), or None when review said
    nothing."""
    raw = getattr(item, "claim_json", "")
    return json.loads(raw) if isinstance(raw, str) and raw else None


def _ticket_history(item: object) -> dict[str, Any] | None:
    """The ticket a wire item records, carried as JSON (R-KR-47), or None for an entry no ticket's
    distillation wrote."""
    raw = getattr(item, "history_json", "")
    return json.loads(raw) if isinstance(raw, str) and raw else None


def _uncommitted(item: object) -> dict[str, Any] | None:
    """The uncommitted work a wire item was written over, carried as JSON (R-KR-55), or None."""
    raw = getattr(item, "uncommitted_json", "")
    return json.loads(raw) if isinstance(raw, str) and raw else None


def _conflict_review(item: object) -> dict[str, Any] | None:
    """What review found about the two texts of a wire item's revision conflict, carried as JSON (BR-4.6c), or None."""
    raw = getattr(item, "revision_conflict_review_json", "")
    return json.loads(raw) if isinstance(raw, str) and raw else None


def _inherited_from(item: object) -> list[dict[str, Any]] | None:
    """The entries a wire item replaces on the reader's line, carried as JSON (R-KR-25) — why it is in
    this brief at all — or None for an entry found by its own anchors."""
    raw = getattr(item, "inherited_json", "")
    return json.loads(raw) if isinstance(raw, str) and raw else None


def _knowledge_item(item: object) -> KnowledgeItemSchema:
    """One knowledge entry out of the proto, mapped in ONE place.

    This route projects field by field, so a value the contract carries is dropped unless it
    is named — and nothing fails. That is how the branch label crossed four services and died
    three separate times before anyone saw it (2026-08-05), and it happened again while this
    was being written: a third construction shipped without `branches`, caught only by a test
    that COUNTS occurrences of the field name in this file.

    Counting names is a proxy. One mapper is the property itself: a field added to the message
    reaches every caller of this route, and there is nowhere left for the next one to be
    forgotten.
    """
    return KnowledgeItemSchema(
        fqn=getattr(item, "fqn", ""),
        type=getattr(item, "type", ""),
        title=getattr(item, "title", ""),
        content=getattr(item, "content", ""),
        created_at=getattr(item, "created_at", ""),
        branches=list(getattr(item, "branches", [])),
        # Why this entry reached this reader. The last hop before the agent, and the third
        # field on this message to have been computed and dropped right here.
        matched_by=list(getattr(item, "matched_by", [])),
        # The version handed over (KC-0.1): the reader's hook keys a whole brief entry by it.
        content_hash=str(getattr(item, "content_hash", "") or ""),
        # AF-134 — what disagrees with this entry, delivered beside it.
        contradictions=[
            ContradictionItemSchema(
                fqn=getattr(c, "fqn", ""),
                title=getattr(c, "title", ""),
                reason=getattr(c, "reason", ""),
                source=getattr(c, "source", ""),
                since=getattr(c, "since", ""),
                direction=getattr(c, "direction", ""),
                stale_reason=getattr(c, "stale_reason", ""),
            )
            for c in getattr(item, "contradictions", [])
        ],
        # KC-2.8, KC-2.19: what knowledge review marked for the reader's line — the brief prints it
        # beside the body. The fourth field this projection had to be taught.
        claim=_review_claim(item),
        # R-KR-47: the ticket an entry distilled from a ticket records — the fifth.
        history=_ticket_history(item),
        # R-KR-55: the uncommitted work it was written over — the sixth.
        uncommitted=_uncommitted(item),
        # R-KR-25: the entries it replaces on the reader's line — the seventh.
        inherited_from=_inherited_from(item),
        # HK-D25 rule 8: why its writer's branch was not measured — the eighth.
        line_unmeasured=str(getattr(item, "line_unmeasured", "") or "") or None,
        # ADR-233 BR-D5, BR-4.6c: another branch's text the delivered one conflicts with, and review's verdict on
        # the two — the ninth and tenth.
        revision_conflict=str(getattr(item, "revision_conflict", "") or "") or None,
        revision_conflict_review=_conflict_review(item),
    )


def _replaced_approach(resp: object) -> list[dict[str, Any]]:
    """What replaced the target's approach (KC-2.8, R-KR-32), carried as JSON; empty when any entry stands."""
    raw = getattr(resp, "replaced_approach_json", "")
    return json.loads(raw) if isinstance(raw, str) and raw else []


def _brief_response(resp: ProtoBriefResponse) -> BriefMeOnResponse:
    """The brief as rag-service sent it, mapped in ONE place (`rag_service.servicer._brief_response` is
    the other end): this route projects field by field, so a field not named here is dropped."""
    return BriefMeOnResponse(
        degraded=_degraded(resp),
        target_fqn=resp.target_fqn,
        target_type=resp.target_type,
        target_file=resp.target_file,
        arch_context=ArchContextSchema(
            arch_group=resp.arch_context.arch_group if resp.arch_context else "",
            layer=resp.arch_context.layer if resp.arch_context else "",
            bounded_context=resp.arch_context.bounded_context if resp.arch_context else "",
        ),
        knowledge=[_knowledge_item(k) for k in resp.knowledge],
        conventions=[
            ConventionItemSchema(
                fqn=c.fqn, name=c.name, description=c.description,
                severity=c.severity, category=c.category,
            )
            for c in resp.conventions
        ],
        dependencies=[
            DependencyItemSchema(
                fqn=d.fqn, name=d.name, node_type=d.node_type,
                relationship=d.relationship,
            )
            for d in resp.dependencies
        ],
        smells=[
            SmellItemSchema(
                type=s.type, severity=s.severity,
                description=s.description, entity_fqn=s.entity_fqn,
            )
            for s in resp.smells
        ],
        findings=[
            FindingItemSchema(
                source=f.source, kind=f.kind, severity=f.severity,
                message=f.message, line=f.line,
            )
            for f in resp.findings
        ],
        similar=[_to_similar_schema(s) for s in resp.similar],
        summary=resp.summary,
        # KC-2.8, R-KR-32: the target's code implements an approach every entry about it says was replaced.
        replaced_approach=_replaced_approach(resp),
    )


@router.post("/brief-me-on", response_model=BriefMeOnResponse)
async def brief_me_on(
    request: Request,
    body: BriefMeOnRequest,
) -> dict[str, Any]:
    """Get comprehensive context before working with a target."""
    # ADR-041 phase 3.3.c: project_id is body-supplied, so the route-level dependency
    # cannot gate it — enforce tenant isolation + read access here instead.
    await enforce_project_permission(
        request, body.project_id, feature="code", action="view",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.rag.brief_me_on(
            ProtoBriefRequest(
                project_id=body.project_id,
                target=body.target,
                scope=body.scope,
                entity_conventions_only=body.entity_conventions_only,
                branch=body.branch, repo_id=body.repo, base=body.base,
            ),
        )

        return _brief_response(resp).model_dump()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.warning("rag-service gRPC error in brief_me_on: %s", exc.message)
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to process brief_me_on")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.post("/check-conventions", response_model=CheckConventionsResponse)
async def check_conventions(
    request: Request,
    body: CheckConventionsRequest,
) -> dict[str, Any]:
    """Check applicable conventions before editing files."""
    # ADR-041 phase 3.3.c: body-supplied project_id → enforce tenant isolation here.
    await enforce_project_permission(
        request, body.project_id, feature="conventions", action="view",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.rag.check_conventions_before_editing(
            ProtoCheckRequest(
                project_id=body.project_id,
                paths=body.paths,
                intent=body.intent,
                branch=body.branch, repo_id=body.repo, base=body.base,
            ),
        )

        return CheckConventionsResponse(
            degraded=_degraded(resp),
            results=[
                ConventionCheckResultSchema(
                    path=r.path,
                    resolved_fqn=r.resolved_fqn,
                    conventions=[
                        ConventionItemSchema(
                            fqn=c.fqn, name=c.name, description=c.description,
                            severity=c.severity, category=c.category,
                        )
                        for c in r.conventions
                    ],
                    recent_violations=[
                        SmellItemSchema(
                            type=s.type, severity=s.severity,
                            description=s.description, entity_fqn=s.entity_fqn,
                        )
                        for s in r.recent_violations
                    ],
                    findings=[
                        FindingItemSchema(
                            source=f.source, kind=f.kind, severity=f.severity,
                            message=f.message, line=f.line,
                        )
                        for f in r.findings
                    ],
                    positive_examples=[
                        _to_similar_schema(s) for s in r.positive_examples
                    ],
                    bound_knowledge_fqns=list(r.bound_knowledge_fqns),
                    bound_knowledge_count=r.bound_knowledge_count,
                )
                for r in resp.results
            ],
            warnings=[
                IntentWarningSchema(
                    convention_name=w.convention_name,
                    severity=w.severity,
                    reason=w.reason,
                )
                for w in resp.warnings
            ],
            project_conventions=[
                ConventionItemSchema(
                    fqn=c.fqn, name=c.name, description=c.description,
                    severity=c.severity, category=c.category,
                )
                for c in resp.project_conventions
            ],
            procedures=[
                ProcedureItemSchema(
                    fqn=p.fqn, title=p.title, content=p.content,
                    applies_when=p.applies_when,
                )
                for p in resp.procedures
            ],
        ).model_dump()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.warning("rag-service gRPC error in check_conventions: %s", exc.message)
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to process check_conventions")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


@router.post("/find-similar", response_model=FindSimilarResponse)
async def find_similar(
    request: Request,
    body: FindSimilarRequest,
) -> dict[str, Any]:
    """Find similar implementations in the project by semantic search."""
    # ADR-041 phase 3.3.c: body-supplied project_id → enforce tenant isolation +
    # read access before the cross-project semantic search runs.
    await enforce_project_permission(
        request, body.project_id, feature="code", action="view",
    )
    grpc_pool = request.app.state.grpc_pool
    try:
        resp = await grpc_pool.rag.find_similar_implementations(ProtoFindRequest(
            project_id=body.project_id, description=body.description, entity_type=body.entity_type, limit=body.limit,
            branch=body.branch, repo_id=body.repo, base=body.base, task_id=body.task_id,
        ))

        return FindSimilarResponse(
            results=[_to_similar_schema(s) for s in resp.results],
            total_searched=resp.total_searched,
            matched_knowledge=[
                _knowledge_item(k)
                for k in resp.matched_knowledge
            ],
            degraded=_degraded(resp),
        ).model_dump()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        logger.warning("rag-service gRPC error in find_similar: %s", exc.message)
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("Failed to process find_similar")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


def _to_similar_schema(s: object) -> SimilarItemSchema:
    """Convert proto SimilarItem to Pydantic schema."""
    return SimilarItemSchema(
        fqn=getattr(s, "fqn", ""),
        name=getattr(s, "name", ""),
        node_type=getattr(s, "node_type", ""),
        file_path=getattr(s, "file_path", ""),
        start_line=getattr(s, "start_line", 0),
        snippet=getattr(s, "snippet", ""),
        score=getattr(s, "score", 0.0),
        patterns=list(getattr(s, "patterns", [])),
        knowledge=[
            _knowledge_item(k)
            for k in getattr(s, "knowledge", [])
        ],
    )
