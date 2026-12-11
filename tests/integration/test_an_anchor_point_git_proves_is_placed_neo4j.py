"""An anchor over a clean tree whose HEAD no observation names gets its point from git (ADR-233 BR-D1; BR-3.1c).

graph-service settles a HEAD the line's journal names; every other clean-tree HEAD is listed for the branch
sweep (``ListUnplacedAnchors``), which holds the clone, asks git which observation first holds the HEAD, and
sends back what it proved (``PlaceAnchors``). The write is compare-and-set: an anchor that already has a
point, a tree read again since the listing, an observation of another epoch or another sha is left alone.

Real Neo4j, and for the whole road real git: the servicer's two RPCs and the sweep's placement step, with the
proto in between.

The discriminating input: a HEAD committed locally and pushed under a LATER tip — the journal never names
it, the exact-match rule leaves it, and the tip current at the sweep is not its point.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ListUnplacedAnchorsRequest,
    ListUnplacedAnchorsResponse,
    PlaceAnchorsRequest,
    PlaceAnchorsResponse,
)
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD, TIP_MOVE_REWRITTEN
from graph_service.branch_sync_rpcs import BranchSyncRpcs
from graph_service.domain.anchor_points import (
    NO_READING_GRACE,
    AnchorPlacement,
    place_anchors,
    settle_anchor_points,
    unplaced_work,
)
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import BranchSpec, branch_fqn, sync_branches
from graph_service.domain.uncommitted import STATE_READ
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.anchor_placement import Clone, place_anchor_points

if TYPE_CHECKING:
    from pathlib import Path

    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "55555555-3333-3333-3333-555555555555"
REPO = "66666666-4444-4444-4444-666666666666"
_DIRTY = '{"ai-council/x.py": {"was": "a", "work": "b"}}'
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


async def _sweep(repo: Neo4jRepository, main: str, *, move: str = TIP_MOVE_FORWARD) -> None:
    await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[BranchSpec(name="main", tip_sha=main, is_default=True, tip_move=move)],
    )


async def _entry(repo: Neo4jRepository, name: str, **state: str) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.query(
        "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, title: $name, type: 'note', "
        "content: 'body', content_hash: 'h'}) SET k += $state",
        fqn=fqn, pid=PID, name=name, state=state,
    )
    outcome = await anchor_entry(
        repo, project_id=PID, entry_fqn=fqn, anchors=[BranchAnchor(repo_id=REPO, branch="main")],
    )
    assert outcome.written == 1, outcome
    return fqn


def _clean(over: str) -> dict[str, str]:
    return {"uncommitted_state": STATE_READ, "uncommitted_over": over, "uncommitted_files": "{}"}


async def _edge(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (:KnowledgeEntry {fqn: $k})-[a:ANCHORED_IN]->(:Branch {fqn: $b}) RETURN properties(a) AS a",
        k=fqn, b=branch_fqn(PID, REPO, "main"),
    )
    return dict(rows[0]["a"])


async def _settle(repo: Neo4jRepository) -> None:
    await settle_anchor_points(
        repo, project_id=PID, repo_id=REPO, now=datetime.now(UTC) + NO_READING_GRACE + timedelta(minutes=1),
    )


def _place(over: str, seq: int, sha: str, *entries: str) -> AnchorPlacement:
    return AnchorPlacement(branch="main", over=over, seq=seq, sha=sha, entries=entries)


class TestTheListing:
    async def test_only_a_clean_tree_whose_head_no_observation_names_is_listed(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1", move="")
        await _sweep(graph, "m2")
        unnamed = await _entry(graph, "unnamed", **_clean("x9"))
        named = await _entry(graph, "named", **_clean("m2"))
        await _entry(graph, "dirty", uncommitted_state=STATE_READ, uncommitted_over="x9", uncommitted_files=_DIRTY)
        await _entry(graph, "no-reading")
        await _settle(graph)

        lines = await unplaced_work(graph, project_id=PID, repo_id=REPO)

        assert [line.branch for line in lines] == ["main"]
        assert [(w.over, w.entries) for w in lines[0].works] == [("x9", (unnamed,))]
        assert [(o.seq, o.sha, o.move) for o in lines[0].observations] == [(1, "m1", ""), (2, "m2", TIP_MOVE_FORWARD)]
        assert (await _edge(graph, named)).get("point_seq") == 2, "the HEAD the journal names was settled, not listed"

    async def test_only_the_current_epoch_is_listed(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "r1", move=TIP_MOVE_REWRITTEN)
        await _entry(graph, "k", **_clean("x9"))

        lines = await unplaced_work(graph, project_id=PID, repo_id=REPO)

        assert [(o.seq, o.sha) for o in lines[0].observations] == [(2, "r1")]

    async def test_nothing_to_place_answers_no_lines(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")

        assert await unplaced_work(graph, project_id=PID, repo_id=REPO) == []


class TestThePlacementIsCompareAndSet:
    async def test_a_proven_observation_becomes_the_point(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "m2")
        entry = await _entry(graph, "k", **_clean("x9"))

        placed = await place_anchors(graph, project_id=PID, repo_id=REPO, placements=[_place("x9", 2, "m2", entry)])

        assert placed == 1
        edge = await _edge(graph, entry)
        assert (edge.get("point_seq"), edge.get("point_sha")) == (2, "m2")
        assert await unplaced_work(graph, project_id=PID, repo_id=REPO) == [], "a placed anchor is not listed again"

    @pytest.mark.parametrize(
        ("placement", "why"),
        [
            (("x9", 2, "m1"), "the sha the caller proved is not that observation's"),
            (("x8", 2, "m2"), "the tree was read again over another HEAD"),
            (("x9", 5, "m2"), "no such observation"),
        ],
    )
    async def test_a_placement_that_no_longer_holds_writes_nothing(
        self, graph: Neo4jRepository, placement: tuple[str, int, str], why: str,
    ) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "m2")
        entry = await _entry(graph, "k", **_clean("x9"))

        placed = await place_anchors(graph, project_id=PID, repo_id=REPO, placements=[_place(*placement, entry)])

        assert placed == 0, why
        assert (await _edge(graph, entry)).get("point_seq") is None, why

    async def test_a_point_is_never_moved(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "m2")
        entry = await _entry(graph, "k", **_clean("x9"))
        await place_anchors(graph, project_id=PID, repo_id=REPO, placements=[_place("x9", 1, "m1", entry)])

        placed = await place_anchors(graph, project_id=PID, repo_id=REPO, placements=[_place("x9", 2, "m2", entry)])

        assert placed == 0
        assert (await _edge(graph, entry)).get("point_seq") == 1

    async def test_an_observation_of_an_ended_epoch_is_refused(self, graph: Neo4jRepository) -> None:
        await _sweep(graph, "m1")
        await _sweep(graph, "r1", move=TIP_MOVE_REWRITTEN)
        entry = await _entry(graph, "k", **_clean("x9"))

        placed = await place_anchors(graph, project_id=PID, repo_id=REPO, placements=[_place("x9", 1, "m1", entry)])

        assert placed == 0

    async def test_a_placement_without_an_observation_is_refused(self, graph: Neo4jRepository) -> None:
        with pytest.raises(ValueError, match="without an observation git proved"):
            await place_anchors(graph, project_id=PID, repo_id=REPO, placements=[_place("x9", 0, "", "e")])


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=_ENV, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit(work: Path, name: str) -> str:
    (work / name).write_text(name, encoding="utf-8")
    _git(work, "add", name)
    _git(work, "commit", "-m", name)
    return _git(work, "rev-parse", "HEAD")


class _Stub:
    """The graph-service stub as the sweep calls it, answered by the real servicer over the real graph."""

    def __init__(self, graph: Neo4jRepository) -> None:
        self._rpcs = BranchSyncRpcs()
        self._rpcs._repo = graph  # noqa: SLF001 — the mixin's one dependency

    async def list_unplaced_anchors(self, request: ListUnplacedAnchorsRequest) -> ListUnplacedAnchorsResponse:
        return await self._rpcs.list_unplaced_anchors(request)

    async def place_anchors(self, request: PlaceAnchorsRequest) -> PlaceAnchorsResponse:
        return await self._rpcs.place_anchors(request)


class TestTheSweepPlacesWhatOnlyGitCan:
    async def test_a_head_pushed_under_a_later_tip_gets_that_tip_s_observation(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The writer committed c2 locally over a clean tree and pushed it with c3 on top. The journal saw c1,
        then c3, then c4: the point is c3's observation — not c4's, the tip at the sweep."""
        work = tmp_path / "work"
        work.mkdir()
        _git(work, "init", "-b", "main")
        c = [_commit(work, f"c{i}") for i in range(5)]
        for tip in (c[1], c[3], c[4]):
            await _sweep(graph, tip)
        entry = await _entry(graph, "k", **_clean(c[2]))
        unplaceable = await _entry(graph, "not-pushed", **_clean("1" * 40))
        await _settle(graph)
        assert (await _edge(graph, entry)).get("point_seq") is None, "the journal does not name c2"
        result = BranchSyncResult()

        await place_anchor_points(
            _Stub(graph), PID, RepoToSync(name="", repo_id=REPO), result,  # type: ignore[arg-type]
            Clone(work, shallow=False, beat=lambda _what: None),
        )

        edge = await _edge(graph, entry)
        assert (edge.get("point_seq"), edge.get("point_sha")) == (2, c[3])
        assert (await _edge(graph, unplaceable)).get("point_seq") is None, "a HEAD git cannot place stays unplaced"
        assert result.errors == []
