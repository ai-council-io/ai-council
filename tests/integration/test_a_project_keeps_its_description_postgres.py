"""On a real PostgreSQL, through the real servicer: a project's description is stored and read back.

Defect 6 of `knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`. The create dialog sends a description
and `projects.description` has been a column all along, but neither `CreateProjectRequest` nor
`Project` carried the field: the gateway echoed the REQUEST's text back in its answer and nothing was
stored, so the next read of the project had no description. Every proto `Project` is built by one
mapper (`_project_to_proto`), so create and get cover every read.

The control — a project created without one — must read back empty, which the gateway turns into
an absent description rather than an empty string.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.state.v1 import CreateProjectRequest, GetProjectRequest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def servicer_and_owner(
    postgres_container: PostgresContainer,
) -> AsyncGenerator[tuple[StateServiceImpl, str], None]:
    pg = postgres_container
    url = (
        f"postgresql+asyncpg://{pg.username}:{pg.password}@{pg.get_container_host_ip()}"
        f":{pg.get_exposed_port(5432)}/{pg.dbname}"
    )
    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
    owner: Any = await repo.create_user(
        email=f"owner-{uuid4()}@test.local", name="Owner", password_hash="x", role="admin",
    )
    try:
        yield StateServiceImpl(repo), owner.id
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


async def test_the_description_given_at_creation_is_the_one_read_back(
    servicer_and_owner: tuple[StateServiceImpl, str],
) -> None:
    servicer, owner = servicer_and_owner
    created = await servicer.create_project(
        CreateProjectRequest(name="keycloak", owner_id=owner, description="the SSO server"),
    )
    assert created.project.description == "the SSO server"

    fetched = await servicer.get_project(GetProjectRequest(id=created.project.id))

    assert fetched.project.description == "the SSO server"


async def test_a_project_created_without_one_reads_back_empty(
    servicer_and_owner: tuple[StateServiceImpl, str],
) -> None:
    servicer, owner = servicer_and_owner
    created = await servicer.create_project(CreateProjectRequest(name="bare", owner_id=owner))

    fetched = await servicer.get_project(GetProjectRequest(id=created.project.id))

    assert fetched.project.description == ""
