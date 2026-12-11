"""Every project is created with an owner (ADR-041): the owner drives the project-owner bypass."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import CreateProjectRequest
from grpclib.const import Status as GRPCStatus
from state_service.servicer import StateServiceImpl


@pytest.mark.asyncio
async def test_a_project_without_an_owner_is_refused() -> None:
    repo = MagicMock()
    repo.create_project = AsyncMock()
    servicer = StateServiceImpl(repo)

    with pytest.raises(grpclib.GRPCError) as ei:
        await servicer.create_project(CreateProjectRequest(name="P", path="/p", company_id="co-1"))

    assert ei.value.status == GRPCStatus.INVALID_ARGUMENT
    repo.create_project.assert_not_awaited()
