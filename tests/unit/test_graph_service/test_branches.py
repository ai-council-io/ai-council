"""Branch dimension — the model's own rules (ADR-061, B1.1).

Reachability semantics live in ``tests/integration/test_branches_neo4j.py``:
a fake cannot prove a Cypher traversal, and the traversal is the part that is
easy to write backwards.
"""
from __future__ import annotations

import contextlib
import math
import re
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE
from graph_service.domain import branches
from graph_service.domain.branches import (
    BRANCH_LABEL,
    BRANCH_STATUS_DELETED,
    LINE_TIP_LABEL,
    MERGE_KIND_SQUASH,
    BranchSpec,
    MergeSpec,
    branch_fqn,
    list_project_branches,
    record_merge,
    set_branch_parent,
    sync_branches,
    upsert_branch,
    visible_branches_by_distance,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


async def visible_branch_fqns(store: object, **where: str) -> list[str]:
    """The visible set, as the traversal's rows name it."""
    return [row["fqn"] for row in await visible_branches_by_distance(store, **where)]  # type: ignore[arg-type]


class _Store:
    """Records what the domain asked the graph to do.

    Dispatches on the sentinel comment in each Cypher string — the reason those
    comments exist (same convention as ``domain/purge.py``). A double that
    returns one canned row set for every query is worse than useless here: the
    sweep runs several different queries in a row, and feeding the branch listing
    back as the delete-count answer produced a KeyError that looked like a
    production bug and was not.

    ``write_transaction`` yields the store itself, so a statement run inside a transaction
    lands in the same ``queries`` list as one run outside it — the tests below ask what was
    asked of the graph, and the transaction boundary has its own file
    (``test_the_branch_sweep_writes_once_and_atomically.py``).
    """

    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        parent_edges: list[dict[str, Any]] | None = None,
    ) -> None:
        self.nodes: list[tuple[str, str, dict[str, Any]]] = []
        self.edges: list[tuple[str, str, str, dict[str, Any] | None]] = []
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.indexed: list[str] = []
        self.transactions = 0
        self.parent_edges = parent_edges or []
        self._rows = rows or []
        self.marked = 0

    @contextlib.asynccontextmanager
    async def write_transaction(self, *labels: str) -> AsyncIterator[_Store]:
        self.transactions += 1
        self.indexed.extend(labels)
        yield self

    def rows_of(self, sentinel: str) -> list[dict[str, Any]]:
        """The ``$rows`` of the statement carrying *sentinel*, or an empty list."""
        for cypher, params in self.queries:
            if f"// {sentinel}" in cypher:
                return list(params.get("rows") or [])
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

    async def query(
        self, cypher: str, **params: Any,
    ) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if "branches:mark-deleted" in cypher:
            return [{"marked": self.marked, "as_merged": 0}]
        if "branches:parent-edges" in cypher:
            return self.parent_edges
        if "branches:upsert" in cypher:
            return [{"upserted": len(params.get("rows", []))}]
        if "branches:write-parents" in cypher or "branches:record-merges" in cypher:
            return [{"written": len(params.get("rows", []))}]
        return self._rows


class TestBranchFqn:
    def test_shape_matches_the_schema(self) -> None:
        assert branch_fqn(PID, REPO, "feat/x") == f"{PID}::branch/{REPO}/feat/x"

    def test_slashes_in_the_name_survive(self) -> None:
        """Git branch names routinely contain slashes; the FQN keeps them."""
        assert branch_fqn(PID, REPO, "release/2026/08").endswith("release/2026/08")

    @pytest.mark.parametrize("bad", ["", "feat::x"])
    def test_a_name_that_would_make_the_id_ambiguous_is_rejected(
        self, bad: str,
    ) -> None:
        """`::` separates the project from the rest of the FQN — a name carrying
        it would produce an identifier nothing can parse back."""
        with pytest.raises(ValueError, match="invalid branch name"):
            branch_fqn(PID, REPO, bad)

    @pytest.mark.parametrize(("pid", "repo"), [("", REPO), (PID, "")])
    def test_project_and_repo_are_both_required(self, pid: str, repo: str) -> None:
        """A branch with no repository is not addressable: same-named branches in
        different repositories of a multi-repo project are normal (ADR-046)."""
        with pytest.raises(ValueError, match="requires both"):
            branch_fqn(pid, repo, "main")


@pytest.mark.asyncio
class TestUpsertBranch:
    async def test_it_writes_through_the_indexing_path(self) -> None:
        """`:Branch(fqn)` must be indexed on its very first node (ADR-060 §1), and writing the
        label through a path that does not ensure the index regresses it into a full scan —
        the exact class of incident that rule exists to prevent.

        The guarantee moved when the sweep became one transaction: index creation is DDL and
        Neo4j refuses to mix it with data in one transaction, so the transaction opener ensures
        it before the block. So the assertion is that the write happens inside a transaction
        that NAMED the label, not that no raw MERGE exists."""
        store = _Store()
        await upsert_branch(
            store, project_id=PID, repo_id=REPO, name="stable", tip_sha="abc",
        )
        # The same statement keeps the line's journal of observations (ADR-233 BR-D2).
        assert store.indexed == [BRANCH_LABEL, LINE_TIP_LABEL]
        rows = store.rows_of("branches:upsert")
        assert len(rows) == 1
        assert rows[0]["fqn"] == branch_fqn(PID, REPO, "stable")
        assert rows[0]["props"]["project_id"] == PID
        assert rows[0]["tip_sha"] == "abc"

    async def test_parent_inferred_is_carried_as_a_string(self) -> None:
        """Node properties are map<string,string> on the wire. `is_repository`
        (ADR-046) shipped a live bug by comparing a boolean against the string
        that actually arrived; this one is a string from the start."""
        store = _Store()
        await upsert_branch(
            store, project_id=PID, repo_id=REPO, name="feat/x", parent_inferred=True,
        )
        assert store.rows_of("branches:upsert")[0]["props"]["parent_inferred"] == "true"

        store = _Store()
        await upsert_branch(store, project_id=PID, repo_id=REPO, name="feat/y")
        assert store.rows_of("branches:upsert")[0]["props"]["parent_inferred"] == "false"

    async def test_a_tip_it_could_not_read_travels_outside_the_property_map(self) -> None:
        """Everything in ``props`` lands unconditionally; the tip is guarded by a CASE so an
        empty one cannot erase what an earlier sweep read. A guarded field left inside ``props``
        would be written twice and the guard would lose."""
        store = _Store()
        await upsert_branch(store, project_id=PID, repo_id=REPO, name="feat/x")
        row = store.rows_of("branches:upsert")[0]
        assert row["tip_sha"] == ""
        assert "tip_sha" not in row["props"]
        assert "observed" not in row["props"]


