"""What the sweep's Cypher actually DOES, against a real Neo4j (ADR-105).

The unit file beside this one (``test_the_branch_sweep_writes_once_and_atomically.py``) can say
how many transactions the sweep opens and which rows it sends. It cannot execute a ``CASE``, so
every rule that lives inside the statement is, in-process, a claim about a string.

These four rules are the ones a fake cannot tell apart from their opposites, and each has a way
of failing that leaves no error anywhere:

* a sweep that could not read a tip must not ERASE the one an earlier sweep read;
* an additive caller must not lower ``observed`` — a branch it never saw stops being prunable
  for good if it does;
* a branch coming back from ``deleted`` gets a new incarnation, read from the status the write
  is about to overwrite;
* a failure anywhere in the sweep leaves the repository exactly as it was — including the
  deletion pass, which archives knowledge.

The last one is why this file exists at all. A half-applied sweep is not a smaller sweep: it is
a repository whose knowledge has been archived and whose reason for it was rolled back.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import (
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
    BranchSpec,
    branch_fqn,
    sync_branches,
    upsert_branch,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository on the shared container, clean keyspace per test.

    Async on purpose: a sync fixture cleaning up through its own ``run_until_complete`` drives
    a DIFFERENT event loop than the test did, so teardown dies with "attached to a different
    loop", the keyspace is never cleaned, and the NEXT test fails on this one's leftovers.
    """
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _branch(repo: Neo4jRepository, name: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (b:Branch {fqn: $fqn}) RETURN b",
        fqn=branch_fqn(PID, REPO, name),
    )
    return dict(rows[0]["b"]) if rows else {}


