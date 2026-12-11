"""Tests for ``prepare_project_root`` (M2.1, ADR-046).

Real ``git`` against local ``file://`` upstreams for the forge path (same
approach as ``test_clone_or_pull_activity``); tmp dirs throughout. The pure
helper ``_prepare_project_root`` takes ``clones_dir``/``projects_dir`` as
parameters so no Settings monkeypatching is needed.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest
from orchestrator_service.activities.prepare_project_root import (
    RepoToPrepare,
    _prepare_project_root,
)

_HERMETIC_GIT_ENV: dict[str, str] = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd), capture_output=True, text=True, check=False,
        env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


def _make_upstream(tmp_path: Path, name: str) -> tuple[str, str]:
    """Create a local upstream repo; return ``(file:// url, head sha)``."""
    upstream = tmp_path / f"upstream-{name}"
    upstream.mkdir()
    _run_git(upstream, "init", "--initial-branch=main")
    (upstream / "README.md").write_text(f"# {name}\n")
    _run_git(upstream, "add", "-A")
    _run_git(upstream, "commit", "-m", "init")
    return f"file://{upstream}", _run_git(upstream, "rev-parse", "HEAD")


def _prepare(
    tmp_path: Path,
    repos: list[RepoToPrepare],
    *,
    project_id: str = "proj1",
):
    clones = tmp_path / "clones"
    projects = tmp_path / "projects"
    projects.mkdir(exist_ok=True)
    return asyncio.get_event_loop().run_until_complete(
        _prepare_project_root(
            project_id=project_id,
            repos=repos,
            clones_dir=clones,
            projects_dir=projects,
            depth=0,
        ),
    ), clones / project_id


@pytest.fixture(autouse=True)
def _event_loop_policy():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield
    loop.close()


class TestForgeRepos:
    def test_two_forge_repos_clone_into_subdirs(self, tmp_path: Path) -> None:
        url_a, sha_a = _make_upstream(tmp_path, "api")
        url_b, sha_b = _make_upstream(tmp_path, "web")
        result, root = _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url_a, branch="main"),
            RepoToPrepare(name="web", provider="gitlab", canonical_url=url_b, branch="main"),
        ])
        assert result.error == ""
        assert (root / "api" / ".git").exists()
        assert (root / "web" / ".git").exists()
        assert {r.name: r.head_sha for r in result.repos} == {"api": sha_a, "web": sha_b}

    def test_rerun_is_idempotent_and_advances(self, tmp_path: Path) -> None:
        url, _ = _make_upstream(tmp_path, "api")
        result1, root = _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url, branch="main"),
        ])
        assert result1.error == ""
        # New commit upstream → rerun fetches it.
        upstream = Path(url.removeprefix("file://"))
        (upstream / "new.txt").write_text("x")
        _run_git(upstream, "add", "-A")
        _run_git(upstream, "commit", "-m", "second")
        new_sha = _run_git(upstream, "rev-parse", "HEAD")
        result2, _ = _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url, branch="main"),
        ])
        assert result2.error == ""
        assert result2.repos[0].head_sha == new_sha

    def test_one_repo_failure_fails_whole_result(self, tmp_path: Path) -> None:
        url, _ = _make_upstream(tmp_path, "api")
        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url, branch="main"),
            RepoToPrepare(name="ghost", provider="gitlab",
                          canonical_url=f"file://{tmp_path}/nope", branch="main"),
        ])
        assert "ghost:" in result.error
        # The successful repo is still reported (workflow may log it).
        ok = {r.name: r for r in result.repos}
        assert ok["api"].error == ""
        assert ok["ghost"].error != ""


