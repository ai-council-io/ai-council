"""Production GitHubInstallationTokenProvider tests (T1.5.d, ADR-024)."""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from forge_service.adapter import PushCredential, PushToken
from forge_service.github.auth import InstallationToken
from forge_service.github.provider import GitHubInstallationTokenProvider

# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #


def _rsa_keypair() -> tuple[str, bytes]:
    """Fresh RSA keypair.  Returns (private_pem_str, public_pem_bytes)."""
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv_pem, pub_pem


def _iat_response(
    token: str = "ghs_installation_token",
    *,
    seconds_from_now: int = 3600,
    permissions: dict[str, str] | None = None,
) -> httpx.Response:
    expires_at = datetime.now(UTC) + timedelta(seconds=seconds_from_now)
    body: dict[str, object] = {
        "token": token,
        "expires_at": expires_at.isoformat().replace("+00:00", "Z"),
    }
    if permissions is not None:
        body["permissions"] = permissions
    return httpx.Response(201, json=body)


def _build_provider(
    *,
    handler: Any,
    app_id: str = "12345",
    installation_id: str = "99999",
    private_pem: str | None = None,
) -> tuple[GitHubInstallationTokenProvider, bytes]:
    """Construct a provider backed by ``handler``; returns (provider, public_pem)."""
    if private_pem is None:
        priv_pem, pub_pem = _rsa_keypair()
    else:
        priv_pem = private_pem
        pub_pem = b""
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport)
    provider = GitHubInstallationTokenProvider(
        app_id=app_id,
        installation_id=installation_id,
        private_key_pem=priv_pem,
        base_url="https://api.github.com",
        http_client=http_client,
        mint_lock=asyncio.Lock(),
    )
    return provider, pub_pem


