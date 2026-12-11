"""GitHubAdapter list_repos tests (T1.4.a, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from forge_service.adapter import PushToken, Repo
from forge_service.github import GitHubAdapter, build_github_client
from forge_service.github.auth import InstallationToken


class _NoopInstallationTokenProvider:
    async def get_installation_token(self) -> InstallationToken:
        return InstallationToken("iat", datetime.now(UTC) + timedelta(hours=1))

    async def refresh_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("iat-2", datetime.now(UTC) + timedelta(hours=1))

    async def mint_push_token(  # pragma: no cover
        self, repo: str | None = None,
    ) -> PushToken:
        raise NotImplementedError


def _repo(
    id_: int = 101,
    full_name: str = "acme/alpha",
    private: bool = True,
    default_branch: str | None = "main",
    description: str | None = "seed",
    clone_url: str | None = None,
) -> dict[str, Any]:
    return {
        "id": id_,
        "name": full_name.split("/", 1)[1],
        "full_name": full_name,
        "private": private,
        "owner": {"login": full_name.split("/", 1)[0]},
        "clone_url": clone_url or f"https://github.com/{full_name}.git",
        "default_branch": default_branch,
        "description": description,
    }


def _client(handler):
    transport = httpx.MockTransport(handler)
    return build_github_client(
        "https://api.github.com", _NoopInstallationTokenProvider(), transport=transport,
    )


@pytest.mark.asyncio
async def test_list_repos_unwraps_repositories_field_and_maps_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/installation/repositories"
        assert request.url.params["per_page"] == "100"
        return httpx.Response(200, json={
            "total_count": 2,
            "repository_selection": "selected",
            "repositories": [
                _repo(1, "acme/alpha", private=True),
                _repo(2, "acme/beta", private=False),
            ],
        })

    async with _client(handler) as c:
        repos = await GitHubAdapter(c).list_repos()

    assert len(repos) == 2
    assert isinstance(repos[0], Repo)
    # provider_repo_id is ``owner/repo`` — same as full_name — because
    # GitHub's collection endpoints require that slug in the URL path.
    assert repos[0].provider_repo_id == "acme/alpha"
    assert repos[0].full_name == "acme/alpha"
    assert repos[0].canonical_url == "https://github.com/acme/alpha.git"
    assert repos[0].default_branch == "main"
    assert repos[0].private is True
    assert repos[1].private is False


@pytest.mark.asyncio
async def test_list_repos_follows_pagination_across_wrapped_pages() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "total_count": 3,
                    "repository_selection": "selected",
                    "repositories": [_repo(1), _repo(2, "acme/beta")],
                },
                headers={
                    "Link": (
                        '<https://api.github.com/installation/repositories?page=2>; '
                        'rel="next"'
                    ),
                },
            )
        return httpx.Response(
            200,
            json={
                "total_count": 3,
                "repository_selection": "selected",
                "repositories": [_repo(3, "acme/gamma")],
            },
        )

    async with _client(handler) as c:
        repos = await GitHubAdapter(c).list_repos()

    assert [r.provider_repo_id for r in repos] == [
        "acme/alpha",
        "acme/beta",
        "acme/gamma",
    ]
    assert calls == 2


@pytest.mark.asyncio
async def test_list_repos_defaults_default_branch_to_main_on_empty_repo() -> None:
    """Freshly-initialised repos return ``default_branch: null``."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "total_count": 1,
            "repository_selection": "all",
            "repositories": [_repo(default_branch=None)],
        })

    async with _client(handler) as c:
        [repo] = await GitHubAdapter(c).list_repos()

    assert repo.default_branch == "main"


@pytest.mark.asyncio
async def test_list_repos_preserves_description_null() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "total_count": 1,
            "repository_selection": "all",
            "repositories": [_repo(description=None)],
        })

    async with _client(handler) as c:
        [repo] = await GitHubAdapter(c).list_repos()

    # ADR-024: description is optional on Repo — pass through None rather
    # than coercing to "" so the UI can distinguish "no description" from
    # "empty description".
    assert repo.description is None


def test_github_adapter_declares_provider_literal() -> None:
    assert GitHubAdapter.provider == "github"
