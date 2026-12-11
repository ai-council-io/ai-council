"""Tests for the ``discover_local_origin`` activity (ADR-033).

Real ``git`` binary, real on-disk repo — fixture pattern mirrors
``tests/unit/test_council_agent/test_clone_repo.py``.  state-service is
mocked because the activity only needs ``ListForgeInstallations``.
"""
from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    ForgeRepo,
    ListReposResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ForgeInstallation,
    ListForgeInstallationsResponse,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS, AuthMethod
from orchestrator_service.activities.discover_local_origin import (
    LocalDiscoveryResult,
    discover_local_origin,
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
def projects_dir(tmp_path: Path) -> Iterator[Path]:
    """Patch ``settings.projects_dir`` to a tmp tree."""
    with patch(
        "orchestrator_service.activities.discover_local_origin.settings",
        MagicMock(
            projects_dir=tmp_path,
            state_service_host="state-service:50054",
            forge_service_host="forge-service:50059",
        ),
    ):
        yield tmp_path


def _make_repo(parent: Path, name: str, *, origin: str | None) -> str:
    """Create a tmp git repo under ``parent/<name>`` with one commit.

    Returns the HEAD sha.  When ``origin`` is set, configures ``origin``
    remote at that URL.
    """
    repo = parent / name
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
    if origin:
        _run_git(repo, "remote", "add", "origin", origin, env=git_env)
    return head


def _patch_state_stub(
    installations: list[ForgeInstallation],
    repos: list[ForgeRepo] | None = None,
    *,
    repos_on: str = "gitlab",
):  # noqa: ANN202
    """Mock state-service ListForgeInstallations + forge-service ListRepos.

    ``create_stub`` is patched to return one shared mock for both the
    state-service (installation match) and forge-service (live repo list
    fallback) calls. ``repos`` drives the forge-service ``ListRepos`` fallback
    for the forge ``repos_on`` — every other forge lists nothing, as a user's
    repositories on one forge are not theirs on another; default empty so the
    installation-only cases still fall through.
    """
    mock_stub = AsyncMock()

    async def _list(req):  # noqa: ANN001
        # Filter by provider to mirror the real DB layer.
        matching = [i for i in installations if i.provider == req.provider]
        return ListForgeInstallationsResponse(installations=matching)

    async def _list_repos(req):  # noqa: ANN001
        return ListReposResponse(repos=(repos or []) if req.provider == repos_on else [])

    mock_stub.list_forge_installations = AsyncMock(side_effect=_list)
    mock_stub.list_repos = AsyncMock(side_effect=_list_repos)
    mock_channel = MagicMock()
    return patch(
        "orchestrator_service.activities.discover_local_origin.create_stub",
        return_value=(mock_stub, mock_channel),
    )


def _path(projects_dir: Path, name: str) -> str:
    """Compose the repository_url that the activity expects."""
    return str(projects_dir / name)


@pytest.mark.asyncio
class TestValidation:
    async def test_path_traversal_rejected(self, projects_dir: Path) -> None:
        # An absolute path outside the projects_dir mount must be rejected.
        with pytest.raises(ValueError, match="resolves outside"):
            await discover_local_origin("/etc", "u1", "main")

    async def test_missing_branch_rejected(self, projects_dir: Path) -> None:
        with pytest.raises(ValueError, match="branch"):
            await discover_local_origin(_path(projects_dir, "project"), "u1", "")

    async def test_empty_repository_url_rejected(self, projects_dir: Path) -> None:
        with pytest.raises(ValueError, match="repository_url"):
            await discover_local_origin("", "u1", "main")

    async def test_missing_directory_raises(self, projects_dir: Path) -> None:
        with pytest.raises(ValueError, match="does not exist"):
            await discover_local_origin(
                _path(projects_dir, "ghost-project"), "u1", "main",
            )


@pytest.mark.asyncio
class TestDiscovery:
    async def test_no_git_returns_empty_origin(self, projects_dir: Path) -> None:
        (projects_dir / "p1").mkdir()
        result = await discover_local_origin(_path(projects_dir, "p1"), "u1", "main")
        assert isinstance(result, LocalDiscoveryResult)
        assert result.origin_url == ""
        assert result.matched_repo_id == ""

    async def test_no_origin_remote(self, projects_dir: Path) -> None:
        head = _make_repo(projects_dir, "p1", origin=None)
        result = await discover_local_origin(_path(projects_dir, "p1"), "u1", "main")
        assert result.origin_url == ""
        assert result.head_sha == head
        assert result.matched_repo_id == ""

    async def test_origin_unmatched_falls_back(self, projects_dir: Path) -> None:
        head = _make_repo(
            projects_dir, "p1",
            origin="https://gl.example.test/team/repo.git",
        )
        # Installation list contains a different repo on a different host.
        installations = [
            ForgeInstallation(
                id="i1", user_id="u1", provider="gitlab",
                installation_id="123",
                repos_json=json.dumps([
                    {"id": "999", "url": "https://other.test/team/repo.git"},
                ]),
            ),
        ]
        with _patch_state_stub(installations):
            result = await discover_local_origin(
                _path(projects_dir, "p1"), "u1", "main",
            )
        assert result.origin_url == "https://gl.example.test/team/repo.git"
        assert result.head_sha == head
        assert result.matched_repo_id == ""

    async def test_origin_matched(self, projects_dir: Path) -> None:
        _make_repo(
            projects_dir, "p1",
            origin="https://gl.example.test/team/repo.git",
        )
        installations = [
            ForgeInstallation(
                id="i1", user_id="u1", provider="github",
                installation_id="123",
                repos_json=json.dumps([
                    {"id": "42", "url": "https://gl.example.test/team/repo.git"},
                ]),
            ),
        ]
        with _patch_state_stub(installations):
            result = await discover_local_origin(
                _path(projects_dir, "p1"), "u1", "main",
            )
        assert result.matched_provider == "github"
        assert result.matched_repo_id == "42"
        assert result.matched_installation_id == "123"

    async def test_origin_match_ignores_dot_git_suffix(
        self, projects_dir: Path,
    ) -> None:
        _make_repo(
            projects_dir, "p1",
            origin="https://gl.example.test/team/repo.git",
        )
        # Installation lists URL without .git suffix — should still match.
        installations = [
            ForgeInstallation(
                id="i1", user_id="u1", provider="github",
                installation_id="123",
                repos_json=json.dumps([
                    {"id": "42", "url": "https://gl.example.test/team/repo"},
                ]),
            ),
        ]
        with _patch_state_stub(installations):
            result = await discover_local_origin(
                _path(projects_dir, "p1"), "u1", "main",
            )
        assert result.matched_repo_id == "42"

    async def test_scp_like_ssh_origin_matches_https_installation(
        self, projects_dir: Path,
    ) -> None:
        # Regression: a scp-like SSH remote (``git@host:path`` — the default
        # form for SSH clones) must match a forge installation that lists the
        # repo by its HTTPS URL.  ``urlparse`` can't parse scp syntax, so this
        # used to fall through to the bundle path (host working tree leaks).
        _make_repo(
            projects_dir, "pssh",
            origin="git@gl.example.test:team/repo.git",
        )
        installations = [
            ForgeInstallation(
                id="i1", user_id="u1", provider="github",
                installation_id="123",
                repos_json=json.dumps([
                    {"id": "42", "url": "https://gl.example.test/team/repo.git"},
                ]),
            ),
        ]
        with _patch_state_stub(installations):
            result = await discover_local_origin(
                _path(projects_dir, "pssh"), "u1", "main",
            )
        assert result.matched_provider == "github"
        assert result.matched_repo_id == "42"
        # Path A clones + persists the reconstructed HTTPS URL, NOT the raw SSH
        # origin (the agent refuses to clone scp-like SSH remotes).
        assert result.matched_canonical_url == "https://gl.example.test/team/repo.git"
        assert result.origin_url == "git@gl.example.test:team/repo.git"

    async def test_gitlab_origin_matches_via_live_repo_list(
        self, projects_dir: Path,
    ) -> None:
        # GitLab has no forge_installation row (the connection lives in
        # user_oauth_token), so the installation match misses. The live
        # forge-service ListRepos fallback must match the origin and resolve
        # provider / repo_id / canonical_url — this is what makes Tier 1
        # auto-promotion work for GitLab at all.
        _make_repo(
            projects_dir, "pgl",
            origin="git@gitlab.example.com:in/git_test.git",  # scp-like SSH
        )
        repos = [
            ForgeRepo(
                provider_repo_id="90",
                full_name="in/git_test",
                canonical_url="https://gitlab.example.com/in/git_test.git",
                default_branch="main",
            ),
        ]
        with _patch_state_stub([], repos=repos):  # NO installations
            result = await discover_local_origin(
                _path(projects_dir, "pgl"), "u1", "main",
            )
        assert result.matched_provider == "gitlab"
        assert result.matched_repo_id == "90"
        assert result.matched_canonical_url == "https://gitlab.example.com/in/git_test.git"
        assert result.matched_installation_id == ""  # user-scoped, no install

    async def test_each_forge_is_asked_the_way_it_is_connected(
        self, projects_dir: Path,
    ) -> None:
        """The installation cache is read for the forges connected by App installation, and
        only for them — nothing writes an installation row for any other (the GitHub App
        install flow is the one writer); every forge connected with the person's own
        credential is listed live. Both sets come from the shared forge list."""
        _make_repo(projects_dir, "pask", origin="https://nowhere.example.test/a/b.git")
        installed = {k for k, v in FORGE_PROVIDERS.items() if AuthMethod.APP_INSTALLATION in v.auth_methods}
        with _patch_state_stub([]) as create_stub:
            await discover_local_origin(_path(projects_dir, "pask"), "u1", "main")
        stub = create_stub.return_value[0]
        asked_cache = {c.args[0].provider for c in stub.list_forge_installations.call_args_list}
        asked_live = {c.args[0].provider for c in stub.list_repos.call_args_list}
        assert installed and asked_cache == installed
        assert asked_live == set(FORGE_PROVIDERS) - installed

    async def test_gitlab_live_list_no_match_falls_back_to_bundle(
        self, projects_dir: Path,
    ) -> None:
        # Origin not among the user's GitLab repos → no match → bundle path.
        _make_repo(
            projects_dir, "pgl2",
            origin="git@gitlab.example.com:someone/other.git",
        )
        repos = [
            ForgeRepo(
                provider_repo_id="90",
                full_name="in/git_test",
                canonical_url="https://gitlab.example.com/in/git_test.git",
                default_branch="main",
            ),
        ]
        with _patch_state_stub([], repos=repos):
            result = await discover_local_origin(
                _path(projects_dir, "pgl2"), "u1", "main",
            )
        assert result.matched_repo_id == ""
        assert result.origin_url == "git@gitlab.example.com:someone/other.git"
