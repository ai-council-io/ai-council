"""Tests for ``orchestrator_service.activities.clone_repo`` (T2.5.c, ADR-024).

Mostly behaviour against a real ``git`` binary — we build local ``file://``
upstreams in tmp dirs and exercise the actual subprocess + credential helper.
Validation guards (empty fields, ssh URL) bypass git entirely.

The pure helper ``_clone_or_pull`` is what tests drive — it takes the
``clones_dir`` as a parameter so we don't have to monkeypatch Settings.
The ``@activity.defn`` wrapper just reads ``settings.clones_dir`` and
delegates.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.git_http import identity_url_rewrite_args, is_transient_remote_error
from orchestrator_service.activities.clone_repo import (
    CloneOrPullResult,
    _clone_or_pull,
    _discover_default_branch,
    _is_missing_branch_error,
    _is_ssh_url,
)


def _run_git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    """Synchronous git helper for fixture setup. Raises on non-zero exit."""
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


_HERMETIC_GIT_ENV: dict[str, str] = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


@pytest.fixture
def upstream_repo(tmp_path: Path) -> Iterator[tuple[Path, str, str]]:
    """Build a local upstream with a ``main`` branch + one commit.

    Yields ``(repo_path, file_url, head_sha)``.
    """
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _run_git(upstream, "init", "--initial-branch=main", env=_HERMETIC_GIT_ENV)
    (upstream / "README.md").write_text("hello\n")
    _run_git(upstream, "add", "README.md", env=_HERMETIC_GIT_ENV)
    _run_git(upstream, "commit", "-m", "initial", env=_HERMETIC_GIT_ENV)
    head = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)
    file_url = f"file://{upstream.resolve()}"
    yield upstream, file_url, head


@pytest.fixture
def clones_dir(tmp_path: Path) -> Path:
    """A throwaway ``/clones`` analogue. Activity creates project subdirs here."""
    d = tmp_path / "clones"
    d.mkdir()
    return d


@pytest.mark.asyncio
class TestValidation:
    """Pre-subprocess guards. None of these spawn ``git``."""

    async def test_empty_project_id_rejected(self, clones_dir: Path) -> None:
        out = await _clone_or_pull(
            project_id="",
            canonical_url="https://example.test",
            branch="main",
            clones_dir=clones_dir,
        )
        assert isinstance(out, CloneOrPullResult)
        assert "project_id" in out.error
        assert out.head_sha == ""

    async def test_empty_canonical_url_rejected(self, clones_dir: Path) -> None:
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url="",
            branch="main",
            clones_dir=clones_dir,
        )
        assert "canonical_url" in out.error

    async def test_empty_branch_rejected(self, clones_dir: Path) -> None:
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url="https://x",
            branch="",
            clones_dir=clones_dir,
        )
        assert "branch" in out.error

    async def test_ssh_url_refused(self, clones_dir: Path) -> None:
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url="git@github.com:acme/foo.git",
            branch="main",
            clones_dir=clones_dir,
        )
        assert "ssh" in out.error.lower()
        assert not (clones_dir / "proj-1").exists()

    async def test_invalid_project_id_with_path_separator_refused(
        self, clones_dir: Path,
    ) -> None:
        # Defence-in-depth: project_id flows from state-service UUID,
        # but a bad row could try ``../etc`` style. The activity must
        # not write outside its sandbox.
        out = await _clone_or_pull(
            project_id="../etc",
            canonical_url="https://x",
            branch="main",
            clones_dir=clones_dir,
        )
        assert "project_id" in out.error.lower()


@pytest.mark.asyncio
class TestFreshClone:
    async def test_clone_succeeds_returns_path_and_sha(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        _, file_url, expected_sha = upstream_repo
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
        )
        assert out.error == ""
        assert out.local_clone_path == str(clones_dir / "proj-1")
        assert out.head_sha == expected_sha
        assert (clones_dir / "proj-1" / ".git").exists()
        assert (clones_dir / "proj-1" / "README.md").read_text() == "hello\n"

    async def test_clone_mirrors_all_remote_branches_for_chat_review(
        self, tmp_path: Path, clones_dir: Path,
    ) -> None:
        """At analysis time the orchestrator mirrors ALL remote heads into
        ``origin/*`` (using its forge creds) so the read-only AI Chat can inspect
        any branch / MR locally — no chat-side fetch, no host creds needed.

        End-to-end proof of the cause-3 design: build an upstream with a feature
        branch, clone the ``main`` branch, and confirm ``origin/PROJ-8902`` is
        present right after the clone WITHOUT any further fetch."""
        upstream = tmp_path / "up"
        upstream.mkdir()
        _run_git(upstream, "init", "--initial-branch=main", env=_HERMETIC_GIT_ENV)
        (upstream / "README.md").write_text("hello\n")
        _run_git(upstream, "add", "README.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "initial", env=_HERMETIC_GIT_ENV)
        # A feature branch the single-branch clone of ``main`` would not have.
        _run_git(upstream, "checkout", "-b", "PROJ-8902", env=_HERMETIC_GIT_ENV)
        (upstream / "feature.txt").write_text("wip\n")
        _run_git(upstream, "add", "feature.txt", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "feature work", env=_HERMETIC_GIT_ENV)
        feature_sha = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=f"file://{upstream.resolve()}",
            branch="main",
            clones_dir=clones_dir,
        )
        assert out.error == ""
        clone = clones_dir / "proj-1"

        # The refspec was widened to all heads (future fetches track every branch).
        refspec = _run_git(clone, "config", "remote.origin.fetch")
        assert refspec == "+refs/heads/*:refs/remotes/origin/*"

        # The feature branch is already mirrored — inspectable with NO extra fetch.
        assert _run_git(clone, "rev-parse", "origin/PROJ-8902") == feature_sha

    async def test_branch_missing_falls_back_to_repo_default(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # Stale ``default_branch``: the row asks for a branch the repo doesn't
        # have. The clone must recover by discovering the repo's real default
        # (HEAD symref = ``main`` here) and cloning that, reporting the
        # correction via ``resolved_branch`` so the workflow can self-heal.
        _, file_url, expected_sha = upstream_repo
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="nonexistent",
            clones_dir=clones_dir,
        )
        assert out.error == ""
        assert out.head_sha == expected_sha
        assert out.resolved_branch == "main"
        assert (clones_dir / "proj-1" / "README.md").read_text() == "hello\n"

    async def test_unresolvable_branch_returns_clean_error_and_cleans_up(
        self, tmp_path: Path, clones_dir: Path,
    ) -> None:
        # Empty upstream (no commits → no HEAD symref to fall back to): the
        # missing-branch recovery finds no default, so the original clean error
        # surfaces and no partial directory is left behind.
        empty = tmp_path / "empty"
        empty.mkdir()
        _run_git(empty, "init", "--bare", env=_HERMETIC_GIT_ENV)
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=f"file://{empty.resolve()}",
            branch="nonexistent",
            clones_dir=clones_dir,
        )
        assert out.error != ""
        assert out.resolved_branch == ""
        # No partial directory left behind for the next retry to trip on.
        assert not (clones_dir / "proj-1").exists()


@pytest.mark.asyncio
class TestIdempotentReentry:
    async def test_existing_repo_fetches_and_checks_out_branch(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        upstream, file_url, _ = upstream_repo
        # First clone.
        first = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
        )
        assert first.error == ""
        first_sha = first.head_sha

        # Add a commit upstream.
        (upstream / "FILE2.md").write_text("more\n")
        _run_git(upstream, "add", "FILE2.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "second", env=_HERMETIC_GIT_ENV)
        new_head = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        # Second invocation — directory already populated, must refresh
        # to the new tip via fetch+checkout.
        second = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
        )
        assert second.error == ""
        assert second.head_sha == new_head
        assert second.head_sha != first_sha
        # The new file from upstream must be visible — confirms checkout
        # actually advanced the working tree, not just the ref.
        assert (clones_dir / "proj-1" / "FILE2.md").read_text() == "more\n"

    async def test_legacy_root_layout_without_git_returns_error(
        self, clones_dir: Path,
    ) -> None:
        # ``subdir=""`` (pre-ADR-046 layout) targets the PROJECT ROOT itself.
        # Under ADR-046 that same path is the multi-repo container directory,
        # so reclaiming it would wipe every repository of the project — the
        # guard stays on this path. Slot targets reclaim instead, see
        # TestManagedRepoSlot.
        target = clones_dir / "proj-1"
        target.mkdir()
        (target / "rogue.txt").write_text("operator data\n")
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url="https://example.test",
            branch="main",
            clones_dir=clones_dir,
        )
        assert out.error != ""
        assert "not a git repo" in out.error.lower()
        # Untouched.
        assert (target / "rogue.txt").read_text() == "operator data\n"

    async def test_branch_switch_replays_against_existing_repo(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        upstream, file_url, main_sha = upstream_repo
        # First clone main.
        await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
        )
        # Add a feature branch upstream.
        _run_git(upstream, "checkout", "-b", "feature", env=_HERMETIC_GIT_ENV)
        (upstream / "FEAT.md").write_text("feat\n")
        _run_git(upstream, "add", "FEAT.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "feat", env=_HERMETIC_GIT_ENV)
        feat_sha = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        # Re-invoke pointing at the new branch. Activity must fetch +
        # checkout the feature branch, not silently keep main.
        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="feature",
            clones_dir=clones_dir,
        )
        assert out.error == ""
        assert out.head_sha == feat_sha
        assert out.head_sha != main_sha

    async def test_dirty_working_tree_is_force_reconciled(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # Re-analysis must survive a dirty clone (modified tracked file + a stray
        # untracked file) — a plain `checkout` would abort; we force-reconcile.
        upstream, file_url, _ = upstream_repo
        await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url, branch="main",
            clones_dir=clones_dir,
        )
        repo = clones_dir / "proj-1"
        # Dirty it: edit a tracked file + drop an untracked file.
        (repo / "README.md").write_text("LOCALLY EDITED — should be discarded\n")
        (repo / "STRAY.txt").write_text("untracked junk\n")
        # Advance upstream so fetch has a new tip and the edited file diverges.
        (upstream / "README.md").write_text("hello v2\n")
        _run_git(upstream, "add", "README.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "v2", env=_HERMETIC_GIT_ENV)
        new_head = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        out = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url, branch="main",
            clones_dir=clones_dir,
        )
        assert out.error == ""                         # did NOT abort on dirty tree
        assert out.head_sha == new_head
        # Tracked edit force-overwritten to the upstream content.
        assert (repo / "README.md").read_text() == "hello v2\n"
        # Untracked stray removed by `git clean -fd`.
        assert not (repo / "STRAY.txt").exists()


@pytest.mark.asyncio
class TestManagedRepoSlot:
    """``<clones>/<project_id>/<repo>`` is a Council-owned slot (ADR-046).

    Operator content never lives there — local repositories are symlinked to
    ``/projects``. So anything in the slot that is not a git clone is OUR
    debris: a leftover of the pre-ADR-046 single-repo layout, or a crashed
    clone. Reclaim it instead of failing permanently — nobody can repair a
    Docker volume by hand, and every retry would hit the same disk state.
    """

    async def test_legacy_layout_leftover_in_slot_is_reclaimed(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # The exact prod shape (project 3d451972, repo v2rayN): the old
        # single-repo clone carried a top-level SOURCE folder named like the
        # repository, and it now squats in the slot the new layout clones into.
        _, file_url, head = upstream_repo
        slot = clones_dir / "proj-1" / "v2rayN"
        (slot / "ServiceLib").mkdir(parents=True)
        (slot / "v2rayN.sln").write_text("legacy source tree\n")

        out = await _clone_or_pull(
            project_id="proj-1",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
            subdir="v2rayN",
        )

        assert out.error == ""
        assert out.head_sha == head
        assert (slot / ".git").is_dir()
        assert (slot / "README.md").read_text() == "hello\n"
        # A clean clone, not a clone merged over the debris.
        assert not (slot / "v2rayN.sln").exists()
        assert not (slot / "ServiceLib").exists()

    async def test_plain_file_in_slot_is_reclaimed(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # A file (not a directory) squatting in the slot.
        _, file_url, head = upstream_repo
        slot = clones_dir / "proj-1" / "api"
        slot.parent.mkdir(parents=True)
        slot.write_text("not even a directory\n")

        out = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url, branch="main",
            clones_dir=clones_dir, subdir="api",
        )

        assert out.error == ""
        assert out.head_sha == head
        assert (slot / ".git").is_dir()

    async def test_symlink_in_slot_is_unlinked_never_followed(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
        tmp_path: Path,
    ) -> None:
        # A slot holding a SYMLINK (a local repo that just switched to a forge
        # provider) must have the LINK removed — never its target. The reclaim
        # runs an rmtree, and ``target_dir`` is a ``.resolve()``d path, so a
        # followed symlink would delete the operator's live tree instead.
        _, file_url, head = upstream_repo
        live = tmp_path / "projects" / "app"
        live.mkdir(parents=True)
        (live / "operator_data.py").write_text("must survive\n")
        slot = clones_dir / "proj-1" / "app"
        slot.parent.mkdir(parents=True)
        slot.symlink_to(live, target_is_directory=True)

        out = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url, branch="main",
            clones_dir=clones_dir, subdir="app",
        )

        assert out.error == ""
        assert out.head_sha == head
        assert not slot.is_symlink()
        assert (slot / ".git").is_dir()
        # The operator's live tree is intact — we removed the link, not it.
        assert (live / "operator_data.py").read_text() == "must survive\n"

    async def test_healthy_clone_in_slot_is_fetched_not_reclaimed(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # Reclaim must be surgical: a real clone still advances via
        # fetch+checkout. Re-cloning every run would be a huge regression.
        upstream, file_url, _ = upstream_repo
        first = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url, branch="main",
            clones_dir=clones_dir, subdir="api",
        )
        assert first.error == ""
        slot = clones_dir / "proj-1" / "api"
        canary = slot / ".git" / "reclaim-canary"
        canary.write_text("survives a fetch, dies on a re-clone\n")

        (upstream / "FILE2.md").write_text("more\n")
        _run_git(upstream, "add", "FILE2.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "second", env=_HERMETIC_GIT_ENV)
        new_head = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        second = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url, branch="main",
            clones_dir=clones_dir, subdir="api",
        )

        assert second.error == ""
        assert second.head_sha == new_head
        assert canary.exists(), "healthy clone was re-cloned instead of fetched"


@pytest.mark.asyncio
class TestCredentialInjection:
    async def test_credentials_passed_via_env_not_argv(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # Verify the secret never appears on the command line. We patch
        # ``asyncio.create_subprocess_exec`` to capture args and env, then
        # delegate to the real implementation.
        _, file_url, _ = upstream_repo
        captured: dict[str, Any] = {}

        real_create = asyncio.create_subprocess_exec

        async def capturing_create(
            *args: str, **kwargs: Any,
        ) -> Any:  # noqa: ANN401 — passthrough wrapper
            captured.setdefault("args_list", []).append(list(args))
            captured.setdefault("env_list", []).append(kwargs.get("env"))
            return await real_create(*args, **kwargs)

        with patch(
            "orchestrator_service.activities.clone_repo.asyncio.create_subprocess_exec",
            side_effect=capturing_create,
        ):
            out = await _clone_or_pull(
                project_id="proj-1",
                canonical_url=file_url,
                branch="main",
                git_username="oauth2",
                git_token="SECRET-TOKEN-DO-NOT-LEAK",
                clones_dir=clones_dir,
            )
        assert out.error == ""

        # No args anywhere should contain the literal token.
        all_args_flat = [a for argv in captured["args_list"] for a in argv]
        assert "SECRET-TOKEN-DO-NOT-LEAK" not in all_args_flat
        for argv in captured["args_list"]:
            assert "SECRET-TOKEN-DO-NOT-LEAK" not in " ".join(argv)

        # The clone subprocess (first call) should have the token in its env.
        first_env = captured["env_list"][0]
        assert first_env is not None
        assert first_env.get("AI_COUNCIL_GIT_TOKEN") == "SECRET-TOKEN-DO-NOT-LEAK"
        assert first_env.get("AI_COUNCIL_GIT_USERNAME") == "oauth2"

    async def test_no_credentials_no_helper(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # Public-repo path — no credential.helper inserted into argv.
        _, file_url, _ = upstream_repo
        captured: dict[str, Any] = {}

        real_create = asyncio.create_subprocess_exec

        async def capturing_create(
            *args: str, **kwargs: Any,
        ) -> Any:  # noqa: ANN401
            captured.setdefault("args_list", []).append(list(args))
            return await real_create(*args, **kwargs)

        with patch(
            "orchestrator_service.activities.clone_repo.asyncio.create_subprocess_exec",
            side_effect=capturing_create,
        ):
            out = await _clone_or_pull(
                project_id="proj-1",
                canonical_url=file_url,
                branch="main",
                clones_dir=clones_dir,
            )
        assert out.error == ""
        clone_argv = captured["args_list"][0]
        assert "credential.helper" not in " ".join(clone_argv)


@pytest.mark.asyncio
class TestSubprocessTimeout:
    """``_run_subprocess`` must abort any single ``git`` invocation after a
    bounded wall-clock timeout. Without this, a clone that hangs in the
    TLS handshake (libcurl ``LOW_SPEED`` doesn't fire before the handshake
    completes) sits idle until the Temporal activity timeout and bubbles
    up as a raised ``ActivityError`` — which bypasses the workflow's
    error-envelope retry loop. The synthetic stderr produced on timeout
    must match ``is_transient_remote_error`` so retries kick in."""

    async def test_timeout_kills_subprocess_and_returns_transient_error(
        self,
    ) -> None:
        # Use ``sleep`` as a deterministic stand-in for "git stuck in
        # network read for longer than allowed".
        from orchestrator_service.activities import clone_repo as cr

        with patch.object(cr, "_GIT_SUBPROCESS_TIMEOUT_SECONDS", 0.3):
            rc, stderr = await cr._run_subprocess(
                ["sleep", "10"], env=os.environ.copy(),
            )
        assert rc == -1
        assert "timed out" in stderr.lower()
        # Classifier must agree this is transient.
        assert is_transient_remote_error(stderr) is True

    async def test_normal_completion_returns_real_exit_code(self) -> None:
        from orchestrator_service.activities import clone_repo as cr

        rc, stderr = await cr._run_subprocess(
            ["sh", "-c", "echo nothing >&2; exit 7"],
            env=os.environ.copy(),
        )
        assert rc == 7
        assert "nothing" in stderr


@pytest.mark.asyncio
class TestStallDetector:
    """``http.lowSpeedLimit``/``http.lowSpeedTime`` flags must be on every
    git invocation so a stalled TCP session fails fast as a transient error
    (workflow's retry loop then handles it) instead of hanging until the
    activity's ``start_to_close_timeout``."""

    async def _capture_argv(
        self,
        *,
        canonical_url: str,
        clones_dir: Path,
        git_username: str = "",
        git_token: str = "",
    ) -> list[list[str]]:
        captured: dict[str, list[list[str]]] = {"args_list": []}
        real_create = asyncio.create_subprocess_exec

        async def capturing_create(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            captured["args_list"].append(list(args))
            return await real_create(*args, **kwargs)

        with patch(
            "orchestrator_service.activities.clone_repo.asyncio.create_subprocess_exec",
            side_effect=capturing_create,
        ):
            await _clone_or_pull(
                project_id="proj-stall",
                canonical_url=canonical_url,
                branch="main",
                git_username=git_username,
                git_token=git_token,
                clones_dir=clones_dir,
            )
        return captured["args_list"]

    async def test_clone_argv_contains_low_speed_flags_public(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        _, file_url, _ = upstream_repo
        argvs = await self._capture_argv(
            canonical_url=file_url, clones_dir=clones_dir,
        )
        clone_argv = argvs[0]
        assert "http.lowSpeedLimit=1000" in clone_argv
        assert "http.lowSpeedTime=30" in clone_argv

    async def test_clone_argv_contains_low_speed_flags_with_creds(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # Stall detector must be on even when credentials are also injected.
        _, file_url, _ = upstream_repo
        argvs = await self._capture_argv(
            canonical_url=file_url,
            clones_dir=clones_dir,
            git_username="oauth2",
            git_token="tok-1",
        )
        clone_argv = argvs[0]
        assert "http.lowSpeedLimit=1000" in clone_argv
        assert "http.lowSpeedTime=30" in clone_argv

    async def test_fetch_argv_contains_low_speed_flags(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        # First clone, then re-invoke to hit the fetch+checkout path —
        # the stall detector must apply there too (long-running fetch on
        # a stale connection is exactly the same failure mode as clone).
        _, file_url, _ = upstream_repo
        # First, complete a fresh clone (do not capture).
        first = await _clone_or_pull(
            project_id="proj-stall-fetch",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
        )
        assert first.error == ""

        argvs: list[list[str]] = []
        real_create = asyncio.create_subprocess_exec

        async def capturing_create(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            argvs.append(list(args))
            return await real_create(*args, **kwargs)

        with patch(
            "orchestrator_service.activities.clone_repo.asyncio.create_subprocess_exec",
            side_effect=capturing_create,
        ):
            second = await _clone_or_pull(
                project_id="proj-stall-fetch",
                canonical_url=file_url,
                branch="main",
                clones_dir=clones_dir,
            )
        assert second.error == ""
        # Pick the fetch by its verb, not by position: the fetch is now
        # preceded by a ``git config --get remote.origin.url`` probe (the
        # insteadOf pin needs the RAW url), and indexing into position 0
        # would silently assert about the probe instead.
        fetch_argv = next(a for a in argvs if "fetch" in a)
        assert "http.lowSpeedLimit=1000" in fetch_argv
        assert "http.lowSpeedTime=30" in fetch_argv


@pytest.mark.asyncio
class TestMissingGitBinary:
    async def test_returns_clear_error_when_git_not_found(
        self, clones_dir: Path,
    ) -> None:
        # Simulate the ``git`` binary missing — operator misconfig that
        # the workflow should surface as a permanent failure.
        async def raise_fnf(*_args: str, **_kwargs: Any) -> Any:  # noqa: ANN401
            raise FileNotFoundError(2, "No such file or directory: 'git'")

        with patch(
            "orchestrator_service.activities.clone_repo.asyncio.create_subprocess_exec",
            side_effect=raise_fnf,
        ):
            out = await _clone_or_pull(
                project_id="proj-1",
                canonical_url="https://example.test",
                branch="main",
                clones_dir=clones_dir,
            )
        assert out.error != ""
        assert "git" in out.error.lower()


class TestIsSshUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "ssh://git@host/path",
            "git@github.com:acme/foo.git",
            "user@host:path",
        ],
    )
    def test_detects_ssh(self, url: str) -> None:
        assert _is_ssh_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://github.com/acme/foo.git",
            "https://user:tok@host/path",
            "http://host/path",
            "file:///tmp/repo",
        ],
    )
    def test_detects_https_or_other(self, url: str) -> None:
        assert _is_ssh_url(url) is False


class TestIsTransientRemoteError:
    """Classifier used by AnalyzeProjectWorkflow's clone retry loop.

    Anything matched here triggers a retry with backoff; everything else
    fails fast (so operator misconfig surfaces immediately instead of
    burning the full retry budget).
    """

    @pytest.mark.parametrize(
        "message",
        [
            # Real git stderr observed against gitlab.example.com (2026-04-29):
            (
                "git clone failed (exit=128): Cloning into '/clones/x'...\n"
                "fatal: unable to access 'https://gitlab.example.com/dwh/northwind/airflow.git/': "
                "Recv failure: Connection reset by peer"
            ),
            "fatal: unable to access 'https://...': Could not resolve host: gitlab.example.com",
            "fatal: unable to access 'https://...': Operation timed out after 30000 ms",
            "fatal: unable to access 'https://...': Failed to connect to host port 443",
            "fatal: the remote end hung up unexpectedly",
            "fatal: early EOF",
            "fatal: RPC failed; HTTP 502 curl 22 The requested URL returned error: 502",
            "OpenSSL SSL_read: SSL_ERROR_SYSCALL, errno 104",
            "gnutls_handshake() failed: An unexpected TLS packet was received",
            # Real git stderr observed against gitlab.example.com (2026-06-19) —
            # connection dropped mid-handshake; must retry, not fail fast:
            (
                "git clone failed (exit=128): Cloning into '/clones/x'...\n"
                "fatal: unable to access 'https://gitlab.example.com/ai-council/ai-council.git/': "
                "GnuTLS, handshake failed: The TLS connection was non-properly terminated."
            ),
            "fatal: unable to access '...': GnuTLS recv error (-110): The TLS connection was non-properly terminated.",
            "git fetch failed (exit=128): fatal: unable to access ...: Empty reply from server",
            # Forge gRPC transport failures (status from forge-service):
            "forge GetPushCredential failed: UNAVAILABLE: forge transport error: ConnectTimeout",
            "forge GetPushCredential failed: DEADLINE_EXCEEDED: deadline exceeded",
            "forge GetPushCredential failed: UNAVAILABLE: ",
        ],
    )
    def test_classifies_transient(self, message: str) -> None:
        assert is_transient_remote_error(message) is True

    @pytest.mark.parametrize(
        "message",
        [
            # Permanent — should fail fast, no retry:
            "git clone failed (exit=128): fatal: Authentication failed for ...",
            "git clone failed (exit=128): fatal: Remote branch develop not found in upstream origin",
            "git clone failed (exit=128): fatal: repository 'https://...' not found",
            "ssh URLs are not supported — orchestrator does not manage SSH keys",
            "project_id contains disallowed characters: '../etc/passwd'",
            "canonical_url is required",
            "branch is required",
            "git binary not available: [Errno 2] No such file or directory: 'git'",
            "target directory exists and is not a git repo: /clones/x — refuse to overwrite",
            "git clone succeeded but HEAD SHA could not be resolved",
            "forge returned empty credential — provider misconfigured",
            "missing identity for credential mint: user_id=False provider='gitlab'",
        ],
    )
    def test_classifies_permanent(self, message: str) -> None:
        assert is_transient_remote_error(message) is False

    def test_empty_string_is_not_transient(self) -> None:
        # Empty error means no error at all — must never trigger a retry.
        assert is_transient_remote_error("") is False

    def test_match_is_case_insensitive(self) -> None:
        # Capitalisation in stderr varies between git versions — the
        # classifier must not depend on it.
        assert is_transient_remote_error("RECV FAILURE: connection RESET BY peer") is True


class TestMissingBranchClassifier:
    """``_is_missing_branch_error`` recognises the "branch isn't on the remote"
    failure across git's clone and fetch wording (so the stale-default_branch
    recovery fires) without matching unrelated failures."""

    @pytest.mark.parametrize(
        "stderr",
        [
            "warning: Could not find remote branch main to clone.\n"
            "fatal: Remote branch main not found in upstream origin",
            "fatal: Remote branch develop not found in upstream origin",
            "fatal: couldn't find remote ref main",
        ],
    )
    def test_matches_missing_branch(self, stderr: str) -> None:
        assert _is_missing_branch_error(stderr) is True

    @pytest.mark.parametrize(
        "stderr",
        [
            "fatal: Authentication failed for 'https://...'",
            "fatal: repository 'https://...' not found",
            "fatal: unable to access '...': Could not resolve host",
            "",
        ],
    )
    def test_ignores_other_errors(self, stderr: str) -> None:
        assert _is_missing_branch_error(stderr) is False


@pytest.mark.asyncio
class TestDiscoverDefaultBranch:
    """``_discover_default_branch`` parses the HEAD symref from a real remote."""

    async def test_discovers_main_from_real_remote(
        self, upstream_repo: tuple[Path, str, str],
    ) -> None:
        _, file_url, _ = upstream_repo
        branch = await _discover_default_branch(file_url, git_username="", git_token="")
        assert branch == "main"

    async def test_returns_empty_for_unreachable_remote(self) -> None:
        branch = await _discover_default_branch(
            "file:///nonexistent/repo.git", git_username="", git_token="",
        )
        assert branch == ""


@pytest.mark.asyncio
class TestFetchFallbackToDefault:
    """An existing clone whose stored branch was renamed away on the remote
    recovers by fetching the repo's real default."""

    async def test_existing_repo_missing_branch_falls_back(
        self, upstream_repo: tuple[Path, str, str], clones_dir: Path,
    ) -> None:
        upstream, file_url, _ = upstream_repo
        # First clone on the real branch succeeds.
        first = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url,
            branch="main", clones_dir=clones_dir,
        )
        assert first.error == ""
        assert first.resolved_branch == ""  # branch existed → no correction

        # Advance upstream so fetch+checkout has something to move to.
        (upstream / "FILE2.md").write_text("more\n")
        _run_git(upstream, "add", "FILE2.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "second", env=_HERMETIC_GIT_ENV)
        new_head = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        # Re-enter asking for a now-nonexistent branch — must fall back to the
        # repo default ("main") via the fetch path and advance the tree.
        out = await _clone_or_pull(
            project_id="proj-1", canonical_url=file_url,
            branch="ghost-branch", clones_dir=clones_dir,
        )
        assert out.error == ""
        assert out.resolved_branch == "main"
        assert out.head_sha == new_head
        assert (clones_dir / "proj-1" / "FILE2.md").read_text() == "more\n"


# ---------------------------------------------------------------------------
# ADR-024/025: clone is immune to ambient ``insteadOf`` HTTPS→SSH rewrites
# ---------------------------------------------------------------------------


def test_identity_rewrite_pins_both_tables() -> None:
    url = "https://gitlab.example.com/wordpress/big-crm.git"
    assert identity_url_rewrite_args(url) == [
        "-c", f"url.{url}.insteadOf={url}",
        "-c", f"url.{url}.pushInsteadOf={url}",
    ]


def test_ssh_host_key_is_never_transient() -> None:
    """``could not read from remote repository`` IS in the transient list and
    co-occurs with a host-key failure. Without the permanent check winning, a
    rewrite that routed the operation to SSH burns the whole retry budget while
    hiding its own cause — that is exactly the 2026-06-22 clone incident."""
    assert is_transient_remote_error(
        "Host key verification failed.\n"
        "fatal: Could not read from remote repository.",
    ) is False
    assert is_transient_remote_error(
        "fatal: unable to access 'https://gl.example/x.git': Recv failure: "
        "Connection reset by peer",
    ) is True


@pytest.mark.asyncio
class TestInsteadOfNeutralization:
    """A global ``url.<x>.insteadOf`` rewrite in the orchestrator's runtime must
    NOT hijack the HTTPS clone. The clone pins the full canonical URL to itself,
    which wins git's longest-match resolution over a shorter host-prefix rewrite.
    """

    @staticmethod
    def _bad_global_gitconfig(tmp_path: Path) -> Path:
        cfg = tmp_path / "bad.gitconfig"
        cfg.write_text(
            '[url "file:///nonexistent-reroute-target/"]\n'
            "    insteadOf = file:///\n",
        )
        return cfg

    async def test_control_insteadof_breaks_a_raw_clone(
        self, tmp_path: Path, upstream_repo: tuple[Path, str, str],
    ) -> None:
        _, file_url, _ = upstream_repo
        cfg = self._bad_global_gitconfig(tmp_path)
        result = subprocess.run(
            ["git", "clone", "--depth=1", file_url, str(tmp_path / "raw-dest")],
            capture_output=True, text=True, check=False,
            env={
                **os.environ,
                "GIT_CONFIG_GLOBAL": str(cfg),
                "GIT_CONFIG_SYSTEM": "/dev/null",
            },
        )
        assert result.returncode != 0, "insteadOf reroute did not fire — bad test setup"

    async def test_clone_succeeds_despite_global_insteadof(
        self,
        tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, file_url, head = upstream_repo
        cfg = self._bad_global_gitconfig(tmp_path)
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        clones_dir = tmp_path / "clones"
        out = await _clone_or_pull(
            project_id="proj-immune",
            canonical_url=file_url,
            branch="main",
            clones_dir=clones_dir,
            depth=1,
        )
        assert out.error == "", f"insteadOf hijacked the HTTPS clone: {out.error}"
        assert out.head_sha == head
        assert (clones_dir / "proj-immune" / "README.md").read_text() == "hello\n"

    async def test_fetch_path_survives_global_insteadof(
        self,
        tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The re-analysis path fetches by REMOTE NAME, and this file used to
        claim that made it safe: *"the fetch path it's the literal 'origin'
        remote name, which insteadOf cannot match, so no pin is needed"*. It
        can. git resolves ``remote.origin.url`` and rewrites the RESULT, so a
        clone that survived its first pass would die on every refresh after.
        The identical assumption in the agent's push handler is what produced
        the 2026-08-21 incident.
        """
        upstream, file_url, _ = upstream_repo
        # First pass with a clean config: this is the CLONE, and it lands.
        first = await _clone_or_pull(
            project_id="proj-refetch", canonical_url=file_url,
            branch="main", clones_dir=clones_dir,
        )
        assert first.error == ""

        # Advance upstream so the second pass has to actually fetch.
        (upstream / "SECOND.md").write_text("more\n")
        _run_git(upstream, "add", "SECOND.md", env=_HERMETIC_GIT_ENV)
        _run_git(upstream, "commit", "-m", "second", env=_HERMETIC_GIT_ENV)
        new_head = _run_git(upstream, "rev-parse", "HEAD", env=_HERMETIC_GIT_ENV)

        cfg = self._bad_global_gitconfig(tmp_path)
        clone_dir = clones_dir / "proj-refetch"
        # Control: the hostile rewrite really does break a fetch NAMED BY
        # REMOTE — without this the success below could be a no-op.
        control = subprocess.run(
            ["git", "-C", str(clone_dir), "fetch", "origin", "main"],
            capture_output=True, text=True, check=False,
            env={
                **os.environ,
                "GIT_CONFIG_GLOBAL": str(cfg),
                "GIT_CONFIG_SYSTEM": "/dev/null",
            },
        )
        assert control.returncode != 0, (
            "a remote-name fetch was NOT rerouted — bad test setup"
        )

        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        out = await _clone_or_pull(
            project_id="proj-refetch", canonical_url=file_url,
            branch="main", clones_dir=clones_dir,
        )
        assert out.error == "", f"insteadOf hijacked the fetch: {out.error}"
        assert out.head_sha == new_head
        assert (clone_dir / "SECOND.md").read_text() == "more\n"
