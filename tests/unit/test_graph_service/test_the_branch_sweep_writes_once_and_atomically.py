"""The branch sweep writes one repository in ONE transaction, and only the difference.

## What was wrong

The sweep wrote a branch at a time: an incarnation probe and an upsert per branch, a detach
and an edge per parent, an edge per merge, then the deletion pass — each its own auto-commit
transaction. On the 2 590-branch repository that is some ten thousand round trips, and none of
them can be taken back.

The cost is not only time. Two statements that must agree were in two transactions:
``BUMP_INCARNATION_ON_REVIVAL`` read the PREVIOUS status and the upsert then wrote the new one.
A process that died between them left a branch whose incarnation had been bumped while its
status still said ``deleted`` — and the next sweep bumped it AGAIN, orphaning every anchor the
branch ever carried, permanently and silently.

## What these tests can and cannot see

They are about what the sweep ASKS the graph to do: how many transactions it opens, which rows
it sends, which statements carry which rule. A fake cannot execute Cypher, so the EFFECT of the
``CASE`` expressions — that an empty tip does not erase a known one, that an additive caller
does not lower ``observed``, that a rollback leaves the graph as it was — is pinned against a
real Neo4j in ``tests/integration/test_branch_sweep_is_atomic.py``. Neither half stands alone:
this file would pass on a query that asks for the right thing and computes it wrongly, and the
integration file cannot say the sweep did it in one transaction rather than four hundred.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest
from graph_service.domain import branches
from graph_service.domain.branches import (
    BRANCH_STATUS_DELETED,
    BranchSpec,
    MergeSpec,
    branch_fqn,
    sync_branches,
)
from graph_service.domain.parent_cycles import count_parent_cycles

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


class _Tx:
    """One transaction's statements, in order."""

    def __init__(self, store: _TxStore) -> None:
        self._store = store

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self._store.statements.append((cypher, params))
        if self._store.fail_on and self._store.fail_on in cypher:
            raise RuntimeError("neo4j went away mid-sweep")
        if "branches:existing" in cypher:
            return self._store.existing
        if "branches:parent-edges" in cypher:
            return self._store.parent_edges
        if "branches:mark-deleted" in cypher:
            return [{"marked": self._store.marked, "as_merged": 0}]
        if "branches:upsert" in cypher:
            return [{"upserted": len(params.get("rows", []))}]
        if "branches:write-parents" in cypher or "branches:record-merges" in cypher:
            return [{"written": len(params.get("rows", []))}]
        return []