@pytest.mark.asyncio
class TestEdges:
    async def test_branched_from_points_child_to_parent(self) -> None:
        store = _Store()
        await set_branch_parent(
            store, project_id=PID, repo_id=REPO, child="feat/x", parent="stable",
        )
        assert store.rows_of("branches:write-parents") == [{
            "child": branch_fqn(PID, REPO, "feat/x"),
            "parent": branch_fqn(PID, REPO, "stable"),
        }]
        assert "MERGE (c)-[r:BRANCHED_FROM]->(p)" in branches.WRITE_PARENTS

    async def test_merged_into_points_source_to_target(self) -> None:
        """Opposite flow to BRANCHED_FROM, same arrow shape — the whole reason
        the module docstring leads with it."""
        store = _Store()
        await record_merge(
            store,
            project_id=PID,
            repo_id=REPO,
            source="feat/x",
            target="stable",
            merge_commit_sha="deadbeef",
            kind=MERGE_KIND_SQUASH,
        )
        assert store.rows_of("branches:record-merges") == [{
            "source": branch_fqn(PID, REPO, "feat/x"),
            "target": branch_fqn(PID, REPO, "stable"),
            "props": {"merge_commit_sha": "deadbeef", "kind": "squash"},
        }]
        assert "MERGE (s)-[r:MERGED_INTO]->(t)" in branches.RECORD_MERGES

    async def test_a_branch_cannot_be_its_own_parent(self) -> None:
        store = _Store()
        with pytest.raises(ValueError, match="its own parent"):
            await set_branch_parent(
                store, project_id=PID, repo_id=REPO, child="main", parent="main",
            )
        assert store.queries == []

    async def test_a_branch_cannot_be_merged_into_itself(self) -> None:
        store = _Store()
        with pytest.raises(ValueError, match="merged into itself"):
            await record_merge(
                store, project_id=PID, repo_id=REPO, source="main", target="main",
            )
        assert store.queries == []


@pytest.mark.asyncio
class TestVisibleBranches:
    async def test_it_asks_scoped_to_one_project_and_repo(self) -> None:
        """Every Cypher query must filter by project_id (multi-project isolation);
        a branch name is only unique within one repository."""
        store = _Store(rows=[{"fqn": "a"}, {"fqn": "b"}])
        got = await visible_branch_fqns(
            store, project_id=PID, repo_id=REPO, name="feat/x",
        )
        assert got == ["a", "b"]
        cypher, params = store.queries[0]
        assert params["project_id"] == PID
        assert params["repo_id"] == REPO
        assert params["deleted"] == BRANCH_STATUS_DELETED
        assert "project_id: $project_id" in cypher

    async def test_the_traversal_directions_are_not_symmetrical(self) -> None:
        """Guards the one thing a fake CAN prove about the query: that the two
        edges are traversed in opposite directions. Written symmetrically, the
        parent would see its children and the whole point would be lost."""
        store = _Store()
        await visible_branch_fqns(store, project_id=PID, repo_id=REPO, name="x")
        cypher = store.queries[0][0]
        # Asserted on the DIRECTION, not on variable names: the query has been
        # rewritten once already (to carry ancestor distance) and a name-shaped
        # assertion broke while the property it guards was untouched.
        assert "(me)-[:BRANCHED_FROM*0..]->(anc:Branch)" in cypher, (
            "BRANCHED_FROM must be traversed OUTGOING from the reader"
        )
        assert "(src:Branch)-[:MERGED_INTO*1..]->(" in cypher, (
            "MERGED_INTO must be traversed INCOMING — written the other way "
            "round, a parent would see its children before any merge"
        )


@pytest.mark.asyncio
class TestSyncBranches:
    """The sweep is authoritative for one repository — and that is exactly why it
    has to refuse an empty report."""

    @staticmethod
    def _store(known: list[dict[str, Any]]) -> _Store:
        store = _Store()
        store._rows = known  # noqa: SLF001 — test double
        return store

    async def test_it_upserts_what_git_reported(self) -> None:
        store = self._store([])
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[
                BranchSpec(name="stable", tip_sha="a"),
                BranchSpec(name="feat/x", tip_sha="b", parent="stable"),
            ],
        )
        assert stats.branches_upserted == 2
        assert stats.edges_written == 1
        assert not stats.refused
        assert {row["fqn"] for row in store.rows_of("branches:upsert")} == {
            branch_fqn(PID, REPO, "stable"), branch_fqn(PID, REPO, "feat/x"),
        }

    async def test_parents_are_written_after_every_node_exists(self) -> None:
        """The edge writer MATCHes both ends. Interleaving upserts and edges would
        silently drop an edge whose parent had not been created yet — a branch
        that then sees nothing above it."""
        store = self._store([])
        await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            # Child listed FIRST, parent second.
            branches=[
                BranchSpec(name="feat/x", parent="stable"),
                BranchSpec(name="stable"),
            ],
        )
        order = [
            line.strip()
            for cypher, _ in store.queries
            for line in cypher.splitlines()
            if line.strip().startswith("// branches:")
        ]
        assert order.index("// branches:upsert") < order.index("// branches:write-parents"), (
            "both nodes must exist before any edge"
        )
        assert len(store.rows_of("branches:upsert")) == 2
        assert len(store.rows_of("branches:write-parents")) == 1

    async def test_an_empty_report_over_a_populated_graph_is_refused(self) -> None:
        """The whole point. An unreadable clone, a git that would not run, a bug in
        the walk — all of them produce an empty list, and acting on it would
        archive the knowledge of every branch the repository has. Same invariant
        purge_orphaned_nodes enforces for paths (ADR-046)."""
        store = self._store([{"name": "stable", "status": "active"}])
        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO, branches=[],
        )
        assert "refusing" in stats.refused
        assert stats.branches_upserted == 0
        assert stats.marked_deleted == 0
        assert store.rows_of("branches:upsert") == []

    async def test_an_empty_report_over_an_empty_graph_is_fine(self) -> None:
        """A repository with no commits yet is a real state, not a failure."""
        store = self._store([])
        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO, branches=[],
        )
        assert stats.refused == ""

    async def test_a_vanished_branch_is_marked_deleted(self) -> None:
        store = self._store([
            {"name": "stable", "status": "active"},
            {"name": "feat/gone", "status": "active"},
        ])
        store.marked = 1
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="stable")],
        )
        assert stats.marked_deleted == 1
        marking = [q for q in store.queries if "branches:mark-deleted" in q[0]]
        assert marking, "a branch the sweep did not report must be marked deleted"
        assert marking[0][1]["names"] == ["feat/gone"]
        assert marking[0][1]["merged"] == "merged"

    async def test_a_branch_the_sweep_could_not_see_is_not_deleted(self) -> None:
        """A branch that lives only on someone's machine is not a vanished one.

        ``register_task_branch`` puts a branch into the graph the moment a task
        creates it — inside the VM stand, absent from Council's clone until
        somebody pushes, which may be days or never. The same is true of a
        developer's local branch: pushing early is not always possible and a
        hypothesis branch may never be pushed at all.

        The sweep reads Council's clone. A branch it cannot see is outside what
        it is entitled to speak about, and marking it deleted is not a cosmetic
        error: coming back from ``deleted`` counts as a NEW incarnation (D7), the
        visibility predicate requires the anchor's incarnation to match, and so
        every entry written on that branch becomes invisible for good the moment
        the branch is finally pushed.
        """
        store = self._store([
            {"name": "stable", "status": "active"},
            {"name": "feat/local", "status": "active", "observed": "false"},
        ])
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="stable")],
        )

        assert stats.marked_deleted == 0
        assert [q for q in store.queries if "branches:mark-deleted" in q[0]] == []

    async def test_a_branch_seen_before_and_gone_now_is_still_deleted(
        self,
    ) -> None:
        """The other half. Once the sweep HAS seen a branch, its absence is
        evidence — that is the ordinary end of a feature branch, and the rule
        above must not turn the pruning off wholesale."""
        store = self._store([
            {"name": "stable", "status": "active"},
            {"name": "feat/gone", "status": "active", "observed": "true"},
        ])
        store.marked = 1
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="stable")],
        )

        assert stats.marked_deleted == 1
        marking = [q for q in store.queries if "branches:mark-deleted" in q[0]]
        assert marking[0][1]["names"] == ["feat/gone"]

    async def test_a_branch_recorded_before_this_flag_existed_still_prunes(
        self,
    ) -> None:
        """Every branch already in a deployed graph has no ``observed`` property.
        Treating a missing value as "never seen" would freeze pruning on every
        existing project — so absent means seen, and only an explicit ``false``
        protects."""
        store = self._store([
            {"name": "stable", "status": "active"},
            {"name": "feat/old", "status": "active"},
        ])
        store.marked = 1
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="stable")],
        )

        assert stats.marked_deleted == 1

    async def test_the_sweep_reporting_it_makes_it_observed(self) -> None:
        """The flag must clear itself, or a branch registered before its first
        push stays exempt from pruning for the rest of its life."""
        store = self._store([])
        await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="feat/pushed", tip_sha="abc")],
        )

        written = store.rows_of("branches:upsert")
        assert written, "the sweep must upsert the branch it reported"
        assert written[0]["observed"] == "true"

    async def test_an_additive_caller_marks_the_branch_unobserved(self) -> None:
        """The registration side of the same rule: a caller that speaks for one
        branch has not seen it in any repository, and says so."""
        store = self._store([])
        await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="feat/task", parent="stable")],
            additive=True,
        )

        assert store.rows_of("branches:upsert")[0]["observed"] == "false"

    async def test_merges_are_recorded_as_edges(self) -> None:
        store = self._store([])
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="stable"), BranchSpec(name="feat/x")],
            merges=[MergeSpec(source="feat/x", target="stable", kind="squash")],
        )
        assert stats.edges_written == 1
        assert len(store.rows_of("branches:record-merges")) == 1

    async def test_a_self_merge_is_ignored_rather_than_raising(self) -> None:
        """A sweep processes whatever the forge reported; one nonsensical row must
        not abort the other twenty."""
        store = self._store([])
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="stable")],
            merges=[MergeSpec(source="stable", target="stable")],
        )
        assert stats.edges_written == 0


