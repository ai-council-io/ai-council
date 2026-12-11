"""A branch reading belongs to the person whose checkout produced it (measured 2026-09-10).

## What went wrong, in the field

The per-project memo was one bucket for the whole install: `branch_by_project:<project>`,
written by every developer's `context.sh` and read by every knowledge write. On a team
project that is not a cache of "the project's branch" — it is a cache of *somebody's*
branch, handed to whoever asks next.

A user of `big-crm` whose own tree had never reported (older hooks, a client that
names no session) wrote two knowledge entries and both were anchored to
`verify/PROJ-10756-with-fe-10454` — a colleague's local branch, which existed on no remote
and in no checkout of hers. Her tree was on `PROJ-10519`. The receipt called the value
measured, and it WAS measured: from the wrong laptop. A branch anchor is set at creation
and no edit moves it, so the misfiling stays — reading as healthy from every surface —
until someone notices it and moves the entry (ADR-116).

## What these tests are for

Every one of them is written so that the OLD code — the same module with the account
dropped out of the key — answers differently. Each isolation assertion is paired with a
positive control in the same test or the next, because "nobody ever gets an answer" would
satisfy isolation while breaking the feature.

The last class is not about behaviour at all: it derives the population of key-touching
functions from the module itself, so a future read path added without an account is red
without anyone remembering to come back here.
"""
from __future__ import annotations

import importlib.util
import inspect
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from api_gateway import branch_memo
from api_gateway.reader_at import ReaderAt

from tests.unit.branch_memo_double import FakeRedis, use_fake_redis

#: Sentinels chosen so they cannot be mistaken for a prefix if one ever leaks through.
_SENTINELS = ("SESSION-X", "PROJECT-X", "USER-X")


def _key_builders() -> dict[str, Any]:
    """Every key builder of the module: a private function whose name ends in ``_key``.

    Derived, not listed. The memo grew a third index (the session's tree) after this gate was
    written, and a list naming the first two would have left its prefix out of the walk below.
    """
    return {
        name: fn for name, fn in vars(branch_memo).items()
        if inspect.isfunction(fn) and name.startswith("_") and name.endswith("_key")
    }


def _key_prefixes() -> set[str]:
    """The namespaces this module's keys live in, read off the builders themselves.

    Called rather than restated: a renamed prefix moves the walk with it, and a walk
    that carries its own copy of the names is the hand-maintained registry this project
    refuses everywhere else. Each builder takes the tail of (session, project, user) that
    its arity asks for — the order every builder here follows.
    """
    prefixes = set()
    for fn in _key_builders().values():
        arity = len(inspect.signature(fn).parameters)
        prefixes.add(fn(*_SENTINELS[-arity:]).split(":", 1)[0])
    return prefixes