class _TxStore:
    """A store that can open transactions, and remembers everything about them.

    Writes OUTSIDE a transaction are recorded separately rather than rejected: a test that
    forbids them must be able to say how many there were.
    """

    def __init__(
        self,
        existing: list[dict[str, Any]] | None = None,
        parent_edges: list[dict[str, Any]] | None = None,
    ) -> None:
        self.existing = existing or []
        self.parent_edges = parent_edges or []
        self.statements: list[tuple[str, dict[str, Any]]] = []
        self.outside: list[tuple[str, dict[str, Any]]] = []
        self.nodes: list[tuple[str, str, dict[str, Any]]] = []
        self.edges: list[tuple[str, str, str, dict[str, Any] | None]] = []
        self.transactions = 0
        self.committed = 0
        self.rolled_back = 0
        self.indexed: list[str] = []
        self.marked = 0
        self.fail_on = ""

    @contextlib.asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_Tx]:
        self.transactions += 1
        self.indexed.extend(labels)
        try:
            yield _Tx(self)
        except BaseException:
            self.rolled_back += 1
            raise
        self.committed += 1

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.outside.append((cypher, params))
        return []

    async def upsert_node(
        self, label: str, fqn: str, properties: dict[str, Any],
    ) -> dict[str, Any] | None:
        self.nodes.append((label, fqn, properties))
        return properties

    async def create_edge(
        self,
        source_fqn: str,
        target_fqn: str,
        rel_type: str,
        properties: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        self.edges.append((source_fqn, target_fqn, rel_type, properties))
        return properties


def _sentinels(store: _TxStore) -> list[str]:
    """The statements a transaction ran, by their sentinel comment."""
    out: list[str] = []
    for cypher, _ in store.statements:
        for line in cypher.splitlines():
            if line.strip().startswith("// branches:"):
                out.append(line.strip().removeprefix("// "))
                break
    return out


def _rows_of(store: _TxStore, sentinel: str) -> list[dict[str, Any]]:
    for cypher, params in store.statements:
        if f"// {sentinel}" in cypher:
            rows = params.get("rows")
            return list(rows) if rows else []
    return []


def _existing(name: str, **overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    """A row shaped like what ``branches:existing`` projects.

    The FIELD LIST is checked against the query's own RETURN aliases by the gate below, so a
    projection that stops carrying something the sweep compares fails there rather than here.
    """
    row: dict[str, Any] = {
        "name": name,
        "status": branches.BRANCH_STATUS_ACTIVE,
        "observed": "true",
        "tip_sha": "",
        "tip_committed_at": "",
        # ``BranchSpec`` defaults this to True — a branch observed from outside has an
        # INFERRED parent — so a row claiming "false" would differ from every ordinary spec
        # and make each of these tests write a branch it meant to leave alone.
        "parent_inferred": "true",
        "is_default": "false",
        "is_base": "false",
    }
    row.update(overrides)
    # The tip the writer recorded first (KR-19): the one the line holds unless a test names another, and
    # none for a line holding no tip — the writer records only a tip it was given.
    row.setdefault("tip_first_recorded", row["tip_sha"])
    # Its last observation (ADR-233 BR-D2): a line holding a tip has been observed at least once; one
    # holding none has not, and the writer numbers only a tip it was given.
    row.setdefault("tip_seq", 1 if row["tip_sha"] else None)
    return row


class TestOneTransaction:
    async def test_the_whole_sweep_opens_exactly_one(self) -> None:
        """Every statement of one repository's sweep belongs to one transaction, so a failure
        anywhere in it takes the whole sweep back rather than leaving half a repository."""
        store = _TxStore()
        await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a", is_default=True),
                BranchSpec(name="feat/x", tip_sha="b", parent="main"),
                BranchSpec(name="feat/y", tip_sha="c", parent="main"),
            ],
            merges=[MergeSpec(source="feat/y", target="main", merge_commit_sha="m")],
        )

        assert store.transactions == 1, (
            f"the sweep opened {store.transactions} transactions — a branch written in one and "
            f"a deletion applied in another cannot be taken back together"
        )
        assert store.committed == 1
        assert store.rolled_back == 0

    async def test_nothing_is_written_outside_it(self) -> None:
        """A single statement left outside is the whole property gone: it commits on its own."""
        store = _TxStore()
        await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a", is_default=True)],
        )

        assert store.outside == [], f"ran outside the transaction: {store.outside}"
        assert store.nodes == [], "wrote a node through the per-node path"
        assert store.edges == [], "wrote an edge through the per-edge path"

    async def test_the_branch_label_is_indexed_before_the_transaction_opens(self) -> None:
        """``:Branch(fqn)`` must be indexed on its very first node (ADR-060 §1), and index
        creation cannot happen inside a data transaction — so the opener does it."""
        store = _TxStore()
        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a", is_default=True)],
        )

        assert branches.BRANCH_LABEL in store.indexed

    async def test_a_failure_anywhere_rolls_the_whole_sweep_back(self) -> None:
        """The deletion pass archives knowledge. A sweep that failed after it, with the
        branches it was reconciling against never written, is worse than one that did nothing."""
        store = _TxStore(existing=[_existing("gone")])
        store.marked = 1
        store.fail_on = "branches:mark-deleted"

        with pytest.raises(RuntimeError, match="went away"):
            await sync_branches(
                store, project_id=PID, repo_id=REPO,
                branches=[BranchSpec(name="main", tip_sha="a", is_default=True)],
            )

        assert store.rolled_back == 1
        assert store.committed == 0