@pytest.mark.asyncio
class TestAdditiveMode:
    """A caller who knows about ONE branch must not be read as making a statement
    about the repository's whole branch set (ADR-061 B1.5.a)."""

    async def test_it_never_marks_anything_deleted(self) -> None:
        store = _Store()
        store._rows = [{"name": "stable", "status": "active"}]  # noqa: SLF001
        stats = await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="feat/x", parent="stable")],
            additive=True,
        )
        assert stats.marked_deleted == 0
        assert not any("mark-deleted" in q[0] for q in store.queries)

    async def test_it_does_not_even_ask_what_exists(self) -> None:
        """The listing exists only to compute what vanished. An additive caller
        never claims to know that, so the query is pure cost.

        Scoped to THAT listing: the per-branch incarnation bump is a different
        question (was this name revived?) and is asked in both modes."""
        store = _Store()
        await sync_branches(
            store,
            project_id=PID,
            repo_id=REPO,
            branches=[BranchSpec(name="feat/x")],
            additive=True,
        )
        listings = [q for q, _p in store.queries if "branches:list" in q]
        assert listings == []

    async def test_an_empty_additive_report_is_not_refused(self) -> None:
        """The refusal guards against mistaking "I could not read" for "there is
        nothing". Additive callers make no such claim, so there is nothing to
        guard."""
        store = _Store()
        store._rows = [{"name": "stable", "status": "active"}]  # noqa: SLF001
        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO, branches=[], additive=True,
        )
        assert stats.refused == ""

    async def test_the_sweep_keeps_its_authority_by_default(self) -> None:
        """proto3 gives a new bool field False, so the DEFAULT had to be the
        authoritative one — otherwise adding this flag would have silently
        stripped the existing sweep of its power to retire branches."""
        store = _Store()
        store._rows = [{"name": "stable", "status": "active"}]  # noqa: SLF001
        stats = await sync_branches(
            store, project_id=PID, repo_id=REPO, branches=[],
        )
        assert "refusing" in stats.refused


@pytest.mark.asyncio
class TestListProjectBranches:
    """A read for humans, not for visibility (ADR-061 B1.6.a)."""

    async def test_it_shows_deleted_branches_too(self) -> None:
        """The visibility query hides them; this screen must not. Someone here is
        checking Council's picture against the repository, and a filtered answer
        cannot be checked."""
        store = _Store(rows=[
            {
                "repo_id": REPO, "name": "feat/dead", "tip_sha": "a",
                "status": "deleted", "parent_inferred": "true", "parent": "stable",
            },
        ])
        got = await list_project_branches(store, PID)
        assert [b["status"] for b in got] == ["deleted"]
        assert "$deleted" not in store.queries[0][0], (
            "the human-facing listing must not reuse the visibility filter"
        )

    async def test_parent_inferred_becomes_a_real_boolean(self) -> None:
        """Stored as a string because node properties are map<string,string>.
        The API surface hands the UI a boolean so it does not re-learn that."""
        store = _Store(rows=[
            {
                "repo_id": REPO, "name": "a", "tip_sha": "", "status": "active",
                "parent_inferred": "true", "parent": "stable",
            },
            {
                "repo_id": REPO, "name": "b", "tip_sha": "", "status": "active",
                "parent_inferred": "false", "parent": "stable",
            },
        ])
        got = await list_project_branches(store, PID)
        assert [b["parent_inferred"] for b in got] == [True, False]

    async def test_a_branch_without_a_parent_reports_an_empty_one(self) -> None:
        """The default branch has none, and `null` from an OPTIONAL MATCH must not
        reach the UI as the string "None"."""
        store = _Store(rows=[
            {
                "repo_id": REPO, "name": "stable", "tip_sha": "a",
                "status": "active", "parent_inferred": "false", "parent": None,
            },
        ])
        got = await list_project_branches(store, PID)
        assert got[0]["parent"] == ""

    async def test_it_is_scoped_to_one_project(self) -> None:
        store = _Store(rows=[])
        await list_project_branches(store, PID)
        assert store.queries[0][1]["project_id"] == PID
        assert "project_id: $project_id" in store.queries[0][0]


