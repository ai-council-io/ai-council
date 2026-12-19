"""Turning a branch name into anchors (ADR-061, B2.4.b).

The caller supplies a name; an anchor needs ``(repo_id, branch)``. Everything
worth testing here is what happens when those two do not line up.
"""
from __future__ import annotations

import json
from typing import Any, cast

import pytest
from mcp_server.tools.branch_anchors import (
    _anchors_for_named_branch,
    resolve_anchors,
)
from mcp_server.writer_line import WriterLine

from tests.unit.mcp_caller import calling_as

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_B = "33333333-3333-3333-3333-333333333333"


class _Client:
    def __init__(self, branches: list[dict[str, Any]] | Exception) -> None:
        self._branches = branches
        self.calls = 0

    async def list_branches(self, _project_id: str) -> dict[str, Any]:
        self.calls += 1
        if isinstance(self._branches, Exception):
            raise self._branches
        return {"branches": self._branches}

    async def get_session_branch(
        self, _project_id: str, *, session_id: str = "", tree: str = "",  # noqa: ARG002
    ) -> dict[str, Any]:
        """Nobody measured. This class exercises anchor SHAPING, not derivation."""
        return {"branch": "", "candidates": []}


def _row(repo_id: str, name: str, status: str = "active") -> dict[str, Any]:
    return {"repo_id": repo_id, "name": name, "status": status, "tip_sha": "abc"}


@pytest.mark.asyncio
class TestResolvingABranch:
    async def test_no_branch_anchors_nothing_and_says_the_branch_is_unknown(self) -> None:
        """No anchors, and — since AF-345 — the fact that none could be established.

        The server still reads an empty anchor list as "bind to the defaults". What
        changed is that the caller is told, because for a project that HAS branches
        the defaults are a different place from where the author is working, and the
        anchor stays there until someone notices and moves it by hand (ADR-116).

        The lookup that used to be skipped here now decides the verdict, so the old
        claim — "a round trip that changes no outcome" — is no longer true.
        """
        client = _Client([_row(REPO_A, "main")])

        result = await resolve_anchors(client, PID)

        assert result.anchors == []
        assert result.warning == ""
        assert result.branch_unknown is True
        assert client.calls == 1

    async def test_a_branch_binds_to_the_repository_that_has_it(self) -> None:
        client = _Client([_row(REPO_A, "feat/x"), _row(REPO_B, "main")])

        result = await _anchors_for_named_branch(client, PID, "feat/x")

        assert result.anchors == [
            {"repo_id": REPO_A, "branch": "feat/x", "commit_sha": ""},
        ]

    async def test_the_same_name_in_two_repositories_binds_to_both(self) -> None:
        """A task branch is created with the same name in every repository it
        touches (B1.5.a), and one agent turn edits several of them. Picking one
        would leave the other repository's readers without the entry."""
        client = _Client([_row(REPO_A, "feat/x"), _row(REPO_B, "feat/x")])

        result = await _anchors_for_named_branch(client, PID, "feat/x")

        assert [a["repo_id"] for a in result.anchors] == [REPO_A, REPO_B]

    async def test_naming_a_repository_narrows_it(self) -> None:
        client = _Client([_row(REPO_A, "feat/x"), _row(REPO_B, "feat/x")])

        result = await _anchors_for_named_branch(client, PID, "feat/x", REPO_B)

        assert [a["repo_id"] for a in result.anchors] == [REPO_B]

    async def test_the_commit_is_left_for_later(self) -> None:
        """The agent writes at the end of its turn, with the work uncommitted.
        A commit here would be the PARENT branch's (ADR-061 §2)."""
        client = _Client([_row(REPO_A, "feat/x")])

        result = await _anchors_for_named_branch(client, PID, "feat/x")

        assert result.anchors[0]["commit_sha"] == ""

    async def test_a_deleted_branch_is_not_a_target(self) -> None:
        """And it must not be re-created as an unseen one either. A branch the
        graph has HELD and seen deleted ended; recreating it here would revive a
        name whose knowledge the archival rules have retired, which is the
        incarnation trap D7 exists for. "Not seen yet" means the graph never
        held the name at all."""
        client = _Client([_row(REPO_A, "feat/x", status="deleted")])

        result = await _anchors_for_named_branch(client, PID, "feat/x")

        assert result.anchors == []
        assert result.warning


