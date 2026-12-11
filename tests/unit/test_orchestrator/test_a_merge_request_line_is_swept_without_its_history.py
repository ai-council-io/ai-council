"""A merge request's line is WRITTEN by the sweep, and asked nothing about its history (ADR-181).

The merge-request mirror keeps the heads of merge requests opened from forks under
``refs/council/merge-requests/<line>``, and ``list_branches`` reports them with their number. The
sweep writes each one as a branch — and that is all it does with them:

* **its parent is a fact, not a guess** — the merge request's target, from the mirror's record
  (``parent_inferred=false``); a line the record does not know gets the default branch, and says
  it is a guess;
* **no history pass reads it.** It is not ranked, is no candidate parent for another branch, and
  no merge is looked for on it: the mirror fetched it at ``--depth=1``, so its one commit is a
  shallow boundary a history pass would read as a whole tree of new work every hour, and the
  forge — not git — says what became of a merge request. (The git-merge pass is not tested here:
  it asks git about ``refs/heads`` and ``refs/remotes`` only, so a line never reached it even
  before the lines were split off — a test of it could not go red. The content pass and the
  vanished-branch rescue did read lines, and those are the ones held below.)
* **only its own mirror calls it closed** — a forge repository whose clone has no merge-request
  record sends the reason, and graph-service defers the deletion of every line; what the mirror
  listed and could not fetch travels as ``unmirrored``.

git is real; only the ranking and graph-service are doubled (``branch_sweep_repo``). Each
"nothing was read" assertion comes with a control in which the same commits, on an ordinary
branch, ARE read — without it, "the line was left alone" could not be told from "the input was
never one a pass would notice".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.forge.v1 import ForgeMergeRequest, ListMergedMRsResponse
from orchestrator_service.activities import clone_repo
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.clone_repo import MergeRequestHead
from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync

from tests.unit.test_orchestrator.branch_sweep_repo import (
    PID,
    REPO,
    SweepGraph,
    commit,
    git,
    sweeping,
)

_FORGE = RepoToSync(
    name="r", repo_id=REPO, default_branch="main", provider="github", provider_repo_id="o/r",
)


@pytest.fixture
def clones(tmp_path: Path) -> Path:
    """``main``, ``release/26`` cut from it, ``feat/x`` cut from ``main``'s tip."""
    root = tmp_path / "clones"
    repo = root / PID / "r"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "base.txt", "base")
    git(repo, "checkout", "-q", "-b", "release/26")
    commit(repo, "release.txt", "26")
    git(repo, "checkout", "-q", "main")
    commit(repo, "main.txt", "two")
    git(repo, "checkout", "-q", "-b", "feat/x")
    commit(repo, "x.txt", "x")
    git(repo, "checkout", "-q", "main")
    _record_branch_mirror(repo)
    return root


def _repo(clones: Path) -> Path:
    return clones / PID / "r"


def _record_branch_mirror(repo: Path) -> None:
    """The BRANCH mirror vouches for this clone: every head it listed is here."""
    path = clone_repo._mirror_state_path(repo)
    assert path is not None
    path.write_text(json.dumps({
        "listed_at": "2026-09-28T09:00:00Z", "forge_heads": 3, "absent": [],
    }))


def _fork_commit(repo: Path, number: int, *, base: str, body: str = "") -> str:
    """A commit that exists in the clone only as merge request ``number``'s head."""
    git(repo, "checkout", "-q", "--detach", base)
    commit(repo, f"pr{number}.txt", body or str(number))
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return sha


def _line(repo: Path, number: int, sha: str) -> None:
    git(repo, "update-ref", f"refs/council/merge-requests/pull/{number}", sha)


async def _record_merge_requests(
    repo: Path, *heads: tuple[int, str, str], absent: tuple[int, ...] = (),
) -> None:
    """The mirror's record, written by the mirror's own producer — ``(number, sha, target)``."""
    await clone_repo._record_merge_request_state(
        repo,
        [
            MergeRequestHead(
                line=f"pull/{number}", number=number, head_ref=f"refs/pull/{number}/head",
                head_sha=sha, target_branch=target,
            )
            for number, sha, target in heads
        ] + [
            MergeRequestHead(
                line=f"pull/{number}", number=number, head_ref=f"refs/pull/{number}/head",
                head_sha="f" * 40, target_branch="main",
            )
            for number in absent
        ],
        complete=True,
    )


