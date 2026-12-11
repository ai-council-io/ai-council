"""Moving a knowledge entry onto another branch (ADR-116, amending ADR-061).

An anchor was once set at creation and never revised, so a branch measured wrongly was a
permanent misfiling with no repair. `move_entry_anchors` is the repair, and what a fake can
prove about it is its own ORDER and its own REFUSALS:

* the new pair is written before the old one is taken off, so a failure part-way leaves the
  entry visible in two places rather than in none — the one state it cannot recover from;
* a pair the entry already sits on is not rewritten, because rewriting would reset its commit
  and state;
* only THIS entry's edges are detached.

What the double cannot prove — that Neo4j matches `[b.repo_id, b.name] IN $pairs` the way the
double does — belongs to the integration test on a real graph
(`tests/integration/test_moving_knowledge_between_branches.py`).
"""
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

import pytest
from graph_service.domain.anchors import (
    ANCHORED_IN,
    BranchAnchor,
    move_entry_anchors,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "22222222-2222-2222-2222-222222222222"
REPO_B = "33333333-3333-3333-3333-333333333333"
ENTRY = f"{PID}::knowledge/note/misfiled"
NEIGHBOUR = f"{PID}::knowledge/note/neighbour"


def _branch(repo: str, name: str) -> str:
    return f"{PID}::branch/{repo}/{name}"


class _Graph:
    """A stateful double: edges written are the edges read back.

    `anchors_of` is answered from the edges this double holds, so `before`/`after` in the
    result are what the "graph" says rather than what the request said — the property the
    result exists to have. Every write is logged in order, which is what the ordering test
    reads.
    """

    def __init__(
        self,
        *,
        branches: list[tuple[str, str]],
        edges: dict[str, list[tuple[str, str]]] | None = None,
        refuse_edges_to: set[str] | None = None,
    ) -> None:
        self.branches = {_branch(repo, name): (repo, name) for repo, name in branches}
        self.edges: dict[tuple[str, str], dict[str, Any]] = {}
        for entry, pairs in (edges or {}).items():
            for repo, name in pairs:
                self.edges[(entry, _branch(repo, name))] = {
                    "commit_sha": "c0ffee", "anchor_state": "anchored", "task_id": "",
                }
        self.refuse_edges_to = refuse_edges_to or set()
        self.writes: list[tuple[str, str]] = []

    @contextlib.asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_Graph]:
        yield self

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        raise AssertionError(f"nothing here may create a node: {label} {fqn}")

    async def create_edge(
        self,
        source_fqn: str,
        target_fqn: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        assert rel_type == ANCHORED_IN
        self.writes.append(("attach", target_fqn))
        if target_fqn not in self.branches or target_fqn in self.refuse_edges_to:
            return None
        self.edges[(source_fqn, target_fqn)] = dict(properties or {})
        return properties

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "anchors:existing-branches" in cypher:
            return [
                {"fqn": fqn, "incarnation": "1"}
                for fqn in params["fqns"] if fqn in self.branches
            ]
        if "anchors:of-entry" in cypher:
            rows = []
            for (entry, branch), props in sorted(self.edges.items()):
                if entry != params["entry_fqn"]:
                    continue
                repo, name = self.branches[branch]
                rows.append({
                    "repo_id": repo, "branch": name, "branch_status": "active",
                    "commit_sha": props.get("commit_sha", ""),
                    "anchor_state": props.get("anchor_state", ""),
                    "task_id": props.get("task_id", ""),
                })
            return rows
        if "anchors:detach" in cypher:
            wanted = {tuple(pair) for pair in params["pairs"]}
            gone = []
            for (entry, branch) in list(self.edges):
                if entry == params["entry_fqn"] and self.branches[branch] in wanted:
                    del self.edges[(entry, branch)]
                    gone.append({"name": self.branches[branch][1]})
                    self.writes.append(("detach", branch))
            return gone
        if "branches:defaults" in cypher:
            # No default in the graph: an unseen target cannot be hung anywhere, so the
            # write path's invention declines and the target stays missing.
            return []
        raise AssertionError(f"unexpected query: {cypher[:60]}")

    def branches_of(self, entry: str) -> set[str]:
        return {self.branches[b][1] for (e, b) in self.edges if e == entry}


@pytest.mark.asyncio
class TestMovingAnEntry:
    async def test_the_entry_ends_on_the_target_and_off_the_old_branch(self) -> None:
        """The reported case: an entry measured onto a neighbour worktree's branch."""
        graph = _Graph(
            branches=[(REPO_A, "PROJ-10853"), (REPO_A, "PROJ-10831")],
            edges={ENTRY: [(REPO_A, "PROJ-10853")]},
        )

        result = await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="PROJ-10831")],
        )

        assert graph.branches_of(ENTRY) == {"PROJ-10831"}
        assert result.before == ["PROJ-10853"]
        assert result.after == ["PROJ-10831"]
        assert result.detached == ["PROJ-10853"]
        assert result.complete
        assert not result.unchanged

    async def test_the_new_anchor_is_written_before_the_old_one_is_taken_off(self) -> None:
        """Add, then remove. The other order has a moment — and, on a failure, a final
        state — in which the entry is anchored nowhere and every reader has lost it."""
        graph = _Graph(
            branches=[(REPO_A, "old"), (REPO_A, "new")],
            edges={ENTRY: [(REPO_A, "old")]},
        )

        await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="new")],
        )

        assert graph.writes == [
            ("attach", _branch(REPO_A, "new")),
            ("detach", _branch(REPO_A, "old")),
        ]

    async def test_a_target_that_cannot_be_anchored_leaves_the_old_anchor_in_place(
        self,
    ) -> None:
        """The target is not in the graph and cannot be invented (no default to hang it
        from). Nothing is detached: an entry visible in the wrong place can still be moved
        again, an entry visible nowhere cannot be found to be moved."""
        graph = _Graph(
            branches=[(REPO_A, "old")],
            edges={ENTRY: [(REPO_A, "old")]},
        )

        result = await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="nowhere")],
        )

        assert graph.branches_of(ENTRY) == {"old"}
        assert not result.complete
        assert result.added.missing_branches == [f"{REPO_A}/nowhere"]
        assert result.detached == []
        assert result.after == ["old"]
        assert not [w for w in graph.writes if w[0] == "detach"]

    async def test_a_refused_edge_write_leaves_the_old_anchor_in_place(self) -> None:
        """The branch exists and the edge write came back empty — the AF-125 shape. Same
        answer as a missing branch: nothing is taken off until the new pair has landed."""
        graph = _Graph(
            branches=[(REPO_A, "old"), (REPO_A, "new")],
            edges={ENTRY: [(REPO_A, "old")]},
            refuse_edges_to={_branch(REPO_A, "new")},
        )

        result = await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="new")],
        )

        assert graph.branches_of(ENTRY) == {"old"}
        assert result.added.unwritable_branches == [f"{REPO_A}/new"]
        assert result.detached == []

    async def test_moving_onto_where_it_already_is_writes_nothing(self) -> None:
        graph = _Graph(
            branches=[(REPO_A, "here")],
            edges={ENTRY: [(REPO_A, "here")]},
        )

        result = await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="here")],
        )

        assert result.unchanged
        assert graph.writes == []
        assert result.before == result.after == ["here"]

    async def test_a_pair_it_already_sits_on_is_not_rewritten(self) -> None:
        """Re-anchoring an existing pair would reset its commit to the request's (empty) one
        and turn a completed anchor back into a pending one. Only the pairs it is NOT on
        yet are written; only the pairs it should no longer be on are taken off."""
        graph = _Graph(
            branches=[(REPO_A, "feat"), (REPO_B, "old"), (REPO_B, "feat")],
            edges={ENTRY: [(REPO_A, "feat"), (REPO_B, "old")]},
        )

        result = await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[
                BranchAnchor(repo_id=REPO_A, branch="feat"),
                BranchAnchor(repo_id=REPO_B, branch="feat"),
            ],
        )

        assert graph.writes == [
            ("attach", _branch(REPO_B, "feat")),
            ("detach", _branch(REPO_B, "old")),
        ]
        assert graph.edges[(ENTRY, _branch(REPO_A, "feat"))]["commit_sha"] == "c0ffee"
        assert result.detached == ["old"]

    async def test_only_this_entrys_edges_are_detached(self) -> None:
        graph = _Graph(
            branches=[(REPO_A, "old"), (REPO_A, "new")],
            edges={ENTRY: [(REPO_A, "old")], NEIGHBOUR: [(REPO_A, "old")]},
        )

        await move_entry_anchors(
            graph, project_id=PID, entry_fqn=ENTRY,
            anchors=[BranchAnchor(repo_id=REPO_A, branch="new")],
        )

        assert graph.branches_of(NEIGHBOUR) == {"old"}

    async def test_an_empty_target_is_refused(self) -> None:
        """No target is not "move it nowhere": it would unanchor the entry, and an
        unanchored entry answers nobody."""
        graph = _Graph(branches=[(REPO_A, "old")], edges={ENTRY: [(REPO_A, "old")]})

        with pytest.raises(ValueError, match="somewhere to move"):
            await move_entry_anchors(graph, project_id=PID, entry_fqn=ENTRY, anchors=[])

        assert graph.branches_of(ENTRY) == {"old"}
