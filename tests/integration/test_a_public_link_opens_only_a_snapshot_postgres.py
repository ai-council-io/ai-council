"""A public share link opens a frozen snapshot of a conversation, never the live one.

``GetConversationByPublicToken`` is the one read of the AI chat that runs without a session:
whoever holds the link reads what it opens. The product writes a token only on a snapshot
(``fork_conversation(as_snapshot=True)``), so a live conversation never carries one today. The
reader still asks for ``is_snapshot`` — the guard that keeps a link from following a live
conversation if a token is ever written there — and this file pins that guard: the live row
below carries a token that no product writer would give it, which is exactly the state the guard
exists for.

Real Postgres via the session-scoped ``postgres_container`` fixture.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, Conversation, ConversationMessage, Project, User
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

_USER = "44444444-4444-4444-4444-444444444444"
_PROJ = "55555555-5555-5555-5555-555555555555"
_LIVE = "66666666-6666-6666-6666-666666666666"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def state_repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:{postgres_container.password}"
        f"@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    yield StateRepository(event_loop.run_until_complete(_setup()))

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


async def _seed_live_conversation(repo: StateRepository, *, public_token: str | None) -> None:
    """A live conversation with one finished turn; ``public_token`` is planted as given."""
    async with repo._session_factory() as session:  # noqa: SLF001
        session.add(User(id=_USER, email="share@x.test", name="Owner"))
        await session.flush()
        session.add(Project(id=_PROJ, name="proj", owner_id=_USER))
        await session.flush()
        session.add(Conversation(
            id=_LIVE, user_id=_USER, project_id=_PROJ, title="Live chat",
            is_snapshot=False, public_token=public_token,
        ))
        await session.flush()
        for seq, (kind, role, content) in enumerate(
            (("user_message", "user", "hi"), ("turn_complete", "assistant", None)), start=1,
        ):
            session.add(ConversationMessage(
                conversation_id=_LIVE, user_id=_USER, project_id=_PROJ,
                prompt_request_id="req-1", role=role, kind=kind, content=content,
                payload=None, attachments=None, seq=seq, turn_seq=seq - 1,
            ))
        await session.commit()


@pytest.mark.integration
class TestAPublicLinkOpensOnlyASnapshot:
    def test_the_link_of_a_shared_snapshot_opens_that_snapshot(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Positive control: a reader that answered nothing for every token would pass the rest."""
        event_loop.run_until_complete(_seed_live_conversation(state_repo, public_token=None))
        snap = event_loop.run_until_complete(state_repo.fork_conversation(
            source_conversation_id=_LIVE, target_user_id=_USER, actor_user_id=_USER,
            as_snapshot=True, public_token="tok-shared",
        ))
        assert snap is not None

        opened = event_loop.run_until_complete(
            state_repo.get_conversation_by_public_token("tok-shared"),
        )
        assert opened is not None
        assert opened.id == snap.id
        assert opened.id != _LIVE
        assert opened.is_snapshot is True

    def test_a_token_on_a_live_conversation_opens_nothing(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(
            _seed_live_conversation(state_repo, public_token="tok-on-live"),
        )
        opened = event_loop.run_until_complete(
            state_repo.get_conversation_by_public_token("tok-on-live"),
        )
        assert opened is None, "a public link followed a live conversation, not a frozen snapshot"

    def test_an_unknown_token_opens_nothing(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(_seed_live_conversation(state_repo, public_token=None))
        assert event_loop.run_until_complete(
            state_repo.get_conversation_by_public_token("tok-nobody-minted"),
        ) is None
