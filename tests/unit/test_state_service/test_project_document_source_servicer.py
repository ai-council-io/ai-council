"""Unit tests for the project_document_source servicer handlers (ADR-055)."""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    AddProjectDocumentSourceRequest,
    DeleteProjectDocumentSourceRequest,
    ListDocumentSourcesForPollRequest,
    ListProjectDocumentSourcesRequest,
    SetProjectDocumentSourceEnabledRequest,
    SetProjectDocumentSourcePollStatusRequest,
)
from state_service.servicer import StateServiceImpl

_PID = "22222222-2222-2222-2222-222222222222"
_OID = "33333333-3333-3333-3333-333333333333"


def _row(**over: object) -> MagicMock:
    row = MagicMock()
    row.id = "src-1"
    row.project_id = _PID
    row.provider = "google_drive"
    row.folder_id = "folder-abc"
    row.folder_name = "Specs"
    row.owner_id = _OID
    row.enabled = True
    row.last_polled_at = None
    row.last_poll_status = ""
    row.last_poll_error = ""
    row.created_at = datetime(2026, 7, 15, tzinfo=UTC)
    row.updated_at = datetime(2026, 7, 15, tzinfo=UTC)
    for k, v in over.items():
        setattr(row, k, v)
    return row


@pytest.fixture
def repo() -> MagicMock:
    r = MagicMock()
    r.add_project_document_source = AsyncMock(return_value=_row())
    r.list_project_document_sources = AsyncMock(return_value=[_row()])
    r.delete_project_document_source = AsyncMock(return_value=True)
    r.set_project_document_source_enabled = AsyncMock(return_value=True)
    r.set_project_document_source_poll_status = AsyncMock(return_value=True)
    r.list_document_sources_for_poll = AsyncMock(
        return_value=[(_row(), "comp-1", "admin")],
    )
    return r


@pytest.fixture
def servicer(repo: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo, system_config_cipher=None)


@pytest.mark.asyncio
class TestAdd:
    async def test_adds_and_projects(self, servicer: StateServiceImpl, repo: MagicMock) -> None:
        resp = await servicer.add_project_document_source(
            AddProjectDocumentSourceRequest(
                project_id=_PID, provider="google_drive",
                folder_id="folder-abc", folder_name="Specs", owner_id=_OID,
            ),
        )
        assert resp.source.id == "src-1"
        assert resp.source.folder_id == "folder-abc"
        assert resp.source.enabled is True
        repo.add_project_document_source.assert_awaited_once()

    async def test_bad_provider_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.add_project_document_source(
                AddProjectDocumentSourceRequest(
                    project_id=_PID, provider="dropbox",
                    folder_id="f", owner_id=_OID,
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_fields_rejected(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.add_project_document_source(
                AddProjectDocumentSourceRequest(
                    project_id=_PID, provider="google_drive",
                    folder_id="", owner_id=_OID,
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestListDeleteToggle:
    async def test_list(self, servicer: StateServiceImpl) -> None:
        resp = await servicer.list_project_document_sources(
            ListProjectDocumentSourcesRequest(project_id=_PID),
        )
        assert len(resp.sources) == 1
        assert resp.sources[0].project_id == _PID

    async def test_delete(self, servicer: StateServiceImpl, repo: MagicMock) -> None:
        resp = await servicer.delete_project_document_source(
            DeleteProjectDocumentSourceRequest(id="src-1"),
        )
        assert resp.deleted is True
        repo.delete_project_document_source.assert_awaited_once_with("src-1")

    async def test_set_enabled(self, servicer: StateServiceImpl, repo: MagicMock) -> None:
        resp = await servicer.set_project_document_source_enabled(
            SetProjectDocumentSourceEnabledRequest(id="src-1", enabled=False),
        )
        assert resp.updated is True
        repo.set_project_document_source_enabled.assert_awaited_once_with("src-1", False)

    async def test_set_poll_status(self, servicer: StateServiceImpl, repo: MagicMock) -> None:
        resp = await servicer.set_project_document_source_poll_status(
            SetProjectDocumentSourcePollStatusRequest(
                id="src-1", status="UNREACHABLE", error="boom",
            ),
        )
        assert resp.updated is True
        repo.set_project_document_source_poll_status.assert_awaited_once_with(
            "src-1", "UNREACHABLE", "boom",
        )

    async def test_list_for_poll(self, servicer: StateServiceImpl, repo: MagicMock) -> None:
        resp = await servicer.list_document_sources_for_poll(
            ListDocumentSourcesForPollRequest(limit=10),
        )
        assert len(resp.items) == 1
        item = resp.items[0]
        assert item.source.project_id == _PID
        # The owner identity the ingest token is minted from travels alongside.
        assert item.company_id == "comp-1"
        assert item.owner_role == "admin"
        repo.list_document_sources_for_poll.assert_awaited_once_with(10)
