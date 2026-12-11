"""Unit tests for the authz-service default-company seed (ADR-041, phase 1.4)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from authz_service import main


@pytest.mark.asyncio
async def test_seed_default_company_uses_config() -> None:
    repo = MagicMock()
    repo.ensure_company = AsyncMock(
        return_value=MagicMock(id=main.settings.default_company_id),
    )
    await main._seed_default_company(repo)
    repo.ensure_company.assert_awaited_once_with(
        main.settings.default_company_id,
        main.settings.default_company_name,
    )


@pytest.mark.asyncio
async def test_builtin_roles_reach_every_company_across_pages() -> None:
    """The startup pass seeds every company, not only the default one, past the first page."""
    companies = [MagicMock(id=f"c-{n}") for n in range(150)]

    async def page(*, offset: int, limit: int) -> tuple[list[MagicMock], int]:
        return companies[offset:offset + limit], len(companies)

    repo = MagicMock()
    repo.list_companies = AsyncMock(side_effect=page)
    repo.ensure_builtin_roles = AsyncMock(return_value=[])
    await main._backfill_builtin_roles(repo)
    seeded = [c.args[0] for c in repo.ensure_builtin_roles.await_args_list]
    assert seeded == [c.id for c in companies]