@pytest.mark.asyncio
class TestTheSweepTriggersTheAnchorMigration:
    """The sweep is the moment the graph first learns a project's default branch,
    and an entry cannot be anchored before that. Wiring the migration anywhere
    else means either running it before the data exists (a startup pass) or
    trusting every caller to remember (a separate RPC)."""

    def _servicer(self) -> Any:
        from graph_service.audit import NullAuditEmitter
        from graph_service.servicer import GraphServiceImpl

        return GraphServiceImpl(
            repository=_Store(rows=[]),  # type: ignore[arg-type]
            audit=NullAuditEmitter(),
        )

    async def _sync(self, *, additive: bool, refused: str = "") -> list[str]:
        from unittest.mock import AsyncMock

        from ai_council_proto.ai_council.graph.v1 import (
            BranchSpec as ProtoBranchSpec,
        )
        from ai_council_proto.ai_council.graph.v1 import (
            SyncBranchesRequest,
        )

        migrated: list[str] = []
        self.completed: list[tuple[str, str]] = []

        async def fake_migrate(_repo: Any, project_id: str) -> Any:
            migrated.append(project_id)
            return type("R", (), {"entries_anchored": 0, "left_unanchored": []})()

        async def fake_complete(
            _repo: Any, *, project_id: str, repo_id: str,
        ) -> int:
            self.completed.append((project_id, repo_id))
            return 0

        servicer = self._servicer()
        with patch(
            "graph_service.branch_sync_rpcs.branches.sync_branches",
            # The REAL ``SyncStats``. Its ``vanished`` is a list of NAMES, not a count: the
            # overlay teardown needs the name of each branch that is gone (ADR-061 §12), and
            # a hand-written twin of the stats is one more place to remember when the sweep
            # starts reporting something new.
            AsyncMock(return_value=branches.SyncStats(
                branches_upserted=1, refused=refused,
            )),
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.migrate_unanchored_to_default",
            fake_migrate,
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.complete_anchors_for_repo",
            fake_complete,
        ):
            await servicer.sync_branches(
                SyncBranchesRequest(
                    project_id=PID,
                    repo_id=REPO,
                    branches=[ProtoBranchSpec(name="main")],
                    additive=additive,
                ),
            )
        return migrated

    async def test_an_authoritative_sweep_migrates(self) -> None:
        assert await self._sync(additive=False) == [PID]

    async def test_an_additive_write_does_not(self) -> None:
        """A task registering the branch it just created speaks for one branch and
        says nothing about the project's shape."""
        assert await self._sync(additive=True) == []

    async def test_a_refused_sweep_does_not(self) -> None:
        """The graph refused to act on an unreadable report. Migrating on top of
        that would anchor entries against a picture the sweep just rejected."""
        assert await self._sync(additive=False, refused="empty report") == []

    async def test_a_sweep_completes_deferred_anchors(self) -> None:
        """ADR-061 §2: the entry was written while the work was uncommitted, and
        the sweep is how Council learns the branch now has a commit."""
        await self._sync(additive=False)
        assert self.completed == [(PID, REPO)]

    async def test_an_additive_write_completes_them_too(self) -> None:
        """Registering a task's branch WITH a tip is exactly the moment a waiting
        entry becomes anchorable — even though the same call must not be read as
        a statement about the project's whole branch set."""
        await self._sync(additive=True)
        assert self.completed == [(PID, REPO)]

    async def test_a_refused_sweep_completes_nothing(self) -> None:
        await self._sync(additive=False, refused="empty report")
        assert self.completed == []


@pytest.mark.asyncio
class TestTheSweepReportsWhatToRecompute:
    """The sweep is what MOVED the branches, so it is the first moment "which
    overlays are behind" is a true answer (B4.4.d). Asking separately would race
    the next sweep."""

    async def _sync(
        self,
        *,
        refused: str = "",
        stale: list[dict[str, str]] | None = None,
        deferred: int = 0,
        dormant: int = 0,
        inactive: int = 0,
        additive: bool = False,
        listing: Any = None,
        stamp: Any = None,
    ):
        from unittest.mock import AsyncMock

        from ai_council_proto.ai_council.graph.v1 import (
            BranchSpec as ProtoBranchSpec,
        )
        from ai_council_proto.ai_council.graph.v1 import SyncBranchesRequest
        from graph_service.audit import NullAuditEmitter
        from graph_service.servicer import GraphServiceImpl

        servicer = GraphServiceImpl(
            repository=_Store(rows=[]),  # type: ignore[arg-type]
            audit=NullAuditEmitter(),
        )
        with patch(
            "graph_service.branch_sync_rpcs.branches.sync_branches",
            # The REAL ``SyncStats``, not a hand-built twin of it. A twin has to be
            # remembered whenever the sweep starts reporting something new, and the field
            # it forgets surfaces as an AttributeError in the servicer — which reads like a
            # production defect and is not.
            AsyncMock(return_value=branches.SyncStats(
                branches_upserted=1, refused=refused,
            )),
        ), patch(
            "graph_service.branch_sync_rpcs.branches.stale_overlays",
            listing or AsyncMock(return_value=branches.StaleOverlayReport(
                entries=stale or [], deferred=deferred, dormant=dormant, inactive=inactive,
            )),
        ), patch(
            "graph_service.branch_sync_rpcs.branches.mark_overlays_ordered",
            stamp or AsyncMock(),
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.migrate_unanchored_to_default",
            AsyncMock(return_value=type("R", (), {
                "entries_anchored": 0, "left_unanchored": [],
            })()),
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.complete_anchors_for_repo",
            AsyncMock(return_value=0),
        ):
            return await servicer.sync_branches(
                SyncBranchesRequest(
                    project_id=PID, repo_id=REPO,
                    branches=[ProtoBranchSpec(name="main")],
                    additive=additive,
                ),
            )

    async def test_a_lagging_overlay_is_named_in_the_response(self) -> None:
        resp = await self._sync(
            stale=[{"repo_id": REPO, "name": "feat/x", "computed_from": "c1",
                    "tip": "c2", "base_computed_from": "b1", "base_tip": "b2",
                    "base_branch": "main", "reason": "both_moved"}],
        )
        # The watermark travels with the name: it decides whether the recompute
        # is a diff or a full pass. BOTH watermarks, since AF-66 — an overlay is
        # a difference between two commits and either of them can move.
        assert [
            (o.repo_id, o.branch, o.computed_from, o.base_computed_from, o.reason)
            for o in resp.stale_overlays
        ] == [(REPO, "feat/x", "c1", "b1", "both_moved")]

    async def test_what_the_bounds_held_back_is_counted_into_the_answer(self) -> None:
        """A work list of one with eighty-nine unmentioned reads as "one branch lags".

        The counters are the difference between a bounded refresh and a silent cap, so they
        travel out of the RPC rather than staying in graph-service's log.
        """
        resp = await self._sync(
            stale=[{"repo_id": REPO, "name": "feat/x", "computed_from": "c1", "tip": "c2",
                    "base_computed_from": "b1", "base_tip": "b1", "base_branch": "main",
                    "reason": "branch_moved"}],
            deferred=14,
            dormant=75,
            inactive=5,
        )
        assert (resp.overlays_deferred, resp.overlays_dormant, resp.overlays_inactive) == (
            14, 75, 5,
        )

    async def test_the_sweep_stamps_exactly_the_overlays_it_ordered(self) -> None:
        """The stamp is what moves a failed rebuild behind untried work on the next pass."""
        from unittest.mock import AsyncMock

        entry = {"repo_id": REPO, "name": "feat/x", "computed_from": "c1", "tip": "c2",
                 "base_computed_from": "b1", "base_tip": "b1", "base_branch": "main",
                 "reason": "branch_moved"}
        stamp = AsyncMock()
        await self._sync(stale=[entry], stamp=stamp)
        stamp.assert_awaited_once()
        call = stamp.await_args
        assert call is not None
        assert call.args[1:] == (PID, [entry])

    async def test_an_additive_write_orders_nothing_and_stamps_nothing(self) -> None:
        """Registering one task's branch is not a sweep. Listing here would stamp every stale
        overlay as tried for a caller that never reads the list, sending real work to the back
        of the queue."""
        from unittest.mock import AsyncMock

        listing, stamp = AsyncMock(), AsyncMock()
        resp = await self._sync(additive=True, listing=listing, stamp=stamp)
        listing.assert_not_awaited()
        stamp.assert_not_awaited()
        assert list(resp.stale_overlays) == []

    async def test_a_stamp_that_fails_does_not_cost_the_sweep_its_answer(self) -> None:
        from unittest.mock import AsyncMock

        entry = {"repo_id": REPO, "name": "feat/x", "computed_from": "c1", "tip": "c2",
                 "base_computed_from": "b1", "base_tip": "b1", "base_branch": "main",
                 "reason": "branch_moved"}
        resp = await self._sync(
            stale=[entry], stamp=AsyncMock(side_effect=RuntimeError("neo4j went away")),
        )
        assert [o.branch for o in resp.stale_overlays] == ["feat/x"]

    async def test_a_refused_sweep_orders_no_recompute(self) -> None:
        """It changed nothing, so nothing became stale because of it. Reporting
        stale branches here would send a recompute off the back of a picture the
        graph just rejected."""
        resp = await self._sync(refused="empty report")
        assert list(resp.stale_overlays) == []


