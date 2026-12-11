"""A branch knows where it left each of its ancestors, and a merge when it reached its target (ADR-233 BR-D2; BR-3.2).

Both are numbers of the line's journal of observations, never clocks: ``FORKED_AT {sha, seq, is_tip, epoch}`` —
the first observation of the ancestor whose tip holds ``merge-base(branch, ancestor)`` — and ``merge_seq`` on
``MERGED_INTO`` — the first observation of the target holding the merge. graph-service lists what moved
(``ListLineCutoffs``), the branch sweep asks git (``orchestrator_service.line_cutoffs``) and the graph records
what it proved (``RecordLineCutoffs``), compare-and-set.

Real Neo4j and real git for the whole road: the servicer's two RPCs and the sweep's step, with the proto in
between. The discriminating inputs: a fork in the middle of one push (a tip-based answer says ``is_tip``), a
grandparent that its child merged after the grandchild was cut (a chained answer is newer than the true one),
a rebase and a merge of the line into the branch (a fork recorded once never moves).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ListLineCutoffsRequest,
    ListLineCutoffsResponse,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
)
from ai_council_shared.branch_vocabulary import MERGE_KIND_FAST_FORWARD, TIP_MOVE_FORWARD
from graph_service.branch_sync_rpcs import BranchSyncRpcs
from graph_service.domain import reachability_cache
from graph_service.domain.branches import BranchSpec, MergeSpec, branch_fqn, sync_branches
from graph_service.domain.line_cutoffs import (
    CutoffAnswers,
    ForkAnswer,
    MergeAnswer,
    record_cutoffs,
    unsettled_cutoffs,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.anchor_placement import Clone
from orchestrator_service.line_cutoffs import settle_line_cutoffs

if TYPE_CHECKING:
    from pathlib import Path

    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "77777777-3333-3333-3333-777777777777"
REPO = "88888888-4444-4444-4444-888888888888"
_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_text(name, encoding="utf-8")
    _git(work, "add", name)
    _git(work, "commit", "-m", name)
    return _git(work, "rev-parse", "HEAD")


def _repo(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-b", "main")
    return work


def _branch(name: str, tip: str, parent: str = "main") -> BranchSpec:
    return BranchSpec(name=name, tip_sha=tip, parent=parent, parent_inferred=False, tip_move=TIP_MOVE_FORWARD)


async def _sweep(
    graph: Neo4jRepository, main: str, *others: BranchSpec, merges: tuple[MergeSpec, ...] = (),
) -> None:
    await sync_branches(
        graph, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=TIP_MOVE_FORWARD), *others],
        merges=list(merges),
    )


async def _fork(graph: Neo4jRepository, branch: str, line: str) -> dict[str, Any] | None:
    rows = await graph.query(
        "MATCH (:Branch {fqn: $x})-[f:FORKED_AT]->(:Branch {fqn: $l}) RETURN properties(f) AS f",
        x=branch_fqn(PID, REPO, branch), l=branch_fqn(PID, REPO, line),
    )
    return dict(rows[0]["f"]) if rows else None


async def _merge(graph: Neo4jRepository, source: str, target: str) -> dict[str, Any]:
    rows = await graph.query(
        "MATCH (:Branch {fqn: $s})-[m:MERGED_INTO]->(:Branch {fqn: $t}) RETURN properties(m) AS m",
        s=branch_fqn(PID, REPO, source), t=branch_fqn(PID, REPO, target),
    )
    return dict(rows[0]["m"])


def _seq(edge: dict[str, Any] | None) -> tuple[Any, ...]:
    assert edge is not None, "no FORKED_AT edge"
    return edge.get("sha"), edge.get("seq"), edge.get("is_tip")


class _Stub:
    """The graph-service stub as the sweep calls it, answered by the real servicer over the real graph."""

    def __init__(self, graph: Neo4jRepository) -> None:
        self._rpcs = BranchSyncRpcs()
        self._rpcs._repo = graph  # noqa: SLF001 — the mixin's one dependency
        self.listed = 0
        self.merges_listed = 0

    async def list_line_cutoffs(self, request: ListLineCutoffsRequest) -> ListLineCutoffsResponse:
        answer = await self._rpcs.list_line_cutoffs(request)
        self.listed += len(answer.forks) + len(answer.merges)
        self.merges_listed += len(answer.merges)
        return answer

    async def record_line_cutoffs(self, request: RecordLineCutoffsRequest) -> RecordLineCutoffsResponse:
        return await self._rpcs.record_line_cutoffs(request)


async def _settle(graph: Neo4jRepository, work: Path, *, shallow: bool = False) -> _Stub:
    stub = _Stub(graph)
    result = BranchSyncResult()
    await settle_line_cutoffs(
        stub, PID, RepoToSync(name="", repo_id=REPO), result,  # type: ignore[arg-type]
        Clone(work, shallow=shallow, beat=lambda _what: None),
    )
    assert result.errors == []
    return stub


class TestWhereABranchLeftItsLine:
    async def test_a_fork_inside_one_push_is_that_push_s_observation_and_not_its_tip(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """main was observed at c1, then at c3 (c2 and c3 pushed together). x left at c2: observation 2, not its
        tip. y left at c3 — the tip of observation 2; z at c1 — observation 1's tip."""
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(4)]
        await _sweep(graph, c[1])
        await _sweep(graph, c[3])
        tips = {}
        for name, at in (("x", c[2]), ("y", c[3]), ("z", c[1])):
            _git(work, "checkout", "-q", "-b", name, at)
            tips[name] = _commit(work, f"{name}1")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c[3], *(_branch(name, tip) for name, tip in tips.items()))

        await _settle(graph, work)

        assert _seq(await _fork(graph, "x", "main")) == (c[2], 2, False)
        assert _seq(await _fork(graph, "y", "main")) == (c[3], 2, True)
        assert _seq(await _fork(graph, "z", "main")) == (c[1], 1, True)
        assert (await _fork(graph, "x", "main") or {}).get("epoch") == 1

    async def test_nothing_moved_asks_nothing_and_a_rebase_moves_the_fork(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[1])
        _git(work, "checkout", "-q", "-b", "x", c[1])
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c[1], _branch("x", x1))
        await _settle(graph, work)
        assert _seq(await _fork(graph, "x", "main")) == (c[1], 1, True)

        assert (await _settle(graph, work)).listed == 0, "a fork recorded against these tips is not asked again"

        await _sweep(graph, c[2], _branch("x", x1))
        await _settle(graph, work)
        assert _seq(await _fork(graph, "x", "main")) == (c[1], 1, True), "main moving on does not move x's fork"

        _git(work, "checkout", "-q", "x")
        _git(work, "rebase", "-q", "main")
        rebased = _git(work, "rev-parse", "HEAD")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c[2], _branch("x", rebased))
        await _settle(graph, work)
        assert _seq(await _fork(graph, "x", "main")) == (c[2], 2, True)

    async def test_merging_the_line_into_the_branch_moves_the_fork(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[1])
        _git(work, "checkout", "-q", "-b", "x", c[1])
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c[2], _branch("x", x1))
        _git(work, "checkout", "-q", "x")
        _git(work, "merge", "-q", "--no-edit", "main")
        merged = _git(work, "rev-parse", "HEAD")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c[2], _branch("x", merged))

        await _settle(graph, work)

        assert _seq(await _fork(graph, "x", "main")) == (c[2], 2, True)

    async def test_a_grandparent_is_asked_directly_not_through_the_parent(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """a left main at c1; x was cut from a; then main moved to c2 and a merged main. Through the chain x would
        get a's fork with main — observation 2 — although x holds nothing of c2."""
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(3)]
        await _sweep(graph, c[1])
        _git(work, "checkout", "-q", "-b", "a", c[1])
        a1 = _commit(work, "a1")
        _git(work, "checkout", "-q", "-b", "x", a1)
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "a")
        _git(work, "merge", "-q", "--no-edit", "main")
        a_merged = _git(work, "rev-parse", "HEAD")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c[2], _branch("a", a_merged), _branch("x", x1, parent="a"))

        await _settle(graph, work)

        assert _seq(await _fork(graph, "a", "main")) == (c[2], 2, True)
        assert _seq(await _fork(graph, "x", "a")) == (a1, 1, False)
        assert _seq(await _fork(graph, "x", "main")) == (c[1], 1, True)

    async def test_a_shallow_clone_records_an_unknown_and_asks_again_only_when_a_tip_moves(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(4)]
        _git(work, "checkout", "-q", "-b", "x", c[0])
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "main")
        shallow = tmp_path / "shallow"
        _git(tmp_path, "clone", "-q", "--depth", "1", "--no-single-branch", f"file://{work}", str(shallow))
        await _sweep(graph, c[3], _branch("x", x1))

        await _settle(graph, shallow, shallow=True)

        edge = await _fork(graph, "x", "main")
        assert edge is not None
        assert edge.get("seq") is None and edge.get("is_tip") is None
        assert "shallow" in str(edge.get("unknown")), edge
        assert (await _settle(graph, shallow, shallow=True)).listed == 0


