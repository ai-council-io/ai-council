"""Tests for the ``commit`` handler (T8.2.d.1.a, ADR-024/025).

Real git fixtures (mirror of ``test_get_diff.py``) so we exercise the
actual subprocess plumbing the agent will run on the developer's VM —
``git add -A`` + ``git commit -m`` + ``git rev-parse HEAD``. GPG path
is exercised by injecting a fake ``user.signingkey`` config: signing
itself fails (no real key in the test env) and the handler surfaces
that as ``CommitOutcome.error`` — the test asserts the ``-S`` arg was
emitted, not that signing succeeded.
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import CommitRequest
from council_agent.handlers.commit import CommitOutcome, commit

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _run_git(cwd: Path, *args: str) -> str:
    """Run a git command synchronously with deterministic identity env."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env=env,
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture(autouse=True)
def _git_identity_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the agent's subprocess inherit a deterministic git identity.

    Without this, ``git commit`` fails on hosts without a global
    ``user.email`` / ``user.name`` config — including most CI runners.
    """
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.test")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.test")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")


@pytest.fixture
def task_repo_with_changes(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """Build ``<tmp>/work/task-abc`` with one initial commit + dirty changes.

    After yield: README.md modified + new file `feature.py` untracked.
    """
    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    _run_git(task_dir, "add", "README.md")
    _run_git(task_dir, "commit", "-m", "initial")

    # Now produce real working-tree changes for the commit handler:
    (task_dir / "README.md").write_text("hello\nworld\n")  # modified tracked
    (task_dir / "feature.py").write_text("def go(): pass\n")  # untracked
    yield work_dir, task_dir


@pytest.fixture
def task_repo_clean(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """Build a task repo with one commit and a CLEAN working tree."""
    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    _run_git(task_dir, "add", "README.md")
    _run_git(task_dir, "commit", "-m", "initial")
    yield work_dir, task_dir


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await commit(
            CommitRequest(task_id="", message="feat: x"), work_dir=tmp_path,
        )
        assert isinstance(out, CommitOutcome)
        assert "task_id" in out.error

    async def test_disallowed_task_id_rejected(self, tmp_path: Path) -> None:
        out = await commit(
            CommitRequest(task_id="../etc", message="feat: x"),
            work_dir=tmp_path,
        )
        assert "disallowed" in out.error.lower()

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        out = await commit(
            CommitRequest(task_id="ghost", message="feat: x"),
            work_dir=tmp_path,
        )
        assert "does not exist" in out.error

    async def test_empty_message_rejected(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        work_dir, _ = task_repo_with_changes
        out = await commit(
            CommitRequest(task_id="abc", message=""),
            work_dir=work_dir,
        )
        assert "message" in out.error

    async def test_whitespace_only_message_rejected(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        work_dir, _ = task_repo_with_changes
        out = await commit(
            CommitRequest(task_id="abc", message="   \n\t  "),
            work_dir=work_dir,
        )
        assert "message" in out.error


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHappyPath:
    async def test_returns_commit_sha_and_subject(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        work_dir, task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(
                task_id="abc",
                message="feat(workspace): wire commit handler",
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        # SHA should be 40 hex chars (Git SHA-1) and equal to HEAD.
        assert len(out.response.commit_sha) == 40
        assert all(c in "0123456789abcdef" for c in out.response.commit_sha)
        head_sha = _run_git(task_dir, "rev-parse", "HEAD")
        assert out.response.commit_sha == head_sha
        assert out.response.commit_subject == "feat(workspace): wire commit handler"
        # No signing key configured → signed=False.
        assert out.response.signed is False

    async def test_git_add_dash_a_picks_up_modifications_and_new_files(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        work_dir, task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(task_id="abc", message="feat: bundle"),
            work_dir=work_dir,
        )
        assert out.error == ""
        # The new commit should include both the modified README.md and the
        # previously-untracked feature.py — verifies ``git add -A`` ran.
        files = _run_git(task_dir, "show", "--stat", "--name-only", "HEAD")
        assert "README.md" in files
        assert "feature.py" in files

    async def test_multiline_message_preserved(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        work_dir, task_dir = task_repo_with_changes
        body = (
            "feat(workspace): wire commit handler\n"
            "\n"
            "Adds the typed Commit RPC + agent-side handler.\n"
            "Detects GPG key automatically.\n"
        )
        out = await commit(
            CommitRequest(task_id="abc", message=body),
            work_dir=work_dir,
        )
        assert out.error == ""
        # Subject = first line, body preserved in the commit body itself.
        assert out.response.commit_subject == "feat(workspace): wire commit handler"
        full_message = _run_git(task_dir, "log", "-1", "--format=%B")
        assert "Adds the typed Commit RPC" in full_message
        assert "Detects GPG key automatically" in full_message


# ---------------------------------------------------------------------------
# Error categories
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestErrorCategories:
    async def test_clean_working_tree_returns_nothing_to_commit(
        self, task_repo_clean: tuple[Path, Path]
    ) -> None:
        work_dir, _ = task_repo_clean
        out = await commit(
            CommitRequest(task_id="abc", message="feat: x"),
            work_dir=work_dir,
        )
        assert out.error
        # Error message must telegraph "no changes" so api-gateway can
        # render a 400 + meaningful UI message.
        assert "nothing to commit" in out.error.lower() or "clean" in out.error.lower()


# ---------------------------------------------------------------------------
# GPG signing path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSigningPath:
    async def test_signed_false_when_no_signingkey_configured(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        """Default path — no ``user.signingkey`` set; commit succeeds
        unsigned and reports signed=False."""
        work_dir, _ = task_repo_with_changes
        out = await commit(
            CommitRequest(task_id="abc", message="feat: x"),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.signed is False

    async def test_uses_signing_when_signingkey_configured(
        self, task_repo_with_changes: tuple[Path, Path]
    ) -> None:
        """Configure a signing key; the commit attempt must use ``-S``.

        Real signing fails because there's no GPG key in the test
        environment for ``ABCDEF1234567890`` — so the assertion is on
        the error mentioning the signing attempt, NOT on success. The
        point is that ``-S`` reached git's argv, not that GPG worked.
        """
        work_dir, task_dir = task_repo_with_changes
        # Stash a fake signing key in the local repo config.
        _run_git(task_dir, "config", "user.signingkey", "ABCDEF1234567890")

        out = await commit(
            CommitRequest(task_id="abc", message="feat: x"),
            work_dir=work_dir,
        )
        # Real signing fails (no key in keyring) — outcome.error
        # contains a signing-related diagnostic, NOT empty.
        assert out.error, (
            f"expected signing to fail with no real key, got success: {out!r}"
        )
        # The diagnostic must mention sign/gpg/key so the operator
        # knows what to fix on the VM.
        lowered = out.error.lower()
        assert any(token in lowered for token in ("sign", "gpg", "key")), (
            f"signing-failure error should mention sign/gpg/key, got: {out.error!r}"
        )


# ---------------------------------------------------------------------------
# Per-file staging (``staged_paths``) — operator picks WHICH files commit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStagedPaths:
    async def test_single_path_commits_only_that_file(
        self, task_repo_with_changes: tuple[Path, Path],
    ) -> None:
        # The fixture leaves both README.md (modified) AND feature.py
        # (untracked) dirty. Staging just feature.py must commit only
        # that file; README.md must remain dirty in the working tree.
        work_dir, task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(
                task_id="abc",
                message="feat: only feature",
                staged_paths=["feature.py"],
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        files = _run_git(task_dir, "show", "--stat", "--name-only", "HEAD")
        assert "feature.py" in files
        assert "README.md" not in files
        # README.md must remain modified in the working tree —
        # operator's intent was to defer it to a later commit.
        status = _run_git(task_dir, "status", "--porcelain")
        assert "README.md" in status

    async def test_empty_staged_paths_falls_back_to_add_all(
        self, task_repo_with_changes: tuple[Path, Path],
    ) -> None:
        # Empty list (default) preserves legacy behaviour: both modified
        # README.md and untracked feature.py land in the commit.
        work_dir, task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(task_id="abc", message="feat: bundle", staged_paths=[]),
            work_dir=work_dir,
        )
        assert out.error == ""
        files = _run_git(task_dir, "show", "--stat", "--name-only", "HEAD")
        assert "README.md" in files
        assert "feature.py" in files

    async def test_absolute_path_rejected(
        self, task_repo_with_changes: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(
                task_id="abc",
                message="feat: x",
                staged_paths=["/etc/passwd"],
            ),
            work_dir=work_dir,
        )
        assert "absolute" in out.error.lower()

    async def test_parent_traversal_rejected(
        self, task_repo_with_changes: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(
                task_id="abc",
                message="feat: x",
                staged_paths=["../escape.txt"],
            ),
            work_dir=work_dir,
        )
        assert "outside" in out.error.lower()

    async def test_empty_path_string_rejected(
        self, task_repo_with_changes: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo_with_changes
        out = await commit(
            CommitRequest(
                task_id="abc",
                message="feat: x",
                staged_paths=["   "],
            ),
            work_dir=work_dir,
        )
        assert out.error
