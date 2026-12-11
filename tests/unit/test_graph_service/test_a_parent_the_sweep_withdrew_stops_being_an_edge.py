"""A branch whose parent the sweep withdrew must lose its edge (found live, 2026-09-18).

## What was measured

Four stand projects mirroring one repository reported, on every hourly pass:

    branches=0 unchanged=70 edges=70 cycles_after_write=17
    repaired 1 parent chain(s) that never reached main: feat/branch-name-suggestion

The repair ran, said it repaired, and the graph kept a seventeen-branch loop — pass after
pass. The chain in the graph:

    feat/branch-name-suggestion -> release-2026-08-05-2036 -> … 17 links … -> itself

All seventeen `active`, all `parent_inferred` — nothing a fact could explain.

## The cause, and why nothing else could see it

`resolve_parent_cycles` breaks a long-standing loop by re-inferring a victim with the whole
cycle EXCLUDED. When no candidate survives that exclusion the honest answer is "this branch has
no parent I can name", and the repair writes an empty parent — a legitimate terminal state for a
chain (the docstring of the repair says so).

`sync_branches` then built `wanted_parents` from `spec.parent` **only when it was non-empty**,
so "the parent is withdrawn" was inexpressible on the write: the stale edge stayed, the loop
closed again, and the next pass repeated the whole thing. `branch_row` carries no parent — it
lives on the edge — so `branch_is_settled` saw an unchanged node and the sweep reported
`branches=0` while believing it had repaired something.

The only instrument that told the truth was `cycles_after_write` (ADR-105); everything else —
`converged`, `branches_pending`, `errors` — read healthy.

## Why an authoritative sweep may delete the edge

The same reason it may mark a branch deleted: it read the repository and is the authority on
what it saw. An ADDITIVE caller has read nothing and must not (it is the case that cannot tell
"no parent" from "did not look"), which is the control below.
"""

from __future__ import annotations

import pytest
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches

from tests.unit.test_graph_service.test_the_branch_sweep_writes_once_and_atomically import (
    PID,
    REPO,
    _existing,
    _rows_of,
    _sentinels,
    _TxStore,
)


def _store_with_edge(child: str, parent: str) -> _TxStore:
    return _TxStore(
        existing=[_existing(child), _existing(parent)],
        parent_edges=[{"child": child, "parent": parent}],
    )


@pytest.mark.asyncio
class TestWhatHappensWhenAParentIsWithdrawn:
    async def test_the_stale_edge_is_removed(self) -> None:
        """The founding case. Without this the loop the repair just broke re-closes on the
        very next read, and every downstream reader keeps the wrong lineage."""
        store = _store_with_edge("feat/x", "release-1")

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="feat/x", tip_sha="a", parent=""),
                BranchSpec(name="release-1", tip_sha="b", parent=""),
            ],
        )

        cleared = _rows_of(store, "branches:clear-parents")
        assert cleared == [{"child": branch_fqn(PID, REPO, "feat/x")}]

    async def test_a_branch_that_never_had_one_asks_for_nothing(self) -> None:
        """THE CONTROL that keeps the statement off every ordinary pass: most branches have
        no parent edge, and a sweep that issued a clear for each of them would rewrite the
        repository's whole edge set every hour to change nothing."""
        store = _TxStore(existing=[_existing("main")], parent_edges=[])

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a", parent="")],
        )

        assert "branches:clear-parents" not in _sentinels(store)

    async def test_a_parent_that_merely_moved_is_not_cleared(self) -> None:
        """A redrawn parent is a WRITE, not a withdrawal — the edge writer already deletes
        the old edge in the same statement. Issuing a clear for it too would delete the edge
        this pass just decided on, depending on statement order."""
        store = _store_with_edge("feat/x", "release-1")

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="feat/x", tip_sha="a", parent="release-2"),
                BranchSpec(name="release-1", tip_sha="b", parent=""),
                BranchSpec(name="release-2", tip_sha="c", parent=""),
            ],
        )

        assert "branches:clear-parents" not in _sentinels(store)
        assert _rows_of(store, "branches:write-parents") == [
            {
                "child": branch_fqn(PID, REPO, "feat/x"),
                "parent": branch_fqn(PID, REPO, "release-2"),
            },
        ]

    async def test_an_additive_caller_never_clears(self) -> None:
        """It read nothing, so its empty parent means "I did not look", not "there is none".
        This is the same line the deletion pass already draws, and the reason a task-side
        write cannot cost a branch its lineage.

        The shape of this case was chosen after a mutation SURVIVED it. With a single
        parentless spec the sweep never reads the existing edges at all, so an empty edge
        map — not the `additive` guard — is what stops the clear, and deleting the guard
        left every assertion green. The second spec, which HAS a parent, forces the read;
        the guard is then the only thing standing between an additive write and a branch's
        lineage.
        """
        store = _TxStore(
            existing=[_existing("feat/x"), _existing("other"), _existing("release-1")],
            parent_edges=[{"child": "feat/x", "parent": "release-1"}],
        )

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="feat/x", tip_sha="a", parent=""),
                BranchSpec(name="other", tip_sha="b", parent="release-1"),
            ],
            additive=True,
        )

        assert "branches:clear-parents" not in _sentinels(store)

    async def test_the_clear_happens_inside_the_one_transaction(self) -> None:
        """The sweep's whole point (ADR-105): a repository is written whole or not at all,
        and an edge deletion that could survive a rollback is the shape that leaves a branch
        with no lineage and no way to notice."""
        store = _store_with_edge("feat/x", "release-1")

        await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="feat/x", tip_sha="a", parent=""),
                BranchSpec(name="release-1", tip_sha="b", parent=""),
            ],
        )

        assert store.transactions == 1
        assert store.outside == []
        assert "branches:clear-parents" in _sentinels(store)


@pytest.mark.asyncio
class TestWhatTheCallerIsTold:
    async def test_the_withdrawal_is_counted_where_the_cycle_signal_is_read(self) -> None:
        """A pass that silently deletes edges is indistinguishable from one that found
        nothing to do — and this deletion is precisely what makes `cycles_after_write` drop,
        so the two numbers have to be readable side by side."""
        store = _store_with_edge("feat/x", "release-1")

        stats = await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="feat/x", tip_sha="a", parent=""),
                BranchSpec(name="release-1", tip_sha="b", parent=""),
            ],
        )

        assert stats.parent_edges_cleared == 1

    async def test_an_ordinary_pass_reports_zero_rather_than_nothing(self) -> None:
        store = _TxStore(existing=[_existing("main")], parent_edges=[])

        stats = await sync_branches(
            store,  # type: ignore[arg-type]
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a", parent="")],
        )

        assert stats.parent_edges_cleared == 0
