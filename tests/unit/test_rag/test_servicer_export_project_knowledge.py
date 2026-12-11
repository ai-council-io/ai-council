"""Tests for ``RagServiceImpl.export_project_knowledge`` (T12.1).

Handler is a thin gRPC envelope around the
``export_project_knowledge`` glue.  Its only responsibility is
**exception → gRPC status mapping**:

  * ``ValueError``               → INVALID_ARGUMENT (caller bug)
  * ``ProjectNotFoundError``     → NOT_FOUND (caller maps to 404)
  * ``ExportFailedError``        → UNAVAILABLE (downstream transport)
  * Anything else                → INTERNAL
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.rag.v1 import ExportProjectKnowledgeRequest
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.export_project_knowledge import (
    ExportFailedError,
    ExportResult,
    ProjectNotFoundError,
)
from rag_service.servicer import RagServiceImpl


def _make_servicer(glue: Any) -> RagServiceImpl:
    return RagServiceImpl(inner=MagicMock(), export_glue=glue)


@pytest.mark.asyncio
async def test_returns_bundle_and_counts_on_success() -> None:
    glue = AsyncMock(
        return_value=ExportResult(
            bundle=b'{"format_version": "1.0"}\n',
            convention_count=3,
            knowledge_entry_count=5,
        ),
    )
    servicer = _make_servicer(glue)

    response = await servicer.export_project_knowledge(
        ExportProjectKnowledgeRequest(
            project_id="p1", caller_user_id="user-42",
        ),
    )

    assert response.bundle == b'{"format_version": "1.0"}\n'
    assert response.convention_count == 3
    assert response.knowledge_entry_count == 5
    # The identity travels: a draft belongs to its author, and the domain one
    # hop down cannot apply that rule to a caller it was never told about
    # (AF-123). `all_drafts` stays off unless the gateway declared the admin
    # override.
    glue.assert_awaited_once_with(
        "p1", caller_user_id="user-42", all_drafts=False,
    )


@pytest.mark.asyncio
async def test_the_admin_override_reaches_the_glue() -> None:
    """The control case for the assertion above — a flag that never travels
    would leave the checkbox on the settings screen doing nothing."""
    glue = AsyncMock(
        return_value=ExportResult(
            bundle=b"{}\n", convention_count=0, knowledge_entry_count=0,
        ),
    )
    servicer = _make_servicer(glue)

    await servicer.export_project_knowledge(
        ExportProjectKnowledgeRequest(
            project_id="p1", caller_user_id="admin-1", include_all_drafts=True,
        ),
    )

    glue.assert_awaited_once_with(
        "p1", caller_user_id="admin-1", all_drafts=True,
    )


@pytest.mark.asyncio
async def test_value_error_maps_to_invalid_argument() -> None:
    glue = AsyncMock(side_effect=ValueError("project_id is required"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as exc_info:
        await servicer.export_project_knowledge(
            ExportProjectKnowledgeRequest(project_id=""),
        )
    assert exc_info.value.status == GRPCStatus.INVALID_ARGUMENT
    assert exc_info.value.message is not None
    assert "project_id" in exc_info.value.message


@pytest.mark.asyncio
async def test_project_not_found_maps_to_not_found() -> None:
    glue = AsyncMock(side_effect=ProjectNotFoundError("project 'p1' not found"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as exc_info:
        await servicer.export_project_knowledge(
            ExportProjectKnowledgeRequest(project_id="p1"),
        )
    assert exc_info.value.status == GRPCStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_export_failed_maps_to_unavailable() -> None:
    glue = AsyncMock(side_effect=ExportFailedError("graph-service down"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as exc_info:
        await servicer.export_project_knowledge(
            ExportProjectKnowledgeRequest(project_id="p1"),
        )
    assert exc_info.value.status == GRPCStatus.UNAVAILABLE
    assert exc_info.value.message is not None
    assert "graph-service" in exc_info.value.message


@pytest.mark.asyncio
async def test_unexpected_exception_maps_to_internal() -> None:
    glue = AsyncMock(side_effect=RuntimeError("boom"))
    servicer = _make_servicer(glue)

    with pytest.raises(GRPCError) as exc_info:
        await servicer.export_project_knowledge(
            ExportProjectKnowledgeRequest(project_id="p1"),
        )
    assert exc_info.value.status == GRPCStatus.INTERNAL
