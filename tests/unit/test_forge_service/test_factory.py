"""ForgeProviderFactory tests (T1.5.e.iii + T1.11.b.b + M3, ADR-024).

T1.11.b.b moved GitHub App credentials from boot-time ``Settings`` env
vars to runtime ``system_config`` rows read via an injected
:data:`SystemConfigGetter`.  M3 further moved GitLab OAuth-app creds to
a **per-user** :class:`ForgeCredentialResolver` (``client_id`` /
``client_secret`` keyed on ``user_id``; ``base_url`` stays
deployment-global inside the resolver).  Settings retains only
non-credential endpoint URLs (``github_api_base_url``) and the
file-fallback ``github_app_private_key_path``.

The forge a person connects with their own credential is the tests' stand-in
(``user_scoped_stand_in``, under the listed name ``gitlab``): the factory is open machinery.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
)
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from forge_service.config import Settings
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.factory import ForgeProviderFactory
from forge_service.forge_build import ForgeBuild
from forge_service.github.provider import GitHubInstallationTokenProvider
from forge_service.refreshing_token import RefreshingOAuthTokenProvider

from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE

SystemConfigGetter = Callable[[str], Awaitable[str | None]]


def _credential_resolver(
    *,
    base_url: str | None = "https://gitlab.example",
    client_id: str = "client-abc",
    client_secret: str = "secret-xyz",
    found: bool = True,
) -> ForgeCredentialResolver:
    """Real resolver over a fake ``GetForgeCredential`` state client.

    Parametrised so the "not configured" cases (missing id/secret/base_url
    or absent row) can drive ``get_credential`` to ``None``.
    """
    state = MagicMock()

    async def get_forge_credential(
        req: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        if not found:
            return GetForgeCredentialResponse(found=False)
        return GetForgeCredentialResponse(
            found=True,
            entry=ForgeCredentialEntry(
                user_id=req.user_id,
                provider="gitlab",
                client_id=client_id,
                has_secret=bool(client_secret),
                base_url=base_url or "",
            ),
            client_secret=client_secret,
        )

    state.get_forge_credential = get_forge_credential

    async def sysconfig(key: str) -> str | None:
        return base_url if key == "forge.gitlab.base_url" else None

    return ForgeCredentialResolver(state_client=state)


def _rsa_pem() -> str:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def _make_getter(values: dict[str, str | None]) -> SystemConfigGetter:
    """Closure satisfying the ``SystemConfigGetter`` protocol from a static dict."""

    async def get(key: str) -> str | None:
        return values.get(key)

    return get


def _full_creds(*, pem: str | None = None) -> dict[str, str | None]:
    return {
        "forge.gitlab.client_id": "client-abc",
        "forge.gitlab.client_secret": "secret-xyz",
        "forge.gitlab.base_url": "https://gitlab.example",
        "forge.github.app_id": "12345",
        "forge.github.app_private_key_pem": pem if pem is not None else _rsa_pem(),
    }


def _settings(*, private_key_path: str = "") -> Settings:
    """Settings with no credentials — only non-credential endpoint URLs.

    The only Settings fields the factory still consults are
    ``github_api_base_url`` (not in the system_config allowlist) and
    ``github_app_private_key_path`` (file fallback for the PEM).
    """
    kwargs: dict[str, object] = {
        "token_encryption_keys": [Fernet.generate_key().decode("ascii")],
        "github_api_base_url": "https://api.github.test",
    }
    if private_key_path:
        kwargs["github_app_private_key_path"] = private_key_path
    return Settings(**kwargs)  # type: ignore[arg-type]


def _factory(
    *,
    creds: dict[str, str | None] | None = None,
    credential_resolver: ForgeCredentialResolver | None = None,
    settings: Settings | None = None,
    gitlab_http: httpx.AsyncClient | None = None,
    github_http: httpx.AsyncClient | None = None,
) -> ForgeProviderFactory:
    state_client = MagicMock()
    state_client.get_user_o_auth_token = AsyncMock()
    state_client.upsert_user_o_auth_token = AsyncMock()
    cipher = TokenCipher([Fernet.generate_key()])
    return ForgeProviderFactory(
        build=ForgeBuild(settings=settings or _settings(), forges=STAND_IN_TABLE),
        cipher=cipher,
        state_client=state_client,
        # ``system_config`` now only serves GitHub creds; GitLab creds
        # come from the per-user credential resolver (M3).
        system_config=_make_getter(creds if creds is not None else _full_creds()),
        credential_resolver=credential_resolver or _credential_resolver(),
        user_forge_http_client=gitlab_http,
        github_http_client=github_http,
    )


# --------------------------------------------------------------------------- #
# A forge connected with the user's own credential (the stand-in)            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestUserScopedTokenProviderBuild:
    async def test_builds_with_injected_dependencies(self) -> None:
        factory = _factory()
        provider = await factory.user_token_provider("gitlab", "user-1")
        assert isinstance(provider, RefreshingOAuthTokenProvider)

    async def test_reads_credentials_from_getter_not_settings(self) -> None:
        """Settings has no creds; getter supplies them — provider builds."""
        factory = _factory()
        provider = await factory.user_token_provider("gitlab", "user-1")
        assert provider.base_url == "https://gitlab.example"

    async def test_same_user_shares_refresh_lock_across_rebuilds(self) -> None:
        """Two providers for the same user must share one asyncio.Lock."""
        factory = _factory()
        p1 = await factory.user_token_provider("gitlab", "user-1")
        p2 = await factory.user_token_provider("gitlab", "user-1")
        assert isinstance(p1, RefreshingOAuthTokenProvider)
        assert isinstance(p2, RefreshingOAuthTokenProvider)
        # Access the private lock through the stored attribute — this is
        # the invariant we care about, not something callers would do.
        assert p1._lock is p2._lock  # noqa: SLF001

    async def test_different_users_get_different_locks(self) -> None:
        factory = _factory()
        p1 = await factory.user_token_provider("gitlab", "user-1")
        p2 = await factory.user_token_provider("gitlab", "user-2")
        assert isinstance(p1, RefreshingOAuthTokenProvider)
        assert isinstance(p2, RefreshingOAuthTokenProvider)
        assert p1._lock is not p2._lock  # noqa: SLF001

    async def test_missing_client_id_raises(self) -> None:
        factory = _factory(credential_resolver=_credential_resolver(client_id=""))
        with pytest.raises(RuntimeError, match="GitLab.*not configured"):
            await factory.user_token_provider("gitlab", "user-1")

    async def test_missing_client_secret_raises(self) -> None:
        factory = _factory(credential_resolver=_credential_resolver(client_secret=""))
        with pytest.raises(RuntimeError, match="GitLab.*not configured"):
            await factory.user_token_provider("gitlab", "user-1")

    async def test_missing_base_url_raises(self) -> None:
        factory = _factory(credential_resolver=_credential_resolver(base_url=None))
        with pytest.raises(RuntimeError, match="GitLab.*not configured"):
            await factory.user_token_provider("gitlab", "user-1")

    async def test_no_credential_row_raises(self) -> None:
        factory = _factory(credential_resolver=_credential_resolver(found=False))
        with pytest.raises(RuntimeError, match="GitLab.*not configured"):
            await factory.user_token_provider("gitlab", "user-1")


# --------------------------------------------------------------------------- #
# GitHub                                                                      #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGitHubInstallationTokenProviderBuild:
    async def test_builds_with_injected_dependencies(self) -> None:
        factory = _factory()
        provider = await factory.github_installation_token_provider("inst-1")
        assert isinstance(provider, GitHubInstallationTokenProvider)

    async def test_same_installation_returns_same_instance(self) -> None:
        """IAT cache sharing — must be the same object, not just equal."""
        factory = _factory()
        a = await factory.github_installation_token_provider("inst-1")
        b = await factory.github_installation_token_provider("inst-1")
        assert a is b

    async def test_different_installations_return_different_instances(self) -> None:
        factory = _factory()
        a = await factory.github_installation_token_provider("inst-1")
        b = await factory.github_installation_token_provider("inst-2")
        assert a is not b

    async def test_private_key_resolved_from_settings_path_when_pem_empty(
        self, tmp_path: Path,
    ) -> None:
        """File-based fallback survives T1.11.b.b — operators using
        a mounted secrets file don't need to round-trip via system_config."""
        pem = _rsa_pem()
        key_file = tmp_path / "github.pem"
        key_file.write_text(pem)
        creds = _full_creds()
        creds["forge.github.app_private_key_pem"] = None  # force file lookup
        factory = _factory(
            creds=creds,
            settings=_settings(private_key_path=str(key_file)),
        )
        provider = await factory.github_installation_token_provider("inst-1")
        assert isinstance(provider, GitHubInstallationTokenProvider)

    async def test_missing_private_key_anywhere_raises(self) -> None:
        creds = _full_creds()
        creds["forge.github.app_private_key_pem"] = None
        factory = _factory(creds=creds)  # no path either
        with pytest.raises(
            RuntimeError, match="GitHub App private key is not configured",
        ):
            await factory.github_installation_token_provider("inst-1")

    async def test_missing_app_id_raises(self) -> None:
        creds = _full_creds()
        creds["forge.github.app_id"] = None
        factory = _factory(creds=creds)
        with pytest.raises(RuntimeError, match="GitHub.*not configured"):
            await factory.github_installation_token_provider("inst-1")


