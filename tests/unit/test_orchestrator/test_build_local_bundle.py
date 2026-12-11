"""Tests for the ``build_local_bundle`` helper (ADR-033 review fix).

Helper, not a Temporal activity — see module docstring for rationale.
``dispatch_local_bundle`` activity owns the retry-unit; this module
just exercises ``git bundle create``.
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from orchestrator_service.activities.build_local_bundle import (
    BuildLocalBundleResult,
    build_local_bundle,
)


def _run_git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def real_repo(tmp_path: Path) -> Iterator[tuple[Path, str]]:
    repo = tmp_path / "p1"
    repo.mkdir()
    git_env = {
        "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e.test",
        "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    _run_git(repo, "init", "--initial-branch=main", env=git_env)
    (repo / "x.txt").write_text("hi\n")
    _run_git(repo, "add", "x.txt", env=git_env)
    _run_git(repo, "commit", "-m", "initial", env=git_env)
    head = _run_git(repo, "rev-parse", "HEAD", env=git_env)
    yield repo, head


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_branch(self, tmp_path: Path) -> None:
        result = await build_local_bundle(tmp_path, "")
        assert "branch is required" in result.error

    async def test_missing_git(self, tmp_path: Path) -> None:
        bare = tmp_path / "no-git"
        bare.mkdir()
        result = await build_local_bundle(bare, "main")
        assert "not a git repository" in result.error

    async def test_unknown_branch(self, real_repo: tuple[Path, str]) -> None:
        repo, _ = real_repo
        result = await build_local_bundle(repo, "nonexistent")
        assert "unknown branch" in result.error


@pytest.mark.asyncio
class TestBundle:
    async def test_creates_valid_bundle(self, real_repo: tuple[Path, str]) -> None:
        repo, head = real_repo
        result = await build_local_bundle(repo, "main")
        assert isinstance(result, BuildLocalBundleResult)
        assert result.error == ""
        assert result.head_sha == head
        assert result.size_bytes > 0
        assert os.path.exists(result.bundle_path)
        try:
            verify = subprocess.run(
                ["git", "bundle", "verify", result.bundle_path],
                capture_output=True, text=True, check=False,
            )
            assert verify.returncode == 0, verify.stderr
        finally:
            os.unlink(result.bundle_path)


_GIT_ENV = {
    "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@e.test",
    "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@e.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    # ``file://`` clones of a temporary repository; the allowance is scoped to this env.
    "GIT_ALLOW_PROTOCOL": "file",
}


@pytest.fixture
def shallow_clone(real_repo: tuple[Path, str], tmp_path: Path) -> Path:
    """A ``git clone --depth 1`` of a two-commit history: the tip's parent is not in it."""
    origin, _ = real_repo
    (origin / "x.txt").write_text("second\n")
    _run_git(origin, "commit", "-am", "second", env=_GIT_ENV)
    clone = tmp_path / "shallow"
    _run_git(
        tmp_path, "clone", "--depth", "1", "--branch", "main",
        f"file://{origin}", str(clone), env=_GIT_ENV,
    )
    assert _run_git(clone, "rev-parse", "--is-shallow-repository", env=_GIT_ENV) == "true"
    return clone


def _clone_from(bundle_path: str, target: Path) -> subprocess.CompletedProcess[str]:
    """Clone the bundle the way the agent's fetch_local_bundle handler does."""
    return subprocess.run(
        ["git", "clone", "--branch=main", bundle_path, str(target)],
        capture_output=True, text=True, check=False,
        env={**os.environ, **_GIT_ENV},
    )


@pytest.mark.asyncio
class TestShallowClone:
    """A shallow project is refused before anything reaches the agent (OC-7.6).

    A bundle built in a shallow clone names the tip but not its missing parent,
    so the agent's ``git clone`` of it fails with "remote did not send all
    necessary objects" — a text that does not say ``--depth`` was the cause.
    """

    async def test_a_shallow_clone_is_refused_with_the_command_that_fixes_it(
        self, shallow_clone: Path,
    ) -> None:
        result = await build_local_bundle(shallow_clone, "main")
        assert result.bundle_path == "", "a refused build must not hand over a bundle"
        assert "shallow clone" in result.error
        assert "git fetch --unshallow" in result.error

    async def test_the_named_command_makes_the_same_project_deliverable(
        self, shallow_clone: Path, tmp_path: Path,
    ) -> None:
        _run_git(shallow_clone, "fetch", "--unshallow", env=_GIT_ENV)
        result = await build_local_bundle(shallow_clone, "main")
        assert result.error == ""
        try:
            cloned = _clone_from(result.bundle_path, tmp_path / "agent-stand")
            assert cloned.returncode == 0, cloned.stderr
        finally:
            os.unlink(result.bundle_path)
