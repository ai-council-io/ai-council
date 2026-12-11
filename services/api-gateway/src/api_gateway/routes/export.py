"""User-facing project knowledge export endpoint (T12.1).

Thin proxy to rag-service ``ExportProjectKnowledge`` RPC.  Returns the
canonical v1.0 JSON bundle as an HTTP download.

Auth model
----------

  * Authenticated session required (``request.state.user_id`` stamped by
    AuthMiddleware).
  * Caller must be the project owner OR have role ``admin``.  Non-owners
    get **404** (not 403) — same existence-hiding pattern T10.4.followup-d
    established for task-scoped endpoints, so the URL space looks empty
    to attackers probing for project ids they don't own.

Content delivery
----------------

  * ``media_type="application/json"`` so the browser / curl pretty-prints.
  * ``Content-Disposition: attachment; filename="..."`` so the browser
    saves rather than displays.  Filename derived from the project name
    + the exporter's ``exported_at`` so multiple exports don't collide
    in the user's Downloads folder.
  * Response body is the raw bundle bytes — no JSON re-encoding (the
    bundle is already byte-deterministic per the export-format spec;
    re-serialising would reorder keys and break that invariant).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime

from ai_council_proto.ai_council.rag.v1 import ExportProjectKnowledgeRequest
from fastapi import APIRouter, HTTPException, Request, Response, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.content_disposition import content_disposition
from api_gateway.dependencies import enforce_project_permission
from api_gateway.grpc_errors import grpc_error_to_http_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["export"])


# Filename sanitiser: strip everything that isn't safe in HTTP
# Content-Disposition / cross-OS filesystems.  Conservative whitelist
# beats per-OS escaping logic — we render the safe form, the real
# project_id stays in the response body's source.project_id field.
_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def knowledge_bundle_filename(
    project_name: str, project_id: str, *, dated: datetime | None = None,
) -> str:
    """Build a Downloads-folder-friendly filename for a knowledge bundle.

    Format: ``ai-council-knowledge-<safe_name>-<short_id>-<YYYYMMDD>.json``
    so the operator can tell exports apart by project + day at a glance.
    ``dated`` is the bundle's own day — an archive taken when a project was
    deleted (ADR-180) is named for that day, not for the day it is downloaded.
    """
    safe_name = _FILENAME_SAFE_RE.sub("-", project_name).strip("-") or "project"
    short_id = project_id[:8] if project_id else "unknown"
    stamp = (dated or datetime.now(UTC)).strftime("%Y%m%d")
    return f"ai-council-knowledge-{safe_name}-{short_id}-{stamp}.json"


@router.get("/{project_id}/export-knowledge")
async def export_project_knowledge(
    request: Request,
    project_id: str,
    include_all_drafts: bool = False,
) -> Response:
    """Download the project's canonical-JSON knowledge bundle.

    ``include_all_drafts`` puts other users' private drafts in the bundle. It is
    off by default and gated separately (``knowledge:export_drafts``), because it
    is the only surface in the product that hands one person's unpublished notes
    to another. It exists because the alternative is worse in the one case that
    needs it: a project moving between installations would otherwise leave
    everybody's notebooks behind, silently. Whoever uses it leaves a trace — the
    response says so and rag-service writes an audit row.
    """
    grpc_pool = request.app.state.grpc_pool

    # --- AuthZ: exporting the whole knowledge base is a project-config act. ---
    # Owner, admin, company manager, or a role granting
    # ``project_feature:settings:edit`` (NOT plain settings:view — a bundle is a
    # bulk data export, not a look at the config). Denials surface as 404
    # (existence hiding) so an attacker cannot distinguish "exists but not
    # yours" from "does not exist" by diffing status codes; legacy rows with no
    # ``owner_id`` get no owner bypass, which is what stops any authenticated
    # user from exporting pre-T1.8.a multi-tenant data.
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    project = await enforce_project_permission(
        request, project_id, feature="settings", action="edit", hide_denial=True,
    )

    # The all-drafts override is its own permission, checked AFTER the base gate
    # so a caller who cannot export at all still gets the 404 that hides the
    # project. A 403 here is deliberate and not hidden: the caller has already
    # proven they may export this project, so refusing the wider form tells them
    # nothing they did not know, and an opaque 404 would leave them guessing why
    # a checkbox they can see does not work.
    if include_all_drafts:
        await enforce_project_permission(
            request, project_id,
            feature="knowledge", action="export_drafts",
            denial_detail=(
                "Exporting other users' private drafts requires the "
                "knowledge:export_drafts permission"
            ),
        )

    # --- Delegate to rag-service for the actual envelope build. ---
    try:
        resp = await grpc_pool.rag.export_project_knowledge(
            ExportProjectKnowledgeRequest(
                project_id=project_id,
                # Identity, not authorisation: a draft belongs to its author, so
                # the domain hands over the caller's own and withholds the rest
                # (AF-123).
                caller_user_id=user_id,
                include_all_drafts=include_all_drafts,
            ),
        )
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        # Map rag-service exception → HTTP status per the contract in
        # rag_service.servicer.export_project_knowledge.
        if exc.status == GRPCStatus.NOT_FOUND:
            # Race: project deleted between our get_project and the
            # rag-service call.  Same 404 the non-owner path returns —
            # operator sees a uniform "not found" regardless of cause.
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Project not found",
            ) from exc
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=exc.message or "Invalid project_id",
            ) from exc
        if exc.status == GRPCStatus.UNAVAILABLE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=exc.message or "Export pipeline unavailable",
            ) from exc
        logger.exception(
            "rag.export_project_knowledge failed: project=%s status=%s",
            project_id, exc.status,
        )
        raise grpc_error_to_http_text(exc) from exc

    dropped = dict(resp.dropped)
    logger.info(
        "export_knowledge: project=%s by_user=%s conventions=%d knowledge=%d "
        "bytes=%d withheld=%s all_drafts=%s",
        project_id, user_id,
        resp.convention_count, resp.knowledge_entry_count,
        len(resp.bundle),
        dropped or "nothing",
        include_all_drafts,
    )

    filename = knowledge_bundle_filename(project.name, project_id)
    headers = {
        "Content-Disposition": content_disposition(filename),
        # Echo counts in headers so the UI can show toast progress
        # without re-parsing the bundle.
        "X-AI-Council-Convention-Count": str(resp.convention_count),
        "X-AI-Council-Knowledge-Count": str(resp.knowledge_entry_count),
    }
    # ALWAYS present, `none` when the policy discarded nothing. A conditional
    # header cannot be read: its absence means either "nothing was withheld" or
    # "this gateway has no such header", and a client cannot tell which. Stating
    # it is one word and removes the ambiguity.
    headers["X-AI-Council-Withheld"] = (
        ",".join(f"{reason}={count}" for reason, count in sorted(dropped.items()))
        if dropped
        else "none"
    )
    # Stated for the same reason as the line above, and more so: a bundle
    # carrying other people's private drafts must say that it does. Whoever
    # receives the file downstream can then tell the two kinds apart without
    # opening it and comparing owner emails.
    headers["X-AI-Council-All-Drafts"] = "true" if include_all_drafts else "false"
    return Response(
        content=resp.bundle,
        media_type="application/json",
        headers=headers,
    )
