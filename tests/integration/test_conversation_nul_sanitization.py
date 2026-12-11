"""Integration regression: NUL (U+0000) in conversation messages must persist.

Real Postgres, via the session-scoped ``postgres_container`` fixture. Reproduces
the prod incident: a ``tool_result`` that inlined a screenshot's PNG bytes put a
``\\u0000`` code point inside the JSON ``payload``. PostgreSQL ``jsonb`` rejects
``\\u0000`` even as an escape — asyncpg raised ``UntranslatableCharacterError:
unsupported Unicode escape sequence`` — so ``append_conversation_message`` 500'd
on every retry. Because the claude-bridge drains its outbox as a strict FIFO,
that one poison row wedged the head and froze persistence for every chat behind
it: the user saw assistant answers "disappear" on reload.

The fix strips U+0000 at the repository write boundary (``content`` is ``text``,
``payload`` / ``attachments`` are ``jsonb``). These tests insert the exact
poison shape through the real repo and assert it now persists, NUL-free, with
structure intact.

``append_chat_message`` (workspace chat) shares the same ``_strip_nul_*``
helpers applied identically and is covered by the helper unit tests
(``tests/unit/test_state_service/test_nul_sanitization.py``); it is not
re-seeded here (it would require full Task FK setup) since the DB-level
behaviour proven here is identical.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, Conversation, Project, User
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

_CONV = "11111111-1111-1111-1111-111111111111"
_USER = "22222222-2222-2222-2222-222222222222"
_PROJ = "33333333-3333-3333-3333-333333333333"

# NUL built via chr(0) so this source file never itself contains a NUL byte
# (Python cannot parse one) — the very class of input under test.
_NUL = chr(0)

# The exact prod shape: a tool_result whose content inlined a PNG's bytes.
# ``_NUL`` is the byte PostgreSQL jsonb cannot store; ``�`` (decode
# replacement) is legal and must survive.
_POISON_PAYLOAD = {
    "tool_use_id": "toolu_017QkVCD9EVY1cpaNahaHGmG",
    "content": "�PNG\r\n\x1a\n" + _NUL * 3 + "\rIHDR" + _NUL * 2 + "\x07�" + _NUL,
    "is_error": False,
}


def _has_nul(obj: object) -> bool:
    if isinstance(obj, str):
        return _NUL in obj
    if isinstance(obj, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in obj.items())
    if isinstance(obj, list):
        return any(_has_nul(v) for v in obj)
    return False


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
        factory = async_sessionmaker(engine, expire_on_commit=False)
        # FK prerequisites + the conversation the appends target.
        async with factory() as session:
            session.add(User(id=_USER, email="o@x.test", name="Owner"))
            await session.flush()
            # migration 036 dropped canonical_url from projects (moved to repositories).
            session.add(Project(id=_PROJ, name="proj", owner_id=_USER))
            await session.flush()
            session.add(Conversation(
                id=_CONV, user_id=_USER, project_id=_PROJ, title="chat",
                is_snapshot=False, public_token=None,
            ))
            await session.commit()
        return factory

    session_factory = event_loop.run_until_complete(_setup())
    yield StateRepository(session_factory)

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


@pytest.mark.integration
class TestConversationNulSanitization:
    def test_single_append_with_nul_payload_persists(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        # Pre-fix this raised asyncpg UntranslatableCharacterError (gateway 500).
        row = event_loop.run_until_complete(
            state_repo.append_conversation_message(
                conversation_id=_CONV, user_id=_USER, role="assistant",
                kind="tool_result", content=None, payload=dict(_POISON_PAYLOAD),
                prompt_request_id="req-1", turn_seq=1,
            ),
        )
        assert row is not None
        assert row.payload is not None
        assert not _has_nul(row.payload)
        # Non-NUL data is preserved: ids, flags, and the legal U+FFFD bytes.
        assert row.payload["tool_use_id"] == _POISON_PAYLOAD["tool_use_id"]
        assert row.payload["is_error"] is False
        assert "�" in row.payload["content"]

    def test_content_nul_stripped_on_text_column(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        row = event_loop.run_until_complete(
            state_repo.append_conversation_message(
                conversation_id=_CONV, user_id=_USER, role="assistant",
                kind="assistant_text", content="hel" + _NUL + "lo", payload=None,
                prompt_request_id="req-2", turn_seq=1,
            ),
        )
        assert row is not None
        assert row.content == "hello"

    def test_batch_append_with_nul_persists(
        self,
        state_repo: StateRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        rows = event_loop.run_until_complete(
            state_repo.append_conversation_messages(
                conversation_id=_CONV, user_id=_USER,
                messages=[
                    {
                        "role": "user", "kind": "user_message",
                        "content": "see this" + _NUL, "prompt_request_id": "req-3",
                        "turn_seq": 0,
                    },
                    {
                        "role": "assistant", "kind": "tool_result",
                        "payload": dict(_POISON_PAYLOAD),
                        "attachments": [{"n" + _NUL + "ame": "shot" + _NUL + ".png"}],
                        "prompt_request_id": "req-3", "turn_seq": 1,
                    },
                ],
            ),
        )
        assert len(rows) == 2
        assert rows[0].content == "see this"
        assert not _has_nul(rows[1].payload)
        assert not _has_nul(rows[1].attachments)
        # Read-back proves it round-trips through jsonb, not just the ORM cache.
        stored = event_loop.run_until_complete(
            state_repo.list_conversation_messages(
                conversation_id=_CONV, user_id=_USER,
            ),
        )
        assert any(not _has_nul(m.payload) for m in stored.messages if m.payload)
