"""Read the pre-upgrade schema without migration or decryption. Legacy values stay unknown."""

from __future__ import annotations

import asyncio
import base64
import sys
from collections.abc import AsyncIterator

from ai_council_proto.ai_council.state.v1 import ForgeDestination, ListForgeDestinationsResponse
from ai_council_shared.db import create_service_engine
from ai_council_shared.forge_destination import forge_origin
from ai_council_shared.forge_providers import FORGE_PROVIDERS
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.models import ForgeCredential, SystemConfig

PAGE_SIZE = 128
_LEGACY = ("forge.gitlab.base_url", "forge.gitlab.client_id", "forge.gitlab.client_secret")


def _project(provider: str, base: str | None, page: ListForgeDestinationsResponse) -> None:
    try:
        if not FORGE_PROVIDERS[provider].needs_instance_url:
            return
        origin, digest = forge_origin(base or "")
    except (KeyError, ValueError):
        if "invalid_address" not in page.issues:
            page.issues.append("invalid_address")
        return
    page.destinations.append(ForgeDestination(provider=provider, origin=origin, path_digest=digest))


async def destination_pages(
    sessions: async_sessionmaker[AsyncSession],
) -> AsyncIterator[ListForgeDestinationsResponse]:
    async with sessions() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        await session.execute(text("SET LOCAL statement_timeout = '10s'"))
        legacy = select(SystemConfig.key).where(SystemConfig.key.in_(_LEGACY)).exists()
        issues = ["legacy_gitlab"] if await session.scalar(select(legacy)) else []
        columns = ForgeCredential.provider, ForgeCredential.base_url
        query = select(*columns).distinct().order_by(*columns)
        rows = await session.stream(query.execution_options(yield_per=PAGE_SIZE))
        sequence = 1
        async for part in rows.partitions(PAGE_SIZE):
            page = ListForgeDestinationsResponse(sequence=sequence)
            for provider, base in part:
                _project(provider, base, page)
            yield page
            sequence += 1
    yield ListForgeDestinationsResponse(sequence=sequence, last=True, issues=issues)


async def _export() -> None:
    from state_service.config import settings

    engine = create_service_engine(settings.database_url)
    try:
        async with asyncio.timeout(20):
            async for page in destination_pages(async_sessionmaker(engine)):
                print(base64.b64encode(bytes(page)).decode("ascii"), flush=True)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(_export())
    except Exception:
        sys.exit("Forge inventory incomplete. Check the installed database, schema and configuration.")
