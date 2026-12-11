"""Project deletion and clear (ADR-180): the purge mark, archives, orphan sweeps, vector reconciles."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import betterproto
import grpclib
from ai_council_proto.ai_council.state.v1 import (
    ClearProjectPurgeRequest,
    GetOrphanSweepRequest,
    GetOrphanSweepResponse,
    GetProjectArchiveRequest,
    GetVectorReconcileRequest,
    GetVectorReconcileResponse,
    ListProjectArchivesRequest,
    ListProjectArchivesResponse,
    OrphanScope,
    ProjectArchiveInfo,
    RecordOrphanSweepRequest,
    RecordOrphanSweepResponse,
    RecordVectorReconcileResponse,
    SaveProjectArchiveRequest,
    SetProjectPurgeErrorRequest,
    SetProjectPurgeRequest,
    VectorReconcileCollection,
    VectorReconcilePass,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_proto.ai_council.state.v1 import (
    ProjectArchive as ProtoProjectArchive,
)
from ai_council_shared.tenant_scope import company_filter

from state_service.models import (
    ProjectArchive,
    VectorReconcile,
)
from state_service.project_purge_kinds import PURGE_KINDS
from state_service.project_wire import _CLEAR_COUNTS, _project_to_proto
from state_service.request_checks import require_uuid as _require_uuid
from state_service.wire_time import _unix

if TYPE_CHECKING:
    from state_service.repository import StateRepository


#: Why an archive was written (ADR-180), as the table's CHECK spells it.
_ARCHIVE_REASONS = frozenset({"delete", "orphan"})


def _required(value: str, name: str) -> str:
    stripped = (value or "").strip()
    if not stripped:
        raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, f"{name} is required")
    return stripped


def _archive_info_to_proto(a: ProjectArchive) -> ProjectArchiveInfo:
    return ProjectArchiveInfo(
        id=a.id,
        project_id=a.project_id,
        project_name=a.project_name,
        company_id=a.company_id or "",
        archived_by=a.archived_by,
        reason=a.reason,
        archived_at=int(a.archived_at.timestamp()) if a.archived_at else 0,
        knowledge_entries=a.knowledge_entries,
        conventions=a.conventions,
        bundle_bytes=a.bundle_bytes,
    )


def _reconcile_pass(row: VectorReconcile) -> VectorReconcilePass:
    return VectorReconcilePass(
        started_at=_unix(row.started_at),
        finished_at=_unix(row.finished_at),
        interval_seconds=row.interval_seconds,
        failure=row.failure,
        collections=[VectorReconcileCollection().from_pydict(c) for c in row.collections or []],
    )


class ProjectPurgeRpcs:
    """The purge, archive, orphan-sweep and vector-reconcile RPCs."""

    _repo: StateRepository

    async def set_project_purge(
        self, set_project_purge_request: SetProjectPurgeRequest,
    ) -> ProtoProject:
        req = set_project_purge_request
        project_id = _require_uuid(req.project_id, "project_id")
        if req.kind not in PURGE_KINDS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"a purge is 'delete' or 'clear', not {req.kind!r}",
            )
        project, refusal = await self._repo.set_project_purge(
            project_id, kind=req.kind, requested_by=req.requested_by,
        )
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"project not found: {project_id}",
            )
        if refusal:
            raise grpclib.GRPCError(grpclib.const.Status.FAILED_PRECONDITION, refusal)
        return _project_to_proto(project)

    async def set_project_purge_error(
        self, set_project_purge_error_request: SetProjectPurgeErrorRequest,
    ) -> ProtoProject:
        req = set_project_purge_error_request
        project_id = _require_uuid(req.project_id, "project_id")
        error = _required(req.error, "error")
        project = await self._repo.set_project_purge_error(project_id, error)
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"no purge is set on project {project_id} — nothing to record a failure on",
            )
        return _project_to_proto(project)

    async def clear_project_purge(
        self, clear_project_purge_request: ClearProjectPurgeRequest,
    ) -> ProtoProject:
        req = clear_project_purge_request
        project_id = _require_uuid(req.project_id, "project_id")
        if not betterproto.serialized_on_wire(req.outcome):
            # Zeros recorded for a clear nobody measured would read "it removed nothing".
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "a finished clear carries what it measured (outcome)",
            )
        outcome = {name: getattr(req.outcome, name) for name in _CLEAR_COUNTS}
        project, refused = await self._repo.clear_project_purge(
            project_id, {"requested_by": req.outcome.requested_by, **outcome},
        )
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"project not found: {project_id}",
            )
        if refused:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "the project is being deleted; its purge ends with the project, not before",
            )
        return _project_to_proto(project)

    async def save_project_archive(
        self, save_project_archive_request: SaveProjectArchiveRequest,
    ) -> ProjectArchiveInfo:
        req = save_project_archive_request
        project_id = _require_uuid(req.project_id, "project_id")
        if req.reason not in _ARCHIVE_REASONS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"an archive's reason is 'delete' or 'orphan', not {req.reason!r}",
            )
        if not req.bundle:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "an archive needs the export bundle; an empty one keeps nothing",
            )
        archive = await self._repo.save_project_archive(
            project_id=project_id,
            project_name=req.project_name,
            company_id=req.company_id,
            archived_by=req.archived_by,
            reason=req.reason,
            bundle=bytes(req.bundle),
            knowledge_entries=req.knowledge_entries,
            conventions=req.conventions,
        )
        return _archive_info_to_proto(archive)

    async def list_project_archives(
        self, list_project_archives_request: ListProjectArchivesRequest,
    ) -> ListProjectArchivesResponse:
        company_id = company_filter(list_project_archives_request.scope)
        archives = await self._repo.list_project_archives(company_id)
        return ListProjectArchivesResponse(
            archives=[_archive_info_to_proto(a) for a in archives],
        )

    async def get_project_archive(
        self, get_project_archive_request: GetProjectArchiveRequest,
    ) -> ProtoProjectArchive:
        archive_id = _require_uuid(get_project_archive_request.archive_id, "archive_id")
        archive = await self._repo.get_project_archive(archive_id)
        if archive is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"archive not found: {archive_id}",
            )
        return ProtoProjectArchive(info=_archive_info_to_proto(archive), bundle=archive.bundle)

    async def record_orphan_sweep(
        self, record_orphan_sweep_request: RecordOrphanSweepRequest,
    ) -> RecordOrphanSweepResponse:
        req = record_orphan_sweep_request
        await self._repo.record_orphan_sweep(
            interval_seconds=req.interval_seconds,
            failure=req.failure,
            scopes_seen=req.scopes_seen,
            live_projects=req.live_projects,
            orphans=[orphan.to_pydict() for orphan in req.orphans],
        )
        return RecordOrphanSweepResponse()

    async def get_orphan_sweep(
        self, get_orphan_sweep_request: GetOrphanSweepRequest,
    ) -> GetOrphanSweepResponse:
        """The sweep's last look; `swept=False` when it never looked — never a zeroed answer,
        which would read as a look that found no orphans."""
        del get_orphan_sweep_request
        snapshot = await self._repo.get_orphan_sweep()
        if snapshot is None:
            return GetOrphanSweepResponse(swept=False)
        return GetOrphanSweepResponse(
            swept=True,
            swept_at=_unix(snapshot.swept_at),
            interval_seconds=snapshot.interval_seconds,
            failure=snapshot.failure,
            scopes_seen=snapshot.scopes_seen,
            live_projects=snapshot.live_projects,
            orphans=[OrphanScope().from_pydict(row) for row in snapshot.orphans or []],
        )

    async def record_vector_reconcile(
        self, vector_reconcile_pass: VectorReconcilePass,
    ) -> RecordVectorReconcileResponse:
        """Keep what one pass of the vector index reconcile did (ADR-191).

        A pass without its times is refused: a start of 0 would read as "never ran" to one reader
        and as 1970 to another, and a finish before the start as a pass that took no time.
        """
        req = vector_reconcile_pass
        if req.started_at <= 0 or req.finished_at < req.started_at:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"a vector reconcile pass needs its start and its finish: started_at="
                f"{req.started_at}, finished_at={req.finished_at}",
            )
        await self._repo.record_vector_reconcile(
            started_at=datetime.fromtimestamp(req.started_at, UTC),
            finished_at=datetime.fromtimestamp(req.finished_at, UTC),
            interval_seconds=req.interval_seconds,
            failure=req.failure,
            removed=sum(c.removed_absent + c.removed_retired for c in req.collections),
            collections=[collection.to_pydict() for collection in req.collections],
        )
        return RecordVectorReconcileResponse()

    async def get_vector_reconcile(
        self, get_vector_reconcile_request: GetVectorReconcileRequest,
    ) -> GetVectorReconcileResponse:
        """The latest pass and the latest that removed something; `reconciled=False` when no pass
        ever ran — never a zeroed pass, which would read as one that found the index clean."""
        del get_vector_reconcile_request
        latest, last_removal = await self._repo.get_vector_reconcile()
        if latest is None:
            return GetVectorReconcileResponse(reconciled=False)
        return GetVectorReconcileResponse(
            reconciled=True,
            latest=_reconcile_pass(latest),
            last_removal=_reconcile_pass(last_removal) if last_removal else VectorReconcilePass(),
        )
