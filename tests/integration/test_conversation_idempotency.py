"""Integration tests for conversation-message idempotency (migration 031).

Real Postgres, via the session-scoped ``postgres_container`` fixture. At-least-
once persistence means the claude-bridge may re-send the SAME row after a
transient failure / restart. ``(conversation_id, prompt_request_id, turn_seq)``
is a stable per-row identity, so a re-send must collapse to the one stored row —
for EVERY kind, not just user_message/turn_complete. Verifies both layers:

* the repository's SELECT-then-insert dedupe (single + batch append), and
* the partial UNIQUE index as the database-level backstop.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import (
    Base,
    Conversation,
    ConversationMessage,
    Project,
    User,
)
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

CONV = "11111111-1111-1111-1111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"
PROJ = "33333333-3333-3333-3333-333333333333"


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
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    session_factory = event_loop.run_until_complete(_setup())
    yield StateRepository(session_factory)

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


async def _seed_conversation(repo: StateRepository) -> str:
    async with repo._session_factory() as session:  # noqa: SLF001
        # FK prerequisites: a user (owner) and a project.
        session.add(User(id=USER, email="o@x.test", name="Owner"))
        await session.flush()
        # migration 036 dropped canonical_url from projects (moved to repositories).
        session.add(Project(id=PROJ, name="proj", owner_id=USER))
        await session.flush()
        session.add(
            Conversation(
                id=CONV,
                user_id=USER,
                project_id=PROJ,
                title="Test chat",
                is_snapshot=False,
                public_token=None,
            ),
        )
        await session.commit()
    return CONV


async def _count(repo: StateRepository, conv_id: str) -> int:
    async with repo._session_factory() as session:  # noqa: SLF001
        res = await session.execute(
            select(func.count())
            .select_from(ConversationMessage)
            .where(ConversationMessage.conversation_id == conv_id),
        )
        return int(res.scalar_one())


@pytest.mark.integration
class TestConversationIdempotency:
    def test_resend_of_any_kind_collapses_to_one_row(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def _run() -> None:
            await _seed_conversation(state_repo)
            # assistant_text + tool_start are NOT in the legacy idempotent set,
            # yet a re-send (same conv/prid/turn_seq) must not duplicate.
            for kind, turn_seq in (("assistant_text", 1), ("tool_start", 2)):
                first = await state_repo.append_conversation_message(
                    conversation_id=CONV, user_id=USER,
                    role="assistant", kind=kind, content="x",
                    prompt_request_id="req-1", turn_seq=turn_seq,
                )
                second = await state_repo.append_conversation_message(
                    conversation_id=CONV, user_id=USER,
                    role="assistant", kind=kind, content="x",
                    prompt_request_id="req-1", turn_seq=turn_seq,
                )
                assert first is not None
                assert second is not None
                # Same logical row returned, not a new insert.
                assert second.id == first.id
            assert await _count(state_repo, CONV) == 2  # one per turn_seq

        event_loop.run_until_complete(_run())

    def test_batch_append_dedupes_resent_rows(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def _run() -> None:
            await _seed_conversation(state_repo)
            rows = [
                {"role": "user", "kind": "user_message",
                 "content": "hi", "prompt_request_id": "req-9", "turn_seq": 0},
                {"role": "assistant", "kind": "assistant_text",
                 "content": "yo", "prompt_request_id": "req-9", "turn_seq": 1},
            ]
            await state_repo.append_conversation_messages(
                conversation_id=CONV, user_id=USER, messages=rows,
            )
            # Replaying the whole batch (a writer retry) must add nothing.
            await state_repo.append_conversation_messages(
                conversation_id=CONV, user_id=USER, messages=rows,
            )
            assert await _count(state_repo, CONV) == 2

        event_loop.run_until_complete(_run())

    def test_unique_index_rejects_raw_duplicate(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """DB-level backstop: even bypassing the repository dedupe, two rows at
        the same (conv, prompt_request_id, turn_seq) cannot both exist."""
        async def _run() -> None:
            await _seed_conversation(state_repo)
            with pytest.raises(IntegrityError):
                async with state_repo._session_factory() as session:  # noqa: SLF001
                    for seq in (10, 11):
                        session.add(ConversationMessage(
                            conversation_id=CONV, user_id=USER,
                            project_id=PROJ, prompt_request_id="req-dup",
                            role="assistant", kind="assistant_text", content="x",
                            seq=seq, turn_seq=5,
                        ))
                    await session.commit()

        event_loop.run_until_complete(_run())