class TestWhatTheWriteKeeps:
    async def test_a_sweep_that_could_not_read_the_tip_keeps_the_known_one(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The defect this closes is silent in both directions: the branch keeps working, and
        it drops out of the activity window that decides whether its overlay is refreshed."""
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="aaa", tip_committed_at="2026-09-01")],
        )
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="", tip_committed_at="")],
        )

        node = await _branch(graph_repo, "main")
        assert node["tip_sha"] == "aaa"
        assert node["tip_committed_at"] == "2026-09-01"

    async def test_the_tip_survives_a_write_the_branch_does_need(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The discriminating input, and the first version of this file did not have it.

        A sweep whose ONLY difference is an unreadable tip is settled — ``branch_is_settled``
        skips it, nothing is written, and the tip survives for a reason that has nothing to do
        with the ``CASE``. Removing the ``CASE`` left that test green. Here the status moves,
        so the row IS written, and the only thing standing between the known tip and an empty
        string is the guard inside the statement.
        """
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="aaa", tip_committed_at="2026-09-01")],
        )

        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="", tip_committed_at="",
                                 status=BRANCH_STATUS_MERGED)],
        )

        assert stats.branches_upserted == 1, (
            "this input must reach the write, or the CASE it exercises is never evaluated"
        )
        node = await _branch(graph_repo, "main")
        assert node["status"] == BRANCH_STATUS_MERGED
        assert node["tip_sha"] == "aaa"
        assert node["tip_committed_at"] == "2026-09-01"

    async def test_an_additive_caller_does_not_lower_observed(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A branch the sweep HAS seen stays prunable. Lowering the flag would exempt it from
        pruning for the rest of its life — and it is a workspace task registering a branch it
        pushed that would do it, on an ordinary day."""
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="aaa")],
        )
        assert (await _branch(graph_repo, "main"))["observed"] == "true"

        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="main", observed=False,
        )

        assert (await _branch(graph_repo, "main"))["observed"] == "true"

    async def test_a_branch_nobody_has_seen_is_created_unobserved(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The other half, and the control: without it the rule above would be satisfied by a
        write that simply never lowers anything, and a task's VM-stand branch would be marked
        deleted by the first sweep that did not see it."""
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="task/1", observed=False,
        )
        assert (await _branch(graph_repo, "task/1"))["observed"] == "false"

    async def test_a_branch_that_predates_the_flag_keeps_having_none(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Absence means SEEN — every branch in an already-deployed graph has no such property,
        and an additive write that stamped ``false`` on one would switch pruning off for it."""
        await graph_repo.query(
            "CREATE (b:Branch:Entity {fqn: $fqn, project_id: $pid, repo_id: $rid, "
            "name: 'legacy', status: $active})",
            fqn=branch_fqn(PID, REPO, "legacy"), pid=PID, rid=REPO,
            active=BRANCH_STATUS_ACTIVE,
        )
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="legacy", observed=False,
        )

        assert "observed" not in await _branch(graph_repo, "legacy")


class TestIncarnation:
    async def test_a_branch_coming_back_from_deleted_is_a_new_incarnation(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Read from the status the same statement is about to overwrite. Computed after the
        properties land it would see the NEW status and never bump — and the entries of the
        abandoned line of work would come back onto someone else's branch (D7)."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="hotfix",
            status=BRANCH_STATUS_DELETED,
        )
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="hotfix")

        assert (await _branch(graph_repo, "hotfix"))["incarnation"] == "2"

    async def test_an_ordinary_rewrite_does_not_bump_it(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """A force-push is the same work, not someone else's — and a bump would archive every
        entry the branch carries. The control for the test above: without it, a rule that
        bumped on every write would pass that one."""
        await upsert_branch(graph_repo, project_id=PID, repo_id=REPO, name="feat/x")
        await upsert_branch(
            graph_repo, project_id=PID, repo_id=REPO, name="feat/x", tip_sha="rewritten",
        )

        assert "incarnation" not in await _branch(graph_repo, "feat/x"), (
            "an absent incarnation reads as '1' everywhere; writing one where nothing was "
            "revived makes a force-push look like a recycled name"
        )


class TestOnlyTheDifferenceReachesTheGraph:
    async def test_a_second_identical_sweep_writes_nothing_and_moves_nothing(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The Python predicate that decides "settled" and the Cypher that decides what to keep
        are two statements of one rule. This is what pins them together: if they disagree, one
        of the two assertions fails — either the sweep rewrites a quiet repository, or it skips
        a branch whose properties would in fact have moved."""
        specs = [
            BranchSpec(name="main", tip_sha="aaa", is_default=True),
            BranchSpec(name="feat/x", tip_sha="bbb", parent="main"),
        ]
        await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=specs)
        before = {n: await _branch(graph_repo, n) for n in ("main", "feat/x")}

        stats = await sync_branches(graph_repo, project_id=PID, repo_id=REPO, branches=specs)

        assert stats.branches_upserted == 0
        assert stats.branches_unchanged == 2
        assert stats.edges_written == 0
        after = {n: await _branch(graph_repo, n) for n in ("main", "feat/x")}
        assert before == after, "a branch nothing moved was rewritten anyway"

    async def test_a_moved_tip_does_reach_the_graph(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control. Without it, a sweep that wrote nothing ever would pass the test above."""
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="aaa")],
        )
        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="bbb")],
        )

        assert stats.branches_upserted == 1
        assert (await _branch(graph_repo, "main"))["tip_sha"] == "bbb"

    async def test_a_parent_that_moved_replaces_the_old_edge(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Replacement, in one statement. Visibility walks ``BRANCHED_FROM`` upward, so a stale
        edge left beside the new one permanently widens what the branch can see."""
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="rel", tip_sha="r"),
                BranchSpec(name="feat/x", tip_sha="b", parent="main"),
            ],
        )
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="rel", tip_sha="r"),
                BranchSpec(name="feat/x", tip_sha="b", parent="rel"),
            ],
        )

        rows = await graph_repo.query(
            "MATCH (c:Branch {fqn: $fqn})-[:BRANCHED_FROM]->(p:Branch) RETURN p.name AS name",
            fqn=branch_fqn(PID, REPO, "feat/x"),
        )
        assert [row["name"] for row in rows] == ["rel"]


class TestCyclesAfterWrite:
    async def test_the_count_comes_from_the_graph_not_from_the_report(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """Twins: each cut from the other before its first commit, which is the most ordinary
        state a pair of branches can be in. The sweep reports the loop it LEFT, so a write
        whose own rows form no loop cannot read as success while the graph still holds one.

        The second write is ADDITIVE — a task registering the branch it moved. It sends no
        parent rows and, having read nothing, may clear no edge (ADR-113), so the loop survives
        it. A count taken from what the write meant to do would say 0 here; the graph says 2.
        Until ADR-113 an authoritative sweep naming both twins without a parent was this case
        too; it now breaks the loop, which the next test holds.
        """
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="a", tip_sha="1", parent="b"),
                BranchSpec(name="b", tip_sha="2", parent="a"),
            ],
        )
        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="a", tip_sha="1b")],
            additive=True,
        )

        assert stats.parent_edges_cleared == 0, "an additive write cleared an edge it never read"
        assert stats.cycles_after_write == 2

    async def test_an_authoritative_sweep_naming_no_parent_breaks_the_loop(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """ADR-113, against the statement itself: a withdrawn parent is a write.

        The repair that ends a loop names a branch with NO parent. Before ADR-113 nothing could
        say that on the write — the edge writer skipped empty parents — so a loop of 17 branches
        survived every hourly pass on the stand. `CLEAR_PARENTS` is Cypher, and whether it
        removes exactly these edges is a property of Neo4j, not of a fake.
        """
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="a", tip_sha="1", parent="b"),
                BranchSpec(name="b", tip_sha="2", parent="a"),
            ],
        )
        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="a", tip_sha="1"), BranchSpec(name="b", tip_sha="2")],
        )

        assert stats.parent_edges_cleared == 2
        assert stats.cycles_after_write == 0
        edges = await graph_repo.query(
            "MATCH (:Branch {project_id: $pid})-[r:BRANCHED_FROM]->() RETURN count(r) AS n",
            pid=PID,
        )
        assert edges[0]["n"] == 0, "the report says cleared and the graph still holds the edges"

    async def test_a_healthy_repository_reports_none(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="feat/x", tip_sha="b", parent="main"),
            ],
        )
        stats = await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="feat/x", tip_sha="b", parent="main"),
            ],
        )
        assert stats.cycles_after_write == 0