@pytest.mark.asyncio
class TestWhenItCannotBeResolved:
    async def test_a_branch_council_has_not_seen_still_holds_the_entry(
        self,
    ) -> None:
        """Not being in Council's clone is the ordinary state of a branch that
        matters: a task's branch lives in the VM stand until someone pushes, a
        developer may not be ready to push, and a hypothesis branch may never be
        pushed at all — nor should it have to be.

        Binding to the defaults, which is what used to happen here, published to
        everyone precisely the note its author meant to keep beside their own
        work. One repository is unambiguous, so the branch is recorded from the
        author's word and the entry stays on it.
        """
        client = _Client([_row(REPO_A, "main")])

        result = await _anchors_for_named_branch(client, PID, "feat/never-pushed")

        assert result.anchors == [
            {"repo_id": REPO_A, "branch": "feat/never-pushed", "commit_sha": ""},
        ]
        assert "feat/never-pushed" in result.warning

    async def test_an_unseen_branch_still_warns_although_it_anchored(
        self,
    ) -> None:
        """The anchor and the warning are not alternatives.

        The entry lands where its author meant it to, AND the placement rests on
        a branch Council cannot check yet — they need both facts. The renderer
        used to print the warning only when anchoring had failed, so the day
        unseen branches started anchoring, the message went silent (found in the
        e2e run that introduced it).
        """
        client = _Client([_row(REPO_A, "main")])

        result = await _anchors_for_named_branch(client, PID, "feat/never-pushed")

        assert result.anchors
        assert result.warning

    async def test_several_repositories_and_no_repo_named_falls_back(
        self,
    ) -> None:
        """A branch name is not an identity across repositories (ADR-046), and
        guessing which one the author meant would put the entry on a branch of a
        repository they are not working in. The old behaviour is the safe answer
        here, and the warning says what would fix it."""
        client = _Client([_row(REPO_A, "main"), _row(REPO_B, "main")])

        result = await _anchors_for_named_branch(client, PID, "feat/never-pushed")

        assert result.anchors == []
        assert "repo" in result.warning
        assert "default" in result.warning

    async def test_a_named_repository_resolves_it_even_with_several(
        self,
    ) -> None:
        client = _Client([_row(REPO_A, "main"), _row(REPO_B, "main")])

        result = await _anchors_for_named_branch(
            client, PID, "feat/never-pushed", REPO_B,
        )

        assert result.anchors == [
            {"repo_id": REPO_B, "branch": "feat/never-pushed", "commit_sha": ""},
        ]

    async def test_an_unreachable_graph_is_reported_not_raised(self) -> None:
        """Losing the branch lookup must not lose the knowledge entry."""
        client = _Client(RuntimeError("graph-service is down"))

        result = await _anchors_for_named_branch(client, PID, "feat/x")

        assert result.anchors == []
        assert result.warning


