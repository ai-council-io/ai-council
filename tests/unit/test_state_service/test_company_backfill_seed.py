"""Unit tests for state-service tenancy seed/backfill (ADR-041, phase 1.4)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from state_service import main


@pytest.mark.asyncio
async def test_backfill_company_id_uses_default() -> None:
    repo = MagicMock()
    repo.backfill_company_id = AsyncMock(return_value=5)
    await main._backfill_company_id(repo)
    repo.backfill_company_id.assert_awaited_once_with(main.settings.default_company_id)


@pytest.mark.asyncio
async def test_seed_admin_uses_env_driven_values() -> None:
    repo = MagicMock()
    repo.has_any_users = AsyncMock(return_value=False)
    repo.create_user = AsyncMock(return_value=MagicMock(id="u-1"))
    repo.create_api_key = AsyncMock(return_value=None)
    await main._seed_admin_user(repo)
    kwargs = repo.create_user.await_args.kwargs
    assert kwargs["email"] == main.settings.seed_admin_email
    assert kwargs["role"] == "admin"


@pytest.mark.asyncio
async def test_seed_admin_skips_when_users_exist() -> None:
    repo = MagicMock()
    repo.has_any_users = AsyncMock(return_value=True)
    repo.create_user = AsyncMock()
    await main._seed_admin_user(repo)
    repo.create_user.assert_not_awaited()
