"""A knowledge write finds the branch of the CALLER'S OWN working tree, not of any tree it owns.

## Why the per-project fallback was not enough

The branch memo keeps two indexes: a key per session, and a hash per (account, project) whose
fields are working trees. When a session has not reported a branch yet — a fresh session, a
session that only ever read files in a SIBLING checkout — the lookup fell straight through to the
project: one reading was taken as the answer, two became the "Two different branches" refusal.

Both outcomes are wrong for a developer with two checkouts. The refusal blocks a write whose tree
is perfectly knowable; the single reading is worse — it can come from the OTHER checkout and file
the entry on that branch until someone notices, since no edit moves a branch anchor.

The caller can name its tree now: the session bridge sends `X-AI-Council-Tree` (the tree the
client was started in), and the hook sends `session_tree` (the tree the session is working in,
from the hook payload's `cwd`). So the lookup is:

    session reading          -> the session's own tree, measured
    the session's tree       -> recorded by the hooks, else named by the client
        reading of that tree -> answered
        no reading           -> NOT answered by another tree: refused, and the readings of the
                                caller's other trees are shown as what was NOT used
    no tree known at all     -> the project, as before (one reading answers, several refuse)

And a file read in a sibling checkout no longer overwrites the session's reading: it is kept for
its own tree only.

Every scenario below is checked against the old answer in the same test, so a version that
ignores the tree cannot pass it.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt

from tests.unit.branch_memo_double import FakeRedis, use_fake_redis

P = "proj-1"


def _on(branch: str) -> ReaderAt:
    """The hook's reading of a tree on ``branch``, base unmeasured."""
    return ReaderAt(branch=branch)


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    return use_fake_redis(monkeypatch)


def _caller(user_id: str = "u") -> Any:  # noqa: ANN401 — a request double
    return SimpleNamespace(state=SimpleNamespace(treeless=False, user_id=user_id))


async def _ask(session_id: str = "", tree: str = "", user_id: str = "u") -> dict[str, Any]:
    from api_gateway.routes import conventions

    return await conventions.get_session_branch(
        _caller(user_id), P, session_id=session_id, tree=tree,
    )


@pytest.mark.asyncio
class TestTheTreeAnswersBeforeTheProject:
    async def test_a_session_that_has_not_reported_is_answered_by_its_own_tree(
        self, redis: FakeRedis,
    ) -> None:
        await branch_memo.remember("s-wt", P, _on("feat/wt"), "TREE_WT", user_id="u", session_tree="TREE_WT")
        await branch_memo.remember("s-main", P, _on("stable"), "TREE_MAIN", user_id="u", session_tree="TREE_MAIN")

        answer = await _ask(session_id="s-new", tree="TREE_WT")

        assert answer["branch"] == "feat/wt"
        assert answer["source"] == "tree"
        assert answer["lookup"]["session"] == "miss"
        assert answer["lookup"]["tree"] == "hit"
        assert answer["lookup"]["tree_source"] == "client"

        without_tree = await _ask(session_id="s-new")
        assert without_tree["branch"] == "", "control: without the tree two checkouts disagree"
        assert sorted(without_tree["candidates"]) == ["feat/wt", "stable"]

    async def test_a_tree_that_has_not_reported_is_not_answered_by_another_tree(
        self, redis: FakeRedis,
    ) -> None:
        """The misfiling case: the only reading comes from the OTHER checkout."""
        await branch_memo.remember("s-main", P, _on("stable"), "TREE_MAIN", user_id="u", session_tree="TREE_MAIN")

        answer = await _ask(session_id="s-new", tree="TREE_WT")

        assert answer["branch"] == "", (
            "the caller's tree is known and has not reported; `stable` was measured in another "
            "checkout, and an entry anchored on it would stay there for good"
        )
        assert answer["candidates"] == [], "not an ambiguity: the remedy is a read in THIS tree"
        assert answer["lookup"]["tree"] == "miss"
        assert answer["lookup"]["project"] == "not_asked"
        assert [r["branch"] for r in answer["lookup"]["readings"]] == ["stable"], (
            "the reading that was deliberately not used is named, so the refusal can say why"
        )

        without_tree = await _ask(session_id="s-new")
        assert without_tree["branch"] == "stable", "control: the old answer, from the project"
        assert without_tree["source"] == "project"

    async def test_the_session_s_own_reading_wins_over_the_tree_the_client_started_in(
        self, redis: FakeRedis,
    ) -> None:
        """A session that moved to a worktree after its bridge was spawned still names the old tree."""
        await branch_memo.remember("s1", P, _on("feat/own"), "TREE_WT", user_id="u", session_tree="TREE_WT")
        await branch_memo.remember("s-main", P, _on("stable"), "TREE_MAIN", user_id="u", session_tree="TREE_MAIN")

        answer = await _ask(session_id="s1", tree="TREE_MAIN")

        assert answer["branch"] == "feat/own"
        assert answer["source"] == "session"
        assert answer["lookup"]["session"] == "hit"

    async def test_the_tree_the_hooks_saw_wins_over_the_tree_the_client_started_in(
        self, redis: FakeRedis,
    ) -> None:
        """The session has only read a sibling's file so far, so it has no reading of its own —
        but its hooks told the gateway which tree it works in, and that is fresher than the
        tree its bridge was spawned in."""
        await branch_memo.remember("s1", P, _on("stable"), "TREE_MAIN", user_id="u", session_tree="TREE_WT")
        await branch_memo.remember("s-other", P, _on("feat/wt"), "TREE_WT", user_id="u", session_tree="TREE_WT")

        answer = await _ask(session_id="s1", tree="TREE_MAIN")

        assert answer["branch"] == "feat/wt"
        assert answer["source"] == "tree"
        assert answer["lookup"]["tree_source"] == "hook"


