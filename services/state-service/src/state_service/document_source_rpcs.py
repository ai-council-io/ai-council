"""The document-source RPCs: a person's credential, a project's bindings, files and ingest runs."""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AddProjectDocumentSourceRequest,
    AddProjectDocumentSourceResponse,
    DeleteDocSourceCredentialRequest,
    DeleteDocSourceCredentialResponse,
    DeleteProjectDocumentSourceRequest,
    DeleteProjectDocumentSourceResponse,
    DocSourceCredentialEntry,
    DocumentSourcePollItem,
    GetDocSourceCredentialRequest,
    GetDocSourceCredentialResponse,
    ListDocumentIngestRunsRequest,
    ListDocumentIngestRunsResponse,
    ListDocumentSourceFilesRequest,
    ListDocumentSourceFilesResponse,
    ListDocumentSourcesForPollRequest,
    ListDocumentSourcesForPollResponse,
    ListProjectDocumentSourcesRequest,
    ListProjectDocumentSourcesResponse,
    MarkDocumentSourceFilesStaleRequest,
    MarkDocumentSourceFilesStaleResponse,
    RecordDocumentIngestRunRequest,
    RecordDocumentIngestRunResponse,
    SetProjectDocumentSourceEnabledRequest,
    SetProjectDocumentSourceEnabledResponse,
    SetProjectDocumentSourcePollStatusRequest,
    SetProjectDocumentSourcePollStatusResponse,
    UpsertDocSourceCredentialRequest,
    UpsertDocSourceCredentialResponse,
    UpsertDocumentSourceFileRequest,
    UpsertDocumentSourceFileResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    DocumentIngestRun as ProtoDocumentIngestRun,
)
from ai_council_proto.ai_council.state.v1 import (
    DocumentSourceFile as ProtoDocumentSourceFile,
)
from ai_council_proto.ai_council.state.v1 import (
    ProjectDocumentSource as ProtoProjectDocumentSource,
)

from state_service.crypto import SystemConfigCipher
from state_service.models import (
    DocSourceCredential,
    DocumentIngestRun,
    DocumentSourceFile,
    ProjectDocumentSource,
)
from state_service.wire_time import _dt_from_ts, _ts_or_empty

if TYPE_CHECKING:
    from state_service.repository import StateRepository


_DOCSOURCE_CREDENTIAL_PROVIDERS = ("google_drive",)


def _require_docsource_credential_key(user_id: str, provider: str) -> None:
    """Validate the ``(user_id, provider)`` key for a docsource-credential RPC."""
    if not user_id:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "user_id is required",
        )
    if provider not in _DOCSOURCE_CREDENTIAL_PROVIDERS:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"unsupported document-source provider: {provider!r}",
        )


def _docsource_credential_to_proto(
    row: DocSourceCredential,
) -> DocSourceCredentialEntry:
    """Project a ``DocSourceCredential`` row to the wire shape — secret omitted."""
    return DocSourceCredentialEntry(
        user_id=row.user_id,
        provider=row.provider,
        client_id=row.client_id,
        has_secret=bool(row.client_secret_enc),
        updated_at=Timestamp(seconds=int(row.updated_at.timestamp())),
    )


def _document_source_file_to_proto(
    row: DocumentSourceFile,
) -> ProtoDocumentSourceFile:
    return ProtoDocumentSourceFile(
        source_id=row.source_id,
        file_id=row.file_id,
        fingerprint=row.fingerprint,
        mime_type=row.mime_type,
        name=row.name,
        modified_time=_ts_or_empty(row.modified_time),
        ingest_status=row.ingest_status,
        ingest_error=row.ingest_error,
        last_ingested_at=_ts_or_empty(row.last_ingested_at),
    )