async def _sweep(
    graph: SweepGraph, clones: Path, repo: RepoToSync = _FORGE, **kw: Any,  # noqa: ANN401
) -> BranchSyncResult:
    """The real sweep; every ranking it asks for is written down in ``graph.ranked``."""
    ranked: list[tuple[str, list[str]]] = []
    with sweeping(graph, clones):
        ranking = mod.rank_parent

        async def _watching(repo_dir: Path, **kwargs: Any) -> Any:  # noqa: ANN401
            ranked.append((
                kwargs["branch"].name, [c.name for c in kwargs.get("candidates") or []],
            ))
            return await ranking(repo_dir, **kwargs)

        with patch.object(mod, "rank_parent", _watching):
            result = await mod.sync_project_branches(PID, [repo], **kw)
    graph.ranked = ranked  # type: ignore[attr-defined]
    return result


def _spec(graph: SweepGraph, name: str) -> Any:  # noqa: ANN401
    [write] = graph.authoritative()
    [spec] = [spec for spec in write.branches if spec.name == name]
    return spec


def _merges(graph: SweepGraph) -> set[tuple[str, str]]:
    return {(merge.source, merge.target) for write in graph.writes for merge in write.merges}


@pytest.mark.asyncio
class TestTheLineIsWrittenWithItsTarget:
    async def test_the_target_is_a_known_parent(self, clones: Path) -> None:
        repo = _repo(clones)
        sha = _fork_commit(repo, 7, base="release/26")
        _line(repo, 7, sha)
        await _record_merge_requests(repo, (7, sha, "release/26"))
        graph = SweepGraph()

        await _sweep(graph, clones)

        spec = _spec(graph, "pull/7")
        assert (spec.tip_sha, spec.parent, spec.parent_inferred, spec.merge_request) == (
            sha, "release/26", False, 7,
        )
        assert (spec.is_default, spec.is_base, spec.status) == (False, False, "active")

    async def test_a_line_the_record_does_not_know_is_parented_on_the_default_as_a_guess(
        self, clones: Path,
    ) -> None:
        repo = _repo(clones)
        sha = _fork_commit(repo, 8, base="main")
        _line(repo, 8, sha)
        await _record_merge_requests(repo)
        graph = SweepGraph()

        await _sweep(graph, clones)

        spec = _spec(graph, "pull/8")
        assert (spec.parent, spec.parent_inferred, spec.merge_request) == ("main", True, 8)

    async def test_a_target_the_clone_does_not_hold_is_not_a_parent(self, clones: Path) -> None:
        """A parent edge to a branch the graph cannot match would be dropped by the writer —
        the line would silently have no parent at all."""
        repo = _repo(clones)
        sha = _fork_commit(repo, 9, base="main")
        _line(repo, 9, sha)
        await _record_merge_requests(repo, (9, sha, "release/99"))
        graph = SweepGraph()

        await _sweep(graph, clones)

        spec = _spec(graph, "pull/9")
        assert (spec.parent, spec.parent_inferred) == ("main", True)


@pytest.mark.asyncio
class TestNoHistoryPassReadsALine:
    async def test_a_line_is_never_ranked_nor_a_candidate(self, clones: Path) -> None:
        repo = _repo(clones)
        sha = _fork_commit(repo, 7, base="main")
        _line(repo, 7, sha)
        await _record_merge_requests(repo, (7, sha, "main"))
        graph = SweepGraph()

        await _sweep(graph, clones)

        ranked: list[tuple[str, list[str]]] = graph.ranked  # type: ignore[attr-defined]
        assert ranked, "the control: the ordinary branches were ranked"
        assert all(name != "pull/7" and "pull/7" not in candidates for name, candidates in ranked)
        assert "pull/7" not in graph.cache.names(PID, REPO)
        assert "feat/x" in graph.cache.names(PID, REPO), "the control: branches are recorded"

    async def test_a_line_squashed_into_the_default_is_not_read_as_a_merge(
        self, clones: Path,
    ) -> None:
        repo = _repo(clones)
        squashed = _fork_commit(repo, 8, base="main", body="squashed work")
        (repo / "pr8.txt").write_text("squashed work")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "squash the fork's work")
        _line(repo, 8, squashed)
        await _record_merge_requests(repo, (8, squashed, "main"))
        graph = SweepGraph()

        await _sweep(graph, clones)

        assert not {pair for pair in _merges(graph) if "pull/8" in pair}

    async def test_the_same_squash_of_a_branch_is_read_as_a_merge(self, clones: Path) -> None:
        """The control: the content pass does see this shape."""
        repo = _repo(clones)
        squashed = _fork_commit(repo, 8, base="main", body="squashed work")
        (repo / "pr8.txt").write_text("squashed work")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "squash the branch's work")
        git(repo, "branch", "pr8", squashed)
        graph = SweepGraph()

        await _sweep(graph, clones)

        assert ("pr8", "main") in _merges(graph)


