"""The hook already reports the branch; the gateway now keeps it (AF-345).

`context.sh` runs `git rev-parse --abbrev-ref HEAD` **in the working tree** before every
Write/Edit and sends the answer to `context-for-path` along with the session id. That is
the only measurement of "which branch is this code on" that exists anywhere in the
system — mcp-server runs in a container and cannot read a checkout — and until now it was
read for one narrowing decision and thrown away.

These tests pin the two halves of keeping it: the route records what arrived, and the
read-back answers with the observation or with nothing. Nothing in between, because a
default here is exactly the defect: a knowledge entry's branch anchor is set at creation
and no edit moves it (only a deliberate move by its author or an admin, ADR-116).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway.reader_at import ReaderAt


def _with_a_tree(user_id: str = "user-1") -> Any:
    """A caller at a checkout — the only kind these tests are about.

    The route reads two attributes of the request. `state.treeless` says whether the
    caller is an in-stack batch job with no working tree; everything below is a person
    or their agent, so it is False here and the treeless road has its own file.
    `state.user_id` is WHOSE checkout the answer may describe — the memo is keyed on it
    so that a reading never crosses an account.
    """
    return SimpleNamespace(state=SimpleNamespace(treeless=False, user_id=user_id))


class _Memo:
    """Stands in for Redis, recording what the route asked it to keep."""

    def __init__(self, stored: dict[str, object] | None = None) -> None:
        self.written: list[tuple[str, str, str, str, str]] = []
        self.asked: list[tuple[str, str, str]] = []
        self.stored = stored

    async def remember(
        self, session_id: str, project_id: str, at: ReaderAt, tree_id: str = "",
        *, user_id: str, session_tree: str = "", spawner_session: str = "",  # noqa: ARG002
    ) -> None:
        self.written.append((session_id, project_id, at.branch, tree_id, user_id))

    async def recall(
        self, session_id: str, project_id: str, *, user_id: str,
    ) -> dict[str, object] | None:
        self.asked.append((session_id, project_id, user_id))
        return self.stored


@pytest.fixture(autouse=True)
def _no_session_tree_is_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    """These scenarios predate the tree rung and ask without a tree: nothing records one.

    Declared rather than inherited — left alone, the route would ask real Redis and the
    answer would depend on whether this machine can reach one. The tree rung is the subject
    of `test_a_branch_is_found_by_the_callers_own_tree.py`.
    """
    from api_gateway.routes import conventions

    async def _none(session_id: str, project_id: str, *, user_id: str) -> str:  # noqa: ARG001
        return ""

    monkeypatch.setattr(conventions.branch_memo, "recall_session_tree", _none)


@pytest.mark.asyncio
class TestTheRouteKeepsWhatTheHookReported:
    async def test_a_branch_and_a_session_are_remembered_together(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from api_gateway.routes import conventions

        memo = _Memo()
        monkeypatch.setattr(conventions.branch_memo, "remember", memo.remember)

        conventions._remember_session_branch(
            "proj-1", ReaderAt(branch="fix/x"), "sess-1", user_id="user-1",
        )
        # The write is detached so an edit never waits on it; let it land.
        await asyncio.sleep(0)

        assert memo.written == [("sess-1", "proj-1", "fix/x", "", "user-1")]

    @pytest.mark.parametrize(
        ("branch", "session_id", "why"),
        [
            ("", "sess-1", "a hook outside a git checkout sends no branch"),
            ("fix/x", "", "a client whose spawner set no session header"),
            ("", "", "neither"),
        ],
    )
    async def test_half_an_observation_is_not_recorded(
        self, branch: str, session_id: str, why: str, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both ids or nothing.

        A branch with no session belongs to nobody, and a session with no branch is
        not an observation — writing either would put a value in the memo that a later
        read cannot attribute, which is the shape of the bug, not a partial fix.
        """
        from api_gateway.routes import conventions

        memo = _Memo()
        monkeypatch.setattr(conventions.branch_memo, "remember", memo.remember)

        conventions._remember_session_branch(
            "proj-1", ReaderAt(branch=branch), session_id, user_id="user-1",
        )
        await asyncio.sleep(0)

        assert memo.written == [], why