class TestOnlyTheDifference:
    async def test_a_repository_that_did_not_move_writes_no_branch(self) -> None:
        """The hourly sweep re-reports the same branches. Writing all of them costs the whole
        repository's write load for nothing — and moves ``updated_at`` on every node, so
        nothing downstream can tell a branch that changed from one that was merely re-read."""
        store = _TxStore(existing=[
            _existing("main", tip_sha="a", is_default="true"),
            _existing("feat/x", tip_sha="b"),
        ], parent_edges=[{"child": "feat/x", "parent": "main"}])

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a", is_default=True),
                BranchSpec(name="feat/x", tip_sha="b", parent="main"),
            ],
        )

        assert _rows_of(store, "branches:upsert") == []
        assert _rows_of(store, "branches:write-parents") == []
        assert stats.branches_upserted == 0
        assert stats.branches_unchanged == 2

    async def test_a_moved_tip_writes_that_branch_and_no_other(self) -> None:
        store = _TxStore(existing=[
            _existing("main", tip_sha="a", is_default="true"),
            _existing("feat/x", tip_sha="b"),
        ], parent_edges=[{"child": "feat/x", "parent": "main"}])

        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a", is_default=True),
                BranchSpec(name="feat/x", tip_sha="MOVED", parent="main"),
            ],
        )

        rows = _rows_of(store, "branches:upsert")
        assert [row["fqn"] for row in rows] == [branch_fqn(PID, REPO, "feat/x")]

    async def test_a_parent_that_did_not_move_is_not_redrawn(self) -> None:
        """Redrawing costs a DELETE and a MERGE per branch, and the delete is the dangerous
        half: an edge removed and not re-created leaves the branch seeing only itself."""
        store = _TxStore(
            existing=[_existing("main", tip_sha="a"), _existing("feat/x", tip_sha="b")],
            parent_edges=[{"child": "feat/x", "parent": "main"}],
        )

        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="feat/x", tip_sha="b", parent="main"),
            ],
        )

        assert _rows_of(store, "branches:write-parents") == []

    async def test_a_reparented_branch_is_written(self) -> None:
        store = _TxStore(
            existing=[
                _existing("main", tip_sha="a"),
                _existing("rel", tip_sha="r"),
                _existing("feat/x", tip_sha="b"),
            ],
            parent_edges=[{"child": "feat/x", "parent": "main"}],
        )

        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="rel", tip_sha="r"),
                BranchSpec(name="feat/x", tip_sha="b", parent="rel"),
            ],
        )

        rows = _rows_of(store, "branches:write-parents")
        assert rows == [{
            "child": branch_fqn(PID, REPO, "feat/x"),
            "parent": branch_fqn(PID, REPO, "rel"),
        }]

    async def test_an_unknown_tip_is_not_a_difference(self) -> None:
        """A sweep that could not read the tip offers an empty one. Treating that as a change
        would rewrite the branch on every pass AND — because the write keeps what it cannot
        replace — write nothing, so the difference would never close."""
        store = _TxStore(existing=[_existing("main", tip_sha="a", is_default="true")])

        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="", is_default=True)],
        )

        assert _rows_of(store, "branches:upsert") == []


