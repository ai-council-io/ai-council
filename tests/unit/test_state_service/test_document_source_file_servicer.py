"""Unit tests for the document_source_file + document_ingest_run servicer
handlers (ADR-055) — Timestamp conversion + pass-through."""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    DocumentIngestRun as ProtoRun,
)
from ai_council_proto.ai_council.state.v1 import (
    DocumentSourceFile as ProtoFile,
)
from ai_council_proto.ai_council.state.v1 import (
    ListDocumentIngestRunsRequest,
    ListDocumentSourceFilesRequest,
    MarkDocumentSourceFilesStaleRequest,
    RecordDocumentIngestRunRequest,
    UpsertDocumentSourceFileRequest,
)
from state_service.servicer import StateServiceImpl

_SID = "44444444-4444-4444-4444-444444444444"


def _file_row(**over: object) -> MagicMock:
    row = MagicMock()
    row.source_id = _SID
    row.file_id = "file-1"
    row.fingerprint = "md5:abc"
    row.mime_type = "application/pdf"
    row.name = "Spec.pdf"
    row.modified_time = datetime(2026, 7, 15, tzinfo=UTC)
    row.ingest_status = "ingested"
    row.ingest_error = ""
    row.last_ingested_at = datetime(2026, 7, 15, tzinfo=UTC)
    for k, v in over.items():
        setattr(row, k, v)
    return row


def _run_row() -> MagicMock:
    row = MagicMock()
    row.id = "run-1"
    row.source_id = _SID
    row.file_id = "file-1"
    row.file_name = "Spec.pdf"
    row.status = "ingested"
    row.entries_written = 3
    row.error = ""
    row.started_at = datetime(2026, 7, 15, tzinfo=UTC)
    row.finished_at = datetime(2026, 7, 15, tzinfo=UTC)
    return row


@pytest.fixture
def repo() -> MagicMock:
    r = MagicMock()
    r.list_document_source_files = AsyncMock(return_value=[_file_row()])
    r.upsert_document_source_file = AsyncMock(return_value=_file_row())
    r.mark_document_source_files_stale = AsyncMock(return_value=2)
    r.record_document_ingest_run = AsyncMock(return_value=_run_row())
    r.list_document_ingest_runs = AsyncMock(return_value=[_run_row()])
    return r


@pytest.fixture
def servicer(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo, system_config_cipher=None)


@pytest.mark.asyncio
async def test_upsert_converts_timestamp(servicer: StateServiceImpl, repo: MagicMock) -> None:
    epoch = int(datetime(2026, 7, 15, tzinfo=UTC).timestamp())
    await servicer.upsert_document_source_file(
        UpsertDocumentSourceFileRequest(
            file=ProtoFile(
                source_id=_SID, file_id="file-1", fingerprint="md5:abc",
                mime_type="application/pdf", name="Spec.pdf",
                modified_time=Timestamp(seconds=epoch), ingest_status="ingested",
                last_ingested_at=Timestamp(seconds=epoch),
            ),
        ),
    )
    kwargs = repo.upsert_document_source_file.call_args.kwargs
    assert kwargs["fingerprint"] == "md5:abc"
    assert kwargs["modified_time"].year == 2026
    assert kwargs["ingest_status"] == "ingested"


@pytest.mark.asyncio
async def test_upsert_defaults_status_pending(servicer: StateServiceImpl, repo: MagicMock) -> None:
    await servicer.upsert_document_source_file(
        UpsertDocumentSourceFileRequest(
            file=ProtoFile(source_id=_SID, file_id="f", fingerprint="ver:1"),
        ),
    )
    assert repo.upsert_document_source_file.call_args.kwargs["ingest_status"] == "pending"


@pytest.mark.asyncio
async def test_list_files(servicer: StateServiceImpl) -> None:
    resp = await servicer.list_document_source_files(
        ListDocumentSourceFilesRequest(source_id=_SID),
    )
    assert resp.files[0].fingerprint == "md5:abc"


@pytest.mark.asyncio
async def test_mark_stale(servicer: StateServiceImpl, repo: MagicMock) -> None:
    resp = await servicer.mark_document_source_files_stale(
        MarkDocumentSourceFilesStaleRequest(source_id=_SID, file_ids=["a", "b"]),
    )
    assert resp.marked == 2
    repo.mark_document_source_files_stale.assert_awaited_once_with(_SID, ["a", "b"])


@pytest.mark.asyncio
async def test_record_run(servicer: StateServiceImpl, repo: MagicMock) -> None:
    resp = await servicer.record_document_ingest_run(
        RecordDocumentIngestRunRequest(
            run=ProtoRun(
                source_id=_SID, file_id="file-1", file_name="Spec.pdf",
                status="ingested", entries_written=3,
            ),
        ),
    )
    assert resp.run.entries_written == 3
    assert repo.record_document_ingest_run.call_args.kwargs["status"] == "ingested"


@pytest.mark.asyncio
async def test_list_runs(servicer: StateServiceImpl, repo: MagicMock) -> None:
    resp = await servicer.list_document_ingest_runs(
        ListDocumentIngestRunsRequest(source_id=_SID, limit=10, offset=0),
    )
    assert resp.runs[0].id == "run-1"
    repo.list_document_ingest_runs.assert_awaited_once_with(_SID, 10, 0)
