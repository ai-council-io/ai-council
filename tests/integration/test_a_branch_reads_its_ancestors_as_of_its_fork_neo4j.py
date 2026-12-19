"""A branch reads its ancestors' knowledge as of where it left them (ADR-233 BR-D2; BR-3.3a).

An anchor on an ancestor line counts for a branch only if its point (``ANCHORED_IN.point_seq``) was observed
before the branch's fork with that line (``FORKED_AT``): strictly earlier, or in the fork's own observation when
the fork is its tip. A line merged into an ancestor counts only if the merge was observed before the fork. A fork
that is not known — not recorded yet, recorded before the branch moved — reads as before, and the scope says so.

Real git and real Neo4j for the whole road: the branch sweep records the journal, the forks and the merges
(``settle_line_cutoffs`` through the real servicer), the entries are written by ``create_knowledge`` and get their
points from ``settle_anchor_points``, and the reader is the listing a client calls. The discriminating inputs: an
entry written on ``main`` after the fork (today's rule shows it), an entry in the fork's own push (a tip-based
rule shows it), a merge into ``main`` after the fork (a branch-based rule shows its line).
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
    BranchSpec as WireBranchSpec,
)
from ai_council_proto.ai_council.graph.v1 import (
    ListLineCutoffsRequest,
    ListLineCutoffsResponse,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
    SyncBranchesRequest,
)
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD
from graph_service.branch_sync_rpcs import BranchSyncRpcs
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchor_points import settle_anchor_points
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, MergeSpec, branch_fqn, sync_branches
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge.entries import create_knowledge, update_knowledge
from graph_service.domain.knowledge.lifecycle import MoveAsk, move_knowledge
from graph_service.domain.knowledge.listing import ListingAsk, list_knowledge, list_knowledge_titles
from graph_service.domain.knowledge.reads import get_knowledge
from graph_service.domain.provenance import Citation
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from orchestrator_service.activities.clone_history import HistoryFetch, deepen_managed_clone
from orchestrator_service.activities.clone_repo import populate_remote_branches
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
from orchestrator_service.anchor_placement import Clone
from orchestrator_service.line_cutoffs import settle_line_cutoffs

if TYPE_CHECKING:
    from pathlib import Path

    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "77777777-5555-5555-5555-777777777777"
REPO = "88888888-6666-6666-6666-888888888888"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000003"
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
        reachability_cache.clear()
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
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


class _Stub:
    """The graph-service stub as the sweep calls it, answered by the real servicer over the real graph."""

    def __init__(self, graph: Neo4jRepository) -> None:
        self._rpcs = BranchSyncRpcs()
        self._rpcs._repo = graph  # noqa: SLF001 — the mixin's one dependency

    async def list_line_cutoffs(self, request: ListLineCutoffsRequest) -> ListLineCutoffsResponse:
        return await self._rpcs.list_line_cutoffs(request)

    async def record_line_cutoffs(self, request: RecordLineCutoffsRequest) -> RecordLineCutoffsResponse:
        return await self._rpcs.record_line_cutoffs(request)


async def _settle_forks(graph: Neo4jRepository, work: Path, *, shallow: bool = False) -> None:
    result = BranchSyncResult()
    await settle_line_cutoffs(
        _Stub(graph), PID, RepoToSync(name="", repo_id=REPO), result,  # type: ignore[arg-type]
        Clone(work, shallow=shallow, beat=lambda _what: None),
    )
    assert result.errors == []


async def _settle_points(graph: Neo4jRepository, *, grace_passed: bool = True) -> None:
    """The points the sweep gives anchors: a write with no reading of its tree gets its observation once the
    reading can no longer arrive."""
    now = datetime.now(UTC) + (timedelta(hours=1) if grace_passed else timedelta())
    await settle_anchor_points(graph, project_id=PID, repo_id=REPO, now=now)


async def _write(graph: Neo4jRepository, title: str, branch: str = "main") -> str:
    written = await create_knowledge(
        graph, PID, "note", title, f"{title} — body", author_ids=[AUTHOR],
        anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha="")],
    )
    assert isinstance(written, dict) and written.get("fqn"), written
    return str(written["fqn"])


async def _titles(graph: Neo4jRepository, branch: str, base: str = "") -> set[str]:
    """What a reader on ``branch``, standing on ``base``, lists — the listing a client calls, its line one value."""
    listed = await list_knowledge_titles(
        graph, ListingAsk(project_id=PID, line=_line(branch, base), apply_branch_scope=True),
    )
    return {entry["title"] for entry in listed["entries"]}


def _line(branch: str, base: str = "") -> visibility.ReaderLine:
    return visibility.ReaderLine(branch=branch, repo_id=REPO, base=base)


async def _scope(graph: Neo4jRepository, branch: str, base: str = "") -> visibility.ReadScope:
    return await visibility.read_scope(graph, project_id=PID, line=_line(branch, base))


async def _main_moves_on_after_x(graph: Neo4jRepository, work: Path) -> dict[str, str]:
    """``main`` observed at c1, ``x`` cut there; an entry on ``main`` before, then ``main`` observed at c2 and an
    entry after. Returns the commits."""
    c1 = _commit(work, "c1")
    await _sweep(graph, c1)
    _git(work, "checkout", "-q", "-b", "x", c1)
    x1 = _commit(work, "x1")
    _git(work, "checkout", "-q", "main")
    await _sweep(graph, c1, _branch("x", x1))
    old_entry = await _write(graph, "before the fork")
    c2 = _commit(work, "c2")
    await _sweep(graph, c2, _branch("x", x1))
    await _write(graph, "after the fork")
    await _settle_points(graph)
    return {"c1": c1, "c2": c2, "x1": x1, "old_entry": old_entry}


class TestAnAncestorIsReadAsOfTheFork:
    @pytest.mark.parametrize("legacy", [False, True])
    async def test_project_knowledge_is_shared_across_the_fork(
        self, graph: Neo4jRepository, tmp_path: Path, legacy: bool,
    ) -> None:
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)
        layer = EntryLayer(line_unmeasured="no working tree")
        project = await create_knowledge(
            graph, PID, "note", "project plan", "original plan", affected_patterns=[], layer=layer,
        )
        code = await create_knowledge(
            graph, PID, "note", "about code", "describes the code", affected_patterns=[], layer=layer,
            citation=Citation(paths=["c2"]),
        )
        if legacy:
            await graph.query(
                "MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns REMOVE k.project_knowledge",
                fqns=[project["fqn"], code["fqn"]],
            )
        await _settle_points(graph)
        await _settle_forks(graph, work)

        assert await _titles(graph, "x") == {"before the fork", "project plan"}
        assert await _titles(graph, "main") == {"before the fork", "after the fork", "project plan", "about code"}
        changed = await update_knowledge(
            graph, PID, project["fqn"], title="edited project plan", content="shared edit",
            writer=visibility.WriterLine(branch="x", repo_id=REPO),
        )
        assert changed.get("fqn") == project["fqn"], changed
        for line in (visibility.NO_LINE, _line("x")):
            listed = await list_knowledge_titles(graph, ListingAsk(project_id=PID, line=line, apply_branch_scope=True))
            plan = next(entry for entry in listed["entries"] if entry["fqn"] == project["fqn"])
            assert plan["title"] == "edited project plan"
            assert plan["content_hash"] == changed["content_hash"]

        moved = await move_knowledge(graph, PID, project["fqn"], MoveAsk(
            [BranchAnchor(repo_id=REPO, branch="main", commit_sha="")], AUTHOR, caller_may_move_any=True,
        ))
        assert moved["moved"], moved
        assert await _titles(graph, "x") == {"before the fork"}

    async def test_an_entry_written_on_main_after_the_fork_is_not_seen_until_the_branch_takes_main(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Scenario 1 of ADR-233: cut on Monday, written on main on Tuesday — not seen until rebase."""
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)
        await _settle_forks(graph, work)

        assert await _titles(graph, "x") == {"before the fork"}
        assert await _titles(graph, "main") == {"before the fork", "after the fork"}, "main has no cutoff"
        assert (await _scope(graph, "x")).cutoff_unknown == ""

        _git(work, "checkout", "-q", "x")
        _git(work, "rebase", "-q", "main")
        rebased = _git(work, "rev-parse", "HEAD")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, _git(work, "rev-parse", "main"), _branch("x", rebased))
        await _settle_forks(graph, work)

        assert await _titles(graph, "x") == {"before the fork", "after the fork"}, "after the rebase x sees it"

    async def test_knowledge_from_before_the_release_is_seen_by_every_branch(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Scenario 5: an anchor written before points existed is observation 0."""
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)
        legacy = await _write(graph, "from before the release")
        await graph.query(
            "MATCH (:KnowledgeEntry {fqn: $fqn})-[a:ANCHORED_IN]->() "
            "REMOVE a.written_seq, a.written_at, a.point_seq, a.point_sha",
            fqn=legacy,
        )
        await _settle_points(graph)
        await _settle_forks(graph, work)

        assert await _titles(graph, "x") == {"before the fork", "from before the release"}

    async def test_an_entry_in_the_push_that_brought_the_fork_is_not_seen_when_the_fork_is_not_its_tip(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """main observed at c1, then at c3 (c2 and c3 in one push); x cut at c2. An entry of observation 2 may
        describe c3, which x does not hold; one of observation 1 is before c2."""
        work = _repo(tmp_path)
        c1 = _commit(work, "c1")
        await _sweep(graph, c1)
        await _write(graph, "observation one")
        c2 = _commit(work, "c2")
        c3 = _commit(work, "c3")
        await _sweep(graph, c3)
        await _write(graph, "observation two")
        _git(work, "checkout", "-q", "-b", "x", c2)
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c3, _branch("x", x1))
        await _settle_points(graph)
        await _settle_forks(graph, work)

        scope = await _scope(graph, "x")
        assert list(scope.cutoffs.values()) == [{"seq": 2, "tip": False}]
        assert await _titles(graph, "x") == {"observation one"}

    async def test_an_entry_in_the_observation_whose_tip_is_the_fork_is_seen(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c1 = _commit(work, "c1")
        await _sweep(graph, c1)
        await _write(graph, "at the fork")
        _git(work, "checkout", "-q", "-b", "x", c1)
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c1, _branch("x", x1))
        await _settle_points(graph)
        await _settle_forks(graph, work)

        assert list((await _scope(graph, "x")).cutoffs.values()) == [{"seq": 1, "tip": True}]
        assert await _titles(graph, "x") == {"at the fork"}

    async def test_an_ancestor_s_anchor_with_no_point_yet_is_seen_by_its_own_line_only(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)
        _git(work, "checkout", "-q", "x")
        _git(work, "rebase", "-q", "main")
        rebased = _git(work, "rev-parse", "HEAD")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, _git(work, "rev-parse", "main"), _branch("x", rebased))
        await _write(graph, "just written")
        await _settle_points(graph, grace_passed=False)
        await _settle_forks(graph, work)

        assert "just written" in await _titles(graph, "main")
        assert "just written" not in await _titles(graph, "x")
        assert "after the fork" in await _titles(graph, "x"), "control: the fork is current"

    async def test_a_writer_on_the_branch_may_not_change_what_it_does_not_see(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)
        await _settle_forks(graph, work)
        rows = await graph.query(
            "MATCH (k:KnowledgeEntry {project_id: $pid}) RETURN k.fqn AS fqn, k.title AS title", pid=PID,
        )
        by_title = {row["title"]: row["fqn"] for row in rows}

        unseen = await visibility.unseen_by_writer(
            graph, project_id=PID, line=visibility.WriterLine(branch="x", repo_id=REPO),
            fqns=list(by_title.values()),
        )

        assert [entry.fqn for entry in unseen] == [by_title["after the fork"]]


class TestALineMergedIntoAnAncestor:
    async def test_counts_only_when_the_merge_came_before_the_fork(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """n merged into main, then x cut, then m merged into main: x holds n's work and not m's."""
        work = _repo(tmp_path)
        c0 = _commit(work, "c0")
        await _sweep(graph, c0)
        for name in ("n", "m"):
            _git(work, "checkout", "-q", "-b", name, c0)
            _commit(work, f"{name}1")
        tips = {name: _git(work, "rev-parse", name) for name in ("n", "m")}
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c0, _branch("n", tips["n"]), _branch("m", tips["m"]))
        await _write(graph, "written on n", branch="n")
        await _write(graph, "written on m", branch="m")
        _git(work, "merge", "-q", "--no-ff", "--no-edit", "n")
        took_n = _git(work, "rev-parse", "HEAD")
        await _sweep(
            graph, took_n, _branch("n", tips["n"]), _branch("m", tips["m"]),
            merges=(MergeSpec(source="n", target="main"),),
        )
        _git(work, "checkout", "-q", "-b", "x", took_n)
        x1 = _commit(work, "x1")
        _git(work, "checkout", "-q", "main")
        _git(work, "merge", "-q", "--no-ff", "--no-edit", "m")
        took_m = _git(work, "rev-parse", "HEAD")
        await _sweep(
            graph, took_m, _branch("n", tips["n"]), _branch("m", tips["m"]), _branch("x", x1),
            merges=(MergeSpec(source="n", target="main"), MergeSpec(source="m", target="main")),
        )
        await _settle_points(graph)
        await _settle_forks(graph, work)

        assert await _titles(graph, "main") == {"written on n", "written on m"}
        assert await _titles(graph, "x") == {"written on n"}
        scope = await _scope(graph, "x")
        assert branch_fqn(PID, REPO, "m") not in scope.branch_fqns
        assert branch_fqn(PID, REPO, "n") in scope.branch_fqns


class TestAForkNotKnownReadsAsBefore:
    async def test_no_fork_recorded_yet_shows_the_ancestor_whole_and_says_why(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)

        assert await _titles(graph, "x") == {"before the fork", "after the fork"}
        assert "no fork with main has been recorded yet" in (await _scope(graph, "x")).cutoff_unknown

    async def test_a_fork_recorded_before_the_branch_moved_is_not_used(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        commits = await _main_moves_on_after_x(graph, work)
        await _settle_forks(graph, work)
        _git(work, "checkout", "-q", "x")
        _git(work, "reset", "-q", "--hard", commits["c2"])
        x2 = _commit(work, "x2")
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, commits["c2"], _branch("x", x2))

        assert await _titles(graph, "x") == {"before the fork", "after the fork"}
        assert "recorded before the branch moved" in (await _scope(graph, "x")).cutoff_unknown


class TestTheListingSaysWhenALineIsReadWhole:
    async def test_a_fork_not_known_is_named_on_the_listing_and_a_known_one_is_not(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The reader's view is wider than its commit when a fork is not known — the listing a client reads says
        why, as it says what branch scope hides (BR-3.3c-2c)."""
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)

        unknown = await _listing(graph, "x")
        assert "no fork with main has been recorded yet" in unknown["cutoff_unknown"]
        assert {e["title"] for e in unknown["entries"]} == {"before the fork", "after the fork"}

        await _settle_forks(graph, work)
        known = await _listing(graph, "x")
        assert known["cutoff_unknown"] == ""
        assert {e["title"] for e in known["entries"]} == {"before the fork"}


