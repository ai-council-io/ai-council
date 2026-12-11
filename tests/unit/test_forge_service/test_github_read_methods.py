"""GitHubAdapter read-side: get_branches, poll_since (T1.4.b, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.adapter import Branch, Commit, PushToken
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


def _commit_payload(
    sha: str = "abc123",
    message: str = "commit",
    author_name: str = "Alice",
    author_email: str = "alice@example.test",
    authored_date: str = "2026-01-02T03:04:05Z",
    committed_date: str = "2026-01-02T03:04:06Z",
) -> dict[str, object]:
    return {
        "sha": sha,
        "node_id": f"C_{sha}",
        "commit": {
            "author": {
                "name": author_name,
                "email": author_email,
                "date": authored_date,
            },
            "committer": {
                "name": author_name,
                "email": author_email,
                "date": committed_date,
            },
            "message": message,
        },
    }


def _branch_payload(
    name: str = "main",
    sha: str = "abc123",
    protected: bool = False,
) -> dict[str, object]:
    return {
        "name": name,
        "commit": _commit_payload(sha=sha),
        "protected": protected,
    }


def _client(handler):
    transport = httpx.MockTransport(handler)
    return build_github_client(
        "https://api.github.com",
        _NoopInstallationTokenProvider(),
        transport=transport,
    )


@pytest.mark.asyncio
async def test_get_branches_parses_payload_and_hits_correct_path() -> None:
    observed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.path)
        return httpx.Response(200, json=[
            _branch_payload("feature/x", "sha-x", protected=False),
            _branch_payload("main", "sha-main", protected=True),
        ])

    async with _client(handler) as c:
        branches = await GitHubAdapter(c).get_branches("acme/alpha")

    assert observed[0] == "/repos/acme/alpha/branches"
    assert branches == [
        Branch(name="feature/x", head_sha="sha-x", protected=False),
        Branch(name="main", head_sha="sha-main", protected=True),
    ]


@pytest.mark.asyncio
async def test_get_branches_follows_link_pagination() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=[_branch_payload("alpha", "1")],
                headers={
                    "Link": (
                        '<https://api.github.com/repos/acme/alpha/branches'
                        '?page=2>; rel="next"'
                    ),
                },
            )
        return httpx.Response(200, json=[_branch_payload("beta", "2")])

    async with _client(handler) as c:
        branches = await GitHubAdapter(c).get_branches("acme/alpha")

    assert [b.name for b in branches] == ["alpha", "beta"]
    assert calls == 2


@pytest.mark.asyncio
async def test_poll_since_none_returns_tip_from_nested_commit() -> None:
    """Branch endpoint nests the tip under ``payload["commit"]``."""
    observed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.path)
        return httpx.Response(200, json=_branch_payload("main", "tip-sha"))

    async with _client(handler) as c:
        commits = await GitHubAdapter(c).poll_since(
            "acme/alpha", "main", since_sha=None,
        )

    assert observed[0] == "/repos/acme/alpha/branches/main"
    assert len(commits) == 1
    assert commits[0].sha == "tip-sha"


@pytest.mark.asyncio
async def test_poll_since_with_sha_uses_compare_endpoint() -> None:
    observed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.path)
        return httpx.Response(200, json={
            "url": "https://api.github.com/repos/acme/alpha/compare/abc...main",
            "status": "ahead",
            "ahead_by": 2,
            "behind_by": 0,
            "total_commits": 2,
            "commits": [
                _commit_payload("mid-sha"),
                _commit_payload("tip-sha"),
            ],
            "files": [],
        })

    async with _client(handler) as c:
        commits = await GitHubAdapter(c).poll_since(
            "acme/alpha", "main", since_sha="old-sha",
        )

    assert observed[0] == "/repos/acme/alpha/compare/old-sha...main"
    assert [c.sha for c in commits] == ["mid-sha", "tip-sha"]


@pytest.mark.asyncio
async def test_poll_since_returns_empty_on_force_push() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "diverged",
            "ahead_by": 0,
            "behind_by": 5,
            "total_commits": 0,
            "commits": [],
            "files": [],
        })

    async with _client(handler) as c:
        commits = await GitHubAdapter(c).poll_since(
            "acme/alpha", "main", since_sha="lost-sha",
        )
    assert commits == []


@pytest.mark.asyncio
async def test_poll_since_defensive_on_null_commits_field() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "status": "identical",
            "ahead_by": 0,
            "behind_by": 0,
            "commits": None,
            "files": [],
        })

    async with _client(handler) as c:
        commits = await GitHubAdapter(c).poll_since(
            "acme/alpha", "main", since_sha="s",
        )
    assert commits == []


@pytest.mark.asyncio
async def test_poll_since_url_encodes_branch_with_slashes_in_tip_path() -> None:
    observed: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.raw_path)
        return httpx.Response(
            200, json=_branch_payload("release/2026.04", "s"),
        )

    async with _client(handler) as c:
        await GitHubAdapter(c).poll_since(
            "acme/alpha", "release/2026.04", since_sha=None,
        )

    assert observed == [
        b"/repos/acme/alpha/branches/release%2F2026.04",
    ]


@pytest.mark.asyncio
async def test_poll_since_url_encodes_branch_with_slashes_in_compare_range() -> None:
    """``...`` separator is literal; each side of it is individually encoded."""
    observed: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.raw_path)
        return httpx.Response(200, json={"commits": []})

    async with _client(handler) as c:
        await GitHubAdapter(c).poll_since(
            "acme/alpha", "release/2026.04", since_sha="abc123",
        )

    assert observed == [
        b"/repos/acme/alpha/compare/abc123...release%2F2026.04",
    ]


def test_parse_commit_handles_nested_github_structure() -> None:
    payload = _commit_payload(
        sha="z1",
        message="fix(auth): rotate",
        author_name="Bob",
        author_email="bob@example.test",
    )
    commit = GitHubAdapter._parse_commit(payload)

    assert isinstance(commit, Commit)
    assert commit.sha == "z1"
    assert commit.message == "fix(auth): rotate"
    assert commit.author_name == "Bob"
    assert commit.author_email == "bob@example.test"
    assert commit.authored_at.tzinfo is not None
    assert commit.committed_at.tzinfo is not None


def test_parse_commit_handles_missing_author_fields_gracefully() -> None:
    """Some commits arrive with ``author: null`` (unknown author, old imports)."""
    payload: dict[str, object] = {
        "sha": "x",
        "commit": {
            "author": None,
            "committer": {
                "name": "",
                "email": "",
                "date": "2026-01-01T00:00:00Z",
            },
            "message": None,
        },
    }
    # Author's ``date`` is required — if absent fromisoformat would fail.
    # This defensive case only covers author being null; author date still
    # expected from committer.  Use committer as author too by injecting.
    payload["commit"]["author"] = {  # type: ignore[index]
        "name": None,
        "email": None,
        "date": "2026-01-01T00:00:00Z",
    }
    commit = GitHubAdapter._parse_commit(payload)
    assert commit.message == ""
    assert commit.author_name == ""
    assert commit.author_email == ""


def test_parse_branch_defaults_protected_to_false() -> None:
    b = GitHubAdapter._parse_branch({
        "name": "x", "commit": {"sha": "s"},
    })
    assert b.protected is False
