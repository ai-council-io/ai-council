"""Tests for the ``push`` handler (T8.3.2, ADR-024 §4 Gitpod pattern).

Real git fixtures (mirror of ``test_commit.py``) so we exercise the
actual ``git push`` subprocess against a local bare-repo upstream — no
network, no real forge.  The bare upstream is what allows us to verify
the "credential helper invoked, push lands" flow end-to-end without
mocking subprocess or git.

Credential mint side is exercised via a small ``_FakeDispatcher`` that
satisfies the AgentRpcDispatcher.call surface — same kind of fake the
T8.3.1.b ``test_fetch_push_credential.py`` suite uses.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentRpcResponse,
    PushRequest,
    RequestPushCredentialResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from council_agent.git_unpushed import (
    BASIS_BRANCH_ABSENT,
    BASIS_REMOTE_REF,
    resolve_unpushed,
)
from council_agent.handlers import push as push_handler
from council_agent.handlers.push import (
    PushOutcome,
    _resolve_remote_urls,
    push,
)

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

    Without this, ``git commit`` (and clones from the bare upstream)
    fails on hosts without a global ``user.email`` / ``user.name``.
    Also pins ``GIT_CONFIG_GLOBAL`` / ``GIT_CONFIG_SYSTEM`` so a host
    git config (a credential helper, signing key, ...) doesn't bleed
    into the test.
    """
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.test")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.test")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")