def _evasive_module() -> ModuleType:
    """A module that builds this memo's keys WITHOUT going through the builders.

    Written to a real file and imported, because the walk reads source: a module built
    with `exec` has no source for `inspect.getsource`, so it would be skipped and the
    check would pass while measuring nothing — which is exactly the failure this test
    exists to make impossible.
    """
    path = Path(tempfile.mkdtemp()) / "evasive_memo.py"
    path.write_text(
        '_P = "branch_by_project"\n\n\n'
        "def by_concat(project_id):\n"
        '    return "branch_by_project:" + project_id\n\n\n'
        "def by_join(session_id, project_id):\n"
        '    return ":".join(["session_branch", session_id, project_id])\n\n\n'
        "def behind_a_constant(project_id):\n"
        '    return f"{_P}:{project_id}"\n',
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("evasive_memo", path)
    assert spec and spec.loader, "the stand-in module could not be prepared"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _key_touching_functions(module: ModuleType) -> list[tuple[str, Any]]:
    """Every function of ``module`` whose body builds one of the memo's keys.

    Two ways in, because a later reader will not necessarily go through the builders:
    a call to one of them, or the key's PREFIX appearing literally. The builders
    themselves are excluded — they are the definition, not a use.
    """
    prefixes = _key_prefixes()
    found: list[tuple[str, Any]] = []
    for name, fn in vars(module).items():
        if not inspect.isfunction(fn) or fn.__module__ != module.__name__:
            continue
        if name in {*_key_builders(), "_tree_field"}:
            continue
        try:
            source = inspect.getsource(fn)
        except OSError:  # pragma: no cover — source is available for both subjects
            continue
        builds_a_key = (
            "_key(" in source
            or "_project_key(" in source
            or any(prefix in source for prefix in prefixes)
        )
        if builds_a_key:
            found.append((name, fn))
    return found


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    return use_fake_redis(monkeypatch)


@pytest.mark.asyncio
class TestOnePersonsTreeIsNeverAnothersBranch:
    async def test_the_project_fallback_answers_only_about_the_asker(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The reported defect, reduced to two calls.

        Natasha's client cannot name a session, so the write falls back to the project.
        Dima's laptop reported minutes earlier. Before the account entered the key, this
        returned his branch and her entry was filed on it.
        """
        await branch_memo.remember(
            "dima-sess", "big-crm", ReaderAt(branch="verify/PROJ-10756-with-fe-10454"),
            tree_id="dima-tree", user_id="dima",
        )

        assert await branch_memo.recall_project("big-crm", user_id="natasha") == [], (
            "a colleague's checkout must not be a candidate for this author's anchor"
        )

    async def test_the_owner_still_gets_their_own_reading_back(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The positive control for the test above.

        Isolation is trivially satisfiable by answering nobody. This is the row that
        makes the previous assertion mean something.
        """
        await branch_memo.remember(
            "dima-sess", "big-crm", ReaderAt(branch="verify/PROJ-10756-with-fe-10454"),
            tree_id="dima-tree", user_id="dima",
        )

        recalled = await branch_memo.recall_project("big-crm", user_id="dima")

        assert [c["branch"] for c in recalled] == ["verify/PROJ-10756-with-fe-10454"]

    async def test_two_people_on_two_branches_are_not_an_ambiguity(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The other half of the same defect, and it is a different failure.

        Sharing one bucket, two colleagues on two branches read as one person with two
        checkouts — so the write is REFUSED and the refusal advises closing a worktree
        that belongs to somebody else. Each person sees exactly their own tree.
        """
        await branch_memo.remember(
            "a", "big-crm", ReaderAt(branch="PROJ-10519"), tree_id="natasha-tree", user_id="natasha",
        )
        await branch_memo.remember(
            "b", "big-crm", ReaderAt(branch="verify/PROJ-10756"), tree_id="dima-tree", user_id="dima",
        )

        assert [c["branch"] for c in await branch_memo.recall_project(
            "big-crm", user_id="natasha")] == ["PROJ-10519"]
        assert [c["branch"] for c in await branch_memo.recall_project(
            "big-crm", user_id="dima")] == ["verify/PROJ-10756"]

    async def test_two_of_one_persons_trees_still_disagree(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The control for the test above: scoping must not dissolve real ambiguity.

        One person with two worktrees on two branches is exactly the case the refusal
        exists for, and an account-keyed memo must still produce both candidates.
        """
        await branch_memo.remember(
            "a", "big-crm", ReaderAt(branch="slot-1/work"), tree_id="slot-1", user_id="dima",
        )
        await branch_memo.remember(
            "b", "big-crm", ReaderAt(branch="slot-2/work"), tree_id="slot-2", user_id="dima",
        )

        recalled = await branch_memo.recall_project("big-crm", user_id="dima")

        assert sorted(str(c["branch"]) for c in recalled) == [
            "slot-1/work", "slot-2/work",
        ]

    async def test_the_session_index_does_not_cross_accounts_either(
        self, fake_redis: FakeRedis,
    ) -> None:
        """A session id is a client-minted string, not a credential.

        It travels in a header the caller controls, so quoting somebody else's must not
        reach their reading. The account comes from the bearer token instead, which is
        the one thing on this hop a caller cannot choose freely.
        """
        await branch_memo.remember(
            "shared-sess", "big-crm", ReaderAt(branch="PROJ-10519"), tree_id="t", user_id="natasha",
        )

        assert await branch_memo.recall(
            "shared-sess", "big-crm", user_id="dima",
        ) is None
        assert await branch_memo.recall(
            "shared-sess", "big-crm", user_id="natasha",
        ) is not None, "positive control: the owner's own session still resolves"

    async def test_an_unattributed_observation_is_dropped_rather_than_shared(
        self, fake_redis: FakeRedis,
    ) -> None:
        """The bucket must not come back through the door marked "unknown".

        Storing a reading whose owner is unknown recreates the shared pool one row at a
        time: it has no rightful reader, so it would be served either to everybody or to
        nobody. Dropped, the caller degrades to "your branch was not measured", which is
        a refusal a person can act on.
        """
        await branch_memo.remember(
            "sess", "big-crm", ReaderAt(branch="PROJ-10519"), tree_id="t", user_id="",
        )

        assert fake_redis.hashes == {}
        assert fake_redis.strings == {}


class TestTheKeysThemselvesCarryTheAccount:
    def test_every_key_builder_is_part_of_the_walk(self) -> None:
        """Positive control for the derivation: the three indexes the memo keeps today."""
        assert set(_key_builders()) >= {"_key", "_project_key", "_session_tree_key"}
        assert _key_prefixes() >= {"session_branch", "branch_by_project", "session_tree"}

    def test_two_people_never_share_a_key(self) -> None:
        assert branch_memo._project_key("proj", "u1") != branch_memo._project_key(
            "proj", "u2",
        )
        assert branch_memo._key("sess", "proj", "u1") != branch_memo._key(
            "sess", "proj", "u2",
        )

    def test_every_function_that_touches_a_key_asks_whose_it_is(self) -> None:
        """Derived from the module, so the next read path is covered without a list.

        The defect was not a forgotten filter in one place — it was a key that could be
        built without naming an owner. Anything that builds one must therefore say whose
        reading it means, and this walks the module rather than restating the three
        functions that exist today.
        """
        offenders = [
            name for name, fn in _key_touching_functions(branch_memo)
            if "user_id" not in inspect.signature(fn).parameters
        ]

        assert not offenders, (
            f"{offenders} build a memo key without naming the account it belongs to — "
            "the shape that filed one developer's knowledge on another's branch"
        )

    def test_the_gate_above_can_see_a_key_toucher(self) -> None:
        """Positive control: the walk must actually reach the functions it judges.

        A gate that finds no subjects passes for the wrong reason, and this module's
        members are filtered three ways before anything is asserted.
        """
        judged = {name for name, _ in _key_touching_functions(branch_memo)}

        assert judged >= {"remember", "recall", "recall_project"}, (
            f"the walk judged {sorted(judged)}, which does not include the three "
            "readers and writers that exist — the filter, not the module, is broken"
        )

    def test_the_walk_catches_a_key_built_a_way_this_module_does_not_use(self) -> None:
        """The attack on a derived gate is ADDITION, not breakage — and it is measured.

        Breaking one of the three functions that exist proves the ASSERTIONS work: the
        subject is already in the population. What a narrow walk gets wrong is the
        function added LATER, building the same key in a form the walk does not
        recognise — it stays outside the population and the gate is green about it.

        So the walk is run against a module written to evade it: the same keys built by
        concatenation and by `str.join` instead of through the two builders. Both must
        be caught, and both are, because the walk keys on the PREFIXES it reads out of
        the real builders rather than on how the string was assembled.

        The blind spot that remains, stated because it is measured rather than guessed:
        a prefix hidden behind a module-level constant (`_P = "branch_by_project"`, then
        `f"{_P}:{pid}"`) is invisible to a source scan — see the last case below, which
        asserts the miss instead of pretending it does not exist.
        """
        caught = {name for name, _ in _key_touching_functions(_evasive_module())}

        assert "by_concat" in caught, (
            "a key glued together with + is the same key; a walk that only recognises "
            "the builders would let a new read path in beside them"
        )
        assert "by_join" in caught, "and the same for str.join"
        assert "behind_a_constant" not in caught, (
            "MEASURED BLIND SPOT, asserted so it cannot rot into a belief: a prefix "
            "reached through a module-level constant is invisible to a source scan. If "
            "this assertion ever fails the walk got better — delete the line, do not "
            "widen it back"
        )
