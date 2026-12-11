"""The branch memo keeps the reader's base in the SAME reading as its branch (ADR-233, BR-3.3).

The context hook measures ``git merge-base HEAD <default branch>`` beside the branch and sends both on every
Read/Edit. An MCP call has no tree to measure in; it reads the session's reading back through
`session-branch`. So the base must ride inside that one reading: a base kept apart from its branch could be
answered next to another tree's branch, and the line would be cut at a commit the reader is not on.

Driven through the real memo over an in-memory Redis and the real routes. Every rung of the lookup —
session, tree, project — is asked, and a reading stored before the base existed answers without one.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt
from api_gateway.routes import conventions

from tests.unit.branch_memo_double import FakeRedis, use_fake_redis

P = "proj-1"
BASE = "0123456789abcdef0123456789abcdef01234567"
OTHER_BASE = "89abcdef0123456789abcdef0123456789abcdef"


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    return use_fake_redis(monkeypatch)


async def _ask(session_id: str = "", tree: str = "") -> dict[str, Any]:
    caller = SimpleNamespace(state=SimpleNamespace(treeless=False, user_id="u"))
    return await conventions.get_session_branch(caller, P, session_id=session_id, tree=tree)  # type: ignore[arg-type]


@pytest.mark.asyncio
class TestEveryRungAnswersTheBaseOfItsReading:
    async def test_the_session_s_own_reading(self, redis: FakeRedis) -> None:
        await branch_memo.remember("s1", P, ReaderAt(branch="feat/x", base=BASE), "TREE", user_id="u")

        answer = await _ask(session_id="s1")

        assert (answer["source"], answer["branch"], answer["base"]) == ("session", "feat/x", BASE)

    async def test_the_session_s_tree(self, redis: FakeRedis) -> None:
        await branch_memo.remember("s-old", P, ReaderAt(branch="feat/x", base=BASE), "TREE", user_id="u")

        answer = await _ask(session_id="s-new", tree="TREE")

        assert (answer["source"], answer["branch"], answer["base"]) == ("tree", "feat/x", BASE)

    async def test_the_project_s_one_reading(self, redis: FakeRedis) -> None:
        await branch_memo.remember("s-old", P, ReaderAt(branch="feat/x", base=BASE), "TREE", user_id="u")

        answer = await _ask()

        assert (answer["source"], answer["branch"], answer["base"]) == ("project", "feat/x", BASE)

    async def test_a_new_reading_of_the_tree_replaces_its_base(self, redis: FakeRedis) -> None:
        """A rebase moves the base and keeps the branch: the newer reading is the answer."""
        await branch_memo.remember("s1", P, ReaderAt(branch="feat/x", base=BASE), "TREE", user_id="u")
        await branch_memo.remember("s1", P, ReaderAt(branch="feat/x", base=OTHER_BASE), "TREE", user_id="u")

        assert (await _ask(session_id="s1"))["base"] == OTHER_BASE
        assert (await _ask())["base"] == OTHER_BASE


@pytest.mark.asyncio
async def test_a_reading_stored_before_the_base_answers_without_one(redis: FakeRedis) -> None:
    """The memo outlives a deploy by its window: readings in the old shape stay readable, base empty."""
    old = json.dumps({"branch": "feat/x", "observed_at": int(time.time())})
    redis.strings["session_branch:u:s1:" + P] = old
    redis.hashes["branch_by_project:u:" + P] = {"TREE": old}

    assert (await _ask(session_id="s1"))["base"] == ""
    assert (await _ask(tree="TREE"))["base"] == ""
    project_answer = await _ask()
    assert (project_answer["branch"], project_answer["base"]) == ("feat/x", ""), "control: the branch is still read"


@pytest.mark.asyncio
async def test_the_hook_s_base_reaches_the_memo_through_the_route(redis: FakeRedis) -> None:
    """The route hands the memo the reader as the hook sent it — base included — and nothing else decides."""
    conventions._remember_session_branch(  # noqa: SLF001
        P, ReaderAt(branch="feat/x", repo_id="r-1", base=BASE), "s1", "TREE", user_id="u",
    )
    for task in list(conventions._DELIVERY_TASKS):  # noqa: SLF001
        await task

    stored = json.loads(redis.strings["session_branch:u:s1:" + P])
    assert (stored["branch"], stored["base"]) == ("feat/x", BASE)