def _document_ingest_run_to_proto(
    row: DocumentIngestRun,
) -> ProtoDocumentIngestRun:
    return ProtoDocumentIngestRun(
        id=row.id,
        source_id=row.source_id,
        file_id=row.file_id,
        file_name=row.file_name,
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


def _project_document_source_to_proto(
    row: ProjectDocumentSource,
) -> ProtoProjectDocumentSource:
    """Project a ``ProjectDocumentSource`` row to the wire shape."""
    return ProtoProjectDocumentSource(
        id=row.id,
        project_id=row.project_id,
        provider=row.provider,
        folder_id=row.folder_id,
        folder_name=row.folder_name,
        owner_id=row.owner_id or "",
        enabled=row.enabled,
        last_polled_at=_ts_or_empty(row.last_polled_at),
        last_poll_status=row.last_poll_status,
        last_poll_error=row.last_poll_error,
        created_at=_ts_or_empty(row.created_at),
        updated_at=_ts_or_empty(row.updated_at),
    )


class DocumentSourceRpcs:
    """The document-source credential, binding, file and ingest-run RPCs."""

    _repo: StateRepository
    _system_config_cipher: SystemConfigCipher | None

    async def get_doc_source_credential(
        self, get_doc_source_credential_request: GetDocSourceCredentialRequest,
    ) -> GetDocSourceCredentialResponse:
        req = get_doc_source_credential_request
        _require_docsource_credential_key(req.user_id, req.provider)

        row = await self._repo.get_docsource_credential(req.user_id, req.provider)
        if row is None:
            return GetDocSourceCredentialResponse(found=False)

        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "document-source credential encryption keys are not "
                    "configured (set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )

        try:
            client_secret = self._system_config_cipher.decrypt(row.client_secret_enc)
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    f"docsource_credential[{req.user_id}/{req.provider}] "
                    f"decryption failed: {exc}"
                ),
            ) from exc

        return GetDocSourceCredentialResponse(
            found=True,
            entry=_docsource_credential_to_proto(row),
            client_secret=client_secret,
        )

    async def upsert_doc_source_credential(
        self, upsert_doc_source_credential_request: UpsertDocSourceCredentialRequest,
    ) -> UpsertDocSourceCredentialResponse:
        req = upsert_doc_source_credential_request
        _require_docsource_credential_key(req.user_id, req.provider)

        if not req.client_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "client_id is required",
            )
        if not req.client_secret:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "client_secret is required",
            )
        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "document-source credential encryption keys are not "
                    "configured (set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )

        ciphertext = self._system_config_cipher.encrypt(req.client_secret)
        row = await self._repo.upsert_docsource_credential(
            user_id=req.user_id,
            provider=req.provider,
            client_id=req.client_id,
            client_secret_enc=ciphertext,
        )
        return UpsertDocSourceCredentialResponse(
            entry=_docsource_credential_to_proto(row),
        )

    async def delete_doc_source_credential(
        self, delete_doc_source_credential_request: DeleteDocSourceCredentialRequest,
    ) -> DeleteDocSourceCredentialResponse:
        req = delete_doc_source_credential_request
        _require_docsource_credential_key(req.user_id, req.provider)
        deleted = await self._repo.delete_docsource_credential(
            req.user_id, req.provider,
        )
        return DeleteDocSourceCredentialResponse(deleted=deleted)

    async def add_project_document_source(
        self, add_project_document_source_request: AddProjectDocumentSourceRequest,
    ) -> AddProjectDocumentSourceResponse:
        req = add_project_document_source_request
        if req.provider not in _DOCSOURCE_CREDENTIAL_PROVIDERS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"unsupported document-source provider: {req.provider!r}",
            )
        if not req.project_id or not req.folder_id or not req.owner_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id, folder_id and owner_id are required",
            )
        row = await self._repo.add_project_document_source(
            project_id=req.project_id,
            provider=req.provider,
            folder_id=req.folder_id,
            folder_name=req.folder_name,
            owner_id=req.owner_id,
        )
        return AddProjectDocumentSourceResponse(
            source=_project_document_source_to_proto(row),
        )

    async def list_project_document_sources(
        self, list_project_document_sources_request: ListProjectDocumentSourcesRequest,
    ) -> ListProjectDocumentSourcesResponse:
        req = list_project_document_sources_request
        rows = await self._repo.list_project_document_sources(req.project_id)
        return ListProjectDocumentSourcesResponse(
            sources=[_project_document_source_to_proto(r) for r in rows],
        )

    async def delete_project_document_source(
        self, delete_project_document_source_request: DeleteProjectDocumentSourceRequest,
    ) -> DeleteProjectDocumentSourceResponse:
        req = delete_project_document_source_request
        deleted = await self._repo.delete_project_document_source(req.id)
        return DeleteProjectDocumentSourceResponse(deleted=deleted)

    async def set_project_document_source_enabled(
        self,
        set_project_document_source_enabled_request: SetProjectDocumentSourceEnabledRequest,
    ) -> SetProjectDocumentSourceEnabledResponse:
        req = set_project_document_source_enabled_request
        updated = await self._repo.set_project_document_source_enabled(
            req.id, req.enabled,
        )
        return SetProjectDocumentSourceEnabledResponse(updated=updated)

    async def set_project_document_source_poll_status(
        self,
        set_project_document_source_poll_status_request: SetProjectDocumentSourcePollStatusRequest,
    ) -> SetProjectDocumentSourcePollStatusResponse:
        req = set_project_document_source_poll_status_request
        updated = await self._repo.set_project_document_source_poll_status(
            req.id, req.status, req.error,
        )
        return SetProjectDocumentSourcePollStatusResponse(updated=updated)

    async def list_document_sources_for_poll(
        self, list_document_sources_for_poll_request: ListDocumentSourcesForPollRequest,
    ) -> ListDocumentSourcesForPollResponse:
        req = list_document_sources_for_poll_request
        rows = await self._repo.list_document_sources_for_poll(req.limit)
        return ListDocumentSourcesForPollResponse(
            items=[
                DocumentSourcePollItem(
                    source=_project_document_source_to_proto(binding),
                    company_id=company_id,
                    owner_role=owner_role,
                )
                for binding, company_id, owner_role in rows
            ],
        )

    async def list_document_source_files(
        self, list_document_source_files_request: ListDocumentSourceFilesRequest,
    ) -> ListDocumentSourceFilesResponse:
        req = list_document_source_files_request
        rows = await self._repo.list_document_source_files(req.source_id)
        return ListDocumentSourceFilesResponse(
            files=[_document_source_file_to_proto(r) for r in rows],
        )

    async def upsert_document_source_file(
        self, upsert_document_source_file_request: UpsertDocumentSourceFileRequest,
    ) -> UpsertDocumentSourceFileResponse:
        f = upsert_document_source_file_request.file
        row = await self._repo.upsert_document_source_file(
            source_id=f.source_id,
            file_id=f.file_id,
            fingerprint=f.fingerprint,
            mime_type=f.mime_type,
            name=f.name,
            modified_time=_dt_from_ts(f.modified_time),
            ingest_status=f.ingest_status or "pending",
            ingest_error=f.ingest_error,
            last_ingested_at=_dt_from_ts(f.last_ingested_at),
        )
        return UpsertDocumentSourceFileResponse(
            file=_document_source_file_to_proto(row),
        )

    async def mark_document_source_files_stale(
        self, mark_document_source_files_stale_request: MarkDocumentSourceFilesStaleRequest,
    ) -> MarkDocumentSourceFilesStaleResponse:
        req = mark_document_source_files_stale_request
        marked = await self._repo.mark_document_source_files_stale(
            req.source_id, list(req.file_ids),
        )
        return MarkDocumentSourceFilesStaleResponse(marked=marked)

    async def record_document_ingest_run(
        self, record_document_ingest_run_request: RecordDocumentIngestRunRequest,
    ) -> RecordDocumentIngestRunResponse:
        r = record_document_ingest_run_request.run
        row = await self._repo.record_document_ingest_run(
            source_id=r.source_id,
            file_id=r.file_id,
            file_name=r.file_name,
            status=r.status,
            entries_written=r.entries_written,
            error=r.error,
            corrected=r.corrected,
            attempts=r.attempts,
            refused_tools=list(r.refused_tools),
            finished_at=_dt_from_ts(r.finished_at),
        )
        return RecordDocumentIngestRunResponse(
            run=_document_ingest_run_to_proto(row),
        )

    async def list_document_ingest_runs(
        self, list_document_ingest_runs_request: ListDocumentIngestRunsRequest,
    ) -> ListDocumentIngestRunsResponse:
        req = list_document_ingest_runs_request
        rows = await self._repo.list_document_ingest_runs(
            req.source_id, req.limit, req.offset,
        )
        return ListDocumentIngestRunsResponse(
            runs=[_document_ingest_run_to_proto(r) for r in rows],
        )
