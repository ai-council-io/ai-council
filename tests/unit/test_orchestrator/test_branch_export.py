"""Exporting a branch tree for its overlay recompute (ADR-061 B4.4).

The orchestrator does this, not the analysis worker: it holds the clone and
mounts ``/clones`` read-write, while the worker mounts it read-only.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.analysis_contract import OVERLAY_PATHS_SUFFIX, write_overlay_paths
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import (
    OverlayPlan,
    RepoToSync,
    cleanup_branch_export,
    export_branch_tree,
)

PID = "11111111-1111-1111-1111-111111111111"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(mod.settings, "clones_dir", root, raising=False)
    # The room check reads this machine's disk; its own tests live in
    # test_an_overlay_export_leaves_room_for_the_databases.py, and these must not depend on it.
    monkeypatch.setattr(mod.settings, "branch_overlay_min_free_gib", 0.0, raising=False)
    return root


@pytest.fixture
def repo(clones: Path) -> Path:
    """A real repository with a branch that is NOT checked out."""
    repo_dir = clones / PID / "app"
    repo_dir.mkdir(parents=True)
    _git(repo_dir, "init", "-q", "-b", "main")
    _git(repo_dir, "config", "user.email", "t@e.com")
    _git(repo_dir, "config", "user.name", "T")
    (repo_dir / "base.txt").write_text("base")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "base")
    _git(repo_dir, "checkout", "-q", "-b", "feat/x")
    (repo_dir / "only-on-branch.txt").write_text("x")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "work")
    _git(repo_dir, "checkout", "-q", "main")
    return repo_dir


def _repos() -> list[RepoToSync]:
    return [RepoToSync(repo_id="r1", name="app", default_branch="main")]


def _plan(repo: Path) -> OverlayPlan:
    tip = _git(repo, "rev-parse", "feat/x")
    return OverlayPlan(
        repo_id="r1", branch="feat/x", keep=["only-on-branch.txt"],
        rescan=["only-on-branch.txt"], tip=tip,
    )


@pytest.mark.asyncio
class TestExport:
    async def test_the_branch_tree_lands_on_the_shared_volume(
        self, repo: Path,
    ) -> None:
        path = await export_branch_tree(PID, _repos(), _plan(repo))

        assert path
        # Under the repository's own name, not at the root: the base graph is
        # analysed from the PROJECT root where each repository is a subdirectory,
        # so an export that lands flat produces overlay paths short by exactly
        # that segment (D2). The worker still aims at `path`; the shape of what
        # it walks is what changed.
        assert (Path(path) / "app" / "only-on-branch.txt").exists()

    async def test_the_clone_is_left_on_its_own_branch(self, repo: Path) -> None:
        """Analysis reads this clone continuously; a checkout here would race
        it for the working tree."""
        await export_branch_tree(PID, _repos(), _plan(repo))

        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
        assert not (repo / "only-on-branch.txt").exists()

    async def test_it_exports_the_planned_commit_not_the_current_ref(
        self, repo: Path,
    ) -> None:
        """A push landing between plan and export would otherwise get a tree
        analysed under a commit whose changes were never scanned — and then
        stamped as the watermark."""
        plan = _plan(repo)
        _git(repo, "checkout", "-q", "feat/x")
        (repo / "later.txt").write_text("later")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "later")
        _git(repo, "checkout", "-q", "main")

        path = await export_branch_tree(PID, _repos(), plan)

        assert not (Path(path) / "app" / "later.txt").exists()

    async def test_a_stale_export_does_not_blend_into_the_new_one(
        self, repo: Path,
    ) -> None:
        """A leftover from an interrupted run would make the analysis describe a
        tree that never existed on the branch."""
        plan = _plan(repo)
        first = Path(await export_branch_tree(PID, _repos(), plan))
        (first / "app" / "leftover.txt").write_text("junk")

        second = Path(await export_branch_tree(PID, _repos(), plan))

        assert not (second / "app" / "leftover.txt").exists()

    async def test_an_unknown_repository_exports_nothing(self, repo: Path) -> None:
        plan = _plan(repo)
        plan.repo_id = "does-not-exist"

        assert await export_branch_tree(PID, _repos(), plan) == ""

    async def test_a_commit_that_no_longer_exists_exports_nothing(
        self, repo: Path,
    ) -> None:
        """Force-push between plan and export. Returning a path to an empty
        directory would read as a branch that deleted every file."""
        plan = _plan(repo)
        plan.tip = "0" * 40

        assert await export_branch_tree(PID, _repos(), plan) == ""

    async def test_a_branch_name_with_a_slash_stays_one_directory(
        self, repo: Path,
    ) -> None:
        """``feat/x`` is a legal branch name and an illegal path segment. Left
        alone it nests a directory the cleanup would never find again."""
        path = await export_branch_tree(PID, _repos(), _plan(repo))

        assert Path(path).name == "feat-x"


@pytest.mark.asyncio
class TestCleanup:
    async def test_the_export_is_removed(self, repo: Path) -> None:
        path = await export_branch_tree(PID, _repos(), _plan(repo))

        await cleanup_branch_export(path)

        assert not Path(path).exists()

    async def test_it_refuses_a_path_outside_the_export_area(
        self, repo: Path, clones: Path,
    ) -> None:
        """A bad path string must never let a cleanup delete a live clone."""
        await cleanup_branch_export(str(repo))

        assert repo.exists()
        assert (repo / "base.txt").exists()

    async def test_an_empty_path_is_not_an_error(self) -> None:
        await cleanup_branch_export("")

    async def test_the_plan_s_paths_file_goes_with_the_export(self, repo: Path) -> None:
        """The plan leaves its lists beside the export; nothing else would ever remove them."""
        path = await export_branch_tree(PID, _repos(), _plan(repo))
        paths_file = Path(path + OVERLAY_PATHS_SUFFIX)
        write_overlay_paths(paths_file, keep=["a.py"], rescan=["a.py"])

        await cleanup_branch_export(path)

        assert not paths_file.exists()

    async def test_an_export_that_produced_nothing_takes_the_paths_file_too(
        self, repo: Path,
    ) -> None:
        """No recompute follows an empty export, so no cleanup does either."""
        plan = _plan(repo)
        plan.tip = "0" * 40
        paths_file = mod._paths_file(PID, plan.repo_id, plan.branch)  # noqa: SLF001
        write_overlay_paths(paths_file, keep=["a.py"], rescan=["a.py"])

        assert await export_branch_tree(PID, _repos(), plan) == ""
        assert not paths_file.exists()


@pytest.mark.asyncio
class TestTheExportCarriesTheRepositorySegment:
    """D2: the overlay's paths were short by the repository directory name.

    The base graph is analysed from the PROJECT root, where each repository is a
    subdirectory, so a base file is ``app/src/x.py``. A branch overlay was
    analysed from the exported REPOSITORY tree, so the same file was ``src/x.py``
    — one segment short, measured at 95% alignment after removing exactly one
    segment. The layered read strips only the scope prefix, so the two never
    matched and the layering degraded into concatenation.

    The fix is on the WRITE side and it is the walk ROOT, not any path rewrite:
    export into a subdirectory named after the repository and let the worker keep
    aiming where it already aims.
    """

    async def test_the_tree_lands_under_the_repository_name(
        self, repo: Path,
    ) -> None:
        """The discriminating assertion: the returned path is the CONTAINER.

        A version that exports flat returns a directory whose walk yields
        `only-on-branch.txt`; this one yields `app/only-on-branch.txt`, which is
        the shape the base already has.
        """
        path = Path(await export_branch_tree(PID, _repos(), _plan(repo)))

        assert (path / "app" / "only-on-branch.txt").exists()
        assert not (path / "only-on-branch.txt").exists(), (
            "the tree landed flat — overlay paths will be one segment short"
        )

    async def test_a_repository_with_no_name_exports_flat(
        self, clones: Path,
    ) -> None:
        """The control, and it is not a formality.

        An empty ``name`` is the pre-ADR-046 single-repo layout, where the
        repository IS the project root and the BASE carries no repository
        segment either. Prefixing there would introduce the very mismatch this
        change removes, pointing the other way — so the condition is the one the
        agent's tar already uses: ``f"{name}/{rel}" if name else rel``.

        Built as its own repository rather than reusing the named fixture: the
        legacy layout is a different tree, and reusing the other one would test
        a shape that does not occur.
        """
        legacy = clones / PID
        legacy.mkdir(parents=True, exist_ok=True)
        _git(legacy, "init", "-q", "-b", "main")
        _git(legacy, "config", "user.email", "t@e.com")
        _git(legacy, "config", "user.name", "T")
        (legacy / "base.txt").write_text("base")
        _git(legacy, "add", "-A")
        _git(legacy, "commit", "-q", "-m", "base")
        _git(legacy, "checkout", "-q", "-b", "feat/x")
        (legacy / "only-on-branch.txt").write_text("x")
        _git(legacy, "add", "-A")
        _git(legacy, "commit", "-q", "-m", "work")
        _git(legacy, "checkout", "-q", "main")

        repos = [RepoToSync(repo_id="r1", name="", default_branch="main")]
        plan = OverlayPlan(
            repo_id="r1", branch="feat/x", keep=["only-on-branch.txt"],
            rescan=["only-on-branch.txt"],
            tip=_git(legacy, "rev-parse", "feat/x"),
        )

        path = Path(await export_branch_tree(PID, repos, plan))

        assert (path / "only-on-branch.txt").exists(), (
            "an unnamed repository gained a segment the base does not have"
        )
