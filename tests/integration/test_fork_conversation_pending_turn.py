"""Integration tests for ``StateRepository.fork_conversation`` — pending-turn guard.

Real Postgres, via the session-scoped ``postgres_container`` fixture. The
fork must:

* succeed when the source has no messages,
* succeed when the source's newest row is a terminal kind (``turn_complete``
  or ``error``) — and copy every row verbatim,
* refuse with ``ConversationTurnInFlightError`` when the source has any
  non-terminal newest row (e.g. ``user_message`` waiting for a reply,
  ``tool_start`` mid-stream).

The latter case is the bug the user reported: clicking "Share by link"
while the assistant was still streaming produced a truncated snapshot,
because claude-bridge persists the assistant side in a single batch at
``turn_complete`` and the fork was racing that batch.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.conversation_storage import ConversationTurnInFlightError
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

# Conversation/user/project ids are UUID-typed columns — use valid UUIDs.
_SRC = "11111111-1111-1111-1111-111111111111"
_USER = "22222222-2222-2222-2222-222222222222"
_PROJ = "33333333-3333-3333-3333-333333333333"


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
    user = postgres_container.username
    password = postgres_container.password
    dbname = postgres_container.dbname
    url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"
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


async def _seed_conversation(
    repo: StateRepository,
    *,
    rows: list[dict[str, Any]],
) -> str:
    """Create a conversation owned by the seed user under the seed project and
    persist ``rows`` directly with explicit ``seq`` so we control ordering.
    """
    async with repo._session_factory() as session:  # noqa: SLF001
        # FK prerequisites: the conversation's owner + project must exist.
        session.add(User(id=_USER, email="o@x.test", name="Owner"))
        await session.flush()
        # migration 036 dropped canonical_url from projects (moved to repositories).
        session.add(Project(id=_PROJ, name="proj", owner_id=_USER))
        await session.flush()
        conv = Conversation(
            id=_SRC,
            user_id=_USER,
            project_id=_PROJ,
            title="Test chat",
            is_snapshot=False,
            public_token=None,
        )
        session.add(conv)
        await session.flush()
        seq = 1
        for row in rows:
            session.add(
                ConversationMessage(
                    conversation_id=_SRC,
                    user_id=_USER,
                    project_id=_PROJ,
                    prompt_request_id=row.get("prompt_request_id", "req-1"),
                    role=row.get("role", "user"),
                    kind=row["kind"],
                    content=row.get("content"),
                    payload=row.get("payload"),
                    attachments=None,
                    seq=seq,
                    turn_seq=row.get("turn_seq", 0),
                ),
            )
            seq += 1
        await session.commit()
    return _SRC


@pytest.mark.integration
class TestForkConversationPendingTurn:
    def test_empty_conversation_can_be_forked(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(_seed_conversation(state_repo, rows=[]))
        snap = event_loop.run_until_complete(
            state_repo.fork_conversation(
                source_conversation_id=_SRC,
                target_user_id=_USER,
                actor_user_id=_USER,
                as_snapshot=True,
                public_token="tok-empty",
            ),
        )
        assert snap is not None
        assert snap.is_snapshot is True
        assert snap.public_token == "tok-empty"

    def test_user_message_only_blocks_fork(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # User-just-sent state: the assistant batch hasn't arrived yet.
        event_loop.run_until_complete(
            _seed_conversation(
                state_repo,
                rows=[{"kind": "user_message", "role": "user", "content": "hi"}],
            ),
        )
        with pytest.raises(ConversationTurnInFlightError):
            event_loop.run_until_complete(
                state_repo.fork_conversation(
                    source_conversation_id=_SRC,
                    target_user_id=_USER,
                    actor_user_id=_USER,
                    as_snapshot=True,
                    public_token="tok-pending",
                ),
            )
        # And no orphaned snapshot row was left behind.
        async def _count_snapshots() -> int:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                from sqlalchemy import func, select
                res = await session.execute(
                    select(func.count())
                    .select_from(Conversation)
                    .where(Conversation.is_snapshot.is_(True)),
                )
                return int(res.scalar_one())
        assert event_loop.run_until_complete(_count_snapshots()) == 0

    def test_mid_stream_tool_row_blocks_fork(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # User message landed, the bridge wrote some streamed tool rows but
        # has not yet finalised turn_complete (an unlikely-but-possible
        # intermediate state if the batch is split).
        event_loop.run_until_complete(
            _seed_conversation(
                state_repo,
                rows=[
                    {"kind": "user_message", "role": "user", "content": "hi"},
                    {"kind": "tool_start", "role": "assistant"},
                ],
            ),
        )
        with pytest.raises(ConversationTurnInFlightError):
            event_loop.run_until_complete(
                state_repo.fork_conversation(
                    source_conversation_id=_SRC,
                    target_user_id=_USER,
                    actor_user_id=_USER,
                    as_snapshot=True,
                    public_token="tok-mid",
                ),
            )

    def test_terminal_turn_complete_allows_fork_with_all_rows_copied(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Clean terminal state: user → assistant_text → turn_complete.
        rows = [
            {"kind": "user_message", "role": "user", "content": "hi"},
            {"kind": "assistant_text", "role": "assistant", "content": "yo"},
            {"kind": "turn_complete", "role": "system"},
        ]
        event_loop.run_until_complete(_seed_conversation(state_repo, rows=rows))
        snap = event_loop.run_until_complete(
            state_repo.fork_conversation(
                source_conversation_id=_SRC,
                target_user_id=_USER,
                actor_user_id=_USER,
                as_snapshot=True,
                public_token="tok-ok",
            ),
        )
        assert snap is not None

        async def _count_messages(conv_id: str) -> int:
            async with state_repo._session_factory() as session:  # noqa: SLF001
                from sqlalchemy import func, select
                res = await session.execute(
                    select(func.count())
                    .select_from(ConversationMessage)
                    .where(ConversationMessage.conversation_id == conv_id),
                )
                return int(res.scalar_one())

        # Regression for the original bug: every row in the source must
        # appear in the snapshot (no silent truncation).
        src_count = event_loop.run_until_complete(_count_messages(_SRC))
        snap_count = event_loop.run_until_complete(_count_messages(snap.id))
        assert src_count == 3
        assert snap_count == src_count

    def test_terminal_error_row_allows_fork(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # A failed turn is still "closed" — the system row exists and there
        # is no in-flight bridge work; sharing is legitimate.
        event_loop.run_until_complete(
            _seed_conversation(
                state_repo,
                rows=[
                    {"kind": "user_message", "role": "user", "content": "hi"},
                    {"kind": "error", "role": "system", "content": "boom"},
                ],
            ),
        )
        snap = event_loop.run_until_complete(
            state_repo.fork_conversation(
                source_conversation_id=_SRC,
                target_user_id=_USER,
                actor_user_id=_USER,
                as_snapshot=True,
                public_token="tok-err",
            ),
        )
        assert snap is not None