@pytest.mark.asyncio
class TestASiblingReadDoesNotMoveTheSession:
    async def test_a_file_read_in_a_sibling_tree_is_kept_for_that_tree_only(
        self, redis: FakeRedis,
    ) -> None:
        await branch_memo.remember("s1", P, _on("feat/own"), "TREE_WT", user_id="u", session_tree="TREE_WT")
        await branch_memo.remember("s1", P, _on("stable"), "TREE_MAIN", user_id="u", session_tree="TREE_WT")

        recalled = await branch_memo.recall("s1", P, user_id="u")
        assert recalled is not None and recalled["branch"] == "feat/own", (
            "reading a file in the main checkout does not put this session on `stable`"
        )
        sibling = await branch_memo.recall_tree(P, "TREE_MAIN", user_id="u")
        assert sibling is not None and sibling["branch"] == "stable", (
            "control: the sibling's branch was still measured, and kept for its own tree"
        )

    async def test_a_hook_that_names_no_session_tree_still_writes_the_session(
        self, redis: FakeRedis,
    ) -> None:
        """An older hook cannot say which tree the session is in; its reading is kept as before."""
        await branch_memo.remember("s1", P, _on("feat/x"), "TREE_X", user_id="u")

        recalled = await branch_memo.recall("s1", P, user_id="u")
        assert recalled is not None and recalled["branch"] == "feat/x"


@pytest.mark.asyncio
class TestASpawnerSessionFindsWhatItsChildReported:
    async def test_the_spawner_s_session_is_answered_by_the_child_s_reading(
        self, redis: FakeRedis,
    ) -> None:
        """The chat bridge names the dialog (`ws_id`) on MCP calls, while the hooks of the `claude`
        it spawns report under the CLI's own session. The child passes the spawner's id along."""
        await branch_memo.remember(
            "cli-session", P, _on("develop"), "CLONE", user_id="u", spawner_session="ws-1",
        )

        assert (await _ask(session_id="ws-1"))["branch"] == "develop"
        other = await _ask(session_id="ws-2", tree="SOMEWHERE")
        assert other["branch"] == "", "control: another dialog is not answered by this child"