def _return_aliases(cypher: str) -> set[str]:
    """Every column name a query hands back, read off its RETURN clause.

    `_OverlayStore._view` hand-writes the shape the real Cypher returns, and its
    docstring claims the rows come from the real queries. That claim is what a
    reader trusts; the code is a copy, and on 2026-09-02 it drifted — a column
    added to the query left the fake answering "" for it, so eight tests failed
    with a verdict that was correct about the fixture and wrong about the
    subject. Derived, so the next column cannot do it again.
    """
    tail = cypher.rsplit("RETURN ", 1)[-1]
    names: set[str] = set()
    for part in tail.split(","):
        chunk = part.strip().split(" AS ")
        if len(chunk) == 2:
            names.add(chunk[1].strip().rstrip(";").split()[0])
    return names


@pytest.mark.parametrize(
    "query_name", ["GET_OVERLAY_SHA", "STALE_OVERLAYS", "READ_OVERLAY_ORDER_SUBJECT"],
)
def test_the_fake_store_answers_every_column_the_query_returns(query_name: str) -> None:
    """The control comes with it: the reading must find a non-trivial set, or an
    empty projection would make the comparison vacuous.

    Both reads the fake answers are compared. Only the single-branch one used to be, so the
    listing could grow a column the fake never returned and every queue test would run on
    rows Neo4j does not hand back.
    """
    declared = _return_aliases(getattr(branches, query_name))
    assert len(declared) >= 5, (
        f"only {len(declared)} aliases parsed off {query_name} — the reading is "
        f"broken and this comparison proves nothing"
    )
    answered = set(_OverlayStore([])._view({"repo_id": "r", "name": "n"}))
    missing = declared - answered
    assert not missing, (
        f"the fake omits columns {query_name} returns: {sorted(missing)} — a test "
        f"built on it asserts about rows Neo4j never hands back"
    )


class _OverlayStore:
    """A branch table, answered through the real queries rather than canned rows.

    The rows come from what the WRITE path stores (``upsert_branch``,
    ``set_overlay_watermark``), so a test cannot assert freshness against a shape the domain
    never writes — which is how the base axis went missing in the first place: every fixture
    described a branch, and no fixture described the base it was measured against.
    """

    def __init__(self, branches: list[dict[str, str]]) -> None:
        self.branches = branches
        self.queries: list[tuple[str, dict[str, Any]]] = []

    def _base_of(self, row: dict[str, str]) -> dict[str, str] | None:
        for other in self.branches:
            if other["repo_id"] == row["repo_id"] and other.get("is_base") == "true":
                return other
        return None

    def _view(self, row: dict[str, str]) -> dict[str, Any]:
        base = self._base_of(row) or {}
        return {
            "repo_id": row["repo_id"],
            "name": row["name"],
            "overlay_sha": row.get("overlay_sha", ""),
            "tip_sha": row.get("tip_sha", ""),
            "overlay_base_sha": row.get("overlay_base_sha", ""),
            "overlay_base_branch": row.get("overlay_base_branch", ""),
            "overlay_recipe": row.get("overlay_recipe", ""),
            "overlay_computed_at": row.get("overlay_computed_at", ""),
            "is_base": row.get("is_base", "false"),
            "tip_committed_at": row.get("tip_committed_at", ""),
            "demanded_at": row.get("overlay_demanded_at", ""),
            "attempted_at": row.get("overlay_attempted_at", ""),
            "status": row.get("status", "active"),
            "observed": row.get("observed", "true"),
            "merge_request": row.get("merge_request", ""),
            "tip_first_recorded": row.get("tip_first_recorded", ""),
            "reader_seen_at": row.get("reader_seen_at", ""),
            "live_base_branch": base.get("name", ""),
            "live_base_tip": base.get("tip_sha", ""),
        }

    def _apply_sets(self, cypher: str, repo_id: str, name: str, params: dict[str, Any]) -> None:
        """Apply the query's OWN ``SET b.<prop> = $param | null`` list to the matching row.

        Parsed off the Cypher rather than restated here, so a property the write path stops
        setting (or starts setting) changes what this store holds — the same reason `_view`
        is compared against the RETURN projection.
        """
        assignments = re.findall(r"\bb\.(\w+)\s*=\s*(\$\w+|null)", cypher)
        assert assignments, "no SET assignment parsed off the write query — the fake would do nothing"
        for row in self.branches:
            if row["repo_id"] != repo_id or row["name"] != name:
                continue
            for prop, value in assignments:
                if value == "null":
                    row.pop(prop, None)
                else:
                    row[prop] = params[value.removeprefix("$")]

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append((cypher, params))
        if "branches:set-overlay-sha" in cypher:
            self._apply_sets(cypher, params["repo_id"], params["name"], params)
            return [{"sha": params["sha"]}]
        if "branches:mark-overlays-ordered" in cypher:
            for ordered in params["rows"]:
                self._apply_sets(cypher, ordered["repo_id"], ordered["name"], params)
            return []
        if "branches:stale-overlays" in cypher:
            wanted = params.get("repo_id") or ""
            return [
                self._view(row) for row in self.branches
                if row.get("status", "active") != BRANCH_STATUS_DELETED
                and row.get("tip_sha")
                and row.get("is_base") != "true"
                and (not wanted or row["repo_id"] == wanted)
            ]
        if "branches:get-overlay-sha" in cypher or "branches:overlay-order-subject" in cypher:
            return [
                self._view(row) for row in self.branches
                if row["name"] == params["name"] and row["repo_id"] == params["repo_id"]
            ]
        if "branches:mark-overlay-demanded" in cypher:
            matched = [
                row for row in self.branches
                if row["name"] == params["name"] and row["repo_id"] == params["repo_id"]
            ]
            self._apply_sets(cypher, params["repo_id"], params["name"], params)
            return [{"name": params["name"]}] if matched else []
        return []

    async def upsert_node(self, *_a: Any, **_kw: Any) -> None:
        return None

    async def create_edge(self, *_a: Any, **_kw: Any) -> None:
        return None


def _branch(name: str, **over: str) -> dict[str, str]:
    row = {
        "repo_id": REPO, "name": name, "tip_sha": "head1", "status": "active",
        "overlay_sha": "head1", "overlay_base_sha": "base1",
        "overlay_base_branch": "main", "tip_committed_at": "2026-08-18T10:00:00Z",
        # Stamped, because the producer stamps it: a computed overlay carries the
        # recipe it was built under, and a fixture that omits it stands in for a
        # row Neo4j never returns. Derived from the shared constant rather than
        # written out, so a bump cannot leave these rows describing an overlay
        # that would now be rebuilt.
        "overlay_recipe": OVERLAY_RECIPE,
        # Stamped too, by the branch writer (KR-19): the tip the line was born at. These are lines
        # somebody works on, so they moved off it — a line still at it is a snapshot nobody works on.
        "tip_first_recorded": "cut",
    }
    row.update(over)
    return row


