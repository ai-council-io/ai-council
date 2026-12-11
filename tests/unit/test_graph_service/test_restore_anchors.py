"""Re-placing an imported entry's branch anchors (ADR-061 + AF-28).

Each decision in ``restore_anchors`` has a plausible wrong answer, so each has a
control case here that must come out the other way:

* it must place an anchor on a branch the target has — and must NOT invent a
  branch the target lacks;
* it must carry the BUNDLE's incarnation — not the target branch's, which would
  raise abandoned knowledge onto a recycled name (D7);
* it must clear a foreign task stand — and keep it on a true restore;
* it must refuse an ambiguous name rather than pick a repository.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.domain.anchors import (
    ANCHOR_ANCHORED,
    ANCHOR_PENDING,
    IncomingAnchor,
    restore_anchors,
)

PID = "11111111-1111-1111-1111-111111111111"
ENTRY = f"{PID}::knowledge/note/x"


def _store(
    branch_rows: list[dict[str, Any]], *, edge_writes: bool = True,
) -> MagicMock:
    """``create_edge`` returns a dict on success, ``None`` when it matched nothing.

    Returning ``None`` unconditionally — which this fake used to do — makes every
    successful write look like a failure, so the fake has to tell the two apart or
    the tests below say nothing about either.
    """
    store = MagicMock()
    store.query = AsyncMock(return_value=branch_rows)
    store.create_edge = AsyncMock(
        return_value={"anchor_state": "anchored"} if edge_writes else None,
    )
    return store


def _row(
    name: str, repo_id: str = "repo-tgt", incarnation: str = "1",
) -> dict[str, Any]:
    return {
        "fqn": f"{PID}::branch/{repo_id}/{name}",
        "name": name,
        "repo_id": repo_id,
        "incarnation": incarnation,
        "status": "active",
    }


@pytest.mark.asyncio
class TestPlacement:
    async def test_places_an_anchor_by_branch_name(self) -> None:
        store = _store([_row("stable")])
        result = await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="stable", repo_id="repo-src")],
            same_project=False,
        )
        assert result.written == 1
        store.create_edge.assert_awaited_once()
        args = store.create_edge.await_args.args
        assert args[0] == ENTRY
        assert args[1] == f"{PID}::branch/repo-tgt/stable"

    async def test_a_branch_the_target_lacks_is_reported_not_created(self) -> None:
        """Branch existence is the sweep's truth, not a bundle's.

        Inventing one would put a line of work in the graph that no repository
        has.
        """
        store = _store([])
        result = await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="feat/never-pushed")],
            same_project=False,
        )
        assert result.written == 0
        assert result.unknown_branches == ["feat/never-pushed"]
        store.create_edge.assert_not_awaited()
        store.upsert_node.assert_not_called()

    async def test_the_source_repo_id_picks_between_same_named_branches(self) -> None:
        """A true restore knows its repository, so it does not have to guess."""
        store = _store([_row("main", repo_id="repo-a"), _row("main", repo_id="repo-b")])
        result = await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="main", repo_id="repo-b")],
            same_project=True,
        )
        assert result.written == 1
        assert store.create_edge.await_args.args[1].endswith("repo-b/main")

    async def test_an_ambiguous_name_is_refused(self) -> None:
        """Two repositories of one project routinely both call it ``main``.

        Picking one would anchor the entry to work it never described.
        """
        store = _store([_row("main", repo_id="repo-a"), _row("main", repo_id="repo-b")])
        result = await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="main", repo_id="repo-elsewhere")],
            same_project=False,
        )
        assert result.written == 0
        assert result.ambiguous_branches == ["main"]
        store.create_edge.assert_not_awaited()


@pytest.mark.asyncio
class TestIncarnation:
    async def test_the_bundles_incarnation_is_written_not_the_branchs(self) -> None:
        """D7: a name reused after deletion is a different line of work.

        Stamping the branch's CURRENT incarnation would make the predecessor's
        archived knowledge visible on it. Carrying the original means the anchor
        simply does not match, which is the correct outcome.
        """
        store = _store([_row("stable", incarnation="3")])
        await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="stable", incarnation="1")],
            same_project=True,
        )
        props = store.create_edge.await_args.args[3]
        assert props["incarnation"] == "1"

    async def test_an_absent_incarnation_defaults_to_one(self) -> None:
        """Control case: every anchor written before incarnations existed."""
        store = _store([_row("stable", incarnation="2")])
        await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="stable", incarnation="")],
            same_project=True,
        )
        assert store.create_edge.await_args.args[3]["incarnation"] == "1"


@pytest.mark.asyncio
class TestTaskStand:
    async def test_a_foreign_task_stand_is_cleared(self) -> None:
        """A stand id from another project names no stand here.

        Kept, the anchor is private to something that does not exist — invisible
        to everyone, including the importer. Cleared, it belongs to its branch for
        every reader, which is how the admissible-anchor rule already treats a
        pending anchor with no stand.
        """
        store = _store([_row("feat/x")])
        await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(
                name="feat/x", anchor_state=ANCHOR_PENDING, task_id="task-src",
            )],
            same_project=False,
        )
        props = store.create_edge.await_args.args[3]
        assert props["task_id"] == ""
        assert props["anchor_state"] == ANCHOR_PENDING

    async def test_a_restore_into_the_same_project_keeps_the_stand(self) -> None:
        store = _store([_row("feat/x")])
        await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(
                name="feat/x", anchor_state=ANCHOR_PENDING, task_id="task-1",
            )],
            same_project=True,
        )
        assert store.create_edge.await_args.args[3]["task_id"] == "task-1"


@pytest.mark.asyncio
class TestDegenerateInput:
    async def test_no_anchors_queries_nothing(self) -> None:
        store = _store([])
        result = await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY, incoming=[], same_project=True,
        )
        assert result.written == 0
        store.query.assert_not_awaited()

    async def test_commit_and_state_travel_verbatim(self) -> None:
        store = _store([_row("stable")])
        await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(
                name="stable", commit_sha="deadbeef", anchor_state=ANCHOR_ANCHORED,
            )],
            same_project=True,
        )
        props = store.create_edge.await_args.args[3]
        assert props["commit_sha"] == "deadbeef"
        assert props["anchor_state"] == ANCHOR_ANCHORED


@pytest.mark.asyncio
class TestUnwritableEdge:
    async def test_a_refused_edge_write_is_not_counted_as_an_anchor(self) -> None:
        """``create_edge`` matches both ends on the shared ``:Entity`` label and
        returns nothing when either is missing. Counting the call would report an
        anchor that does not exist — and an entry anchored nowhere is invisible
        with nobody notified, the one failure mode this dimension cannot recover
        from on its own."""
        store = _store([_row("stable")], edge_writes=False)
        result = await restore_anchors(
            store, project_id=PID, entry_fqn=ENTRY,
            incoming=[IncomingAnchor(name="stable")],
            same_project=True,
        )
        assert result.written == 0
        assert result.unwritable_branches == ["stable"]
        # Distinct from "the branch is not there": it WAS found.
        assert result.unknown_branches == []