class TestLocalSymlinks:
    def test_symlink_created_and_idempotent(self, tmp_path: Path) -> None:
        live = tmp_path / "projects" / "my_app"
        live.mkdir(parents=True)
        (live / "main.py").write_text("print()")
        spec = [RepoToPrepare(name="my_app", provider="local", local_path=str(live))]
        result, root = _prepare(tmp_path, spec)
        assert result.error == ""
        link = root / "my_app"
        assert link.is_symlink()
        assert Path(link.readlink()) == live
        assert (link / "main.py").exists()
        # Idempotent rerun keeps the link.
        result2, _ = _prepare(tmp_path, spec)
        assert result2.error == ""
        assert link.is_symlink()

    def test_symlink_repointed_on_target_change(self, tmp_path: Path) -> None:
        old = tmp_path / "projects" / "old"
        new = tmp_path / "projects" / "new"
        old.mkdir(parents=True)
        new.mkdir(parents=True)
        _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="local", local_path=str(old)),
        ])
        result, root = _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="local", local_path=str(new)),
        ])
        assert result.error == ""
        assert Path((root / "app").readlink()) == new

    def test_missing_target_is_error(self, tmp_path: Path) -> None:
        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="gone", provider="local",
                          local_path=str(tmp_path / "projects" / "gone")),
        ])
        assert "does not exist" in result.error

    def test_relative_or_dotdot_target_rejected(self, tmp_path: Path) -> None:
        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="bad", provider="local", local_path="../../etc"),
        ])
        assert "absolute path" in result.error

    def test_real_dir_in_slot_is_reclaimed_for_the_symlink(
        self, tmp_path: Path,
    ) -> None:
        # A real directory in the slot is Council debris — the forge clone
        # left behind when the repository switched provider to ``local``.
        # Operator content lives in ``projects_dir``, never under ``/clones``,
        # so reclaim the slot instead of failing the project forever.
        live = tmp_path / "projects" / "app"
        live.mkdir(parents=True)
        (live / "main.py").write_text("print()")
        clones = tmp_path / "clones"
        stale_clone = clones / "proj1" / "app"
        stale_clone.mkdir(parents=True)
        (stale_clone / "stale.py").write_text("from the old forge clone")

        result, root = _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="local", local_path=str(live)),
        ])

        assert result.error == ""
        link = root / "app"
        assert link.is_symlink()
        assert Path(link.readlink()) == live
        assert (link / "main.py").exists()
        # The live tree is untouched — we removed the clone, not the target.
        assert not (live / "stale.py").exists()

    def test_unreclaimable_slot_returns_error_never_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # _reclaim_path is best-effort (rmtree ignore_errors, OSError logged):
        # it can leave the slot occupied (EBUSY on a mount point, immutable
        # file, NFS ESTALE). The activity's contract is errors-as-data — it
        # must return the failure, not raise it out of the Temporal activity.
        from orchestrator_service.activities import prepare_project_root as mod

        live = tmp_path / "projects" / "app"
        live.mkdir(parents=True)
        (tmp_path / "clones" / "proj1" / "app").mkdir(parents=True)
        monkeypatch.setattr(mod, "_reclaim_path", lambda _p: None)  # reclaim fails

        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="local", local_path=str(live)),
        ])

        assert "app:" in result.error
        assert "symlink" in result.error.lower()

    def test_invalid_target_does_not_destroy_the_existing_slot(
        self, tmp_path: Path,
    ) -> None:
        # Validation must precede the destructive step: a mistyped or
        # temporarily-unmounted local_path must not cost us the clone that is
        # sitting in the slot (it would have to be re-cloned for nothing).
        clones = tmp_path / "clones"
        stale_clone = clones / "proj1" / "app"
        stale_clone.mkdir(parents=True)
        (stale_clone / "keep.py").write_text("still here")

        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="local",
                          local_path=str(tmp_path / "projects" / "typo")),
        ])

        assert "does not exist" in result.error
        assert (stale_clone / "keep.py").read_text() == "still here"


class TestCleanupAndValidation:
    def test_stale_entries_removed_root_allow_list_kept(self, tmp_path: Path) -> None:
        url, _ = _make_upstream(tmp_path, "api")
        # First run with two entries.
        live = tmp_path / "projects" / "web"
        live.mkdir(parents=True)
        # Canary in the operator's LIVE tree: dropping the local repo makes the
        # cleanup meet a symlink pointing into projects_dir — the one routine
        # flow where a followed link would delete the operator's work. Note
        # `Path.exists()` follows symlinks, so asserting the slot is gone can
        # NOT catch that: a dangling link (target destroyed, link left) reports
        # False too. The canary is what distinguishes the two.
        (live / "operator_data.py").write_text("must survive the drop\n")
        _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url, branch="main"),
            RepoToPrepare(name="web", provider="local", local_path=str(live)),
        ])
        root = tmp_path / "clones" / "proj1"
        # The root's allow-list: generated intro files + the root-level
        # .smellignore that L8 reads (file_discovery.load_smellignore_set).
        (root / ".smellignore").write_text("*.generated.py\n")
        # Debris: a plain file at the root belongs to no repository, and the
        # analysis walk WOULD index it (file_discovery._walk_files collects
        # files sitting directly in the walk root).
        (root / "LICENSE").write_text("legacy single-repo leftover")

        # Second run drops "web" → its symlink vanishes; debris goes with it.
        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url, branch="main"),
        ])

        assert result.error == ""
        assert not (root / "web").is_symlink()
        assert not (root / "web").exists()
        # The link was removed — its TARGET was not.
        assert (live / "operator_data.py").read_text() == "must survive the drop\n"
        assert (root / "api" / ".git").exists()
        assert not (root / "LICENSE").exists()
        assert (root / ".smellignore").read_text() == "*.generated.py\n"
        for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
            assert (root / name).is_file()

    def test_zero_repos_creates_empty_root(self, tmp_path: Path) -> None:
        result, root = _prepare(tmp_path, [])
        assert result.error == ""
        assert root.is_dir()
        assert result.repos == []

    def test_invalid_repo_name_rejected(self, tmp_path: Path) -> None:
        result, _ = _prepare(tmp_path, [
            RepoToPrepare(name="../evil", provider="gitlab",
                          canonical_url="file:///x", branch="main"),
        ])
        assert "invalid repository name" in result.error

    def test_invalid_project_id_rejected(self, tmp_path: Path) -> None:
        result, _ = _prepare(
            tmp_path,
            [],
            project_id="../escape",
        )
        assert "invalid project_id" in result.error

    def test_local_to_forge_switch_replaces_symlink(self, tmp_path: Path) -> None:
        live = tmp_path / "projects" / "app"
        live.mkdir(parents=True)
        _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="local", local_path=str(live)),
        ])
        url, sha = _make_upstream(tmp_path, "app")
        result, root = _prepare(tmp_path, [
            RepoToPrepare(name="app", provider="gitlab", canonical_url=url, branch="main"),
        ])
        assert result.error == ""
        assert not (root / "app").is_symlink()
        assert (root / "app" / ".git").exists()
        assert result.repos[0].head_sha == sha