@pytest.mark.asyncio
class TestTheReadBack:
    async def test_an_observation_comes_back_with_its_age(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from api_gateway.routes import conventions

        memo = _Memo(
            stored={"branch": "fix/x", "observed_at": 1000, "age_seconds": 42},
        )
        monkeypatch.setattr(conventions.branch_memo, "recall", memo.recall)

        answer: dict[str, Any] = await conventions.get_session_branch(
            _with_a_tree(), "proj-1", session_id="sess-1",
        )

        assert answer["branch"] == "fix/x"
        assert answer["age_seconds"] == 42, (
            "the age is what lets a reader judge a reading taken before the caller "
            "may have switched branches without editing anything"
        )

    async def test_nothing_measured_answers_empty_and_never_a_default(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The load-bearing case.

        A miss must be distinguishable from an observation — including from an
        observation that happens to name the default branch. Answering `stable` here
        because it is the project default is precisely the failure: it reads as a
        measurement to everything downstream, and the entry it anchors can never be
        moved afterwards.
        """
        from api_gateway.routes import conventions

        memo = _Memo(stored=None)
        monkeypatch.setattr(conventions.branch_memo, "recall", memo.recall)

        async def _no_project_observation(
            project_id: str, *, user_id: str,
        ) -> list[dict[str, object]]:
            return []

        monkeypatch.setattr(
            conventions.branch_memo, "recall_project", _no_project_observation,
        )

        answer: dict[str, Any] = await conventions.get_session_branch(
            _with_a_tree(), "proj-1", session_id="sess-1",
        )

        assert answer["branch"] == ""
        assert answer["observed_at"] is None
        assert answer["age_seconds"] is None
        assert answer["candidates"] == [], (
            "a miss and an ambiguity both answer with an empty branch, and the caller "
            "tells them apart by this list — one asks for an edit, the other for a "
            "tree to be named"
        )

    async def test_two_trees_disagreeing_answer_empty_and_name_both(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The ambiguity must survive to the reader rather than be resolved here.

        Nothing in the gateway can tell which of two working trees is calling, so
        answering with either one would be a guess wearing a measurement's clothes —
        and an anchor built on it stays until somebody notices and moves it.
        """
        from api_gateway.routes import conventions

        memo = _Memo(stored=None)
        monkeypatch.setattr(conventions.branch_memo, "recall", memo.recall)

        async def _two_trees(
            project_id: str, *, user_id: str,
        ) -> list[dict[str, object]]:
            return [
                {"branch": "feature/x", "observed_at": 200, "age_seconds": 1},
                {"branch": "feature/y", "observed_at": 100, "age_seconds": 2},
            ]

        monkeypatch.setattr(conventions.branch_memo, "recall_project", _two_trees)

        answer: dict[str, Any] = await conventions.get_session_branch(
            _with_a_tree(), "proj-1", session_id="",
        )

        assert answer["branch"] == "", "the freshest is still a guess"
        assert sorted(answer["candidates"]) == ["feature/x", "feature/y"]

    async def test_a_session_that_cannot_be_named_is_answered_by_its_project(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """AF-347: the primary client sends no session id, and must still be answered."""
        from api_gateway.routes import conventions

        memo = _Memo(stored=None)
        monkeypatch.setattr(conventions.branch_memo, "recall", memo.recall)

        async def _one_tree(
            project_id: str, *, user_id: str,
        ) -> list[dict[str, object]]:
            return [{"branch": "fix/only", "observed_at": 100, "age_seconds": 5}]

        monkeypatch.setattr(conventions.branch_memo, "recall_project", _one_tree)

        answer: dict[str, Any] = await conventions.get_session_branch(
            _with_a_tree(), "proj-1", session_id="",
        )

        assert answer["branch"] == "fix/only"
        assert answer["source"] == "project"


class TestTheMemoKeyIsNotJustTheSession:
    def test_two_projects_in_one_session_do_not_share_a_branch(self) -> None:
        """One agent session routinely touches more than one project.

        Keyed by session alone, a knowledge write about project A would be anchored
        to the branch last seen while editing project B — the same misfiling this
        module exists to prevent, arrived at from a different direction.
        """
        from api_gateway.branch_memo import _key

        assert _key("sess-1", "proj-a", "user-1") != _key("sess-1", "proj-b", "user-1")
        assert _key("sess-1", "proj-a", "user-1") != _key("sess-2", "proj-a", "user-1")
        assert _key("sess-1", "proj-a", "user-1") != _key("sess-1", "proj-a", "user-2"), (
            "two people can hold the same session id only by accident, but a key that "
            "ignores the account is one where they would share a reading"
        )


class TestEveryParameterTheHookSendsIsAcceptedByTheRoute:
    """Derived from the hook, never from a list somebody maintains.

    The context hook builds the query string by hand, and FastAPI silently ignores a
    parameter the handler does not declare — so a hook that starts reporting something
    new is indistinguishable, from every side, from a hook that reports nothing. That is
    how the tree identity would have arrived and been dropped: no error, no warning, and
    a memo still keyed on the wrong thing.

    The expectation is read off the producer so the next parameter is covered without
    anyone adding a line here.
    """

    def _hook_query_parameters(self) -> set[str]:
        """The names the context hook puts on its `context-for-path` request.

        The hook runs on the program since HK-3.2: `query` in `council-hooks/src/hooks/
        context_delivery.rs` gathers the query as `(name, value)` pairs — a `vec![…]` of them and
        each `pairs.push((…))` that extends it — and `project::query_string` encodes every value.
        So the names are the first string of each pair in that function. A query written any other
        way would come back empty here, and the vacuity assertion below says so.
        """
        import pathlib
        import re

        source = pathlib.Path(__file__).resolve().parents[3] / (
            "council-hooks/src/hooks/context_delivery.rs"
        )
        text = source.read_text(encoding="utf-8")
        start = text.find("\nfn query(")
        if start < 0:
            return set()
        body = text[start:text.find("\n}\n", start)]
        if "project::query_string(&pairs)" not in body:
            return set()
        return set(re.findall(r'\(\s*"(\w+)",', body))

    def test_the_route_declares_them_all(self) -> None:
        from api_gateway.routes import conventions
        from fastapi.dependencies.utils import get_flat_params
        from fastapi.params import Query
        from fastapi.routing import APIRoute

        # What FastAPI itself reads off the query, dependencies included — the route groups the
        # reader's coordinates in one (`ReaderAt`), so its own signature does not name them.
        (route,) = [
            r for r in conventions.router.routes
            if isinstance(r, APIRoute) and r.endpoint is conventions.get_context_for_path
        ]
        declared = {p.alias for p in get_flat_params(route.dependant) if isinstance(p.field_info, Query)}
        assert {"path", "branch", "held"} <= declared, "control: the route's own query names are read"
        sent = self._hook_query_parameters()

        assert sent, "the hook's URL was not parsed — the check would pass vacuously"
        assert "tree" in sent, (
            "positive control: the tree identity is the parameter this gate was "
            "written for, and if the parse cannot see it the parse is broken"
        )
        assert "held" in sent, (
            "positive control for the appended pairs: what the reader holds is added with "
            "`pairs.push((\"held\", …))` only when there is some, and a parse that reads the "
            "`vec![…]` alone would miss it"
        )
        assert sent <= declared, (
            f"the hook sends {sorted(sent - declared)}, which FastAPI will discard "
            "in silence"
        )


@pytest.mark.asyncio
class TestTheTreeIsWhatTheMemoKeepsAbout:
    async def test_the_tree_identity_reaches_the_memo(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Measured 2026-08-26, and the cost was half a day of refused writes.

        Keyed on the branch NAME, one tree running `git checkout` left both names alive
        for the whole twelve-hour window, so an ordinary switch was indistinguishable
        from two trees disagreeing — and every knowledge write in that window was refused
        while naming a second working tree that did not exist.
        """
        from api_gateway.routes import conventions

        memo = _Memo()
        monkeypatch.setattr(conventions.branch_memo, "remember", memo.remember)

        conventions._remember_session_branch(
            "proj-1", ReaderAt(branch="fix/x"), "sess-1", "a1b2c3d4", user_id="user-1",
        )
        await asyncio.sleep(0)

        assert memo.written == [("sess-1", "proj-1", "fix/x", "a1b2c3d4", "user-1")]


@pytest.mark.asyncio
class TestTheRouteNamesTheAccountOnBothHops:
    """The memo can be perfectly scoped and the route still hand it the wrong owner.

    Both hops are the route's: it records the observation under the caller who made it,
    and asks the question on behalf of the caller who is asking. A route that passed a
    constant, or nothing, would leave the memo's keys correct and the answers wrong —
    which is why these are asserted at the route rather than at the module.
    """

    async def test_the_write_records_whose_checkout_reported(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from api_gateway.routes import conventions

        memo = _Memo()
        monkeypatch.setattr(conventions.branch_memo, "remember", memo.remember)

        conventions._remember_session_branch(
            "proj-1", ReaderAt(branch="PROJ-10519"), "sess-1", "tree-a", user_id="natasha",
        )
        await asyncio.sleep(0)

        assert memo.written == [
            ("sess-1", "proj-1", "PROJ-10519", "tree-a", "natasha"),
        ]

    async def test_the_read_asks_about_the_caller_and_nobody_else(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The reported defect at the route: one reading, two askers, one answer.

        `dima` reported; `natasha` asks. Before the account travelled this far she was
        handed his branch and filed two entries on it.
        """
        from api_gateway.routes import conventions

        readings = {
            "dima": [{
                "branch": "verify/PROJ-10756", "observed_at": 100, "age_seconds": 433,
            }],
        }

        async def _recall(
            session_id: str, project_id: str, *, user_id: str,
        ) -> dict[str, object] | None:
            return None

        async def _recall_project(
            project_id: str, *, user_id: str,
        ) -> list[dict[str, object]]:
            return readings.get(user_id, [])

        monkeypatch.setattr(conventions.branch_memo, "recall", _recall)
        monkeypatch.setattr(conventions.branch_memo, "recall_project", _recall_project)

        hers: dict[str, Any] = await conventions.get_session_branch(
            _with_a_tree("natasha"), "proj-1", session_id="",
        )
        his: dict[str, Any] = await conventions.get_session_branch(
            _with_a_tree("dima"), "proj-1", session_id="",
        )

        assert hers["branch"] == "", (
            "the first tree reported nothing, so the honest answer is nothing — the other "
            "tree's branch would become this entry's anchor, and stay there until somebody "
            "moved it by hand"
        )
        assert hers["candidates"] == []
        assert his["branch"] == "verify/PROJ-10756", (
            "positive control: the person who did report still gets their reading, or "
            "the isolation above is just a broken read path"
        )
