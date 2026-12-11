"""Project ticket-source bindings (ADR-056, ADR-173, ADR-174) — thin proxy.

REST surface under ``/projects/{project_id}/ticket-sources`` that lets users bind a
tracker project — a Redmine project, a GitHub repository's issues — to a Council
project, choose how far back it imports, list the bindings with their poll status and
backlog, toggle and remove them, and read the per-binding ingest journal. The binding's
``owner_id`` is the caller who bound it — the background poll runs under that user's
tracker key.

Sibling of ``document_sources`` (ADR-055). RBAC-gated per route on the
``project_feature:tickets`` resource (ADR-041): reads (list, journal) require
``tickets:view`` — the same grant that opens the Tickets page — and writes
(bind, pause/resume, remove) require ``tickets:edit``, so a role can hand out
self-service source management without project ownership. The project owner and
platform admin pass via the standard bypasses inside
``require_project_permission``. No business logic beyond shape translation
(``no-smart-api-gateway``).
"""
from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.graph.v1 import ListTicketStatusesRequest
from ai_council_proto.ai_council.state.v1 import (
    AddProjectTicketSourceRequest,
    DeleteProjectTicketSourceRequest,
    ListProjectTicketSourcesRequest,
    ListTicketIngestRunsRequest,
    ProjectTicketSource,
    SetProjectTicketSourceEnabledRequest,
    SetProjectTicketSourceImportSinceRequest,
    SetProjectTicketSourceStatusMappingRequest,
)
from ai_council_proto.ai_council.ticketing.v1 import ResolveProjectRequest
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from pydantic import BaseModel, Field

from api_gateway.dependencies import require_project_permission
from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.message_projection import project_message

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/projects", tags=["ticket-sources"])

# Per-route gating (mixed read/write router — see the conventions/knowledge
# precedent): ``view`` and ``edit`` stay independent so a role granted only
# ``edit`` can still write.
_view = Depends(require_project_permission("tickets", "view"))
_edit = Depends(require_project_permission("tickets", "edit"))

class AddTicketSourceBody(BaseModel):
    # ONE pasted link to any page of the project. The server address and the
    # identifier used to be two free-text fields, and on 2026-09-18 a person filled
    # them with the project page and the project's display name — both wrong, both
    # plausible. ticketing-service now derives and verifies the pair.
    project_url: str = Field(..., min_length=1)
    # Named by the caller, never defaulted: with two trackers a default would read a
    # GitHub link as a Redmine one (ADR-173). ticketing-service refuses an unknown one.
    provider: str = Field(..., min_length=1)
    # The oldest `updated_on` to import, epoch seconds — the same instant the person
    # chose among the counts `GET …/resolve` returned. Absent = the whole history.
    import_since: int | None = Field(default=None, ge=0)


class ImportSinceBody(BaseModel):
    # Epoch seconds, or null for the whole history (ADR-174).
    import_since: int | None = Field(default=None, ge=0)


# How a refused link reaches the browser. The detail is always ticketing-service's own
# sentence (what to paste, or what to fix in Settings). A Redmine key that Redmine
# rejects or restricts is a precondition of the BINDING, so UNAUTHENTICATED and
# PERMISSION_DENIED go out as 412 — never 401, which the UI's api-client answers by
# refreshing and then ending the Council session, and never 403, which is Council's
# own RBAC answer on this very route.
# Only the statuses whose meaning is this route's own; every other one — a malformed
# link (400), a project Redmine does not know (404), an outage (503) — is the gateway's
# one table (ADR-122).
_RESOLVE_FAILURE_HTTP: dict[GRPCStatus, int] = {
    GRPCStatus.FAILED_PRECONDITION: status.HTTP_412_PRECONDITION_FAILED,
    GRPCStatus.UNAUTHENTICATED: status.HTTP_412_PRECONDITION_FAILED,
    GRPCStatus.PERMISSION_DENIED: status.HTTP_412_PRECONDITION_FAILED,
}


class SetEnabledBody(BaseModel):
    enabled: bool