BASE_ROW = {
    "repo_id": REPO, "name": "main", "tip_sha": "base1", "status": "active",
    "is_base": "true", "tip_committed_at": "2026-08-18T09:00:00Z",
}


class TestAnOverlayHasTwoEndsAndBothMove:
    """AF-66: an overlay is a difference between two commits, not a stamp on one.

    Staleness compared the branch only, so a branch that never moved kept an overlay measured
    against a base from weeks ago — and every answer about that branch was a difference from a
    repository state that no longer existed, with nothing saying so.
    """

    async def _staleness(self, rows: list[dict[str, str]], name: str = "feat/x") -> dict[str, str]:
        return await branches.overlay_staleness(
            _OverlayStore(rows),  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO, name=name,
        )

    async def test_a_moved_base_makes_the_overlay_stale(self) -> None:
        """The control case for this whole item: the branch did not move at all."""
        verdict = await self._staleness([
            {**BASE_ROW, "tip_sha": "base2"},          # the base moved
            _branch("feat/x"),                          # the branch did not
        ])
        assert (verdict["stale"], verdict["reason"]) == ("true", "base_moved")

    async def test_both_ends_standing_still_is_fresh(self) -> None:
        """The control: without it the test above passes on a function that returns
        "stale" unconditionally."""
        verdict = await self._staleness([BASE_ROW, _branch("feat/x")])
        assert (verdict["stale"], verdict["reason"]) == ("false", "")

    async def test_a_moved_branch_is_still_caught(self) -> None:
        verdict = await self._staleness([BASE_ROW, _branch("feat/x", tip_sha="head2")])
        assert verdict["reason"] == "branch_moved"

    async def test_both_moving_is_its_own_answer(self) -> None:
        """It decides the work: the rescan set is the union of the two moves."""
        verdict = await self._staleness([
            {**BASE_ROW, "tip_sha": "base2"},
            _branch("feat/x", tip_sha="head2"),
        ])
        assert verdict["reason"] == "both_moved"

    async def test_a_base_that_changed_identity_counts_as_moved(self) -> None:
        """A local project's base is whatever is checked out (ADR-061 B4.5).

        Both tips can stand still while the base becomes a DIFFERENT branch, and the overlay
        then describes a difference from something nobody is standing on.
        """
        verdict = await self._staleness([
            {**BASE_ROW, "name": "stable", "tip_sha": "base1"},
            _branch("feat/x", overlay_base_branch="main"),
        ])
        assert verdict["reason"] == "base_moved"

    async def test_a_base_we_cannot_name_is_not_evidence_that_it_moved(self) -> None:
        """Ignorance about the base must not order a recompute on every sweep forever."""
        verdict = await self._staleness([_branch("feat/x")])
        assert verdict["stale"] == "false"

    async def test_the_base_branch_itself_is_never_stale(self) -> None:
        """It IS the base graph. Reported stale, it puts a permanent no-op in every
        sweep's work list — which is exactly what it used to do."""
        verdict = await self._staleness([BASE_ROW], name="main")
        assert verdict["stale"] == "false"

    async def test_the_watermark_records_the_base_it_was_measured_against(self) -> None:
        """Read from the WRITE path: what is not stored cannot be compared later."""
        store = _OverlayStore([])
        await branches.set_overlay_watermark(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO, name="feat/x",
            sha="head2", base_sha="base2", base_branch="main",
        )
        _cypher, params = store.queries[-1]
        assert (params["sha"], params["base_sha"], params["base_branch"]) == (
            "head2", "base2", "main",
        )


class TestTheRefreshIsBoundedAndSaysWhatItHeldBack:
    """AF-63: automating the button is only safe with a bound, and only honest with a count.

    Measured before the bound existed: 1 947 branches in this install, 19 overlays. An
    unfiltered automatic refresh would have ordered ~1 900 full branch analyses on its first
    fire, most of them for a mirror nobody has opened in years.
    """

    async def _report(self, rows: list[dict[str, str]], **kw: Any):
        return await branches.stale_overlays(
            _OverlayStore(rows),  # type: ignore[arg-type]
            PID, now="2026-08-19T12:00:00Z", **kw,
        )

    def _rows(self, count: int, **over: str) -> list[dict[str, str]]:
        return [
            _branch(f"feat/{i}", tip_sha=f"head{i}", overlay_sha="stale", **over)
            for i in range(count)
        ]

    async def test_a_dormant_branch_is_counted_rather_than_worked_on(self) -> None:
        report = await self._report(
            [BASE_ROW, *self._rows(3, tip_committed_at="2025-01-01T00:00:00Z")],
            active_days=30,
        )
        assert ([e["name"] for e in report.entries], report.dormant) == ([], 3)

    async def test_a_recent_branch_is_work(self) -> None:
        """The control: without it the rule above is indistinguishable from
        "return nothing"."""
        report = await self._report([BASE_ROW, *self._rows(3)], active_days=30)
        assert len(report.entries) == 3
        assert report.dormant == 0

    async def test_an_unreadable_commit_date_is_never_treated_as_old(self) -> None:
        """Excluding a branch on the strength of a fact we do not have is how a
        silent cap starts."""
        report = await self._report(
            [BASE_ROW, *self._rows(2, tip_committed_at="")], active_days=30,
        )
        assert len(report.entries) == 2

    async def test_a_branch_somebody_asked_about_beats_the_window(self) -> None:
        """Recency is the proxy; a read that hit a stale overlay is the evidence."""
        asked = _branch(
            "feat/asked", tip_sha="headA", overlay_sha="stale",
            tip_committed_at="2024-01-01T00:00:00Z",
            overlay_demanded_at="2026-08-19T11:59:00Z",
        )
        report = await self._report([BASE_ROW, asked, *self._rows(2)], active_days=30)
        assert report.entries[0]["name"] == "feat/asked"

    async def test_the_budget_defers_the_rest_and_counts_them(self) -> None:
        report = await self._report([BASE_ROW, *self._rows(9)], active_days=30, budget=4)
        assert (len(report.entries), report.deferred) == (4, 5)

    async def test_no_budget_means_no_cap(self) -> None:
        """The control for the counter: a `deferred` that is never zero would hide
        a cap rather than report one."""
        report = await self._report([BASE_ROW, *self._rows(9)], active_days=30)
        assert (len(report.entries), report.deferred) == (9, 0)

    async def test_a_fresh_overlay_is_not_work_at_all(self) -> None:
        report = await self._report([BASE_ROW, _branch("feat/x")], active_days=30)
        assert (report.entries, report.deferred, report.dormant) == ([], 0, 0)

    async def test_one_repository_is_answered_for_at_a_time(self) -> None:
        """The sweep runs once PER REPOSITORY, so a project-wide answer is repeated once per
        repository and every branch is recomputed twice.

        Found live rather than by reading: a two-repository project ordered ten recomputes for
        five branches and reported 50 deferred where 25 was the truth.
        """
        other = "33333333-3333-3333-3333-333333333333"
        report = await self._report(
            [
                BASE_ROW,
                {**BASE_ROW, "repo_id": other, "tip_sha": "base9"},
                _branch("feat/mine", overlay_sha="stale"),
                {**_branch("feat/theirs", overlay_sha="stale"), "repo_id": other},
            ],
            repo_id=REPO,
            active_days=30,
        )
        assert [e["name"] for e in report.entries] == ["feat/mine"]

    async def test_no_repository_named_means_the_whole_project(self) -> None:
        """The control: a reader surveying a project asks about all of it."""
        other = "33333333-3333-3333-3333-333333333333"
        report = await self._report(
            [
                BASE_ROW,
                {**BASE_ROW, "repo_id": other, "tip_sha": "base9"},
                _branch("feat/mine", overlay_sha="stale"),
                {**_branch("feat/theirs", overlay_sha="stale"), "repo_id": other},
            ],
            active_days=30,
        )
        assert sorted(e["name"] for e in report.entries) == ["feat/mine", "feat/theirs"]

    async def test_the_reason_travels_with_every_entry(self) -> None:
        """It decides the work — a full pass, a branch diff or a base diff — so an
        entry without it forces the expensive answer on all three."""
        report = await self._report([
            {**BASE_ROW, "tip_sha": "base2"},
            _branch("feat/x"),
        ], active_days=30)
        assert [(e["name"], e["reason"], e["base_computed_from"]) for e in report.entries] == [
            ("feat/x", "base_moved", "base1"),
        ]


