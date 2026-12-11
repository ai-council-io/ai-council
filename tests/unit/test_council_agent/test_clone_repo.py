"""Tests for the ``clone_repo`` handler (T4.3, ADR-025).

Two layers of coverage:

* **Behaviour against a real ``git`` binary** — most tests build a tiny
  bare git repo in a tmp dir, then point the handler at ``file://`` URLs
  for fast, hermetic checks. ``git`` is universally available; we'd
  rather catch real-shell-quoting and credential-helper bugs than mock
  the subprocess layer.
* **Validation paths** — guards that fire before any subprocess spawn
  (empty fields, ssh URLs) bypass git entirely.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import CloneRepoRequest
from council_agent.git_http import (
    identity_url_rewrite_args,
    is_permanent_remote_error,
)
from council_agent.handlers.clone_repo import (
    _CLONE_MAX_ATTEMPTS,
    CloneRepoOutcome,
    _is_ssh_url,
    _is_transient_clone_error,
    clone_repo,
)


class _FakeProc:
    """Minimal stand-in for an ``asyncio`` subprocess with a fixed result."""

    def __init__(self, returncode: int, stderr: str = "") -> None:
        self.returncode = returncode
        self._stderr = stderr.encode("utf-8")

    async def communicate(self) -> tuple[bytes, bytes]:
        return (b"", self._stderr)

# ---------------------------------------------------------------------------
# Helpers — build a local file:// repo we can clone from.
# ---------------------------------------------------------------------------


def _run_git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    """Synchronous git helper for fixture setup."""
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
def upstream_repo(tmp_path: Path) -> Iterator[tuple[Path, str, str]]:
    """Build a local git repo with a ``main`` branch and one commit.

    Returns ``(repo_path, file_url, head_sha)``. The bare-clone shape
    is intentionally avoided — tests then exercise both the default
    branch path and the explicit-branch path.
    """
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    # Avoid leaking the developer's git config into the test repo.
    git_env = {
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    _run_git(upstream, "init", "--initial-branch=main", env=git_env)
    (upstream / "README.md").write_text("hello\n")
    _run_git(upstream, "add", "README.md", env=git_env)
    _run_git(upstream, "commit", "-m", "initial", env=git_env)
    head = _run_git(upstream, "rev-parse", "HEAD", env=git_env)
    file_url = f"file://{upstream.resolve()}"
    yield upstream, file_url, head


# ---------------------------------------------------------------------------
# Validation guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await clone_repo(
            CloneRepoRequest(canonical_url="https://example.test", branch="main"),
            work_dir=tmp_path,
        )
        assert isinstance(out, CloneRepoOutcome)
        assert "task_id" in out.error

    async def test_disallowed_task_id_rejected_before_subprocess(
        self, tmp_path: Path,
    ) -> None:
        """Closes the T10.4.followup-a security gap: a task_id with a `/`
        in it used to interpolate into ``f"task-{task_id}"`` and could
        escape work_dir (e.g. ``../../etc``). Verify the validator now
        short-circuits BEFORE any filesystem mutation or subprocess
        spawn — pins the regex guard in place so a future "just tweak
        the whitelist" change can't silently re-open the hole.
        """
        # If the validator failed, this would attempt git clone into
        # <tmp_path>/../../etc and (on a developer machine) potentially
        # write outside the sandbox. The assert catches it BEFORE that
        # happens — work_dir is empty after the call.
        out = await clone_repo(
            CloneRepoRequest(
                task_id="../../etc",
                canonical_url="https://example.test/repo.git",
                branch="main",
            ),
            work_dir=tmp_path,
        )
        assert "disallowed characters" in out.error
        # Defence-in-depth: nothing under work_dir got created.
        assert not any(tmp_path.iterdir())

    async def test_empty_canonical_url_rejected(self, tmp_path: Path) -> None:
        out = await clone_repo(
            CloneRepoRequest(task_id="t", branch="main"), work_dir=tmp_path,
        )
        assert "canonical_url" in out.error

    async def test_empty_branch_rejected(self, tmp_path: Path) -> None:
        out = await clone_repo(
            CloneRepoRequest(task_id="t", canonical_url="https://x"),
            work_dir=tmp_path,
        )
        assert "branch" in out.error

    async def test_ssh_url_rejected(self, tmp_path: Path) -> None:
        out = await clone_repo(
            CloneRepoRequest(
                task_id="t", canonical_url="git@github.com:owner/repo.git",
                branch="main",
            ),
            work_dir=tmp_path,
        )
        assert "ssh" in out.error.lower()

    async def test_ssh_explicit_scheme_rejected(self, tmp_path: Path) -> None:
        out = await clone_repo(
            CloneRepoRequest(
                task_id="t", canonical_url="ssh://git@host/repo.git",
                branch="main",
            ),
            work_dir=tmp_path,
        )
        assert "ssh" in out.error.lower()

    async def test_https_with_userinfo_not_treated_as_ssh(
        self, tmp_path: Path,
    ) -> None:
        # Used to detect a regression where the ``user@host`` heuristic
        # false-flagged ``https://user:tok@host/path`` as ssh. The clone
        # then fails on the bogus URL, but the failure mode is
        # ``git clone failed``, NOT ``ssh URLs are not supported``.
        out = await clone_repo(
            CloneRepoRequest(
                task_id="t-userinfo",
                canonical_url="https://user:tok@no-such-host.invalid/repo.git",
                branch="main",
            ),
            work_dir=tmp_path,
        )
        assert "ssh" not in out.error.lower()


# ---------------------------------------------------------------------------
# Real-git clone path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCloneAgainstLocalRepo:
    async def test_clone_succeeds_returns_path_and_sha(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        _, file_url, head = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="abc",
                canonical_url=file_url,
                branch="main",
                depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.head_sha == head
        # Resolved + absolute.
        expected_path = (work_dir / "task-abc").resolve()  # handler adds the ``task-`` prefix
        assert out.response.stand_path == str(expected_path)
        # The clone landed and contains the upstream README.
        assert (expected_path / "README.md").read_text() == "hello\n"

    async def test_idempotent_reclone_returns_existing_head(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        _, file_url, head = upstream_repo
        work_dir = tmp_path / "work"
        first = await clone_repo(
            CloneRepoRequest(
                task_id="abc", canonical_url=file_url,
                branch="main", depth=1,
            ),
            work_dir=work_dir,
        )
        assert first.error == ""
        # Second invocation — directory already populated. Should NOT
        # re-clone; just resolve + return the existing HEAD.
        second = await clone_repo(
            CloneRepoRequest(
                task_id="abc", canonical_url=file_url,
                branch="main", depth=1,
            ),
            work_dir=work_dir,
        )
        assert second.error == ""
        assert second.response.head_sha == head
        assert second.response.stand_path == first.response.stand_path

    async def test_target_dir_exists_but_not_repo_errors(
        self, tmp_path: Path,
    ) -> None:
        work_dir = tmp_path / "work"
        # Handler builds ``task-<task_id>``, so the test seed dir uses the
        # same prefix scheme.
        target = work_dir / "task-zzz"
        target.mkdir(parents=True)
        (target / "data.txt").write_text("user content")

        out = await clone_repo(
            CloneRepoRequest(
                task_id="zzz", canonical_url="https://example.test/repo.git",
                branch="main",
            ),
            work_dir=work_dir,
        )
        assert "refuse to overwrite" in out.error.lower()
        # User content survives.
        assert (target / "data.txt").read_text() == "user content"

    async def test_branch_missing_falls_back_to_default(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        # A requested branch absent on the remote is a recoverable mismatch
        # (usually a stale auto-filled default_branch — repo moved main↔master).
        # The handler detects the remote's REAL default branch and clones that
        # instead of abandoning the task.
        _, file_url, _ = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="bad", canonical_url=file_url,
                branch="no-such-branch", depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.head_sha
        assert (work_dir / "task-bad" / ".git").exists()

    async def test_depth_zero_means_full_history(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        # depth=0 in proto = "full history" per CloneRepoRequest doc.
        # Handler should NOT pass --depth=0 (which git rejects).
        _, file_url, _ = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="full", canonical_url=file_url,
                branch="main", depth=0,
            ),
            work_dir=work_dir,
        )
        # Default depth (_DEFAULT_DEPTH=1) kicks in when proto has the
        # default 0 — clone still succeeds.
        assert out.error == ""

    async def test_credentials_passed_via_env_not_argv(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The token must NOT appear in the spawned process's argv.

        We intercept ``asyncio.create_subprocess_exec`` and assert two
        things: the args list contains the credential.helper config but
        NOT the token, and the subprocess env carries the token.
        """
        captured: dict[str, object] = {}

        original = asyncio.create_subprocess_exec

        async def _intercept(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            # First call is the clone itself — capture and bail with a
            # fake-failure proc so we don't waste work in the assertion path.
            if "clone" in args:
                captured["argv"] = args
                captured["env"] = kwargs.get("env", {})
            return await original(*args, **kwargs)

        monkeypatch.setattr(
            "council_agent.handlers.clone_repo.asyncio.create_subprocess_exec",
            _intercept,
        )

        # Use an unreachable URL — we don't care if the clone fails, just
        # that the right argv + env are sent.
        await clone_repo(
            CloneRepoRequest(
                task_id="creds",
                canonical_url="https://no-such-host.invalid/repo.git",
                branch="main",
                git_username="oauth2",
                git_token="super-secret-token-xyz",
            ),
            work_dir=tmp_path / "work",
        )

        argv = captured["argv"]
        env = captured["env"]
        assert isinstance(argv, tuple)
        assert isinstance(env, dict)
        # Token must be in env, not argv.
        assert "super-secret-token-xyz" not in " ".join(str(a) for a in argv)
        assert env.get("AI_COUNCIL_GIT_TOKEN") == "super-secret-token-xyz"
        assert env.get("AI_COUNCIL_GIT_USERNAME") == "oauth2"
        # Helper string IS in argv (it references env vars by name).
        joined = " ".join(str(a) for a in argv)
        assert "credential.helper=" in joined
        assert "AI_COUNCIL_GIT_TOKEN" in joined
        # HTTP/2-reset hardening rides on every forge clone (gitlab.example.com).
        assert "http.version=HTTP/1.1" in joined
        assert "http.postBuffer=" in joined
        # Parent process env is NOT polluted.
        assert "AI_COUNCIL_GIT_TOKEN" not in os.environ


# ---------------------------------------------------------------------------
# New feature branch path (base_branch != branch)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestNewBranchMode:
    async def test_creates_new_branch_from_base(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        """``base_branch`` set → clone the base, then ``checkout -b feature``."""
        _, file_url, head = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="newbr",
                canonical_url=file_url,
                branch="feature/wip",
                base_branch="main",
                depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        target = work_dir / "task-newbr"
        # HEAD is still on the base commit — checkout -b doesn't move it.
        assert out.response.head_sha == head
        # Working tree is on the new feature branch.
        current = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert current == "feature/wip"
        # New branch exists locally; was NOT pushed to upstream.
        upstream_path = Path(file_url.removeprefix("file://"))
        branches = subprocess.run(
            ["git", "-C", str(upstream_path), "branch", "--list"],
            capture_output=True, text=True, check=True,
        ).stdout
        assert "feature/wip" not in branches

    async def test_base_equals_branch_falls_back_to_legacy(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        """``base_branch == branch`` → legacy single-clone path."""
        _, file_url, head = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="same",
                canonical_url=file_url,
                branch="main",
                base_branch="main",
                depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.head_sha == head
        target = work_dir / "task-same"
        current = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert current == "main"

    async def test_missing_base_branch_falls_back_to_default(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        """New-branch mode with a non-existent base falls back to the remote
        default branch, then carves the feature branch off it."""
        _, file_url, _ = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="badbase",
                canonical_url=file_url,
                branch="feature/x",
                base_branch="no-such-base",
                depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert (work_dir / "task-badbase" / ".git").exists()


# ---------------------------------------------------------------------------
# Council-internal exclude patterns (.git/info/exclude)
# ---------------------------------------------------------------------------


class TestCouncilExcludes:
    """After clone, Council appends `.attachments/`, `__pycache__/`,
    `*.pyc` to `.git/info/exclude` so its own scratch + Python build
    noise never leak into the workspace file-tree / diff / commit.
    Local-only — the user's tracked `.gitignore` is never touched.
    """

    async def test_exclude_written_after_clone(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        _, file_url, _ = upstream_repo
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="excl", canonical_url=file_url,
                branch="main", depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        exclude = (work_dir / "task-excl" / ".git" / "info" / "exclude").read_text()
        assert ".claude/" in exclude
        assert ".attachments/" in exclude
        assert "__pycache__/" in exclude
        assert "*.pyc" in exclude

    async def test_attachments_dir_not_in_status(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        """End-to-end: a `.attachments/` dir created post-clone must
        NOT appear in `git status --porcelain` (the source the diff
        handler's untracked listing draws from)."""
        _, file_url, _ = upstream_repo
        work_dir = tmp_path / "work"
        await clone_repo(
            CloneRepoRequest(
                task_id="att", canonical_url=file_url,
                branch="main", depth=1,
            ),
            work_dir=work_dir,
        )
        target = work_dir / "task-att"
        att = target / ".attachments"
        att.mkdir()
        (att / "sample.txt").write_text("uploaded\n")
        (target / "__pycache__").mkdir()
        (target / "__pycache__" / "x.pyc").write_text("bytecode")
        claude_dir = target / ".claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text("{}\n")
        status = subprocess.run(
            ["git", "-C", str(target), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True, text=True, check=True,
        ).stdout
        assert ".attachments" not in status
        assert "__pycache__" not in status
        assert ".pyc" not in status
        assert ".claude" not in status

    async def test_exclude_idempotent_on_reclone(
        self, tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        """Re-invoking clone for an existing stand must not duplicate
        the Council block in `.git/info/exclude`."""
        _, file_url, _ = upstream_repo
        work_dir = tmp_path / "work"
        req = CloneRepoRequest(
            task_id="idem", canonical_url=file_url, branch="main", depth=1,
        )
        await clone_repo(req, work_dir=work_dir)
        exclude_path = work_dir / "task-idem" / ".git" / "info" / "exclude"
        # Manually re-run the exclude writer (idempotent guard).
        from council_agent.handlers.clone_repo import write_council_excludes

        write_council_excludes(work_dir / "task-idem")
        text = exclude_path.read_text()
        assert text.count(".attachments/") == 1


# ---------------------------------------------------------------------------
# SSH URL detection table
# ---------------------------------------------------------------------------


class TestIsSshUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "ssh://git@github.com/owner/repo.git",
            "git@github.com:owner/repo.git",
            "user@gitlab.example.com:group/repo.git",
        ],
    )
    def test_detects_ssh(self, url: str) -> None:
        assert _is_ssh_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://github.com/owner/repo.git",
            "https://oauth2:tok@gitlab.com/owner/repo.git",
            "http://localhost:8080/repo.git",
            "file:///tmp/repo",
        ],
    )
    def test_detects_https_or_other(self, url: str) -> None:
        assert _is_ssh_url(url) is False


class TestTransientErrorClassifier:
    """``_is_transient_clone_error`` — network blips retry, permanent don't."""

    def test_network_errors_are_transient(self) -> None:
        for msg in (
            "fatal: unable to access 'https://gl.example/r.git/': Could not resolve host: gl.example",
            "fatal: unable to access '...': Failed to connect to gitlab.example.com port 443: Connection timed out",
            "error: RPC failed; curl 92 HTTP/2 stream 5 was reset",
            "fatal: the remote end hung up unexpectedly",
            "fatal: unable to access '...': Connection reset by peer",
            "fatal: unable to access '...': The requested URL returned error: 503",
        ):
            assert _is_transient_clone_error(msg) is True, msg

    def test_permanent_errors_are_not_transient(self) -> None:
        for msg in (
            "fatal: Authentication failed for 'https://gl.example/r.git/'",
            "remote: Repository not found.",
            "fatal: Remote branch nonexistent not found in upstream origin",
            "fatal: could not read Username for 'https://...': terminal prompts disabled",
        ):
            assert _is_transient_clone_error(msg) is False, msg


@pytest.mark.asyncio
class TestCloneRetry:
    """``git clone`` retries on transient network failures, not permanent."""

    def _counting_intercept(
        self, monkeypatch: pytest.MonkeyPatch, *, clone_results: list,
    ) -> dict:
        """Patch create_subprocess_exec: each ``clone`` call pops the next
        result (a _FakeProc to return, or the sentinel ``"REAL"`` to delegate
        to the real binary). Non-clone calls (rev-parse, checkout) go real.
        Also no-ops asyncio.sleep so backoff doesn't slow the test.
        """
        state: dict = {"clone_calls": 0}
        original = asyncio.create_subprocess_exec

        async def _intercept(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            if "clone" in args:
                state["clone_calls"] += 1
                result = clone_results.pop(0) if clone_results else "REAL"
                if result != "REAL":
                    return result
            return await original(*args, **kwargs)

        async def _no_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(
            "council_agent.handlers.clone_repo.asyncio.create_subprocess_exec",
            _intercept,
        )
        monkeypatch.setattr(
            "council_agent.handlers.clone_repo.asyncio.sleep", _no_sleep,
        )
        return state

    async def test_permanent_error_not_retried(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = self._counting_intercept(
            monkeypatch,
            clone_results=[_FakeProc(128, "fatal: Authentication failed")],
        )
        out = await clone_repo(
            CloneRepoRequest(
                task_id="perm", canonical_url="https://x.invalid/r.git", branch="main",
            ),
            work_dir=tmp_path / "work",
        )
        assert state["clone_calls"] == 1          # no retry on permanent
        assert "non-retryable" in out.error

    async def test_transient_error_exhausts_attempts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state = self._counting_intercept(
            monkeypatch,
            clone_results=[
                _FakeProc(128, "Could not resolve host: gitlab.example.com")
                for _ in range(_CLONE_MAX_ATTEMPTS)
            ],
        )
        out = await clone_repo(
            CloneRepoRequest(
                task_id="flaky", canonical_url="https://gitlab.example.com/r.git",
                branch="main",
            ),
            work_dir=tmp_path / "work",
        )
        assert state["clone_calls"] == _CLONE_MAX_ATTEMPTS
        assert f"after {_CLONE_MAX_ATTEMPTS} attempts" in out.error

    async def test_transient_then_succeeds(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        upstream_repo: tuple[Path, str, str],
    ) -> None:
        _, file_url, head = upstream_repo
        # First clone attempt fails transiently; the second delegates to the
        # real git binary cloning the local upstream → success.
        state = self._counting_intercept(
            monkeypatch,
            clone_results=[_FakeProc(128, "Connection timed out"), "REAL"],
        )
        out = await clone_repo(
            CloneRepoRequest(task_id="recover", canonical_url=file_url, branch="main"),
            work_dir=tmp_path / "work",
        )
        assert state["clone_calls"] == 2          # retried once, then succeeded
        assert out.error == ""
        assert out.response.head_sha == head

    async def test_partial_clone_self_heals(
        self, tmp_path: Path, upstream_repo: tuple[Path, str, str],
    ) -> None:
        """A leftover dir with .git but no readable HEAD (interrupted clone)
        is cleared + re-cloned, instead of erroring 'rev-parse failed'."""
        _, file_url, head = upstream_repo
        work_dir = tmp_path / "work"
        # Seed the debris of an interrupted fetch: .git present, HEAD unreadable.
        (work_dir / "task-heal" / ".git").mkdir(parents=True)
        out = await clone_repo(
            CloneRepoRequest(task_id="heal", canonical_url=file_url, branch="main"),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.head_sha == head

    async def test_non_repo_dir_with_user_data_still_refuses(
        self, tmp_path: Path,
    ) -> None:
        """Guard preserved: a dir WITHOUT .git (possible user data) is NOT
        clobbered — only .git-bearing interrupted clones self-heal."""
        work_dir = tmp_path / "work"
        target = work_dir / "task-keep"
        target.mkdir(parents=True)
        (target / "data.txt").write_text("user content")
        out = await clone_repo(
            CloneRepoRequest(
                task_id="keep", canonical_url="https://x.invalid/r.git", branch="main",
            ),
            work_dir=work_dir,
        )
        assert "refuse to overwrite" in out.error.lower()
        assert (target / "data.txt").read_text() == "user content"


# ---------------------------------------------------------------------------
# ADR-025: clone is immune to ambient ``insteadOf`` HTTPS→SSH rewrites
# ---------------------------------------------------------------------------


def test_identity_rewrite_pins_the_clone_url() -> None:
    url = "https://gitlab.example.com/wordpress/big-crm.git"
    assert identity_url_rewrite_args(url) == [
        "-c", f"url.{url}.insteadOf={url}",
        "-c", f"url.{url}.pushInsteadOf={url}",
    ]


def test_is_permanent_clone_error_recognises_ssh_host_key() -> None:
    # The exact stderr the VM produced — host-key failure routed through the
    # transient ``could not read from remote repository`` co-symptom.
    stderr = (
        "Host key verification failed.\n"
        "fatal: Could not read from remote repository.\n"
    )
    assert is_permanent_remote_error(stderr) is True
    assert is_permanent_remote_error("Permission denied (publickey).") is True


def test_is_permanent_clone_error_ignores_transient_network() -> None:
    assert is_permanent_remote_error("fatal: unable to access: Connection timed out") is False
    assert is_permanent_remote_error("error: RPC failed; HTTP 502") is False


@pytest.mark.asyncio
class TestInsteadOfNeutralization:
    """A global ``url.<x>.insteadOf`` rewrite on the VM must NOT hijack the
    agent's HTTPS clone (the legacy install "option B" footgun). The handler
    passes an identity rewrite for the full canonical URL, which wins git's
    longest-match resolution and keeps the URL untouched.
    """

    @staticmethod
    def _bad_global_gitconfig(tmp_path: Path) -> Path:
        """A gitconfig whose insteadOf reroutes any ``file:///`` URL to a
        non-existent path — stands in for the prod ``https://``→``ssh://``
        rewrite without needing the network. The rewrite fires on the matched
        prefix ``file:///`` (shorter than the full URL), so only the handler's
        full-URL identity rewrite can defeat it.
        """
        cfg = tmp_path / "bad.gitconfig"
        cfg.write_text(
            '[url "file:///nonexistent-reroute-target/"]\n'
            "    insteadOf = file:///\n",
        )
        return cfg

    async def test_control_insteadof_actually_breaks_a_raw_clone(
        self, tmp_path: Path, upstream_repo: tuple[Path, str, str],
    ) -> None:
        """Sanity: prove the bad gitconfig really does reroute a plain
        ``git clone`` (so the success test below is meaningful, not a no-op)."""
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

    async def test_handler_clones_despite_global_insteadof(
        self,
        tmp_path: Path,
        upstream_repo: tuple[Path, str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _, file_url, head = upstream_repo
        cfg = self._bad_global_gitconfig(tmp_path)
        # The handler copies os.environ into the subprocess; inject the hostile
        # global config the same way the prod VM carries it.
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        work_dir = tmp_path / "work"
        out = await clone_repo(
            CloneRepoRequest(
                task_id="immune", canonical_url=file_url, branch="main", depth=1,
            ),
            work_dir=work_dir,
        )
        assert out.error == "", f"insteadOf hijacked the HTTPS clone: {out.error}"
        assert out.response.head_sha == head
        assert (work_dir / "task-immune" / "README.md").read_text() == "hello\n"


_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _make_upstream_repo(tmp_path: Path, name: str) -> tuple[str, str]:
    upstream = tmp_path / f"up-{name}"
    upstream.mkdir()
    _run_git(upstream, "init", "--initial-branch=main", env=_GIT_ENV)
    (upstream / "README.md").write_text(f"# {name}\n")
    _run_git(upstream, "add", "-A", env=_GIT_ENV)
    _run_git(upstream, "commit", "-m", "init", env=_GIT_ENV)
    return f"file://{upstream.resolve()}", _run_git(
        upstream, "rev-parse", "HEAD", env=_GIT_ENV,
    )


@pytest.mark.asyncio
class TestMultiRepoClone:
    """ADR-046 (M5.1.b): container stand with one clone per forge spec."""

    async def test_two_forge_repos_with_task_branch_in_each(
        self, tmp_path: Path,
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import RepoCloneSpec

        url_a, sha_a = _make_upstream_repo(tmp_path, "api")
        url_b, sha_b = _make_upstream_repo(tmp_path, "web")
        work_dir = tmp_path / "work"
        outcome = await clone_repo(
            CloneRepoRequest(
                task_id="t1", branch="feat/x",
                repos=[
                    RepoCloneSpec(name="api", kind="forge", canonical_url=url_a,
                                  branch="feat/x", base_branch="main"),
                    RepoCloneSpec(name="web", kind="forge", canonical_url=url_b,
                                  branch="feat/x", base_branch="main"),
                ],
            ),
            work_dir=work_dir,
        )
        assert outcome.error == ""
        stand = Path(outcome.response.stand_path)
        assert stand == (work_dir / "task-t1").resolve()
        # Every repo cloned into its subdir and sits on the task branch.
        for name, sha in (("api", sha_a), ("web", sha_b)):
            repo = stand / name
            assert (repo / ".git").exists()
            assert _run_git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "feat/x"
            assert _run_git(repo, "rev-parse", "HEAD") == sha
        # Per-repo outcomes + first-repo head mirror.
        by_name = {r.name: r for r in outcome.response.repo_results}
        assert by_name["api"].head_sha == sha_a
        assert by_name["api"].base_branch_used == "main"
        assert outcome.response.head_sha == sha_a

    async def test_missing_base_falls_back_to_remote_default(
        self, tmp_path: Path,
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import RepoCloneSpec

        url, sha = _make_upstream_repo(tmp_path, "api")
        outcome = await clone_repo(
            CloneRepoRequest(
                task_id="t2", branch="feat/y",
                repos=[RepoCloneSpec(
                    name="api", kind="forge", canonical_url=url,
                    branch="feat/y", base_branch="develop",  # absent upstream
                )],
            ),
            work_dir=tmp_path / "work",
        )
        assert outcome.error == ""
        assert outcome.response.repo_results[0].base_branch_used == "main"
        assert outcome.response.repo_results[0].head_sha == sha

    async def test_local_spec_is_rejected_and_fails_prepare(
        self, tmp_path: Path,
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import RepoCloneSpec

        url, _ = _make_upstream_repo(tmp_path, "api")
        outcome = await clone_repo(
            CloneRepoRequest(
                task_id="t3", branch="feat/z",
                repos=[
                    RepoCloneSpec(name="api", kind="forge", canonical_url=url,
                                  branch="feat/z", base_branch="main"),
                    RepoCloneSpec(name="lib", kind="local", branch="feat/z"),
                ],
            ),
            work_dir=tmp_path / "work",
        )
        assert "FetchLocalBundle" in outcome.error
        by_name = {r.name: r for r in outcome.response.repo_results}
        assert by_name["api"].error == ""
        assert by_name["lib"].error != ""

    async def test_invalid_repo_name_rejected(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.agent.v1 import RepoCloneSpec

        outcome = await clone_repo(
            CloneRepoRequest(
                task_id="t4", branch="b",
                repos=[RepoCloneSpec(name="../evil", kind="forge",
                                     canonical_url="file:///x", branch="b")],
            ),
            work_dir=tmp_path / "work",
        )
        assert "invalid repository name" in outcome.error

    async def test_idempotent_rerun_returns_same_heads(
        self, tmp_path: Path,
    ) -> None:
        from ai_council_proto.ai_council.agent.v1 import RepoCloneSpec

        url, sha = _make_upstream_repo(tmp_path, "api")
        req = CloneRepoRequest(
            task_id="t5", branch="feat/q",
            repos=[RepoCloneSpec(name="api", kind="forge", canonical_url=url,
                                 branch="feat/q", base_branch="main")],
        )
        work = tmp_path / "work"
        first = await clone_repo(req, work_dir=work)
        second = await clone_repo(req, work_dir=work)
        assert first.error == "" and second.error == ""
        assert second.response.repo_results[0].head_sha == sha
