"""User-facing project knowledge import endpoint (T12.2.d, P12.2; dispatched since ADR-215).

Thin proxy to rag-service ``ImportProjectKnowledge`` RPC. Accepts a canonical bundle as the raw
HTTP body bytes and answers **202 with the run** rag-service started; what the import did is
collected from ``GET /{project_id}/knowledge-import-runs/{run_id}``
(``routes/knowledge_import_runs.py``).

Why it no longer waits: an import costs a fraction of a second per entry and grows with the
bundle. Waiting for it here put a transport deadline on it — 570 s, derived from a budget
rag-service never enforced — and on 2026-10-23 an import of 3 361 entries was cut at 569 s; the
person read "DEADLINE_EXCEEDED without saying why" while 1 640 entries stood written and unbound.
What is left on this call is parsing the bundle and starting a task, so the stub's generic
deadline is doing its real job: a liveness guard (case 1 of the budgeted-RPC convention).

Auth model
----------

Same shape as the export endpoint (T12.1):

  * Authenticated session required (``request.state.user_id``).
  * Caller must be the project owner OR ``role="admin"``; legacy
    rows with empty ``owner_id`` → admin-only (no silent multi-tenant
    leak).
  * Non-owners get **404** (not 403) so attackers cannot probe
    project ids by diffing status codes.

Body shape
----------

Body is the bundle bytes verbatim — UTF-8 canonical JSON exactly as
produced by ``build_export_envelope``.  No JSON parsing happens at
this layer; the rag-service handler delegates to the shared parser
which raises ``InvalidBundleError`` on structural / version /
count violations.  Those errors surface here as 400 with the
parser's reason code in the detail so operators see what's wrong
without inspecting logs.

Body size cap
-------------

Hard cap at ``_MAX_BUNDLE_BYTES`` to defend against pathological
uploads.  Real production bundles already reach 24 MB (observed
2026-07-03) and grow with the knowledge base, so the cap is set an
order of magnitude above that — a firebreak against runaway uploads
and memory-DoS attempts, not a product limit.  Body that exceeds
returns 413 (Payload Too Large) before any downstream RPC fires. A bundle that does not parse is
refused by rag-service at the call — 400 with the parser's reason code — before a run exists.

Keep in sync with ``client_max_body_size`` in ``ui/nginx.conf``,
which must stay ABOVE this cap so oversized uploads reach this
handler and fail with a JSON 413 instead of nginx's bare HTML page.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.rag.v1 import ImportProjectKnowledgeRequest
from fastapi import APIRouter, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.routes.knowledge_import_runs import run_to_schema
from api_gateway.schemas.knowledge_import import KnowledgeImportRunSchema

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["import"])


# Sanity cap: 256 MB.  Real bundles already reach 24 MB and keep
# growing; the cap is a firebreak against pathological uploads, not a
# product limit.  ui/nginx.conf client_max_body_size sits above this.
_MAX_BUNDLE_BYTES = 256 * 1024 * 1024


@router.post(
    "/{project_id}/import-knowledge",
    response_model=KnowledgeImportRunSchema,
    status_code=status.HTTP_202_ACCEPTED,
)
async def import_project_knowledge(
    request: Request,
    project_id: str,
) -> KnowledgeImportRunSchema:
    """Start importing a canonical-JSON knowledge bundle into the target project.

    Answers with the run: ``RUNNING`` for a new import, or the run already importing the same
    bundle into this project. Not retried — a repeat would re-attach anyway, but the body is
    the whole bundle and a second upload is the caller's to decide.
    """
    # --- AuthZ: same rule as the export endpoint (project-config act). ---
    # Owner, admin, company manager, or a ``project_feature:settings:edit``
    # grant; denials surface as 404 (existence hiding), and a legacy row with
    # no ``owner_id`` gets no owner bypass.
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    await enforce_project_permission(
        request, project_id, feature="settings", action="edit", hide_denial=True,
    )
    body = await _read_bundle(request)

    try:
        run = await request.app.state.grpc_pool.rag.import_project_knowledge(
            ImportProjectKnowledgeRequest(project_id=project_id, bundle=body),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        # INVALID_ARGUMENT carries the parser's "<code>: <detail>" (UnsupportedFormatVersion,
        # ExportedCountMismatch, DuplicateFqn, ...), which the table forwards as the 400's detail.
        raise grpc_error_to_http_text(exc) from exc

    logger.info(
        "import_knowledge: project=%s by_user=%s run=%s state=%s bytes=%d",
        project_id, user_id, run.run_id, run.state, len(body),
    )
    return run_to_schema(run)


async def _read_bundle(request: Request) -> bytes:
    """The request body, refused before buffering when it declares more than the cap.

    Without the pre-read check `await request.body()` would buffer a multi-GB upload into RAM
    before the post-read length check fires (memory DoS). Reverse proxies enforce their own
    `client_max_body_size` upstream, but the dev / direct-curl path has no other defence. The
    header may be missing (chunked transfer); then the post-read check holds.
    """
    declared = _declared_size(request)
    if declared > _MAX_BUNDLE_BYTES:
        raise _too_large(f"{declared} bytes > {_MAX_BUNDLE_BYTES} limit (rejected pre-read)")
    body = await request.body()
    if not body:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Bundle body is empty")
    if len(body) > _MAX_BUNDLE_BYTES:
        raise _too_large(f"{len(body)} bytes > {_MAX_BUNDLE_BYTES} limit")
    return body


def _declared_size(request: Request) -> int:
    """The Content-Length the client declared, or 0 when it declared none."""
    header = request.headers.get("content-length")
    if header is None:
        return 0
    try:
        return int(header)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid Content-Length header: {header!r}",
        ) from exc


def _too_large(sizes: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"Bundle exceeds maximum size: {sizes}",
    )