class TestTheQueueCannotBeHeldByWorkNobodyCanDo:
    """northwind, prod 2026-09-17: "0 of 5" overlays rebuilt on every pass, for days.

    The five freshest stale overlays belonged to MERGED branches whose refs had already left the
    clone. The planner skipped each of them (`head is None`) without a word, nothing about them
    changed, and the next pass ordered the same five again — every live branch behind them
    starved. Two rules, each pinned here: a line of work that ended is not work (counted, never
    ordered), and an overlay handed out and not rebuilt goes to the back of the queue.
    """

    #: Inside the activity window of `_branch`'s default commit date (2026-08-18). A later
    #: "now" makes every default row dormant, and every assertion below would pass or fail
    #: on the window rather than on the rule it names.
    _NOW = "2026-08-19T12:00:00Z"

    async def _report(self, rows: list[dict[str, str]], **kw: Any):
        return await branches.stale_overlays(
            _OverlayStore(rows),  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW, **kw,
        )

    async def test_a_merged_branch_is_counted_not_ordered(self) -> None:
        rows = [
            BASE_ROW,
            _branch("feat/merged-a", overlay_sha="stale", status="merged",
                    tip_committed_at="2026-09-17T11:00:00Z"),
            _branch("feat/merged-b", overlay_sha="stale", status="merged",
                    tip_committed_at="2026-09-17T11:00:00Z"),
            _branch("feat/live", overlay_sha="stale", tip_committed_at="2026-09-10T00:00:00Z"),
        ]
        report = await self._report(rows, budget=1)
        assert [e["name"] for e in report.entries] == ["feat/live"]
        assert (report.inactive, report.deferred) == (2, 0)

    async def test_a_branch_no_clone_has_shown_is_not_work(self) -> None:
        """An unpushed branch (`observed = 'false'`) has no tree to export — ordering it would
        hand the planner a guaranteed skip."""
        rows = [
            BASE_ROW,
            _branch("feat/unpushed", overlay_sha="", observed="false"),
            _branch("feat/pushed", overlay_sha="stale"),
        ]
        report = await self._report(rows)
        assert [e["name"] for e in report.entries] == ["feat/pushed"]
        assert report.inactive == 1

    async def test_a_branch_predating_the_observed_flag_is_still_work(self) -> None:
        """The control: absence of `observed` means observed, as everywhere else in the model."""
        row = _branch("feat/old", overlay_sha="stale")
        row.pop("observed", None)
        report = await self._report([BASE_ROW, row])
        assert [e["name"] for e in report.entries] == ["feat/old"]
        assert report.inactive == 0

    async def test_an_attempted_overlay_waits_behind_one_never_attempted(self) -> None:
        rows = [
            BASE_ROW,
            _branch("feat/tried", overlay_sha="stale", tip_committed_at="2026-09-17T11:00:00Z",
                    overlay_attempted_at="2026-09-17T10:00:00Z"),
            _branch("feat/untried", overlay_sha="stale", tip_committed_at="2026-09-01T00:00:00Z"),
        ]
        report = await self._report(rows, budget=1)
        assert [e["name"] for e in report.entries] == ["feat/untried"]
        assert report.deferred == 1

    async def test_the_freshest_branch_leads_when_nothing_was_attempted(self) -> None:
        """The control for the rule above: without an attempt the commit order still decides."""
        rows = [
            BASE_ROW,
            _branch("feat/fresh", overlay_sha="stale", tip_committed_at="2026-09-17T11:00:00Z"),
            _branch("feat/older", overlay_sha="stale", tip_committed_at="2026-09-01T00:00:00Z"),
        ]
        report = await self._report(rows, budget=1)
        assert [e["name"] for e in report.entries] == ["feat/fresh"]

    async def test_a_demand_after_the_attempt_brings_it_to_the_front(self) -> None:
        rows = [
            BASE_ROW,
            _branch("feat/tried", overlay_sha="stale",
                    overlay_attempted_at="2026-09-17T10:00:00Z",
                    overlay_demanded_at="2026-09-17T11:30:00Z"),
            _branch("feat/untried", overlay_sha="stale"),
        ]
        report = await self._report(rows, budget=1)
        assert [e["name"] for e in report.entries] == ["feat/tried"]

    async def test_a_demand_the_attempt_already_answered_does_not(self) -> None:
        rows = [
            BASE_ROW,
            _branch("feat/tried", overlay_sha="stale",
                    overlay_demanded_at="2026-09-17T09:00:00Z",
                    overlay_attempted_at="2026-09-17T10:00:00Z"),
            _branch("feat/untried", overlay_sha="stale"),
        ]
        report = await self._report(rows, budget=1)
        assert [e["name"] for e in report.entries] == ["feat/untried"]

    async def test_ordering_stamps_what_it_hands_out_and_a_rebuild_clears_it(self) -> None:
        rows = [BASE_ROW, _branch("feat/x", overlay_sha="stale")]
        store = _OverlayStore(rows)
        report = await branches.stale_overlays(
            store, PID, repo_id=REPO, active_days=30, now=self._NOW,  # type: ignore[arg-type]
        )
        await branches.mark_overlays_ordered(
            store, PID, report.entries, now=self._NOW,  # type: ignore[arg-type]
        )
        assert rows[1]["overlay_attempted_at"] == self._NOW

        await branches.set_overlay_watermark(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO, name="feat/x",
            sha="head1", base_sha="base1", base_branch="main", recipe=OVERLAY_RECIPE,
        )
        assert "overlay_attempted_at" not in rows[1], (
            "a rebuilt overlay kept the stamp of the attempt that rebuilt it, so the next time it "
            "goes stale it would queue behind branches that were never tried"
        )

    @pytest.mark.parametrize(
        ("merged_heads", "failing_freshest"),
        [
            # The prod shape: dead heads with the freshest commits, and a couple of rebuilds that
            # never succeed. Only the live-line rule separates this from a wall.
            (5, 2),
            # A budget's worth of failing rebuilds on the FRESHEST live branches and no dead
            # heads at all. The live-line rule cannot help here; only the attempt stamp can, so
            # this case is what fails if the queue orders by commit alone again.
            (0, 5),
        ],
    )
    async def test_no_live_branch_starves_behind_dead_heads_or_failing_rebuilds(
        self, merged_heads: int, failing_freshest: int,
    ) -> None:
        """The property the two rules exist for, run pass by pass the way the sweep runs.

        Twelve live stale branches and a budget of five. Every live branch — the failing ones
        included — must be ordered within ceil(12 / 5) + 2 passes.
        """
        budget = 5
        live = [f"feat/live-{i:02d}" for i in range(12)]
        # Commit dates rise with the index, so the last names are the freshest.
        failing = set(live[len(live) - failing_freshest:])
        rows = [BASE_ROW]
        rows += [
            _branch(name, tip_sha=f"tip-{name}", overlay_sha="stale",
                    tip_committed_at=f"2026-08-{10 + i:02d}T00:00:00Z")
            for i, name in enumerate(live)
        ]
        rows += [
            _branch(f"feat/merged-{i}", tip_sha=f"m{i}", overlay_sha="stale", status="merged",
                    tip_committed_at="2026-08-19T11:59:00Z")
            for i in range(merged_heads)
        ]
        store = _OverlayStore(rows)
        ordered_by_pass: list[list[str]] = []
        passes = math.ceil(len(live) / budget) + 2
        for n in range(passes):
            now = f"2026-08-19T13:{n:02d}:00Z"
            report = await branches.stale_overlays(
                store, PID, repo_id=REPO, active_days=30, budget=budget, now=now,  # type: ignore[arg-type]
            )
            await branches.mark_overlays_ordered(
                store, PID, report.entries, now=now,  # type: ignore[arg-type]
            )
            ordered_by_pass.append([e["name"] for e in report.entries])
            for entry in report.entries:
                if entry["name"] in failing:
                    continue
                await branches.set_overlay_watermark(
                    store,  # type: ignore[arg-type]
                    project_id=PID, repo_id=REPO, name=entry["name"], sha=entry["tip"],
                    base_sha=entry["base_tip"], base_branch=entry["base_branch"],
                    recipe=OVERLAY_RECIPE,
                )

        reached = {name for names in ordered_by_pass for name in names}
        assert not any(name.startswith("feat/merged") for name in reached), ordered_by_pass
        starved = sorted(set(live) - reached)
        assert not starved, f"never ordered in {passes} passes: {starved}; passes: {ordered_by_pass}"