class TestWhenAMergeReachedItsTarget:
    async def test_a_merge_takes_the_first_observation_that_holds_it_and_keeps_it(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c = [_commit(work, f"c{i}") for i in range(2)]
        await _sweep(graph, c[1])
        _git(work, "checkout", "-q", "-b", "m", c[1])
        m1 = _commit(work, "m1")
        _git(work, "checkout", "-q", "main")
        c2 = _commit(work, "c2")
        await _sweep(graph, c2, _branch("m", m1))
        _git(work, "merge", "-q", "--no-ff", "--no-edit", "m")
        merge_commit = _git(work, "rev-parse", "HEAD")
        await _sweep(graph, merge_commit, _branch("m", m1), merges=(MergeSpec(source="m", target="main"),))
        _git(work, "checkout", "-q", "-b", "f", merge_commit)
        f1 = _commit(work, "f1")
        _git(work, "checkout", "-q", "main")
        _git(work, "merge", "-q", "--ff-only", "f")
        later = _commit(work, "c4")
        await _sweep(
            graph, f1, _branch("m", m1), _branch("f", f1),
            merges=(MergeSpec(source="m", target="main"),
                    MergeSpec(source="f", target="main", kind=MERGE_KIND_FAST_FORWARD)),
        )
        await _sweep(graph, later, _branch("m", m1), _branch("f", f1))

        await _settle(graph, work)

        merged = await _merge(graph, "m", "main")
        assert (merged.get("merge_seq"), merged.get("merge_epoch")) == (3, 1)
        assert (await _merge(graph, "f", "main")).get("merge_seq") == 4, "a fast-forward takes the source's tip"
        assert (await _settle(graph, work)).listed == 0, "a placed merge is never asked again"
        await _sweep(graph, _commit(work, "c5"), _branch("m", m1), _branch("f", f1))
        assert (await _settle(graph, work)).merges_listed == 0, "nor when its target moves on"
        assert (await _merge(graph, "m", "main")).get("merge_seq") == 3

    async def test_a_merge_commit_the_forge_named_is_looked_for_rather_than_the_source_tip(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The source moved on after its merge: its tip is in no observation, the merge commit is."""
        work = _repo(tmp_path)
        c0 = _commit(work, "c0")
        await _sweep(graph, c0)
        _git(work, "checkout", "-q", "-b", "m")
        _commit(work, "m1")
        _git(work, "checkout", "-q", "main")
        _git(work, "merge", "-q", "--no-ff", "--no-edit", "m")
        merge_commit = _git(work, "rev-parse", "HEAD")
        _git(work, "checkout", "-q", "m")
        m2 = _commit(work, "m2")
        _git(work, "checkout", "-q", "main")
        await _sweep(
            graph, merge_commit, _branch("m", m2),
            merges=(MergeSpec(source="m", target="main", merge_commit_sha=merge_commit),),
        )

        await _settle(graph, work)

        assert (await _merge(graph, "m", "main")).get("merge_seq") == 2


class TestTheRecordIsCompareAndSet:
    async def test_an_answer_for_tips_that_moved_since_the_listing_is_not_written(
        self, graph: Neo4jRepository,
    ) -> None:
        await _sweep(graph, "c1" * 20, _branch("x", "a1" * 20))
        listing = await unsettled_cutoffs(graph, project_id=PID, repo_id=REPO)
        assert [(f.branch, f.line) for f in listing.forks] == [("x", "main")]
        await _sweep(graph, "c1" * 20, _branch("x", "a2" * 20))

        recorded = await record_cutoffs(
            graph, project_id=PID, repo_id=REPO,
            answers=CutoffAnswers(forks=(ForkAnswer(
                branch="x", branch_tip="a1" * 20, line="main", line_seq=1, fork_sha="c1" * 20, seq=1, sha="c1" * 20,
            ),)),
        )

        assert (recorded.forks, recorded.changed_since_listed) == (0, 1)
        assert await _fork(graph, "x", "main") is None

    async def test_an_observation_of_another_sha_is_not_written(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "c1" * 20, _branch("x", "a1" * 20))

        recorded = await record_cutoffs(
            graph, project_id=PID, repo_id=REPO,
            answers=CutoffAnswers(forks=(ForkAnswer(
                branch="x", branch_tip="a1" * 20, line="main", line_seq=1, fork_sha="c0" * 20, seq=1, sha="c9" * 20,
            ),)),
        )

        assert recorded.forks == 0

    async def test_a_line_that_left_the_chain_loses_its_fork(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "c1" * 20, _branch("a", "a1" * 20), _branch("x", "b1" * 20, parent="a"))
        await record_cutoffs(
            graph, project_id=PID, repo_id=REPO,
            answers=CutoffAnswers(forks=(ForkAnswer(
                branch="x", branch_tip="b1" * 20, line="a", line_seq=1, fork_sha="a1" * 20, seq=1, sha="a1" * 20,
            ),)),
        )
        assert await _fork(graph, "x", "a") is not None
        await _sweep(graph, "c1" * 20, _branch("a", "a1" * 20), _branch("x", "b1" * 20))

        await record_cutoffs(graph, project_id=PID, repo_id=REPO, answers=CutoffAnswers())

        assert await _fork(graph, "x", "a") is None

    async def test_a_number_without_the_commit_git_found_is_refused(self, graph: Neo4jRepository) -> None:
        with pytest.raises(ValueError, match="git proved"):
            await record_cutoffs(
                graph, project_id=PID, repo_id=REPO,
                answers=CutoffAnswers(forks=(ForkAnswer(
                    branch="x", branch_tip="t", line="main", line_seq=1, seq=1, sha="s",
                ),)),
            )
        with pytest.raises(ValueError, match="reason"):
            await record_cutoffs(
                graph, project_id=PID, repo_id=REPO,
                answers=CutoffAnswers(merges=(MergeAnswer(source_fqn="s", target="main", target_seq=1),)),
            )

    async def test_a_record_drops_the_project_s_cached_lines(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "c1" * 20)
        with patch.object(reachability_cache, "invalidate_project") as invalidate:
            await record_cutoffs(graph, project_id=PID, repo_id=REPO, answers=CutoffAnswers())
        invalidate.assert_called_once_with(PID)
