"""Cross-project selective copy of conventions/knowledge (in-app, no file).

Thin proxy to rag-service. The source project is the ``{project_id}`` in the path; the body names
the target and the selection. Unlike the whole-project export/import (download + upload a file),
this copies a user-picked subset directly A → B and honours per-conflict overwrite decisions.

Two routes (ADR-215):

  * ``POST /{project_id}/copy-selection/preview`` — ``PreviewProjectSelectionCopy``, answered in
    the call: where each entry would land, which collide with somebody else's, and which source
    repositories the selection is read in.
  * ``POST /{project_id}/copy-selection`` — ``CopyProjectSelection``, DISPATCHED: answers 202 with
    the run; what it did is collected from ``GET /{target}/knowledge-import-runs/{run_id}``. The
    copy imports entry by entry and grows with the selection; it used to wait here and was cut by
    nginx's generic 60 s, then the stub's 120 s.

AuthZ (ADR-041): the caller must have ``view`` on the source for every kind being copied, and —
on the target — ``view`` for the preview or ``edit`` to copy. Both projects are resolved with
existence-hiding (cross-company / missing → 404). Gating happens in the handler because a copy
spans two projects and a conditionally-present set of kinds.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.rag.v1 import CopyProjectSelectionRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.routes.knowledge_import_runs import run_to_schema
from api_gateway.schemas.copy_selection import (
    CopyConflictItemModel,
    CopySelectionPreviewRequest,
    CopySelectionPreviewResponse,
    CopySelectionRequest,
)
from api_gateway.schemas.knowledge_import import KnowledgeImportRunSchema

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["copy"])


@router.post(
    "/{project_id}/copy-selection/preview",
    response_model=CopySelectionPreviewResponse,
)
async def preview_copy_selection(
    request: Request, project_id: str, body: CopySelectionPreviewRequest,
) -> CopySelectionPreviewResponse:
    """Where each selected entry would land in the target, without changing anything."""
    rpc_request = await _authorized(request, project_id, body, preview=True)
    try:
        preview = await request.app.state.grpc_pool.rag.preview_project_selection_copy(rpc_request)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return CopySelectionPreviewResponse(
        conflicts=[
            CopyConflictItemModel(
                source_fqn=c.source_fqn, kind=c.kind, source_label=c.source_label,
                target_fqn=c.target_fqn, existing_label=c.existing_label,
            )
            for c in preview.conflicts
        ],
        own_copy_source_fqns=list(preview.own_copy_source_fqns),
        clean_source_fqns=list(preview.clean_source_fqns),
        identical_source_fqns=list(preview.identical_source_fqns),
        repository_renames=dict(preview.repository_renames),
        unmapped_repositories=list(preview.unmapped_repositories),
    )


@router.post(
    "/{project_id}/copy-selection",
    response_model=KnowledgeImportRunSchema,
    status_code=status.HTTP_202_ACCEPTED,
)
async def copy_selection(
    request: Request, project_id: str, body: CopySelectionRequest,
) -> KnowledgeImportRunSchema:
    """Start copying the selection into the target: approved conflicts overwritten, the rest skipped."""
    rpc_request = await _authorized(request, project_id, body, preview=False)
    rpc_request.overwrite_source_fqns = list(body.overwrite_source_fqns)
    try:
        run = await request.app.state.grpc_pool.rag.copy_project_selection(rpc_request)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    logger.info(
        "copy_selection: %s -> %s run=%s state=%s conventions=%d knowledge=%d",
        project_id, body.target_project_id, run.run_id, run.state,
        len(body.convention_fqns), len(body.knowledge_fqns),
    )
    return run_to_schema(run)


async def _authorized(
    request: Request, source_id: str, body: CopySelectionPreviewRequest, *, preview: bool,
) -> CopyProjectSelectionRequest:
    """The RPC request for this selection, once the caller may read the source and act on the target:
    ``view`` there for a preview, ``edit`` for a copy.

    Fast local validation first (rag-service re-validates authoritatively), so a malformed
    selection is not answered with a permission question.
    """
    target_id = body.target_project_id
    refusal = _refusal(source_id, body)
    if refusal:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=refusal)
    target_action = "view" if preview else "edit"
    kinds: list[str] = []
    if body.convention_fqns:
        kinds.append("conventions")
    if body.knowledge_fqns:
        kinds.append("knowledge")
    for kind in kinds:
        await enforce_project_permission(request, source_id, feature=kind, action="view")
        await enforce_project_permission(request, target_id, feature=kind, action=target_action)
    return CopyProjectSelectionRequest(
        source_project_id=source_id,
        target_project_id=target_id,
        convention_fqns=body.convention_fqns,
        knowledge_fqns=body.knowledge_fqns,
        # Who is copying. The export behind this copy hands over the caller's own drafts and
        # nobody else's (AF-123), so the identity has to travel or the user's own selection
        # silently loses rows.
        caller_user_id=getattr(request.state, "user_id", "") or "",
    )


def _refusal(source_id: str, body: CopySelectionPreviewRequest) -> str:
    if not body.target_project_id:
        return "target_project_id is required"
    if source_id == body.target_project_id:
        return "Cannot copy a project's selection onto itself"
    if not body.convention_fqns and not body.knowledge_fqns:
        return "Selection is empty: pick at least one entry"
    return ""
