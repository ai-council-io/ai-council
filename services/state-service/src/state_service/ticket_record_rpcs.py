"""The ticket-record RPCs: records, the ingest-run journal and the distillation queue."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    GetTicketDistillQueueRequest,
    GetTicketDistillQueueResponse,
    ListSharedDistillNotesRequest,
    ListSharedDistillNotesResponse,
    ListTicketIngestRunsRequest,
    ListTicketIngestRunsResponse,
    ListTicketRecordsRequest,
    ListTicketRecordsResponse,
    MarkTicketRecordsStaleRequest,
    MarkTicketRecordsStaleResponse,
    RecordTicketIngestRunRequest,
    RecordTicketIngestRunResponse,
    UpsertTicketRecordRequest,
    UpsertTicketRecordResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    TicketIngestRun as ProtoTicketIngestRun,
)
from ai_council_proto.ai_council.state.v1 import (
    TicketRecord as ProtoTicketRecord,
)

from state_service.models import (
    TicketIngestRun,
    TicketRecord,
)
from state_service.wire_time import _dt_from_ts, _ts_or_empty

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _ticket_record_to_proto(
    row: TicketRecord,
) -> ProtoTicketRecord:
    return ProtoTicketRecord(
        source_id=row.source_id,
        external_id=row.external_id,
        fingerprint=row.fingerprint,
        subject=row.subject,
        updated_on=_ts_or_empty(row.updated_on),
        distill_status=row.distill_status,
        distill_error=row.distill_error,
        knowledge_fqn=row.knowledge_fqn,
        graph_fqn=row.graph_fqn,
        last_distilled_at=_ts_or_empty(row.last_distilled_at),
        reading_version=row.reading_version,
    )


def _ticket_ingest_run_to_proto(
    row: TicketIngestRun,
) -> ProtoTicketIngestRun:
    return ProtoTicketIngestRun(
        id=row.id,
        source_id=row.source_id,
        external_id=row.external_id,
        ticket_subject=row.ticket_subject,
        status=row.status,
        entries_written=row.entries_written,
        error=row.error,
        # Absent, not false, when the run predates the measurement — see the proto comment.
        corrected=row.corrected,
        attempts=row.attempts,
        # NULL — a run predating the measurement — flattens to an empty list here,
        # because `repeated` has no absent state on the wire. That is a real limit and
        # the reason the ADMIN surface takes its denominator from
        # `ListAgentImpediments.runs_examined`, which skips NULL rows, rather than
        # from the length of any list. A per-source journal panel that ever renders
        # this field must carry the same distinction some other way.
        refused_tools=list(row.refused_tools or []),
        started_at=_ts_or_empty(row.started_at),
        finished_at=_ts_or_empty(row.finished_at),
    )


class TicketRecordRpcs:
    """The ticket record, ingest-run and distillation-queue RPCs."""

    _repo: StateRepository

    async def list_ticket_records(
        self, list_ticket_records_request: ListTicketRecordsRequest,
    ) -> ListTicketRecordsResponse:
        req = list_ticket_records_request
        rows = await self._repo.list_ticket_records(
            req.source_id,
            external_ids=list(req.external_ids),
            distill_status=req.distill_status,
            distilled_since=_dt_from_ts(req.distilled_since),
            limit=req.limit,
            read_before_version=req.read_before_version,
        )
        return ListTicketRecordsResponse(
            records=[_ticket_record_to_proto(r) for r in rows],
        )

    async def list_shared_distill_notes(
        self, list_shared_distill_notes_request: ListSharedDistillNotesRequest,
    ) -> ListSharedDistillNotesResponse:
        """Distilled records whose note another distilled record also holds (AF-147)."""
        rows = await self._repo.list_shared_distill_notes(
            list_shared_distill_notes_request.source_id,
        )
        return ListSharedDistillNotesResponse(
            records=[_ticket_record_to_proto(r) for r in rows],
        )

    async def upsert_ticket_record(
        self, upsert_ticket_record_request: UpsertTicketRecordRequest,
    ) -> UpsertTicketRecordResponse:
        r = upsert_ticket_record_request.record
        row = await self._repo.upsert_ticket_record(
            source_id=r.source_id,
            external_id=r.external_id,
            fingerprint=r.fingerprint,
            subject=r.subject,
            updated_on=_dt_from_ts(r.updated_on),
            distill_status=r.distill_status or "pending",
            distill_error=r.distill_error,
            knowledge_fqn=r.knowledge_fqn,
            graph_fqn=r.graph_fqn,
            last_distilled_at=_dt_from_ts(r.last_distilled_at),
            reading_version=r.reading_version,
        )
        return UpsertTicketRecordResponse(
            record=_ticket_record_to_proto(row),
        )

    async def mark_ticket_records_stale(
        self, mark_ticket_records_stale_request: MarkTicketRecordsStaleRequest,
    ) -> MarkTicketRecordsStaleResponse:
        req = mark_ticket_records_stale_request
        marked = await self._repo.mark_ticket_records_stale(
            req.source_id, list(req.external_ids),
        )
        return MarkTicketRecordsStaleResponse(marked=marked)

    async def record_ticket_ingest_run(
        self, record_ticket_ingest_run_request: RecordTicketIngestRunRequest,
    ) -> RecordTicketIngestRunResponse:
        r = record_ticket_ingest_run_request.run
        row = await self._repo.record_ticket_ingest_run(
            source_id=r.source_id,
            external_id=r.external_id,
            ticket_subject=r.ticket_subject,
            status=r.status,
            entries_written=r.entries_written,
            error=r.error,
            corrected=r.corrected,
            attempts=r.attempts,
            refused_tools=list(r.refused_tools),
            finished_at=_dt_from_ts(r.finished_at),
        )
        return RecordTicketIngestRunResponse(
            run=_ticket_ingest_run_to_proto(row),
        )

    async def list_ticket_ingest_runs(
        self, list_ticket_ingest_runs_request: ListTicketIngestRunsRequest,
    ) -> ListTicketIngestRunsResponse:
        req = list_ticket_ingest_runs_request
        rows = await self._repo.list_ticket_ingest_runs(
            req.source_id, req.limit, req.offset,
        )
        return ListTicketIngestRunsResponse(
            runs=[_ticket_ingest_run_to_proto(r) for r in rows],
        )

    async def get_ticket_distill_queue(
        self, get_ticket_distill_queue_request: GetTicketDistillQueueRequest,
    ) -> GetTicketDistillQueueResponse:
        """How much of a project's ticket distillation waits, and how much went to the agent
        since the instant asked about (KC-2.18). The day is the caller's: it names it."""
        req = get_ticket_distill_queue_request
        if not req.project_id:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, "project_id is required")
        if req.since is None or not req.since.seconds:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "since is required: a count with no start reads as all of history",
            )
        since = datetime.fromtimestamp(req.since.seconds, tz=UTC)
        pending, handed = await self._repo.ticket_distill_queue(req.project_id, since)
        return GetTicketDistillQueueResponse(pending=pending, handed_since=handed)