class StatusMappingBody(BaseModel):
    # {status_id: "open"|"awaiting_acceptance"|"done"|"rejected"} — what this
    # installation's tracker statuses MEAN (ADR-112). Validated by state-service,
    # which is the last hop before the column and the only one a direct gRPC caller
    # cannot bypass; its refusal names the offending status id and reaches the form
    # as a 400 through the standard translation.
    status_mapping: dict[str, str]


def _source_to_dict(src: ProjectTicketSource) -> dict[str, Any]:
    return {
        "id": src.id,
        "project_id": src.project_id,
        "provider": src.provider,
        "base_url": src.base_url,
        "project_identifier": src.project_identifier,
        "owner_id": src.owner_id or None,
        "enabled": bool(src.enabled),
        "last_poll_status": src.last_poll_status,
        "last_poll_error": src.last_poll_error,
        "last_polled_at": src.last_polled_at.seconds or None,
        # Declared here because the editor reads it back: a field the producer returns
        # and this projection drops is invisible to every test and to the form, which
        # would then open empty over a mapping that exists.
        "status_mapping": _decode_status_mapping(src.status_mapping),
        # ADR-174. null = the whole history, never a zero instant.
        "import_since": src.import_since.seconds or None,
        # How far the import has got; null where state-service did not count (only its
        # project listing counts) — a missing count is not an empty backlog.
        "records_total": src.records_total,
        "records_distilled": src.records_distilled,
        "records_pending": src.records_pending,
        # ADR-173: what an older reading of the tracker wrote and the sweep reads again. null
        # where not counted, or before a poll named the reading it used — not a zero.
        "records_to_reread": src.records_to_reread,
    }


def _decode_status_mapping(raw: str) -> dict[str, str]:
    """The binding's status classification, as an object the browser can render.

    Unreadable text becomes ``{}`` rather than an error: the listing's job is the poll
    status of every binding, and one malformed field must not take the page down. The
    editor then shows nothing classified, which is what the operator sees anyway when
    the column is empty — and re-saving repairs it, because the write hop validates.
    """
    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("ticket source carries an unreadable status_mapping")
        return {}
    if not isinstance(decoded, dict):
        return {}
    return {str(k): str(v) for k, v in decoded.items()}