def _merged_away(repo: Path, name: str) -> str:
    """A commit merged into ``main`` whose ref is gone — what the vanished-branch rescue reads."""
    tip = _fork_commit(repo, 0, base="main", body=name)
    git(repo, "merge", "-q", "--no-ff", "-m", f"merge {name}", tip)
    return tip


@pytest.mark.asyncio
class TestOnlyTheMergeRequestMirrorCallsALineClosed:
    async def test_a_forge_clone_without_a_record_sends_the_reason(self, clones: Path) -> None:
        graph = SweepGraph()

        await _sweep(graph, clones)

        [write] = graph.authoritative()
        assert write.merge_request_lines_unvouched.startswith("no merge-request mirror pass")
        assert write.deletions_deferred == "", "the branch mirror vouches — branches are judged"

    async def test_a_recorded_clone_vouches(self, clones: Path) -> None:
        await _record_merge_requests(_repo(clones))
        graph = SweepGraph()

        await _sweep(graph, clones)

        [write] = graph.authoritative()
        assert write.merge_request_lines_unvouched == ""

    async def test_a_local_repository_has_no_merge_requests_to_vouch_for(
        self, clones: Path,
    ) -> None:
        graph = SweepGraph()

        await _sweep(graph, clones, RepoToSync(name="r", repo_id=REPO, default_branch="main"))

        [write] = graph.authoritative()
        assert write.merge_request_lines_unvouched == ""

    async def test_a_listed_head_the_mirror_could_not_fetch_is_unmirrored(
        self, clones: Path,
    ) -> None:
        await _record_merge_requests(_repo(clones), absent=(9,))
        graph = SweepGraph()

        await _sweep(graph, clones)

        [write] = graph.authoritative()
        assert "pull/9" in write.unmirrored

    async def test_a_vanished_line_is_not_rescued_from_history_and_a_branch_is(
        self, clones: Path,
    ) -> None:
        repo = _repo(clones)
        await _record_merge_requests(repo)
        line_tip = _merged_away(repo, "fork work")
        git(repo, "checkout", "-q", "-b", "merged0", "main")
        commit(repo, "m0.txt", "m0")
        branch_tip = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge merged0", "merged0")
        git(repo, "branch", "-q", "-D", "merged0")
        graph = SweepGraph(known=[
            {"repo_id": REPO, "name": "pull/9", "status": "active", "tip_sha": line_tip,
             "parent": "main", "merge_request": 9},
            {"repo_id": REPO, "name": "merged0", "status": "active", "tip_sha": branch_tip,
             "parent": "main"},
        ])

        await _sweep(graph, clones)

        sources = {source for source, _ in _merges(graph)}
        assert "merged0" in sources, "the control: the rescue reads this shape"
        assert "pull/9" not in sources


@pytest.mark.asyncio
class TestTheForgeNamesAMergedLine:
    async def test_a_merged_fork_is_recorded_on_its_line_not_on_its_branch_name(
        self, clones: Path,
    ) -> None:
        """#52892 was opened from a fork's ``main``: recorded by its branch name, it marked the
        target's OWN main as merged into itself."""
        repo = _repo(clones)
        sha = _fork_commit(repo, 7, base="main")
        _line(repo, 7, sha)
        await _record_merge_requests(repo, (7, sha, "main"))
        graph = SweepGraph()
        graph.merged = [
            ForgeMergeRequest(
                number=7, source_branch="main", target_branch="release/26",
                merge_commit_sha="abc", source_is_fork=True, head_ref="refs/pull/7/head",
                line="pull/7",
            ),
            ForgeMergeRequest(
                number=6, source_branch="feat/x", target_branch="main", merge_commit_sha="def",
                head_ref="refs/pull/6/head", line="feat/x",
            ),
        ]

        await _sweep(graph, clones, owner_user_id="owner-1")

        merges = _merges(graph)
        assert ("pull/7", "release/26") in merges
        assert ("main", "release/26") not in merges
        assert ("feat/x", "main") in merges, "a merge request from the repository keeps its branch"


def test_the_graph_double_answers_merged_merge_requests_with_the_real_message() -> None:
    graph = SweepGraph()
    assert isinstance(graph.merged_response(), ListMergedMRsResponse)