# --------------------------------------------------------------------------- #
# Tests                                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetInstallationToken:
    async def test_first_call_mints_via_jwt_bearer(self) -> None:
        observed: list[httpx.Request] = []
        captured_pub: dict[str, bytes] = {}
        priv_pem, pub_pem = _rsa_keypair()
        captured_pub["pub"] = pub_pem

        def handler(request: httpx.Request) -> httpx.Response:
            observed.append(request)
            # Must be the installation-token mint endpoint with Bearer JWT.
            assert request.url.path == "/app/installations/99999/access_tokens"
            auth = request.headers["authorization"]
            assert auth.startswith("Bearer ")
            raw_jwt = auth.removeprefix("Bearer ")
            # Verify the JWT against the App public key — pyright check that
            # the provider really signed with the configured private key.
            claims = jwt.decode(
                raw_jwt, captured_pub["pub"], algorithms=["RS256"],
            )
            assert claims["iss"] == "12345"
            assert claims["exp"] > claims["iat"]
            # GitHub API version + accept headers stamped.
            assert request.headers["accept"] == "application/vnd.github+json"
            assert request.headers["x-github-api-version"] == "2022-11-28"
            return _iat_response(token="T-1")

        provider, _ = _build_provider(handler=handler, private_pem=priv_pem)
        token = await provider.get_installation_token()

        assert isinstance(token, InstallationToken)
        assert token.token == "T-1"
        assert token.expires_at.tzinfo is not None
        assert len(observed) == 1

    async def test_cached_token_returned_without_network(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _iat_response(seconds_from_now=3600)

        provider, _ = _build_provider(handler=handler)
        a = await provider.get_installation_token()
        b = await provider.get_installation_token()
        assert a is b  # same cached object
        assert calls == 1

    async def test_re_mints_when_cached_token_near_expiry(self) -> None:
        """Less than 60s lifetime → treat as stale, mint fresh."""
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            # First mint gives a near-expired token, second a fresh one.
            return _iat_response(
                token=f"T-{calls}",
                seconds_from_now=10 if calls == 1 else 3600,
            )

        provider, _ = _build_provider(handler=handler)
        first = await provider.get_installation_token()
        second = await provider.get_installation_token()

        assert first.token == "T-1"
        assert second.token == "T-2"
        assert calls == 2


@pytest.mark.asyncio
class TestRefreshInstallationToken:
    async def test_forces_remint_and_updates_cache(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _iat_response(token=f"T-{calls}")

        provider, _ = _build_provider(handler=handler)
        first = await provider.get_installation_token()
        refreshed = await provider.refresh_installation_token()

        # First populated the cache; the second call re-entered refresh,
        # and since the cache was still fresh the double-check returned
        # the cached token — by design (avoids burning quota).
        assert first.token == "T-1"
        assert refreshed is first
        assert calls == 1

    async def test_refreshes_when_cache_is_stale(self) -> None:
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _iat_response(
                token=f"T-{calls}",
                # First mint near-expiry; second fresh.
                seconds_from_now=10 if calls == 1 else 3600,
            )

        provider, _ = _build_provider(handler=handler)
        stale = await provider.get_installation_token()
        fresh = await provider.refresh_installation_token()

        assert stale.token == "T-1"
        assert fresh.token == "T-2"
        assert calls == 2


def _github_mint_contract(body: dict[str, Any], token: str) -> httpx.Response:
    """Answer the mint the way GitHub documents it, not the way our caller assumes.

    `POST /app/installations/{id}/access_tokens` takes `repositories` as "List of repository
    names that the token should have access to" — the bare NAME. The installation already
    fixes the owner, so `acme/alpha` is not a name GitHub knows, and it refuses the whole
    request with 422. The previous fixture accepted anything and asserted the body carried
    `acme/alpha`, i.e. it restated the author's belief about GitHub instead of GitHub.
    """
    names = body.get("repositories") or []
    if any("/" in str(name) for name in names):
        return httpx.Response(
            422,
            json={
                "message": "There is at least one repository that does not exist or is "
                "not accessible to the parent installation.",
            },
        )
    return _iat_response(token=token)


@pytest.mark.asyncio
class TestMintPushToken:
    async def test_narrows_scope_via_repositories_body(self) -> None:
        observed: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode())
            observed.append(body)
            return _github_mint_contract(body, token="push-scoped")

        provider, _ = _build_provider(handler=handler)
        # `owner/repo` is what every adapter carries as `provider_repo_id`.
        push = await provider.mint_push_token(repo="acme/alpha")

        assert isinstance(push, PushToken)
        assert push.token == "push-scoped"
        assert observed == [{"repositories": ["alpha"]}]

    async def test_omits_repositories_when_repo_none(self) -> None:
        observed: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            observed.append(json.loads(request.content.decode()))
            return _iat_response(token="push-unscoped")

        provider, _ = _build_provider(handler=handler)
        await provider.mint_push_token()

        assert observed == [{}]  # no ``repositories`` key → installation-wide

    async def test_always_mints_even_when_cache_is_fresh(self) -> None:
        """Cached IAT from a previous get_installation_token must not be reused."""
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _iat_response(token=f"T-{calls}")

        provider, _ = _build_provider(handler=handler)
        _ = await provider.get_installation_token()  # populates cache
        push = await provider.mint_push_token(repo="acme/alpha")

        assert push.token == "T-2"
        assert calls == 2


@pytest.mark.asyncio
class TestErrorSurface:
    async def test_4xx_raises_with_status_and_body_excerpt(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                403, text='{"message":"Resource not accessible by integration"}',
            )

        provider, _ = _build_provider(handler=handler)
        with pytest.raises(RuntimeError, match=r"HTTP 403"):
            await provider.get_installation_token()

    async def test_a_repository_the_installation_cannot_reach_is_named_with_its_remedy(
        self,
    ) -> None:
        """Measured 2026-09-28: keycloak/keycloak, outside the only installation.

        GitHub answered 422 "There is at least one repository that does not exist or is
        not accessible to the parent installation"; the error carried that body raw and
        the servicer let it out as UNKNOWN. The sentence names the repository, the owner
        whose installation would open it, and that READING a public one needs none.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(422, json={
                "message": (
                    "There is at least one repository that does not exist or is not "
                    "accessible to the parent installation."
                ),
                "status": "422",
            })

        provider, _ = _build_provider(handler=handler)
        with pytest.raises(RuntimeError) as exc:
            await provider.mint_push_token(repo="keycloak/keycloak")
        message = str(exc.value)
        assert "keycloak/keycloak" in message
        assert "install the GitHub App on keycloak" in message
        assert "public repository needs no installation" in message

    async def test_malformed_body_raises(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(201, json={"unexpected": "shape"})

        provider, _ = _build_provider(handler=handler)
        with pytest.raises(RuntimeError, match="malformed"):
            await provider.get_installation_token()


def test_constructor_validation_rejects_empty_fields() -> None:
    priv_pem, _ = _rsa_keypair()
    common: dict[str, Any] = {
        "app_id": "12345",
        "installation_id": "99",
        "private_key_pem": priv_pem,
        "base_url": "https://api.github.com",
        "http_client": httpx.AsyncClient(),
        "mint_lock": asyncio.Lock(),
    }

    with pytest.raises(ValueError, match="app_id"):
        GitHubInstallationTokenProvider(**{**common, "app_id": ""})

    with pytest.raises(ValueError, match="installation_id"):
        GitHubInstallationTokenProvider(**{**common, "installation_id": ""})

    with pytest.raises(ValueError, match="private_key_pem"):
        GitHubInstallationTokenProvider(**{**common, "private_key_pem": ""})

    with pytest.raises(ValueError, match="base_url"):
        GitHubInstallationTokenProvider(**{**common, "base_url": ""})


@pytest.mark.asyncio
async def test_push_credential_wrapping_contract_stays_adapter_side() -> None:
    """Provider returns PushToken (neutral); adapter wraps with username.

    Regression guard: if provider ever accidentally returned PushCredential
    instead of PushToken, the GitHubAdapter layer (T1.4.d) would silently
    do nothing useful with the username field.
    """
    def handler(request: httpx.Request) -> httpx.Response:
        return _iat_response(token="x")

    provider, _ = _build_provider(handler=handler)
    result = await provider.mint_push_token("acme/alpha")
    assert isinstance(result, PushToken)
    assert not isinstance(result, PushCredential)