class TestWhatTheStatementsCarry:
    """What a fake cannot execute, it can still be asked to hand over.

    These read the Cypher the sweep sends. That is the producer's own text rather than a
    belief about it — the only thing available in-process, and the reason the integration
    file exists beside this one.
    """

    def test_the_incarnation_is_read_before_the_new_status_lands(self) -> None:
        """A branch coming back from ``deleted`` is a new incarnation (D7). The bump reads the
        PREVIOUS status, so its ``SET`` must come before the one that overwrites it — the
        whole reason the old code needed two statements, now an ordering inside one."""
        cypher = branches.UPSERT_BRANCHES
        bump = cypher.index("b.incarnation = CASE")
        props = cypher.index("b += row.props")
        assert bump < props, (
            "the incarnation is computed after the properties land, so it reads the status the "
            "sweep just wrote and can never bump"
        )

    def test_an_empty_tip_never_erases_a_known_one(self) -> None:
        assert "b.tip_sha = CASE WHEN row.tip_sha <> ''" in branches.UPSERT_BRANCHES
        assert "ELSE b.tip_sha END" in branches.UPSERT_BRANCHES

    def test_an_additive_caller_never_lowers_observed(self) -> None:
        """``observed`` bounds what the sweep may conclude: a branch it has never seen lives
        somewhere it cannot read. An additive caller has read nothing, so writing its ``false``
        over a sweep's ``true`` would stop that branch being prunable for good."""
        assert "b.observed = CASE WHEN row.observed = 'true' THEN 'true'" in (
            branches.UPSERT_BRANCHES
        )
        assert "ON CREATE SET b.observed = row.observed" in branches.UPSERT_BRANCHES
        assert "ELSE b.observed END" in branches.UPSERT_BRANCHES

    def test_the_parent_write_deletes_the_old_edge_first(self) -> None:
        """A branch has exactly one parent, and visibility walks ``BRANCHED_FROM`` upward: a
        stale edge left beside the new one permanently widens what the branch can see."""
        cypher = branches.WRITE_PARENTS
        assert cypher.index("DELETE old") < cypher.index("MERGE (c)-[r:BRANCHED_FROM]->(p)")

    async def test_an_additive_sweep_asks_nothing_about_what_is_missing(self) -> None:
        """An additive caller speaks for the branches it names and for nothing else, so both
        the empty-report guard and the deletion pass are questions it never claims to answer."""
        store = _TxStore(existing=[_existing("gone")])
        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="task/1", tip_sha="t")],
            additive=True,
        )
        assert "branches:mark-deleted" not in _sentinels(store)


class TestTheProjectionCarriesWhatTheDifferenceReads:
    """Derived from the query, not from a list. A field the sweep compares and the projection
    stopped asking for reads as "unchanged" for every branch — the sweep would then write
    nothing, for ever, and report a clean pass."""

    def test_every_field_the_comparison_reads_is_returned(self) -> None:
        aliases = set(re.findall(r" AS (\w+)", branches.EXISTING_BRANCHES))
        missing = set(branches.COMPARED_BRANCH_FIELDS) - aliases
        assert not missing, (
            f"branches:existing does not project {sorted(missing)}, so the sweep compares "
            f"against a key that is never there and every branch reads as changed — or, worse, "
            f"as unchanged"
        )

    def test_the_gate_is_not_vacuous(self) -> None:
        """A projection this reader could not parse would yield an empty alias set and make
        every membership test above pass by accident."""
        assert len(branches.COMPARED_BRANCH_FIELDS) >= 6


class TestCyclesAfterWrite:
    """The sweep vouches for the graph it just wrote, and it asks the graph rather than its
    own intention: the parent repair (ADR-104) runs over a map in memory, and "the map has no
    cycle" is not "the graph has no cycle" — a concurrent writer, a dropped statement or an
    edge the repair never saw all break the second without touching the first."""

    async def test_the_count_is_taken_inside_the_same_transaction(self) -> None:
        store = _TxStore(parent_edges=[
            {"child": "a", "parent": "b"}, {"child": "b", "parent": "a"},
        ])
        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="a", tip_sha="1"), BranchSpec(name="b", tip_sha="2")],
        )

        assert "branches:parent-edges" in _sentinels(store)
        assert stats.cycles_after_write == 2, (
            "both members of the loop are in it, and reporting one would read as a stray edge"
        )

    async def test_a_healthy_repository_reports_none(self) -> None:
        store = _TxStore(parent_edges=[{"child": "feat/x", "parent": "main"}])
        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="1")],
        )
        assert stats.cycles_after_write == 0


