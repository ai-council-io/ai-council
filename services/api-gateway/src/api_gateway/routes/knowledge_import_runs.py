"""Read back a dispatched knowledge import or copy (ADR-215).

`POST /import-knowledge` and `POST /copy-selection` answer with the run they started; this route
is where a caller collects how far it has got and, once it is done, what it did. A poll is a map
lookup in rag-service, so it is retried like any read.

Gated per route, not at the include site, because two different grants start a run here: an
import needs `settings:edit` (and `knowledge:edit` at its router), a copy needs `edit` on the
target for the kinds it carries. The poll asks for the grant that could have started a run of
THIS kind, after reading which kind it is — a reader who could not have started the run learns
nothing from it, and a run id is a digest of the request, never a capability.
"""

from __future__ import annotations

from dataclasses import fields

from ai_council_proto.ai_council.rag.v1 import (
    GetKnowledgeImportRunRequest,
    KnowledgeImportRun,
    KnowledgeImportRunState,
)
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http
from api_gateway.grpc_retry import retry_idempotent_grpc
from api_gateway.schemas.knowledge_import import (
    CopyOutcomeSchema,
    KnowledgeImportResultSchema,
    KnowledgeImportRunSchema,
)

router = APIRouter(prefix="/api/v1/projects", tags=["import"])

@router.get(
    "/{project_id}/knowledge-import-runs/{run_id}",
    response_model=KnowledgeImportRunSchema,
)
async def get_knowledge_import_run(
    project_id: str, run_id: str, request: Request,
) -> KnowledgeImportRunSchema:
    """How far a dispatched import or copy into ``project_id`` has got, and what it did."""
    try:
        run = await retry_idempotent_grpc(
            lambda: request.app.state.grpc_pool.rag.get_knowledge_import_run(
                GetKnowledgeImportRunRequest(project_id=project_id, run_id=run_id),
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    await _enforce_may_follow(request, project_id, run.kind)
    return run_to_schema(run)


async def _enforce_may_follow(request: Request, project_id: str, kind: str) -> None:
    """Pass when the caller holds a grant that starts a run of ``kind`` here; otherwise 404.

    An import is started with `settings:edit`; a copy with `edit` on the conventions or the
    knowledge it carries. A run this project does not have (UNKNOWN) carries no kind and no data,
    so anyone who could have started either is answered. 404 rather than 403, as the import route
    answers: a project the caller may not import into is not confirmed to exist.
    """
    features: list[str] = []
    if kind != "copy":
        features.append("settings")
    if kind != "import":
        features.append("conventions")
        features.append("knowledge")
    refusal = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    for feature in features:
        try:
            await enforce_project_permission(
                request, project_id, feature=feature, action="edit", hide_denial=True,
            )
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
            refusal = exc
        else:
            return
    raise refusal


def run_to_schema(run: KnowledgeImportRun) -> KnowledgeImportRunSchema:
    """One run as the REST surface carries it; the result is built from the proto's own fields."""
    result = run.result
    copy = run.copy
    return KnowledgeImportRunSchema(
        run_id=run.run_id,
        state=_state_name(run.state),
        kind=run.kind,
        phase=run.phase,
        entries_done=run.entries_done,
        entries_total=run.entries_total,
        result=None if result is None else KnowledgeImportResultSchema(
            **{f.name: getattr(result, f.name) for f in fields(result)},
        ),
        copy_outcome=None if copy is None else CopyOutcomeSchema(
            **{f.name: getattr(copy, f.name) for f in fields(copy)},
        ),
        failure_reason=run.failure_reason,
    )


def _state_name(value: object) -> str:
    """The enum's NAME, read off the generated enum — `==` on the value (AF-228)."""
    for member in KnowledgeImportRunState:
        if member.value == int(value):  # type: ignore[call-overload]
            return str(member.name)
    return str(KnowledgeImportRunState.UNSPECIFIED.name)
