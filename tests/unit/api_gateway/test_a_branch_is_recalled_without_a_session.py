"""A branch must be recallable by PROJECT, because the caller cannot name a session.

`context.sh` measures the branch in the working tree and reports it with a session id.
mcp-server then wants it back — and cannot ask by session, because a Claude Code client
sends no session id at all (AF-347, measured: the client mints the id and exports it to
its CHILDREN, while the MCP header expands against the client's own environment, where it
never appears). So the finest key both sides can name is the project — plus the ACCOUNT,
which the gateway knows from the bearer token on both hops and which is never optional:
readings do not cross accounts, and every call below therefore names one
(`test_a_branch_reading_never_crosses_an_account.py` is where that is the subject).

That key is exact while a person has one working tree, and ambiguous the moment two of
their trees sit on different branches. The ambiguity must be REPORTED rather than resolved:
picking the freshest would misfile an entry permanently, and a branch anchor is never
revised.
"""
from __future__ import annotations

import json
import time

import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt

from tests.unit.branch_memo_double import FakeRedis, use_fake_redis


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    return use_fake_redis(monkeypatch)


@pytest.mark.asyncio
class TestTheProjectCanBeAskedWhenTheSessionCannot:
    async def test_remembering_records_the_branch_under_the_project_too(
        self, fake_redis: FakeRedis,
    ) -> None:
        """Without this the observation is reachable only by a key nobody can supply.

        Asserted through `recall_project` rather than on the hash's own field names: the
        field identifies the TREE and is an implementation detail that has already moved
        once. What must hold is that the branch comes back when asked by project alone.
        """
        await branch_memo.remember("sess-1", "proj-1", ReaderAt(branch="feature/x"), user_id="u1")

        assert branch_memo._project_key("proj-1", "u1") in fake_redis.hashes
        assert [c["branch"] for c in await branch_memo.recall_project("proj-1", user_id="u1")] == [
            "feature/x",
        ]

    async def test_one_reported_branch_is_recalled_by_project_alone(
        self, fake_redis: FakeRedis,
    ) -> None:
        await branch_memo.remember("sess-1", "proj-1", ReaderAt(branch="feature/x"), user_id="u1")

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert [c["branch"] for c in recalled] == ["feature/x"]

    async def test_two_trees_on_different_branches_both_come_back(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The caller must be able to REFUSE. Returning one would misfile permanently."""
        await branch_memo.remember("sess-1", "proj-1", ReaderAt(branch="feature/x"), user_id="u1")
        await branch_memo.remember("sess-2", "proj-1", ReaderAt(branch="feature/y"), user_id="u1")

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert sorted(str(c["branch"]) for c in recalled) == ["feature/x", "feature/y"]

    async def test_two_sessions_on_the_same_branch_are_one_candidate(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The control: six sessions in one tree are the normal case and unambiguous."""
        await branch_memo.remember("sess-1", "proj-1", ReaderAt(branch="feature/x"), user_id="u1")
        await branch_memo.remember("sess-2", "proj-1", ReaderAt(branch="feature/x"), user_id="u1")

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert [c["branch"] for c in recalled] == ["feature/x"]

    async def test_an_observation_older_than_the_window_is_not_a_candidate(
        self, fake_redis: FakeRedis,
    ) -> None:
        """A tree abandoned yesterday must not make today's write ambiguous."""
        stale = int(time.time()) - branch_memo.BRANCH_MEMO_TTL_SECONDS - 60
        fake_redis.hashes[branch_memo._project_key("proj-1", "u1")] = {
            "tree-abandoned": json.dumps(
                {"branch": "feature/old", "observed_at": stale},
            ),
            "tree-live": json.dumps(
                {"branch": "feature/x", "observed_at": int(time.time())},
            ),
        }

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert [c["branch"] for c in recalled] == ["feature/x"]

    async def test_a_project_nobody_reported_recalls_nothing(
        self, fake_redis: FakeRedis,
    ) -> None:
        assert await branch_memo.recall_project("proj-unseen", user_id="u1") == []


@pytest.mark.asyncio
class TestOneTreeSwitchingBranchesIsNotADisagreement:
    """The memo must key on the TREE, not on the branch name.

    Keyed by branch, a `git checkout` leaves BOTH names alive for the whole window —
    twelve hours — and every knowledge write in that time is refused, with a message
    blaming a second working tree that does not exist. Measured 2026-08-26: one session
    reporting two branches in sequence produced two live candidates, which is exactly
    what two trees produce, so the two cases were indistinguishable.

    On this machine a branch switch is ordinary and a second worktree is rare, so the
    common case was the one being refused. Found by the peer session `ai-council-c0`,
    from the refusal's own wording: it claimed to observe trees while observing values.
    """

    async def test_a_tree_that_switches_branches_leaves_one_candidate(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The whole point. `git checkout` must not close writing for twelve hours."""
        await branch_memo.remember(
            "sess-1", "proj-1", ReaderAt(branch="feature/before"), tree_id="tree-a", user_id="u1",
        )
        await branch_memo.remember(
            "sess-1", "proj-1", ReaderAt(branch="feature/after"), tree_id="tree-a", user_id="u1",
        )

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert [c["branch"] for c in recalled] == ["feature/after"], (
            "one tree holds one branch at a time; the earlier reading describes a "
            "state that no longer exists"
        )

    async def test_two_trees_on_different_branches_still_disagree(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The control, and it is what the tree key must NOT cost.

        Without it, 'switching is not a conflict' would be satisfied by a memo that
        holds one branch for the whole project — which is last-writer-wins, the very
        thing the refusal exists to prevent.
        """
        await branch_memo.remember(
            "sess-1", "proj-1", ReaderAt(branch="feature/x"), tree_id="tree-a", user_id="u1",
        )
        await branch_memo.remember(
            "sess-2", "proj-1", ReaderAt(branch="feature/y"), tree_id="tree-b", user_id="u1",
        )

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert sorted(str(c["branch"]) for c in recalled) == [
            "feature/x", "feature/y",
        ]

    async def test_two_sessions_in_one_tree_are_one_candidate(
        self, fake_redis: FakeRedis,
    ) -> None:
        """Six sessions share this machine's single tree. They are not six trees."""
        await branch_memo.remember(
            "sess-1", "proj-1", ReaderAt(branch="feature/x"), tree_id="tree-a", user_id="u1",
        )
        await branch_memo.remember(
            "sess-2", "proj-1", ReaderAt(branch="feature/x"), tree_id="tree-a", user_id="u1",
        )

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert [c["branch"] for c in recalled] == ["feature/x"]

    async def test_a_client_that_names_no_tree_falls_back_to_its_session(
        self, fake_redis: FakeRedis,
    ) -> None:
        """A hook older than this change sends no tree, and must still self-correct.

        Falling back to the branch name — the previous key — would reinstate the
        twelve-hour refusal for exactly the callers who cannot be updated yet.
        """
        await branch_memo.remember("sess-1", "proj-1", ReaderAt(branch="feature/before"), user_id="u1")
        await branch_memo.remember("sess-1", "proj-1", ReaderAt(branch="feature/after"), user_id="u1")

        recalled = await branch_memo.recall_project("proj-1", user_id="u1")

        assert [c["branch"] for c in recalled] == ["feature/after"]