async def _require_binding_in_project(
    pool: GRPCClientPool, project_id: str, source_id: str,
) -> ProjectTicketSource:
    """Reject a ``source_id`` that does not belong to the authorized project.

    The per-binding RPCs (journal, toggle, delete) address a bare ``source_id``;
    without this check a caller authorized on one project could operate on any
    other project's bindings (cross-company included) by using their own project
    id in the path. Unknown-or-foreign bindings 404 (existence-hiding).
    """
    try:
        resp = await pool.state.list_project_ticket_sources(
            ListProjectTicketSourcesRequest(project_id=project_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    for binding in resp.sources:
        if binding.id == source_id:
            return binding
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ticket source not found")


@router.get("/{project_id}/ticket-sources", dependencies=[_view])
async def list_ticket_sources(
    request: Request, project_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """List the tracker projects bound to a project, with poll status and backlog folded in."""
    pool = request.app.state.grpc_pool
    try:
        resp = await pool.state.list_project_ticket_sources(
            ListProjectTicketSourcesRequest(project_id=project_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return {"sources": [_source_to_dict(s) for s in resp.sources]}


@router.get("/{project_id}/ticket-sources/resolve", dependencies=[_edit])
async def resolve_ticket_source(
    request: Request,
    project_id: str,
    provider: str = Query(..., min_length=1),
    url: str = Query(..., min_length=1, description="A link to any page of the project"),
    since: list[int] = Query(  # noqa: B008 — FastAPI dep injection idiom
        default=[], description="Horizons to count, epoch seconds; 0 = the whole history",
    ),
) -> dict[str, Any]:
    """What a pasted link would bind, and how many tickets each horizon would bring.

    The first half of a bind (ADR-174): nothing is stored. The tracker answers under the
    CALLER's key, exactly as the bind will, so a link refused here is refused the same
    way there. A count the tracker could not give is ``null`` — never ``0``, which would
    read as "nothing to import".
    """
    user_id = getattr(request.state, "user_id", "") or ""
    pool = request.app.state.grpc_pool
    try:
        resolved = await pool.ticketing.resolve_project(
            ResolveProjectRequest(
                user_id=user_id, provider=provider, project_url=url,
                count_since=[Timestamp(seconds=moment) for moment in since],
            ),
        )
    except GRPCError as exc:
        raise _resolve_failure(exc, project_id) from exc
    return {
        "base_url": resolved.base_url,
        "project_identifier": resolved.project_identifier,
        "counts": [
            {
                "since": count.since.seconds or None,
                "tickets": count.tickets if count.known else None,
            }
            for count in resolved.counts
        ],
    }


def _resolve_failure(exc: GRPCError, project_id: str) -> HTTPException:
    answer = grpc_error_to_http_text(exc, overrides=_RESOLVE_FAILURE_HTTP)
    if answer.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR:
        logger.warning(
            "ResolveProject failed for project %s: %s", project_id, exc.message, exc_info=True,
        )
    return answer


@router.get("/{project_id}/ticket-sources/{source_id}/journal", dependencies=[_view])
async def list_ticket_ingest_runs(
    request: Request, project_id: str, source_id: str, limit: int = 25,
) -> dict[str, list[dict[str, Any]]]:
    """Ingest/distill journal for one binding (newest first) — admin observability."""
    pool = request.app.state.grpc_pool
    await _require_binding_in_project(pool, project_id, source_id)
    try:
        resp = await pool.state.list_ticket_ingest_runs(
            ListTicketIngestRunsRequest(source_id=source_id, limit=limit, offset=0),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    # EVERY field of the contract, derived from the message rather than listed — see the
    # sibling route in ``document_sources.py`` for the defect this shape prevents.
    return {"runs": [project_message(r) for r in resp.runs]}


@router.post("/{project_id}/ticket-sources", dependencies=[_edit])
async def add_ticket_source(
    request: Request, body: AddTicketSourceBody, project_id: str,
) -> dict[str, Any]:
    """Bind a tracker project, given one link to any of its pages, under the caller's key.

    ticketing-service resolves the link against the tracker first (the key's own server,
    the identifier the tracker reports, the listing the poll will run); only that
    canonical pair is stored. A link it refuses binds nothing. A binding the project
    cannot hold — a second tracker, a second repository, the same one twice — is refused
    by state-service with its reason, as 409.
    """
    user_id = getattr(request.state, "user_id", "") or ""
    if not user_id:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    pool = request.app.state.grpc_pool
    try:
        resolved = await pool.ticketing.resolve_project(
            ResolveProjectRequest(
                user_id=user_id, provider=body.provider, project_url=body.project_url,
            ),
        )
    except GRPCError as exc:
        raise _resolve_failure(exc, project_id) from exc
    add = AddProjectTicketSourceRequest(
        project_id=project_id,
        provider=body.provider,
        base_url=resolved.base_url,
        project_identifier=resolved.project_identifier,
        owner_id=user_id,
    )
    if body.import_since:
        add.import_since = Timestamp(seconds=body.import_since)
    try:
        resp = await pool.state.add_project_ticket_source(add)
    except GRPCError as exc:
        if exc.status == GRPCStatus.INVALID_ARGUMENT:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc.message)) from exc
        raise grpc_error_to_http_text(exc) from exc
    return _source_to_dict(resp.source)


@router.patch("/{project_id}/ticket-sources/{source_id}", dependencies=[_edit])
async def set_ticket_source_enabled(
    request: Request, body: SetEnabledBody, project_id: str, source_id: str,
) -> dict[str, bool]:
    """Enable or disable one binding (a disabled binding is skipped by the poll)."""
    pool = request.app.state.grpc_pool
    await _require_binding_in_project(pool, project_id, source_id)
    try:
        resp = await pool.state.set_project_ticket_source_enabled(
            SetProjectTicketSourceEnabledRequest(id=source_id, enabled=body.enabled),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return {"updated": bool(resp.updated)}


@router.put("/{project_id}/ticket-sources/{source_id}/import-since", dependencies=[_edit])
async def set_ticket_source_import_since(
    request: Request, body: ImportSinceBody, project_id: str, source_id: str,
) -> dict[str, Any]:
    """Move how far back one binding imports (ADR-174); ``null`` = the whole history.

    An earlier horizon makes the next sweeps fetch the history it uncovers; a later one
    removes nothing already imported — state-service's rule, stated there. The binding
    comes back as stored.
    """
    pool = request.app.state.grpc_pool
    await _require_binding_in_project(pool, project_id, source_id)
    req = SetProjectTicketSourceImportSinceRequest(id=source_id)
    if body.import_since:
        req.import_since = Timestamp(seconds=body.import_since)
    try:
        resp = await pool.state.set_project_ticket_source_import_since(req)
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    if not resp.updated:
        # Deleted between the ownership check and the write.
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ticket source not found")
    return _source_to_dict(resp.source)


@router.get("/{project_id}/ticket-sources/{source_id}/statuses", dependencies=[_view])
async def list_ticket_statuses(
    request: Request, project_id: str, source_id: str,
) -> dict[str, list[dict[str, Any]]]:
    """The status vocabulary this binding's tickets actually carry (ADR-112).

    Read from the projected tickets rather than from the tracker: it needs no Redmine
    credential, cannot disagree with what this project holds, and shows the status ID —
    which is what the mapping is keyed by and the one thing an operator cannot read off
    Redmine's own screens.

    An empty list means "nothing to classify yet", which covers both a binding that has
    not synced and one whose tickets predate the tracker's own classification. The editor
    says which, so an operator is never left looking at a silent empty form.
    """
    pool = request.app.state.grpc_pool
    binding = await _require_binding_in_project(pool, project_id, source_id)
    try:
        resp = await pool.graph.list_ticket_statuses(
            # The graph stores the PROVIDER KIND in `:Ticket.source_id`, never the
            # binding UUID (ADR-056 — the same value is the FQN segment), so the
            # vocabulary is scoped as tightly as the projection allows and no tighter.
            # Passing the UUID here matches nothing and answers "no statuses" — a
            # silence indistinguishable from a source that has not synced, which is
            # exactly what this route measured on the stand before the fix. The cost
            # (two Redmine bindings in one project share one vocabulary) is named in
            # the editor, where it is read.
            ListTicketStatusesRequest(
                project_id=project_id, source_id=binding.provider,
            ),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    payload = json.loads(resp.json_payload or '{"statuses": []}')
    return {"statuses": payload.get("statuses", [])}


@router.put(
    "/{project_id}/ticket-sources/{source_id}/status-mapping", dependencies=[_edit],
)
async def set_ticket_source_status_mapping(
    request: Request, body: StatusMappingBody, project_id: str, source_id: str,
) -> dict[str, bool]:
    """Store what this binding's tracker statuses MEAN (ADR-112).

    A PUT of the WHOLE mapping, not a patch of one entry: un-classifying a status is a
    real edit — it returns that status to the tracker's own answer — and a merge would
    make it unexpressible.
    """
    pool = request.app.state.grpc_pool
    await _require_binding_in_project(pool, project_id, source_id)
    try:
        resp = await pool.state.set_project_ticket_source_status_mapping(
            SetProjectTicketSourceStatusMappingRequest(
                id=source_id, status_mapping=json.dumps(body.status_mapping),
            ),
        )
    except GRPCError as exc:
        if exc.status is GRPCStatus.INVALID_ARGUMENT:
            # state-service named the offending status id; that sentence is what the
            # person editing the form needs, and a generic 503 would throw it away.
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, detail=str(exc.message),
            ) from exc
        raise grpc_error_to_http_text(exc) from exc
    return {"updated": bool(resp.updated)}


@router.delete("/{project_id}/ticket-sources/{source_id}", dependencies=[_edit])
async def delete_ticket_source(
    request: Request, project_id: str, source_id: str,
) -> dict[str, bool]:
    """Remove a tracker-project binding from the Council project."""
    pool = request.app.state.grpc_pool
    await _require_binding_in_project(pool, project_id, source_id)
    try:
        resp = await pool.state.delete_project_ticket_source(
            DeleteProjectTicketSourceRequest(id=source_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    return {"deleted": bool(resp.deleted)}