class TestLegacySingleRepoMigration:
    """The pre-ADR-046 layout must heal itself on the next analysis.

    Before ADR-046 the clone landed AT the project root
    (``<clones>/<project_id>``); now the root is a container and the repo
    lives in ``<root>/<repo>``. Nothing migrated the projects already on
    disk, and one shape wedged permanently (prod project 3d451972, repo
    v2rayN): the old clone's own top-level source folder was named like the
    repository, so it occupied the slot the new layout clones into.
    """

    def test_legacy_root_clone_migrates_to_subdir_layout(
        self, tmp_path: Path,
    ) -> None:
        url, sha = _make_upstream(tmp_path, "v2rayN")
        root = tmp_path / "clones" / "proj1"
        root.mkdir(parents=True)
        # The legacy single-repo clone, reproduced: a git repo AT the root,
        # its top-level files, and a source folder named like the repository.
        _run_git(root, "init", "--initial-branch=main")
        (root / "LICENSE").write_text("MIT")
        (root / "README.md").write_text("# v2rayN")
        (root / "package.sh").write_text("#!/bin/sh\n")
        (root / ".gitmodules").write_text("[submodule]\n")
        (root / "v2rayN").mkdir()
        (root / "v2rayN" / "v2rayN.sln").write_text("legacy source tree\n")

        result, root = _prepare(tmp_path, [
            RepoToPrepare(name="v2rayN", provider="gitlab",
                          canonical_url=url, branch="main"),
        ])

        # The wedge is gone: the repo is a real clone in its slot.
        assert result.error == ""
        assert result.repos[0].head_sha == sha
        assert (root / "v2rayN" / ".git").is_dir()
        assert (root / "v2rayN" / "README.md").read_text() == "# v2rayN\n"
        assert not (root / "v2rayN" / "v2rayN.sln").exists()
        # The root is a clean container again — no stray git repo, no loose
        # files from the old layout leaking into the analysis walk.
        assert not (root / ".git").exists()
        for stale in ("LICENSE", "README.md", "package.sh", ".gitmodules"):
            assert not (root / stale).exists(), f"{stale} still at the root"
        assert (root / "CLAUDE.md").is_file()


class TestIntroFiles:
    """M4.2: generated intro files land at the project root."""

    def test_intro_written_with_repo_list(self, tmp_path: Path) -> None:
        url, _ = _make_upstream(tmp_path, "api")
        live = tmp_path / "projects" / "web"
        live.mkdir(parents=True)
        result, root = _prepare(tmp_path, [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url,
                          branch="main", description="backend API"),
            RepoToPrepare(name="web", provider="local", local_path=str(live)),
        ])
        assert result.error == ""
        for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
            text = (root / name).read_text()
            assert "`api/` (gitlab" in text
            assert "backend API" in text
            assert "git -C <repo>" in text

    def test_intro_survives_rerun_and_repo_removal(self, tmp_path: Path) -> None:
        url, _ = _make_upstream(tmp_path, "api")
        live = tmp_path / "projects" / "web"
        live.mkdir(parents=True)
        specs = [
            RepoToPrepare(name="api", provider="gitlab", canonical_url=url, branch="main"),
            RepoToPrepare(name="web", provider="local", local_path=str(live)),
        ]
        _prepare(tmp_path, specs)
        # Drop "web" → intro regenerated without it; the intro files themselves
        # survive the cleanup (they are on the root allow-list).
        result, root = _prepare(tmp_path, specs[:1])
        assert result.error == ""
        text = (root / "CLAUDE.md").read_text()
        assert "`api/`" in text
        assert "`web/`" not in text
