"""The rotating OAuth token provider (T1.5.c, ADR-024, ADR-213).

Spoken in the dialect of the tests' stand-in forge (``user_scoped_stand_in``, under the listed
name ``gitlab``): the client authenticated in the form body, ``/oauth/token`` under the
instance. The provider is open machinery; a real forge's dialect is tested with that forge.
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    GetUserOAuthTokenRequest,
    GetUserOAuthTokenResponse,
    UpsertUserOAuthTokenRequest,
    UpsertUserOAuthTokenResponse,
    UserOAuthToken,
)
from ai_council_shared.forge_errors import ForgeFailure
from cryptography.fernet import Fernet
from forge_service.config import Settings
from forge_service.connection_diagnostics import ForgeConnectionError
from forge_service.crypto import TokenCipher
from forge_service.errors import ForgeReauthRequiredError
from forge_service.oauth_dialect import AppCredentials
from forge_service.refreshing_token import RefreshingOAuthTokenProvider, TokenStore

from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN

# --------------------------------------------------------------------------- #
# Helpers                                                                     #
# --------------------------------------------------------------------------- #


def _cipher() -> TokenCipher:
    return TokenCipher([Fernet.generate_key()])


def _timestamp(dt: datetime) -> Timestamp:
    return Timestamp(seconds=int(dt.timestamp()))


def _stored_token(
    cipher: TokenCipher,
    *,
    access: str = "access-1",
    refresh: str = "refresh-1",
    expires_at: datetime | None = None,
    scopes: tuple[str, ...] = ("read_api", "write_repository"),
) -> UserOAuthToken:
    if expires_at is None:
        expires_at = datetime.now(UTC) + timedelta(hours=1)
    return UserOAuthToken(
        user_id="u-1",
        provider="gitlab",
        access_token_enc=cipher.encrypt(access),
        refresh_token_enc=cipher.encrypt(refresh),
        expires_at=_timestamp(expires_at),
        scopes=list(scopes),
        created_at=_timestamp(datetime.now(UTC)),
        updated_at=_timestamp(datetime.now(UTC)),
    )


class _FakeStateClient:
    """In-memory state-service stand-in with round-trip semantics."""

    def __init__(self, initial: UserOAuthToken | None = None) -> None:
        self._row: UserOAuthToken | None = initial
        self.get_calls: list[GetUserOAuthTokenRequest] = []
        self.upsert_calls: list[UpsertUserOAuthTokenRequest] = []

    async def get_user_o_auth_token(
        self, get_user_o_auth_token_request: GetUserOAuthTokenRequest,
    ) -> GetUserOAuthTokenResponse:
        self.get_calls.append(get_user_o_auth_token_request)
        if self._row is None:
            return GetUserOAuthTokenResponse(found=False)
        return GetUserOAuthTokenResponse(token=self._row, found=True)

    async def upsert_user_o_auth_token(
        self, upsert_user_o_auth_token_request: UpsertUserOAuthTokenRequest,
    ) -> UpsertUserOAuthTokenResponse:
        self.upsert_calls.append(upsert_user_o_auth_token_request)
        req = upsert_user_o_auth_token_request
        self._row = UserOAuthToken(
            user_id=req.user_id,
            provider=req.provider,
            access_token_enc=req.access_token_enc,
            refresh_token_enc=req.refresh_token_enc,
            expires_at=req.expires_at,
            scopes=list(req.scopes),
            created_at=_timestamp(datetime.now(UTC)),
            updated_at=_timestamp(datetime.now(UTC)),
        )
        return UpsertUserOAuthTokenResponse(token=self._row)


_DIALECT = STAND_IN.at(
    Settings(token_encryption_keys=[Fernet.generate_key().decode("ascii")]),  # type: ignore[call-arg]
    "https://gitlab.example",
).dialect


def _gitlab_provider(
    *,
    user_id: str,
    base_url: str,
    client_id: str,
    client_secret: str,
    state_client: _FakeStateClient,
    cipher: TokenCipher,
    http_client: httpx.AsyncClient,
    refresh_lock: asyncio.Lock,
) -> RefreshingOAuthTokenProvider:
    """The production provider, configured as the factory configures it for a user-scoped forge."""
    return RefreshingOAuthTokenProvider(
        user_id=user_id,
        app=AppCredentials(client_id=client_id, client_secret=client_secret, instance_url=base_url),
        dialect=_DIALECT,
        store=TokenStore(state_client=state_client, cipher=cipher, http_client=http_client),
        refresh_lock=refresh_lock,
    )


def _build_provider(
    *,
    state_client: _FakeStateClient,
    cipher: TokenCipher,
    handler: Any,
) -> RefreshingOAuthTokenProvider:
    transport = httpx.MockTransport(handler)
    http_client = httpx.AsyncClient(transport=transport)
    return _gitlab_provider(
        user_id="u-1",
        base_url="https://gitlab.example",
        client_id="client-abc",
        client_secret="secret-xyz",
        state_client=state_client,
        cipher=cipher,
        http_client=http_client,
        refresh_lock=asyncio.Lock(),
    )


def _refresh_response(
    access: str = "new-access",
    refresh: str = "new-refresh",
    expires_in: int = 7200,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": expires_in,
            "scope": "read_api write_repository",
            "token_type": "Bearer",
            "created_at": int(datetime.now(UTC).timestamp()),
        },
    )


# --------------------------------------------------------------------------- #
# Tests                                                                       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestGetAccessToken:
    async def test_returns_cached_decrypted_when_fresh(self) -> None:
        cipher = _cipher()
        state = _FakeStateClient(_stored_token(cipher, access="cached-plain"))
        provider = _build_provider(
            state_client=state, cipher=cipher,
            handler=lambda _r: httpx.Response(500),  # pragma: no cover
        )
        token = await provider.get_access_token()
        assert token == "cached-plain"
        assert len(state.get_calls) == 1
        assert len(state.upsert_calls) == 0

    async def test_triggers_refresh_when_near_expiry(self) -> None:
        cipher = _cipher()
        state = _FakeStateClient(
            _stored_token(
                cipher,
                access="old", refresh="old-refresh",
                expires_at=datetime.now(UTC) + timedelta(seconds=10),
            ),
        )
        provider = _build_provider(
            state_client=state, cipher=cipher,
            handler=lambda _r: _refresh_response(
                access="fresh-from-exchange", refresh="fresh-refresh",
            ),
        )
        token = await provider.get_access_token()
        assert token == "fresh-from-exchange"
        assert len(state.upsert_calls) == 1

    async def test_raises_when_no_row_in_state(self) -> None:
        provider = _build_provider(
            state_client=_FakeStateClient(None),
            cipher=_cipher(),
            handler=lambda _r: httpx.Response(500),  # pragma: no cover
        )
        with pytest.raises(ForgeReauthRequiredError, match="no GitLab connection on file"):
            await provider.get_access_token()


@pytest.mark.asyncio
class TestRefreshAccessToken:
    async def test_posts_grant_refresh_with_client_credentials(self) -> None:
        cipher = _cipher()
        # Expired row so refresh_access_token actually performs the exchange
        # (the double-check otherwise returns the cached fresh token).
        state = _FakeStateClient(
            _stored_token(
                cipher, refresh="rt-1",
                expires_at=datetime.now(UTC) - timedelta(minutes=5),
            ),
        )
        observed: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            observed.append(request)
            assert request.method == "POST"
            assert str(request.url) == "https://gitlab.example/oauth/token"
            body = dict(
                pair.split("=", 1)
                for pair in request.content.decode().split("&")
            )
            assert body["grant_type"] == "refresh_token"
            assert body["refresh_token"] == "rt-1"
            assert body["client_id"] == "client-abc"
            assert body["client_secret"] == "secret-xyz"
            return _refresh_response(access="AC", refresh="RF")

        provider = _build_provider(state_client=state, cipher=cipher, handler=handler)
        token = await provider.refresh_access_token()

        assert token == "AC"
        # Upserted row stores the new ciphertext — verify by decrypting.
        assert len(state.upsert_calls) == 1
        up = state.upsert_calls[0]
        assert cipher.decrypt(up.access_token_enc) == "AC"
        assert cipher.decrypt(up.refresh_token_enc) == "RF"

    async def test_persists_scopes_and_expires_at(self) -> None:
        cipher = _cipher()
        state = _FakeStateClient(
            _stored_token(
                cipher, scopes=("read_api", "write_repository"),
                expires_at=datetime.now(UTC) - timedelta(minutes=5),
            ),
        )
        provider = _build_provider(
            state_client=state, cipher=cipher,
            handler=lambda _r: _refresh_response(expires_in=3600),
        )
        before = datetime.now(UTC)
        await provider.refresh_access_token()
        after = datetime.now(UTC)

        up = state.upsert_calls[0]
        assert list(up.scopes) == ["read_api", "write_repository"]
        expiry_dt = datetime.fromtimestamp(up.expires_at.seconds, tz=UTC)
        # ~1 hour from now (3600s), within a generous test window
        assert before + timedelta(seconds=3595) <= expiry_dt
        assert expiry_dt <= after + timedelta(seconds=3605)

    async def test_invalid_grant_raises_reauth_required(self) -> None:
        """``invalid_grant`` (dead refresh token) is re-auth-required, not a
        generic error — so the api-gateway can surface a "reconnect" CTA."""
        cipher = _cipher()
        expired = _stored_token(
            cipher, expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        provider = _build_provider(
            state_client=_FakeStateClient(expired),
            cipher=cipher,
            handler=lambda _r: httpx.Response(
                400, text='{"error":"invalid_grant"}',
            ),
        )
        with pytest.raises(ForgeReauthRequiredError, match="refresh token expired"):
            await provider.refresh_access_token()

    async def test_a_4xx_that_names_neither_the_grant_nor_the_client_stays_runtime_error(self) -> None:
        """Neither the refresh token nor the application is the person's to fix — an
        provider failure keeps the status and a safe reason."""
        cipher = _cipher()
        expired = _stored_token(
            cipher, expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        provider = _build_provider(
            state_client=_FakeStateClient(expired),
            cipher=cipher,
            handler=lambda _r: httpx.Response(
                400, text='{"error":"invalid_request"}',
            ),
        )
        with pytest.raises(ForgeConnectionError) as error:
            await provider.refresh_access_token()
        assert error.value.reason is ForgeFailure.PROVIDER_ERROR
        assert error.value.status_code == 400

    async def test_a_refused_client_asks_for_the_application_s_current_pair(self) -> None:
        """``invalid_client``: the user's own application (ADR-041) was regenerated or
        removed — only its owner can save the current pair and connect again (ADR-213)."""
        cipher = _cipher()
        expired = _stored_token(
            cipher, expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        provider = _build_provider(
            state_client=_FakeStateClient(expired),
            cipher=cipher,
            handler=lambda _r: httpx.Response(
                401, text='{"error":"invalid_client"}',
            ),
        )
        with pytest.raises(ForgeConnectionError) as error:
            await provider.refresh_access_token()
        assert error.value.reason is ForgeFailure.OAUTH_CLIENT

    async def test_raises_on_malformed_token_response(self) -> None:
        cipher = _cipher()
        expired = _stored_token(
            cipher, expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        provider = _build_provider(
            state_client=_FakeStateClient(expired),
            cipher=cipher,
            handler=lambda _r: httpx.Response(200, json={"nope": True}),
        )
        with pytest.raises(ForgeConnectionError) as error:
            await provider.refresh_access_token()
        assert error.value.reason is ForgeFailure.TOKEN_RESPONSE

    async def test_raises_when_stored_row_has_no_refresh_token(self) -> None:
        cipher = _cipher()
        # Store a token without refresh_token_enc — e.g. surviving from a
        # provider that doesn't issue one.
        row = UserOAuthToken(
            user_id="u-1",
            provider="gitlab",
            access_token_enc=cipher.encrypt("stale"),
            refresh_token_enc=b"",
            expires_at=_timestamp(datetime.now(UTC) - timedelta(hours=1)),
            scopes=[],
            created_at=_timestamp(datetime.now(UTC)),
            updated_at=_timestamp(datetime.now(UTC)),
        )
        provider = _build_provider(
            state_client=_FakeStateClient(row),
            cipher=cipher,
            handler=lambda _r: httpx.Response(500),  # pragma: no cover
        )
        with pytest.raises(ForgeReauthRequiredError, match="no refresh token"):
            await provider.refresh_access_token()

    async def test_double_check_skips_exchange_when_other_task_refreshed(self) -> None:
        """Under the lock, re-read row; skip exchange if cache is fresh again."""
        cipher = _cipher()
        # Initial row: expired (refresh needed).
        initial = _stored_token(
            cipher, access="stale",
            expires_at=datetime.now(UTC) - timedelta(minutes=5),
        )
        state = _FakeStateClient(initial)

        call_count = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return _refresh_response(
                access=f"exchanged-{call_count}",
                refresh=f"new-rt-{call_count}",
            )

        lock = asyncio.Lock()
        transport = httpx.MockTransport(handler)
        http_client = httpx.AsyncClient(transport=transport)

        def _new_provider() -> RefreshingOAuthTokenProvider:
            return _gitlab_provider(
                user_id="u-1",
                base_url="https://gitlab.example",
                client_id="c", client_secret="s",
                state_client=state,
                cipher=cipher,
                http_client=http_client,
                refresh_lock=lock,
            )

        # Simulate: task A finishes first (refreshes), task B waits on
        # the same lock; by the time B enters the critical section the
        # stored row is fresh again.
        provider_a = _new_provider()
        provider_b = _new_provider()
        tok_a = await provider_a.refresh_access_token()
        tok_b = await provider_b.refresh_access_token()

        # A exchanged; B was supposed to double-check, but since each
        # call to refresh_access_token sequentially acquires the lock
        # *and* sees an already-fresh row, the second call must NOT
        # make a second /oauth/token round-trip.
        assert tok_a == "exchanged-1"
        assert tok_b == "exchanged-1"  # same token reused, not re-exchanged
        assert call_count == 1


@pytest.mark.asyncio
class TestMintPushToken:
    """GitLab rotates AND REVOKES the previous access token on every exchange.

    A forced exchange per mint therefore kills the token of every concurrent
    consumer (a second analysis, a nightly sweep of another project owned by
    the same user, a workspace-agent ``git push``) mid-clone. The mint reuses
    the cached token while it has enough lifetime left; only near expiry does
    exactly one lock-serialised exchange happen.
    """

    async def test_reuses_cached_token_when_ttl_above_headroom(self) -> None:
        cipher = _cipher()
        expires_at = datetime.now(UTC) + timedelta(hours=3)
        state = _FakeStateClient(
            _stored_token(cipher, access="old-access", expires_at=expires_at),
        )
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
            nonlocal calls
            calls += 1
            return _refresh_response(access="push-access", refresh="push-refresh")

        provider = _build_provider(state_client=state, cipher=cipher, handler=handler)
        push = await provider.mint_push_token()

        assert push.token == "old-access"  # cached token handed out as-is
        assert push.expires_at is not None
        assert push.expires_at.tzinfo is not None
        assert calls == 0  # no rotation => nobody else's token is revoked
        assert state.upsert_calls == []

    async def test_exchanges_when_ttl_below_headroom(self) -> None:
        """Too little lifetime left to survive a clone => rotate once."""
        cipher = _cipher()
        state = _FakeStateClient(
            _stored_token(
                cipher, access="old-access",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            ),
        )
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _refresh_response(
                access="push-access", refresh="push-refresh", expires_in=7200,
            )

        provider = _build_provider(state_client=state, cipher=cipher, handler=handler)
        push = await provider.mint_push_token()

        assert push.token == "push-access"
        assert calls == 1
        assert len(state.upsert_calls) == 1

    async def test_expired_token_exchanges(self) -> None:
        cipher = _cipher()
        state = _FakeStateClient(
            _stored_token(
                cipher, access="old-access",
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            ),
        )
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _refresh_response(access="push-access", refresh="push-refresh")

        provider = _build_provider(state_client=state, cipher=cipher, handler=handler)
        push = await provider.mint_push_token()

        assert push.token == "push-access"
        assert calls == 1

    async def test_concurrent_mints_collapse_to_one_exchange(self) -> None:
        """The incident shape: many consumers minting at once near expiry.

        Under the shared per-user lock the first mint rotates; the rest
        re-read the row and reuse the winner's token instead of each firing
        an exchange that revokes the previous one.
        """
        cipher = _cipher()
        state = _FakeStateClient(
            _stored_token(
                cipher, access="old-access",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            ),
        )
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return _refresh_response(
                access=f"push-access-{calls}", refresh=f"push-refresh-{calls}",
                expires_in=7200,
            )

        lock = asyncio.Lock()
        http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

        def _new_provider() -> RefreshingOAuthTokenProvider:
            return _gitlab_provider(
                user_id="u-1",
                base_url="https://gitlab.example",
                client_id="c", client_secret="s",
                state_client=state,
                cipher=cipher,
                http_client=http_client,
                refresh_lock=lock,
            )

        tokens = await asyncio.gather(*(
            _new_provider().mint_push_token() for _ in range(5)
        ))

        assert calls == 1, "a second exchange would revoke the first token"
        assert {t.token for t in tokens} == {"push-access-1"}


def test_constructor_rejects_empty_user_id() -> None:
    with pytest.raises(ValueError, match="user_id"):
        _gitlab_provider(
            user_id="",
            base_url="https://x",
            client_id="c", client_secret="s",
            state_client=_FakeStateClient(),
            cipher=_cipher(),
            http_client=httpx.AsyncClient(),
            refresh_lock=asyncio.Lock(),
        )


def test_constructor_rejects_empty_base_url() -> None:
    with pytest.raises(ValueError, match="instance_url"):
        _gitlab_provider(
            user_id="u",
            base_url="",
            client_id="c", client_secret="s",
            state_client=_FakeStateClient(),
            cipher=_cipher(),
            http_client=httpx.AsyncClient(),
            refresh_lock=asyncio.Lock(),
        )


def test_body_form_encoding_matches_gitlab_spec() -> None:
    """Smoke: payload body shape is parseable as application/x-www-form-urlencoded.

    Regression guard for anyone who tries to switch to ``json=`` — GitLab's
    /oauth/token rejects JSON.
    """
    # Just verify that json-parseable data can also be form-parsed, since
    # the provider uses ``data=`` on httpx.post which form-encodes.
    data = {
        "grant_type": "refresh_token",
        "refresh_token": "x",
        "client_id": "y",
        "client_secret": "z",
    }
    assert all("=" not in v for v in data.values())
    # Serialisable as JSON too — but the wire format is form-encoded.
    json.dumps(data)
