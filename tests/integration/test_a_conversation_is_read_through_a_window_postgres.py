"""A conversation's transcript is read in three shapes, against real PostgreSQL.

The AI chat used to read the whole transcript every poll and show whatever the
last 1000 rows happened to be — the head of a longer conversation simply did
not exist for the reader, with nothing saying so (production, 2026-10-21,
``knowledge/note/6c4971f1192541d3b1beaa61bc21805e``). These tests pin the read
path that replaces it, mirroring the task transcript's contract (ADR-085):

* **tail** — no cursor, the newest ``limit`` rows;
* **page back** — ``before_seq``, the ``limit`` rows immediately older;
* **delta** — ``since_seq``, everything newer than the cursor.

The counters travel with every shape, including when no rows come back: an
idle poll still has to advance its cursor, and the reader still has to be able
to tell "this is the start of the conversation" from "the window ends here".

Why real PostgreSQL: the shapes ARE the SQL. A fake repository would answer
whatever this file told it to.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, ConversationMessage
from state_service.repository import StateRepository

from tests.scale_profile import HEADROOM, PROD_CONVERSATION_ROWS

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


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


def _run(event_loop: asyncio.AbstractEventLoop, coro: Any) -> Any:
    return event_loop.run_until_complete(coro)


async def _seed(repo: StateRepository, *, turns: int) -> tuple[str, str]:
    """A conversation of ``turns`` finished turns, three rows each.

    The first turn goes through the REAL writer, so the shape these tests read
    back is the shape the product writes; the rest are bulk-inserted, because
    the volume case needs tens of thousands of rows and the writer locks the
    parent row once per call.
    """
    owner = await repo.create_user(
        email=f"reader-{uuid.uuid4()}@test.local",
        name="Reader",
        password_hash="x",
        role="admin",
    )
    user_id = owner.id
    project = await repo.create_project(
        owner_id=user_id, name=f"windowed-{uuid.uuid4().hex[:8]}", languages=["python"],
    )
    project_id = project.id
    conv = await repo.create_conversation(
        user_id=user_id, project_id=project_id, title="windowed",
    )
    await repo.append_conversation_messages(
        conversation_id=conv.id,
        user_id=user_id,
        messages=[
            {"role": "user", "kind": "user_message", "content": "question 1",
             "prompt_request_id": "turn-1", "turn_seq": 0},
            {"role": "assistant", "kind": "assistant_text", "content": "answer 1",
             "prompt_request_id": "turn-1", "turn_seq": 1},
            {"role": "system", "kind": "turn_complete", "content": "",
             "prompt_request_id": "turn-1", "turn_seq": 2},
        ],
    )
    if turns > 1:
        rows = []
        seq = 4
        for t in range(2, turns + 1):
            for kind, role, content, turn_seq in (
                ("user_message", "user", f"question {t}", 0),
                ("assistant_text", "assistant", f"answer {t}", 1),
                ("turn_complete", "system", "", 2),
            ):
                rows.append({
                    "conversation_id": conv.id, "user_id": user_id,
                    "project_id": project_id, "prompt_request_id": f"turn-{t}",
                    "role": role, "kind": kind, "content": content,
                    "seq": seq, "turn_seq": turn_seq,
                })
                seq += 1
        async with repo._session_factory() as session:  # noqa: SLF001 — bulk seed
            await session.execute(insert(ConversationMessage), rows)
            await session.commit()
    return conv.id, user_id


class TestTheThreeShapes:
    def test_the_tail_says_how_much_sits_behind_it(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        conv_id, user_id = _run(event_loop, _seed(state_repo, turns=10))

        page = _run(event_loop, state_repo.list_conversation_messages(
            conversation_id=conv_id, user_id=user_id, limit=9,
        ))

        assert [r.content for r in page.messages if r.kind == "assistant_text"] == [
            "answer 8", "answer 9", "answer 10",
        ]
        assert [r.seq for r in page.messages] == sorted(r.seq for r in page.messages)
        assert page.has_more_before is True
        assert page.oldest_seq == page.messages[0].seq
        assert page.latest_seq == 30
        assert page.total_count == 30

    def test_paging_back_reaches_the_first_question(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        conv_id, user_id = _run(event_loop, _seed(state_repo, turns=10))
        seen: list[int] = []
        cursor = 0
        reached_the_start = False
        for _ in range(10):
            page = _run(event_loop, state_repo.list_conversation_messages(
                conversation_id=conv_id, user_id=user_id, limit=7,
                before_seq=cursor,
            ))
            seen = [r.seq for r in page.messages] + seen
            if not page.has_more_before:
                reached_the_start = True
                break
            cursor = page.oldest_seq

        # Every row exactly once, in order, down to the first — no gap, no repeat.
        assert seen == list(range(1, 31))
        assert reached_the_start, "paging back never reported reaching the start"

    def test_the_delta_carries_only_what_is_new(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        conv_id, user_id = _run(event_loop, _seed(state_repo, turns=5))

        quiet = _run(event_loop, state_repo.list_conversation_messages(
            conversation_id=conv_id, user_id=user_id, since_seq=15,
        ))
        assert quiet.messages == []
        # An idle poll still learns where it stands — otherwise it can never
        # advance and every tick re-reads the transcript.
        assert quiet.latest_seq == 15
        assert quiet.total_count == 15
        assert quiet.has_more_before is False

        _run(event_loop, state_repo.append_conversation_messages(
            conversation_id=conv_id, user_id=user_id,
            messages=[{"role": "user", "kind": "user_message", "content": "question 6",
                       "prompt_request_id": "turn-6", "turn_seq": 0}],
        ))
        fresh = _run(event_loop, state_repo.list_conversation_messages(
            conversation_id=conv_id, user_id=user_id, since_seq=15,
        ))
        assert [r.content for r in fresh.messages] == ["question 6"]
        assert fresh.latest_seq == 16

    def test_two_cursors_at_once_are_refused(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        conv_id, user_id = _run(event_loop, _seed(state_repo, turns=2))
        # Not a precedence rule: a caller that asked two questions cannot know
        # which answer it is rendering.
        with pytest.raises(ValueError, match="mutually exclusive"):
            _run(event_loop, state_repo.list_conversation_messages(
                conversation_id=conv_id, user_id=user_id,
                before_seq=3, since_seq=1,
            ))

    def test_another_user_reads_nothing(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        conv_id, _ = _run(event_loop, _seed(state_repo, turns=2))
        page = _run(event_loop, state_repo.list_conversation_messages(
            conversation_id=conv_id, user_id=str(uuid.uuid4()),
        ))
        assert page.messages == []
        assert page.total_count == 0


class TestVolume:
    """Ten times the largest conversation measured on a real installation."""

    def test_a_conversation_ten_times_the_largest_still_answers_its_window(
        self, state_repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        turns = (PROD_CONVERSATION_ROWS * HEADROOM) // 3
        conv_id, user_id = _run(event_loop, _seed(state_repo, turns=turns))

        tail = _run(event_loop, state_repo.list_conversation_messages(
            conversation_id=conv_id, user_id=user_id, limit=200,
        ))
        assert len(tail.messages) == 200
        assert tail.total_count == turns * 3
        assert tail.latest_seq == turns * 3
        assert tail.has_more_before is True
        assert tail.messages[-1].content == ""  # the newest row is the terminal one

        earlier = _run(event_loop, state_repo.list_conversation_messages(
            conversation_id=conv_id, user_id=user_id, limit=200,
            before_seq=tail.oldest_seq,
        ))
        assert len(earlier.messages) == 200
        assert earlier.messages[-1].seq == tail.oldest_seq - 1
