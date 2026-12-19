"""A pasted token after it is stored: resolved, used, refused, and swapped in (ADR-213)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ForgeCredentialEntry,
    GetForgeCredentialRequest,
    GetForgeCredentialResponse,
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    UserOAuthToken,
)
from ai_council_shared.forge_providers import AuthMethod
from cryptography.fernet import Fernet
from forge_service.credential_resolver import ForgeCredentialResolver
from forge_service.crypto import TokenCipher
from forge_service.errors import ForgeReauthRequiredError
from forge_service.pasted_token import PastedTokenProvider
from forge_service.refreshing_token import TokenStore
from forge_service.token_auth import BearerRefreshAuth

_CIPHER = TokenCipher([Fernet.generate_key()])


class _State:
    def __init__(self, *, method: str = "personal_token", expires: datetime | None = None,
                 found: bool = True) -> None:
        self.method = method
        self.expires = expires
        self.found = found

    async def get_forge_credential(
        self, get_forge_credential_request: GetForgeCredentialRequest,
    ) -> GetForgeCredentialResponse:
        req = get_forge_credential_request
        return GetForgeCredentialResponse(found=True, entry=ForgeCredentialEntry(
            user_id=req.user_id, provider=req.provider, base_url="https://git.example.test",
            auth_method=self.method,
        ))

    async def get_user_o_auth_token(
        self, get_user_o_auth_token_request: GetUserOAuthTokenRequest,
    ) -> GetUserOAuthTokenResponse:
        if not self.found:
            return GetUserOAuthTokenResponse(found=False)
        expires = Timestamp(seconds=int(self.expires.timestamp())) if self.expires else Timestamp()
        return GetUserOAuthTokenResponse(found=True, token=UserOAuthToken(
            user_id=get_user_o_auth_token_request.user_id, provider="gitlab",
            access_token_enc=_CIPHER.encrypt("pasted"), expires_at=expires,
        ))

    async def upsert_user_o_auth_token(self, *_: object) -> object:
        raise AssertionError("a pasted token is never rewritten by its provider")


def _provider(state: _State) -> PastedTokenProvider:
    return PastedTokenProvider(
        user_id="u-1", provider="gitlab", instance_url="https://git.example.test/",
        store=TokenStore(state_client=state, cipher=_CIPHER, http_client=httpx.AsyncClient()),  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
class TestPastedTokenProvider:
    async def test_the_token_is_used_as_it_was_given(self) -> None:
        provider = _provider(_State())
        assert provider.base_url == "https://git.example.test"
        assert await provider.get_access_token() == "pasted"
        push = await provider.mint_push_token()
        assert (push.token, push.expires_at) == ("pasted", None)

    async def test_a_refusal_by_the_forge_asks_for_a_new_token(self) -> None:
        provider = _provider(_State())
        requests: list[httpx.Request] = []

        def refuse(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(401)

        async with httpx.AsyncClient(auth=BearerRefreshAuth(provider), transport=httpx.MockTransport(refuse)) as client:
            with pytest.raises(ForgeReauthRequiredError, match="paste a new one"):
                await client.get(provider.base_url + "/projects")
        (request,) = requests
        assert request.headers["Authorization"] == "Bearer pasted"

    async def test_a_passed_expiry_asks_for_a_new_token_without_asking_the_forge(self) -> None:
        state = _State(expires=datetime.now(UTC) - timedelta(days=1))
        with pytest.raises(ForgeReauthRequiredError, match="expired on"):
            await _provider(state).get_access_token()

    async def test_no_token_on_file_asks_for_one(self) -> None:
        with pytest.raises(ForgeReauthRequiredError, match="no token on file"):
            await _provider(_State(found=False)).mint_push_token()


@pytest.mark.asyncio
class TestTheCredentialSaysHowTheUserConnected:
    async def test_a_pasted_token_row_resolves_without_an_application(self) -> None:
        credential = await ForgeCredentialResolver(state_client=_State()).get_credential(
            "u-1", "gitlab",
        )
        assert credential is not None
        assert (credential.auth_method, credential.base_url) == (
            AuthMethod.PERSONAL_TOKEN, "https://git.example.test",
        )
        with pytest.raises(RuntimeError, match="no OAuth application"):
            _ = credential.app

    async def test_a_row_from_before_migration_078_is_an_application_row(self) -> None:
        """An empty method is an older state-service; its rows without a pair are incomplete."""
        credential = await ForgeCredentialResolver(state_client=_State(method="")).get_credential(
            "u-1", "gitlab",
        )
        assert credential is None


def test_every_connect_moves_the_generation_even_before_anything_was_cached() -> None:
    resolver = ForgeCredentialResolver(state_client=_State())
    assert resolver.generation("u-1", "gitlab") == 0
    resolver.invalidate("u-1", "gitlab")
    resolver.invalidate("u-1", "gitlab")
    assert resolver.generation("u-1", "gitlab") == 2
    assert resolver.generation("u-2", "gitlab") == 0
    resolver.invalidate("u-1")
    assert resolver.generation("u-1", "gitlab") == 3
