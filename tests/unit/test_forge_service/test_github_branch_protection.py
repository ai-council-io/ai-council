"""GitHubAdapter.get_branch_protection (T8.3.3, ADR-024).

Verifies the adapter surface for ``GET /repos/{owner}/{repo}/branches/{branch}/protection``
including the 404 → ``ForgeBranchProtection(protected=False)`` invariant
and the restrictions → ``allowed_pushers`` flattening (users + teams).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.adapter import ForgeBranchProtection, PushToken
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


def _client(handler):
    transport = httpx.MockTransport(handler)
    return build_github_client(
        "https://api.github.com",
        _NoopInstallationTokenProvider(),
        transport=transport,
    )


# ---------------------------------------------------------------------------
# 404 → unprotected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_404_means_branch_is_unprotected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/alpha/branches/main/protection"
        return httpx.Response(404, json={"message": "Branch not protected"})

    async with _client(handler) as c:
        protection = await GitHubAdapter(c).get_branch_protection(
            "acme/alpha", "main",
        )

    assert protection == ForgeBranchProtection(protected=False)


@pytest.mark.asyncio
async def test_403_propagates_so_admin_scope_misconfig_is_visible() -> None:
    """403 means the installation token isn't admin-scoped.  Operator
    must fix the App permissions; surfacing a "no protection" false
    negative would be worse than the loud failure."""
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Resource not accessible"})

    async with _client(handler) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await GitHubAdapter(c).get_branch_protection("acme/alpha", "main")


# ---------------------------------------------------------------------------
# Happy path — full payload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_payload_maps_all_fields() -> None:
    """Realistic payload from the GitHub branch-protection API.

    Covers required reviews, status checks, force-push toggle, and a
    mixed users+teams ``restrictions`` block."""
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "url": "https://api.github.com/.../protection",
            "required_pull_request_reviews": {
                "required_approving_review_count": 2,
                "dismiss_stale_reviews": True,
            },
            "required_status_checks": {
                "strict": True,
                "contexts": ["ci/build", "ci/test"],
            },
            "allow_force_pushes": {"enabled": True},
            "restrictions": {
                "users": [
                    {"login": "alice", "id": 1},
                    {"login": "bob", "id": 2},
                ],
                "teams": [
                    {"slug": "core", "id": 10},
                ],
            },
        })

    async with _client(handler) as c:
        protection = await GitHubAdapter(c).get_branch_protection(
            "acme/alpha", "main",
        )

    assert protection.protected is True
    assert protection.required_approvals == 2
    assert protection.required_status_checks == ("ci/build", "ci/test")
    assert protection.allows_force_push is True
    # Users first (in payload order), then teams.
    assert protection.allowed_pushers == (
        "user:alice",
        "user:bob",
        "team:core",
    )
    # GitHub doesn't expose a per-user force-push allow-list in the
    # protection-rules API — field stays empty by design.
    assert protection.force_push_allowed_users == ()


@pytest.mark.asyncio
async def test_minimal_payload_when_subobjects_absent() -> None:
    """When a section isn't configured, GitHub omits the entire nested
    object (rather than emitting an empty one).  Defaults must apply."""
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "url": "https://api.github.com/.../protection",
            # required_pull_request_reviews absent
            # required_status_checks absent
            # allow_force_pushes absent
            # restrictions absent
        })

    async with _client(handler) as c:
        protection = await GitHubAdapter(c).get_branch_protection(
            "acme/alpha", "main",
        )

    assert protection == ForgeBranchProtection(protected=True)


@pytest.mark.asyncio
async def test_status_checks_with_no_contexts() -> None:
    """Some repos enable required-status-checks with an empty contexts
    list (typical scaffold).  Should map to empty tuple, not crash."""
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "required_status_checks": {"strict": False, "contexts": []},
        })

    async with _client(handler) as c:
        protection = await GitHubAdapter(c).get_branch_protection(
            "acme/alpha", "main",
        )

    assert protection.required_status_checks == ()


@pytest.mark.asyncio
async def test_slash_bearing_branch_url_encoded() -> None:
    """``release/2026.04`` becomes one path segment, not two.

    Inspect ``raw_path`` (the bytes actually sent on the wire) — httpx's
    ``.path`` accessor decodes ``%2F`` for caller convenience and would
    pass this assertion misleadingly.  Same nuance documented in T1.3.b
    GitLab tests.
    """
    observed: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.url.raw_path)
        return httpx.Response(404, json={})

    async with _client(handler) as c:
        await GitHubAdapter(c).get_branch_protection(
            "acme/alpha", "release/2026.04",
        )

    assert observed == [
        b"/repos/acme/alpha/branches/release%2F2026.04/protection",
    ]


@pytest.mark.asyncio
async def test_restrictions_user_without_login_is_skipped() -> None:
    """Defensive: if GitHub ever omits the login on a user entry, we
    skip it rather than emitting ``user:None``."""
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "restrictions": {
                "users": [
                    {"login": "alice"},
                    {"id": 99},  # no login
                    {"login": ""},  # empty login → also skipped
                ],
                "teams": [],
            },
        })

    async with _client(handler) as c:
        protection = await GitHubAdapter(c).get_branch_protection(
            "acme/alpha", "main",
        )

    assert protection.allowed_pushers == ("user:alice",)
