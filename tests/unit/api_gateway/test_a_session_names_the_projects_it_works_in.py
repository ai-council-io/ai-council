"""The gateway can say which projects a caller's session — or tree — has been working in.

A tool called without `project` used to answer with the list of every project the caller can see
and nothing else ("No project specified"), measured on production 2026-09-17 as a class of agent
complaints. The hooks already name the project on every Read and Edit (`context-for-path` is
project-scoped), so the fact exists: the memo that keeps the branch readings keeps, beside them,
which projects each session and each working tree reported. `resolve_project(None)` in mcp-server
reads it back — one project answers, several are named and refused, none falls back to the list.

Keyed by the account like every other index of the memo, so a colleague's session can never make
a project the answer for someone else.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt
from api_gateway.routes.conventions import get_project_scope_conventions


class _IndexWrite:
    def __init__(self, store: _FakeRedis) -> None:
        self.store = store

    def sadd(self, key: str, member: str) -> None:
        self.key, self.member = key, member

    def expire(self, key: str, seconds: int) -> None:
        assert key == self.key and seconds == branch_memo.BRANCH_MEMO_TTL_SECONDS
        self.expiry = seconds

    async def execute(self) -> None:
        assert self.expiry
        await self.store.sadd(self.key, self.member)


class _FakeRedis:
    """Enough of Redis for the memo: strings, hashes and sets (TTL ignored)."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.sets: dict[str, set[str]] = {}

    def pipeline(self, *, transaction: bool) -> _IndexWrite:
        assert transaction
        return _IndexWrite(self)

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.strings[key] = value

    async def get(self, key: str) -> str | None:
        return self.strings.get(key)

    async def hset(self, key: str, field: str, value: str) -> None:
        self.hashes.setdefault(key, {})[field] = value

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hdel(self, key: str, *fields: str) -> None:
        for field in fields:
            self.hashes.get(key, {}).pop(field, None)

    async def sadd(self, key: str, *members: str) -> None:
        self.sets.setdefault(key, set()).update(members)

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def expire(self, key: str, seconds: int) -> None:
        return None


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> _FakeRedis:
    fake = _FakeRedis()

    async def _get_redis() -> Any:  # noqa: ANN401 — stands in for redis.asyncio.Redis
        return fake

    monkeypatch.setattr(branch_memo, "_get_redis", _get_redis)
    return fake


def _caller(user_id: str = "u") -> Any:  # noqa: ANN401 — a request double
    return SimpleNamespace(state=SimpleNamespace(treeless=False, user_id=user_id))


async def _ask(session_id: str = "", tree: str = "", user_id: str = "u") -> dict[str, Any]:
    from api_gateway.routes import session_memo

    return await session_memo.get_session_projects(_caller(user_id), session_id=session_id, tree=tree)


@pytest.mark.asyncio
async def test_a_prompt_names_only_its_session_before_any_file_or_branch(redis: _FakeRedis) -> None:
    for project in ("proj-a", "proj-a", "proj-b"):
        assert await get_project_scope_conventions(
            _caller(), project, session_id="s-1", include_rules=False,
        ) == []
        if project == "proj-a":
            assert await _ask("s-1") == {"projects": ["proj-a"], "source": "session"}

    assert await _ask("s-1") == {"projects": ["proj-a", "proj-b"], "source": "session"}
    assert await _ask("s-2") == await _ask("s-1", user_id="other") == {"projects": [], "source": ""}
    assert not redis.strings and not redis.hashes


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["treeless", "read_only"])
async def test_restricted_callers_cannot_set_the_session_project(redis: _FakeRedis, flag: str) -> None:
    request = _caller()
    setattr(request.state, flag, True)
    await get_project_scope_conventions(request, "proj-a", session_id="s-1", include_rules=False)
    assert not redis.sets


@pytest.mark.asyncio
async def test_the_session_s_project_is_named(redis: _FakeRedis) -> None:
    await branch_memo.remember("s-1", "proj-a", ReaderAt(branch="main"), "TREE_A", user_id="u", session_tree="TREE_A")

    answer = await _ask(session_id="s-1")

    assert answer == {"projects": ["proj-a"], "source": "session"}


@pytest.mark.asyncio
async def test_a_session_that_has_reported_nothing_is_answered_by_its_tree(redis: _FakeRedis) -> None:
    await branch_memo.remember("s-old", "proj-a", ReaderAt(branch="main"), "TREE_A", user_id="u", session_tree="TREE_A")

    answer = await _ask(session_id="s-new", tree="TREE_A")

    assert answer == {"projects": ["proj-a"], "source": "tree"}


@pytest.mark.asyncio
async def test_two_projects_are_both_named_in_a_stable_order(redis: _FakeRedis) -> None:
    await branch_memo.remember("s-1", "proj-b", ReaderAt(branch="main"), "TREE_B", user_id="u")
    await branch_memo.remember("s-1", "proj-a", ReaderAt(branch="main"), "TREE_A", user_id="u")

    answer = await _ask(session_id="s-1")

    assert answer == {"projects": ["proj-a", "proj-b"], "source": "session"}


@pytest.mark.asyncio
async def test_nothing_recorded_is_an_empty_answer_not_a_guess(redis: _FakeRedis) -> None:
    assert await _ask(session_id="s-1", tree="TREE_A") == {"projects": [], "source": ""}


@pytest.mark.asyncio
async def test_a_colleague_s_session_names_no_project_for_anyone_else(redis: _FakeRedis) -> None:
    await branch_memo.remember("shared-id", "proj-a", ReaderAt(branch="main"), "SHARED_TREE", user_id="dima")

    hers = await _ask(session_id="shared-id", tree="SHARED_TREE", user_id="natasha")
    his = await _ask(session_id="shared-id", user_id="dima")

    assert hers == {"projects": [], "source": ""}
    assert his["projects"] == ["proj-a"], "positive control: the owner is still answered"


@pytest.mark.asyncio
async def test_the_route_is_mounted() -> None:
    """A handler nobody routes to is a capability that is written, not shipped."""
    from api_gateway.main import create_app
    from api_gateway.response_fidelity import _api_routes

    # Walked through the included routers: a plain pass over `app.routes` finds only the docs
    # endpoints since FastAPI 0.141 (knowledge/note/b33bfaf94cd941d5a00dbc26f23c69c1).
    paths = {route.path for route in _api_routes(create_app())}
    assert len(paths) > 150, "the walk lost the included routers; its verdict would mean nothing"
    assert "/api/v1/session-projects" in paths
