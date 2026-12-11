"""Unit tests for ExpireStaleDeveloperVMs servicer (T3.6.e, ADR-025).

Covers the validation seam between proto and repo: positive
``max_silence_seconds`` is enforced in the servicer (mapped to
``INVALID_ARGUMENT``) and forwarded to the repo.  Repo behavior is
covered in integration tests against Postgres.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ExpireStaleDeveloperVMsRequest,
)
from state_service.servicer import StateServiceImpl


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.expire_stale_developer_vms = AsyncMock(return_value=0)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestExpireStaleDeveloperVMs:
    async def test_happy_path_forwards_threshold(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.expire_stale_developer_vms.return_value = 3
        resp = await servicer.expire_stale_developer_v_ms(
            ExpireStaleDeveloperVMsRequest(max_silence_seconds=60),
        )
        assert resp.expired_count == 3
        repo_mock.expire_stale_developer_vms.assert_awaited_once_with(60)

    async def test_zero_threshold_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.expire_stale_developer_v_ms(
                ExpireStaleDeveloperVMsRequest(max_silence_seconds=0),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.expire_stale_developer_vms.assert_not_awaited()

    async def test_steady_state_zero_expired(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Zero is a normal outcome when every agent is heartbeating."""
        repo_mock.expire_stale_developer_vms.return_value = 0
        resp = await servicer.expire_stale_developer_v_ms(
            ExpireStaleDeveloperVMsRequest(max_silence_seconds=60),
        )
        assert resp.expired_count == 0