class TestCountParentCycles:
    """The counter is pure, so it is tested on its own rather than through a graph."""

    def test_a_chain_that_ends_is_not_a_cycle(self) -> None:
        assert count_parent_cycles([("x", "y"), ("y", "main")]) == 0

    def test_twins_pointing_at_each_other(self) -> None:
        assert count_parent_cycles([("a", "b"), ("b", "a")]) == 2

    def test_a_longer_loop_counts_every_member(self) -> None:
        assert count_parent_cycles([("a", "b"), ("b", "c"), ("c", "a")]) == 3

    def test_a_branch_hanging_off_a_loop_is_not_in_it(self) -> None:
        """Its chain never returns to itself; it merely leads somewhere that loops. Counting
        it would make one twin pair look like a repository-wide failure."""
        assert count_parent_cycles([("a", "b"), ("b", "a"), ("x", "a")]) == 2

    def test_a_self_parent_is_a_loop_of_one(self) -> None:
        assert count_parent_cycles([("a", "a")]) == 1

    def test_no_edges_at_all(self) -> None:
        assert count_parent_cycles([]) == 0


class TestTheSweepStillRefuses:
    async def test_an_empty_report_against_a_known_repository(self) -> None:
        """Unchanged by the rewrite, and re-asserted here because the refusal now has to
        happen INSIDE the transaction, where an early return is easy to write as a raise."""
        store = _TxStore(existing=[_existing("main"), _existing("feat/x")])
        stats = await sync_branches(store, project_id=PID, repo_id=REPO, branches=[])

        assert "refusing to mark them all deleted" in stats.refused
        assert _rows_of(store, "branches:upsert") == []
        assert "branches:mark-deleted" not in _sentinels(store)
        assert store.rolled_back == 0, "a refusal is an answer, not a failure"

    async def test_a_branch_that_vanished_is_marked(self) -> None:
        store = _TxStore(existing=[_existing("main"), _existing("gone")])
        store.marked = 1

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
        )

        assert stats.vanished == ["gone"]
        assert stats.marked_deleted == 1

    async def test_a_branch_never_observed_is_not_a_candidate_for_gone(self) -> None:
        """It lives where the sweep cannot read — a task's VM stand, a developer's machine —
        so its absence here is a fact about the clone, not about the branch."""
        store = _TxStore(existing=[
            _existing("main"), _existing("task/1", observed="false"),
        ])

        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
        )

        assert stats.vanished == []


class TestMerges:
    async def test_merges_travel_as_one_statement(self) -> None:
        store = _TxStore()
        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a"), BranchSpec(name="f", tip_sha="b")],
            merges=[
                MergeSpec(source="f", target="main", merge_commit_sha="m1"),
                MergeSpec(source="g", target="main", merge_commit_sha="m2"),
            ],
        )

        rows = _rows_of(store, "branches:record-merges")
        assert len(rows) == 2
        assert rows[0]["source"] == branch_fqn(PID, REPO, "f")
        assert rows[0]["props"]["merge_commit_sha"] == "m1"

    async def test_a_self_merge_is_dropped_rather_than_written(self) -> None:
        store = _TxStore()
        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
            merges=[MergeSpec(source="main", target="main")],
        )
        assert _rows_of(store, "branches:record-merges") == []


class TestDeletedStatusStillCounts:
    async def test_a_branch_reported_as_deleted_is_written(self) -> None:
        """The status is part of the comparison: a report that downgrades a branch must reach
        the graph even though every other field matches."""
        store = _TxStore(existing=[_existing("main", tip_sha="a")])
        await sync_branches(
            store, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a", status=BRANCH_STATUS_DELETED)],
        )
        assert len(_rows_of(store, "branches:upsert")) == 1