@pytest.fixture
def upstream_and_clone(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    """Build a bare upstream + a working clone with one commit on ``main``.

    Yields ``(work_dir, task_dir, upstream)``.  The clone has its
    ``origin`` remote pointed at the bare repo so a real ``git push``
    will land there.  Bare repos accept any credentials including the
    test ``oauth2:fake-tok`` — good enough for the helper-invoked path.
    """
    upstream = tmp_path / "upstream.git"
    upstream.mkdir()
    _run_git(upstream, "init", "--bare", "--initial-branch=main")

    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    _run_git(task_dir, "add", "README.md")
    _run_git(task_dir, "commit", "-m", "initial")
    _run_git(task_dir, "remote", "add", "origin", str(upstream))
    yield work_dir, task_dir, upstream


def _ok_credential_response() -> AgentRpcResponse:
    return AgentRpcResponse(
        request_id="ignored",
        error="",
        request_push_credential=RequestPushCredentialResponse(
            username="oauth2",
            token="fake-tok",
            expires_at=Timestamp(seconds=1700000000, nanos=0),
        ),
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await push(
            PushRequest(
                task_id="", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/x",
            ),
            work_dir=tmp_path,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert isinstance(out, PushOutcome)
        assert "task_id" in out.error

    async def test_disallowed_task_id_rejected(self, tmp_path: Path) -> None:
        out = await push(
            PushRequest(
                task_id="../etc", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/x",
            ),
            work_dir=tmp_path,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "disallowed" in out.error.lower()

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        out = await push(
            PushRequest(
                task_id="ghost", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/x",
            ),
            work_dir=tmp_path,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "does not exist" in out.error

    async def test_empty_remote_rejected(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, _, _ = upstream_and_clone
        out = await push(
            PushRequest(
                task_id="abc", remote="", branch="main",
                provider="github", provider_repo_id="acme/x",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "remote" in out.error.lower()

    async def test_empty_branch_rejected(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, _, _ = upstream_and_clone
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="",
                provider="github", provider_repo_id="acme/x",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "branch" in out.error.lower()

    async def test_empty_provider_rejected(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, _, _ = upstream_and_clone
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="", provider_repo_id="acme/x",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "provider" in out.error.lower()

    async def test_empty_provider_repo_id_rejected(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, _, _ = upstream_and_clone
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="github", provider_repo_id="",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "provider_repo_id" in out.error.lower()


# ---------------------------------------------------------------------------
# Happy path — real git push to bare upstream
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHappyPath:
    async def test_pushes_branch_to_bare_upstream(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, task_dir, upstream = upstream_and_clone
        local_head = _run_git(task_dir, "rev-parse", "HEAD")

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())

        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/alpha",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error == "", f"unexpected error: {out.error}"
        assert out.response.pushed_sha == local_head
        assert out.response.remote_ref == "refs/heads/main"

        # Bare upstream's main now points at the same SHA.
        upstream_head = _run_git(upstream, "rev-parse", "refs/heads/main")
        assert upstream_head == local_head

    async def test_credential_mint_called_jit_with_provider_and_repo_id(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, _, _ = upstream_and_clone
        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())

        await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )

        dispatcher.call.assert_awaited_once()
        kwargs = dispatcher.call.await_args.kwargs
        # The fetch helper builds the typed request — assert provider
        # and provider_repo_id flowed through from the PushRequest.
        cred_payload = kwargs["request_push_credential"]
        assert cred_payload.provider == "gitlab"
        assert cred_payload.provider_repo_id == "42"


# ---------------------------------------------------------------------------
# Credential injection — env, not argv
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCredentialsViaEnvNotArgv:
    async def test_token_in_subprocess_env_never_in_argv(
        self,
        upstream_and_clone: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The token MUST land in the subprocess env, NOT on argv.

        We wrap ``asyncio.create_subprocess_exec`` so we can inspect
        what the handler actually launched.  Same pattern as the
        T2.5.g end-to-end clone test.
        """
        work_dir, _, _ = upstream_and_clone
        captured: list[dict[str, Any]] = []

        # Save the real fn before monkeypatching so the wrapper can
        # call it for both the rev-parse pre-flight and the actual git
        # push (we want the real subprocess plumbing for HEAD detection
        # but only need to inspect the push spawn).
        real = asyncio.create_subprocess_exec

        async def _capturing(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            captured.append({"argv": list(args), "env": kwargs.get("env")})
            return await real(*args, **kwargs)

        monkeypatch.setattr(
            "council_agent.handlers.push.asyncio.create_subprocess_exec",
            _capturing,
        )

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())

        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/alpha",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error == "", f"unexpected error: {out.error}"

        # Find the push spawn (skip the rev-parse pre-flight).
        push_spawns = [c for c in captured if "push" in c["argv"]]
        assert len(push_spawns) == 1, (
            f"expected exactly one push spawn, got: {captured}"
        )
        spawn = push_spawns[0]
        argv: list[str] = spawn["argv"]
        env: dict[str, str] = spawn["env"]

        # Token MUST appear in env.
        assert env.get("AI_COUNCIL_GIT_TOKEN") == "fake-tok"
        assert env.get("AI_COUNCIL_GIT_USERNAME") == "oauth2"

        # Token MUST NOT appear in argv (visible in ``ps``).
        for arg in argv:
            assert "fake-tok" not in str(arg), (
                f"token leaked into argv: {arg!r} (full argv: {argv})"
            )
        # Defence-in-depth: the credential helper snippet must reference
        # env vars by name, not embed the token.  The handler now passes
        # TWO ``-c credential.helper=...`` args — first an empty reset
        # to wipe the chain (so OS keychains don't get tried first and
        # potentially hang), then our inline shell helper.  Find the
        # one that actually defines the helper body.
        helper_args = [
            argv[i + 1] for i, a in enumerate(argv)
            if a == "-c" and str(argv[i + 1]).startswith("credential.helper=")
        ]
        helper_with_body = next(
            (h for h in helper_args if "$AI_COUNCIL_GIT_TOKEN" in str(h)),
            None,
        )
        assert helper_with_body is not None, (
            f"expected one ``-c credential.helper=...`` arg referencing "
            f"$AI_COUNCIL_GIT_TOKEN; got helper args: {helper_args!r}"
        )
        assert "fake-tok" not in str(helper_with_body)


# ---------------------------------------------------------------------------
# Credential mint failures propagate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCredentialFailures:
    async def test_no_active_stream_surfaces_as_error(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        """``agent_rpc_dispatcher=None`` means the helper raises
        ``NoActiveStreamError``; the handler turns it into a clean
        ``PushOutcome.error`` rather than letting the exception
        propagate up to the dispatcher (which would crash the inbound
        loop)."""
        work_dir, _, _ = upstream_and_clone
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/alpha",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=None,
        )
        assert out.error
        assert (
            "no active" in out.error.lower()
            or "controlchannel" in out.error.lower()
        )

    async def test_council_credential_error_propagates_in_error_field(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        from council_agent.agent_rpc_dispatcher import AgentRpcError

        work_dir, _, _ = upstream_and_clone
        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(
            side_effect=AgentRpcError("user not connected to forge"),
        )

        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="github", provider_repo_id="acme/alpha",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error
        assert "user not connected to forge" in out.error
        # The helper wraps with "credential mint failed" preamble so
        # the operator UI can distinguish mint-side failures from push
        # subprocess failures.
        assert "credential mint" in out.error.lower()


# ---------------------------------------------------------------------------
# Push subprocess failures propagate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestPushSubprocessFailure:
    async def test_unknown_remote_surfaces_as_error(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        """Pushing to a remote that doesn't exist must surface git's
        diagnostic verbatim (well, wrapped) — operator needs to see
        why the push didn't land."""
        work_dir, _, _ = upstream_and_clone
        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())

        out = await push(
            PushRequest(
                task_id="abc", remote="nowhere", branch="main",
                provider="github", provider_repo_id="acme/alpha",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error
        assert "git push failed" in out.error.lower()
        # Git's error mentions the unknown remote name.
        assert "nowhere" in out.error or "remote" in out.error.lower()


@pytest.mark.asyncio
class TestMultiRepoPush:
    """ADR-046 (M5.4): repo_name pushes from the container-stand subdir."""

    async def test_repo_name_pushes_from_subdir(self, tmp_path: Path) -> None:
        upstream = tmp_path / "upstream.git"
        upstream.mkdir()
        _run_git(upstream, "init", "--bare", "--initial-branch=main")
        work_dir = tmp_path / "work"
        repo_dir = work_dir / "task-abc" / "api"
        repo_dir.mkdir(parents=True)
        _run_git(repo_dir, "init", "--initial-branch=main")
        (repo_dir / "a.txt").write_text("1\n")
        _run_git(repo_dir, "add", "-A")
        _run_git(repo_dir, "commit", "-m", "init")
        _run_git(repo_dir, "remote", "add", "origin", str(upstream))

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42", repo_name="api",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error == "", out.error
        assert out.response.pushed_sha == _run_git(
            repo_dir, "rev-parse", "HEAD",
        )
        # The bare upstream actually received the branch.
        assert _run_git(upstream, "rev-parse", "main") == out.response.pushed_sha

    async def test_invalid_repo_name_rejected(self, tmp_path: Path) -> None:
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42",
                repo_name="../evil",
            ),
            work_dir=tmp_path,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "invalid repo_name" in out.error

    async def test_missing_subdir_is_clean_error(self, tmp_path: Path) -> None:
        (tmp_path / "task-abc").mkdir()
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42", repo_name="ghost",
            ),
            work_dir=tmp_path,
            agent_rpc_dispatcher=AsyncMock(),
        )
        assert "does not exist" in out.error


# ---------------------------------------------------------------------------
# ADR-025: push is immune to ambient ``insteadOf`` HTTPS→SSH rewrites
#
# Incident 2026-08-21. Three pushes in thirteen seconds, all 503. The real
# sentence reached only the audit_log:
#
#     git push failed (exit 128): Host key verification failed.
#     fatal: Could not read from remote repository.
#
# An ADR-025 push is HTTPS with a JIT-minted token; the only way it lands on
# SSH is a ``url.git@<host>:.insteadOf=https://<host>/`` rewrite in the git
# config of the user the agent runs as. Clone had been made immune to exactly
# that on 2026-06-22 — push had not, because naming a REMOTE was assumed to be
# immunity. It is not: git resolves ``remote.origin.url`` and rewrites the
# result.
# ---------------------------------------------------------------------------


def _hostile_gitconfig(tmp_path: Path, *, key: str = "insteadOf") -> Path:
    """A gitconfig rerouting every ``file:///`` URL to a path that does not
    exist — the local stand-in for the prod ``https://`` → ``ssh://`` rewrite,
    with no network involved. The rewrite matches on the SHORT prefix
    ``file:///``, so only a full-URL identity pin can outrank it.
    """
    cfg = tmp_path / f"hostile-{key}.gitconfig"
    cfg.write_text(
        '[url "file:///nonexistent-reroute-target/"]\n'
        f"    {key} = file:///\n",
    )
    return cfg


@pytest.fixture
def upstream_and_clone_by_url(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    """Same as ``upstream_and_clone`` but ``origin`` is a ``file://`` URL.

    The default fixture points ``origin`` at a bare filesystem path, which no
    ``url.<base>.insteadOf`` prefix can match. A URL is what a real forge
    remote is, and it is what the rewrite bites.
    """
    upstream = tmp_path / "upstream.git"
    upstream.mkdir()
    _run_git(upstream, "init", "--bare", "--initial-branch=main")

    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    _run_git(task_dir, "add", "README.md")
    _run_git(task_dir, "commit", "-m", "initial")
    _run_git(task_dir, "remote", "add", "origin", f"file://{upstream.resolve()}")
    yield work_dir, task_dir, upstream


@pytest.mark.asyncio
class TestInsteadOfNeutralization:
    async def test_control_a_raw_push_by_remote_name_is_hijacked(
        self, tmp_path: Path, upstream_and_clone_by_url: tuple[Path, Path, Path],
    ) -> None:
        """Sanity, and the assertion that makes the next two meaningful: a
        plain ``git push origin main`` DOES get rerouted under this config.

        This is the claim the old code got wrong. If it ever stops holding,
        the success tests below become no-ops that pass forever.
        """
        _, task_dir, _ = upstream_and_clone_by_url
        result = subprocess.run(
            ["git", "push", "origin", "main"],
            cwd=str(task_dir), capture_output=True, text=True, check=False,
            env={
                **os.environ,
                "GIT_CONFIG_GLOBAL": str(_hostile_gitconfig(tmp_path)),
                "GIT_CONFIG_SYSTEM": "/dev/null",
            },
        )
        assert result.returncode != 0, (
            "a push NAMED BY REMOTE was not rerouted — bad test setup"
        )

    async def test_handler_pushes_despite_global_insteadof(
        self,
        tmp_path: Path,
        upstream_and_clone_by_url: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        work_dir, task_dir, upstream = upstream_and_clone_by_url
        local_head = _run_git(task_dir, "rev-parse", "HEAD")
        # The handler copies os.environ into the subprocess; inject the hostile
        # config the same way a prod VM carries it.
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(_hostile_gitconfig(tmp_path)))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )

        assert out.error == "", f"insteadOf hijacked the push: {out.error}"
        assert _run_git(upstream, "rev-parse", "refs/heads/main") == local_head

    async def test_handler_pushes_despite_global_pushinsteadof(
        self,
        tmp_path: Path,
        upstream_and_clone_by_url: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``pushInsteadOf`` is a SEPARATE rewrite table git consults only when
        pushing — the exact table an operator sets for "read over HTTPS, write
        over SSH". Pinning ``insteadOf`` alone would leave this open, and this
        is the one operation it hijacks.
        """
        work_dir, task_dir, upstream = upstream_and_clone_by_url
        local_head = _run_git(task_dir, "rev-parse", "HEAD")
        cfg = _hostile_gitconfig(tmp_path, key="pushInsteadOf")
        control = subprocess.run(
            ["git", "push", "origin", "main"],
            cwd=str(task_dir), capture_output=True, text=True, check=False,
            env={
                **os.environ,
                "GIT_CONFIG_GLOBAL": str(cfg),
                "GIT_CONFIG_SYSTEM": "/dev/null",
            },
        )
        assert control.returncode != 0, "pushInsteadOf did not fire — bad test setup"

        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")
        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )

        assert out.error == "", f"pushInsteadOf hijacked the push: {out.error}"
        assert _run_git(upstream, "rev-parse", "refs/heads/main") == local_head

    async def test_pin_uses_the_raw_config_url_not_the_rewritten_one(
        self, tmp_path: Path, upstream_and_clone_by_url: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``git remote get-url`` reports the url AFTER the rewrite — i.e. the
        SSH form on precisely the machine this defence exists for. Pinning that
        would pin the breakage, so the resolver reads the raw config value.
        """
        _, task_dir, upstream = upstream_and_clone_by_url
        raw_url = f"file://{upstream.resolve()}"
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(_hostile_gitconfig(tmp_path)))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/dev/null")

        # What the naive implementation would have used:
        rewritten = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(task_dir), capture_output=True, text=True, check=False,
            env={**os.environ},
        ).stdout.strip()
        assert rewritten.startswith("file:///nonexistent-reroute-target/"), (
            "git remote get-url did not apply the rewrite — the premise of "
            "this test no longer holds"
        )

        assert await _resolve_remote_urls(task_dir, "origin") == [raw_url]

    async def test_resolver_prefers_pushurl_and_keeps_both(
        self, upstream_and_clone_by_url: tuple[Path, Path, Path],
    ) -> None:
        """When a remote carries an explicit ``pushurl`` git pushes THERE, so
        that URL has to be pinned too — and ``url`` stays pinned because a push
        can still consult it."""
        _, task_dir, upstream = upstream_and_clone_by_url
        push_url = f"file://{upstream.resolve()}"
        _run_git(task_dir, "config", "remote.origin.pushurl", push_url)
        urls = await _resolve_remote_urls(task_dir, "origin")
        assert urls[0] == push_url
        assert all(u for u in urls)

    async def test_unresolvable_remote_still_pushes(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        """A missing pin is a lost defence, never a broken push: an unknown
        remote name must not turn into a refusal before git ever runs."""
        _, task_dir, _ = upstream_and_clone
        assert await _resolve_remote_urls(task_dir, "no-such-remote") == []

    async def test_bare_url_as_remote_is_pinned(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        """Callers may pass a URL where a remote name is expected; it is still
        a URL the rewrite table would bite."""
        _, task_dir, _ = upstream_and_clone
        url = "https://gl.example.test/group/repo.git"
        assert await _resolve_remote_urls(task_dir, url) == [url]


@pytest.mark.asyncio
class TestPermanentFailureIsNamedAndNotRetryable:
    async def test_ssh_host_key_failure_is_marked_non_retryable(
        self, upstream_and_clone: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The 503 the operator saw said "transient, press retry" about an
        error no retry can fix, and said nothing about the cause. The handler
        now names both."""
        work_dir, _, _ = upstream_and_clone

        class _Failing:
            returncode = 128

            async def communicate(self) -> tuple[bytes, bytes]:
                return (
                    b"",
                    b"Host key verification failed.\r\n"
                    b"fatal: Could not read from remote repository.\n",
                )

        # ``Any`` rather than the repo's usual ``object``: this forwards
        # straight into ``create_subprocess_exec``, whose keyword parameters are
        # concretely typed, so ``object`` makes every one of them a type error.
        async def fake_exec(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            if "push" in args:
                return _Failing()
            return await _real_exec(*args, **kwargs)

        _real_exec = asyncio.create_subprocess_exec
        monkeypatch.setattr(
            "council_agent.handlers.push.asyncio.create_subprocess_exec", fake_exec,
        )

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )

        assert "non-retryable" in out.error
        assert "Host key verification failed" in out.error
        # The remedy travels WITH the error: this string is what the operator
        # reads in the toast, and it is the only thing that tells them which
        # machine to fix and how.
        assert "insteadOf" in out.error
        assert "--unset-all" in out.error

    async def test_ordinary_rejection_stays_retryable(
        self, upstream_and_clone: tuple[Path, Path, Path],
    ) -> None:
        """A non-fast-forward IS worth another try after a rebase — it must not
        inherit the permanent wording."""
        work_dir, task_dir, upstream = upstream_and_clone
        # Diverge the upstream so the push is rejected.
        _run_git(task_dir, "push", "origin", "main")
        other = task_dir.parent / "other"
        _run_git(task_dir.parent, "clone", str(upstream), str(other))
        (other / "THEIRS.md").write_text("theirs\n")
        _run_git(other, "add", "THEIRS.md")
        _run_git(other, "commit", "-m", "theirs")
        _run_git(other, "push", "origin", "main")
        (task_dir / "OURS.md").write_text("ours\n")
        _run_git(task_dir, "add", "OURS.md")
        _run_git(task_dir, "commit", "-m", "ours")

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="main",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error != ""
        assert "non-retryable" not in out.error


# ---------------------------------------------------------------------------
# The push must leave the LOCAL repo knowing it happened
#
# `clone_repo` clones `--single-branch`, which narrows the remote's fetch
# refspec to the base branch. git updates a remote-tracking ref on push only
# for refs that refspec MAPS, so a task branch's ref is never written — and
# everything downstream (`resolve_unpushed`, the unpushed count, the per-commit
# `pushed` flag) reads exactly that ref.
#
# Measured live 2026-08-26 on a two-repo stand: push succeeded, the forge had
# the branch, and `git for-each-ref refs/remotes` listed only `origin/master`.
# ---------------------------------------------------------------------------


@pytest.fixture
def single_branch_clone(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    """A clone made the way `clone_repo` makes them: `--single-branch`.

    The sibling `upstream_and_clone` fixture builds its remote with
    `git remote add`, which installs the WILDCARD refspec
    `+refs/heads/*:refs/remotes/origin/*` — under that, git writes the
    remote-tracking ref itself and the defect is unreachable. A test on that
    fixture passes with or without the fix, which is why this one exists.
    """
    upstream = tmp_path / "upstream.git"
    upstream.mkdir()
    _run_git(upstream, "init", "--bare", "--initial-branch=main")

    seed = tmp_path / "seed"
    seed.mkdir()
    _run_git(seed, "init", "--initial-branch=main")
    (seed / "README.md").write_text("hello\n")
    _run_git(seed, "add", "README.md")
    _run_git(seed, "commit", "-m", "initial")
    _run_git(seed, "remote", "add", "origin", str(upstream))
    _run_git(seed, "push", "origin", "main")

    work_dir = tmp_path / "work"
    work_dir.mkdir()
    task_dir = work_dir / "task-abc"
    _run_git(work_dir, "clone", "--single-branch", "--branch=main",
             str(upstream), str(task_dir))
    # The task branch, opened the way `clone_repo` opens one.
    _run_git(task_dir, "checkout", "-b", "feature/x")
    (task_dir / "work.txt").write_text("task work\n")
    _run_git(task_dir, "add", "work.txt")
    _run_git(task_dir, "commit", "-m", "task work")
    yield work_dir, task_dir, upstream


@pytest.mark.asyncio
class TestRemoteTrackingRefIsRecorded:
    async def test_the_fixture_really_narrows_the_refspec(
        self, single_branch_clone: tuple[Path, Path, Path],
    ) -> None:
        """The precondition, asserted rather than assumed.

        If this fixture ever produced a wildcard refspec, every other test in
        this class would pass because GIT wrote the ref — proving nothing about
        the handler. This is the row whose answer is known in advance.
        """
        _, task_dir, _ = single_branch_clone
        refspecs = _run_git(
            task_dir, "config", "--get-all", "remote.origin.fetch",
        ).splitlines()
        assert refspecs == ["+refs/heads/main:refs/remotes/origin/main"]
        # And the task branch is genuinely NOT covered by it.
        assert not any("feature/x" in r or "*" in r for r in refspecs)

    async def test_push_records_the_remote_tracking_ref(
        self, single_branch_clone: tuple[Path, Path, Path],
    ) -> None:
        work_dir, task_dir, _ = single_branch_clone
        local_head = _run_git(task_dir, "rev-parse", "HEAD")
        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())

        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="feature/x",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )

        assert out.error == "", f"unexpected error: {out.error}"
        recorded = _run_git(
            task_dir, "rev-parse", "refs/remotes/origin/feature/x",
        )
        assert recorded == local_head

    async def test_the_unpushed_count_goes_quiet_after_a_push(
        self, single_branch_clone: tuple[Path, Path, Path],
    ) -> None:
        """The property the OPERATOR sees, not just the ref's existence.

        This is the whole point: before the fix the panel kept reporting the
        pushed commits as unpushed for ever, because `resolve_unpushed` found
        no remote ref and fell back to the task anchor.
        """
        work_dir, task_dir, _ = single_branch_clone
        base = _run_git(task_dir, "rev-parse", "HEAD~1")

        before = await resolve_unpushed(task_dir, base_commit=base)
        assert (before.basis, before.count) == (BASIS_BRANCH_ABSENT, 1)

        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())
        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="feature/x",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )
        assert out.error == ""

        after = await resolve_unpushed(task_dir, base_commit=base)
        assert (after.basis, after.count) == (BASIS_REMOTE_REF, 0)

    async def test_a_failed_ref_write_does_not_fail_the_push(
        self, single_branch_clone: tuple[Path, Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The push already landed on the forge — it may not be reported failed.

        Telling the operator the push failed invites a retry of something that
        already succeeded, and they cannot un-push. A stale count is the lesser
        wrong, and the handler logs it.
        """
        work_dir, task_dir, upstream = single_branch_clone
        local_head = _run_git(task_dir, "rev-parse", "HEAD")

        async def _refuse(*_args: object, **_kwargs: object) -> str:
            return "git update-ref exited 1: simulated failure"

        monkeypatch.setattr(
            push_handler, "_record_remote_tracking_ref", _refuse,
        )
        dispatcher = AsyncMock()
        dispatcher.call = AsyncMock(return_value=_ok_credential_response())

        out = await push(
            PushRequest(
                task_id="abc", remote="origin", branch="feature/x",
                provider="gitlab", provider_repo_id="42",
            ),
            work_dir=work_dir,
            agent_rpc_dispatcher=dispatcher,
        )

        assert out.error == ""
        assert out.response.pushed_sha == local_head
        # And the push really did land, so "success" was the truth.
        assert _run_git(
            upstream, "rev-parse", "refs/heads/feature/x",
        ) == local_head