class TestAnOrderIsRefusedExactlyWhereNoPassTakesTheBranch:
    """ADR-146. Two functions answer one question from two sides — will a branch-overlay
    pass build this branch — and review-service's sentence "the next pass takes it
    first" is true only while they agree: `order_overlay` decides what an order
    promises, `stale_overlays` decides what the pass does.

    Both run over the SAME store, and the branch is DORMANT by age, so only a demand
    can bring it into the pass. After the order the mark is forced on regardless —
    as the old unconditional write left it on every branch — so a refused variant is
    kept out of the pass by the PLANNER's rule, not merely by the missing mark. That
    is what makes either side's drift go red here: a planner that took a merged line,
    or an order that accepted one.
    """

    _NOW = "2026-08-19T12:00:00Z"
    _DEMAND = "2026-08-19T11:00:00Z"

    async def _order_then_sweep(self, **variant: str) -> tuple[bool, list[str]]:
        row = _branch(
            "feat/x", overlay_sha="", tip_committed_at="2025-01-01T00:00:00Z", **variant,
        )
        store = _OverlayStore([dict(BASE_ROW), row])
        order = await branches.order_overlay(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO, name="feat/x", at=self._DEMAND,
        )
        row["overlay_demanded_at"] = self._DEMAND
        report = await branches.stale_overlays(
            store,  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW,
        )
        return order.placed, [entry["name"] for entry in report.entries]

    @pytest.mark.parametrize("variant", [
        pytest.param({}, id="live"),
        pytest.param({"status": "merged"}, id="merged"),
        pytest.param({"status": "deleted"}, id="deleted"),
        pytest.param({"observed": "false", "status": "merged"}, id="merged-and-never-seen"),
        pytest.param({"tip_sha": ""}, id="no-commits"),
        pytest.param({"is_base": "true"}, id="base-line"),
    ])
    async def test_an_order_is_placed_exactly_when_the_pass_then_takes_the_branch(
        self, variant: dict[str, str],
    ) -> None:
        placed, taken = await self._order_then_sweep(**variant)

        assert placed == ("feat/x" in taken), (
            f"the order said placed={placed}, the pass took {taken}: an order promises "
            f"what the pass does, or the sentence built on it lies"
        )

    async def test_a_live_line_is_ordered_and_the_order_is_what_brings_it_in(self) -> None:
        """The control for the agreement above. Without it the agreement would hold
        on a store where nothing is ever taken: the dormant line must be OUT of the
        pass until an order, and IN after one."""
        row = _branch("feat/x", overlay_sha="", tip_committed_at="2025-01-01T00:00:00Z")
        store = _OverlayStore([dict(BASE_ROW), row])
        before = await branches.stale_overlays(
            store,  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW,
        )
        order = await branches.order_overlay(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO, name="feat/x", at=self._DEMAND,
        )
        after = await branches.stale_overlays(
            store,  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW,
        )

        assert [e["name"] for e in before.entries] == []
        assert order.placed is True
        assert [e["name"] for e in after.entries] == ["feat/x"]

    async def test_a_line_the_clone_has_not_had_is_taken_by_the_pass_that_finds_it(self) -> None:
        """A branch the graph holds only by name — written there by a knowledge write
        (`anchors._create_unseen_branch`: no tip, ``observed = 'false'``) — is ordered, and
        the promise is kept one pass later: no pass can take it while the clone lacks it, and
        the pass that finds it there marks it seen before it plans, so that pass takes it.

        Refused as "never pushed" until 2026-11-16, it was refused for a branch pushed 24
        minutes after the last pass, and the pass that then brought it in left it dormant.
        The control is the same line without the order: found, and still not taken.
        """
        unseen = {**_branch("feat/x", overlay_sha="", tip_sha=""), "observed": "false"}
        unseen.pop("tip_first_recorded")
        store = _OverlayStore([dict(BASE_ROW), unseen])
        order = await branches.order_overlay(
            store,  # type: ignore[arg-type]
            project_id=PID, repo_id=REPO, name="feat/x", at=self._DEMAND,
        )
        while_unseen = await branches.stale_overlays(
            store,  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW,
        )
        # The sweep that finds it: a tip, its first record, the flag — and an old commit, so
        # only the order can bring it in.
        found = {"observed": "true", "tip_sha": "t1", "tip_first_recorded": "t1",
                 "tip_committed_at": "2025-01-01T00:00:00Z"}
        unseen.update(found)
        found_with_order = await branches.stale_overlays(
            store,  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW,
        )
        unseen["overlay_demanded_at"] = ""
        found_without_order = await branches.stale_overlays(
            store,  # type: ignore[arg-type]
            PID, repo_id=REPO, active_days=30, now=self._NOW,
        )

        assert order.placed is True, order
        assert [e["name"] for e in while_unseen.entries] == [], "no pass builds a branch its clone lacks"
        assert [e["name"] for e in found_with_order.entries] == ["feat/x"]
        assert [e["name"] for e in found_without_order.entries] == [], "the control: no order, no pass"