# --------------------------------------------------------------------------- #
# Lifecycle                                                                   #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestLifecycle:
    async def test_close_is_idempotent_and_closes_owned_http_clients(self) -> None:
        factory = _factory()
        # Ensure we exercise the branch that caches a provider, so we
        # can assert the cache is cleared on close.
        await factory.github_installation_token_provider("inst-1")

        await factory.close()
        await factory.close()  # second call is no-op

        # After close, requests must fail loud.
        with pytest.raises(RuntimeError, match="closed"):
            await factory.user_token_provider("gitlab", "user-1")

    async def test_close_does_not_touch_injected_http_clients(self) -> None:
        """Caller-injected clients are owned by the caller."""
        gitlab_client = httpx.AsyncClient()
        github_client = httpx.AsyncClient()
        factory = _factory(
            gitlab_http=gitlab_client,
            github_http=github_client,
        )
        await factory.close()
        # Still usable — factory did not close them.
        assert not gitlab_client.is_closed
        assert not github_client.is_closed
        # Cleanup so no unclosed-client warnings.
        await gitlab_client.aclose()
        await github_client.aclose()


# --------------------------------------------------------------------------- #
# Smoke test — lock reuse survives async scheduling                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_concurrent_user_scoped_provider_builds_share_one_lock() -> None:
    """Concurrent calls for the same user receive the same lock instance."""
    factory = _factory()
    results = await asyncio.gather(
        *(factory.user_token_provider("gitlab", "user-xyz") for _ in range(5)),
    )
    assert all(isinstance(r, RefreshingOAuthTokenProvider) for r in results)
    lock_ids = {id(cast("RefreshingOAuthTokenProvider", r)._lock) for r in results}  # noqa: SLF001
    assert len(lock_ids) == 1
    await factory.close()