async def _listing(graph: Neo4jRepository, branch: str) -> dict[str, Any]:
    listed = await list_knowledge(graph, PID, line=_line(branch), apply_branch_scope=True)
    assert isinstance(listed, dict), listed
    return listed


async def _questions(graph: Neo4jRepository) -> list[str]:
    rows = await graph.query("MATCH (:Branch)-[:ASKED_BASE]->(q:LineBase) RETURN q.sha AS sha")
    return [str(row["sha"]) for row in rows]


class TestTheReaderSBaseCutsTheDefaultLine:
    """The reader measures ``merge-base(HEAD, main)`` in its tree and sends it (ADR-233 BR-D2, scenario 6)."""

    async def test_a_branch_rebased_and_not_pushed_reads_main_as_of_its_base(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """The stored fork is where x was pushed (c1); the tree has taken main since (c2)."""
        work = _repo(tmp_path)
        commits = await _main_moves_on_after_x(graph, work)
        await _settle_forks(graph, work)

        assert await _titles(graph, "x") == {"before the fork"}, "control: the stored fork alone"
        assert await _titles(graph, "x", base=commits["c2"]) == {"before the fork", "after the fork"}
        assert await _titles(graph, "x", base=commits["c1"]) == {"before the fork"}
        assert (await _scope(graph, "x", base=commits["c2"])).cutoff_unknown == ""

    async def test_a_reader_the_graph_does_not_know_reads_main_as_of_the_commit_it_stands_on(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """Scenario 6: a task's stand on a branch nobody has pushed."""
        work = _repo(tmp_path)
        commits = await _main_moves_on_after_x(graph, work)

        assert await _titles(graph, "stand-unpushed", base=commits["c1"]) == {"before the fork"}
        assert await _titles(graph, "stand-unpushed", base=commits["c2"]) == {"before the fork", "after the fork"}
        assert await _titles(graph, "", base=commits["c1"]) == {"before the fork"}, "a detached HEAD names no branch"
        assert await _titles(graph, "stand-unpushed") == {"before the fork", "after the fork"}, "no base: as before"

    async def test_a_base_not_on_the_journal_reads_main_as_before_until_the_sweep_places_it(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        """main observed at c1, then at c3: c2 is in no observation. The read leaves the question; the sweep
        answers it with git — observation 2, not its tip."""
        work = _repo(tmp_path)
        c1 = _commit(work, "c1")
        await _sweep(graph, c1)
        await _write(graph, "observation one")
        c2 = _commit(work, "c2")
        c3 = _commit(work, "c3")
        await _sweep(graph, c3)
        await _write(graph, "observation two")
        await _settle_points(graph)

        assert await _titles(graph, "stand", base=c2) == {"observation one", "observation two"}
        assert "has not placed" in (await _scope(graph, "stand", base=c2)).cutoff_unknown
        assert await _questions(graph) == [c2]

        await _settle_forks(graph, work)

        assert await _titles(graph, "stand", base=c2) == {"observation one"}
        assert await _questions(graph) == [c2], "one question per base"

    async def test_a_merge_into_main_after_the_base_is_not_seen(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        c0 = _commit(work, "c0")
        await _sweep(graph, c0)
        for name in ("n", "m"):
            _git(work, "checkout", "-q", "-b", name, c0)
            _commit(work, f"{name}1")
        tips = {name: _git(work, "rev-parse", name) for name in ("n", "m")}
        _git(work, "checkout", "-q", "main")
        await _sweep(graph, c0, _branch("n", tips["n"]), _branch("m", tips["m"]))
        await _write(graph, "written on n", branch="n")
        await _write(graph, "written on m", branch="m")
        _git(work, "merge", "-q", "--no-ff", "--no-edit", "n")
        took_n = _git(work, "rev-parse", "HEAD")
        await _sweep(
            graph, took_n, _branch("n", tips["n"]), _branch("m", tips["m"]),
            merges=(MergeSpec(source="n", target="main"),),
        )
        _git(work, "merge", "-q", "--no-ff", "--no-edit", "m")
        took_m = _git(work, "rev-parse", "HEAD")
        await _sweep(
            graph, took_m, _branch("n", tips["n"]), _branch("m", tips["m"]),
            merges=(MergeSpec(source="n", target="main"), MergeSpec(source="m", target="main")),
        )
        await _settle_points(graph)
        await _settle_forks(graph, work)

        assert await _titles(graph, "stand", base=took_n) == {"written on n"}
        assert await _titles(graph, "stand", base=took_m) == {"written on n", "written on m"}

    async def test_the_reader_on_main_reads_its_own_line_whole_whatever_its_base(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        commits = await _main_moves_on_after_x(graph, work)
        await _settle_forks(graph, work)

        assert await _titles(graph, "main", base=commits["c1"]) == {"before the fork", "after the fork"}
        assert await _questions(graph) == [], "its own line is not cut, so nothing is asked"

    async def test_a_base_that_is_not_a_sha_reads_main_as_before_and_says_so(
        self, graph: Neo4jRepository, tmp_path: Path,
    ) -> None:
        work = _repo(tmp_path)
        await _main_moves_on_after_x(graph, work)

        assert await _titles(graph, "stand", base="HEAD~1") == {"before the fork", "after the fork"}
        assert "not a full commit sha" in (await _scope(graph, "stand", base="HEAD~1")).cutoff_unknown


async def test_a_shallow_refresh_preserves_and_recovers_the_readers_fork(
    graph: Neo4jRepository, tmp_path: Path,
) -> None:
    work = _repo(tmp_path)
    commits = await _main_moves_on_after_x(graph, work)
    _git(work, "branch", "sibling", commits["c1"])
    await _settle_forks(graph, work)
    _commit(work, "new-main")
    newer = _git(work, "rev-parse", "HEAD")
    await _sweep(graph, newer, _branch("x", commits["x1"]), _branch("sibling", commits["c1"]))
    await _write(graph, "sibling only", branch="sibling")
    changed = await update_knowledge(
        graph, PID, commits["old_entry"], content="new text on main",
        author_ids=[AUTHOR], writer=visibility.WriterLine(branch="main", repo_id=REPO),
    )
    assert changed.get("fqn") == commits["old_entry"], changed
    await _settle_points(graph)
    clone = tmp_path / "shallow"
    _git(work, "clone", "--depth=1", "--no-single-branch", work.as_uri(), str(clone))
    with pytest.raises(subprocess.CalledProcessError) as missing:
        _git(clone, "merge-base", "origin/main", "origin/x")
    assert missing.value.returncode == 1

    await _settle_forks(graph, clone, shallow=True)
    assert await _titles(graph, "x") == {"before the fork"}
    assert await _titles(graph, "x", commits["c1"]) == {"before the fork"}
    assert "shallow history:" in (await _scope(graph, "x")).cutoff_unknown
    old_text = await get_knowledge(graph, PID, commits["old_entry"], line=_line("x"))
    main_text = await get_knowledge(graph, PID, commits["old_entry"], line=_line("main"))
    assert old_text["content"] == "before the fork — body"
    assert main_text["content"] == "new text on main"

    # Recreate an older unknown answer from exactly the same shallow tips.
    await graph.query("MATCH (:Branch {name: 'x'})-[f:FORKED_AT]->() DELETE f")
    reachability_cache.clear()
    await _settle_forks(graph, clone, shallow=True)
    assert (await _scope(graph, "x")).cutoff_unknown

    assert not await deepen_managed_clone(clone, HistoryFetch(["main", "x"], "", ""))
    assert _git(clone, "merge-base", "origin/main", "origin/x") == commits["c1"]
    await _settle_forks(graph, clone)
    assert await _titles(graph, "x") == {"before the fork"}

    next_tip = _commit(work, "another-main")
    outcome = await populate_remote_branches(clone, git_username="", git_token="", depth=1)
    assert not outcome.failures
    assert _git(clone, "rev-parse", "origin/main") == next_tip
    assert _git(clone, "merge-base", "origin/main", "origin/x") == commits["c1"]
    await _sweep(graph, next_tip, _branch("x", commits["x1"]), _branch("sibling", commits["c1"]))
    await _settle_forks(graph, clone)
    assert not (await _scope(graph, "x")).cutoff_unknown
    assert await _titles(graph, "x") == {"before the fork"}

    _git(work, "checkout", "-q", "x")
    _git(work, "merge", "--no-edit", "main")
    await _sweep(graph, _git(work, "rev-parse", "main"), _branch("x", _git(work, "rev-parse", "x")))
    await _settle_forks(graph, work)
    assert await _titles(graph, "x") == {"before the fork", "after the fork"}
    current = await get_knowledge(graph, PID, commits["old_entry"], line=_line("x"))
    assert current["content"] == "new text on main"


async def test_measured_base_still_places_a_branch_whose_parent_is_unknown(
    graph: Neo4jRepository, tmp_path: Path,
) -> None:
    work = _repo(tmp_path)
    commits = await _main_moves_on_after_x(graph, work)
    stub = _Stub(graph)
    request = SyncBranchesRequest(
        project_id=PID, repo_id=REPO, branches=[
            WireBranchSpec(name="main", is_default=True, tip_sha=commits["c2"], status="active"),
            WireBranchSpec(name="x", tip_sha=commits["x1"], status="active",
                           parent_unknown="shallow history: git could not establish the parent"),
        ],
    )
    await stub._rpcs.sync_branches(request)  # noqa: SLF001 — the stub owns the real graph servicer
    assert await _titles(graph, "x") == set()
    assert "shallow history:" in (await _scope(graph, "x")).cutoff_unknown
    assert await _titles(graph, "x", commits["c1"]) == {"before the fork"}


async def test_reusing_a_deleted_branch_name_invalidates_its_previous_fork(
    graph: Neo4jRepository, tmp_path: Path,
) -> None:
    work = _repo(tmp_path)
    commits = await _main_moves_on_after_x(graph, work)
    await _settle_forks(graph, work)
    assert await _titles(graph, "x") == {"before the fork"}

    await _sweep(graph, commits["c2"])
    await _sweep(graph, commits["c2"], _branch("x", commits["x1"]))
    scope = await _scope(graph, "x")
    assert scope.cutoff_unknown
    assert not scope.cutoffs

    await _settle_forks(graph, work)
    assert await _titles(graph, "x") == {"before the fork"}