class TestTheStandIsStamped:
    """ADR-061 §4: until the work is committed the entry is readable only from
    the stand it was written in — including by its own author."""

    @pytest.mark.asyncio
    async def test_every_write_path_stamps_the_task(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both writing tools, and by EXECUTION rather than by reading their source.

        The predecessor grepped `store_knowledge` for a literal and went red the day the
        stamping moved into the helper both tools now share — while the behaviour it was
        written to protect had just been extended to a second tool it could not see. A test
        that names its subject cannot follow it.
        """
        from mcp_server.tools import branch_anchors
        from mcp_server.tools import knowledge_tool as kt

        sent: list[tuple[dict[str, object], WriterLine]] = []

        class _Fake:
            async def list_branches(self, _pid: str) -> dict[str, object]:
                return {"branches": [_row(REPO_A, "feat/x")]}

            async def get_session_branch(
                self, _pid: str, *, session_id: str = "", tree: str = "",  # noqa: ARG002
            ) -> dict[str, object]:
                """The tree's report — the ONLY source of a branch since 2026-08-26.

                Present because the production path asks for it, not because this
                test is about derivation: a fake that cannot answer what the code
                actually calls proves the mechanism against the author's belief
                rather than against the code.
                """
                return {
                    "branch": "feat/x", "observed_at": 1, "age_seconds": 3,
                    "candidates": ["feat/x"],
                }

            async def create_knowledge(
                self, _pid: str, data: dict[str, object], *, line: WriterLine,
            ) -> dict[str, object]:
                sent.append((data, line))
                return {"fqn": "p::knowledge/note/1", "linked_count": 1}

            async def find_similar_knowledge(
                self, *_a: object, **_k: object,
            ) -> dict[str, object]:
                return {"results": []}

        async def _pid(_p: str) -> str:
            return PID

        async def _repo_id(_p: str, r: str) -> str:
            return r

        monkeypatch.setattr(kt, "get_client", _Fake)
        monkeypatch.setattr(kt, "resolve_project", _pid)
        monkeypatch.setattr(kt, "resolve_repo", _repo_id)
        monkeypatch.setattr(kt, "current_task_id", lambda: "task-77")
        monkeypatch.setattr(branch_anchors, "current_task_id", lambda: "task-77")

        store = getattr(kt.store_knowledge, "fn", kt.store_knowledge)
        batch = getattr(kt.batch_store_knowledge, "fn", kt.batch_store_knowledge)
        await store(
            title="t", content="c", project="p",
        )
        await batch(
            entries=json.dumps([{"title": "t", "content": "c", "type": "note"}]),
            project="p",
        )

        assert len(sent) == 2
        for data, line in sent:
            anchors = cast("list[dict[str, str]]", data["anchors"])
            assert anchors[0]["task_id"] == line.task_id == "task-77"

    def test_the_read_path_names_the_task(self) -> None:
        """Read by NAME, not by line number.

        `inspect.getsource` resolves through a line number frozen at import time, so editing
        the file during a long run makes it return a different function's body — silently. This
        test failed twice that way on 2026-08-24 and passed in isolation every time; the
        conclusion drawn ("the tree has an order-dependent test") was wrong. See
        `tests/source_reading.py` for the demonstration and for why the quiet direction — a gate
        PASSING on the wrong function — is the worse half.
        """
        from mcp_server.tools import branch_anchors, knowledge_tool

        from tests.source_reading import source_of

        assert "read_line(" in source_of(knowledge_tool.list_knowledge)
        # Both the wide view and the measured line state the stand.
        assert "task_id=current_task_id()" in source_of(branch_anchors.read_line)
        assert "task_id=current_task_id()" in source_of(branch_anchors.measured_line)

    def test_asking_which_stand_never_raises(self) -> None:
        """Unlike ``resolve_task``, which demands one. Outside a stand the honest
        answer is "none", and raising would break every read made outside a
        task — which is most of them."""
        from mcp_server.client import current_task_id

        assert isinstance(current_task_id(), str)


class _ClientWithSession(_Client):
    """A gateway that also answers "what branch did this session's tree report".

    Modelled on the real one: the answer is an envelope, and "nobody measured"
    arrives as an empty ``branch`` rather than as an error or a missing key.
    """

    def __init__(
        self,
        branches: list[dict[str, Any]] | Exception,
        observed: dict[str, Any] | Exception | None = None,
    ) -> None:
        super().__init__(branches)
        self._observed = observed
        self.session_calls: list[tuple[str, str]] = []

    async def get_session_branch(
        self, project_id: str, *, session_id: str = "", tree: str = "",  # noqa: ARG002
    ) -> dict[str, Any]:
        self.session_calls.append((project_id, session_id))
        if isinstance(self._observed, Exception):
            raise self._observed
        return self._observed or {"branch": "", "observed_at": None, "age_seconds": None}


@pytest.mark.asyncio
class TestTheBranchIsMeasuredWhenNobodyNamesIt:
    """AF-345: a branch anchor is set at creation and no edit moves it.

    So the value cannot be left to whoever remembers to pass it. `context.sh`
    reports `git rev-parse --abbrev-ref HEAD` from the working tree on every edit
    and the gateway remembers it per session; this is where that measurement is
    picked up. What must never happen is a DEFAULT: an entry filed on a guess is
    filed permanently, and reads as healthy from every surface.
    """

    async def test_an_unnamed_branch_is_taken_from_what_the_tree_reported(self) -> None:
        client = _ClientWithSession(
            [_row(REPO_A, "fix/thing")],
            observed={"branch": "fix/thing", "observed_at": 1, "age_seconds": 42},
        )

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.anchors == [
            {"repo_id": REPO_A, "branch": "fix/thing", "commit_sha": ""},
        ]
        assert result.derived_branch == "fix/thing"
        assert result.derived_age_seconds == 42, (
            "the age travels with the reading: only the caller knows whether they "
            "switched branches since their last edit"
        )
        assert result.branch_unknown is False
        assert client.session_calls == [(PID, "sess-1")]

    async def test_nothing_measured_refuses_rather_than_defaulting(self) -> None:
        """The whole point. A miss must not become the project default.

        The failure this replaces was silent AND permanent: the tree was on
        `fix/agent-memory-adoption-defects`, the argument was omitted, and the
        entry landed on `stable` with the receipt reporting that as an observation.
        """
        client = _ClientWithSession([_row(REPO_A, "main")], observed={"branch": ""})

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.branch_unknown is True
        assert result.anchors == []
        assert result.derived_branch == ""

    async def test_a_project_with_no_branch_graph_is_not_refused(self) -> None:
        """The refusal must not fire where the guess could not be wrong.

        A project whose graph holds no branches is not filtered at all, so an entry
        binding to the defaults there loses nothing and there is nothing for the
        author to correct. A gate that fails work it cannot improve is one that gets
        edited until it fails nothing.
        """
        client = _ClientWithSession([], observed={"branch": ""})

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.branch_unknown is False
        assert result.anchors == []

    async def test_an_unattributed_call_is_asked_anyway_and_answered_by_project(
        self,
    ) -> None:
        """The inversion that makes the mechanism reach the primary client at all.

        An earlier version refused to ask when the caller named no session, on the
        grounds that asking "what branch is session '' on" invites a fabricated
        identity. That reasoning holds for the SESSION key and does not hold for the
        question: measured 2026-08-26 at the process level, a Claude Code client
        never names its session, so declining to ask made the whole derivation inert
        for the only client that matters (AF-347).

        The gateway now answers by PROJECT when it cannot answer by session, so an
        empty session is an ordinary call rather than a reason to stop.
        """
        client = _ClientWithSession([_row(REPO_A, "main")], observed={"branch": "main"})

        with calling_as():
            result = await resolve_anchors(client, PID)

        assert result.anchors == [
            {"repo_id": REPO_A, "branch": "main", "commit_sha": ""},
        ]
        assert result.branch_unknown is False
        assert client.session_calls == [(PID, "")], (
            "the question is asked with an empty session on purpose — declining to "
            "ask is what left the primary client unmeasured"
        )
        assert result.session_unattributed is True, (
            "still reported, because a caller whose client names no session cannot "
            "be narrowed to its own tree and should know the answer came from the "
            "project"
        )

    async def test_two_trees_disagreeing_refuses_and_names_both(self) -> None:
        """The case that replaces the override.

        No caller can state a branch any more, so nothing can be overruled. What CAN
        happen is two working trees of one project sitting on different branches:
        both report inside the window, and nothing here can tell which is calling.
        Taking the freshest would be a guess wearing a measurement's clothes, and the
        anchor it produced would never be revised.
        """
        client = _ClientWithSession(
            [_row(REPO_A, "main")],
            observed={"branch": "", "candidates": ["feature/x", "feature/y"]},
        )

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.anchors == []
        assert result.branch_unknown is True
        assert sorted(result.ambiguous_branches) == ["feature/x", "feature/y"]

    async def test_one_tree_is_not_reported_as_a_disagreement(self) -> None:
        """The control. Six sessions in ONE tree are the ordinary case, and a
        mechanism that called that a conflict would refuse every write on this
        machine."""
        client = _ClientWithSession(
            [_row(REPO_A, "only/branch")],
            observed={
                "branch": "only/branch", "observed_at": 1, "age_seconds": 5,
                "candidates": ["only/branch"],
            },
        )

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.derived_branch == "only/branch"
        assert result.ambiguous_branches == []
        assert result.branch_unknown is False

    async def test_a_gateway_that_cannot_answer_is_a_miss_not_a_crash(self) -> None:
        """An outage and an unmeasured session are the same fact to a caller.

        Both mean "nobody measured", and both are answered with a question rather
        than a default — a write that fails loudly can be retried, a write filed
        on a guess cannot be repaired at all.
        """
        client = _ClientWithSession(
            [_row(REPO_A, "main")], observed=RuntimeError("gateway down"),
        )

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.branch_unknown is True
        assert result.anchors == []

    async def test_the_derivation_survives_the_unseen_branch_path(self) -> None:
        """The tail has four exits; the stamp must be on all of them.

        A branch the tree reports but Council has never swept is the ordinary case
        for work in progress. It takes a different exit from the happy path, and a
        field remembered on one exit and forgotten on another is exactly the class
        of defect this whole change is about.
        """
        client = _ClientWithSession(
            [_row(REPO_A, "main")],
            observed={"branch": "fix/unpushed", "observed_at": 1, "age_seconds": 7},
        )

        with calling_as(session_id="sess-1"):
            result = await resolve_anchors(client, PID)

        assert result.anchors == [
            {"repo_id": REPO_A, "branch": "fix/unpushed", "commit_sha": ""},
        ]
        assert "has not seen a branch" in result.warning
        assert result.derived_branch == "fix/unpushed"
        assert result.derived_age_seconds == 7