class TestAFailureTakesTheWholeSweepBack:
    async def test_the_graph_is_exactly_as_it_was(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The failure is injected at the LAST statement, after the branch writes and after the
        deletion pass — the order in which a half-applied sweep does the most damage: a branch
        marked deleted (its knowledge archived) while the report that justified it is gone.

        ``_FailAtTheEnd`` fails ``branches:parent-edges`` on its SECOND run, which is the read
        taken after the write. Nothing about the failure is special; what is asserted is that
        none of the statements before it survived.
        """
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[
                BranchSpec(name="main", tip_sha="a"),
                BranchSpec(name="doomed", tip_sha="d"),
            ],
        )
        before = {n: await _branch(graph_repo, n) for n in ("main", "doomed")}

        store = _FailAtTheEnd(graph_repo)
        with pytest.raises(RuntimeError, match="lost the connection"):
            await sync_branches(
                store, project_id=PID, repo_id=REPO,
                branches=[BranchSpec(name="main", tip_sha="MOVED")],
            )

        after = {n: await _branch(graph_repo, n) for n in ("main", "doomed")}
        assert after["main"]["tip_sha"] == "a", "the branch write survived a rolled-back sweep"
        assert after["doomed"]["status"] == BRANCH_STATUS_ACTIVE, (
            "the deletion pass survived a rolled-back sweep — its knowledge is archived and "
            "the report that justified it is not in the graph"
        )
        assert before == after

    async def test_a_new_branch_of_the_failed_sweep_does_not_exist(
        self, graph_repo: Neo4jRepository,
    ) -> None:
        """The control for the test above: a rollback that left the graph unchanged because
        nothing was written would pass it. Here the sweep creates a branch before failing."""
        await sync_branches(
            graph_repo, project_id=PID, repo_id=REPO,
            branches=[BranchSpec(name="main", tip_sha="a")],
        )

        store = _FailAtTheEnd(graph_repo)
        with pytest.raises(RuntimeError, match="lost the connection"):
            await sync_branches(
                store, project_id=PID, repo_id=REPO,
                branches=[
                    BranchSpec(name="main", tip_sha="a"),
                    BranchSpec(name="brand/new", tip_sha="n"),
                ],
            )

        assert await _branch(graph_repo, "brand/new") == {}


class _FailAtTheEnd:
    """The real repository, with the sweep's last statement raising.

    Wraps rather than patches: the transaction has to be a REAL one for the rollback to mean
    anything, so only the statement inside it is replaced.
    """

    def __init__(self, repo: Neo4jRepository) -> None:
        self._repo = repo
        self._parent_reads = 0

    def write_transaction(self, *labels: str) -> Any:  # noqa: ANN401 — the driver's own type
        outer = self

        class _Wrapper:
            def __init__(self) -> None:
                self._cm = outer._repo.write_transaction(*labels)  # noqa: SLF001

            async def __aenter__(self) -> _FailingTx:
                return _FailingTx(await self._cm.__aenter__(), outer)

            async def __aexit__(self, *exc: object) -> bool | None:
                return await self._cm.__aexit__(*exc)  # type: ignore[arg-type]

        return _Wrapper()

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return await self._repo.query(cypher, **params)


class _FailingTx:
    def __init__(self, tx: Any, owner: _FailAtTheEnd) -> None:  # noqa: ANN401
        self._tx = tx
        self._owner = owner

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "branches:parent-edges" in cypher:
            self._owner._parent_reads += 1  # noqa: SLF001
            if self._owner._parent_reads >= 1:  # noqa: SLF001
                raise RuntimeError("neo4j lost the connection")
        return await self._tx.query(cypher, **params)
