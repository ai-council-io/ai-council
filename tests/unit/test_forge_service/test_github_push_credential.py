"""GitHubAdapter.get_push_credential tests (T1.4.d, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.adapter import PushCredential, PushToken
from forge_service.github import GitHubAdapter, build_github_client
from forge_service.github.auth import InstallationToken


class _MintingInstallationTokenProvider:
    """Records mint calls + returns a scripted PushToken.

    Also satisfies the rest of the :class:`InstallationTokenProvider`
    Protocol so it can be passed to ``build_github_client`` (which the
    adapter needs even though these methods aren't exercised here).
    """

    def __init__(self, push: PushToken) -> None:
        self._push = push
        self.mint_calls: list[str | None] = []

    async def get_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("api", datetime.now(UTC) + timedelta(hours=1))

    async def refresh_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("api-2", datetime.now(UTC) + timedelta(hours=1))

    async def mint_push_token(self, repo: str | None = None) -> PushToken:
        self.mint_calls.append(repo)
        return self._push


class _ExplodingInstallationTokenProvider:
    async def get_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("x", datetime.now(UTC))

    async def refresh_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("y", datetime.now(UTC))

    async def mint_push_token(self, repo: str | None = None) -> PushToken:
        raise RuntimeError("JWT exchange failed")


def _stub_handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
    """Adapter constructor needs a client — this handler is never reached."""
    return httpx.Response(500)


@pytest.mark.asyncio
async def test_get_push_credential_wraps_mint_with_x_access_token_username() -> None:
    expires = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    provider = _MintingInstallationTokenProvider(
        PushToken(token="ghs_short_lived", expires_at=expires),
    )

    async with build_github_client(
        "https://api.github.com", provider,
        transport=httpx.MockTransport(_stub_handler),
    ) as client:
        adapter = GitHubAdapter(client, token_provider=provider)
        cred = await adapter.get_push_credential("acme/alpha")

    assert isinstance(cred, PushCredential)
    # ADR-024 §4: GitHub uses ``x-access-token:<IAT>@<repo>`` for git push.
    assert cred.username == "x-access-token"
    assert cred.token == "ghs_short_lived"
    assert cred.expires_at == expires


@pytest.mark.asyncio
async def test_get_push_credential_narrows_repo_scope_to_provider_repo_id() -> None:
    """GitHub installation tokens MAY be scoped to one repo; adapter passes it through."""
    provider = _MintingInstallationTokenProvider(
        PushToken(token="t", expires_at=datetime.now(UTC) + timedelta(minutes=10)),
    )

    async with build_github_client(
        "https://api.github.com", provider,
        transport=httpx.MockTransport(_stub_handler),
    ) as client:
        adapter = GitHubAdapter(client, token_provider=provider)
        await adapter.get_push_credential("acme/alpha")
        await adapter.get_push_credential("other-org/repo")

    # Each call narrows scope to exactly the repo passed in.
    assert provider.mint_calls == ["acme/alpha", "other-org/repo"]


@pytest.mark.asyncio
async def test_get_push_credential_propagates_provider_errors() -> None:
    provider = _ExplodingInstallationTokenProvider()

    async with build_github_client(
        "https://api.github.com", provider,
        transport=httpx.MockTransport(_stub_handler),
    ) as client:
        adapter = GitHubAdapter(client, token_provider=provider)
        with pytest.raises(RuntimeError, match="JWT exchange failed"):
            await adapter.get_push_credential("acme/alpha")


@pytest.mark.asyncio
async def test_get_push_credential_without_token_provider_raises() -> None:
    """Adapter constructed without a provider can't mint — fail loud."""
    provider = _MintingInstallationTokenProvider(
        PushToken(token="t", expires_at=datetime.now(UTC)),
    )
    async with build_github_client(
        "https://api.github.com", provider,
        transport=httpx.MockTransport(_stub_handler),
    ) as client:
        adapter = GitHubAdapter(client)  # token_provider omitted
        with pytest.raises(
            RuntimeError, match="requires an InstallationTokenProvider",
        ):
            await adapter.get_push_credential("acme/alpha")


def test_push_token_still_frozen_slots_after_promotion() -> None:
    """Regression guard — moving the type across modules must not drop invariants."""
    params = PushToken.__dataclass_params__  # type: ignore[attr-defined]
    assert params.frozen is True
    assert params.slots is True