@pytest.mark.asyncio
async def test_a_tree_reading_never_crosses_an_account(redis: FakeRedis) -> None:
    await branch_memo.remember("s-dima", P, _on("verify/PROJ-10756"), "SHARED_PATH", user_id="dima")

    hers = await _ask(session_id="s-natasha", tree="SHARED_PATH", user_id="natasha")
    his = await _ask(session_id="s-new", tree="SHARED_PATH", user_id="dima")

    assert hers["branch"] == ""
    assert his["branch"] == "verify/PROJ-10756", "positive control: the owner is still answered"


@pytest.mark.asyncio
async def test_every_parameter_mcp_server_sends_is_accepted_by_the_route() -> None:
    """Derived from the real client: FastAPI drops an undeclared query parameter in silence."""
    from api_gateway.routes import conventions
    from mcp_server.gateway_client import AsyncHTTPClient
    from mcp_server.incoming import override_authorization

    seen: list[dict[str, str]] = []

    def gateway(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"branch": ""})

    client = AsyncHTTPClient(base_url="http://gateway.test")
    client._client = httpx.AsyncClient(  # noqa: SLF001 — the transport is the seam under test
        base_url="http://gateway.test", transport=httpx.MockTransport(gateway),
    )
    with override_authorization("Bearer aic_test"):
        await client.get_session_branch(P, session_id="s", tree="t")
    await client.close()

    sent = set(seen[0])
    declared = set(inspect.signature(conventions.get_session_branch).parameters)
    assert "tree" in sent, "positive control: the tree is the parameter this gate was written for"
    assert sent <= declared, f"the route would silently drop {sorted(sent - declared)}"


@pytest.mark.asyncio
class TestTheLookupNamesTheWindowItWasAnsweredIn:
    """A refusal that says "wait for a reading to age out" has to say how long that is.

    The window is the memo's TTL, and only the gateway knows it: mcp-server restating the number
    would be a second copy that drifts the day the TTL moves. So every answer that carries a
    `lookup` carries the window too — the refusal's cases are exactly the ones where the reader has
    to choose between waiting and acting, and 1 257 s of age means nothing without the 12 h it is
    measured against (production, 2026-09-22: a user refused for half a day, told only "wait").
    """

    async def _every_shape(self) -> list[tuple[str, dict[str, Any]]]:
        await branch_memo.remember("s-a", P, _on("feat/a"), "TREE_A", user_id="u", session_tree="TREE_A")
        await branch_memo.remember("s-b", P, _on("stable"), "TREE_B", user_id="u", session_tree="TREE_B")
        await branch_memo.remember("s-solo", P, _on("solo"), "TREE_S", user_id="solo")
        return [
            ("session hit", await _ask(session_id="s-a")),
            ("tree hit", await _ask(session_id="s-new", tree="TREE_A")),
            ("tree miss", await _ask(session_id="s-new", tree="TREE_NEVER")),
            ("project: one", await _ask(user_id="solo")),
            ("project: several", await _ask()),
            ("project: none", await _ask(user_id="nobody")),
        ]

    async def test_every_answer_with_a_lookup_names_the_window(self, redis: FakeRedis) -> None:
        shapes = await self._every_shape()

        answered = {name: answer["lookup"]["project"] for name, answer in shapes}
        assert answered == {
            "session hit": "not_asked", "tree hit": "not_asked", "tree miss": "not_asked",
            "project: one": "one", "project: several": "several", "project: none": "none",
        }, "control: the six scenarios really are six different rungs"
        for name, answer in shapes:
            assert answer["lookup"].get("window_seconds") == branch_memo.BRANCH_MEMO_TTL_SECONDS, (
                f"{name}: the lookup does not say how long a reading lives, so a refusal built "
                "on it can only say 'wait' without saying for how long"
            )

    async def test_the_window_is_the_one_the_memo_forgets_readings_by(
        self, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Not a restated 43 200: move the TTL and the reported window moves with it."""
        monkeypatch.setattr(branch_memo, "BRANCH_MEMO_TTL_SECONDS", 600)

        answer = await _ask(user_id="nobody")

        assert answer["lookup"]["window_seconds"] == 600
